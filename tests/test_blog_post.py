"""content.blog_post: the daily news post, written by an Antigravity agent as a pull request.

Offline contract tests: the definition, X search through Tin's own connection, binary files in
a pull request, and the agent's notes in the receipt. The post itself is proved by a real run.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from tin_lite import x_search_tools
from tin_lite.catalog import BLOG_POST_KEY, BUILTIN_WORKFLOWS
from tin_lite.domain import CODEX_PROCEDURE_EXECUTOR
from tin_lite.integrations import (
    PULL_REQUEST_MAX_BYTES,
    PULL_REQUEST_MAX_FILES,
    GitHubFileChange,
)
from tin_lite.procedures import (
    MAX_PROCEDURE_PULL_REQUEST_BYTES,
    MAX_PROCEDURE_PULL_REQUEST_FILES,
    PinnedCodexProcedure,
    build_procedure_pull_request_receipt,
    validate_codex_procedure_definition,
    validate_procedure_pull_request,
)

GRANT = "grant"  # a run-tool grant stands in; nothing reads its value here
PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\xff\xfe"


def _definition() -> dict:
    workflow = next(item for item in BUILTIN_WORKFLOWS if item.key == BLOG_POST_KEY)
    definition, _files = workflow.definition_and_resource_files()
    return definition


def _pinned() -> PinnedCodexProcedure:
    definition = _definition()
    spec = validate_codex_procedure_definition(
        {
            "key": BLOG_POST_KEY,
            "executor": CODEX_PROCEDURE_EXECUTOR,
            "procedure": definition["procedure"],
        }
    )
    return PinnedCodexProcedure(
        workflow_key=BLOG_POST_KEY,
        prompt="Write today's post.",
        entry_skill="blog-post",
        skill_files={},
        result_kind=spec.result_kind,
        workspace_kind=spec.workspace_kind,
        provider_key=spec.provider_key,
        output_max_bytes=spec.output_max_bytes,
        output_max_files=spec.output_max_files,
        receipt_path_template=spec.receipt_path_template,
        verification_commands=spec.verification_commands,
        agent=spec.agent,
        x_searches=spec.x_searches,
    )


def _manifest(files: list[dict], **more) -> dict:
    return {
        "repository": "example/site",
        "default_branch": "main",
        "head_sha": "a" * 40,
        "title": "What changes for agents on 1 February",
        "body": "The post, its header and its index entry.",
        "files": files,
        "verification": [],
        **more,
    }


def test_the_post_is_an_antigravity_pull_request_with_x_search_and_no_tin_side_checks() -> None:
    definition = _definition()
    procedure = definition["procedure"]

    assert procedure["agent"] == {
        "harness": "antigravity",
        "model": "gemini-4-neon",
        "effort": "high",
    }
    assert procedure["output"]["kind"] == "github.pull_request"
    assert procedure["output"]["receipt_path_template"] == "reports/blog/{run_id}.md"
    # The agent runs the site's checks itself and fixes what they say; nothing reruns them.
    assert procedure.get("verification", {}).get("commands", []) == []
    # Runaway guards, not a budget for a post.
    assert procedure["output"]["max_files"] == MAX_PROCEDURE_PULL_REQUEST_FILES
    assert procedure["output"]["max_bytes"] == MAX_PROCEDURE_PULL_REQUEST_BYTES
    assert procedure["x_search"] == {"max_searches": 120}
    assert definition["schedule_modes"] == ["on_demand", "daily"]
    assert "blog.md" in definition["description"]


def test_the_prompt_gives_the_job_and_leaves_the_method() -> None:
    workflow = next(item for item in BUILTIN_WORKFLOWS if item.key == BLOG_POST_KEY)
    _definition_, files = workflow.definition_and_resource_files()
    prompt = files["procedures/content.blog_post/PROMPT.md"].decode()
    skill = files["procedures/content.blog_post/skills/blog-post/SKILL.md"].decode()

    assert "Every run ends with a post" in prompt
    assert "subagents" in prompt and "390 px" in prompt
    assert "never past 5,000" in prompt
    # Search snippets: every client's title and description fit what Google shows.
    assert "60 characters at most" in prompt and "120 to 155 characters" in prompt
    assert "`document.title`" in prompt
    # A weak, lagging signal: it may inform, never decide.
    assert "Keyword search volume is a weak signal" in prompt
    assert "intel/reports/<day>/report.md" in skill
    assert "search_x" in skill and "PLAYWRIGHT_BROWSERS_PATH" in skill
    # reddit.com refuses data-center readers; the agent reads Reddit through Arctic Shift.
    assert "arctic-shift.photon-reddit.com/api" in skill and "query=" in skill
    # Replies and community posts make one point and leave the rest to the post.
    assert "Make one point" in skill and "about 40 words" in skill
    # 1.4.0: one subject from a written plan, a LinkedIn draft only when it passes the test,
    # one fresh editor, and the check script run on the final text.
    assert "## Next subjects" in prompt and "plan.md" in prompt
    assert "## LinkedIn test" in prompt and "Nobody posts the draft automatically" in prompt
    assert "start one fresh subagent as the" in prompt and "$blog-check" in prompt
    assert "The post sells nothing" in prompt
    # 1.5.0: the title tells the main story at any length beside a 60-character search title,
    # a claim stays with its example and consequence, and no word target beyond the cap.
    assert "tells the post's main" in prompt and "search title apart from the heading" in prompt
    assert "Keep a claim, its example and its consequence in one paragraph" in prompt
    assert "50 words at most" not in prompt and "about 1,500 words" not in prompt
    # 1.6.0: a fresh writer works from a short story, the editor never packs sentences, a
    # persona is openly what it is, and nothing is claimed that didn't happen in the run.
    assert "## How it should sound" in prompt and "story.md" in prompt
    assert "expected.md" in prompt and "never invent" in prompt
    assert "Never shorten a sentence by packing it" in prompt
    assert "names a persona" in prompt and "never\npasses for a person" in prompt
    # 1.7.0: every paragraph is outlined and read by a stranger before the writer starts.
    outline = prompt.index("## Outline it, paragraph by paragraph")
    assert prompt.index("## Plan first") < outline < prompt.index("## Write the post")
    assert "give it `outline.md` and `story.md`" in prompt
    assert "Test the introduction on a stranger" in prompt and "$blog-outline" in prompt
    outlining = files["procedures/content.blog_post/skills/blog-outline/SKILL.md"].decode()
    assert "would fit there as well, it is empty" in outlining
    assert "Two strangers choose" in outlining and "Simpler must not mean more certain" in outlining
    assert "introduction.md" in outlining and "Leave out before you explain" in outlining
    for path in (
        "skills/ste-writing/SKILL.md",
        "skills/ste-writing/references/ste-style.md",
        "skills/blog-outline/SKILL.md",
        "skills/blog-check/SKILL.md",
        "skills/blog-check/check.py",
        "skills/blog-check/slop_terms.json",
        "skills/blog-check/voice.py",
        "skills/blog-check/voice_ranges.json",
        "skills/blog-post/card.py",
    ):
        assert f"procedures/content.blog_post/{path}" in files
    assert "linkedin-card.png" in skill and "1-header.png" in skill


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"x_search": {"max_searches": 0}}, "max_searches"),
        ({"x_search": {"max_searches": 5000}}, "max_searches"),
        ({"x_search": {"max_searches": True}}, "max_searches"),
        ({"x_search": {"searches": 3}}, "max_searches"),
        ({"agent": None}, "Antigravity"),
    ],
)
def test_x_search_is_bounded_and_for_antigravity_procedures(change, message) -> None:
    procedure = dict(_definition()["procedure"])
    for key, value in change.items():
        if value is None:
            procedure.pop(key)
        else:
            procedure[key] = value

    with pytest.raises(ValueError, match=message):
        validate_codex_procedure_definition(
            {"key": BLOG_POST_KEY, "executor": CODEX_PROCEDURE_EXECUTOR, "procedure": procedure}
        )


def test_a_pull_request_carries_an_image_beside_the_page() -> None:
    pinned = _pinned()
    image = base64.b64encode(PNG).decode()
    manifest = _manifest(
        [
            {"path": "src/app/blog/post/page.tsx", "content": "export default function Post() {}"},
            {"path": "public/blog/post.png", "content": image, "encoding": "base64"},
        ]
    )

    value = validate_procedure_pull_request(json.dumps(manifest).encode(), spec=pinned)

    change = GitHubFileChange(**value["files"][1])
    assert change.raw == PNG
    # A text file keeps the fingerprint its earlier receipts were made with.
    assert GitHubFileChange(path="a.md", content="text").fingerprint() == {
        "path": "a.md",
        "content": "text",
    }
    assert change.fingerprint()["encoding"] == "base64"


@pytest.mark.parametrize(
    "file",
    [
        # A plausible but unusable result: the agent's image did not survive as base64.
        {"path": "public/blog/post.png", "content": "not base64!", "encoding": "base64"},
        {"path": "public/blog/post.png", "content": "aGk=", "encoding": "gzip"},
        {"path": "public/blog/post.png", "content": "aGk=", "encoding": "base64", "mode": "755"},
        {"path": ".github/workflows/deploy.yml", "content": "on: push"},
    ],
)
def test_an_unusable_file_is_refused_before_any_pull_request(file) -> None:
    with pytest.raises(ValueError, match="pull-request file"):
        validate_procedure_pull_request(json.dumps(_manifest([file])).encode(), spec=_pinned())


def test_the_file_guards_sit_far_above_a_post() -> None:
    assert MAX_PROCEDURE_PULL_REQUEST_FILES == PULL_REQUEST_MAX_FILES == 60
    assert MAX_PROCEDURE_PULL_REQUEST_BYTES == PULL_REQUEST_MAX_BYTES == 10_000_000


def test_the_agents_notes_go_into_the_receipt_in_files() -> None:
    pinned = _pinned()
    manifest = _manifest(
        [{"path": "src/app/blog/post/page.tsx", "content": "export default function Post() {}"}],
        notes="Chose the Workspace rules over the day's other stories. Checked at 390 px.",
    )
    value = validate_procedure_pull_request(json.dumps(manifest).encode(), spec=pinned)

    receipt = build_procedure_pull_request_receipt(
        workflow_title="Write today's blog post",
        manifest=value,
        pull_request_url="https://github.com/example/site/pull/9",
        pull_request_number=9,
        pull_request_branch="tin/abc",
    ).decode()

    assert "## Notes from the run" in receipt
    assert "Checked at 390 px." in receipt
    with pytest.raises(ValueError, match="notes"):
        validate_procedure_pull_request(
            json.dumps({**manifest, "notes": "x" * 32_001}).encode(), spec=pinned
        )


@dataclass
class _Grant:
    run_id: object
    provider_key: str
    capabilities: tuple[str, ...]


class _Pool:
    def __init__(self) -> None:
        self.count = 0

    async def fetchval(self, _query, _key):
        self.count += 1
        return self.count


class _Database:
    def __init__(self, grant) -> None:
        self.grant = grant
        self.pool = _Pool()

    async def authorize_run_tool_grant(self, *, token, capability=None):
        if self.grant is None or (capability and capability not in self.grant.capabilities):
            return None
        return self.grant


class _Web:
    """x_web.XWeb's search, as Tin's own X account makes it."""

    def __init__(self, *, fail=None) -> None:
        self.fail = fail
        self.queries: list[tuple[str, int]] = []

    async def search(self, query, max_results):
        self.queries.append((query, max_results))
        if self.fail:
            raise self.fail
        return {"posts": [{"id": "1", "text": "MCP servers are GA"}]}


def _runtime(grant):
    return SimpleNamespace(database=_Database(grant))


def _grant(limit: int = 3) -> _Grant:
    return _Grant(uuid4(), x_search_tools.X_SEARCH_PROVIDER, x_search_tools.capabilities(limit))


def _reader(monkeypatch, web):
    monkeypatch.setattr(x_search_tools.x_web, "reader", lambda settings: web)


async def test_x_search_reads_through_tins_own_account_and_stops_at_the_run_limit(
    monkeypatch,
) -> None:
    web = _Web()
    _reader(monkeypatch, web)
    runtime = _runtime(_grant(limit=2))

    result = await x_search_tools.search(
        runtime, None, token=GRANT, query=" workspace mcp ", max_results=500
    )

    assert result == {
        "query": "workspace mcp",
        "posts": [{"id": "1", "text": "MCP servers are GA"}],
    }
    assert web.queries == [("workspace mcp", 100)]
    await x_search_tools.search(runtime, None, token=GRANT, query="gmail", max_results=10)
    with pytest.raises(x_search_tools.Refused, match="2 X searches"):
        await x_search_tools.search(runtime, None, token=GRANT, query="again", max_results=10)
    assert len(web.queries) == 2


async def test_x_search_refuses_in_a_sentence_the_agent_can_act_on(monkeypatch) -> None:
    other = _Grant(uuid4(), "tin.services", ("service.call",))
    for runtime, web, query in [
        (_runtime(None), _Web(), "gmail"),
        (_runtime(other), _Web(), "gmail"),
        (_runtime(_grant()), None, "gmail"),  # no reader account on this deployment
        (_runtime(_grant()), _Web(), ""),
    ]:
        _reader(monkeypatch, web)
        with pytest.raises(x_search_tools.Refused):
            await x_search_tools.search(runtime, None, token=GRANT, query=query, max_results=10)


@pytest.mark.parametrize(
    "query",
    [
        "list:2125213001850495223",
        "pricing list:123",
        "(lakehouse OR list:9)",
        "LIST : 9",
        "mcp filter:follows",
        "mcp -filter:follows",
        "mcp filter:lists",
        "mcp Filter:Social",
        "mcp filter: trusted",
        "mcp filter:followers_only",
        '"lakehouse"list:9',
        "mcp)list:9",
        "mcp+list:9",
        "mcp~list:9",
        "mcp,list:9",
        "mcp ｌｉｓｔ:9",
        "mcp lists:9",
        "mcp filter:",
        '"list: of tools"',
        "playlist:launch",
    ],
)
async def test_x_search_never_reads_through_the_reader_accounts_own_lists_or_network(
    monkeypatch, query
) -> None:
    """The reader owns every client's private List: one client's run must not search another's."""
    web = _Web()
    _reader(monkeypatch, web)
    with pytest.raises(x_search_tools.Refused, match="list: isn't allowed"):
        await x_search_tools.search(
            _runtime(_grant()), None, token=GRANT, query=query, max_results=10
        )
    assert web.queries == []


