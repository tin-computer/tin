"""A client's private X List, read through Tin's own X account's web session.

Every client List is owned by the reader account in x_web.py (@tincomputer in production,
`TIN_LITE_X_WEB_AUTH_TOKEN` / `TIN_LITE_X_WEB_CT0`). The List is the one an operator pinned
for the client (`intel_projects.x_list_id`, `tin-lite intel-x-list`), copied onto each run at
prepare; a client's member can't name another. Before any page, the List's owner is checked:
only a List the reader account owns is read, whatever ID was pinned. Pages come newest first,
about a hundred posts each, until the timeline reaches back past the window or X has no more;
X_MAX_PAGES is a runaway guard.

The web session reads for nothing, so nothing is reserved, receipted or charged, and a retried
fetch simply reads the List again (items are upserted by URL). Until 2026-12 the List was read
through X's paid API, page by page under the client run's receipts; runs pinned then keep
their records, and the reasons only those runs could record are kept in OLD_REASONS for
docs and readers.

What X does decides the rest of the day's X, never the day: a session X ended, a rate window
spent, an answer in a shape the reader doesn't know, each stops the read with a named reason
and keeps the pages already read.

Reposts are kept unless the saved workflow drops them (`x_keep_retweets`, on by default since
2026-12-03). Through the paid API they arrived truncated and one in 113 was worth reading; the
web session gives the whole post, and on Databasin's 12-03 day 53 of 62 reposts brought in
accounts outside the List, about one in twelve relevant. A repost is dated and windowed by when
it was reposted (`reposted_at`), with the original's date in its text. A quote post keeps the
quoted text. Links come from the post's `urls`.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from tin_lite.intel_fetch.items import Item, Window, iso, parse_iso
from tin_lite.x_web import XWebError

logger = logging.getLogger(__name__)

X_MAX_PAGES = 40
SOURCE_ID = "x-list"

# Each reason's sentence lands in the client's sources.json and the analyst's `intel status`,
# both of which founders can read: plain words only, never Tin's plumbing (the reader account,
# sessions, operator setup). Operators read the `reason` code next to it, and
# docs/daily-intelligence.md says what each code means.
_UNAVAILABLE = "Skipped: X posts weren't available today."
REASONS = {
    "x_session": _UNAVAILABLE,
    "x_changed": _UNAVAILABLE,
    "x_unavailable": (
        "Stopped early: X didn't answer for the rest of the posts; the posts before that are kept."
    ),
    "x_rate_limited": (
        "Stopped early: X limited how many posts could be read today; the posts before that "
        "are kept."
    ),
    "x_list_unavailable": _UNAVAILABLE,
    "x_list_no_members": (
        "Failed: the X List for this brief has no accounts in it, so there were no posts to read."
    ),
    "x_list_no_posts": "Failed: X returned no posts at all for this brief's X List today.",
    "x_list_not_owned": _UNAVAILABLE,
    "x_list_not_enrolled": _UNAVAILABLE,
    "x_no_list": "Skipped: no X List is set up for this brief.",
    "x_no_reader": _UNAVAILABLE,
    "x_not_enrolled": _UNAVAILABLE,
}
# Reasons only a run that read X through the paid API could record (before 2026-12).
OLD_REASONS = frozenset(
    {
        "x_member",
        "x_reauthorize",
        "x_not_connected",
        "x_uncertain",
        "x_invalid",
        "x_spending",
        "x_no_host",
    }
)
# What a reader failure means for the List, by XWebError.kind.
KIND_REASONS = {
    "session": "x_session",
    "rate_limited": "x_rate_limited",
    "changed": "x_changed",
    "refused": "x_list_unavailable",
    "unavailable": "x_unavailable",
}


def list_url(list_id: str) -> str:
    return f"https://x.com/i/lists/{list_id}"


def is_retweet(post: dict) -> bool:
    return bool(post.get("reposted_by")) or (post.get("text") or "").startswith("RT @")


def timeline_time(post: dict):
    """When the post reached the List's timeline: a repost's own time, else the post's."""
    return parse_iso(post.get("reposted_at")) or parse_iso(post.get("created_at"))


def to_item(post: dict, list_id: str, fetched_at: str) -> Item | None:
    """One post as a contract item (the prototype's x.py to_item)."""
    author = post.get("author") or {}
    text = post.get("text") or ""
    quoted = post.get("quoted")
    if isinstance(quoted, dict):
        who = (quoted.get("author") or {}).get("username") or (quoted.get("author") or {}).get("id")
        text += f"\n\n[quoting @{who}]: {quoted.get('text') or ''}"
    links = [
        u.get("unwound_url") or u.get("expanded_url")
        for u in post.get("urls") or []
        if isinstance(u, dict) and u.get("expanded_url")
    ]
    if links:
        text += "\n\n[links] " + " ".join(links)
    posted = parse_iso(post.get("created_at"))
    if post.get("reposted_by"):
        by = (post["reposted_by"] or {}).get("username")
        first = f"; first posted {posted.date().isoformat()}" if posted else ""
        text = f"[reposted by @{by}{first}]\n\n{text}" if by else text
    metrics = post.get("public_metrics") or {}
    user = author.get("username")
    url = f"https://x.com/{user}/status/{post['id']}" if user else post.get("url")
    published = timeline_time(post)
    if not url or published is None:
        return None
    return Item(
        source_type="x",
        source="@" + (user or str(author.get("id") or "unknown")),
        source_id=SOURCE_ID,
        source_url=list_url(list_id),
        url=url,
        discussion_url=None,
        publisher_site=None,
        title=None,
        author=author.get("name"),
        published_at=iso(published),
        text=text,
        engagement={
            "likes": metrics.get("like_count"),
            "reposts": metrics.get("repost_count"),
            "replies": metrics.get("reply_count"),
            "quotes": metrics.get("quote_count"),
            "bookmarks": metrics.get("bookmark_count"),
            "impressions": metrics.get("impression_count"),
        },
        fetched_at=fetched_at,
    )


