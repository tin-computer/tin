"""RB2B visitors in Slack: a post for each strong or good fit, and an evening digest of the rest.

The posts' words follow the alerts Emre signed off: who, what they did and where from, the
company's facts, and whether the sender's connection request went out.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from test_connection_collection import collection_db as collection_db
from test_linkedin_engagers import Router
from test_rb2b import SEEN, client, payload, rb2b_fixture, set_up

from tin_lite import people_records as records
from tin_lite import rb2b_alerts, rb2b_slack
from tin_lite.integrations import (
    IntegrationDeliveryRefusedError,
    IntegrationDeliveryUnknownError,
)
from tin_lite.rb2b_activities import RB2BActivities

MEMBER_ID = "ACoAAB1234567890abcdefghij"


def person(fit, *, intent=20, profile="https://www.linkedin.com/in/jane", reason="Fits."):
    def value(text=None, number=None, why=""):
        return {"text": text, "number": number, "reason": why}

    return {
        "id": "p-1",
        "profile_url": profile,
        "identifiers": {},
        "fields": {
            "name": value("Jane Doe"),
            "headline": value("CFO at Acme"),
            "company": value("Acme", why="From RB2B, website https://www.acme.test/"),
            "location": value("Austin, Texas"),
            "fit_score": value(number=fit, why=reason),
            "intent_score": value(number=intent),
        },
    }


def named(
    name, title, company, slug, *, member=None, record="00000000-0000-4000-8000-000000000001"
):
    return {
        "id": record,
        "name": name,
        "url": f"https://www.linkedin.com/in/{slug}",
        "chat": rb2b_slack.chat_link({"identifiers": {"linkedin_member": member}})
        if member
        else f"https://www.linkedin.com/in/{slug}",
        "title": title,
        "company": company,
    }


def text_of(body):
    return "\n".join(
        block["text"]["text"] for block in body["blocks"] if block["type"] == "section"
    )


def buttons(body):
    found = [block for block in body["blocks"] if block["type"] == "actions"]
    return [(e["text"]["text"], e["url"]) for block in found for e in block["elements"]]


JEANNETTE = named(
    "Jeannette Sanchez", "Media Relations Manager", "UTHealth Houston", "jeannette-sanchez"
)


def test_a_person_post_says_who_what_from_where_and_that_the_request_went_out():
    alert = {
        "kind": "person",
        "people": [JEANNETTE],
        "did": "Read the Epic SlicerDicer guide",
        "source": "from Google",
        "facts": "academic medical center, Epic",
        "sender": "Jake",
    }
    waiting = rb2b_slack.hello_message(alert)
    assert text_of(waiting) == (
        "👋 <https://www.linkedin.com/in/jeannette-sanchez|Jeannette Sanchez> · Media Relations "
        "Manager · UTHealth Houston\n"
        "Read the Epic SlicerDicer guide, from Google · academic medical center, Epic"
    )
    sent = rb2b_slack.hello_message(alert, {JEANNETTE["id"]})
    assert text_of(sent).endswith("\n✅ Connection request sent from Jake")
    # The only button anywhere is on the 🟡 post; a 👋 post has none and no footer.
    assert buttons(sent) == [] and len(sent["blocks"]) == 1
    assert sent["text"] == "👋 Jeannette Sanchez · Media Relations Manager · UTHealth Houston"
    # Without a sender nothing is said about a request, whatever went out.
    unsent = rb2b_slack.hello_message({**alert, "sender": None}, {JEANNETTE["id"]})
    assert "✅" not in text_of(unsent)


def test_a_company_post_lists_the_people_the_requests_went_to():
    people = [
        named(
            "John K.", "CFO", "Wellstar", "john-k", record="00000000-0000-4000-8000-00000000000a"
        ),
        named(
            "Joseph Reppert",
            "Operations CFO",
            "Wellstar",
            "joseph-reppert",
            record="00000000-0000-4000-8000-00000000000b",
        ),
        named(
            "Georgia Forrest",
            "CMO, Cobb Hospital",
            "Wellstar",
            "georgia-forrest",
            record="00000000-0000-4000-8000-00000000000c",
        ),
    ]
    alert = {
        "kind": "company",
        "company": "Wellstar Health System",
        "people": people,
        "did": "read the Epic SlicerDicer guide",
        "source": "from Google",
        "facts": "$3.1B, Epic + Snowflake",
        "sender": "Jake",
    }
    body = rb2b_slack.hello_message(alert, {p["id"] for p in people})
    assert text_of(body) == (
        "👋 Someone at Wellstar Health System read the Epic SlicerDicer guide, from Google\n"
        "$3.1B, Epic + Snowflake\n"
        "✅ Connection requests sent from Jake: "
        "<https://www.linkedin.com/in/john-k|John K.> (CFO), "
        "<https://www.linkedin.com/in/joseph-reppert|Joseph Reppert> (Operations CFO), "
        "<https://www.linkedin.com/in/georgia-forrest|Georgia Forrest> (CMO, Cobb Hospital)"
    )
    # Before the requests go out, the people are named without the ✅.
    waiting = text_of(rb2b_slack.hello_message(alert, {people[0]["id"]}))
    assert "✅ Connection request sent from Jake: <https://www.linkedin.com/in/john-k|John K.>" in (
        waiting
    )
    assert waiting.endswith(
        "Contacts: <https://www.linkedin.com/in/joseph-reppert|Joseph "
        "Reppert> (Operations CFO), <https://www.linkedin.com/in/georgia-"
        "forrest|Georgia Forrest> (CMO, Cobb Hospital)"
    )


def test_a_linkedin_post_says_what_they_did_on_linkedin():
    lisa = named(
        "Lisa Ciotola", "VP Patient Access Services", "Allegheny Health Network", "lisa-ciotola"
    )
    body = rb2b_slack.hello_message(
        {
            "kind": "person",
            "people": [lisa],
            "did": rb2b_alerts.signal_words("viewed", {}, "Jake"),
            "source": None,
            "facts": "$5.7B, Epic",
            "sender": "Jake",
        },
        {lisa["id"]},
    )
    assert text_of(body) == (
        "👋 <https://www.linkedin.com/in/lisa-ciotola|Lisa Ciotola> · VP Patient Access Services"
        " · Allegheny Health Network\n"
        "Viewed Jake's LinkedIn profile · $5.7B, Epic\n"
        "✅ Connection request sent from Jake"
    )
    assert rb2b_alerts.signal_words("reacted", {"reaction": "LIKE"}, "Jake") == "Liked Jake's post"
    assert rb2b_alerts.signal_words("reacted", {"reaction": "PRAISE"}, "Jake") == (
        "Reacted to Jake's post"
    )
    assert rb2b_alerts.signal_words("commented", {}, "Jake") == "Commented on Jake's post"


def test_an_acceptance_mentions_the_sender_and_opens_a_chat():
    joseph = {
        **named(
            "Joseph Reppert",
            "Operations CFO",
            "Wellstar Health System",
            "joseph-reppert",
            member=MEMBER_ID,
        ),
        "did": "read the SlicerDicer guide",
        "on": "Nov 30",
    }
    body = rb2b_slack.follow_message(joseph, sender="Jake", slack_user="U0C9QKW28PP", accepted=True)
    assert text_of(body) == (
        "🟡 <@U0C9QKW28PP>  <https://www.linkedin.com/in/joseph-reppert|Joseph Reppert> accepted\n"
        "Operations CFO · Wellstar Health System · read the SlicerDicer guide Nov 30"
    )
    # A mention in the notification text too, so the sender's phone buzzes.
    assert body["text"].startswith("🟡 <@U0C9QKW28PP>  Joseph Reppert accepted")
    ((label, url),) = buttons(body)
    assert label == "Open chat"
    assert url == (
        "https://www.linkedin.com/messaging/compose/?profileUrn=urn%3Ali%3Afsd_profile%3A"
        f"{MEMBER_ID}&recipient={MEMBER_ID}"
    )
    # Without their profile ID, the button opens their profile; without a Slack user, the
    # sender's first name stands in for the mention.
    bare = rb2b_slack.follow_message(
        {**joseph, "chat": joseph["url"]}, sender="Jake", slack_user=None, accepted=False
    )
    assert text_of(bare).startswith(
        "🟡 *Jake*  <https://www.linkedin.com/in/joseph-reppert|Joseph Reppert> is already "
        "connected"
    )
    assert buttons(bare) == [("Open chat", "https://www.linkedin.com/in/joseph-reppert")]
    # A link Tin didn't build gets no button, and a name can't mention anyone.
    forged = rb2b_slack.follow_message(
        {
            **joseph,
            "chat": "https://evil.example/",
            "url": "https://evil.example/in/x",
            "name": "<!channel>",
        },
        sender="Jake",
        slack_user="not-a-user",
        accepted=True,
    )
    assert buttons(forged) == [] and "<!channel>" not in str(forged)


@pytest.mark.parametrize(
    ("pages", "counts"),
    [
        (["/pricing"], True),
        (["/", "/tech/workday/"], True),
        (["/learn/epic-slicerdicer-guide"], True),
        (["/"], False),
        (["/careers/data-engineer"], False),
        (["/docs/setup", "/small-business/"], False),
        (["/pricingx"], False),
        ([], False),
    ],
)
def test_a_visit_counts_when_any_page_is_under_a_prefix(pages, counts):
    prefixes = ("/pricing/", "/trust/", "/epic/", "/tech/", "/learn/", "/book-a-demo/")
    assert rb2b_alerts.counts(pages, prefixes) is counts
    # With no prefixes set, every page counts, as before.
    assert rb2b_alerts.counts(pages, None) is True


def test_the_page_and_the_source_read_in_plain_words():
    titles = {"/learn/slicerdicer": "Epic SlicerDicer Guide | Databasin"}
    assert rb2b_alerts.shown_page(["/", "/learn/slicerdicer", "/pricing"], ("/learn/",)) == (
        "/learn/slicerdicer"
    )
    assert rb2b_alerts.shown_page(["/", "/careers"], None) == "/careers"
    assert rb2b_alerts.page_words("/learn/slicerdicer", titles) == "Epic SlicerDicer Guide"
    assert rb2b_alerts.page_words("/pricing/", {}) == "/pricing"
    # A title the visitor could have written is shown only when it reads as plain words.
    for forged in (
        "Account locked, sign in at evil.example",
        "Visit https://evil.test now",
        "*Urgent* call Jake",
        "<!channel> hello",
    ):
        assert rb2b_alerts.page_words("/pricing/", {"/pricing/": forged}) == "/pricing"
    assert rb2b_alerts.page_words("/", {}) == "the homepage"
    assert rb2b_alerts.source_words({"kind": "organic", "label": "Google search"}) == "from Google"
    assert rb2b_alerts.source_words({"kind": "organic", "label": "Bing search"}) == "from Bing"
    assert rb2b_alerts.source_words({"kind": "ad", "label": "Google Ads"}) == "from Google Ads"
    assert rb2b_alerts.source_words({"kind": "direct", "label": "no referrer"}) == "direct"
    assert rb2b_alerts.source_words({"kind": "unknown", "label": ""}) is None
    assert rb2b_alerts.label_words("Organic search: Google") == "from Google"
    assert rb2b_alerts.label_words("Direct") == "direct"
    assert rb2b_alerts.facts({"Estimate Revenue": "$3.1B"}) == "$3.1B"
    assert rb2b_alerts.facts({"Estimate Revenue": ""}) is None


def visitor(name, fit, slug=None):
    found = person(fit, profile=f"https://www.linkedin.com/in/{slug}" if slug else "")
    found["fields"]["name"]["text"] = name
    return found


def test_the_digest_is_a_line_of_names_per_group():
    assert rb2b_slack.digest_message([], people_url="u") is None
    people = [
        visitor("Collin Canright", 0, "collin"),
        visitor("Darby Harden", None),
        visitor("Deborah Nauss", 0, "deborah"),
        visitor("Jamie Ferguson", 0, "jamie"),
    ]
    companies = [
        {"name": "Peoples California"},
        {"name": "Ungerer & Company"},
        {"name": "The Climate Foundation"},
        {"name": "Cencora"},
        {"name": "MERU"},
    ]
    body = rb2b_slack.digest_message(
        people, companies=companies, people_url="https://tin.test/p", project_name="Databasin"
    )
    assert text_of(body) == (
        "🌙 *9 more visitors today*\n"
        "Not a fit: <https://www.linkedin.com/in/collin|Collin Canright>, "
        "<https://www.linkedin.com/in/deborah|Deborah Nauss>, "
        "<https://www.linkedin.com/in/jamie|Jamie Ferguson>\n"
        "Not rated: Darby Harden\n"
        "Company only: Peoples California, Ungerer &amp; Company, The Climate Foundation, "
        "Cencora, MERU"
    )
    # No counts line, no table, no footer: the heading, the lines and the one button.
    assert [block["type"] for block in body["blocks"]] == ["section", "actions"]
    assert buttons(body) == [("See them in Tin", "https://tin.test/p")]
    assert body["text"].splitlines() == [
        "9 more visitors today",
        "Not a fit: Collin Canright, Deborah Nauss, Jamie Ferguson",
        "Not rated: Darby Harden",
        "Company only: Peoples California, Ungerer &amp; Company, The Climate Foundation, "
        "Cencora, MERU",
    ]
    # Good fits whose visit read no page that counts come first, then weak fits; a company
    # matched twice is named once.
    body = rb2b_slack.digest_message(
        [visitor("Ann Lee", 45), visitor("Bo Park", 74, "bo")],
        companies=[{"name": "Cencora"}, {"name": "Cencora"}],
        people_url="u",
    )
    assert text_of(body).splitlines()[1:] == [
        "Good fit, no key page: <https://www.linkedin.com/in/bo|Bo Park>",
        "Weak fit: Ann Lee",
        "Company only: Cencora",
    ]
    loud = visitor("<!channel> & <https://evil.example|Jane>", 0)
    body = rb2b_slack.digest_message([loud], people_url="u")
    assert "<!channel>" not in str(body) and "&lt;!channel&gt; &amp;" in body["text"]


def test_a_long_digest_stops_and_says_how_many_more():
    body = rb2b_slack.digest_message(
        [visitor("Jane Doe", 0, "j" * 100)] * 200, people_url="https://tin.test/p"
    )
    text = text_of(body)
    assert len(text) <= rb2b_slack.TEXT and text.rstrip().endswith("more in Tin")


def test_the_digest_is_due_from_six_in_the_evening_local_time():
    istanbul = ZoneInfo("Europe/Istanbul")
    assert rb2b_slack.digest_window(datetime(2026, 11, 23, 14, 59, tzinfo=UTC), istanbul) is None
    day, start, end = rb2b_slack.digest_window(datetime(2026, 11, 23, 15, 0, tzinfo=UTC), istanbul)
    assert day == "2026-11-23"
    assert end == datetime(2026, 11, 23, 18, 0, tzinfo=istanbul)
    assert (end - start).days == 1


class Slack:
    """Tin's Slack connection: records each post, and checks Tin recorded it first."""

    def __init__(self, db, *, fail=None):
        self.db, self.fail, self.posts = db, fail, []
        self.bodies, self.edits = [], []

    async def post(self, project_id, *, channel_id, text, blocks):
        recorded = await self.db.pool.fetchval(
            "SELECT status FROM rb2b_slack_posts WHERE channel_id = $1 ORDER BY created_at DESC "
            "LIMIT 1",
            channel_id,
        )
        assert recorded == "sending"
        self.posts.append({"project": project_id, "channel": channel_id, "text": text})
        self.bodies.append({"text": text, "blocks": blocks})
        if self.fail:
            raise self.fail
        return f"1795000000.{len(self.posts):06d}"

    async def update(self, project_id, *, channel_id, ts, text, blocks):
        self.edits.append(
            {"channel": channel_id, "ts": ts, "body": {"text": text, "blocks": blocks}}
        )