@pytest.mark.parametrize(
    "query",
    ["mcp filter:links", "mcp -filter:replies", "a:b list", "lakehouse lang:en"],
)
async def test_ordinary_search_operators_and_words_still_search(monkeypatch, query) -> None:
    web = _Web()
    _reader(monkeypatch, web)
    await x_search_tools.search(_runtime(_grant()), None, token=GRANT, query=query, max_results=10)
    assert web.queries == [(query, 10)]


async def test_the_query_sent_is_the_query_checked(monkeypatch) -> None:
    web = _Web()
    _reader(monkeypatch, web)
    result = await x_search_tools.search(
        _runtime(_grant()), None, token=GRANT, query=" ｍｃｐ servers ", max_results=10
    )
    assert web.queries == [("mcp servers", 10)] and result["query"] == "mcp servers"


@pytest.mark.parametrize(
    "query",
    [
        "mcp \u200blist:9",
        "mcp li\ufe0fst:9",
        "mcp l\u034fist:9",
        "mcp list\u200d:9",
        "mcp \U000e0041list:9",
        "mcp \ue000list:9",
        "mcp \u0378list:9",
        "mcp\x00list:9",
        "\u200b",
    ],
)
async def test_invisible_or_unassigned_characters_are_refused_not_stripped(
    monkeypatch, query
) -> None:
    web = _Web()
    _reader(monkeypatch, web)
    with pytest.raises(x_search_tools.Refused, match="invisible or unassigned"):
        await x_search_tools.search(
            _runtime(_grant()), None, token=GRANT, query=query, max_results=10
        )
    assert web.queries == []


