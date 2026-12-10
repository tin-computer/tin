"""Sending a daily blog post's pitches from Tin's own accounts (blog_share)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from types import SimpleNamespace
from uuid import uuid4

import httpx

from tin_lite import blog_announce, blog_share
from tin_lite.intel_fetch.http import PublicReader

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
    block["x"].append({"post": "https://evil.example/status/1", "text": "t"})
    block["x"].append({"post": "https://x.com/a/status/1", "text": ""})
    block["manual"].append({"where": "not a link", "text": "t"})
    plan = blog_share.pitches(notes(block))

    assert [item["to"] for item in plan["emails"]] == [
        "editorial@risky.biz",
        "pulse@pragmaticengineer.com",
    ]
    assert plan["x"] == [{**PLAN["x"][0], "post_id": "2128716458159190202"}]
    assert plan["manual"] == [{**PLAN["manual"][0], "founder": False}]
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
    headers: dict[str, str] = field(default_factory=dict)


class Reader:
    def __init__(self, pages: dict[str, Page]) -> None:
        self.pages, self.calls = pages, []

    async def get(self, url, **_kwargs):
        self.calls.append(url)
        return self.pages.get(url, Page(404, b""))


class Integrations:
    """Gmail only: X replies are drafts in Tin's channel, never posted."""

    def __init__(self) -> None:
        self.emails = []

    async def workspace_send_message(self, **kwargs):
        self.emails.append(kwargs)
        return {"message_id": "m1"}

    def __getattr__(self, name):
        raise AssertionError(f"blog_share must not call integrations.{name}")


def run_share(*, merged=True, reader=None, block=PLAN, body=f"Post: {POST}\n"):
    integrations = Integrations()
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
    return outcome, integrations, outreach, run


def test_a_live_post_sends_each_email_its_page_shows_and_drafts_the_x_reply() -> None:
    (plan, outcomes, url, held), integrations, outreach, run = run_share()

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
    assert set(outcomes) == {"emails"}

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
    # The X reply is a draft for Tin's team, linked to the post it answers.
    assert any(
        "*Reply on X to <https://x.com/someone/status/2128716458159190202|" in text
        and "```ZeroTB wrote it up: " + POST + "```" in text
        for text in texts
    )
    assert any(
        "news.ycombinator.com/item?id=50740535" in text and "A reply." in text for text in texts
    )


CONTACT = "https://www.healthcaredive.com/editors/someone/"


def read_contact(handler) -> tuple[Page, list[httpx.Request]]:
    """One pitch-page read through the real PublicReader, against a scripted site."""
    seen: list[httpx.Request] = []

    def record(request):
        seen.append(request)
        status, headers = handler(request)
        return httpx.Response(
            status, headers=headers, stream=httpx.ByteStream(b"Email: someone@example.com")
        )

    async def resolver(host, port, type=None):
        return [(2, 1, 6, "", ("93.184.215.14", port))]

    async def no_sleep(_seconds):
        return None

    async def go():
        client = httpx.AsyncClient(transport=httpx.MockTransport(record))
        async with PublicReader(
            user_agent=blog_share.USER_AGENT, client=client, resolver=resolver, sleep=no_sleep
        ) as reader:
            return await blog_share.read_page(reader, CONTACT)

    return asyncio.run(go()), seen


def test_a_contact_page_is_asked_for_as_a_browser_would() -> None:
    page, seen = read_contact(lambda _request: (200, {}))

    assert page.status == 200 and b"someone@example.com" in page.body
    [request] = seen
    assert request.headers["user-agent"] == blog_share.USER_AGENT
    assert request.headers["accept"].startswith("text/html")
    assert request.headers["accept-language"] == "en-US,en;q=0.9"


def test_a_cloudflare_challenge_is_read_once_more_under_the_librarys_own_name() -> None:
    def site(request):
        if "Chrome/" in request.headers["user-agent"]:
            return 403, {"cf-mitigated": "challenge"}
        return 200, {}

    page, seen = read_contact(site)

    assert page.status == 200
    assert [r.headers["user-agent"] for r in seen] == [
        blog_share.USER_AGENT,
        blog_share.LIBRARY_USER_AGENT,
    ]
    assert blog_share.LIBRARY_USER_AGENT.startswith("python-httpx/")


