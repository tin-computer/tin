"""Activities for `people.triggers`: read each lead's profile, then each company once, then list
what was found. Every step is on a receipt of the run, so a retry goes on where it stopped."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import weakref
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from temporalio import activity
from temporalio.exceptions import ApplicationError

from tin_lite import model_logs, people_icp, people_rating, people_triggers
from tin_lite import people_records as records
from tin_lite import people_triggers_sources as sources
from tin_lite.failures import failure_projection, split_failure_input
from tin_lite.model_providers import ModelOutputTruncated, ModelProviderError
from tin_lite.model_usage import model_usage_scope
from tin_lite.organic_audit_publication import publish_artifacts
from tin_lite.people_intent import company_key
from tin_lite.people_records import Value

logger = logging.getLogger(__name__)

KEY = people_triggers.KEY
STEPS = 3
# How often the workflow tries each of these activities.
ATTEMPTS = 3
# How long one round starts new work, inside its activity's hour: what it started then finishes.
ROUND_SECONDS = 12 * 60
PROFILES_AT_ONCE = 4
COMPANIES_AT_ONCE = 3
# A call on the Flex tier answers in 1 to 15 minutes and holds a database connection meanwhile,
# so this job makes two at a time, within people_rating's slots.
MODEL_CALLS = 2
FLEX_SECONDS, STANDARD_SECONDS = 10 * 60, 3 * 60
# Before the second and the third try, off the slot.
WAITS = (0, 30, 60)
FALLBACK = (
    "Tin couldn't finish reading your leads' companies. Starting it again continues without paying "
    "twice for what it read."
)
_calls: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _heartbeat(detail) -> None:
    if activity.in_activity():
        activity.heartbeat(detail)


def _model_calls() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    calls = _calls.get(loop)
    if calls is None:
        calls = _calls[loop] = asyncio.Semaphore(MODEL_CALLS)
    return calls


def _document(value: Any) -> dict[str, Any]:
    found = json.loads(value) if isinstance(value, str) else value
    return found if isinstance(found, dict) else {}


async def _each(items: list, work: Callable[[Any], Awaitable[None]], at_once: int) -> bool:
    """Run `work` over the items, a few at once, starting none after ROUND_SECONDS or once the
    daily guard holds an order; whether it did. The first error is raised when what runs is
    done: its receipts keep the rest."""

    loop = asyncio.get_running_loop()
    stop, waiting = loop.time() + ROUND_SECONDS, iter(items)
    held, errors = False, []

    async def one() -> None:
        nonlocal held
        for item in waiting:
            if held or errors or loop.time() >= stop:
                return
            try:
                await work(item)
            except sources.Held:
                held = True
            except Exception as error:
                errors.append(error)

    async def beat() -> None:
        while True:
            _heartbeat({"step": "reading"})
            await asyncio.sleep(30)

    beating = asyncio.create_task(beat())
    try:
        await asyncio.gather(*(one() for _ in range(at_once)))
    finally:
        beating.cancel()
    if errors:
        raise errors[0]
    return held


class PeopleTriggersActivities:
    def __init__(self, *, database, storage, router, delegate=None, reader_factory=None):
        self.db, self.storage, self.router = database, storage, router
        self.delegate, self._reader_factory = delegate, reader_factory

    def _reader(self):
        if self._reader_factory is not None:
            return self._reader_factory()
        from tin_lite.blog_share import USER_AGENT
        from tin_lite.intel_fetch.http import PublicReader

        return PublicReader(user_agent=USER_AGENT)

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

    async def _receipts(self, run, kind: str) -> dict[str, dict]:
        """This run's finished receipts of one kind (lead or company), by what they are about."""

        prefix = f"{run.id}:people_triggers:{kind}:"
        rows = await self.db.pool.fetch(
            "SELECT execution_key, result FROM effect_receipts "
            "WHERE execution_key LIKE $1 AND status = 'completed'",
            prefix + "%",
        )
        return {row["execution_key"].removeprefix(prefix): _document(row["result"]) for row in rows}

    async def _save(self, conn, run, kind: str, about: str, result: dict) -> None:
        key = f"{run.id}:people_triggers:{kind}:{about}"
        await self.db.start_effect(conn, execution_key=key, operation=KEY)
        await self.db.complete_effect(conn, execution_key=key, result=result)

    async def _leads(self, run) -> list[UUID]:
        """Whom this run reads, best fit first, fixed when it starts."""

        key = f"{run.id}:people_triggers:leads"
        given = people_triggers.inputs(run.input)
        async with self.db.effect_lock(key, KEY) as (conn, saved):
            if saved and saved.status == "completed":
                return [UUID(value) for value in (saved.result or {})["leads"]]
            await records.ensure_fields(conn, run.project_id)
            rows = await conn.fetch(
                """SELECT r.id FROM records r
                   JOIN record_values f ON f.record_id = r.id AND f.field = $2
                   WHERE r.project_id = $1 AND r.merged_into IS NULL
                     AND r.lead_status = 'open' AND f.value_number >= $3
                     AND NOT EXISTS (SELECT 1 FROM record_values v WHERE v.record_id = r.id
                                     AND v.field = 'customer' AND v.value_text = 'yes')
                     AND (EXISTS (SELECT 1 FROM record_identifiers i WHERE i.record_id = r.id
                                  AND i.kind IN ('linkedin_slug', 'linkedin_member'))
                          OR EXISTS (SELECT 1 FROM record_values v WHERE v.record_id = r.id
                                     AND v.field = 'company' AND v.value_text IS NOT NULL))
                   ORDER BY f.value_number DESC, r.created_at, r.id LIMIT $4""",
                run.project_id,
                people_icp.FIT,
                given["fit_min"],
                given["limit"],
            )
            leads = [row["id"] for row in rows]
            await self.db.start_effect(conn, execution_key=key, operation=KEY)
            await self.db.complete_effect(
                conn, execution_key=key, result={"leads": [str(lead) for lead in leads]}
            )
        return leads

    async def _person(self, conn, record_id: UUID) -> dict[str, Any] | None:
        """What this job needs of one person, or None once they are forgotten or merged."""

        if not await conn.fetchval(
            "SELECT 1 FROM records WHERE id = $1 AND merged_into IS NULL", record_id
        ):
            return None
        rows = await conn.fetch(
            """SELECT field, value_text, value_number, set_by_kind, set_at FROM record_values
               WHERE record_id = $1 AND (value_text IS NOT NULL OR value_number IS NOT NULL)""",
            record_id,
        )
        fields = {row["field"]: row for row in rows}
        identifiers = {
            row["kind"]: row["value"]
            for row in await conn.fetch(
                "SELECT kind, value FROM record_identifiers WHERE record_id = $1 "
                "AND kind IN ('linkedin_slug', 'linkedin_member')",
                record_id,
            )
        }

        def text(field: str) -> str:
            return (fields[field]["value_text"] or "") if field in fields else ""

        company = fields.get("company")
        return {
            "id": record_id,
            "url": records.profile_link(identifiers),
            "name": text("name"),
            "title": text("position"),
            "domain": text("company_domain"),
            "has": set(fields),
            "company": {
                "name": company["value_text"],
                "by_member": company["set_by_kind"] == "member",
                "since": f"{company['set_at']:%Y-%m}",
            }
            if company and company["value_text"]
            else None,
        }

    async def _facts(self, run, person: dict) -> dict[str, Any] | None:
        if not person["url"]:
            return None
        answer = await sources.profile(
            self.db, self.delegate, run.project_id, person["id"], person["url"], _month(run)
        )
        return sources.profile_facts(answer.artifacts) if answer.state == "delivered" else None

    @activity.defn(name="people_triggers_profiles")
    async def profiles(self, run_id: str) -> dict:
        """One round of reading leads' profiles and settling which company each is at."""

        run = await self._active(run_id)
        await self.db.mark_run_running(run.id)
        project = await self.db.get_project(run.project_id)
        icp = await people_icp.read_icp(self.storage, project)
        counts = {
            "available": self.delegate is not None
            and self.router is not None
            and people_triggers.ROUTE.provider in self.router.configured_providers,
            "has_icp": bool(icp.get("path") and icp.get("definition")),
            "leads": 0,
            "left": 0,
            "held": "",
        }
        if not (counts["available"] and counts["has_icp"]):
            return counts
        others = await self.db.pool.fetchval(
            """SELECT count(*) FROM workflow_runs
               WHERE project_id = $1 AND executor = $2 AND id <> $3
                 AND status IN ('pending', 'running') AND created_at < $4""",
            run.project_id,
            KEY,
            run.id,
            run.created_at,
        )
        if others:
            return {**counts, "held": "running"}
        leads = await self._leads(run)
        await self._progress(run, "profiles", 1, "Reading your leads' profiles")
        done = await self._receipts(run, "lead")

        async def one(record_id: UUID) -> None:
            await self._lead(run, record_id)

        waiting = [lead for lead in leads if str(lead) not in done]
        held = await _each(waiting, one, PROFILES_AT_ONCE)
        done = await self._receipts(run, "lead")
        return {
            **counts,
            "leads": len(leads),
            "left": sum(1 for lead in leads if str(lead) not in done),
            "held": "daily" if held else "",
        }

    async def _lead(self, run, record_id: UUID) -> None:
        dry = people_triggers.inputs(run.input)["dry_run"]
        async with self.db.pool.acquire() as conn:
            if not dry:
                # The company their headline names, when nothing else gave one.
                await records.fill_company(
                    conn, run.project_id, record_id, set_by=records.COMPANY_WRITER
                )
            person = await self._person(conn, record_id)
        if person is None:
            async with self.db.pool.acquire() as conn:
                await self._save(conn, run, "lead", str(record_id), {"how": "none"})
            return
        facts = await self._facts(run, person)
        at = sources.employer(facts, person["company"])
        at |= {"school": bool(facts and facts["school"]) and at["how"] == "page"}
        at["was"] = person["company"]["name"] if at["moved"] and person["company"] else ""
        async with self.db.pool.acquire() as conn, conn.transaction():
            if not dry and at["how"] in ("page", "name") and (at["moved"] or not person["company"]):
                values = [Value("company", at["name"], "From their LinkedIn profile")]
                if facts and facts["title"]:
                    values.append(Value("position", facts["title"], "From their LinkedIn profile"))
                if at["moved"]:
                    # News of the company they left says nothing about them now. The new
                    # company makes their rating due, so the next people.rate reads it.
                    values += [
                        Value(people_triggers.TRIGGER, None),
                        Value(people_triggers.DOMAIN, None),
                        Value(people_triggers.LINKEDIN, None),
                    ]
                await self._write(conn, run, record_id, values)
            await self._save(conn, run, "lead", str(record_id), at)

    async def _write(self, conn, run, record_id: UUID, values: list[Value]) -> None:
        try:
            await records.set_values(
                conn, run.project_id, record_id, values, set_by_kind="run", set_by=str(run.id)
            )
        except records.RecordError as error:
            # The founder forgot this person while the run read about them.
            if error.code != "record_gone":
                raise

    @activity.defn(name="people_triggers_companies")
    async def companies(self, run_id: str) -> dict:
        """One round of reading companies, each once with every lead there."""

        run = await self._active(run_id)
        await self._progress(run, "companies", 2, "Reading what happened at their companies")
        project = await self.db.get_project(run.project_id)
        icp = await people_icp.read_icp(self.storage, project)
        if not icp:
            raise ApplicationError("strategy/ICP.md is gone.", non_retryable=True)
        text = await people_rating.icp_text(self.storage, project, icp)
        roles = people_triggers.role_families(
            await self.storage.read_canonical_artifact_if_exists(
                repo_id=project.state_repo_id,
                commit_sha=icp["revision"],
                path=people_triggers.ROLES_PATH,
            )
        )
        found = await self._receipts(run, "lead")
        leads = [str(lead) for lead in await self._leads(run) if str(lead) in found]
        groups = grouped([{"record_id": lead, **found[lead]} for lead in leads])
        done = await self._receipts(run, "company")
        reader = self._reader()

        async def one(group: dict) -> None:
            try:
                await self._company(run, group, text, roles, reader)
            except sources.Held:
                raise
            except Exception:
                # One company whose pages Tin can't handle never fails the others' month: after
                # the activity's own retries it is listed as not read.
                if not activity.in_activity() or activity.info().attempt < ATTEMPTS:
                    raise
                logger.exception("Company news failed for run %s", run.id)
                async with self.db.pool.acquire() as conn:
                    await self._save(conn, run, "company", group["hash"], unread(group))

        waiting = [group for group in groups if group["hash"] not in done]
        try:
            held = await _each(waiting, one, COMPANIES_AT_ONCE)
        finally:
            close = getattr(reader, "aclose", None)
            if close:
                await close()
        done = await self._receipts(run, "company")
        left = sum(1 for group in groups if group["hash"] not in done)
        return {"left": left, "held": "daily" if held else ""}

    async def _company(self, run, group: dict, icp: str, roles: dict, reader) -> None:
        given, today = people_triggers.inputs(run.input), people_triggers.today_utc()
        async with self.db.pool.acquire() as conn:
            state = _document(
                await conn.fetchval(
                    "SELECT state FROM people_trigger_companies "
                    "WHERE project_id = $1 AND company_key = $2",
                    run.project_id,
                    group["key"],
                )
            )
            people = [
                person
                for lead in group["leads"][: people_triggers.LEADS]
                if (person := await self._person(conn, UUID(lead["record_id"])))
            ]
        leads, countries = [], set()
        for person in people:
            facts = await self._facts(run, person) or {}
            countries.add(facts.get("country") or "")
            leads.append(
                {
                    "record_id": str(person["id"]),
                    "name": person["name"],
                    "title": person["title"] or facts.get("title") or "",
                    # A second current role's start says nothing about this company.
                    "role_started_at": (facts.get("role_started_at") or "")
                    if group["how"] == "page"
                    else "",
                    "posts": facts.get("posts") or [],
                    "profile_url": person["url"],
                }
            )
        seen = set() if given["full"] else set(state.get("seen") or [])
        before = {key: state.get(key) for key in ("news_on",)}
        company = sources.Company(
            db=self.db,
            delegate=self.delegate,
            reader=reader,
            project_id=run.project_id,
            key=group["key"],
            month=_month(run),
            today=today,
            state=state,
            name=group["name"],
            slug=group["slug"],
            how=group["how"],
            school=group["school"],
            countries=frozenset(countries - {""}),
            stored_domain=next((person["domain"] for person in people if person["domain"]), ""),
            seen=seen,
        )
        about, rows = await company.read(roles)
        state = company.state
        old = people_triggers.standing(
            state.get("lines") or [], today=today, listed=people_triggers.open_jobs(rows)
        )
        sent, ids = people_triggers.bundle(
            about, leads, rows, seen=seen, lines=[] if given["full"] else old, today=today
        )
        outcome, new, own = "nothing_new", [], {}
        if ids:
            outcome, output = await self._ask(run, group["hash"], sent, icp, today, company)
            if output is not None:
                new, own = people_triggers.checked(output, sent, leads, today=today)
                new = people_triggers.with_jobs(new, rows)
        read = outcome in ("nothing_new", "read")
        lines = people_triggers.joined(new, [] if given["full"] and outcome == "read" else old)
        if read:
            kept = [value for value in state.get("seen") or [] if value not in ids]
            state |= {
                "lines": lines,
                "seen": [*kept, *ids][-people_triggers.SEEN :],
                "read_on": today.isoformat(),
            }
        else:
            # What the model never read is not marked read, so the next run sends it.
            state |= before
        result = {
            "name": group["name"],
            "outcome": outcome,
            "unsure": company.unsure,
            "ceiling": company.ceiling or outcome == "ceiling",
            "usd": round(company.usd, 5),
            "failed": company.failed,
            "leads": len(group["leads"]),
            "lines": [
                {**{key: line[key] for key in ("what", "on", "url")}, "new": line in new}
                for line in lines
            ],
            "own_posts": [post for posts in own.values() for post in posts],
        }
        async with self.db.pool.acquire() as conn, conn.transaction():
            if not given["dry_run"]:
                if read:
                    for person in people:
                        await self._news(conn, run, person, company, lines, own, today)
                await conn.execute(
                    """INSERT INTO people_trigger_companies (project_id, company_key, state)
                       VALUES ($1, $2, $3::jsonb)
                       ON CONFLICT (project_id, company_key)
                       DO UPDATE SET state = EXCLUDED.state, updated_at = now()""",
                    run.project_id,
                    group["key"],
                    json.dumps(state),
                )
            await self._save(conn, run, "company", group["hash"], result)

    async def _news(self, conn, run, person, company, lines, own, today: date) -> None:
        """One lead's company news and own posts, next to the rater's lines."""

        lead = str(person["id"])
        now = await people_triggers.news_of(conn, person["id"])
        posts = await people_triggers.detail_of(conn, person["id"], people_triggers.OWN)
        merged = people_triggers.merge(
            now.get("triggers") or [],
            people_triggers.for_lead(lines, lead),
            job=True,
            today=today,
        )
        values = [
            people_triggers.news_value(merged, checked_on=today.isoformat()),
            people_triggers.own_value(
                [*own.get(lead, []), *(posts.get("posts") or [])], today=today
            ),
        ]
        if company.domain:
            values.append(Value(people_triggers.DOMAIN, company.domain, "Their company's website"))
        if company.slug:
            url = f"https://www.linkedin.com/company/{company.slug}"
            values.append(Value(people_triggers.LINKEDIN, url, "Their company's page"))
        page = company.state.get("page") or {}
        # RB2B's or a teammate's own answer to these stays.
        if page.get("headcount") and "company_staff" not in person["has"]:
            values.append(Value("company_staff", page["headcount"], "From their LinkedIn page"))
        if page.get("industry") and "industry" not in person["has"]:
            values.append(Value("industry", page["industry"], "From their LinkedIn page"))
        await self._write(conn, run, person["id"], values)

    async def _ask(
        self, run, about: str, sent: dict, icp: str, today: date, company: sources.Company
    ) -> tuple[str, dict | None]:
        """(read, the answer), or why there is none: no_answer or ceiling. Two tries on the Flex
        tier at half the price, then one on Standard; each on its own receipt, and one that was
        started and never settled isn't bought again."""

        for attempt, wait in enumerate(WAITS):
            flex = attempt < len(WAITS) - 1
            asked = people_triggers.request(sent, icp, today=today, flex=flex)
            if company.usd + people_triggers.most_usd(asked, today=today) > sources.COMPANY_USD:
                return "ceiling", None
            key = f"{run.id}:people_triggers:model:{about}:{attempt + 1}"
            saved = await self.db.get_effect(key)
            if saved is None and wait:
                await asyncio.sleep(wait)
            usage = f"people_triggers:{about}:{attempt + 1}"
            seconds = FLEX_SECONDS if flex else STANDARD_SECONDS
            result, failure = None, None
            async with (
                _model_calls(),
                people_rating.model_slot(),
                self.db.effect_lock(key, KEY) as (conn, saved),
            ):
                if saved and saved.status == "completed":
                    output = (saved.result or {}).get("output")
                    if output is not None:
                        return "read", output
                    continue
                if saved:
                    return "no_answer", None
                await self.db.start_effect(conn, execution_key=key, operation=KEY)
                try:
                    with model_usage_scope(run_id=run.id, step=usage, conn=conn):
                        async with asyncio.timeout(seconds + 15):
                            result = await self.router.generate(
                                people_triggers.ROUTE.key, asked, timeout_seconds=seconds
                            )
                except (ModelProviderError, ModelOutputTruncated, TimeoutError) as error:
                    logger.warning("Company news call failed for run %s: %s", run.id, type(error))
                    failure = error
                output = result.parsed if result is not None else None
                await self.db.complete_effect(conn, execution_key=key, result={"output": output})
            await model_logs.record(
                self.db,
                project_id=run.project_id,
                run_id=run.id,
                step=usage,
                route=people_triggers.ROUTE.key,
                request=asked,
                result=result,
                error=failure,
            )
            if output is not None:
                return "read", output
        return "no_answer", None

    @activity.defn(name="people_triggers_publish")
    async def publish(self, control: dict) -> None:
        """people/triggers.md and the run's one line."""

        run = await self._active(control["run_id"])
        await self._progress(run, "publish", 3, "Listing what Tin found")
        project = await self.db.get_project(run.project_id)
        dry = people_triggers.inputs(run.input)["dry_run"]
        key = f"{run.id}:people_triggers:files"
        async with self.db.effect_lock(key, KEY) as (conn, receipt):
            if receipt and receipt.status == "completed":
                publication = receipt.result
            else:
                if receipt is None:
                    await self.db.start_effect(conn, execution_key=key, operation=KEY)
                companies = sorted(
                    (await self._receipts(run, "company")).values(),
                    key=lambda item: item["name"].casefold(),
                )
                leads = (await self._receipts(run, "lead")).values()
                counts = {
                    **control,
                    "companies": len(companies),
                    "with_line": sum(1 for item in companies if item["lines"]),
                    "failed": sum(item["failed"] for item in companies),
                    "differs": sorted({item["name"] for item in leads if item["how"] == "differs"}),
                    "moved": sorted({item["was"] for item in leads if item.get("was")}),
                    "unsure": [item["name"] for item in companies if item["unsure"]],
                    "ceiling": [item["name"] for item in companies if item["ceiling"]],
                    "no_answer": [i["name"] for i in companies if i["outcome"] == "no_answer"],
                }
                document = people_triggers.report(companies, counts, dry_run=dry)
                async with self.db.project_state_lock(conn, project.id):

                    async def save_intent(value):
                        await self.db.save_publication_intent(conn, execution_key=key, intent=value)

                    async def validate_active():
                        await self._active(run.id, conn=conn)

                    revision = await publish_artifacts(
                        storage=self.storage,
                        repo_id=project.state_repo_id,
                        branch=project.canonical_branch,
                        documents={people_triggers.PATH: document.encode()},
                        paths=people_triggers.PATHS,
                        limits=people_triggers.LIMITS,
                        message=f"{KEY} {run.id} [{key}]",
                        intent=(receipt.result or {}).get("publication") if receipt else None,
                        save_intent=save_intent,
                        validate_active=validate_active,
                        # Tin's own list: each run replaces the last one.
                        replaceable=frozenset(people_triggers.PATHS.values()),
                    )
                publication = {
                    "canonical_commit_sha": revision,
                    "summary": people_triggers.summary(counts, dry_run=dry),
                    "at": datetime.now(UTC).isoformat(),
                }
                await self.db.complete_effect(conn, execution_key=key, result=publication)
        projection = f"{run.id}:people_triggers:projection"
        async with self.db.effect_lock(projection, KEY) as (conn, saved):
            if saved and saved.status == "completed":
                return
            await self.db.start_effect(conn, execution_key=projection, operation=KEY)
            sha = publication["canonical_commit_sha"]
            path = people_triggers.PATH
            await self.db._complete_readonly_report_projection(
                conn,
                execution_key=projection,
                run_id=run.id,
                canonical_commit_sha=sha,
                artifact_path=path,
                artifact_ref=f"code.storage://{project.state_repo_id}@{sha}/{path}",
                summary=publication["summary"],
                workflow_key=KEY,
            )

    @activity.defn(name="people_triggers_failure")
    async def failure(self, argument: str | dict) -> None:
        run_id, passed = split_failure_input(argument)
        run = await self.db.get_run(UUID(str(run_id)))
        if not run or run.executor != KEY:
            return
        await self.db.project_failure(run_id=run.id, **failure_projection(passed, FALLBACK))


