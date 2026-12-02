"""Daily intelligence briefs: shapes, the link check, the tag taxonomy and Tin's fallbacks."""

from __future__ import annotations

import pytest

from tin_lite import intel_brief as brief
from tin_lite.intel_slack import mrkdwn

ITEM = "https://www.reuters.com/world/talks-resume-2026-11-24/"
LINKS = brief.LinkIndex([ITEM, "https://news.ycombinator.com/item?id=1"])


def story(key, relevance="high", tags=("geopolitics",), sensitive=False):
    return {
        "key": key,
        "title": f"Title of {key}",
        "summary": f"What happened in {key}. More detail follows.",
        "relevance": relevance,
        "tags": list(tags),
        "sensitive": sensitive,
        "items": [{"url": ITEM, "source": "Reuters"}],
    }


STORIES = {
    key: story(key)
    for key in ("talks", "chips", "device", "strike", "fed", "quake", "game", "moon", "extra")
}


def world(lines=5, **extra):
    keys = list(STORIES)[:lines]
    return {
        "schema": brief.WORLD_SCHEMA,
        "headline": "Talks resume as chips slide",
        "groups": [
            {"group": "tech_ai", "items": [{"story": k, "line": f"Line for {k}."} for k in keys]}
        ],
        **extra,
    }


def client(items=3, **extra):
    return {
        "schema": brief.CLIENT_SCHEMA,
        "headline": "Fabric adds Clarity mirroring",
        "items": [
            {"lead": f"Lead {n}", "body": f"Body {n}.", "kind": "competitor"} for n in range(items)
        ],
        "worth_doing": [],
        **extra,
    }


def test_a_world_brief_in_shape_is_kept_with_its_sections_in_order():
    value = world()
    value["groups"].insert(0, {"group": "culture", "items": [value["groups"][0]["items"].pop()]})
    kept, warnings = brief.validate(brief.WORLD_SCHEMA, value, links=LINKS, stories=STORIES)
    assert [g["group"] for g in kept["groups"]] == ["tech_ai", "culture"]
    assert sum(len(g["items"]) for g in kept["groups"]) == 5
    assert warnings == []


@pytest.mark.parametrize("count", [4, 9])
def test_a_world_brief_needs_five_to_eight_stories(count):
    keys = list(STORIES) + ["tenth"]
    stories = {**STORIES, "tenth": story("tenth")}
    value = world()
    value["groups"][0]["items"] = [{"story": k, "line": "A line."} for k in keys[:count]]
    with pytest.raises(brief.BriefError, match="5 to 8"):
        brief.validate(brief.WORLD_SCHEMA, value, links=LINKS, stories=stories)


def test_an_unknown_story_or_field_is_refused_with_a_fix():
    value = world()
    value["groups"][0]["items"][0]["story"] = "never-recorded"
    with pytest.raises(brief.BriefError, match="intel story put"):
        brief.validate(brief.WORLD_SCHEMA, value, links=LINKS, stories=STORIES)
    with pytest.raises(brief.BriefError, match="intel brief schema"):
        brief.validate(brief.WORLD_SCHEMA, world(extra=1), links=LINKS, stories=STORIES)
    with pytest.raises(brief.BriefError, match="240 or fewer"):
        too_long = world()
        too_long["groups"][0]["items"][0]["line"] = "x" * 241
        brief.validate(brief.WORLD_SCHEMA, too_long, links=LINKS, stories=STORIES)


def test_a_client_brief_in_shape_is_kept():
    kept, warnings = brief.validate(brief.CLIENT_SCHEMA, client(), links=LINKS)
    assert kept["items"][0] == {
        "lead": "Lead 0",
        "body": "Body 0.",
        "kind": "competitor",
        "verify": False,
    }
    assert kept["worth_doing"] == []
    assert warnings == []


def test_worth_doing_is_empty_and_suggestions_are_dropped_with_a_sentence():
    """The schema text and the validator agree with the client prompt: suggestions belong in
    report.md section 5, never silently in a field nothing renders."""
    text = brief.schema_text(brief.CLIENT_SCHEMA)
    assert '"worth_doing": []' in text and "report.md section 5" in text
    assert "worth-doing suggestions" not in text
    value = client(worth_doing=[{"text": "Refresh the Fabric comparison page."}])
    kept, warnings = brief.validate(brief.CLIENT_SCHEMA, value, links=LINKS)
    assert kept["worth_doing"] == []
    assert any("report.md section 5" in w for w in warnings)


