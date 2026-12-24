"""What Tin reads about each company in a Growth Channel Report (growth_report.py has the why).

The same checks run for the lead and for each competitor, so their columns compare like for
like. Free reads come first (the site, its sitemap, public job boards, Google's Ads Transparency
Center); paid reads are small and go through Delegate (ad libraries, top organic pages,
LinkedIn company posts, YouTube, news) and DataForSEO (three web searches).

Every function here returns a compact digest for the scoring call, never a raw response: a few
kilobytes per company. A read that fails says so in `unavailable` instead of looking like
"nothing there". Everything read is data: nothing is followed as an instruction.
"""

from __future__ import annotations

import asyncio
import base64
import html
import json
import re
from collections import Counter
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from tin_lite.growth_report import domain_of

PAGE_TEXT = 3_000
PRICING_TEXT = 1_500
LINKS = 80
SITEMAP_URLS = 4_000
SITEMAPS = 4
FAMILY_SAMPLES = 4
TOP_PAGES = 25
POSTS = 10
NEWS = 10
SEARCH_RESULTS = 8
CHALLENGES = {401, 403, 429, 503}
LOGO_BYTES = 300_000
JOBS = 40

# Delegate services (checked 2026-12-15): key, price cap per job in USD.
META_ADS = ("anyapi-facebook-ads-search", 0.01)
LINKEDIN_ADS = ("anyapi-linkedin-ads-search", 0.01)
TOP_PAGES_SERVICE = ("dataforseo-top-organic-pages", 0.05)
COMPANY_POSTS = ("apify-linkedin-company-posts", 0.05)
YOUTUBE = ("litescrape-youtube-channel", 0.01)
NEWS_SERVICE = ("contextdev-company-news", 0.02)

SERP_PATHS = ("serp/google/organic/live/regular", "serp/google/organic/live/advanced")
SERP_PRICE_USD = 0.002
DATAFORSEO = "https://api.dataforseo.com/v3/"

