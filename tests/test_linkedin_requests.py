"""Connection requests (#450): what LinkedIn's answers mean, and when each request may go.

Synthetic LinkedIn only: an httpx mock transport stands in for www.linkedin.com.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from urllib.parse import unquote
from uuid import UUID, uuid4

import httpx
import pytest
from test_connection_collection import ACTOR, session_envelope
from test_linkedin_engagement import OWNER, me
from test_linkedin_engagement import member as engagement_member

from tin_lite import linkedin_invitations as invitations
from tin_lite import linkedin_requests as requests
from tin_lite.connection_collection import CollectionError
from tin_lite.linkedin_session import validate_session

CONNECTED = {"*connection": "urn:li:fsd_connection:ACoAAx"}
NOBODY = {"noConnection": {"invitationUnion": {"noInvitation": {}}, "memberDistance": "DISTANCE_2"}}
INVITED = {"noConnection": {"invitationUnion": {"*invitation": "urn:li:fsd_invitation:42"}}}


# As LinkedIn answers after a withdrawal: the card still names the invitation, and only the
# invitation beside it says that it was withdrawn.
WITHDRAWN = {**INVITED, "state": "WITHDRAWN"}


def top_card(target: str, union) -> dict:
    union = dict(union)
    state = union.pop("state", "PENDING")
    named = union.get("noConnection", {}).get("invitationUnion", {}).get("*invitation")
    invitation = {
        "entityUrn": named,
        "invitationState": state,
        "invitationType": "SENT",
        "$type": "com.linkedin.voyager.dash.relationships.invitation.Invitation",
    }
    return {
        "data": {"*elements": [f"urn:li:fsd_profile:{target}"]},
        "included": [
            {"entityUrn": f"urn:li:fsd_profile:{target}", "firstName": "Someone"},
            {
                "entityUrn": f"urn:li:fsd_memberRelationship:{target}",
                "memberRelationshipUnion": union,
                "$type": "com.linkedin.voyager.dash.relationships.MemberRelationship",
            },
            *([invitation] if named else []),
        ],
    }


async def no_wait(_seconds):
    return None


def linkedin(relationships: dict, invite=None):
    """A mock LinkedIn: /me, each person's top card, and the one invitation POST."""

    posts = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/voyager/api/me":
            return httpx.Response(200, json=me())
        if request.url.path == "/voyager/api/identity/dash/profiles":
            target = request.url.params["memberIdentity"]
            assert request.url.params["decorationId"] == invitations.TOP_CARD
            union = relationships.get(target)
            return httpx.Response(200, json=top_card(target, union) if union else {})
        if request.method == "POST":
            assert request.url.path == "/voyager/api/voyagerRelationshipsDashMemberRelationships"
            assert request.url.params["action"] == "verifyQuotaAndCreateV2"
            assert request.headers["content-type"].startswith("application/json")
            assert request.headers["csrf-token"]
            posts.append(json.loads(request.content))
            return invite(request) if invite else httpx.Response(201)
        raise AssertionError(f"unexpected {request.method} {request.url}")

    return respond, posts


