"""The model step that rates People against the ICP file, for every run that rates them.

A LinkedIn read rates whom its `rating` input says (RATING): by default the people that run
read, or nobody, or also everyone in People without a current rating; an RB2B visitor's run
rates that one person, and people.rate works through the rest. Each person is one model call
(people_icp's prompt over everything people_signals knows of them, web search on), kept in an
effect receipt before any value is written: a call that can't be confirmed isn't bought again,
and an answer that came but can't be used is kept as such under the ICP definition, so it isn't
bought again either. A check on the answer never fails the run that paid for it.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import logging
import weakref
from collections.abc import Callable
from uuid import UUID

from tin_lite import grounding_links, model_logs, people_icp, people_signals, people_triggers
from tin_lite import people_records as records
from tin_lite.model_providers import (
    MessageRole,
    ModelMessage,
    ModelOutputTruncated,
    ModelProviderError,
    WebSearchRequest,
)
from tin_lite.model_usage import model_usage_scope

logger = logging.getLogger(__name__)


# Whom a LinkedIn read (profile viewers, engagers) rates against the ICP.
RATING_CHOICES = ("newcomers", "none", "backlog")
RATING: dict = {
    "type": "string",
    "enum": list(RATING_CHOICES),
    "default": "newcomers",
    "title": "Rate people against your ICP",
    "description": (
        "newcomers: only the people this run read who aren't rated yet. none: nobody; the list "
        "keeps earlier ratings. backlog: also everyone else in Leads not rated yet, up to 14 "
        "minutes a run."
    ),
    "x-tin-ui": {"advanced": True},
}


def rating_of(run) -> str:
    """The run's `rating` input. A workflow saved before the input existed gives its runs none:
    they keep rating the backlog, as they always did. New saves get the default, newcomers."""

    chosen = (getattr(run, "input", None) or {}).get("rating")
    return chosen if chosen in RATING_CHOICES else "backlog"


async def read_by(conn, run_id: UUID) -> list[UUID]:
    """The people a run read: everyone it recorded something for, as they are now (merged)."""

    rows = await conn.fetch(
        """SELECT DISTINCT COALESCE(r.merged_into, r.id) AS id FROM records r
           WHERE r.source_run_id = $1
              OR r.id IN (SELECT e.record_id FROM record_events e WHERE e.run_id = $1)""",
        run_id,
    )
    return [row["id"] for row in rows]


def available(router) -> bool:
    """Whether this deployment can rate: the rating model's provider has a key."""

    return router is not None and people_icp.ROUTE.provider in router.configured_providers


def definition_for(icp: dict) -> str:
    """The ICP definition under the current scorer; ratings made before carry an older one."""

    return icp["definition"].rsplit(":v", 1)[0] + f":v{people_icp.SCORER}"


async def icp_text(storage, project, icp: dict) -> str:
    raw = await storage.read_canonical_artifact_if_exists(
        repo_id=project.state_repo_id, commit_sha=icp["revision"], path=icp["path"]
    )
    return (raw or b"")[: people_icp.ICP_BYTES].decode("utf-8", "replace")


# Model calls a process makes at once, each holding a connection for minutes: half the pool
# (db_pool_max, 10), leaving the rest to the web server and everything else.
MODEL_SLOTS = 5
_slots: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def model_slot() -> asyncio.Semaphore:
    """The running loop's model-call slots (one semaphore per event loop)."""

    loop = asyncio.get_running_loop()
    slots = _slots.get(loop)
    if slots is None:
        slots = _slots[loop] = asyncio.Semaphore(MODEL_SLOTS)
    return slots


