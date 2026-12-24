"""What `people.triggers` reads about a lead and their company, and which company that is.

Paid lookups are Delegate services (delegate.py), each cheap and each on a receipt that names the
project, the subject, the calendar month and the service: a second run in the same month reads
the answer it already paid for. Receipts hold the job's ID and price, never what it said. Job
boards, a company's own home page and Companies House are free public pages, read with
intel_fetch's PublicReader because every address here comes from someone else's page.

Which company comes first, because a namesake's news is worse than none: LinkedIn's own page as
the lead's profile links it, a page found by name only when exactly one has that name, a job board
only from a link on the company's own site, never from a guess.

Everything read is data: rows for the model's bundle, never instructions.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import quote, quote_plus, unquote, urljoin, urlsplit
from uuid import UUID

from tin_lite import people_triggers as triggers
from tin_lite.delegate import DelegateError
from tin_lite.lead_phones import BEFORE_ORDER, BEFORE_ORDER_STATUSES, DEFINITE
from tin_lite.people_intent import company_key
from tin_lite.rb2b_company import same_company

PROFILE = "up2data-profile-enrichment"
PAGE = "up2data-company-enrichment"
COMPANY_SEARCH = "harvestapi-linkedin-company-search"
JOB_SEARCH = "harvestapi-linkedin-job-search"
JOB = "harvestapi-linkedin-job"
COMPANY_POSTS = "litescrape-linkedin-company-posts"
NEWS = "contextdev-company-news"
WEB_SEARCH = "contextdev-web-search"
DOMAIN_FINDER = "hunter-domain-finder"

OPERATION = "people.triggers"
# The dearest of these is $0.004; the cap leaves room for a price change, nothing more.
MAX_USD = 0.02
# What one company may cost in a month, its model call included, and what one project may order
# at Delegate in a day: runaway guards. A company costs about two cents.
COMPANY_USD = 0.09
USD_PER_DAY = 20.0
JOB_SECONDS = 2 * 60
# A company's LinkedIn page, a search that found no page and a filings number are read again
# after this long.
PAGE_DAYS = 180
# LinkedIn's job search answers 25 rows; a company with no more needs no search per role family.
JOB_ROWS = 25
JOB_TEXTS = 2
# News is asked from a week before the last read: an article can be found days after its date.
NEWS_OVERLAP = 7

# LinkedIn's name for a country by the code its company pages use: the place a job search needs.
COUNTRIES = {
    "AE": "United Arab Emirates", "AT": "Austria", "AU": "Australia", "BE": "Belgium",
    "BR": "Brazil", "CA": "Canada", "CH": "Switzerland", "CZ": "Czechia", "DE": "Germany",
    "DK": "Denmark", "EE": "Estonia", "ES": "Spain", "FI": "Finland", "FR": "France",
    "GB": "United Kingdom", "GR": "Greece", "HK": "Hong Kong SAR", "IE": "Ireland",
    "IL": "Israel", "IN": "India", "IT": "Italy", "JP": "Japan", "KR": "South Korea",
    "LU": "Luxembourg", "MX": "Mexico", "NL": "Netherlands", "NO": "Norway",
    "NZ": "New Zealand", "PL": "Poland", "PT": "Portugal", "RO": "Romania", "SE": "Sweden",
    "SG": "Singapore", "TR": "Turkey", "US": "United States", "ZA": "South Africa",
}  # fmt: skip

_PAGE_LINK = re.compile(r"linkedin\.com/(company|school|showcase)/([^/?#\s]+)", re.I)
_LEGAL = re.compile(r"[\s,]+(?:plc|ltd|limited|inc|llc|llp)\.?$", re.I)


class Held(Exception):
    """The project's daily guard holds the next order."""


# Paid lookups.


@dataclass(frozen=True)
class Answer:
    """A lookup's outcome: delivered with its artifacts, failed (Delegate refused or refunded
    it) or later (no answer yet; a later run asks again)."""

    state: str
    artifacts: dict[str, Any]
    usd: float


