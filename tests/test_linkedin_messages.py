"""LinkedIn messages: what LinkedIn's answers mean, who a run names, and when each message may
go.

Synthetic LinkedIn only: an httpx mock transport stands in for www.linkedin.com.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from test_connection_collection import ACTOR, session_envelope
from test_linkedin_engagement import OWNER, me
from test_linkedin_engagement import member as engagement_member
from test_linkedin_inbox import _conversation_payload, _messages_payload, _variables
from test_linkedin_requests import CONNECTED, INVITED, NOBODY, no_wait

from tin_lite import linkedin_messages as messages
from tin_lite import linkedin_messages_store as store
from tin_lite.catalog import BUILTIN_WORKFLOWS
from tin_lite.connection_collection import ACCOUNT_EXECUTORS, SESSION_EXECUTORS, CollectionError
from tin_lite.linkedin_invitations import TOP_CARD
from tin_lite.linkedin_session import validate_session

THREAD = "urn:li:messagingThread:2-ZTk0YTM2ZjQtNDhlYS00ZGE3"
SENT = {
    "value": {
        "backendConversationUrn": THREAD,
        "backendUrn": "urn:li:messagingMessage:2-MTc2NjE0",
        "entityUrn": "urn:li:msg_message:(urn:li:fsd_profile:ACoAA,2-MTc2NjE0)",
        "deliveredAt": 1797200000000,
    }
}
MESSAGE = "hey {first_name}. I'm also in SF and would love to grab a coffee."
ORIGIN_ID = "8a929aa1-8039-463a-b704-2a638c09dc81"


def top_card(target: str, union, first_name: str | None = "Raghav", slug: str | None = None):
    profile = {"entityUrn": f"urn:li:fsd_profile:{target}"}
    if first_name is not None:
        profile["firstName"] = first_name
    if slug:
        profile["publicIdentifier"] = slug
    return {
        "data": {"*elements": [f"urn:li:fsd_profile:{target}"]},
        "included": [
            profile,
            {
                "entityUrn": f"urn:li:fsd_memberRelationship:{target}",
                "memberRelationshipUnion": union,
            },
        ],
    }


def linkedin(cards: dict, answer=None):
    """A mock LinkedIn: /me, each person's top card (by profile ID or slug), and the one
    message POST."""

    posts = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/voyager/api/me":
            return httpx.Response(200, json=me())
        if request.url.path == "/voyager/api/identity/dash/profiles":
            assert request.url.params["decorationId"] == TOP_CARD
            card = cards.get(request.url.params["memberIdentity"])
            return httpx.Response(200, json=card or {})
        if request.method == "POST":
            assert request.url.path == "/voyager/api/voyagerMessagingDashMessengerMessages"
            assert request.url.params["action"] == "createMessage"
            assert request.headers["content-type"] == "text/plain;charset=UTF-8"
            assert request.headers["csrf-token"]
            posts.append(json.loads(request.content))
            return answer(request) if answer else httpx.Response(200, json=SENT)
        raise AssertionError(f"unexpected {request.method} {request.url}")

    return respond, posts


async def send(respond, profile: str, message: str = MESSAGE, token: str | None = None):
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        return await messages.send_message(
            validate_session(session_envelope()),
            ACTOR,
            client=client,
            profile=profile,
            message=message,
            origin_token=token or str(uuid4()),
            sleep=no_wait,
        )


@pytest.mark.asyncio
async def test_a_connection_gets_the_message_with_their_first_name_in_their_thread():
    target = engagement_member(3)
    token = str(uuid4())
    respond, posts = linkedin({target: top_card(target, CONNECTED)})
    result = await send(respond, target, token=token)
    assert result["outcome"] == "sent"
    assert result["member"] == target
    assert result["first_name"] == "Raghav"
    assert result["thread"] == THREAD
    assert len(posts) == 1
    body = posts[0]
    assert body["message"]["body"] == {
        "attributes": [],
        "text": "hey Raghav. I'm also in SF and would love to grab a coffee.",
    }
    assert body["message"]["originToken"] == token
    assert body["message"]["renderContentUnions"] == []
    assert body["hostRecipientUrns"] == [f"urn:li:fsd_profile:{target}"]
    assert body["mailboxUrn"] == f"urn:li:fsd_profile:{OWNER}"
    assert len(body["trackingId"]) == 16 and body["trackingId"].isalnum()
    assert body["dedupeByClientGeneratedToken"] is False
    messages.MessageResult.model_validate(result)


@pytest.mark.asyncio
async def test_a_profile_link_s_slug_is_read_to_its_profile_id_first():
    target = engagement_member(5)
    respond, posts = linkedin(
        {"raghav-arora": top_card(target, CONNECTED, "Raghav", slug="raghav-arora")}
    )
    result = await send(respond, "raghav-arora")
    assert (result["outcome"], result["member"], result["profile"]) == (
        "sent",
        target,
        "raghav-arora",
    )
    assert posts[0]["hostRecipientUrns"] == [f"urn:li:fsd_profile:{target}"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("union", "outcome"),
    [(NOBODY, "not_connected"), (INVITED, "not_connected"), (None, "unknown_person")],
)
async def test_nobody_but_a_connection_gets_a_message(union, outcome):
    target = engagement_member(3)
    respond, posts = linkedin({target: top_card(target, union)} if union else {})
    result = await send(respond, target)
    assert result["outcome"] == outcome
    assert posts == []
    messages.MessageResult.model_validate(result)


@pytest.mark.asyncio
async def test_a_message_naming_someone_with_no_first_name_isn_t_sent():
    target = engagement_member(3)
    respond, posts = linkedin({target: top_card(target, CONNECTED, first_name=None)})
    assert (await send(respond, target))["outcome"] == "no_name"
    assert posts == []
    # A message that names nobody still goes.
    result = await send(respond, target, message="Glad we're connected.")
    assert result["outcome"] == "sent"
    assert posts[0]["message"]["body"]["text"] == "Glad we're connected."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "outcome"),
    [
        (lambda r: httpx.Response(429), "limit"),
        (lambda r: httpx.Response(400, json={"message": "weekly limit reached"}), "limit"),
        (lambda r: httpx.Response(422, json={"status": 422}), "refused"),
        (lambda r: httpx.Response(500), "uncertain"),
        (lambda r: httpx.Response(200, text="not json"), "sent"),
    ],
)
async def test_what_linkedin_s_answer_to_the_message_means(answer, outcome):
    target = engagement_member(3)
    respond, posts = linkedin({target: top_card(target, CONNECTED)}, answer)
    result = await send(respond, target)
    assert result["outcome"] == outcome
    assert len(posts) == 1
    messages.MessageResult.model_validate(result)


@pytest.mark.asyncio
async def test_no_answer_means_the_message_may_have_gone_out():
    target = engagement_member(3)

    def broken(request):
        raise httpx.ReadTimeout("no answer", request=request)

    respond, _posts = linkedin({target: top_card(target, CONNECTED)}, broken)
    assert (await send(respond, target))["outcome"] == "uncertain"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (httpx.Response(302, headers={"location": "/checkpoint/challenge"}), "challenge"),
        (httpx.Response(401), "session_expired"),
        (httpx.Response(403), "access_denied"),
    ],
)
async def test_a_warning_on_the_message_stops_sending(answer, code):
    target = engagement_member(4)
    respond, _posts = linkedin({target: top_card(target, CONNECTED)}, lambda r: answer)
    with pytest.raises(CollectionError, match=code):
        await send(respond, target)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("profile", "message", "token"),
    [
        ("not a profile/at all", MESSAGE, ORIGIN_ID),
        ("someone", "", ORIGIN_ID),
        ("someone", "x" * (messages.MESSAGE_LIMIT + 1), ORIGIN_ID),
        ("someone", MESSAGE, "not-a-uuid"),
    ],
    ids=["bad-profile", "empty", "too-long", "bad-token"],
)
async def test_the_sandbox_refuses_anything_outside_its_contract(profile, message, token):
    respond, posts = linkedin({})
    with pytest.raises(CollectionError, match="unsupported_contract"):
        await send(respond, profile, message=message, token=token)
    assert posts == []


# ---- the thread, read again just before a campaign's message goes ------------------------------

# When the run began, and so before its inbox read.
BEGAN = 1797100000000
GRAPHQL = "/voyager/api/voyagerMessagingGraphQL/graphql"


def conversation(thread: str, person: str, at_ms: int, *, group=False, also=None) -> dict:
    people = [{"id": person, "first": "Raghav", "last": "Arora"}]
    if also:
        people.append({"id": also, "first": "Someone", "last": "Else"})
    return {"id": thread, "last_activity_ms": at_ms, "participants": people, "group_chat": group}


def said(person: str, at_ms: int, body: str, n: int) -> dict:
    sender = {"id": person, "first": "X", "last": "Y"}
    return {"id": f"2-m{n}==", "created_ms": at_ms, "body": body, "sender": sender}


def inbox(cards: dict, conversations: list[dict], threads: dict, *, fail=None):
    """A mock LinkedIn with the member's inbox: conversations newest first, paged by
    lastUpdatedBefore, and each thread's messages, paged back by deliveredAt."""

    respond, posts = linkedin(cards)
    reads: list[str] = []

    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path != GRAPHQL:
            return respond(request)
        query = request.url.params["queryId"].split(".")[0]
        reads.append(query)
        if fail:
            return fail(request)
        values = _variables(request)
        if query == "messengerConversations":
            before = int(values["lastUpdatedBefore"])
            page = sorted(
                (c for c in conversations if c["last_activity_ms"] < before),
                key=lambda c: -c["last_activity_ms"],
            )[:20]
            return httpx.Response(200, json=_conversation_payload(page))
        assert query == "messengerMessages"
        thread = values["conversationUrn"].rsplit(",", 1)[1].rstrip(")")
        before = int(values["deliveredAt"])
        page = sorted(
            (m for m in threads.get(thread, []) if m["created_ms"] < before),
            key=lambda m: -m["created_ms"],
        )[:20]
        return httpx.Response(200, json=_messages_payload(page))

    return route, posts, reads


