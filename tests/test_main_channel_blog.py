"""The weekly "post needs your merge" message in a client's main channel: what is kept, what is
said, and what stays as it was while the message is off."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from test_connection_collection import collection_db as collection_db
from test_linkedin_accepts import runtime
from test_linkedin_engagers import fixture
from test_main_channel import FOUNDER, MAIN, main
from test_rb2b_slack import POSTER, Slack, buttons, text_of

from tin_lite import (
    intel_slack,
    intel_store,
    main_channel,
    main_channel_blog,
    rb2b_slack,
)
from tin_lite.activities import TinActivities
from tin_lite.catalog import BLOG_POST_KEY
from tin_lite.integrations import IntegrationError, IntegrationRateLimitedError

BLOG = main_channel.BLOG_WAITING
PREVIEW = "https://site-git-tin-acme.vercel.app/blog/reporting"
TITLE = "How Acme cut reporting time in half"
SUMMARY = "What Acme changed in its weekly report, with the numbers."
TUESDAY = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
FRIDAY = datetime(2026, 12, 25, 16, 0, tzinfo=UTC)
NEXT_MONDAY = datetime(2026, 12, 28, 9, 5, tzinfo=UTC)


def pull(number: int) -> str:
    return f"https://github.com/acme/site/pull/{number}"


def settings():
    return SimpleNamespace(
        app_url="https://app.tin.test",
        switchboard_public_url="https://tin.test",
        rb2b_slack_project_id=POSTER,
        intel_host_project_id=POSTER,
    )


class GitHub:
    """The state of each pull request by number: open unless a test says otherwise."""

    def __init__(self):
        self.states, self.asked = {}, []

    async def state(self, *, project_id, repository, number):
        self.asked.append(number)
        found = self.states.get(number, "open")
        if isinstance(found, Exception):
            raise found
        return {
            "state": "open" if found == "open" else "closed",
            "merged": found == "merged",
            "merged_at": None,
        }


def poller(f, slack):
    run, github = runtime(f, slack), GitHub()
    run.integrations.github_pull_request_state = github.state
    return run, github


async def kept(f, number: int, title: str = TITLE, *, summary=SUMMARY, preview=PREVIEW) -> UUID:
    run_id = uuid4()
    await main_channel_blog.keep(
        f.db,
        run_id=run_id,
        project_id=f.project.id,
        title=title,
        result={
            "summary": summary,
            "repository": "acme/site",
            "pull_request_number": number,
            "external_url": pull(number),
        },
        preview=preview,
    )
    return run_id


async def numbers(f) -> list[int]:
    rows = await f.db.pool.fetch(
        "SELECT pull_request_number FROM waiting_blog_posts ORDER BY pull_request_number"
    )
    return [row["pull_request_number"] for row in rows]


# The end of a blog run.


class Database:
    """The test database, with this run's workflow and published result put in front."""

    def __init__(self, f, result, *, merged):
        self.real, self.result, self.merged, self.pool = f.db, result, merged, self
        self.project = SimpleNamespace(name="Acme", state_repo_id="acme")

    async def fetchval(self, query, *args):
        if query.startswith("SELECT key FROM workflows"):
            return BLOG_POST_KEY
        return await self.real.pool.fetchval(query, *args)

    def __getattr__(self, name):
        return getattr(self.real.pool, name)

    async def get_effect(self, key):
        if key.endswith(":procedure_canonical_commit"):
            return SimpleNamespace(result=self.result)
        if self.merged and key.startswith("blog-post:"):
            return SimpleNamespace(status="completed", result={"status": "merged"})
        return None

    async def get_project(self, project_id):
        return self.project


async def finish(f, monkeypatch, *, merged=False, brief_channel="C0BRIEF", number=12):
    """End one blog run. Returns the activity's outcome and the notes the brief channel got."""

    notes = []

    async def client_setup(pool, project_id):
        return {"slack_channel_id": brief_channel} if brief_channel else None

    async def send(db, slack, **sent):
        notes.append(sent)
        return "sent"

    async def recover(db):
        return None

    monkeypatch.setattr(intel_store, "client_setup", client_setup)
    monkeypatch.setattr(intel_slack, "send", send)
    monkeypatch.setattr(intel_slack, "recover", recover)
    run = SimpleNamespace(id=uuid4(), project_id=f.project.id, workflow_id=uuid4())

    async def require_run(run_id):
        return run

    async def comments(*, project_id, repository, number):
        return [f"Preview: {PREVIEW}"]

    result = {
        "summary": SUMMARY,
        "message": "",
        "external_url": pull(number),
        "repository": "acme/site",
        "pull_request_number": number,
    }
    worker = SimpleNamespace(
        _db=Database(f, result, merged=merged),
        _require_run=require_run,
        _settings=settings(),
        _storage=None,
        _integrations=SimpleNamespace(slack=None, github_pull_request_comments=comments),
    )
    outcome = await TinActivities._announce_blog_post(worker, run.id)
    return outcome["outcome"], notes


