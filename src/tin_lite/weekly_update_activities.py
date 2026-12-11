"""Activities for `client.weekly_update`: the week read, written, checked, published, posted.

Temporal history holds the run ID, the week's Monday and the writer's identifiers. Each step is
safe to repeat:

- prepare pins the week, the config and the client's name once (`weekly:<run>:prepare`);
- gather reads every source (weekly_update_pack) and commits the pack once
  (`weekly:<run>:pack`), keeping the chart's numbers on that receipt;
- the writer starts once per attempt, and once more after a temporary provider failure
  (intel_judge's rules);
- collect reads the writer's document and checks it (weekly_update.read_update) once;
- publish keeps the chart image and commits update.md and update.json once
  (`weekly:<run>:publish`);
- each Slack post is recorded before Slack is called (intel_slack.send), the thread reply
  under the top message's own `ts`.

Failing well: a source missing is a line in the pack; the writer failing fails the run with its
own reason; an update Tin can't post (no highlights) is published with the reason and not
posted; Slack never fails the run.
"""

from __future__ import annotations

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
from tin_lite.failures import failure_projection, split_failure_input
from tin_lite.intel_steps import beating, heartbeat
from tin_lite.organic_audit_publication import publish_artifacts
from tin_lite.weekly_update_pack import PackReader, zone

logger = logging.getLogger(__name__)

