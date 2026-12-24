"""Site checks for organic-audit-v10, computed from saved evidence only.

Every function here is deterministic over the saved robots.txt, sitemap, static HTML facts,
provider crawl and Search Console rows, so a later reader can recompute the findings.
Unobserved facts are unknown, never passes: a page Tin could not read has no H1 verdict,
and structured data is reported missing only where v16 can judge it: key pages whose content
is in the static HTML, as a likely finding.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from tin_lite.organic_audit_format import count, site_finding
from tin_lite.organic_audit_site import (
    AI_SEARCH_CRAWLERS,
    FETCH_AGENT,
    GOOGLE_AGENT,
    ORGANIZATION_TYPES,
    ai_crawlers,
    brand_key,
    canonical_elsewhere,
    client_rendered,
    crawler_stances,
    entity_candidates,
    host_brand,
    is_ad_landing_url,
    is_noindex,
    is_utility_url,
    lacks_link_preview,
    language_prefix,
    legal_kinds,
    named_groups_missing_wildcard_rules,
    path_allowed,
    robots_allows,
    schema_broken,
    segments,
    url_key,
)

VITALS = {"lcp_ms": (2500, 4000), "inp_ms": (200, 500), "cls": (0.1, 0.25)}
VITAL_LABELS = {"lcp_ms": "LCP", "inp_ms": "INP", "cls": "CLS"}
SPEED_SOURCES = {
    "page_field": "field data for this page",
    "site_field": "site-wide field data",
    "lab": "lab data",
}
# Title and description lengths search results usually show in full.
TITLE_CHARS = (15, 65)
DESCRIPTION_CHARS = (50, 160)
# First path segments of pages that publish articles, guides or answers.
ARTICLE_SECTIONS = frozenset(
    {
        "blog",
        "articles",
        "article",
        "posts",
        "post",
        "news",
        "guides",
        "guide",
        "learn",
        "resources",
        "answers",
        "insights",
        "library",
        "docs",
    }
)
ABOUT_SEGMENTS = frozenset({"about", "about-us", "company", "team", "our-story", "who-we-are"})
CONTACT_SEGMENTS = frozenset({"contact", "contact-us", "support", "help"})
# Structured data types that state each fact (audit policy v16's missing-schema check).
OFFER_TYPES = frozenset(
    {
        "Product",
        "ProductGroup",
        "SoftwareApplication",
        "WebApplication",
        "MobileApplication",
        "Service",
        "Offer",
        "AggregateOffer",
    }
)
FAQ_TYPES = frozenset({"FAQPage", "QAPage"})
ARTICLE_TYPES = frozenset(
    {"Article", "BlogPosting", "NewsArticle", "TechArticle", "Report", "ScholarlyArticle"}
)
PRICING_SEGMENTS = frozenset({"pricing", "plans", "price", "prices"})
FAQ_SEGMENTS = frozenset({"faq", "faqs"})
# Article sections whose pages should carry Article data; docs and libraries are reference.
ARTICLE_SCHEMA_SECTIONS = ARTICLE_SECTIONS - {"docs", "library", "resources"}
LIGHTHOUSE_LABELS = {
    "seo": "SEO",
    "accessibility": "accessibility",
    "best-practices": "best practices",
}


def _path(url: str) -> str:
    parts = urlsplit(url)
    return (parts.path or "/") + (f"?{parts.query}" if parts.query else "")


def _fmt(value: float) -> str:
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.1f}"


class SiteView:
    """Lookup tables over one run's saved evidence, keyed by host-independent URL keys."""

    def __init__(
        self,
        *,
        host: str,
        hosts: tuple[str, ...],
        site: dict,
        crawl_pages: list[dict],
        search_pages: list[dict],
        search_queries: list[dict],
        angles: bool = True,
        basics: bool = False,
        canonical_missing: bool = False,
    ) -> None:
        self.host, self.hosts = host, hosts
        # Audit policy v11's added checks; a run pinned to v10 keeps v10's findings.
        self.angles = angles
        # Audit policy v16's added checks; a run pinned to v15 or earlier keeps its findings.
        self.basics = basics
        # Audit policy v17's added check; a run pinned to v16 or earlier keeps its findings.
        self.canonical_missing = canonical_missing
        files = site.get("files") or {}
        self.site_status = files.get("status", "not_collected")
        self.robots = files.get("robots") or {
            "status": "unreachable" if self.site_status == "unavailable" else "not_collected"
        }
        self.sitemaps = files.get("sitemaps") or {}
        self.entries = [
            entry for entry in self.sitemaps.get("urls", []) if self.in_scope(entry["loc"])
        ]
        self.sitemap_keys = {url_key(entry["loc"]) for entry in self.entries}
        self.facts: dict[str, dict] = {}
        for record in site.get("pages", []):
            key = url_key(record["url"])
            current = self.facts.get(key)
            if current is None or (
                current.get("fetch") != "observed" and record.get("fetch") == "observed"
            ):
                self.facts[key] = record
        self.crawl = {url_key(page["url"]): page for page in crawl_pages}
        self.search: dict[str, dict] = {}
        for row in search_pages:
            entry = self.search.setdefault(
                url_key(row["url"]),
                {"url": row["url"], "clicks": 0, "impressions": 0, "position": row["position"]},
            )
            entry["clicks"] += row["clicks"]
            entry["impressions"] += row["impressions"]
        self.top_query: dict[str, dict] = {}
        for row in search_queries:
            key = url_key(row["url"])
            best = self.top_query.get(key)
            if best is None or row["impressions"] > best["impressions"]:
                self.top_query[key] = row
        self.site_collected = files.get("status") == "observed"
        self.files = files
        self.access = site.get("access") or {"status": "not_collected"}
        self.inspection = site.get("url_inspection") or {"status": "not_collected"}
        self.content_review = site.get("content_review") or {"status": "not_collected"}
        self.share_images = site.get("share_images") or {"status": "not_collected"}
        self.entity = site.get("entity") or {}

    def in_scope(self, url: str) -> bool:
        try:
            parts = urlsplit(url)
        except ValueError:
            return False
        return parts.scheme in {"https", "http"} and parts.hostname in self.hosts

    def observed(self) -> list[dict]:
        return sorted(
            (f for f in self.facts.values() if f.get("fetch") == "observed"),
            key=lambda f: f["url"],
        )

    def title(self, key: str) -> str | None:
        facts = self.facts.get(key) or {}
        if facts.get("fetch") == "observed" and facts.get("title"):
            return facts["title"]
        crawl = self.crawl.get(key) or {}
        return crawl.get("title") or None

    def googlebot_allowed(self, url: str) -> bool | None:
        return robots_allows(self.robots, GOOGLE_AGENT, url)

    def open_to_index(self, key: str) -> bool | None:
        """Served with 2xx, no noindex and not closed to Googlebot. None when unknown."""
        facts = self.facts.get(key)
        if not facts or facts.get("fetch") != "observed":
            if facts and facts.get("fetch") in {"redirect", "http_error"}:
                return False
            return None
        if not 200 <= facts["status_code"] < 300 or is_noindex(facts):
            return False
        allowed = self.googlebot_allowed(facts["url"])
        return None if allowed is None else allowed

    def canonical_elsewhere(self, key: str) -> str | None:
        facts = self.facts.get(key) or {}
        if facts.get("fetch") != "observed":
            return None
        return canonical_elsewhere(facts.get("canonical"), key, self.hosts)

    def search_note(self, key: str) -> str:
        entry = self.search.get(key)
        if not entry or not entry["impressions"]:
            return ""
        query = self.top_query.get(key)
        where = (
            f'ranks position {query["position"]:g} for "{query["query"]}"'
            if query
            else f"average position {entry['position']:g}"
        )
        return f"{where} ({_fmt(entry['impressions'])} impressions, {_fmt(entry['clicks'])} clicks)"


def coverage(view: SiteView, plan: dict | None, *, page_cap: int | None) -> dict:
    """How many sitemap pages Tin actually read, and which it did not.

    A page counts as inspected when Tin received a response for it. Without collected site
    evidence (an explicit answer completion of an older run) the provider crawl is counted.
    """
    if view.site_collected:
        inspected = {
            key
            for key, facts in view.facts.items()
            if facts.get("fetch") in {"observed", "redirect", "http_error", "not_html"}
        }
    else:
        inspected = set(view.crawl)
    sitemap_read = any(
        row.get("status") == "observed" and row.get("kind") == "urlset"
        for row in view.sitemaps.get("files", [])
    )
    # URLs past the stored list were never available to read; they count as not inspected.
    unlisted = (
        max(0, view.sitemaps.get("total_urls", 0) - len(view.sitemaps.get("urls", [])))
        if sitemap_read
        else 0
    )
    skipped = sorted(
        view.sitemap_keys - inspected,
        key=lambda k: (-view.search.get(k, {}).get("impressions", 0), k),
    )
    missed_search = sorted(
        (k for k, v in view.search.items() if v["impressions"] > 0 and k not in inspected),
        key=lambda k: (-view.search[k]["impressions"], k),
    )
    forms = {url_key(entry["loc"]): entry["loc"] for entry in view.entries}
    inspected_sitemap = len(view.sitemap_keys & inspected)
    complete = (
        sitemap_read
        and not skipped
        and not missed_search
        and not view.sitemaps.get("urls_capped")
        and not view.sitemaps.get("unread")
    )
    return {
        "status": "complete" if complete else "partial",
        "site_collected": view.site_collected,
        "site_status": view.site_status,
        "sitemap_read": sitemap_read,
        "sitemap_pages": len(view.sitemap_keys) + unlisted,
        "inspected_sitemap_pages": inspected_sitemap,
        "inspected_pages": len(inspected),
        "page_cap": page_cap,
        "skipped_sitemap_pages": len(skipped) + unlisted,
        "skipped": [
            {"url": forms.get(k, k), "impressions": view.search.get(k, {}).get("impressions", 0)}
            for k in skipped[:500]
        ],
        "skipped_search_pages": [
            {"url": view.search[k]["url"], "impressions": view.search[k]["impressions"]}
            for k in missed_search[:100]
        ],
        "selection": {
            reason: sum(1 for row in (plan or {}).get("selected", []) if row["reason"] == reason)
            for reason in ("homepage", "search_impressions", "section", "section_fill")
        }
        if plan
        else None,
        "sections": (plan or {}).get("sections", [])[:50],
    }


def coverage_label(summary: dict) -> str:
    cap = f" (page cap {summary['page_cap']})" if summary.get("page_cap") else ""
    if summary["sitemap_read"] and summary["status"] == "complete":
        return f"complete: all {summary['sitemap_pages']} sitemap pages inspected{cap}"
    if summary["sitemap_read"]:
        return (
            f"partial: {summary['inspected_sitemap_pages']} of {summary['sitemap_pages']} "
            f"sitemap pages inspected{cap}"
        )
    if not summary.get("site_collected", True):
        reason = (
            "Tin could not read the site"
            if summary.get("site_status") == "unavailable"
            else "site files were not collected"
        )
        return f"partial: {reason}; {count(summary['inspected_pages'], 'page')} crawled"
    return (
        f"partial: no readable sitemap; {count(summary['inspected_pages'], 'page')} inspected{cap}"
    )


