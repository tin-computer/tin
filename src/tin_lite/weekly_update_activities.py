"""Activities for `client.weekly_update`: the week read, written, checked, published, posted.

Temporal history holds the run ID, the week's Monday and the writer's identifiers. Each step is
safe to repeat:

- prepare pins the week, the config, the client's name and the working files' folder once
  (`weekly:<run>:prepare`);
- gather reads every source (weekly_update_pack) and commits the pack to the working files'
  folder once (`weekly:<run>:pack`), keeping the chart's numbers on that receipt;
- the writer starts once per attempt, and once more after a temporary provider failure
  (intel_judge's rules);
- collect reads the writer's document and checks it (weekly_update.read_update) once;
- publish commits notes.md and update.json to the working files' folder
  (`weekly:<run>:notes`), then update.md and chart.json (`weekly:<run>:publish`) and chart.png
  (`weekly:<run>:chart_file`) to the client's project, each once, and asks for review, or posts
  without one when the saved workflow says so (`weekly:<run>:posting` keeps which);
- an unanswered review closes after REVIEW_DAYS (`expire`), nothing posted;
- at approval, Tin reads update.md, chart.json and chart.png as they are in Files then, draws
  the chart again when chart.json changed, and keeps exactly what it will post
  (`weekly:<run>:approved`);
- each Slack post is recorded before Slack is called (intel_slack.send), the thread reply
  under the top message's own `ts`.

The working files (the pack, the writer's document, notes.md, update.json) live in the team
project (weekly_update_files); the client's project gets update.md and the chart, nothing else.

Failing well: a source missing is a line in the pack; the writer failing fails the run with its
own reason; an update the writer left unreadable still goes to review with the header only and
the writer's document in notes.md; an approved update.md with nothing to post, or a chart.json
or chart.png Tin can't use, fails the run with what to fix, nothing posted; Slack never fails
the run.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

from temporalio import activity
from temporalio.exceptions import ApplicationError

from tin_lite import intel_judge, intel_slack
from tin_lite import weekly_update as wu
from tin_lite import weekly_update_files as working
from tin_lite import weekly_update_links as linking
from tin_lite.code_storage import ProjectStateChangedError
from tin_lite.failures import failure_projection, split_failure_input
from tin_lite.intel_steps import beating, heartbeat
from tin_lite.organic_audit_publication import publish_artifacts
from tin_lite.project_files import ProjectFileMutation
from tin_lite.weekly_update_pack import PackReader, zone

logger = logging.getLogger(__name__)

KEY = wu.KEY
STEPS = 7
FALLBACK = "Tin couldn't finish this week's update. Next Monday's run tries again."
INACTIVE = "This weekly update's run is no longer active."
TEAM_SLACK = "the Tin team's Slack"
NOT_PREPARED = "The week was never prepared; start the update again."
RETRY_NOTE = "The writer's last attempt failed on a temporary error; trying again"
_IDS = ("run_id", "executor", "temporal_workflow_id", "attempt")


def start_key(parent_run_id, attempt: int = 1) -> str:
    """The writer's start idempotency key, which billing also checks (billing.valid_child)."""
    base = f"weekly:{parent_run_id}:writer"
    return base if attempt == 1 else f"{base}:{attempt}"


def start_keys(parent_run_id) -> frozenset[str]:
    return frozenset(start_key(parent_run_id, attempt) for attempt in intel_judge.ATTEMPTS)


def _saved_key(parent_run_id, attempt: int) -> str:
    return f"weekly:{parent_run_id}:writer_child:{attempt}"


async def check_parent(db, run) -> None:
    """The writer runs only as its parent's child: an active weekly update in the same project,
    on the parent's own week."""
    from tin_lite.run_service import WorkflowInputError

    try:
        parent = await db.get_run(UUID(str((run.input or {}).get("parent_run_id"))))
    except (TypeError, ValueError):
        parent = None
    if (
        parent is None
        or parent.executor != KEY
        or parent.project_id != run.project_id
        or parent.status.value not in {"pending", "running"}
    ):
        raise WorkflowInputError(f"The update's writer runs only inside {KEY}; start {KEY}.")
    prepared = await db.get_effect(f"weekly:{parent.id}:prepare")
    week = ((prepared.result or {}) if prepared else {}).get("week_start")
    if week != (run.input or {}).get("week_start"):
        raise WorkflowInputError("The update's writer's week does not match its parent's.")