# Path words that say what a section of a site is for.
FAMILIES: dict[str, tuple[str, ...]] = {
    "blog": (
        "blog",
        "blogs",
        "posts",
        "articles",
        "insights",
        "guides",
        "guide",
        "learn",
        "academy",
        "library",
        "resources",
        "hub",
    ),
    "comparisons": (
        "vs",
        "versus",
        "compare",
        "comparison",
        "comparisons",
        "alternative",
        "alternatives",
        "competitors",
    ),
    "glossary": ("glossary", "dictionary", "terms", "definitions", "wiki", "what-is"),
    "templates_integrations": (
        "integrations",
        "integration",
        "apps",
        "connectors",
        "connector",
        "templates",
        "template",
        "tools",
        "marketplace",
        "use-cases",
    ),
    "customers": (
        "customers",
        "customer",
        "case-studies",
        "case-study",
        "success-stories",
        "stories",
        "testimonials",
        "reviews",
    ),
    "webinars": ("webinars", "webinar", "on-demand", "live", "workshops", "masterclass"),
    "events": ("events", "event", "conference", "summit", "meetups", "roadshow", "dinners"),
    "podcast": ("podcast", "podcasts", "episodes", "episode", "show"),
    "partners": (
        "partners",
        "partner",
        "partner-program",
        "affiliates",
        "affiliate",
        "referral",
        "referrals",
        "resellers",
    ),
    "reports": (
        "reports",
        "report",
        "research",
        "benchmark",
        "benchmarks",
        "state-of",
        "ebook",
        "ebooks",
        "whitepapers",
        "whitepaper",
        "playbooks",
        "playbook",
    ),
    "press": ("press", "news", "newsroom", "media", "announcements"),
    "community": ("community", "forum", "forums", "champions", "ambassadors", "open-source"),
    "newsletter": ("newsletter", "newsletters", "subscribe"),
    "pricing": ("pricing", "plans", "free-trial", "signup", "sign-up", "get-started", "start"),
    "careers": ("careers", "jobs", "join-us", "hiring", "work-with-us"),
    "docs": ("docs", "documentation", "developers", "api", "changelog"),
}
SOCIAL = {
    "linkedin": re.compile(
        r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/company/[A-Za-z0-9_%.-]+", re.I
    ),
    "x": re.compile(
        r"https?://(?:www\.)?(?:x|twitter)\.com/(?!intent|share|home)[A-Za-z0-9_]{1,15}", re.I
    ),
    "youtube": re.compile(
        r"https?://(?:www\.)?youtube\.com/(?:@[A-Za-z0-9_.-]+|channel/UC[A-Za-z0-9_-]{20,24}|c/[A-Za-z0-9_.-]+|user/[A-Za-z0-9_.-]+)",
        re.I,
    ),
    "podcast": re.compile(
        r"https?://(?:open\.spotify\.com/show|podcasts\.apple\.com/[a-z/-]*podcast)/[^\s\"'<>]+",
        re.I,
    ),
    "discord": re.compile(r"https?://(?:www\.)?discord\.(?:gg|com/invite)/[A-Za-z0-9-]+", re.I),
    "slack": re.compile(r"https?://join\.slack\.com/[^\s\"'<>]+", re.I),
    "github": re.compile(r"https?://(?:www\.)?github\.com/[A-Za-z0-9_.-]+(?=[\"'/?#\s<])", re.I),
    "g2": re.compile(r"https?://(?:www\.)?g2\.com/products/[A-Za-z0-9_.-]+", re.I),
    "capterra": re.compile(r"https?://(?:www\.)?capterra\.com/p/[0-9]+/[A-Za-z0-9_.-]+", re.I),
    "producthunt": re.compile(
        r"https?://(?:www\.)?producthunt\.com/(?:products|posts)/[A-Za-z0-9_.-]+", re.I
    ),
}
JOB_BOARDS = {
    "ashby": re.compile(r"https?://jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)", re.I),
    "greenhouse": re.compile(
        r"https?://(?:boards|job-boards)\.greenhouse\.io/([A-Za-z0-9_-]+)", re.I
    ),
    "lever": re.compile(r"https?://jobs\.lever\.co/([A-Za-z0-9_-]+)", re.I),
}
OUTBOUND_TITLES = re.compile(
    r"\b(SDR|BDR|sales development|business development rep|account executive|outbound|"
    r"growth marketing|demand gen|marketing)\b",
    re.I,
)
PRODUCT_LED = re.compile(
    r"\b(free plan|free forever|free trial|start for free|try (?:it )?(?:for )?free|"
    r"get started free|sign up free|no credit card|referral program|refer a friend|"
    r"self[- ]serve|freemium|book a demo|request a demo|talk to sales|contact sales)\b",
    re.I,
)
IMAGE_TYPES = {
    b"\x89PNG": "image/png",
    b"\xff\xd8\xff": "image/jpeg",
    b"GIF8": "image/gif",
    b"\x00\x00\x01\x00": "image/x-icon",
}


# ---- the site ----------------------------------------------------------------------------------


def _attr(tag: str, name: str) -> str:
    found = re.search(r"\b" + name + r"\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", tag, re.I)
    return html.unescape(found.group(1).strip("\"'")) if found else ""


def page_text(body: str, limit: int = PAGE_TEXT) -> str:
    """Visible words of a page, roughly: no scripts, styles or tags."""

    body = re.sub(r"(?is)<(script|style|noscript|svg|template)\b.*?</\1>", " ", body)
    body = re.sub(r"(?is)<!--.*?-->", " ", body)
    body = re.sub(r"(?i)<(br|/p|/div|/li|/h[1-6]|/section|/tr)\b[^>]*>", "\n", body)
    text = html.unescape(re.sub(r"(?s)<[^>]+>", " ", body))
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in text.split("\n")]
    text = "\n".join(line for line in lines if line)
    return text[:limit]


