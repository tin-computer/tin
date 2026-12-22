"""LinkedIn messages from a member's LinkedIn to their own connections, sent with their saved
session.

Calls on www.linkedin.com, after the same /me check the readers make:
- a read of the person's top card: their profile ID, first name and whether the member is
  connected to them;
- for a campaign's message, a read of the member's thread with the person (`guard`): the
  conversations active since the run began, newest first, down to that time, and when the
  person's 1:1 thread is among them, its messages since then. Anyone's new message there, the
  person's reply or the member's own, and Tin sends nothing: the run's inbox read is older
  than that message, so the sequence's next step was decided without it;
- one message, sent only when those fresh reads allow it, to LinkedIn's own path for a
  new message (`createMessage` with the person as the recipient). LinkedIn puts it in the
  member's existing thread with that person, or opens one.

The message is the POST this module makes, to one fixed path. An answer that might mean the
message went out is reported as uncertain, so it is never sent again.

This module runs in the LinkedIn sandbox image, so it imports only the standard library,
httpx, pydantic and the collection and session modules copied beside it.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import string
import time
import unicodedata
import uuid
from typing import Literal
from urllib.parse import quote

import httpx
from pydantic import Field, field_validator

from tin_lite.connection_collection import ClosedModel, CollectionError
from tin_lite.linkedin_engagement import MEMBER_ID, ORIGIN, _headers, _me
from tin_lite.linkedin_inbox import (
    CONVERSATIONS_PAGE,
    CONVERSATIONS_QUERY,
    MESSAGES_PAGE,
    MESSAGES_QUERY,
    REFERER,
    STOPS,
    _graphql_headers,
    _graphql_path,
    _variables,
    conversation_urn,
    conversations_page,
    messages_page,
)
from tin_lite.linkedin_invitations import TOP_CARD, relationship_state
from tin_lite.linkedin_session import _get
from tin_lite.linkedin_viewers import SLUG, profile_id_of

CREATE = "/voyager/api/voyagerMessagingDashMessengerMessages?action=createMessage"
# The longest message Tin sends: well inside what LinkedIn takes, and a long first note is
# rarely read anyway.
MESSAGE_LIMIT = 2000
FIRST_NAME = "{first_name}"
GAP_SECONDS = (4.0, 11.0)
THREAD = re.compile(r"urn:li:messagingThread:2-[0-9A-Za-z_=+/-]{1,200}")
MESSAGE = re.compile(r"urn:li:(?:msg_message|messagingMessage):[^\s]{1,400}")
_RANDOM = secrets.SystemRandom()
_TRACKING = string.ascii_letters + string.digits

# What one message came to:
# - sent: LinkedIn took it;
# - not_connected: the fresh read found the member isn't connected to them, so nothing was sent;
# - unknown_person: LinkedIn didn't show this person, so nothing was sent;
# - no_name: the message names them and LinkedIn showed no first name, so nothing was sent;
# - refused: LinkedIn refused this message (it went nowhere);
# - limit: LinkedIn said the account has sent enough for now;
# - uncertain: the message may have gone out; never send it again;
# - moved: someone wrote in the thread since the run began, so nothing was sent;
# - unchecked: the thread couldn't be read to the run's start, so nothing was sent and the
#   message waits to be tried again.
Outcome = Literal[
    "sent",
    "not_connected",
    "unknown_person",
    "no_name",
    "refused",
    "limit",
    "uncertain",
    "moved",
    "unchecked",
]
# LinkedIn's clock and Tin's may differ a little: the thread is read from a little before the
# run began.
SKEW_MS = 120_000
# Runaway guards on the thread read: hundreds of conversations or messages since the run began
# is not a working day. Reaching one leaves the message unchecked, never sent.
GUARD_PAGES = 25
# Tin's own messages to the person the run passes in (their words), so they aren't news.
KNOWN_MAX = 20


class MessageResult(ClosedModel):
    profile: str
    outcome: Outcome
    member: str | None = None
    first_name: str | None = Field(default=None, max_length=100)
    thread: str | None = Field(default=None, max_length=260)
    message: str | None = Field(default=None, max_length=460)

    @field_validator("member")
    @classmethod
    def member_valid(cls, value):
        if value is not None and not MEMBER_ID.fullmatch(value):
            raise ValueError("member")
        return value

    @field_validator("thread")
    @classmethod
    def thread_valid(cls, value):
        if value is not None and not THREAD.fullmatch(value):
            raise ValueError("thread")
        return value


def valid_profile(value) -> bool:
    """A profile ID (ACo…) or a public profile slug, the two ways LinkedIn names a person."""

    return isinstance(value, str) and bool(MEMBER_ID.fullmatch(value) or SLUG.fullmatch(value))


def valid_message(value) -> bool:
    return isinstance(value, str) and 0 < len(value.strip()) and len(value) <= MESSAGE_LIMIT


def render(message: str, first_name: str | None) -> str | None:
    """The message as the person reads it: `{first_name}` becomes their first name. None when
    the message names them and there is no name to put in."""

    if FIRST_NAME not in message:
        return message
    if not first_name:
        return None
    return message.replace(FIRST_NAME, first_name)


def _walk(value):
    if isinstance(value, dict):
        yield value
        for inner in value.values():
            yield from _walk(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _walk(inner)


def first_name_of(payload, member: str) -> str | None:
    """The person's first name on their top card, as LinkedIn shows it."""

    wanted = f"urn:li:fsd_profile:{member}"
    for item in _walk(payload):
        if item.get("entityUrn") != wanted:
            continue
        value = item.get("firstName")
        if isinstance(value, str):
            name = " ".join(unicodedata.normalize("NFC", value).split())[:100]
            return name or None
    return None


