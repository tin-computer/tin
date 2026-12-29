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
from test_campaign_rule import did as viewed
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

from tin_lite import main_channel, notifications_daily, people_intent, rb2b_alerts, rb2b_slack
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
    await f.db.pool.execute("UPDATE main_channels SET posts_since = $1", datetime.now(UTC) - ago)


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


async def did(f, record_id, kind, *, ago=timedelta(minutes=5), **detail):
    """One event `ago`, and their intent worked out again."""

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
    await scored(f, record_id)


async def scored(f, *ids):
    async with f.db.pool.acquire() as conn:
        await people_intent.refresh(conn, f.project.id, list(ids))


async def read_pricing(f, person, *, ago=timedelta(minutes=5)):
    await did(
        f,
        person,
        "visited",
        ago=ago,
        source="rb2b",
        page="/pricing",
        open_seconds=53,
        stops=[{"path": "/pricing", "url": "", "seconds": 53}],
    )


async def wrote(f, person, index, body, *, ago=timedelta(minutes=30), read=timedelta(minutes=5)):
    """Jake wrote to them in a thread, and they answered `ago`; Tin read it `read` ago."""

    now, thread = datetime.now(UTC), f"t{index}"
    await f.db.pool.execute(
        """INSERT INTO linkedin_inbox_conversations (project_id, member, conversation_id, url,
               participants, last_activity_at)
           VALUES ($1, $2, $3, 'https://x', $4::jsonb, $5) ON CONFLICT DO NOTHING""",
        f.project.id,
        USER,
        thread,
        json.dumps([{"member": member(index), "slug": f"person-{index}"}]),
        now - ago,
    )
    for direction, at, said in (
        ("outbound", now - ago - timedelta(hours=1), "Thanks for connecting."),
        ("inbound", now - ago, body),
    ):
        await f.db.pool.execute(
            """INSERT INTO linkedin_inbox_messages (project_id, member, conversation_id,
                   message_id, created_at, direction, body, first_seen_at)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8)""",
            f.project.id,
            USER,
            thread,
            uuid4().hex,
            at,
            direction,
            said,
            now - read,
        )
    await scored(f, person)


async def dana(f, fit=87, index=1, name="Dana Reyes", **more):
    person = await lead(
        f, index, name=name, company="Northwind Health", position="Head of Analytics", **more
    )
    if fit is not None:
        async with f.db.pool.acquire() as conn:
            await records.set_values(
                conn,
                f.project.id,
                person,
                [records.Value("fit_score", fit, "Runs analytics at a hospital group.")],
                set_by_kind="run",
                set_by="test",
            )
    return person


async def post(f, slack):
    # Each pass as a process that just started, so nothing it settled before is remembered.
    leads._SETTLED.clear()
    return await leads.post_leads(runtime(f, slack), settings(), profiles=Profiles())


def day(ago: timedelta = timedelta(minutes=5)) -> str:
    at = datetime.now(UTC) - ago
    return f"{at:%b} {at.day}"


# New leads.