async def test_x_search_says_what_x_refused_and_hides_the_rest(monkeypatch) -> None:
    from tin_lite.x_web import XWebError

    _reader(monkeypatch, _Web(fail=XWebError("refused", "X couldn't run that query")))
    with pytest.raises(x_search_tools.Refused, match="X refused the search: X couldn't"):
        await x_search_tools.search(
            _runtime(_grant()), None, token=GRANT, query="(", max_results=10
        )
    for kind in ("session", "changed", "rate_limited", "unavailable"):
        _reader(monkeypatch, _Web(fail=XWebError(kind, "auth_token expired at 12:00")))
        with pytest.raises(x_search_tools.Refused) as refused:
            await x_search_tools.search(
                _runtime(_grant()), None, token=GRANT, query="mcp", max_results=10
            )
        assert str(refused.value) == "X search is unavailable right now; use the web instead"


# The Slack note after the pull request opens (blog_announce).


def _png(extra: bytes = b"") -> str:
    return base64.b64encode(PNG + extra).decode()


def test_only_usable_screenshots_are_kept_and_none_refuses_the_run() -> None:
    from tin_lite import blog_announce

    manifest = {
        "screenshots": [
            {"name": "1-phone-top.png", "content": _png()},
            {"name": "../etc/passwd.png", "content": _png()},
            {"name": "2-desktop-top.png", "content": "not base64!"},
            {"name": "3-notes.png", "content": base64.b64encode(b"GIF89a").decode()},
            {"name": "4-big.png", "content": _png(b"0" * blog_announce.MAX_SCREENSHOT_BYTES)},
            "nonsense",
        ]
    }

    assert blog_announce.screenshots(manifest) == [("1-phone-top.png", PNG)]
    assert blog_announce.screenshots({}) == []
    assert blog_announce.screenshots({"screenshots": "none"}) == []