async def _sleep(gap, sleep):
    await sleep(_RANDOM.uniform(*gap))


async def _top_card(client, session, profile: str) -> tuple[str | None, str, str | None]:
    """(profile ID, relationship, first name) from the person's top card."""

    payload = await _get(
        client,
        session,
        "/voyager/api/identity/dash/profiles",
        {"q": "memberIdentity", "memberIdentity": profile, "decorationId": TOP_CARD},
        request_headers=_headers(
            session,
            page="d_flagship3_profile_view_base",
            referer=f"{ORIGIN}/in/{quote(profile, safe='-._~')}/",
        ),
    )
    member = profile if MEMBER_ID.fullmatch(profile) else profile_id_of(payload, profile)
    if member is None:
        return None, "unknown", None
    return member, relationship_state(payload, member), first_name_of(payload, member)


def _write_headers(session) -> dict:
    result = _headers(
        session, page="d_flagship3_messaging_conversation_detail", referer=f"{ORIGIN}/messaging/"
    )
    # LinkedIn's own web client sends this body as text, not JSON.
    result["content-type"] = "text/plain;charset=UTF-8"
    result["origin"] = ORIGIN
    return result


def _sent(body) -> tuple[str | None, str | None]:
    """The thread and message LinkedIn says it created, when its answer names them."""

    thread = message = None
    for item in _walk(body):
        value = item.get("backendConversationUrn")
        if thread is None and isinstance(value, str) and THREAD.fullmatch(value):
            thread = value
        value = item.get("backendUrn")
        if message is None and isinstance(value, str) and MESSAGE.fullmatch(value):
            message = value
    return thread, message


