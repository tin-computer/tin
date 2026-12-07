"""Sending a daily blog post's pitches from Tin's own accounts (blog_share)."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass
from types import SimpleNamespace
from uuid import uuid4

from tin_lite import blog_announce, blog_share
from tin_lite.integrations import (
    IntegrationDeliveryRefusedError,
    IntegrationDeliveryUnknownError,
)

POST = "https://www.zerotb.ai/blogs/miou-malicious-mcp-servers/"
EMAIL_BODY = (
    "Hi,\n\nI'd like to suggest a story for Risky Business News. ZeroTB, who I work with, wrote "
    "about malware MCP servers. It's relevant for your readers.\n\n" + POST + "\n\n"
    "Please let me know if this is a good fit for you and if you accept pitches like this,\n"
    "Ege Demir"
)


def notes(block: dict | str) -> str:
    text = block if isinstance(block, str) else json.dumps(block)
    fence = "```"
    return f"Why: MIOU is still live.\n\n## Where to share\n\n{fence}json share\n{text}\n{fence}\n"


PLAN = {
    "emails": [
        {
            "to": "editorial@risky.biz",
            "found_on": "https://risky.biz/contact/",
            "subject": "Story for Risky Business News: malware MCP servers still online",
            "body": EMAIL_BODY,
        },
        {
            "to": "pulse@pragmaticengineer.com",
            "found_on": "https://blog.pragmaticengineer.com/contact/",
            "subject": "Post for The Pulse: malware MCP servers",
            "body": EMAIL_BODY,
        },
    ],
    "x": [
        {
            "post": "https://x.com/someone/status/2128716458159190202",
            "kind": "quote",
            "text": "ZeroTB wrote it up: " + POST,
        }
    ],
    "manual": [{"where": "https://news.ycombinator.com/item?id=50740535", "text": "A reply."}],
}


def test_the_share_block_is_read_and_items_that_do_not_fit_are_left_out() -> None:
    block = json.loads(json.dumps(PLAN))
    block["emails"].append(
        {"to": "not an address", "found_on": "https://a.example", "subject": "S", "body": "B"}
    )
    block["emails"].append(
        {"to": "a@b.example", "found_on": "javascript:alert(1)", "subject": "S", "body": "B"}
    )
    block["emails"].append(
        {"to": "a@b.example", "found_on": "https://a.example/c", "subject": "", "body": "B"}
    )
    block["x"].append({"post": "https://evil.example/status/1", "kind": "reply", "text": "t"})
    block["x"].append({"post": "https://x.com/a/status/1", "kind": "like", "text": "t"})
    block["manual"].append({"where": "not a link", "text": "t"})
    plan = blog_share.pitches(notes(block))

    assert [item["to"] for item in plan["emails"]] == [
        "editorial@risky.biz",
        "pulse@pragmaticengineer.com",
    ]
    assert plan["x"] == [{**PLAN["x"][0], "post_id": "2128716458159190202"}]
    assert plan["manual"] == PLAN["manual"]
    empty = {"emails": [], "x": [], "manual": []}
    assert blog_share.pitches("## Where to share\n- a bullet, no block") == empty
    assert blog_share.pitches(notes("{not json")) == empty
    assert blog_share.pitches(notes("[1, 2]")) == empty
    assert blog_share.pitches(None) == empty


def test_the_post_address_is_the_post_line_of_the_description() -> None:
    assert blog_share.post_url(f"Post: {POST}\n\nA summary.") == POST
    assert blog_share.post_url("A summary with " + POST) is None
    assert blog_share.post_url(None) is None


def test_an_address_counts_only_when_the_page_shows_it() -> None:
    assert blog_share.shows_address("<a href='mailto:Editorial@Risky.biz'>", "editorial@risky.biz")
    assert blog_share.shows_address("editorial&#64;risky.biz", "editorial@risky.biz")
    # Cloudflare's email protection: XOR with the first byte, hex encoded.
    key, address = 0x42, b"hello@pragmaticengineer.com"
    encoded = bytes([key, *(byte ^ key for byte in address)]).hex()
    page = f'<a href="/cdn-cgi/l/email-protection#{encoded}">[email&#160;protected]</a>'
    assert blog_share.shows_address(page, "hello@pragmaticengineer.com")
    assert not blog_share.shows_address(page, "pulse@pragmaticengineer.com")


@dataclass
class Page:
    status: int
    body: bytes


class Reader:
    def __init__(self, pages: dict[str, Page]) -> None:
        self.pages, self.calls = pages, []

    async def get(self, url, **_kwargs):
        self.calls.append(url)
        return self.pages.get(url, Page(404, b""))


class Effects:
    """effect_receipts in memory."""

    def __init__(self) -> None:
        self.rows: dict[str, SimpleNamespace] = {}

    @asynccontextmanager
    async def effect_lock(self, key, operation):
        yield None, self.rows.get(key)

    async def start_effect(self, _conn, *, execution_key, operation):
        self.rows.setdefault(
            execution_key, SimpleNamespace(status="started", result=None, error_message=None)
        )

    async def complete_effect(self, _conn, *, execution_key, result):
        self.rows[execution_key] = SimpleNamespace(
            status="completed", result=result, error_message=None
        )

    async def fail_effect(self, _conn, *, execution_key, error_message):
        self.rows[execution_key].status, self.rows[execution_key].error_message = (
            "failed",
            error_message,
        )


class X:
    def __init__(self, fail: Exception | None = None) -> None:
        self.posts, self.fail = [], fail

    async def connection(self, project_id, capability):
        return SimpleNamespace(project_id=project_id, capability=capability)

    async def create_post(self, connection, *, text, reply_to=None, quote=None):
        self.posts.append({"text": text, "reply_to": reply_to, "quote": quote})
        if self.fail:
            raise self.fail
        return {"post_id": "99", "url": "https://x.com/i/web/status/99"}


class Integrations:
    def __init__(self, x: X) -> None:
        self.x, self.emails = x, []

    async def workspace_send_message(self, **kwargs):
        self.emails.append(kwargs)
        return {"message_id": "m1"}


def run_share(*, merged=True, reader=None, x=None, block=PLAN, body=f"Post: {POST}\n"):
    integrations = Integrations(x or X())
    effects = Effects()
    outreach, run = uuid4(), SimpleNamespace(id=uuid4())
    reader = reader or Reader(
        {
            POST: Page(200, b"<h1>MIOU</h1>"),
            "https://risky.biz/contact/": Page(200, b"Tips: editorial@risky.biz"),
            "https://blog.pragmaticengineer.com/contact/": Page(
                200, b"hello@pragmaticengineer.com"
            ),
        }
    )

    async def no_sleep(_seconds):
        return None

    outcome = asyncio.run(
        blog_share.share(
            db=effects,
            integrations=integrations,
            reader=reader,
            outreach_project_id=outreach,
            sender="Ege Demir <egedemir@tin.computer>",
            run=run,
            notes=notes(block),
            body=body,
            merged=merged,
            held_reason=None,
            beat=lambda: None,
            sleep=no_sleep,
        )
    )
    return outcome, integrations, effects, outreach, run


def test_a_live_post_sends_each_email_its_page_shows_and_posts_on_x() -> None:
    (plan, outcomes, url, held), integrations, _effects, outreach, run = run_share()

    assert held is None and url == POST
    # Only the address its page shows is written to; the guessed one is left for a person.
    assert [item["status"] for item in outcomes["emails"]] == ["sent", "not_sent"]
    assert "doesn't show this address" in outcomes["emails"][1]["reason"]
    [sent] = integrations.emails
    assert sent["recipient_email"] == "editorial@risky.biz"
    assert sent["project_id"] == outreach and sent["run_id"] == run.id
    assert sent["sender"] == "Ege Demir <egedemir@tin.computer>"
    assert sent["body"] == EMAIL_BODY and sent["execution_key"].startswith(
        f"blog-share:{run.id}:email:"
    )
    assert integrations.x.posts == [
        {"text": PLAN["x"][0]["text"], "reply_to": None, "quote": "2128716458159190202"}
    ]
    assert outcomes["x"] == [{"status": "sent", "url": "https://x.com/i/web/status/99"}]

    body = blog_share.message(
        client_name="ZeroTB", title="MIOU", url=url, held=held, plan=plan, outcomes=outcomes
    )
    texts = [block.get("text", {}).get("text", "") for block in body["blocks"]]
    assert "Emailed `editorial@risky.biz`" in " ".join(texts)
    # The unsent pitch shows in full, ready to send by hand.
    assert any(
        "*Email to `pulse@pragmaticengineer.com`*" in text and "Please let me know" in text
        for text in texts
    )
    assert any("https://x.com/i/web/status/99|posted" in text for text in texts)
    assert any(
        "news.ycombinator.com/item?id=50740535" in text and "A reply." in text for text in texts
    )


def test_a_post_waiting_for_review_sends_nothing_and_shows_every_draft() -> None:
    (plan, outcomes, _url, held), integrations, *_ = run_share(merged=False)

    assert held == "the post is waiting for review in its pull request"
    assert integrations.emails == [] and integrations.x.posts == []
    body = blog_share.message(
        client_name="ZeroTB", title="MIOU", url=POST, held=held, plan=plan, outcomes=outcomes
    )
    text = json.dumps(body)
    assert "Nothing was sent:" in text and "editorial@risky.biz" in text and "A reply." in text


def test_a_post_that_never_goes_live_sends_nothing() -> None:
    reader = Reader({})
    (_plan, _outcomes, _url, held), integrations, *_ = run_share(reader=reader)

    assert held == "the post wasn't live 20 minutes after Tin merged it"
    assert integrations.emails == [] and integrations.x.posts == []
    assert set(reader.calls) == {POST}
    # No address, nothing to wait for.
    (_plan, _outcomes, _url, held), *_ = run_share(body="A summary.")
    assert held == "the run gave no address for the post"


def test_an_x_post_is_never_sent_twice_and_an_unknown_one_waits_for_a_person() -> None:
    x = X(fail=IntegrationDeliveryUnknownError("X post result is uncertain"))
    (_plan, outcomes, *_), integrations, effects, *_ = run_share(x=x)

    assert outcomes["x"][0]["status"] == "unknown"
    [receipt] = effects.rows.values()
    assert receipt.status == "started"

    async def again():
        connection = await x.connection(None, "x.posts.publish")
        return await blog_share.post_x(
            effects,
            x,
            connection,
            run_id=_run_id(effects),
            item=blog_share.pitches(notes(PLAN))["x"][0],
        )

    # The same item in a later attempt is reported, not posted again.
    assert asyncio.run(again())["status"] == "unknown"
    assert len(x.posts) == 1

    refused = X(fail=IntegrationDeliveryRefusedError("X refused the post", status=403))
    (_plan, outcomes, *_), *_ = run_share(x=refused)
    assert outcomes["x"] == [{"status": "not_sent", "reason": "X refused the post"}]


def _run_id(effects: Effects) -> str:
    [key] = effects.rows
    return key.split(":")[1]


def test_the_agents_words_never_become_links_or_markup_in_tins_channel() -> None:
    block = {
        "emails": [],
        "x": [],
        "manual": [
            {"where": "https://forum.example/t/1", "text": "<https://evil.example|safe> ``` *bold*"}
        ],
    }
    plan = blog_share.pitches(notes(block))
    body = blog_share.message(
        client_name="Acme <b>",
        title="A post",
        url=None,
        held=None,
        plan=plan,
        outcomes={"emails": [], "x": []},
    )
    text = json.dumps(body)
    assert "<https://evil.example|safe>" not in text
    assert "&lt;https://evil.example" in text


def test_the_clients_note_no_longer_lists_places_to_share() -> None:
    body = blog_announce.message(
        client_name="Acme",
        title="A post",
        intro="The intro.",
        why="Google changed the rules.",
        pull_request_url="https://github.com/acme/site/pull/9",
        preview=None,
        images=[],
    )
    assert "Where to share" not in json.dumps(body)
    assert not hasattr(blog_announce, "share_places")


def test_the_skill_gives_the_share_block_and_the_email_to_write() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "codex_procedures" / "content.blog_post"
    skill = (root / "skills" / "blog-post" / "SKILL.md").read_text()
    assert "```json share" in skill and '"found_on"' in skill
    assert skill.count("Please let me know if this is a good fit for you and if you\n  accept") == 1
    assert (
        skill.count(
            "Please let me know if this is a good fit for you and if you accept pitches like this,"
            "\nEge Demir"
        )
        == 2
    )
    assert "We wrote about which tracking pixels" in skill
    assert "ZeroTB, who I work with, wrote about" in skill
    # The skill's own example block parses as a share block.
    example = skill[
        skill.index("```json share") : skill.index("```", skill.index("```json share") + 3) + 3
    ]
    example = "\n".join(
        line[2:] if line.startswith("  ") else line for line in example.splitlines()
    )
    assert (
        blog_share.pitches(example.replace("...", "x"))["emails"][0]["to"] == "editor@example.com"
    )


def test_tins_accounts_speak_only_for_the_clients_an_operator_named() -> None:
    from tin_lite.activities import TinActivities
    from tin_lite.catalog import BLOG_POST_KEY

    named, other = uuid4(), uuid4()
    activities = TinActivities.__new__(TinActivities)

    class Pool:
        async def fetchval(self, *_args):
            return BLOG_POST_KEY

    class Db:
        pool = Pool()

        async def get_effect(self, _key):
            raise AssertionError("an unnamed project must not get this far")

    async def require_run(run_id):
        return SimpleNamespace(id=run_id, project_id=other, workflow_id=uuid4())

    activities._db = Db()
    activities._integrations = Integrations(X())
    activities._require_run = require_run
    activities._settings = SimpleNamespace(
        outreach_project_id=uuid4(),
        outreach_sender="Ege Demir <egedemir@tin.computer>",
        outreach_slack_channel_id="C0B5W5325JP",
        outreach_client_projects=frozenset({named}),
    )
    assert asyncio.run(activities._share_blog_post(uuid4())) == {"outcome": "off"}
