"""Website visitors RB2B identifies, posted to each project's own webhook (`people.rb2b_visitor`).

RB2B matches a visit's IP address to a person (or only a company) and posts a flat JSON object
to the URL the founder pasted into RB2B. It sends no signature and no account ID, and it
disconnects a URL that answers anything but 200 within 15 seconds, so the URL's random token is
the credential, the endpoint keeps the payload and answers at once, and a run does the rest:

1. record: the person in People, by their LinkedIn profile (and RB2B's email when it has one),
   with name, headline, company and location wherever nothing else set them;
2. enrich: about ten minutes later, once PostHog has the visit, the visit itself from the
   project's PostHog (same host and page within -60/+120 s of RB2B's time, city as a
   tiebreak): pages, time, how it arrived (ad, search, AI assistant, social, referral, direct),
   other visits and a replay link, as a `visited` event and the person's "On the site" fields;
3. rate: fit and intent against `strategy/ICP.md` (people_icp), with web search;
4. publish: the latest visitors and how they rated, in people/rb2b-visitors.md.

Payload facts (RB2B's docs, 2026-11): spaced title-case keys ("LinkedIn URL", "First Name",
"Seen At", "Captured URL"); empty values as null or ""; "Seen At" in a loose ISO form whose
time zone isn't documented (read as UTC when it names none); the repeat flag as either
`is_repeat_visit` or `is_repeat_visitor`, sent only on repeat visits; no field marking a
company-only visit (no first name, and a /company/ LinkedIn page); a test event whose name is
"RB2B Test Payload". Captured URLs carry no query string.
"""

# HogQL sent to PostHog's read-only query API; every value in it goes through _q.
# ruff: noqa: S608
from __future__ import annotations

import hashlib
import re
import secrets
import urllib.parse
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from tin_lite import people_records as records
from tin_lite.domain import RB2B_VISITOR_WORKFLOW_NAME

KEY = RB2B_VISITOR_WORKFLOW_NAME
WORKFLOW_ID = UUID("8b0d4c1e-6f2a-4e57-9d3b-5a7c2e9f1b64")
SOURCE = "rb2b"
INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "project_id": {"type": "string", "format": "uuid"},
        "visit_id": {"type": "string", "format": "uuid"},
    },
    "required": ["project_id", "visit_id"],
}
# What RB2B may post: a runaway guard well above its flat object.
MAX_BODY = 64_000
# PostHog has a visit's events a few minutes after it; RB2B posts within seconds.
ENRICH_AFTER = timedelta(minutes=10)
WINDOW = (-60, 120)  # seconds around RB2B's time
LIST_PATH = "people/rb2b-visitors.md"
PATHS = {"rb2b-visitors.md": LIST_PATH}
LIMITS = {"rb2b-visitors.md": 200_000}
LISTED = 100
FIELDS = {
    "linkedin": "LinkedIn URL",
    "first_name": "First Name",
    "last_name": "Last Name",
    "title": "Title",
    "company": "Company Name",
    "email": "Business Email",
    "website": "Website",
    "industry": "Industry",
    "employees": "Employee Count",
    "revenue": "Estimate Revenue",
    "city": "City",
    "state": "State",
    "zipcode": "Zipcode",
    "seen_at": "Seen At",
    "referrer": "Referrer",
    "url": "Captured URL",
    "tags": "Tags",
}


# The webhook's token.


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def hook_url(public_url: str, token: str) -> str:
    return f"{public_url.rstrip('/')}/webhooks/rb2b/{token}"


# A payload.


def _text(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    text = " ".join(str(value).split())
    return text[:2000] or None


def seen_at(value: Any) -> datetime | None:
    """RB2B's "Seen At": ISO 8601 when it is, else the date and time it starts with (its
    documented sample, "2024-01-01T12:34:56:00.00+00.00", isn't valid ISO). No zone is UTC."""

    text = _text(value)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        match = re.match(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}(?::\d{2})?)", text)
        if not match:
            return None
        try:
            parsed = datetime.fromisoformat(f"{match[1]}T{match[2]}")
        except ValueError:
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def lead(payload: dict[str, Any]) -> dict[str, Any]:
    """The payload's values under Tin's names, trimmed, with empty values as None."""

    found = {name: _text(payload.get(key)) for name, key in FIELDS.items()}
    found["at"] = seen_at(payload.get("Seen At"))
    found["repeat"] = bool(payload.get("is_repeat_visit") or payload.get("is_repeat_visitor"))
    name = " ".join(x for x in (found["first_name"], found["last_name"]) if x)
    found["name"] = name or None
    found["location"] = ", ".join(x for x in (found["city"], found["state"]) if x) or None
    return found


