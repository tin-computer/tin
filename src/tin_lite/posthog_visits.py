"""Every visit of a person, read from the project's PostHog, and the engagement they add up to.

RB2B names a person once, on one page. Their PostHog session carries the ids PostHog knows them
by, and with those Tin reads the rest: each session of theirs in the last 90 days becomes one
`visited` event with its pages, time open, activity in the recording, place and device
(rb2b.numbers), so a person RB2B named twice may have fifteen visits here.

One session is one event. A session Tin already keeps is found by its `session_id` (or, for a
visit kept before sessions were, by its recording's link or RB2B's time inside the session) and
its numbers are brought up to date in place; a session nobody kept is added under
`posthog:<session id>`, so reading again adds nothing. A visit RB2B saw that PostHog has no
session for stays as RB2B left it.

The ids are kept in `record_posthog`, off the timeline, so a daily refresh
(`refresh_project`) can read the same person again when they come back and RB2B doesn't fire.
After every read the person's `engagement` field is written from their events
(visit_engagement), with its parts as the reason.

All reads are bounded HogQL through the project's stored connection, a few per person. A query
PostHog refuses leaves what Tin already has: nothing here fails a run.
"""

# HogQL is built from ids quoted by rb2b._q and Tin's own constants; PostHog runs it read-only.
# ruff: noqa: S608

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from tin_lite import people_records as records
from tin_lite import rb2b, visit_engagement

logger = logging.getLogger(__name__)

SOURCE = "posthog"
# Who wrote the `engagement` field, as People names its writers.
WRITER = "people.engagement"
WINDOW_DAYS = visit_engagement.WINDOW_DAYS
SESSION = re.compile(r"[0-9A-Za-z-]{8,80}")
PERSON = re.compile(r"[0-9a-fA-F-]{32,40}")
# Runaway guards, each well above what a real person does: sessions read per person, sessions
# asked for in one events query (PostHog answers at most ROWS rows), ids kept per person and
# people read in one refresh.
SESSIONS_READ = 60
SESSIONS_PER_QUERY = 10
ROWS = 1000
IDS_KEPT = 20
ID_CHARS = 200
PEOPLE_PER_REFRESH = 200
REFRESH_SECONDS = 8 * 60
REFUSALS = 3
# A session that ended this close to the last read may have gone on, and its recording may not
# have been counted yet: it is read once more.
SETTLING = timedelta(hours=1)
# RB2B's time against the session's page views, as rb2b.WINDOW matched them.
BEFORE, AFTER = timedelta(seconds=120), timedelta(seconds=60)

Query = Callable[[str, str], Awaitable[list]]


# The queries.


def _in(values: list[str]) -> str:
    return ", ".join(rb2b._q(value) for value in values)


def clean_ids(person_ids: list[Any], distinct_ids: list[Any]) -> tuple[list[str], list[str]]:
    """The ids worth asking PostHog about: person ids that are UUIDs and distinct ids of a
    sane length, each once, at most IDS_KEPT of each."""

    people = [str(x) for x in person_ids if isinstance(x, str | UUID) and PERSON.fullmatch(str(x))]
    distinct = [x for x in distinct_ids if isinstance(x, str) and x.strip() and len(x) <= ID_CHARS]
    return list(dict.fromkeys(people))[:IDS_KEPT], list(dict.fromkeys(distinct))[:IDS_KEPT]


def ids_of(events: list[list[Any]]) -> tuple[list[str], list[str]]:
    """The person and distinct ids a session's events carry (rb2b.EVENT_COLUMNS)."""

    def column(n: int) -> list[Any]:
        return [event[n] for event in events if len(event) > n and event[n]]

    return clean_ids(column(rb2b.PERSON), column(rb2b.DISTINCT))


def sessions_query(person_ids: list[str], distinct_ids: list[str]) -> str:
    """The person's sessions with a page view in the last 90 days, newest first: id, first and
    last event."""

    who = []
    if person_ids:
        who.append(f"toString(person_id) IN ({_in(person_ids)})")
    if distinct_ids:
        who.append(f"distinct_id IN ({_in(distinct_ids)})")
    return f"""SELECT properties.$session_id, min(timestamp), max(timestamp)
            FROM events
            WHERE ({" OR ".join(who)})
              AND properties.$session_id IS NOT NULL
              AND timestamp >= now() - INTERVAL {WINDOW_DAYS} DAY
            GROUP BY properties.$session_id
            HAVING countIf(event = '$pageview') > 0
            ORDER BY min(timestamp) DESC
            LIMIT {SESSIONS_READ}"""