async def _post_message(
    client, session, own: str, member: str, text: str, origin_token: str
) -> dict:
    """The one POST: a message to this member, in the member's thread with them.

    Signed out, a checkpoint and a block stop sending, as for reads. A refusal LinkedIn gives
    with a 4xx means nothing went out. Anything else, including no answer, is uncertain.
    """

    body = {
        "message": {
            "body": {"attributes": [], "text": text},
            "renderContentUnions": [],
            "originToken": origin_token,
        },
        "mailboxUrn": f"urn:li:fsd_profile:{own}",
        "trackingId": "".join(_RANDOM.choice(_TRACKING) for _ in range(16)),
        "dedupeByClientGeneratedToken": False,
        "hostRecipientUrns": [f"urn:li:fsd_profile:{member}"],
    }
    try:
        async with client.stream(
            "POST",
            ORIGIN + CREATE,
            content=json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode(),
            headers=_write_headers(session),
            follow_redirects=False,
        ) as response:
            status = response.status_code
            if 300 <= status < 400:
                location = response.headers.get("location", "")
                raise CollectionError(
                    "challenge"
                    if any(v in location for v in ("checkpoint", "challenge"))
                    else "session_expired"
                )
            if status == 401:
                raise CollectionError("session_expired")
            if status in {403, 999}:
                raise CollectionError("access_denied")
            if status == 429:
                return {"outcome": "limit"}
            raw = bytearray()
            async for chunk in response.aiter_bytes():
                raw.extend(chunk)
                if len(raw) > 200_000:
                    break
            text_body = bytes(raw[:200_000]).decode("utf-8", "replace")
            if status in {200, 201}:
                try:
                    parsed = json.loads(text_body) if text_body else {}
                except ValueError:
                    parsed = {}
                thread, message = _sent(parsed)
                return {"outcome": "sent", "thread": thread, "message": message}
            if 400 <= status < 500:
                lowered = text_body.lower()
                if any(word in lowered for word in ("limit", "fuse", "quota")):
                    return {"outcome": "limit"}
                return {"outcome": "refused"}
            return {"outcome": "uncertain"}
    except CollectionError:
        raise
    except Exception:
        return {"outcome": "uncertain"}


def _same(text: str) -> str:
    """Words as LinkedIn shows them: any run of spaces or line breaks as one."""

    return " ".join(unicodedata.normalize("NFC", text).split())


def valid_guard(guard) -> bool:
    if guard is None:
        return True
    if not isinstance(guard, dict) or set(guard) - {"since_ms", "known"}:
        return False
    since = guard.get("since_ms")
    known = guard.get("known", [])
    return (
        type(since) is int
        and 0 < since < 10**14
        and isinstance(known, list)
        and len(known) <= KNOWN_MAX
        and all(valid_message(item) for item in known)
    )


class _Unchecked(Exception):
    """The thread couldn't be read down to the run's start."""


def _left(deadline, clock) -> None:
    if deadline is not None and clock() >= deadline:
        raise _Unchecked


async def _thread_of(
    client, session, own: str, member: str, since_ms: int, *, gap, sleep, deadline, clock
) -> str | None:
    """The member's 1:1 thread with the person when it was active since `since_ms`: the inbox,
    newest activity first, read down to that time."""

    mailbox = quote(f"urn:li:fsd_profile:{own}", safe="")
    cursor = int(time.time() * 1000) + 60_000
    headers = _graphql_headers(session, REFERER)
    for _ in range(GUARD_PAGES):
        _left(deadline, clock)
        await _sleep(gap, sleep)
        variables = _variables(
            category="INBOX", count=CONVERSATIONS_PAGE, mailboxUrn=mailbox, lastUpdatedBefore=cursor
        )
        payload = await _get(
            client, session, _graphql_path(CONVERSATIONS_QUERY, variables), request_headers=headers
        )
        items, skipped, oldest = conversations_page(payload, profile_id=own)
        for activity_ms, conversation in items:
            if activity_ms < since_ms or conversation["group_chat"]:
                continue
            if [p.get("member") for p in conversation["participants"]] == [member]:
                return conversation["id"]
        if (
            len(items) + skipped < CONVERSATIONS_PAGE
            or oldest is None
            or oldest < since_ms
            or oldest >= cursor
        ):
            return None
        cursor = oldest
    raise _Unchecked