def kind(found: dict[str, Any]) -> str:
    """person, company (RB2B named only the company) or test (RB2B's test event)."""

    if (found["first_name"], found["last_name"]) == ("RB2B", "Test Payload") or (
        found["title"] or ""
    ).startswith("Webhook Test Payload"):
        return "test"
    if found["first_name"] or found["last_name"]:
        return "person"
    return "company"


def dedupe_key(found: dict[str, Any]) -> str:
    """One visit per profile, time and page: RB2B can post the same view twice."""

    at = found["at"].isoformat() if found["at"] else ""
    return hashlib.sha256(f"{found['linkedin']}|{at}|{found['url']}".encode()).hexdigest()


def identifiers(found: dict[str, Any]) -> dict[str, str]:
    """The person's LinkedIn profile (required) and RB2B's email when it is well formed."""

    profile = re.sub(r"^http://", "https://", (found["linkedin"] or "").split("?")[0])
    ids = records.linkedin_identifiers(profile)
    email = (found["email"] or "").casefold()
    if email and records.EMAIL.fullmatch(email):
        ids["email"] = email
    return ids


def event_key(project: UUID, ids: dict[str, str], at: datetime) -> str:
    """One visit per person and RB2B minute: the same key the RB2B Slack reader used, so a
    visit both report is kept once."""

    who = ids.get("linkedin_member") or ids["linkedin_slug"]
    digest = hashlib.sha256(f"{project}:{who}".encode()).hexdigest()[:24]
    return f"rb2b:{digest}:{at.astimezone(UTC):%Y%m%dT%H%M}"


def staff(value: str | None) -> int | None:
    """RB2B's "Employee Count" as a number: "11-50" and "10,001+" read as their lower end,
    None for anything without a number in it."""

    match = re.search(r"\d[\d,]*", value or "")
    if not match:
        return None
    count = int(match[0].replace(",", ""))
    return count if 0 < count <= 10_000_000 else None


def person_values(found: dict[str, Any]) -> list[records.Value]:
    headline = " at ".join(x for x in (found["title"], found["company"]) if x)
    company_reason = f"From RB2B, website {found['website']}" if found["website"] else "From RB2B"
    count = staff(found.get("employees"))
    values = [
        ("name", found["name"], "From RB2B"),
        ("headline", headline or None, "From RB2B"),
        ("company", found["company"], company_reason),
        ("position", found["title"], "From RB2B"),
        ("location", found["location"], "From RB2B, where the visit came from"),
        # Their company, as RB2B names it. The count is a range's lower end; the reason
        # keeps RB2B's own words.
        ("company_staff", count, f"From RB2B: {found.get('employees')} employees"),
        ("industry", found.get("industry"), "From RB2B"),
    ]
    return [records.Value(key, value, reason) for key, value, reason in values if value]


# The visit, from the project's PostHog.