def page_items(
    posts: list[dict], *, list_id: str, window: Window, keep_retweets: bool, fetched_at: str
) -> tuple[list[Item], dict[str, int]]:
    """A page's posts inside the window, retweets dropped unless kept, with counts."""
    counts = {"posts_read": 0, "retweets_dropped": 0, "out_of_window": 0}
    items: list[Item] = []
    for post in posts:
        counts["posts_read"] += 1
        if not keep_retweets and is_retweet(post):
            counts["retweets_dropped"] += 1
            continue
        # A repost is in the window when it was reposted there, whenever the post was made.
        created = timeline_time(post)
        if created is None or not window.since <= created <= window.until:
            counts["out_of_window"] += 1
            continue
        item = to_item(post, list_id, fetched_at)
        if item is not None:
            items.append(item)
    return items, counts


SKIPPED = frozenset(
    {
        "x_session",
        "x_changed",
        "x_list_unavailable",
        "x_list_not_owned",
        "x_list_not_enrolled",
        "x_no_list",
        "x_no_reader",
        "x_not_enrolled",
    }
)


def not_saved() -> dict[str, Any]:
    """The X source's status on a run whose saved brief names no List: skipped, said so, so the
    judge's `intel status` and sources.json show X was not read rather than leave it out."""
    return skipped("x_no_list")


def skipped(reason: str) -> dict[str, Any]:
    """The X source's status when the List isn't read at all, with its named reason."""
    return {
        "id": SOURCE_ID,
        "name": "X List",
        "method": "x_list",
        "status": "skipped",
        "error": REASONS[reason],
        "reason": reason,
        "pages": 0,
        "posts_read": 0,
        "retweets_dropped": 0,
        "items_in_window": 0,
        "est_supplier_usd": 0.0,
    }


async def read_list(
    web,
    *,
    list_id: str,
    window: Window,
    keep_retweets: bool,
    put,
    heartbeat=None,
) -> dict[str, Any]:
    """Read the List for the window through the reader account, once it owns the List;
    `put(items)` stores each page's items as it is read. Returns the X source's status."""
    fetched_at = iso(datetime.now(UTC))
    status: dict[str, Any] = {
        "id": SOURCE_ID,
        "name": "X List",
        "method": "x_list",
        "status": "ok",
        "error": None,
        "reason": None,
        "pages": 0,
        "posts_read": 0,
        "retweets_dropped": 0,
        "items_in_window": 0,
        "est_supplier_usd": 0.0,
    }

    def stop(reason: str) -> dict[str, Any]:
        status["reason"] = reason
        status["error"] = REASONS[reason]
        if not status["pages"]:
            status["status"] = "skipped" if reason in SKIPPED else "failed"
        elif not status["items_in_window"]:
            status["status"] = "empty"
        return status

    def failed(exc: XWebError, where: str) -> dict[str, Any]:
        # Operators read this in the journal; the status carries the code, never X's words.
        logger.warning("intel X List %s: X reader %s (%s)", where, exc.kind, str(exc)[:200])
        return stop(KIND_REASONS.get(exc.kind, "x_unavailable"))

    try:
        account = await web.account()
        info = await web.list_info(list_id)
    except XWebError as exc:
        return failed(exc, "owner check")
    if info is None:
        return stop("x_list_unavailable")
    if info.get("owner_id") != account.get("id"):
        return stop("x_list_not_owned")
    # A List with no members has nothing to read, and the gap is a failure with its reason
    # rather than a quiet day (prod 2026-11-26, two clients' empty Lists).
    if info.get("member_count") == 0:
        return stop("x_list_no_members")
    cursor: str | None = None
    returned_total = 0
    for number in range(1, X_MAX_PAGES + 1):
        if heartbeat is not None:
            heartbeat({"x_page": number})
        try:
            page = await web.list_page(list_id, cursor)
        except XWebError as exc:
            return failed(exc, f"page {number}")
        posts = [p for p in page.get("posts") or [] if isinstance(p, dict)]
        items, counts = page_items(
            posts,
            list_id=list_id,
            window=window,
            keep_retweets=keep_retweets,
            fetched_at=fetched_at,
        )
        await put(items)
        status["pages"] += 1
        status["posts_read"] += counts["posts_read"]
        status["retweets_dropped"] += counts["retweets_dropped"]
        status["items_in_window"] += len(items)
        returned_total += len(posts) + int(page.get("left_out_protected") or 0)
        cursor = page.get("next_token")
        # The timeline's own times, not the posts': a repost keeps its original's date.
        oldest = parse_iso(page.get("oldest_at"))
        if not cursor or not posts or (oldest is not None and oldest < window.since):
            break
    if not returned_total:
        # Not one post, in the window or out: the List is empty or unreadable, not quiet.
        status.update(status="failed", reason="x_list_no_posts", error=REASONS["x_list_no_posts"])
    elif not status["items_in_window"]:
        status["status"] = "empty"
    return status
