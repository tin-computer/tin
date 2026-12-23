"""New leads, booked calls and website questions in the main channel: off by default, one post
each, who is tagged, nothing from before the switch, no tests or spam, and the visit post that
folds into the daily one. Synthetic Slack, PostHog and people throughout."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from test_connection_collection import USER
from test_connection_collection import collection_db as collection_db
from test_leads import lead
from test_linkedin_accepts import REQUEST, Profiles, accepted, campaign, settings
from test_linkedin_engagers import fixture, member
from test_main_channel import FOUNDER, MAIN, main
from test_posthog_visits import connected
from test_rb2b import rb2b_fixture
from test_rb2b_alerts import no_temporal as no_temporal
from test_rb2b_alerts import visit
from test_rb2b_slack import Slack, buttons, text_of

from tin_lite import main_channel, notifications_daily, rb2b_alerts, rb2b_slack
from tin_lite import main_channel_leads as leads
from tin_lite import people_records as records
from tin_lite import weekly_update as wu

JAKE = "U0AJAKE"
NOW = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)
LINK = "https://www.linkedin.com/in/person-1"


def runtime(f, slack, posthog=None):
    return SimpleNamespace(
        database=f.db,
        storage=f.storage,
        integrations=SimpleNamespace(slack=slack, posthog=posthog),
    )


async def on(f, *posts, tag=FOUNDER, ago=timedelta(days=1)):
    """The main channel with these messages, turned on `ago`."""

    await main(f, *posts, tag=tag)
    await f.db.pool.execute("UPDATE main_channels SET updated_at = $1", datetime.now(UTC) - ago)


async def sender_known(f, member_id=USER):
    await f.db.pool.execute(
        """INSERT INTO rb2b_hooks (project_id, token_hash, token_ciphertext, created_by,
               alert_member, alert_member_name, alert_slack_user_id)
           VALUES ($1, $2, 'x', $3, $3, 'Jake', $4)""",
        f.project.id,
        "a" * 64,
        member_id,
        JAKE,
    )


async def did(f, record_id, kind, *, ago=timedelta(minutes=5), read=None, **detail):
    """One event `ago`, which Tin recorded `read` ago (as it happened, unless said)."""

    now = datetime.now(UTC)
    async with f.db.pool.acquire() as conn:
        await records.add_event(
            conn,
            f.project.id,
            record_id,
            kind=kind,
            event_key=f"test:{uuid4()}",
            occurred_at=now - ago,
            detail=detail,
        )
        await conn.execute(
            "UPDATE record_events SET recorded_at = $1 WHERE recorded_at > $2",
            now - (ago if read is None else read),
            now,
        )


async def dana(f, fit=4, **more):
    """Dana, whose company visited two weeks ago and who accepted a request just now."""

    person = await lead(
        f,
        1,
        name="Dana Reyes",
        company="Northwind Health",
        position="Head of Analytics",
        **more,
    )
    if fit is not None:
        async with f.db.pool.acquire() as conn:
            await records.set_values(
                conn,
                f.project.id,
                person,
                [records.Value("icp_fit", fit, "Runs analytics at a hospital group.")],
                set_by_kind="run",
                set_by="test",
            )
    await did(
        f,
        person,
        "visited",
        ago=timedelta(days=14),
        source=records.COMPANY_VISIT,
        page="/pricing",
        stops=[{"path": "/pricing", "url": "", "seconds": 53}],
    )
    await did(f, person, "accepted", member=USER)
    return person


async def post(f, slack):
    return await leads.post_leads(runtime(f, slack), settings(), profiles=Profiles())


def day(ago: timedelta) -> str:
    return leads.day_words(datetime.now(UTC) - ago, ZoneInfo("UTC"), datetime.now(UTC))


# New leads.


async def test_no_lead_posts_until_the_message_is_on(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await dana(f)
    assert await post(f, slack) == 0
    await on(f, main_channel.ASKED, main_channel.BLOG_WAITING)
    assert await post(f, slack) == 0
    assert slack.posts == []


async def test_a_second_signal_posts_the_lead_once_with_the_agreed_words(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await on(f, main_channel.NEW_LEAD)
    person = await dana(f)
    assert await post(f, slack) == 1
    (body,) = slack.bodies
    assert slack.posts[0]["channel"] == MAIN
    assert text_of(body) == (
        f"<@{FOUNDER}> *Dana Reyes, Head of Analytics at Northwind Health · Strong fit*\n"
        "*Why they fit:* Runs analytics at a hospital group.\n"
        "*What they did:* someone at Northwind Health visited the site for 53s "
        f"{day(timedelta(days=14))}, and Dana accepted Jake's request "
        f"{day(timedelta(minutes=5))}"
    )
    assert buttons(body) == [
        ("Open LinkedIn", LINK),
        ("Open in Tin", f"https://app.tin.test/leads?project={f.project.id}&person={person}"),
    ]
    # Never again, whatever they do next.
    await did(f, person, "replied", ago=timedelta(minutes=1), member=USER)
    assert await post(f, slack) == 0
    assert len(slack.posts) == 1


async def test_the_sender_is_tagged_when_their_slack_user_is_known(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await on(f, main_channel.NEW_LEAD)
    await sender_known(f)
    await dana(f)
    assert await post(f, slack) == 1
    said = text_of(slack.bodies[0])
    assert said.startswith(f"<@{JAKE}> *Dana Reyes")
    assert "Dana accepted your request" in said


async def test_the_sender_of_a_visitors_request_is_tagged_too(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await on(f, main_channel.NEW_LEAD, tag=None)
    person = await lead(f, 1, name="Dana Reyes", icp_fit=3)
    await accepted(f, person, 1)
    await did(f, person, "accepted", ago=timedelta(days=3), member=USER)
    await did(f, person, "visited", source="rb2b", open_seconds=130)
    # Nobody to tag: no mention.
    assert await post(f, slack) == 1
    said = text_of(slack.bodies[0])
    assert said.startswith("*Dana Reyes · Good fit*\n")
    assert "Why they fit" not in said
    assert "and visited the site for 2m" in said
    # The same with Jake's Slack user known.
    await f.db.pool.execute("DELETE FROM rb2b_slack_posts")
    await sender_known(f)
    assert await post(f, slack) == 1
    assert text_of(slack.bodies[1]).startswith(f"<@{JAKE}> *Dana Reyes")


async def test_a_reply_posts_whatever_the_fit_and_quotes_it(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await on(f, main_channel.NEW_LEAD)
    await sender_known(f)
    person = await lead(f, 1, name="Dana Reyes", company="Northwind Health")
    await accepted(f, person, 1, campaign_id=await campaign(f, "Hospitals", [REQUEST]))
    said = datetime.now(UTC) - timedelta(minutes=30)
    await f.db.pool.execute(
        """INSERT INTO linkedin_inbox_conversations (project_id, member, conversation_id, url,
               participants, last_activity_at)
           VALUES ($1, $2, 't1', 'https://x', $3::jsonb, $4)""",
        f.project.id,
        USER,
        json.dumps([{"member": member(1), "slug": "person-1"}]),
        said,
    )
    await f.db.pool.execute(
        """INSERT INTO linkedin_inbox_messages (project_id, member, conversation_id, message_id,
               created_at, direction, body)
           VALUES ($1, $2, 't1', 'm1', $3, 'inbound', $4)""",
        f.project.id,
        USER,
        said,
        "Yes, send me more.\n\nDoes it work with <!channel>?",
    )
    await did(f, person, "replied", ago=timedelta(minutes=30), member=USER)
    # The founder already answered: the lead is handed over, and still posted.
    async with f.db.pool.acquire() as conn:
        await records.set_lead_status(
            conn, f.project.id, person, "handed_over", set_by_kind="member", set_by=USER
        )
    assert await post(f, slack) == 1
    assert text_of(slack.bodies[0]) == (
        f"<@{JAKE}> *Dana Reyes at Northwind Health · Fit not scored*\n"
        f"*What they did:* Dana replied to you on LinkedIn {day(timedelta(minutes=30))}\n"
        "> Yes, send me more.\n"
        "> Does it work with &lt;!channel&gt;?"
    )


async def test_who_is_not_a_lead(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await on(f, main_channel.NEW_LEAD)
    # A weak fit with two signals, and a strong one with one signal given twice.
    await dana(f, fit=2)
    once = await lead(f, 2, fit=4, name="Ada Park")
    await did(f, once, "visited", ago=timedelta(days=2), source="rb2b")
    await did(f, once, "visited", source="posthog", tier="lead")
    # An accepted request is also a new connection: one signal.
    joined = await lead(f, 3, fit=4, name="Lee Moss")
    await did(f, joined, "accepted", member=USER)
    await did(f, joined, "new_connection")
    # A customer, and someone who said no.
    for index, more in ((4, {"customer": "yes"}), (5, {"web_tier": "user"}), (6, {})):
        other = await lead(f, index, fit=4, name=f"Person {index}", **more)
        await did(f, other, "viewed", ago=timedelta(days=2))
        await did(f, other, "replied", member=USER)
    async with f.db.pool.acquire() as conn:
        await records.set_lead_status(
            conn,
            f.project.id,
            other,
            "closed",
            set_by_kind="member",
            set_by=USER,
            close_reason="lost",
        )
    assert await post(f, slack) == 0
    assert slack.posts == []


async def test_nothing_older_than_the_switch_on_is_posted(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await on(f, main_channel.NEW_LEAD, ago=timedelta(minutes=1))
    person = await dana(f)
    replied = await lead(f, 2, name="Ada Park")
    await did(f, replied, "replied", ago=timedelta(hours=2), read=timedelta(0), member=USER)
    assert await post(f, slack) == 0
    # A new signal of a kind they already gave doesn't make them a lead again; a reply does.
    await did(f, person, "visited", ago=timedelta(0), source="rb2b")
    assert await post(f, slack) == 0
    await did(f, person, "replied", ago=timedelta(0), member=USER)
    assert await post(f, slack) == 1


def happened(kind, days, *, recorded=0.0, **detail):
    return leads.Event(
        kind, NOW - timedelta(days=days), NOW - timedelta(days=recorded), detail, None
    )


def test_the_lead_rule():
    since = NOW - timedelta(days=30)

    def rule(fit, *events, since=since):
        return leads.lead_moment(fit, list(events), since=since, now=NOW)

    visit_, view = happened("visited", 5, source="rb2b"), happened("viewed", 1)
    assert rule(3, view, visit_) is view
    assert rule(2, view, visit_) is None and rule(None, view, visit_) is None
    assert rule(4, view) is None
    # Asked for something, by a visitor report; a visit RB2B named carries the tier too.
    form = happened("visited", 1, tier="lead")
    assert rule(None, form) is form
    assert rule(None, happened("visited", 1, tier="lead", source="rb2b")) is None
    # Read long after, or happened long ago: not news.
    assert rule(3, visit_, happened("viewed", 1, recorded=3)) is None
    assert rule(3, happened("visited", 20), happened("viewed", 8)) is None
    # A first signal from last season still pairs with a new one, as in the weekly update.
    assert rule(3, happened("visited", 120), view) is view
    # A lead since last month: another visit is not news, their reply is.
    old = (happened("visited", 40), happened("viewed", 30))
    reply = happened("replied", 1)
    assert rule(3, *old, happened("reacted", 1)) is None and rule(3, *old, reply) is reply
    assert rule(3, visit_, view, since=NOW - timedelta(hours=1)) is None


def test_the_fit_reads_as_tin_names_it():
    assert [leads.fit_words(n) for n in (4, 3, 2, 1, None)] == [
        "Strong fit",
        "Good fit",
        "Weak fit",
        "Not a fit",
        "Fit not scored",
    ]


# Booked calls and website questions.


def booked(**changes) -> leads.Asked:
    at = changes.pop("at", NOW)
    facts = {
        "id": "event-1",
        "kind": leads.BOOKED,
        "at": at,
        "email": "dana@northwind.health",
        "company": "Northwind Health",
        "arrived_at": at - timedelta(minutes=6, seconds=20),
        "source": "from ChatGPT",
        "page": "/pricing/",
        "clicked": "Book a Call",
        "clicked_at": at - timedelta(minutes=6, seconds=14),
    }
    return leads.Asked(**{**facts, **changes})


def test_a_booked_call_reads_as_agreed():
    asked = booked()
    said = leads.arrived_words(asked, ZoneInfo("UTC"), NOW)
    body = leads.asked_message(asked, None, tag=FOUNDER, did=said, url="https://app.tin.test")
    assert text_of(body) == (
        f"<@{FOUNDER}> *Someone at Northwind Health booked a call · Fit not scored*\n"
        "*What they did:* arrived from ChatGPT on your pricing page, clicked Book a Call "
        "6 seconds later and booked within 7 minutes"
    )
    assert buttons(body) == [("Open in Tin", "https://app.tin.test")]
    # Without the visit, only what Tin knows.
    plain = booked(arrived_at=None)
    assert leads.arrived_words(plain, ZoneInfo("UTC"), NOW) == "booked a call today"


def test_a_question_is_quoted():
    asked = booked(kind=leads.QUESTION, question="Do you sign a BAA?\n*Asking* for <@U1>")
    body = leads.asked_message(asked, None, tag=None, did="asked today", url="https://x")
    lines = text_of(body).splitlines()
    assert lines[0] == (
        "*Someone at Northwind Health asked a question on the website · Fit not scored*"
    )
    assert lines[2:] == ["> Do you sign a BAA?", "> *Asking* for &lt;@U1&gt;"]


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("call_booked", leads.BOOKED),
        ("Meeting Scheduled", leads.BOOKED),
        ("demoBooked", leads.BOOKED),
        ("contact_form_submitted", leads.QUESTION),
        ("question asked", leads.QUESTION),
        ("book_a_call_clicked", None),
        ("booking_started", None),
        ("signed_up", None),
        ("contact_created", None),
    ],
)
def test_which_conversion_events_are_a_booking_or_a_question(name, kind):
    assert leads.asked_kind(name) == kind


@pytest.mark.parametrize(
    "changes",
    [
        {"email": "test@northwind.health"},
        {"email": "dana+test@northwind.health"},
        {"email": "dana@example.com"},
        {"email": "jake@app.acme.test-site.io"},
        {"email": "lee@agency.io"},
        {"kind": leads.QUESTION, "question": "Test test"},
        {"kind": leads.QUESTION, "question": "12345 !!"},
        {"kind": leads.QUESTION, "question": "Buy links https://a.io and https://b.io"},
    ],
)
def test_tests_and_spam_are_dropped(changes):
    site = "https://www.acme.test-site.io"
    assert leads.dropped(booked(**changes), site=site, not_leads=["agency.io"])


def test_a_real_booking_or_question_is_kept():
    assert not leads.dropped(booked(), site="https://www.acme.io")
    assert not leads.dropped(booked(email=""))
    question = "Can I test it on https://northwind.health first?"
    assert not leads.dropped(booked(kind=leads.QUESTION, question=question))


async def test_an_asked_event_posts_once_only_when_on_and_new(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    run, now = runtime(f, slack), datetime.now(UTC)
    asked = booked(at=now - timedelta(minutes=5), company="")

    async def go(one):
        return await leads.post_asked_event(run, settings(), f.project.id, one)

    assert await go(asked) == "off"
    await on(f, main_channel.NEW_LEAD)
    assert await go(asked) == "off"
    await on(f, main_channel.ASKED, ago=timedelta(minutes=1))
    assert await go(asked) == "old"
    await on(f, main_channel.ASKED)
    assert await go(booked(at=now, email="test@acme.io")) == "dropped"
    assert await go(asked) == "sent"
    assert await go(asked) == "already"
    # No company given: the address's own.
    assert "*Someone at northwind.health booked a call" in text_of(slack.bodies[0])
    assert len(slack.posts) == 1


class PostHog:
    """The project's PostHog: a booking, its repeat from the server, a test and a click."""

    def __init__(self, at):
        self.at, self.queries = at, []

    async def call(self, operation, arguments, **rest):
        assert operation == "query.hogql" and rest["run_id"] is None
        self.queries.append(arguments["query"])
        if "toString(uuid)" in arguments["query"]:

            def row(id_, name, seconds, email, question=None):
                at = (self.at + timedelta(seconds=seconds)).isoformat()
                return [id_, name, at, f"p-{email}", "d-1", "session-0001", email, question]

            return {
                "rows": [
                    row("e1", "call_booked", 0, "dana@northwind.health"),
                    row("e2", "call_booked", 20, "dana@northwind.health"),
                    row("e3", "call_booked", 30, "test@northwind.health"),
                    row("e4", "contact_form_submitted", 60, "lee@moss.io", "Do you sign a BAA?"),
                ]
            }

        def seen(event, before, path, text=None):
            values = [None] * 22
            values[0] = (self.at - timedelta(seconds=before)).isoformat()
            values[1], values[2], values[9] = event, path, "chatgpt.com"
            values[21] = text
            return values

        return {
            "rows": [
                seen("$pageview", 380, "/pricing"),
                seen("$autocapture", 378, "/pricing", "Compare plans"),
                seen("$autocapture", 374, "/pricing", "Book a Call"),
            ]
        }


