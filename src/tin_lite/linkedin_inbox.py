"""Read a member's LinkedIn inbox conversations and messages with their saved session.

Each read starts with the same /me check the other readers make, then GETs on
www.linkedin.com, the GraphQL queries LinkedIn's web messaging client makes
(`/voyager/api/voyagerMessagingGraphQL/graphql`, `accept: application/graphql`):
- the inbox list, `find-conversations-by-category` (`messengerConversations.<id>`, variables
  `category:INBOX,count,mailboxUrn,lastUpdatedBefore`), newest activity first, paged by the
  oldest `lastActivityAt` until conversations fall older than the requested window;
- each active conversation's messages, `get-messages-by-timestamp`
  (`messengerMessages.<id>`, variables `deliveredAt,conversationUrn,countBefore,countAfter`),
  oldest first, paged back by the oldest `deliveredAt` until messages fall older than the
  window.

The REST endpoint `/voyager/api/messaging/conversations` answers 403 since LinkedIn moved its
web client to these queries. The query IDs are the ones LinkedIn's web bundle declares for
those names; when LinkedIn rotates them, the read is refused as `unsupported_contract` and the
IDs here need updating from the bundle (search it for `name:"find-conversations-by-category"`).

A conversation without a valid ID or activity timestamp is counted as skipped, not guessed at.
A list page Tin can't recognise at all is refused as `unsupported_contract`. Within a message
batch, an error on one conversation (other than auth, challenge, rate limit or access denial)
marks that conversation unread and continues with the rest.

Reads wait a random few seconds before every request, like a person reading. This module runs
in the LinkedIn sandbox image, so it imports only the standard library, httpx, pydantic and the
collection and session modules copied beside it.
"""

from __future__ import annotations

import asyncio
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from typing import Literal
from urllib.parse import quote, urlsplit, urlunsplit

import httpx
from pydantic import Field, field_validator

from tin_lite.connection_collection import ClosedModel, CollectionError
from tin_lite.linkedin_engagement import (
    GAP_SECONDS,
    MEMBER_ID,
    _headers,
    _me,
    _sleep,
)
from tin_lite.linkedin_session import _get

ORIGIN = "https://www.linkedin.com"
REFERER = f"{ORIGIN}/messaging/"
PAGE = "d_flagship3_messaging"
GRAPHQL_PATH = "/voyager/api/voyagerMessagingGraphQL/graphql"
# LinkedIn's web bundle: name:"find-conversations-by-category" and "get-messages-by-timestamp".
CONVERSATIONS_QUERY = "messengerConversations.2c3a2692a54a7f639492597d66214aeb"
MESSAGES_QUERY = "messengerMessages.1fa287944f845fac3c97c31780d94b1a"
CONVERSATIONS_PAGE = 20
# Pages of conversations per sandbox read (up to 100 conversations).
CONVERSATIONS_PAGES_PER_READ = 5
MESSAGES_PAGE = 20
# Pages per single conversation inside one sandbox read (up to 100 messages in the window).
MAX_PAGES_PER_CONVERSATION = 5
# Total HTTP requests per message batch read, with pauses: stays well within five minutes.
MESSAGE_REQUESTS = 24
CONVERSATIONS_PER_BATCH = 12
# Thread and message IDs are "2-" plus base64 with "=" padding (2-MTc0...==).
CONVERSATION_ID = re.compile(r"[A-Za-z0-9_.~:=+-]{1,200}")
MESSAGE_ID = re.compile(r"[A-Za-z0-9_.~:,()=+-]{1,250}")
SLUG = re.compile(r"[^\s/?#\\%]{1,100}")
BODY_MAX = 4000
ATTACHMENTS_MAX = 10
PARTICIPANTS_MAX = 50
STOPS = frozenset(
    {"session_expired", "account_changed", "challenge", "rate_limited", "access_denied"}
)