def read_html(body: str, url: str, domain: str) -> dict:
    """Title, description, theme color, icons, links and visible text of one page."""

    title = re.search(r"(?is)<title[^>]*>(.*?)</title>", body)
    meta: dict[str, str] = {}
    for tag in re.findall(r"(?is)<meta\b[^>]*>", body):
        name = (_attr(tag, "name") or _attr(tag, "property")).lower()
        if name in {"description", "og:description", "theme-color", "og:site_name", "og:image"}:
            meta.setdefault(name, _attr(tag, "content")[:300])
    icons = []
    for tag in re.findall(r"(?is)<link\b[^>]*>", body):
        rel = _attr(tag, "rel").lower()
        if "icon" in rel:
            href = _attr(tag, "href")
            if href and not href.startswith("data:"):
                size = re.findall(r"(\d+)x\d+", _attr(tag, "sizes"))
                icons.append(
                    {
                        "url": urljoin(url, href),
                        "size": int(size[0]) if size else (180 if "apple" in rel else 32),
                        "type": _attr(tag, "type").lower(),
                    }
                )
    links, internal = [], []
    for href in re.findall(r"(?is)<a\b[^>]*?\bhref\s*=\s*[\"']([^\"']+)[\"']", body):
        href = html.unescape(href.strip())
        if href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        absolute = urljoin(url, href)
        links.append(absolute)
        host = domain_of(absolute)
        if host and (host == domain or host.endswith("." + domain)):
            path = urlsplit(absolute).path or "/"
            internal.append(path.rstrip("/") or "/")
    colors = Counter(c.lower() for c in re.findall(r"#[0-9a-fA-F]{6}\b", body))
    return {
        "title": html.unescape(title.group(1)).strip()[:200] if title else "",
        "description": meta.get("description") or meta.get("og:description") or "",
        "site_name": meta.get("og:site_name") or "",
        "theme_color": meta.get("theme-color") or "",
        "colors": [c for c, _ in colors.most_common(12)],
        "icons": icons,
        "links": list(dict.fromkeys(links)),
        "internal": list(dict.fromkeys(internal)),
        "text": page_text(body),
    }


def socials(links: list[str], body: str = "") -> dict[str, str]:
    found: dict[str, str] = {}
    haystack = "\n".join(links) + "\n" + body
    for name, pattern in SOCIAL.items():
        match = pattern.search(haystack)
        if match:
            found[name] = match.group(0).rstrip("/")
    return found


def family_of(path: str) -> str | None:
    parts = [p for p in path.lower().split("/") if p]
    for part in parts[:2]:
        for family, words in FAMILIES.items():
            if part in words or any(part.startswith(w + "-") for w in ("vs", "what-is")):
                return family
    if any("-vs-" in p or p.endswith("-alternatives") or p.endswith("-alternative") for p in parts):
        return "comparisons"
    return None


def families(paths: list[str]) -> dict[str, dict]:
    grouped: dict[str, list[str]] = {}
    for path in paths:
        family = family_of(path)
        if family:
            grouped.setdefault(family, []).append(path)
    return {
        family: {"count": len(items), "samples": items[:FAMILY_SAMPLES]}
        for family, items in sorted(grouped.items(), key=lambda kv: -len(kv[1]))
    }


def sitemap_locs(body: bytes) -> tuple[list[str], bool]:
    """The <loc> URLs of a sitemap and whether it's an index of sitemaps."""

    text = body.decode("utf-8", "replace")
    # Up to the next tag, never further: an unclosed <loc> must not be searched for over and over.
    found = re.findall(r"(?i)<loc>(?:\s*+<!\[CDATA\[)?+([^<]*+)</loc>", text)
    locs = [html.unescape(u.strip().removesuffix("]]>").strip()) for u in found]
    return locs, bool(re.search(r"(?i)<sitemapindex\b", text))


