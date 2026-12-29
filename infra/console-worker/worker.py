# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx>=0.28,<1", "playwright>=1.50,<2"]
# ///
"""Tin's console worker: reads Bing Webmaster Tools and ChatGPT Business Hub for jobs Tin queued.

Neither console has a published API for what Tin reads (Bing's AI Performance report, all of
Business Hub), so this works in a Chrome that a person signed in to once (see README.md). It
starts that Chrome itself and talks to it over a pipe: no debugging port is open, so nothing
else on the machine can drive the accounts through it. Each console's own page stays open, and
the worker calls the endpoints that page calls, from inside it, with the page's own sign-in
(Bing's CSRF token, ChatGPT's session token). It pulls one job at a time from Tin
(`/api/console/worker/{source}/*`) and reports the answer as a summary and rows. It never holds
a Tin credential beyond its own bearer secret and never sends the consoles' cookies anywhere.

    uv run worker.py run                     # the loop
    uv run worker.py signin                  # a plain Chrome on the profile, for a person to
                                             # sign in to both; returns when it is closed
    uv run worker.py check                   # is each console signed in, as whom
    uv run worker.py try bing https://www.example.com/ site_summary '{"days": 30}'
                                             # one job, printed, nothing reported

Environment: TIN_URL (https://app.tin.computer), TIN_WORKER_TOKEN_FILE (the bearer secret,
TIN_LITE_CONSOLE_WORKER_TOKEN on Tin), CHROME_PROFILE (the Chrome user-data directory),
DISPLAY (Chrome runs headed: both consoles' sign-ins refuse automated browsers).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import sys
import time
from datetime import UTC, date, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from playwright.async_api import BrowserContext, Page, async_playwright

BING_HOME = "https://www.bing.com/webmasters/home"
CHATGPT_HOME = "https://chatgpt.com/business-hub"
SOURCES = ("bing", "chatgpt")
POLL_SECONDS = 10
IDLE_CHECK_SECONDS = 600
SIGNED_OUT_CHECK_SECONDS = 120
# Between two jobs, like a person moving between reports rather than a script.
PAUSE_SECONDS = 5
MAX_ROWS = 2000
PAGE_SIZE = 100

log = logging.getLogger("console-worker")


class SignedOut(Exception):
    """The console's session is gone; a person has to sign in again."""


class NoAccess(Exception):
    """The signed-in account can't open the site."""


class QuotaExceeded(Exception):
    """Bing's daily URL submission quota for the site is used up."""


# --- Calling a console from inside its own page --------------------------------------------

BING_CALL = r"""async ([method, path, body]) => {
  const token = (await (await fetch('/webmasters/auth/token', {credentials: 'include'})).text())
    .trim().replace(/"/g, '');
  const init = {method, credentials: 'include',
    headers: {'x-csrf-token': token, accept: 'application/json'}};
  if (body !== null) {
    init.headers['content-type'] = 'application/json;charset=UTF-8';
    init.body = JSON.stringify(body);
  }
  const response = await fetch('/webmasters/api/' + path, init);
  return {status: response.status, text: await response.text()};
}"""

CHATGPT_CALL = r"""async ([method, path, body]) => {
  const session = await (await fetch('/api/auth/session', {credentials: 'include'})).json();
  if (!session.accessToken) return {status: 401, text: ''};
  // x-openai-use-sheep routes the request the way Business Hub's own page does; without it the
  // backend answers 404.
  const init = {method, credentials: 'include', headers: {
    authorization: 'Bearer ' + session.accessToken, 'x-openai-use-sheep': '1'}};
  if (session.account && session.account.id) {
    init.headers['chatgpt-account-id'] = session.account.id;
  }
  if (body !== null) {
    init.headers['content-type'] = 'application/json';
    init.body = JSON.stringify(body);
  }
  const response = await fetch('/backend-api/chat/frontend/v1/' + path, init);
  return {status: response.status, text: await response.text()};
}"""

WHO = {
    "bing": r"""async () => {
      const r = await fetch('/webmasters/api/globalelements/globalinfo', {credentials: 'include'});
      if (r.status !== 200) return null;
      try { const g = await r.json(); return g.Email || g.UserDisplayName || 'signed in'; }
      catch (e) { return null; }
    }""",
    "chatgpt": r"""async () => {
      const r = await fetch('/api/auth/session', {credentials: 'include'});
      if (r.status !== 200) return null;
      const s = await r.json();
      return s.accessToken ? ((s.user && s.user.email) || 'signed in') : null;
    }""",
}