class Participant(ClosedModel):
    member: str | None = Field(default=None, max_length=100)
    slug: str | None = Field(default=None, max_length=100)
    name: str = Field(max_length=300)
    headline: str = Field(default="", max_length=1000)
    url: str | None = Field(default=None, max_length=500)

    @field_validator("member")
    @classmethod
    def member_valid(cls, value):
        if value is not None and not MEMBER_ID.fullmatch(value):
            raise ValueError("member")
        return value

    @field_validator("slug")
    @classmethod
    def slug_valid(cls, value):
        if value is not None and not SLUG.fullmatch(value):
            raise ValueError("slug")
        return value


class Attachment(ClosedModel):
    name: str = Field(default="", max_length=300)
    media_type: str | None = Field(default=None, max_length=120)
    url: str | None = Field(default=None, max_length=1000)


class Message(ClosedModel):
    id: str
    created_at: str = Field(max_length=40)
    direction: Literal["inbound", "outbound", "unknown"]
    sender: Participant | None = None
    subject: str | None = Field(default=None, max_length=300)
    body: str = Field(max_length=BODY_MAX)
    subtype: str | None = Field(default=None, max_length=60)
    attachments: list[Attachment] = Field(default_factory=list, max_length=ATTACHMENTS_MAX)

    @field_validator("id")
    @classmethod
    def id_valid(cls, value):
        if not MESSAGE_ID.fullmatch(value):
            raise ValueError("id")
        return value


class Conversation(ClosedModel):
    id: str
    url: str = Field(max_length=300)
    title: str | None = Field(default=None, max_length=300)
    group_chat: bool = False
    unread_count: int = Field(default=0, ge=0)
    read: bool = True
    muted: bool = False
    participants: list[Participant] = Field(default_factory=list, max_length=PARTICIPANTS_MAX)
    last_activity_at: str = Field(max_length=40)

    @field_validator("id")
    @classmethod
    def id_valid(cls, value):
        if not CONVERSATION_ID.fullmatch(value):
            raise ValueError("id")
        return value


class ConversationsResult(ClosedModel):
    """What a conversation-list read hands back to Tin; the controller checks it before using it."""

    conversations: list[Conversation] = Field(
        max_length=CONVERSATIONS_PAGE * CONVERSATIONS_PAGES_PER_READ
    )
    pages: int = Field(ge=0)
    skipped: int = Field(ge=0)
    # Millisecond timestamp cursor for the next page, or None once the window or inbox ends.
    next_before: int | None = Field(default=None, ge=0)
    read_at: str = Field(max_length=40)


class ConversationMessages(ClosedModel):
    id: str
    messages: list[Message] = Field(
        default_factory=list, max_length=MESSAGES_PAGE * MAX_PAGES_PER_CONVERSATION
    )
    truncated: bool = False
    unread: str | None = Field(default=None, max_length=40)

    @field_validator("id")
    @classmethod
    def id_valid(cls, value):
        if not CONVERSATION_ID.fullmatch(value):
            raise ValueError("id")
        return value


class MessagesResult(ClosedModel):
    conversations: list[ConversationMessages] = Field(max_length=MESSAGE_REQUESTS)
    read_at: str = Field(max_length=40)


def _text(value, limit: int) -> str:
    """LinkedIn's words as written: NFC, line breaks kept, other control characters dropped."""
    if not isinstance(value, str):
        return ""
    value = unicodedata.normalize("NFC", value)
    value = "".join(c for c in value if c in "\n\t" or unicodedata.category(c) != "Cc")
    return value.strip()[:limit]


def _line(value, limit: int) -> str:
    return " ".join(_text(value, limit * 2).split())[:limit]


def _clean_url(value) -> str | None:
    if not isinstance(value, str) or not value.startswith("https://"):
        return None
    parts = urlsplit(value)
    if parts.netloc.endswith("linkedin.com"):
        return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))[:500]
    return value[:1000]


def _when_ms(value) -> int | None:
    if type(value) is not int or not 946_684_800_000 <= value <= 4_102_444_800_000:
        return None
    return value


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).isoformat()