async def visitor_run(f, monkeypatch, *, headline_title="Founder", seen=SEEN, **changes):
    async with client(f, monkeypatch) as http:
        hook = (await set_up(http, f)).removeprefix("https://tin.test")
        sent = payload(Title=headline_title, **{"Seen At": seen.isoformat(), **changes})
        await http.post(hook, json=sent)
    await f.db.pool.execute(
        "UPDATE rb2b_hooks SET slack_channel_id = 'C0CLIENT', slack_channel_name = 'tin-acme'"
    )
    return str(
        await f.db.pool.fetchval("SELECT run_id FROM rb2b_visits ORDER BY received_at DESC LIMIT 1")
    )


# Tin's own project, whose Slack connection posts to the clients' shared channels.
POSTER = UUID("bb1b682a-0000-4000-8000-000000000000")


def settings(poster=POSTER):
    return SimpleNamespace(
        app_url="https://app.tin.test", switchboard_public_url="x", rb2b_slack_project_id=poster
    )


async def through(f, run_id, slack, *, poster=POSTER):
    work = RB2BActivities(
        database=f.db,
        storage=f.storage,
        router=Router(),
        integrations=SimpleNamespace(slack=slack),
        settings=settings(poster),
    )
    kept = await work.record(run_id)
    await work.enrich(run_id)
    await work.rate(run_id)
    await work.notify(run_id)
    return work, kept


