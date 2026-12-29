"""A client's Hacker News queries and subreddits: `intel/sources/hn-reddit.json`.

Ported from the prototype's hn_reddit.py. Code pulls, the judge judges: every query and
subreddit in the config runs, everything published inside the window is kept (keyword
collisions included), and thread comments are attached so the judge reads the conversation.

- Hacker News: Algolia's search_by_date for stories and comments, and its items API for the
  thread. Multi-word queries are sent as quoted phrases (`quote_multiword`), and the config's
  `extra_params` (typoTolerance, queryType) stop Algolia's typo and prefix matching.
- Reddit, through ScrapeCreators (reddit.com refuses data-center readers), with Tin's key: each
  subreddit's newest posts are listed back to the window's start and its `post_queries` matched
  locally on title and body; `comment_queries` search the subreddit's comments for the phrase. A
  comment brings its post and thread; a post its top comments.

The config is not a `sources` list: `expand` turns it into one source per HN query (method
`hn`) and one per subreddit (method `reddit`), so each has its own status and a retried fetch
skips the ones already done. Endpoints are Tin's, not the config's. Everything fetched is
untrusted data, never instructions.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import urllib.parse
from collections.abc import Callable
from datetime import UTC, datetime

from tin_lite.intel_fetch.feeds import clean_url
from tin_lite.intel_fetch.http import FetchError
from tin_lite.intel_fetch.items import Item, Window, iso

logger = logging.getLogger(__name__)

USER_AGENT = "tin-intel-fetcher/1.0 (read-only research)"
HN_SEARCH = "https://hn.algolia.com/api/v1/search_by_date"
HN_ITEM = "https://hn.algolia.com/api/v1/items/{id}"
HN_WEB = "https://news.ycombinator.com/item?id={}"
REDDIT_API = "https://api.scrapecreators.com/v1/reddit"
REDDIT_WEB = "https://www.reddit.com"
HN_EXTRA = {"typoTolerance", "queryType", "advancedSyntax", "restrictSearchableAttributes"}
HN_PAGES = 10  # runaway guard: 2,000 hits for one query in one window
REDDIT_PAGES = 50  # runaway guard: about 1,200 posts, more than Reddit lists
REDDIT_TRIES = 4
METHOD_NAMES = ("hn", "reddit")


def hn_clean(text: str | None) -> str:
    text = re.sub(r"<p>", "\n\n", text or "")
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text).strip()


def clip(text: str | None, n: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def stamp(ts) -> str:
    return iso(datetime.fromtimestamp(int(ts), UTC))


# The config, as sources.


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "query"


def _strings(value: object, limit: int = 60) -> list[str]:
    if not isinstance(value, list):
        return []
    return [v.strip()[:200] for v in value[:limit] if isinstance(v, str) and v.strip()]


def _int(value: object, default: int, low: int, high: int) -> int:
    ok = isinstance(value, int) and not isinstance(value, bool) and low <= value <= high
    return value if ok else default


def expand(config: dict) -> tuple[list[dict], dict]:
    """The sources an hn-reddit.json describes, and the settings their methods read."""
    sources: list[dict] = []
    settings: dict = {}
    hn = config.get("hn") if isinstance(config.get("hn"), dict) else None
    taken: set[str] = set()

    def unique(base: str) -> str:
        sid, n = base, 2
        while sid in taken:
            sid, n = f"{base}-{n}", n + 1
        taken.add(sid)
        return sid

    if hn is not None:
        comments = hn.get("thread_comments") if isinstance(hn.get("thread_comments"), dict) else {}
        extra = hn.get("extra_params") if isinstance(hn.get("extra_params"), dict) else {}
        settings["hn"] = {
            "quote_multiword": hn.get("quote_multiword", True) is not False,
            "extra_params": {
                k: str(v)[:40] for k, v in extra.items() if k in HN_EXTRA and v is not None
            },
            "max_comments": _int(comments.get("max_comments"), 8, 0, 30),
            "max_chars": _int(comments.get("max_chars_per_comment"), 1200, 100, 4000),
        }
        for query in hn.get("queries") or []:
            if not isinstance(query, dict):
                continue
            q = query.get("q")
            sources.append(
                {
                    "id": unique(f"hn:{_slug(str(q or ''))}"),
                    "name": f"Hacker News: {str(q)[:150]}" if q else "Hacker News",
                    "method": "hn",
                    "q": q,
                    "tags": query.get("tags", ["story", "comment"]),
                    "enabled": query.get("enabled", True),
                }
            )
    reddit = config.get("reddit") if isinstance(config.get("reddit"), dict) else None
    if reddit is not None:
        comments = (
            reddit.get("thread_comments") if isinstance(reddit.get("thread_comments"), dict) else {}
        )
        settings["reddit"] = {
            "max_comments": _int(comments.get("max_comments"), 10, 0, 30),
            "max_chars": _int(comments.get("max_chars_per_comment"), 1200, 100, 4000),
        }
        for sub in reddit.get("subreddits") or []:
            if not isinstance(sub, dict):
                continue
            name = sub.get("name")
            sources.append(
                {
                    "id": unique(f"reddit:{_slug(str(name or ''))}"),
                    "name": f"r/{str(name)[:40]}",
                    "method": "reddit",
                    "subreddit": name,
                    "all_posts": sub.get("all_posts") is True,
                    "post_queries": sub.get("post_queries", []),
                    "comment_queries": sub.get("comment_queries", []),
                    "enabled": sub.get("enabled", True),
                }
            )
    return sources, settings


def check(source: dict) -> str | None:
    """Why an expanded HN or Reddit source can't run, or None."""
    if source["method"] == "hn":
        q = source.get("q")
        if not isinstance(q, str) or not 0 < len(q.strip()) <= 200:
            return "its query is missing or longer than 200 characters"
        tags = source.get("tags")
        if not isinstance(tags, list) or not tags or set(tags) - {"story", "comment"}:
            return "its tags must be story, comment or both"
        return None
    if source["method"] == "reddit":
        if not re.fullmatch(r"[A-Za-z0-9_]{2,21}", str(source.get("subreddit") or "")):
            return "its subreddit name is not valid"
        for name in ("post_queries", "comment_queries"):
            value = source.get(name)
            if not isinstance(value, list) or len(value) > 60:
                return f"its {name} must be a list of at most 60 phrases"
            if any(not isinstance(v, str) or not 0 < len(v.strip()) <= 200 for v in value):
                return f"its {name} must hold short phrases"
        if not (
            source.get("all_posts") or source.get("post_queries") or source.get("comment_queries")
        ):
            return "it asks for no posts and no comments"
        return None
    return "its method is not hn or reddit"