class Console:
    def __init__(self, page: Page, source: str):
        self.source = source
        self._use(page)

    def _use(self, page: Page) -> None:
        self.page = page
        self.crashed = False
        page.on("crash", self._on_crash)

    def _on_crash(self, _page: Page) -> None:
        self.crashed = True

    async def open(self) -> None:
        if self.crashed:
            # A crashed tab fails every later load ("Page crashed"): carry on in a new one.
            log.warning("%s: the tab crashed; opening a new one", self.source)
            dead = self.page
            self._use(await dead.context.new_page())
            with contextlib.suppress(Exception):
                await asyncio.wait_for(dead.close(), 10)
        home = BING_HOME if self.source == "bing" else CHATGPT_HOME
        await self.page.goto(home, wait_until="domcontentloaded")
        await self.page.wait_for_timeout(3000)

    async def who(self) -> str | None:
        try:
            return await self.page.evaluate(WHO[self.source])
        except Exception:  # noqa: BLE001 - a page mid-navigation; ask again after reopening
            await self.open()
            return await self.page.evaluate(WHO[self.source])

    async def call(self, method: str, path: str, body: Any = None) -> Any:
        script = BING_CALL if self.source == "bing" else CHATGPT_CALL
        answer = await self.page.evaluate(script, [method, path, body])
        status, text = answer["status"], answer["text"]
        if status == 401:
            raise SignedOut(f"{self.source} answered 401")
        if status == 403:
            raise NoAccess("the signed-in account can't open this site")
        if status >= 400:
            raise RuntimeError(f"{path.split('?')[0]} answered {status}: {text[:160]}")
        if not text:
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            # Bing answers a signed-out call with its sign-in page.
            raise SignedOut(f"{self.source} answered a page instead of JSON") from None


# --- Bing Webmaster Tools ------------------------------------------------------------------


def _range(days: int) -> dict[str, str]:
    """Bing's date range: the last `days` full days, as its own pages send it."""
    end = datetime.combine(date.today() - timedelta(days=1), datetime.min.time(), UTC)
    begin = end - timedelta(days=days - 1)
    return {
        "BeginTimeStamp": format_datetime(begin, usegmt=True),
        "EndTimeStamp": format_datetime(end, usegmt=True),
    }


def _q(site: str) -> str:
    return quote(site, safe="")


def _folder(site: str) -> str:
    parts = urlsplit(site)
    return f"{parts.netloc}{parts.path}"


async def _bing_site(console: Console, site: str) -> None:
    info = await console.call("GET", "globalelements/globalinfo")
    sites = {s.get("Url") for s in (info or {}).get("UserSites") or []}
    if site not in sites:
        raise NoAccess(f"the signed-in Bing account doesn't have {site}")


async def _paged(console: Console, path: str, body: dict, key: str, limit: int) -> list:
    rows: list = []
    page_num = 1
    while len(rows) < limit:
        answer = await console.call(
            "POST", path, {**body, "Pagination": {"PageNum": page_num, "PageSize": PAGE_SIZE}}
        )
        batch = (answer or {}).get(key) or []
        rows.extend(batch)
        if len(batch) < PAGE_SIZE:
            break
        page_num += 1
    return rows[:limit]


def _day(value: str | None) -> str | None:
    return value[:10] if value else None


def _int(value: Any) -> int | None:
    """Bing sends some counts as strings ("169")."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _mdy(value: str | None) -> str | None:
    """Bing's sitemap pages show dates as 12/11/2026; Tin stores ISO dates."""
    try:
        return datetime.strptime(value or "", "%m/%d/%Y").date().isoformat()
    except ValueError:
        return value or None