def _robots_findings(view: SiteView, host: str, important: dict[str, str]) -> list[dict]:
    robots = view.robots
    status = robots.get("status")
    findings = []
    if status in {"unreachable", "server_error", "redirect"}:
        findings.append(
            site_finding(
                host=host,
                check_id="robots.unavailable",
                category="site",
                area="crawlability_indexation",
                issue="robots.txt could not be read",
                impact="high",
                evidence=[
                    f"{robots.get('url', '/robots.txt')}: "
                    + (
                        f"HTTP {robots['status_code']}"
                        if robots.get("status_code")
                        else "no response"
                    )
                    + ".",
                    "Google treats a robots.txt server error as a temporary block on crawling "
                    "the whole site.",
                ],
                fix=(
                    "Serve /robots.txt with status 200 (or 404 when you have no rules) from "
                    "the site's own host."
                ),
                priority="critical",
                evidence_kind="site_files",
                evidence_refs=["site.files.robots"],
            )
        )
        return findings
    if status not in {"observed", "missing"}:
        return findings
    blocked = [url for key, url in important.items() if view.googlebot_allowed(url) is False]
    if blocked:
        home_blocked = any(url_key(url) == "/" for url in blocked)
        searched = [u for u in blocked if view.search.get(url_key(u), {}).get("impressions")]
        findings.append(
            site_finding(
                host=host,
                check_id="robots.blocks_important_pages",
                category="site",
                area="crawlability_indexation",
                issue="robots.txt stops Google from crawling pages you want found",
                impact="high",
                evidence=[
                    "Disallowed for Googlebot: "
                    f"{count(len(blocked), 'page')} in the sitemap, with search impressions, "
                    "or the homepage.",
                    *(f"{_path(url)}" for url in blocked[:8]),
                ],
                fix=(
                    "Remove or narrow the Disallow rules that match these pages, then confirm "
                    "with Search Console's robots.txt report. Use noindex, not robots.txt, for "
                    "pages that should stay out of results."
                ),
                priority="critical" if home_blocked or searched else "high_impact",
                evidence_kind="site_files",
                urls=blocked,
                status="fail",
                evidence_refs=["site.files.robots"],
            )
        )
    if not robots.get("sitemaps"):
        findings.append(
            site_finding(
                host=host,
                check_id="robots.sitemap_reference_missing",
                category="site",
                area="crawlability_indexation",
                issue="robots.txt does not point crawlers to a sitemap",
                impact="low",
                evidence=[
                    f"robots.txt returned HTTP {robots.get('status_code', 404)}."
                    if status == "missing"
                    else "robots.txt has no Sitemap: line."
                ],
                fix="Add `Sitemap: https://" + host + "/sitemap.xml` (your real sitemap URL).",
                priority="quick_win",
                evidence_kind="site_files",
                evidence_refs=["site.files.robots"],
            )
        )
    if status != "observed":
        return findings
    _, search_crawlers = ai_crawlers(view.angles)
    stances = crawler_stances(robots, angles=view.angles)
    closed = [row for row in stances if row["agent"] in search_crawlers]
    closed = [row for row in closed if row["stance"] == "blocked"]
    if closed:
        findings.append(
            site_finding(
                host=host,
                check_id="robots.ai_search_crawlers_blocked",
                category="site",
                area="crawlability_indexation",
                issue="robots.txt blocks AI search crawlers that fetch pages to cite them",
                impact="medium",
                evidence=[
                    ", ".join(row["agent"] for row in closed)
                    + " cannot fetch the homepage under your robots.txt.",
                    "Training crawlers (GPTBot, ClaudeBot, Google-Extended, Applebot-Extended, "
                    "CCBot) are a separate choice and can stay blocked."
                    if view.angles
                    else "Training crawlers (GPTBot, ClaudeBot, Google-Extended, CCBot) are a "
                    "separate choice and can stay blocked.",
                ],
                fix=(
                    "If you want AI search answers to cite you, allow "
                    + ", ".join(row["agent"] for row in closed)
                    + " in robots.txt."
                    if view.angles
                    else "If you want to be cited in ChatGPT search and Perplexity answers, allow "
                    "OAI-SearchBot, ChatGPT-User and PerplexityBot in robots.txt."
                ),
                priority="high_impact",
                evidence_kind="site_files",
                evidence_refs=["site.files.robots"],
            )
        )
    reopened = named_groups_missing_wildcard_rules(robots)
    if reopened:
        findings.append(
            site_finding(
                host=host,
                check_id="robots.named_group_rules",
                category="site",
                area="crawlability_indexation",
                issue="Named robots.txt groups do not repeat the rules for all crawlers",
                impact="medium",
                evidence=[
                    "A crawler follows only its own group; it does not inherit the "
                    "User-agent: * rules (RFC 9309).",
                    *(
                        f"{row['agent']} may crawl {', '.join(row['reopened'][:5])}, which the "
                        "* group disallows."
                        for row in reopened[:8]
                    ),
                ],
                fix=(
                    "Copy the Disallow lines from the User-agent: * group into each named group "
                    "that should respect them, or confirm the difference is intended."
                ),
                priority="quick_win",
                evidence_kind="site_files",
                evidence_refs=["site.files.robots"],
            )
        )
    return findings


def _sitemap_findings(view: SiteView, host: str) -> list[dict]:
    findings = []
    files = view.sitemaps.get("files", [])
    read = [row for row in files if row.get("status") == "observed"]
    if not view.site_collected:
        return findings
    if any(row.get("status") == "refused" for row in files) and not read:
        return findings  # The site refused Tin's reader; the sitemap is unknown, not missing.
    if not read:
        findings.append(
            site_finding(
                host=host,
                check_id="sitemap.missing",
                category="site",
                area="crawlability_indexation",
                issue="No readable XML sitemap was found",
                impact="medium",
                evidence=[
                    f"{row['url']}: {row.get('status')}"
                    + (f" (HTTP {row['status_code']})" if row.get("status_code") else "")
                    for row in files[:5]
                ]
                or ["No sitemap was referenced or found at /sitemap.xml."],
                fix=(
                    "Publish an XML sitemap of your canonical, indexable pages, reference it in "
                    "robots.txt and submit it in Search Console."
                ),
                priority="quick_win",
                evidence_kind="site_files",
                evidence_refs=["site.files.sitemaps"],
            )
        )
        return findings
    unread = [row for row in files if row.get("status") not in {"observed", "refused"}]
    if unread:
        findings.append(
            site_finding(
                host=host,
                check_id="sitemap.unreadable_files",
                category="site",
                area="crawlability_indexation",
                issue="Some sitemap files could not be read",
                impact="low",
                evidence=[
                    f"{row['url']}: {row.get('status')}"
                    + (f" (HTTP {row['status_code']})" if row.get("status_code") else "")
                    for row in unread[:8]
                ],
                fix="Make every sitemap file listed in robots.txt or the sitemap index return "
                "valid XML with status 200.",
                priority="quick_win",
                evidence_kind="site_files",
                evidence_refs=["site.files.sitemaps"],
            )
        )
    reasons: dict[str, list[str]] = {}
    checked = 0
    for entry in view.entries:
        key = url_key(entry["loc"])
        if urlsplit(entry["loc"]).scheme == "http":
            reasons.setdefault("http", []).append(entry["loc"])
        facts = view.facts.get(key)
        if facts is None or facts.get("fetch") not in {"observed", "redirect", "http_error"}:
            crawl = view.crawl.get(key)
            code = (crawl or {}).get("status_code")
            if type(code) is int:
                checked += 1
                if code >= 300:
                    reasons.setdefault("redirect" if code < 400 else "error", []).append(
                        entry["loc"]
                    )
            continue
        checked += 1
        if facts.get("fetch") == "redirect":
            reasons.setdefault("redirect", []).append(entry["loc"])
        elif facts.get("fetch") == "http_error":
            reasons.setdefault("error", []).append(entry["loc"])
        elif facts.get("fetch") == "observed":
            if is_noindex(facts):
                reasons.setdefault("noindex", []).append(entry["loc"])
            elif view.canonical_elsewhere(key):
                reasons.setdefault("canonical_elsewhere", []).append(entry["loc"])
        if view.googlebot_allowed(entry["loc"]) is False:
            reasons.setdefault("blocked_by_robots", []).append(entry["loc"])
    labels = {
        "http": "on plain HTTP",
        "noindex": "marked noindex",
        "redirect": "redirecting",
        "error": "with an error status",
        "canonical_elsewhere": "canonicalized to another URL",
        "blocked_by_robots": "disallowed for Googlebot",
    }
    affected = sorted({url for urls in reasons.values() for url in urls})
    if affected:
        findings.append(
            site_finding(
                host=host,
                check_id="sitemap.non_indexable_urls",
                category="site",
                area="crawlability_indexation",
                issue="The sitemap lists pages that cannot or should not be indexed",
                impact="high" if len(affected) * 10 >= max(1, checked) else "medium",
                evidence=[
                    f"Of {count(checked, 'sitemap URL')} checked, {len(affected)} cannot or "
                    "should not be indexed: "
                    + "; ".join(f"{len(urls)} {labels[r]}" for r, urls in sorted(reasons.items()))
                    + ".",
                    *(
                        f"{labels[r][0].upper()}{labels[r][1:]}: "
                        + ", ".join(_path(u) for u in urls[:4])
                        for r, urls in sorted(reasons.items())
                    ),
                ],
                fix=(
                    "List only canonical HTTPS URLs that return 200 and are open to indexing. "
                    "Remove redirecting, noindexed, erroring and canonicalized URLs from the "
                    "sitemap."
                ),
                priority="quick_win",
                evidence_kind="site_files",
                urls=affected,
                status="fail",
                evidence_refs=["site.files.sitemaps", "site.pages"],
            )
        )
    ads = [entry["loc"] for entry in view.entries if is_ad_landing_url(entry["loc"])]
    if ads:
        open_ads = [u for u in ads if view.open_to_index(url_key(u)) is True]
        findings.append(
            site_finding(
                host=host,
                check_id="sitemap.ad_landing_urls",
                category="site",
                area="crawlability_indexation",
                issue="The sitemap lists paid-ad landing pages",
                impact="medium",
                evidence=[
                    f"Ad landing pages in the sitemap: {len(ads)}; open to indexing: "
                    f"{len(open_ads)}.",
                    "Examples: " + ", ".join(_path(u) for u in ads[:5]),
                ],
                fix=(
                    "Remove ad landing pages from the sitemap and add noindex to them, or point "
                    "their canonical to the matching organic page."
                ),
                priority="quick_win",
                evidence_kind="site_files",
                urls=ads,
                evidence_refs=["site.files.sitemaps"],
            )
        )
    missing = []
    for key, entry in sorted(view.search.items(), key=lambda item: -item[1]["impressions"]):
        url = entry["url"]
        if (
            entry["impressions"] <= 0
            or key in view.sitemap_keys
            or is_utility_url(url)
            or is_ad_landing_url(url)
            or view.open_to_index(key) is False
            or view.canonical_elsewhere(key)
        ):
            continue
        missing.append(entry)
    if missing:
        findings.append(
            site_finding(
                host=host,
                check_id="sitemap.missing_search_pages",
                category="site",
                area="crawlability_indexation",
                issue="Pages that get search impressions are missing from the sitemap",
                impact="medium",
                evidence=[
                    "Pages with Search Console impressions that are not in the sitemap: "
                    f"{len(missing)}.",
                    *(
                        f"{_path(e['url'])}: {_fmt(e['impressions'])} impressions, "
                        f"{_fmt(e['clicks'])} clicks"
                        + (
                            ""
                            if view.open_to_index(url_key(e["url"])) is True
                            else " (indexability not observed)"
                        )
                        for e in missing[:8]
                    ),
                ],
                fix="Add these canonical pages to the sitemap, or noindex them if they should "
                "not appear in search.",
                priority="quick_win",
                evidence_kind="search_console",
                urls=[e["url"] for e in missing],
                evidence_refs=["search_console.value.pages", "site.files.sitemaps"],
            )
        )
    stamps = [entry.get("lastmod") for entry in view.entries if entry.get("lastmod")]
    if len(stamps) >= 5 and len(set(stamps)) == 1 and len(stamps) == len(view.entries):
        findings.append(
            site_finding(
                host=host,
                check_id="sitemap.uniform_lastmod",
                category="site",
                area="crawlability_indexation",
                issue="Every sitemap URL has the same lastmod date",
                impact="low",
                evidence=[
                    f"All {len(stamps)} URLs report lastmod {stamps[0]}, which usually means "
                    "the build time is stamped on every page. Google then ignores the field."
                ],
                fix="Set lastmod to each page's real last content change, or omit it.",
                priority="quick_win",
                evidence_kind="site_files",
                evidence_refs=["site.files.sitemaps"],
            )
        )
    return findings


def _page_line(view: SiteView, facts: dict, *, include_search: bool = True) -> str:
    key = url_key(facts["url"])
    parts = [_path(facts["url"]), "open to indexing (no noindex tag or header)"]
    note = view.search_note(key) if include_search else ""
    if note:
        parts.append(note)
    if facts.get("title"):
        parts.append(f'title "{facts["title"]}"')
    if facts.get("h1_count") == 0:
        parts.append("no H1")
    canonical = view.canonical_elsewhere(key)
    if canonical:
        parts.append(f"canonical points to {canonical}")
    return ": ".join(parts[:1]) + (" — " + "; ".join(parts[1:]) if len(parts) > 1 else "")


