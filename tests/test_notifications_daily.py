"""The daily post in a managed client's notifications channel: its clock, its words, what it
replaces while it is on, and the weekday Tin's first message waits for after it."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from test_campaign_run import Cloud, a_run, work
from test_connection_collection import USER
from test_connection_collection import collection_db as collection_db
from test_leads import lead
from test_linkedin_accepts import (
    AFTER,
    CHANNEL,
    REQUEST,
    Profiles,
    accepted,
    campaign,
    campaigns_run,
    channel,
    runtime,
    settings,
)
from test_linkedin_engagers import fixture, member
from test_rb2b_slack import POSTER, Slack, buttons, text_of

from tin_lite import (
    blog_publish,
    campaign_run,
    campaigns,
    cli,
    daily_clock,
    linkedin_accepts,
    notifications_daily,
    rb2b_slack,
)
from tin_lite import people_records as records

NEW_YORK = ZoneInfo("America/New_York")
# Half an hour after the post is due in UTC, on a Monday and the Saturday before it.
MONDAY = datetime(2026, 12, 21, 9, 30, tzinfo=UTC)
SATURDAY = datetime(2026, 12, 19, 9, 30, tzinfo=UTC)
FRIDAY_AFTERNOON = datetime(2026, 12, 18, 14, 0, tzinfo=UTC)


def at(month: int, day: int, hour: int, minute: int = 0, zone=UTC) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=zone)


# The clock.


def test_nothing_is_due_before_nine():
    assert daily_clock.window(at(12, 21, 8, 59), UTC) is None


@pytest.mark.parametrize("day", [18, 19, 20, 21, 22])
def test_every_day_s_post_covers_the_day_before_weekends_too(day):
    found = daily_clock.window(at(12, day, 9), UTC)
    assert found == (f"2026-12-{day}", at(12, day - 1, 9), at(12, day, 9))


def test_the_heading_names_the_day_the_post_covers():
    assert daily_clock.label(at(12, 21, 9)) == "Mon Dec 21"


def test_the_window_is_cut_at_nine_in_the_project_s_own_zone():
    # 9:30 in New York is 14:30 UTC; at 13:30 UTC nothing is due there yet.
    assert daily_clock.window(at(12, 21, 13, 30), NEW_YORK) is None
    day, start, end = daily_clock.window(at(12, 21, 14, 30), NEW_YORK)
    assert day == "2026-12-21"
    assert (start, end) == (at(12, 20, 9, zone=NEW_YORK), at(12, 21, 9, zone=NEW_YORK))
    assert daily_clock.zone("Not/AZone") == ZoneInfo("UTC")


@pytest.mark.parametrize(
    ("accept", "reported", "held"),
    [
        # Tuesday afternoon: Wednesday's post names them, Tin waits until Thursday.
        (at(12, 15, 14), at(12, 16, 9), at(12, 17, 0)),
        # Friday afternoon: Saturday's post, Tin waits until Monday.
        (at(12, 18, 14), at(12, 19, 9), at(12, 21, 0)),
        # Thursday after the post: Friday's post, Tin waits until Monday.
        (at(12, 17, 10), at(12, 18, 9), at(12, 21, 0)),
        # Monday before the post: that morning's post.
        (at(12, 21, 8), at(12, 21, 9), at(12, 22, 0)),
        # Exactly at nine belongs to the next day's post.
        (at(12, 21, 9), at(12, 22, 9), at(12, 23, 0)),
    ],
)
def test_tin_waits_for_the_weekday_after_the_post_that_names_the_accept(accept, reported, held):
    assert daily_clock.reported_at(accept, UTC) == reported
    assert daily_clock.hold_until(accept, UTC) == held


# The first message after an accept.


def person_row(**changes) -> dict:
    row = {
        "request_status": "accepted",
        "settled_at": FRIDAY_AFTERNOON,
        "enrolled_at": FRIDAY_AFTERNOON - timedelta(days=3),
        "message_times": [],
        "campaign_status": "active",
        "lead_status": "open",
        "end_reason": None,
        "ended_at": None,
        "relationship": None,
        "daily_zone": None,
    }
    return row | changes


def test_the_first_message_waits_for_the_daily_post_only_where_there_is_one():
    steps = [REQUEST, AFTER | {"delay_days": 1}]
    accept = {"settled_at": at(12, 21, 10)}
    tuesday = at(12, 22, 10)
    # No daily post: the step's own day has passed on Tuesday at 10:00.
    plain = campaigns.next_step(steps, person_row(**accept), tuesday)
    held = campaigns.next_step(steps, person_row(**accept, daily_zone="UTC"), tuesday)
    assert plain["action"] == "message"
    # Tuesday's post names them, so Tin waits for Wednesday.
    assert held == {"action": "wait", "why": "delay", "until": at(12, 23, 0)}
    # A campaign that runs at 8:00, before the post's hour, sends that same Wednesday.
    later = campaigns.next_step(steps, person_row(**accept, daily_zone="UTC"), at(12, 23, 8))
    assert later["action"] == "message"
    # A longer delay of the step's own still wins.
    long = [REQUEST, AFTER | {"delay_days": 7}]
    held = campaigns.next_step(long, person_row(daily_zone="UTC"), MONDAY)
    assert held["until"] == at(12, 25, 0)


# The words.


def fact(name: str, company: str, sender: str, following: str, score: int | None = 81) -> dict:
    slug = name.lower().replace(" ", "-")
    return {
        "person": {"id": slug, "name": name, "company": company},
        "sender": sender,
        "score": score,
        "step": following,
    }


def someone(name: str, title: str, company: str, fit: int | None = None) -> dict:
    """A People record, as records.people reads one."""

    fields = {"name": {"text": name}, "position": {"text": title}, "company": {"text": company}}
    if fit is not None:
        fields["fit_score"] = {"number": fit}
    slug = name.lower().replace(" ", "-")
    return {
        "id": slug,
        "identifiers": {},
        "profile_url": f"https://www.linkedin.com/in/{slug}",
        "fields": fields,
    }


LEADS = "https://app.tin.test/leads?project=p"
CAMPAIGNS = "https://app.tin.test/campaigns?project=p"


def day(**parts) -> dict:
    nothing = {
        "counts": {},
        "replied": [],
        "accepted": [],
        "visitors": [],
        "companies": [],
        "blog": [],
        "standing": [],
        "sending": [],
    }
    urls = {"open_url": LEADS, "campaigns_url": CAMPAIGNS}
    return {"label": "Mon Dec 21"} | urls | nothing | parts


def test_the_post_says_who_replied_accepted_and_visited_with_their_fit_and_page():
    sent, writes = "automated message sent", "no automated message, Jake writes"
    body = notifications_daily.message(
        **day(
            counts={
                "sent": 27,
                "sent_outside_campaigns": 2,
                "messaged_by_tin": 4,
                "messaged_by_hand": 1,
            },
            replied=[
                {
                    "person": someone("Ray Moss", "COO", "Initech", 41),
                    "sender": "Maya",
                    "campaign": "Ops <leads>",
                    "body": "Not now,\nbut *try* me in <March>.",
                    "became": "Closed. Asked to wait until March.",
                    "url": "https://www.linkedin.com/messaging/thread/2-ray/",
                }
            ],
            accepted=[
                fact("Jane Doe", "Acme", "Jake", sent),
                fact("Ali Kaya", "Bolt", "Jake", sent, 64),
                fact("Sam Lee", "Initech", "Jake", writes, None),
                fact("Dana Fox", "Globex", "Maya", sent),
                fact("Omar Reed", "Hooli", "Maya", sent),
            ],
            visitors=[
                {
                    "person": someone("Dana Reyes", "Head of Analytics", "Northwind Health", 78),
                    "did": "read /pricing",
                }
            ],
            companies=[{"name": "Umbrella"}, {"name": "Umbrella", "page": "/demo"}],
            blog=[
                {
                    "title": "Hiring in 2027",
                    "url": "https://acme.test/blog/hiring",
                },
                {"title": "Notes from the field", "url": None},
            ],
            standing=[
                ["Jake <J>", "120", "40", "33% (40 of 120)", "12 of 40"],
                ["Total", "1,120", "340", "30% (340 of 1,120)", "82 of 340"],
            ],
            sending=["Fewer requests this week: LinkedIn limited the account."],
        )
    )
    said = (
        "Mon Dec 21: 27 requests sent (2 outside a campaign), 5 accepted, 1 replied, "
        "4 messaged by Tin, 1 messaged by hand"
    )
    assert body["text"] == said
    assert text_of(body) == (
        f"*{said}*\n"
        "*Replied*\n"
        f"• <{LEADS}&person=ray-moss|Ray Moss>, COO (Initech) · fit 41 · to Maya "
        "· Ops &lt;leads&gt;: “Not now, but try me in &lt;March&gt;.” "
        "· Closed. Asked to wait until March. "
        "· <https://www.linkedin.com/messaging/thread/2-ray/|Thread>\n"
        "*Accepted*\n"
        "Jake\n"
        f"• <{LEADS}&person=jane-doe|Jane Doe> (Acme, fit 81, automated message sent)\n"
        f"• <{LEADS}&person=ali-kaya|Ali Kaya> (Bolt, fit 64, automated message sent)\n"
        f"• <{LEADS}&person=sam-lee|Sam Lee> (Initech, not scored, no automated "
        "message, Jake writes)\n"
        "Maya\n"
        f"• <{LEADS}&person=dana-fox|Dana Fox> (Globex, fit 81, automated message "
        "sent)\n"
        f"• <{LEADS}&person=omar-reed|Omar Reed> (Hooli, fit 81, automated message "
        "sent)\n"
        "*On the site*\n"
        f"• <{LEADS}&person=dana-reyes|Dana Reyes>, Head of Analytics "
        "(Northwind Health) · fit 78 · read /pricing\n"
        "• Someone at Umbrella · company not rated · read /demo\n"
        "*Live on the blog*\n"
        "• <https://acme.test/blog/hiring|Hiring in 2027>\n"
        "• Notes from the field\n"
        f"*<{CAMPAIGNS}|Campaigns>*\n"
        "*Sending*\n"
        "• Fewer requests this week: LinkedIn limited the account."
    )
    assert table_of(body) == [
        list(campaign_run.TABLE),
        ["Jake <J>", "120", "40", "33% (40 of 120)", "12 of 40"],
        ["Total", "1,120", "340", "30% (340 of 1,120)", "82 of 340"],
    ]
    # Under its heading, and before the remarks about the sending.
    kinds = [block["type"] for block in body["blocks"]]
    assert kinds == ["section", "section", "table", "section", "actions"]
    table = body["blocks"][2]
    assert len(table["column_settings"]) == len(campaign_run.TABLE)
    assert buttons(body) == [("Open in Tin", "https://app.tin.test/leads?project=p")]


def table_of(body):
    """The words of the message's one table, by row."""

    def words(cell):
        if cell["type"] == "raw_text":
            return cell["text"]
        return cell["elements"][0]["elements"][0]["text"]

    (table,) = [block for block in body["blocks"] if block["type"] == "table"]
    return [[words(cell) for cell in row] for row in table["rows"]]