def test_a_top_card_says_connected_invited_neither_or_unknown():
    target = engagement_member(1)
    assert invitations.relationship_state(top_card(target, CONNECTED), target) == "connected"
    assert invitations.relationship_state(top_card(target, INVITED), target) == "invited"
    assert invitations.relationship_state(top_card(target, NOBODY), target) == "none"
    assert invitations.relationship_state(top_card(target, WITHDRAWN), target) == "none"
    # Without the invitation itself, or with another's withdrawn beside it, it is still out.
    bare = top_card(target, INVITED)
    bare["included"][-1] |= {
        "entityUrn": "urn:li:fsd_invitation:9",
        "invitationState": "WITHDRAWN",
    }
    assert invitations.relationship_state(bare, target) == "invited"
    # An invitation given in place says it itself.
    for state, reads in (("WITHDRAWN", "none"), ("PENDING", "invited")):
        inline = {"noConnection": {"invitationUnion": {"invitation": {"invitationState": state}}}}
        assert invitations.relationship_state(top_card(target, inline), target) == reads
    # Someone else's relationship, an unknown union or no relationship at all: unknown.
    assert invitations.relationship_state(top_card(engagement_member(2), NOBODY), target) == (
        "unknown"
    )
    assert invitations.relationship_state(top_card(target, {"other": {}}), target) == "unknown"
    assert invitations.relationship_state({}, target) == "unknown"
    assert invitations.relationship_state(None, target) == "unknown"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("union", "invite", "outcome", "posted"),
    [
        (CONNECTED, None, "connected", 0),
        (INVITED, None, "invited", 0),
        (None, None, "unknown_person", 0),
        # Withdrawn before: they can be asked again.
        (
            WITHDRAWN,
            lambda r: httpx.Response(
                201, headers={"x-restli-id": "urn:li:fsd_invitation:7"}, json={}
            ),
            "sent",
            1,
        ),
        (
            NOBODY,
            lambda r: httpx.Response(
                201, headers={"x-restli-id": "urn:li:fsd_invitation:7"}, json={}
            ),
            "sent",
            1,
        ),
        (NOBODY, lambda r: httpx.Response(429), "limit", 1),
        (
            NOBODY,
            lambda r: httpx.Response(400, text='{"code":"CANT_RESEND_YET fuse limit"}'),
            "limit",
            1,
        ),
        (NOBODY, lambda r: httpx.Response(422, text="{}"), "refused", 1),
        (NOBODY, lambda r: httpx.Response(500), "uncertain", 1),
    ],
)
async def test_a_request_goes_only_to_someone_neither_connected_nor_invited(
    union, invite, outcome, posted
):
    target = engagement_member(3)
    respond, posts = linkedin({target: union} if union else {}, invite)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        result = await invitations.send_invitation(
            validate_session(session_envelope()), ACTOR, client=client, member=target, sleep=no_wait
        )
    assert result["outcome"] == outcome
    assert len(posts) == posted
    # What LinkedIn said comes back with every request it didn't take.
    assert ("error" in result) == (outcome in ("refused", "limit"))
    if posted:
        # No note: the request names the person and nothing else.
        assert posts[0] == {
            "invitee": {"inviteeUnion": {"memberProfile": f"urn:li:fsd_profile:{target}"}}
        }
    if outcome == "sent":
        assert result["invitation"] == "urn:li:fsd_invitation:7"
    invitations.InviteResult.model_validate(result)


@pytest.mark.parametrize(
    ("text", "code", "message"),
    [
        ('{"data": {"status": 400, "code": "CANT_RESEND_YET"}}', "CANT_RESEND_YET", None),
        (
            '{"status": 422, "message": "No invite from urn:li:fsd_profile:ACoAAB1 to a@b.co"}',
            None,
            "No invite from … to …",
        ),
        ('{"errorDetails": {"reason": "EMAIL_REQUIRED"}}', "EMAIL_REQUIRED", None),
        ('{"serviceErrorCode": 65604, "message": "No"}', "65604", "No"),
        # No name for the error: what came back is kept as it reads.
        ("<html>Request denied</html>", None, "<html>Request denied</html>"),
        ("", None, None),
    ],
)
def test_a_refusal_keeps_linkedin_s_error_and_nobody_s_name(text, code, message):
    said = invitations.refusal(400, text)
    assert said == {"status": 400, "code": code, "message": message}
    invitations.Refusal.model_validate(said)


def test_a_long_refusal_is_cut_to_fit():
    said = invitations.refusal(400, json.dumps({"code": "A" * 500, "message": "no " * 500}))
    assert said["code"] is None and len(said["message"]) <= 300
    invitations.Refusal.model_validate(said)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (httpx.Response(302, headers={"location": "/checkpoint/challenge"}), "challenge"),
        (httpx.Response(401), "session_expired"),
        (httpx.Response(403), "access_denied"),
    ],
)
async def test_a_warning_on_the_request_stops_sending(answer, code):
    target = engagement_member(4)
    respond, _posts = linkedin({target: NOBODY}, lambda r: answer)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(CollectionError, match=code):
            await invitations.send_invitation(
                validate_session(session_envelope()),
                ACTOR,
                client=client,
                member=target,
                sleep=no_wait,
            )