def _indexation_findings(view: SiteView, host: str) -> list[dict]:
    findings = []
    observed = view.observed()
    utility = [
        f for f in observed if is_utility_url(f["url"]) and view.open_to_index(url_key(f["url"]))
    ]
    if utility:
        searched = any(view.search.get(url_key(f["url"]), {}).get("impressions") for f in utility)
        findings.append(
            site_finding(
                host=host,
                check_id="indexation.utility_pages_indexable",
                category="site",
                area="crawlability_indexation",
                issue="Sign-in and account pages are open to indexing",
                impact="high" if searched else "medium",
                evidence=[_page_line(view, f) for f in utility[:8]],
                fix=(
                    'Add <meta name="robots" content="noindex"> to sign-in, sign-up and account '
                    "pages, keep them crawlable so Google sees the tag, and leave them out of "
                    "the sitemap."
                ),
                priority="quick_win",
                evidence_kind="page_fetch",
                urls=[f["url"] for f in utility],
                status="fail",
                next_action="technical_fix",
                evidence_refs=["site.pages"],
            )
        )
    ads = [
        f for f in observed if is_ad_landing_url(f["url"]) and view.open_to_index(url_key(f["url"]))
    ]
    if ads:
        listed = sum(url_key(f["url"]) in view.sitemap_keys for f in ads)
        findings.append(
            site_finding(
                host=host,
                check_id="indexation.ad_landing_pages_indexable",
                category="site",
                area="crawlability_indexation",
                issue="Paid-ad landing pages are open to indexing",
                impact="medium",
                evidence=[
                    f"Ad landing pages without noindex: {len(ads)}; in the sitemap: {listed}.",
                    "Examples: " + ", ".join(_path(f["url"]) for f in ads[:5]),
                ],
                fix=(
                    "Add noindex to ad landing pages and remove them from the sitemap, or give "
                    "them a canonical pointing to the matching organic page."
                ),
                priority="quick_win",
                evidence_kind="page_fetch",
                urls=[f["url"] for f in ads],
                status="fail",
                next_action="technical_fix",
                evidence_refs=["site.pages"],
            )
        )
    elsewhere = [
        f
        for f in observed
        if view.open_to_index(url_key(f["url"])) and view.canonical_elsewhere(url_key(f["url"]))
    ]
    if elsewhere:
        searched = [f for f in elsewhere if view.search.get(url_key(f["url"]), {}).get("clicks")]
        findings.append(
            site_finding(
                host=host,
                check_id="indexation.canonical_elsewhere",
                category="site",
                area="crawlability_indexation",
                issue="Indexable pages name a different page as canonical",
                impact="high"
                if any(view.search.get(url_key(f["url"])) for f in elsewhere)
                else "medium",
                evidence=[
                    "Open to indexing but canonicalized to another URL: "
                    f"{count(len(elsewhere), 'page')}"
                    + (f", {len(searched)} with clicks" if searched else "")
                    + ".",
                    *(
                        f"{_path(f['url'])} → {view.canonical_elsewhere(url_key(f['url']))}"
                        for f in elsewhere[:8]
                    ),
                ],
                fix=(
                    "Give each page a self-referencing canonical, or redirect or noindex it if "
                    "it really duplicates the other page."
                ),
                priority="high_impact",
                evidence_kind="page_fetch",
                urls=[f["url"] for f in elsewhere],
                next_action="technical_fix",
                evidence_refs=["site.pages"],
            )
        )
    hidden = [
        f
        for f in observed
        if is_noindex(f)
        and not is_utility_url(f["url"])
        and not is_ad_landing_url(f["url"])
        and view.search.get(url_key(f["url"]), {}).get("impressions")
    ]
    if hidden and view.angles:
        findings.append(
            site_finding(
                host=host,
                check_id="indexation.noindex_with_search_traffic",
                category="site",
                area="crawlability_indexation",
                # A noindex is often deliberate (events, campaigns), so this is a question for
                # the founder, not a failure: the technical fix asks it as a judgment call.
                issue="Pages marked noindex still get search traffic: are they meant to stay "
                "out of search?",
                impact="medium",
                evidence=[
                    f"{_path(f['url'])}: noindex; {view.search_note(url_key(f['url']))}"
                    for f in hidden[:8]
                ],
                fix="Ask the founder. If these pages should stay out of search, nothing changes; "
                "if they should be found, remove the noindex from them.",
                priority="quick_win",
                evidence_kind="page_fetch",
                urls=[f["url"] for f in hidden],
                evidence_refs=["site.pages", "search_console.value.pages"],
            )
        )
    elif hidden:
        findings.append(
            site_finding(
                host=host,
                check_id="indexation.noindex_with_search_traffic",
                category="site",
                area="crawlability_indexation",
                issue="Pages that still get search traffic are marked noindex",
                impact="high",
                evidence=[
                    f"{_path(f['url'])}: noindex; {view.search_note(url_key(f['url']))}"
                    for f in hidden[:8]
                ],
                fix="Remove noindex from pages you want in search results; keep it only on "
                "pages that should disappear.",
                priority="critical",
                evidence_kind="page_fetch",
                urls=[f["url"] for f in hidden],
                status="fail",
                evidence_refs=["site.pages", "search_console.value.pages"],
            )
        )
    multiple = [f for f in observed if f.get("canonical_count", 0) > 1]
    if multiple:
        findings.append(
            site_finding(
                host=host,
                check_id="indexation.multiple_canonicals",
                category="site",
                area="crawlability_indexation",
                issue="Pages declare more than one canonical URL",
                impact="medium",
                evidence=[f"Pages with two or more canonical link tags: {len(multiple)}."]
                + [f"Examples: {', '.join(_path(f['url']) for f in multiple[:5])}"],
                fix="Keep exactly one canonical link tag per page.",
                priority="quick_win",
                evidence_kind="page_fetch",
                urls=[f["url"] for f in multiple],
                next_action="technical_fix",
                evidence_refs=["site.pages"],
            )
        )
    # v17: an indexable page that names no canonical leaves the choice between its address
    # variants (www or bare, a trailing slash, tracking parameters) to the search engine.
    # Sign-in and ad landing pages are left out: their finding is a noindex.
    bare = [
        f
        for f in observed
        if view.canonical_missing
        and f.get("canonical_count") == 0
        and view.open_to_index(url_key(f["url"]))
        and not is_utility_url(f["url"])
        and not is_ad_landing_url(f["url"])
    ]
    if bare:
        findings.append(
            site_finding(
                host=host,
                check_id="indexation.canonical_missing",
                category="site",
                area="crawlability_indexation",
                issue="Indexable pages have no canonical tag",
                impact="medium" if any(view.search.get(url_key(f["url"])) for f in bare) else "low",
                evidence=[
                    f"Open to indexing with no canonical link tag: {count(len(bare), 'page')}.",
                    f"Examples: {', '.join(_path(f['url']) for f in bare[:8])}",
                    "Without one, a search engine picks which address of the page to keep, and "
                    "links to the other addresses may not count for it.",
                ],
                fix="Give each page a canonical link tag that names its own absolute URL.",
                priority="quick_win",
                evidence_kind="page_fetch",
                urls=[f["url"] for f in bare],
                next_action="technical_fix",
                evidence_refs=["site.pages"],
            )
        )
    return findings


def _onpage_findings(view: SiteView, host: str) -> list[dict]:
    findings = []
    pages = [f for f in view.observed() if 200 <= f["status_code"] < 300 and not is_noindex(f)]
    # A page rendered by JavaScript has its own finding; "no H1" would restate it per page.
    no_h1 = [
        f for f in pages if f.get("h1_count") == 0 and not (view.angles and client_rendered(f))
    ]
    if no_h1:
        findings.append(
            site_finding(
                host=host,
                check_id="onpage.h1_missing",
                category="site",
                area="on_page",
                issue="Pages have no H1 heading in their HTML",
                impact="medium",
                evidence=[
                    "Indexable pages without an <h1> in the HTML served before JavaScript "
                    f"runs: {len(no_h1)} of the {len(pages)} Tin read.",
                    "Examples: " + ", ".join(_path(f["url"]) for f in no_h1[:6]),
                ],
                fix="Give each page one H1 that states its topic in the searcher's words.",
                priority="quick_win",
                evidence_kind="page_fetch",
                urls=[f["url"] for f in no_h1],
                next_action="technical_fix",
                evidence_refs=["site.pages"],
            )
        )
    many_h1 = [f for f in pages if f.get("h1_count", 0) > 1]
    if many_h1:
        findings.append(
            site_finding(
                host=host,
                check_id="onpage.h1_multiple",
                category="site",
                area="on_page",
                issue="Pages have more than one H1",
                impact="low",
                evidence=[
                    f"Pages with two or more <h1> elements: {len(many_h1)}.",
                    "Examples: " + ", ".join(_path(f["url"]) for f in many_h1[:6]),
                ],
                fix="Keep one H1 per page and use H2 and H3 for sections.",
                priority="long_term",
                evidence_kind="page_fetch",
                urls=[f["url"] for f in many_h1],
                next_action="technical_fix",
                evidence_refs=["site.pages"],
            )
        )
    no_lang = [f for f in pages if not f.get("lang")]
    if no_lang:
        findings.append(
            site_finding(
                host=host,
                check_id="onpage.lang_missing",
                category="site",
                area="technical_foundations",
                issue="Pages do not declare their language",
                impact="low",
                evidence=[
                    f"Pages without a lang attribute on <html>: {len(no_lang)}.",
                    "Examples: " + ", ".join(_path(f["url"]) for f in no_lang[:6]),
                ],
                fix='Set <html lang="…"> to the language of each page\'s content.',
                priority="quick_win",
                evidence_kind="page_fetch",
                urls=[f["url"] for f in no_lang],
                next_action="technical_fix",
                evidence_refs=["site.pages"],
            )
        )
    localized: dict[str, list[dict]] = {}
    for facts in pages:
        prefix = language_prefix(facts["url"])
        if prefix:
            localized.setdefault(prefix, []).append(facts)
    mismatched = []
    for prefix, rows in sorted(localized.items()):
        expected = prefix.split("-")[0].split("_")[0]
        for facts in rows:
            declared = (facts.get("lang") or "").lower().replace("_", "-").split("-")[0]
            if declared and declared != expected:
                mismatched.append((prefix, facts))
    if mismatched:
        by_prefix: dict[str, dict[str, int]] = {}
        for prefix, facts in mismatched:
            counts = by_prefix.setdefault(prefix, {})
            counts[facts["lang"]] = counts.get(facts["lang"], 0) + 1
        findings.append(
            site_finding(
                host=host,
                check_id="onpage.lang_mismatch",
                category="site",
                area="technical_foundations",
                issue="Translated pages declare the wrong language",
                impact="medium",
                evidence=[
                    f"/{prefix}/: "
                    + ", ".join(
                        f'lang="{lang}" on {count(n, "page")}' for lang, n in sorted(counts.items())
                    )
                    + f"; expected {prefix}."
                    for prefix, counts in sorted(by_prefix.items())
                ]
                + ["Examples: " + ", ".join(_path(f["url"]) for _, f in mismatched[:5])],
                fix=(
                    "Set the lang attribute on each translated page to its language, for "
                    'example <html lang="nl"> under /nl/.'
                ),
                priority="quick_win",
                evidence_kind="page_fetch",
                urls=[f["url"] for _, f in mismatched],
                next_action="technical_fix",
                evidence_refs=["site.pages"],
            )
        )
    if localized:
        missing = [f for rows in localized.values() for f in rows if not f.get("hreflang")]
        default = [f for f in pages if not language_prefix(f["url"])]
        default_with = sum(bool(f.get("hreflang")) for f in default)
        if missing:
            findings.append(
                site_finding(
                    host=host,
                    check_id="onpage.hreflang_missing",
                    category="site",
                    area="technical_foundations",
                    issue="Language versions are not linked with hreflang",
                    impact="medium",
                    evidence=[
                        *(
                            f"/{prefix}/: no hreflang alternates on "
                            f"{sum(not f.get('hreflang') for f in rows)} of {len(rows)} pages."
                            for prefix, rows in sorted(localized.items())
                        ),
                        "Default-language pages with hreflang alternates: "
                        f"{default_with} of {len(default)}.",
                    ],
                    fix=(
                        "Link each page to its translations with reciprocal "
                        '<link rel="alternate" hreflang="…"> tags (including x-default), so '
                        "Google shows the right language and does not treat them as duplicates."
                    ),
                    priority="high_impact",
                    evidence_kind="page_fetch",
                    urls=[f["url"] for f in missing],
                    next_action="technical_fix",
                    evidence_refs=["site.pages"],
                )
            )
    heavy = [f for f in view.observed() if f.get("truncated")]
    if heavy:
        findings.append(
            site_finding(
                host=host,
                check_id="onpage.html_over_limit",
                category="site",
                area="technical_foundations",
                issue="Pages serve more HTML than Google reads",
                impact="low",
                evidence=[
                    f"Pages over 2 MB of HTML: {len(heavy)}. Googlebot is reported to read only "
                    "the first 2 MB.",
                    "Examples: " + ", ".join(_path(f["url"]) for f in heavy[:5]),
                ],
                fix="Move inline data and scripts out of the HTML so content fits in 2 MB.",
                priority="long_term",
                evidence_kind="page_fetch",
                urls=[f["url"] for f in heavy],
                evidence_refs=["site.pages"],
            )
        )
    return findings