def test_the_preview_is_the_hosts_own_link_not_its_dashboard() -> None:
    from tin_lite import blog_announce

    vercel = (
        "[vc]: #abc\n| Name | Status | Preview |\n| site | Ready "
        "([Inspect](https://vercel.com/acme/site/8Hx)) | "
        "[Preview](https://site-git-tin-abc123-acme.vercel.app) |"
    )

    assert (
        blog_announce.preview_url(["LGTM", vercel]) == "https://site-git-tin-abc123-acme.vercel.app"
    )
    assert (
        blog_announce.preview_url(
            ["Deploy preview: https://deploy-preview-9--acme.netlify.app/blog/x."]
        )
        == "https://deploy-preview-9--acme.netlify.app/blog/x"
    )
    assert blog_announce.preview_url(["no link here", ""]) is None


def test_the_note_has_the_title_summary_one_screenshot_and_both_buttons() -> None:
    from tin_lite import blog_announce

    body = blog_announce.message(
        client_name="Acme",
        title="What changes for agents on 1 February",
        summary="Google set a date. Here is what it covers and what to do first.",
        pull_request_url="https://github.com/acme/site/pull/9",
        preview="https://site-git-tin-abc123-acme.vercel.app",
        images=[("1-header.png", "https://tin.example/api/procedure-screenshots/t.png")],
    )
    kinds = [block["type"] for block in body["blocks"]]

    assert kinds == ["header", "section", "image", "actions", "context"]
    assert body["blocks"][0]["text"]["text"] == (
        "Blog ready for review: What changes for agents on 1 February"
    )
    assert body["blocks"][1]["text"]["text"] == (
        "Google set a date. Here is what it covers and what to do first."
    )
    assert body["blocks"][2]["alt_text"] == "1 header"
    buttons = body["blocks"][3]["elements"]
    assert [button["url"] for button in buttons] == [
        "https://github.com/acme/site/pull/9",
        "https://site-git-tin-abc123-acme.vercel.app",
    ]
    assert "Acme" in body["text"]
    assert "Why this subject" not in json.dumps(body)

    plain = blog_announce.message(
        client_name="Acme",
        title="A post",
        summary="",
        pull_request_url="https://github.com/acme/site/pull/9",
        preview=None,
        images=[],
    )
    assert [block["type"] for block in plain["blocks"]] == ["header", "actions", "context"]
    assert len(plain["blocks"][1]["elements"]) == 1