def _q(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _ts(value: datetime) -> str:
    return f"toDateTime({_q(value.astimezone(UTC).strftime('%Y-%m-%d %H:%M:%S'))}, 'UTC')"


def page(found: dict[str, Any]) -> tuple[str, str]:
    parsed = urllib.parse.urlsplit(found["url"] or "")
    host = (parsed.hostname or "").removeprefix("www.")
    return host, parsed.path.rstrip("/") or "/"


def match_query(found: dict[str, Any]) -> str:
    host, path = page(found)
    at = found["at"]
    return f"""SELECT properties.$session_id, min(timestamp), any(properties.$geoip_city_name),
                  any(person_id), any(properties.$ip), any(properties.$device_type),
                  any(properties.$os), any(properties.$browser), any(properties.$screen_width),
                  any(properties.$screen_height)
            FROM events
            WHERE event = '$pageview'
              AND timestamp >= {_ts(at + timedelta(seconds=WINDOW[0]))}
              AND timestamp < {_ts(at + timedelta(seconds=WINDOW[1]))}
              AND (properties.$pathname = {_q(path)} OR properties.$pathname = {_q(path + "/")})
              AND coalesce(properties.$host, domain(properties.$current_url))
                  IN ({_q(host)}, {_q("www." + host)})
              AND properties.$session_id IS NOT NULL
            GROUP BY properties.$session_id
            ORDER BY min(timestamp)
            LIMIT 20"""


def matched(found: dict[str, Any], rows: list[list[Any]]) -> list[Any] | None:
    """The one session that is theirs: the only one, or the only one from RB2B's city."""

    if len(rows) == 1:
        return rows[0]
    city = (found["city"] or "").strip().lower()
    same = [row for row in rows if city and (row[2] or "").lower() == city]
    return same[0] if len(same) == 1 else None


# What Tin reads of each event, in this order: `stops`, `visit` and `numbers` read rows by
# position, and a person's other sessions are read with the same columns (posthog_visits).
EVENT_COLUMNS = """timestamp, event, properties.$pathname, properties.$prev_pageview_pathname,
                   properties.$prev_pageview_duration, properties.utm_source,
                   properties.utm_medium, properties.utm_campaign, properties.utm_term,
                   properties.$referring_domain, properties.$current_url, properties.title,
                   properties.$prev_pageview_max_scroll_percentage,
                   properties.$geoip_city_name, properties.$geoip_subdivision_1_name,
                   properties.$geoip_country_name, properties.$device_type, properties.$browser,
                   properties.$session_id, person_id, distinct_id"""
# Positions in a row of EVENT_COLUMNS past the twelve the visit always had.
SCROLL, CITY, REGION, COUNTRY, DEVICE, BROWSER, SESSION, PERSON, DISTINCT = range(12, 21)


def session_query(session_id: str) -> str:
    return f"""SELECT {EVENT_COLUMNS}
            FROM events
            WHERE properties.$session_id = {_q(session_id)}
              AND timestamp >= now() - INTERVAL 31 DAY
            ORDER BY timestamp
            LIMIT 500"""


# A recording's activity, from session_replay_events (raw_session_replay_events is refused on
# some connections): active milliseconds, clicks, key presses and mouse activity.
REPLAY_COLUMNS = """session_id, sum(active_milliseconds), sum(click_count), sum(keypress_count),
                   sum(mouse_activity_count)"""


def replay_query(session_id: str) -> str:
    return f"""SELECT {REPLAY_COLUMNS}
            FROM session_replay_events
            WHERE session_id = {_q(session_id)}
            GROUP BY session_id
            LIMIT 1"""


def activity(row: list[Any] | None) -> dict[str, Any]:
    """A replay row as {active_seconds, clicks, keys, mouse}; each None without a recording,
    or where PostHog's answer isn't a number."""

    def count(n: int) -> int | None:
        value = row[n] if row and len(row) > n else None
        if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
            return None
        return int(value)

    active = count(1)
    return {
        "active_seconds": None if active is None else round(active / 1000),
        "clicks": count(2),
        "keys": count(3),
        "mouse": count(4),
    }


def device(session: list[Any]) -> dict[str, Any]:
    """What the matched session ran on, from match_query's row: its address, kind of device
    (Mobile, Desktop, Tablet), system, browser and screen."""

    def at(n: int) -> Any:
        return session[n] if len(session) > n else None

    return {
        "ip": at(4) if isinstance(at(4), str) else None,
        "type": at(5) if isinstance(at(5), str) else None,
        "os": at(6) if isinstance(at(6), str) else None,
        "browser": at(7) if isinstance(at(7), str) else None,
        "screen": (at(8), at(9)),
    }


def _home_network(ip: str | None) -> str | None:
    """The IPv6 /64 an address is on, as a LIKE pattern: one home or one phone's line. IPv4
    addresses are shared by whole offices and carriers, so they never stand for a device."""

    if not ip or ":" not in ip:
        return None
    parts = ip.split(":")
    if "" in parts[:4] or len(parts) < 5:
        return None
    if not all(re.fullmatch(r"[0-9a-fA-F]{1,4}", part) for part in parts[:4]):
        return None
    return ":".join(parts[:4]) + ":%"


def others_query(person_id: str, session_id: str, on: dict[str, Any] | None = None) -> str:
    """The visitor's other visits in 90 days: under the same PostHog person, and, where the
    visit came over IPv6, from the same device on the same network under another cookie (a
    cleared browser, another of the site's hosts). The same device is the same system, browser
    and screen size; another person's device in the same home rarely matches all three."""

    same = f"person_id = {_q(person_id)}"
    on = on or {}
    network = _home_network(on.get("ip"))
    width, height = on.get("screen") or (None, None)
    if network and on.get("os") and on.get("browser") and _number(width) and _number(height):
        same = f"""({same} OR (properties.$ip LIKE {_q(network)}
                     AND properties.$os = {_q(on["os"])}
                     AND properties.$browser = {_q(on["browser"])}
                     AND properties.$screen_width = {_number(width)}
                     AND properties.$screen_height = {_number(height)}))"""
    return f"""SELECT properties.$session_id, min(timestamp), max(timestamp),
                   groupArrayIf(properties.$pathname, event = '$pageview')
            FROM events
            WHERE {same}
              AND properties.$session_id IS NOT NULL
              AND properties.$session_id != {_q(session_id)}
              AND timestamp >= now() - INTERVAL 90 DAY
            GROUP BY properties.$session_id
            HAVING countIf(event = '$pageview') > 0
            ORDER BY min(timestamp) DESC
            LIMIT {OTHERS_READ}"""


# Other visits read for the line: more than anyone's real return visits, fewer than a bot's.
OTHERS_READ = 200


def _number(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return int(value) if value > 0 else None


def active_query(session_ids: list[str]) -> str:
    """Each of these visits' recorded activity (REPLAY_COLUMNS)."""

    ids = ", ".join(_q(session_id) for session_id in session_ids)
    return f"""SELECT {REPLAY_COLUMNS}
            FROM session_replay_events
            WHERE session_id IN ({ids})
            GROUP BY session_id
            LIMIT {OTHERS_READ}"""


def first_touch_query(person_id: str) -> str:
    return f"""SELECT properties.$initial_utm_source, properties.$initial_utm_medium,
                   properties.$initial_utm_campaign, properties.$initial_utm_term,
                   properties.$initial_referring_domain, properties.$initial_current_url,
                   properties.$initial_gclid
            FROM persons WHERE id = {_q(person_id)} LIMIT 1"""


# Click IDs ad platforms add to the landing URL (fbclid is left out: Facebook adds it to organic
# shares too).
AD_CLICK_IDS = {
    "gclid": "Google Ads",
    "gbraid": "Google Ads",
    "wbraid": "Google Ads",
    "gad_source": "Google Ads",
    "msclkid": "Microsoft Ads",
    "li_fat_id": "LinkedIn Ads",
    "ttclid": "TikTok Ads",
    "twclid": "X Ads",
    "rdt_cid": "Reddit Ads",
}
PAID_MEDIUMS = {
    "cpc",
    "ppc",
    "paid",
    "paidsearch",
    "paid_search",
    "paid-search",
    "paid_social",
    "paidsocial",
    "paid-social",
    "display",
    "cpm",
    "banner",
    "retargeting",
    "ads",
    "ad",
}
SEARCH = {
    "google": "Google",
    "bing": "Bing",
    "duckduckgo": "DuckDuckGo",
    "yahoo": "Yahoo",
    "ecosia": "Ecosia",
    "search.brave": "Brave",
    "yandex": "Yandex",
    "baidu": "Baidu",
    "startpage": "Startpage",
    "kagi": "Kagi",
    "naver": "Naver",
    "googlequicksearchbox": "Google",
}
AI = {
    "chatgpt.com": "ChatGPT",
    "chat.openai.com": "ChatGPT",
    "perplexity.ai": "Perplexity",
    "claude.ai": "Claude",
    "gemini.google.com": "Gemini",
    "copilot.microsoft.com": "Copilot",
    "chat.deepseek.com": "DeepSeek",
    "grok.com": "Grok",
    "you.com": "You.com",
    "phind.com": "Phind",
}
SOCIAL = {
    "linkedin": "LinkedIn",
    "lnkd.in": "LinkedIn",
    "t.co": "X",
    "x.com": "X",
    "twitter": "X",
    "facebook": "Facebook",
    "fb.com": "Facebook",
    "instagram": "Instagram",
    "reddit": "Reddit",
    "news.ycombinator.com": "Hacker News",
    "youtube": "YouTube",
    "threads.net": "Threads",
    "bsky": "Bluesky",
    "tiktok": "TikTok",
    "slack.com": "Slack",
    "discord": "Discord",
}
# Referrers that are ad clicks themselves: Google's search partner network and ad redirects.
AD_REFERRERS = {
    "syndicatedsearch.goog": "Google Ads, search partners",
    "googleadservices.com": "Google Ads",
    "doubleclick.net": "Google Ads",
    "googlesyndication.com": "Google Ads, display",
}
LABEL = {
    "ad": "Ad",
    "organic": "Organic search",
    "ai": "AI assistant",
    "social": "Social",
    "referral": "Referral",
    "direct": "Direct",
}


def _known(host: str, table: dict[str, str]) -> str | None:
    for key, name in table.items():
        if key in host:
            return name
    return None


def channel(source, medium, campaign, term, referrer, url, gclid=None) -> dict[str, str]:
    """How a visit arrived: {kind, label, detail}; kind is ad, organic, ai, social, referral or
    direct."""

    source, medium = str(source or "").strip(), str(medium or "").strip().lower()
    host = str(referrer or "").lower().removeprefix("www.")
    host = "" if host in ("$direct", "none") else host
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(str(url or "")).query)
    clicked = next((name for key, name in AD_CLICK_IDS.items() if query.get(key)), None)
    if gclid and not clicked:
        clicked = "Google Ads"
    if not clicked and host:
        clicked = _known(host, AD_REFERRERS)
    if medium in PAID_MEDIUMS or clicked:
        platform = clicked or (f"{source.capitalize()} Ads" if source else "Paid")
        if source.lower() in ("google", "adwords") and not clicked:
            platform = "Google Ads"
        detail = f"keyword “{term}”" if term else (f"campaign {campaign}" if campaign else "")
        return {"kind": "ad", "label": platform, "detail": detail}
    ai = _known(host, AI) or (_known(source.lower(), AI) if source else None)
    if ai or source.lower() in ("chatgpt.com", "chatgpt", "perplexity", "claude"):
        return {"kind": "ai", "label": ai or source, "detail": ""}
    if host and _known(host, SEARCH):
        return {"kind": "organic", "label": _known(host, SEARCH) + " search", "detail": ""}
    if medium == "organic" and source:
        return {"kind": "organic", "label": source.capitalize() + " search", "detail": ""}
    social = _known(host, SOCIAL) or (_known(source.lower(), SOCIAL) if source else None)
    if social or medium in ("social", "social_media", "social-media"):
        return {"kind": "social", "label": social or source, "detail": ""}
    if source or host:
        detail = f"/ {medium}" if source and medium else ""
        return {"kind": "referral", "label": source or host, "detail": detail}
    return {"kind": "direct", "label": "no referrer", "detail": ""}


def said(how: dict[str, str]) -> str:
    """'Ad: Google Ads, keyword “x”', 'Organic search: Google', 'Direct'."""

    if how["kind"] == "direct":
        return "Direct"
    label = how["label"].removesuffix(" search") if how["kind"] == "organic" else how["label"]
    return f"{LABEL[how['kind']]}: {label}" + (f", {how['detail']}" if how["detail"] else "")


def _duration(seconds: float) -> str:
    seconds = int(round(seconds))
    return f"{seconds // 60}m {seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"


def _time(value: Any) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def visit(
    found: dict[str, Any],
    info: dict[str, Any],
    replay_base: str,
    *,
    by: str = "identified by RB2B",
) -> dict[str, Any]:
    """The visit as People keeps it, from the session's events: summary, where they stopped,
    how they arrived, how they first arrived, a replay link and its numbers. `by` ends the
    summary; a visit read from PostHog alone has none."""

    events = info["events"]
    if not events:
        return unmatched(found, 1)
    views = [e for e in events if e[1] == "$pageview"]
    first = views[0] if views else events[0]
    pages: list[str] = []
    # The page's title, as the browser showed it, where PostHog kept one (the 12th column).
    titles: dict[str, str] = {}
    for event in views:
        if not pages or pages[-1] != event[2]:
            pages.append(event[2] or "/")
        title = event[11] if len(event) > 11 else None
        if isinstance(title, str) and title.strip() and (event[2] or "/") not in titles:
            titles[event[2] or "/"] = " ".join(title.split())[:200]
    how = channel(*first[5:11])
    trail = " → ".join(pages[:4]) + (" …" if len(pages) > 4 else "")
    bits = [f"{len(pages)} page{'s' if len(pages) != 1 else ''}"]
    # Time they were active in the recording, not first to last event: a tab left open, or
    # picked up hours later, would count its idle time. No recording, no time.
    recorded = activity(info.get("replay"))
    if recorded["active_seconds"] is None and info.get("active_ms"):
        recorded["active_seconds"] = round(info["active_ms"] / 1000)
    active = recorded["active_seconds"] or 0
    if active >= 1:
        bits.append(f"{_duration(active)} active")
    first_touch = info.get("first_touch")
    if first_touch and first_touch["kind"] != how["kind"]:
        bits.append(f"first came via {said(first_touch)}")
    parts = [f"{said(how)} · read {trail} ({', '.join(bits)})"]
    again = others_line(info.get("others") or [], info.get("device_type"))
    if again:
        parts.append(again)
    read = stops(events, found["url"])
    return {
        "summary": " · ".join([*parts, *([by] if by else [])])[:500],
        "stopped_at": pages[-1] if pages else page(found)[1],
        "replay_url": replay_base + info["session_id"] if active else "",
        # The PostHog session the visit was: a later read of the same session is this visit.
        "session_id": info["session_id"],
        "channel": how,
        "first_touch": first_touch,
        # Every page of the visit, in order, for the alert's meaningful-page check and line.
        "pages": list(dict.fromkeys(pages))[:PAGES_KEPT],
        "titles": {page: titles[page] for page in list(titles)[:PAGES_KEPT]},
        # Each page in the order they read it, with its address and seconds on it, for People.
        "stops": read,
        # The visit's numbers, for engagement: time open and active, activity in the
        # recording, where they were and on what.
        **numbers(events, read, recorded),
    }


def _said(events: list[list[Any]], column: int) -> str | None:
    """The first value an event of the session gave for a column (its city, its browser)."""

    for event in events:
        value = event[column] if len(event) > column else None
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())[:100]
    return None


