"""A person's visits to the site, counted: how often they came, how long they were active, what
they read, and whether a person was there at all.

Code only, from what People already keeps: the person's `visited` events with the numbers
PostHog gave each visit (rb2b.numbers). Visits count for 90 days. A visit that was only their
company's (`rb2b_company`) is not theirs and is left out. Intent (people_intent) decides what
the visits are worth; the lead's pane shows `numbers`.

Nothing here reads or writes. Each visit's numbers are the ones PostHog gave when Tin last read
it, so the pane and the score count the same visits.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Any

WINDOW_DAYS = 90
# Pages that show someone is close to buying: a path, anything under it, or the same word with
# more after a hyphen (/book-a-demo, /contact-us). A project names its own in
# strategy/buying-pages.md (posthog_visits.buying_pages).
BUYING_PATH = "strategy/buying-pages.md"
BUYING_KEPT = 30
BUYING_PAGES = ("/pricing", "/demo", "/contact", "/book", "/signup")
SCROLL_END = 90
# A visitor whose recordings show no mouse or key activity, active for less than this.
BOT_ACTIVE_SECONDS = 10
COMPANY_VISIT = "rb2b_company"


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
    open_seconds, active_seconds, clicks, keys, mouse, pages, measured, new_user}; a page is
    {path, seconds, scroll}. `measured` is whether anything timed the visit, `new_user` whether
    they signed up in it. Two events of one PostHog session are one visit (the fuller one)."""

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
        measured = opened is not None or any(page["seconds"] is not None for page in pages)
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
            "measured": measured or _number(detail.get("active_seconds")) is not None,
            "new_user": detail.get("tier") == "new_user",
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


def _recorded(visit: dict[str, Any]) -> bool:
    return any(visit[key] is not None for key in ("active_seconds", "clicks", "keys", "mouse"))


def measures(
    events: list[dict[str, Any]],
    *,
    now: datetime | None = None,
    buying: tuple[str, ...] | list[str] = BUYING_PAGES,
) -> dict[str, Any]:
    """A person's visits from their events, each {kind, at, detail}.

    Answers `bot` (recordings with no mouse or key activity and hardly any time active: no
    person was there) and `numbers` for the pane: `active_seconds` and `open_seconds` summed
    over their visits, `pages_read` and `pages_read_to_end` (scrolled 90% or more),
    `buying_pages` (the pages they read that are on the project's list), `visits` and
    `last_visit`.
    """

    now = now or datetime.now(UTC)
    seen = visits(events, now=now)
    active = sum(visit["active_seconds"] or 0 for visit in seen)
    pages = [page for visit in seen for page in visit["pages"]]
    read = list(dict.fromkeys(_folder(page["path"]) for page in pages))
    to_end = {_folder(page["path"]) for page in pages if (page["scroll"] or 0) >= SCROLL_END}
    recorded = [visit for visit in seen if _recorded(visit)]
    return {
        "bot": bool(recorded)
        and active < BOT_ACTIVE_SECONDS
        and not any((visit["mouse"] or 0) or (visit["keys"] or 0) for visit in recorded),
        "numbers": {
            "active_seconds": round(active),
            "open_seconds": round(sum(visit["open_seconds"] for visit in seen)),
            "pages_read": len(read),
            "pages_read_to_end": len(to_end),
            "buying_pages": [path for path in read if buying_page(path, buying)],
            "visits": len(seen),
            "last_visit": seen[-1]["at"] if seen else None,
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