def test_an_empty_day_has_no_post_and_a_quiet_one_no_counts():
    assert notifications_daily.message(**day()) is None
    # How the campaigns stand is not something that happened.
    standing = day(standing=[["Jake", "9", "2", "too early", "–"]], sending=["A slow week."])
    assert notifications_daily.message(**standing) is None
    by_hand = notifications_daily.message(**day(counts={"messaged_by_hand": 1}))
    assert by_hand["text"] == "Mon Dec 21: 1 messaged by hand"
    only_blog = day(blog=[{"title": "A post", "url": None}])
    body = notifications_daily.message(**only_blog)
    assert text_of(body) == "*Mon Dec 21*\n*Live on the blog*\n• A post"


def test_visitors_with_a_fit_of_50_are_named_best_first_and_the_rest_are_counted():
    fits = [0, None, 50, 49, *[60] * 12, 75]
    visitors = [
        {"person": someone(f"Person {n}", "CEO", "Acme", fit), "did": ""}
        for n, fit in enumerate(fits)
    ]
    body = notifications_daily.message(**day(visitors=visitors, companies=[{"name": "Umbrella"}]))
    lines = text_of(body).split("\n")
    assert "Person 16>" in lines[2] and "Person 4>" in lines[3]
    assert lines[-2:] == [
        f"• and <{LEADS}|3 more in Tin>",
        f"• <{LEADS}|3 others> visited (fit under 50 or not scored)",
    ]
    # Nobody to name: the count stands on its own.
    lines = text_of(notifications_daily.message(**day(visitors=visitors[:1]))).split("\n")
    assert lines[1:] == [
        "*On the site*",
        f"• <{LEADS}|1 person> visited (fit under 50 or not scored)",
    ]