def numbers(
    events: list[list[Any]], read: list[dict[str, Any]], recorded: dict[str, Any]
) -> dict[str, Any]:
    """What a visit's `visited` event keeps as numbers: `open_seconds` (the time its pages
    were open), the recording's `active_seconds`, `clicks`, `keys` and `mouse` (None with no
    recording), and `city`, `region`, `country`, `device` and `browser` where PostHog had
    them."""

    return {
        "open_seconds": sum(stop["seconds"] or 0 for stop in read),
        **recorded,
        "city": _said(events, CITY),
        "region": _said(events, REGION),
        "country": _said(events, COUNTRY),
        "device": _said(events, DEVICE),
        "browser": _said(events, BROWSER),
    }


NUMBERS = (
    "open_seconds",
    "active_seconds",
    "clicks",
    "keys",
    "mouse",
    "city",
    "region",
    "country",
    "device",
    "browser",
)
DEVICE_WORDS = {"mobile": "phone", "tablet": "tablet", "desktop": "computer"}


def others_line(others: list[dict[str, Any]], device_type: Any = None) -> str:
    """Their other visits as what they were: how many, from which device, the pages they
    opened most and the time they were active, e.g. "8 other visits in 90 days from the same
    phone: / ×8, /customers/ (1m 04s active in all)". Empty when there were none."""

    if not others:
        return ""
    n = len(others)
    word = DEVICE_WORDS.get(str(device_type or "").lower(), "device")
    counts: dict[str, int] = {}
    for other in others:
        for path in dict.fromkeys(other.get("pages") or []):
            counts[path or "/"] = counts.get(path or "/", 0) + 1
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    shown = [f"{path} ×{times}" if times > 1 else path for path, times in ranked[:3]]
    line = f"{n} other visit{'s' if n != 1 else ''} in 90 days from the same {word}"
    if shown:
        line += ": " + ", ".join(shown) + (" …" if len(ranked) > 3 else "")
    recorded = [o["active_seconds"] for o in others if o.get("active_seconds") is not None]
    if recorded:
        total = _duration(sum(recorded))
        line += (
            f" ({total} active in all)"
            if len(recorded) == n
            else f" ({total} active in the {len(recorded)} recorded)"
        )
    return line


