"""Activities for `growth.channel_report` (growth_report.py has the why).

Every outside effect has its receipt: each Delegate job is ordered once under the receipt's key
(Delegate's idempotency key), each DataForSEO request is bought once (the AI answers ledger),
each model call is asked once, and the email is sent once under its execution key. What the run
learns stays on its receipts and on the request's row; Temporal sees the request's ID and small
counts.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from temporalio import activity
from temporalio.exceptions import ApplicationError

from tin_lite import growth_report as gr
from tin_lite import growth_report_evidence as ev
from tin_lite import model_logs, people_rating
from tin_lite.ai_answers_activities import ReceiptLedger, read_result, save_request
from tin_lite.delegate import DelegateError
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

logger = logging.getLogger(__name__)
KEY = gr.KEY
STEPS = 6
AI_STAGE = "growthreport"
SEARCH_STAGE = "growthsearch"
JOB_SECONDS = 360
COMPANY_CONCURRENCY = 3
ORDER_ATTEMPTS = 3
FALLBACK = "Tin couldn't make this Growth Channel Report."
FILES_DIR = "growth-channel-reports/requests"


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


def available(router) -> bool:
    return router is not None and gr.ROUTE.provider in router.configured_providers


class GrowthReportActivities:
    def __init__(
        self,
        *,
        database,
        storage,
        router,
        integrations,
        settings,
        delegate=None,
        reader_factory: Callable[[], Any] | None = None,
        search=None,
    ):
        self.db, self.storage, self.router = database, storage, router
        self.integrations, self.settings, self.delegate = integrations, settings, delegate
        self._reader_factory = reader_factory
        login = getattr(settings, "dataforseo_login", None)
        password = getattr(settings, "dataforseo_password", None)
        self._search = search or (
            (
                lambda query, location: ev.search(
                    login.get_secret_value(),
                    password.get_secret_value(),
                    query,
                    location_code=location,
                )
            )
            if login and password
            else None
        )

    def _reader(self):
        if self._reader_factory is not None:
            return self._reader_factory()
        from tin_lite.blog_share import USER_AGENT
        from tin_lite.intel_fetch.http import PublicReader

        return PublicReader(user_agent=USER_AGENT)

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

    async def _request(self, run) -> dict:
        row = await self.db.pool.fetchrow(
            "SELECT * FROM growth_reports WHERE id = $1 AND project_id = $2",
            UUID(str(run.input["request"])),
            run.project_id,
        )
        if row is None:
            raise ApplicationError("The report request isn't there.", non_retryable=True)
        request = dict(row)
        # The pool has no JSON codec: jsonb comes back as text.
        for name in ("report", "attribution"):
            if isinstance(request.get(name), str):
                request[name] = json.loads(request[name])
        return request

    async def _set(self, request_id, **fields) -> None:
        if not fields:
            return
        names = list(fields)
        sets = ", ".join(f"{name} = ${i + 2}" for i, name in enumerate(names))
        # Column names come from this module's own calls, never from input.
        query = "UPDATE growth_reports SET {sets}, updated_at = now() WHERE id = $1"
        await self.db.pool.execute(
            query.format(sets=sets),
            request_id,
            *fields.values(),
        )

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

    async def _ask(self, run, step: str, request: ModelRequest) -> Any:
        """One model call under its receipt: its parsed answer, or None when it can't be used or
        an earlier attempt's answer never came."""

        key = f"{run.id}:growth_report:model:{step}"
        result, failure, output = None, None, None
        async with people_rating.model_slot(), self.db.effect_lock(key, KEY) as (conn, saved):
            if saved and saved.status == "completed":
                return (saved.result or {}).get("output")
            if saved:
                return None
            await self.db.start_effect(conn, execution_key=key, operation=KEY)
            try:
                with model_usage_scope(run_id=run.id, step=f"growth_report:{step}", conn=conn):
                    async with asyncio.timeout(gr.MODEL_SECONDS + 15), _beating({"step": step}):
                        result = await self.router.generate(
                            gr.ROUTE.key, request, timeout_seconds=gr.MODEL_SECONDS
                        )
                output = result.parsed
            except (ModelProviderError, ModelOutputTruncated, TimeoutError) as error:
                logger.warning(
                    "Growth report model call %s failed for run %s: %s", step, run.id, error
                )
                failure = error
            await self.db.complete_effect(conn, execution_key=key, result={"output": output})
        await model_logs.record(
            self.db,
            project_id=run.project_id,
            run_id=run.id,
            step=f"growth_report:{step}",
            route=gr.ROUTE.key,
            request=request,
            result=result,
            error=failure,
        )
        return output

    # ---- 1. triage ---------------------------------------------------------------------------

    @activity.defn(name="growth_report_triage")
    async def triage(self, run_id: str) -> dict:
        """Read the lead's site, ask whether to make the report and against whom, and read each
        competitor's site until four answer. Returns the verdict."""

        run = await self._active(run_id)
        await self.db.mark_run_running(run.id)
        key = f"{run.id}:growth_report:triage"
        saved = await self._saved(key)
        if saved is not None:
            return {"verdict": saved["verdict"]}
        request = await self._request(run)
        await self._set(request["id"], status="working", run_id=run.id)
        await self._progress(run, "triage", 1, f"Reading {request['domain']}")
        domain = request["domain"]
        async with self._reader() as reader:
            lead_site = await ev.read_site(reader, domain)
            if not lead_site.get("reachable"):
                return await self._triaged(
                    key, request, {"verdict": "unreadable", "reason": "The site didn't load."}
                )
            pages = [
                {
                    "url": lead_site["url"],
                    "text": "\n".join(
                        part
                        for part in (
                            f"Title: {lead_site['title']}",
                            f"Description: {lead_site['description']}",
                            lead_site["text"],
                        )
                        if part
                    ),
                }
            ]
            if lead_site.get("pricing_text"):
                pages.append({"url": "pricing", "text": lead_site["pricing_text"]})
            model_request = ModelRequest(
                system=gr.TRIAGE_INSTRUCTIONS,
                messages=(
                    ModelMessage(
                        role=MessageRole.USER,
                        content=gr.triage_input(
                            domain=domain,
                            local_part=request["email"].split("@")[0],
                            pages=pages,
                            links=lead_site.get("links") or [],
                        ),
                    ),
                ),
                output_schema=gr.triage_schema(),
                output_schema_name="growth_report_triage",
                reasoning_effort=gr.REASONING,
                max_output_tokens=gr.MAX_OUTPUT_TOKENS,
            )
            output = await self._ask(run, "triage", model_request)
            decided = gr.check_triage(output, domain=domain)
            if decided is None:
                # Asked once more with what was wrong: a paid answer that can't be used yet.
                output = await self._ask(run, "triage_again", model_request)
                decided = gr.check_triage(output, domain=domain)
            if decided is None:
                raise ApplicationError(
                    "Tin couldn't tell what this company sells or whom it competes with.",
                    non_retryable=True,
                )
            if decided["verdict"] != "report":
                return await self._triaged(key, request, decided)
            await self._progress(run, "triage", 1, "Checking the competitors' sites")
            companies = [
                {"name": decided["company"], "domain": domain, "lead": True, "site": lead_site}
            ]
            for candidate in decided["competitors"]:
                if len(companies) > gr.COMPETITORS:
                    break
                site = await ev.read_site(reader, candidate["domain"])
                # A site that refuses automated reads still exists (the check is for made-up
                # domains); its ads, search pages, posts and news are read all the same.
                if not site.get("reachable") and not site.get("blocked"):
                    continue
                companies.append({**candidate, "lead": False, "site": site})
        if len(companies) <= gr.COMPETITORS:
            raise ApplicationError(
                "Fewer than four of the competitors Tin picked have a site that answers.",
                non_retryable=True,
            )
        decided["companies"] = companies
        decided["brand"] = gr.brand_color(
            [lead_site.get("theme_color") or "", *(lead_site.get("colors") or [])]
        )
        location, language = ev.market(decided["country"])
        decided.update(location_code=location, language_code=language)
        await save_request(
            self.db,
            run_id=run.id,
            stage=AI_STAGE,
            inputs={
                "prompts": decided["questions"],
                "engines": list(gr.ENGINES),
                "brand": {
                    "name": decided["company"],
                    "domain": domain,
                    "competitors": [c["name"] for c in companies[1:]],
                },
                "max_cost_usd": gr.AI_ANSWERS_USD,
                "market": "US",
                "language_code": "en",
                "priority": "high",
                "deadline_seconds": 1500,
            },
        )
        return await self._triaged(key, request, decided)

    async def _triaged(self, key: str, request: dict, decided: dict) -> dict:
        kept = await self._keep(key, decided)
        fields: dict[str, Any] = {"company": (kept.get("company") or "")[:120] or None}
        if kept["verdict"] == "unreadable":
            fields.update(status="skipped", reason=(kept.get("reason") or "Unreadable site")[:500])
        await self._set(request["id"], **fields)
        return {"verdict": kept["verdict"]}

    async def _decision(self, run) -> dict:
        saved = await self._saved(f"{run.id}:growth_report:triage")
        if saved is None:
            raise ApplicationError("The run's triage wasn't kept.", non_retryable=True)
        return saved

    # ---- 2. evidence -------------------------------------------------------------------------

    @activity.defn(name="growth_report_collect")
    async def collect(self, run_id: str) -> dict:
        """The same reads for all five companies: ads, top pages, posts, YouTube, news,
        searches and the logo. Returns how many reads failed."""

        run = await self._active(run_id)
        decided = await self._decision(run)
        request = await self._request(run)
        await self._progress(run, "collect", 2, "Reading ads, search pages, posts and news")
        gate = asyncio.Semaphore(COMPANY_CONCURRENCY)
        companies = decided["companies"]

        async def one(index: int, company: dict) -> int:
            async with gate:
                evidence = await self._company(run, request, decided, index, company)
                return len(evidence.get("unavailable") or [])

        async with _beating({"step": "collect"}):
            missing = await asyncio.gather(*(one(i, c) for i, c in enumerate(companies)))
        return {"companies": len(companies), "unavailable": sum(missing)}

    async def _company(self, run, request: dict, decided: dict, index: int, company: dict) -> dict:
        key = f"{run.id}:growth_report:evidence:{index}"
        saved = await self._saved(key)
        if saved is not None:
            return saved
        name, domain, site = company["name"], company["domain"], company["site"]
        unavailable = list(site.get("unavailable") or [])
        location = decided.get("location_code") or 2840
        language = decided.get("language_code") or "en"
        jobs: dict[str, tuple[tuple[str, float], dict, Callable]] = {
            # By the domain: ads show it as their link caption, and a name that is a common
            # word ("Attention", "Harbor") finds other advertisers' ads instead.
            "meta": (
                ev.META_ADS,
                {"query": domain, "searchType": "keyword_exact_phrase", "status": "ALL"},
                lambda p: ev.keep_meta_ads(p, name=name, domain=domain),
            ),
            "linkedin_ads": (
                ev.LINKEDIN_ADS,
                {"company": name},
                lambda p: ev.keep_linkedin_ads(p, name=name),
            ),
            "top_pages": (
                ev.TOP_PAGES_SERVICE,
                {
                    "target": domain,
                    "max_rows": ev.TOP_PAGES,
                    "location_code": location,
                    "language_code": language,
                    "max_output_chars": 20000,
                },
                lambda p: ev.keep_top_pages(p, domain=domain),
            ),
            "news": (
                ev.NEWS_SERVICE,
                {
                    "lookup_type": "domain",
                    "value": domain,
                    "result_count": ev.NEWS,
                    "sort": "newest",
                    "max_output_chars": 12000,
                },
                lambda p: ev.keep_news(p, name=name),
            ),
        }
        # First, so a company whose site refuses reads still gets its LinkedIn page found.
        searches = {}
        for label, query in ev.queries(name, decided.get("search_words") or "").items():
            outcome = await self._searched(run, f"{index}:{label}", query, location)
            if outcome is None:
                unavailable.append(f"web search {label}: not available")
            else:
                searches[label] = outcome
        social = dict(site.get("social") or {})
        if not social.get("linkedin") and site.get("blocked"):
            social["linkedin"] = ev.linkedin_page((searches.get("linkedin") or {}).get("results"))
        if social.get("linkedin"):
            jobs["linkedin_posts"] = (
                ev.COMPANY_POSTS,
                {
                    "company_url": social["linkedin"],
                    "max_posts": ev.POSTS,
                    "posted_within": "3months",
                },
                ev.keep_posts,
            )
        else:
            unavailable.append("LinkedIn company posts: no LinkedIn page linked from the site")
        if social.get("youtube"):
            handle = social["youtube"].split("youtube.com/", 1)[1]
            handle = handle.removeprefix("channel/").removeprefix("c/").removeprefix("user/")
            jobs["youtube"] = (
                ev.YOUTUBE,
                {"channel_id": handle, "tab": "videos", "sort": "popular", "about": True},
                ev.keep_youtube,
            )
        results = await asyncio.gather(
            *(
                self._hire(run, f"{index}:{job}", service, task_input, keep)
                for job, (service, task_input, keep) in jobs.items()
            )
        )
        results = list(results)
        meta = list(jobs).index("meta")
        if results[meta] is None:
            # The library answers a search that finds nothing as a failed job, so the name,
            # filtered to the company's own page and site, settles whether it runs ads.
            results[meta] = await self._hire(
                run,
                f"{index}:meta_name",
                ev.META_ADS,
                {"query": name, "searchType": "keyword_exact_phrase", "status": "ALL"},
                lambda p: ev.keep_meta_ads(p, name=name, domain=domain),
            )
        found: dict[str, Any] = {}
        for job, kept in zip(jobs, results, strict=True):
            if kept is None:
                unavailable.append(f"{job}: not available")
            else:
                found[job] = kept
        async with self._reader() as reader:
            google = await ev.google_ads(reader, domain)
            if google.get("count") is None:
                unavailable.append(f"Google ads: {google.get('error') or 'not available'}")
            logo = await ev.read_logo(reader, site, domain)
        if logo is not None:
            await self.db.pool.execute(
                """INSERT INTO growth_report_logos (report_id, position, content_type, body)
                   VALUES ($1, $2, $3, $4)
                   ON CONFLICT (report_id, position)
                   DO UPDATE SET content_type = EXCLUDED.content_type, body = EXCLUDED.body""",
                request["id"],
                index,
                logo[0],
                logo[1],
            )
        evidence = {
            "name": name,
            "domain": domain,
            "lead": bool(company.get("lead")),
            "site": {
                k: site.get(k)
                for k in (
                    "url",
                    "title",
                    "description",
                    "text",
                    "pricing_text",
                    "offers_seen",
                    "sections",
                    "pages_listed",
                    "social",
                    "jobs",
                )
            },
            "ads": {
                "meta": found.get("meta"),
                "linkedin": found.get("linkedin_ads"),
                "google": google if google.get("count") is not None else None,
            },
            "top_pages": found.get("top_pages"),
            "linkedin_posts": found.get("linkedin_posts"),
            "youtube": found.get("youtube"),
            "news": found.get("news"),
            "searches": searches,
            "has_logo": logo is not None,
            "unavailable": unavailable,
        }
        return await self._keep(key, evidence)

    async def _hire(self, run, step: str, service: tuple[str, float], task_input: dict, keep):
        """One Delegate job under its receipt: what `keep` made of its answer, or None."""

        if self.delegate is None:
            return None
        key = f"{run.id}:growth_report:dlgt:{step}"
        service_key, max_usd = service
        async with self.db.effect_lock(key, KEY) as (conn, saved):
            if saved and saved.status == "completed":
                return (saved.result or {}).get("kept")
            placed = (saved.result or {}) if saved else {}
            if saved is None:
                await self.db.start_effect(conn, execution_key=key, operation=KEY)
            if not placed.get("conversation_id"):
                spent = await conn.fetchval(
                    """SELECT COALESCE(sum((result->>'price_usd')::numeric), 0)
                       FROM effect_receipts
                       WHERE execution_key LIKE $1 AND result ? 'price_usd'""",
                    f"{run.id}:growth_report:dlgt:%",
                )
                if float(spent or 0) + max_usd > gr.DELEGATE_USD:
                    await self.db.complete_effect(
                        conn, execution_key=key, result={"kept": None, "error": "run_cap"}
                    )
                    return None
                try:
                    placed = await self._order(service_key, task_input, max_usd, key)
                except DelegateError as error:
                    if error.code == "unavailable":
                        raise  # no answer: the order may exist, and the retry finds it
                    await self.db.complete_effect(
                        conn, execution_key=key, result={"kept": None, "error": error.code}
                    )
                    return None
                await self.db.save_effect_progress(conn, execution_key=key, result=placed)
        view = {"state": "running"}
        deadline = asyncio.get_running_loop().time() + JOB_SECONDS
        while view["state"] == "running" and asyncio.get_running_loop().time() < deadline:
            try:
                view = await self.delegate.result(placed["conversation_id"], wait=30)
            except DelegateError:
                await asyncio.sleep(5)
        delivered = view["state"] == "delivered"
        try:
            kept = keep(view["result"]) if delivered else None
        except Exception:  # noqa: BLE001 - an answer in a shape Tin doesn't read is missing
            logger.warning("Growth report couldn't read Delegate job %s", step)
            kept = None
        result = {
            **placed,
            "kept": kept,
            "price_usd": float(placed.get("price_usd") or 0) if view["state"] != "failed" else 0.0,
            "state": view["state"],
        }
        async with self.db.effect_lock(key, KEY) as (conn, saved):
            if saved and saved.status == "completed":
                return (saved.result or {}).get("kept")
            await self.db.complete_effect(conn, execution_key=key, result=result)
        return kept

    async def _order(self, service_key: str, task_input: dict, max_usd: float, key: str) -> dict:
        """One order, asked again after a pause when Delegate is busy (429 or 5xx): a run asks
        for some thirty jobs at once. The idempotency key keeps it one order."""

        for attempt in range(ORDER_ATTEMPTS):
            try:
                return await self.delegate.order(
                    service_key, task_input, max_usd=max_usd, idempotency_key=key
                )
            except DelegateError as error:
                busy = error.status == 429 or error.status >= 500
                if not busy or attempt == ORDER_ATTEMPTS - 1:
                    raise
                await asyncio.sleep(5 * (attempt + 1))
        raise AssertionError("unreachable")

    async def _searched(self, run, name: str, query: str, location: int) -> dict | None:
        if self._search is None:
            return None
        ledger = ReceiptLedger(self.db, run_id=run.id, stage=SEARCH_STAGE)
        outcome = await ledger.once(
            name.replace(":", "_"),
            reserve_usd=Decimal(str(ev.SERP_PRICE_USD)),
            call=lambda: self._search(query, location),
        )
        value = (
            (outcome or {}).get("value") if (outcome or {}).get("status") == "completed" else None
        )
        if not isinstance(value, dict) or value.get("results") is None:
            return None
        return {"query": query, "results": value["results"]}

    # ---- 3. scores ---------------------------------------------------------------------------

    @activity.defn(name="growth_report_score")
    async def score(self, run_id: str) -> dict:
        """Rate the five companies side by side, once; count who each AI answer names."""

        run = await self._active(run_id)
        key = f"{run.id}:growth_report:scores"
        saved = await self._saved(key)
        if saved is not None:
            return {"scored": len(saved.get("scores") or [])}
        decided = await self._decision(run)
        await self._progress(run, "score", 4, "Rating every channel for the five companies")
        evidence = []
        for index in range(len(decided["companies"])):
            kept = await self._saved(f"{run.id}:growth_report:evidence:{index}")
            if kept is None:
                raise ApplicationError("A company's evidence wasn't kept.", non_retryable=True)
            evidence.append(kept)
        companies = [{"name": e["name"], "domain": e["domain"], "ads": e["ads"]} for e in evidence]
        model_request = ModelRequest(
            system=gr.score_instructions(),
            messages=(ModelMessage(role=MessageRole.USER, content=_evidence_text(evidence)),),
            output_schema=gr.score_schema([e["domain"] for e in evidence]),
            output_schema_name="growth_report_scores",
            reasoning_effort=gr.REASONING,
            max_output_tokens=gr.MAX_OUTPUT_TOKENS,
        )
        scores = gr.check_scores(await self._ask(run, "score", model_request), companies)
        if scores is None:
            scores = gr.check_scores(await self._ask(run, "score_again", model_request), companies)
        if scores is None:
            raise ApplicationError("Tin couldn't rate the companies' channels.", non_retryable=True)
        answers = await read_result(self.db, run_id=run.id, stage=AI_STAGE)
        rows = (answers or {}).get("rows") or []
        counts = gr.ai_counts(rows, companies) if rows else None
        return {
            "scored": len(
                (await self._keep(key, {"scores": scores, "ai": list(counts) if counts else None}))[
                    "scores"
                ]
            )
        }

    # ---- 4. the page -------------------------------------------------------------------------

    @activity.defn(name="growth_report_build")
    async def build(self, run_id: str) -> dict:
        """Build the page's data and give it its private link."""

        run = await self._active(run_id)
        request = await self._request(run)
        decided = await self._decision(run)
        kept = await self._saved(f"{run.id}:growth_report:scores")
        if kept is None:
            raise ApplicationError("The run's scores weren't kept.", non_retryable=True)
        await self._progress(run, "build", 5, "Building the report page")
        if request.get("report"):
            report = request["report"]
            return {"slug": report["slug"], "explore": len(gr.explore_areas(report))}
        key = gr.key_of(decided["company"], request["domain"])
        slug = request.get("slug") or gr.new_slug(key)
        base = _public_base(self.settings)
        positions = {
            row["position"]
            for row in await self.db.pool.fetch(
                "SELECT position FROM growth_report_logos WHERE report_id = $1", request["id"]
            )
        }
        logos = [
            f"{base}/api/public/growth-reports/{slug}/logos/{i}"
            if i in positions
            else f"https://www.google.com/s2/favicons?domain={c['domain']}&sz=128"
            for i, c in enumerate(decided["companies"])
        ]
        ai = kept.get("ai")
        report = gr.build_report(
            slug=slug,
            key=key,
            companies=[{"name": c["name"], "domain": c["domain"]} for c in decided["companies"]],
            brand=decided.get("brand") or gr.DEFAULT_BRAND,
            scores=kept["scores"],
            ai=(ai[0], ai[1]) if ai else None,
            logos=logos,
        )
        await self.db.pool.execute(
            """UPDATE growth_reports SET slug = COALESCE(slug, $2), report = $3::jsonb,
                   updated_at = now()
               WHERE id = $1 AND report IS NULL""",
            request["id"],
            slug,
            json.dumps(report),
        )
        return {"slug": slug, "explore": len(gr.explore_areas(report))}

    # ---- 5. the email ------------------------------------------------------------------------

    @activity.defn(name="growth_report_send")
    async def send(self, run_id: str) -> dict:
        """Email the report, or the short no, once. Held (not sent) when sending is off here or
        Gmail can't send as the configured alias."""

        run = await self._active(run_id)
        key = f"{run.id}:growth_report:email"
        saved = await self._saved(key)
        if saved is not None:
            return {"status": saved["status"]}
        request = await self._request(run)
        decided = await self._decision(run)
        await self._progress(run, "send", 6, f"Emailing {request['email']}")
        if decided["verdict"] == "report":
            report = request.get("report") or {}
            if not report:
                raise ApplicationError("The report wasn't built.", non_retryable=True)
            email = gr.report_email(
                first_name=decided.get("first_name") or "",
                company=report["company"],
                slug=report["slug"],
                areas=gr.explore_areas(report),
                signature=gr.signature_of(self.settings.growth_report_sender),
            )
            done_status = "sent"
        else:
            email = gr.decline_email(
                company=decided.get("company") or request["domain"],
                closing=decided.get("decline_closing") or "Wishing you and the team all the best.",
                signature=gr.signature_of(self.settings.growth_report_sender),
            )
            done_status = "declined"
        sender = self.settings.growth_report_sender
        bcc = self.settings.growth_report_bcc
        outcome: dict[str, Any] = {"email": email, "to": request["email"], "from": sender}
        if not self.settings.growth_report_send:
            outcome.update(
                status="held", reason="Sending is off here (TIN_LITE_GROWTH_REPORT_SEND)."
            )
        elif not sender:
            outcome.update(
                status="held", reason="No sender is set (TIN_LITE_GROWTH_REPORT_SENDER)."
            )
        else:
            outcome.update(await self._deliver(run, request, email, sender, bcc))
            if outcome["status"] == "sent":
                outcome["status"] = done_status
        await self._set(
            request["id"],
            status=outcome["status"],
            reason=(outcome.get("reason") or None),
            sent_at=datetime.now(UTC) if outcome["status"] in {"sent", "declined"} else None,
        )
        return {"status": (await self._keep(key, outcome))["status"]}

    async def _deliver(self, run, request: dict, email: dict, sender: str, bcc: str) -> dict:
        from email.utils import parseaddr

        from tin_lite.integrations import IntegrationDeliveryUnknownError, IntegrationError

        address = parseaddr(sender)[1].lower()
        try:
            allowed = await self.integrations.workspace_send_as(project_id=run.project_id)
        except IntegrationError as exc:
            return {"status": "held", "reason": f"Gmail: {str(exc)[:200]}"}
        if not any(a["email"] == address and a["verified"] for a in allowed):
            return {
                "status": "held",
                "reason": f"The team's Gmail can't send as {address} yet: add it under Send mail "
                "as and confirm it.",
            }
        try:
            await self.integrations.workspace_send_message(
                project_id=run.project_id,
                run_id=run.id,
                execution_key=f"{run.id}:growth_report:gmail",
                recipient_email=request["email"],
                recipient_name="",
                subject=email["subject"],
                body=email["text"],
                html=email["html"],
                sender=sender,
                bcc=(bcc,) if bcc else (),
                reply_to=address,
            )
        except IntegrationDeliveryUnknownError:
            return {"status": "held", "reason": "Gmail didn't confirm the send; check Sent first."}
        except IntegrationError as exc:
            return {"status": "held", "reason": f"Gmail: {str(exc)[:200]}"}
        return {"status": "sent"}

    # ---- 6. what Tin did ---------------------------------------------------------------------

    @activity.defn(name="growth_report_finish")
    async def finish(self, run_id: str) -> dict:
        """Write what the run did to the team project's Files and finish the run."""

        run = await self._active(run_id)
        request = await self._request(run)
        decided = await self._decision(run)
        scores = await self._saved(f"{run.id}:growth_report:scores")
        email = await self._saved(f"{run.id}:growth_report:email")
        day = (request["created_at"] or datetime.now(UTC)).date().isoformat()
        name = gr.key_of(decided.get("company") or "", request["domain"])
        path = f"{FILES_DIR}/{day}-{name}-{str(request['id'])[:8]}.md"
        document = _document(request, decided, scores, email, _public_base(self.settings))
        summary = _summary(request, decided, email)
        await self._publish(run, path, document, summary)
        return {"status": request["status"]}

    async def _publish(self, run, path: str, document: str, summary: str) -> None:
        project = await self.db.get_project(run.project_id)
        key = f"{run.id}:growth_report:files"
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
                        paths={"report.md": path},
                        limits={"report.md": 200_000},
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
                    "at": datetime.now(UTC).isoformat(),
                }
                await self.db.complete_effect(conn, execution_key=key, result=publication)
        projection = f"{run.id}:growth_report:projection"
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

    @activity.defn(name="growth_report_failure")
    async def failure(self, argument: str | dict) -> None:
        run_id, passed = split_failure_input(argument)
        run = await self.db.get_run(UUID(str(run_id)))
        if not run or run.executor != KEY:
            return
        projected = failure_projection(passed, FALLBACK)
        await self.db.project_failure(run_id=run.id, **projected)
        with contextlib.suppress(Exception):
            await self.db.pool.execute(
                """UPDATE growth_reports SET status = 'failed', reason = $2, updated_at = now()
                   WHERE run_id = $1 AND status IN ('waiting', 'working')""",
                run.id,
                str(projected.get("error_message") or FALLBACK)[:500],
            )


