"""Engagement: how much attention a person is paying now, as a number from 0 to 100.

Code only, from what People already keeps: the person's `visited` events with the numbers
PostHog gave each visit (rb2b.numbers) and what they did on LinkedIn. The same events always
give the same number, and each part says what it added:

- active time, up to 40: 10 s 0, 30 s 12, 1 min 22, 2 min 30, 5 min 40, on a log scale between.
  A page left open while they read counts a third of the visit's open time (at most ten
  minutes of it) where that is more than the visit's recorded activity, in a visit whose
  recording shows more than 10 s of activity. A visit with no recording adds no active time;
- separate visits, up to 25: 2 visits 12, 3 or 4 visits 20, 5 or more 25;
- buying pages, up to 20: one 12, two or more, or a contact page, 20;
- depth, up to 10: 75% scroll on any page 5, three pages in one visit 5;
- seen in the last 14 days: 5;
- LinkedIn in the last 30 days, each kind once: replied 30, commented 15, viewed a member's
  profile 10, reacted 5.

Visits count for 90 days. The total stops at 100, and at 5 for a visitor whose recordings show
no mouse or key activity and under 10 s of activity. A visit that was only their company's
(`rb2b_company`) is not theirs and counts for nothing.

Nothing here reads or writes: `engagement` takes events and answers, so the list, the pane and
the stored `engagement` field (posthog_visits.score) can't disagree.

Each visit's numbers are the ones PostHog gave when Tin last read it, so the pane's four
numbers (`numbers` in the answer) are sums over the same visits the score counts.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Any

WINDOW_DAYS = 90
RECENT_DAYS = 14
LINKEDIN_DAYS = 30
# Pages that show someone is close to buying: a path, anything under it, or the same word with
# more after a hyphen (/book-a-demo, /contact-us). A project names its own in
# strategy/buying-pages.md (posthog_visits.buying_pages).
BUYING_PATH = "strategy/buying-pages.md"
BUYING_KEPT = 30
BUYING_PAGES = ("/pricing", "/demo", "/contact", "/book", "/signup")
# Active seconds → points, joined on a log scale.
ACTIVE_POINTS = ((10, 0), (30, 12), (60, 22), (120, 30), (300, 40))
# Open time counted per visit, and the share of it that counts as reading.
OPEN_SECONDS_COUNTED = 600
OPEN_SHARE = 1 / 3
LINKEDIN_POINTS = {"replied": 30, "commented": 15, "viewed": 10, "reacted": 5}
SCROLL_DEEP = 75
SCROLL_END = 90
BOT_CAP = 5
BOT_ACTIVE_SECONDS = 10
ENGAGED = 25
COMPANY_VISIT = "rb2b_company"
PART_NAMES = ("active", "visits", "buying", "depth", "recent", "linkedin")


def _at(value: Any) -> datetime | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def _folder(path: str) -> str:
    return (path.split("?")[0].split("#")[0].rstrip("/") or "/").lower()


def buying_page(path: Any, pages: tuple[str, ...] | list[str] = BUYING_PAGES) -> str | None:
    """The entry of the project's list this page falls under, or None."""

    if not isinstance(path, str) or not path.startswith("/"):
        return None
    folder = _folder(path)
    for entry in pages:
        root = _folder(entry)
        if root == "/":
            continue
        if folder == root or folder.startswith(root + "/") or folder.startswith(root + "-"):
            return entry
    return None


def visits(events: list[dict[str, Any]], *, now: datetime) -> list[dict[str, Any]]:
    """The person's own visits in the last 90 days, oldest first, each {at, session_id,
    open_seconds, active_seconds, clicks, keys, mouse, pages}; a page is {path, seconds,
    scroll}. Two events of one PostHog session are one visit (the fuller one)."""

    since = now - timedelta(days=WINDOW_DAYS)
    found: list[dict[str, Any]] = []
    sessions: dict[str, int] = {}
    for event in events:
        detail = event.get("detail")
        at = _at(event.get("at"))
        if event.get("kind") != "visited" or not isinstance(detail, dict) or at is None:
            continue
        if detail.get("source") == COMPANY_VISIT or not since <= at <= now + timedelta(days=1):
            continue
        stops = detail.get("stops") if isinstance(detail.get("stops"), list) else []
        pages = [
            {
                "path": stop["path"],
                "seconds": _number(stop.get("seconds")),
                "scroll": _number(stop.get("scroll")),
            }
            for stop in stops
            if isinstance(stop, dict) and isinstance(stop.get("path"), str)
        ]
        if not pages:
            # A visit kept before stops, or one RB2B named alone: its paths, unmeasured.
            paths = detail.get("pages") if isinstance(detail.get("pages"), list) else []
            paths = paths or [detail.get("stopped_at")]
            pages = [
                {"path": path, "seconds": None, "scroll": None}
                for path in paths
                if isinstance(path, str) and path.startswith("/")
            ]
        opened = _number(detail.get("open_seconds"))
        if opened is None:
            opened = sum(page["seconds"] or 0 for page in pages)
        session = detail.get("session_id") if isinstance(detail.get("session_id"), str) else ""
        visit = {
            "at": at,
            "session_id": session,
            "open_seconds": opened,
            "active_seconds": _number(detail.get("active_seconds")),
            "clicks": _number(detail.get("clicks")),
            "keys": _number(detail.get("keys")),
            "mouse": _number(detail.get("mouse")),
            "pages": pages,
        }
        if session and session in sessions:
            kept = found[sessions[session]]
            if (visit["active_seconds"] or 0, visit["open_seconds"]) > (
                kept["active_seconds"] or 0,
                kept["open_seconds"],
            ):
                found[sessions[session]] = {**visit, "at": min(at, kept["at"])}
            continue
        if session:
            sessions[session] = len(found)
        found.append(visit)
    return sorted(found, key=lambda visit: visit["at"])


