"""content.blog_post's check script (skills/blog-check/check.py): the slop list's patterns
match what they should and nothing else, and the post's other outputs are held to their
lengths and shapes. The script never fails a run; it reports, and the agent fixes."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SKILL = (
    Path(__file__).resolve().parents[1]
    / "codex_procedures"
    / "content.blog_post"
    / "skills"
    / "blog-check"
)


def _load():
    folder = str(SKILL)  # the script imports voice.py from its own folder
    if folder not in sys.path:
        sys.path.insert(0, folder)
    spec = importlib.util.spec_from_file_location("blog_check", SKILL / "check.py")
    module = importlib.util.module_from_spec(spec)
    writes, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = writes
    return module


check = _load()
voice = check.voice
PATTERNS = {entry["name"]: rx for entry, rx in check.PATTERNS}

# Each pattern's examples: (must match, must not match).
EX = {
    "em_dash": (["It's free — no card.", "fast—and cheap"], ["It's free, no card.", "2020-2024"]),
    "dash_substitute": (
        ["It's free -- no card required.", "It's free – no card."],
        ["2020–2024", "run --dry-run now", "| --- |"],
    ),
    "emoji": (["We just launched \U0001f680", "Done ✅"], ["Done.", "Price: $20 → $30"]),
    "exclamation": (
        ["We just launched!", "Great work! Thanks."],
        ["![logo](logo.png)", "if a != b"],
    ),
    "curly_quotes": (["He said “it works.”", "It’s live."], ['He said "it works."', "It's live."]),
    "caps_alarm": (
        [
            "IMPORTANT: keep it short.",
            "**WARNING:** do not ship",
            "Copy rules. NEVER: use em dashes",
        ],
        ["Important: keep it short.", "Use the API NOTE field."],
    ),
    "x_comma_not_y": (
        [
            "Engineers, not account managers.",
            "We build systems, not playbooks.",
            "Founders and engineers run your growth, not account managers.",
        ],
        [
            "Some users, not least the admins, liked it.",
            "We have three clients, not counting pilots.",
            "Whether or not you like it, it ships.",
            "It works on desktop, not only on mobile.",
        ],
    ),
    "x_not_y_headline": (
        ["## Systems not playbooks", "Results not promises."],
        ["Do not edit", "Why not both?", "## Growth engineers for your team", "Whether or not"],
    ),
    "not_y_fragment": (
        ["We build systems. Not playbooks.", "Not a tool. A team."],
        ["Not all teams need this.", "Not sure which plan fits? Ask us.", "It is not a tool."],
    ),
    "not_just_x_but_y": (
        [
            "It's not just a tool, it's a team.",
            "Not only fast but also cheap.",
            "This is not merely a report but a plan.",
        ],
        ["Not just yet.", "She's not only the founder.", "It was not simply the price."],
    ),
    "dont_just": (
        ["We don't just write posts, we build systems.", "It doesn't just rank pages."],
        ["We just shipped it.", "Don't just copy it."],
    ),
    "not_about_x_about_y": (
        ["It's not about traffic, it's about buyers.", "This isn't about tools. It's about focus."],
        ["It's not about the price.", "The post is about growth; it's about time."],
    ),
    "isnt_x_its_y": (
        ["Tin isn't a tool. It's a team.", "This is not a project, it's a partnership."],
        ["It isn't working; restart the server.", "This isn't the first time it's a problem."],
    ),
    "not_because_because": (
        ["Not because it's cheap. Because it works.", "not because we are cheap. because we ship."],
        ["Not because it was cheap, we bought it.", "Because it works, we use it."],
    ),
    "instead_of_rather_than": (
        ["Buyers find you instead of you chasing them.", "We fix pages rather than write reports."],
        ["Use pnpm instead.", "We fix pages and write reports."],
    ),
    "no_x_no_y_just_z": (
        ["No contracts. No setup fees. Just results.", "No code, no hassle, just results."],
        ["No contracts. No setup fees.", "There is no tool and no setup."],
    ),
    "stacked_no": (
        [
            "No marketer to hire, no tool to learn, about two hours a week.",
            "No contracts. No setup fees.",
        ],
        ["There is no tool and no setup.", "No. We don't."],
    ),
    "teaser_question": (
        [
            "The result? Faster pages.",
            "And the best part? It's free.",
            "It ships today. The catch? There isn't one.",
        ],
        ["What was the result?", "Did you see the result? Great."],
    ),
    "bare_question_answer": (
        [
            "Why? Because buyers search first.",
            "Sound familiar? Most founders feel this.",
            "Why does this matter? Buyers search first.",
        ],
        ["Why does the build fail on Linux?", "How?", "We asked why? and moved on."],
    ),
    "question_then_answer": (
        ["Is SEO dead? Not really.", "Can a founder do this alone? Absolutely."],
        ["Is SEO dead in 2026?", "Is SEO dead? Search traffic grew 12% last year."],
    ),
    "colon_reveal": (
        [
            "Here's the thing: buyers search first.",
            "The secret: consistency.",
            "In one word: focus.",
        ],
        ["Key: value", "Here are the steps: one, two.", "Note: see below."],
    ),
    "imagine_a_world": (
        [
            "Imagine a world where buyers come to you.",
            "Picture this: a full calendar.",
            "What if your site sold for you?",
        ],
        ["We imagine the page in two columns.", "What if the API returns 500?"],
    ),
    "thats_where_x_comes_in": (
        ["That's where Tin comes in.", "This is where our team comes in."],
        ["That's where we met.", "Tin comes in two plans."],
    ),
    "has_a_name": (
        ["This has a name: the pilot trap.", "There's a name for this."],
        ["The file has a name field.", "Give it a name."],
    ),
    "staccato_triad": (
        ["Plan. Build. Grow.", "No fluff. No agencies. Just results."],
        ["We plan the work. Then we build it.", "Plan the work carefully. Build what lasts."],
    ),
    "short_sentence_run": (
        ["It works. It ships. It scales. It sells.", "Fast. Simple. Done. Shipped."],
        [
            "It works. It ships. And it keeps working after launch day.",
            "Plan the work. Ship the page. Then measure what changed over the next month.",
        ],
    ),
    "comparative_triad": (
        ["Faster, smarter, and more efficient.", "faster, cheaper and better"],
        ["Faster pages and better copy.", "We ship faster, and cheaper."],
    ),
    "triad_list": (
        ["We help you plan, build, and grow.", "We plan, build and grow."],
        [
            "It covers search, LinkedIn and podcasts.",
            "We run podcasts, events and webinars for you.",
            "Pages 1, 2, and 3.",
        ],
    ),
    "one_x_one_y": (
        ["One platform. Every channel.", "One call. Zero setup."],
        ["One platform covers every channel.", "One. Two. Three."],
    ),
    "stop_start": (
        ["Stop guessing. Start growing.", "Stop chasing leads and start closing them."],
        ["Stop the server and start it again.", "Start growing today."],
    ),
    "false_range": (
        [
            "Used by everyone from solo founders to Fortune 500 teams.",
            "From SEO to ads, from email to events, we run it.",
        ],
        ["Revenue grew from $4k to $146k.", "We moved from London to Berlin."],
    ),
    "from_x_to_y_headline": (
        ["## From first call to first customer", "From idea to launch"],
        ["## Growth plan", "From 4 to 146 customers"],
    ),
    "whether_youre": (
        [
            "Whether you're a solo founder or a growing team, we can help.",
            "Whether you are just starting or scaling, it works.",
        ],
        ["Whether you go ahead is up to you.", "whether or not you're ready"],
    ),
    "stacked_promo_adjectives": (
        [
            "A powerful, intuitive platform.",
            "seamless and secure payments",
            "robust scalable infrastructure",
        ],
        ["A simple form.", "simple and fast", "a fast and cheap fix"],
    ),
    "adjective_triad": (
        ["Simple, fast and secure.", "flexible, reliable, and affordable"],
        ["Simple and fast.", "red, green and blue"],
    ),
    "that_actually_works": (
        ["Marketing that actually works.", "Content which actually converts."],
        ["Check which pages actually rank.", "It actually works."],
    ),
    "nx_imperative": (
        ["10x your pipeline in 90 days.", "Built for 10xers."],
        ["Revenue grew 28 times.", "a 2x4 board"],
    ),
    "nx_multiplier": (
        ["Ship pages 5x faster.", "3x more leads"],
        ["Revenue grew 28 times.", "We use 2x4 boards."],
    ),
    "power_of": (
        ["Unlock the power of AI search.", "Harness the full potential of your data."],
        ["The power of a good brief is focus.", "Unlock your account."],
    ),
    "next_level": (
        ["Take your growth to the next level.", "next-level copy"],
        ["Move to the next step.", "the level of detail"],
    ),
    "in_todays_world": (
        [
            "In today's fast-paced digital world, founders need leads.",
            "in today's competitive market",
        ],
        ["In today's call we agreed on the plan.", "Today the market moved."],
    ),
    "the_art_of_headline": (
        ["## The art of outbound", "The Future of Growth"],
        ["## Outbound", "The art team meets Monday."],
    ),
    "real_intensifier": (
        ["That's a real milestone for the team.", "a real game-changer"],
        ["Real users signed up.", "a real person reviews it"],
    ),
    "excited_to_announce": (
        ["We're thrilled to announce our new agency.", "I am humbled to share this."],
        ["We announced it today.", "We are excited about it."],
    ),
    "x_is_real": (
        ["The struggle is real.", "the hype is so real"],
        ["The data is real.", "Is the risk real?"],
    ),
    "full_stop_emphasis": (
        ["We review every page. Full stop.", "No exceptions. Period."],
        ["The full stop goes inside quotes.", "A trial period. Then billing."],
    ),
    "plays_a_role": (
        ["Search plays a crucial role in B2B buying.", "It played a key part."],
        ["She plays a role in the film.", "Search matters in B2B buying."],
    ),
    "serves_as": (
        ["The dashboard serves as a central hub.", "It stands as a reminder."],
        ["The dashboard is a central hub.", "He served the team as a coach."],
    ),
    "acts_as": (
        ["The page acts as a hub for the cluster.", "It functions as a filter."],
        ["The page is a hub.", "It acts fast."],
    ),
    "participle_tail": (
        [
            "The app works offline, highlighting our focus on reliability.",
            "Sales rose 20%, underscoring demand.",
        ],
        ["Highlighting is a feature.", "We are highlighting pages."],
    ),
    "participle_tail_soft": (
        [
            "We fixed the sitemap, ensuring long-term growth.",
            "We ship daily, allowing faster tests.",
        ],
        ["Ensure Google can crawl it.", "We ship daily."],
    ),
    "worth_noting": (
        [
            "It's worth noting that results vary.",
            "One honest caveat: the first month is slow.",
            "Disclaimer: results vary.",
        ],
        ["Results vary by plan.", "The worth of a lead is its margin."],
    ),
    "performed_candor": (
        [
            "To be honest, the first month is slow.",
            "Let me be clear about scope.",
            "The honest answer is no.",
        ],
        ["We are honest about scope.", "Clear scope helps."],
    ),
    "hedge_stack": (
        ["This could potentially help.", "It could be argued that SEO is slow."],
        ["This could help.", "Potential buyers search first."],
    ),
    "fact_check_flag": (
        ["Facts to confirm: 500K+ users.", "Check before you publish.", "This needs verification."],
        ["Search Console verified the domain.", "We check the sitemap weekly."],
    ),
    "vague_attribution": (
        [
            "Studies show that buyers research online.",
            "Experts agree it works.",
            "It is widely believed that SEO is dead.",
        ],
        ["A 2025 Gartner study shows buyers research online.", "Our study shows 40% growth."],
    ),
    "question_heading": (
        ["## How we find what works", "### Why choose us?", "**What you get**"],
        ["## Growth engineers for your team", "Is this ready?", "# FAQ"],
    ),
    "how_we_title": (
        ["9. How it starts", "How we work", "Why we started"],
        [
            "How we work is up to you.",
            "We know how we work.",
            "What they should believe when they leave:",
        ],
    ),
    "your_heading": (
        ["## Your growth plan", "**Your next steps**"],
        ["## Growth plan", "Your plan is ready."],
    ),
    "empty_heading": (
        [
            "## Across twenty-five recent preprints",
            "## One paper up close",
            "## Behind the jump on arXiv",
            "## The bigger picture",
        ],
        [
            "## Six of 25 jars could be traced",
            "## The jar with no code",
            "Across twenty-five jars, six had a code.",
            "## Behind the counter at the honey shop",
        ],
    ),
    "title_case_heading": (
        ["## How To Get Started With Your Account", "# Our Proven Growth Process"],
        ["## How to get started", "## Site authority"],
    ),
    "eyebrow_term": (
        ["Eyebrow: OUR PROCESS", "Add a kicker above the heading."],
        ["Add a label under the heading.", "Never use eyebrows.", "no eyebrows, no kickers"],
    ),
    "eyebrow_label": (
        ["OUR PROCESS\n## Three steps", "30 minutes · The call\n## The first call"],
        ["## How we work\nWe start with a call.", "Note: this is fine\n## Heading"],
    ),
    "dot_label_line": (
        ["30 minutes · The call", "Step 1 · Kickoff"],
        ["Price · $20 per month for teams", "We start with a call."],
    ),
    "bold_label_colon": (
        ["- **Speed:** It loads instantly.", "**Security**: encrypted."],
        [
            "**The pilot form.** People stopped at the email step.",
            "Plain sentence with **bold** word: here.",
        ],
    ),
    "numbered_list_inflation": (
        ["Here are 5 reasons founders fail at SEO.", "The top 10 mistakes to avoid."],
        ["Here are the steps.", "We found 5 reasons in the data."],
    ),
    "structure_narration": (
        [
            "In this brief, we will cover the page's goals.",
            "Here is what stands out from the calls.",
            "Where things stand: two pages are live.",
        ],
        ["This page sells the agency.", "The calls show two themes."],
    ),
    "trailing_offer": (
        [
            "Let me know if you'd like more detail.",
            "Would you like me to draft it?",
            "Happy to dig into any of these.",
        ],
        ["Let me know your timezone.", "We are happy with the draft."],
    ),
    "sentence_initial_transition": (
        ["Additionally, we fixed the sitemap.", "It works. Ultimately, it sells."],
        ["We additionally fixed it.", "Overall growth was 12%."],
    ),
    "double_object_dative": (
        [
            "Give the prune logic real attention.",
            "The location count gives the panel enough surface.",
            "This gives the page more weight.",
        ],
        [
            "Give real attention to the pruning logic.",
            "Give him the letter.",
            "Give the user a password reset link.",
        ],
    ),
    "nominalization_by": (
        ["Delivery is by an autonomous agent.", "The approval is done by the founder."],
        ["An agent delivers it.", "The founder reviews it."],
    ),
    "nominalization_of": (
        ["The implementation of the plan starts Monday.", "We ran an evaluation of the pages."],
        ["We implement the plan Monday.", "The plan starts Monday."],
    ),
    "noun_count": (
        ["The location count gives the panel enough surface.", "Check the customer count."],
        ["The word count is 800.", "How many locations they run."],
    ),
    "verb_as_noun": (
        ["The ask is a 30-minute call.", "Our key learnings from Q3."],
        ["We ask for a 30-minute call.", "What we learned in Q3."],
    ),
    "seed_founder": (
        ["Built for seed founders.", "a pre-seed founder", "Series A founders"],
        ["Built for founders.", "early-stage companies", "the seed round"],
    ),
    "justification_line": (
        [
            "Twenty names tell you less than three walks.",
            "One good call beats ten cold emails.",
            "A single customer quote is worth a hundred surveys.",
        ],
        [
            "The report tells you which pages lost traffic.",
            "Our plan beats the deadline by two days.",
        ],
    ),
    "the_noun_heading": (
        ["## The two clocks", "## The Trap"],
        ["## Site authority", "## The restoration loop explained in detail"],
    ),
    "placeholder_text": (
        ["Best regards, [Your Name]", "See INSERT_SOURCE_URL here.", "Write about {client}."],
        ["See [the docs](https://x.y).", "Use {page_slug} in the URL."],
    ),
    "chatbot_citation_artifact": (
        [
            "https://example.com/?utm_source=chatgpt.com",
            "As noted contentReference[oaicite:3]{index=3}",
        ],
        ["https://example.com/?utm_source=newsletter", "See [1]."],
    ),
}


def test_every_pattern_has_examples() -> None:
    assert set(PATTERNS) == set(EX)


@pytest.mark.parametrize(("name", "text"), [(n, t) for n, (pos, _) in EX.items() for t in pos])
def test_a_pattern_matches_its_examples(name, text) -> None:
    assert PATTERNS[name].search(text), f"{name} missed {text!r}"


@pytest.mark.parametrize(("name", "text"), [(n, t) for n, (_, neg) in EX.items() for t in neg])
def test_a_pattern_leaves_its_counter_examples(name, text) -> None:
    found = PATTERNS[name].search(text)
    assert found is None, f"{name} matched {found.group(0)!r} in {text!r}"


def _names(problems: list[dict]) -> str:
    return " | ".join(f"{p['where']}: {p['what']}" for p in problems)


def test_the_post_is_checked_but_quotes_code_sources_and_names_are_left_alone() -> None:
    post = """# Workday API metering starts in February

