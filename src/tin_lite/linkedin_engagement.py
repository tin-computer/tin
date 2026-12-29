"""Read who engaged with a member's own LinkedIn posts, with their saved session (#435).

Three reads, all GET-only JSON on www.linkedin.com, each starting with the same /me check the
collection reader makes:
- the member's own posts, newest first, from their share feed; plain reposts of other
  people's posts are left out;
- a company page's own posts, as any member sees them: the member needn't run the page;
- one post's reactions, a page of ten at a time, with each person's name, headline, LinkedIn
  profile ID and connection degree.

Who commented on a post is read by `linkedin_feed.read_comments`.

Reads wait a random few seconds between pages, like a person reading. This module runs in the
LinkedIn sandbox image, so it imports only the standard library, httpx and the collection and
session modules copied beside it.
"""

from __future__ import annotations

import asyncio
import base64
import re
import secrets
import unicodedata
from datetime import UTC, datetime, timedelta
from typing import Literal
from urllib.parse import quote, unquote

from pydantic import Field, field_validator

from tin_lite.connection_collection import ClosedModel, CollectionError
from tin_lite.linkedin_session import _get, headers, identity_matches, identity_profile

WINDOW_DAYS = 90
MAX_POSTS = 60
FEED_PAGE = 20
COMPANY_FEED_PAGE = 10
MAX_FEED_PAGES = 6
REACTIONS_PAGE = 10
# Pages one read may take before handing back where it stopped; the caller continues there.
REACTION_PAGES_PER_READ = 10
# A runaway guard far above a founder's post: the rest of a larger post is left unread.
MAX_REACTIONS = 1000
GAP_SECONDS = (3.0, 9.0)
MEMBER_ID = re.compile(r"ACo[A-Za-z0-9_-]{20,80}")
ACTIVITY = re.compile(r"urn:li:activity:(\d{15,22})")
# What a post's reactions and comments hang off: its ugcPost or share, or the activity itself,
# as for most posts of a company page.
THREAD = re.compile(r"urn:li:(?:ugcPost|share|activity):\d{15,22}")
DEGREE = re.compile(r"(1st|2nd|3rd)\+?")
REACTION = re.compile(r"[A-Z][A-Z_]{1,30}")
# A company page's name in its address (linkedin.com/company/<slug>), or its number there.
COMPANY_SLUG = re.compile(r"[\w%-]{1,120}")
COMPANY_URN = re.compile(
    r"urn:li:(?:fs_|fsd_)?(?:normalized_company|miniCompany|company):(\d{1,20})"
)
ORIGIN = "https://www.linkedin.com"
_RANDOM = secrets.SystemRandom()


class Post(ClosedModel):
    activity_urn: str
    thread_urn: str
    published_at: str = Field(max_length=40)
    excerpt: str = Field(max_length=280)
    reactions: int | None
    comments: int | None

    @field_validator("activity_urn")
    @classmethod
    def activity_valid(cls, value):
        if not ACTIVITY.fullmatch(value):
            raise ValueError("activity")
        return value

    @field_validator("thread_urn")
    @classmethod
    def thread_valid(cls, value):
        if not THREAD.fullmatch(value):
            raise ValueError("thread")
        return value


class PostsResult(ClosedModel):
    """What a posts read hands back to Tin; the controller checks it before using it."""

    posts: list[Post] = Field(max_length=MAX_POSTS)
    complete: bool


class Reactor(ClosedModel):
    member: str
    name: str = Field(max_length=200)
    headline: str = Field(max_length=1000)
    degree: Literal["1st", "2nd", "3rd"] | None
    reaction: str | None = Field(max_length=31)

    @field_validator("member")
    @classmethod
    def member_valid(cls, value):
        if not MEMBER_ID.fullmatch(value):
            raise ValueError("member")
        return value


class ReactionsResult(ClosedModel):
    people: list[Reactor] = Field(max_length=REACTIONS_PAGE * REACTION_PAGES_PER_READ)
    total: int | None
    next_start: int | None
    capped: bool


def clean(value) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(unicodedata.normalize("NFC", value).split())