def others_from(rows: list[list[Any]], active: dict[str, float]) -> list[dict[str, Any]]:
    """others_query's rows, newest first, with each visit's active seconds where it has a
    recording."""

    found = []
    for row in rows:
        session_id = row[0] if row else None
        if not isinstance(session_id, str):
            continue
        pages = row[3] if len(row) > 3 and isinstance(row[3], list) else []
        found.append(
            {
                "session_id": session_id,
                "at": str(row[1]) if len(row) > 1 else "",
                "pages": [p if isinstance(p, str) and p else "/" for p in pages],
                "active_seconds": active.get(session_id),
            }
        )
    return found


# Pages of a visit kept on its event: far more than a visit reads.
PAGES_KEPT = 30


def page_url(current: Any, path: str, landing: str | None) -> str:
    """The page's address without its query or fragment (ad tags, click IDs): the browser's
    own address where PostHog kept one, else the path on the landing page's site."""

    for address, use_path in ((current, False), (landing, True)):
        if not isinstance(address, str):
            continue
        parsed = urllib.parse.urlsplit(address.strip())
        if parsed.scheme in ("http", "https") and parsed.hostname:
            return urllib.parse.urlunsplit(
                (parsed.scheme, parsed.netloc, path if use_path else parsed.path or "/", "", "")
            )[:500]
    return ""


