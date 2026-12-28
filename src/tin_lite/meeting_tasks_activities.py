"""Activities for `meetings.tasks` (meeting_tasks.py has the why): read the call and the
client's board, ask the model, then file what passed the checks and say what Tin did.

Every outside effect has its receipt. The model call is bought once; a call whose answer never
came isn't bought again and the run files nothing. Each new task carries an idempotency key
from the meeting, so a repeated step returns the task it filed before; each note and state
change is written once under its own receipt.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from temporalio import activity
from temporalio.exceptions import ApplicationError

from tin_lite import meeting_tasks, model_logs, people_rating
from tin_lite.failures import failure_projection, split_failure_input
from tin_lite.model_providers import (
    MessageRole,
    ModelMessage,
    ModelOutputTruncated,
    ModelProviderError,
    ModelRequest,
)
from tin_lite.model_usage import model_usage_scope
from tin_lite.organic_audit_publication import publish_artifacts
from tin_lite.work import Work, WorkError, member_names
from tin_lite.work_hub import Hub

logger = logging.getLogger(__name__)
KEY = meeting_tasks.KEY
STEPS = 3
BRIEF_PATH = "client-work/compendium/INDEX.md"
FALLBACK = "Tin couldn't file the tasks from this call."


def _heartbeat(detail) -> None:
    if activity.in_activity():
        activity.heartbeat(detail)


def available(router) -> bool:
    return router is not None and meeting_tasks.ROUTE.provider in router.configured_providers


class MeetingTasksActivities:
    def __init__(self, *, database, storage, router, profiles=None, team_project_id=None):
        self.db, self.storage, self.router = database, storage, router
        self.profiles, self.team_project_id = profiles, team_project_id

    def _work(self) -> Work:
        return Work(self.db, self.storage, self.profiles, team_project_id=self.team_project_id)

    async def _active(self, run_id, *, conn=None):
        run = await self.db.get_run(UUID(str(run_id)), conn=conn)
        if not run or run.executor != KEY or run.status.value not in {"pending", "running"}:
            raise ApplicationError("This run is no longer active.", non_retryable=True)
        return run

    async def _progress(self, run, step: str, current: int, summary: str) -> None:
        await self.db.project_run_progress(
            run_id=run.id, mode="steps", step=step, current=current, total=STEPS, summary=summary
        )
        _heartbeat({"step": step})

    async def _meeting(self, run) -> dict:
        row = await self.db.pool.fetchrow(
            """SELECT m.id, m.folder, m.path, m.started_at, m.meeting_id, m.refiled_at, p.timezone
               FROM circleback_meetings m JOIN projects p ON p.id = m.project_id
               WHERE m.id = $1 AND m.project_id = $2 AND m.filed_at IS NOT NULL""",
            UUID(str(run.input["meeting"])),
            run.project_id,
        )
        if row is None:
            raise ApplicationError("The call isn't filed in this project.", non_retryable=True)
        return dict(row)

    async def _read(self, project, path: str, revision: str | None = None) -> str | None:
        if revision is None:
            paths, revision = await self.storage.list_canonical_files(
                repo_id=project.state_repo_id, branch=project.canonical_branch
            )
            if path not in paths:
                return None
        raw = await self.storage.read_canonical_artifact_if_exists(
            repo_id=project.state_repo_id, commit_sha=revision, path=path
        )
        return raw.decode("utf-8", "replace") if raw is not None else None

    async def _team(self, conn, client_id: UUID, board: list[dict]) -> dict[str, str]:
        """Who can own work for this client: members of both the client's project and the team
        project, by name. Two accounts under one name resolve to the one the board uses most."""

        rows = await conn.fetch(
            """SELECT c.clerk_user_id FROM project_memberships c
               JOIN project_memberships t ON t.clerk_user_id = c.clerk_user_id
               WHERE c.project_id = $1 AND t.project_id = $2""",
            client_id,
            self.team_project_id,
        )
        members = sorted({row["clerk_user_id"] for row in rows})
        names = await member_names(self.profiles, set(members))
        used: dict[str, int] = {}
        for item in board:
            who = (item.get("assignee") or {}).get("id")
            if who:
                used[who] = used.get(who, 0) + 1
        team: dict[str, str] = {}
        for member in sorted(members, key=lambda m: (-used.get(m, 0), m)):
            name = names.get(member)
            if name and name not in team:
                team[name] = member
        return team

    async def _notes(self, items: list[dict]) -> dict[str, list[str]]:
        """The newest notes on the open ones of these items, by item id, newest first."""

        ids = [UUID(str(i["id"])) for i in items if i.get("state") in ("open", "doing", "waiting")]
        rows = await self.db.pool.fetch(
            """SELECT item_id, note, created_at FROM (
                   SELECT id, item_id, note, created_at, row_number()
                       OVER (PARTITION BY item_id ORDER BY id DESC) AS place
                   FROM work_events WHERE item_id = ANY($1::uuid[]) AND note IS NOT NULL
               ) newest WHERE place <= $2 ORDER BY item_id, place""",
            ids,
            meeting_tasks.NOTES_READ,
        )
        notes: dict[str, list[str]] = {}
        for row in rows:
            said = f"{row['created_at'].date().isoformat()}: {row['note']}"
            notes.setdefault(str(row["item_id"]), []).append(said)
        return notes

    async def _other_boards(self, member: str, client_id: UUID, day: date) -> tuple[list, dict]:
        """The other boards a call can settle work for, those the member can read: what the
        model reads (name, short board, streams, team) and what filing needs (project, team,
        item ids). The team's own call gets every client's. A client's call holds outsiders'
        words, so it gets only the team's own board without its notes, never another
        client's."""

        work = self._work()
        team_id = UUID(str(self.team_project_id))
        async with self.db.pool.acquire() as conn:
            clients = await conn.fetch(
                """SELECT c.project_id, c.name FROM work_clients c
                   JOIN projects p ON p.id = c.project_id
                   WHERE p.deleted_at IS NULL AND c.project_id <> $1
                     AND ($1 = $2 OR c.project_id = $2)
                   ORDER BY c.position, c.name""",
                client_id,
                team_id,
            )
            streams = await conn.fetch(
                """SELECT project_id, stream, name FROM work_streams
                   WHERE project_id = ANY($1::uuid[]) ORDER BY position, name""",
                [row["project_id"] for row in clients],
            )
        shown, kept = [], {}
        for row in clients:
            try:
                items = (
                    await work.list(
                        member, project_id=row["project_id"], assignee="anyone", state="all"
                    )
                )["items"]
            except WorkError:
                continue
            async with self.db.pool.acquire() as conn:
                team = await self._team(conn, row["project_id"], items)
            notes = await self._notes(items) if client_id == team_id else None
            view = meeting_tasks.board_view(items, day, notes)
            shown.append(
                {
                    "name": row["name"],
                    "board": meeting_tasks.other_board_view(view),
                    "streams": [
                        {"name": s["name"], "id": s["stream"]}
                        for s in streams
                        if s["project_id"] == row["project_id"]
                    ],
                    "team": sorted(team),
                }
            )
            kept[row["name"]] = {
                "project": str(row["project_id"]),
                "team": team,
                "items": {i["number"]: [i["id"], i["version"]] for i in items},
            }
        return shown, kept

    @activity.defn(name="meeting_tasks_propose")
    async def propose(self, run_id: str) -> dict:
        """Read the call and the client's board, ask the model once, check its answer and keep
        the plan on its receipt. Returns counts."""

        run = await self._active(run_id)
        await self.db.mark_run_running(run.id)
        key = f"{run.id}:meeting_tasks:plan"
        async with self.db.effect_lock(key, KEY) as (_, saved):
            if saved and saved.status == "completed":
                return _counts(saved.result or {})
        await self._progress(run, "read", 1, "Reading the call and the client's board")
        found = await self._meeting(run)
        team_project = await self.db.get_project(run.project_id)
        async with self.db.pool.acquire() as conn:
            client_row = await conn.fetchrow(
                """SELECT c.project_id, p.name FROM work_clients c
                   JOIN projects p ON p.id = c.project_id
                   WHERE c.slug = $1 AND p.deleted_at IS NULL""",
                found["folder"],
            )
        day = _day(found)
        base = {
            "meeting": str(found["id"]),
            "path": found["path"],
            "day": day.isoformat(),
            "client": client_row["name"] if client_row else found["folder"],
            # Which filing of the call this run reads: a call filed again has new tasks, which
            # mustn't resolve to the first filing's under the same idempotency key.
            "edition": found["refiled_at"].isoformat() if found["refiled_at"] else None,
        }
        # Only the team's own calls reach a client's board: a call filed in any other project
        # never reads or writes a client's, whatever folder its routing named.
        if (
            client_row is None
            or self.team_project_id is None
            or run.project_id != UUID(str(self.team_project_id))
        ):
            return await self._keep(key, {**base, "no_board": True})
        if not available(self.router):
            return await self._keep(key, {**base, "available": False})
        member = run.started_by_clerk_user_id
        client_id = client_row["project_id"]
        work = self._work()
        board_rows = (
            await work.list(member, project_id=client_id, assignee="anyone", state="all")
        )["items"]
        streams_raw = await Hub(
            self.db, self.storage, self.profiles, team_project_id=self.team_project_id
        ).streams_for(member, client_id)
        client = await self.db.get_project(client_id)
        meeting_text = await self._read(team_project, found["path"]) or ""
        brief = await self._read(team_project, BRIEF_PATH)
        company = await self._read(client, "company.md")
        log = await self._read(client, "log.md")
        async with self.db.pool.acquire() as conn:
            team = await self._team(conn, client_id, board_rows)
        board = meeting_tasks.board_view(board_rows, day, await self._notes(board_rows))
        streams = meeting_tasks.streams_view(streams_raw)
        names = [s["name"] for s in streams if s.get("name")]
        # A team call can settle any client's work, and a client's call the team's own.
        others, elsewhere = await self._other_boards(member, client_id, day)
        team_id = str(self.team_project_id)
        home = next((n for n, held in elsewhere.items() if held["project"] == team_id), None)
        owners = sorted(set(team).union(*(o["team"] for o in others)))
        labels = list(dict.fromkeys([*names, *(s["name"] for o in others for s in o["streams"])]))
        request = ModelRequest(
            system=meeting_tasks.INSTRUCTIONS,
            messages=(
                ModelMessage(
                    role=MessageRole.USER,
                    content=meeting_tasks.model_input(
                        client=client_row["name"],
                        meeting_path=found["path"],
                        meeting=meeting_text,
                        day=day,
                        company=company,
                        log=log,
                        board=board,
                        streams=streams,
                        team=sorted(team),
                        brief=brief,
                        others=others,
                        home=home,
                    ),
                ),
            ),
            output_schema=meeting_tasks.schema(owners, labels, [o["name"] for o in others]),
            output_schema_name="meeting_tasks",
            reasoning_effort=meeting_tasks.REASONING,
            max_output_tokens=meeting_tasks.MAX_OUTPUT_TOKENS,
        )
        await self._progress(run, "propose", 1, "Working out what the call means for the board")
        output = await self._ask(run, request)
        planned = meeting_tasks.plan(
            output,
            meeting=meeting_text,
            day=day,
            board=board,
            streams=streams,
            team=sorted(team),
            client=client_row["name"],
            others=others,
        )
        items = {item["number"]: [item["id"], item["version"]] for item in board_rows}
        for entry in [*planned["notes"], *planned["states"]]:
            held = elsewhere[entry["board"]]["items"] if entry.get("board") else items
            entry["id"], entry["version"] = held.get(entry["number"], [None, None])
        return await self._keep(
            key,
            {
                **base,
                "client_project": str(client_id),
                "team": team,
                "boards": {
                    name: {"project": held["project"], "team": held["team"]}
                    for name, held in elsewhere.items()
                },
                "answered": output is not None,
                "plan": planned,
            },
        )

    async def _keep(self, key: str, plan: dict) -> dict:
        async with self.db.effect_lock(key, KEY) as (conn, saved):
            if saved and saved.status == "completed":
                return _counts(saved.result or {})
            if saved is None:
                await self.db.start_effect(conn, execution_key=key, operation=KEY)
            await self.db.complete_effect(conn, execution_key=key, result=plan)
        return _counts(plan)

    async def _ask(self, run, request: ModelRequest) -> Any:
        """The one model call under its receipt: its parsed answer, or None when it can't be
        used or an earlier attempt's answer never came."""

        key = f"{run.id}:meeting_tasks:model"
        result, failure, output = None, None, None
        async with people_rating.model_slot(), self.db.effect_lock(key, KEY) as (conn, saved):
            if saved and saved.status == "completed":
                return (saved.result or {}).get("output")
            if saved:
                return None
            await self.db.start_effect(conn, execution_key=key, operation=KEY)
            try:
                with model_usage_scope(run_id=run.id, step="meeting_tasks:propose", conn=conn):
                    async with asyncio.timeout(meeting_tasks.MODEL_SECONDS + 15):
                        beat = asyncio.create_task(_beat())
                        try:
                            result = await self.router.generate(
                                meeting_tasks.ROUTE.key,
                                request,
                                timeout_seconds=meeting_tasks.MODEL_SECONDS,
                            )
                        finally:
                            beat.cancel()
                output = result.parsed
            except (ModelProviderError, ModelOutputTruncated, TimeoutError) as error:
                # A check on model output never fails the run that paid for it.
                logger.warning("Meeting tasks model call failed for run %s: %s", run.id, error)
                failure = error
            await self.db.complete_effect(conn, execution_key=key, result={"output": output})
        await model_logs.record(
            self.db,
            project_id=run.project_id,
            run_id=run.id,
            step="meeting_tasks:propose",
            route=meeting_tasks.ROUTE.key,
            request=request,
            result=result,
            error=failure,
        )
        return output

    @activity.defn(name="meeting_tasks_file")
    async def file(self, run_id: str) -> dict:
        """File the plan's tasks, notes and state changes on the client's board, each once, and
        write `<meeting>.tasks.md`. Returns counts."""

        run = await self._active(run_id)
        await self._progress(run, "file", 2, "Filing the tasks on the client's board")
        async with self.db.effect_lock(f"{run.id}:meeting_tasks:plan", KEY) as (_, saved):
            kept = (saved.result or {}) if saved and saved.status == "completed" else None
        if kept is None:
            raise ApplicationError("The run's plan wasn't kept.", non_retryable=True)
        planned = kept.get("plan") or {}
        filed, changed, failed = [], [], []
        member = run.started_by_clerk_user_id
        work = self._work()
        if planned:
            client_id = UUID(kept["client_project"])
            day = date.fromisoformat(kept["day"])
            boards = kept.get("boards") or {}
            filing = ":".join(p for p in (kept["meeting"], kept.get("edition")) if p)
            for index, task in enumerate(planned.get("add", [])):
                # A team call's task for another client goes on that client's board.
                there = boards.get(task["board"]) if task.get("board") else None
                if task.get("board") and there is None:
                    failed.append({"what": task["title"], "why": "its board wasn't read"})
                    continue
                project = UUID(there["project"]) if there else client_id
                team = (there["team"] if there else kept.get("team")) or {}
                outcome = await self._once(
                    run,
                    f"add:{index}",
                    lambda task=task, index=index, project=project, team=team: work.add(
                        project,
                        member,
                        via="tin",
                        client_id=meeting_tasks.CLIENT_ID,
                        title=task["title"],
                        detail=meeting_tasks.task_detail(task, kept["path"], day),
                        stream=task.get("stream"),
                        side="us",
                        assignee=team.get(task.get("assignee") or "") or "none",
                        state=task["state"],
                        waiting_on=task.get("waiting_on"),
                        due_on=task.get("due_on"),
                        source="meeting",
                        source_ref=f"Tin Computer project: {kept['path']}"[:500],
                        idempotency_key=f"meeting-tasks:{filing}:{index}",
                        meeting_on=day,
                    ),
                )
                if "error" in outcome:
                    failed.append({"what": task["title"], "why": outcome["error"]})
                else:
                    filed.append({**task, "number": outcome["item"]["number"]})
            for index, entry in enumerate([*planned.get("notes", []), *planned.get("states", [])]):
                if not entry.get("id"):
                    continue
                said = entry.get("note") or ""
                note = f"From the {day.strftime('%b %-d')} call ({kept['path']}): {said}"
                changes: dict[str, Any] = {}
                if "state" in entry:
                    changes = {"state": entry["state"], "waiting_on": entry.get("waiting_on")}
                outcome = await self._once(
                    run,
                    f"change:{index}",
                    lambda entry=entry, note=note, changes=changes: work.update(
                        UUID(entry["id"]),
                        member,
                        via="tin",
                        client_id=meeting_tasks.CLIENT_ID,
                        expected_version=entry.get("version") if changes else None,
                        note=note[: meeting_tasks.NOTE_CHARS],
                        **changes,
                    ),
                )
                if "error" in outcome:
                    failed.append(
                        {"what": f"#{entry['number']} {entry['title']}", "why": outcome["error"]}
                    )
                else:
                    changed.append(entry)
        document = meeting_tasks.report(
            client=kept["client"],
            meeting_path=kept["path"],
            day=date.fromisoformat(kept["day"]),
            filed=filed,
            changed=changed,
            confirm=planned.get("confirm", []),
            dropped=planned.get("dropped", []),
            skipped=planned.get("skipped", []),
            failed=failed,
            available=kept.get("available", True) and kept.get("answered", True),
            no_board=bool(kept.get("no_board")),
        )
        summary = meeting_tasks.summary(
            filed=len(filed),
            changed=len(changed),
            confirm=len(planned.get("confirm", [])),
            available=kept.get("available", True) and kept.get("answered", True),
            no_board=bool(kept.get("no_board")),
        )
        await self._publish(run, kept["path"], document, summary)
        return {"filed": len(filed), "changed": len(changed), "failed": len(failed)}

    async def _once(self, run, step: str, write) -> dict:
        """One write on the board under its receipt: what it returned, or the reason it was
        refused. A refusal is kept, not retried."""

        key = f"{run.id}:meeting_tasks:{step}"
        async with self.db.effect_lock(key, KEY) as (conn, saved):
            if saved and saved.status == "completed":
                return saved.result or {}
            if saved is None:
                await self.db.start_effect(conn, execution_key=key, operation=KEY)
        try:
            done = await write()
            outcome = {"item": {"number": done["item"]["number"], "id": done["item"]["id"]}}
        except WorkError as refusal:
            outcome = {"error": refusal.message[:300]}
        async with self.db.effect_lock(key, KEY) as (conn, saved):
            if saved and saved.status == "completed":
                return saved.result or {}
            await self.db.complete_effect(conn, execution_key=key, result=outcome)
        return outcome

    async def _publish(self, run, meeting_path: str, document: str, summary: str) -> None:
        project = await self.db.get_project(run.project_id)
        path = meeting_tasks.report_path(meeting_path)
        key = f"{run.id}:meeting_tasks:files"
        async with self.db.effect_lock(key, KEY) as (conn, receipt):
            if receipt and receipt.status == "completed":
                publication = receipt.result
            else:
                if receipt is None:
                    await self.db.start_effect(conn, execution_key=key, operation=KEY)
                async with self.db.project_state_lock(conn, project.id):

                    async def save_intent(value):
                        await self.db.save_publication_intent(conn, execution_key=key, intent=value)

                    async def validate_active():
                        await self._active(run.id, conn=conn)

                    revision = await publish_artifacts(
                        storage=self.storage,
                        repo_id=project.state_repo_id,
                        branch=project.canonical_branch,
                        documents={path: document.encode()},
                        paths={"tasks.md": path},
                        limits={"tasks.md": 200_000},
                        message=f"{KEY} {run.id} [{key}]",
                        intent=(receipt.result or {}).get("publication") if receipt else None,
                        save_intent=save_intent,
                        validate_active=validate_active,
                        # A second run for the same call writes what it did over the first's.
                        replaceable=frozenset({path}),
                    )
                publication = {
                    "canonical_commit_sha": revision,
                    "path": path,
                    "summary": summary,
                    "at": datetime.now(UTC).isoformat(),
                }
                await self.db.complete_effect(conn, execution_key=key, result=publication)
        projection = f"{run.id}:meeting_tasks:projection"
        async with self.db.effect_lock(projection, KEY) as (conn, saved):
            if saved and saved.status == "completed":
                return
            await self.db.start_effect(conn, execution_key=projection, operation=KEY)
            sha = publication["canonical_commit_sha"]
            await self.db._complete_readonly_report_projection(
                conn,
                execution_key=projection,
                run_id=run.id,
                canonical_commit_sha=sha,
                artifact_path=publication["path"],
                artifact_ref=f"code.storage://{project.state_repo_id}@{sha}/{publication['path']}",
                summary=publication["summary"],
                workflow_key=KEY,
            )

    @activity.defn(name="meeting_tasks_failure")
    async def failure(self, argument: str | dict) -> None:
        run_id, passed = split_failure_input(argument)
        run = await self.db.get_run(UUID(str(run_id)))
        if not run or run.executor != KEY:
            return
        await self.db.project_failure(run_id=run.id, **failure_projection(passed, FALLBACK))


async def _beat() -> None:
    while True:
        _heartbeat({"step": "propose"})
        await asyncio.sleep(30)


def _day(found: dict) -> date:
    from zoneinfo import ZoneInfo

    try:
        zone = ZoneInfo(found.get("timezone") or "UTC")
    except Exception:  # noqa: BLE001
        zone = ZoneInfo("UTC")
    started = found.get("started_at") or datetime.now(UTC)
    return started.astimezone(zone).date()


def _counts(plan: dict) -> dict:
    planned = plan.get("plan") or {}
    return {
        "add": len(planned.get("add", [])),
        "changes": len(planned.get("notes", [])) + len(planned.get("states", [])),
        "confirm": len(planned.get("confirm", [])),
    }
