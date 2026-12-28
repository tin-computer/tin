"""Connection requests from a member's LinkedIn, sent with their saved session (#450).

Three calls on www.linkedin.com, each after the same /me check the readers make:
- a relationship read for a few people at a time: connected, invited (pending), or neither;
- one connection request, sent only after a fresh relationship read says neither, with the
  request's note when it has one;
- the withdrawal of a few old requests, each only while a fresh relationship read still says
  invited, and counted as withdrawn only when a read after it no longer does.

The relationship read is a GET of the person's top card. A request and a withdrawal are the
two POSTs this module makes, each to one fixed path. An answer that might mean the request went
out is reported as uncertain, so it is never sent again; a later relationship read settles it.
A withdrawal is named by the invitation's own ID, so it can only take back that one request,
and trying it again is harmless.

This module runs in the LinkedIn sandbox image, so it imports only the standard library,
httpx, pydantic and the collection and session modules copied beside it.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import time
from typing import Literal
from urllib.parse import quote

from pydantic import Field, field_validator

from tin_lite.connection_collection import ClosedModel, CollectionError
from tin_lite.linkedin_engagement import MEMBER_ID, ORIGIN, _headers, _me
from tin_lite.linkedin_session import _get

TOP_CARD = "com.linkedin.voyager.dash.deco.identity.profile.TopCardSupplementary-120"
INVITE = (
    "/voyager/api/voyagerRelationshipsDashMemberRelationships?action=verifyQuotaAndCreateV2"
    "&decorationId=com.linkedin.voyager.dash.deco.relationships.InvitationCreationResultWithInvitee-2"
)
WITHDRAW = "/voyager/api/voyagerRelationshipsDashInvitations/{invitation}?action=withdraw"
# The longest note LinkedIn takes on a connection request.
NOTE_LIMIT = 300
# People one relationship read looks at, with a person's pause between them.
RELATIONSHIPS_PER_READ = 20
GAP_SECONDS = (4.0, 11.0)
# Requests one read withdraws, with a person's pause before each and a short one around its POST.
WITHDRAWALS_PER_READ = 12
STEP_SECONDS = (2.0, 5.0)
# What one withdrawal may still take when it starts: with less left, the rest wait.
WITHDRAWAL_SECONDS = 20
# LinkedIn refusing this many in a row means it no longer takes the call: stop asking.
REFUSALS_IN_A_ROW = 3
INVITATION = re.compile(r"urn:li:fsd_invitation:[0-9A-Za-z_-]{1,80}")
# LinkedIn's own name for an error, such as CANT_RESEND_YET.
ERROR_CODE = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+")
# What names a person or an account in an error's text: URNs, addresses and long IDs.
_NAMES = re.compile(r"urn:li:\S+|\S+@\S+|https?://\S+|[A-Za-z0-9_-]{24,}")
_RANDOM = secrets.SystemRandom()

State = Literal["connected", "invited", "none", "unknown"]
# What one request came to:
# - sent: LinkedIn accepted it;
# - connected / invited: the fresh read found them connected or already invited, so nothing
#   was sent;
# - unknown_person: LinkedIn didn't show this person's relationship, so nothing was sent;
# - refused: LinkedIn refused this request (it went nowhere);
# - limit: LinkedIn said the account has sent enough for now;
# - uncertain: the request may have gone out; never send it again.
Outcome = Literal["sent", "connected", "invited", "unknown_person", "refused", "limit", "uncertain"]


# What withdrawing one request came to:
# - withdrawn: LinkedIn took it, and no longer shows the person as invited;
# - gone: it was no longer pending (declined, or withdrawn before), so nothing was sent;
# - connected: they had accepted, so nothing was sent;
# - unknown_person: LinkedIn didn't show this person's relationship, so nothing was sent;
# - refused: LinkedIn refused, and the request stays pending;
# - uncertain: LinkedIn gave no clear answer, or still shows them as invited.
Withdrawal = Literal["withdrawn", "gone", "connected", "unknown_person", "refused", "uncertain"]


class Relationship(ClosedModel):
    member: str
    state: State

    @field_validator("member")
    @classmethod
    def member_valid(cls, value):
        if not MEMBER_ID.fullmatch(value):
            raise ValueError("member")
        return value


class RelationshipsResult(ClosedModel):
    people: list[Relationship] = Field(max_length=RELATIONSHIPS_PER_READ)


class Refusal(ClosedModel):
    """What LinkedIn answered a request it didn't take: its status, its name for the error and
    its text, without anything that names a person."""

    status: int = Field(ge=100, le=999)
    code: str | None = Field(default=None, max_length=80)
    message: str | None = Field(default=None, max_length=300)


class InviteResult(ClosedModel):
    member: str
    outcome: Outcome
    invitation: str | None = Field(default=None, max_length=120)
    # For a refused request, and one LinkedIn's limit stopped.
    error: Refusal | None = None

    @field_validator("member")
    @classmethod
    def member_valid(cls, value):
        if not MEMBER_ID.fullmatch(value):
            raise ValueError("member")
        return value


class Withdrawn(ClosedModel):
    invitation: str
    outcome: Withdrawal

    @field_validator("invitation")
    @classmethod
    def invitation_valid(cls, value):
        if not INVITATION.fullmatch(value):
            raise ValueError("invitation")
        return value


class WithdrawalsResult(ClosedModel):
    # The requests reached, in order; any left out weren't tried.
    requests: list[Withdrawn] = Field(max_length=WITHDRAWALS_PER_READ)
    stopped: str | None = Field(default=None, max_length=60)


def _walk(value):
    if isinstance(value, dict):
        yield value
        for inner in value.values():
            yield from _walk(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _walk(inner)


def relationship_state(payload, member: str) -> State:
    """The relationship on a person's top card: connected, invited, none, or unknown.

    LinkedIn returns the member's relationship as a `MemberRelationship` whose
    `memberRelationshipUnion` names a connection, or `noConnection` holding either an
    invitation or `noInvitation`. A withdrawn invitation stays on the card, so its own
    `invitationState` says whether it is still out: withdrawn reads as none. Anything else is
    unknown, and nothing is sent.
    """

    if not isinstance(payload, dict):
        return "unknown"
    wanted = f"urn:li:fsd_memberRelationship:{member}"
    for item in _walk(payload):
        if item.get("entityUrn") != wanted:
            continue
        union = item.get("memberRelationshipUnion") or item.get("memberRelationshipData")
        if not isinstance(union, dict):
            return "unknown"
        keys = set(union)
        if keys & {"connection", "*connection"}:
            return "connected"
        if "noConnection" in keys:
            found = keys | {key for node in _walk(union["noConnection"]) for key in node}
            if "noInvitation" in found:
                return "none"
            if found & {"invitation", "*invitation"}:
                return "none" if _withdrawn(payload, union["noConnection"]) else "invited"
        return "unknown"
    return "unknown"


def _withdrawn(payload, no_connection) -> bool:
    """Whether the invitation a card names was withdrawn. LinkedIn names it by its ID and gives
    it beside the relationship, or gives it in place."""

    for node in _walk(no_connection):
        inline = node.get("invitation")
        if isinstance(inline, dict) and "invitationState" in inline:
            return inline["invitationState"] == "WITHDRAWN"
        named = node.get("*invitation")
        if isinstance(named, str):
            return any(
                item.get("entityUrn") == named and item.get("invitationState") == "WITHDRAWN"
                for item in _walk(payload)
            )
    return False


async def _sleep(gap, sleep):
    await sleep(_RANDOM.uniform(*gap))


async def _relationship(client, session, member: str) -> State:
    payload = await _get(
        client,
        session,
        "/voyager/api/identity/dash/profiles",
        {"q": "memberIdentity", "memberIdentity": member, "decorationId": TOP_CARD},
        request_headers=_headers(
            session,
            page="d_flagship3_profile_view_base",
            referer=f"{ORIGIN}/in/{quote(member)}/",
        ),
    )
    return relationship_state(payload, member)


async def read_relationships(
    session, actor, *, client, members: list[str], gap=GAP_SECONDS, sleep=asyncio.sleep
) -> dict:
    """Where the member stands with each of up to RELATIONSHIPS_PER_READ people."""

    if not 0 < len(members) <= RELATIONSHIPS_PER_READ or not all(
        MEMBER_ID.fullmatch(m) for m in members
    ):
        raise CollectionError("unsupported_contract")
    await _me(client, session, actor)
    people = []
    for member in members:
        await _sleep(gap, sleep)
        people.append({"member": member, "state": await _relationship(client, session, member)})
    return {"people": people}


def _write_headers(session) -> dict:
    result = _headers(session, page="d_flagship3_profile_view_base", referer=f"{ORIGIN}/mynetwork/")
    result["content-type"] = "application/json; charset=UTF-8"
    result["origin"] = ORIGIN
    return result


def invitation_id(headers, body) -> str | None:
    value = headers.get("x-restli-id") or ""
    if INVITATION.fullmatch(value):
        return value
    for item in _walk(body):
        urn = item.get("entityUrn") or item.get("invitationUrn")
        if isinstance(urn, str) and INVITATION.fullmatch(urn):
            return urn
    return None


def refusal(status: int, text: str) -> dict:
    """LinkedIn's answer to a request it didn't take, small enough to keep (`Refusal`). When it
    gives neither a code nor a message, the start of the answer stands in, so there is always
    something to read."""

    try:
        parsed = json.loads(text) if text else {}
    except ValueError:
        parsed = {}
    said = [
        (key.lower(), str(value))
        for item in _walk(parsed)
        for key, value in item.items()
        if value and (isinstance(value, str) or type(value) is int)
    ]
    # A field named for a code first (LinkedIn's `serviceErrorCode` is a number), else any value
    # that reads as one.
    codes = [value for key, value in said if "code" in key and re.fullmatch(r"[\w.-]{1,80}", value)]
    codes += [value for _key, value in said if ERROR_CODE.fullmatch(value) and len(value) <= 80]
    code = next(iter(codes), None)
    message = next((value for key, value in said if "message" in key), "")
    if not code and not message:
        message = text[:2000]
    message = " ".join(_NAMES.sub("…", message).split())[:300]
    return {"status": status, "code": code, "message": message or None}


async def _post_invite(client, session, member: str, note: str | None = None) -> dict:
    """The one POST: a connection request to this member, with LinkedIn's custom message
    when there is a note.

    Signed out, a checkpoint and a block stop sending, as for reads. A refusal LinkedIn gives
    with a 4xx means nothing went out, and says why (`refusal`). Anything else, including no
    answer, is uncertain.
    """

    body: dict = {"invitee": {"inviteeUnion": {"memberProfile": f"urn:li:fsd_profile:{member}"}}}
    if note is not None:
        body["customMessage"] = note
    status = None
    try:
        async with client.stream(
            "POST",
            ORIGIN + INVITE,
            content=json.dumps(body, separators=(",", ":")).encode(),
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
            raw = bytearray()
            async for chunk in response.aiter_bytes():
                raw.extend(chunk)
                if len(raw) > 200_000:
                    break
            text = bytes(raw[:200_000]).decode("utf-8", "replace")
            if status == 429:
                return {"member": member, "outcome": "limit", "error": refusal(status, text)}
            if status in {200, 201}:
                try:
                    parsed = json.loads(text) if text else {}
                except ValueError:
                    parsed = {}
                invitation = invitation_id(response.headers, parsed)
                return {"member": member, "outcome": "sent", "invitation": invitation}
            if 400 <= status < 500:
                lowered = text.lower()
                # LinkedIn's weekly invitation limit answers with a 4xx naming it.
                if any(word in lowered for word in ("limit", "fuse", "quota")):
                    return {"member": member, "outcome": "limit", "error": refusal(status, text)}
                return {"member": member, "outcome": "refused", "error": refusal(status, text)}
            return {"member": member, "outcome": "uncertain"}
    except CollectionError:
        raise
    except Exception:
        # "Slow down" is an answer even when its body never arrived.
        return {"member": member, "outcome": "limit" if status == 429 else "uncertain"}


async def send_invitation(
    session,
    actor,
    *,
    client,
    member: str,
    note: str | None = None,
    gap=GAP_SECONDS,
    sleep=asyncio.sleep,
) -> dict:
    """Send one connection request, only to someone neither connected nor already invited."""

    if not MEMBER_ID.fullmatch(member):
        raise CollectionError("unsupported_contract")
    if note is not None and not (isinstance(note, str) and 0 < len(note) <= NOTE_LIMIT):
        raise CollectionError("unsupported_contract")
    own = await _me(client, session, actor)
    if member == own:
        return {"member": member, "outcome": "refused"}
    await _sleep(gap, sleep)
    state = await _relationship(client, session, member)
    if state == "connected":
        return {"member": member, "outcome": "connected"}
    if state == "invited":
        return {"member": member, "outcome": "invited"}
    if state != "none":
        return {"member": member, "outcome": "unknown_person"}
    await _sleep(gap, sleep)
    return await _post_invite(client, session, member, note)


async def _post_withdraw(client, session, invitation: str) -> str:
    """Take back one request, by its own ID: "withdrawn" when LinkedIn says so, "refused" on a
    4xx, "uncertain" on anything else. A warning raises, as for a request."""

    try:
        async with client.stream(
            "POST",
            ORIGIN + WITHDRAW.format(invitation=quote(invitation, safe="")),
            content=b'{"invitationType":"CONNECTION"}',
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
                raise CollectionError("rate_limited")
            if 200 <= status < 300:
                return "withdrawn"
            return "refused" if 400 <= status < 500 else "uncertain"
    except CollectionError:
        raise
    except Exception:
        return "uncertain"


async def _withdraw(client, session, member: str, invitation: str, step, sleep) -> str:
    state = await _relationship(client, session, member)
    if state != "invited":
        return {"connected": "connected", "none": "gone"}.get(state, "unknown_person")
    await _sleep(step, sleep)
    outcome = await _post_withdraw(client, session, invitation)
    if outcome != "withdrawn":
        return outcome
    # LinkedIn's word isn't enough: the person must no longer read as invited.
    await _sleep(step, sleep)
    try:
        after = await _relationship(client, session, member)
    except CollectionError:
        return "uncertain"
    return "withdrawn" if after == "none" else "uncertain"


async def withdraw_invitations(
    session,
    actor,
    *,
    client,
    requests: list[dict],
    deadline: float | None = None,
    gap=GAP_SECONDS,
    step=STEP_SECONDS,
    sleep=asyncio.sleep,
) -> dict:
    """Withdraw up to WITHDRAWALS_PER_READ of the member's own requests, each a {"member",
    "invitation"}. Stops early at LinkedIn's first warning, when it keeps refusing, and when
    `deadline` (monotonic) is near, always saying what was done until then."""

    if not 0 < len(requests) <= WITHDRAWALS_PER_READ or not all(
        MEMBER_ID.fullmatch(r["member"]) and INVITATION.fullmatch(r["invitation"]) for r in requests
    ):
        raise CollectionError("unsupported_contract")
    await _me(client, session, actor)
    done: list[dict] = []
    refused = 0
    for request in requests:
        if deadline is not None and time.monotonic() > deadline - WITHDRAWAL_SECONDS:
            break
        await _sleep(gap, sleep)
        try:
            outcome = await _withdraw(
                client, session, request["member"], request["invitation"], step, sleep
            )
        except CollectionError as error:
            return {"requests": done, "stopped": error.code}
        done.append({"invitation": request["invitation"], "outcome": outcome})
        refused = refused + 1 if outcome == "refused" else 0
        if refused == REFUSALS_IN_A_ROW:
            return {"requests": done, "stopped": "refused"}
    return {"requests": done, "stopped": None}