async def bing_site_summary(console: Console, site: str, params: dict) -> dict:
    days = params.get("days", 30)
    traffic = await console.call(
        "POST",
        "searchperf/traffic/datestats",
        {"SiteUrl": site, "DateRange": _range(days), "Filter": 0},
    )
    daily = (traffic or {}).get("TrafficAndCrawlDateStats") or []
    folder = await console.call(
        "POST",
        "siteexplorer/foldermetadata",
        {
            "SiteUrl": site,
            "FilterBy": 12,
            "Folder": _folder(site),
            "ParentFolderPath": "",
            "SortBy": 2,
        },
    )
    seo = await console.call("GET", f"reports/seo/overview?siteUrl={_q(site)}")
    sitemaps = await console.call("GET", f"sitemaps/overview?siteurl={_q(site)}")
    quota = await console.call("GET", f"submiturls/quotadetails?siteurl={_q(site)}")
    crawl = (folder or {}).get("CrawlInformation") or {}
    known = (folder or {}).get("FolderInformation") or {}
    summary = {
        "days": days,
        "clicks": sum(d.get("Clicks") or 0 for d in daily),
        "impressions": sum(d.get("Impressions") or 0 for d in daily),
        "pages_known": known.get("UrlCount"),
        "pages_indexed": crawl.get("IndexedCount"),
        "pages_with_warnings": crawl.get("WarningCount"),
        "pages_excluded": crawl.get("ExcludedCount"),
        "pages_with_errors": crawl.get("ErrorCount"),
        "backlinks": known.get("BacklinkCount"),
        "seo_pages_with_errors": (seo or {}).get("TotalPagesWithErrors"),
        "sitemaps": _int((sitemaps or {}).get("TotalSitemaps")),
        "sitemap_urls": _int((sitemaps or {}).get("Urls")),
        "url_submissions_left_today": (quota or {}).get("DailySubmissionsRemaining"),
        "url_submission_quota": (quota or {}).get("DailySubmissionsQuota"),
    }
    rows = [
        {
            "date": _day(d.get("Date")),
            "clicks": d.get("Clicks"),
            "impressions": d.get("Impressions"),
            "position": d.get("Position"),
        }
        for d in daily
    ]
    return {"summary": summary, "rows": rows}


async def bing_search_performance(console: Console, site: str, params: dict) -> dict:
    days = params.get("days", 30)
    stats = await _paged(
        console,
        "searchperf/keyword/stats",
        {
            "SiteUrl": site,
            "DateRange": _range(days),
            "PageId": None,
            "SortParameters": {"SortField": "Impressions", "SortOrder": "Desc"},
        },
        "KeywordTrafficStats",
        MAX_ROWS,
    )
    rows = [
        {
            "query": s.get("Keyword"),
            "clicks": s.get("UnformattedClicks", s.get("Clicks")),
            "impressions": s.get("UnformattedImpressions", s.get("Impressions")),
            "ctr": s.get("ClickThroughRate"),
            "position": round(s.get("UnformattedAvgImpressionPosition") or 0, 2) or None,
        }
        for s in stats
    ]
    summary = {
        "days": days,
        "queries": len(rows),
        "clicks": sum(r["clicks"] or 0 for r in rows),
        "impressions": sum(r["impressions"] or 0 for r in rows),
    }
    return {"summary": summary, "rows": rows}


async def bing_ai_performance(console: Console, site: str, params: dict) -> dict:
    days = params.get("days", 30)
    window = {"SiteUrl": site, "DateRange": _range(days)}
    daily = (
        await console.call(
            "POST", "aiperformance/citationstats", {**window, "Query": "", "Page": ""}
        )
        or {}
    ).get("CitationStats") or []
    sort = {
        "SortParameters": {"SortField": "Citations", "SortOrder": "Desc"},
        "AIFilterKeyword": "",
        "Query": "",
        "Page": "",
    }
    pages = await _paged(console, "aiperformance/pages/stats", {**window, **sort}, "Pages", 500)
    queries = await _paged(
        console, "aiperformance/searchqueries/stats", {**window, **sort}, "Queries", 1000
    )
    rows: list[dict] = [
        {"type": "page", "url": p.get("PageUrl"), "citations": p.get("Citations")} for p in pages
    ]
    rows += [
        {
            "type": "grounding_query",
            "query": q.get("GroundingQuery"),
            "citations": q.get("Citations"),
            "citation_rate": q.get("CitationRate"),
            "intent": q.get("Intent") or [],
            "topics": q.get("TopicClusters") or [],
        }
        for q in queries
    ]
    rows += [
        {
            "type": "day",
            "date": _day(d.get("Date")),
            "citations": d.get("Citations"),
            "cited_pages": d.get("UniqueCitedPages"),
        }
        for d in daily
    ]
    summary = {
        "days": days,
        "citations": sum(d.get("Citations") or 0 for d in daily),
        "cited_pages": len(pages),
        "grounding_queries": len(queries),
        "top_pages": [p.get("PageUrl") for p in pages[:5]],
    }
    return {"summary": summary, "rows": rows}