def test_a_company_worth_chasing_is_named_with_who_to_contact_and_the_rest_are_counted():
    chased = {"judged": True, "worth": True}
    page = "https://www.linkedin.com/company"
    linkedin = f"{page}/northwind"
    companies = [
        {"name": "Globex", "level": 3, "site": "globex.test", "page": "/"} | chased,
        {"name": "Ox & Co", "level": 2, "linkedin_page": f"{page}/ox-&-co"} | chased,
        {"name": "Northwind Health", "level": 4, "linkedin_page": linkedin, "page": "/pricing"}
        | chased
        | {"contacts": [someone("Jane Doe", "CFO", "Northwind Health", 84)]},
        # The same company again, before Tin had rated that visit.
        {"name": "Northwind Health"},
        {"name": "<Evil>", "linkedin_page": "https://evil.test/company/x|y", "site": "a b"},
        {"name": "Initech", "level": 1, "judged": True, "worth": False},
        {"name": "Hooli", "level": 0, "judged": True, "worth": False},
    ]
    lines = text_of(notifications_daily.message(**day(companies=companies))).split("\n")
    assert lines[1:] == [
        "*On the site*",
        f"• Someone at <{linkedin}|Northwind Health> · company fit 4 of 4 · read /pricing",
        f"    To contact: <{LEADS}&person=jane-doe|Jane Doe>, CFO (fit 84)",
        "• Someone at <https://globex.test|Globex> · company fit 3 of 4 · read the homepage",
        f"• Someone at <{page}/ox-%26-co|Ox &amp; Co> · company fit 2 of 4",
        "• Someone at &lt;Evil&gt; · company not rated",
        "• 2 other companies visited (not worth chasing)",
    ]
    lines = text_of(notifications_daily.message(**day(companies=companies[-1:]))).split("\n")
    assert lines[1:] == ["*On the site*", "• 1 company visited (not worth chasing)"]


def test_a_sender_with_many_accepts_links_the_rest():
    accepted = [fact(f"Person {n}", "Acme", "Jake", "") for n in range(15)]
    lines = text_of(notifications_daily.message(**day(accepted=accepted))).split("\n")
    assert lines[2] == "Jake" and len(lines) == 3 + 12 + 1
    assert lines[-1] == f"• and <{LEADS}|3 more in Tin>"


@pytest.mark.parametrize("why", ["LinkedIn limited the account", "LinkedIn limited the account."])
def test_a_slow_week_ends_in_one_full_stop(why):
    assert campaign_run.remarks({"slow": why}) == [
        "Fewer requests this week: LinkedIn limited the account."
    ]


def test_a_long_day_is_never_cut_inside_a_line():
    body = notifications_daily.message(
        **day(
            replied=[
                {
                    "person": someone(f"Person {n}", "Head of " + "x" * 70, "Acme", 50),
                    "sender": "Jake",
                    "body": "word " * 60,
                }
                for n in range(40)
            ],
            companies=[{"name": f"Company {n}"} for n in range(15)],
        )
    )
    sections = [b["text"]["text"] for b in body["blocks"] if b["type"] == "section"]
    assert len(sections) > 1 and all(len(text) <= rb2b_slack.TEXT for text in sections)
    lines = "\n".join(sections).split("\n")
    assert f"• and <{LEADS}|28 more in Tin>" in lines
    assert lines[-1] == f"• and <{LEADS}|3 more in Tin>"
    assert not any("…" in line and not line.endswith("”") for line in lines)