def _month(run) -> str:
    """The calendar month a run's lookups are bought for."""

    return f"{run.created_at.astimezone(UTC):%Y-%m}"


def unread(group: dict) -> dict[str, Any]:
    return {
        "name": group["name"],
        "outcome": "no_answer",
        "unsure": False,
        "ceiling": False,
        "usd": 0,
        "failed": 0,
        "leads": len(group["leads"]),
        "lines": [],
        "own_posts": [],
    }


def grouped(leads: list[dict]) -> list[dict]:
    """One group per company, best lead first: {key, hash, name, slug, how, school, leads}. A
    lead known only by the company's name joins the group of a page with that name."""

    groups: dict[str, dict] = {}
    pages: dict[str, str] = {}
    known = [lead for lead in leads if lead["how"] in ("page", "search", "name") and lead["name"]]
    for lead in sorted(known, key=lambda lead: not lead["slug"]):
        bare = company_key(lead["name"])
        key = lead["slug"] or pages.get(bare) or bare
        if lead["slug"]:
            pages.setdefault(bare, key)
        if key not in groups:
            digest = hashlib.sha256(key.encode()).hexdigest()[:24]
            groups[key] = {
                **{field: lead[field] for field in ("name", "slug", "how", "school")},
                "key": key,
                "hash": digest,
                "leads": [],
            }
        groups[key]["leads"].append(lead)
    order = {lead["record_id"]: index for index, lead in enumerate(leads)}
    for group in groups.values():
        group["leads"].sort(key=lambda lead: order[lead["record_id"]])
    return sorted(groups.values(), key=lambda group: order[group["leads"][0]["record_id"]])
