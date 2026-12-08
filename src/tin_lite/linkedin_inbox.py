"""Read a member's LinkedIn inbox conversations and messages with their saved session.

Each read starts with the same /me check the other readers make, then GETs on
www.linkedin.com, the requests LinkedIn's web messaging client makes:
- the inbox list, `GET /voyager/api/messaging/conversations` (`keyVersion=LEGACY_INBOX`),
  newest activity first, paged with `createdBefore` until conversations fall older than the
  requested window;
- each active conversation's messages, `GET /voyager/api/messaging/conversations/<id>/events`
  (`keyVersion=LEGACY_INBOX`), newest first, paged with `createdBefore` until messages fall
  older than the requested window.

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
    _index,
    _me,
    _sleep,
)
from tin_lite.linkedin_session import _get

ORIGIN = "https://www.linkedin.com"
REFERER = f"{ORIGIN}/messaging/"
PAGE = "d_flagship3_messaging"
CONVERSATIONS_PATH = "/voyager/api/messaging/conversations"
CONVERSATIONS_PAGE = 20
# Pages of conversations per sandbox read (up to 100 conversations).
CONVERSATIONS_PAGES_PER_READ = 5
MESSAGES_PAGE = 20
# Pages per single conversation inside one sandbox read (up to 100 messages in the window).
MAX_PAGES_PER_CONVERSATION = 5
# Total HTTP requests per message batch read, with pauses: stays well within five minutes.
MESSAGE_REQUESTS = 24
CONVERSATIONS_PER_BATCH = 12
CONVERSATION_ID = re.compile(r"[A-Za-z0-9_.~:-]{1,200}")
MESSAGE_ID = re.compile(r"[A-Za-z0-9_.~:,()-]{1,250}")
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
    """Extract the path-safe conversation ID from a LinkedIn conversation URN."""
    if not isinstance(urn, str) or not urn:
        return None
    # urn:li:fs_conversation:2-abc... -> 2-abc...
    if urn.startswith("urn:li:fs_conversation:"):
        ident = urn.removeprefix("urn:li:fs_conversation:")
    # urn:li:msg_conversation:(urn:li:fsd_profile:ACo...,2-abc...) -> 2-abc...
    elif urn.startswith("urn:li:msg_conversation:(") and urn.endswith(")"):
        inner = urn[len("urn:li:msg_conversation:(") : -1]
        ident = inner.rsplit(",", 1)[-1]
    else:
        return None
    return ident if CONVERSATION_ID.fullmatch(ident) else None


def _event_id(urn) -> str | None:
    if not isinstance(urn, str) or not urn:
        return None
    for prefix in ("urn:li:fs_event:", "urn:li:msg_message:"):
        if urn.startswith(prefix):
            ident = urn.removeprefix(prefix)
            if MESSAGE_ID.fullmatch(ident):
                return ident
    return None


def _member_from_urn(urn) -> str | None:
    if not isinstance(urn, str):
        return None
    for prefix in ("urn:li:fs_miniProfile:", "urn:li:fsd_profile:"):
        if urn.startswith(prefix):
            member = urn.removeprefix(prefix)
            if MEMBER_ID.fullmatch(member):
                return member
    return None


def _resolve(value, by_urn: dict[str, dict]) -> dict | None:
    if isinstance(value, str):
        found = by_urn.get(value)
        return found if isinstance(found, dict) else None
    return value if isinstance(value, dict) else None


def _participant(raw, by_urn: dict[str, dict]) -> Participant | None:
    """Resolve one MessagingMember (or miniProfile) into a Participant."""
    item = _resolve(raw, by_urn)
    if not item:
        return None
    # Unwrap union wrapper like {"com.linkedin.voyager.messaging.MessagingMember": {...}}.
    if "com.linkedin.voyager.messaging.MessagingMember" in item:
        item = _resolve(item["com.linkedin.voyager.messaging.MessagingMember"], by_urn)
        if not item:
            return None
    mini = _resolve(item.get("*miniProfile") or item.get("miniProfile"), by_urn)
    if mini is None and (
        isinstance(item.get("firstName"), str) or isinstance(item.get("lastName"), str)
    ):
        mini = item
    if not mini:
        # Handle company/organization senders if present.
        company = _resolve(item.get("*miniCompany") or item.get("miniCompany"), by_urn)
        if company and isinstance(company.get("name"), str) and company["name"].strip():
            return Participant(name=_line(company["name"], 300))
        return None
    member = _member_from_urn(mini.get("entityUrn"))
    first = _line(mini.get("firstName"), 150)
    last = _line(mini.get("lastName"), 150)
    name = " ".join(part for part in (first, last) if part) or "LinkedIn member"
    raw_slug = mini.get("publicIdentifier")
    slug = (
        raw_slug
        if isinstance(raw_slug, str) and raw_slug != "UNKNOWN" and SLUG.fullmatch(raw_slug)
        else None
    )
    url = f"{ORIGIN}/in/{slug}/" if slug else None
    headline = _line(mini.get("occupation") or mini.get("headline") or "", 1000)
    return Participant(member=member, slug=slug, name=name[:300], headline=headline, url=url)


def _elements(payload) -> tuple[list, dict[str, dict]]:
    """Return the page's elements list and URN lookup table, refusing unrecognised shapes."""
    data, by_urn = _index(payload)
    refs = data.get("*elements")
    if isinstance(refs, list):
        return refs, by_urn
    inline = data.get("elements")
    if isinstance(inline, list):
        return inline, by_urn
    raise CollectionError("unsupported_contract")