@pytest.mark.parametrize(
    ("pages", "said"),
    [
        (["/", "/blog/post", "/pricing"], "read /pricing"),
        (["/", "/blog/post"], "read /blog/post"),
        (["/"], "read the homepage"),
        ([], ""),
    ],
)
def test_the_page_that_says_most_is_the_one_named(pages, said):
    assert notifications_daily._read(pages) == said


# The passes, against real migrations.


async def daily(f, on: bool = True) -> None:
    await f.db.pool.execute(
        "UPDATE notification_channels SET daily_post = $2 WHERE project_id = $1",
        f.project.id,
        on,
    )


async def accept_on_friday(f, slack, *, index=1, name="Jane Doe"):
    cid = await campaign(f, "Hiring leads", [REQUEST, AFTER])
    person = await lead(f, index, fit=87, name=name, company="Acme", position="Head of TA")
    request = await accepted(f, person, index, campaign_id=cid, settled=FRIDAY_AFTERNOON)
    # Sent the same morning, inside the same day's post.
    await f.db.pool.execute(
        "UPDATE linkedin_requests SET sent_at = $2 WHERE id = $1",
        request,
        FRIDAY_AFTERNOON - timedelta(hours=3),
    )
    await campaigns_run(f, MONDAY + timedelta(hours=3))
    return person, request


def test_each_scheduled_message_is_quoted_once_with_when_it_goes():
    step = "automated message scheduled"
    wednesday, thursday = (1, "Wed Dec 23 from 9:00 AM"), (2, "Thu Dec 24 from 9:00 AM")
    on_wednesday = "going out <!date^1^{date_short_pretty} from {time}|Wed Dec 23 from 9:00 AM>"
    on_thursday = "going out <!date^2^{date_short_pretty} from {time}|Thu Dec 24 from 9:00 AM>"

    def gets(name: str, saved: str, sender: str = "Jake", goes=wednesday, **more) -> dict:
        words = saved.replace("{first_name}", name.split()[0])
        return fact(name, "Acme", sender, step) | {
            "words": words,
            "saved": saved,
            "goes": goes,
            **more,
        }

    def after_the_people(*accepted: dict) -> list[str]:
        lines = text_of(notifications_daily.message(**day(accepted=list(accepted)))).split("\n")
        assert lines[3].endswith(f"(Acme, fit 81, {step})")
        return lines[[line[:9] for line in lines].index("Scheduled") :]

    named, same = "Hi {first_name}, coffee?\nJake", "Thanks for connecting."
    # One message for everyone: each person's line already says they get it.
    assert after_the_people(gets("Jane Doe", named), gets("Ali Kaya", named)) == [
        f"Scheduled message, {on_wednesday}, one by one:",
        "> Hi [first name], coffee?",
        "> Jake",
        notifications_daily.BY_HAND,
    ]
    assert after_the_people(gets("Jane Doe", named))[:2] == [
        f"Scheduled message, {on_wednesday}:",
        "> Hi Jane, coffee?",
    ]
    # Two: each says whose it is, in full for a first name someone else or a sender has. The
    # day's caps leave Omar for Thursday.
    assert after_the_people(
        gets("Jane Doe", named),
        gets("Chris Park, CPA", named),
        gets("Omar Reed", same, "Chris", thursday, adapted=True),
        gets("Jane Roe", same, "Chris", adapted=True),
    ) == [
        f"Scheduled message to Jane Doe, Chris Park, {on_wednesday}, one by one:",
        "> Hi [first name], coffee?",
        "> Jake",
        f"Scheduled message to Jane Roe, adapted to each person, {on_wednesday}:",
        "> Thanks for connecting.",
        f"The same message to Omar, {on_thursday}",
        notifications_daily.BY_HAND,
    ]
    # Tin can't say when: no time, and no "before then".
    lines = after_the_people(gets("Jane Doe", same, goes=None))
    assert lines[0] == "Scheduled message:" and "Do it first and Tin" in lines[-1]


@pytest.mark.asyncio
async def test_off_by_default_nothing_changes(collection_db):
    f = await fixture(collection_db)
    await channel(f)
    slack = Slack(f.db)
    await accept_on_friday(f, slack)
    run = runtime(f, slack)

    assert await notifications_daily.post_daily(run, settings(), now=MONDAY) == 0
    assert slack.posts == []
    # Each accept still gets its own post.
    posted = await linkedin_accepts.post_accepted(
        run, settings(), now=FRIDAY_AFTERNOON + timedelta(minutes=5), profiles=Profiles()
    )
    assert posted == 1


