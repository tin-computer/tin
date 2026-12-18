"""Activities for `people.rb2b_visitor`: one visitor RB2B posted, recorded, enriched and rated.

Temporal history holds the run ID, the visit's outcome and how long to wait for PostHog; the
payload, the person and the visit stay in Postgres. Each step is safe to repeat: People writes
are keyed (the person by their identifiers, the visit by its event key), the rating has its own
receipt, and the list is published under one.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime
from uuid import UUID

from temporalio import activity
from temporalio.exceptions import ApplicationError

from tin_lite import (
    lead_phones,
    people_icp,
    people_rating,
    posthog_visits,
    rb2b,
    rb2b_alerts,
    rb2b_slack,
    record_degrees,
    warm_paths,
)
from tin_lite import people_records as records
from tin_lite.connection_collection import CollectionError
from tin_lite.failures import failure_projection, split_failure_input
from tin_lite.integrations import (
    POSTHOG_PROVIDER,
    IntegrationAuthorizationError,
    IntegrationUpstreamError,
)
from tin_lite.linkedin_engagers_activities import saved_session
from tin_lite.organic_audit_publication import publish_artifacts

logger = logging.getLogger(__name__)

KEY = rb2b.KEY
# How long a visit's phone lookups may take, inside the rate step's twenty minutes.
PHONE_SECONDS = 4 * 60
FALLBACK = "Tin couldn't finish reading this visitor. The next visitor RB2B posts tries again."
STEPS = 6
# The receipt of a warm path's one LinkedIn search, counted per project per day.
WARM_SEARCH = "rb2b_warm_search_v1"


def _heartbeat(detail) -> None:
    if activity.in_activity():
        activity.heartbeat(detail)


class RB2BActivities:
    def __init__(
        self,
        *,
        database,
        storage,
        router,
        integrations,
        settings=None,
        cloud=None,
        cipher=None,
        profiles=None,
        temporal=None,
    ):
        self.db, self.storage, self.router = database, storage, router
        self.integrations, self.settings = integrations, settings
        # The LinkedIn search sandbox and session cipher for a warm path's second-degree read,
        # and Clerk for members' first names; each optional, and the step degrades without it.
        self.cloud, self.cipher, self.profiles = cloud, cipher, profiles
        # Temporal, to start the alert sender's sending run; without it no request is queued.
        self.temporal = temporal

    async def _active(self, run_id, *, conn=None):
        run = await self.db.get_run(UUID(str(run_id)), conn=conn)
        if not run or run.executor != KEY or run.status.value not in {"pending", "running"}:
            raise ApplicationError("This visitor's run is no longer active.", non_retryable=True)
        return run

    async def _progress(self, run, step: str, current: int, summary: str) -> None:
        await self.db.project_run_progress(
            run_id=run.id, mode="steps", step=step, current=current, total=STEPS, summary=summary
        )
        _heartbeat({"step": step})

    async def _visit(self, run):
        row = await self.db.pool.fetchrow(
            "SELECT * FROM rb2b_visits WHERE id = $1 AND project_id = $2",
            UUID(str(run.input["visit_id"])),
            run.project_id,
        )
        if row is None:
            raise ApplicationError("RB2B's visit is no longer kept.", non_retryable=True)
        return row

    async def _record_id(self, run) -> UUID | None:
        saved = await self.db.get_effect(f"{run.id}:rb2b:record")
        found = (saved.result or {}).get("record_id") if saved else None
        return UUID(found) if found else None

    @activity.defn(name="rb2b_record")
    async def record(self, run_id: str) -> dict:
        """Mark the run running and keep the person in People. Returns the outcome and how many
        seconds to wait before PostHog has the visit."""

        run = await self._active(run_id)
        await self.db.mark_run_running(run.id)
        await self._progress(run, "record", 1, "Keeping the visitor in People")
        row = await self._visit(run)
        found = rb2b.lead(_payload(row))
        outcome = row["kind"]
        key = f"{run.id}:rb2b:record"
        async with self.db.effect_lock(key, KEY) as (conn, saved):
            if saved and saved.status == "completed":
                outcome = saved.result["outcome"]
            else:
                if saved is None:
                    await self.db.start_effect(conn, execution_key=key, operation=KEY)
                record_id = None
                if outcome == "person":
                    try:
                        ids = rb2b.identifiers(found)
                    except records.RecordError:
                        ids, outcome = None, "no_profile"
                    if ids is not None:
                        record_id = await self._keep(conn, run, found, ids)
                        outcome = "person" if record_id else "forgotten"
                await self.db.complete_effect(
                    conn,
                    execution_key=key,
                    result={"outcome": outcome, "record_id": str(record_id or "") or None},
                )
        wait = 0
        if outcome == "person" and found["at"] is not None:
            wait = max(
                0, int((found["at"] + rb2b.ENRICH_AFTER - datetime.now(UTC)).total_seconds())
            )
        return {"outcome": outcome, "wait": min(wait, int(rb2b.ENRICH_AFTER.total_seconds()))}

    async def _keep(self, conn, run, found, ids) -> UUID | None:
        """The person, with the fields nobody else set yet; None when they were forgotten."""

        await records.ensure_fields(conn, run.project_id)
        record_id = await records.upsert_person(
            conn, run.project_id, ids, source=rb2b.SOURCE, run_id=run.id
        )
        if record_id is None:
            return None
        record_id = await records.current(conn, run.project_id, record_id)
        have = {
            row["field"]
            for row in await conn.fetch(
                """SELECT field FROM record_values WHERE record_id = $1
                   AND (value_text IS NOT NULL OR value_number IS NOT NULL)""",
                record_id,
            )
        }
        values = [value for value in rb2b.person_values(found) if value.field not in have]
        if values:
            await records.set_values(
                conn, run.project_id, record_id, values, set_by_kind="run", set_by=str(run.id)
            )
        return record_id

    @activity.defn(name="rb2b_enrich")
    async def enrich(self, run_id: str) -> None:
        """The visit from the project's PostHog, as a `visited` event and "On the site"."""

        run = await self._active(run_id)
        record_id = await self._record_id(run)
        if record_id is None:
            return
        await self._progress(run, "enrich", 2, "Reading the visit in PostHog")
        row = await self._visit(run)
        found = rb2b.lead(_payload(row))
        if found["at"] is None:
            found["at"] = row["received_at"]
        the_visit = await self._posthog_visit(run, found)
        seen = the_visit.pop("posthog_ids", None)
        async with self.db.pool.acquire() as conn:
            ids = rb2b.identifiers(found)
            try:
                await records.add_event(
                    conn,
                    run.project_id,
                    record_id,
                    kind="visited",
                    event_key=rb2b.event_key(run.project_id, ids, found["at"]),
                    occurred_at=found["at"],
                    detail={
                        "tier": "lead",
                        "summary": the_visit["summary"],
                        "stopped_at": the_visit["stopped_at"],
                        "action": "",
                        **(
                            {"replay_url": the_visit["replay_url"]}
                            if the_visit["replay_url"]
                            else {}
                        ),
                        "source": rb2b.SOURCE,
                        "page": (found["url"] or "")[:500],
                        # Every page of the visit and their titles: notify's page-that-counts
                        # check and the alert's words read them, not only the last page.
                        "pages": the_visit.get("pages") or [],
                        "titles": the_visit.get("titles") or {},
                        # The same pages in reading order, with addresses and seconds on each.
                        "stops": the_visit.get("stops") or [],
                        "channel": the_visit["channel"],
                        **(
                            {"first_touch": the_visit["first_touch"]}
                            if the_visit.get("first_touch")
                            else {}
                        ),
                        **({"repeat": True} if found["repeat"] else {}),
                        # The PostHog session and its numbers: time open and active, activity
                        # in the recording, place and device (visit_engagement reads them).
                        **posthog_visits.measured(the_visit),
                    },
                    run_id=run.id,
                )
                if the_visit.get("session_id"):
                    # A refresh may have kept this session before RB2B named them: once RB2B's
                    # visit holds the session, it is the one that stays.
                    await conn.execute(
                        """DELETE FROM record_events WHERE project_id = $1 AND event_key = $2
                           AND EXISTS (SELECT 1 FROM record_events k
                                       WHERE k.project_id = $1 AND k.event_key = $3
                                         AND k.detail->>'session_id' = $4)""",
                        run.project_id,
                        posthog_visits.event_key(the_visit["session_id"]),
                        rb2b.event_key(run.project_id, ids, found["at"]),
                        the_visit["session_id"],
                    )
                if seen:
                    await posthog_visits.keep_ids(conn, run.project_id, record_id, *seen)
                await records.set_values(
                    conn,
                    run.project_id,
                    record_id,
                    rb2b.web_values(the_visit),
                    set_by_kind="run",
                    set_by=str(run.id),
                )
            except records.RecordError as error:
                # The founder forgot this person while Tin read the visit.
                if error.code != "record_gone":
                    raise
                return
        await self._engagement(run, record_id, the_visit.get("session_id"))

    async def _engagement(self, run, record_id, session_id: str | None) -> None:
        """Every other visit of the person from PostHog, each one event, then their
        `engagement` from all of it. Nothing here fails the visit already kept."""

        try:
            query, base, _ = await self._posthog(run.project_id, run.id)
            if query is not None:

                async def visits(name: str, hogql: str) -> list:
                    # The sessions asked for can differ between attempts: the receipt's key
                    # follows the query's words.
                    digest = hashlib.sha256(hogql.encode()).hexdigest()[:16]
                    return await query(f"visits {name}", hogql, key=f"visits:{digest}")

                await posthog_visits.read_person(
                    self.db,
                    visits,
                    run.project_id,
                    record_id,
                    replay_base=base,
                    run_id=run.id,
                    fresh=(session_id,) if session_id else (),
                )
            project = await self.db.get_project(run.project_id)
            buying = await posthog_visits.buying_pages(self.storage, project)
            async with self.db.pool.acquire() as conn:
                await posthog_visits.score(conn, run.project_id, record_id, buying=buying)
        except Exception as error:  # noqa: BLE001 - the visit is kept; the number comes later
            logger.warning("Engagement wasn't worked out for run %s: %s", run.id, type(error))

    async def _posthog(self, project_id: UUID, run_id: UUID | None, label: str = "rb2b visitor"):
        """The project's PostHog as (query, replay_base, why): `query(name, hogql, key=)`
        answers a HogQL query's rows, or is None with why it can't be asked."""

        connection = await self.db.get_integration_connection(
            project_id=project_id, provider_key=POSTHOG_PROVIDER
        )
        config = (connection.configuration or {}) if connection else {}
        if connection is None or connection.status != "connected":
            return None, "", "PostHog isn't connected"
        if not config.get("selected_project_id"):
            return None, "", "no PostHog project chosen"
        owner = run_id or project_id

        async def query(name: str, hogql: str, *, key: str | None = None) -> list:
            result = await self.integrations.posthog.call(
                "query.hogql",
                {"query": hogql, "name": f"{label} {name}"[:64]},
                connection=connection,
                run_id=run_id,
                execution_key=f"{owner}:rb2b:posthog:{key or name}",
                max_response_bytes=None,
            )
            return result.get("rows") or []

        host = str(config.get("api_host") or "").rstrip("/")
        return query, f"{host}/project/{config['selected_project_id']}/replay/", ""

    async def _posthog_visit(self, run, found) -> dict:
        query, base, why = await self._posthog(run.project_id, run.id)
        if query is None or not found["url"]:
            return rb2b.unmatched(found, 0, why=why or "PostHog isn't connected")

        async def recorded(name: str, hogql: str) -> list:
            # The recordings in their own try: PostHog refusing them leaves the visit its
            # pages, not "PostHog didn't answer".
            try:
                return await query(name, hogql)
            except Exception as error:  # noqa: BLE001
                logger.warning(
                    "PostHog recordings read failed for run %s: %s", run.id, type(error).__name__
                )
                return []

        try:
            rows = await query("match", rb2b.match_query(found))
            session = rb2b.matched(found, rows)
            if session is None:
                return rb2b.unmatched(found, len(rows))
            session_id, person_id = session[0], session[3]
            on = rb2b.device(session)
            info = {
                "session_id": session_id,
                "events": await query("session", rb2b.session_query(session_id)),
                "other_sessions": 0,
                "others": [],
                "device_type": on["type"],
                "first_touch": None,
            }
            replay = await recorded("replay", rb2b.replay_query(session_id))
            info["replay"] = replay[0] if replay and isinstance(replay[0], list) else None
            if person_id:
                rows = await query("others", rb2b.others_query(person_id, session_id, on))
                active: dict[str, float] = {}
                ids = [row[0] for row in rows if row and isinstance(row[0], str)]
                if ids:
                    rows_active = await recorded("others active", rb2b.active_query(ids))
                    active = {
                        row[0]: (row[1] or 0) / 1000
                        for row in rows_active
                        if isinstance(row, list) and len(row) > 1 and row[0]
                    }
                info["others"] = rb2b.others_from(rows, active)
                info["other_sessions"] = len(info["others"])
                if info["other_sessions"]:
                    first = await query("first", rb2b.first_touch_query(person_id))
                    if first:
                        info["first_touch"] = rb2b.channel(*first[0])
        except Exception as error:  # noqa: BLE001 - the visit without PostHog is still a visit
            logger.warning("PostHog read failed for run %s: %s", run.id, type(error).__name__)
            return rb2b.unmatched(found, 0, why="PostHog didn't answer")
        the_visit = rb2b.visit(found, info, base)
        if the_visit.get("session_id"):
            # The ids PostHog knows them by, for reading their other visits (posthog_visits).
            people, distinct = posthog_visits.ids_of(info["events"])
            the_visit["posthog_ids"] = ([*people, *([person_id] if person_id else [])], distinct)
        return the_visit

    @activity.defn(name="rb2b_rate")
    async def rate(self, run_id: str) -> None:
        """Fit and intent against the ICP file, for this person only."""

        run = await self._active(run_id)
        record_id = await self._record_id(run)
        if record_id is None or not people_rating.available(self.router):
            return
        project = await self.db.get_project(run.project_id)
        icp = await people_icp.read_icp(self.storage, project)
        if not icp.get("profiles"):
            return
        await self._progress(run, "rate", 3, "Rating the visitor against your ICP")
        await people_rating.rate_unrated(
            self.db,
            self.router,
            run,
            text=await people_rating.icp_text(self.storage, project, icp),
            profiles=icp["profiles"],
            definition=people_rating.definition_for(icp),
            operation=KEY,
            step="rb2b",
            only=record_id,
            heartbeat=_heartbeat,
        )
        # A good or strong fit gets their phone numbers on file, once (lead_phones).
        await lead_phones.look_up_wanted(
            self.db,
            getattr(self, "delegate", None),
            run.project_id,
            run_id=run.id,
            seconds=PHONE_SECONDS,
            only=record_id,
            heartbeat=_heartbeat,
        )

    @activity.defn(name="rb2b_warm")
    async def warm(self, run_id: str) -> None:
        """Who on the team knows the visitor, or someone at their company (free, from People),
        and for a good or strong fit with no direct connection, one search of a member's
        second-degree network for the visitor. Kept in the step's receipt for the message."""

        run = await self._active(run_id)
        record_id = await self._record_id(run)
        if record_id is None:
            return
        key = f"{run.id}:rb2b:warm"
        if (saved := await self.db.get_effect(key)) and saved.status == "completed":
            return
        async with self.db.pool.acquire() as conn:
            found = await records.people(conn, run.project_id, only=record_id)
            if not found:
                return
            person = found[0]
            company = _text(person, "company")
            known = await warm_paths.known(conn, run.project_id, record_id, company)
        second = None
        if not known.connected and rb2b_slack._fit(person) in rb2b_slack.POSTED:
            await self._progress(run, "warm", 4, "Looking for a warm path in your network")
            second = await self._second_degree(run, person, company)
            if second:
                await self._keep_degree(run.project_id, record_id, second)
        async with self.db.effect_lock(key, KEY) as (conn, receipt):
            if receipt and receipt.status == "completed":
                return
            if receipt is None:
                await self.db.start_effect(conn, execution_key=key, operation=KEY)
            await self.db.complete_effect(
                conn,
                execution_key=key,
                result={"known": known.as_dict(), "second": second, "company": company},
            )

    async def _keep_degree(self, project_id: UUID, record_id: UUID, second: dict) -> None:
        """Keep the found card on the person: the searching member's 2nd degree, with the
        mutual connections the card named. People's way in reads it from there."""

        try:
            async with self.db.pool.acquire() as conn:
                await record_degrees.set_degree(
                    conn,
                    project_id,
                    record_id,
                    str(second["member"]),
                    2,
                    source="rb2b_warm",
                    mutual_count=int(second.get("mutual_count") or 0),
                    mutuals=[n for n in second.get("mutual_names") or [] if isinstance(n, str)],
                )
        except Exception as error:  # noqa: BLE001
            # The message still gets its line from the receipt.
            logger.warning("A warm path's degree wasn't kept: %s", type(error).__name__)

    async def _second_degree(self, run, person: dict, company: str | None) -> dict | None:
        """The visitor's card in a member's second-degree network, or None: no member can
        read, the day's searches are used, or the visitor isn't second degree."""

        name = _text(person, "name")
        if not name or self.cloud is None or self.cipher is None:
            return None
        key = f"rb2b:warm:{run.project_id}:{run.id}"
        receipt = await self.db.get_effect(key)
        if receipt is None:
            used = await self.db.pool.fetchval(
                """SELECT count(*) FROM effect_receipts
                   WHERE operation = $1 AND execution_key LIKE $2
                     AND created_at > now() - interval '1 day'""",
                WARM_SEARCH,
                f"rb2b:warm:{run.project_id}:%",
            )
            if used >= warm_paths.SEARCHES_PER_DAY:
                logger.info("A project used its warm-path searches for the day.")
                return None
        found = await self._session_for_search(run)
        if found is None:
            return None
        member, session, actor = found
        async with self.db.effect_lock(key, WARM_SEARCH) as (conn, receipt):
            if receipt is not None:
                saved = receipt.result or {}
                # Started and never answered: don't search again.
                if receipt.status != "completed":
                    if saved.get("sandbox_id"):
                        await self.cloud.cleanup(saved["sandbox_id"])
                    return None
                return saved.get("second")
            await self.db.start_effect(conn, execution_key=key, operation=WARM_SEARCH)
            second = None
            try:
                answer = await self.cloud.engagement(
                    conn,
                    execution_key=key,
                    run_id=run.id,
                    session=session,
                    packet={
                        "kind": "search",
                        "source": {"actor": actor, "location": ""},
                        "keywords": name,
                        "page": 1,
                        "document": True,
                    },
                    seconds=warm_paths.SEARCH_SECONDS,
                )
                card = warm_paths.lead_in(
                    answer.get("people") or [],
                    profile_url=person.get("profile_url"),
                    member=(person.get("identifiers") or {}).get("linkedin_member"),
                    name=name,
                    company=company,
                )
                if card is not None:
                    second = {
                        "member": member,
                        "mutual_count": int(card.get("mutual_count") or 0),
                        "mutual_names": list(card.get("mutual_names") or [])[:3],
                    }
            except CollectionError as error:
                # A search that can't run leaves the message without the line, not the run.
                logger.info("A warm-path search didn't run: %s", error.code)
                await self.db.complete_effect(
                    conn, execution_key=key, result={"outcome": "error", "reason": error.code}
                )
                return None
            await self.db.complete_effect(
                conn, execution_key=key, result={"outcome": "read", "second": second}
            )
            return second

    async def _session_for_search(self, run) -> tuple[str, dict, dict] | None:
        """A project member's LinkedIn session to search with: the run starter's first, then any
        other member with cloud reading on. Every member's network serves the project's warm
        paths by default; managed clients are told so when Tin sets them up."""

        members = await self.db.pool.fetch(
            """SELECT connected_by_clerk_user_id AS member FROM integration_connections
               WHERE project_id = $1 AND provider_key = $2 AND status = 'connected'
                 AND connected_by_clerk_user_id IS NOT NULL
               ORDER BY (connected_by_clerk_user_id = $3) DESC, updated_at DESC""",
            run.project_id,
            warm_paths.PROVIDER,
            run.started_by_clerk_user_id,
        )
        for row in members:
            try:
                session, actor = await saved_session(
                    self.db, self.settings, self.cipher, run.project_id, row["member"]
                )
            except (IntegrationAuthorizationError, IntegrationUpstreamError):
                continue
            return row["member"], session, actor
        return None

    @activity.defn(name="rb2b_notify")
    async def notify(self, run_id: str) -> None:
        """A strong fit's own post in the project's Slack channel, and a good fit's when their
        visit read a page that counts, with a connection request from the project's alert
        sender (rb2b_alerts); the rest wait for the evening digest. Recorded before Slack is
        called, so a retry never posts twice."""

        run = await self._active(run_id)
        record_id = await self._record_id(run)
        if record_id is None:
            return
        place = await rb2b_slack.destination(self.db, self.settings, run.project_id)
        if place is None:
            return
        async with self.db.pool.acquire() as conn:
            found = await records.people(conn, run.project_id, only=record_id)
            visit = await conn.fetchval(
                """SELECT detail FROM record_events
                   WHERE project_id = $1 AND kind = 'visited' AND run_id = $2
                   ORDER BY recorded_at DESC LIMIT 1""",
                run.project_id,
                run.id,
            )
        if not found:
            return
        person = found[0]
        fit = rb2b_slack._fit(person)
        if fit not in rb2b_slack.POSTED:
            return
        alerts = await rb2b_alerts.settings_of(self.db, run.project_id)
        visit = (json.loads(visit) if isinstance(visit, str) else visit) or {}
        payload = _payload(await self._visit(run))
        pages = list(visit.get("pages") or [])
        if not pages:
            pages = [visit.get("stopped_at") or rb2b.page(rb2b.lead(payload))[1]]
        if fit != rb2b_slack.STRONG and not rb2b_alerts.counts(pages, alerts.pages):
            return
        page = rb2b_alerts.shown_page(pages, alerts.pages)
        words = rb2b_alerts.page_words(page, visit.get("titles"))
        project = await self.db.get_project(run.project_id)
        await self._progress(run, "notify", 5, "Posting the visitor in Slack")
        outcome = await rb2b_alerts.post(
            self.db,
            self.integrations.slack,
            place=place,
            project_id=run.project_id,
            key=f"visitor:{run.id}",
            alert={
                "kind": "person",
                "people": [rb2b_slack.alert_person(person)],
                "did": f"Read {words}" if words else "",
                "source": rb2b_alerts.source_words(visit.get("channel")),
                "facts": rb2b_alerts.facts(payload),
            },
            settings=alerts,
            ask=self._asker(run, alerts),
            on=rb2b_alerts._day(getattr(project, "timezone", None)),
        )
        rb2b_slack.retry_refused(outcome)

    def _asker(self, run, alerts):
        """How an alert queues the sender's requests: through their own queue and sending run
        (linkedin_requests_service), once per run whatever the retries."""

        if not alerts.member or getattr(self, "temporal", None) is None:
            return None
        from types import SimpleNamespace
        from uuid import NAMESPACE_URL, uuid5

        from tin_lite.linkedin_requests_service import ConnectionRequests

        runtime = SimpleNamespace(
            database=self.db,
            storage=self.storage,
            integrations=self.integrations,
            temporal=self.temporal,
        )
        service = ConnectionRequests(runtime, self.settings)

        async def ask(people):
            return await service.ask(
                run.project_id,
                alerts.member,
                people,
                request_id=uuid5(NAMESPACE_URL, f"tin:rb2b-alert:{run.id}"),
            )

        return ask

    @activity.defn(name="rb2b_publish")
    async def publish(self, control: dict) -> None:
        """The latest visitors in people/rb2b-visitors.md, and the run's one line."""

        run = await self._active(control["run_id"])
        await self._progress(run, "publish", 6, "Updating the list of visitors")
        project = await self.db.get_project(run.project_id)
        record_id = await self._record_id(run)
        key = f"{run.id}:rb2b:files"
        async with self.db.effect_lock(key, KEY) as (conn, receipt):
            if receipt and receipt.status == "completed":
                publication = receipt.result
            else:
                if receipt is None:
                    await self.db.start_effect(conn, execution_key=key, operation=KEY)
                person = None
                if record_id is not None:
                    found = await records.people(conn, run.project_id, only=record_id)
                    person = found[0] if found else None
                company = None
                if control["outcome"] == "company":
                    company = await conn.fetchval(
                        "SELECT company FROM rb2b_visits WHERE id = $1",
                        UUID(str(run.input["visit_id"])),
                    )
                    company = json.loads(company) if isinstance(company, str) else company
                summary = rb2b.summary(person, control["outcome"], company)
                saved = (receipt.result or {}) if receipt else {}
                listed = saved.get("list")
                if not isinstance(listed, str):
                    # Kept before publishing, so a retry publishes exactly what it meant to.
                    listed = rb2b.report(
                        await visitors(conn, run.project_id), now=datetime.now(UTC)
                    )
                    await self.db.save_effect_progress(
                        conn, execution_key=key, result={**saved, "list": listed}
                    )
                async with self.db.project_state_lock(conn, project.id):

                    async def save_intent(value):
                        await self.db.save_publication_intent(conn, execution_key=key, intent=value)

                    async def validate_active():
                        await self._active(run.id, conn=conn)

                    # A list the head already holds (a company-only visit, the same minute's
                    # list, or this run's own earlier attempt that landed) needs no commit.
                    repo = await self.storage.get_repo(project.state_repo_id)
                    head = await self.storage.head_sha(repo, project.canonical_branch)
                    current = (
                        await self.storage.read_canonical_artifact_if_exists(
                            repo_id=project.state_repo_id, commit_sha=head, path=rb2b.LIST_PATH
                        )
                        if head
                        else None
                    )
                    revision = head if current == listed.encode() else None
                    revision = revision or await publish_artifacts(
                        storage=self.storage,
                        repo_id=project.state_repo_id,
                        branch=project.canonical_branch,
                        documents={rb2b.LIST_PATH: listed.encode()},
                        paths=rb2b.PATHS,
                        limits=rb2b.LIMITS,
                        message=f"{KEY} {run.id} [{key}]",
                        intent=(receipt.result or {}).get("publication") if receipt else None,
                        save_intent=save_intent,
                        validate_active=validate_active,
                        # Tin's own list: each run replaces the last one.
                        replaceable=frozenset(rb2b.PATHS.values()),
                    )
                publication = {
                    "canonical_commit_sha": revision,
                    "artifact_path": rb2b.LIST_PATH,
                    "summary": summary,
                }
                await self.db.complete_effect(conn, execution_key=key, result=publication)
        projection = f"{run.id}:rb2b:projection"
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
                artifact_path=rb2b.LIST_PATH,
                artifact_ref=f"code.storage://{project.state_repo_id}@{sha}/{rb2b.LIST_PATH}",
                summary=publication["summary"],
                workflow_key=KEY,
            )

    @activity.defn(name="people_engagement_refresh")
    async def refresh_engagement(self, control: dict) -> dict:
        """Read the project's open leads' visits in PostHog again and write each one's
        engagement (posthog_visits.refresh_project). `control` is {project_id, run_id?};
        returns counts only. Not called by a workflow yet."""

        project_id = UUID(str(control["project_id"]))
        run_id = UUID(str(control["run_id"])) if control.get("run_id") else None
        query, base, _ = await self._posthog(project_id, run_id, "people engagement")
        named = None
        if query is not None:
            day = f"{datetime.now(UTC):%Y%m%d}"

            async def named(name: str, hogql: str) -> list:
                digest = hashlib.sha256(hogql.encode()).hexdigest()[:16]
                return await query(name, hogql, key=f"refresh:{day}:{digest}")

        project = await self.db.get_project(project_id)
        return await posthog_visits.refresh_project(
            self.db,
            named,
            project_id,
            replay_base=base,
            buying=await posthog_visits.buying_pages(self.storage, project),
            run_id=run_id,
            heartbeat=_heartbeat,
        )

    @activity.defn(name="rb2b_failure")
    async def failure(self, argument: str | dict) -> None:
        run_id, passed = split_failure_input(argument)
        run = await self.db.get_run(UUID(str(run_id)))
        if not run or run.executor != KEY:
            return
        await self.db.project_failure(run_id=run.id, **failure_projection(passed, FALLBACK))


def _payload(row) -> dict:
    payload = row["payload"]
    return json.loads(payload) if isinstance(payload, str) else dict(payload)


async def visitors(conn, project_id: UUID) -> list[dict]:
    """The people RB2B named most recently, newest first."""

    rows = await conn.fetch(
        """SELECT COALESCE(r.merged_into, r.id) AS id,
               max(COALESCE(e.occurred_at, e.recorded_at)) AS seen
           FROM record_events e JOIN records r ON r.id = e.record_id
           WHERE e.project_id = $1 AND e.kind = 'visited' AND e.detail->>'source' = $2
           GROUP BY 1 ORDER BY 2 DESC LIMIT $3""",
        project_id,
        rb2b.SOURCE,
        rb2b.LISTED,
    )
    people = []
    for row in rows:
        found = await records.people(conn, project_id, only=row["id"])
        if found:
            people.append(found[0])
    return people


def _text(person: dict, name: str) -> str | None:
    value = (person.get("fields") or {}).get(name)
    if isinstance(value, dict):
        value = value.get("text")
    return value if isinstance(value, str) and value.strip() else None