class WeeklyUpdateActivities:
    def __init__(self, *, database, storage, settings, integrations):
        # intel_judge.transient_cause reads .db.
        self.db, self.storage = database, storage
        self.settings, self.integrations = settings, integrations

    async def _active(self, run_id, *, conn=None, waiting=False):
        """The run while it works; `waiting` also accepts it waiting in Decisions."""
        run = await self.db.get_run(UUID(str(run_id)), conn=conn)
        allowed = {"pending", "running"} | ({"needs_input"} if waiting else set())
        if not run or run.executor != KEY or run.status.value not in allowed:
            raise ApplicationError(INACTIVE, non_retryable=True)
        return run

    async def _progress(self, run, step: str, current: int, summary: str) -> None:
        await self.db.project_run_progress(
            run_id=run.id, mode="steps", step=step, current=current, total=STEPS, summary=summary
        )
        heartbeat({"step": step})

    async def _receipt(self, run, name: str) -> dict:
        saved = await self.db.get_effect(f"weekly:{run.id}:{name}")
        if not saved or saved.status != "completed":
            raise ApplicationError(NOT_PREPARED, non_retryable=True)
        return saved.result or {}

    async def _once(self, key: str, compute) -> dict:
        """Run `compute(conn)` once under `key`; a retry returns what it kept."""
        async with self.db.effect_lock(key, KEY) as (conn, saved):
            if saved and saved.status == "completed":
                return saved.result or {}
            if saved is None:
                await self.db.start_effect(conn, execution_key=key, operation=KEY)
            result = await compute(conn)
            await self.db.complete_effect(conn, execution_key=key, result=result)
        return result

    async def _commit(self, run, project, *, name: str, documents: dict[str, str], paths, limits):
        """One commit of the run's documents to `project` under `weekly:<run>:<name>`, once; the
        documents are kept on the receipt first, so a retry publishes exactly what it meant to.
        Only the update itself is ever committed to a client's project while there is a team
        project: anything else there is refused."""
        team = getattr(self.settings, "work_team_project_id", None)
        if team is not None and project.id != team and not set(paths) <= set(wu.UPDATE_NAMES):
            raise ApplicationError(
                "The weekly update's working files belong in the team project.",
                non_retryable=True,
            )
        key = f"weekly:{run.id}:{name}"
        async with self.db.effect_lock(key, KEY) as (conn, receipt):
            if receipt and receipt.status == "completed":
                return receipt.result or {}
            if receipt is None:
                await self.db.start_effect(conn, execution_key=key, operation=KEY)
            saved = (receipt.result or {}) if receipt else {}
            if not isinstance(saved.get("documents"), dict):
                saved = {**saved, "documents": documents}
                await self.db.save_effect_progress(conn, execution_key=key, result=saved)
            kept = saved["documents"]

            async def save_intent(value):
                await self.db.save_publication_intent(conn, execution_key=key, intent=value)

            async def validate_active():
                await self._active(run.id, conn=conn)

            async with self.db.project_state_lock(conn, project.id):
                revision = await publish_artifacts(
                    storage=self.storage,
                    repo_id=project.state_repo_id,
                    branch=project.canonical_branch,
                    documents={paths[n]: kept[n].encode() for n in paths},
                    paths=paths,
                    limits=limits,
                    message=f"{KEY} {run.id} [{key}]",
                    intent=saved.get("publication"),
                    save_intent=save_intent,
                    validate_active=validate_active,
                    # A second run for the same week replaces its files; history keeps both.
                    replaceable=frozenset(paths.values()),
                )
            result = {
                "canonical_commit_sha": revision,
                "paths": paths,
                "project_id": str(project.id),
            }
            await self.db.complete_effect(conn, execution_key=key, result=result)
        return result

    # Steps.

    @activity.defn(name="weekly_update_prepare")
    async def prepare(self, run_id: str) -> dict:
        """Pin the week, the config, the client's name and the working files' folder."""
        run = await self._active(run_id)
        await self.db.mark_run_running(run.id)
        await self._progress(run, "prepare", 1, "Pinning the week")
        project = await self.db.get_project(run.project_id)
        # "Last week" is read on the saved schedule's clock: a Monday 09:00 Istanbul run on a
        # project kept in Los Angeles time is still Sunday there, a week too early.
        timezone = project.timezone
        if run.project_workflow_id:
            saved = await self.db.get_project_workflow(
                run.project_workflow_id, include_archived=True
            )
            timezone = ((saved.schedule if saved else None) or {}).get("timezone") or timezone

        async def compute(conn) -> dict:
            when = run.scheduled_for or run.created_at or datetime.now(UTC)
            today = when.astimezone(zone(timezone)).date()
            inputs = run.input or {}
            from tin_lite.workflow_inputs import WorkflowInputError

            try:
                start = wu.week_of(today, inputs.get("week_of"))
            except ValueError:
                raise WorkflowInputError("week_of must be a date like 2026-12-07.") from None
            if start + timedelta(days=6) >= today:
                raise WorkflowInputError(
                    "That week hasn't ended yet; pick a day in a week that has."
                )
            repo = await self.storage.get_repo(project.state_repo_id)
            head = await self.storage.head_sha(repo, project.canonical_branch)
            raw = None
            if head:
                raw = await self.storage.read_canonical_artifact_if_exists(
                    repo_id=project.state_repo_id, commit_sha=head, path=wu.CONFIG_PATH
                )
            config, note = wu.config(raw)
            client = await conn.fetchval(
                "SELECT name FROM work_clients WHERE project_id = $1", project.id
            )
            return {
                "week_start": start.isoformat(),
                "config": config,
                "config_note": note,
                "client_name": (client or project.name)[:100],
                "files": await working.choose(self.db, self.settings, project.id, start),
                "destinations": [
                    {"channel_id": d.get("channel_id"), "channel_name": d.get("channel_name")}
                    for d in run.summary_destinations or ()
                    if d.get("provider_key") == "messaging.slack"
                ]
                + (
                    [{"channel_id": team, "channel_name": TEAM_SLACK, "via_team": True}]
                    if (team := inputs.get("team_channel"))
                    else []
                ),
            }

        pinned = await self._once(f"weekly:{run.id}:prepare", compute)
        return {"week_start": pinned["week_start"]}

    @activity.defn(name="weekly_update_gather")
    async def gather(self, run_id: str) -> dict:
        """Read every source and commit the pack to the working files' folder, once."""
        run = await self._active(run_id)
        await self._progress(run, "gather", 2, "Reading the week")
        pinned = await self._receipt(run, "prepare")
        kept = await self.db.get_effect(f"weekly:{run.id}:pack_facts")
        if kept and kept.status == "completed":
            return {"sources": len((kept.result or {}).get("status") or {})}
        project = await self.db.get_project(run.project_id)
        start = date.fromisoformat(pinned["week_start"])
        folder = await working.working_folder(self.db, self.settings, run.id)
        home = await working.project_of(self.db, folder)
        published = await self.db.get_effect(f"weekly:{run.id}:pack")
        if published and published.status == "completed":
            result = published.result or {}
            home = await self._pack_project(run, result)
        else:
            reader = PackReader(
                database=self.db,
                storage=self.storage,
                integrations=self.integrations,
                settings=self.settings,
                run=run,
                project=project,
                start=start,
            )
            async with beating("gather"):
                files = await reader.read(pinned["config"])
            if pinned.get("config_note"):
                files["README.md"] += f"\nConfig: {pinned['config_note']}\n"
            result = await self._commit(
                run,
                home,
                name="pack",
                documents=files,
                paths={name: f"{folder['folder']}/{wu.PACK}/{name}" for name in files},
                limits={name: working.PACK_FILE_BYTES for name in files},
            )
        # The chart's numbers come from the pack as committed, so a retry draws the same chart.
        metrics = json.loads(
            await self.storage.read_canonical_artifact(
                repo_id=home.state_repo_id,
                commit_sha=result["canonical_commit_sha"],
                path=result["paths"]["metrics.json"],
            )
        )

        async def keep(conn) -> dict:
            return {
                "series": metrics.get("series") or {},
                "not_compared": metrics.get("not_compared") or {},
                "status": metrics.get("sources") or {},
                "revision": result["canonical_commit_sha"],
            }

        facts = await self._once(f"weekly:{run.id}:pack_facts", keep)
        return {"sources": len(facts["status"])}

    async def _pack_project(self, run, packed: dict):
        """The project the pack was committed to: the run's own for one committed before the
        working files had their own folder."""
        return await self.db.get_project(UUID(str(packed.get("project_id") or run.project_id)))

    async def _start_writer(self, run, *, attempt: int, record: dict | None = None) -> dict:
        saved = await self._saved_child(run.id, attempt)
        if saved:
            return {k: saved[k] for k in _IDS if k in saved}
        pinned = await self._receipt(run, "prepare")
        from tin_lite.run_service import (
            PrerequisiteError,
            WorkflowExecutorUnavailableError,
            WorkflowInputError,
            start_workflow_run,
        )

        definition = json.loads(
            await self.storage.read_canonical_artifact(
                repo_id="registry/workflows",
                commit_sha=run.definition_commit_sha,
                path=f"workflows/{wu.WRITER_KEY}.json",
            )
        )
        template = await self.db.get_registry_workflow(wu.WRITER_KEY)
        if template is None or template.executor != definition.get("executor"):
            raise ApplicationError(
                "The update's writer is not available in this release.", non_retryable=True
            )
        template = replace(template, definition=definition)
        try:
            child = await start_workflow_run(
                runtime=SimpleNamespace(
                    database=self.db, storage=self.storage, integrations=self.integrations
                ),
                settings=self.settings,
                workflow=template,
                project_id=run.project_id,
                started_by_clerk_user_id=run.started_by_clerk_user_id,
                start_idempotency_key=start_key(run.id, attempt),
                input_payload={
                    "parent_run_id": str(run.id),
                    "week_start": pinned["week_start"],
                    "client_name": pinned["client_name"],
                },
                definition_commit_sha=run.definition_commit_sha,
                input_schema=definition["input_schema"],
                trigger_source=run.trigger_source,
                trigger_client=run.trigger_client,
                started_by_oauth_client_id=run.started_by_oauth_client_id,
                _prepare_only=True,
                _billing_parent_run_id=run.id if getattr(self.db, "billing", None) else None,
            )
        except (
            PrerequisiteError,
            WorkflowExecutorUnavailableError,
            WorkflowInputError,
            LookupError,
        ) as exc:
            raise ApplicationError(
                f"The update's writer could not start: {exc}"[:500], non_retryable=True
            ) from None
        value = {
            "run_id": str(child.id),
            "executor": child.executor,
            "temporal_workflow_id": child.temporal_workflow_id,
            "attempt": attempt,
            **(record or {}),
        }
        result = await self._once(_saved_key(run.id, attempt), lambda conn: _value(value))
        return {k: result[k] for k in _IDS if k in result}

    async def _saved_child(self, run_id, attempt: int | None = None) -> dict | None:
        for number in reversed(intel_judge.ATTEMPTS) if attempt is None else (attempt,):
            receipt = await self.db.get_effect(_saved_key(run_id, number))
            if receipt and receipt.status == "completed":
                return receipt.result
        return None

    @activity.defn(name="weekly_update_writer_start")
    async def writer_start(self, run_id: str) -> dict:
        run = await self._active(run_id)
        await self._progress(run, "write", 3, "The writer is reading the week")
        return await self._start_writer(run, attempt=1)

    @activity.defn(name="weekly_update_writer_retry")
    async def writer_retry(self, argument: dict) -> dict:
        """Another writer when the latest attempt died on a temporary failure; {} otherwise."""
        run = await self._active(argument["run_id"])
        attempt = int(argument.get("attempt") or 2)
        if attempt not in intel_judge.ATTEMPTS[1:]:
            return {}
        saved = await self._saved_child(run.id, attempt)
        if saved:
            return {k: saved[k] for k in _IDS if k in saved}
        previous = await self._saved_child(run.id, attempt - 1)
        if not previous:
            return {}
        cause = await intel_judge.transient_cause(
            self.db, await self.db.get_run(UUID(previous["run_id"]))
        )
        if cause is None:
            return {}
        await self._progress(run, "write", 3, RETRY_NOTE)
        return await self._start_writer(
            run, attempt=attempt, record={"retry_of": previous["run_id"], "cause": cause}
        )

    @activity.defn(name="weekly_update_collect")
    async def collect(self, run_id: str) -> dict:
        """The writer's update, checked. A failed writer fails the run with its own reason; an
        update with nothing postable is kept with the reason and not posted."""
        run = await self._active(run_id)
        await self._progress(run, "check", 4, "Checking the update")
        saved = await self._saved_child(run.id)
        child = await self.db.get_run(UUID(saved["run_id"])) if saved else None
        if child is None or child.status.value != "succeeded":
            message = (child.error_message if child else None) or (
                "The writer didn't finish this week's update."
            )
            raise ApplicationError(
                message,
                {
                    "tin_failure": {
                        "kind": (child.error_kind if child else None) or "explained",
                        "message": message,
                        "action": child.error_action if child else None,
                    }
                },
                non_retryable=True,
            )
        pinned = await self._receipt(run, "prepare")
        packed = await self._receipt(run, "pack")
        project = await self.db.get_project(run.project_id)
        start = date.fromisoformat(pinned["week_start"])
        from tin_lite.product_urls import dashboard_url

        people = f"{dashboard_url(self.settings)}/leads?project={run.project_id}"
        people_url = people + "&person={person}"

        async def compute(conn) -> dict:
            # The thread's table comes from the pack as committed: people.json's top_leads.
            # What a line may link to comes from it too: links.json.
            home = await self._pack_project(run, packed)

            async def pack_file(name: str) -> dict:
                # A pack committed before the file existed has no path for it.
                if name not in packed["paths"]:
                    return {}
                raw = await self.storage.read_canonical_artifact_if_exists(
                    repo_id=home.state_repo_id,
                    commit_sha=packed["canonical_commit_sha"],
                    path=packed["paths"][name],
                )
                try:
                    read = json.loads(raw) if raw else None
                except ValueError:
                    read = None
                return read if isinstance(read, dict) else {}

            found = await pack_file("people.json")
            top = found.get("top_leads") or []
            document = (
                await working.writer_document(self.db, self.storage, child, project)
            ).decode("utf-8", "replace")
            try:
                update, notes = wu.read_update(
                    document,
                    client=pinned["client_name"],
                    start=start,
                    leads=top,
                    people_url=people_url,
                    links=await pack_file(linking.NAME),
                )
            except wu.UpdateUnusable as exc:
                rows, _ = wu.lead_rows(top, [], people_url=people_url)
                return {
                    "update": None,
                    "unusable": str(exc),
                    "document": document[:50_000],
                    "leads": rows,
                }
            if (total := found.get("leads_this_week") or 0) > len(top):
                notes.append(f"the table shows {len(top)} of the week's {total} leads")
            return {"update": update, "notes": notes}

        checked = await self._once(f"weekly:{run.id}:checked", compute)
        return {
            "highlights": len((checked.get("update") or {}).get("highlights") or []),
            "unusable": bool(checked.get("unusable")),
        }

    async def _commit_chart(self, run, project, path: str, content: bytes | None) -> dict:
        """chart.png in its own commit, once (Files' text publication can't hold an image);
        with no chart, a chart.png an earlier run left for the week is removed."""
        key = f"weekly:{run.id}:chart_file"
        async with self.db.effect_lock(key, KEY) as (conn, receipt):
            if receipt and receipt.status == "completed":
                return receipt.result or {}
            if receipt is None:
                await self.db.start_effect(conn, execution_key=key, operation=KEY)
            await self._active(run.id, conn=conn)
            repo = await self.storage.get_repo(project.state_repo_id)
            result: dict = {}
            async with self.db.project_state_lock(conn, project.id):
                for attempt in range(3):
                    head = await self.storage.head_sha(repo, project.canonical_branch)
                    there = await self.storage.read_canonical_artifact_if_exists(
                        repo_id=project.state_repo_id, commit_sha=head, path=path
                    )
                    # Already as wanted, for instance after a retry: nothing to commit.
                    if there == content:
                        result = {"canonical_commit_sha": head, "chart": content is not None}
                        break
                    if content is None:
                        change = ProjectFileMutation("delete", path)
                    else:
                        change = ProjectFileMutation("upsert", path, content)
                    try:
                        revision, _ = await self.storage.commit_project_changes(
                            repo_id=project.state_repo_id,
                            branch=project.canonical_branch,
                            expected_head_sha=head,
                            request_id=f"{key}:{attempt}",
                            message=f"{KEY} {run.id} chart [{key}]",
                            changes=(change,),
                        )
                    except ProjectStateChangedError:
                        # Someone else committed first; read the new head and try again.
                        if attempt == 2:
                            raise
                        continue
                    result = {"canonical_commit_sha": revision, "chart": content is not None}
                    break
            await self.db.complete_effect(conn, execution_key=key, result=result)
        return result

    @activity.defn(name="weekly_update_publish")
    async def publish(self, run_id: str) -> dict:
        """notes.md and update.json with the working files, then update.md and chart.json, then
        chart.png, in the client's project."""
        run = await self._active(run_id)
        await self._progress(run, "publish", 5, "Saving the update for review")
        pinned = await self._receipt(run, "prepare")
        facts = await self._receipt(run, "pack_facts")
        checked = await self._receipt(run, "checked")
        project = await self.db.get_project(run.project_id)
        start = date.fromisoformat(pinned["week_start"])
        numbers = {"series": facts["series"], "not_compared": facts.get("not_compared") or {}}
        panels = wu.chart_panels(numbers, pinned["config"]["chart"])
        update = checked.get("update") or wu.empty_update(
            pinned["client_name"], start, checked.get("leads")
        )
        record = {
            "week_start": start.isoformat(),
            "update": checked.get("update"),
            "notes": checked.get("notes") or [],
            "unusable": checked.get("unusable"),
            "sources": facts.get("status") or {},
        }
        folder = await working.working_folder(self.db, self.settings, run.id)
        notes = {
            "notes.md": wu.notes_document(
                update,
                notes=checked.get("notes") or [],
                sources=facts.get("status") or {},
                unusable=checked.get("unusable"),
                document=checked.get("document"),
            ),
            "update.json": json.dumps(record, ensure_ascii=False, indent=1, default=str) + "\n",
        }
        await self._commit(
            run,
            await working.project_of(self.db, folder),
            name="notes",
            documents=notes,
            paths={name: f"{folder['folder']}/{name}" for name in wu.NOTE_NAMES},
            limits=wu.LIMITS,
        )
        documents = {
            "update.md": wu.message(update),
            "chart.json": wu.chart_document(panels, start),
        }
        paths = wu.update_paths(start)
        published = await self._commit(
            run, project, name="publish", documents=documents, paths=paths, limits=wu.LIMITS
        )
        from tin_lite.weekly_update_chart import render

        chart_path = f"{wu.folder(start)}/{wu.CHART_NAME}"
        png = render(panels, start) if panels else None
        image = await self._commit_chart(run, project, chart_path, png)

        async def keep(conn) -> dict:
            # The same receipts give the same documents and image, so a retry keeps the same
            # digests; at approval they tell an edit apart.
            return {
                "revision": image["canonical_commit_sha"] or published["canonical_commit_sha"],
                "paths": {**published["paths"], "chart.png": chart_path},
                "chart": bool(image.get("chart")),
                "update_sha256": _digest(documents["update.md"].encode()),
                "chart_json_sha256": _digest(documents["chart.json"].encode()),
                "chart_png_sha256": _digest(png) if png else None,
                "header": update["header"],
            }

        files = await self._once(f"weekly:{run.id}:review_files", keep)
        return {"chart": files["chart"], "revision": files["revision"]}

    async def _on_the_team(self, people) -> bool:
        """Whether every one of `people` is a member of the Tin team's project."""
        team = getattr(self.settings, "work_team_project_id", None)
        if team is None or not people or None in people:
            return False
        for person in people:
            if not await self.db.has_project_access(project_id=team, clerk_user_id=person):
                return False
        return True

    async def _set_by(self, run) -> set[str | None]:
        """Who is behind a run that posts on its own: its starter, and whoever saved the
        workflow or changed its channel or its posting."""
        people = {run.started_by_clerk_user_id}
        if run.project_workflow_id:
            saved = await self.db.get_project_workflow(
                run.project_workflow_id, include_archived=True
            )
            people.add(saved.created_by_clerk_user_id if saved else None)
            rows = await self.db.pool.fetch(
                """SELECT DISTINCT details->>'actor_clerk_user_id' AS person
                   FROM activity_events
                   WHERE project_id = $1 AND event_type = 'workflow_settings_updated'
                     AND details->>'project_workflow_id' = $2
                     AND details->'changed_fields' ?| array['team channel', 'posting']""",
                run.project_id,
                str(run.project_workflow_id),
            )
            people |= {row["person"] for row in rows}
        return people

    async def _posting(self, run, checked: dict, pinned: dict) -> dict:
        """Whether this update posts without an approval, decided once: `automatic`, or `held`
        with why one set to post on its own waits after all."""

        async def compute(conn) -> dict:
            if (run.input or {}).get("posting") != wu.AUTOMATIC:
                return {"automatic": False}
            if checked.get("unusable"):
                return {"automatic": False, "held": "the writer's update couldn't be read"}
            via_team = any(d.get("via_team") for d in pinned.get("destinations") or [])
            if via_team and not await self._on_the_team(await self._set_by(run)):
                return {
                    "automatic": False,
                    "held": "someone outside the Tin team saved its settings, and it posts in "
                    "the team's Slack",
                }
            return {"automatic": True}

        return await self._once(f"weekly:{run.id}:posting", compute)

    @activity.defn(name="weekly_update_request_review")
    async def request_review(self, run_id: str) -> dict:
        """Wait in Decisions, or say the update posts on its own (`automatic`)."""
        run = await self._active(run_id)
        files = await self._receipt(run, "review_files")
        checked = await self._receipt(run, "checked")
        pinned = await self._receipt(run, "prepare")
        project = await self.db.get_project(run.project_id)
        path = files["paths"]["update.md"]
        folder = path.rsplit("/", 1)[0]
        posting = await self._posting(run, checked, pinned)
        if posting["automatic"]:
            await self._progress(run, "review", 6, "Ready to post")
            await self.db.pool.execute(
                "UPDATE workflow_runs SET review_required = false WHERE id = $1 "
                "AND review_requested_at IS NULL AND review_decision IS NULL",
                run.id,
            )
            return {"automatic": True}
        await self._progress(run, "review", 6, "Waiting for your approval")
        # The card shows the first sentence: what the update holds and where approving posts
        # it. How to change it follows for anyone reading the whole explanation (MCP).
        if checked.get("unusable"):
            line = "The writer's update couldn't be read, so update.md has only its headings."
        else:
            line = wu.card_line(
                checked.get("update") or {},
                pinned.get("destinations") or [],
                chart=bool(files.get("chart")),
            )
            if posting.get("held"):
                line = f"Tin didn't post this on its own because {posting['held']}. {line}"
        unreadable = (
            f" The writer's update couldn't be read ({checked['unusable']}): write it in "
            "update.md first, or discard."
            if checked.get("unusable")
            else ""
        )
        required = await self.db.request_human_review(
            run_id=run.id,
            canonical_commit_sha=files["revision"],
            artifact_ref=f"code.storage://{project.state_repo_id}@{files['revision']}/{path}",
            artifact_path=path,
            artifact_title=files["header"],
            summary=f"{files['header']} is ready to review. Nothing is posted until you approve.",
            explanation=(
                f"{line} {files['header']}: the message is update.md and the image chart.png, in "
                f"{folder}/. Change them in Files, by hand or with your coding agent, then "
                "approve: Tin posts them as they are then, and draws chart.png again if "
                "chart.json changed. Unanswered for "
                f"{wu.REVIEW_DAYS} days, nothing is posted.{unreadable}"
            ),
        )
        if not required:
            raise ApplicationError(
                "The weekly update must wait for approval before it posts.", non_retryable=True
            )
        return {"automatic": False}

    @activity.defn(name="weekly_update_expire")
    async def expire(self, run_id: str) -> bool:
        """Nobody decided in time: the Decision closes and nothing is posted."""
        run = await self.db.get_run(UUID(run_id))
        if run is None or run.executor != KEY:
            return True
        files = await self.db.get_effect(f"weekly:{run.id}:review_files")
        header = ((files.result or {}) if files else {}).get("header") or "This week's update"
        return await self.db.expire_review(
            run_id=run.id,
            executor=KEY,
            event_type="weekly_update_expired",
            execution_key=f"weekly:{run.id}:expired",
            summary=f"{header} was not approved within {wu.REVIEW_DAYS} days; nothing was posted.",
        )

    async def _approved_files(self, run, project, files: dict) -> dict:
        """What Tin will post: update.md and the chart as they are in Files now, for whoever
        approved them there. An update that posts on its own has nobody to read an edit, so it
        posts only what Tin saved."""
        if run.review_required:
            repo = await self.storage.get_repo(project.state_repo_id)
            head = await self.storage.head_sha(repo, project.canonical_branch)
        else:
            head = files["revision"]

        async def read(path: str) -> bytes | None:
            return await self.storage.read_canonical_artifact_if_exists(
                repo_id=project.state_repo_id, commit_sha=head, path=path
            )

        def refuse(why: str):
            raise ApplicationError(
                why,
                {"tin_failure": {"kind": "explained", "message": why}},
                non_retryable=True,
            )

        text = await read(files["paths"]["update.md"])
        if text is None:
            refuse("update.md is no longer in Files, so nothing was posted.")
        try:
            wu.read_message(text.decode("utf-8"))
        except (UnicodeDecodeError, wu.MessageUnusable) as exc:
            refuse(f"{exc}; nothing was posted. Fix update.md and run the update again.")
        chart_json = await read(files["paths"]["chart.json"])
        png = None
        source = "none"
        panels: list = []
        if chart_json is not None and _digest(chart_json) != files["chart_json_sha256"]:
            from tin_lite.weekly_update_chart import render

            try:
                panels = wu.chart_from_document(chart_json)
            except wu.ChartUnusable as exc:
                refuse(f"{exc}; nothing was posted.")
            png = render(panels) if panels else None
            source = "redrawn from chart.json" if panels else "none"
        else:
            png = await read(files["paths"]["chart.png"])
            if png is not None:
                from tin_lite.project_media import validate_media

                try:
                    validate_media(files["paths"]["chart.png"], png, "image/png")
                except ValueError as exc:
                    refuse(f"chart.png can't be posted ({exc}); nothing was posted.")
                if len(png) > wu.CHART_MAX_BYTES:
                    refuse("chart.png is over 5 MB; nothing was posted.")
                source = "chart.png"
                if chart_json is not None:
                    try:
                        panels = wu.chart_from_document(chart_json)
                    except wu.ChartUnusable:
                        panels = []
        edited = (
            _digest(text) != files.get("update_sha256")
            or source == "redrawn from chart.json"
            or (_digest(png) if png else None) != files.get("chart_png_sha256")
        )
        if edited and not run.review_required:
            refuse("Someone changed the update while Tin was saving it, so nothing was posted.")
        return {
            "revision": head,
            "message": text.decode("utf-8"),
            "png": png,
            "chart_source": source,
            "alt": wu.chart_alt(panels) if panels else "This week's numbers",
            "edited": edited,
        }

    @activity.defn(name="weekly_update_record_approval")
    async def record_approval(self, run_id: str) -> dict:
        """Record the approval, if this update waited for one, then keep exactly what Tin will
        post (`_approved_files`)."""
        run = await self._active(run_id, waiting=True)
        if run.review_required:
            await self.db.record_human_review(
                run_id=run.id, decision="approved", summary="You approved the weekly update."
            )
        files = await self._receipt(run, "review_files")
        project = await self.db.get_project(run.project_id)

        async def snapshot(conn) -> dict:
            found = await self._approved_files(run, project, files)
            url = None
            if found["png"]:
                from tin_lite import blog_announce

                # Served from Tin for Slack's image block (Tin's Slack app can't upload files).
                kept = await blog_announce.keep(
                    self.db.pool,
                    run_id=run.id,
                    project_id=run.project_id,
                    shots=[("weekly-chart-approved.png", found["png"])],
                )
                base = self.settings.switchboard_public_url.rstrip("/")
                url = f"{base}/api/procedure-screenshots/{kept[0][1]}.png"
            return {
                "revision": found["revision"],
                "message": found["message"],
                "chart_url": url,
                "chart_source": found["chart_source"],
                "alt": found["alt"],
                "edited": found["edited"],
            }

        approved = await self._once(f"weekly:{run.id}:approved", snapshot)
        return {"chart": bool(approved["chart_url"]), "edited": approved["edited"]}

    async def _team_poster(self, run) -> UUID | None:
        """The Tin team's project, when the person who approved this run is a member of it, or,
        for an update that posts on its own, everyone who set it up is; a client's own member
        never reaches the team's Slack."""
        people = {run.reviewed_by_clerk_user_id} if run.review_required else await self._set_by(run)
        if not await self._on_the_team(people):
            return None
        return self.settings.work_team_project_id

    @activity.defn(name="weekly_update_post")
    async def post(self, run_id: str) -> dict:
        """The update in each channel the saved workflow names, then in its thread the
        work done and the leads table. Recorded before Slack is called; never fails the
        run."""
        run = await self._active(run_id)
        pinned = await self._receipt(run, "prepare")
        approved = await self._receipt(run, "approved")
        team = await self._team_poster(run)
        # A team channel posts through the Tin team's Slack: only on a Tin team member's word.
        channels = [
            d
            for d in pinned.get("destinations") or []
            if d.get("channel_id") and (team is not None or not d.get("via_team"))
        ]
        if not channels:
            await self._progress(run, "post", 7, "No Slack channel is set for the update")
            return {"outcome": "no_destination"}
        top, replies = wu.slack_messages(
            approved["message"], chart_url=approved.get("chart_url"), chart_alt=approved["alt"]
        )
        await self._progress(run, "post", 7, "Posting the update in Slack")
        await intel_slack.recover(self.db)
        outcomes = []
        for channel in channels:
            channel_id = channel["channel_id"]
            poster = team if channel.get("via_team") else run.project_id
            outcome = await intel_slack.send(
                self.db,
                self.integrations.slack,
                poster_project_id=poster,
                project_id=run.project_id,
                key=f"weekly:{run.id}:top",
                channel_id=channel_id,
                body=top,
            )
            if replies and outcome in {"sent", "already"}:
                ts = await intel_slack.message_ts(
                    self.db, key=f"weekly:{run.id}:top", channel_id=channel_id
                )
                for name, body in replies if ts else ():
                    # "thread" keeps the work done's key from before the table existed.
                    outcome = await intel_slack.send(
                        self.db,
                        self.integrations.slack,
                        poster_project_id=poster,
                        project_id=run.project_id,
                        key=f"weekly:{run.id}:{name}",
                        channel_id=channel_id,
                        body=body,
                        thread_ts=ts,
                    )
                    if outcome not in {"sent", "already"}:
                        break
            outcomes.append(outcome)
        worst = next((o for o in ("failed", "unknown") if o in outcomes), outcomes[0])
        intel_slack.retry_refused(worst)
        return {"outcome": worst}

    @activity.defn(name="weekly_update_finish")
    async def finish(self, run_id: str) -> None:
        """The run succeeds with update.md as its artifact and says where it posted, once."""
        run = await self._active(run_id)
        files = await self._receipt(run, "review_files")
        approved = await self._receipt(run, "approved")
        project = await self.db.get_project(run.project_id)
        path = files["paths"]["update.md"]
        sha = files["revision"]
        channels = (await self._receipt(run, "prepare")).get("destinations") or []
        taken = {
            row["channel_id"]
            for row in await self.db.pool.fetch(
                "SELECT channel_id FROM intel_slack_posts WHERE post_key = $1 AND status = 'sent'",
                f"weekly:{run.id}:top",
            )
        }

        def names(posted: bool) -> str:
            return ", ".join(
                d.get("channel_name") or d.get("channel_id") or ""
                for d in channels
                if (d.get("channel_id") in taken) is posted
            )

        parts = []
        if run.review_required:
            parts.append(f"approved{' with edits' if approved.get('edited') else ''}")
        if names(True):
            parts.append(f"posted to {names(True)}")
        if names(False):
            parts.append(f"not confirmed in {names(False)}")
        if not channels:
            parts.append("not posted, no Slack channel is set")
        summary = f"{files['header']}: {' and '.join(parts)}"

        key = f"weekly:{run.id}:projection"
        async with self.db.effect_lock(key, KEY) as (conn, saved):
            if saved and saved.status == "completed":
                return
            if saved is None:
                await self.db.start_effect(conn, execution_key=key, operation=KEY)
            await self.db._complete_readonly_report_projection(
                conn,
                execution_key=key,
                run_id=run.id,
                canonical_commit_sha=sha,
                artifact_path=path,
                artifact_ref=f"code.storage://{project.state_repo_id}@{sha}/{path}",
                summary=summary[:300],
                workflow_key=KEY,
            )

    @activity.defn(name="weekly_update_failure")
    async def failure(self, argument: str | dict) -> None:
        run_id, passed = split_failure_input(argument)
        run = await self.db.get_run(UUID(str(run_id)))
        if not run or run.executor != KEY:
            return
        await self.db.project_failure(run_id=run.id, **failure_projection(passed, FALLBACK))


async def _value(value: dict) -> dict:
    return value


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def activities_of(instance: WeeklyUpdateActivities) -> list:
    return [
        instance.prepare,
        instance.gather,
        instance.writer_start,
        instance.writer_retry,
        instance.collect,
        instance.publish,
        instance.request_review,
        instance.expire,
        instance.record_approval,
        instance.post,
        instance.finish,
        instance.failure,
    ]