@pytest.mark.asyncio
async def test_a_request_with_a_note_carries_it_as_linkedin_s_custom_message():
    target = engagement_member(3)
    respond, posts = linkedin({target: NOBODY})
    note = "Hi, I run talent at Cruvo. Glad to connect."
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        result = await invitations.send_invitation(
            validate_session(session_envelope()),
            ACTOR,
            client=client,
            member=target,
            note=note,
            sleep=no_wait,
        )
    assert result["outcome"] == "sent"
    assert posts == [
        {
            "invitee": {"inviteeUnion": {"memberProfile": f"urn:li:fsd_profile:{target}"}},
            "customMessage": note,
        }
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("note", ["", "x" * 301, 42])
async def test_a_note_linkedin_would_not_take_sends_nothing(note):
    target = engagement_member(3)
    respond, posts = linkedin({target: NOBODY})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(CollectionError, match="unsupported_contract"):
            await invitations.send_invitation(
                validate_session(session_envelope()),
                ACTOR,
                client=client,
                member=target,
                note=note,
                sleep=no_wait,
            )
    assert posts == []


@pytest.mark.asyncio
async def test_never_to_yourself_and_never_to_a_malformed_id():
    respond, posts = linkedin({})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        own = await invitations.send_invitation(
            validate_session(session_envelope()), ACTOR, client=client, member=OWNER, sleep=no_wait
        )
        with pytest.raises(CollectionError):
            await invitations.send_invitation(
                validate_session(session_envelope()),
                ACTOR,
                client=client,
                member="not-an-id",
                sleep=no_wait,
            )
    assert own["outcome"] == "refused" and posts == []


@pytest.mark.asyncio
async def test_a_relationship_read_covers_a_few_people_at_a_time():
    first, second = engagement_member(5), engagement_member(6)
    respond, posts = linkedin({first: CONNECTED, second: INVITED})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        result = await invitations.read_relationships(
            validate_session(session_envelope()),
            ACTOR,
            client=client,
            members=[first, second],
            sleep=no_wait,
        )
        with pytest.raises(CollectionError):
            await invitations.read_relationships(
                validate_session(session_envelope()),
                ACTOR,
                client=client,
                members=[engagement_member(i) for i in range(21)],
                sleep=no_wait,
            )
    assert invitations.RelationshipsResult.model_validate(result).model_dump() == {
        "people": [{"member": first, "state": "connected"}, {"member": second, "state": "invited"}]
    }
    assert posts == []


# Withdrawing: only an invitation LinkedIn still shows, and only its word after a second read.


def withdrawing(states: dict, answer=None):
    """A mock LinkedIn where a withdrawn invitation stays on the person's top card: `states` is
    each person's relationship, and `answer` what LinkedIn says to the withdrawal."""

    posts = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/voyager/api/me":
            return httpx.Response(200, json=me())
        if request.url.path == "/voyager/api/identity/dash/profiles":
            target = request.url.params["memberIdentity"]
            union = states.get(target)
            return httpx.Response(200, json=top_card(target, union) if union else {})
        assert request.method == "POST" and request.url.params["action"] == "withdraw"
        assert request.headers["csrf-token"]
        assert json.loads(request.content) == {"invitationType": "CONNECTION"}
        invitation = unquote(request.url.raw_path.decode().split("?")[0].rsplit("/", 1)[1])
        posts.append(invitation)
        reply = answer(request) if answer else httpx.Response(200, json={})
        if reply.status_code == 200:
            states[engagement_member(int(invitation.rsplit(":", 1)[1]))] = WITHDRAWN
        return reply

    return respond, posts


async def withdraw(respond, *people, **extra):
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        result = await invitations.withdraw_invitations(
            validate_session(session_envelope()),
            ACTOR,
            client=client,
            requests=[
                {"member": engagement_member(i), "invitation": f"urn:li:fsd_invitation:{i}"}
                for i in people
            ],
            sleep=no_wait,
            **extra,
        )
    invitations.WithdrawalsResult.model_validate(result)
    return [item["outcome"] for item in result["requests"]], result["stopped"]


@pytest.mark.asyncio
async def test_only_a_request_still_pending_is_withdrawn():
    states = {
        engagement_member(1): INVITED,
        engagement_member(2): CONNECTED,
        engagement_member(3): NOBODY,
        # Taken back by hand already.
        engagement_member(5): WITHDRAWN,
    }
    respond, posts = withdrawing(states)
    assert await withdraw(respond, 1, 2, 3, 5, 4) == (
        ["withdrawn", "connected", "gone", "gone", "unknown_person"],
        None,
    )
    assert posts == ["urn:li:fsd_invitation:1"]


@pytest.mark.asyncio
async def test_a_withdrawal_linkedin_only_says_it_did_is_not_believed():
    # 202: LinkedIn took the call, and the person still reads as invited.
    respond, posts = withdrawing(
        {engagement_member(1): INVITED}, lambda r: httpx.Response(202, json={})
    )
    assert await withdraw(respond, 1) == (["uncertain"], None)
    assert len(posts) == 1


@pytest.mark.asyncio
async def test_withdrawing_stops_when_linkedin_keeps_refusing():
    people = range(1, 7)
    respond, posts = withdrawing(
        {engagement_member(i): INVITED for i in people}, lambda r: httpx.Response(400, json={})
    )
    assert await withdraw(respond, *people) == (["refused"] * 3, "refused")
    assert len(posts) == 3


@pytest.mark.asyncio
async def test_a_warning_while_withdrawing_keeps_what_was_done():
    answers = iter([httpx.Response(200, json={}), httpx.Response(403)])
    respond, posts = withdrawing(
        {engagement_member(i): INVITED for i in (1, 2, 3)}, lambda r: next(answers)
    )
    assert await withdraw(respond, 1, 2, 3) == (["withdrawn"], "access_denied")
    assert len(posts) == 2


@pytest.mark.asyncio
async def test_withdrawing_leaves_the_rest_when_time_runs_out():
    respond, posts = withdrawing({engagement_member(1): INVITED})
    assert await withdraw(respond, 1, deadline=time.monotonic() + 5) == ([], None)
    assert posts == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "request_",
    [
        {"member": "not-an-id", "invitation": "urn:li:fsd_invitation:1"},
        {"member": engagement_member(1), "invitation": "urn:li:fsd_invitation:1/../me"},
    ],
)
async def test_a_malformed_withdrawal_calls_nothing(request_):
    respond, posts = withdrawing({})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(CollectionError, match="unsupported_contract"):
            await invitations.withdraw_invitations(
                validate_session(session_envelope()), ACTOR, client=client, requests=[request_]
            )
    assert posts == []