def test_the_note_shows_the_top_of_the_page_and_no_phone_shots() -> None:
    from tin_lite import blog_announce

    base = "https://tin.example/api/procedure-screenshots/"
    names = ["1-phone-top.png", "1-header.png", "2-main-chart.png", "linkedin-card.png"]
    body = blog_announce.message(
        client_name="Acme",
        title="A post",
        summary="A summary.",
        pull_request_url="https://github.com/acme/site/pull/9",
        preview=None,
        images=[(name, base + name) for name in names],
    )
    shown = [block["image_url"] for block in body["blocks"] if block["type"] == "image"]

    # The LinkedIn image is shown only with a LinkedIn draft.
    assert shown == [base + "1-header.png"]


def test_the_summary_is_shown_as_written_and_never_becomes_a_link() -> None:
    from tin_lite import blog_announce

    body = blog_announce.message(
        client_name="Acme",
        title="A post",
        summary="Read <https://evil.example|the official notice> at evil.example today.",
        pull_request_url="https://github.com/acme/site/pull/9",
        preview=None,
        images=[],
    )
    text = body["blocks"][1]["text"]["text"]

    assert "<https://" not in text and "&lt;" in text
    assert "evil.example" not in text  # the dots are broken so Slack links nothing


NOTES_WITH_DRAFT = """We chose this because it broke today.

## Plan

- The reader's question.

## LinkedIn draft

Google just wiped a cybersecurity giant's homepage from search.

Even searches for its own name came up empty.

https://tin.computer/blog/fortinet

image_headline: Google wiped a cybersecurity giant's homepage from search
`image_highlight`: "homepage"

## Where to share

```json share
{"emails": [{"to": "ed@risky.biz", "found_on": "https://risky.biz/contact",
             "subject": "Post for Risky Business News: a takedown", "body": "Hi,"},
            {"to": "pulse@example.com", "found_on": "https://www.example.com/about",
             "subject": "A post you may like", "body": "Hi,"}],
 "x": [],
 "manual": [{"where": "https://news.ycombinator.com/submit", "text": "Show the title",
             "founder": true},
            {"where": "https://forum.example/t/1", "text": "A reply."}]}
```
"""


