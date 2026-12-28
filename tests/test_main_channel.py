"""A managed client's main channel: off until an operator names a message, who is tagged, and
one post per key."""

from __future__ import annotations

from types import SimpleNamespace

from test_connection_collection import collection_db as collection_db
from test_linkedin_accepts import runtime, settings
from test_linkedin_engagers import fixture
from test_rb2b_slack import POSTER, Slack

from tin_lite import main_channel

MAIN = "C0CMAIN"
FOUNDER = "U0AFOUNDER"
BODY = {"text": "A new lead", "blocks": [{"type": "section", "text": {"type": "mrkdwn"}}]}


async def main(f, *posts: str, tag: str | None = FOUNDER) -> None:
    await f.db.pool.execute(
        """INSERT INTO main_channels (project_id, channel_id, channel_name, tag_slack_user,
               posts)
           VALUES ($1, $2, 'tin-acme', $3, $4::text[])
           ON CONFLICT (project_id) DO UPDATE SET posts = EXCLUDED.posts,
               tag_slack_user = EXCLUDED.tag_slack_user""",
        f.project.id,
        MAIN,
        tag,
        list(posts),
    )


def test_a_mention_needs_a_slack_user_id():
    assert main_channel.mention(FOUNDER) == f"<@{FOUNDER}> "
    assert main_channel.mention(None) == ""
    assert main_channel.mention("jake") == ""
    assert main_channel.mention("U0A> <!channel") == ""


async def test_nothing_posts_until_an_operator_turns_a_message_on(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    run = runtime(f, slack)
    post = {"project_id": f.project.id, "kind": main_channel.NEW_LEAD, "key": "lead:1"}
    # No main channel at all.
    assert await main_channel.post(run, settings(), body=BODY, **post) == "off"
    # A main channel with other messages on.
    await main(f, main_channel.ASKED)
    assert await main_channel.post(run, settings(), body=BODY, **post) == "off"
    assert await main_channel.projects(f.db, settings(), main_channel.NEW_LEAD) == []
    assert slack.posts == []
    # On: one post, in the main channel, from Tin's own Slack connection.
    await main(f, main_channel.ASKED, main_channel.NEW_LEAD)
    assert await main_channel.projects(f.db, settings(), main_channel.NEW_LEAD) == [f.project.id]
    assert await main_channel.post(run, settings(), body=BODY, **post) == "sent"
    assert await main_channel.post(run, settings(), body=BODY, **post) == "already"
    assert slack.posts == [{"project": POSTER, "channel": MAIN, "text": "A new lead"}]
    where = await main_channel.enabled(f.db, settings(), f.project.id, main_channel.NEW_LEAD)
    assert where.tag == FOUNDER and where.place.channel_name == "tin-acme"


async def test_a_deployment_without_tin_s_slack_posts_nothing(collection_db):
    f = await fixture(collection_db)
    slack = Slack(f.db)
    await main(f, *main_channel.KINDS)
    quiet = SimpleNamespace(app_url="https://app.tin.test", rb2b_slack_project_id=None)
    assert await main_channel.enabled(f.db, quiet, f.project.id, main_channel.NEW_LEAD) is None
    assert await main_channel.projects(f.db, quiet, main_channel.NEW_LEAD) == []
    outcome = await main_channel.post(
        runtime(f, slack),
        quiet,
        project_id=f.project.id,
        kind=main_channel.NEW_LEAD,
        key="lead:1",
        body=BODY,
    )
    assert outcome == "off" and slack.posts == []


async def test_the_table_takes_only_the_messages_tin_knows(collection_db):
    f = await fixture(collection_db)
    try:
        await main(f, "welcome")
    except Exception as exc:  # noqa: BLE001 - asyncpg's CheckViolationError
        assert "main_channels" in str(exc)
    else:
        raise AssertionError("an unknown message was taken")