@pytest.mark.asyncio
async def test_one_post_lists_the_window_once_and_the_accept_gets_none_of_its_own(collection_db):
    f = await fixture(collection_db)
    await channel(f)
    await daily(f)
    slack = Slack(f.db)
    person, _ = await accept_on_friday(f, slack)
    await f.db.pool.execute(
        """INSERT INTO daily_post_items (project_id, item_key, kind, title, url, created_at)
           VALUES ($1, 'blog:one', 'blog', 'Hiring in 2027', 'https://acme.test/blog/hiring', $2),
                  ($1, 'blog:old', 'blog', 'Last week', NULL, $3)""",
        f.project.id,
        FRIDAY_AFTERNOON,
        FRIDAY_AFTERNOON - timedelta(days=3),
    )
    run = runtime(f, slack)

    # The accept is not posted on its own, on Friday or later.
    assert (
        await linkedin_accepts.post_accepted(
            run, settings(), now=FRIDAY_AFTERNOON + timedelta(minutes=5), profiles=Profiles()
        )
        == 0
    )
    # Nothing before nine on Saturday.
    early = SATURDAY - timedelta(hours=1)
    assert await notifications_daily.post_daily(run, settings(), now=early) == 0
    assert (
        await notifications_daily.post_daily(run, settings(), now=SATURDAY, profiles=Profiles())
        == 1
    )
    (post,) = slack.posts
    assert post["channel"] == CHANNEL and post["project"] == POSTER
    assert post["text"] == "Fri Dec 18: 1 request sent, 1 accepted"
    (body,) = slack.bodies
    lines = text_of(body).split("\n")
    # Tin's message waits for Monday, the weekday after this post, and the post says when.
    goes = int((MONDAY + timedelta(hours=3)).timestamp())
    assert lines[:7] == [
        "*Fri Dec 18: 1 request sent, 1 accepted*",
        "*Accepted*",
        "Jake",
        f"• <https://app.tin.test/leads?project={f.project.id}&person={person}|Jane Doe> "
        "(Acme, fit 87, automated message scheduled)",
        "Scheduled message, adapted to each person, going out "
        f"<!date^{goes}^{{date_short_pretty}} from {{time}}|Mon Dec 21 from 12:30 PM>:",
        "> Thanks Jane.",
        notifications_daily.BY_HAND,
    ]
    assert lines[7:9] == [
        "*Live on the blog*",
        "• <https://acme.test/blog/hiring|Hiring in 2027>",
    ]
    assert buttons(body) == [("Open in Tin", f"https://app.tin.test/leads?project={f.project.id}")]
    async with f.db.pool.acquire() as conn:
        in_campaign = await campaigns.of_lead(conn, f.project.id, person)
    assert in_campaign["daily_zone"] == "UTC"

    # Once, however often the loop passes that day.
    assert (
        await notifications_daily.post_daily(
            run, settings(), now=SATURDAY + timedelta(hours=2), profiles=Profiles()
        )
        == 0
    )
    assert len(slack.posts) == 1


@pytest.mark.asyncio
async def test_a_batch_starts_with_the_first_run_that_sends_and_the_caps_move_the_rest(
    collection_db, monkeypatch
):
    f = await fixture(collection_db)
    await channel(f)
    await daily(f)
    slack = Slack(f.db)
    # One run at 16:30 and one at 8:00, before the sending hours: it waits for nine.
    jane, _ = await accept_on_friday(f, slack)
    await f.db.pool.execute("UPDATE project_workflows SET next_run_at = $1", at(12, 18, 16, 30))
    await campaigns_run(f, at(12, 19, 8))
    kim = await lead(f, 2, fit=71, name="Kim Fox", company="Acme")
    cid = await f.db.pool.fetchval("SELECT id FROM campaigns")
    await accepted(f, kim, 2, campaign_id=cid, settled=FRIDAY_AFTERNOON)

    async def starts() -> dict:
        async with f.db.pool.acquire() as conn:
            return await campaign_run.message_starts(conn, f.project.id, USER, SATURDAY)

    monday = at(12, 21, 9)
    assert await starts() == {jane: monday, kim: monday}
    # Room for one a day: the better fit goes first.
    monkeypatch.setattr(campaign_run.messages, "DAILY_CAP", 1)
    assert await starts() == {jane: monday, kim: at(12, 22, 9)}
    await f.db.pool.execute("UPDATE project_workflows SET status = 'paused'")
    assert await starts() == {}


@pytest.mark.asyncio
async def test_a_company_visit_names_the_open_leads_found_there_who_fit(collection_db):
    f = await fixture(collection_db)
    await channel(f)
    await daily(f)
    slack = Slack(f.db)
    fits = await lead(f, 1, fit=76, name="Ali Kaya", company="Acme", position="VP Data")
    best = await lead(f, 2, fit=84, name="Jane Doe", company="Acme", position="CFO")
    weak = await lead(f, 3, fit=20, name="Sam Lee", company="Acme", position="Intern")
    closed = await lead(f, 4, fit=90, name="Omar Reed", company="Acme", position="COO")
    async with f.db.pool.acquire() as conn:
        await records.set_lead_status(
            conn,
            f.project.id,
            closed,
            "closed",
            close_reason="dont_contact",
            set_by_kind="member",
            set_by=USER,
        )
    company = {
        "name": "Acme",
        "level": 4,
        "judged": True,
        "worth": True,
        "page": "/pricing",
        "people": [str(person) for person in (fits, best, weak, closed)],
    }
    await f.db.pool.execute(
        """INSERT INTO rb2b_visits (id, project_id, dedupe_key, kind, payload, company, received_at)
           VALUES ($1, $2, $3, 'company', '{}'::jsonb, $4::jsonb, $5)""",
        uuid4(),
        f.project.id,
        "a" * 64,
        json.dumps(company),
        FRIDAY_AFTERNOON,
    )
    run = runtime(f, slack)
    await notifications_daily.post_daily(run, settings(), now=SATURDAY, profiles=Profiles())
    leads = f"https://app.tin.test/leads?project={f.project.id}"
    assert text_of(slack.bodies[0]).split("\n")[2:] == [
        "• Someone at Acme · company fit 4 of 4 · read /pricing",
        f"    To contact: <{leads}&person={best}|Jane Doe>, CFO (fit 84), "
        f"<{leads}&person={fits}|Ali Kaya>, VP Data (fit 76)",
    ]