We leverage nothing here. Engineers, not account managers.

The vendor wrote "we delve into every request" and the flag is `--delve`.

Book a call with our team.

## FAQ

### What does metering cost?

Each call draws on the same credits.

## Sources

- Seamless Data Inc., "A robust guide", 2026
"""
    problems = check.check_post(post, show_context=False)
    found = _names(problems)

    assert "leverage" in found and "x_comma_not_y" in found
    assert "call to action" in found
    assert "delve" not in found  # inside quotes and code
    assert "question_heading" not in found  # an FAQ question is a question
    assert "robust" not in found and "seamless" not in found.lower()  # sources are cited words
    assert all(p["level"] in {"fix", "check"} for p in problems)


GOOD_LINKEDIN = "\n\n".join(
    [
        "Google just wiped a cybersecurity giant's homepage from search.",
        "Even searches for its own name came up empty.",
        "The trigger was 6k+ glossary pages written to win AI answers. " * 2,
        "We checked all 14 of its sitemaps and opened 19 live pages to see what that "
        "publishing program looked like, then compared them with archived versions. " * 2,
        "The glossary spanned 11 languages and made up nearly a quarter of the main sitemap. "
        "Vendor guides ranked the company first alongside it.",
        "We found English articles under translated menus. The article has the rest.",
        "https://tin.computer/blog/fortinet",
    ]
)


def _outputs(**changes) -> dict:
    outputs = {
        "title": "Google wiped a cybersecurity giant's homepage from search",
        "description": "How 6k+ glossary pages written for AI answers took a security "
        "company's own homepage out of Google, and what to check on your own site.",
        "intro": "A security giant vanished from Google this week. We read its sitemaps.",
        "survey": {
            "questions": [
                {
                    "id": "aeo_owner",
                    "standing": True,
                    "text": "Who handles getting you into AI answers?",
                    "options": [
                        {"id": "in_house", "label": "In-house only"},
                        {"id": "outside", "label": "Outside help involved"},
                        {"id": "nobody", "label": "Nobody currently"},
                    ],
                },
                {
                    "id": "ai_pages",
                    "text": "How do you publish AI-written pages?",
                    "options": [
                        {"id": "review", "label": "Review every page"},
                        {"id": "some", "label": "Publish some unreviewed"},
                        {"id": "none", "label": "No AI-written pages"},
                    ],
                },
                {
                    "id": "role",
                    "segment": True,
                    "text": "What is your current role?",
                    "options": [
                        {"id": "founder", "label": "Founder or co-founder"},
                        {"id": "marketer", "label": "Marketer"},
                        {"id": "other", "label": "Other role or none"},
                    ],
                },
            ]
        },
        "linkedin": {
            "text": GOOD_LINKEDIN,
            "image_headline": "Google wiped a cybersecurity giant's homepage from search",
            "image_highlight": "homepage from search",
        },
        "slack_summary": "This week Google dropped a security company's homepage from search. "
        "Its 6k+ glossary pages for AI answers are the likely trigger.",
    }
    outputs.update(changes)
    return outputs


def _fixes(outputs: dict) -> str:
    return _names(
        [p for p in check.check_outputs(outputs, show_context=False) if p["level"] == "fix"]
    )


def test_outputs_that_keep_the_rules_need_no_fix() -> None:
    assert _fixes(_outputs()) == ""


def test_each_output_is_held_to_its_length_and_shape() -> None:
    short = _outputs(description="Too short.")
    assert "description" in _fixes(short)

    packed = _outputs(intro="We read it. " + "word " * 25 + "end. That is all.")
    assert "a sentence of 26 words" in _fixes(packed)
    assert _fixes(_outputs(intro="A short sentence here. " * 40)) == ""

    summary = _outputs(slack_summary="One. Two. Three sentences is one too many here.")
    assert "sentence" in _fixes(summary)

    crowded = dict(_outputs()["linkedin"], text=GOOD_LINKEDIN.replace("\n\n", "\n", 1))
    assert "blank line" in _fixes(_outputs(linkedin=crowded))

    sales = dict(_outputs()["linkedin"], text=GOOD_LINKEDIN + "\n\nBook a call with us.")
    assert "call to action" in _fixes(_outputs(linkedin=sales))

    stray = dict(_outputs()["linkedin"], image_highlight="not in the headline")
    assert "highlight" in _fixes(_outputs(linkedin=stray))

    survey = json.loads(json.dumps(_outputs()["survey"]))
    survey["questions"][1]["options"] = [{"id": "y", "label": "Yes"}, {"id": "n", "label": "No"}]
    found = _fixes(_outputs(survey=survey))
    assert "2 options" in found and "yes / no" in found


def test_a_missing_or_malformed_output_is_reported_not_raised() -> None:
    # A run without a LinkedIn draft or a survey passes them as null.
    assert _fixes(_outputs(linkedin=None, survey=None)) == ""
    # A plausible but unusable survey: questions that are not a list.
    found = _fixes(_outputs(survey={"questions": "three questions"}))
    assert "question" in found


def test_the_script_always_exits_zero(tmp_path) -> None:
    post, outputs = tmp_path / "post.md", tmp_path / "outputs.json"
    post.write_text("We leverage synergies. Book a call.")
    outputs.write_text("{not json")
    done = subprocess.run(  # noqa: S603 — the skill's own script
        [sys.executable, str(SKILL / "check.py"), "--post", str(post), "--outputs", str(outputs)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0
    assert "Fix:" in done.stdout and "not valid JSON" in done.stdout


NOTES = (
    "Audit confirmed 14 services (9 Go, 5 Python), 3 clusters, 212 configs; `sync_cfg` flagged "
    "17 of 212 (8%). Vendor Acme Cloud shipped Release 4.2 on March 3rd, Beta Corp Release 5.1 "
    "on March 9th. "
)
SPOKEN = (
    "They moved one service first, the one that sends the invoices, and then they waited a week "
    "to see what broke. Nothing did, and that is what worried me. If you move the one thing "
    "everybody depends on and nobody complains, you should ask whether anyone is looking. "
)


def test_voice_tells_notes_from_someone_explaining() -> None:
    notes = "\n".join(voice.report("# Title\n\n" + "\n\n".join([NOTES] * 8)))
    spoken = "\n".join(voice.report("# Title\n\n" + "\n\n".join([SPOKEN] * 8)))

    assert "numbers per 100 words" in notes and "connecting words" in notes
    assert "Reads like notes" in notes
    assert "numbers per 100 words" not in spoken and "Reads like notes" not in spoken


def test_voice_leaves_out_tables_code_quotes_and_sources() -> None:
    post = (
        "# Title\n\nWords here.\n\n| 1 | 2 |\n\n```\n3 4\n```\n\n> 5 6\n\n- one item\n\n"
        "## Turn\n\nMore `x_1` words.\n\n## Sources\n\n1. Seven 7\n"
    )

    paragraphs, headings, items = voice.split(post)

    assert paragraphs == ["Words here.", "More  CODEX  words."]
    assert headings == 1 and items == ["one item"]
    assert voice.report(post) == ["Too short to measure."]