def conversations_page(
    payload,
    *,
    profile_id: str | None = None,
) -> tuple[list[tuple[int, dict]], int, int | None]:
    """Parse one inbox conversations page.

    Returns ([(last_activity_ms, Conversation dict), ...], skipped_count, oldest_ms).
    """
    refs, by_urn = _elements(payload)
    found: list[tuple[int, dict]] = []
    skipped = 0
    oldest_ms: int | None = None
    for ref in refs:
        item = _resolve(ref, by_urn)
        if not item:
            skipped += 1
            continue
        conv_id = _conversation_id(item.get("entityUrn"))
        activity_ms = _when_ms(item.get("lastActivityAt"))
        if conv_id is None or activity_ms is None:
            skipped += 1
            continue
        if oldest_ms is None or activity_ms < oldest_ms:
            oldest_ms = activity_ms
        raw_participants = item.get("*participants")
        if not isinstance(raw_participants, list):
            raw_participants = item.get("participants")
        participants: list[Participant] = []
        seen_members: set[str] = set()
        if isinstance(raw_participants, list):
            for part_ref in raw_participants:
                person = _participant(part_ref, by_urn)
                if person is None:
                    continue
                if profile_id and person.member == profile_id:
                    continue
                if person.member and person.member in seen_members:
                    continue
                if person.member:
                    seen_members.add(person.member)
                participants.append(person)
                if len(participants) >= PARTICIPANTS_MAX:
                    break
        unread_raw = item.get("unreadCount")
        unread_count = unread_raw if type(unread_raw) is int and unread_raw >= 0 else 0
        read_flag = item.get("read") if isinstance(item.get("read"), bool) else unread_count == 0
        muted = item.get("muted") is True
        group_chat = item.get("groupChat") is True or len(participants) > 1
        title = _line(item.get("title"), 300) or None
        conversation = Conversation(
            id=conv_id,
            url=f"{ORIGIN}/messaging/thread/{conv_id}/",
            title=title,
            group_chat=group_chat,
            unread_count=unread_count,
            read=read_flag,
            muted=muted,
            participants=participants,
            last_activity_at=_iso(activity_ms),
        )
        found.append((activity_ms, conversation.model_dump()))
    return found, skipped, oldest_ms


def _message_content(event: dict) -> dict | None:
    content = event.get("eventContent")
    if not isinstance(content, dict):
        return None
    wrapped = content.get("com.linkedin.voyager.messaging.event.MessageEvent")
    if isinstance(wrapped, dict):
        return wrapped
    # Some responses put attributedBody/body directly inside eventContent.
    if any(k in content for k in ("attributedBody", "body", "subject", "attachments")):
        return content
    return None


def _attachments(content: dict) -> list[Attachment]:
    found: list[Attachment] = []
    for key in ("attachments", "mediaAttachments"):
        items = content.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            name = _line(item.get("name") or item.get("title") or "", 300)
            media_type = _line(item.get("mediaType") or item.get("type") or "", 120) or None
            url = _clean_url(item.get("reference") or item.get("url"))
            if name or media_type or url:
                found.append(Attachment(name=name, media_type=media_type, url=url))
            if len(found) >= ATTACHMENTS_MAX:
                return found
    return found