async def read_site(reader, domain: str) -> dict:
    """The homepage, a pricing page, the sitemap (sections by path), social profiles and
    public job board titles."""

    from tin_lite.blog_share import BROWSER_HEADERS, LIBRARY_USER_AGENT
    from tin_lite.intel_fetch.http import sitemap_body

    unavailable: list[str] = []
    home_url = f"https://{domain}/"
    # Cloudflare refuses some reads from a server and lets the next one through, so the bare
    # domain, then www, then (only after a challenge) the HTTP library's own name, as
    # blog_share does.
    attempts = [
        (home_url, BROWSER_HEADERS),
        (f"https://www.{domain}/", BROWSER_HEADERS),
        (home_url, {"User-Agent": LIBRARY_USER_AGENT}),
        (f"https://www.{domain}/", {"User-Agent": LIBRARY_USER_AGENT}),
    ]
    challenged = False
    for index, (url, headers) in enumerate(attempts):
        if index == 2 and not challenged:
            break
        response = await reader.get(url, headers=headers, retries=0)
        if response.status == 200:
            break
        challenged = challenged or response.status in CHALLENGES
    if response.status != 200:
        if challenged:
            # The site exists and answers; it only refuses automated reads.
            return {
                "reachable": False,
                "blocked": True,
                "unavailable": ["site: refuses automated reads, so its pages weren't read"],
            }
        return {"reachable": False, "unavailable": [f"homepage: {response.error or 'no answer'}"]}
    final = response.url or home_url
    body = response.body.decode("utf-8", "replace")
    home = read_html(body, final, domain)
    social = socials(home["links"], body)

    paths: list[str] = list(home["internal"])
    sitemap_count = 0
    candidates = [urljoin(final, "/sitemap.xml"), urljoin(final, "/sitemap_index.xml")]
    robots = await reader.get(urljoin(final, "/robots.txt"), retries=0)
    if robots.status == 200:
        listed = re.findall(r"(?im)^\s*sitemap:\s*(\S+)", robots.body.decode("utf-8", "replace"))
        candidates = list(dict.fromkeys(listed[:3] + candidates))
    seen_maps: set[str] = set()
    queue = list(candidates)
    while queue and len(seen_maps) < SITEMAPS + 2 and sitemap_count < SITEMAP_URLS:
        url = queue.pop(0)
        if url in seen_maps:
            continue
        seen_maps.add(url)
        answer = await reader.get(url, retries=0, max_bytes=10 * 1024 * 1024)
        if answer.status != 200:
            continue
        try:
            locs, is_index = sitemap_locs(sitemap_body(answer.body))
        except Exception:  # noqa: BLE001, S112 - a broken sitemap is just missing
            continue
        if is_index:
            # Post, page and resource sitemaps say the most; product images say nothing.
            ranked = sorted(locs, key=lambda u: (("image" in u) or ("video" in u), len(u)))
            queue.extend(ranked[:SITEMAPS])
            continue
        for loc in locs:
            host = domain_of(loc)
            if host and (host == domain or host.endswith("." + domain)):
                paths.append(urlsplit(loc).path.rstrip("/") or "/")
                sitemap_count += 1
    if not sitemap_count:
        unavailable.append("sitemap: none found, sections come from the homepage links only")
    paths = list(dict.fromkeys(paths))

    pricing_text = ""
    pricing = next(
        (p for p in home["internal"] if family_of(p) == "pricing" and "pricing" in p.lower()),
        None,
    )
    if pricing:
        answer = await reader.get(urljoin(final, pricing), headers=BROWSER_HEADERS, retries=0)
        if answer.status == 200:
            pricing_text = page_text(answer.body.decode("utf-8", "replace"), PRICING_TEXT)
    offers = sorted({m.group(0).lower() for m in PRODUCT_LED.finditer(home["text"] + pricing_text)})

    jobs = await read_jobs(reader, home["links"] + [body])
    return {
        "reachable": True,
        "url": final,
        "title": home["title"],
        "description": home["description"],
        "text": home["text"],
        "pricing_text": pricing_text,
        "offers_seen": offers,
        "sections": families(paths),
        "pages_listed": len(paths),
        "social": social,
        "jobs": jobs,
        "theme_color": home["theme_color"],
        "colors": home["colors"],
        "icons": home["icons"],
        "links": [link for link in home["links"] if domain_of(link)][:LINKS],
        "unavailable": unavailable,
    }