def _conversation_id(urn) -> str | None:
    """The thread ID (2-...==) from urn:li:msg_conversation:(urn:li:fsd_profile:ACo...,2-...==)."""
    if not isinstance(urn, str) or not (
        urn.startswith("urn:li:msg_conversation:(") and urn.endswith(")")
    ):
        return None
    ident = urn[len("urn:li:msg_conversation:(") : -1].rsplit(",", 1)[-1]
    return ident if CONVERSATION_ID.fullmatch(ident) else None


def conversation_urn(profile_id: str, conversation_id: str) -> str:
    return f"urn:li:msg_conversation:(urn:li:fsd_profile:{profile_id},{conversation_id})"


def _message_id(message: dict) -> str | None:
    """The message ID (2-...==) from backendUrn urn:li:messagingMessage:2-...==."""
    urn = message.get("backendUrn")
    if not isinstance(urn, str) or not urn.startswith("urn:li:messagingMessage:"):
        return None
    ident = urn.removeprefix("urn:li:messagingMessage:")
    return ident if MESSAGE_ID.fullmatch(ident) else None


def _member_from_urn(urn) -> str | None:
    if not isinstance(urn, str) or not urn.startswith("urn:li:fsd_profile:"):
        return None
    member = urn.removeprefix("urn:li:fsd_profile:")
    return member if MEMBER_ID.fullmatch(member) else None


def _words(value) -> str:
    """A GraphQL text value: {"text": "..."} or a plain string."""
    if isinstance(value, dict):
        value = value.get("text")
    return value if isinstance(value, str) else ""


def _participant(raw) -> Participant | None:
    """One messaging participant: a member, or an organization (company pages, sponsored)."""
    if not isinstance(raw, dict):
        return None
    member = _member_from_urn(raw.get("hostIdentityUrn"))
    kind = raw.get("participantType")
    kind = kind if isinstance(kind, dict) else {}
    person = kind.get("member")
    if isinstance(person, dict):
        first = _line(_words(person.get("firstName")), 150)
        last = _line(_words(person.get("lastName")), 150)
        url = _clean_url(person.get("profileUrl"))
        slug = None
        if url and url.startswith(f"{ORIGIN}/in/"):
            candidate = url.removeprefix(f"{ORIGIN}/in/").strip("/")
            # Member-ID links (/in/ACo...) aren't a public slug.
            if SLUG.fullmatch(candidate) and not MEMBER_ID.fullmatch(candidate):
                slug = candidate
        return Participant(
            member=member,
            slug=slug,
            name=(" ".join(p for p in (first, last) if p) or "LinkedIn member")[:300],
            headline=_line(_words(person.get("headline")), 1000),
            url=url,
        )
    for key in ("organization", "custom", "agent"):
        other = kind.get(key)
        if isinstance(other, dict):
            name = _line(_words(other.get("name")), 300)
            return Participant(member=member, name=name or "LinkedIn")
    return None


def _is_self(raw, profile_id: str | None) -> bool:
    if not isinstance(raw, dict):
        return False
    person = (raw.get("participantType") or {}).get("member") or {}
    if isinstance(person, dict) and person.get("distance") == "SELF":
        return True
    return bool(profile_id) and _member_from_urn(raw.get("hostIdentityUrn")) == profile_id


def _finder(payload, name: str) -> list:
    """The elements of one GraphQL finder answer, refusing shapes Tin doesn't recognise."""
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        raise CollectionError("unsupported_contract")
    found = payload["data"].get(name)
    if not isinstance(found, dict) or not isinstance(found.get("elements"), list):
        raise CollectionError("unsupported_contract")
    return found["elements"]


