"""Activities for `people.rate`: rate the project's unrated people, then list them."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from temporalio import activity
from temporalio.exceptions import ApplicationError

from tin_lite import lead_phones, people_icp, people_rate, people_rating
from tin_lite.failures import failure_projection, split_failure_input
from tin_lite.organic_audit_publication import publish_artifacts

KEY = people_rate.KEY
STEPS = 3
# How long one phones step looks numbers up, inside its activity's twenty minutes.
PHONE_SECONDS = 12 * 60
FALLBACK = "Tin couldn't finish rating your people. Starting it again continues where it stopped."


def _heartbeat(detail) -> None:
    if activity.in_activity():
        activity.heartbeat(detail)


class PeopleRateActivities:
    def __init__(self, *, database, storage, router, delegate=None):
        self.db, self.storage, self.router = database, storage, router
        self.delegate = delegate

    async def _active(self, run_id, *, conn=None):
        run = await self.db.get_run(UUID(str(run_id)), conn=conn)
        if not run or run.executor != KEY or run.status.value not in {"pending", "running"}:
            raise ApplicationError("This rating run is no longer active.", non_retryable=True)
        return run

    async def _progress(self, run, step: str, current: int, summary: str) -> None:
        await self.db.project_run_progress(
            run_id=run.id, mode="steps", step=step, current=current, total=STEPS, summary=summary
        )
        _heartbeat({"step": step})

    @activity.defn(name="people_rate_score")
    async def score(self, run_id: str) -> dict:
        """Rate everyone unrated who did something, up to the run's guard. Returns counts."""

        run = await self._active(run_id)
        await self.db.mark_run_running(run.id)
        available = people_rating.available(self.router)
        project = await self.db.get_project(run.project_id)
        icp = await people_icp.read_icp(self.storage, project)
        has_icp = bool(icp.get("profiles"))
        counts = {"rated": 0, "left": 0, "available": available, "has_icp": has_icp, "held": ""}
        if not (available and has_icp):
            return counts
        # Runaway guards, as Tin pays: one run at a time, and a day's ratings per project.
        async with self.db.pool.acquire() as conn:
            others = await conn.fetchval(
                """SELECT count(*) FROM workflow_runs
                   WHERE project_id = $1 AND executor = $2 AND id <> $3
                     AND status IN ('pending', 'running') AND created_at < $4""",
                run.project_id,
                KEY,
                run.id,
                run.created_at,
            )
            today = await conn.fetchval(
                """SELECT count(*) FROM record_values v
                   JOIN workflow_runs w ON w.id::text = v.set_by
                   WHERE w.project_id = $1 AND w.executor = $2 AND v.field = 'fit_score'
                     AND v.set_by_kind = 'run' AND v.set_at > now() - interval '1 day'""",
                run.project_id,
                KEY,
            )
        if others:
            return {**counts, "held": "running"}
        if today >= people_rate.RATED_PER_DAY:
            return {**counts, "held": "daily"}
        await self._progress(run, "rate", 1, "Rating your people against your ICP")
        tag, again = people_rate.tag_of(run.input), people_rate.again_of(run.input)
        definition = people_rating.definition_for(icp)
        before = await settled(self.db.pool, run.id)
        counts["rated"] = await people_rating.rate_unrated(
            self.db,
            self.router,
            run,
            text=await people_rating.icp_text(self.storage, project, icp),
            profiles=icp["profiles"],
            definition=definition,
            operation=KEY,
            step="people_rate",
            tag=tag,
            again=again,
            heartbeat=_heartbeat,
        )
        async with self.db.pool.acquire() as conn:
            left = await people_icp.unscored(
                conn,
                run.project_id,
                definition,
                limit=people_icp.MAX_SCORED,
                tag=tag,
                again=again,
            )
        counts["left"] = len(left)
        # Whom this round gave a current rating; a round that settles nobody ends the run.
        counts["settled"] = await settled(self.db.pool, run.id) - before
        return counts

    @activity.defn(name="people_rate_phones")
    async def phones(self, run_id: str) -> dict:
        """Phone numbers for the project's good and strong leads who have none yet (lead_phones),
        for up to PHONE_SECONDS. Returns counts."""

        run = await self._active(run_id)
        if people_rate.tag_of(run.input):
            # A tagged list is rated for a campaign; its numbers aren't wanted, nor paid for.
            return {"looked_up": 0, "found": 0, "left": 0, "held": False, "later": 0}
        await self._progress(run, "phones", 2, "Finding phone numbers for your best leads")
        return await lead_phones.look_up_wanted(
            self.db,
            self.delegate,
            run.project_id,
            run_id=run.id,
            seconds=PHONE_SECONDS,
            heartbeat=_heartbeat,
        )

    @activity.defn(name="people_rate_publish")
    async def publish(self, control: dict) -> None:
        """people/ratings.md and the run's one line."""

        run = await self._active(control["run_id"])
        await self._progress(run, "publish", 3, "Listing whom Tin rated")
        project = await self.db.get_project(run.project_id)
        key = f"{run.id}:people_rate:files"
        async with self.db.effect_lock(key, KEY) as (conn, receipt):
            if receipt and receipt.status == "completed":
                publication = receipt.result
            else:
                if receipt is None:
                    await self.db.start_effect(conn, execution_key=key, operation=KEY)
                people = await rated_by(conn, run.project_id, run.id)
                tag = people_rate.tag_of(run.input)
                good = sum(1 for person in people if (person.get("fit") or 0) >= people_icp.GOOD)
                by_hand = people_rate.crossed(await rated_by_hand(conn, run.project_id))
                summary = people_rate.summary(
                    rated=len(people),
                    good=good,
                    left=int(control.get("left") or 0),
                    available=bool(control.get("available")),
                    has_icp=bool(control.get("has_icp")),
                    held=str(control.get("held") or ""),
                    phones=int(control.get("phones") or 0),
                    tag=tag,
                    crossed=len(by_hand),
                )
                document = people_rate.report(
                    people,
                    rated=len(people),
                    left=int(control.get("left") or 0),
                    tag=tag,
                    by_hand=by_hand,
                )
                async with self.db.project_state_lock(conn, project.id):

                    async def save_intent(value):
                        await self.db.save_publication_intent(conn, execution_key=key, intent=value)

                    async def validate_active():
                        await self._active(run.id, conn=conn)

                    revision = await publish_artifacts(
                        storage=self.storage,
                        repo_id=project.state_repo_id,
                        branch=project.canonical_branch,
                        documents={people_rate.PATH: document.encode()},
                        paths=people_rate.PATHS,
                        limits=people_rate.LIMITS,
                        message=f"{KEY} {run.id} [{key}]",
                        intent=(receipt.result or {}).get("publication") if receipt else None,
                        save_intent=save_intent,
                        validate_active=validate_active,
                        # Tin's own list: each run replaces the last one.
                        replaceable=frozenset(people_rate.PATHS.values()),
                    )
                publication = {
                    "canonical_commit_sha": revision,
                    "summary": summary,
                    "at": datetime.now(UTC).isoformat(),
                }
                await self.db.complete_effect(conn, execution_key=key, result=publication)
        projection = f"{run.id}:people_rate:projection"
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
                artifact_path=people_rate.PATH,
                artifact_ref=f"code.storage://{project.state_repo_id}@{sha}/{people_rate.PATH}",
                summary=publication["summary"],
                workflow_key=KEY,
            )

    @activity.defn(name="people_rate_failure")
    async def failure(self, argument: str | dict) -> None:
        run_id, passed = split_failure_input(argument)
        run = await self.db.get_run(UUID(str(run_id)))
        if not run or run.executor != KEY:
            return
        await self.db.project_failure(run_id=run.id, **failure_projection(passed, FALLBACK))