KEY = wu.KEY
STEPS = 6
FALLBACK = "Tin couldn't finish this week's update. Next Monday's run tries again."
INACTIVE = "This weekly update's run is no longer active."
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

    async def _active(self, run_id, *, conn=None):
        run = await self.db.get_run(UUID(str(run_id)), conn=conn)
        if not run or run.executor != KEY or run.status.value not in {"pending", "running"}:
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
        """One commit of the run's documents under `weekly:<run>:<name>`, once; the documents
        are kept on the receipt first, so a retry publishes exactly what it meant to."""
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
            result = {"canonical_commit_sha": revision, "paths": paths}
            await self.db.complete_effect(conn, execution_key=key, result=result)
        return result

    # Steps.

    @activity.defn(name="weekly_update_prepare")
    async def prepare(self, run_id: str) -> dict:
        """Pin the week, the config and the client's name."""
        run = await self._active(run_id)
        await self.db.mark_run_running(run.id)
        await self._progress(run, "prepare", 1, "Pinning the week")
        project = await self.db.get_project(run.project_id)

        async def compute(conn) -> dict:
            created = run.created_at or datetime.now(UTC)
            today = created.astimezone(zone(project.timezone)).date()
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
                "post": inputs.get("post", True) is not False,
                "destinations": [
                    {"channel_id": d.get("channel_id"), "channel_name": d.get("channel_name")}
                    for d in run.summary_destinations or ()
                    if d.get("provider_key") == "messaging.slack"
                ],
            }

        pinned = await self._once(f"weekly:{run.id}:prepare", compute)
        return {"week_start": pinned["week_start"]}

    @activity.defn(name="weekly_update_gather")
    async def gather(self, run_id: str) -> dict:
        """Read every source and commit the pack beside the week's update, once."""
        run = await self._active(run_id)
        await self._progress(run, "gather", 2, "Reading the week")
        pinned = await self._receipt(run, "prepare")
        kept = await self.db.get_effect(f"weekly:{run.id}:pack_facts")
        if kept and kept.status == "completed":
            return {"sources": len((kept.result or {}).get("status") or {})}
        project = await self.db.get_project(run.project_id)
        start = date.fromisoformat(pinned["week_start"])
        published = await self.db.get_effect(f"weekly:{run.id}:pack")
        if published and published.status == "completed":
            result = published.result or {}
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
                project,
                name="pack",
                documents=files,
                paths={name: wu.pack_path(start, name) for name in files},
                limits={name: 500_000 for name in files},
            )
        # The chart's numbers come from the pack as committed, so a retry draws the same chart.
        metrics = json.loads(
            await self.storage.read_canonical_artifact(
                repo_id=project.state_repo_id,
                commit_sha=result["canonical_commit_sha"],
                path=result["paths"]["metrics.json"],
            )
        )

        async def keep(conn) -> dict:
            return {
                "series": metrics.get("series") or {},
                "status": metrics.get("sources") or {},
                "revision": result["canonical_commit_sha"],
            }

        facts = await self._once(f"weekly:{run.id}:pack_facts", keep)
        return {"sources": len(facts["status"])}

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
        project = await self.db.get_project(run.project_id)

        async def compute(conn) -> dict:
            document = ""
            if child.artifact_path and child.canonical_commit_sha:
                document = (
                    await self.storage.read_canonical_artifact(
                        repo_id=project.state_repo_id,
                        commit_sha=child.canonical_commit_sha,
                        path=child.artifact_path,
                    )
                ).decode("utf-8", "replace")
            try:
                update, notes = wu.read_update(
                    document,
                    client=pinned["client_name"],
                    start=date.fromisoformat(pinned["week_start"]),
                )
            except wu.UpdateUnusable as exc:
                return {"update": None, "unusable": str(exc), "document": document[:50_000]}
            return {"update": update, "notes": notes}

        checked = await self._once(f"weekly:{run.id}:checked", compute)
        return {
            "highlights": len((checked.get("update") or {}).get("highlights") or []),
            "unusable": bool(checked.get("unusable")),
        }

    @activity.defn(name="weekly_update_publish")
    async def publish(self, run_id: str) -> dict:
        """The chart image kept for Slack, then update.md and update.json in one commit."""
        run = await self._active(run_id)
        await self._progress(run, "publish", 5, "Publishing the update")
        pinned = await self._receipt(run, "prepare")
        facts = await self._receipt(run, "pack_facts")
        checked = await self._receipt(run, "checked")
        project = await self.db.get_project(run.project_id)
        start = date.fromisoformat(pinned["week_start"])
        panels = wu.chart_panels(
            {"series": facts["series"]},
            pinned["config"]["chart"],
            pinned["config"]["small_base"],
        )

        async def chart(conn) -> dict:
            shown = [
                {
                    "metric": p.metric,
                    "title": p.title,
                    "value": p.value,
                    "line": p.line,
                    "bars": list(p.bars),
                }
                for p in panels
            ]
            if not panels:
                return {"url": None, "panels": []}
            from tin_lite import blog_announce
            from tin_lite.weekly_update_chart import render

            # Served from Tin for Slack's image block (Tin's Slack app can't upload files),
            # kept blog_announce.KEEP_DAYS; Files keep the numbers in update.json.
            kept = await blog_announce.keep(
                self.db.pool,
                run_id=run.id,
                project_id=run.project_id,
                shots=[("weekly-chart.png", render(panels, start))],
            )
            base = self.settings.switchboard_public_url.rstrip("/")
            return {"url": f"{base}/api/procedure-screenshots/{kept[0][1]}.png", "panels": shown}

        image = await self._once(f"weekly:{run.id}:chart", chart)
        update = checked.get("update")
        paths = wu.update_paths(start)
        if update:
            text = wu.markdown(
                update,
                chart=image.get("url"),
                notes=checked.get("notes") or [],
                sources=facts.get("status") or {},
            )
        else:
            text = (
                f"# {wu.header(pinned['client_name'], start)}\n\nNot posted: "
                f"{checked.get('unusable')}.\n\n## What the writer wrote\n\n"
                f"{checked.get('document') or '(nothing)'}\n"
            )
        record = {
            "week_start": start.isoformat(),
            "update": update,
            "chart": image,
            "notes": checked.get("notes") or [],
            "unusable": checked.get("unusable"),
            "sources": facts.get("status") or {},
        }
        result = await self._commit(
            run,
            project,
            name="publish",
            documents={
                "update.md": text,
                "update.json": json.dumps(record, ensure_ascii=False, indent=1, default=str) + "\n",
            },
            paths=paths,
            limits=wu.LIMITS,
        )
        return {"chart": bool(image.get("url")), "revision": result["canonical_commit_sha"]}

    @activity.defn(name="weekly_update_post")
    async def post(self, run_id: str) -> dict:
        """The update in each channel the saved workflow names, then the work done in its
        thread. Recorded before Slack is called; never fails the run."""
        run = await self._active(run_id)
        pinned = await self._receipt(run, "prepare")
        checked = await self._receipt(run, "checked")
        update = checked.get("update")
        if not pinned.get("post"):
            return {"outcome": "off"}
        if not update:
            return {"outcome": "not_postable"}
        channels = [d for d in pinned.get("destinations") or [] if d.get("channel_id")]
        if not channels:
            await self._progress(run, "post", 6, "No Slack channel is set for the update")
            return {"outcome": "no_destination"}
        image = await self._receipt(run, "chart")
        panels = [wu.Panel(**{**p, "bars": tuple(p["bars"])}) for p in image.get("panels") or []]
        alt = wu.chart_alt(panels)
        top, thread = wu.slack_messages(update, chart_url=image.get("url"), chart_alt=alt)
        await self._progress(run, "post", 6, "Posting the update in Slack")
        await intel_slack.recover(self.db)
        outcomes = []
        for channel in channels:
            channel_id = channel["channel_id"]
            outcome = await intel_slack.send(
                self.db,
                self.integrations.slack,
                poster_project_id=run.project_id,
                project_id=run.project_id,
                key=f"weekly:{run.id}:top",
                channel_id=channel_id,
                body=top,
            )
            if thread is not None and outcome in {"sent", "already"}:
                ts = await intel_slack.message_ts(
                    self.db, key=f"weekly:{run.id}:top", channel_id=channel_id
                )
                if ts:
                    outcome = await intel_slack.send(
                        self.db,
                        self.integrations.slack,
                        poster_project_id=run.project_id,
                        project_id=run.project_id,
                        key=f"weekly:{run.id}:thread",
                        channel_id=channel_id,
                        body=thread,
                        thread_ts=ts,
                    )
            outcomes.append(outcome)
        worst = next((o for o in ("failed", "unknown") if o in outcomes), outcomes[0])
        intel_slack.retry_refused(worst)
        return {"outcome": worst}

    @activity.defn(name="weekly_update_finish")
    async def finish(self, run_id: str) -> None:
        """The run succeeds with update.md as its artifact, once."""
        run = await self._active(run_id)
        published = await self._receipt(run, "publish")
        checked = await self._receipt(run, "checked")
        project = await self.db.get_project(run.project_id)
        path = published["paths"]["update.md"]
        sha = published["canonical_commit_sha"]
        update = checked.get("update")
        summary = update["header"] if update else f"Not posted: {checked.get('unusable')}"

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


def activities_of(instance: WeeklyUpdateActivities) -> list:
    return [
        instance.prepare,
        instance.gather,
        instance.writer_start,
        instance.writer_retry,
        instance.collect,
        instance.publish,
        instance.post,
        instance.finish,
        instance.failure,
    ]