async def test_bookings_and_questions_are_read_from_posthog(collection_db, monkeypatch):
    f = await fixture(collection_db)
    slack, posthog = Slack(f.db), PostHog(datetime.now(UTC) - timedelta(minutes=10))
    run = runtime(f, slack, posthog)
    person = await lead(f, 1, fit=4, name="Dana Reyes", company="Northwind Health")
    async with f.db.pool.acquire() as conn:
        await records.upsert_person(
            conn,
            f.project.id,
            {"linkedin_slug": "person-1", "email": "dana@northwind.health"},
            source="test",
        )
    # Off, on without PostHog, and on with no event named: nothing is read.
    assert await leads.post_asked(run, settings()) == 0
    await on(f, main_channel.ASKED)
    assert await leads.post_asked(run, settings()) == 0
    connected(f, monkeypatch)
    assert await leads.post_asked(run, settings()) == 0
    assert posthog.queries == []
    events = ["call_booked", "signed_up", "contact_form_submitted"]
    f.storage.repo.edit(
        {wu.CONFIG_PATH: json.dumps({"conversion_events": events}).encode()}, message="config"
    )
    assert await leads.post_asked(run, settings()) == 2
    assert "'signed_up'" not in posthog.queries[0]
    call, question = slack.bodies
    assert text_of(call) == (
        f"<@{FOUNDER}> *Dana Reyes at Northwind Health booked a call · Strong fit*\n"
        "*What they did:* arrived from ChatGPT on your pricing page, clicked Book a Call "
        "6 seconds later and booked within 7 minutes"
    )
    assert buttons(call)[0] == ("Open LinkedIn", LINK)
    assert buttons(call)[1][1].endswith(f"&person={person}")
    assert text_of(question).endswith("\n> Do you sign a BAA?")
    # The next pass reads the events again, posts nothing and asks about no visit.
    asked = len(posthog.queries)
    assert await leads.post_asked(run, settings()) == 0
    assert len(posthog.queries) == asked + 1 and len(slack.posts) == 2