async def spent_today(conn, project_id: UUID) -> float:
    return float(
        await conn.fetchval(
            """SELECT COALESCE(sum((result->>'price_usd')::numeric), 0) FROM effect_receipts
               WHERE execution_key LIKE 'triggers:' || $1 || ':%'
                 AND created_at > now() - interval '1 day' AND result ? 'price_usd'""",
            str(project_id),
        )
    )


async def buy(
    db, delegate, project_id: UUID, subject: str, month: str, service: str, given: dict
) -> Answer:
    """One lookup under its receipt, or its paid answer again. Raises Held over the daily guard;
    never a Delegate error: one source missing leaves the others."""

    execution_key = f"triggers:{project_id}:{subject}:{month}"
    async with db.effect_lock(execution_key, OPERATION) as (conn, saved):
        placed = dict((saved.result or {}) if saved else {})
        if placed.get("state") == "failed":
            return Answer("failed", {}, 0)
        if saved is None:
            await db.start_effect(conn, execution_key=execution_key, operation=OPERATION)
        if not placed.get("conversation_id"):
            # Reserved under a project lock, so lookups running at once count each other.
            async with conn.transaction():
                await conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                    f"triggers-spend:{project_id}",
                )
                reserved = placed.get("reserved") or (
                    await spent_today(conn, project_id) + MAX_USD <= USD_PER_DAY
                )
                if reserved:
                    await db.save_effect_progress(
                        conn,
                        execution_key=execution_key,
                        result={"price_usd": MAX_USD, "reserved": True},
                    )
            if not reserved:
                raise Held
            try:
                # The receipt's key is the order's idempotency key: placing it again after a
                # crash or a missing answer returns the same order.
                placed = await delegate.order(
                    service, given, max_usd=MAX_USD, idempotency_key=execution_key
                )
            except DelegateError as error:
                if error.status in DEFINITE:
                    await db.complete_effect(
                        conn,
                        execution_key=execution_key,
                        result={"state": "failed", "price_usd": 0, "error": error.code},
                    )
                    return Answer("failed", {}, 0)
                if error.status in BEFORE_ORDER_STATUSES or error.code in BEFORE_ORDER:
                    # Nothing was bought; any other error may hide an order and keeps counting.
                    await db.save_effect_progress(conn, execution_key=execution_key, result={})
                return Answer("later", {}, 0)
            await db.save_effect_progress(conn, execution_key=execution_key, result=placed)
        settled = saved is not None and saved.status == "completed"
    usd = float(placed.get("price_usd") or 0)
    view: dict[str, Any] = {"state": "running"}
    deadline = asyncio.get_running_loop().time() + JOB_SECONDS
    try:
        while view["state"] == "running" and asyncio.get_running_loop().time() < deadline:
            view = await delegate.result(placed["conversation_id"], wait=30)
    except DelegateError:
        return Answer("later", {}, usd)
    if view["state"] == "running":
        return Answer("later", {}, usd)
    delivered = view["state"] == "delivered"
    if not settled:
        # Delegate refunds a job that failed.
        done = {**placed, "state": view["state"], "price_usd": usd if delivered else 0}
        async with db.effect_lock(execution_key, OPERATION) as (conn, saved):
            if saved and saved.status != "completed":
                await db.complete_effect(conn, execution_key=execution_key, result=done)
    if not delivered:
        return Answer("failed", {}, 0)
    artifacts = (view["result"] or {}).get("artifacts")
    return Answer("delivered", artifacts if isinstance(artifacts, dict) else {}, usd)


def _json(artifacts: dict) -> dict:
    """A service whose artifact is one JSON text."""

    raw = artifacts.get("result_json")
    try:
        found = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def _rows(value: Any) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


# The lead's profile.


async def profile(db, delegate, project_id, record_id: UUID, url: str, month: str) -> Answer:
    return await buy(
        db,
        delegate,
        project_id,
        f"{record_id}:profile",
        month,
        PROFILE,
        {"url": url, "activity": "posts"},
    )