def events_query(session_ids: list[str]) -> str:
    """These sessions' page views and page leaves, session by session in order."""

    return f"""SELECT {rb2b.EVENT_COLUMNS}
            FROM events
            WHERE properties.$session_id IN ({_in(session_ids)})
              AND event IN ('$pageview', '$pageleave')
              AND timestamp >= now() - INTERVAL {WINDOW_DAYS + 1} DAY
            ORDER BY properties.$session_id, timestamp
            LIMIT {ROWS}"""


def by_session(rows: list[Any]) -> dict[str, list[list[Any]]]:
    """events_query's rows per session. When PostHog filled the answer to its limit, the last
    session may be cut short: it is left for the next read, unless it is the only one."""

    found: dict[str, list[list[Any]]] = {}
    for row in rows:
        if not isinstance(row, list) or len(row) <= rb2b.SESSION:
            continue
        session = row[rb2b.SESSION]
        if isinstance(session, str) and SESSION.fullmatch(session):
            found.setdefault(session, []).append(row)
    if len(rows) >= ROWS and len(found) > 1:
        found.pop(next(reversed(found)))
    return found


def sessions_from(rows: list[Any]) -> list[tuple[str, datetime, datetime]]:
    """sessions_query's rows as (id, start, end), leaving out what isn't one."""

    found = []
    for row in rows:
        if not isinstance(row, list) or len(row) < 3 or not isinstance(row[0], str):
            continue
        if not SESSION.fullmatch(row[0]):
            continue
        try:
            start, end = rb2b._time(row[1]), rb2b._time(row[2])
        except (TypeError, ValueError):
            continue
        found.append((row[0], start, max(start, end)))
    return found[:SESSIONS_READ]


# A session as a visit.


def event_key(session_id: str) -> str:
    return f"posthog:{session_id}"


def session_visit(
    session_id: str, events: list[list[Any]], replay: list[Any] | None, replay_base: str
) -> dict[str, Any] | None:
    """One session as People keeps a visit (rb2b.visit), from its events alone; None when it
    has no page view to show."""

    if not any(len(event) > 2 and event[1] == "$pageview" for event in events):
        return None
    first = next(event for event in events if event[1] == "$pageview")
    landing = first[10] if len(first) > 10 and isinstance(first[10], str) else None
    found = {"url": landing, "at": rb2b._time(first[0])}
    info = {"session_id": session_id, "events": events, "replay": replay, "others": []}
    return {**rb2b.visit(found, info, replay_base, by=""), "at": found["at"], "page": landing}


def detail_of(the_visit: dict[str, Any]) -> dict[str, Any]:
    """The `visited` event of a session only PostHog showed."""

    return {
        "tier": "lead",
        "summary": the_visit["summary"],
        "stopped_at": the_visit["stopped_at"],
        "action": "",
        **({"replay_url": the_visit["replay_url"]} if the_visit["replay_url"] else {}),
        "source": SOURCE,
        "page": (the_visit.get("page") or "")[:500],
        "pages": the_visit["pages"],
        "titles": the_visit["titles"],
        "stops": the_visit["stops"],
        "channel": the_visit["channel"],
        **measured(the_visit),
    }


def measured(the_visit: dict[str, Any]) -> dict[str, Any]:
    """What a matched visit adds to its event: the session and its numbers (rb2b.NUMBERS).
    Empty for a visit PostHog had no session for."""

    if not the_visit.get("session_id"):
        return {}
    return {
        "session_id": the_visit["session_id"],
        **{key: the_visit.get(key) for key in rb2b.NUMBERS},
    }


def _when(value: Any) -> datetime | None:
    try:
        return rb2b._time(value) if value else None
    except (TypeError, ValueError):
        return None