async def guarded(route, profile, *, known=(), deadline=None, clock=None, message=MESSAGE):
    async with httpx.AsyncClient(transport=httpx.MockTransport(route)) as client:
        return await messages.send_message(
            validate_session(session_envelope()),
            ACTOR,
            client=client,
            profile=profile,
            message=message,
            origin_token=str(uuid4()),
            guard={"since_ms": BEGAN, "known": list(known)},
            deadline=deadline,
            sleep=no_wait,
            **({"clock": clock} if clock else {}),
        )


@pytest.mark.asyncio
async def test_a_campaign_s_message_goes_when_nobody_wrote_in_the_thread_since_the_run_began():
    target = engagement_member(3)
    other = engagement_member(4)
    route, posts, reads = inbox(
        {target: top_card(target, CONNECTED)},
        [
            # Another person's thread moved today; this person's didn't.
            conversation("2-b==", other, BEGAN + 3_600_000),
            conversation("2-a==", target, BEGAN - 86_400_000),
        ],
        {},
    )
    result = await guarded(route, target)
    assert result["outcome"] == "sent" and len(posts) == 1
    # The inbox is read down to the run's start, and no thread's messages are needed.
    assert reads == ["messengerConversations"]


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["person", "sender"])
async def test_a_reply_or_the_sender_s_own_message_since_the_run_began_stops_the_message(by):
    target = engagement_member(3)
    wrote = BEGAN + 2 * 3_600_000
    author = target if by == "person" else OWNER
    route, posts, reads = inbox(
        {target: top_card(target, CONNECTED)},
        [conversation("2-a==", target, wrote)],
        {
            "2-a==": [
                said(OWNER, BEGAN - 5 * 86_400_000, "Hi Raghav, glad to connect.", 1),
                said(author, wrote, "Free for a call Thursday?", 2),
            ]
        },
    )
    result = await guarded(route, target)
    assert result["outcome"] == "moved"
    assert posts == []
    assert reads == ["messengerConversations", "messengerMessages"]
    messages.MessageResult.model_validate(result)