def vital_grade(metric: str, value: float | None) -> str | None:
    if value is None:
        return None
    good, poor = VITALS[metric]
    return "good" if value < good else "poor" if value >= poor else "needs_improvement"


def speed_rows(pagespeed: dict, *, angles: bool = True) -> list[dict]:
    """Core Web Vitals per page. v11 labels site-wide field data apart from the page's own;
    v10 called both "field"."""
    rows = []
    for item in pagespeed.get("results", []):
        result = item.get("result") or {}
        if result.get("status") != "observed":
            rows.append({"url": item["url"], "status": "unknown"})
            continue
        field, lab = result["field"], result["lab"]
        values = {
            "lcp_ms": field["lcp_ms"] if field["lcp_ms"] is not None else lab["lcp_ms"],
            "inp_ms": field["inp_ms"],
            "cls": field["cls"] if field["cls"] is not None else lab["cls"],
        }
        if field["lcp_ms"] is None:
            source = "lab"
        elif not angles:
            source = "field"
        else:
            source = "site_field" if field.get("origin_fallback") else "page_field"
        if not angles:
            rows.append(
                {
                    "url": item["url"],
                    "status": "observed",
                    "source": source,
                    "values": values,
                    "grades": {name: vital_grade(name, value) for name, value in values.items()},
                }
            )
            continue
        rows.append(
            {
                "url": item["url"],
                "status": "observed",
                "source": source,
                "source_label": SPEED_SOURCES[source],
                "values": values,
                "grades": {name: vital_grade(name, value) for name, value in values.items()},
                "lighthouse": result.get("lighthouse"),
            }
        )
    return rows


def _speed_findings(pagespeed: dict, host: str, *, angles: bool = True) -> list[dict]:
    rows = [row for row in speed_rows(pagespeed, angles=angles) if row["status"] == "observed"]
    slow = [
        row
        for row in rows
        if any(grade in {"poor", "needs_improvement"} for grade in row["grades"].values())
    ]
    if not slow:
        return []

    def show(name, value):
        if value is None:
            return f"{VITAL_LABELS[name]} unknown"
        text = (
            f"{value / 1000:.1f} s"
            if name == "lcp_ms"
            else (f"{value:.0f} ms" if name == "inp_ms" else f"{value:.2f}")
        )
        return f"{VITAL_LABELS[name]} {text}"

    return [
        site_finding(
            host=host,
            check_id="speed.core_web_vitals",
            category="site",
            area="technical_foundations",
            issue="Pages are slower than Google's Core Web Vitals targets",
            impact="high" if any("poor" in row["grades"].values() for row in slow) else "medium",
            evidence=[
                "Targets: LCP under 2.5 s, INP under 200 ms, CLS under 0.1 (PageSpeed Insights, "
                "mobile).",
                *(
                    ["Site-wide field data describes the whole site, not the page itself."]
                    if any(row["source"] == "site_field" for row in slow)
                    else []
                ),
                *(
                    f"{_path(row['url'])} ({row.get('source_label') or row['source'] + ' data'}): "
                    + ", ".join(
                        show(name, row["values"][name])
                        + (
                            f" ({row['grades'][name].replace('_', ' ')})"
                            if row["grades"][name]
                            else ""
                        )
                        for name in VITALS
                    )
                    for row in slow
                ),
            ],
            fix=(
                "Start with the largest element above the fold (image size, fonts, render-"
                "blocking scripts), then long JavaScript tasks for INP and reserved space for "
                "late content for CLS."
            ),
            priority="long_term",
            evidence_kind="pagespeed",
            urls=[row["url"] for row in slow],
            evidence_refs=["site.pagespeed"],
        )
    ]


def _indexable_pages(view: SiteView) -> list[dict]:
    return [f for f in view.observed() if 200 <= f["status_code"] < 300 and not is_noindex(f)]


def _is_article(url: str) -> bool:
    parts = [part.lower() for part in segments(url)]
    if parts and language_prefix(url):
        parts = parts[1:]
    return len(parts) >= 2 and parts[0] in ARTICLE_SECTIONS


def _first_segment(url: str) -> str | None:
    parts = [part.lower() for part in segments(url)]
    if parts and language_prefix(url):
        parts = parts[1:]
    return parts[0] if parts else None


def _examples(rows: list[dict], limit: int = 6) -> str:
    return "Examples: " + ", ".join(_path(f["url"]) for f in rows[:limit])


def _access_findings(view: SiteView, host: str) -> list[dict]:
    """Bot protection and robots rules that turn readers away, reported instead of unknown."""
    findings = []
    records = list(view.facts.values())
    refused = [f for f in records if f.get("fetch") == "refused"]
    rows = [
        row for row in view.access.get("rows", []) if row.get("status") != "not_read_time_limit"
    ]
    browser = {row["url"]: row for row in rows if row["agent"] == "browser"}
    if refused:
        home_refused = any(url_key(f["url"]) == "/" for f in refused)
        served_browser = [url for url, row in browser.items() if row.get("status") == "observed"]
        findings.append(
            site_finding(
                host=host,
                check_id="access.readers_refused",
                category="site",
                area="crawlability_indexation",
                issue="The site's bot protection turns automated readers away",
                impact="high" if home_refused else "medium",
                evidence=[
                    f"Tin's reader was refused on {count(len(refused), 'page')} of "
                    f"{count(len(records), 'page')} it tried (HTTP 401, 403, 429 or a bot "
                    "challenge). Their other checks are unknown.",
                    *(
                        [
                            "The same pages loaded for a browser user agent, so the block "
                            "targets automated readers."
                        ]
                        if served_browser
                        else []
                    ),
                    _examples(refused),
                ],
                fix=(
                    "Check your CDN or firewall bot settings (for example Cloudflare Bot Fight "
                    "Mode or a rule that blocks AI bots). Allow the search and AI crawlers you "
                    "want to be found by, and rate-limit instead of blocking where you can."
                ),
                priority="high_impact",
                evidence_kind="page_fetch",
                urls=[f["url"] for f in refused],
                evidence_refs=["site.pages", "site.access"],
            )
        )
    blocked: dict[str, dict] = {}
    for row in rows:
        if row["agent"] == "browser" or row.get("status") != "refused":
            continue
        base = browser.get(row["url"]) or {}
        if base.get("status") == "observed" and base.get("status_code", 500) < 400:
            entry = blocked.setdefault(row["agent"], {"codes": set(), "urls": []})
            entry["codes"].add(row.get("status_code"))
            entry["urls"].append(row["url"])
    if blocked:
        search_blocked = sorted(name for name in blocked if name in AI_SEARCH_CRAWLERS)
        findings.append(
            site_finding(
                host=host,
                check_id="access.ai_crawlers_refused",
                category="site",
                area="crawlability_indexation",
                issue="The site likely blocks AI crawlers that robots.txt allows",
                impact="high" if search_blocked else "medium",
                evidence=[
                    *(
                        f"{name}: refused with HTTP "
                        + ", ".join(str(code) for code in sorted(c for c in entry["codes"] if c))
                        + f" on {count(len(entry['urls']), 'page')} that load for a browser."
                        for name, entry in sorted(blocked.items())
                    ),
                    "CDNs can verify crawlers by IP address and treat a real crawler "
                    "differently, so this is likely, not certain. Confirm in your CDN's bot "
                    "settings or request logs.",
                ],
                fix=(
                    "Allow the AI search crawlers you want to be cited by (OAI-SearchBot, "
                    "ChatGPT-User, PerplexityBot, Claude-SearchBot) in your CDN or firewall, "
                    "not only in robots.txt. Training crawlers are a separate choice."
                ),
                priority="high_impact",
                evidence_kind="page_fetch",
                confidence="likely",
                urls=sorted({u for entry in blocked.values() for u in entry["urls"]}),
                evidence_refs=["site.access"],
            )
        )
    robots = view.robots
    if robots.get("status") == "observed":
        wildcard = [g for g in robots["groups"] if any(a.strip() == "*" for a in g["agents"])]
        rules = [rule for group in wildcard for rule in group["rules"]]
        if wildcard and not path_allowed(rules, "/"):
            named = sorted(
                {
                    agent
                    for group in robots["groups"]
                    for agent in group["agents"]
                    if agent.strip() != "*"
                }
            )
            tin_blocked = sum(f.get("fetch") == "blocked_by_robots" for f in records)
            findings.append(
                site_finding(
                    host=host,
                    check_id="robots.wildcard_blocks_other_crawlers",
                    category="site",
                    area="crawlability_indexation",
                    issue="robots.txt blocks every crawler it does not name",
                    impact="high",
                    evidence=[
                        "The User-agent: * group disallows the whole site.",
                        "Named groups: " + (", ".join(named[:8]) or "none") + ". Bing, AI "
                        "assistants that fetch pages for a person, and other search engines "
                        "fall under * and cannot crawl.",
                        *(
                            [
                                f"Tin's reader ({FETCH_AGENT}) was blocked on "
                                f"{count(tin_blocked, 'page')}, so their checks are unknown."
                            ]
                            if tin_blocked
                            else []
                        ),
                    ],
                    fix=(
                        "Open the site to all crawlers in the * group and close only the paths "
                        "that must stay private, or name each search and AI crawler you want "
                        "with its own Allow group."
                    ),
                    priority="critical",
                    evidence_kind="site_files",
                    status="fail",
                    evidence_refs=["site.files.robots"],
                )
            )
    return findings


def _rendering_findings(view: SiteView, host: str) -> list[dict]:
    shells = [f for f in view.observed() if 200 <= f["status_code"] < 300 and client_rendered(f)]
    if not shells:
        return []
    important = [
        f
        for f in shells
        if url_key(f["url"]) == "/" or view.search.get(url_key(f["url"]), {}).get("impressions")
    ]
    return [
        site_finding(
            host=host,
            check_id="rendering.content_not_in_html",
            category="site",
            area="technical_foundations",
            issue="Page content only appears after JavaScript runs",
            impact="high" if important else "medium",
            evidence=[
                f"{count(len(shells), 'page')} of the {len(view.observed())} Tin read have "
                "almost no text and no heading in the HTML before JavaScript runs.",
                "AI crawlers such as GPTBot, ClaudeBot and PerplexityBot do not run "
                "JavaScript, so they read these pages as empty. Google renders JavaScript "
                "later, which can delay indexing.",
                _examples(shells),
            ],
            fix=(
                "Render the main content on the server (server-side rendering or static "
                "generation), so the HTML already carries the text, headings and links."
            ),
            priority="high_impact",
            evidence_kind="page_fetch",
            urls=[f["url"] for f in shells],
            status="fail",
            evidence_refs=["site.pages"],
        )
    ]