def kept_for(
    session: tuple[str, datetime, datetime], events: list[dict[str, Any]], taken: set[Any]
) -> dict[str, Any] | None:
    """The event Tin already keeps for this session, among the person's `visited` events
    ({id, at, detail}): the one with its id, else the one whose recording is this session,
    else a visit RB2B named with no session, at a time inside this one. An event stands for
    one session only (`taken`)."""

    session_id, start, end = session
    for event in events:
        if event["id"] not in taken and event["detail"].get("session_id") == session_id:
            return event
    for event in events:
        replay = event["detail"].get("replay_url")
        if (
            event["id"] not in taken
            and not event["detail"].get("session_id")
            and isinstance(replay, str)
            and replay.endswith("/" + session_id)
        ):
            return event
    for event in events:
        detail = event["detail"]
        if (
            event["id"] not in taken
            and not detail.get("session_id")
            and detail.get("source") == rb2b.SOURCE
            and event["at"] is not None
            and start - BEFORE <= event["at"] <= end + AFTER
        ):
            return event
    return None


def brought_up_to_date(detail: dict[str, Any], the_visit: dict[str, Any]) -> dict[str, Any]:
    """A kept event's detail with what PostHog says of its session now. A visit only PostHog
    showed is written again whole; one RB2B or another run wrote keeps its own words and takes
    the session, the pages with their times and the numbers. A number PostHog didn't give this
    time (its recording query refused) keeps the one already there."""

    fresh = detail_of(the_visit) if detail.get("source") == SOURCE else measured(the_visit)
    merged = {**detail, **{key: value for key, value in fresh.items() if value is not None}}
    for key, value in fresh.items():
        merged.setdefault(key, value)
    if the_visit["stops"]:
        merged["stops"] = the_visit["stops"]
    if the_visit["replay_url"] and not detail.get("replay_url"):
        merged["replay_url"] = the_visit["replay_url"]
    return merged


# Reading and keeping.


async def keep_ids(
    conn, project_id: UUID, record_id: UUID, person_ids: list[str], distinct_ids: list[str]
) -> bool:
    """Add these PostHog ids to the person's; False when there is nothing to keep or they
    are gone. The ids already kept stay first."""

    person_ids, distinct_ids = clean_ids(person_ids, distinct_ids)
    target = await records.current(conn, project_id, record_id)
    if target is None or not (person_ids or distinct_ids):
        return False
    row = await conn.fetchrow(
        "SELECT person_ids, distinct_ids FROM record_posthog WHERE record_id = $1", target
    )
    people = list(dict.fromkeys([*(row["person_ids"] if row else []), *person_ids]))[:IDS_KEPT]
    distinct = list(dict.fromkeys([*(row["distinct_ids"] if row else []), *distinct_ids]))
    await conn.execute(
        """INSERT INTO record_posthog (record_id, project_id, person_ids, distinct_ids)
           VALUES ($1, $2, $3, $4)
           ON CONFLICT (record_id) DO UPDATE
           SET person_ids = EXCLUDED.person_ids, distinct_ids = EXCLUDED.distinct_ids""",
        target,
        project_id,
        people,
        distinct[:IDS_KEPT],
    )
    return True


async def _visits_kept(conn, project_id: UUID, record_id: UUID) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """SELECT e.id, e.event_key, COALESCE(e.occurred_at, e.recorded_at) AS at, e.detail
           FROM record_events e JOIN records r ON r.id = e.record_id
           WHERE e.project_id = $1 AND e.kind = 'visited' AND (r.id = $2 OR r.merged_into = $2)
             AND COALESCE(e.occurred_at, e.recorded_at) > now() - make_interval(days => $3)
           ORDER BY 3 DESC""",
        project_id,
        record_id,
        WINDOW_DAYS + 10,
    )
    return [
        {
            "id": row["id"],
            "key": row["event_key"],
            "at": row["at"],
            "detail": json.loads(row["detail"])
            if isinstance(row["detail"], str)
            else dict(row["detail"]),
        }
        for row in rows
    ]