async def settled(pool, run_id: UUID) -> int:
    """How many people this run has given a rating it won't retry: an answer, not a failure."""

    return await pool.fetchval(
        """SELECT count(*) FROM record_values
           WHERE field = 'fit_score' AND set_by_kind = 'run' AND set_by = $1
             AND definition <> ''""",
        str(run_id),
    )


_LISTED = """
    SELECT r.id, f.value_number AS fit, f.reason,
        (SELECT value_text FROM record_values WHERE record_id = r.id AND field = 'name') AS name,
        (SELECT value_text FROM record_values WHERE record_id = r.id AND field = 'headline')
            AS headline,
        (SELECT value_number FROM record_values WHERE record_id = r.id
         AND field = 'intent_score') AS intent,
        old.value_number AS by_hand
    FROM record_values f JOIN records r ON r.id = f.record_id
    LEFT JOIN record_values old ON old.record_id = r.id AND old.field = 'icp_fit'
     AND old.set_by_kind = 'member'
    WHERE r.project_id = $1 AND r.merged_into IS NULL AND f.field = 'fit_score'
      AND f.set_by_kind = 'run'"""


def _people(rows) -> list[dict]:
    return [
        {
            **dict(row),
            **{
                key: int(row[key]) if row[key] is not None else None
                for key in ("fit", "intent", "by_hand")
            },
        }
        for row in rows
    ]


async def rated_by(conn, project_id: UUID, run_id: UUID) -> list[dict]:
    """The people this run rated, best fit first."""

    return _people(
        await conn.fetch(
            f"{_LISTED} AND f.set_by = $2 ORDER BY f.value_number DESC NULLS LAST, name",
            project_id,
            str(run_id),
        )
    )


async def rated_by_hand(conn, project_id: UUID) -> list[dict]:
    """People a member had rated from 1 to 4 whom a run rated on the new scale in the last
    month, whichever run did: `by_hand` is what the member had set."""

    return _people(
        await conn.fetch(
            f"""{_LISTED} AND old.value_number IS NOT NULL
                AND f.set_at > now() - interval '30 days'
                ORDER BY f.value_number DESC NULLS LAST, name""",
            project_id,
        )
    )
