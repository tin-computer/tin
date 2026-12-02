"""The client's brief in Slack: Block Kit from the checked brief, outlets from the stories."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from tin_lite import intel_daily_slack as slack
from tin_lite.intel_slack import MAX_BLOCKS

GOLDEN = Path(__file__).parent / "fixtures" / "intel_client" / "slack-golden.json"
GN = "https://news.google.com/rss/articles/CBMiAAAexampleArticleOne0001"
DAY = date(2026, 11, 24)

BRIEF = {
    "schema": "intel-brief/1",
    "headline": "Fabric got cheaper to start, and <analysts> keep asking for HR data",
    "items": [
        {
            "lead": "Fabric got cheaper to start",
            "body": "Microsoft added on-demand billing, [per its announcement]"
            "(https://blog.fabric.example/on-demand). That weakens a point on our "
            "`Fabric comparison` page.",
            "kind": "competitor",
            "verify": False,
            "story": "fabric-on-demand",
        },
        {
            "lead": "A model vendor's beta may exclude regulated accounts",
            "body": "Only [one secondary report](" + GN + ") says so; see vendor.example/docs too.",
            "kind": "platform",
            "verify": True,
            "verify_note": "One secondary report; check the vendor's docs.",
            "story": "vendor-beta",
        },
        {
            "lead": "Analysts want HR data next to clinical data",
            "body": "Two threads asked how to join them without a custom pipeline.",
            "kind": "buyer",
            "verify": False,
            "story": "hr-data",
        },
    ],
    "worth_doing": [{"text": "Refresh the Fabric comparison page."}],
    "note": "Quiet day on Reddit.",
}
STORIES = {
    "fabric-on-demand": {
        "key": "fabric-on-demand",
        "items": [
            {"url": "https://blog.fabric.example/on-demand", "source": "Microsoft Fabric blog"},
            {"url": "https://x.com/someone/status/1", "source": "@someone"},
            {"url": "https://news.example/fabric", "source": "Tech Daily"},
        ],
    },
    "vendor-beta": {"key": "vendor-beta", "items": [{"url": GN, "source": "Crypto Daily"}]},
    "hr-data": {
        "key": "hr-data",
        "items": [
            {"url": "https://www.reddit.com/r/healthIT/comments/p1/x/", "source": "r/healthIT"},
            {"url": "https://www.reddit.com/r/healthIT/comments/p2/y/", "source": "r/healthIT"},
            {"url": "https://example.com/world", "source": "World stories"},
        ],
    },
}
LINKS = {GN: "https://cryptodaily.example/beta"}


def message():
    return slack.client_message(
        BRIEF,
        STORIES,
        client_name="Acme Data",
        day=DAY,
        report_url="https://app.example/document/r1?project=p1",
        sources_url="https://app.example/file?project=p1&path=intel%2Freports%2Fsources.json",
        links=LINKS,
        extra_notes=["World stories unavailable today"],
    )


def test_block_kit_golden():
    assert message() == json.loads(GOLDEN.read_text())


def test_the_message_drops_worth_doing_and_keeps_within_slack_limits():
    body = message()
    text = json.dumps(body)
    assert "Refresh the Fabric comparison page" not in text
    assert "Worth doing" not in text
    assert len(body["blocks"]) <= MAX_BLOCKS
    for block in body["blocks"]:
        if block["type"] == "section":
            assert len(block["text"]["text"]) <= 3000
    assert len(body["text"]) <= 300


def test_the_message_opens_on_the_headline_with_no_header_or_counts():
    """Emre 2026-12-01: the header ("Databasin · Tuesday 1 December") and the counts line
    ("594 items from 300 sources · 5 developments · ...") are gone; the bold headline stays."""
    blocks = message()["blocks"]
    assert blocks[0] == {
        "type": "section",
        "text": {
            "type": "mrkdwn",
            "text": "*Fabric got cheaper to start, and &lt;analysts&gt; keep asking for HR data*",
        },
    }
    assert blocks[1] == {"type": "divider"}
    assert all(b["type"] != "header" for b in blocks)
    text = json.dumps(blocks)
    assert "822" not in text and "214 sources" not in text and "developments" not in text


def test_an_item_that_links_its_sources_carries_no_outlet_line():
    """Emre 2026-12-01: "Microsoft Fabric blog" under an item that already links it inline is
    redundant. An item whose body links nothing (Tin's fallback brief) keeps its outlets."""
    blocks = message()["blocks"]
    text = json.dumps(blocks)
    assert "<https://blog.fabric.example/on-demand|per its announcement>" in text
    assert "Microsoft Fabric blog" not in text and "@someone" not in text
    assert "<https://cryptodaily.example/beta|one secondary report>" in text
    assert "Crypto Daily" not in text
    assert GN not in text
    hr = blocks.index(next(b for b in blocks if "HR data next to" in json.dumps(b)))
    outlets = blocks[hr + 1]["elements"][0]["text"]
    assert outlets.count("|r/healthIT>") == 1  # an outlet is named once
    assert "Tin's world feed" in outlets


def test_no_verify_line_escaping_and_no_auto_links_or_code():
    sections = [b["text"]["text"] for b in message()["blocks"] if b["type"] == "section"]
    contexts = [b["elements"][0]["text"] for b in message()["blocks"] if b["type"] == "context"]
    assert not any("To verify" in c for c in contexts)  # the judge always sends verify false
    assert "&lt;analysts&gt;" in sections[0]
    joined = "\n".join(sections)
    assert "`" not in joined  # pages read as words, never code
    assert "vendor.example/docs" not in joined  # a bare domain can't become a link
    assert any(c.startswith("World stories unavailable today") for c in contexts)


def test_brief_markdown_mirrors_the_message():
    text = slack.brief_markdown(
        BRIEF,
        STORIES,
        client_name="Acme Data",
        day=DAY,
        items=822,
        sources=214,
        links=LINKS,
        extra_notes=["World stories unavailable today"],
    )
    assert text.startswith("# Acme Data market brief, Tuesday 24 November")
    assert "## ⚔️ Fabric got cheaper to start" in text
    assert "[one secondary report](https://cryptodaily.example/beta)" in text
    assert "To verify: One secondary report" in text
    assert "Sources: [Microsoft Fabric blog](https://blog.fabric.example/on-demand)" in text
    assert "Refresh the Fabric comparison page" not in text


def test_the_links_to_unwrap_are_the_ones_the_brief_shows():
    from tin_lite.intel_brief import CLIENT_SCHEMA, brief_links
    from tin_lite.intel_fetch.gnews import is_article

    assert [u for u in brief_links(CLIENT_SCHEMA, BRIEF, STORIES) if is_article(u)] == [GN]


def test_a_missing_source_is_never_a_line_of_the_brief():
    """Ege 2026-11-27: a staging brief said "X List not read: X isn't connected on Tin's host
    project". Gaps go to sources.json and the report's Source notes, never the brief."""
    from tin_lite.intel_fetch import x_list

    for reason in x_list.REASONS:
        lost = {"source_status": [{**x_list.not_saved(), "reason": reason}]}
        assert slack.notes(lost, brief_source="judge", world_status="missing") == []


def test_x_reasons_are_plain_words_without_tins_plumbing():
    """The reason text reaches the analyst's `intel status` and the client's sources.json."""
    from tin_lite.intel_fetch import x_list

    for reason, text in x_list.REASONS.items():
        lowered = text.lower()
        for internal in ("host project", "connect", "operator", "tin-lite", "pinned", "tin's"):
            assert internal not in lowered, (reason, text)


def test_tins_own_brief_says_so_once():
    """The fallback carries no note; notes() is the one place that says Tin wrote it."""
    from tin_lite.intel_brief import fallback_client_brief

    stories = {
        "fabric": {
            "key": "fabric",
            "title": "Fabric adds mirroring",
            "summary": "Fabric adds mirroring. More.",
            "relevance": "high",
            "tags": ["competitor"],
            "items": [{"url": "https://www.reuters.com/a", "source": "Reuters"}],
        }
    }
    made = fallback_client_brief(list(stories.values()))
    extra = slack.notes({}, brief_source="fallback", world_status="ready")
    kwargs = {"client_name": "Acme", "day": DAY, "items": 10, "sources": 2}
    markdown = slack.brief_markdown(made, stories, extra_notes=extra, **kwargs)
    assert markdown.count("from the day's top stories") == 1
    del kwargs["items"], kwargs["sources"]
    body = slack.client_message(
        made, stories, report_url=None, sources_url=None, extra_notes=extra, **kwargs
    )
    text = json.dumps(body)
    assert text.count("from the day's top stories") == 1
    assert "<https://www.reuters.com/a|Reuters>" in text  # a link-free body keeps its outlet