async def bing_url_inspection(console: Console, site: str, params: dict) -> dict:
    rows = []
    for url in params.get("urls") or []:
        answer = await console.call(
            "GET",
            f"urlinspector/inspecturl?siteUrl={_q(site)}&urlToInspect={_q(url)}&mode=Bingdex",
        )
        info = ((answer or {}).get("IndexInfoResponse") or {}).get("IndexInfo") or {}
        failed = ((answer or {}).get("SeoAnalysisResponse") or {}).get("FailedSEORules") or []
        rows.append(
            {
                "url": url,
                "status": info.get("BWTIndexStatus"),
                "message": info.get("StatusMessage") or info.get("ErrorMessage"),
                "last_crawled": info.get("CrawledDate"),
                "discovered": _day(info.get("DiscoveryDate")),
                "fetch_ok": info.get("PageFetchSuccessful") == "True",
                "crawl_allowed": info.get("CrawlAllowed") == "True",
                "indexing_allowed": info.get("IndexingAllowed") == "True",
                "canonical": info.get("CanonicalRedirectedToURL"),
                "redirected_to": info.get("RedirectedUrl"),
                "seo_issues": [r.get("Title") for r in failed],
            }
        )
        await asyncio.sleep(1.5)
    indexed = sum(1 for r in rows if (r["status"] or "").lower() == "indexed")
    return {"summary": {"pages": len(rows), "indexed": indexed}, "rows": rows}


async def bing_crawl_issues(console: Console, site: str, params: dict) -> dict:
    seo = await console.call("GET", f"reports/seo/overview?siteUrl={_q(site)}") or {}
    folder = (
        await console.call(
            "POST",
            "siteexplorer/foldermetadata",
            {
                "SiteUrl": site,
                "FilterBy": 12,
                "Folder": _folder(site),
                "ParentFolderPath": "",
                "SortBy": 2,
            },
        )
        or {}
    )
    crawl = folder.get("CrawlInformation") or {}
    rows = [
        {
            "issue": (r.get("Title") or "").strip(),
            "severity": r.get("RuleSeverity"),
            "pages": r.get("PageCount"),
            "instances": r.get("ErrorCount"),
            "rule_id": r.get("RuleId"),
        }
        for r in seo.get("RuleDetails") or []
    ]
    summary = {
        "seo_pages_with_errors": seo.get("TotalPagesWithErrors"),
        "pages_indexed": crawl.get("IndexedCount"),
        "pages_with_warnings": crawl.get("WarningCount"),
        "pages_excluded": crawl.get("ExcludedCount"),
        "pages_with_errors": crawl.get("ErrorCount"),
    }
    return {"summary": summary, "rows": rows}


async def bing_indexnow(console: Console, site: str, params: dict) -> dict:
    days = params.get("days", 30)
    since = (datetime.now(UTC) - timedelta(days=days)).isoformat()
    received = await _paged(
        console,
        "indexnow/list",
        {
            "SiteUrl": site,
            "SortParameters": {"SortField": "SubmittedDate", "SortOrder": "Desc"},
            "SourceFilter": [],
        },
        "SubmittedUrls",
        MAX_ROWS,
    )
    received = [r for r in received if (r.get("Date") or "") >= since[:19]]
    coverage = (
        (
            await console.call(
                "POST", "indexnow/indexcoverage/datestats", {"SiteUrl": site, "Filter": -1}
            )
            or {}
        ).get("_indexCoverageDatestatsResponse")
        or {}
    ).get("DatedStats") or []
    coverage = [c for c in coverage if (c.get("Date") or "") >= since[:10]]
    rows = [{"type": "received", "date": r.get("Date"), "url": r.get("Url")} for r in received]
    rows += [
        {
            "type": "day",
            "date": _day(c.get("Date")),
            "received": (c.get("Data") or {}).get("TotalCount"),
            "crawled": (c.get("Data") or {}).get("CrawledCount"),
            "indexed": (c.get("Data") or {}).get("IndexedCount"),
        }
        for c in coverage
    ]
    summary = {
        "days": days,
        "urls_received": len(received),
        "last_received": received[0].get("Date") if received else None,
        "crawled": sum((c.get("Data") or {}).get("CrawledCount") or 0 for c in coverage),
        "indexed": sum((c.get("Data") or {}).get("IndexedCount") or 0 for c in coverage),
    }
    return {"summary": summary, "rows": rows}