def conversations_page(
    payload,
    *,
    profile_id: str | None = None,
) -> tuple[list[tuple[int, dict]], int, int | None]:
    """Parse one inbox conversations page (messengerConversationsByCategory).

    Returns ([(last_activity_ms, Conversation dict), ...], skipped_count, oldest_ms).
    """
    found: list[tuple[int, dict]] = []
    skipped = 0
    oldest_ms: int | None = None
    for item in _finder(payload, "messengerConversationsByCategory"):
        if not isinstance(item, dict):
            skipped += 1
            continue
        conv_id = _conversation_id(item.get("entityUrn"))
        activity_ms = _when_ms(item.get("lastActivityAt"))
        if conv_id is None or activity_ms is None:
            skipped += 1
            continue
        if oldest_ms is None or activity_ms < oldest_ms:
            oldest_ms = activity_ms
        participants: list[Participant] = []
        seen: set[str] = set()
        raw_participants = item.get("conversationParticipants")
        for raw in raw_participants if isinstance(raw_participants, list) else []:
            if _is_self(raw, profile_id):
                continue
            person = _participant(raw)
            if person is None or (person.member and person.member in seen):
                continue
            if person.member:
                seen.add(person.member)
            participants.append(person)
            if len(participants) >= PARTICIPANTS_MAX:
                break
        unread_raw = item.get("unreadCount")
        unread_count = unread_raw if type(unread_raw) is int and unread_raw >= 0 else 0
        read_flag = item.get("read") if isinstance(item.get("read"), bool) else unread_count == 0
        url = _clean_url(item.get("conversationUrl"))
        if not url or not url.startswith(f"{ORIGIN}/messaging/thread/"):
            url = f"{ORIGIN}/messaging/thread/{conv_id}/"
        conversation = Conversation(
            id=conv_id,
            url=url[:300],
            title=_line(_words(item.get("title")), 300) or None,
            group_chat=item.get("groupChat") is True or len(participants) > 1,
            unread_count=unread_count,
            read=read_flag,
            muted=item.get("notificationStatus") == "MUTE",
            participants=participants,
            last_activity_at=_iso(activity_ms),
        )
        found.append((activity_ms, conversation.model_dump()))
    return found, skipped, oldest_ms


def _attachments(message: dict) -> tuple[list[Attachment], str | None]:
    """Files and shared items in renderContent; a sponsored message is marked by its subtype."""
    found: list[Attachment] = []
    subtype = None
    items = message.get("renderContent")
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        file = item.get("file")
        if isinstance(file, dict):
            found.append(
                Attachment(
                    name=_line(file.get("name"), 300),
                    media_type=_line(file.get("mediaType"), 120) or None,
                    url=_clean_url(file.get("url")),
                )
            )
        shared = item.get("hostUrnData")
        if isinstance(shared, dict) and isinstance(shared.get("type"), str):
            found.append(Attachment(name=_line(shared["type"], 300), media_type="linkedin/shared"))
        external = item.get("externalMedia")
        if isinstance(external, dict):
            found.append(
                Attachment(
                    name=_line(_words(external.get("title")), 300),
                    url=_clean_url(external.get("url")),
                )
            )
        if isinstance(item.get("conversationAdsMessageContent"), dict):
            subtype = "sponsored"
        if len(found) >= ATTACHMENTS_MAX:
            break
    return found[:ATTACHMENTS_MAX], subtype


def messages_page(
    payload,
    *,
    profile_id: str | None = None,
) -> tuple[list[tuple[int, dict]], int | None, int]:
    """Parse one page of a conversation's messages (messengerMessagesByAnchorTimestamp).

    Returns ([(delivered_ms, Message dict), ...], oldest_ms, raw_element_count).
    """
    elements = _finder(payload, "messengerMessagesByAnchorTimestamp")
    found: list[tuple[int, dict]] = []
    oldest_ms: int | None = None
    for message in elements:
        if not isinstance(message, dict):
            continue
        delivered_ms = _when_ms(message.get("deliveredAt"))
        if delivered_ms is None:
            continue
        if oldest_ms is None or delivered_ms < oldest_ms:
            oldest_ms = delivered_ms
        msg_id = _message_id(message)
        if msg_id is None:
            continue
        body = _text(_words(message.get("body")), BODY_MAX) or _text(
            message.get("renderContentFallbackText"), BODY_MAX
        )
        subject = _line(message.get("subject"), 300) or None
        attachments, subtype = _attachments(message)
        if not body and not subject and not attachments:
            continue
        raw_sender = message.get("actor") if isinstance(message.get("actor"), dict) else None
        raw_sender = raw_sender or message.get("sender")
        sender_member = (
            _member_from_urn(raw_sender.get("hostIdentityUrn"))
            if isinstance(raw_sender, dict)
            else None
        )
        sender = _participant(raw_sender)
        if sender_member and profile_id:
            direction: Literal["inbound", "outbound", "unknown"] = (
                "outbound" if sender_member == profile_id else "inbound"
            )
        else:
            direction = "inbound" if sender is not None else "unknown"
        found.append(
            (
                delivered_ms,
                Message(
                    id=msg_id,
                    created_at=_iso(delivered_ms),
                    direction=direction,
                    sender=sender,
                    subject=subject,
                    body=body,
                    subtype=subtype,
                    attachments=attachments,
                ).model_dump(),
            )
        )
    return found, oldest_ms, len(elements)