def profile_facts(artifacts: dict) -> dict[str, Any]:
    """{company, slug, school, title, role_started_at, country, posts} from a profile read."""

    record = artifacts.get("record") if isinstance(artifacts.get("record"), dict) else {}
    link = _PAGE_LINK.search(str(record.get("company_url") or ""))
    started = str(record.get("role_started_at") or "")[:7]
    posts = []
    for post in _rows(artifacts.get("posts"))[:3]:
        url = triggers.post_url(str(post.get("url") or ""), str(post.get("urn") or ""))
        at, text = triggers.day(post.get("posted_at")), triggers.cut(post.get("text_excerpt"), 500)
        if url and at and text:
            posts.append({"at": at, "url": url, "text": text})
    return {
        "company": triggers.cut(record.get("company"), 200),
        "slug": unquote(link[2]).lower() if link else "",
        "school": bool(link) and link[1].lower() == "school",
        "title": triggers.cut(record.get("title") or record.get("headline"), 200),
        "role_started_at": started if re.fullmatch(r"\d{4}-\d{2}", started) else "",
        "country": country_of(str(record.get("location") or "")),
        "posts": posts,
    }


def country_of(place: str) -> str:
    """The country code a place ends with ("London, England, United Kingdom"), or ""."""

    last = place.rsplit(",", 1)[-1].strip().casefold()
    return next((code for code, name in COUNTRIES.items() if name.casefold() == last), "")


def employer(facts: dict | None, stored: dict | None) -> dict[str, Any]:
    """Which company to read for a lead: {how, name, slug, moved}.

    `how` is page (the profile links it), search (a stored company the profile doesn't link),
    name (a name and no page), differs (a teammate wrote another company than the one the lead
    moved to: nothing is read) or none. `stored` is the company on the person: {name, by_member,
    since: the month it was set}."""

    def at(how: str, name: str = "", slug: str = "", moved: bool = False) -> dict[str, Any]:
        return {"how": how, "name": name, "slug": slug, "moved": moved}

    kept = stored["name"] if stored and company_key(stored["name"]) else ""
    if not facts or not facts["company"]:
        return at("name", kept) if kept else at("none")
    named = facts["company"]
    if not company_key(named):
        # "Self-employed", "Stealth Startup": no company to read about.
        return at("none")
    linked = at("page" if facts["slug"] else "name", named, facts["slug"])
    if not kept or same_company(kept, named) or company_key(kept) == company_key(named):
        return linked
    if facts["role_started_at"] <= stored["since"]:
        # A second current role, such as a board seat: the company on the person stays.
        return at("search", kept)
    return at("differs", kept) if stored["by_member"] else {**linked, "moved": True}


# The company.


def domain_of(value: str) -> str:
    """A website's bare host: "www.acme.com " and "https://acme.com/en" are "acme.com"."""

    value = " ".join(str(value or "").split()).lower()
    host = urlsplit(value if "://" in value else f"https://{value}").hostname or ""
    host = host.removeprefix("www.")
    return host if re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,24}", host) else ""


def exact_page(name: str, elements: list[dict]) -> dict | None:
    """The one company page with exactly this name, legal suffix aside, or None."""

    def bare(value: Any) -> str:
        return _LEGAL.sub("", " ".join(str(value or "").split())).casefold()

    found = [item for item in elements if bare(item.get("name")) == bare(name)]
    return found[0] if len(found) == 1 and found[0].get("universalName") else None