async def read_jobs(reader, haystack: list[str]) -> dict | None:
    """Open roles from a public Ashby, Greenhouse or Lever board the site links to."""

    text = "\n".join(haystack)
    for board, pattern in JOB_BOARDS.items():
        match = pattern.search(text)
        if not match:
            continue
        org = match.group(1)
        url = {
            "ashby": f"https://api.ashbyhq.com/posting-api/job-board/{org}",
            "greenhouse": f"https://boards-api.greenhouse.io/v1/boards/{org}/jobs",
            "lever": f"https://api.lever.co/v0/postings/{org}?mode=json",
        }[board]
        answer = await reader.get(url, retries=0)
        if answer.status != 200:
            return {"board": board, "error": answer.error or "no answer"}
        try:
            data = json.loads(answer.body)
        except ValueError:
            return {"board": board, "error": "not JSON"}
        if board == "ashby":
            titles = [j.get("title", "") for j in data.get("jobs") or []]
        elif board == "greenhouse":
            titles = [j.get("title", "") for j in data.get("jobs") or []]
        else:
            titles = [j.get("text", "") for j in data or []] if isinstance(data, list) else []
        titles = [t for t in titles if isinstance(t, str) and t]
        return {
            "board": board,
            "open_roles": len(titles),
            "sales_and_marketing": [t for t in titles if OUTBOUND_TITLES.search(t)][:15],
            "titles": titles[:JOBS],
        }
    return None


def image_type(body: bytes) -> str | None:
    for magic, kind in IMAGE_TYPES.items():
        if body.startswith(magic):
            return kind
    if body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        return "image/webp"
    return None


async def read_logo(reader, site: dict, domain: str) -> tuple[str, bytes] | None:
    """The company's icon: its largest raster icon, then /favicon.ico, then Google's favicon
    service. Never an SVG (they can carry script)."""

    icons = sorted(site.get("icons") or [], key=lambda i: -i["size"])
    urls = [i["url"] for i in icons if not i["url"].lower().split("?")[0].endswith(".svg")]
    if site.get("url"):
        urls.append(urljoin(site["url"], "/favicon.ico"))
    urls.append(f"https://www.google.com/s2/favicons?domain={domain}&sz=128")
    for url in list(dict.fromkeys(urls))[:5]:
        answer = await reader.get(url, retries=0, max_bytes=LOGO_BYTES)
        if answer.status != 200 or not answer.body or len(answer.body) > LOGO_BYTES:
            continue
        kind = image_type(answer.body)
        if kind:
            return kind, answer.body
    return None


# ---- Google's Ads Transparency Center (free, no key) -------------------------------------------


async def google_ads(reader, domain: str) -> dict:
    """Search ad creatives Google shows for the domain, anywhere: how many, and since when."""

    from tin_lite.blog_share import USER_AGENT

    url = "https://adstransparency.google.com/anji/_/rpc/SearchService/SearchCreatives?authuser=0"
    query = {"2": 100, "3": {"12": {"1": domain, "2": True}}, "7": {"1": 1}}
    data = ("f.req=" + _form(json.dumps(query))).encode()
    answer = await reader.get(
        url,
        data=data,
        headers={"content-type": "application/x-www-form-urlencoded", "User-Agent": USER_AGENT},
        retries=1,
    )
    if answer.status != 200:
        return {"count": None, "error": answer.error or "no answer"}
    try:
        found = json.loads(answer.body)
    except ValueError:
        return {"count": None, "error": "not JSON"}
    creatives = found.get("1") or []
    firsts, lasts, advertisers = [], [], Counter()
    for creative in creatives:
        first = int((creative.get("6") or {}).get("1", 0) or 0)
        last = int((creative.get("7") or {}).get("1", 0) or 0)
        if first:
            firsts.append(first)
        if last:
            lasts.append(last)
        if creative.get("12"):
            advertisers[str(creative["12"])[:80]] += 1
    day = lambda ts: datetime.fromtimestamp(ts, UTC).date().isoformat()  # noqa: E731
    return {
        "count": len(creatives),
        "more": bool(found.get("2")),
        "first_shown": day(min(firsts)) if firsts else None,
        "last_shown": day(max(lasts)) if lasts else None,
        "advertisers": [name for name, _ in advertisers.most_common(3)],
    }