async def test_no_lead_posts_until_the_message_is_on(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await read_pricing(f, await dana(f))
    assert await post(f, slack) == 0
    await on(f, main_channel.ASKED)
    assert await post(f, slack) == 0
    assert slack.posts == []


async def test_a_new_lead_is_posted_once_and_says_what_they_did(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await on(f, main_channel.NEW_LEAD)
    person = await dana(f)
    # An accept alone isn't a lead, however good the fit.
    await did(f, person, "accepted", ago=timedelta(hours=1), member=USER)
    assert await post(f, slack) == 0
    await read_pricing(f, person)
    assert await post(f, slack) == 1
    (body,) = slack.bodies
    assert slack.posts[0]["channel"] == MAIN
    assert text_of(body) == (
        f"<@{FOUNDER}> *Dana Reyes, Head of Analytics at Northwind Health visited your site, "
        "read /pricing · New lead, strong fit (87)*\n"
        "*Why they fit:* Runs analytics at a hospital group.\n"
        f"*Also:* accepted a teammate's request on {day(timedelta(hours=1))}"
    )
    assert buttons(body) == [
        ("Open LinkedIn", LINK),
        ("Open in Tin", f"https://app.tin.test/leads?project={f.project.id}&person={person}"),
    ]
    # Another visit isn't news.
    await read_pricing(f, person, ago=timedelta(minutes=1))
    assert await post(f, slack) == 0
    assert len(slack.posts) == 1


async def test_the_sender_is_tagged_when_their_slack_user_is_known(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await on(f, main_channel.NEW_LEAD)
    person = await dana(f)
    await accepted(f, person, 1)
    await did(f, person, "accepted", ago=timedelta(hours=1), member=USER)
    await read_pricing(f, person)
    assert await post(f, slack) == 1
    said = text_of(slack.bodies[0])
    assert said.startswith(f"<@{FOUNDER}> *Dana Reyes") and "accepted Jake's request" in said
    await f.db.pool.execute("DELETE FROM rb2b_slack_posts")
    await sender_known(f)
    assert await post(f, slack) == 1
    said = text_of(slack.bodies[1])
    assert said.startswith(f"<@{JAKE}> *Dana Reyes") and "accepted your request" in said


async def slack_user(f, member_id, user):
    await f.db.pool.execute(
        "INSERT INTO member_slack_users (member, slack_user) VALUES ($1, $2)", member_id, user
    )


async def came_through(f, person):
    async with f.db.pool.acquire() as conn:
        sender = await leads._sender(conn, f.project.id, person)
        return (await leads._tag(conn, f.project.id, sender, FOUNDER))[0]


async def test_each_teammate_is_tagged_for_who_came_through_their_linkedin(collection_db):
    f = await fixture(collection_db)
    await slack_user(f, USER, JAKE)
    await slack_user(f, "user_chris", "U0ACHRIS")
    # Someone from the site only, then a connection of a teammate who has no Slack user.
    nobody, theirs = await dana(f), await dana(f, index=2)
    chris, both = await dana(f, index=3), await dana(f, index=4)
    async with f.db.pool.acquire() as conn:
        for person, who, degree in (
            (nobody, "user_chris", 2),
            (theirs, "user_other", 1),
            (chris, "user_chris", 1),
            (both, "user_chris", 1),
        ):
            await conn.execute(
                """INSERT INTO record_degrees (project_id, record_id, member, degree, source)
                   VALUES ($1, $2, $3, $4, 'linkedin_connections')""",
                f.project.id,
                person,
                who,
                degree,
            )
    assert await came_through(f, nobody) == FOUNDER
    assert await came_through(f, theirs) == FOUNDER
    assert await came_through(f, chris) == "U0ACHRIS"
    # Looking at Jake's profile says more than being Chris's connection.
    await viewed(f, chris, "viewed", by=USER)
    assert await came_through(f, chris) == JAKE
    # A request from Jake says more than being Chris's connection.
    assert await came_through(f, both) == "U0ACHRIS"
    await accepted(f, both, 4)
    assert await came_through(f, both) == JAKE


async def test_a_lead_who_did_nothing_is_posted_as_their_company_s_visit(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await on(f, main_channel.NEW_LEAD)
    person = await dana(f)
    colleague = await dana(f, fit=30, index=2, name="Ann Lee")
    await read_pricing(f, colleague)
    await scored(f, person)
    assert await post(f, slack) == 1
    assert text_of(slack.bodies[0]) == (
        f"<@{FOUNDER}> *Ann Lee at Northwind Health visited your site, read /pricing · "
        "1 strong fit to contact there*\n"
        f"<https://app.tin.test/leads?project={f.project.id}&person={person}|Dana Reyes>, "
        "Head of Analytics (87)\n"
        "*Why they fit:* Runs analytics at a hospital group."
    )
    assert buttons(slack.bodies[0])[1][1].endswith(f"&person={person}")


async def test_leads_from_one_company_s_visit_share_one_post(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await on(f, main_channel.NEW_LEAD)
    await sender_known(f)
    kim = await dana(f, fit=75, index=2, name="Kim Park")
    person = await dana(f)
    await read_pricing(f, await dana(f, fit=30, index=3, name="Ann Lee"))
    await scored(f, person, kim)
    assert await post(f, slack) == 1
    said = text_of(slack.bodies[0])
    assert "1 strong and 1 good fit" in said.splitlines()[0]
    link = f"https://app.tin.test/leads?project={f.project.id}&person="
    assert said.splitlines()[1:] == [
        f"<{link}{person}|Dana Reyes> (87), <{link}{kim}|Kim Park> (75)"
    ]
    assert [name for name, _ in buttons(slack.bodies[0])] == ["Open in Tin"]
    # Both were posted, and either's reply is still news.
    assert await post(f, slack) == 0
    await wrote(f, kim, 2, "Happy to talk.")
    assert await post(f, slack) == 1
    assert "Kim Park, Head of Analytics at Northwind Health replied to you" in text_of(
        slack.bodies[1]
    )


async def test_what_the_company_did_is_told_apart_from_what_the_person_did(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await on(f, main_channel.NEW_LEAD)
    person = await dana(f)
    # An accept is 19 at most: the colleague's visit is what makes the lead.
    await did(f, person, "accepted", member=USER)
    await read_pricing(f, await dana(f, fit=30, index=2, name="Ann Lee"))
    await scored(f, person)
    assert await post(f, slack) == 1
    first, _, last = text_of(slack.bodies[0]).splitlines()
    assert first.endswith("accepted a teammate's request · New lead, strong fit (87)*")
    assert last == (
        f"*Also happening at Northwind Health:* Ann Lee visited on {day()}, read /pricing"
    )


def scored_person(name, fit, news=(), **why):
    fields = {
        "name": {"text": name},
        "company": {"text": "Acme"},
        "fit_score": {"number": fit},
        "intent_score": {
            "detail": {"why": {"response": "", "company": "", **why}, "news": list(news)}
        },
    }
    return {"id": uuid4(), "fields": fields, "profile_url": ""}


@pytest.mark.parametrize(
    ("why", "first", "also"),
    [
        ({"linkedin": "reacted to a post on Dec 21"}, "reacted to a post", None),
        # Not today's: the day stays.
        ({"linkedin": "viewed a profile on Dec 2"}, "viewed a profile on Dec 2", None),
        (
            {
                "response": "accepted your request on Dec 21",
                "linkedin": "viewed a profile on Dec 20",
            },
            "accepted your request",
            "viewed a profile on Dec 20",
        ),
        (
            {
                "website": "visited 3 times, last on Dec 21, read /pricing",
                "response": "connected with you on Dec 19",
            },
            "visited your site 3 times, read /pricing",
            "connected with you on Dec 19",
        ),
        (
            {"website": "visited on Dec 21", "response": "replied with interest on Dec 21"},
            "replied with interest",
            "visited your site on Dec 21",
        ),
    ],
)
def test_the_first_line_says_the_most_telling_thing(why, first, also):
    body = leads.lead_message(
        scored_person("Lee Moss", 90, **why), tag=None, url="https://x", now=NOW
    )
    lines = text_of(body).splitlines()
    assert lines[0] == f"*Lee Moss at Acme {first} · New lead, strong fit (90)*"
    assert lines[1:] == ([f"*Also:* {also}"] if also else [])


def test_a_company_s_visit_and_its_news():
    came = "someone there visited on Dec 21"
    news = [
        {"said": said, "elsewhere": ""} for said in ("Hiring a CFO (Dec 19)", "Opened an office")
    ]
    people = [scored_person(name, 96, news, company=came) for name in ("Ada Park", "Lee Moss")]
    body = leads.company_message(people, tag=None, url="https://x", now=NOW)
    assert text_of(body) == (
        "*Someone at Acme visited your site · 2 strong fits to contact there*\n"
        f"<https://x&person={people[0]['id']}|Ada Park> (96), "
        f"<https://x&person={people[1]['id']}|Lee Moss> (96)\n"
        "*Also happening at Acme:* Hiring a CFO (Dec 19); Opened an office"
    )


def test_news_about_another_company_is_said_under_its_name():
    news = [
        {"said": "Hiring a CFO (Dec 19)", "elsewhere": ""},
        {"said": "Launched its app (Oct 11)", "elsewhere": "Sidecar"},
    ]
    person = scored_person("Lee Moss", 84, news, linkedin="reacted to a post on Dec 21")
    body = leads.lead_message(person, tag=None, url="https://x", now=NOW)
    assert text_of(body).splitlines()[1:] == [
        "*Also happening at Acme:* Hiring a CFO (Dec 19)",
        "*Also happening at Sidecar:* Launched its app (Oct 11)",
    ]


@pytest.mark.parametrize(
    ("headline", "role"),
    [
        ("CFO | Finance for PE-backed brands | Cash, S&OP", "CFO"),
        ("Co-Founder - Building vertical AI for clinics", "Co-Founder"),
    ],
)
def test_a_headline_is_cut_to_the_role(headline, role):
    person = scored_person("Lee Moss", 75)
    person["fields"]["headline"] = {"text": headline}
    assert leads._who(person) == f"Lee Moss, {role} at Acme"


async def test_a_reply_that_makes_a_lead_is_quoted_in_the_lead_post(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await on(f, main_channel.NEW_LEAD)
    await sender_known(f)
    person = await dana(f)
    await wrote(f, person, 1, "Yes, send me more.\n\nDoes it work with <!channel>?")
    # The founder already answered: the lead is handed over, and still posted.
    async with f.db.pool.acquire() as conn:
        await records.set_lead_status(
            conn, f.project.id, person, "handed_over", set_by_kind="member", set_by=USER
        )
    assert await post(f, slack) == 1
    assert text_of(slack.bodies[0]) == (
        f"<@{JAKE}> *Dana Reyes, Head of Analytics at Northwind Health replied to you on "
        "LinkedIn · Strong fit (87)*\n"
        "*Why they fit:* Runs analytics at a hospital group.\n"
        "> Yes, send me more.\n"
        "> Does it work with &lt;!channel&gt;?"
    )
    # Their reply was in it: no post of its own, nor for the next thing they write.
    assert await post(f, slack) == 0
    await wrote(f, person, 1, "And the price?", ago=timedelta(minutes=2))
    assert await post(f, slack) == 0


async def test_a_lead_who_writes_back_later_gets_one_post_for_it(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await on(f, main_channel.NEW_LEAD)
    await sender_known(f)
    person = await dana(f)
    await read_pricing(f, person, ago=timedelta(hours=5))
    assert await post(f, slack) == 1
    await wrote(f, person, 1, "Happy to talk.")
    assert await post(f, slack) == 1
    assert text_of(slack.bodies[1]) == (
        f"<@{JAKE}> *Dana Reyes, Head of Analytics at Northwind Health replied to you on "
        "LinkedIn · Strong fit (87)*\n"
        "*Why they fit:* Runs analytics at a hospital group.\n"
        f"*Also:* visited your site on {day(timedelta(hours=5))}, read /pricing\n"
        "> Happy to talk."
    )
    await wrote(f, person, 1, "Tuesday?", ago=timedelta(minutes=2))
    assert await post(f, slack) == 0


async def test_a_reply_from_someone_who_is_not_a_lead_posts_nothing(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await on(f, main_channel.NEW_LEAD)
    await wrote(f, await dana(f, fit=69), 1, "Send me more.")
    await wrote(f, await dana(f, fit=None, index=2, name="Lee Moss"), 2, "Send me more.")
    assert await post(f, slack) == 0 and slack.posts == []


async def test_a_campaign_reply_waits_for_what_the_run_makes_of_it(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await on(f, main_channel.NEW_LEAD)
    person = await dana(f)
    await accepted(f, person, 1, campaign_id=await campaign(f, "Hospitals", [REQUEST]))
    await wrote(f, person, 1, "No thanks.")
    assert await post(f, slack) == 0
    # The run read it as a no and closed the lead: nobody is tagged.
    async with f.db.pool.acquire() as conn:
        await conn.execute("UPDATE records SET lead_status = 'closed', close_reason = 'lost'")
    assert await post(f, slack) == 0
    # A reply no run has read after an hour is posted as it is.
    async with f.db.pool.acquire() as conn:
        await conn.execute("UPDATE records SET lead_status = 'open', close_reason = NULL")
        await conn.execute(
            "UPDATE linkedin_inbox_messages SET first_seen_at = now() - interval '2 hours'"
        )
    assert await post(f, slack) == 1


async def test_who_is_not_a_lead(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await on(f, main_channel.NEW_LEAD)
    f.storage.repo.edit(
        {wu.CONFIG_PATH: json.dumps({"not_leads": ["agency.io"]}).encode()}, message="config"
    )
    await read_pricing(f, await dana(f, fit=69))
    await read_pricing(f, await dana(f, index=2, name="Ada Park", web_tier="user"))
    named = await dana(f, index=3, name="Lee Moss")
    async with f.db.pool.acquire() as conn:
        await records.upsert_person(
            conn,
            f.project.id,
            {"linkedin_slug": "person-3", "email": "lee@agency.io"},
            source="test",
        )
    await read_pricing(f, named)
    lost = await dana(f, index=4, name="Kim Fox")
    await read_pricing(f, lost)
    async with f.db.pool.acquire() as conn:
        await records.set_lead_status(
            conn,
            f.project.id,
            lost,
            "closed",
            set_by_kind="member",
            set_by=USER,
            close_reason="lost",
        )
    assert await post(f, slack) == 0 and slack.posts == []


async def test_nothing_older_than_the_switch_on_is_posted(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await on(f, main_channel.NEW_LEAD, ago=timedelta(minutes=1))
    person = await dana(f)
    await read_pricing(f, person, ago=timedelta(hours=2))
    assert await post(f, slack) == 0
    # They were a lead before; another visit isn't news, and their reply is.
    await read_pricing(f, person, ago=timedelta(0))
    assert await post(f, slack) == 0
    await wrote(f, person, 1, "Happy to talk.", ago=timedelta(0))
    assert await post(f, slack) == 1
    assert "replied to Jake on LinkedIn" in text_of(slack.bodies[0])


async def test_when_someone_became_a_lead_is_asked_only_for_someone_new(collection_db, monkeypatch):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await on(f, main_channel.NEW_LEAD, ago=timedelta(minutes=1))
    await read_pricing(f, await dana(f), ago=timedelta(hours=2))
    asked, became = [], people_intent.became

    async def counted(*args, **more):
        asked.append(args)
        return await became(*args, **more)

    monkeypatch.setattr(people_intent, "became", counted)
    run = runtime(f, slack)
    leads._SETTLED.clear()
    for _ in range(3):
        assert await leads.post_leads(run, settings(), profiles=Profiles()) == 0
    assert len(asked) == 1
    ada = await lead(f, 2, fit=87, name="Ada Park", company="Globex")
    await read_pricing(f, ada, ago=timedelta(0))
    assert await leads.post_leads(run, settings(), profiles=Profiles()) == 1
    assert await leads.post_leads(run, settings(), profiles=Profiles()) == 0
    assert len(asked) == 2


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
        f"<@{FOUNDER}> *Someone at Northwind Health booked a call · Not scored yet*\n"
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
        "*Someone at Northwind Health asked a question on the website · Not scored yet*"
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
    person = await lead(f, 1, fit=87, name="Dana Reyes", company="Northwind Health")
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
        f"<@{FOUNDER}> *Dana Reyes at Northwind Health booked a call · Strong fit (87)*\n"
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
    said = text_of(slack.bodies[0])
    leads = f"https://app.tin.test/leads?project={f.project.id}&person="
    assert f"*On the site*\n• <{leads}" in said and "|Jane Doe>, " in said