# Hacker News.


async def _hn_json(ctx: dict, url: str):
    return await ctx["reader"].json(url, headers={"Accept": "application/json"}, retries=3)


async def _hn_tree(ctx: dict, story_id) -> dict | None:
    trees = ctx.setdefault("hn_trees", {})
    if story_id not in trees:
        try:
            trees[story_id] = await _hn_json(ctx, HN_ITEM.format(id=int(story_id)))
        except (FetchError, ValueError, TypeError):
            trees[story_id] = None
    return trees[story_id]


def _flatten(node: dict, depth: int = 0, parent=None, out=None) -> list:
    out = [] if out is None else out
    for child in node.get("children") or []:
        if child.get("type") == "comment" and child.get("text"):
            out.append((depth, child, parent))
        _flatten(child, depth + 1, child, out)
    return out


async def _hn_thread(ctx: dict, story_id, focus_id=None) -> tuple[str, dict | None]:
    if ctx.get("skip_threads"):
        # A source check (intel_sources_tools) counts items; it never reads their threads.
        return "", None
    tree = await _hn_tree(ctx, story_id)
    if not tree:
        return "", None
    opts = ctx.get("hn") or {}
    most, chars = opts.get("max_comments", 8), opts.get("max_chars", 1200)
    flat = _flatten(tree)
    lines = []
    if focus_id is not None:
        # The matched comment's parent and direct replies, then the thread's longest top ones.
        for _depth, comment, parent in flat:
            if str(comment.get("id")) == str(focus_id):
                if parent is not None and parent.get("text"):
                    lines.append(
                        f"[parent] {parent.get('author')}: {clip(hn_clean(parent['text']), chars)}"
                    )
                for reply in (comment.get("children") or [])[:most]:
                    if reply.get("text"):
                        lines.append(
                            f"[reply] {reply.get('author')}: {clip(hn_clean(reply['text']), chars)}"
                        )
                break
    top = [c for d, c, _p in flat if d <= 1 and str(c.get("id")) != str(focus_id)]
    top.sort(key=lambda c: -len(c.get("text") or ""))
    for comment in top[: most if focus_id is None else max(2, most // 3)]:
        lines.append(f"{comment.get('author')}: {clip(hn_clean(comment['text']), chars)}")
    return "\n\n".join(lines), tree


async def _hn_search(ctx: dict, q: str, tag: str, window: Window) -> tuple[list[dict], str]:
    opts = ctx.get("hn") or {}
    phrase = (
        f'"{q}"' if opts.get("quote_multiword", True) and " " in q and not q.startswith('"') else q
    )
    hits: list[dict] = []
    for page in range(HN_PAGES):
        params = {
            "query": phrase,
            "tags": tag,
            "hitsPerPage": 200,
            "page": page,
            "numericFilters": f"created_at_i>={int(window.since.timestamp())},"
            f"created_at_i<{int(window.until.timestamp())}",
            **(opts.get("extra_params") or {}),
        }
        try:
            body = await _hn_json(ctx, HN_SEARCH + "?" + urllib.parse.urlencode(params))
        except FetchError:
            if page == 0:
                raise
            break  # keep the pages already read
        ctx["http"] = 200
        if not isinstance(body, dict):
            raise FetchError("Algolia's answer was not the expected JSON")
        hits.extend(h for h in body.get("hits") or [] if isinstance(h, dict))
        if page + 1 >= (body.get("nbPages") or 0) or not body.get("hits"):
            break
    return hits, HN_SEARCH + "?" + urllib.parse.urlencode({"query": q, "tags": tag})


async def _hn_story(ctx: dict, hit: dict, search_url: str) -> Item:
    sid = hit["objectID"]
    discussion = HN_WEB.format(sid)
    own = hn_clean(hit.get("story_text") or "")
    thread, _tree = await _hn_thread(ctx, sid)
    engagement = {
        k: v for k, v in (("points", hit.get("points")), ("comments", hit.get("num_comments")))
    }
    return Item(
        source_type="hn",
        source="Hacker News",
        source_url=search_url,
        url=clean_url(hit.get("url")) or discussion,
        discussion_url=discussion,
        title=hit.get("title"),
        author=hit.get("author"),
        published_at=stamp(hit["created_at_i"]),
        text=own + ("\n\n--- comments ---\n\n" + thread if thread else ""),
        engagement={k: v for k, v in engagement.items() if v is not None},
        fetched_at=ctx["fetched_at"],
    )


async def _hn_comment(ctx: dict, hit: dict, search_url: str) -> Item:
    cid, sid = hit["objectID"], hit.get("story_id")
    thread, tree = await _hn_thread(ctx, sid, focus_id=cid) if sid else ("", None)
    own = hn_clean(hit.get("comment_text") or "")
    head = f'Comment in HN thread "{hit.get("story_title") or ""}"'
    if hit.get("story_url"):
        head += f" ({hit['story_url']})"
    text = f"{head}\n\n{hit.get('author')}: {own}"
    if thread:
        text += "\n\n--- thread context ---\n\n" + thread
    engagement = (
        {"story_points": tree.get("points")} if tree and tree.get("points") is not None else {}
    )
    return Item(
        source_type="hn",
        source="Hacker News (comment)",
        source_url=search_url,
        url=HN_WEB.format(cid),
        discussion_url=HN_WEB.format(sid) if sid else None,
        title=f"Comment on: {hit.get('story_title')}" if hit.get("story_title") else None,
        author=hit.get("author"),
        published_at=stamp(hit["created_at_i"]),
        text=text,
        engagement=engagement,
        fetched_at=ctx["fetched_at"],
    )


async def m_hn(src: dict, window: Window, ctx: dict) -> list[Item]:
    items: list[Item] = []
    seen: set[str] = set()
    for tag in src.get("tags") or ["story", "comment"]:
        hits, search_url = await _hn_search(ctx, src["q"], tag, window)
        ctx["seen"] += len(hits)
        for hit in hits:
            if "objectID" not in hit or "created_at_i" not in hit:
                continue
            build = _hn_story if tag == "story" else _hn_comment
            item = await build(ctx, hit, search_url)
            if item["url"] not in seen:
                seen.add(item["url"])
                items.append(item)
    return items


# Reddit, through ScrapeCreators.


async def _reddit(
    ctx: dict, path: str, params: dict, usable: Callable[[dict], bool] = lambda body: True
) -> dict:
    """One ScrapeCreators call. It sometimes answers 200 with nothing in it (no post, or a post
    without its comments), and the same request works a moment later, so an answer that isn't
    `usable` is asked for again like a 429 or a 5xx. A refused key, spent credits or an unknown
    subreddit fails the source at once."""
    key = ctx.get("reddit_key")
    if not key:
        raise FetchError("Reddit isn't set up: TIN_LITE_SCRAPECREATORS_API_KEY is missing")
    url = f"{REDDIT_API}/{path}?" + urllib.parse.urlencode(params)
    sleep = ctx.get("sleep") or asyncio.sleep
    last = "no answer"
    for attempt in range(REDDIT_TRIES):
        if attempt:
            await sleep(2 * 2**attempt)
        # This loop is the one retry policy for Reddit: the reader retries nothing.
        response = await ctx["reader"].get(
            url, headers={"Accept": "application/json", "x-api-key": key}, retries=0
        )
        ctx["http"] = response.status or None
        if response.status == 200:
            try:
                body = json.loads(response.body)
            except ValueError:
                last = "the answer was not JSON"
                continue
            if isinstance(body, dict) and body.get("success") is not False and usable(body):
                return body
            last = "the answer was empty"
            continue
        last = (response.error or f"HTTP {response.status}")[:200]
        if 400 <= response.status < 500 and response.status not in {408, 429}:
            break
    raise FetchError(f"ScrapeCreators: {last}"[:300])


def _rows(body: dict, name: str) -> list[dict]:
    return [row for row in body.get(name) or [] if isinstance(row, dict)]


async def _reddit_newest(
    ctx: dict, path: str, params: dict, name: str, window: Window, created: Callable[[dict], float]
) -> list[dict]:
    """Every in-window row of a newest-first list, oldest first. `name` is the list's field. No
    comments match a phrase on most days, but every subreddit has a newest post: a first page
    without one is an empty answer, not a quiet day."""

    def usable(body: dict) -> bool:
        found = body.get(name)
        return isinstance(found, list) and bool(found or after or name != "posts")

    since, until = window.since.timestamp(), window.until.timestamp()
    rows: dict[str, dict] = {}
    after = None
    for page in range(REDDIT_PAGES):
        try:
            body = await _reddit(
                ctx,
                path,
                {**params, **({"after": after} if after else {})},
                usable,
            )
        except FetchError as exc:
            if not page:
                raise
            # The newest pages are kept; what is lost is the window's oldest part.
            logger.warning("reddit %s stopped after %d pages: %s", path, page, exc)
            break
        found = _rows(body, name)
        dated = []
        for row in found:
            try:
                dated.append((created(row), row))
            except (KeyError, TypeError, ValueError):
                continue  # one malformed row never stops the subreddit
        for when, row in dated:
            if since <= when <= until:
                rows.setdefault(str(row.get("id")), row)
        after = body.get("after")
        if not after or not dated or dated[-1][0] < since:
            break
    return list(rows.values())[::-1]


def _bare(value: str | None) -> str:
    """A Reddit id without its type prefix (t1_, t3_)."""
    return re.sub(r"^t[0-9]_", "", str(value or ""))


async def _reddit_thread(ctx: dict, link_id: str, permalink: str) -> tuple[dict, list]:
    """A post and its comments as (depth, comment, parent), read once for a source. Only threads
    known to have comments are read, so an answer without any is an empty one: asked for again,
    and when it stays that way (they were all removed) the post is kept without them."""
    trees = ctx.setdefault("reddit_trees", {})
    if link_id in trees:
        return trees[link_id]
    flat: list = []
    post: dict = {}

    def usable(body: dict) -> bool:
        found = body.get("post")
        if isinstance(found, dict) and found.get("title"):
            post.update(found)
        return bool(post and _rows(body, "comments"))

    try:
        body = await _reddit(
            ctx, "post/comments", {"url": REDDIT_WEB + permalink, "sort": "top"}, usable
        )
    except FetchError:
        body = {}

    def walk(nodes, depth, parent):
        for node in nodes:
            flat.append((depth, node, parent))
            walk(_replies(node), depth + 1, node)

    walk(_rows(body, "comments"), 0, None)
    trees[link_id] = (post, flat)
    return trees[link_id]


def _replies(comment: dict) -> list[dict]:
    replies = comment.get("replies")
    return _rows(replies, "items") if isinstance(replies, dict) else []


def _ok_body(comment: dict) -> bool:
    body = (comment.get("body") or "").strip()
    return bool(body) and body not in ("[deleted]", "[removed]")


def _thread_text(ctx: dict, flat: list, focus_id: str | None = None) -> str:
    opts = ctx.get("reddit") or {}
    most, chars = opts.get("max_comments", 10), opts.get("max_chars", 1200)
    lines = []
    if focus_id:
        for _depth, comment, parent in flat:
            if _bare(comment.get("id")) == focus_id:
                if parent is not None and _ok_body(parent):
                    lines.append(f"[parent] {parent.get('author')}: {clip(parent['body'], chars)}")
                for reply in _replies(comment)[:most]:
                    if _ok_body(reply):
                        lines.append(f"[reply] {reply.get('author')}: {clip(reply['body'], chars)}")
                break
    top = [
        c
        for d, c, _p in flat
        if d <= 1
        and _ok_body(c)
        and _bare(c.get("id")) != focus_id
        and c.get("author") != "AutoModerator"
    ]
    top.sort(key=lambda c: (-(c.get("score") or 0), -len(c.get("body") or "")))
    for comment in top[: most if not focus_id else max(2, most // 3)]:
        lines.append(
            f"{comment.get('author')} ({comment.get('score')} pts): {clip(comment['body'], chars)}"
        )
    return "\n\n".join(lines)


def _post_url(post: dict, perma: str) -> str:
    """What a link post points at; a text, image, gallery or crosspost is its own thread."""
    url = str(post.get("url") or "")
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if not host or re.search(r"(^|\.)(reddit\.com|redd\.it)$", host):
        return perma
    return clean_url(url) or perma


async def _post_item(ctx: dict, post: dict, source_url: str) -> Item:
    post_id = _bare(post["id"])
    path = post.get("permalink") or f"/r/{post['subreddit']}/comments/{post_id}/"
    perma = REDDIT_WEB + path
    own = (post.get("selftext") or "").strip()
    if own in ("[deleted]", "[removed]"):
        own = f"[title only: the post's body is {own}; judge from the title and any comments]"
    thread = ""
    if (post.get("num_comments") or 0) > 0 and not ctx.get("skip_threads"):
        _post, flat = await _reddit_thread(ctx, post_id, path)
        thread = _thread_text(ctx, flat)
    return Item(
        source_type="reddit",
        source=f"r/{post['subreddit']}",
        source_url=source_url,
        url=_post_url(post, perma),
        discussion_url=perma,
        title=post.get("title"),
        author=post.get("author"),
        published_at=stamp(post["created_utc"]),
        text=own + ("\n\n--- comments ---\n\n" + thread if thread else ""),
        engagement={"score": post.get("score"), "comments": post.get("num_comments")},
        fetched_at=ctx["fetched_at"],
    )


async def _comment_item(ctx: dict, comment: dict, source_url: str) -> Item:
    """A found comment names its post; the thread read brings the post's text."""
    sub = comment["subreddit"]["name"]
    comment_id, link = _bare(comment["id"]), _bare(comment["post_id"])
    head = comment.get("post") or {}
    path = head.get("permalink") or f"/r/{sub}/comments/{link}/"
    post, flat = ({}, []) if ctx.get("skip_threads") else await _reddit_thread(ctx, link, path)
    title = head.get("title") or post.get("title")
    text = (
        f'Comment in r/{sub} thread "{title or ""}"\n\n'
        f"{comment.get('author')}: {comment.get('body') or ''}"
    )
    post_text = clip(post.get("selftext"), 1500)
    if post_text:
        text += f"\n\n--- post text ---\n\n{post_text}"
    thread = _thread_text(ctx, flat, focus_id=comment_id)
    if thread:
        text += "\n\n--- thread context ---\n\n" + thread
    engagement = {"score": comment.get("votes")}
    if head.get("num_comments") is not None:
        engagement["thread_comments"] = head["num_comments"]
    return Item(
        source_type="reddit",
        source=f"r/{sub} (comment)",
        source_url=source_url,
        url=f"{REDDIT_WEB}/r/{sub}/comments/{link}/comment/{comment_id}/",
        discussion_url=REDDIT_WEB + path,
        title=f"Comment on: {title}" if title else None,
        author=comment.get("author"),
        published_at=stamp(_commented(comment)),
        text=text,
        engagement=engagement,
        fetched_at=ctx["fetched_at"],
    )


def _commented(comment: dict) -> float:
    return datetime.fromisoformat(comment["created_at_iso"].replace("Z", "+00:00")).timestamp()


def term_re(q: str) -> re.Pattern:
    """Literal, case-insensitive, whole-word: meaning-level collisions are the judge's job."""
    return re.compile(r"(?<![A-Za-z0-9])" + re.escape(q) + r"(?![A-Za-z0-9])", re.I)


async def m_reddit(src: dict, window: Window, ctx: dict) -> list[Item]:
    sub = src["subreddit"]
    jobs: list[tuple[str, list[dict], str]] = []
    if src.get("all_posts") or src.get("post_queries"):
        rows = await _reddit_newest(
            ctx,
            "subreddit",
            {"subreddit": sub, "sort": "new"},
            "posts",
            window,
            lambda post: float(post["created_utc"]),
        )
        public = f"{REDDIT_WEB}/r/{sub}/new/"
        ctx["seen"] += len(rows)
        if src.get("all_posts"):
            jobs.append(("posts", rows, public))
        else:
            patterns = [term_re(q) for q in src.get("post_queries") or []]
            hit = [
                r
                for r in rows
                if any(
                    p.search((r.get("title") or "") + "\n" + (r.get("selftext") or ""))
                    for p in patterns
                )
            ]
            jobs.append(("posts", hit, public))
    errors = []
    for q in src.get("comment_queries") or []:
        try:
            phrase = '"' + q.replace('"', " ").strip() + '"'
            rows = await _reddit_newest(
                ctx,
                "search",
                {"query": f"subreddit:{sub} {phrase}", "filter": "comments", "sort": "new"},
                "comments",
                window,
                _commented,
            )
        except FetchError as exc:
            errors.append(f"comments:{q}: {exc}")
            continue
        ctx["seen"] += len(rows)
        public = f"{REDDIT_WEB}/r/{sub}/search/?" + urllib.parse.urlencode(
            {"q": phrase, "type": "comments", "sort": "new"}
        )
        jobs.append(("comments", rows, public))
    items: list[Item] = []
    seen: set[str] = set()
    for kind, rows, public in jobs:
        for row in rows:
            try:
                build = _post_item if kind == "posts" else _comment_item
                item = await build(ctx, row, public)
            except (KeyError, TypeError, ValueError):
                continue  # one malformed row never stops the subreddit
            if item["url"] not in seen:
                seen.add(item["url"])
                items.append(item)
    if errors and not jobs:
        # Every search this subreddit asked for failed: the source failed, not came back empty.
        raise FetchError("; ".join(errors)[:300])
    return items


# A subreddit with many busy threads and searches takes minutes: its per-source deadline
# in run_sources (settings["method_timeouts"]) is longer than the default.
METHOD_TIMEOUTS = {"reddit": 900}
METHODS = {"hn": m_hn, "reddit": m_reddit}