# The visit post, folded into the daily one.


async def daily(f, on_=True):
    await f.db.pool.execute(
        """INSERT INTO notification_channels (project_id, channel_id, channel_name, daily_post)
           VALUES ($1, 'C0CNOTIFY', 'tin-acme-notifications', $2)
           ON CONFLICT (project_id) DO UPDATE SET daily_post = EXCLUDED.daily_post""",
        f.project.id,
        on_,
    )


@pytest.mark.parametrize(
    ("daily_post", "new_lead", "folded"),
    [(True, True, True), (True, False, False), (False, True, False)],
)
async def test_a_visit_folds_only_with_both_the_daily_post_and_new_leads_on(
    collection_db, monkeypatch, daily_post, new_lead, folded
):
    f = await rb2b_fixture(collection_db)
    slack = Slack(f.db)
    await daily(f, daily_post)
    await main(f, *([main_channel.NEW_LEAD] if new_lead else [main_channel.ASKED]))
    work, run_id = await visit(f, monkeypatch, slack)
    await work.notify(run_id)
    await work.notify(run_id)
    assert len(slack.bodies) == (0 if folded else 1)
    # The claim and the queued request are the same either way.
    (request,) = await f.db.pool.fetch("SELECT * FROM linkedin_requests")
    alert = await f.db.pool.fetchrow("SELECT * FROM rb2b_alerts")
    assert request["status"] == "queued" and request["member"] == USER
    assert alert["request_id"] == request["id"] and alert["member"] == USER
    # The daily post lists the visitor exactly when no post of their own did.
    async with f.db.pool.acquire() as conn:
        listed = await rb2b_slack.digest_people(
            conn,
            f.project.id,
            datetime.now(UTC) - timedelta(hours=1),
            datetime.now(UTC) + timedelta(minutes=1),
        )
    assert len(listed) == (1 if folded else 0)
    # Found already connected later: only a visit that was posted is followed.
    await f.db.pool.execute("UPDATE linkedin_requests SET status = 'connected'")
    done = await rb2b_alerts.follow_up(runtime(f, slack), settings())
    assert done["connected"] == (0 if folded else 1)


async def test_the_daily_post_names_a_folded_strong_fit(collection_db, monkeypatch):
    f = await rb2b_fixture(collection_db)
    slack = Slack(f.db)
    await daily(f)
    await main(f, main_channel.NEW_LEAD)
    work, run_id = await visit(f, monkeypatch, slack)
    await work.notify(run_id)
    await f.db.pool.execute(
        "UPDATE record_events SET recorded_at = $1", datetime(2026, 12, 21, 12, tzinfo=UTC)
    )
    now = datetime(2026, 12, 22, 9, 30, tzinfo=UTC)
    assert await notifications_daily.post_daily(runtime(f, slack), settings(), now=now) == 1
    assert "*On the site*\n• <https://www.linkedin.com/in/jane-doe-1234|Jane Doe>" in text_of(
        slack.bodies[0]
    )