def events_page(
    payload,
    *,
    profile_id: str | None = None,
) -> tuple[list[tuple[int, dict]], int | None, int]:
    """Parse one conversation's events page.

    Returns ([(created_ms, Message dict), ...], oldest_ms, raw_element_count).
    """
    refs, by_urn = _elements(payload)
    found: list[tuple[int, dict]] = []
    oldest_ms: int | None = None
    for ref in refs:
        event = _resolve(ref, by_urn)
        if not event:
            continue
        created_ms = _when_ms(event.get("createdAt"))
        if created_ms is None:
            continue
        if oldest_ms is None or created_ms < oldest_ms:
            oldest_ms = created_ms
        msg_id = _event_id(event.get("entityUrn"))
        if msg_id is None:
            continue
        content = _message_content(event)
        if content is None:
            continue
        attributed = content.get("attributedBody")
        raw_body = (
            attributed.get("text")
            if isinstance(attributed, dict) and isinstance(attributed.get("text"), str)
            else content.get("body")
        )
        body = _text(raw_body, BODY_MAX)
        subject = _line(content.get("subject"), 300) or None
        attachments = _attachments(content)
        if not body and not subject and not attachments:
            continue
        sender = _participant(event.get("*from") or event.get("from"), by_urn)
        if sender is not None and sender.member and profile_id:
            direction: Literal["inbound", "outbound", "unknown"] = (
                "outbound" if sender.member == profile_id else "inbound"
            )
        elif sender is not None:
            direction = "inbound"
        else:
            direction = "unknown"
        raw_subtype = event.get("subtype")
        subtype = _line(raw_subtype, 60) or None if isinstance(raw_subtype, str) else None
        message = Message(
            id=msg_id,
            created_at=_iso(created_ms),
            direction=direction,
            sender=sender,
            subject=subject,
            body=body,
            subtype=subtype,
            attachments=attachments,
        )
        found.append((created_ms, message.model_dump()))
    return found, oldest_ms, len(refs)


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
    conversations: list[dict] = []
    seen_ids: set[str] = set()
    skipped, read, cursor = 0, 0, before_ms
    more = True
    req_headers = _headers(session, page=PAGE, referer=REFERER)
    for _ in range(max(1, min(pages, CONVERSATIONS_PAGES_PER_READ))):
        await _sleep(gap, sleep)
        params = {"keyVersion": "LEGACY_INBOX", "count": str(CONVERSATIONS_PAGE)}
        if cursor is not None:
            params["createdBefore"] = str(cursor)
        payload = await _get(
            client,
            session,
            CONVERSATIONS_PATH,
            params,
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
        if not items or oldest_ms is None or hit_older or oldest_ms < since_ms:
            more = False
            cursor = None
            break
        if cursor is not None and oldest_ms >= cursor:
            # Cursor did not advance; stop rather than loop on the same page.
            more = False
            cursor = None
            break
        cursor = oldest_ms
    return ConversationsResult(
        conversations=conversations,
        pages=read,
        skipped=skipped,
        next_before=cursor if more else None,
        read_at=(now or datetime.now(UTC)).isoformat(),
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
    return MessagesResult(
        conversations=results,
        read_at=(now or datetime.now(UTC)).isoformat(),
    ).model_dump()


async def _conversation_messages(
    session,
    client,
    conv_id: str,
    *,
    since_ms: int,
    profile_id: str | None,
    max_pages: int,
    gap,
    sleep,
) -> tuple[dict, int]:
    """Read up to `max_pages` of events for one conversation since `since_ms`."""
    path = f"{CONVERSATIONS_PATH}/{quote(conv_id, safe='')}/events"
    referer = f"{ORIGIN}/messaging/thread/{conv_id}/"
    req_headers = _headers(session, page=PAGE, referer=referer)
    messages: list[tuple[int, dict]] = []
    seen_ids: set[str] = set()
    cursor: int | None = None
    used = 0
    truncated = False
    for page_num in range(max(1, max_pages)):
        await _sleep(gap, sleep)
        params = {"keyVersion": "LEGACY_INBOX", "count": str(MESSAGES_PAGE)}
        if cursor is not None:
            params["createdBefore"] = str(cursor)
        payload = await _get(client, session, path, params, request_headers=req_headers)
        used += 1
        items, oldest_ms, raw_count = events_page(payload, profile_id=profile_id)
        hit_older = False
        for created_ms, msg in items:
            if created_ms < since_ms:
                hit_older = True
                continue
            if msg["id"] not in seen_ids:
                seen_ids.add(msg["id"])
                messages.append((created_ms, msg))
        if raw_count < MESSAGES_PAGE or oldest_ms is None or hit_older or oldest_ms < since_ms:
            break
        if cursor is not None and oldest_ms >= cursor:
            break
        cursor = oldest_ms
        if page_num + 1 >= max_pages:
            truncated = True
    # Return chronological order (oldest first) for reading and rendering.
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
