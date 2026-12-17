"""Activities for `organic.ai_visibility` (ai_visibility_run.py has the why).

Every outside effect has its receipt: each DataForSEO request is bought once (the AI answers
ledger), each model answer and each judge call is asked once under its own key, and the week and
the summary are written once. Answers, verdicts and the panel stay on receipts in Postgres;
Temporal sees the run ID, engine keys, takes and counts.

Each model call holds one database connection while it waits (its receipt lock and its usage
receipt), so the run takes the process's model-call slots that rating people uses
(people_rating.model_slot: half the pool), across all its activities.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from temporalio import activity
from temporalio.exceptions import ApplicationError

from tin_lite import ai_visibility_run as av
from tin_lite import grounding_links, model_logs
from tin_lite.ai_answers_activities import read_result, save_request
from tin_lite.ai_visibility import AIVisibilityStore, summarize
from tin_lite.failures import failure_projection, split_failure_input
from tin_lite.model_providers import (
    LocatedSearchRequest,
    MessageRole,
    ModelMessage,
    ModelProviderError,
    ModelRequest,
    model_failure_reason,
)
from tin_lite.model_usage import model_usage_scope
from tin_lite.organic_audit_publication import publish_artifacts
from tin_lite.people_rating import model_slot as _slot
from tin_lite.workflow_inputs import WorkflowInputError

logger = logging.getLogger(__name__)
KEY = av.KEY
STEPS = 4
FALLBACK = "Tin couldn't finish measuring AI visibility. Starting it again picks up where it left."


def _heartbeat(detail) -> None:
    if activity.in_activity():
        activity.heartbeat(detail)


@contextlib.asynccontextmanager
async def _beating(detail: dict):
    async def beat() -> None:
        while True:
            _heartbeat(detail)
            await asyncio.sleep(20)

    task = asyncio.create_task(beat())
    try:
        yield
    finally:
        task.cancel()


def answer_key(run_id, engine: str, question: str, take: int) -> str:
    return f"{run_id}:ai_visibility:answer:{engine}:{question}:t{take}"


class AIVisibilityRunActivities:
    def __init__(self, *, database, storage, router):
        self.db, self.storage, self.router = database, storage, router

    # ---- shared ------------------------------------------------------------------------------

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

    async def _saved(self, key: str) -> dict | None:
        receipt = await self.db.get_effect(key)
        return (receipt.result or {}) if receipt and receipt.status == "completed" else None

    async def _keep(self, key: str, value: dict) -> dict:
        async with self.db.effect_lock(key, KEY) as (conn, saved):
            if saved and saved.status == "completed":
                return saved.result or {}
            if saved is None:
                await self.db.start_effect(conn, execution_key=key, operation=KEY)
            await self.db.complete_effect(conn, execution_key=key, result=value)
        return value

    async def _pinned(self, run) -> tuple[av.Panel, dict]:
        saved = await self._saved(f"{run.id}:ai_visibility:panel")
        if saved is None:
            raise ApplicationError("The run's panel wasn't kept.", non_retryable=True)
        return av.parse_panel(saved["panel"]), saved

    # ---- 1. the panel ------------------------------------------------------------------------

    @activity.defn(name="ai_visibility_prepare")
    async def prepare(self, run_id: str) -> dict:
        """Pin the project's panel and save each take's DataForSEO request. A scheduled run whose
        project was measured fewer than `every_weeks` weeks ago returns `skip` and buys nothing."""

        run = await self._active(run_id)
        await self.db.mark_run_running(run.id)
        key = f"{run.id}:ai_visibility:panel"
        saved = await self._saved(key)
        if saved is not None:
            return {"verdict": saved["verdict"], "questions": saved.get("questions", 0)}
        every = int((run.input or {}).get("every_weeks") or av.DEFAULT_EVERY_WEEKS)
        weeks = await AIVisibilityStore(self.db).weeks(run.project_id)
        last = weeks[-1]["week_start"] if weeks else None
        today = datetime.now(UTC).date()
        if run.trigger_source == "schedule" and not av.due(last, today, every):
            return await self._skip(run, key, last, every)
        project = await self.db.get_project(run.project_id)
        repo = await self.storage.get_repo(project.state_repo_id)
        revision = await self.storage.head_sha(repo, project.canonical_branch)
        raw = (
            await self.storage.read_canonical_artifact_if_exists(
                repo_id=project.state_repo_id, commit_sha=revision, path=av.PANEL_PATH
            )
            if revision
            else None
        )
        if not raw:
            raise WorkflowInputError(
                f"Add {av.PANEL_PATH} to this project's files: the buyer questions to ask."
            )
        try:
            panel = av.parse_panel(raw)
        except ValueError as exc:
            raise WorkflowInputError(str(exc)) from None
        await self._progress(
            run, "panel", 1, f"Asking {len(panel.prompts)} questions on {len(av.ENGINES)} engines"
        )
        for take in range(1, av.TAKES + 1):
            await save_request(
                self.db, run_id=run.id, stage=av.dfs_stage(take), inputs=av.dfs_request(panel)
            )
        kept = await self._keep(
            key,
            {
                "verdict": "measure",
                "panel": panel.model_dump_json(),
                "revision": revision,
                "questions": len(panel.prompts),
                "collected_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "every_weeks": every,
            },
        )
        return {"verdict": kept["verdict"], "questions": kept.get("questions", 0)}

    async def _skip(self, run, key: str, last: str, every: int) -> dict:
        upcoming = av.next_due(last, every).isoformat()
        line = (
            f"Skipped: the week of {last} is the latest measured; the next measurement is due "
            f"the week of {upcoming} (every {every} weeks)."
        )
        kept = await self._keep(key, {"verdict": "skip", "line": line, "questions": 0})
        return {"verdict": kept["verdict"], "questions": 0}

    # ---- 2. the model engines ----------------------------------------------------------------

    @activity.defn(name="ai_visibility_ask")
    async def ask(self, control: dict) -> dict:
        """Ask every question once on one model engine, for one take. Returns counts only; a
        failed answer is kept as failed, never retried past its receipt."""

        run = await self._active(control["run_id"])
        engine, take = control["engine"], int(control["take"])
        route = av.ROUTES.get(engine)
        if route is None or not 1 <= take <= av.TAKES:
            raise ApplicationError("Unknown engine or take.", non_retryable=True)
        panel, _saved = await self._pinned(run)
        await self._progress(
            run, "answers", 2, f"Asking {av.ENGINE_LABELS[engine][0]} (take {take})"
        )
        if self.router is None or route.provider not in self.router.configured_providers:
            # Not configured here: every answer fails with that reason, and the rest go on.
            outcomes = [
                await self._keep(
                    answer_key(run.id, engine, p.id, take),
                    {
                        **av.model_answer("", None, None),
                        "status": "failed",
                        "reason": "route_unavailable",
                    },
                )
                for p in panel.prompts
            ]
        else:
            # Questions wait for a model-call slot, sometimes for an hour: beat all the while.
            async with _beating({"engine": engine, "take": take}):
                outcomes = await asyncio.gather(
                    *(self._answer(run, panel, engine, prompt, take) for prompt in panel.prompts)
                )
        return {
            "answered": sum(o["status"] == "answered" for o in outcomes),
            "failed": sum(o["status"] == "failed" for o in outcomes),
        }

    async def _answer(self, run, panel: av.Panel, engine: str, prompt, take: int) -> dict:
        key = answer_key(run.id, engine, prompt.id, take)
        saved = await self._saved(key)
        if saved is not None:
            return saved
        route = av.ROUTES[engine]
        request = LocatedSearchRequest(
            messages=(ModelMessage(role=MessageRole.USER, content=prompt.text),),
            max_output_tokens=av.ANSWER_MAX_TOKENS,
            reasoning_effort=(
                av.ANSWER_EFFORT
                if "reasoning_effort" in {c.value for c in route.capabilities}
                else None
            ),
            web_search_calls=av.ANSWER_SEARCHES,
            country=panel.config.market,
        )
        step = f"ai_visibility:{engine}:{prompt.id}:t{take}"
        result = failure = None
        async with _slot(), self.db.effect_lock(key, KEY) as (conn, receipt):
            if receipt and receipt.status == "completed":
                return receipt.result or {}
            if receipt is not None:
                # An earlier attempt was sent and its answer never came back: not bought again.
                answer = {
                    **av.model_answer("", None, None),
                    "status": "failed",
                    "reason": "unconfirmed_previous_request",
                }
            else:
                await self.db.start_effect(conn, execution_key=key, operation=KEY)
                try:
                    with model_usage_scope(run_id=run.id, step=step, conn=conn):
                        async with asyncio.timeout(av.ANSWER_SECONDS + 30):
                            result = await self.router.generate(
                                route.key, request, timeout_seconds=av.ANSWER_SECONDS
                            )
                    grounding = result.grounding
                    links = grounding_links.links_in(grounding)
                    if links:
                        found = await grounding_links.resolve(links)
                        grounding = grounding_links.replaced(grounding, found)
                    answer = av.model_answer(result.text, grounding, result.model)
                except (ModelProviderError, TimeoutError, ValueError, LookupError) as error:
                    failure = error
                    answer = {
                        **av.model_answer("", None, None),
                        "status": "failed",
                        "reason": model_failure_reason(error),
                    }
            await self.db.complete_effect(conn, execution_key=key, result=answer)
        if result is not None or failure is not None:
            await model_logs.record(
                self.db,
                project_id=run.project_id,
                run_id=run.id,
                step=step,
                route=route.key,
                request=request,
                result=result,
                error=failure,
            )
        return answer

    # ---- 3. the judge ------------------------------------------------------------------------

    async def _answers(self, run, panel: av.Panel) -> dict[tuple[str, str, int], dict]:
        """Every answer of the run, by (engine, question, take)."""
        found: dict[tuple[str, str, int], dict] = {}
        dfs_key = {engine: setup for setup, engine in av.DFS_ENGINES.items()}
        for take in range(1, av.TAKES + 1):
            result = await read_result(self.db, run_id=run.id, stage=av.dfs_stage(take)) or {}
            for row in result.get("rows") or []:
                setup = dfs_key.get(row.get("engine"))
                index = row.get("prompt_index")
                if setup is None or not isinstance(index, int) or index >= len(panel.prompts):
                    continue
                found[(setup, panel.prompts[index].id, take)] = av.dfs_answer(row)
            for setup in av.DFS_ENGINES:
                for prompt in panel.prompts:
                    # A take whose DataForSEO stage never finished: its answers failed.
                    found.setdefault(
                        (setup, prompt.id, take),
                        {
                            **av.model_answer("", None, None),
                            "status": "failed",
                            "reason": "not_measured",
                        },
                    )
            for engine in av.ROUTES:
                for prompt in panel.prompts:
                    saved = await self._saved(answer_key(run.id, engine, prompt.id, take))
                    found[(engine, prompt.id, take)] = saved or {
                        **av.model_answer("", None, None),
                        "status": "failed",
                        "reason": "not_asked",
                    }
        return found

    @activity.defn(name="ai_visibility_judge")
    async def judge(self, run_id: str) -> dict:
        """One Gemini call per question over all its answers, asked again once for the answers
        it left out; what is still uncovered falls back to a name match."""

        run = await self._active(run_id)
        panel, _saved = await self._pinned(run)
        answers = await self._answers(run, panel)
        await self._progress(run, "judge", 3, f"Judging {len(answers)} answers")
        async with _beating({"step": "judge"}):
            outcomes = await asyncio.gather(
                *(self._judge_question(run, panel, prompt, answers) for prompt in panel.prompts)
            )
        return {
            "judged": sum(o["judged"] for o in outcomes),
            "name_matched": sum(o["name_matched"] for o in outcomes),
        }

    async def _judge_question(self, run, panel: av.Panel, prompt, answers) -> dict:
        key = f"{run.id}:ai_visibility:verdicts:{prompt.id}"
        saved = await self._saved(key)
        if saved is not None:
            return {"judged": saved["judged"], "name_matched": saved["name_matched"]}
        mine = [
            (slot, answer)
            for slot, answer in sorted(answers.items())
            if slot[1] == prompt.id and answer["status"] == "answered"
        ]
        ids = {f"a{i + 1}": item for i, item in enumerate(mine)}
        verdicts: dict[str, dict] = {}
        for attempt in ("first", "again"):
            missing = [answer_id for answer_id in ids if answer_id not in verdicts]
            if not missing:
                break
            output = await self._ask_judge(
                run,
                panel,
                step=f"ai_visibility:judge:{prompt.id}:{attempt}",
                content=av.judge_input(
                    prompt.text, [(answer_id, ids[answer_id][1]) for answer_id in missing]
                ),
            )
            verdicts.update(av.check_verdicts(output, set(missing), panel.brand.name))
        by_slot = {}
        for answer_id, (slot, answer) in ids.items():
            by_slot[slot] = verdicts.get(answer_id) or av.fallback_verdict(answer, panel)
        kept = await self._keep(
            key,
            {
                "verdicts": [
                    {"engine": e, "question": q, "take": t, **v} for (e, q, t), v in by_slot.items()
                ],
                "judged": sum(v["by"] == "judge" for v in by_slot.values()),
                "name_matched": sum(v["by"] == "name_match" for v in by_slot.values()),
            },
        )
        return {"judged": kept["judged"], "name_matched": kept["name_matched"]}

    async def _ask_judge(self, run, panel: av.Panel, *, step: str, content: str) -> Any:
        """One judge call under its receipt: its parsed answer, or None when it can't be used or
        an earlier attempt's answer never came."""
        key = f"{run.id}:ai_visibility:judge-call:{step}"
        if self.router is None or av.JUDGE_ROUTE.provider not in self.router.configured_providers:
            return None
        request = ModelRequest(
            system=av.judge_instructions(panel),
            messages=(ModelMessage(role=MessageRole.USER, content=content),),
            output_schema=av.judge_schema(),
            output_schema_name="ai_visibility_verdicts",
            reasoning_effort=av.JUDGE_EFFORT,
            max_output_tokens=av.JUDGE_MAX_TOKENS,
        )
        result = failure = output = None
        async with _slot(), self.db.effect_lock(key, KEY) as (conn, saved):
            if saved and saved.status == "completed":
                return (saved.result or {}).get("output")
            if saved:
                return None
            await self.db.start_effect(conn, execution_key=key, operation=KEY)
            try:
                with model_usage_scope(run_id=run.id, step=step, conn=conn):
                    async with asyncio.timeout(av.JUDGE_SECONDS + 30):
                        result = await self.router.generate(
                            av.JUDGE_ROUTE.key, request, timeout_seconds=av.JUDGE_SECONDS
                        )
                output = result.parsed
            except (ModelProviderError, TimeoutError, ValueError) as error:
                logger.warning("AI visibility judge %s failed for run %s: %s", step, run.id, error)
                failure = error
            await self.db.complete_effect(conn, execution_key=key, result={"output": output})
        await model_logs.record(
            self.db,
            project_id=run.project_id,
            run_id=run.id,
            step=step,
            route=av.JUDGE_ROUTE.key,
            request=request,
            result=result,
            error=failure,
        )
        return output

    # ---- 4. the week -------------------------------------------------------------------------

    @activity.defn(name="ai_visibility_publish")
    async def publish(self, run_id: str) -> dict:
        """Store the week on the AI Visibility page, then the summary in Files; or, for a
        skipped run, only its line."""

        run_key = str(UUID(str(run_id)))
        if await self._saved(f"{run_key}:ai_visibility:projection") is not None:
            # A retry after the run finished (its acknowledgement was lost): the same answer.
            files = await self._saved(f"{run_key}:ai_visibility:files") or {}
            return files.get("facts") or {}
        run = await self._active(run_id)
        decided = await self._saved(f"{run.id}:ai_visibility:panel")
        if decided is None:
            raise ApplicationError("The run's panel wasn't kept.", non_retryable=True)
        project = await self.db.get_project(run.project_id)
        if decided["verdict"] == "skip":
            day = datetime.now(UTC).date().isoformat()
            document = f"# AI visibility, {day}\n\n{decided['line']}\n"
            await self._finish(
                run,
                project,
                f"{av.RUNS_DIR}/{day}-skipped.md",
                document,
                decided["line"][:300],
                {"skipped": True},
            )
            return {"skipped": True}
        panel = av.parse_panel(decided["panel"])
        await self._progress(run, "week", 4, "Storing the week")
        week_key = f"{run.id}:ai_visibility:week"
        stored = await self._saved(week_key)
        if stored is None:
            answers = await self._answers(run, panel)
            verdicts: dict[tuple[str, str, int], dict] = {}
            for prompt in panel.prompts:
                saved = await self._saved(f"{run.id}:ai_visibility:verdicts:{prompt.id}") or {}
                for item in saved.get("verdicts") or []:
                    verdicts[(item["engine"], item["question"], int(item["take"]))] = item
            report = av.build_report(
                panel, collected_at=decided["collected_at"], answers=answers, verdicts=verdicts
            )
            totals = av.counts(answers, verdicts)
            if not report.answers:
                raise ApplicationError(
                    "No engine answered any question, so there is no week to store.",
                    non_retryable=True,
                )
            weeks_before = [
                w
                for w in await AIVisibilityStore(self.db).weeks(run.project_id)
                if w["week_start"] < report.week_start.isoformat()
            ]
            await AIVisibilityStore(self.db).save(run.project_id, report)
            score = summarize(report)
            stored = await self._keep(
                week_key,
                {
                    "week_start": report.week_start.isoformat(),
                    "score": score,
                    "previous": weeks_before[-1] if weeks_before else None,
                    "totals": totals,
                },
            )
        score, totals = stored["score"], stored["totals"]
        week = stored["week_start"]
        document = av.summary_document(
            panel,
            week,
            totals,
            score,
            stored.get("previous"),
            run_id=run.id,
            revision=decided.get("revision") or "",
        )
        line = av.summary_line(panel, score, week)
        await self._finish(
            run,
            project,
            f"{av.RUNS_DIR}/{week}.md",
            document,
            line,
            {"week_start": week, "answers": totals["answers"], "failed": totals["failed"]},
        )
        return {"week_start": week, "answers": totals["answers"], "failed": totals["failed"]}

    async def _finish(self, run, project, path: str, document: str, summary: str, facts) -> None:
        key = f"{run.id}:ai_visibility:files"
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
                        paths={"summary.md": path},
                        limits={"summary.md": 64_000},
                        message=f"{KEY} {run.id} [{key}]",
                        intent=(receipt.result or {}).get("publication") if receipt else None,
                        save_intent=save_intent,
                        validate_active=validate_active,
                        replaceable=frozenset({path}),
                    )
                publication = {
                    "canonical_commit_sha": revision,
                    "path": path,
                    "summary": summary,
                    "facts": facts,
                    "at": datetime.now(UTC).isoformat(),
                }
                await self.db.complete_effect(conn, execution_key=key, result=publication)
        projection = f"{run.id}:ai_visibility:projection"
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

    @activity.defn(name="ai_visibility_failure")
    async def failure(self, argument: str | dict) -> None:
        run_id, passed = split_failure_input(argument)
        run = await self.db.get_run(UUID(str(run_id)))
        if not run or run.executor != KEY:
            return
        await self.db.project_failure(run_id=run.id, **failure_projection(passed, FALLBACK))


def activities_of(instance: AIVisibilityRunActivities) -> list:
    return [
        instance.prepare,
        instance.ask,
        instance.judge,
        instance.publish,
        instance.failure,
    ]