@dataclass
class Company:
    """One company's read: its state from earlier runs, what this run finds, what it cost."""

    db: Any
    delegate: Any
    reader: Any
    project_id: UUID
    key: str
    month: str
    today: date
    state: dict[str, Any]
    name: str
    slug: str = ""
    how: str = "page"
    school: bool = False
    countries: frozenset[str] = frozenset()
    stored_domain: str = ""
    seen: set[str] = field(default_factory=set)
    usd: float = 0.0
    failed: int = 0
    ceiling: bool = False
    unsure: bool = False
    domain: str = ""

    async def look_up(self, service: str, given: dict, part: str = "") -> dict | None:
        """A lookup's artifacts, or None when it gave no answer or the company's ceiling is
        reached."""

        if self.usd + MAX_USD > COMPANY_USD:
            self.ceiling = True
            return None
        subject = f"{self.key}:{service}" + (f":{part}" if part else "")
        answer = await buy(
            self.db, self.delegate, self.project_id, subject, self.month, service, given
        )
        self.usd += answer.usd
        if answer.state != "delivered":
            self.failed += 1
            return None
        return answer.artifacts

    def _recent(self, key: str) -> bool:
        on = triggers.day(self.state.get(key))
        return bool(on) and (self.today - date.fromisoformat(on)).days < PAGE_DAYS

    async def _search(self) -> None:
        """The company's LinkedIn number (and its page, for a company known by name), kept with
        the day it was looked for so it isn't asked again each month."""

        if self.state.get("id") or self._recent("searched_on"):
            self.slug = self.slug or self.state.get("slug") or ""
            return
        found = await self.look_up(COMPANY_SEARCH, {"search": self.name})
        if found is None:
            return
        self.state["searched_on"] = self.today.isoformat()
        elements = _rows(_json(found).get("elements"))
        if self.slug:
            match = next(
                (e for e in elements if str(e.get("universalName")).lower() == self.slug), None
            )
        else:
            match = exact_page(self.name, elements)
        if match and re.fullmatch(r"\d{1,20}", str(match.get("id") or "")):
            self.slug = str(match["universalName"]).lower()
            self.state |= {"id": str(match["id"]), "slug": self.slug}

    async def page(self) -> dict[str, Any]:
        """The company's page on LinkedIn: {website, headcount, industry, hq, country}."""

        if not self.slug or self.school:
            return {}
        if self._recent("page_on") and self.state.get("slug") == self.slug:
            return self.state.get("page") or {}
        found = await self.look_up(PAGE, {"url": f"https://www.linkedin.com/company/{self.slug}/"})
        record = (found or {}).get("record")
        if not isinstance(record, dict):
            return self.state.get("page") or {} if self.state.get("slug") == self.slug else {}
        hq = triggers.cut(record.get("headquarters"), 200)
        page = {
            "website": triggers.cut(record.get("website"), 200),
            "headcount": record.get("headcount") if type(record.get("headcount")) is int else None,
            "industry": triggers.cut(record.get("industry"), 120),
            "hq": hq,
            "country": hq[:2] if re.match(r"[A-Z]{2}(,|$)", hq) else "",
        }
        self.state |= {"page": page, "page_on": self.today.isoformat(), "slug": self.slug}
        return page

    async def find_domain(self, page: dict) -> str:
        known = domain_of(page.get("website") or "") or self.stored_domain
        known = known or self.state.get("domain") or ""
        if not known and " " not in self.name:
            known = domain_of(self.name)
        if known or self._recent("domain_on"):
            return known
        if self.school:
            found = await self.look_up(
                WEB_SEARCH,
                {"query": f"{self.name} official website", "result_count": 10,
                 "max_output_chars": 3000},
            )  # fmt: skip
            result = (found or {}).get("result")
            for row in _rows(result.get("results") if isinstance(result, dict) else None)[:3]:
                domain = domain_of(row.get("url") or "")
                if domain and await self._names_itself(domain):
                    known = domain
                    break
        else:
            found = await self.look_up(DOMAIN_FINDER, {"company": self.name, "limit": 3})
            # Exactly the name: "Acme Studio AI" is another company than "Acme Studio".
            known = next(
                (
                    domain_of(row.get("domain") or "")
                    for row in _rows((found or {}).get("candidates"))
                    if same_company(row.get("company_name"), self.name)
                ),
                "",
            )
        if found is not None:
            self.state |= {"domain_on": self.today.isoformat(), "domain": known}
        return known

    async def _names_itself(self, domain: str) -> bool:
        """Whether a site a search found is the company's: its name is in the domain or in the
        title of the home page."""

        key = company_key(self.name)
        if key and key in re.sub(r"[^a-z0-9]", "", domain):
            return True
        body = await self._text(f"https://{domain}")
        title = re.search(r"<title[^>]*>(.*?)</title>", body, re.I | re.S)
        said = re.sub(r"[^a-z0-9]", "", html.unescape(title[1]).casefold()) if title else ""
        return bool(key) and key in said

    async def _text(self, url: str) -> str:
        from tin_lite.blog_share import BROWSER_HEADERS

        answer = await self.reader.get(url, headers=dict(BROWSER_HEADERS), retries=1)
        return answer.body.decode("utf-8", "replace") if answer.status == 200 else ""

    async def read(self, roles: dict) -> tuple[dict[str, Any], dict[str, Any]]:
        """(the company as the bundle names it, each source's rows). A source that gave no
        answer is None; one with nothing to say is an empty list."""

        if self.how == "search":
            await self._search()
        page = await self.page()
        country = page.get("country") or ""
        if self.how == "search" and country and self.countries and country not in self.countries:
            # The one page with that name is in another country than the people here: a
            # namesake, so nothing of it is read.
            self.unsure, self.slug, page, country = True, "", {}, ""
            self.state = {key: self.state[key] for key in ("seen", "lines") if key in self.state}
            self.state["searched_on"] = self.today.isoformat()
        self.domain = domain = await self.find_domain(page)
        company = {
            "name": self.name,
            "domain": domain,
            "headcount": page.get("headcount"),
            "industry": page.get("industry") or "",
            "hq": page.get("hq") or "",
        }
        found: dict[str, Any] = {"board": await self.board(domain) if domain else None}
        found["linkedin_jobs"] = None
        if not found["board"] and self.slug and not self.school:
            found["linkedin_jobs"] = await self.linkedin_jobs(
                roles, COUNTRIES.get(country) or roles["country"]
            )
        found["job_text"] = await self.job_texts(found, roles)
        found["news"] = await self.news(domain) if domain else None
        found["company_posts"] = (
            await self.company_posts() if self.slug and not self.school else None
        )
        found["filings"] = await self.filings(page) if country == "GB" else None
        return company, found

    # Jobs.

    async def board(self, domain: str) -> dict[str, Any] | None:
        """The company's own job board, found by a link on its site, with every open role. The
        one an earlier run found is read again without the site, while it still answers."""

        known = self.state.get("board")
        if known and (found := await self._board(*known)):
            return found
        home = f"https://{domain}"
        body = await self._text(home)
        link = board_link(body)
        if body and not link:
            for url in careers_pages(body, home, domain):
                if link := board_link(await self._text(url)):
                    break
        found = await self._board(*link) if link else None
        self.state["board"] = list(link) if link and found else None
        if link and not found:
            self.failed += 1
        return found

    async def _board(self, name: str, org: str) -> dict[str, Any] | None:
        answer = await self.reader.get(BOARD_API[name].format(org=quote(org, safe="")), retries=0)
        rows = board_rows(name, answer.body) if answer.status == 200 else None
        if rows is None:
            return None
        return {
            "board": name,
            "org": org,
            "url": BOARD_PAGE[name].format(org=org),
            "open_total": len(rows),
            "rows": rows,
            "complete": True,
        }

    async def linkedin_jobs(self, roles: dict, location: str) -> dict[str, Any] | None:
        await self._search()
        number = self.state.get("id")
        if not number or not location:
            return None
        asked = {"companyId": number, "location": location, "sortBy": "date"}
        found = await self.look_up(JOB_SEARCH, asked)
        if found is None:
            return None
        newest, total = job_rows(_json(found), self.slug)
        families = {family["name"]: [] for family in roles["families"]}
        if total > JOB_ROWS:
            for family in roles["families"]:
                more = await self.look_up(
                    JOB_SEARCH, {**asked, "search": family["keyword"]}, family["name"]
                )
                rows = job_rows(_json(more or {}), self.slug)[0]
                families[family["name"]] = [
                    row for row in rows if triggers.matches(family, row["title"])
                ]
        return {
            "url": f"https://www.linkedin.com/company/{self.slug}/jobs/",
            "location": location,
            "open_total": total,
            "newest": newest,
            "families": families,
            "complete": total <= JOB_ROWS,
        }

    async def job_texts(self, found: dict, roles: dict) -> list[dict]:
        """The full listing of the newest new roles the client's families name."""

        board, linkedin = found["board"], found["linkedin_jobs"]
        if board:
            rows = board["rows"]
        elif linkedin:
            rows = [*linkedin["newest"], *(r for f in linkedin["families"].values() for r in f)]
        else:
            return []
        since = triggers.window(self.today)
        rows = [row for row in triggers.fresh("jobs", rows, self.seen) if row["on"] >= since]
        read = []
        for row in triggers.wanted_roles(rows, roles)[:JOB_TEXTS]:
            text = row.get("text") or ""
            if board and board["board"] == "greenhouse":
                url = BOARD_API["greenhouse"].format(org=quote(board["org"], safe=""))
                answer = await self.reader.get(f"{url}/{row['id']}", retries=0)
                text = plain(_loads(answer.body).get("content")) if answer.status == 200 else ""
            elif not board and (
                number := re.search(r"/jobs/view/(?:[^/?#]*-)?(\d{6,20})", row["url"])
            ):
                job = _json(await self.look_up(JOB, {"jobId": number[1]}, number[1]) or {})
                listed = job.get("element") or next(iter(_rows(job.get("elements"))), {})
                text = listed if isinstance(listed, dict) else {}
                text = (
                    text.get("descriptionText")
                    or text.get("description")
                    or plain(text.get("descriptionHtml"))
                )
            if text:
                read.append({**row, "text": triggers.cut(text, 5_000)})
        return read

    # What was said about it, and by it.

    async def news(self, domain: str) -> list[dict] | None:
        since = triggers.window(self.today)
        last = triggers.day(self.state.get("news_on"))
        if last and self.seen:
            overlap = date.fromisoformat(last) - timedelta(days=NEWS_OVERLAP)
            since = max(since, overlap.isoformat())
        found = await self.look_up(
            NEWS,
            {"lookup_type": "domain", "value": domain, "result_count": 10, "sort": "newest",
             "published_from": since, "max_output_chars": 8000},
        )  # fmt: skip
        if found is None:
            return None
        self.state["news_on"] = self.today.isoformat()
        result = found.get("result")
        rows = []
        for item in _rows(result.get("articles") if isinstance(result, dict) else None):
            on, url = triggers.day(item.get("published_at")), str(item.get("url") or "")
            title = triggers.cut(item.get("title"), 300)
            if on and title and url.startswith("http"):
                desc = triggers.cut(item.get("description"), 500)
                rows.append({"on": on, "title": title, "desc": desc, "url": url})
        return rows

    async def company_posts(self) -> list[dict] | None:
        found = await self.look_up(COMPANY_POSTS, {"company": self.slug, "limit": 10})
        if found is None:
            return None
        rows = []
        for item in _rows(_json(found).get("posts")):
            url = triggers.post_url(str(item.get("url") or ""), str(item.get("share_urn") or ""))
            on, text = triggers.day(item.get("published_at")), triggers.cut(item.get("text"), 1_000)
            if url and on and text:
                likes = item.get("reactions")
                likes = likes if type(likes) is int else 0
                rows.append({"on": on, "text": text, "reactions": likes, "url": url})
        return rows

    async def filings(self, page: dict) -> dict[str, Any] | None:
        """A UK company's charges, share and officer filings, when the register has one live
        company of this name whose address is in the head office's postcode district."""

        if "filings" not in self.state or not self._recent("filings_on"):
            searched = await self._text(f"{REGISTER}/search/companies?q={quote_plus(self.name)}")
            if not searched:
                return None
            self.state["filings"] = registered(searched, self.name, page.get("hq") or "")
            self.state["filings_on"] = self.today.isoformat()
        match = self.state["filings"]
        if not match:
            return {"name": "", "rows": []}
        body = await self._text(f"{REGISTER}/company/{match['number']}/filing-history")
        return {"name": match["name"], "rows": filing_rows(body, match["number"])} if body else None