# Pacing: every day inside the window, a gap after every request, and the caps.

LA = {
    **{k: v for k, v in requests.DEFAULTS.items()},
    "timezone": "America/Los_Angeles",
}
# Monday 19 October 2026, 10:00 in Los Angeles (UTC-7).
MONDAY_10 = datetime(2026, 10, 19, 17, tzinfo=UTC)


def la(day: int, hour: int, minute: int = 0) -> datetime:
    """A time in Los Angeles in the week of Monday 19 October (day 0 is Monday)."""

    return datetime(2026, 10, 19, 17, tzinfo=UTC) + timedelta(
        days=day, hours=hour - 10, minutes=minute
    )


def test_a_request_goes_any_day_inside_the_window():
    request = uuid4()
    first = MONDAY_10 - timedelta(days=30)
    assert requests.next_slot(MONDAY_10, LA, [], request, first=first) == MONDAY_10
    assert requests.next_slot(la(0, 7), LA, [], request, first=first) == la(0, 9)
    assert requests.next_slot(la(0, 17, 1), LA, [], request, first=first) == la(1, 9)
    # Friday evening waits for Saturday morning, and the weekend is like any other day.
    assert requests.next_slot(la(4, 18), LA, [], request, first=first) == la(5, 9)
    assert requests.next_slot(la(6, 12), LA, [], request, first=first) == la(6, 12)
    # Messages keep to weekdays.
    weekdays = {"first": first, "weekends": False}
    assert requests.next_slot(la(4, 18), LA, [], request, **weekdays) == la(7, 9)
    assert requests.next_slot(la(6, 12), LA, [], request, **weekdays) == la(7, 9)


def test_requests_are_never_together():
    request = uuid4()
    first = MONDAY_10 - timedelta(days=30)
    last = MONDAY_10 - timedelta(minutes=5)
    slot = requests.next_slot(MONDAY_10, LA, [last], request, first=first)
    assert slot == last + requests.GAP + requests.jitter(request)
    assert timedelta(minutes=15) <= slot - last <= timedelta(minutes=40)
    # The same request always draws the same wait.
    assert requests.jitter(request) == requests.jitter(str(request))