def stops(events: list[list[Any]], landing: str | None) -> list[dict[str, Any]]:
    """Each page of the session as they read it: path, address, seconds on the page and how
    far down they scrolled (`scroll`, a percentage, only where PostHog measured it).

    PostHog's own measure comes first: the next page view, or the page leave, carries how long
    the page before it was in view ($prev_pageview_duration). Without it, the time to the next
    page view; for the last page, to the session's last event. A reload or a repeat view of the
    same page in a row adds to one stop. None when nothing measured the page."""

    views = [n for n, event in enumerate(events) if event[1] == "$pageview"]
    found: list[dict[str, Any]] = []
    for at, n in enumerate(views):
        event = events[n]
        path = event[2] or "/"
        following = views[at + 1] if at + 1 < len(views) else None
        upto = following + 1 if following is not None else len(events)
        seconds: float | None = None
        scroll: int | None = None
        for later in events[n + 1 : upto]:
            if later[1] in ("$pageview", "$pageleave") and (later[3] or "/") == path:
                # The same row that says how long the page was in view says how far it went.
                went = _scroll(later[SCROLL] if len(later) > SCROLL else None)
                if went is not None:
                    scroll = max(went, scroll or 0)
                if isinstance(later[4], int | float) and later[4] >= 0:
                    seconds = float(later[4])
                    break
        if seconds is None:
            end = events[following][0] if following is not None else events[-1][0]
            span = (_time(end) - _time(event[0])).total_seconds()
            seconds = span if span > 0 else None
        if found and found[-1]["path"] == path:
            if seconds is not None:
                found[-1]["seconds"] = (found[-1]["seconds"] or 0) + round(seconds)
            if scroll is not None:
                found[-1]["scroll"] = max(scroll, found[-1].get("scroll") or 0)
            continue
        found.append(
            {
                "path": path[:200],
                "url": page_url(event[10] if len(event) > 10 else None, path, landing),
                "seconds": round(seconds) if seconds is not None else None,
                **({"scroll": scroll} if scroll is not None else {}),
            }
        )
    return found[:PAGES_KEPT]