def _variables(**values) -> str:
    """Rest.li-style GraphQL variables, as LinkedIn's client sends them: (key:value,...)."""
    return "(" + ",".join(f"{key}:{value}" for key, value in values.items()) + ")"


def _graphql_path(query: str, variables: str) -> str:
    return f"{GRAPHQL_PATH}?queryId={query}&variables={variables}"


def _graphql_headers(session, referer: str) -> dict:
    result = _headers(session, page=PAGE, referer=referer)
    result["accept"] = "application/graphql"
    return result


async def read_conversations(
    session,
    actor,
    *,
    client,
    since_ms: int,
    before_ms: int | None = None,
    pages: int = CONVERSATIONS_PAGES_PER_READ,
    gap=GAP_SECONDS,
    sleep=asyncio.sleep,
    now=None,
) -> dict:
    """Read up to `pages` pages of inbox conversations active at or after `since_ms`."""
    if _when_ms(since_ms) is None:
        raise CollectionError("unsupported_contract")
    if before_ms is not None and _when_ms(before_ms) is None:
        raise CollectionError("unsupported_contract")
    profile_id = await _me(client, session, actor)
    mailbox = quote(f"urn:li:fsd_profile:{profile_id}", safe="")
    now = now or datetime.now(UTC)
    conversations: list[dict] = []
    seen_ids: set[str] = set()
    skipped, read = 0, 0
    cursor = before_ms if before_ms is not None else int(now.timestamp() * 1000) + 60_000
    more = True
    req_headers = _graphql_headers(session, REFERER)
    for _ in range(max(1, min(pages, CONVERSATIONS_PAGES_PER_READ))):
        await _sleep(gap, sleep)
        variables = _variables(
            category="INBOX",
            count=CONVERSATIONS_PAGE,
            mailboxUrn=mailbox,
            lastUpdatedBefore=cursor,
        )
        payload = await _get(
            client,
            session,
            _graphql_path(CONVERSATIONS_QUERY, variables),
            request_headers=req_headers,
        )
        items, page_skipped, oldest_ms = conversations_page(payload, profile_id=profile_id)
        skipped += page_skipped
        read += 1
        hit_older = False
        for activity_ms, conv in items:
            if activity_ms < since_ms:
                hit_older = True
                continue
            if conv["id"] not in seen_ids:
                seen_ids.add(conv["id"])
                conversations.append(conv)
        if (
            len(items) + page_skipped < CONVERSATIONS_PAGE
            or oldest_ms is None
            or hit_older
            or oldest_ms < since_ms
            # The cursor did not move: stop rather than read the same page again.
            or oldest_ms >= cursor
        ):
            more = False
            break
        cursor = oldest_ms
    return ConversationsResult(
        conversations=conversations,
        pages=read,
        skipped=skipped,
        next_before=cursor if more else None,
        read_at=now.isoformat(),
    ).model_dump()