def test_a_check_that_sent_nothing_waits_only_a_couple_of_minutes():
    request = uuid4()
    first = MONDAY_10 - timedelta(days=30)
    checked = MONDAY_10 - timedelta(minutes=1)
    slot = requests.next_slot(MONDAY_10, LA, [], request, first=first, checked=checked)
    assert slot == checked + requests.CHECK_GAP
    # A real request before it still sets the gap.
    sent = MONDAY_10 - timedelta(minutes=5)
    slot = requests.next_slot(MONDAY_10, LA, [sent], request, first=first, checked=checked)
    assert slot == sent + requests.GAP + requests.jitter(request)


def test_the_caps_hold_and_a_first_week_sends_the_full_cap():
    request = uuid4()
    long_ago = MONDAY_10 - timedelta(days=30)
    today = [la(0, 9) + timedelta(minutes=16 * i) for i in range(8)]
    # A sender's first week is not halved: the ninth of 15 goes today, as it does later on.
    assert requests.next_slot(la(0, 12), LA, today, request, first=today[0]) == la(0, 12)
    assert requests.next_slot(la(0, 12), LA, today, request, first=long_ago) == la(0, 12)
    full = [la(0, 9) + timedelta(minutes=16 * i) for i in range(15)]
    assert requests.next_slot(la(0, 14), LA, full, request, first=full[0]) == la(1, 9)
    week = [la(day, 9) + timedelta(minutes=16 * i) for day in range(4) for i in range(15)]
    assert requests.next_slot(la(4, 10), LA, week, request, first=long_ago) == la(7, 9)
    held = {**LA, "paused_until": la(2, 11)}
    assert requests.next_slot(la(0, 10), held, [], request, first=long_ago) == la(2, 11)


def test_twenty_a_day_all_week_fit_in_an_eight_to_seven_window():
    settings = {
        **LA,
        "daily_cap": 20,
        "weekly_cap": 140,
        "start_minute": 8 * 60,
        "end_minute": 19 * 60,
    }
    sent = []
    now, end = la(0, 8), la(7, 8)
    while True:
        slot = requests.next_slot(now, settings, sent, UUID(int=len(sent)), first=la(-60, 8))
        if slot >= end:
            break
        sent.append(slot)
        now = slot
    zone = requests.ZoneInfo("America/Los_Angeles")
    days = Counter(moment.astimezone(zone).weekday() for moment in sent)
    assert len(sent) == 140 and set(days.values()) == {20} and len(days) == 7


def test_a_batch_is_spread_one_at_a_time_inside_the_window():
    ids = [uuid4() for _ in range(12)]
    plan = requests.projection(la(0, 16), LA, [], ids)
    assert len(plan) == 12
    for earlier, later in zip(plan, plan[1:], strict=False):
        assert later - earlier >= timedelta(minutes=15)
    for moment in plan:
        local = moment.astimezone(requests.ZoneInfo("America/Los_Angeles"))
        assert 9 <= local.hour < 17
    # Starting at 16:00, a window that ends at 17:00 can't hold all twelve.
    days = {m.astimezone(requests.ZoneInfo("America/Los_Angeles")).date() for m in plan}
    assert len(days) >= 2


class Answers:
    """A connection whose queries answer in order: Start here, saved schedule, project."""

    def __init__(self, *values):
        self.values = list(values)

    async def fetchval(self, _query, _project_id):
        return self.values.pop(0)


@pytest.mark.asyncio
async def test_the_window_is_in_the_founder_s_time_zone_as_start_here_recorded_it():
    project = uuid4()
    zone = requests.founder_timezone
    assert await zone(Answers("America/Los_Angeles", "Europe/Berlin", "UTC"), project) == (
        "America/Los_Angeles"
    )
    assert await zone(Answers(None, "Europe/Berlin", "UTC"), project) == "Europe/Berlin"
    # Free text Start here couldn't resolve falls through; the project's default is UTC.
    assert await zone(Answers("Pacific time", None, "Asia/Tokyo"), project) == "Asia/Tokyo"
    assert await zone(Answers(None, None, None), project) == "UTC"