def _scroll(value: Any) -> int | None:
    """PostHog's furthest scroll on a page as a percentage. It sends a fraction of the page
    (0 to 1); a value above 1 is read as already a percentage."""

    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        return None
    return min(100, round(value * 100 if value <= 1 else value))


def unmatched(found: dict[str, Any], sessions: int, *, why: str | None = None) -> dict[str, Any]:
    """No PostHog session to read: the landing URL RB2B saw can still carry ad tags."""

    path = page(found)[1]
    how = channel(None, None, None, None, found["referrer"], found["url"])
    lead_in = f"{said(how)} · " if how["kind"] != "direct" else ""
    why = why or (
        "no matching visit in PostHog"
        if not sessions
        else f"{sessions} PostHog visits that minute, none clearly theirs"
    )
    return {
        "summary": f"{lead_in}On {path} ({why}) · identified by RB2B"[:500],
        "stopped_at": path,
        "replay_url": "",
        "channel": how
        if how["kind"] != "direct"
        else {"kind": "unknown", "label": "", "detail": ""},
        "first_touch": None,
        "pages": [path],
        "titles": {},
        "stops": [{"path": path, "url": page_url(found["url"], path, None), "seconds": None}],
    }


def web_values(the_visit: dict[str, Any]) -> list[records.Value]:
    """The person's "On the site" fields from their latest visit."""

    values = [
        records.Value("web_tier", "lead", the_visit["stopped_at"]),
        records.Value("web_summary", the_visit["summary"]),
    ]
    how = the_visit["channel"]
    if how["kind"] in records.WEB_SOURCES:
        label = how["label"].removesuffix(" search") if how["kind"] == "organic" else how["label"]
        reason = (
            ""
            if how["kind"] == "direct"
            else label + (f", {how['detail']}" if how["detail"] else "")
        )
        values.append(records.Value("web_source", how["kind"], reason))
    return values