def activities_of(instance: GrowthReportActivities) -> list:
    return [
        instance.triage,
        instance.collect,
        instance.score,
        instance.build,
        instance.send,
        instance.finish,
        instance.failure,
    ]


def _public_base(settings) -> str:
    return str(
        getattr(settings, "switchboard_public_url", "") or "https://app.tin.computer"
    ).rstrip("/")


def _evidence_text(evidence: list[dict]) -> str:
    parts = []
    for index, company in enumerate(evidence):
        role = "THE COMPANY THAT ASKED" if index == 0 else f"COMPETITOR {index}"
        body = {k: v for k, v in company.items() if k not in {"has_logo", "lead"}}
        parts.append(
            f"## {role}: {company['name']} ({company['domain']})\n"
            + json.dumps(body, ensure_ascii=False, indent=1)
        )
    return "\n\n".join(parts)


def _summary(request: dict, decided: dict, email: dict | None) -> str:
    company = decided.get("company") or request["domain"]
    status = (email or {}).get("status") or request.get("status")
    if decided.get("verdict") == "unreadable":
        return f"No report for {request['domain']}: {decided.get('reason') or 'unreadable site'}"
    if decided.get("verdict") == "decline":
        word = "sent" if status == "declined" else "held"
        return f"No report for {company} ({decided.get('kind') or 'other'}); the no was {word}"
    word = "emailed" if status == "sent" else "built, email held"
    return f"Growth Channel Report for {company} {word}"