@pytest.mark.asyncio
async def test_a_window_with_nothing_in_it_posts_nothing(collection_db):
    f = await fixture(collection_db)
    await channel(f)
    await daily(f)
    slack = Slack(f.db)
    assert await notifications_daily.post_daily(runtime(f, slack), settings(), now=MONDAY) == 0
    assert slack.posts == []
    assert not await f.db.pool.fetchval(
        "SELECT 1 FROM rb2b_slack_posts WHERE project_id = $1", f.project.id
    )


@pytest.mark.asyncio
async def test_the_first_post_names_every_accept_and_turning_it_off_repeats_none(collection_db):
    f = await fixture(collection_db)
    await channel(f)
    slack = Slack(f.db)
    await accept_on_friday(f, slack)
    run = runtime(f, slack)
    soon = FRIDAY_AFTERNOON + timedelta(minutes=5)

    # Posted on its own while the daily post was off; turned on later that day, the first one
    # still says the whole day.
    assert await linkedin_accepts.post_accepted(run, settings(), now=soon, profiles=Profiles())
    await daily(f)
    assert (
        await notifications_daily.post_daily(run, settings(), now=SATURDAY, profiles=Profiles())
        == 1
    )
    assert "|Jane Doe> (Acme, fit 87, " in text_of(slack.bodies[-1])
    assert slack.posts[-1]["text"] == "Fri Dec 18: 1 request sent, 1 accepted"

    # A second accept the daily post lists; then the daily post is turned off within the day.
    person = await lead(f, 2, name="Ali Kaya", company="Bolt")
    await accepted(f, person, 2, settled=at(12, 21, 20))
    tuesday = at(12, 22, 9, 30)
    assert (
        await notifications_daily.post_daily(run, settings(), now=tuesday, profiles=Profiles()) == 1
    )
    assert "Ali Kaya" in text_of(slack.bodies[-1])
    await daily(f, False)
    posts = len(slack.posts)
    assert (
        await linkedin_accepts.post_accepted(
            run, settings(), now=tuesday + timedelta(minutes=30), profiles=Profiles()
        )
        == 0
    )
    assert len(slack.posts) == posts


@pytest.mark.asyncio
async def test_the_evening_digest_stops_while_the_daily_post_is_on(collection_db, monkeypatch):
    f = await fixture(collection_db)
    await channel(f)
    await f.db.pool.execute(
        """INSERT INTO rb2b_hooks
               (project_id, token_hash, token_ciphertext, created_by, slack_channel_id)
           VALUES ($1, $2, $3, 'user_1', $4)
           ON CONFLICT (project_id) DO UPDATE SET slack_channel_id = EXCLUDED.slack_channel_id""",
        f.project.id,
        uuid4().hex * 2,
        b"sealed",
        "C0CLIENT",
    )
    seen: list = []

    async def people(conn, project_id, start, end):
        seen.append(project_id)
        return []

    monkeypatch.setattr(rb2b_slack, "digest_people", people)
    run = runtime(f, Slack(f.db))
    evening = at(12, 21, 18, 30)
    await rb2b_slack.post_digests(run, settings(), now=evening)
    assert seen == [f.project.id]
    await daily(f)
    await rb2b_slack.post_digests(run, settings(), now=evening)
    assert seen == [f.project.id]


@pytest.mark.asyncio
async def test_a_merged_blog_post_is_kept_for_the_daily_post_and_an_open_one_is_not(
    collection_db, monkeypatch
):
    f = await fixture(collection_db)
    await channel(f)
    merged, waiting = uuid4(), uuid4()

    async def merge_result(database, run_id):
        page = {"post_url": "https://acme.test/blog/hiring"}
        return page | {"status": "merged" if run_id == merged else "left_open"}

    monkeypatch.setattr(blog_publish, "merge_result", merge_result)
    hold = notifications_daily.hold_blog_post
    kept = {"project_id": f.project.id, "title": "Hiring in 2027, by the numbers"}

    # Without a daily post the note goes out as before.
    assert not await hold(f.db, run_id=merged, **kept)
    await daily(f)
    assert not await hold(f.db, run_id=waiting, **kept)
    for _ in range(2):
        assert await hold(f.db, run_id=merged, **kept)
    # A merge that recorded no address links nowhere: the pull request isn't the live page.
    plain_run = uuid4()
    monkeypatch.setattr(blog_publish, "merge_result", _merged)
    assert await hold(f.db, run_id=plain_run, **kept)
    rows = await f.db.pool.fetch(
        "SELECT item_key, title, url FROM daily_post_items WHERE project_id = $1 "
        "ORDER BY created_at",
        f.project.id,
    )
    assert [dict(row) for row in rows] == [
        {
            "item_key": f"blog:{merged}",
            "title": "Hiring in 2027, by the numbers",
            "url": "https://acme.test/blog/hiring",
        },
        {
            "item_key": f"blog:{plain_run}",
            "title": "Hiring in 2027, by the numbers",
            "url": None,
        },
    ]


async def _merged(database, run_id):
    return {"status": "merged"}


# Replies, whatever the fit.


async def wrote_back(f, index, *, at, read, body, thread="t1"):
    """A message from the person in the sender's inbox, which Tin read at `read`."""

    await f.db.pool.execute(
        """INSERT INTO linkedin_inbox_conversations (project_id, member, conversation_id, url,
               participants, last_activity_at)
           VALUES ($1, $2, $3, 'https://x', $4::jsonb, $5)""",
        f.project.id,
        USER,
        thread,
        json.dumps([{"member": member(index), "slug": f"person-{index}"}]),
        at,
    )
    await f.db.pool.execute(
        """INSERT INTO linkedin_inbox_messages (project_id, member, conversation_id, message_id,
               created_at, direction, body, first_seen_at)
           VALUES ($1, $2, $3, $3 || 'm', $4, 'inbound', $5, $6)""",
        f.project.id,
        USER,
        thread,
        at,
        body,
        read,
    )