async def read_person(
    db,
    query: Query,
    project_id: UUID,
    record_id: UUID,
    *,
    replay_base: str,
    run_id: UUID | None = None,
    fresh: tuple[str, ...] = (),
    now: datetime | None = None,
) -> dict[str, int]:
    """Read every visit of one person from PostHog and keep each session as one event.

    `query(name, hogql)` answers a HogQL query's rows. `fresh` names sessions read a moment
    ago (the visit RB2B just named), which aren't read twice. Answers counts only: `sessions`
    PostHog has, `read`, `added` and `updated`, and `failed` queries. A refused query ends the
    read where it is; what was kept before stays."""

    now = now or datetime.now(UTC)
    counts = {"sessions": 0, "read": 0, "added": 0, "updated": 0, "failed": 0}
    async with db.pool.acquire() as conn:
        target = await records.current(conn, project_id, record_id)
        row = target and await conn.fetchrow(
            "SELECT person_ids, distinct_ids, read_at FROM record_posthog WHERE record_id = $1",
            target,
        )
    if not row:
        return counts
    person_ids, distinct_ids = clean_ids(row["person_ids"], row["distinct_ids"])
    if not (person_ids or distinct_ids):
        return counts
    try:
        sessions = sessions_from(await query("sessions", sessions_query(person_ids, distinct_ids)))
    except Exception as error:  # noqa: BLE001 - PostHog refusing leaves what Tin already has
        logger.warning("PostHog didn't list a person's sessions: %s", type(error).__name__)
        return {**counts, "failed": 1}
    counts["sessions"] = len(sessions)
    async with db.pool.acquire() as conn:
        kept = await _visits_kept(conn, project_id, target)
    taken: set[Any] = set()
    wanted: dict[str, dict[str, Any] | None] = {}
    settled = row["read_at"] - SETTLING if row["read_at"] else None
    for session in sessions:
        event = kept_for(session, kept, taken)
        if event is not None:
            taken.add(event["id"])
        if session[0] in fresh:
            continue
        measured_before = event is not None and "open_seconds" in event["detail"]
        if measured_before and settled is not None and session[2] < settled:
            continue
        wanted[session[0]] = event
    events: dict[str, list[list[Any]]] = {}
    ids = list(wanted)
    for at in range(0, len(ids), SESSIONS_PER_QUERY):
        try:
            rows = await query(
                f"events {at // SESSIONS_PER_QUERY + 1}",
                events_query(ids[at : at + SESSIONS_PER_QUERY]),
            )
        except Exception as error:  # noqa: BLE001
            logger.warning("PostHog didn't answer a person's visits: %s", type(error).__name__)
            counts["failed"] += 1
            break
        events.update(by_session(rows))
    replays: dict[str, list[Any]] = {}
    if events:
        # The recordings' activity in its own try: without it the visits still have their
        # pages and time open.
        try:
            rows = await query("recordings", rb2b.active_query(list(events)))
            replays = {r[0]: r for r in rows if isinstance(r, list) and r and r[0] in events}
        except Exception as error:  # noqa: BLE001
            logger.warning("PostHog didn't answer the recordings: %s", type(error).__name__)
            counts["failed"] += 1
    found_people: list[Any] = []
    found_distinct: list[Any] = []
    async with db.pool.acquire() as conn:
        for session_id, session_events in events.items():
            try:
                the_visit = session_visit(
                    session_id, session_events, replays.get(session_id), replay_base
                )
            except (TypeError, ValueError, IndexError, KeyError):
                # An answer that isn't the rows Tin asked for: this session is left out.
                counts["failed"] += 1
                continue
            if the_visit is None:
                continue
            counts["read"] += 1
            people, distinct = ids_of(session_events)
            found_people += people
            found_distinct += distinct
            event = wanted.get(session_id)
            try:
                if event is None:
                    counts["added"] += await records.add_event(
                        conn,
                        project_id,
                        target,
                        kind="visited",
                        event_key=event_key(session_id),
                        occurred_at=the_visit["at"],
                        detail=detail_of(the_visit),
                        run_id=run_id,
                    )
                else:
                    detail = brought_up_to_date(event["detail"], the_visit)
                    if detail != event["detail"]:
                        await conn.execute(
                            "UPDATE record_events SET detail = $2::jsonb WHERE id = $1",
                            event["id"],
                            json.dumps(detail),
                        )
                        counts["updated"] += 1
            except records.RecordError as error:
                if error.code != "record_gone":
                    raise
                return counts
        # The ids these sessions went by join the person's, and the read is dated only when
        # every query answered: a failed one is tried again at the next refresh.
        await keep_ids(conn, project_id, target, found_people, found_distinct)
        if not counts["failed"]:
            await conn.execute(
                "UPDATE record_posthog SET read_at = $2 WHERE record_id = $1", target, now
            )
    return counts


# Engagement, stored.