def _status_findings(view: SiteView, host: str) -> list[dict]:
    """Soft 404s, redirect loops and a plain-HTTP homepage that does not move to HTTPS."""
    findings = []
    soft = [
        f
        for f in view.observed()
        if 200 <= f["status_code"] < 300 and f.get("not_found_text") and not is_noindex(f)
    ]
    probe = view.files.get("missing_page") or {}
    probe_ok = probe.get("status") == "observed" and probe.get("status_code") == 200
    if soft or probe_ok:
        findings.append(
            site_finding(
                host=host,
                check_id="indexation.soft_404",
                category="site",
                area="crawlability_indexation",
                issue="Missing pages answer as if they exist",
                impact="medium",
                evidence=[
                    *(
                        [
                            f"A made-up address ({_path(probe['url'])}) returned HTTP 200 "
                            "instead of 404, so any broken link looks like a real page."
                        ]
                        if probe_ok
                        else []
                    ),
                    *(
                        [
                            f"{count(len(soft), 'page')} return HTTP 200 with a 'not found' "
                            "title or heading.",
                            _examples(soft),
                        ]
                        if soft
                        else []
                    ),
                ],
                fix=(
                    "Return status 404 (or 410 for removed pages) from your not-found page and "
                    "for unknown URLs, and redirect moved pages to their new address."
                ),
                priority="quick_win",
                evidence_kind="page_fetch",
                urls=[f["url"] for f in soft] + ([probe["url"]] if probe_ok else []),
                status="fail",
                evidence_refs=["site.pages", "site.files.missing_page"],
            )
        )
    loops = [f for f in view.facts.values() if (f.get("redirect") or {}).get("loop")]
    if loops:
        findings.append(
            site_finding(
                host=host,
                check_id="redirects.loop",
                category="site",
                area="crawlability_indexation",
                issue="Pages redirect in a loop and never load",
                impact="high",
                evidence=[
                    f"{count(len(loops), 'page')} redirect back to an address already in "
                    "their path.",
                    *(" → ".join(_path(u) for u in f["redirect"]["chain"][:6]) for f in loops[:6]),
                ],
                fix="Point each redirect straight at the final page that returns 200.",
                priority="critical",
                evidence_kind="page_fetch",
                urls=[f["url"] for f in loops],
                status="fail",
                evidence_refs=["site.pages"],
            )
        )
    home = view.files.get("http_home") or {}
    if home.get("status") == "observed" and not home.get("to_https"):
        served = home.get("status_code") == 200
        findings.append(
            site_finding(
                host=host,
                check_id="https.http_not_redirected",
                category="site",
                area="technical_foundations",
                issue="The plain-HTTP homepage does not send visitors to HTTPS",
                impact="high" if served else "medium",
                evidence=[
                    f"{home['url']} returned HTTP {home.get('status_code')}"
                    + (f" to {home['location']}" if home.get("location") else "")
                    + ".",
                    "Search engines may index both versions and split signals between them.",
                ],
                fix="Redirect every http:// URL to its https:// address with a 301.",
                priority="quick_win",
                evidence_kind="site_files",
                urls=[home["url"]],
                status="fail",
                evidence_refs=["site.files.http_home"],
            )
        )
    return findings


def _page_basics_findings(view: SiteView, host: str) -> list[dict]:
    findings = []
    pages = _indexable_pages(view)
    content = [f for f in pages if not client_rendered(f)]
    lengths = []
    for f in pages:
        title = f.get("title") or ""
        if title and not TITLE_CHARS[0] <= len(title) <= TITLE_CHARS[1]:
            lengths.append((f, len(title)))
    if lengths:
        findings.append(
            site_finding(
                host=host,
                check_id="onpage.title_length",
                category="site",
                area="on_page",
                issue="Titles are too long or too short to show well in results",
                impact="low",
                evidence=[
                    f"{count(len(lengths), 'page')} have titles outside {TITLE_CHARS[0]}–"
                    f"{TITLE_CHARS[1]} characters; results cut long titles off.",
                    *(f'{_path(f["url"])}: {n} characters, "{f["title"]}"' for f, n in lengths[:6]),
                ],
                fix="Write titles of about 30–60 characters that lead with the page's topic.",
                priority="quick_win",
                evidence_kind="page_fetch",
                urls=[f["url"] for f, _ in lengths],
                next_action="technical_fix",
                evidence_refs=["site.pages"],
            )
        )
    descriptions = [
        (f, f["description_length"])
        for f in pages
        if f.get("description_length") is not None
        and not DESCRIPTION_CHARS[0] <= f["description_length"] <= DESCRIPTION_CHARS[1]
    ]
    if descriptions:
        findings.append(
            site_finding(
                host=host,
                check_id="onpage.description_length",
                category="site",
                area="on_page",
                issue="Meta descriptions are too long or too short",
                impact="low",
                evidence=[
                    f"{count(len(descriptions), 'page')} have descriptions outside "
                    f"{DESCRIPTION_CHARS[0]}–{DESCRIPTION_CHARS[1]} characters.",
                    *(f"{_path(f['url'])}: {n} characters" for f, n in descriptions[:6]),
                ],
                fix="Write a 120–155 character description that says what the page answers.",
                priority="long_term",
                evidence_kind="page_fetch",
                urls=[f["url"] for f, _ in descriptions],
                next_action="technical_fix",
                evidence_refs=["site.pages"],
            )
        )
    no_viewport = [f for f in pages if f.get("viewport") is False]
    if no_viewport:
        findings.append(
            site_finding(
                host=host,
                check_id="onpage.viewport_missing",
                category="site",
                area="technical_foundations",
                issue="Pages have no mobile viewport tag",
                impact="medium",
                evidence=[
                    f'{count(len(no_viewport), "page")} have no <meta name="viewport">; '
                    "Google indexes the mobile version of each page.",
                    _examples(no_viewport),
                ],
                fix='Add <meta name="viewport" content="width=device-width, initial-scale=1">.',
                priority="quick_win",
                evidence_kind="page_fetch",
                urls=[f["url"] for f in no_viewport],
                next_action="technical_fix",
                evidence_refs=["site.pages"],
            )
        )
    no_alt = [f for f in content if f.get("images_without_alt")]
    if no_alt:
        missing = sum(f["images_without_alt"] for f in no_alt)
        findings.append(
            site_finding(
                host=host,
                check_id="onpage.image_alt_missing",
                category="site",
                area="on_page",
                issue="Images have no alt text",
                impact="low",
                evidence=[
                    f"{count(missing, 'image')} on {count(len(no_alt), 'page')} have no alt "
                    'attribute (decorative images can use alt="").',
                    *(
                        f"{_path(f['url'])}: {f['images_without_alt']} of {f['images']}"
                        for f in no_alt[:6]
                    ),
                ],
                fix="Describe each meaningful image in its alt attribute.",
                priority="quick_win",
                evidence_kind="page_fetch",
                urls=[f["url"] for f in no_alt],
                next_action="technical_fix",
                evidence_refs=["site.pages"],
            )
        )
    unnamed = [f for f in content if f.get("unnamed_controls")]
    if unnamed:
        total = sum(f["unnamed_controls"] for f in unnamed)
        findings.append(
            site_finding(
                host=host,
                check_id="onpage.accessible_name_missing",
                category="site",
                area="on_page",
                issue="Links or buttons have no accessible name",
                impact="low",
                evidence=[
                    f"{count(total, 'link or button', 'links or buttons')} on "
                    f"{count(len(unnamed), 'page')} have no text, aria-label, title or image "
                    "alt, so screen readers and crawlers can't tell what they do.",
                    *(
                        f"{_path(f['url'])}: {count(f['unnamed_controls'], 'control')}"
                        for f in unnamed[:6]
                    ),
                ],
                fix="Give each icon-only link or button an aria-label that says what it does.",
                priority="quick_win",
                evidence_kind="page_fetch",
                urls=[f["url"] for f in unnamed],
                next_action="technical_fix",
                evidence_refs=["site.pages"],
            )
        )
    unlabeled = [f for f in content if f.get("unlabeled_fields")]
    if unlabeled:
        total = sum(f["unlabeled_fields"] for f in unlabeled)
        findings.append(
            site_finding(
                host=host,
                check_id="onpage.form_label_missing",
                category="site",
                area="on_page",
                issue="Form fields have no label",
                impact="low",
                evidence=[
                    f"{count(total, 'form field')} on {count(len(unlabeled), 'page')} have no "
                    "<label>, aria-label or title; a placeholder alone disappears as people type.",
                    *(
                        f"{_path(f['url'])}: {count(f['unlabeled_fields'], 'field')}"
                        for f in unlabeled[:6]
                    ),
                ],
                fix="Connect each field to a <label>, or give it an aria-label.",
                priority="quick_win",
                evidence_kind="page_fetch",
                urls=[f["url"] for f in unlabeled],
                next_action="technical_fix",
                evidence_refs=["site.pages"],
            )
        )
    no_og = [f for f in pages if lacks_link_preview(f)]
    if no_og:
        findings.append(
            site_finding(
                host=host,
                check_id="onpage.open_graph_missing",
                category="site",
                area="on_page",
                issue="Pages have no link preview (Open Graph title and image)",
                impact="low",
                evidence=[
                    f"{count(len(no_og), 'page')} lack og:title or og:image, so links shared "
                    "in social posts and chats show no preview.",
                    _examples(no_og),
                ],
                fix="Add og:title, og:description and og:image to each page's head.",
                priority="long_term",
                evidence_kind="page_fetch",
                urls=[f["url"] for f in no_og],
                next_action="technical_fix",
                evidence_refs=["site.pages"],
            )
        )
    return findings


def _schema_findings(view: SiteView, host: str) -> list[dict]:
    # Missing recommended fields alone are advice, not an error; they only add detail here.
    pages = [f for f in view.observed() if schema_broken(f)]
    if not pages:
        return []
    lines = []
    for f in pages[:8]:
        parts = []
        if f.get("schema_invalid_blocks"):
            parts.append(f"{f['schema_invalid_blocks']} JSON-LD block(s) that are not valid JSON")
        for problem in f.get("schema_problems", [])[:3]:
            if problem["missing"]:
                parts.append(f"{problem['type']} missing {', '.join(problem['missing'])}")
            elif problem["recommended_missing"]:
                parts.append(
                    f"{problem['type']} without recommended "
                    + ", ".join(problem["recommended_missing"])
                )
        lines.append(f"{_path(f['url'])}: " + "; ".join(parts))
    return [
        site_finding(
            host=host,
            check_id="schema.invalid",
            category="site",
            area="technical_foundations",
            issue="Structured data is invalid or missing fields search engines use",
            impact="medium",
            evidence=[
                f"{count(len(pages), 'page')} have structured data problems in their static "
                "HTML; structured data added by JavaScript was not checked.",
                *lines,
            ],
            fix=(
                "Fix the JSON-LD so it parses and fill the listed fields, then check the page "
                "with Google's Rich Results Test."
            ),
            priority="quick_win",
            evidence_kind="page_fetch",
            urls=[f["url"] for f in pages],
            next_action="technical_fix",
            evidence_refs=["site.pages"],
        )
    ]