@pytest.mark.asyncio
async def test_tin_s_own_words_in_the_thread_and_older_messages_aren_t_news():
    target = engagement_member(3)
    sent = BEGAN + 600_000
    route, posts, _reads = inbox(
        {target: top_card(target, CONNECTED)},
        [conversation("2-a==", target, sent)],
        {
            "2-a==": [
                said(target, BEGAN - 3 * 86_400_000, "Thanks, happy to.", 1),
                # As LinkedIn shows it: spacing changed, the name filled in.
                said(OWNER, sent, "Thanks  Raghav,   how is hiring?\n", 2),
            ]
        },
    )
    result = await guarded(route, target, known=["Thanks {first_name}, how is hiring?"])
    assert result["outcome"] == "sent" and len(posts) == 1


@pytest.mark.asyncio
async def test_the_thread_is_found_however_many_conversations_moved_since_the_run_began():
    target = engagement_member(3)
    wrote = BEGAN + 60_000
    busy = [
        conversation(f"2-c{n}==", engagement_member(100 + n), BEGAN + 3_600_000 + n * 1000)
        for n in range(45)
    ]
    # A group thread with the person is not their thread.
    group = conversation("2-g==", target, BEGAN + 120_000, group=True, also=engagement_member(9))
    route, posts, reads = inbox(
        {target: top_card(target, CONNECTED)},
        [*busy, group, conversation("2-a==", target, wrote)],
        {"2-a==": [said(target, wrote, "Yes, let's talk.", 1)]},
    )
    result = await guarded(route, target)
    assert result["outcome"] == "moved" and posts == []
    assert reads.count("messengerConversations") == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fail",
    [
        lambda r: httpx.Response(500),
        lambda r: httpx.Response(200, json={"data": {}}),
    ],
    ids=["linkedin-down", "unknown-shape"],
)
async def test_a_thread_that_can_t_be_read_leaves_the_message_unsent_to_try_again(fail):
    target = engagement_member(3)
    route, posts, _reads = inbox({target: top_card(target, CONNECTED)}, [], {}, fail=fail)
    result = await guarded(route, target)
    assert result["outcome"] == "unchecked" and posts == []
    messages.MessageResult.model_validate(result)