async def answer(db, router, run, person, *, text, profiles, definition, operation, step):
    """The model's answer for one person ({id, about, known}), or None when no call answered
    or an earlier call can't be confirmed.

    A call that fails, most often because the model searched past its deadline, is asked once
    more with fewer searches and less reasoning, so it can finish in time. A person neither
    call answers keeps no current rating, so a later run tries them again."""

    digest = hashlib.sha256(f"{definition}:{person['id']}".encode()).hexdigest()[:24]
    asked = {
        "db": db,
        "router": router,
        "run": run,
        "person": person,
        "text": text,
        "profiles": profiles,
        "operation": operation,
    }
    output, failed = await _ask(
        **asked,
        key=f"{run.id}:{step}:rate:{digest}",
        usage=f"{step}:icp:{digest}",
        searches=people_icp.SEARCHES,
        reasoning=people_icp.REASONING,
        seconds=people_icp.MODEL_SECONDS,
    )
    if not failed:
        return output
    output, _ = await _ask(
        **asked,
        key=f"{run.id}:{step}:rate:{digest}:again",
        usage=f"{step}:icp:{digest}:again",
        searches=people_icp.RETRY_SEARCHES,
        reasoning=people_icp.RETRY_REASONING,
        seconds=people_icp.RETRY_SECONDS,
    )
    return output


async def _ask(
    *, db, router, run, person, text, profiles, operation, key, usage, searches, reasoning, seconds
) -> tuple[object, bool]:
    """One receipted call: its output, and whether it failed (no usable answer came back). A
    call whose receipt was started but never settled is uncertain: no output, not failed, so
    it isn't bought again."""

    # A call holds a database connection to its end (its receipt and usage record): a slot
    # first, so model calls never take the pool the web server needs.
    request = WebSearchRequest(
        system=people_icp.instructions(profiles),
        messages=(
            ModelMessage(
                role=MessageRole.USER, content=people_icp.person_input(text, person["known"])
            ),
        ),
        output_schema=people_icp.schema(profiles),
        output_schema_name="icp_rating",
        max_output_tokens=people_icp.MAX_OUTPUT_TOKENS,
        reasoning_effort=reasoning,
        web_search_calls=searches,
    )
    async with model_slot(), db.effect_lock(key, operation) as (conn, saved):
        if saved and saved.status == "completed":
            output = (saved.result or {}).get("output")
            return output, output is None
        if saved:
            return None, False
        await db.start_effect(conn, execution_key=key, operation=operation)
        output, result, failure = None, None, None
        try:
            with model_usage_scope(run_id=run.id, step=usage, conn=conn):
                async with asyncio.timeout(seconds + 15):
                    result = await router.generate(
                        people_icp.ROUTE.key, request, timeout_seconds=seconds
                    )
            result = await resolved(result)
            output = result.parsed
        except (ModelProviderError, ModelOutputTruncated, TimeoutError) as error:
            # A check on model output never fails the run that paid for it.
            logger.warning("ICP rating failed for run %s: %s", run.id, type(error))
            failure = error
        await db.complete_effect(conn, execution_key=key, result={"output": output})
    await model_logs.record(
        db,
        project_id=run.project_id,
        run_id=run.id,
        step=usage,
        route=people_icp.ROUTE.key,
        request=request,
        result=result,
        error=failure,
    )
    return output, output is None


async def resolved(result):
    """The result with Google's grounding redirect links, in its answer and its grounding,
    replaced by the pages' own addresses where Google says where they point."""

    links = grounding_links.links_in([result.parsed, getattr(result, "grounding", None)])
    if not links or not dataclasses.is_dataclass(result):
        return result
    found = await grounding_links.resolve(links)
    return dataclasses.replace(
        result,
        parsed=grounding_links.replaced(result.parsed, found),
        grounding=grounding_links.replaced(result.grounding, found),
    )