@pytest.mark.parametrize(
    "body",
    [
        "Worth refreshing our Workday Prism comparison page with the new pricing.",
        "Worth keeping our Snowflake comparison page sharp.",
        "We should answer the thread before a rival does.",
        "Consider adding a page on on-demand billing.",
    ],
)
def test_a_client_item_that_reads_as_a_suggestion_is_kept_with_a_warning(body):
    """Staging 2026-11-25: suggestions reached Databasin's brief through item bodies."""
    value = client()
    value["items"][1]["body"] = body
    kept, warnings = brief.validate(brief.CLIENT_SCHEMA, value, links=LINKS)
    assert kept["items"][1]["body"] == body
    assert [w for w in warnings if "reads as a suggestion" in w] == [
        "item 2 reads as a suggestion: a brief item says what happened and why it matters to "
        "the client, nothing to do. Move the suggestion to report.md section 5 and send the "
        "brief again."
    ]


def test_a_development_and_why_it_matters_raises_no_suggestion_warning():
    value = client()
    value["items"][0]["body"] = (
        "Workday cut Prism's entry price, which removes the cost objection buyers raised "
        "against it; it is worth knowing before renewals."
    )
    value["items"][1]["body"] = "Analysts say they could not join HR data without a pipeline."
    _kept, warnings = brief.validate(brief.CLIENT_SCHEMA, value, links=LINKS)
    assert warnings == []
    # Tin's own fallback brief, from story summaries, raises none either.
    fallback = brief.fallback_client_brief([story("talks"), story("chips", relevance="medium")])
    fallback["items"].append(dict(fallback["items"][0]))
    _kept, warnings = brief.validate(brief.CLIENT_SCHEMA, fallback, links=LINKS)
    assert warnings == []


@pytest.mark.parametrize("count", [0, 6])
def test_a_client_brief_holds_one_to_five_items(count):
    with pytest.raises(brief.BriefError, match="1 to 5"):
        brief.validate(brief.CLIENT_SCHEMA, client(count), links=LINKS)


def test_a_thin_day_brief_may_hold_one_item():
    """Review 2026-11-27: "three to five" filled slots with 1-point Reddit posts on quiet days."""
    kept, _warnings = brief.validate(brief.CLIENT_SCHEMA, client(1), links=LINKS)
    assert len(kept["items"]) == 1


def test_limits_count_visible_text_not_link_urls():
    """Prod 2026-11-26: a 308-character Google News URL pushed a 446-character body over the
    limit (450 then, 300 since 2026-12-01)."""
    long_url = "https://news.google.com/rss/articles/" + "C" * 280
    links = brief.LinkIndex([long_url])
    value = client(1)
    value["items"][0]["body"] = "x" * 270 + f" [per Reuters]({long_url})."
    kept, _warnings = brief.validate(brief.CLIENT_SCHEMA, value, links=links)
    assert long_url in kept["items"][0]["body"]
    value["items"][0]["body"] = "x" * 310
    with pytest.raises(brief.BriefError, match="310 characters of visible text.*cut about 10"):
        brief.validate(brief.CLIENT_SCHEMA, value, links=links)
    line = world()
    line["groups"][0]["items"][0]["line"] = "y" * 230 + f" [Reuters]({long_url})"
    brief.validate(brief.WORLD_SCHEMA, line, links=links, stories=STORIES)


def test_a_long_sentence_in_a_body_is_a_warning_not_a_refusal():
    """Emre 2026-12-01: short sentences, one fact each, about 15 words or fewer."""
    value = client(2)
    value["items"][0]["body"] = (
        "Microsoft split OneLake compute billing from capacities. F0 workloads run at 1x to 3x "
        "pay-as-you-go rates. Our Fabric comparison and pricing pages now carry dated capacity "
        "assumptions."
    )
    value["items"][1]["body"] = (
        "Microsoft published new OneLake on-demand billing rules and F0 pricing that change how "
        "buyers compare Fabric capacity costs with the warehouses they already run today."
    )
    kept, warnings = brief.validate(brief.CLIENT_SCHEMA, value, links=LINKS)
    assert len(kept["items"]) == 2
    assert [w for w in warnings if "words" in w] == [
        "item 2 body has 1 sentence(s) over 20 words; split them so each sentence holds one "
        "fact in about 15 words."
    ]