@pytest.mark.parametrize("others", [None, (main_channel.NEW_LEAD, main_channel.ASKED)])
async def test_while_it_is_off_the_note_posts_as_before(collection_db, monkeypatch, others):
    f = await fixture(collection_db)
    if others:
        await main(f, *others)
    outcome, notes = await finish(f, monkeypatch)
    assert outcome == "sent"
    [note] = notes
    assert note["channel_id"] == "C0BRIEF"
    assert "Blog ready for review: " in json.dumps(note["body"])
    assert buttons(note["body"]) == [("Open pull request", pull(12)), ("Open preview", PREVIEW)]
    assert await numbers(f) == []
    # Without a brief channel nothing happens, as before.
    assert await finish(f, monkeypatch, brief_channel=None) == ("no_destination", [])
    # The pass posts nothing either, even for a post kept while the message was on.
    await kept(f, 12)
    slack = Slack(f.db)
    run, github = poller(f, slack)
    assert await main_channel_blog.post_waiting(run, settings(), now=TUESDAY) == 0
    assert slack.posts == [] and github.asked == []


async def test_an_unmerged_post_is_kept_and_its_note_is_not_posted(collection_db, monkeypatch):
    f = await fixture(collection_db)
    await main(f, BLOG)
    assert await finish(f, monkeypatch) == ("main_channel", [])
    # A project without a daily brief channel gets the weekly message too.
    assert await finish(f, monkeypatch, brief_channel=None, number=13) == ("main_channel", [])
    rows = await f.db.pool.fetch(
        """SELECT title, summary, repository, pull_request_url, preview_url
           FROM waiting_blog_posts ORDER BY pull_request_number"""
    )
    assert [row["pull_request_url"] for row in rows] == [pull(12), pull(13)]
    assert dict(rows[0]) == {
        # The run's result had no title of its own here, so the summary names the post.
        "title": SUMMARY,
        "summary": "",
        "repository": "acme/site",
        "pull_request_url": pull(12),
        "preview_url": PREVIEW,
    }


async def test_a_merged_post_keeps_its_own_note(collection_db, monkeypatch):
    f = await fixture(collection_db)
    await main(f, BLOG)
    outcome, notes = await finish(f, monkeypatch, merged=True)
    assert outcome == "sent" and "Blog published: " in json.dumps(notes[0]["body"])
    assert await numbers(f) == []


async def test_a_post_tin_could_not_check_again_keeps_its_own_note(collection_db):
    f = await fixture(collection_db)
    await main(f, BLOG)
    ask = {"run_id": uuid4(), "project_id": f.project.id}
    whole = {"repository": "acme/site", "pull_request_number": 12}
    assert await main_channel_blog.waits(f.db, settings(), result=whole, **ask)
    assert not await main_channel_blog.waits(f.db, settings(), result={}, **ask)


# The message.


def post(number: int, title: str = TITLE, **changes) -> dict:
    return {
        "title": title,
        "summary": SUMMARY,
        "pull_request_url": pull(number),
        "preview_url": PREVIEW,
    } | changes


def test_one_post_reads_as_agreed():
    body = main_channel_blog.message([post(12)], tag=FOUNDER)
    assert text_of(body) == (
        f"<@{FOUNDER}> *One post needs your merge:* <{pull(12)}|{TITLE}>\n{SUMMARY}"
    )
    assert buttons(body) == [("Read the preview", PREVIEW), ("Approve on GitHub", pull(12))]
    assert body["text"] == f"One post needs your merge: {TITLE}"


def test_nobody_is_tagged_and_no_preview_is_offered_without_them():
    body = main_channel_blog.message([post(12, summary="", preview_url=None)], tag=None)
    assert text_of(body) == f"*One post needs your merge:* <{pull(12)}|{TITLE}>"
    assert buttons(body) == [("Approve on GitHub", pull(12))]


def test_several_posts_are_listed_with_buttons_for_the_newest():
    posts = [post(14, "Third", preview_url=None), post(13, "Second"), post(12, "First")]
    body = main_channel_blog.message(posts, tag=FOUNDER)
    assert text_of(body) == (
        f"<@{FOUNDER}> *3 posts need your merge:*\n"
        f"<{pull(14)}|Third>\n<{pull(13)}|Second>\n<{pull(12)}|First>"
    )
    assert buttons(body) == [("Approve on GitHub", pull(14))]
    many = [post(number, f"Post {number}") for number in range(20, 12, -1)]
    lines = text_of(main_channel_blog.message(many, tag=None)).split("\n")
    assert lines[0] == "*8 posts need your merge:*"
    assert len(lines) == 7 and lines[-1] == "and 3 more"


def test_the_agent_s_words_cannot_tag_or_link():
    body = main_channel_blog.message(
        [post(12, "<!channel> a & b", summary="See <https://evil.test|this>")], tag=None
    )
    assert "<!channel>" not in text_of(body) and "<https://evil" not in text_of(body)
    assert "&lt;!channel&gt; a &amp; b" in text_of(body)


# The weekly pass.