def _aeo_findings(view: SiteView, host: str) -> list[dict]:
    """Answer-engine basics: llms.txt, dates and bylines on content, about and contact pages."""
    findings = []
    llms = view.files.get("llms_txt") or {}
    if llms.get("status") == "missing":
        findings.append(
            site_finding(
                host=host,
                check_id="aeo.llms_txt_missing",
                category="site",
                area="technical_foundations",
                issue="The site has no llms.txt",
                impact="low",
                evidence=[
                    f"/llms.txt returned HTTP {llms.get('status_code')}.",
                    "llms.txt is a proposed convention: a short Markdown map of your key pages "
                    "for language models. No major assistant has confirmed it reads the file, "
                    "so treat it as cheap and optional.",
                ],
                fix="Publish /llms.txt with one line per key page: its title, URL and purpose.",
                priority="long_term",
                evidence_kind="site_files",
                evidence_refs=["site.files.llms_txt"],
            )
        )
    articles = [
        f for f in _indexable_pages(view) if _is_article(f["url"]) and not client_rendered(f)
    ]
    undated = [f for f in articles if f.get("dated") is False]
    if undated:
        findings.append(
            site_finding(
                host=host,
                check_id="aeo.dates_missing",
                category="site",
                area="content",
                issue="Articles show no published or updated date",
                impact="medium",
                evidence=[
                    f"{count(len(undated), 'article')} of {len(articles)} have no date in a "
                    "<time> element, a meta tag or structured data.",
                    "AI answers and search results favor content they can date.",
                    _examples(undated),
                ],
                fix=(
                    "Show a visible published or updated date on each article and add "
                    "datePublished and dateModified to its Article structured data."
                ),
                priority="quick_win",
                evidence_kind="page_fetch",
                urls=[f["url"] for f in undated],
                next_action="technical_fix",
                ownership="content_owner",
                evidence_refs=["site.pages"],
            )
        )
    anonymous = [f for f in articles if f.get("author") is False]
    if anonymous:
        findings.append(
            site_finding(
                host=host,
                check_id="trust.author_missing",
                category="site",
                area="content",
                issue="Articles do not name an author",
                impact="low",
                evidence=[
                    f"{count(len(anonymous), 'article')} of {len(articles)} have no author in a "
                    "meta tag, rel=author link or structured data.",
                    _examples(anonymous),
                ],
                fix=(
                    "Name the author on each article, link to a short author page, and add "
                    "author to the Article structured data."
                ),
                priority="long_term",
                evidence_kind="page_fetch",
                urls=[f["url"] for f in anonymous],
                ownership="content_owner",
                evidence_refs=["site.pages"],
            )
        )
    sitemap_read = any(row.get("status") == "observed" for row in view.sitemaps.get("files", []))
    if sitemap_read:
        known = [entry["loc"] for entry in view.entries] + [f["url"] for f in view.observed()]
        first = {segment for url in known if (segment := _first_segment(url))}
        missing = [
            label
            for label, names in (("about", ABOUT_SEGMENTS), ("contact", CONTACT_SEGMENTS))
            if not first & names
        ]
        if missing:
            findings.append(
                site_finding(
                    host=host,
                    check_id="trust.about_contact_missing",
                    category="site",
                    area="authority",
                    issue="No " + " or ".join(missing) + " page was found",
                    impact="low",
                    evidence=[
                        "Neither the sitemap nor the pages Tin read include "
                        + " or ".join(
                            f"an {m} page" if m == "about" else f"a {m} page" for m in missing
                        )
                        + ".",
                        "Assistants and searchers look for who is behind a product before "
                        "they recommend or trust it.",
                    ],
                    fix="Publish an about page (who runs the product and why) and a contact page.",
                    priority="long_term",
                    evidence_kind="site_files",
                    evidence_refs=["site.files.sitemaps", "site.pages"],
                )
            )
    return findings


def _host_variant_findings(view: SiteView, host: str) -> list[dict]:
    """v16: the other address (www or bare) should send visitors to this one, in one hop."""
    variant = view.files.get("host_variant") or {}
    return [*_host_variant_served(view, host, variant), *_host_variant_chain(host, variant)]


def _host_variant_chain(host: str, variant: dict) -> list[dict]:
    chain = variant.get("http_chain") or {}
    hops = chain.get("hops", [])
    if (
        chain.get("status") != "observed"
        or not 200 <= chain.get("final_status", 0) < 300
        or len(hops) < 3
        or urlsplit(hops[-1]).scheme != "https"
        or urlsplit(hops[-1]).hostname != host
    ):
        return []
    return [
        site_finding(
            host=host,
            check_id="redirects.host_variant_chain",
            category="site",
            area="technical_foundations",
            issue=f"{hops[0]} reaches the site in {len(hops) - 1} redirects",
            impact="low",
            evidence=[
                " → ".join(hops) + ".",
                "Typed addresses and old links use this address; each extra hop adds a round "
                "trip and a crawl that starts on the site's own host never sees it.",
            ],
            fix=(
                f"Redirect {hops[0]} straight to https://{host}/ in the domain or host "
                "settings, so every address reaches the site in one hop."
            ),
            priority="quick_win",
            evidence_kind="site_files",
            urls=[f"https://{host}/"],
            evidence_refs=["site.files.host_variant"],
        )
    ]


def _host_variant_served(view: SiteView, host: str, variant: dict) -> list[dict]:
    if variant.get("status") != "observed":
        return []
    code = variant["status_code"]
    other = urlsplit(variant["url"]).hostname
    if code in {301, 302, 303, 307, 308}:
        if variant.get("to_site"):
            return []
        evidence = [
            f"https://{other}/ redirects to {variant.get('location') or 'an empty location'}, "
            f"not to https://{host}/."
        ]
        issue, impact = f"{other} does not redirect to {host}", "medium"
    elif 200 <= code < 300:
        canonical = variant.get("canonical")
        consolidated = bool(canonical and urlsplit(canonical).hostname in view.hosts)
        evidence = [
            f"https://{other}/ answers HTTP {code} with a page instead of redirecting to "
            f"https://{host}/, so the site can be reached and linked at two addresses.",
            f"Its canonical tag points to {canonical}, which tells Google which copy to keep; "
            "other crawlers and anyone linking still see two sites."
            if consolidated
            else "Its homepage names no canonical on this site, so search engines may treat "
            "the two addresses as two competing sites and split their links.",
        ]
        issue = f"Both {host} and {other} serve the site"
        impact = "low" if consolidated else "medium"
    elif code >= 400:
        evidence = [
            f"https://{other}/ answers HTTP {code}, so people and links that use that address "
            "reach an error instead of the site."
        ]
        issue, impact = f"{other} answers with an error", "low"
    else:
        return []
    return [
        site_finding(
            host=host,
            check_id="redirects.host_variant_served",
            category="site",
            area="crawlability_indexation",
            issue=issue,
            impact=impact,
            evidence=evidence,
            fix=(
                f"Permanently redirect (301 or 308) every URL on {other} to the same path on "
                f"{host}, in the host's domain settings or the site's redirect config."
            ),
            priority="quick_win",
            evidence_kind="site_files",
            urls=[f"https://{host}/"],
            evidence_refs=["site.files.host_variant"],
        )
    ]


def _schema_missing_findings(view: SiteView, host: str) -> list[dict]:
    """v16: key pages without the structured data that states their facts.

    Only pages whose content is in the static HTML and that use no microdata are judged;
    structured data added by JavaScript is not seen, so the finding says so.
    """
    pages = [
        f
        for f in _indexable_pages(view)
        if not client_rendered(f) and not f.get("microdata") and "json_ld_types" in f
    ]
    gaps: list[tuple[str, list[dict]]] = []
    home = [f for f in pages if url_key(f["url"]) == "/"]
    if home and not ORGANIZATION_TYPES & set(home[0]["json_ld_types"]):
        gaps.append(("No Organization data on the homepage (name, logo, social profiles)", home))
    pricing = [
        f
        for f in pages
        if _first_segment(f["url"]) in PRICING_SEGMENTS
        and len(segments(f["url"])) <= 2
        and not OFFER_TYPES & set(f["json_ld_types"])
    ]
    if pricing:
        gaps.append(("No Product, SoftwareApplication or Service data with offers", pricing))
    faq = [
        f
        for f in pages
        if (_first_segment(f["url"]) in FAQ_SEGMENTS or f.get("faq_questions", 0) >= 3)
        and not _is_article(f["url"])
        and not _legal_page(f["url"])
        and not FAQ_TYPES & set(f["json_ld_types"])
    ]
    if faq:
        gaps.append(("Visible questions and answers but no FAQPage data", faq))
    articles = [
        f
        for f in pages
        if _is_article(f["url"])
        and _first_segment(f["url"]) in ARTICLE_SCHEMA_SECTIONS
        and not ARTICLE_TYPES & set(f["json_ld_types"])
    ]
    if articles:
        gaps.append(("Articles without Article or BlogPosting data", articles))
    if not gaps:
        return []
    urls = list(dict.fromkeys(f["url"] for _, rows in gaps for f in rows))
    candidates = [row["url"] for row in _entity(view)["profiles"]] if gaps[0][1] is home else []
    return [
        site_finding(
            host=host,
            check_id="schema.missing",
            category="site",
            area="technical_foundations",
            issue="Key pages have no structured data stating their facts",
            impact="low",
            evidence=[
                *(
                    f"{label}: " + ", ".join(_path(f["url"]) for f in rows[:4])
                    for label, rows in gaps
                ),
                *(
                    ["Profiles the site links to, for its sameAs: " + ", ".join(candidates) + "."]
                    if candidates
                    else []
                ),
                "Structured data is how search engines and AI assistants read who you are, what "
                "you sell and what it costs without guessing from the page text.",
                "Only the static HTML was read; data added later by JavaScript or a tag "
                "manager was not seen.",
            ],
            fix=(
                "Add JSON-LD built from facts the page already states: Organization on the "
                "homepage, Product or SoftwareApplication with offers on the pricing page, "
                "FAQPage that mirrors the visible questions, and Article with its headline, "
                "author and dates on each article."
            ),
            priority="quick_win",
            evidence_kind="page_fetch",
            confidence="likely",
            urls=urls,
            evidence_refs=["site.pages"],
        )
    ]


def _have(rows: list) -> str:
    return "has" if len(rows) == 1 else "have"


ENTITY_SOURCES = {
    "site_links_to_it": "your site links to it",
    "links_to_site": "it links to your site",
    "footer_link_to_site": "its footer links to your site",
}
ENTITY_CHECKS = {
    "names_site": "the page names your domain",
    "does_not_name_site": "Tin didn't find your domain on the page",
    "not_found": "the page doesn't exist",
    "couldnt_check": "couldn't check (the site turns automated readers away)",
}


def _entity(view: SiteView) -> dict:
    """Profile and parent-company candidates with what one read of each showed."""
    backlinks = view.entity.get("backlinks") or {}
    found = entity_candidates(
        view.host,
        view.observed(),
        backlinks.get("value") if backlinks.get("status") == "completed" else None,
    )
    checks = {
        row["url"]: row["check"] for row in (view.entity.get("checks") or {}).get("pages", [])
    }
    for row in [*found["profiles"], *found["parents"]]:
        row["check"] = checks.get(row["url"], "couldnt_check")
    return found


def _candidate_line(row: dict) -> str:
    anchor = f' as "{row["anchor"]}"' if row.get("anchor") else ""
    return f"{row['url']}: {ENTITY_SOURCES[row['source']]}{anchor}; {ENTITY_CHECKS[row['check']]}."


def _entity_findings(view: SiteView, host: str) -> list[dict]:
    """v16: the homepage's Organization data names no official profiles (sameAs), or names a
    different company than the site's own brand.

    Each is reported once for the site. Profiles the site links to, profile pages that link
    to it and a site that links to it from its footer by name are candidates for the founder
    to confirm; none is added on Tin's say-so.
    """
    home = view.facts.get("/") or {}
    if (
        home.get("fetch") != "observed"
        or "organization_same_as" not in home
        or client_rendered(home)
        or not 200 <= home["status_code"] < 300
        or not ORGANIZATION_TYPES & set(home.get("json_ld_types") or [])
    ):
        return []
    found = _entity(view)
    organization = home.get("organization") or {}
    parents = found["parents"] if not organization.get("parent") else []
    confirm = (
        "Tin adds only what you confirm: save your profiles and parent company with "
        "set_official_profiles, and website.change writes them."
    )
    verification = {
        "kind": "confirm_profiles",
        "candidates": found["profiles"],
        "parent_candidates": parents,
    }
    findings = []
    if not home["organization_same_as"]:
        findings.append(
            site_finding(
                host=host,
                check_id="schema.entity_profiles_missing",
                category="site",
                area="authority",
                issue="The homepage's Organization data names no official profiles",
                impact="low",
                evidence=[
                    "The Organization structured data on the homepage has no sameAs, the list "
                    "of profiles (LinkedIn, X, GitHub, Crunchbase, package pages and the like) "
                    "that tells search engines and AI assistants which entity the site is.",
                    *(
                        ["Candidates:", *(_candidate_line(row) for row in found["profiles"][:6])]
                        if found["profiles"]
                        else [
                            "No profile on a site such as LinkedIn, X, GitHub or Crunchbase links "
                            "to the site or is linked from the pages Tin read."
                        ]
                    ),
                    *(
                        "Possibly your company (parentOrganization, not sameAs): "
                        + _candidate_line(row)
                        for row in parents
                    ),
                    confirm,
                ],
                fix=(
                    "Add sameAs to the homepage's Organization data with the profiles you "
                    "confirm are yours, and link them from the site's footer."
                ),
                priority="quick_win",
                evidence_kind="page_fetch",
                confidence="likely",
                urls=[home["url"]],
                evidence_refs=["site.pages", "site.entity"],
                verification={**verification, "check_id": "schema.entity_profiles_missing"},
            )
        )
    name = organization.get("name")
    brand = host_brand(host)
    name_key = brand_key(name)
    url_host = (urlsplit(organization.get("url") or "").hostname or "").removeprefix("www.")
    if (
        name_key
        and brand
        and not organization.get("parent")
        and brand not in name_key
        and name_key not in brand
        and (
            url_host == host.removeprefix("www.")
            or any(brand in brand_key(b) for b in organization.get("brands", []))
        )
    ):
        brands = organization.get("brands") or []
        findings.append(
            site_finding(
                host=host,
                check_id="schema.entity_parent_unclear",
                category="site",
                area="authority",
                issue=f'The homepage describes "{name}", not the product this site is about',
                impact="low",
                evidence=[
                    f'The homepage\'s Organization is named "{name}"'
                    + (f" at {organization['url']}" if organization.get("url") else "")
                    + (f', with "{brands[0]}" as its brand' if brands else "")
                    + ". Search engines and AI assistants read that as the company living at "
                    f"{host}, and the product gets no entity of its own.",
                    *("Possibly your company: " + _candidate_line(row) for row in parents),
                    confirm,
                ],
                fix=(
                    "Describe the product as its own entity (SoftwareApplication or "
                    "Organization) with its publisher or parentOrganization pointing at the "
                    "company's @id on the company's own site, and have that site name the "
                    "product as its brand."
                ),
                priority="quick_win",
                evidence_kind="page_fetch",
                urls=[home["url"]],
                evidence_refs=["site.pages", "site.entity"],
                verification={**verification, "check_id": "schema.entity_parent_unclear"},
            )
        )
    return findings


