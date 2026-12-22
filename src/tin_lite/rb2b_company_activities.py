"""Activities for an RB2B visit that named only a company (rb2b_company has the why).

judge → (worth chasing) find → rate → notify, each safe to repeat. History holds the run ID and
whether the company is worth chasing; the verdict, the people found and what Delegate charged
are on the visit (`rb2b_visits.company`). Every model call and every Delegate order has its own
receipt: an order is placed under its receipt's key as Delegate's idempotency key, so an order
repeated after a crash is the same order, and a call whose answer never came isn't bought again.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

from temporalio import activity

from tin_lite import (
    company_site,
    lead_phones,
    model_logs,
    people_icp,
    people_intent,
    people_rating,
    people_signals,
    rb2b,
    rb2b_alerts,
    rb2b_company,
    rb2b_slack,
)
from tin_lite import people_records as records
from tin_lite.delegate import DelegateError
from tin_lite.model_providers import (
    MessageRole,
    ModelMessage,
    ModelOutputTruncated,
    ModelProviderError,
    ModelRequest,
    WebSearchRequest,
)
from tin_lite.model_usage import model_usage_scope
from tin_lite.rb2b_activities import KEY, PHONE_SECONDS, RB2BActivities, _heartbeat, _payload

logger = logging.getLogger(__name__)


@asynccontextmanager
async def _beating(detail: dict):
    """Heartbeats every 30 s while a slow call (a model searching, a Delegate job) runs."""

    async def beat():
        while True:
            _heartbeat(detail)
            await asyncio.sleep(30)

    task = asyncio.create_task(beat())
    try:
        yield
    finally:
        task.cancel()


def _document(value) -> dict:
    if value is None:
        return {}
    return json.loads(value) if isinstance(value, str) else dict(value)


class RB2BCompanyActivities(RB2BActivities):
    def __init__(self, *, delegate=None, site_check=company_site.check, **kwargs):
        super().__init__(**kwargs)
        self.delegate = delegate
        self.site_check = site_check

    async def _company(self, run) -> dict:
        return _document(
            await self.db.pool.fetchval(
                "SELECT company FROM rb2b_visits WHERE id = $1 AND project_id = $2",
                UUID(str(run.input["visit_id"])),
                run.project_id,
            )
        )

    async def _keep_company(self, run, values: dict) -> None:
        await self.db.pool.execute(
            """UPDATE rb2b_visits SET company = COALESCE(company, '{}'::jsonb) || $3::jsonb
               WHERE id = $1 AND project_id = $2""",
            UUID(str(run.input["visit_id"])),
            run.project_id,
            json.dumps(values),
        )

    async def _reserve(self, run, conn, key: str, max_usd: float) -> bool:
        """Reserve this order's most under the project's daily Delegate guard: the day's spend
        is read and the reservation written in one transaction under a per-project lock, so
        concurrent runs count each other's reservations. The order's receipt then settles to
        the quoted price, or to nothing when Delegate refuses or refunds it."""

        async with conn.transaction():
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                f"rb2b-delegate-spend:{run.project_id}",
            )
            spent = await self._spent_today(run, conn=conn)
            if spent + max_usd > rb2b_company.DELEGATE_USD_PER_DAY:
                return False
            await self.db.save_effect_progress(
                conn, execution_key=key, result={"price_usd": max_usd, "reserved": True}
            )
            return True

    async def _spent_today(self, run, *, conn=None) -> float:
        """What this project's company runs of the last day ordered at Delegate, from their
        receipts: placed orders count at their quoted price until Delegate refunds them."""

        return float(
            await (conn or self.db.pool).fetchval(
                """SELECT COALESCE(sum((e.result->>'price_usd')::numeric), 0)
                   FROM workflow_runs r JOIN effect_receipts e ON e.execution_key IN (
                       r.id::text || ':rb2b:company:finder',
                       r.id::text || ':rb2b:company:unit',
                       r.id::text || ':rb2b:company:search',
                       r.id::text || ':rb2b:company:profiles')
                   WHERE r.project_id = $1 AND r.executor = $2
                     AND r.created_at > now() - interval '1 day'
                     AND e.result ? 'price_usd'""",
                run.project_id,
                KEY,
            )
        )

    async def _ask(self, run, step: str, request: ModelRequest):
        """One model call under its receipt: its parsed answer, or None when it can't be used
        or an earlier call's answer never came."""

        key = f"{run.id}:rb2b:company:{step}"
        # A slot first: the call holds its connection to its end (people_rating.model_slot).
        async with people_rating.model_slot(), self.db.effect_lock(key, KEY) as (conn, saved):
            if saved and saved.status == "completed":
                return (saved.result or {}).get("output")
            if saved:
                return None
            await self.db.start_effect(conn, execution_key=key, operation=KEY)
            output, result, failure = None, None, None
            try:
                with model_usage_scope(run_id=run.id, step=f"rb2b:company:{step}", conn=conn):
                    async with (
                        _beating({"step": step}),
                        asyncio.timeout(people_icp.MODEL_SECONDS + 15),
                    ):
                        result = await self.router.generate(
                            people_icp.ROUTE.key, request, timeout_seconds=people_icp.MODEL_SECONDS
                        )
                # The pages it cites under their own addresses, not Google's expiring links.
                result = await people_rating.resolved(result)
                output = result.parsed
            except (ModelProviderError, ModelOutputTruncated, TimeoutError) as error:
                # A check on model output never fails the run that paid for it.
                logger.warning("RB2B company %s failed for run %s: %s", step, run.id, type(error))
                failure = error
            await self.db.complete_effect(conn, execution_key=key, result={"output": output})
        await model_logs.record(
            self.db,
            project_id=run.project_id,
            run_id=run.id,
            step=f"rb2b:company:{step}",
            route=people_icp.ROUTE.key,
            request=request,
            result=result,
            error=failure,
        )
        return output

    async def _hire(
        self, run, step: str, service: str, task_input: dict, max_usd: float, keep, scope=None
    ):
        """One Delegate job under its receipt: (what `keep` made of its answer, or None, and
        what it cost in USD). A refused order buys nothing; a job that fails is refunded."""

        key = f"{run.id}:rb2b:company:{step}"
        async with self.db.effect_lock(key, KEY) as (conn, saved):
            if saved and saved.status == "completed":
                done = saved.result or {}
                return done.get("kept"), float(done.get("price_usd") or 0)
            placed = (saved.result or {}) if saved else {}
            if saved is None:
                await self.db.start_effect(conn, execution_key=key, operation=KEY)
            if not placed.get("conversation_id"):
                if not placed.get("reserved") and not await self._reserve(run, conn, key, max_usd):
                    # The project's daily guard on Delegate spend: nothing is ordered.
                    await self.db.complete_effect(
                        conn,
                        execution_key=key,
                        result={"kept": None, "price_usd": 0, "error": "daily_limit"},
                    )
                    return None, 0.0
                try:
                    # The receipt's key is the order's idempotency key: placing it again after
                    # a crash returns the same order.
                    placed = await self.delegate.order(
                        service, task_input, max_usd=max_usd, idempotency_key=key, scope=scope
                    )
                except DelegateError as error:
                    if error.code == "unavailable":
                        raise  # no answer: the order may exist, and the retry finds it
                    await self.db.complete_effect(
                        conn,
                        execution_key=key,
                        result={"kept": None, "price_usd": 0, "error": error.code},
                    )
                    return None, 0.0
                await self.db.save_effect_progress(conn, execution_key=key, result=placed)
        view = {"state": "running"}
        deadline = asyncio.get_running_loop().time() + rb2b_company.JOB_SECONDS
        async with _beating({"step": step}):
            while view["state"] == "running" and asyncio.get_running_loop().time() < deadline:
                view = await self.delegate.result(placed["conversation_id"], wait=30)
        delivered = view["state"] == "delivered"
        price = float(placed["price_usd"]) if view["state"] != "failed" else 0.0
        result = {
            **placed,
            "kept": keep(view["result"]) if delivered else None,
            # Delegate refunds a failed job; one still running when Tin stopped waiting may
            # still be charged, so it counts.
            "price_usd": price,
            "state": view["state"],
        }
        async with self.db.effect_lock(key, KEY) as (conn, saved):
            if saved and saved.status == "completed":
                done = saved.result or {}
                return done.get("kept"), float(done.get("price_usd") or 0)
            await self.db.complete_effect(conn, execution_key=key, result=result)
        return result["kept"], price

    async def _own(self, run) -> set[str]:
        async with self.db.pool.acquire() as conn:
            return await rb2b_company.own_hosts(conn, run.project_id)

    async def _intent_due(self, run, *names: str | None) -> None:
        """The visit counts in the intent of everyone the team knows at the company."""

        async with self.db.pool.acquire() as conn:
            await people_intent.company_due(conn, run.project_id, *names)

    async def _judged_before(self, run, site: str | None, name: str | None) -> dict | None:
        """The same company's verdict within the week, by its website, else by its name."""

        row = await self.db.pool.fetchrow(
            """SELECT id, company FROM rb2b_visits
               WHERE project_id = $1 AND id <> $2 AND kind = 'company'
                 AND CASE WHEN $3::text IS NOT NULL THEN company->>'site' = $3
                          ELSE company->>'site' IS NULL
                               AND lower(company->>'name') = lower($5::text) END
                 AND company->>'judged' = 'true'
                 AND company->>'repeat_of' IS NULL
                 -- One judged before the 0 to 4 company level is judged again.
                 AND company ? 'level'
                 AND received_at > now() - make_interval(days => $4)
               ORDER BY received_at DESC LIMIT 1""",
            run.project_id,
            UUID(str(run.input["visit_id"])),
            site,
            rb2b_company.REPEAT_DAYS,
            name,
        )
        return {**_document(row["company"]), "visit_id": str(row["id"])} if row else None

    async def _posted_before(self, run, company: dict) -> bool:
        """Whether another visit from this company had a post within the week."""

        return await self.db.pool.fetchval(
            """SELECT EXISTS (
                   SELECT 1 FROM rb2b_slack_posts p
                   JOIN rb2b_visits v ON v.project_id = p.project_id
                    AND p.post_key = 'company:' || v.run_id::text
                   WHERE p.project_id = $1 AND v.run_id <> $2 AND p.status <> 'failed'
                     AND p.created_at > now() - make_interval(days => $3)
                     AND CASE WHEN $4::text IS NOT NULL THEN v.company->>'site' = $4
                              ELSE lower(v.company->>'name') = lower($5::text) END)""",
            run.project_id,
            run.id,
            rb2b_company.REPEAT_DAYS,
            company.get("site"),
            company.get("name"),
        )

    @activity.defn(name="rb2b_company_judge")
    async def judge(self, run_id: str) -> dict:
        """Whether the company is worth chasing, how well it fits, what happened there lately,
        and whom to look for."""

        run = await self._active(run_id)
        await self._progress(run, "judge", 2, "Judging the company the visit came from")
        found = rb2b.lead(_payload(await self._visit(run)))
        own = await self._own(run)
        facts = rb2b_company.facts(found, own)
        site = rb2b_company.domain(found["website"])
        about = {
            "name": found["company"],
            "site": rb2b_company.domain(found["website"]),
            "linkedin_page": found["linkedin"],
            "industry": found["industry"],
            "employees": found["employees"],
            "location": found["location"],
            # Shown in Slack as the model read them: a path on the project's site, a channel.
            "page": facts.get("page"),
            "came_from": facts.get("came_from"),
        }
        about = {key: value for key, value in about.items() if value}
        if earlier := await self._judged_before(run, about.get("site"), about.get("name")):
            # The same company again within the week: its verdict and people stand, nothing
            # is bought again and nothing is posted again.
            kept = {key: earlier[key] for key in rb2b_company.REUSED if key in earlier}
            await self._keep_company(run, {**about, **kept, "repeat_of": earlier["visit_id"]})
            await self._intent_due(run, found["company"], kept.get("now_part_of"))
            return {"worth": False}
        project = await self.db.get_project(run.project_id)
        icp = await people_icp.read_icp(self.storage, project)
        if not people_rating.available(self.router) or not icp.get("profiles"):
            await self._keep_company(run, about)
            await self._intent_due(run, found["company"])
            return {"worth": False}
        if site:
            # Whether the site still opens, and where it lands: kept, so a retry asks once.
            checked = (await self._company(run)).get("site_check")
            if checked is None:
                async with _beating({"step": "site"}):
                    checked = await self.site_check(site)
                await self._keep_company(run, {"site_check": checked})
            about["site_check"] = checked
            facts = rb2b_company.facts(found, own, checked)
        text = await people_rating.icp_text(self.storage, project, icp)
        async with self.db.pool.acquire() as conn:
            known = await people_signals.at_company(conn, run.project_id, found["company"])
        output = await self._ask(
            run,
            "judge",
            WebSearchRequest(
                system=rb2b_company.judge_instructions(icp["profiles"]),
                messages=(
                    ModelMessage(
                        role=MessageRole.USER,
                        content=rb2b_company.judge_input(text, facts, known),
                    ),
                ),
                output_schema=rb2b_company.judge_schema(icp["profiles"]),
                output_schema_name="company_verdict",
                max_output_tokens=people_icp.MAX_OUTPUT_TOKENS,
                reasoning_effort=people_icp.REASONING,
                web_search_calls=rb2b_company.JUDGE_SEARCHES,
            ),
        )
        judged = rb2b_company.verdict(output, icp["profiles"])
        await self._keep_company(run, {**about, **(judged or {}), "judged": judged is not None})
        await self._intent_due(run, found["company"], (judged or {}).get("now_part_of"))
        return {"worth": bool(judged and judged["worth"])}

    @activity.defn(name="rb2b_company_find")
    async def find(self, run_id: str) -> dict:
        """Up to PICKED people to contact there, each checked against their LinkedIn profile,
        kept in People."""

        run = await self._active(run_id)
        company = await self._company(run)
        if isinstance(company.get("people"), list):
            return {"people": len(company["people"])}
        await self._progress(run, "find", 3, "Looking for people to contact there")
        name = company.get("name") or ""
        # Where its people work now: the owner's domain, once the company was bought.
        site = company.get("people_domain") or company.get("site")
        why = None
        if self.delegate is None:
            why = "no people search"
        elif not site or not company.get("titles") or not name:
            why = "no website or titles"
        elif await self._spent_today(run) + rb2b_company.MOST_PER_COMPANY > (
            rb2b_company.DELEGATE_USD_PER_DAY
        ):
            why = "daily_limit"
        if why:
            await self._keep_company(
                run, {"people": [], "found": 0, "spent_usd": 0, "not_looked": why}
            )
            return {"people": 0}
        titles = company["titles"]
        listed, spent = await self._hire(
            run,
            "finder",
            rb2b_company.FINDER,
            rb2b_company.finder_input(site, titles),
            rb2b_company.FINDER_MAX_USD,
            rb2b_company.candidates,
        )
        people = listed or []
        if company.get("unit"):
            # At a large owner, the unit's name in people's titles finds them in it.
            listed, cost = await self._hire(
                run,
                "unit",
                rb2b_company.FINDER,
                rb2b_company.unit_input(site, company["unit"]),
                rb2b_company.FINDER_MAX_USD,
                rb2b_company.candidates,
            )
            seen = {person["linkedin"] for person in people}
            people += [person for person in listed or [] if person["linkedin"] not in seen]
            people, spent = people[: rb2b_company.CANDIDATES], spent + cost
        if not people:
            listed, cost = await self._hire(
                run,
                "search",
                rb2b_company.SEARCH,
                rb2b_company.search_input(site, titles),
                rb2b_company.SEARCH_MAX_USD,
                rb2b_company.candidates,
            )
            people, spent = listed or [], spent + cost
        chosen = people[: rb2b_company.SHORTLIST]
        project = await self.db.get_project(run.project_id)
        icp = await people_icp.read_icp(self.storage, project)
        text = await people_rating.icp_text(self.storage, project, icp) if icp else ""
        visit = rb2b_company.facts(
            rb2b.lead(_payload(await self._visit(run))),
            await self._own(run),
            company.get("site_check"),
        )
        if len(people) > 1:
            # Even a short list is looked at: the same person can be listed twice.
            output = await self._ask(
                run,
                "pick",
                ModelRequest(
                    system=rb2b_company.pick_instructions(),
                    messages=(
                        ModelMessage(
                            role=MessageRole.USER,
                            content=rb2b_company.pick_input(text, visit, company, people),
                        ),
                    ),
                    output_schema=rb2b_company.pick_schema(),
                    output_schema_name="people_to_contact",
                    max_output_tokens=8000,
                    reasoning_effort=people_icp.REASONING,
                ),
            )
            numbers = rb2b_company.picked(output, len(people))
            # An unusable answer still leaves the list's first few to check.
            chosen = [people[n] for n in numbers] if numbers is not None else chosen
        reads: dict = {}
        if chosen:
            page = company.get("linkedin_page")
            owner = company.get("now_part_of")
            reads, cost = await self._hire(
                run,
                "profiles",
                rb2b_company.PROFILES,
                rb2b_company.profiles_input([person["linkedin"] for person in chosen]),
                rb2b_company.PROFILES_MAX_USD,
                lambda payload: rb2b_company.checked(payload, name, page, owner),
                # The profile read prices by how many profiles it reads.
                scope={"requested_items": len(chosen)},
            )
            reads, spent = reads or {}, spent + cost
        here = []
        for person in chosen:
            read = reads.get(person["linkedin"])
            if read is not None and not read["current"]:
                continue  # their profile shows they left
            here.append({**person, **(read or {}), "checked": read is not None})
        kept, ratings, dropped = here[: rb2b_company.PICKED], {}, []
        async with self.db.pool.acquire() as conn:
            known = await people_signals.at_company(conn, run.project_id, name)
        if here and icp.get("profiles") and people_rating.available(self.router):
            decided = rb2b_company.reviewed(
                await self._ask(
                    run,
                    "review",
                    WebSearchRequest(
                        system=rb2b_company.review_instructions(icp["profiles"]),
                        messages=(
                            ModelMessage(
                                role=MessageRole.USER,
                                content=rb2b_company.review_input(
                                    text, visit, company, here, known
                                ),
                            ),
                        ),
                        output_schema=rb2b_company.review_schema(icp["profiles"]),
                        output_schema_name="people_reviewed",
                        max_output_tokens=people_icp.MAX_OUTPUT_TOKENS,
                        reasoning_effort=people_icp.REASONING,
                        web_search_calls=people_icp.SEARCHES,
                    ),
                ),
                len(here),
                icp["profiles"],
            )
            if decided is not None:
                # Those it would contact, best first; anyone it didn't mention isn't kept.
                kept = [here[item["index"]] for item in decided if item["contact"]]
                kept = kept[: rb2b_company.PICKED]
                ratings = {
                    here[item["index"]]["linkedin"]: item["values"]
                    for item in decided
                    if item["contact"] and item["values"]
                }
                dropped = [
                    {"name": here[item["index"]]["name"], "why": item["why"]}
                    for item in decided
                    if not item["contact"]
                ]
        definition = people_rating.definition_for(icp) if icp.get("definition") else ""
        ids = await self._people(run, company, kept, ratings=ratings, definition=definition)
        await self._keep_company(
            run,
            {
                "people": [str(record_id) for record_id in ids],
                "found": len(people),
                "left": sum(1 for read in reads.values() if not read["current"]),
                "dropped": dropped,
                "spent_usd": round(spent, 6),
            },
        )
        return {"people": len(ids)}

    async def _people(
        self, run, company: dict, kept: list[dict], *, ratings=None, definition: str = ""
    ) -> list[UUID]:
        """Each person in People, with what nobody set yet, the company's visit, and the
        review's rating when it gave one (written after the visit, so it is current). Someone
        Tin already knew something about is left to the one rater, which reads all of it."""

        found = rb2b.lead(_payload(await self._visit(run)))
        if found["at"] is None:
            found["at"] = (await self._visit(run))["received_at"]
        ids: list[UUID] = []
        own = await self._own(run)
        # The company's visit as PostHog shows it: pages, time on each and the recording.
        seen = await self._posthog_visit(run, found) if kept else None
        async with self.db.pool.acquire() as conn, conn.transaction():
            await records.ensure_fields(conn, run.project_id)
            for person in kept:
                identifiers = records.linkedin_identifiers(person["linkedin"])
                record_id = await records.upsert_person(
                    conn, run.project_id, identifiers, source=rb2b.SOURCE, run_id=run.id
                )
                if record_id is None:
                    continue  # someone the team asked Tin to forget
                record_id = await records.current(conn, run.project_id, record_id)
                have = {
                    row["field"]
                    for row in await conn.fetch(
                        """SELECT field FROM record_values WHERE record_id = $1
                           AND (value_text IS NOT NULL OR value_number IS NOT NULL)""",
                        record_id,
                    )
                }
                known = await conn.fetchval(
                    """SELECT EXISTS (SELECT 1 FROM record_events e JOIN records r
                                      ON r.id = e.record_id
                                      WHERE r.id = $1 OR r.merged_into = $1)
                           OR EXISTS (SELECT 1 FROM record_notes WHERE record_id = $1)
                           OR EXISTS (SELECT 1 FROM record_tags WHERE record_id = $1)""",
                    record_id,
                )
                values = [
                    value
                    for value in rb2b_company.person_values(person, company["name"])
                    if value.field not in have
                ]
                if values:
                    await records.set_values(
                        conn,
                        run.project_id,
                        record_id,
                        values,
                        set_by_kind="run",
                        set_by=str(run.id),
                    )
                await records.add_event(
                    conn,
                    run.project_id,
                    record_id,
                    kind="visited",
                    event_key=f"rb2b-company:{run.input['visit_id']}:{record_id}",
                    occurred_at=found["at"],
                    detail=rb2b_company.visit_detail(found, company["name"], company, own, seen),
                    run_id=run.id,
                )
                rating = (ratings or {}).get(person["linkedin"])
                if rating and definition and not known:
                    rating = people_icp.rated_on(rating, await people_icp.about(conn, record_id))
                    await records.set_values(
                        conn,
                        run.project_id,
                        record_id,
                        rating,
                        set_by_kind="run",
                        set_by=str(run.id),
                        definition=definition,
                        refresh=True,
                    )
                ids.append(record_id)
        return ids

    @activity.defn(name="rb2b_company_rate")
    async def rate_people(self, run_id: str) -> None:
        """The people found, rated by the one ICP rater."""

        run = await self._active(run_id)
        ids = (await self._company(run)).get("people") or []
        if not ids or not people_rating.available(self.router):
            return
        project = await self.db.get_project(run.project_id)
        icp = await people_icp.read_icp(self.storage, project)
        if not icp.get("profiles"):
            return
        await self._progress(run, "rate", 4, "Rating the people found there")
        text = await people_rating.icp_text(self.storage, project, icp)
        await asyncio.gather(
            *(
                people_rating.rate_unrated(
                    self.db,
                    self.router,
                    run,
                    text=text,
                    profiles=icp["profiles"],
                    definition=people_rating.definition_for(icp),
                    operation=KEY,
                    step="rb2b",
                    only=UUID(record_id),
                    heartbeat=_heartbeat,
                )
                for record_id in ids
            )
        )
        # The good and strong fits among them get their phone numbers on file (lead_phones).
        await asyncio.gather(
            *(
                lead_phones.look_up_wanted(
                    self.db,
                    self.delegate,
                    run.project_id,
                    run_id=run.id,
                    seconds=PHONE_SECONDS,
                    only=UUID(record_id),
                    heartbeat=_heartbeat,
                )
                for record_id in ids
            )
        )

    @activity.defn(name="rb2b_company_notify")
    async def notify_company(self, run_id: str) -> None:
        """A post for the strong and good fits Tin found at a company RB2B matched, when the
        visit read a page that counts, with a connection request to each from the project's
        alert sender (rb2b_alerts). A company of the right type where nobody fits gets one
        without a contact, once a week at most. Nobody posted before is posted again. The rest
        wait for the evening digest."""

        run = await self._active(run_id)
        place = await rb2b_slack.destination(self.db, self.settings, run.project_id)
        if place is None:
            return
        company = await self._company(run)
        alerts = await rb2b_alerts.settings_of(self.db, run.project_id)
        payload = _payload(await self._visit(run))
        page = company.get("page")
        if not rb2b_alerts.counts([page] if page else [], alerts.pages):
            return
        people: list[dict[str, Any]] = []
        async with self.db.pool.acquire() as conn:
            for record_id in company.get("people") or []:
                found = await records.people(conn, run.project_id, only=UUID(record_id))
                people += [p for p in found if rb2b_slack.posted(rb2b_slack._fit(p))]
        alone = (
            company.get("worth")
            and (company.get("level") or 0) >= rb2b_company.POSTED_LEVEL
            and not people
            and not await self._posted_before(run, company)
        )
        if not people and not alone:
            return
        people.sort(key=lambda person: -(rb2b_slack._fit(person) or 0))
        words = rb2b_alerts.page_words(page)
        project = await self.db.get_project(run.project_id)
        await self._progress(run, "notify", 5, "Posting the company in Slack")
        outcome = await rb2b_alerts.post(
            self.db,
            self.integrations.slack,
            place=place,
            project_id=run.project_id,
            key=f"company:{run.id}",
            alert={
                "kind": "company",
                "company": company.get("name") or rb2b.lead(payload).get("company") or "",
                "people": [rb2b_slack.alert_person(person) for person in people],
                "looked": not company.get("not_looked"),
                "did": f"read {words}" if words else "visited the site",
                "source": rb2b_alerts.label_words(company.get("came_from")),
                "facts": rb2b_alerts.facts(payload),
            },
            settings=alerts,
            ask=self._asker(run, alerts),
            on=rb2b_alerts._day(getattr(project, "timezone", None)),
        )
        rb2b_slack.retry_refused(outcome)