def test_the_note_carries_the_pitches_the_founders_places_and_the_linkedin_draft() -> None:
    from tin_lite import blog_announce, blog_share

    draft = blog_announce.linkedin_draft(NOTES_WITH_DRAFT)
    assert draft.startswith("Google just wiped") and draft.endswith("tin.computer/blog/fortinet")
    assert "image_" not in draft and "Where to share" not in draft
    assert blog_announce.linkedin_draft("## LinkedIn test\n- Reach: fails") == ""
    assert blog_announce.linkedin_draft(None) == ""

    base = "https://tin.example/api/procedure-screenshots/"
    body = blog_announce.message(
        client_name="Acme",
        title="A post",
        summary="A summary.",
        pull_request_url="https://github.com/acme/site/pull/9",
        preview=None,
        images=[(name, base + name) for name in ("1-header.png", "linkedin-card.png")],
        plan=blog_share.pitches(NOTES_WITH_DRAFT),
        linkedin=draft,
    )
    sections = [
        b["text"]["text"].replace("\u200b", "") for b in body["blocks"] if b["type"] == "section"
    ]
    images = [b["image_url"] for b in body["blocks"] if b["type"] == "image"]

    assert "Risky Business News and example.com once the post is merged and live" in sections[1]
    assert sections[2].startswith("*For the founder:* post on `https://news.ycombinator.com")
    assert "<https://news.ycombinator.com" not in json.dumps(body)  # shown, never linked
    assert "forum.example" not in json.dumps(body)  # Tin's team posts that one
    assert sections[3].startswith("*LinkedIn draft*") and "cybersecurity giant" in sections[3]
    assert images == [base + "1-header.png", base + "linkedin-card.png"]

    merged = blog_announce.pitch_line(blog_share.pitches(NOTES_WITH_DRAFT), published=True)
    assert merged.endswith("once the post is live.")
    assert blog_announce.pitch_line(None, published=True) == ""


def test_only_deploy_bots_can_supply_a_preview_link() -> None:
    from tin_lite.integrations import DEPLOY_PREVIEW_BOTS

    assert "vercel[bot]" in DEPLOY_PREVIEW_BOTS
    assert all(login.endswith("[bot]") for login in DEPLOY_PREVIEW_BOTS)


def test_the_ceiling_follows_what_the_project_can_cover_instead_of_dropping_to_the_default() -> (
    None
):
    from tin_lite.codex_api_pricing import DEFAULT_MAXIMUM, NANOS_PER_DOLLAR, procedure_maximum

    definition = _definition()

    assert procedure_maximum(definition) == 40 * NANOS_PER_DOLLAR
    assert procedure_maximum(definition, room=60 * NANOS_PER_DOLLAR) == 40 * NANOS_PER_DOLLAR
    # A project limited to $25 a run gets $25, not $10: the first real run stopped at $10.
    assert procedure_maximum(definition, room=25 * NANOS_PER_DOLLAR) == 25 * NANOS_PER_DOLLAR
    assert procedure_maximum(definition, room=DEFAULT_MAXIMUM) == DEFAULT_MAXIMUM
    assert procedure_maximum(definition, room=4 * NANOS_PER_DOLLAR) < DEFAULT_MAXIMUM


def test_only_plain_png_files_are_collected_from_the_agents_folder(tmp_path, monkeypatch) -> None:
    import os
    import pwd

    from test_codex_isolation import load_sandbox_module

    helper = load_sandbox_module("sandbox_guard")
    source, target = tmp_path / "home" / "scratch" / "screenshots", tmp_path / "kept"
    source.mkdir(parents=True)
    (source / "1-phone-top.png").write_bytes(PNG + b"phone")
    (source / "2-desktop-top.png").write_bytes(PNG + b"desktop")
    (source / "notes.txt").write_bytes(b"not an image")
    (source / "3-fake.png").write_bytes(b"GIF89a")
    (source / "Bad Name.png").write_bytes(PNG)
    (source / "4-link.png").symlink_to(source / "1-phone-top.png")
    os.link(source / "2-desktop-top.png", source / "5-hard.png")
    monkeypatch.setattr(helper, "SCREENSHOTS_FROM", source)
    monkeypatch.setattr(helper, "SCREENSHOTS_TO", target)
    monkeypatch.setattr(helper, "CONTROLLER", pwd.getpwuid(os.getuid()).pw_name)

    helper.collect_screenshots()

    # The hard-linked pair is left behind with the link, the wrong type and the odd name.
    assert sorted(path.name for path in target.iterdir()) == ["1-phone-top.png"]
    assert (target / "1-phone-top.png").read_bytes() == PNG + b"phone"

    # A folder swapped for a link to somewhere else is refused whole.
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "9-secret.png").write_bytes(PNG + b"not yours")
    linked = tmp_path / "home2" / "scratch"
    linked.mkdir(parents=True)
    (linked / "screenshots").symlink_to(elsewhere)
    monkeypatch.setattr(helper, "SCREENSHOTS_FROM", linked / "screenshots")
    helper.collect_screenshots()
    assert list(target.iterdir()) == []

    monkeypatch.setattr(helper, "SCREENSHOTS_FROM", tmp_path / "missing" / "scratch" / "shots")
    helper.collect_screenshots()
    assert list(target.iterdir()) == []