async def buying_pages(storage, project) -> tuple[str, ...]:
    """The project's buying pages: strategy/buying-pages.md at its head when it names any,
    else the defaults. A file Tin can't read is the defaults too."""

    try:
        repo = await storage.get_repo(project.state_repo_id)
        revision = await storage.head_sha(repo, project.canonical_branch)
        raw = revision and await storage.read_canonical_artifact_if_exists(
            repo_id=project.state_repo_id,
            commit_sha=revision,
            path=visit_engagement.BUYING_PATH,
        )
    except Exception as error:  # noqa: BLE001 - the list is a preference, never a reason to fail
        logger.info("Tin couldn't read a project's buying pages: %s", type(error).__name__)
        return visit_engagement.BUYING_PAGES
    return visit_engagement.buying_pages(raw[:20_000].decode("utf-8", "replace") if raw else "")


async def events_of(conn, project_id: UUID, record_id: UUID) -> list[dict[str, Any]]:
    """What the person did in the last 90 days, as visit_engagement reads it: {kind, at,
    detail}, theirs and those of records merged into theirs."""

    rows = await conn.fetch(
        """SELECT e.kind, COALESCE(e.occurred_at, e.recorded_at) AS at, e.detail
           FROM record_events e JOIN records r ON r.id = e.record_id
           WHERE e.project_id = $1 AND (r.id = $2 OR r.merged_into = $2)
             AND COALESCE(e.occurred_at, e.recorded_at) > now() - make_interval(days => $3)
           ORDER BY 2""",
        project_id,
        record_id,
        WINDOW_DAYS + 1,
    )
    return [
        {
            "kind": row["kind"],
            "at": row["at"],
            "detail": json.loads(row["detail"])
            if isinstance(row["detail"], str)
            else dict(row["detail"] or {}),
        }
        for row in rows
    ]