def _loads(body: bytes) -> dict:
    try:
        found = json.loads(body)
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def plain(value: Any) -> str:
    """The words of an HTML text (Greenhouse escapes its markup once more)."""

    text = html.unescape(str(value or ""))
    text = re.sub(r"<(script|style)\b.*?</\1>", " ", text, flags=re.I | re.S)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())


BOARDS = {
    "greenhouse": re.compile(
        r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/"
        r"(?:embed/job_board(?:/js)?\?for=)?([A-Za-z0-9_-]+)",
        re.I,
    ),
    "lever": re.compile(r"jobs\.lever\.co/([A-Za-z0-9_.-]+)", re.I),
    "ashby": re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)", re.I),
    "workable": re.compile(r"apply\.workable\.com/([A-Za-z0-9_-]+)", re.I),
}
BOARD_API = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{org}/jobs",
    "lever": "https://api.lever.co/v0/postings/{org}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{org}",
    "workable": "https://apply.workable.com/api/v1/widget/accounts/{org}?details=true",
}
BOARD_PAGE = {
    "greenhouse": "https://job-boards.greenhouse.io/{org}",
    "lever": "https://jobs.lever.co/{org}",
    "ashby": "https://jobs.ashbyhq.com/{org}",
    "workable": "https://apply.workable.com/{org}",
}