# Merging without a review (blog_publish).


class _Run:
    def __init__(self, delivery=None):
        self.id = UUID("00000000-0000-4000-8000-0000000000aa")
        self.project_id = UUID("00000000-0000-4000-8000-0000000000bb")
        self.input = {"delivery": delivery} if delivery else {}


def test_only_a_saved_main_delivery_asks_for_a_merge():
    from tin_lite import blog_publish

    assert blog_publish.asked(_Run("main"))
    assert not blog_publish.asked(_Run("pull_request"))
    assert not blog_publish.asked(_Run())
    assert not blog_publish.asked(_Run("Main"))


@pytest.mark.asyncio
async def test_a_run_that_did_not_ask_is_never_merged():
    from tin_lite import blog_publish

    class Untouched:
        def __getattr__(self, name):
            raise AssertionError(name)

    assert (
        await blog_publish.publish(
            database=Untouched(), storage=Untouched(), integrations=Untouched(), run=_Run()
        )
        is None
    )


@pytest.mark.asyncio
async def test_a_post_on_a_protected_page_stays_a_pull_request(monkeypatch):
    from tin_lite import blog_publish, website_change

    async def setting(_pool, *, project_id):
        return {"effective": website_change.protected_paths(["/pricing"])}

    monkeypatch.setattr(website_change, "project_protected_paths", setting)

    class Database:
        pool = None

    class Untouched:
        def __getattr__(self, name):
            raise AssertionError(name)

    result = await blog_publish._decide(
        database=Database(),
        integrations=Untouched(),
        run=_Run("main"),
        manifest={"files": [{"path": "src/app/pricing/page.tsx", "content": "x"}]},
        number=7,
        branch="tin/x",
        sleep=None,
        clock=None,
    )
    assert result["status"] == "left_open" and "/pricing" in result["reason"]


class _BlockedPullRequest:
    """GitHub reporting a pull request as `blocked`, as it does while a review is missing."""

    def __init__(self, *, allowed=True, required=("build", "api"), checks=None):
        self.bypass = {"allowed": allowed, "required": list(required), "rulesets": [11]}
        states = {"build": "success", "api": "success"} if checks is None else checks
        self.checks = [
            {"name": name, "state": state, "preview": False} for name, state in states.items()
        ]
        self.merges = 0

    async def github_required_status_checks(self, **_):
        return {"readable": True, "contexts": self.bypass["required"]}

    async def github_pull_request_merge_state(self, **_):
        return {
            "state": "open",
            "merged": False,
            "mergeable": True,
            "mergeable_state": "blocked",
            "head_sha": "a" * 40,
            "head_ref": "tin/x",
            "base_ref": "main",
            "same_repository": True,
        }

    async def github_merge_bypass(self, **_):
        return self.bypass

    async def github_commit_checks(self, **_):
        return {"readable": True, "checks": self.checks}

    async def github_merge_pull_request(self, **_):
        self.merges += 1
        return {"merged": True, "commit": "b" * 40, "url": "https://github.com/acme/site"}


async def _merge_blocked(github, *, use_bypass=True):
    from tin_lite import content_repository_delivery as delivery

    now = datetime(2026, 12, 23, tzinfo=UTC)
    clock = [now]

    async def sleep(seconds):
        clock[0] += timedelta(seconds=seconds)

    binding = SimpleNamespace(repository="acme/site", default_branch="main")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(delivery, "binding_from", lambda _source: binding)
        return await delivery._merge_when_clean(
            integrations=github,
            run=_Run("main"),
            source={},
            manifest={"title": "A post", "files": []},
            new_paths=(),
            number=7,
            branch="tin/x",
            sleep=sleep,
            clock=lambda: clock[0],
            ready=delivery.REQUIRED_CHECKS_READY,
            record_state=True,
            use_bypass=use_bypass,
        )