def test_every_problem_comes_back_in_one_refusal():
    """Plausible but unusable: two bodies too long, an unknown kind and a missing story, all
    named at once so the analyst fixes them in one more turn, not four."""
    value = client(3)
    value["items"][0]["body"] = "a" * 512
    value["items"][1]["kind"] = "rumour"
    value["items"][2]["body"] = "b" * 472
    value["items"][2]["story"] = "no-such-story"
    with pytest.raises(brief.BriefError) as refused:
        brief.validate(brief.CLIENT_SCHEMA, value, links=LINKS, stories=STORIES)
    said = str(refused.value)
    assert said.startswith("The brief needs 4 fixes")
    for part in ("item 1 body` is 512", "item 2: `kind`", "item 3 body` is 472", "no-such-story"):
        assert part in said
    bad_world = world()
    bad_world["headline"] = "h" * 230
    bad_world["groups"][0]["items"][1]["line"] = "l" * 300
    with pytest.raises(brief.BriefError, match="2 fixes.*headline.*tech_ai item 2 line"):
        brief.validate(brief.WORLD_SCHEMA, bad_world, links=LINKS, stories=STORIES)


def test_verify_without_a_note_warns():
    value = client()
    value["items"][0]["verify"] = True
    _kept, warnings = brief.validate(brief.CLIENT_SCHEMA, value, links=LINKS)
    assert any("verify_note" in w for w in warnings)


def test_links_to_items_stay_and_others_lose_their_url_with_a_warning():
    text = f"[Reuters reports]({ITEM}) and [a rumour](https://evil.example/x) and [old](http://{ITEM[8:]})"
    kept, warnings = brief.check_links(text, LINKS, where="item 1")
    assert kept == f"[Reuters reports]({ITEM}) and a rumour and old"
    assert len(warnings) == 2
    # www and tracking parameters don't matter: canonical URLs compare.
    kept, warnings = brief.check_links(
        "[same](https://reuters.com/world/talks-resume-2026-11-24?utm_source=x)", LINKS, where="x"
    )
    assert warnings == [] and kept.startswith("[same](")


@pytest.mark.parametrize(
    "text",
    [
        "see (https://x.example) now",
        "xhttps://x.example here",
        "go to evil.example/path please",
        "plain https://x.example/a end",
    ],
)
def test_no_unchecked_url_survives_in_brief_text(text):
    kept, warnings = brief.check_links(text, LINKS, where="item 1")
    assert "x.example" not in kept and "evil.example" not in kept
    assert warnings and "bare URL" in warnings[0]
    rendered = mrkdwn(kept)
    assert "://" not in rendered and "<http" not in rendered


def test_slack_never_auto_links_domain_shaped_text():
    rendered = mrkdwn("visit evil.example today, or ftp://x")
    assert "evil.example" not in rendered
    assert "evil.​example" in rendered
    assert "://" not in rendered
    assert mrkdwn(f"[Reuters]({ITEM})") == f"<{ITEM}|Reuters>"


def test_text_is_escaped_for_slack():
    assert mrkdwn("a < b & c > d") == "a &lt; b &amp; c &gt; d"


def test_tags_outside_the_taxonomy_are_dropped():
    kept, dropped = brief.clean_tags("world", ["AI", "competitor", "ai", "sports", "made-up"])
    assert kept == ["ai", "sports"]
    assert dropped == ["competitor", "made-up"]
    kept, _ = brief.clean_tags("client", ["competitor", "pricing"])
    assert kept == ["competitor", "pricing"]


def test_fallback_world_brief_uses_high_stories_in_their_sections():
    stories = [
        story("talks", tags=["conflict"], sensitive=True),
        story("chips", tags=["ai", "markets"]),
        story("cup", tags=["sports"]),
        story("noise", relevance="low"),
    ]
    made = brief.fallback_world_brief(stories)
    groups = {g["group"]: [i["story"] for i in g["items"]] for g in made["groups"]}
    assert groups == {"world": ["talks"], "tech_ai": ["chips"], "culture": ["cup"]}
    assert all(len(i["line"]) <= 240 for g in made["groups"] for i in g["items"])
    # The renderer adds the title and says Tin wrote it; the brief repeats neither.
    assert [g["group"] for g in made["groups"]] == ["tech_ai", "culture", "world"]
    talks = made["groups"][-1]["items"][0]
    assert talks["line"] == "What happened in talks." and "note" not in made
    assert brief.fallback_world_brief([story("x", relevance="low")]) is None