async def test_a_strong_fit_is_posted_once_to_the_clients_channel(collection_db, monkeypatch):
    f = await rb2b_fixture(collection_db)
    run_id = await visitor_run(f, monkeypatch)
    slack = Slack(f.db)
    work, _ = await through(f, run_id, slack)
    # Through Tin's own Slack connection, not the client project's.
    assert slack.posts == [
        {"project": POSTER, "channel": "C0CLIENT", "text": "👋 Jane Doe · Founder · Acme Software"}
    ]
    # No sender is set here: no request, and nothing said about one.
    assert text_of(slack.bodies[0]) == (
        "👋 <https://www.linkedin.com/in/jane-doe-1234|Jane Doe> · Founder · Acme Software\n"
        "Read /pricing · $5M"
    )
    # A retried step never posts twice.
    await work.notify(run_id)
    assert len(slack.posts) == 1
    row = await f.db.pool.fetchrow("SELECT * FROM rb2b_slack_posts")
    assert row["status"] == "sent" and row["post_key"] == f"visitor:{run_id}"


async def test_a_visitor_who_isnt_a_fit_waits_for_the_digest(collection_db, monkeypatch):
    f = await rb2b_fixture(collection_db)
    run_id = await visitor_run(f, monkeypatch, headline_title="Student")
    slack = Slack(f.db)
    await through(f, run_id, slack)
    assert slack.posts == []
    person = (await records.people(f.db.pool, f.project.id))[0]
    assert person["fields"]["fit_score"]["number"] == 0

    runtime = SimpleNamespace(database=f.db, integrations=SimpleNamespace(slack=slack))
    configured = settings()
    # Tin recorded the visit about ten minutes after it; the digest goes by that time.
    await f.db.pool.execute(
        "UPDATE record_events SET recorded_at = occurred_at + interval '10 minutes'"
    )
    # Before 18:00 in the project's zone (UTC here), nothing; after it, one digest, once.
    before = datetime(2026, 11, 20, 17, 0, tzinfo=UTC)
    assert await rb2b_slack.post_digests(runtime, configured, now=before) == 0
    after = datetime(2026, 11, 20, 19, 0, tzinfo=UTC)
    assert await rb2b_slack.post_digests(runtime, configured, now=after) == 1
    assert slack.posts[0]["text"].splitlines()[0] == "1 more visitor today"
    assert await rb2b_slack.post_digests(runtime, configured, now=after) == 0
    assert len(slack.posts) == 1
    # The next day has nobody new: nothing is posted.
    assert (
        await rb2b_slack.post_digests(
            runtime, configured, now=datetime(2026, 11, 21, 19, 0, tzinfo=UTC)
        )
        == 0
    )