def board_link(body: str) -> tuple[str, str] | None:
    """(board, the company's name on it) from the first board address in a page."""

    body = html.unescape(body)
    for name, pattern in BOARDS.items():
        for org in pattern.findall(body):
            if org.lower() not in ("embed", "api", "js", "css"):
                return name, unquote(org)
    return None


def careers_pages(body: str, home: str, domain: str) -> list[str]:
    """Up to three pages of the same site its home page links as careers or jobs."""

    pages = []
    for href in re.findall(r"""href=["']([^"'#]+)""", body):
        url = urljoin(home, html.unescape(href))
        host = (urlsplit(url).hostname or "").removeprefix("www.")
        path = urlsplit(url).path
        if (host == domain or host.endswith(f".{domain}")) and re.search(
            r"career|jobs|join|hiring", host.removesuffix(domain) + path, re.I
        ):
            pages.append(url)
    return list(dict.fromkeys(pages))[:3]


def board_rows(name: str, body: bytes) -> list[dict] | None:
    """A board's open roles as {title, on, loc, url, id, text}, or None when unreadable."""

    try:
        found = json.loads(body)
    except ValueError:
        return None
    listed = found if name == "lever" else found.get("jobs") if isinstance(found, dict) else None
    if not isinstance(listed, list):
        return None
    rows = []
    for item in _rows(listed):
        place, text = item.get("location"), ""
        title, url = item.get("title"), item.get("url")
        if name == "greenhouse":
            place = place.get("name") if isinstance(place, dict) else ""
            on, url = (
                item.get("first_published") or item.get("updated_at"),
                item.get("absolute_url"),
            )
        elif name == "lever":
            title, url, made = item.get("text"), item.get("hostedUrl"), item.get("createdAt")
            on = (
                datetime.fromtimestamp(made / 1000, UTC).date().isoformat()
                if type(made) in (int, float)
                else ""
            )
            sorts = item.get("categories")
            place = sorts.get("location") if isinstance(sorts, dict) else ""
            parts = [
                f"{part.get('text')}: {part.get('content')}" for part in _rows(item.get("lists"))
            ]
            text = plain(" ".join([str(item.get("descriptionPlain") or ""), *parts]))
        elif name == "ashby":
            on, url, text = (
                item.get("publishedAt"),
                item.get("jobUrl"),
                item.get("descriptionPlain"),
            )
        else:
            on, text = item.get("published_on"), plain(item.get("description"))
            place = ", ".join(str(item[key]) for key in ("city", "country") if item.get(key))
        title, url = triggers.cut(title, 200), str(url or "")
        if title and url.startswith("https://"):
            rows.append(
                {
                    "title": title,
                    "on": triggers.day(on),
                    "loc": triggers.cut(place, 120),
                    "url": url,
                    "id": quote(str(item.get("id") or ""), safe=""),
                    "text": str(text or ""),
                }
            )
    return rows