def _preview_findings(view: SiteView, host: str) -> list[dict]:
    """v16: link previews with the rest of their tags and an image that loads."""
    findings = []
    pages = [f for f in _indexable_pages(view) if "twitter_card" in f and not lacks_link_preview(f)]
    no_card = [f for f in pages if not f.get("twitter_card")]
    no_description = [f for f in pages if "description" not in (f.get("open_graph") or [])]
    if no_card or no_description:
        findings.append(
            site_finding(
                host=host,
                check_id="onpage.link_preview_incomplete",
                category="site",
                area="on_page",
                issue="Link previews lack a description or an X card",
                impact="low",
                evidence=[
                    *(
                        [
                            f"{count(len(no_description), 'page')} {_have(no_description)} no "
                            "og:description, so "
                            "shared links show a title and image with no summary. "
                            + _examples(no_description, 4)
                        ]
                        if no_description
                        else []
                    ),
                    *(
                        [
                            f"{count(len(no_card), 'page')} {_have(no_card)} no twitter:card, "
                            "which X reads "
                            "to choose the large-image preview. " + _examples(no_card, 4)
                        ]
                        if no_card
                        else []
                    ),
                ],
                fix=(
                    "Add og:description from each page's meta description, and "
                    'twitter:card "summary_large_image" in the shared layout.'
                ),
                priority="long_term",
                evidence_kind="page_fetch",
                urls=list(dict.fromkeys(f["url"] for f in [*no_description, *no_card])),
                evidence_refs=["site.pages"],
            )
        )
    home = view.facts.get("/") or {}
    copies = [
        f
        for f in pages
        if home.get("og_title")
        and url_key(f["url"]) != "/"
        and f.get("og_title") == home["og_title"]
        and f.get("og_image") == home.get("og_image")
        and f.get("title")
        and f["title"] != home.get("title")
        and not _legal_page(f["url"])
        # App shells and pages that name another page canonical are not what people share.
        and not client_rendered(f)
        and not view.canonical_elsewhere(url_key(f["url"]))
    ]
    if copies:
        findings.append(
            site_finding(
                host=host,
                check_id="onpage.link_preview_duplicate",
                category="site",
                area="on_page",
                issue="Pages share the homepage's link preview",
                impact="low",
                evidence=[
                    f"{count(len(copies), 'page')} {_have(copies)} the homepage's og:title "
                    f'("{home["og_title"]}") and og:image, so a link to them shared in chats '
                    "and social posts looks like a link to the homepage.",
                    _examples(copies, 4),
                ],
                fix=(
                    "Give each page its own og:title and og:description from its own title and "
                    "meta description; a layout-wide value usually overrides them."
                ),
                priority="quick_win",
                evidence_kind="page_fetch",
                urls=[f["url"] for f in copies],
                evidence_refs=["site.pages"],
            )
        )
    broken: dict[str, str] = {}
    for row in view.share_images.get("images", []):
        if row.get("status") == "observed":
            code, kind = row["status_code"], row.get("content_type") or ""
            if code >= 400:
                broken[row["url"]] = f"HTTP {code}"
            elif 200 <= code < 300 and not kind.startswith("image/"):
                broken[row["url"]] = f"{kind or 'no content type'}, not an image"
        elif row.get("status") in {"unreachable", "non_public_address", "redirect_limit"}:
            broken[row["url"]] = "did not load"
    if broken:
        affected = [f for f in _indexable_pages(view) if f.get("og_image") in broken]
        findings.append(
            site_finding(
                host=host,
                check_id="onpage.share_image_broken",
                category="site",
                area="on_page",
                issue="The link-preview image does not load",
                impact="medium",
                evidence=[
                    *(f"{url}: {reason}." for url, reason in list(broken.items())[:4]),
                    f"{count(len(affected), 'page')} "
                    + ("names" if len(affected) == 1 else "name")
                    + " it as og:image, so links to them shared in chats and social posts show "
                    "a blank or missing image. " + _examples(affected, 4),
                ],
                fix=(
                    "Point og:image at an image that loads: an absolute HTTPS URL to a PNG or "
                    "JPEG of about 1200 by 630 pixels."
                ),
                priority="quick_win",
                evidence_kind="page_fetch",
                urls=[f["url"] for f in affected],
                evidence_refs=["site.pages", "site.share_images"],
            )
        )
    return findings


def _legal_page(url: str) -> bool:
    """Privacy, terms and cookie pages: often question-shaped, rarely shared."""
    return bool(legal_kinds(url, "")) or any("cookie" in part.lower() for part in segments(url))


def _legal_findings(view: SiteView, host: str) -> list[dict]:
    """v16: the homepage links to a privacy policy and terms that load."""
    home = view.facts.get("/") or {}
    if (
        home.get("fetch") != "observed"
        or "legal_links" not in home
        or client_rendered(home)
        or not 200 <= home["status_code"] < 300
    ):
        return []
    known = [entry["loc"] for entry in view.entries] + [f["url"] for f in view.observed()]
    labels = {"privacy": "a privacy policy", "terms": "terms of service"}
    nouns = {"privacy": "privacy policy", "terms": "terms of service"}
    unlinked, missing, notes = [], [], []
    for kind in ("privacy", "terms"):
        link = home["legal_links"].get(kind)
        target = view.facts.get(url_key(link)) if link and view.in_scope(link) else None
        if link and not (target and target.get("fetch") == "http_error"):
            continue
        if link:
            missing.append(kind)
            notes.append(
                f"The homepage links to {labels[kind]} at {link}, which answers HTTP "
                f"{target['status_code']}."
            )
            continue
        page = next(
            (
                url
                for url in known
                if len(segments(url)) <= 2 and not _is_article(url) and kind in legal_kinds(url, "")
            ),
            None,
        )
        if page:
            unlinked.append(kind)
            notes.append(
                f"{labels[kind].capitalize()} exists at {page} but the homepage doesn't link to it."
            )
        else:
            missing.append(kind)
            notes.append(
                f"The homepage has no link to {labels[kind]}, and no such page is in the "
                "sitemap or the pages Tin read."
            )
    why = (
        "Visitors, app stores, payment providers and AI assistants look for these pages "
        "before trusting a product; privacy laws such as GDPR require a privacy policy when "
        "a site collects personal data."
    )
    findings = []
    if unlinked:
        findings.append(
            site_finding(
                host=host,
                check_id="trust.legal_pages_unlinked",
                category="site",
                area="authority",
                issue="The homepage doesn't link to " + " or ".join(labels[k] for k in unlinked),
                impact="low",
                evidence=[n for n in notes if "doesn't link" in n] + [why],
                fix="Link the existing pages from the footer of every page.",
                priority="quick_win",
                evidence_kind="page_fetch",
                urls=[home["url"]],
                evidence_refs=["site.pages", "site.files.sitemaps"],
            )
        )
    if missing:
        findings.append(
            site_finding(
                host=host,
                check_id="trust.legal_pages_missing",
                category="site",
                area="authority",
                issue="No " + " or ".join(nouns[k] for k in missing) + " was found",
                impact="medium" if "privacy" in missing else "low",
                evidence=[n for n in notes if "doesn't link" not in n] + [why],
                fix=(
                    "Publish the missing pages, written for how your product actually handles "
                    "data and accounts, and link them from the footer of every page."
                ),
                priority="long_term",
                evidence_kind="page_fetch",
                confidence="observed"
                if any(r.get("status") == "observed" for r in view.sitemaps.get("files", []))
                else "likely",
                urls=[home["url"]],
                evidence_refs=["site.pages", "site.files.sitemaps"],
            )
        )
    return findings


def _measurement_findings(view: SiteView, host: str) -> list[dict]:
    pages = [
        f
        for f in _indexable_pages(view)
        if not client_rendered(f) and f.get("analytics") is not None
    ]
    tagged = [f for f in pages if f["analytics"]]
    untagged = [f for f in pages if not f["analytics"]]
    if not tagged or not untagged:
        return []
    names = sorted({name for f in tagged for name in f["analytics"]})
    return [
        site_finding(
            host=host,
            check_id="measurement.analytics_inconsistent",
            category="site",
            area="technical_foundations",
            issue="Some pages load an analytics tag and others do not",
            impact="low",
            evidence=[
                f"{', '.join(names)} found in the HTML of {count(len(tagged), 'page')}; none on "
                f"{count(len(untagged), 'page')}.",
                "A tag loaded from your app's own JavaScript bundle is not visible here, so "
                "check whether these pages are measured.",
                _examples(untagged),
            ],
            fix="Load the same analytics tag from the shared layout on every page.",
            priority="quick_win",
            evidence_kind="page_fetch",
            confidence="hypothesis",
            urls=[f["url"] for f in untagged],
            evidence_refs=["site.pages"],
        )
    ]


def _lighthouse_findings(pagespeed: dict, host: str) -> list[dict]:
    rows = []
    for row in speed_rows(pagespeed):
        lighthouse = row.get("lighthouse") if row["status"] == "observed" else None
        if not lighthouse:
            continue
        scores = lighthouse.get("scores") or {}
        low = {name: score for name, score in scores.items() if score is not None and score < 0.9}
        if low:
            rows.append((row, lighthouse, low))
    if not rows:
        return []
    lines = []
    for row, lighthouse, low in rows:
        failed = [
            audit["title"]
            for name in ("seo", "best-practices", "accessibility")
            for audit in (lighthouse.get("failed") or {}).get(name, [])[:3]
        ]
        lines.append(
            f"{_path(row['url'])}: "
            + ", ".join(
                f"{LIGHTHOUSE_LABELS[name]} {round(score * 100)}" for name, score in low.items()
            )
            + (f"; failing: {'; '.join(failed[:5])}" if failed else "")
        )
    seo_low = any((low.get("seo") or 1) < 0.8 for _, _, low in rows)
    return [
        site_finding(
            host=host,
            check_id="lighthouse.failed_audits",
            category="site",
            area="technical_foundations",
            issue="Google Lighthouse flags SEO, accessibility or best-practice problems",
            impact="medium" if seo_low else "low",
            evidence=[
                "Lighthouse scores under 90 on the pages PageSpeed Insights measured (mobile).",
                *lines,
            ],
            fix="Fix the failing Lighthouse audits listed for each page, starting with SEO.",
            priority="quick_win",
            evidence_kind="pagespeed",
            urls=[row["url"] for row, _, _ in rows],
            next_action="technical_fix",
            evidence_refs=["site.pagespeed"],
        )
    ]