def posted_at(activity_urn: str) -> datetime:
    """When a post was made: LinkedIn activity IDs carry their creation time."""

    match = ACTIVITY.fullmatch(activity_urn)
    if not match:
        raise CollectionError("unsupported_contract")
    return datetime.fromtimestamp((int(match[1]) >> 22) / 1000, UTC)


def _headers(session, *, page: str, referer: str) -> dict:
    result = headers(session)
    result["referer"] = referer
    result["x-li-page-instance"] = (
        f"urn:li:page:{page};" + base64.b64encode(secrets.token_bytes(16)).decode()
    )
    return result


def own_profile_id(me_payload) -> str:
    """The signed-in member's LinkedIn profile ID, from the same /me answer the check reads."""

    urn = identity_profile(me_payload).get("entityUrn", "")
    member = urn.rsplit(":", 1)[-1] if isinstance(urn, str) else ""
    if not urn.startswith("urn:li:fs_miniProfile:") or not MEMBER_ID.fullmatch(member):
        raise CollectionError("unsupported_identity")
    return member


def _index(payload) -> tuple[dict, dict]:
    if not isinstance(payload, dict):
        raise CollectionError("unsupported_contract")
    data, included = payload.get("data"), payload.get("included")
    if not isinstance(data, dict) or not isinstance(included, list):
        raise CollectionError("unsupported_contract")
    by_urn = {
        item["entityUrn"]: item
        for item in included
        if isinstance(item, dict) and isinstance(item.get("entityUrn"), str)
    }
    return data, by_urn


def own_posts(payload, profile_id: str) -> tuple[list[dict], str | None, int]:
    """One share-feed page: the member's own posts, the next page's token, and how many
    updates the page held (plain reposts count, so only an empty page ends the feed).
    """

    return _posts_by(
        payload,
        lambda attribute: attribute.get("*miniProfile") == f"urn:li:fs_miniProfile:{profile_id}",
    )


def company_posts(payload, company_id: str) -> tuple[list[dict], str | None, int]:
    """One page of a company page's feed: the company's own posts, as own_posts gives them."""

    def is_company(attribute):
        found = COMPANY_URN.fullmatch(str(attribute.get("*miniCompany") or ""))
        return bool(found) and found[1] == company_id

    return _posts_by(payload, is_company)


def company_id_of(payload) -> str:
    """The number LinkedIn knows a company page by, from the answer to its address's name."""

    data, _by_urn = _index(payload)
    refs = data.get("*elements")
    if not isinstance(refs, list):
        raise CollectionError("unsupported_contract")
    found = COMPANY_URN.fullmatch(str(refs[0])) if len(refs) == 1 else None
    if not found:
        raise CollectionError("page_not_found")
    return found[1]


def _posts_by(payload, is_author) -> tuple[list[dict], str | None, int]:

    data, by_urn = _index(payload)
    # The page after the last one comes back with paging and no elements at all.
    refs = data.get("*elements", [] if isinstance(data.get("paging"), dict) else None)
    if not isinstance(refs, list):
        raise CollectionError("unsupported_contract")
    metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    token = metadata.get("paginationToken")
    posts = []
    for ref in refs:
        update = by_urn.get(ref)
        if not isinstance(update, dict):
            continue
        meta = update.get("updateMetadata") or {}
        activity = meta.get("urn") if isinstance(meta, dict) else None
        if not isinstance(activity, str) or not ACTIVITY.fullmatch(activity):
            continue
        # A plain repost names the original author as its actor, so it fails this check; a
        # repost with the member's own words is their post, with its own reactions.
        actor = update.get("actor") if isinstance(update.get("actor"), dict) else {}
        name = actor.get("name") if isinstance(actor.get("name"), dict) else {}
        if not any(
            isinstance(attribute, dict) and is_author(attribute)
            for attribute in name.get("attributes") or []
        ):
            continue
        detail = by_urn.get(update.get("*socialDetail")) or {}
        thread = detail.get("urn")
        if not isinstance(thread, str) or not THREAD.fullmatch(thread):
            continue
        counts = by_urn.get(detail.get("*totalSocialActivityCounts")) or {}
        commentary = update.get("commentary") if isinstance(update.get("commentary"), dict) else {}
        text = commentary.get("text") if isinstance(commentary.get("text"), dict) else {}
        posts.append(
            {
                "activity_urn": activity,
                "thread_urn": thread,
                "published_at": posted_at(activity).isoformat(),
                "excerpt": clean(text.get("text"))[:280],
                "reactions": counts.get("numLikes")
                if type(counts.get("numLikes")) is int
                else None,
                "comments": (
                    counts.get("numComments") if type(counts.get("numComments")) is int else None
                ),
            }
        )
    return posts, token if isinstance(token, str) and len(token) <= 500 else None, len(refs)