async def bing_sitemaps(console: Console, site: str, params: dict) -> dict:
    overview = await console.call("GET", f"sitemaps/overview?siteurl={_q(site)}") or {}
    listing = (
        await console.call(
            "GET",
            f"sitemaps/list?siteurl={_q(site)}&pageSize=100&sortBy=UrlCount&sortingOrder=Desc"
            "&pageNum=1",
        )
        or {}
    )
    rows = [
        {
            "sitemap": s.get("Url"),
            "status": s.get("Status"),
            "urls": _int(s.get("UrlCount")),
            "submitted": _mdy(s.get("SubmittedDate")),
            "last_read": _mdy(s.get("CrawlDate")),
            "source": s.get("Source"),
            "type": s.get("SitemapType"),
        }
        for s in listing.get("Sitemaps") or []
    ]
    summary = {
        "sitemaps": _int(overview.get("TotalSitemaps")),
        "urls": _int(overview.get("Urls")),
        "errors": _int(overview.get("Errors")),
        "warnings": _int(overview.get("Warnings")),
    }
    return {"summary": summary, "rows": rows}


async def bing_submit_urls(console: Console, site: str, params: dict) -> dict:
    urls = list(params.get("urls") or [])
    quota = await console.call("GET", f"submiturls/quotadetails?siteurl={_q(site)}") or {}
    left = quota.get("DailySubmissionsRemaining")
    if left == 0:
        raise QuotaExceeded(f"0 of {quota.get('DailySubmissionsQuota')} submissions left today")
    sending = urls if left is None else urls[:left]
    answer = (
        await console.call("POST", "submiturls/submit", {"SiteUrl": site, "UrlsToSubmit": sending})
        or {}
    )
    succeeded = set(answer.get("SucceededUrls") or [])
    rows = [
        {
            "url": url,
            "state": "submitted"
            if url in succeeded
            else ("over_quota" if url not in sending else "refused"),
        }
        for url in urls
    ]
    summary = {
        "submitted": len(succeeded),
        "asked": len(urls),
        "submissions_left_today": None if left is None else max(0, left - len(sending)),
    }
    return {"summary": summary, "rows": rows}


async def bing_submit_sitemap(console: Console, site: str, params: dict) -> dict:
    answer = (
        await console.call(
            "POST",
            f"sitemaps/submit?siteurl={_q(site)}",
            {"siteUrl": site, "sitemaps": [{"uri": params["sitemap"]}]},
        )
        or {}
    )
    rows = [
        {
            "sitemap": s.get("Url"),
            "status": s.get("Status"),
            "urls": _int(s.get("UrlCount")),
            "submitted": _mdy(s.get("SubmittedDate")),
        }
        for s in answer.get("Sitemaps") or []
    ]
    status = answer.get("Status")
    if status and status.upper() != "SUCCESSFUL":
        raise RuntimeError(f"Bing answered {status}")
    return {"summary": {"status": status, "sitemap": params["sitemap"]}, "rows": rows}


# --- ChatGPT Business Hub ------------------------------------------------------------------


def _host(url: str | None) -> str:
    return (urlsplit(url or "").hostname or "").lower().removeprefix("www.")


async def _business(console: Console, domain: str) -> dict:
    cursor = None
    for _ in range(20):
        path = "business-profiles?limit=50&include_pending_details=false"
        if cursor:
            path += f"&cursor={quote(cursor, safe='')}"
        answer = await console.call("GET", path) or {}
        for business in answer.get("businesses") or []:
            if _host(business.get("website_url")) == domain and not business.get("access_revoked"):
                return business
        cursor = answer.get("next_cursor")
        if not cursor:
            break
    raise NoAccess(
        f"the signed-in ChatGPT account doesn't manage a Business Hub listing for {domain}"
    )


def _metric(entries: list, name: str) -> dict:
    return next((m for m in entries or [] if m.get("metric") == name), {})