async def read_messages(
    session,
    actor,
    *,
    client,
    conversation_ids: list[str],
    since_ms: int,
    gap=GAP_SECONDS,
    sleep=asyncio.sleep,
    now=None,
) -> dict:
    """Read messages at or after `since_ms` for a batch of conversations within
    MESSAGE_REQUESTS."""
    if (
        not isinstance(conversation_ids, list)
        or len(conversation_ids) > MESSAGE_REQUESTS
        or _when_ms(since_ms) is None
    ):
        raise CollectionError("unsupported_contract")
    for conv_id in conversation_ids:
        if not isinstance(conv_id, str) or not CONVERSATION_ID.fullmatch(conv_id):
            raise CollectionError("unsupported_contract")
    profile_id = await _me(client, session, actor)
    now = now or datetime.now(UTC)
    remaining = MESSAGE_REQUESTS
    results: list[dict] = []
    for index, conv_id in enumerate(conversation_ids):
        # Reserve at least 1 request for each remaining conversation so one huge thread
        # never starves the rest of the batch.
        left_after = len(conversation_ids) - index - 1
        budget = min(MAX_PAGES_PER_CONVERSATION, max(1, remaining - left_after))
        if remaining <= 0:
            break
        try:
            item, used = await _conversation_messages(
                session,
                client,
                conv_id,
                since_ms=since_ms,
                profile_id=profile_id,
                max_pages=budget,
                anchor_ms=int(now.timestamp() * 1000) + 60_000,
                gap=gap,
                sleep=sleep,
            )
            remaining -= used
        except CollectionError as error:
            if error.code in STOPS:
                raise
            item = {"id": conv_id, "messages": [], "truncated": False, "unread": error.code}
            remaining -= 1
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            item = {"id": conv_id, "messages": [], "truncated": False, "unread": "cloud_failed"}
            remaining -= 1
        results.append(ConversationMessages.model_validate(item).model_dump())
    return MessagesResult(conversations=results, read_at=now.isoformat()).model_dump()


async def _conversation_messages(
    session,
    client,
    conv_id: str,
    *,
    since_ms: int,
    profile_id: str,
    max_pages: int,
    anchor_ms: int,
    gap,
    sleep,
) -> tuple[dict, int]:
    """Read up to `max_pages` pages of one conversation's messages since `since_ms`, newest
    page first."""
    urn = quote(conversation_urn(profile_id, conv_id), safe="")
    req_headers = _graphql_headers(session, f"{ORIGIN}/messaging/thread/{conv_id}/")
    messages: list[tuple[int, dict]] = []
    seen_ids: set[str] = set()
    cursor = anchor_ms
    used = 0
    truncated = False
    for page_num in range(max(1, max_pages)):
        await _sleep(gap, sleep)
        variables = _variables(
            deliveredAt=cursor, conversationUrn=urn, countBefore=MESSAGES_PAGE, countAfter=0
        )
        payload = await _get(
            client,
            session,
            _graphql_path(MESSAGES_QUERY, variables),
            request_headers=req_headers,
        )
        used += 1
        items, oldest_ms, raw_count = messages_page(payload, profile_id=profile_id)
        hit_older = False
        for delivered_ms, msg in items:
            if delivered_ms < since_ms:
                hit_older = True
                continue
            if msg["id"] not in seen_ids:
                seen_ids.add(msg["id"])
                messages.append((delivered_ms, msg))
        if (
            raw_count < MESSAGES_PAGE
            or oldest_ms is None
            or hit_older
            or oldest_ms < since_ms
            or oldest_ms >= cursor
        ):
            break
        cursor = oldest_ms
        if page_num + 1 >= max_pages:
            truncated = True
    # Chronological order (oldest first) for reading and rendering.
    messages.sort(key=lambda pair: (pair[0], pair[1]["id"]))
    return {
        "id": conv_id,
        "messages": [msg for _, msg in messages],
        "truncated": truncated,
        "unread": None,
    }, used


def since_timestamp_ms(days: int, *, now: datetime | None = None) -> int:
    """Millisecond UTC timestamp `days` ago from `now`."""
    return int(((now or datetime.now(UTC)) - timedelta(days=days)).timestamp() * 1000)