async def _news(
    client,
    session,
    own: str,
    thread: str,
    since_ms: int,
    known: set[str],
    *,
    gap,
    sleep,
    deadline,
    clock,
) -> bool:
    """Whether the thread holds a message since `since_ms` that isn't one of Tin's."""

    urn = quote(conversation_urn(own, thread), safe="")
    headers = _graphql_headers(session, f"{ORIGIN}/messaging/thread/{thread}/")
    cursor = int(time.time() * 1000) + 60_000
    for _ in range(GUARD_PAGES):
        _left(deadline, clock)
        await _sleep(gap, sleep)
        variables = _variables(
            deliveredAt=cursor, conversationUrn=urn, countBefore=MESSAGES_PAGE, countAfter=0
        )
        payload = await _get(
            client, session, _graphql_path(MESSAGES_QUERY, variables), request_headers=headers
        )
        items, oldest, count = messages_page(payload, profile_id=own)
        for delivered_ms, found in items:
            if delivered_ms < since_ms:
                continue
            if found["direction"] == "outbound" and _same(found["body"]) in known:
                continue
            return True
        if count < MESSAGES_PAGE or oldest is None or oldest < since_ms or oldest >= cursor:
            return False
        cursor = oldest
    raise _Unchecked


async def _thread_moved(
    client, session, own: str, member: str, guard: dict, first_name, *, gap, sleep, deadline, clock
) -> str | None:
    """'moved' when someone wrote in the thread since the run began, 'unchecked' when the
    thread couldn't be read that far, None when it is as the run's inbox read left it."""

    since_ms = guard["since_ms"] - SKEW_MS
    known = set()
    for words in guard.get("known", []):
        text = render(words, first_name)
        if text:
            known.add(_same(text))
    try:
        thread = await _thread_of(
            client,
            session,
            own,
            member,
            since_ms,
            gap=gap,
            sleep=sleep,
            deadline=deadline,
            clock=clock,
        )
        if thread is None:
            return None
        moved = await _news(
            client,
            session,
            own,
            thread,
            since_ms,
            known,
            gap=gap,
            sleep=sleep,
            deadline=deadline,
            clock=clock,
        )
    except CollectionError as error:
        if error.code in STOPS:
            raise
        return "unchecked"
    except (_Unchecked, httpx.HTTPError, ValueError, KeyError, TypeError):
        return "unchecked"
    return "moved" if moved else None


async def send_message(
    session,
    actor,
    *,
    client,
    profile: str,
    message: str,
    origin_token: str,
    guard: dict | None = None,
    deadline: float | None = None,
    gap=GAP_SECONDS,
    sleep=asyncio.sleep,
    clock=time.monotonic,
) -> dict:
    """Send one message to one of the member's connections, only after a fresh read shows
    they are connected. `origin_token` is the message's own ID, the same on every attempt.

    With `guard` (a campaign's message: `since_ms`, when its run began, and `known`, Tin's own
    words to the person), the thread with the person is read first, down to that time, and
    the message goes only when nobody wrote there since. `deadline` (on `clock`) leaves the
    POST its time: a read that would run past it leaves the message unchecked, not sent."""

    if not valid_profile(profile) or not valid_message(message) or not valid_guard(guard):
        raise CollectionError("unsupported_contract")
    try:
        uuid.UUID(origin_token)
    except (TypeError, ValueError, AttributeError):
        raise CollectionError("unsupported_contract") from None
    own = await _me(client, session, actor)
    await _sleep(gap, sleep)
    member, state, first_name = await _top_card(client, session, profile)
    result = {"profile": profile, "member": member, "first_name": first_name}
    if member is None or state == "unknown":
        return {**result, "outcome": "unknown_person"}
    if member == own or state != "connected":
        return {**result, "outcome": "not_connected"}
    text = render(message, first_name)
    if text is None:
        return {**result, "outcome": "no_name"}
    if guard is not None:
        held = await _thread_moved(
            client,
            session,
            own,
            member,
            guard,
            first_name,
            gap=gap,
            sleep=sleep,
            deadline=deadline,
            clock=clock,
        )
        if held is not None:
            return {**result, "outcome": held}
    if deadline is not None and clock() >= deadline:
        # The reads took the time the POST needed: nothing goes, and the message waits.
        return {**result, "outcome": "unchecked"}
    await _sleep(gap, sleep)
    return {**result, **await _post_message(client, session, own, member, text, origin_token)}