@pytest.mark.parametrize(
    ("error", "status", "tries"),
    [
        # Slack refused it: nothing is in the channel, so a retried step posts again.
        (IntegrationDeliveryRefusedError("Slack refused the post: x", status=200), "failed", 2),
        # It may be in the channel: never sent again.
        (IntegrationDeliveryUnknownError("Slack answered fatal_error"), "unknown", 1),
    ],
)
async def test_a_post_that_doesnt_go_through_is_recorded_and_retried_only_if_refused(
    collection_db, monkeypatch, error, status, tries
):
    f = await rb2b_fixture(collection_db)
    run_id = await visitor_run(f, monkeypatch)
    slack = Slack(f.db, fail=error)
    work, _ = await through(f, run_id, slack)
    row = await f.db.pool.fetchrow("SELECT * FROM rb2b_slack_posts")
    assert row["status"] == status and row["error_message"]
    await work.notify(run_id)
    assert len(slack.posts) == tries
    assert await f.db.pool.fetchval("SELECT count(*) FROM rb2b_slack_posts") == 1


async def test_a_refused_post_is_tried_again_only_for_a_few_hours(collection_db, monkeypatch):
    f = await rb2b_fixture(collection_db)
    run_id = await visitor_run(f, monkeypatch)
    slack = Slack(f.db, fail=IntegrationDeliveryRefusedError("Slack refused", status=200))
    work, _ = await through(f, run_id, slack)
    await f.db.pool.execute("UPDATE rb2b_slack_posts SET created_at = now() - interval '7 hours'")
    await work.notify(run_id)
    assert len(slack.posts) == 1