@pytest.mark.asyncio
async def test_a_reply_is_listed_whatever_the_fit_on_the_day_tin_read_it(collection_db):
    f = await fixture(collection_db)
    await channel(f)
    await daily(f)
    slack = Slack(f.db)
    ray = await lead(f, 1, fit=41, name="Ray Moss", company="Initech", position="COO")
    old = await lead(f, 2, fit=87, name="Ada Park")
    for index, person in ((1, ray), (2, old)):
        request = await accepted(f, person, index, settled=at(12, 1, 9))
        await f.db.pool.execute(
            "UPDATE linkedin_requests SET sent_at = $2 WHERE id = $1", request, at(11, 30, 9)
        )
    # Written on Thursday, read on Friday afternoon: in Saturday's post, not Friday's.
    thursday, read = at(12, 17, 12), FRIDAY_AFTERNOON
    await wrote_back(f, 1, at=thursday, read=read, body="Not now.")
    # A first read of an old thread is history.
    await wrote_back(f, 2, at=at(12, 5, 12), read=read, body="Hello", thread="t2")
    run = runtime(f, slack)
    post = notifications_daily.post_daily
    assert await post(run, settings(), now=at(12, 18, 9, 30), profiles=Profiles()) == 0
    assert await post(run, settings(), now=SATURDAY, profiles=Profiles()) == 1
    assert text_of(slack.bodies[0]).split("\n*<")[0] == (
        "*Fri Dec 18: 1 replied*\n"
        "*Replied*\n"
        f"• <https://app.tin.test/leads?project={f.project.id}&person={ray}|Ray Moss>, "
        "COO (Initech) · fit 41 · to Jake: "
        "“Not now.” · Not handed over yet. · <https://x|Thread>"
    )
    assert "<@" not in text_of(slack.bodies[0])
    assert await post(run, settings(), now=at(12, 20, 9, 30), profiles=Profiles()) == 0


# The campaigns run's own summary, which the daily post carries.


@pytest.mark.asyncio
async def test_the_campaigns_summary_is_in_the_daily_post_and_no_longer_posted_beside_it(
    collection_db,
):
    f = await fixture(collection_db)
    await channel(f)
    slack = Slack(f.db)
    ray, request = await accept_on_friday(f, slack, name="Ray Moss")
    # Asked outside any campaign, that same day.
    ada = await lead(f, 2, fit=87, name="Ada Park", company="Globex")
    outside = await accepted(f, ada, 2, settled=FRIDAY_AFTERNOON)
    await f.db.pool.execute(
        "UPDATE linkedin_requests SET sent_at = $2 WHERE id = $1",
        outside,
        FRIDAY_AFTERNOON - timedelta(hours=2),
    )
    await wrote_back(
        f, 1, at=FRIDAY_AFTERNOON + timedelta(hours=1), read=at(12, 18, 16), body="Tell me more"
    )
    await f.db.pool.execute(
        "UPDATE linkedin_inbox_conversations SET url = $2 WHERE project_id = $1",
        f.project.id,
        "https://www.linkedin.com/messaging/thread/2-ray/",
    )
    await f.db.pool.execute(
        """UPDATE records SET lead_status = 'handed_over', status_set_by_kind = 'run',
               status_note = 'Wants a call.' WHERE id = $1""",
        ray,
    )

    async def campaigns_day() -> int:
        """The campaigns run finishes; how many posts of its own it left to send."""
        run_id = await a_run(f)
        await f.db.pool.execute(
            "UPDATE workflow_runs SET summary_destinations = $2::jsonb WHERE id = $1::uuid",
            run_id,
            json.dumps(
                [{"provider_key": "messaging.slack", "channel_id": CHANNEL, "channel_name": "c"}]
            ),
        )
        await work(f, Cloud(f.db)).campaigns_publish(
            {"run_id": run_id, "notes": {"campaigns": 1, "slow": "LinkedIn limited the account"}}
        )
        await f.db.pool.execute(
            "UPDATE workflow_runs SET finished_at = $2 WHERE id = $1::uuid", run_id, at(12, 18, 17)
        )
        # The report and the summary stay on the run either way.
        assert await f.db.pool.fetchval(
            "SELECT run_summary IS NOT NULL AND artifact_path IS NOT NULL FROM workflow_runs "
            "WHERE id = $1::uuid AND status = 'succeeded'",
            run_id,
        )
        return await f.db.pool.fetchval(
            "SELECT count(*) FROM run_summary_posts WHERE run_id = $1::uuid", run_id
        )

    assert await campaigns_day() == 1
    await daily(f)
    assert await campaigns_day() == 0

    post = notifications_daily.post_daily
    assert await post(runtime(f, slack), settings(), now=SATURDAY, profiles=Profiles()) == 1
    said = text_of(slack.bodies[0]).split("\n")
    assert said[0] == (
        "*Fri Dec 18: 2 requests sent (1 outside a campaign), 2 accepted, 1 replied*"
    )
    assert said[2].endswith(
        " · to Jake · Hiring leads: “Tell me more” · Handed over. Wants a call. · "
        "<https://www.linkedin.com/messaging/thread/2-ray/|Thread>"
    )
    # A row per teammate, with what went outside a campaign too.
    assert [row[:3] for row in table_of(slack.bodies[0])] == [
        ["So far", "Sent", "Accepted"],
        ["Jake", "2", "2"],
    ]
    heading = f"*<https://app.tin.test/campaigns?project={f.project.id}|Campaigns>*"
    assert said[said.index(heading) + 1 :] == [
        "*Sending*",
        "• Fewer requests this week: LinkedIn limited the account.",
    ]