@pytest.mark.asyncio
async def test_a_signed_out_session_while_reading_the_thread_stops_sending():
    target = engagement_member(3)
    route, posts, _reads = inbox(
        {target: top_card(target, CONNECTED)}, [], {}, fail=lambda r: httpx.Response(401)
    )
    with pytest.raises(CollectionError, match="session_expired"):
        await guarded(route, target)
    assert posts == []


@pytest.mark.asyncio
async def test_reads_that_would_leave_the_post_no_time_send_nothing():
    target = engagement_member(3)
    route, posts, reads = inbox(
        {target: top_card(target, CONNECTED)},
        [conversation("2-a==", target, BEGAN - 86_400_000)],
        {},
    )
    # The thread read in time, and the clock then ran past what the POST needs.
    ticks = iter(range(100))
    result = await guarded(route, target, deadline=1, clock=lambda: next(ticks))
    assert result["outcome"] == "unchecked" and posts == []
    assert reads == ["messengerConversations"]
    # Out of time before the thread was read: nothing is read or sent.
    reads.clear()
    result = await guarded(route, target, deadline=0, clock=lambda: 0)
    assert result["outcome"] == "unchecked" and posts == [] and reads == []


@pytest.mark.parametrize(
    "guard",
    [
        {"since_ms": "yesterday"},
        {"since_ms": BEGAN, "known": ["x"] * (messages.KNOWN_MAX + 1)},
        {"since_ms": BEGAN, "extra": 1},
    ],
)
def test_a_guard_outside_the_contract_is_refused(guard):
    assert not messages.valid_guard(guard)
    assert messages.valid_guard(None) and messages.valid_guard({"since_ms": BEGAN})


@pytest.mark.parametrize(
    ("value", "profile"),
    [
        ("https://www.linkedin.com/in/raghav-arora/", "raghav-arora"),
        ("linkedin.com/in/jp-mohler", "jp-mohler"),
        ("https://linkedin.com/in/tu%C4%9Fay-aly%C4%B1ld%C4%B1z?trk=x", "tuğay-alyıldız"),
        ("http://uk.linkedin.com/in/someone/details/", "someone"),
        (engagement_member(7), engagement_member(7)),
        (f"https://www.linkedin.com/in/{engagement_member(8)}", engagement_member(8)),
    ],
)
def test_people_are_named_by_profile_link_or_profile_id(value, profile):
    assert store.profile_of(value) == profile


@pytest.mark.parametrize(
    "value",
    ["Raghav Arora", "https://example.com/in/raghav", "https://www.linkedin.com/company/tin"],
)
def test_anything_else_is_refused_with_what_was_wrong(value):
    with pytest.raises(store.MessageInputError, match="isn't a LinkedIn profile link"):
        store.profile_of(value)


def test_everyone_is_named_once_in_order():
    assert store.profiles_of(
        [
            "https://www.linkedin.com/in/b/",
            "linkedin.com/in/A",
            "https://www.linkedin.com/in/a",
        ]
    ) == ["b", "A"]
    with pytest.raises(store.MessageInputError):
        store.profiles_of([])


