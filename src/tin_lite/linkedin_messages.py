"""LinkedIn messages from a member's LinkedIn to their own connections, sent with their saved
session.

Two calls on www.linkedin.com, after the same /me check the readers make:
- a read of the person's top card: their profile ID, first name and whether the member is
  connected to them;
- one message, sent only when that fresh read says connected, to LinkedIn's own path for a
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
import unicodedata
import uuid
from typing import Literal
from urllib.parse import quote

from pydantic import Field, field_validator

from tin_lite.connection_collection import ClosedModel, CollectionError
from tin_lite.linkedin_engagement import MEMBER_ID, ORIGIN, _headers, _me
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
# - uncertain: the message may have gone out; never send it again.
Outcome = Literal[
    "sent", "not_connected", "unknown_person", "no_name", "refused", "limit", "uncertain"
]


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


async def send_message(
    session,
    actor,
    *,
    client,
    profile: str,
    message: str,
    origin_token: str,
    gap=GAP_SECONDS,
    sleep=asyncio.sleep,
) -> dict:
    """Send one message to one of the member's connections, only after a fresh read shows
    they are connected. `origin_token` is the message's own ID, the same on every attempt."""

    if not valid_profile(profile) or not valid_message(message):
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
    await _sleep(gap, sleep)
    return {**result, **await _post_message(client, session, own, member, text, origin_token)}