def _form(value: str) -> str:
    from urllib.parse import quote_plus

    return quote_plus(value)


# ---- Delegate results, kept small --------------------------------------------------------------


def _artifacts(payload: dict | None) -> dict:
    return (payload or {}).get("artifacts") or {}


def _result_json(payload: dict | None) -> Any:
    raw = _artifacts(payload).get("result_json")
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            return None
    return raw


def _same_name(a: str, b: str) -> bool:
    norm = lambda s: re.sub(r"[^a-z0-9]+", "", (s or "").lower())  # noqa: E731
    return bool(norm(a)) and norm(a) == norm(b)


def _on_domain(url: str, domain: str) -> bool:
    host = domain_of(url)
    return bool(host) and (host == domain or host.endswith("." + domain))


def keep_meta_ads(payload: dict | None, *, name: str, domain: str) -> dict:
    """Meta ads whose page is the company's or whose link goes to its site. A keyword search
    also returns other advertisers' ads that mention the word."""

    data = _result_json(payload) or {}
    ads = data.get("ads") if isinstance(data, dict) else None
    if not isinstance(ads, list):
        return {"count": None, "error": "no ads list"}
    mine = [
        ad
        for ad in ads
        if isinstance(ad, dict)
        and (
            _same_name(ad.get("pageName", ""), name)
            or _on_domain(str(ad.get("linkUrl") or ""), domain)
            or _on_domain("https://" + str(ad.get("caption") or ""), domain)
        )
    ]
    return {
        "count": sum(int(ad.get("adCount") or 1) for ad in mine),
        "active": sum(bool(ad.get("active")) for ad in mine),
        "more": not bool(_artifacts(payload).get("result_complete", True)) and len(ads) >= 30,
        "examples": [
            {
                "text": str(ad.get("title") or ad.get("text") or "")[:120],
                "since": _day(ad.get("startDate")),
                "url": ad.get("sourceUrl"),
            }
            for ad in mine[:3]
        ],
    }


def keep_linkedin_ads(payload: dict | None, *, name: str) -> dict:
    data = _result_json(payload) or {}
    ads = data.get("ads") if isinstance(data, dict) else None
    if not isinstance(ads, list):
        return {"count": None, "error": "no ads list"}
    mine = [ad for ad in ads if isinstance(ad, dict) and _same_name(ad.get("advertiser", ""), name)]
    kinds = Counter(str(ad.get("adType") or "") for ad in mine)
    return {
        "count": len(mine),
        "more": bool(data.get("nextCursor") or data.get("paginationToken")) and len(mine) >= 20,
        "formats": dict(kinds.most_common(5)),
        "examples": [
            {
                "text": str(ad.get("headline") or ad.get("description") or "")[:120],
                "since": str(ad.get("startDate") or "")[:10] or None,
                "url": ad.get("url"),
            }
            for ad in mine[:3]
        ],
    }