def test_world_politics_comes_last_and_holds_at_most_two_lines():
    """Tech, business and entertainment lead; a third world line is dropped with a sentence
    the judge can act on, and the 5 to 8 count is checked on what is kept."""
    value = {
        "schema": brief.WORLD_SCHEMA,
        "headline": "A day",
        "groups": [
            {
                "group": "world",
                "items": [{"story": k, "line": "A line."} for k in list(STORIES)[:3]],
            },
            {"group": "culture", "items": [{"story": "game", "line": "A line."}]},
            {"group": "business", "items": [{"story": "fed", "line": "A line."}]},
            {"group": "tech_ai", "items": [{"story": "moon", "line": "A line."}]},
            {"group": "science_health", "items": [{"story": "extra", "line": "A line."}]},
        ],
    }
    kept, warnings = brief.validate(brief.WORLD_SCHEMA, value, links=LINKS, stories=STORIES)
    order = [g["group"] for g in kept["groups"]]
    assert order == ["tech_ai", "business", "culture", "science_health", "world"]
    assert [i["story"] for i in kept["groups"][-1]["items"]] == ["talks", "chips"]
    assert any("at most 2" in w and "device" in w for w in warnings)
    # Dropping the third world line below five stories asks for other stories instead.
    value["groups"] = value["groups"][:3]
    with pytest.raises(brief.BriefError, match="at most 2 of them in the world section"):
        brief.validate(brief.WORLD_SCHEMA, value, links=LINKS, stories=STORIES)


def test_the_fallback_brief_takes_at_most_two_world_stories():
    stories = [story(k, tags=["geopolitics"]) for k in ("a1", "a2", "a3", "a4")]
    stories += [story("chip", tags=["ai"]), story("deal", tags=["m-and-a"])]
    made = brief.fallback_world_brief(stories)
    groups = {g["group"]: [i["story"] for i in g["items"]] for g in made["groups"]}
    assert len(groups["world"]) == 2 and groups["tech_ai"] == ["chip"]
    assert groups["business"] == ["deal"]


def test_fallback_client_brief_picks_kinds_from_tags():
    made = brief.fallback_client_brief(
        [story("fabric", tags=["competitor"]), story("hipaa", relevance="medium", tags=["policy"])]
    )
    assert [(i["story"], i["kind"]) for i in made["items"]] == [
        ("fabric", "competitor"),
        ("hipaa", "regulation"),
    ]
    assert "note" not in made
    assert brief.fallback_client_brief([]) is None


def test_an_unusable_model_brief_is_refused_and_the_fallback_still_posts():
    """A plausible but unusable judge result: an empty brief, and links outside the day."""
    with pytest.raises(brief.BriefError):
        brief.validate(brief.WORLD_SCHEMA, {}, links=LINKS, stories=STORIES)
    outside = world()
    outside["groups"][0]["items"][0]["line"] = "[Big news](https://not-in-the-day.example/a)."
    kept, warnings = brief.validate(brief.WORLD_SCHEMA, outside, links=LINKS, stories=STORIES)
    assert kept["groups"][0]["items"][0]["line"] == "Big news."
    assert warnings
    assert brief.fallback_world_brief(list(STORIES.values())) is not None


def test_a_brief_about_tins_plumbing_or_a_guessed_cause_warns():
    """Staging 2026-11-27, the analyst's own note: "Holiday volume was light (282 items across
    65 sources) and Tin's private X List was skipped because X is not connected on Tin's
    host". Kept, with a warning that sends it to the report's Source notes."""
    value = client(1)
    value["note"] = (
        "Holiday volume was light (282 items across 65 sources) and Tin's private X List was "
        "skipped because X is not connected on Tin's host."
    )
    _kept, warnings = brief.validate(brief.CLIENT_SCHEMA, value, links=LINKS)
    assert any(w.startswith("note talks about Tin or the day's sources") for w in warnings)
    value = client(1)
    value["items"][0]["body"] = "Rival cut list prices 20%, which undercuts our pricing page."
    _kept, warnings = brief.validate(brief.CLIENT_SCHEMA, value, links=LINKS)
    assert not any("talks about Tin" in w for w in warnings)