def active_points(seconds: float) -> int:
    """Points for this much active time, on a log scale between the marks."""

    if seconds <= ACTIVE_POINTS[0][0]:
        return 0
    for (low, low_points), (high, high_points) in zip(
        ACTIVE_POINTS, ACTIVE_POINTS[1:], strict=False
    ):
        if seconds <= high:
            share = math.log(seconds / low) / math.log(high / low)
            return round(low_points + (high_points - low_points) * share)
    return ACTIVE_POINTS[-1][1]


def _recorded(visit: dict[str, Any]) -> bool:
    return any(visit[key] is not None for key in ("active_seconds", "clicks", "keys", "mouse"))


def engagement(
    events: list[dict[str, Any]],
    *,
    now: datetime | None = None,
    buying: tuple[str, ...] | list[str] = BUYING_PAGES,
) -> dict[str, Any]:
    """A person's engagement from their events, each {kind, at, detail}.

    Answers `score` (0 to 100), `parts` (active, visits, buying, depth, recent, linkedin),
    `reason` ("active 20 · visits 25 · buying 0 · depth 0 · recent 5"), `bot` (the score was
    capped), `engaged` (25 or more) and `numbers` for the pane: `active_seconds` and
    `open_seconds` summed over their visits, `pages_read` and `pages_read_to_end` (scrolled
    90% or more), `buying_pages` (the pages they read that are on the project's list),
    `visits` and `last_visit`.
    """

    now = now or datetime.now(UTC)
    seen = visits(events, now=now)
    active = sum(visit["active_seconds"] or 0 for visit in seen)
    opened = sum(visit["open_seconds"] for visit in seen)
    # Reading a page moves nothing: where a visit's pages were open longer than its recording
    # shows activity, a third of that open time is the visit's.
    counted = sum(
        max(
            visit["active_seconds"] or 0,
            min(visit["open_seconds"], OPEN_SECONDS_COUNTED) * OPEN_SHARE,
        )
        if (visit["active_seconds"] or 0) > BOT_ACTIVE_SECONDS
        else visit["active_seconds"] or 0
        for visit in seen
    )
    pages = [page for visit in seen for page in visit["pages"]]
    read = list(dict.fromkeys(_folder(page["path"]) for page in pages))
    to_end = {_folder(page["path"]) for page in pages if (page["scroll"] or 0) >= SCROLL_END}
    bought = [path for path in read if buying_page(path, buying)]
    contact = any(
        "contact" in path or "contact" in (buying_page(path, buying) or "").lower()
        for path in bought
    )
    count = len(seen)
    last = seen[-1]["at"] if seen else None
    did: dict[str, datetime] = {}
    for event in events:
        at = _at(event.get("at"))
        kind = event.get("kind")
        if kind in LINKEDIN_POINTS and at and now - timedelta(days=LINKEDIN_DAYS) <= at:
            did[kind] = max(at, did.get(kind, at))
    parts = {
        "active": active_points(counted),
        "visits": 25 if count >= 5 else 20 if count >= 3 else 12 if count == 2 else 0,
        "buying": 20 if len(bought) >= 2 or contact else 12 if bought else 0,
        "depth": (5 if any((page["scroll"] or 0) >= SCROLL_DEEP for page in pages) else 0)
        + (5 if any(len({_folder(p["path"]) for p in v["pages"]}) >= 3 for v in seen) else 0),
        "recent": 5 if last and now - last <= timedelta(days=RECENT_DAYS) else 0,
        "linkedin": sum(LINKEDIN_POINTS[kind] for kind in did),
    }
    score = min(100, sum(parts.values()))
    recorded = [visit for visit in seen if _recorded(visit)]
    bot = (
        bool(recorded)
        and active < BOT_ACTIVE_SECONDS
        and not any((visit["mouse"] or 0) or (visit["keys"] or 0) for visit in recorded)
    )
    if bot:
        score = min(score, BOT_CAP)
    shown = [f"{name} {parts[name]}" for name in PART_NAMES if name != "linkedin"]
    if parts["linkedin"]:
        shown.append(f"linkedin {parts['linkedin']}")
    if bot:
        shown.append(f"capped at {BOT_CAP}: no mouse or key activity")
    return {
        "score": score,
        "parts": parts,
        "reason": " · ".join(shown),
        "bot": bot,
        "engaged": score >= ENGAGED,
        "numbers": {
            "active_seconds": round(active),
            "open_seconds": round(opened),
            "pages_read": len(read),
            "pages_read_to_end": len(to_end),
            "buying_pages": bought,
            "visits": count,
            "last_visit": last,
        },
    }


def buying_pages(text: str | None) -> tuple[str, ...]:
    """A project's own buying pages from its file: every path the file names, one a line
    ("- /pricing", "`/book-a-call`: the calendar"). The defaults when the file names none."""

    found: list[str] = []
    for line in (text or "").splitlines():
        for word in line.replace("`", " ").replace(",", " ").split():
            word = word.strip("*_:;.()[]\"'")
            if word.startswith("/") and len(word) > 1 and "//" not in word and len(word) <= 200:
                found.append(_folder(word))
                break
    return tuple(dict.fromkeys(found))[:BUYING_KEPT] or BUYING_PAGES