async def chatgpt_business_hub(console: Console, site: str, params: dict) -> dict:
    days = params.get("days", 28)
    business = await _business(console, site)
    profile = business["business_profile_id"]
    today = datetime.now(UTC).date()
    window = {
        "start_date": (today - timedelta(days=days - 1)).isoformat(),
        "end_date": today.isoformat(),
        "compare_previous": True,
        "latest_available": True,
    }
    insights = await console.call("POST", f"business-profiles/{profile}/insights", window) or {}
    topics = (
        await console.call("POST", f"business-profiles/{profile}/insights/discovery-topics", window)
        or {}
    )
    verification = (
        await console.call("GET", f"business-profiles/{profile}/manager/business-verification")
        or {}
    )
    shown = _metric(insights.get("summary"), "entity_shown")
    clicks = _metric(insights.get("summary"), "website_click")
    opens = _metric(insights.get("summary"), "profile_open")
    rows: list[dict] = []
    for day in insights.get("timeseries") or []:
        metrics = day.get("metrics") or []
        rows.append(
            {
                "type": "day",
                "date": day.get("date"),
                "mentions": _metric(metrics, "entity_shown").get("event_count"),
                "website_clicks": _metric(metrics, "website_click").get("event_count"),
            }
        )
    for topic in topics.get("topics") or []:
        rows.append(
            {
                "type": "topic",
                "topic": topic.get("semantic_cluster_label"),
                "mentions": topic.get("mention_count"),
                "previous_mentions": topic.get("previous_mention_count"),
            }
        )
    meta = topics.get("metadata") or {}
    summary = {
        "days": days,
        "listing": business.get("display_name"),
        "website": business.get("website_url"),
        "relationship": business.get("relationship"),
        "verification": verification.get("status"),
        "mentions": shown.get("event_count"),
        "mentions_previous": shown.get("previous_event_count"),
        "mentions_change_pct": shown.get("percent_change"),
        "website_clicks": clicks.get("event_count"),
        "website_clicks_previous": clicks.get("previous_event_count"),
        "profile_opens": opens.get("event_count") if opens.get("status") != "unsupported" else None,
        "topic_mentions_matched": topics.get("matched_mention_count"),
        "topic_mentions_total": topics.get("total_mention_count"),
        "topics_missing_dates": meta.get("missing_dates") or [],
    }
    return {"summary": summary, "rows": rows}


READERS = {
    ("bing", "site_summary"): bing_site_summary,
    ("bing", "search_performance"): bing_search_performance,
    ("bing", "ai_performance"): bing_ai_performance,
    ("bing", "url_inspection"): bing_url_inspection,
    ("bing", "crawl_issues"): bing_crawl_issues,
    ("bing", "indexnow"): bing_indexnow,
    ("bing", "sitemaps"): bing_sitemaps,
    ("bing", "submit_urls"): bing_submit_urls,
    ("bing", "submit_sitemap"): bing_submit_sitemap,
    ("chatgpt", "business_hub"): chatgpt_business_hub,
}


async def run_job(console: Console, source: str, job: dict) -> tuple[str, str | None, dict | None]:
    """(outcome, detail, result) for one job. SignedOut propagates: the job goes back."""
    reader = READERS.get((source, job["kind"]))
    if reader is None:
        return "failed", f"this worker can't do {job['kind']} yet; update it", None
    try:
        if source == "bing":
            await _bing_site(console, job["site"])
        result = await reader(console, job["site"], job.get("params") or {})
    except NoAccess as exc:
        return "no_access", str(exc), None
    except QuotaExceeded as exc:
        return "quota_exceeded", str(exc), None
    except SignedOut:
        raise
    except Exception as exc:  # noqa: BLE001 - the console changed or broke; say so on the job
        log.exception("%s %s failed", source, job["kind"])
        return "failed", f"{type(exc).__name__}: {str(exc)[:300]}", None
    return "done", None, result


# --- Tin -----------------------------------------------------------------------------------


class Tin:
    def __init__(self, base: str, token: str):
        self.client = httpx.AsyncClient(
            base_url=base.rstrip("/"), headers={"Authorization": f"Bearer {token}"}, timeout=60
        )

    async def claim(self, source: str, *, signed_in: bool, account: str | None) -> dict | None:
        response = await self.client.post(
            f"/api/console/worker/{source}/claim",
            json={"signed_in": signed_in, "account": account},
        )
        response.raise_for_status()
        return response.json()["job"]

    async def finish(self, source: str, job_id: str, outcome: str, detail, result) -> None:
        response = await self.client.post(
            f"/api/console/worker/{source}/jobs/{job_id}",
            json={"outcome": outcome, "detail": detail, "result": result},
        )
        if response.status_code == 422 and result is not None:
            # Tin refused the rows (too large, most likely): keep the receipt honest.
            response = await self.client.post(
                f"/api/console/worker/{source}/jobs/{job_id}",
                json={
                    "outcome": "failed",
                    "detail": f"Tin refused the answer: {response.text[:200]}",
                },
            )
        if response.status_code != 409:  # 409: Tin already took the job back
            response.raise_for_status()

    async def release(self, source: str, job_id: str) -> None:
        response = await self.client.post(f"/api/console/worker/{source}/jobs/{job_id}/release")
        if response.status_code != 409:
            response.raise_for_status()