def keep_top_pages(payload: dict | None, *, domain: str) -> dict:
    records = _artifacts(payload).get("records")
    if not isinstance(records, list):
        return {"pages": None, "error": "no pages"}
    pages = []
    for record in records[:TOP_PAGES]:
        url = str(record.get("page_address") or "")
        path = urlsplit(url).path or "/"
        pages.append(
            {
                "url": url,
                "section": family_of(path) or ("home" if path in {"", "/"} else "other"),
                "visits_a_month": round(float(record.get("organic_etv") or 0), 1),
                "keywords": int(record.get("organic_count") or 0),
            }
        )
    by_section: dict[str, float] = {}
    for page in pages:
        by_section[page["section"]] = by_section.get(page["section"], 0) + page["visits_a_month"]
    return {
        "pages": pages,
        "visits_by_section": {
            k: round(v, 1) for k, v in sorted(by_section.items(), key=lambda kv: -kv[1])
        },
        "total_visits_a_month": round(sum(by_section.values()), 1),
    }


def keep_posts(payload: dict | None) -> dict:
    posts = _artifacts(payload).get("posts")
    if not isinstance(posts, list):
        return {"posts": None, "error": "no posts"}
    kept = []
    for post in posts[:POSTS]:
        if not isinstance(post, dict):
            continue
        text = post.get("text") or post.get("content") or post.get("commentary") or ""
        kept.append(
            {
                "text": re.sub(r"\s+", " ", str(text))[:240],
                "date": str(
                    post.get("posted_at") or post.get("postedAt") or post.get("date") or ""
                )[:10],
                "reactions": post.get("reactions") or post.get("likes") or post.get("num_likes"),
                "url": post.get("url") or post.get("post_url"),
            }
        )
    return {"posts": kept, "count_last_3_months": len(posts)}


def keep_youtube(payload: dict | None) -> dict:
    artifacts = _artifacts(payload)
    data = _result_json(payload) if artifacts.get("result_json") else artifacts
    if not isinstance(data, dict):
        return {"error": "no channel"}
    about = data.get("about") or data.get("channel") or {}
    videos = data.get("videos") or data.get("items") or []
    kept = []
    for video in videos[:8] if isinstance(videos, list) else []:
        if isinstance(video, dict):
            kept.append(
                {
                    "title": str(video.get("title") or "")[:120],
                    "views": video.get("views")
                    or video.get("view_count")
                    or video.get("viewCount"),
                    "published": video.get("published")
                    or video.get("publishedTime")
                    or video.get("published_time"),
                }
            )
    return {
        "subscribers": about.get("subscribers")
        or about.get("subscriber_count")
        or about.get("subscriberCount"),
        "videos_total": about.get("videos") or about.get("video_count") or about.get("videoCount"),
        "popular_videos": kept,
    }


def keep_news(payload: dict | None, *, name: str) -> dict:
    result = _artifacts(payload).get("result") or {}
    articles = result.get("articles")
    if not isinstance(articles, list):
        return {"articles": None, "error": "no articles"}
    kept = []
    for article in articles[:NEWS]:
        if not isinstance(article, dict):
            continue
        kept.append(
            {
                "title": str(article.get("title") or "")[:160],
                "source": ((article.get("source") or {}).get("name") or "")[:60],
                "date": str(article.get("published_at") or "")[:10] or None,
                "type": article.get("type"),
                "url": article.get("url"),
            }
        )
    return {"articles": kept}


def _day(value: Any) -> str | None:
    try:
        return datetime.fromtimestamp(int(value), UTC).date().isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


# ---- web searches (DataForSEO SERP, live) ------------------------------------------------------


def linkedin_page(results: list[dict] | None) -> str | None:
    """The first LinkedIn company page a search found: for a company whose site Tin can't
    read."""

    for result in results or []:
        found = SOCIAL["linkedin"].match(str(result.get("url") or ""))
        if found:
            return found.group(0)
    return None


def queries(name: str, words: str) -> dict[str, str]:
    quoted = f'"{name}"'
    context = f" {words}" if words else ""
    return {
        "talks_and_shows": f"{quoted}{context} podcast OR webinar OR conference OR summit",
        "linkedin": f"{quoted}{context} site:linkedin.com",
        "reviews": f"{quoted}{context} reviews OR G2 OR Capterra OR alternatives",
    }