def test_the_sending_hours_follow_the_time_zone_the_run_names():
    assert store.checked_timezone("America/Los_Angeles") == "America/Los_Angeles"
    assert store.checked_timezone("") is None
    assert store.checked_timezone(None) is None
    with pytest.raises(store.MessageInputError, match="time zone"):
        store.checked_timezone("San Francisco")


def settings(**extra):
    return {
        "timezone": "America/Los_Angeles",
        "start_minute": 9 * 60,
        "end_minute": 17 * 60,
        "daily_cap": 15,
        "weekly_cap": 60,
        "paused_until": None,
        **extra,
    }


def test_messages_go_a_few_minutes_apart_in_san_francisco_working_hours():
    # Monday 14 December 2026, 08:00 in San Francisco: before the window opens.
    monday = datetime(2026, 12, 14, 16, tzinfo=UTC)
    slot = store.next_slot(monday, settings(), [], uuid4())
    assert slot == datetime(2026, 12, 14, 17, tzinfo=UTC)  # 09:00 PST
    # The next one waits at least the gap, at most the gap and the spread.
    row = uuid4()
    after = store.next_slot(slot, settings(), [slot], row)
    assert store.GAP <= after - slot <= store.GAP + timedelta(seconds=store.SPREAD_SECONDS)
    # 17:00 in San Francisco is past the window: Tuesday 09:00.
    evening = datetime(2026, 12, 15, 1, tzinfo=UTC)
    assert store.next_slot(evening, settings(), [], uuid4()) == datetime(
        2026, 12, 15, 17, tzinfo=UTC
    )


def test_messages_have_their_own_caps_with_no_halved_first_week():
    monday = datetime(2026, 12, 14, 17, tzinfo=UTC)
    # Twenty already went today: the next one waits for Tuesday morning, though the account's
    # connection requests cap at 15 and it never sent a message before.
    sent = [monday + timedelta(minutes=5 * i) for i in range(store.DAILY_CAP)]
    later = sent[-1] + timedelta(minutes=30)
    assert store.next_slot(later, settings(), sent, uuid4()) == datetime(
        2026, 12, 15, 17, tzinfo=UTC
    )
    nineteen = sent[:-1]
    assert store.next_slot(later, settings(), nineteen, uuid4()) == later


def test_the_report_says_what_happened_to_each_person():
    sent_at = datetime(2026, 12, 14, 17, 5, tzinfo=UTC)
    rows = [
        {
            "profile": "raghav-arora",
            "first_name": "Raghav",
            "status": "sent",
            "sent_at": sent_at,
            "thread": THREAD,
        },
        {
            "profile": "someone",
            "first_name": None,
            "status": "not_connected",
            "sent_at": None,
            "thread": None,
        },
    ]
    counts = {"sent": 1, "not_connected": 1}
    summary = store.summary_sentence(counts)
    assert summary == "1 LinkedIn message sent, 1 not a connection, skipped."
    text = store.report(rows, MESSAGE, summary, "America/Los_Angeles")
    assert "> hey {first_name}." in text
    assert "| [raghav-arora](https://www.linkedin.com/in/raghav-arora/) | Raghav | sent |" in text
    assert "14 Dec 09:05" in text
    assert "https://www.linkedin.com/messaging/thread/2-ZTk0YTM2ZjQtNDhlYS00ZGE3/" in text


def test_the_workflow_is_a_personal_linkedin_workflow_a_teammate_can_run_on_an_account():
    workflow = next(w for w in BUILTIN_WORKFLOWS if w.key == store.KEY)
    assert workflow.executor == store.KEY
    assert store.KEY in SESSION_EXECUTORS and store.KEY in ACCOUNT_EXECUTORS
    schema = workflow.definition["input_schema"]
    assert set(schema["required"]) == {"project_id", "people", "message"}
    assert {"account", "timezone"} <= set(schema["properties"])


def test_the_workflow_is_started_by_an_agent_not_from_the_catalog():
    workflow = next(w for w in BUILTIN_WORKFLOWS if w.key == store.KEY)
    assert workflow.definition.get("agent_only") is True
    # Still listed over MCP, where an agent starts it.
    assert workflow.definition.get("public_discovery", True) is True
