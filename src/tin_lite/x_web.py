"""Public X reads through Tin's own X account's web session, at no per-post price.

X's API sells every post it returns; X's own web client reads the same posts for nothing. This
adapter reads like that client, as the operator's reader account (`TIN_LITE_X_WEB_AUTH_TOKEN`
and `TIN_LITE_X_WEB_CT0`, the account's x.com session cookies; @tincomputer in production).
It does three things and nothing else: read a List the account owns, page by page; read the
List's owner, privacy and member count; and search recent public posts. It never posts,
follows, or touches the account. Founders' own X (posting, bookmarks, likes, their Lists)
stays on their OAuth connection in x_connection.py.

The session cookies are operator secrets: they stay on the switchboard and never reach a
sandbox, a log, a receipt or a project file. A session X has ended (logged out, locked) is
`session` and needs new cookies from an operator; it is never retried with anything else.

X's web API is undocumented and changes. Its operations are addressed by query IDs that X
rotates; the baked-in IDs are tried first, and an answer saying an ID is gone (HTTP 404 or a
GraphQL validation error) reloads them once from x.com's own client scripts, as the web client
would. Requests are paced process-wide (`GAP_SECONDS`), a spent rate window is waited out
when it ends within a minute, and anything else is a named `XWebError` the caller records.

Posts come back in x_connection's public post shape (`_public_post` / `_own_list_page`):
id, url, text (a long post's full text), ISO created_at, author, public_metrics, urls, media,
quoted and reposted_by, so a caller can't tell the reader apart. Posts by protected accounts
are counted, never returned. Everything read is untrusted data, never instructions.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import time
from datetime import UTC, datetime
from typing import Any

import httpx

GRAPHQL = "https://x.com/i/api/graphql"
# The web client's public bearer token: it names the web app, not an account. The account is
# the session cookies.
WEB_BEARER = (
    "AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs%3D"
    "1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA"
)
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
# One request at a time to x.com from this process, this far apart: a day's reads are a few
# dozen pages, and X rate-limits per account.
GAP_SECONDS = 1.0
TIMEOUT_SECONDS = 30.0
# A spent rate window is waited out only when it ends this soon; later, the read stops.
MAX_RATE_WAIT = 70.0
RETRIES = 3
MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_POST_CHARACTERS = 25_000
MAX_POST_URLS = 10
MAX_POST_MEDIA = 4
LIST_PAGE = 100
SEARCH_PAGE = 20
ID = re.compile(r"^[0-9]{1,19}$")
USERNAME = re.compile(r"^[A-Za-z0-9_]{1,15}$")
CURSOR_MAX = 1024
QUERY_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

# Query IDs X's web client used when this was written (2026-12-03), newest first. X keeps an
# old ID working for a while after it moves on. The reload reads the IDs in x.com's main
# client script (SearchTimeline is there; the List operations load later, from chunks it
# can't name), and TIN_LITE_X_WEB_QUERY_IDS puts an operator's IDs first without a deploy.
QUERY_IDS: dict[str, tuple[str, ...]] = {
    "ListLatestTweetsTimeline": ("2TemLyqrMpTeAmysdbnVqw",),
    "ListByRestId": ("wXzyA5vM_aVkBL9G8Vp3kw",),
    "SearchTimeline": (
        "vLHjqbDv7TPFMBkIIO1nOA",
        "6AAys3t42mosm_yTI_QENg",
        "M1jEez78PEfVfbQLvlWMvQ",
        "5h0kNbk3ii97rmfY6CdgAA",
    ),
}
QUERY_ID_TTL = 24 * 3600
DISCOVERY_PAGES = ("https://x.com/home",)
BUNDLE = re.compile(
    r"https://abs\.twimg\.com/responsive-web/client-web(?:-legacy)?/[A-Za-z0-9.-]+\.js"
)
OPERATION = re.compile(r'queryId\s*:\s*"([A-Za-z0-9_-]+)"\s*,\s*operationName\s*:\s*"([A-Za-z]+)"')

_COMMON = {
    "rweb_video_screen_enabled": True,
    "profile_label_improvements_pcf_label_in_post_enabled": True,
    "responsive_web_profile_redirect_enabled": True,
    "rweb_tipjar_consumption_enabled": True,
    "verified_phone_label_enabled": False,
    "creator_subscriptions_tweet_preview_api_enabled": True,
    "responsive_web_graphql_timeline_navigation_enabled": True,
    "responsive_web_graphql_exclude_directive_enabled": True,
    "responsive_web_graphql_skip_user_profile_image_extensions_enabled": False,
    "premium_content_api_read_enabled": False,
    "communities_web_enable_tweet_community_results_fetch": True,
    "c9s_tweet_anatomy_moderator_badge_enabled": True,
    "responsive_web_grok_analyze_button_fetch_trends_enabled": False,
    "responsive_web_grok_analyze_post_followups_enabled": False,
    "responsive_web_grok_annotations_enabled": False,
    "responsive_web_jetfuel_frame": True,
    "post_ctas_fetch_enabled": True,
    "responsive_web_grok_share_attachment_enabled": True,
    "articles_preview_enabled": True,
    "responsive_web_edit_tweet_api_enabled": True,
    "graphql_is_translatable_rweb_tweet_is_translatable_enabled": True,
    "view_counts_everywhere_api_enabled": True,
    "longform_notetweets_consumption_enabled": True,
    "responsive_web_twitter_article_tweet_consumption_enabled": True,
    "tweet_awards_web_tipping_enabled": False,
    "responsive_web_grok_show_grok_translated_post": False,
    "responsive_web_grok_analysis_button_from_backend": True,
    "creator_subscriptions_quote_tweet_preview_enabled": False,
    "freedom_of_speech_not_reach_fetch_enabled": True,
    "standardized_nudges_misinfo": True,
    "tweet_with_visibility_results_prefer_gql_limited_actions_policy_enabled": True,
    "longform_notetweets_rich_text_read_enabled": True,
    "longform_notetweets_inline_media_enabled": True,
    "responsive_web_grok_image_annotation_enabled": True,
    "responsive_web_grok_imagine_annotation_enabled": True,
    "responsive_web_grok_community_note_auto_translation_is_enabled": False,
    "responsive_web_enhance_cards_enabled": False,
}
LIST_FEATURES = {
    **_COMMON,
    "blue_business_profile_image_shape_enabled": True,
    "responsive_web_text_conversations_enabled": False,
    "tweetypie_unmention_optimization_enabled": True,
    "vibe_api_enabled": True,
    "interactive_text_enabled": True,
    "responsive_web_twitter_blue_verified_badge_is_enabled": True,
}
SEARCH_FEATURES = {**_COMMON, "rweb_video_timestamps_enabled": True}


class XWebError(Exception):
    """A read that didn't happen, with its kind:

    - `session`: X ended the reader account's session (new cookies needed, an operator's job),
      or, with `verify`, holds it until the account passes X's check in X's app or on x.com;
    - `rate_limited`: the account's rate window is spent for longer than the read waits;
    - `changed`: X's web API answered in a shape this adapter doesn't know (even after reloading
      its query IDs);
    - `refused`: X answered but wouldn't serve this read (a bad search, a List it won't show);
    - `unavailable`: X didn't answer usably (timeouts, server errors) after retries.
    """

    def __init__(self, kind: str, message: str, *, verify: bool = False) -> None:
        super().__init__(message)
        self.kind = kind
        # A `session` X holds until someone signed in as the reader passes X's check: the
        # cookies stay good, and new ones would meet the same check.
        self.verify = verify


def _text(value: Any, limit: int) -> str | None:
    return value[:limit] if isinstance(value, str) and value else None


def _count(value: Any) -> int | None:
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and value.isdigit() and len(value) < 19:
        return int(value)
    return None


def _web_url(value: Any) -> str | None:
    if (
        isinstance(value, str)
        and value.startswith(("https://", "http://"))
        and len(value) <= 2048
        and not any(char.isspace() or not char.isprintable() for char in value)
    ):
        return value
    return None


def iso_time(value: Any) -> str | None:
    """X's web date ("Thu Dec 03 12:39:24 +0000 2026") as ISO 8601 in UTC."""
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.strptime(value, "%a %b %d %H:%M:%S %z %Y")
    except ValueError:
        return None
    return stamp.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _unwrap(result: Any) -> dict | None:
    """A tweet result, through X's visibility wrapper."""
    if not isinstance(result, dict):
        return None
    if result.get("__typename") == "TweetWithVisibilityResults" and isinstance(
        result.get("tweet"), dict
    ):
        return result["tweet"]
    return result if result.get("__typename") in (None, "Tweet") else None