# The list in project Files.


def rating_line(fields: dict[str, Any]) -> str:
    from tin_lite.people_icp import RATINGS

    fit = (fields.get("icp_fit") or {}).get("number")
    intent = (fields.get("intent") or {}).get("text")
    if fit is None:
        return "not rated"
    label = f"{int(fit)} · {RATINGS.get(int(fit), '')}"
    return f"{label}, {intent}" if intent else label


def report(people: list[dict[str, Any]], *, now: datetime) -> str:
    def field(person, key, part="text"):
        return (person["fields"].get(key) or {}).get(part)

    lines = [
        "# Visitors RB2B identified",
        "",
        f"Updated {now.astimezone(UTC):%-d %b %Y, %H:%M} UTC. The {LISTED} most recent "
        "visitors RB2B named on your site, newest first, with how they rate against "
        "`strategy/ICP.md`. Every visitor is in People too.",
        "",
    ]
    if not people:
        lines.append("Nobody yet.")
    for person in people:
        name = field(person, "name") or "Someone"
        link = person.get("profile_url")
        who = f"[{name}]({link})" if link else name
        lines += [
            f"## {who}",
            "",
            f"- {field(person, 'headline') or 'No headline'}",
            f"- {rating_line(person['fields'])}: {field(person, 'icp_fit', 'reason') or ''}".rstrip(
                ": "
            ),
            f"- {field(person, 'web_summary') or 'No visit details yet'}",
            "",
        ]
    return "\n".join(lines).rstrip() + "\n"


def summary(person: dict[str, Any] | None, outcome: str, company: dict | None = None) -> str:
    """The run's one line: who visited and how they rate, or why there's no one to rate."""

    if outcome == "company":
        from tin_lite.people_icp import RATINGS

        name = (company or {}).get("name") or "the visitor's company"
        if not (company or {}).get("judged"):
            return f"RB2B named only {name}; Tin didn't judge it."[:500]
        fit = company.get("fit")
        rated = f"{fit} · {RATINGS[fit]}" if fit in RATINGS else "can't tell"
        if not company.get("worth"):
            return f"RB2B named only {name}: not worth chasing ({rated})."[:500]
        people = len(company.get("people") or [])
        found = f"{people} {'person' if people == 1 else 'people'} to contact there"
        if company.get("not_looked") == "daily_limit":
            found = "the people search was skipped for today's limit"
        return f"RB2B named only {name}: worth chasing ({rated}); {found}."[:500]
    if outcome == "forgotten":
        return "RB2B named someone you asked Tin to forget, so Tin left them out."
    if outcome == "no_profile":
        return "RB2B's visitor had no LinkedIn profile Tin could read, so Tin left them out."
    if person is None:
        return "Tin read a visitor RB2B identified."
    fields = person["fields"]
    name = (fields.get("name") or {}).get("text") or "A visitor"
    headline = (fields.get("headline") or {}).get("text")
    who = f"{name}, {headline}" if headline else name
    return f"{who}: {rating_line(fields)}."[:500]