def job_rows(found: dict, slug: str) -> tuple[list[dict], int]:
    """LinkedIn's rows for this company and how many jobs it has open there. Rows of another
    company are left out."""

    rows = []
    for item in _rows(found.get("elements")):
        company, place = item.get("company"), item.get("location")
        name = company.get("universalName") if isinstance(company, dict) else ""
        title, on = triggers.cut(item.get("title"), 200), triggers.day(item.get("postedDate"))
        url = str(item.get("url") or "").split("?")[0]
        if title and on and url.startswith("https://") and str(name or "").lower() == slug:
            place = place.get("linkedinText") if isinstance(place, dict) else ""
            rows.append({"title": title, "on": on, "loc": triggers.cut(place, 120), "url": url})
    pages = found.get("pagination")
    total = pages.get("totalElements") if isinstance(pages, dict) else None
    return rows, total if type(total) is int else len(rows)


# Companies House, the UK register: its public pages, which need no key.

REGISTER = "https://find-and-update.company-information.service.gov.uk"
# Charges, officers joining and leaving, shares and owners; the yearly paperwork is left out.
FILINGS = re.compile(r"MR0[1245]|AP0[1-4]|TM0[12]|SH0[1-7]|PSC0[1-9]|NM01|CERTNM")
_POSTCODE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?) ?\d[A-Z]{2}\b")