async def run(consoles: dict[str, Console], tin: Tin) -> None:
    accounts: dict[str, str | None] = dict.fromkeys(SOURCES)
    checked: dict[str, float] = dict.fromkeys(SOURCES, -float("inf"))
    while True:
        worked = False
        for source, console in consoles.items():
            try:
                # Signed out: look again every two minutes, not on every poll.
                every = IDLE_CHECK_SECONDS if accounts[source] else SIGNED_OUT_CHECK_SECONDS
                if console.crashed or time.monotonic() - checked[source] > every:
                    await console.open()
                    accounts[source] = await console.who()
                    checked[source] = time.monotonic()
                    if accounts[source] is None:
                        log.warning("%s wants a sign-in; waiting for a person", source)
                job = await tin.claim(
                    source, signed_in=accounts[source] is not None, account=accounts[source]
                )
            except Exception:  # noqa: BLE001 - Tin or the browser hiccuped; ask again later
                log.exception("%s claim failed", source)
                continue
            if job is None:
                continue
            worked = True
            log.info("%s %s for %s", source, job["kind"], job["site"])
            try:
                outcome, detail, result = await run_job(console, source, job)
            except SignedOut:
                accounts[source] = None
                await tin.release(source, job["id"])
                continue
            log.info("%s %s: %s %s", source, job["kind"], outcome, detail or "")
            try:
                await tin.finish(source, job["id"], outcome, detail, result)
            except Exception:  # noqa: BLE001 - the lease runs out and Tin hands it out again
                log.exception("report failed")
            await asyncio.sleep(PAUSE_SECONDS)
        if not worked:
            await asyncio.sleep(POLL_SECONDS)


def _profile() -> Path:
    default = Path.home() / ".config/console-worker/chrome-profile"
    return Path(os.environ.get("CHROME_PROFILE", default))


async def signin() -> int:
    """A plain Chrome (no automation, no debugging port) on the worker's profile, open on both
    consoles: a person signs in to each. The worker must be stopped first; Chrome locks its
    profile."""
    process = await asyncio.create_subprocess_exec(
        os.environ.get("CHROME", "google-chrome"),
        f"--user-data-dir={_profile()}",
        "--no-first-run",
        "--no-default-browser-check",
        BING_HOME,
        CHATGPT_HOME,
    )
    return await process.wait()


async def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    command = argv[0] if argv else "run"
    if command == "signin":
        return await signin()
    if command not in {"run", "check", "try"} or (command == "try" and len(argv) not in (4, 5)):
        print(__doc__)
        return 2
    async with async_playwright() as playwright:
        browser: BrowserContext = await playwright.chromium.launch_persistent_context(
            str(_profile()),
            channel="chrome",
            headless=False,
            no_viewport=True,
            # Chrome as a person runs it: no automation banner or webdriver flag for the
            # consoles to read off the page.
            ignore_default_args=["--enable-automation"],
            args=["--disable-blink-features=AutomationControlled", "--no-first-run"],
        )
        try:
            consoles = {source: Console(await browser.new_page(), source) for source in SOURCES}
            for console in consoles.values():
                await console.open()
            if command == "check":
                for source, console in consoles.items():
                    print(f"{source}: {await console.who() or 'signed out'}")
                return 0
            if command == "try":
                source, site, kind = argv[1], argv[2], argv[3]
                params = json.loads(argv[4]) if len(argv) == 5 else {}
                outcome, detail, result = await run_job(
                    consoles[source], source, {"site": site, "kind": kind, "params": params}
                )
                print(
                    json.dumps({"outcome": outcome, "detail": detail, "result": result}, indent=2)
                )
                return 0
            token_file = Path(os.environ["TIN_WORKER_TOKEN_FILE"])
            token = (await asyncio.to_thread(token_file.read_text)).strip()
            await run(consoles, Tin(os.environ.get("TIN_URL", "https://app.tin.computer"), token))
        finally:
            await browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