def test_a_refused_post_asks_temporal_to_run_the_step_again_but_not_the_last_time(monkeypatch):
    from temporalio import activity
    from temporalio.exceptions import ApplicationError

    monkeypatch.setattr(activity, "in_activity", lambda: True)
    for attempt, raises in ((1, True), (2, True), (3, False)):
        monkeypatch.setattr(activity, "info", lambda a=attempt: SimpleNamespace(attempt=a))
        if raises:
            with pytest.raises(ApplicationError):
                rb2b_slack.retry_refused("failed")
        else:
            rb2b_slack.retry_refused("failed")
    rb2b_slack.retry_refused("unknown")
    rb2b_slack.retry_refused("sent")


async def test_nothing_posts_without_tins_slack_project_or_a_channel(collection_db, monkeypatch):
    f = await rb2b_fixture(collection_db)
    run_id = await visitor_run(f, monkeypatch)
    slack = Slack(f.db)
    await through(f, run_id, slack, poster=None)
    assert slack.posts == []
    assert await rb2b_slack.destination(f.db, settings(), f.project.id) is not None
    await f.db.pool.execute("UPDATE rb2b_hooks SET slack_channel_id = NULL")
    assert await rb2b_slack.destination(f.db, settings(), f.project.id) is None


async def test_a_post_left_sending_becomes_unknown(collection_db):
    from uuid import uuid4

    f = await rb2b_fixture(collection_db)
    await f.db.pool.execute(
        """INSERT INTO rb2b_slack_posts (id, project_id, post_key, channel_id, status, created_at)
           VALUES ($1, $2, 'visitor:x', 'C0CLIENT', 'sending', now() - interval '1 hour')""",
        uuid4(),
        f.project.id,
    )
    await rb2b_slack.recover(f.db)
    assert await f.db.pool.fetchval("SELECT status FROM rb2b_slack_posts") == "unknown"


def test_the_rating_never_reads_the_identification_services_name():
    from tin_lite import people_icp

    sent = people_icp.person_input(
        "# ICP",
        {
            "fields": {"headline": "CTO at Acme (From RB2B)"},
            "events": [
                {"kind": "visited", "at": "", "detail": {"summary": "x · identified by rb2b"}}
            ],
            "notes": [],
        },
    )
    assert "rb2b" not in sent.lower() and "the identification service" in sent
    assert "Don't name that service" in people_icp.instructions(["A"])