def reactions_page(payload, *, start: int, profile_id: str) -> tuple[list[dict], int]:
    """One page of a post's reactions: the people who reacted, and the post's total."""

    data, by_urn = _index(payload)
    paging, refs = data.get("paging"), data.get("*elements")
    if (
        not isinstance(paging, dict)
        or paging.get("start") != start
        or type(paging.get("total")) is not int
        or not isinstance(refs, list)
        or len(refs) > REACTIONS_PAGE
    ):
        raise CollectionError("unsupported_contract")
    people = []
    for ref in refs:
        reaction = by_urn.get(ref)
        if not isinstance(reaction, dict):
            continue
        union = reaction.get("actorUnion") if isinstance(reaction.get("actorUnion"), dict) else {}
        actor = reaction.get("actorUrn") or union.get("profileUrn")
        # Pages and companies react too; only people become records.
        if not isinstance(actor, str) or not actor.startswith("urn:li:fsd_profile:"):
            continue
        member = actor.rsplit(":", 1)[1]
        if not MEMBER_ID.fullmatch(member) or member == profile_id:
            continue
        lockup = reaction.get("reactorLockup")
        lockup = lockup if isinstance(lockup, dict) else {}

        def text(key, limit, lockup=lockup):
            value = lockup.get(key)
            return clean(value.get("text"))[:limit] if isinstance(value, dict) else ""

        degree = DEGREE.fullmatch(text("label", 20).lstrip("·• "))
        kind = reaction.get("reactionType")
        people.append(
            {
                "member": member,
                "name": text("title", 200),
                "headline": text("subtitle", 1000),
                "degree": degree[1] if degree else None,
                "reaction": kind if isinstance(kind, str) and REACTION.fullmatch(kind) else None,
            }
        )
    return people, paging["total"]


async def _sleep(gap, sleep):
    await sleep(_RANDOM.uniform(*gap))


async def _me(client, session, actor) -> str:
    me = await _get(client, session, "/voyager/api/me")
    if not identity_matches(me, actor):
        raise CollectionError("account_changed")
    return own_profile_id(me)


async def read_posts(
    session,
    actor,
    *,
    client,
    now: datetime,
    window_days: int = WINDOW_DAYS,
    limit: int = MAX_POSTS,
    gap=GAP_SECONDS,
    sleep=asyncio.sleep,
) -> dict:
    """The member's own posts from the last window_days, newest first, at most limit."""

    profile_id = await _me(client, session, actor)

    async def page_of(start, token):
        params = {
            "count": str(FEED_PAGE),
            "includeLongTermHistory": "true",
            "moduleKey": "member-shares:phone",
            "numComments": "0",
            "numLikes": "0",
            "profileUrn": f"urn:li:fsd_profile:{profile_id}",
            "q": "memberShareFeed",
            "start": str(start),
        }
        if token:
            params["paginationToken"] = token
        payload = await _get(
            client,
            session,
            "/voyager/api/identity/profileUpdatesV2",
            params,
            request_headers=_headers(
                session,
                page="d_flagship3_profile_view_base",
                referer=f"{ORIGIN}/in/{quote(profile_id)}/recent-activity/all/",
            ),
        )
        return own_posts(payload, profile_id)

    return await _recent(
        page_of, FEED_PAGE, now=now, window_days=window_days, limit=limit, gap=gap, sleep=sleep
    )