async def score(
    conn,
    project_id: UUID,
    record_id: UUID,
    *,
    buying: tuple[str, ...] = visit_engagement.BUYING_PAGES,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Work out the person's engagement from their events and write the `engagement` field,
    its reason listing the parts. Answers visit_engagement.engagement's dict, or None when
    they are gone. Writing the same score with the same parts changes nothing."""

    target = await records.current(conn, project_id, record_id)
    if target is None:
        return None
    found = visit_engagement.engagement(
        await events_of(conn, project_id, target), now=now, buying=buying
    )
    await records.ensure_fields(conn, project_id)
    try:
        await records.set_values(
            conn,
            project_id,
            target,
            [records.Value("engagement", found["score"], found["reason"])],
            set_by_kind="run",
            set_by=WRITER,
        )
    except records.RecordError as error:
        if error.code != "record_gone":
            raise
        return None
    return found


# The daily refresh.


async def due(conn, project_id: UUID, limit: int = PEOPLE_PER_REFRESH) -> list[UUID]:
    """Open leads Tin has PostHog ids for, the longest unread first."""

    rows = await conn.fetch(
        """SELECT p.record_id FROM record_posthog p JOIN records r ON r.id = p.record_id
           WHERE p.project_id = $1 AND r.merged_into IS NULL AND r.lead_status = 'open'
             AND (cardinality(p.person_ids) > 0 OR cardinality(p.distinct_ids) > 0)
           ORDER BY p.read_at NULLS FIRST, p.record_id
           LIMIT $2""",
        project_id,
        limit,
    )
    return [row["record_id"] for row in rows]


async def refresh_project(
    db,
    query: Query | None,
    project_id: UUID,
    *,
    replay_base: str = "",
    buying: tuple[str, ...] = visit_engagement.BUYING_PAGES,
    run_id: UUID | None = None,
    limit: int = PEOPLE_PER_REFRESH,
    seconds: float = REFRESH_SECONDS,
    heartbeat: Callable[[dict], None] | None = None,
) -> dict[str, int]:
    """Read the project's open leads' visits again and write each one's engagement, so the
    number moves when they come back, and falls as their visits age, without RB2B firing.

    Bounded by people and by time; whoever isn't reached is first next time. Without PostHog
    (`query` None) the scores are still made again from what Tin keeps. Answers counts only:
    `people` scored, `visits` added, `updated` visits, `failed` queries and `left` unread.
    """

    counts = {"people": 0, "visits": 0, "updated": 0, "failed": 0, "left": 0}
    async with db.pool.acquire() as conn:
        people = await due(conn, project_id, limit)
    started = time.monotonic()
    refused = 0
    for n, record_id in enumerate(people):
        if time.monotonic() - started > seconds:
            counts["left"] = len(people) - n
            break
        if query is not None:

            async def named(name: str, hogql: str, at: int = n, ask: Query = query) -> list:
                return await ask(f"{at} {name}", hogql)

            read = await read_person(
                db, named, project_id, record_id, replay_base=replay_base, run_id=run_id
            )
            counts["visits"] += read["added"]
            counts["updated"] += read["updated"]
            counts["failed"] += read["failed"]
            # PostHog refusing person after person is PostHog being away: stop asking, and
            # make the scores from what Tin keeps.
            refused = refused + 1 if read["failed"] and not read["sessions"] else 0
            if refused >= REFUSALS:
                query = None
        async with db.pool.acquire() as conn:
            if await score(conn, project_id, record_id, buying=buying) is not None:
                counts["people"] += 1
        if heartbeat is not None:
            heartbeat({"people": counts["people"]})
    return counts


# ---- the daily refresh, without a run ---------------------------------------------------------

# A project's open leads are read again about once a day. The sweep looks every quarter of an
# hour and takes a few projects at a time, the longest unread first.
REFRESH_EVERY = timedelta(hours=20)
SWEEP_SECONDS = 15 * 60
PROJECTS_PER_SWEEP = 3
POSTHOG = "analytics.posthog"


async def stale_projects(db, now: datetime, limit: int = PROJECTS_PER_SWEEP * 4) -> list[UUID]:
    """Projects with an open lead Tin has PostHog ids for whose visits weren't read in
    REFRESH_EVERY, the longest unread first."""

    rows = await db.pool.fetch(
        """SELECT p.project_id, min(COALESCE(p.read_at, 'epoch'::timestamptz)) AS oldest
           FROM record_posthog p JOIN records r ON r.id = p.record_id
           JOIN projects j ON j.id = p.project_id
           WHERE r.merged_into IS NULL AND r.lead_status = 'open' AND j.deleted_at IS NULL
             AND (cardinality(p.person_ids) > 0 OR cardinality(p.distinct_ids) > 0)
           GROUP BY p.project_id
           HAVING min(COALESCE(p.read_at, 'epoch'::timestamptz)) < $1
           ORDER BY 2 LIMIT $2""",
        now - REFRESH_EVERY,
        limit,
    )
    return [row["project_id"] for row in rows]


async def refresh_stale(runtime, tried: dict[UUID, datetime], now: datetime | None = None) -> int:
    """Read the visits of a few projects whose leads are due, through each one's own PostHog
    connection. A project without PostHog connected is left for REFRESH_EVERY (`tried`), so
    the sweep doesn't ask about it every quarter of an hour. Returns how many were read."""

    now = now or datetime.now(UTC)
    db = runtime.database
    done = 0
    for project_id in await stale_projects(db, now):
        if done >= PROJECTS_PER_SWEEP:
            break
        if now - tried.get(project_id, datetime.min.replace(tzinfo=UTC)) < REFRESH_EVERY:
            continue
        tried[project_id] = now
        connection = await db.get_integration_connection(
            project_id=project_id, provider_key=POSTHOG
        )
        config = (connection.configuration or {}) if connection else {}
        if connection is None or connection.status != "connected":
            continue
        if not config.get("selected_project_id"):
            continue
        day = f"{now:%Y%m%d}"

        async def query(name: str, hogql: str, at=connection, on=project_id, day=day) -> list:
            digest = hashlib.sha256(hogql.encode()).hexdigest()[:16]
            result = await runtime.integrations.posthog.call(
                "query.hogql",
                {"query": hogql, "name": f"people engagement {name}"[:64]},
                connection=at,
                run_id=None,
                execution_key=f"{on}:rb2b:posthog:refresh:{day}:{digest}",
                max_response_bytes=None,
            )
            return result.get("rows") or []

        host = str(config.get("api_host") or "").rstrip("/")
        project = await db.get_project(project_id)
        await refresh_project(
            db,
            query,
            project_id,
            replay_base=f"{host}/project/{config['selected_project_id']}/replay/",
            buying=await buying_pages(runtime.storage, project),
        )
        done += 1
    return done


async def refresh_loop(runtime) -> None:
    """Keep every project's engagement current: a lead who comes back to the site moves
    without RB2B naming them again, and without the project running a campaign."""

    tried: dict[UUID, datetime] = {}
    while True:
        await asyncio.sleep(SWEEP_SECONDS)
        try:
            await refresh_stale(runtime, tried)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a sweep that fails runs again next time
            logger.exception("Visit engagement sweep failed")