def _document(
    request: dict, decided: dict, scores: dict | None, email: dict | None, base: str
) -> str:
    lines = [
        f"# Growth Channel Report request: {decided.get('company') or request['domain']}",
        "",
        f"- Site: {request['domain']}",
        f"- Email: {request['email']}",
        f"- Asked from: {request.get('page') or 'unknown page'} ({request.get('surface') or '-'})",
        f"- Received: {request['created_at'].isoformat() if request.get('created_at') else '-'}",
        f"- Verdict: {decided.get('verdict')} ({decided.get('kind') or '-'}): "
        f"{decided.get('reason') or ''}",
    ]
    report = request.get("report")
    if report:
        lines += [
            f"- Page: {gr.SITE_ORIGIN}/report/{report['slug']}",
            "",
            "## Competitors",
            "",
            *(
                f"- {c['name']} ({c['domain']}, {c.get('size') or '-'}): {c.get('why') or ''}"
                for c in decided.get("companies", [])[1:]
            ),
            "",
            "## Channels",
            "",
            "| Channel | " + " | ".join(c["name"] for c in report["companies"]) + " | Explore |",
            "|---|" + "---|" * (len(report["companies"]) + 1),
        ]
        for row in report["rows"]:
            cells = [c if isinstance(c, str) else gr.LEVELS[c] for c in row["cells"]]
            lines.append(
                f"| {row['label']} | "
                + " | ".join(cells)
                + f" | {'yes' if row['explore'] else ''} |"
            )
        lines += ["", "## Questions asked in ChatGPT and Gemini", ""]
        lines += [f"- {q}" for q in decided.get("questions") or []]
        if scores:
            lines += ["", "## What Tin saw, by company", ""]
            for company, rows in zip(
                decided["companies"], scores.get("scores") or [], strict=False
            ):
                lines += [f"### {company['name']}", ""]
                for key_ in gr.SCORED:
                    cell = rows.get(key_) or {}
                    if cell.get("level"):
                        extra = f" ({cell['number']})" if cell.get("number") else ""
                        link = f" {cell['source']}" if cell.get("source") else ""
                        lines.append(
                            f"- {gr.LABELS[key_]}: {gr.LEVELS[cell['level']]}. "
                            f"{cell.get('what') or ''}{extra}{link}"
                        )
                lines.append("")
    if email:
        sent = email.get("email") or {}
        lines += [
            "",
            "## Email",
            "",
            f"- Status: {email.get('status')}"
            + (f" ({email['reason']})" if email.get("reason") else ""),
            f"- From: {email.get('from')}",
            f"- To: {email.get('to')}",
            f"- Subject: {sent.get('subject')}",
            "",
            "```text",
            sent.get("text") or "",
            "```",
        ]
    return "\n".join(lines) + "\n"