async def read_company_posts(
    session,
    actor,
    *,
    client,
    company: str,
    now: datetime,
    window_days: int = WINDOW_DAYS,
    limit: int = MAX_POSTS,
    gap=GAP_SECONDS,
    sleep=asyncio.sleep,
) -> dict:
    """A company page's own posts from the last window_days, newest first, at most limit.
    `company` is the page's name in its address, or its number."""

    if not isinstance(company, str) or not COMPANY_SLUG.fullmatch(company):
        raise CollectionError("unsupported_contract")
    await _me(client, session, actor)
    page_headers = {
        "page": "d_flagship3_company_posts",
        "referer": f"{ORIGIN}/company/{quote(unquote(company))}/posts/",
    }
    company_id = company
    if not company.isdigit():
        await _sleep(gap, sleep)
        company_id = company_id_of(
            await _get(
                client,
                session,
                "/voyager/api/organization/companies",
                {"q": "universalName", "universalName": unquote(company)},
                request_headers=_headers(session, **page_headers),
            )
        )

    async def page_of(start, token):
        params = {
            "companyIdOrUniversalName": company_id,
            "count": str(COMPANY_FEED_PAGE),
            "moduleKey": "ORGANIZATION_MEMBER_FEED_DESKTOP",
            "numComments": "0",
            "numLikes": "0",
            "q": "companyRelevanceFeed",
            "start": str(start),
        }
        if token:
            params["paginationToken"] = token
        payload = await _get(
            client,
            session,
            "/voyager/api/organization/updatesV2",
            params,
            request_headers=_headers(session, **page_headers),
        )
        return company_posts(payload, company_id)

    # LinkedIn orders a page's feed by relevance, so an old post doesn't end the read.
    return await _recent(
        page_of,
        COMPANY_FEED_PAGE,
        now=now,
        window_days=window_days,
        limit=limit,
        gap=gap,
        sleep=sleep,
        newest_first=False,
    )


async def _recent(page_of, size, *, now, window_days, limit, gap, sleep, newest_first=True) -> dict:
    """The posts of the last window_days from a feed's pages, newest first, at most limit."""

    cutoff = now - timedelta(days=window_days)
    found, token, complete = {}, None, False
    for page in range(MAX_FEED_PAGES):
        await _sleep(gap, sleep)
        posts, token, seen = await page_of(page * size, token)
        recent = [p for p in posts if datetime.fromisoformat(p["published_at"]) >= cutoff]
        for post in recent:
            found.setdefault(post["activity_urn"], post)
        # A pinned post can sit above older ones, so only a page with nothing recent ends it.
        ended = newest_first and posts and not recent
        if not seen or not token or ended or len(found) >= limit:
            complete = True
            break
    posts = sorted(found.values(), key=lambda p: p["published_at"], reverse=True)[:limit]
    return {"posts": posts, "complete": complete}


async def read_reactions(
    session,
    actor,
    *,
    client,
    activity_urn: str,
    thread_urn: str,
    start: int = 0,
    pages: int = REACTION_PAGES_PER_READ,
    gap=GAP_SECONDS,
    sleep=asyncio.sleep,
) -> dict:
    """Up to pages pages of one post's reactions from start; next_start says where to go on."""

    if not THREAD.fullmatch(thread_urn) or not ACTIVITY.fullmatch(activity_urn):
        raise CollectionError("unsupported_contract")
    if not isinstance(start, int) or start < 0 or start % REACTIONS_PAGE:
        raise CollectionError("unsupported_contract")
    profile_id = await _me(client, session, actor)
    people, total, position = [], None, start
    for _ in range(max(1, min(pages, REACTION_PAGES_PER_READ))):
        if position >= MAX_REACTIONS:
            break
        await _sleep(gap, sleep)
        payload = await _get(
            client,
            session,
            "/voyager/api/voyagerSocialDashReactions",
            {
                "count": str(REACTIONS_PAGE),
                "q": "reactionType",
                "start": str(position),
                "threadUrn": thread_urn,
            },
            request_headers=_headers(
                session,
                page="d_flagship3_detail_base",
                referer=f"{ORIGIN}/feed/update/{activity_urn}/",
            ),
        )
        found, total = reactions_page(payload, start=position, profile_id=profile_id)
        people.extend(found)
        position += REACTIONS_PAGE
        if position >= total:
            break
    more = total is not None and position < min(total, MAX_REACTIONS)
    return {
        "people": people,
        "total": total,
        "next_start": position if more else None,
        "capped": total is not None and total > MAX_REACTIONS,
    }