@pytest.mark.asyncio
async def test_a_teammate_s_own_note_on_a_reply_never_reaches_the_channel(collection_db):
    f = await fixture(collection_db)
    ray = await lead(f, 1, fit=41, name="Ray Moss")
    await f.db.pool.execute(
        """UPDATE records SET lead_status = 'handed_over', status_set_by_kind = 'member',
               status_note = 'Rude on the phone' WHERE id = $1""",
        ray,
    )
    async with f.db.pool.acquire() as conn:
        assert await campaign_run.outcomes(conn, [ray]) == {ray: "Handed over."}


@pytest.mark.asyncio
async def test_a_slow_week_is_said_once_until_its_words_change(collection_db):
    f = await fixture(collection_db)
    slow = "Fewer requests this week: LinkedIn limited the account."
    cut = "Fewer requests this week: half the usual."

    async def ran(day: int, *remarks: str) -> None:
        run_id = await a_run(f)
        kept = {"sections": [{"heading": "Sending", "items": [{"text": t} for t in remarks]}]}
        await f.db.pool.execute(
            """UPDATE workflow_runs SET status = 'succeeded', finished_at = $2,
                   run_summary = $3::jsonb WHERE id = $1::uuid""",
            run_id,
            at(12, day, 17),
            json.dumps(kept),
        )

    async def said(day: int, *, posted: bool = True) -> list[str]:
        """The Sending lines of the post that goes on `day`, which then went or didn't."""
        key = f"2026-12-{day}"
        async with f.db.pool.acquire() as conn:
            lines = await notifications_daily._sending(
                conn, settings(), f.project.id, key, UTC, Names()
            )
        if posted:
            await f.db.pool.execute(
                """INSERT INTO rb2b_slack_posts (id, project_id, post_key, channel_id, status)
                   VALUES ($1, $2, $3, $4, 'sent')""",
                uuid4(),
                f.project.id,
                f"daily:{key}",
                CHANNEL,
            )
        return lines

    unread = campaign_run.INBOX_UNREAD
    for day, remarks in ((14, [slow]), (15, [slow, unread]), (16, [slow, unread]), (18, [slow])):
        await ran(day, *remarks)
    # The first one had no post to be in, so the next still says it.
    assert await said(15, posted=False) == [slow]
    assert await said(16) == [slow, unread]
    # An inbox Tin couldn't read is about that day's replies, so it is said each time.
    assert await said(17) == [unread]
    # Nothing ran and nothing went on the 18th; the last post covered the same words.
    assert await said(18, posted=False) == []
    assert await said(19) == []
    await ran(19, cut)
    assert await said(20) == [cut]
    # Back to the first words after a different line: that is news again.
    await ran(20, slow)
    assert await said(21) == [slow]


class Names:
    async def member_profile(self, member):
        return {"display_name": "Jake Smith" if member == USER else "Maya Chen"}


@pytest.mark.asyncio
async def test_the_table_has_a_row_per_teammate_and_a_total():
    def contact(sender, campaign_id=None):
        return {
            "how": "request",
            "person": uuid4(),
            "sender": sender,
            "campaign_id": campaign_id,
            "sent_at": MONDAY - timedelta(days=1),
            "accepted_at": None,
            "replied_at": None,
        }

    async def rows(reached):
        found = await notifications_daily._standing(settings(), reached, MONDAY, Names())
        return [row[:2] for row in found]

    jake, maya = contact(USER, uuid4()), [contact("user_2", uuid4()), contact("user_2")]
    assert await rows([jake, *maya]) == [["Maya", "2"], ["Jake", "1"], ["Total", "3"]]
    assert await rows([jake]) == [["Jake", "1"]]
    assert await rows([]) == []


@pytest.mark.asyncio
async def test_the_command_turns_it_on_and_off_and_keeps_the_channel_s_name(
    collection_db, monkeypatch, capsys
):
    f = await fixture(collection_db)
    await channel(f)

    class Shared:
        """The command's own Database, on the test's connection, which it must not close."""

        def __new__(cls, dsn):
            return SimpleNamespace(pool=f.db.pool, connect=cls.nothing, close=cls.nothing)

        @staticmethod
        async def nothing():
            return None

    monkeypatch.setattr(cli, "Database", Shared)
    monkeypatch.setattr(
        cli, "get_settings", lambda: SimpleNamespace(runtime_dsn="x", rb2b_slack_project_id=POSTER)
    )
    for word, on in (("on", True), (None, True), ("off", False)):
        await cli._notifications_channel(f.project.id, CHANNEL, "", word)
        row = await f.db.pool.fetchrow(
            "SELECT channel_name, daily_post FROM notification_channels WHERE project_id = $1",
            f.project.id,
        )
        assert tuple(row) == ("tin-acme-notifications", on)
    assert "the campaigns' summary post again" in capsys.readouterr().out
    # Another channel doesn't take the old one's name.
    await cli._notifications_channel(f.project.id, "C0OTHER", "", None)
    assert not await f.db.pool.fetchval(
        "SELECT channel_name FROM notification_channels WHERE project_id = $1", f.project.id
    )