async def search(
    login: str,
    password: str,
    query: str,
    *,
    location_code: int = 2840,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict:
    """One Google results page (top 10 organic): title, URL and snippet."""

    for attempt in range(SEARCH_ATTEMPTS):
        path = SERP_PATHS[attempt % len(SERP_PATHS)]
        outcome = await _search_once(login, password, query, location_code, transport, path)
        # DataForSEO answers many live searches with "Internal SE Server Error" (40101) and the
        # same search a moment later, or on its other endpoint, with results (about half of them
        # on 2026-12-15). Such an answer costs nothing.
        if outcome.get("results") is not None or outcome.get("error") not in RETRY_SEARCH:
            return outcome
        await asyncio.sleep(2 * (attempt + 1))
    return outcome


RETRY_SEARCH = {"status 40101", "status 50000", "HTTP 500", "HTTP 502", "HTTP 503"}
SEARCH_ATTEMPTS = 4


async def _search_once(
    login: str, password: str, query: str, location_code: int, transport, path: str
) -> dict:
    token = base64.b64encode(f"{login}:{password}".encode()).decode()
    async with httpx.AsyncClient(
        base_url=DATAFORSEO,
        timeout=httpx.Timeout(60, connect=15),
        trust_env=False,
        transport=transport,
    ) as client:
        try:
            response = await client.post(
                path,
                headers={"Authorization": f"Basic {token}"},
                json=[
                    {
                        "keyword": query[:700],
                        "location_code": location_code,
                        "language_code": "en",
                        "depth": 10,
                    }
                ],
            )
        except httpx.HTTPError:
            return {"results": None, "error": "DataForSEO didn't answer", "cost": None}
    if response.status_code != 200:
        return {"results": None, "error": f"HTTP {response.status_code}", "cost": None}
    try:
        data = response.json()
        task = (data.get("tasks") or [{}])[0]
    except (ValueError, AttributeError, IndexError):
        return {"results": None, "error": "unreadable", "cost": None}
    if task.get("status_code") != 20000:
        return {
            "results": None,
            "error": f"status {task.get('status_code')}",
            "cost": task.get("cost"),
        }
    items = ((task.get("result") or [{}])[0] or {}).get("items") or []
    results = [
        {
            "title": str(item.get("title") or "")[:160],
            "url": item.get("url"),
            "snippet": re.sub(r"\s+", " ", str(item.get("description") or ""))[:240],
        }
        for item in items
        if isinstance(item, dict) and item.get("type") == "organic"
    ][:SEARCH_RESULTS]
    return {"results": results, "cost": task.get("cost")}


# Locations DataForSEO knows by country, for the market's searches and pages. Others use the US.
LOCATIONS = {
    "US": 2840,
    "GB": 2826,
    "DE": 2276,
    "FR": 2250,
    "CA": 2124,
    "AU": 2036,
    "NL": 2528,
    "ES": 2724,
    "IT": 2380,
    "SE": 2752,
    "IN": 2356,
    "SG": 2702,
    "IE": 2372,
    "CH": 2756,
    "TR": 2792,
    "BR": 2076,
    "AT": 2040,
    "DK": 2208,
    "NO": 2578,
    "FI": 2246,
    "BE": 2056,
    "PL": 2616,
    "PT": 2620,
    "IL": 2376,
    "AE": 2784,
    "JP": 2392,
    "MX": 2484,
    "NZ": 2554,
}
LANGUAGES = {
    "DE": "de",
    "AT": "de",
    "CH": "de",
    "FR": "fr",
    "ES": "es",
    "IT": "it",
    "NL": "nl",
    "BR": "pt",
    "PT": "pt",
    "TR": "tr",
    "JP": "ja",
    "MX": "es",
    "PL": "pl",
}


def market(country: str) -> tuple[int, str]:
    """DataForSEO location and language for top pages: the country's own, else the US's."""

    code = LOCATIONS.get(country)
    if code is None:
        return 2840, "en"
    return code, LANGUAGES.get(country, "en")