async def rate(db, router, run, person, *, text, profiles, definition, operation, step) -> None:
    """Rate one person ({id, about}, from people_icp.unscored) and write their icp, fit and
    any news about their company that counts towards intent."""

    async with db.pool.acquire() as conn:
        # A company Tin can read from their headline or email first: filled after the rating, it
        # would look like a new job and have them rated again.
        await records.fill_company(
            conn, run.project_id, person["id"], set_by=records.COMPANY_WRITER
        )
        about = await people_icp.about(conn, person["id"])
        known = await people_signals.everything(conn, run.project_id, person["id"])
    if known is None:
        return  # forgotten or merged since
    person = {**person, "about": about, "known": known}
    output = await answer(
        db,
        router,
        run,
        person,
        text=text,
        profiles=profiles,
        definition=definition,
        operation=operation,
        step=step,
    )
    values = people_icp.values(output, profiles, about=about) if output is not None else None
    # An answer that came but can't be used is kept as such under this definition, so it isn't
    # bought again; a call that didn't answer leaves them for a later run.
    current = output is not None
    async with db.pool.acquire() as conn:
        if not current and await conn.fetchval(
            "SELECT value_number IS NOT NULL FROM record_values WHERE record_id = $1 "
            "AND field = $2",
            person["id"],
            people_icp.FIT,
        ):
            return  # the fit they have stands until a call answers
        try:
            async with conn.transaction():
                # The monthly company-news job's lines stay next to the rater's.
                written = await people_triggers.keep_job_lines(
                    conn,
                    person["id"],
                    values or people_icp.unscored_values(about),
                    today=people_triggers.today_utc(),
                )
                await records.set_values(
                    conn,
                    run.project_id,
                    person["id"],
                    written,
                    set_by_kind="run",
                    set_by=str(run.id),
                    definition=definition if current else "",
                    refresh=current,
                )
        except records.RecordError as error:
            # The founder forgot this person while the model rated them.
            if error.code != "record_gone":
                raise


async def rate_unrated(
    db,
    router,
    run,
    *,
    text: str,
    profiles: list[str],
    definition: str,
    operation: str,
    step: str,
    only: UUID | None = None,
    among: list[UUID] | None = None,
    tag: str | None = None,
    again: bool = False,
    heartbeat: Callable[[dict], None] = lambda detail: None,
) -> int:
    """Rate everyone (or `only` that person, those `among`, or those tagged `tag`) without a
    current rating, a few at once, until nobody is left, the run's guard is reached or its time
    is up. `again` also rates whoever was rated against other words of the ICP file. Returns
    how many it tried.

    A new person starts as soon as one finishes, so one slow rating doesn't hold up the rest."""

    tried: list[UUID] = []
    loop = asyncio.get_running_loop()
    stop = loop.time() + people_icp.SCORE_SECONDS
    running: set[asyncio.Task] = set()
    failed: BaseException | None = None
    exhausted = False

    async def beat() -> None:
        # A rating that searches can take minutes; the heartbeat says the activity lives.
        while True:
            heartbeat({"rated": len(tried)})
            await asyncio.sleep(30)

    beating = asyncio.create_task(beat())
    try:
        while True:
            room = min(people_icp.PARALLEL - len(running), people_icp.MAX_SCORED - len(tried))
            if room > 0 and not (exhausted or failed) and loop.time() < stop:
                async with db.pool.acquire() as conn:
                    batch = await people_icp.unscored(
                        conn,
                        run.project_id,
                        definition,
                        limit=room,
                        skip=tried,
                        only=only,
                        among=among,
                        tag=tag,
                        again=again,
                    )
                exhausted = len(batch) < room
                tried += [person["id"] for person in batch]
                running |= {
                    asyncio.create_task(
                        rate(
                            db,
                            router,
                            run,
                            person,
                            text=text,
                            profiles=profiles,
                            definition=definition,
                            operation=operation,
                            step=step,
                        )
                    )
                    for person in batch
                }
            if not running:
                break
            done, running = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                # Ratings already under way finish (they're paid for); nothing new starts.
                if task.exception() is not None and failed is None:
                    failed = task.exception()
    finally:
        beating.cancel()
    if failed is not None:
        raise failed
    heartbeat({"rated": len(tried)})
    return len(tried)