def _user(result: Any) -> dict | None:
    """A post's author: id, username, name and whether they protect their posts."""
    user = (((result or {}).get("core") or {}).get("user_results") or {}).get("result")
    if not isinstance(user, dict):
        return None
    if user.get("__typename") == "UserWithVisibilityResults" and isinstance(user.get("user"), dict):
        user = user["user"]
    legacy = user.get("legacy") if isinstance(user.get("legacy"), dict) else {}
    core = user.get("core") if isinstance(user.get("core"), dict) else {}
    privacy = user.get("privacy") if isinstance(user.get("privacy"), dict) else {}
    user_id = user.get("rest_id")
    username = legacy.get("screen_name") or core.get("screen_name")
    if not isinstance(user_id, str) or not ID.match(user_id):
        return None
    return {
        "id": user_id,
        "username": username if isinstance(username, str) and USERNAME.match(username) else None,
        "name": _text(legacy.get("name") or core.get("name"), 100),
        "protected": legacy.get("protected") is True or privacy.get("protected") is True,
    }


def _urls(*entity_sets: Any) -> list[dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for entities in entity_sets:
        urls = entities.get("urls") if isinstance(entities, dict) else None
        for item in urls if isinstance(urls, list) else []:
            expanded = _web_url(item.get("expanded_url")) if isinstance(item, dict) else None
            if expanded is None or expanded in found:
                continue
            if len(found) == MAX_POST_URLS:
                return list(found.values())
            found[expanded] = {
                "expanded_url": expanded,
                "unwound_url": None,
                "title": None,
                "description": None,
            }
    return list(found.values())


def _media(legacy: dict) -> list[dict[str, Any]]:
    extended = legacy.get("extended_entities")
    entities = extended if isinstance(extended, dict) else legacy.get("entities")
    items = entities.get("media") if isinstance(entities, dict) else None
    media = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or len(media) == MAX_POST_MEDIA:
            continue
        large = ((item.get("sizes") or {}).get("large") or {}) if isinstance(item, dict) else {}
        media.append(
            {
                "type": {"photo": "photo", "video": "video", "animated_gif": "animated_gif"}.get(
                    item.get("type"), None
                ),
                "url": _web_url(item.get("media_url_https")),
                "preview_image_url": None,
                "width": _count(large.get("w")),
                "height": _count(large.get("h")),
            }
        )
    return media


def public_post(result: Any) -> dict[str, Any] | None:
    """One post in x_connection's public shape, without `quoted`/`reposted_by`. None for a
    post this adapter can't read (no id, no author, no text) or a protected author's: the
    caller counts those."""
    tweet = _unwrap(result)
    if tweet is None:
        return None
    post_id = tweet.get("rest_id")
    legacy = tweet.get("legacy") if isinstance(tweet.get("legacy"), dict) else None
    author = _user(tweet)
    if not isinstance(post_id, str) or not ID.match(post_id) or legacy is None or author is None:
        return None
    if author["protected"]:
        return None
    note = (((tweet.get("note_tweet") or {}).get("note_tweet_results") or {}).get("result")) or {}
    body = note.get("text") if isinstance(note, dict) else None
    if not isinstance(body, str) or not body:
        body = legacy.get("full_text")
    if not isinstance(body, str) or len(body) > MAX_POST_CHARACTERS:
        return None
    views = tweet.get("views") if isinstance(tweet.get("views"), dict) else {}
    metrics = {
        "repost_count": _count(legacy.get("retweet_count")),
        "reply_count": _count(legacy.get("reply_count")),
        "like_count": _count(legacy.get("favorite_count")),
        "quote_count": _count(legacy.get("quote_count")),
        "bookmark_count": _count(legacy.get("bookmark_count")),
        "impression_count": _count(views.get("count")),
    }
    return {
        "id": post_id,
        "url": f"https://x.com/i/web/status/{post_id}",
        "text": body,
        "created_at": iso_time(legacy.get("created_at")),
        "author": {key: author[key] for key in ("id", "username", "name")},
        "public_metrics": {key: value for key, value in metrics.items() if value is not None},
        "urls": _urls(
            legacy.get("entities"), note.get("entity_set") if isinstance(note, dict) else None
        ),
        "media": _media(legacy),
    }


def timeline_post(result: Any) -> tuple[dict[str, Any] | None, bool]:
    """A timeline entry as x_connection's list-post shape (with `quoted` and `reposted_by`),
    and whether it was left out for a protected author. A repost is replaced by the post it
    reposts, with `reposted_by` and `reposted_at` (the repost's own time); a quote keeps the
    quoted post when X returned it."""
    tweet = _unwrap(result)
    post = public_post(tweet)
    if post is None:
        author = _user(tweet) if tweet else None
        return None, bool(author and author["protected"])
    legacy = tweet.get("legacy") or {}
    reposted_by = reposted_at = None
    original = _unwrap((legacy.get("retweeted_status_result") or {}).get("result"))
    if original is not None:
        kept = public_post(original)
        if kept is None:
            author = _user(original)
            if author and author["protected"]:
                return None, True
        else:
            # The repost's own time: when it reached the timeline, not when the post was made.
            reposted_by, reposted_at = post["author"], post["created_at"]
            post, tweet = kept, original
    quoted_result = _unwrap((tweet.get("quoted_status_result") or {}).get("result"))
    quoted = public_post(quoted_result) if quoted_result is not None else None
    return {**post, "quoted": quoted, "reposted_by": reposted_by, "reposted_at": reposted_at}, False


def _entries(instructions: Any):
    for instruction in instructions if isinstance(instructions, list) else []:
        if not isinstance(instruction, dict):
            continue
        entries = instruction.get("entries")
        if isinstance(instruction.get("entry"), dict):
            entries = [instruction["entry"]]
        yield from (
            e for e in (entries if isinstance(entries, list) else []) if isinstance(e, dict)
        )


def page_posts(instructions: Any) -> dict[str, Any]:
    """A timeline page's posts (threads' posts included, each once), protected authors' posts
    counted, the cursor to the next page, and `oldest_at`: the oldest time an entry reached the
    timeline. A repost reaches it when reposted, while its post keeps the original's date, so a
    caller paging back to a time reads `oldest_at`, never the posts' dates."""
    posts: list[dict] = []
    seen: set[str] = set()
    protected = 0
    cursor = None
    oldest: str | None = None
    for entry in _entries(instructions):
        content = entry.get("content") if isinstance(entry.get("content"), dict) else {}
        if content.get("cursorType") == "Bottom" and isinstance(content.get("value"), str):
            value = content["value"]
            cursor = value if 0 < len(value) <= CURSOR_MAX else None
            continue
        results = [((content.get("itemContent") or {}).get("tweet_results") or {}).get("result")]
        for item in content.get("items") if isinstance(content.get("items"), list) else []:
            inner = (item or {}).get("item") or {}
            results.append(
                ((inner.get("itemContent") or {}).get("tweet_results") or {}).get("result")
            )
        for result in results:
            if result is None:
                continue
            posted = iso_time(((_unwrap(result) or {}).get("legacy") or {}).get("created_at"))
            if posted is not None and (oldest is None or posted < oldest):
                oldest = posted
            post, left_out = timeline_post(result)
            if left_out:
                protected += 1
            if post is None or post["id"] in seen:
                continue
            seen.add(post["id"])
            posts.append(post)
    return {
        "posts": posts,
        "left_out_protected": protected,
        "next_token": cursor,
        "oldest_at": oldest,
    }


class XWeb:
    """One reader account's web session. Process-wide (see `reader`): its pacing and query IDs
    are shared by every caller in the process."""

    def __init__(
        self,
        auth_token: str,
        ct0: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep=asyncio.sleep,
        clock=time.monotonic,
        gap: float = GAP_SECONDS,
        query_ids: dict[str, str] | None = None,
    ) -> None:
        if not auth_token or not ct0:
            raise ValueError("both x.com session cookies are required")
        self._cookie = f"auth_token={auth_token}; ct0={ct0}"
        self._ct0 = ct0
        self._transport = transport
        self._sleep = sleep
        self._clock = clock
        self._gap = gap
        self._lock = asyncio.Lock()
        self._last = 0.0
        self._ids = {name: list(ids) for name, ids in QUERY_IDS.items()}
        for name, query_id in (query_ids or {}).items():
            if name in self._ids and isinstance(query_id, str) and QUERY_ID.match(query_id):
                self._ids[name] = [query_id] + [i for i in self._ids[name] if i != query_id]
        self._ids_loaded = 0.0
        self._account: dict[str, str] | None = None

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=self._transport, timeout=TIMEOUT_SECONDS, follow_redirects=False
        )

    def _headers(self) -> dict[str, str]:
        return {
            "authorization": f"Bearer {WEB_BEARER}",
            "x-csrf-token": self._ct0,
            "x-twitter-auth-type": "OAuth2Session",
            "x-twitter-active-user": "yes",
            "x-twitter-client-language": "en",
            "x-client-transaction-id": secrets.token_hex(16),
            "cookie": self._cookie,
            "user-agent": USER_AGENT,
            "origin": "https://x.com",
            "referer": "https://x.com/",
            "accept": "*/*",
            "content-type": "application/json",
        }

    async def _paced(self, send):
        async with self._lock:
            wait = self._last + self._gap - self._clock()
            if wait > 0:
                await self._sleep(wait)
            try:
                return await send()
            finally:
                self._last = self._clock()

    async def _send(self, method: str, url: str, *, page: bool = False, **kwargs) -> httpx.Response:
        """One request, retried through X's brief failures; a spent rate window is waited out
        when it ends soon. Raises XWebError for everything that isn't an answer."""
        last = "no answer"
        for attempt in range(RETRIES):
            try:
                async with self._client() as client:
                    # A web page is asked for as a browser would (cookies only); the API as the
                    # web client asks for it.
                    headers = (
                        {"cookie": self._cookie, "user-agent": USER_AGENT}
                        if page
                        else self._headers()
                    )
                    response = await self._paced(
                        lambda client=client, headers=headers: client.request(
                            method, url, headers=headers, **kwargs
                        )
                    )
            except httpx.HTTPError as exc:
                last = type(exc).__name__
                await self._sleep(2 * (attempt + 1))
                continue
            if len(response.content) > MAX_BODY_BYTES:
                raise XWebError("changed", "X answered with more than this reader reads")
            if response.status_code == 401:
                raise XWebError("session", "X ended the reader account's session")
            if response.status_code == 429:
                wait = _rate_wait(response.headers)
                if wait is None or attempt == RETRIES - 1:
                    raise XWebError("rate_limited", "X's rate limit for the reader is spent")
                await self._sleep(wait)
                continue
            if response.status_code >= 500:
                last = f"HTTP {response.status_code}"
                await self._sleep(2 * (attempt + 1))
                continue
            if response.status_code == 403 and _locked(response):
                raise XWebError("session", "X locked or suspended the reader account")
            return response
        raise XWebError("unavailable", f"X didn't answer ({last})")

    async def _load_query_ids(self) -> bool:
        """Today's query IDs from x.com's client scripts; True when any changed. At most once a
        day; a failed load keeps the IDs there are."""
        if self._clock() - self._ids_loaded < QUERY_ID_TTL and self._ids_loaded:
            return False
        self._ids_loaded = self._clock()
        wanted = set(self._ids)
        found: dict[str, str] = {}
        try:
            async with self._client() as client:
                bundles: list[str] = []
                for page in DISCOVERY_PAGES:
                    # Logged in, as the web client loads them: a logged-out page names other
                    # scripts.
                    response = await self._paced(
                        lambda page=page: client.get(
                            page, headers={"cookie": self._cookie, "user-agent": USER_AGENT}
                        )
                    )
                    if response.status_code == 200:
                        bundles += [b for b in BUNDLE.findall(response.text) if b not in bundles]
                for bundle in bundles[:60]:
                    response = await self._paced(
                        lambda bundle=bundle: client.get(bundle, headers={"user-agent": USER_AGENT})
                    )
                    if response.status_code != 200:
                        continue
                    for query_id, name in OPERATION.findall(response.text):
                        if name in wanted and name not in found and QUERY_ID.match(query_id):
                            found[name] = query_id
                    if len(found) == len(wanted):
                        break
        except httpx.HTTPError:
            return False
        changed = False
        for name, query_id in found.items():
            if self._ids[name][0] != query_id:
                self._ids[name] = [query_id] + [i for i in self._ids[name] if i != query_id]
                changed = True
        return changed

    async def _graphql(self, name: str, *, variables: dict, features: dict, post: bool = False):
        """One GraphQL read by operation name; the `data` object."""
        for reloaded in (False, True):
            gone = False
            for query_id in list(self._ids[name]):
                url = f"{GRAPHQL}/{query_id}/{name}"
                if post:
                    response = await self._send(
                        "POST",
                        url,
                        params={"variables": json.dumps(variables)},
                        content=json.dumps({"features": features, "queryId": query_id}),
                    )
                else:
                    response = await self._send(
                        "GET",
                        url,
                        params={
                            "variables": json.dumps(variables),
                            "features": json.dumps(features),
                        },
                    )
                if response.status_code == 404 or _validation_failed(response):
                    gone = True
                    continue
                return _data(response)
            if not gone or reloaded or not await self._load_query_ids():
                break
        raise XWebError("changed", f"X's web client no longer serves {name} as this reader asks")

    async def account(self, *, fresh: bool = False) -> dict[str, str]:
        """The reader account's id and username, from its session (cached; `fresh` asks X
        again, as the ops probe does, since a session X locks later still has its cache)."""
        if self._account is not None and not fresh:
            return self._account
        response = await self._send("GET", "https://x.com/settings/account", page=True)
        if response.status_code in (301, 302, 303, 307, 308):
            # A session X ended goes to its login flow. Any other redirect is X holding the
            # account until someone signed in as it passes X's check (prove you're human,
            # confirm a code): on 2026-12-13 X answered 307 for 17 hours, until the account
            # was verified in X's app, and the cookies kept working after.
            location = response.headers.get("location", "")
            if "login" in location or "logout" in location:
                raise XWebError("session", "X ended the reader account's session")
            raise XWebError(
                "session", "X wants the reader account verified before it serves it", verify=True
            )
        twid = response.cookies.get("twid") or ""
        match = re.search(r"u(?:=|%3D)(\d{1,19})", twid) or re.search(
            r'"user_id"\s*:\s*"(\d{1,19})"', response.text
        )
        name = re.search(r'"screen_name":"([A-Za-z0-9_]{1,15})"', response.text)
        if response.status_code != 200 or match is None:
            raise XWebError("changed", "X didn't say which account the reader session is")
        self._account = {"id": match.group(1), "username": name.group(1) if name else ""}
        return self._account

    async def list_info(self, list_id: str) -> dict[str, Any] | None:
        """A List's owner id, privacy and member count; None for a List X won't show."""
        if not ID.match(list_id):
            raise XWebError("refused", "an X List ID is digits only")
        data = await self._graphql(
            "ListByRestId", variables={"listId": list_id}, features=LIST_FEATURES
        )
        found = data.get("list") if isinstance(data, dict) else None
        owner = ((found or {}).get("user_results") or {}).get("result") or {}
        if not isinstance(found, dict) or not isinstance(found.get("name"), str):
            return None
        return {
            "id": list_id,
            "owner_id": owner.get("rest_id") if isinstance(owner.get("rest_id"), str) else None,
            "private": str(found.get("mode") or "").lower() == "private",
            "member_count": _count(found.get("member_count")),
        }

    async def list_page(self, list_id: str, cursor: str | None = None) -> dict[str, Any]:
        """One page of a List's posts, newest first: `posts`, `left_out_protected`,
        `next_token`."""
        if not ID.match(list_id):
            raise XWebError("refused", "an X List ID is digits only")
        variables: dict[str, Any] = {"listId": list_id, "count": LIST_PAGE}
        if cursor:
            variables["cursor"] = cursor
        data = await self._graphql(
            "ListLatestTweetsTimeline", variables=variables, features=LIST_FEATURES
        )
        timeline = (((data.get("list") or {}).get("tweets_timeline") or {}).get("timeline")) or {}
        if "instructions" not in timeline:
            raise XWebError("refused", "X didn't return this List's posts")
        return page_posts(timeline["instructions"])

    async def search(self, query: str, max_results: int) -> dict[str, Any]:
        """Recent public posts matching an X search query, newest first, up to max_results."""
        posts: list[dict] = []
        seen: set[str] = set()
        cursor = None
        for _ in range(max(1, -(-max_results // SEARCH_PAGE))):
            variables: dict[str, Any] = {
                "rawQuery": query,
                "count": SEARCH_PAGE,
                "querySource": "typed_query",
                "product": "Latest",
            }
            if cursor:
                variables["cursor"] = cursor
            data = await self._graphql(
                "SearchTimeline", variables=variables, features=SEARCH_FEATURES, post=True
            )
            timeline = (
                ((data.get("search_by_raw_query") or {}).get("search_timeline") or {}).get(
                    "timeline"
                )
            ) or {}
            if "instructions" not in timeline:
                raise XWebError("refused", "X didn't return results for this search")
            page = page_posts(timeline["instructions"])
            added = 0
            for post in page["posts"]:
                if post["id"] not in seen and len(posts) < max_results:
                    seen.add(post["id"])
                    posts.append(post)
                    added += 1
            cursor = page["next_token"]
            if not cursor or not added or len(posts) >= max_results:
                break
        return {"posts": posts}


def _rate_wait(headers) -> float | None:
    try:
        reset = float(headers.get("x-rate-limit-reset") or 0)
    except ValueError:
        return None
    wait = reset - time.time() + 1 if reset else 15.0
    return max(wait, 1.0) if wait <= MAX_RATE_WAIT else None


def _errors(response: httpx.Response) -> list[dict]:
    try:
        body = response.json()
    except ValueError:
        return []
    errors = body.get("errors") if isinstance(body, dict) else None
    return [e for e in errors if isinstance(e, dict)] if isinstance(errors, list) else []


def _locked(response: httpx.Response) -> bool:
    # 64 suspended, 326 locked, 32 / 353 not authenticated.
    return any(e.get("code") in (32, 64, 326, 353) for e in _errors(response))


def _validation_failed(response: httpx.Response) -> bool:
    if response.status_code not in (200, 400, 422):
        return False
    return any(
        (e.get("extensions") or {}).get("code") == "GRAPHQL_VALIDATION_FAILED"
        or "must be defined" in str(e.get("message") or "")
        for e in _errors(response)
    )


def _data(response: httpx.Response) -> dict:
    try:
        body = response.json()
    except ValueError:
        raise XWebError("changed", "X answered with something other than JSON") from None
    data = body.get("data") if isinstance(body, dict) else None
    if response.status_code != 200 or not isinstance(data, dict):
        messages = "; ".join(str(e.get("message"))[:120] for e in _errors(response)[:3])
        raise XWebError("refused", f"X refused the read (HTTP {response.status_code}) {messages}")
    return data


_readers: dict[str, XWeb] = {}


def configured(settings) -> bool:
    return bool(
        getattr(settings, "x_web_auth_token", None) and getattr(settings, "x_web_ct0", None)
    )


def reader(settings) -> XWeb | None:
    """The process's reader for the configured session, or None when there is none."""
    if not configured(settings):
        return None
    token = settings.x_web_auth_token.get_secret_value()
    ct0 = settings.x_web_ct0.get_secret_value()
    overrides = getattr(settings, "x_web_query_ids", None) or {}
    key = f"{token}|{ct0}|{json.dumps(overrides, sort_keys=True)}"
    if key not in _readers:
        _readers.clear()
        _readers[key] = XWeb(token, ct0, query_ids=overrides)
    return _readers[key]