@pytest.mark.asyncio
async def test_a_blocked_post_merges_where_the_repository_lets_tin_past_its_review():
    github = _BlockedPullRequest()
    result = await _merge_blocked(github)
    assert result["status"] == "merged" and github.merges == 1
    assert result["mergeable_state"] == "blocked"
    assert result["bypass"] == {"rulesets": [11], "required_checks": ["build", "api"]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("github", "reason"),
    [
        (_BlockedPullRequest(allowed=False), "GitHub needs a review"),
        # The bypass lifts the required checks too, so Tin holds the merge to them.
        (_BlockedPullRequest(checks={"build": "success", "api": "failure"}), "Its api check"),
        (_BlockedPullRequest(checks={"build": "success", "api": "pending"}), "Its api check"),
        (_BlockedPullRequest(checks={"build": "success"}), "Its api check"),
        (_BlockedPullRequest(required=(), checks={"lint": "failure"}), "Its lint check"),
        (_BlockedPullRequest(required=(), checks={}), "No check had reported"),
    ],
)
async def test_a_blocked_post_stays_open_without_a_bypass_or_a_passed_check(github, reason):
    result = await _merge_blocked(github)
    assert result["status"] == "left_open" and github.merges == 0
    assert result["reason"].startswith(reason) or "Nothing builds" in result["reason"]


@pytest.mark.asyncio
async def test_other_merges_never_use_the_bypass():
    github = _BlockedPullRequest()
    result = await _merge_blocked(github, use_bypass=False)
    assert result["status"] == "left_open" and github.merges == 0


def test_the_note_says_whether_the_post_was_merged():
    from tin_lite import blog_announce

    def text(merge):
        body = blog_announce.message(
            client_name="Acme",
            title="A post",
            summary="",
            pull_request_url="https://github.com/acme/site/pull/7",
            preview=None,
            images=[],
            merge=merge,
        )
        return json.dumps(body["blocks"])

    assert "drafted by Tin" in text(None) and "Blog ready for review: A post" in text(None)
    assert "Blog published: A post" in text({"status": "merged"})
    assert "merged by Tin" in text({"status": "merged"})
    left = text({"status": "left_open", "reason": "Its build check failed, so Tin left it open."})
    assert "Not merged." in left and "build check failed" in left


def test_an_azure_static_web_apps_preview_posted_by_github_actions_is_picked_up() -> None:
    from tin_lite import blog_announce
    from tin_lite.integrations import deploy_preview_comments

    azure = (
        "Azure Static Web Apps: Your stage site is ready! Visit it here: "
        "https://purple-desert-0945d8110-39.centralus.7.azurestaticapps.net"
    )
    comments = [
        {"user": {"login": "github-actions[bot]", "type": "Bot"}, "body": "Lint passed."},
        {"user": {"login": "github-actions[bot]", "type": "Bot"}, "body": azure},
        {"user": {"login": "someone", "type": "User"}, "body": "https://evil.azurestaticapps.net"},
        {
            "user": {"login": "other-app[bot]", "type": "Bot"},
            "body": "https://x.azurestaticapps.net",
        },
        {
            "user": {"login": "github-actions[bot]", "type": "Bot"},
            "body": "See https://evil.vercel.app or https://a.azurestaticapps.net.evil.com/x",
        },
    ]
    texts = deploy_preview_comments(comments)
    # Only the Azure link leaves an Actions comment, never its other text or hosts.
    assert texts == ["https://purple-desert-0945d8110-39.centralus.7.azurestaticapps.net"]
    assert (
        blog_announce.preview_url(texts)
        == "https://purple-desert-0945d8110-39.centralus.7.azurestaticapps.net"
    )


def test_a_recovered_post_keeps_the_agents_notes_and_summary():
    from tin_lite.procedures import RECOVERED_MESSAGE, recovered_pull_request_words

    manifest = {"title": "AWS sign-in: offboarding", "notes": "Why today.\n\n## Where to share"}
    assert recovered_pull_request_words(manifest) == (
        "AWS sign-in: offboarding",
        "Why today.\n\n## Where to share",
    )
    manifest["summary"] = "  AWS shipped it.\nTeams  lose sessions. "
    assert recovered_pull_request_words(manifest)[0] == "AWS shipped it. Teams lose sessions."
    assert recovered_pull_request_words({"title": "T", "notes": " "}) == ("T", RECOVERED_MESSAGE)


def test_a_summary_that_only_repeats_the_title_is_left_out():
    from tin_lite import blog_announce

    body = blog_announce.message(
        client_name="ZeroTB",
        title="AWS sign-in: offboarding",
        summary="AWS sign-in: offboarding",
        pull_request_url="https://github.com/o/r/pull/1",
        preview=None,
        images=[],
    )
    sections = [block for block in body["blocks"] if block["type"] == "section"]
    assert all("AWS sign-in" not in block["text"]["text"] for block in sections)