async def test_one_message_a_week_and_a_waiting_post_is_named_again(collection_db):
    f = await fixture(collection_db)
    await main(f, BLOG)
    slack = Slack(f.db)
    run, github = poller(f, slack)
    waiting = main_channel_blog.post_waiting
    assert await waiting(run, settings(), now=TUESDAY) == 0
    await kept(f, 12)
    assert await waiting(run, settings(), now=TUESDAY) == 1
    assert slack.posts[0]["project"] == POSTER and slack.posts[0]["channel"] == MAIN
    assert text_of(slack.bodies[0]).startswith(f"<@{FOUNDER}> *One post needs your merge:*")
    # A second post the same week waits for the next message, and GitHub isn't asked again.
    await kept(f, 13, "Second")
    github.asked.clear()
    assert await waiting(run, settings(), now=TUESDAY) == 0
    assert await waiting(run, settings(), now=FRIDAY) == 0
    assert len(slack.posts) == 1 and github.asked == []
    assert await waiting(run, settings(), now=NEXT_MONDAY) == 1
    assert text_of(slack.bodies[1]) == (
        f"<@{FOUNDER}> *2 posts need your merge:*\n<{pull(13)}|Second>\n<{pull(12)}|{TITLE}>"
    )
    keys = await f.db.pool.fetch("SELECT post_key FROM rb2b_slack_posts ORDER BY created_at")
    assert [row["post_key"] for row in keys] == ["blog-waiting:2026-W52", "blog-waiting:2026-W53"]


async def test_nobody_is_tagged_at_night_or_on_a_weekend(collection_db):
    f = await fixture(collection_db)
    await main(f, BLOG)
    await f.db.pool.execute(
        "UPDATE projects SET timezone = 'America/New_York' WHERE id = $1", f.project.id
    )
    await kept(f, 12)
    slack = Slack(f.db)
    run, _github = poller(f, slack)
    # Tuesday 5:00 in New York, then Saturday.
    for quiet in (TUESDAY, datetime(2026, 12, 26, 17, 0, tzinfo=UTC)):
        assert await main_channel_blog.post_waiting(run, settings(), now=quiet) == 0
    assert slack.posts == []
    assert await main_channel_blog.post_waiting(run, settings(), now=TUESDAY.replace(hour=14)) == 1


async def test_merged_and_closed_posts_drop_out(collection_db):
    f = await fixture(collection_db)
    await main(f, BLOG)
    for number in (12, 13, 14):
        await kept(f, number, f"Post {number}")
    slack = Slack(f.db)
    run, github = poller(f, slack)
    github.states = {12: "merged", 13: "closed"}
    assert await main_channel_blog.post_waiting(run, settings(), now=TUESDAY) == 1
    assert f"*One post needs your merge:* <{pull(14)}|Post 14>" in text_of(slack.bodies[0])
    assert await numbers(f) == [14]
    github.states[14] = "merged"
    assert await main_channel_blog.post_waiting(run, settings(), now=NEXT_MONDAY) == 0
    assert len(slack.posts) == 1 and await numbers(f) == []


async def test_a_post_github_cannot_tell_about_is_kept_but_not_named(collection_db):
    f = await fixture(collection_db)
    await main(f, BLOG)
    await kept(f, 12)
    slack = Slack(f.db)
    run, github = poller(f, slack)
    github.states[12] = IntegrationError("GitHub is unavailable")
    assert await main_channel_blog.post_waiting(run, settings(), now=TUESDAY) == 0
    assert slack.posts == [] and await numbers(f) == [12]
    # The next pass tries again: no message has gone out this week.
    github.states.clear()
    assert await main_channel_blog.post_waiting(run, settings(), now=TUESDAY) == 1


async def test_a_message_slack_refused_is_tried_again(collection_db):
    f = await fixture(collection_db)
    await main(f, BLOG)
    await kept(f, 12)
    slack = Slack(f.db, fail=IntegrationRateLimitedError("slow down"))
    run, _github = poller(f, slack)
    assert await main_channel_blog.post_waiting(run, settings(), now=TUESDAY) == 0
    slack.fail = None
    assert await main_channel_blog.post_waiting(run, settings(), now=TUESDAY) == 1


async def test_the_five_minute_pass_runs_it(monkeypatch):
    from tin_lite import linkedin_accepts, notifications_daily, rb2b_alerts

    ran = []

    async def quiet(runtime, settings):
        return 0

    async def step(runtime, settings):
        ran.append("waiting")

    class Stop(Exception):
        pass

    async def stop(seconds):
        raise Stop

    monkeypatch.setattr(rb2b_slack, "post_digests", quiet)
    monkeypatch.setattr(rb2b_alerts, "follow_up", quiet)
    monkeypatch.setattr(rb2b_alerts, "read_recent", quiet)
    monkeypatch.setattr(linkedin_accepts, "post_accepted", quiet)
    monkeypatch.setattr(linkedin_accepts, "follow_posts", quiet)
    monkeypatch.setattr(notifications_daily, "post_daily", quiet)
    monkeypatch.setattr(main_channel_blog, "post_waiting", step)
    monkeypatch.setattr(rb2b_slack.asyncio, "sleep", stop)
    with pytest.raises(Stop):
        await rb2b_slack.digest_loop(None, None)
    assert ran == ["waiting"]