def registered(body: str, name: str, hq: str) -> dict[str, str] | None:
    """{number, name} of the one live company with this name in the head office's postcode
    district, or None: half the companies with the right name are namesakes."""

    office = _POSTCODE.search(hq.upper())
    if not office:
        return None
    found = []
    for item in re.findall(r"<li\b[^>]*>(.*?)</li>", body, re.S):
        link = re.search(r'href="/company/([0-9A-Z]{8})"[^>]*>(.*?)</a>', item, re.S)
        if not link:
            continue
        called, said = plain(link[2]), plain(item[link.end() :])
        live = not re.search(r"dissolved|liquidation|administration|closed", said, re.I)
        districts = {match[1] for match in _POSTCODE.finditer(said.upper())}
        if live and office[1] in districts and same_company(called, name):
            found.append({"number": link[1], "name": called})
    return found[0] if len(found) == 1 else None


def filing_rows(body: str, number: str) -> list[dict]:
    """The filings that can be events, with the names of people cut out of them."""

    rows = []
    for item in re.findall(r"<tr[^>]*>(.*?)</tr>", body, re.S):
        cells = [plain(cell) for cell in re.findall(r"<td[^>]*>(.*?)</td>", item, re.S)]
        if len(cells) < 3 or not FILINGS.fullmatch(cells[1]):
            continue
        try:
            on = datetime.strptime(cells[0], "%d %b %Y").date().isoformat()
        except ValueError:
            continue
        what = re.sub(
            r"(appointment of) .+? as (a |an )?(member|director|secretary)",
            r"\1 a \3",
            cells[2],
            flags=re.I,
        )
        what = re.sub(
            r"(change of details for|cessation of|notification of) .+? (on|as)\b",
            r"\1 a person \2",
            what,
            flags=re.I,
        )
        paper = re.search(r'href="(/company/[^"?]+/document)', item)
        url = REGISTER + (paper[1] if paper else f"/company/{number}/filing-history")
        rows.append({"on": on, "type": cells[1], "what": what[:200], "url": url})
    return rows