def test_a_refusal_that_is_not_a_challenge_is_not_asked_again() -> None:
    page, seen = read_contact(lambda _request: (403, {}))

    assert page.status == 403 and len(seen) == 1


def test_a_page_still_challenged_under_both_names_sends_nothing() -> None:
    page, seen = read_contact(lambda _request: (403, {"cf-mitigated": "challenge"}))

    assert page.status == 403 and len(seen) == 2
    item = {"to": "someone@example.com", "found_on": CONTACT, "subject": "s", "body": "b"}
    integrations = Integrations()
    outcome = asyncio.run(
        blog_share.send_email(
            integrations,
            Reader({CONTACT: Page(403, b"", {"cf-mitigated": "challenge"})}),
            project_id=uuid4(),
            run_id=uuid4(),
            sender="Ege Demir <egedemir@tin.computer>",
            item=item,
        )
    )
    assert outcome == {"status": "not_sent", "reason": f"{CONTACT} didn't load"}
    assert integrations.emails == []


def test_a_post_waiting_for_review_sends_nothing_and_shows_every_draft() -> None:
    (plan, outcomes, _url, held), integrations, *_ = run_share(merged=False)

    assert held == "the post is waiting for review in its pull request"
    assert integrations.emails == []
    body = blog_share.message(
        client_name="ZeroTB", title="MIOU", url=POST, held=held, plan=plan, outcomes=outcomes
    )
    text = json.dumps(body)
    assert "Nothing was sent:" in text and "editorial@risky.biz" in text and "A reply." in text


def test_a_post_that_never_goes_live_sends_nothing() -> None:
    reader = Reader({})
    (_plan, _outcomes, _url, held), integrations, *_ = run_share(reader=reader)

    assert held == "the post wasn't live 20 minutes after Tin merged it"
    assert integrations.emails == []
    assert set(reader.calls) == {POST}
    # No address, nothing to wait for.
    (_plan, _outcomes, _url, held), *_ = run_share(body="A summary.")
    assert held == "the run gave no address for the post"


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
        outcomes={"emails": []},
    )
    text = json.dumps(body)
    assert "<https://evil.example|safe>" not in text
    assert "&lt;https://evil.example" in text


def test_the_clients_note_names_the_pitches_but_keeps_their_drafts_in_tins_channel() -> None:
    body = blog_announce.message(
        client_name="Acme",
        title="A post",
        summary="The summary.",
        pull_request_url="https://github.com/acme/site/pull/9",
        preview=None,
        images=[],
        plan=blog_share.pitches(notes(PLAN)),
    )
    text = json.dumps(body)
    assert "Where to share" not in text and "Tin pitches it to" in text
    assert EMAIL_BODY[:40] not in text and "ZeroTB wrote it up" not in text
    assert "A reply." not in text  # a place for Tin's team, not the founder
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
    activities._integrations = Integrations()
    activities._require_run = require_run
    activities._settings = SimpleNamespace(
        outreach_project_id=uuid4(),
        outreach_sender="Ege Demir <egedemir@tin.computer>",
        outreach_slack_channel_id="C0B5W5325JP",
        outreach_client_projects=frozenset({named}),
    )
    assert asyncio.run(activities._share_blog_post(uuid4())) == {"outcome": "off"}


def test_a_place_for_the_founder_is_marked_in_tins_channel() -> None:
    block = {
        "emails": [],
        "x": [],
        "manual": [
            {"where": "https://news.ycombinator.com/submit", "text": "A title", "founder": True},
            {"where": "https://forum.example/t/1", "text": "A reply.", "founder": "yes"},
        ],
    }
    plan = blog_share.pitches(notes(block))
    assert [item["founder"] for item in plan["manual"]] == [True, False]
    body = blog_share.message(
        client_name="Acme", title="A post", url=None, held=None, plan=plan, outcomes={"emails": []}
    )
    leads = [b["text"]["text"].split("\n")[0] for b in body["blocks"] if b["type"] == "section"]
    assert leads[0].startswith("*For the founder: post on ")
    assert leads[1].startswith("*Post on ")