def _inspection_findings(view: SiteView, host: str) -> list[dict]:
    """What Google's own URL Inspection reports for the key pages Tin asked about."""
    results = [row for row in view.inspection.get("results", []) if row.get("status") == "observed"]
    findings = []
    indexed_urls = {row["url"] for row in results if row.get("indexed") is True}
    unindexed = [
        row
        for row in results
        if row.get("indexed") is False
        and not (
            row.get("coverage_state") == "Page with redirect"
            and row.get("google_canonical") == row.get("user_canonical")
            and row.get("google_canonical") in indexed_urls
        )
    ]
    if unindexed:
        findings.append(
            site_finding(
                host=host,
                check_id="indexation.not_indexed_by_google",
                category="search",
                area="crawlability_indexation",
                issue="Google reports key pages as not indexed",
                impact="high",
                evidence=[
                    f"Search Console URL Inspection: {count(len(unindexed), 'key page')} of "
                    f"{len(results)} inspected are not in Google's index.",
                    *(
                        f"{_path(row['url'])}: {row.get('coverage_state') or 'not indexed'}"
                        + (
                            f"; robots.txt {row['robots_txt_state'].lower()}"
                            if row.get("robots_txt_state") not in {None, "ALLOWED"}
                            else ""
                        )
                        + (
                            f"; last crawled {row['last_crawl_time'][:10]}"
                            if row.get("last_crawl_time")
                            else "; never crawled"
                        )
                        for row in unindexed[:8]
                    ),
                ],
                fix=(
                    "Fix what the coverage state names (noindex, robots.txt, redirects, thin or "
                    "duplicate content), link to the page from indexed pages, then request "
                    "indexing in Search Console."
                ),
                priority="critical",
                evidence_kind="search_console",
                urls=[row["url"] for row in unindexed],
                status="fail",
                evidence_refs=["site.url_inspection"],
            )
        )
    differs = [
        row
        for row in results
        if row.get("google_canonical")
        and row.get("user_canonical")
        and url_key(row["google_canonical"]) != url_key(row["user_canonical"])
    ]
    if differs:
        findings.append(
            site_finding(
                host=host,
                check_id="indexation.google_canonical_differs",
                category="search",
                area="crawlability_indexation",
                issue="Google chose a different canonical than the page declares",
                impact="medium",
                evidence=[
                    *(
                        f"{_path(row['url'])}: declares {row['user_canonical']}; Google uses "
                        f"{row['google_canonical']}"
                        for row in differs[:8]
                    ),
                ],
                fix=(
                    "Make the declared canonical, internal links, sitemap and redirects all "
                    "point to the same URL, or merge the duplicate pages."
                ),
                priority="high_impact",
                evidence_kind="search_console",
                urls=[row["url"] for row in differs],
                evidence_refs=["site.url_inspection"],
            )
        )
    return findings


def _content_review_findings(view: SiteView, host: str) -> list[dict]:
    """The model's answer-structure review of the top content pages, validated before use."""
    review = view.content_review
    if review.get("status") != "completed":
        return []
    weak = [row for row in review.get("pages", []) if row.get("gaps")]
    if not weak:
        return []
    labels = {
        "direct_answer": "no direct answer near the top",
        "question_headings": "no question-shaped headings",
        "self_contained_sections": "sections depend on each other",
        "specific_facts": "few specific facts or numbers",
        "sources": "no cited sources",
        "date": "no date",
        "author": "no named author",
    }
    return [
        site_finding(
            host=host,
            check_id="aeo.answer_structure",
            category="content",
            area="content",
            issue="Top pages are not written the way AI answers quote",
            impact="medium",
            evidence=[
                f"Reviewed {count(len(review.get('pages', [])), 'selected content page')} "
                "against answer-engine practice.",
                *(
                    f"{_path(row['url'])}"
                    + (f' ("{row["query"]}")' if row.get("query") else "")
                    + ": "
                    + ", ".join(labels[gap] for gap in row["gaps"])
                    for row in weak[:8]
                ),
            ],
            fix=(
                "Open each page with a two- or three-sentence answer to its main search, use "
                "question-shaped H2s, keep each section readable on its own, and back claims "
                "with numbers, sources, a date and an author."
            ),
            priority="high_impact",
            evidence_kind="model_review",
            confidence="hypothesis",
            urls=[row["url"] for row in weak],
            next_action="content_plan",
            ownership="content_owner",
            evidence_refs=["site.content_review"],
        )
    ]


def important_urls(view: SiteView, home: str) -> dict[str, str]:
    result = {url_key(home): home}
    for entry in view.entries:
        result.setdefault(url_key(entry["loc"]), entry["loc"])
    for key, entry in view.search.items():
        if entry["impressions"] > 0:
            result.setdefault(key, entry["url"])
    return result


def site_findings(view: SiteView, *, home: str, pagespeed: dict) -> list[dict]:
    if not view.site_collected:
        return []
    if not view.angles:
        return [
            *_robots_findings(view, view.host, important_urls(view, home)),
            *_sitemap_findings(view, view.host),
            *_indexation_findings(view, view.host),
            *_onpage_findings(view, view.host),
            *_speed_findings(pagespeed, view.host, angles=False),
        ]
    return [
        *_robots_findings(view, view.host, important_urls(view, home)),
        *_access_findings(view, view.host),
        *_sitemap_findings(view, view.host),
        *_indexation_findings(view, view.host),
        *_status_findings(view, view.host),
        *_inspection_findings(view, view.host),
        *_rendering_findings(view, view.host),
        *_onpage_findings(view, view.host),
        *_page_basics_findings(view, view.host),
        *_schema_findings(view, view.host),
        *_aeo_findings(view, view.host),
        *_measurement_findings(view, view.host),
        *_speed_findings(pagespeed, view.host),
        *_lighthouse_findings(pagespeed, view.host),
        *_content_review_findings(view, view.host),
        *(
            [
                *_host_variant_findings(view, view.host),
                *_schema_missing_findings(view, view.host),
                *_entity_findings(view, view.host),
                *_preview_findings(view, view.host),
                *_legal_findings(view, view.host),
            ]
            if view.basics
            else []
        ),
    ]


def site_check_coverage(view: SiteView, *, pagespeed: dict, search: dict) -> list[dict]:
    """Which site checks ran on evidence and which are unknown, stated in the report."""
    observed = view.observed()
    refused = sum(f.get("fetch") == "refused" for f in view.facts.values())
    structured = [f for f in observed if f.get("json_ld_blocks") or f.get("microdata")]
    shells = [f for f in observed if client_rendered(f)]
    inspected = sum(row.get("status") == "observed" for row in view.inspection.get("results", []))
    speed = [row for row in speed_rows(pagespeed) if row["status"] == "observed"]
    robots_status = view.robots.get("status")
    rows = [
        {
            "check": "robots_txt",
            "status": "observed" if robots_status in {"observed", "missing"} else "unknown",
            "note": {
                "observed": "robots.txt read.",
                "missing": "No robots.txt (HTTP 4xx): crawlers may fetch every page.",
                "refused": "The site refused Tin's reader for robots.txt; its rules are unknown.",
            }.get(robots_status, "robots.txt could not be read."),
        },
        {
            "check": "sitemap",
            "status": "observed"
            if any(r.get("status") == "observed" for r in view.sitemaps.get("files", []))
            else "unknown",
            "note": f"{view.sitemaps.get('total_urls', 0)} URLs in "
            f"{sum(r.get('status') == 'observed' for r in view.sitemaps.get('files', []))} "
            "readable sitemap files.",
        },
        {
            "check": "page_html",
            "status": "partial" if observed and refused else "observed" if observed else "unknown",
            "note": f"Static HTML read for {count(len(observed), 'page')} (noindex, canonical, "
            "H1, lang, hreflang). JavaScript was not run."
            + (
                f" The site refused Tin's reader for {count(refused, 'page')} (HTTP 401, 403, "
                "429 or a bot challenge); their checks are unknown."
                if refused
                else ""
            ),
        },
        {
            "check": "structured_data",
            "status": "partial" if structured else "unknown",
            "note": (
                (
                    f"Structured data in the static HTML of {count(len(structured), 'page')} "
                    "was parsed and checked for required fields. "
                    if view.angles
                    else f"Structured data found in the static HTML of "
                    f"{count(len(structured), 'page')}. "
                )
                if structured
                else ""
            )
            + "Pages were not rendered, so structured data added by JavaScript is unknown; "
            "a page without it in static HTML is not reported as missing schema.",
        },
        {
            "check": "javascript_rendering",
            "status": "observed" if observed else "unknown",
            "note": (
                f"{count(len(shells), 'page')} carry their content only after JavaScript runs; "
                "their content checks are skipped and reported as one finding."
                if shells
                else "Every page Tin read carries its text in the HTML."
            )
            if observed
            else "No page HTML was read.",
        },
        {
            "check": "crawler_access",
            "status": "observed" if view.access.get("rows") else "unknown",
            "note": "Pages read as a browser and as AI crawlers; differences are likely blocks."
            if view.access.get("rows")
            else "The browser and AI-crawler comparison was not collected.",
        },
        {
            "check": "url_inspection",
            "status": {"observed": "observed", "partial": "partial"}.get(
                view.inspection.get("status"), "unknown"
            ),
            "note": f"Google URL Inspection read for {count(inspected, 'key page')}."
            if inspected
            else "Google URL Inspection was not read (no matching Search Console property, "
            "or the audit ended first).",
        },
        {
            "check": "content_review",
            "status": "observed" if view.content_review.get("status") == "completed" else "unknown",
            "note": "The top content pages were reviewed for answer structure."
            if view.content_review.get("status") == "completed"
            else "The answer-structure review of top pages did not complete ("
            + str(view.content_review.get("reason") or view.content_review.get("status"))
            + ").",
        },
        {
            "check": "speed",
            "status": "observed" if speed else "unknown",
            "note": (
                f"PageSpeed Insights measured {count(len(speed), 'page')}, with Lighthouse "
                "SEO, accessibility and best-practice scores."
                if view.angles
                else f"PageSpeed Insights measured {count(len(speed), 'page')}."
            )
            if speed
            else {
                "not_configured": "PageSpeed Insights is not configured on this deployment.",
            }.get(pagespeed.get("status"), "PageSpeed Insights returned no measurement."),
        },
        {
            "check": "search_console_queries",
            "status": "observed" if search.get("status") == "completed" else "unknown",
            "note": "Query-level Search Console rows read."
            if search.get("status") == "completed"
            else "No matching Search Console property, so search checks did not run.",
        },
    ]
    if view.basics:
        variant = view.files.get("host_variant") or {}
        images = view.share_images.get("images", [])
        read = sum(row.get("status") == "observed" for row in images)
        structured_row = next(row for row in rows if row["check"] == "structured_data")
        structured_row["note"] = (
            structured_row["note"].split("Pages were not rendered")[0]
            + "Pages were not rendered, so structured data added by JavaScript is unknown; "
            "missing data is reported only for the homepage, pricing, FAQ and article pages "
            "whose content is in the static HTML."
        )
        rows += [
            {
                "check": "host_variant",
                "status": "observed"
                if variant.get("status") in {"observed", "unreachable", "redirect_verified"}
                else "unknown",
                "note": {
                    "observed": f"{variant.get('url')} answered HTTP {variant.get('status_code')}.",
                    "unreachable": f"{variant.get('url')} did not answer, so it serves no copy.",
                    "redirect_verified": "The address check saw one address redirect to the other.",
                }.get(variant.get("status"), "The other address (www or bare) was not read."),
            },
            {
                "check": "share_images",
                "status": "observed"
                if read == len(images) and images
                else "partial"
                if read
                else "unknown",
                "note": f"{count(read, 'link-preview image')} of {len(images)} read."
                if images
                else "No page Tin read names an og:image, or the images were not read.",
            },
        ]
    if view.angles:
        return rows
    # v10 had no rendering, crawler-access, URL Inspection or content-review checks.
    v11_only = {"javascript_rendering", "crawler_access", "url_inspection", "content_review"}
    return [row for row in rows if row["check"] not in v11_only]
