"""What a line of the weekly update links to: only the week's own addresses, on the words it
names, and never one a client shouldn't be sent. Synthetic client, pages and people."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from intel_fixtures import run
from test_weekly_update import CHECK, doc, good_update, run_check
from test_weekly_update_activities import (
    MONDAY,
    db,  # noqa: F401 (the fixture)
    pack_of,
    person,
    setup,
    ts,
    write_and_publish,
)

from tin_lite import people_records
from tin_lite import weekly_update as wu
from tin_lite import weekly_update_links as linking

SITE = "claw.example"
PRICING = "https://www.claw.example/pricing/"
SOMEONE = "0b9f6d2e-5c1a-4e8b-9d7f-3a2c1b0e9f84"
PEOPLE_URL = "https://app.test/leads?project=3efa7055-03bb-5043-b803-97ecc1d66ddd&person={person}"
LINKS = {
    "pages": [
        {"url": PRICING, "what": "A page"},
        {"url": "https://www.g2.com/products/claw", "what": "Finished task"},
    ],
    "people": [{"person": SOMEONE, "company": "Lorry Freight", "role": "CFO"}],
}


def read(line: dict, *, links=LINKS, field="highlights"):
    raw = good_update()
    raw[field][0] = {"source": "x", **line}
    update, notes = wu.read_update(
        doc(raw), client="Claw", start=MONDAY, people_url=PEOPLE_URL, links=links
    )
    return update, [n for n in notes if n.startswith("link dropped")]


def first_line(update: dict, field="## Highlights") -> str:
    return wu.message(update).split(f"{field}\n\n")[1].split("\n")[0]


# Which addresses count.


@pytest.mark.parametrize(
    "value, kept",
    [
        ("https://claw.example/blog/a-post-2026", "https://claw.example/blog/a-post-2026"),
        ("https://www.claw.example/x?utm_source=li#top", "https://www.claw.example/x"),
        ("https://claw.example/search?q=me", None),
        ("https://claw.example/invite/a1b2c3d4e5f6a7b8c9d0e1", None),
        (f"https://claw.example/team/{SOMEONE}", None),
        ("https://claw.example/join/a1b2c3d4-e5f6a7b8-c9d0e1f2", None),
        ("https://claw.example/s/aB3-dE5_fG7.hI9jK1lM3n", None),
        ("https://claw.example/s/a1b2c3d4e5%66a7b8c9d0e1", None),
        (
            "https://claw.example/blog/best-tools-for-teams-in-2026-and-gpt5-compared",
            "https://claw.example/blog/best-tools-for-teams-in-2026-and-gpt5-compared",
        ),
        (
            "https://claw.example/How-To-Export-iPhone-Data-2026",
            "https://claw.example/How-To-Export-iPhone-Data-2026",
        ),
        ("http://claw.example/x", None),
        ("https://user:pw@claw.example/x", None),
        ("https://claw.example:8443/x", None),
        ("https://claw.example/a(b)", None),
        ("https://claw.example.evil.test/x", None),
        ("javascript:alert(1)", None),
        (None, None),
    ],
)
def test_a_page_of_the_clients_site(value, kept):
    assert linking.on_site(value, SITE) == kept


@pytest.mark.parametrize(
    "value, by_team, by_slack",
    [
        ("https://www.g2.com/products/claw", True, True),
        ("https://news.ycombinator.com/item?id=123", True, True),
        ("https://www.linkedin.com/posts/claw_launch-activity-7400000000000000000-ab", True, True),
        ("https://www.linkedin.com/in/someone", False, False),
        ("https://www.linkedin.com/messaging/thread/1", False, False),
        ("https://www.g2.com/", False, False),
        ("https://www.youtube.com/watch?v=abc123", True, True),
        ("https://www.youtube.com/watch?v=abc123&list=mine", False, False),
        ("https://medium.com/p/a-draft?sk=0a1b2c3d", False, False),
        ("https://dev.to/claw/a-draft?preview=0a1b2c3d", False, False),
        ("https://dev.to/claw/a1b2c3d4e5f6a7b8c9d0e1", False, False),
        ("https://open.spotify.com/episode/4rOoJ6Egrf8K2IrywzwOMk", True, True),
        # Only what the client was already sent may sit on a site the module doesn't list.
        ("https://magazine.example/our-interview", False, True),
        ("https://files.example/doc?token=abc", False, False),
        ("https://files.example/s/a1b2c3d4e5f6a7b8c9d0e1", False, False),
        ("https://claw.slack.com/archives/C1/p1", False, False),
        ("https://github.com/claw/site/pull/7", False, False),
        ("https://app.tin.computer/work", False, False),
    ],
)
def test_the_teams_links_need_a_public_site_and_sent_ones_no_key(value, by_team, by_slack):
    assert bool(linking.public(value, SITE)) is by_team
    assert bool(linking.shared(value, SITE)) is by_slack


def test_addresses_in_a_message_and_none_the_masking_cut():
    text = (
        "See <https://a.example/x?id=1&amp;b=2|this>, https://b.example/y. "
        "and https://c.example/s/[redacted]"
    )
    assert linking.in_text(text) == ["https://a.example/x?id=1&b=2", "https://b.example/y"]
    assert linking.in_text(None) == []


# What a line keeps.


def test_a_line_links_the_words_it_names_and_slack_shows_them():
    update, dropped = read(
        {
            "text": "Lorry Freight's CFO read the pricing page twice.",
            "bold": "read the pricing page twice",
            "links": [
                {"words": "Lorry Freight's CFO", "to": SOMEONE},
                # Another spelling of the page's address posts the pack's own.
                {"words": "pricing page", "to": "https://claw.example/pricing"},
            ],
        }
    )
    assert dropped == []
    who = PEOPLE_URL.format(person=SOMEONE)
    assert first_line(update) == (
        f"- [Lorry Freight's CFO]({who}) **read the [pricing page]({PRICING}) twice**."
    )
    top, _ = wu.slack_messages(wu.message(update), chart_url=None, chart_alt="")
    assert top["blocks"][1]["text"]["text"].splitlines()[1] == (
        f"• <{who}|Lorry Freight's CFO> *read the <{PRICING}|pricing page> twice*."
    )


@pytest.mark.parametrize(
    "bold, words, expected",
    [
        ("pricing page", "pricing page", f"The **[pricing page]({PRICING})** grew."),
        ("The", "pricing page", f"**The** [pricing page]({PRICING}) grew."),
        ("page grew", "pricing page", "The pricing **page grew**."),
        ("pricing", "pricing page", "The **pricing** page grew."),
    ],
)
def test_a_link_sits_inside_the_bold_or_apart_from_it(bold, words, expected):
    update, dropped = read(
        {
            "text": "The pricing page grew.",
            "bold": bold,
            "links": [{"words": words, "to": PRICING}],
        }
    )
    assert first_line(update) == f"- {expected}"
    assert bool(dropped) is (PRICING not in expected)


@pytest.mark.parametrize(
    "links, why",
    [
        ([{"words": "pricing page", "to": "https://claw.example/made-up"}], "week's addresses"),
        ([{"words": "pricing page", "to": str(uuid4())}], "week's addresses"),
        ([{"words": "pricing pages", "to": PRICING}], "not words of its line"),
        ([{"words": "ricing", "to": PRICING}], "not words of its line"),
        ([{"words": "pricing page"}], "without its words or its address"),
        (["https://claw.example/pricing"], "without its words or its address"),
    ],
)
def test_a_link_tin_cant_vouch_for_goes_and_its_words_stay(links, why):
    update, dropped = read({"text": "The pricing page grew.", "links": links})
    assert first_line(update) == "- The pricing page grew."
    assert len(dropped) == 1 and why in dropped[0]


def test_two_links_a_line_and_no_page_twice():
    update, dropped = read(
        {
            "text": "Lorry, pricing, plans and the G2 listing moved.",
            "links": [
                {"words": "pricing", "to": PRICING},
                {"words": "plans", "to": PRICING},
                {"words": "G2 listing", "to": "https://www.g2.com/products/claw"},
                {"words": "Lorry", "to": SOMEONE},
            ],
        },
        field="work_done",
    )
    assert [link["words"] for link in update["work_done"][0]["links"]] == ["pricing", "G2 listing"]
    assert len(dropped) == 2
    _, replies = wu.slack_messages(wu.message(update), chart_url=None, chart_alt="")
    assert f"<{PRICING}|pricing>" in replies[0][1]["blocks"][0]["text"]["text"]


def test_a_link_the_writer_typed_is_only_its_words():
    update, _ = read({"text": "The [pricing page](https://evil.test/x) grew [a](b)](c)."})
    assert "](" not in first_line(update) and "evil.test" not in first_line(update)
    assert first_line(update).startswith("- The pricing page grew")


def test_a_pack_without_links_json_posts_the_words_alone():
    for links in (None, {}, {"pages": "x", "people": [None, 3]}, {"pages": [{"url": 4}]}):
        update, dropped = read(
            {"text": "The pricing page grew.", "links": [{"words": "pricing page", "to": PRICING}]},
            links=links,
        )
        assert first_line(update) == "- The pricing page grew." and len(dropped) == 1


def test_a_link_an_editor_added_posts_and_an_unsafe_one_is_its_words():
    text = (
        "# Claw, week of Dec 7\n\n## Highlights\n\n"
        "- See [our **guide**](https://claw.example/guide) and [this](javascript:x).\n"
    )
    top, _ = wu.slack_messages(text, chart_url=None, chart_alt="")
    body = top["blocks"][1]["text"]["text"]
    assert "<https://claw.example/guide|our" in body and "javascript" not in body


# The writer's check script.


def test_the_check_reads_links(tmp_path):
    assert CHECK.exists()
    path = tmp_path / "links.json"
    path.write_text(json.dumps(LINKS), encoding="utf-8")
    update = good_update()
    line = update["highlights"][0]
    line["links"] = [{"words": "pricing page", "to": "https://claw.example/pricing"}]
    assert run_check(tmp_path, update, links=path).strip() == "Clean."
    line["links"] = [
        {"words": "clicks to the pricing", "to": SOMEONE},
        {"words": "nowhere", "to": "https://claw.example/made-up"},
        {"words": "Google"},
    ]
    out = run_check(tmp_path, update, links=path)
    for expected in (
        "3 links",
        "a link partly in the bold",
        "a link to nothing in links.json",
        "link words not in the text",
        "without `words` or `to`",
    ):
        assert expected in out, expected
    del line["links"]
    assert "no line links to anything" in run_check(tmp_path, update, links=path)


# The pack's list, and a run from it to the message.


async def linked_week(db):  # noqa: F811
    env = await setup(db)
    env.home.edit(
        {
            "reports/weekly-update/slack.json": json.dumps(
                {"team": {"U0EGE": "Ege"}, "clients": {env.slug: ["C0CLAW"]}}
            ).encode()
        },
        message="team files",
    )
    env.slack.messages = {
        "C0CLAW": [
            [
                {
                    "ts": ts(datetime(2026, 12, 9, 9, tzinfo=UTC)),
                    "user": "U0EGE",
                    "text": "The interview is out: <https://magazine.example/interview|here>",
                    "replies": [
                        {"user": "U0EGE", "text": "https://files.example/x?token=1"},
                        # Not the team's: only the client's own site counts.
                        {"user": "U0MAX", "text": "https://elsewhere.example/offer"},
                        {"user": "B0BOT", "text": "https://claw.example/plans"},
                    ],
                },
                {
                    "ts": ts(datetime(2026, 12, 14, 9, tzinfo=UTC)),
                    "user": "U0EGE",
                    "text": "https://magazine.example/next-week",
                    "replies": [],
                },
            ]
        ]
    }
    done = datetime(2026, 12, 10, tzinfo=UTC)
    for number, (state, url) in enumerate(
        (
            ("done", "https://www.g2.com/products/claw"),
            ("done", "https://docs.example/internal-plan"),
            ("doing", "https://www.trustpilot.com/review/claw.example"),
        ),
        1,
    ):
        await db.pool.execute(
            """INSERT INTO work_items (id, project_id, number, title, state, state_changed_at,
                   created_at, created_by_clerk_user_id, created_via, result, result_url)
               VALUES ($1, $2, $3, 'Claim the listing', $4, $5, $5, 'user_x', 'mcp', 'ok', $6)""",
            uuid4(),
            env.project.id,
            number,
            state,
            done,
            url,
        )
    await db.pool.execute(
        """INSERT INTO linkedin_posts (project_id, urn, account_id, account_urn, account_kind,
               account_name, url, published_at, excerpt)
           VALUES ($1, 'urn:li:share:7400', $2, 'urn:li:person:x', 'personal', 'Max',
                   'https://www.linkedin.com/feed/update/urn:li:share:7400', $3, 'We shipped')""",
        env.project.id,
        "a" * 24,
        done,
    )
    # Merged by Tin, merged by nobody yet.
    for title, status in (("Buying guide", "merged"), ("Left open", "open")):
        blog = await run(db, env.project.id, "content.blog_post", status="succeeded")
        await db.pool.execute(
            "UPDATE workflow_runs SET created_at = $2, artifact_title = $3 WHERE id = $1",
            blog,
            done,
            title,
        )
        slug = title.lower().replace(" ", "-")
        await db.pool.execute(
            """INSERT INTO effect_receipts (execution_key, operation, status, result)
               VALUES ($1, 'blog_post_merge_v1', 'completed', $2::jsonb)""",
            f"blog-post:{blog}:merge",
            json.dumps({"status": status, "post_url": f"https://claw.example/blog/{slug}"}),
        )
    async with db.pool.acquire() as conn:
        await people_records.ensure_fields(conn, env.project.id)
        lead = await person(
            conn, env.project.id, fit=87, headline="CFO at Lorry", company="Lorry Freight"
        )
        # Viewed once: no lead, but the update may name their company.
        viewer = await person(
            conn, env.project.id, fit=40, headline="COO", company="Van Lines", kind="viewed"
        )
        customer = await person(
            conn, env.project.id, fit=87, headline="Buyer", company="Paying Co", customer="yes"
        )
    return env, lead, viewer, customer


async def test_the_pack_lists_the_weeks_own_addresses(db):  # noqa: F811
    env, lead, viewer, _customer = await linked_week(db)
    await env.acts.prepare(str(env.run_id))
    await env.acts.gather(str(env.run_id))
    pack = await pack_of(db, env)
    found = json.loads(pack[linking.NAME])
    assert {page["url"]: page["what"] for page in found["pages"]} == {
        "https://www.linkedin.com/feed/update/urn:li:share:7400": (
            "LinkedIn post by Max, Dec 10: We shipped"
        ),
        "https://claw.example/blog/buying-guide": "Blog post: Buying guide",
        "https://www.g2.com/products/claw": "Finished task: Claim the listing",
        "https://claw.example/pricing": "A page Google showed this week",
        "https://magazine.example/interview": "Sent in the client's Slack channel this week",
        "https://claw.example/plans": "Sent in the client's Slack channel this week",
    }
    assert [(p["person"], p["company"], p["role"]) for p in found["people"]] == [
        (str(lead), "Lorry Freight", "CFO at Lorry"),
        (str(viewer), "Van Lines", "COO"),
    ]
    assert "Never Shown" not in pack[linking.NAME].decode()
    assert "- links: ok: 6 pages, 2 people" in pack["README.md"].decode()


async def test_a_post_somebody_merged_counts_once_the_weeks_commits_hold_it(db, monkeypatch):  # noqa: F811
    env = await setup(db)
    for number in (70, 71):
        blog = await run(db, env.project.id, "content.blog_post", status="succeeded")
        await db.pool.execute(
            "UPDATE workflow_runs SET created_at = $2 WHERE id = $1",
            blog,
            datetime(2026, 12, 9, tzinfo=UTC),
        )
        await db.pool.execute(
            """INSERT INTO effect_receipts (execution_key, operation, status, result)
               VALUES ($1, 'commit', 'completed', $2::jsonb)""",
            f"{blog}:procedure_canonical_commit",
            json.dumps({"pull_request_number": number}),
        )

    async def manifest(database, storage, run):
        return {"body": "Post: https://claw.example/blog/a-merged-post\n\nWhy it matters."}

    async def commits(**kwargs):
        commit = {"sha": "abc", "at": "2026-12-09T10:00:00Z", "author": "max"}
        return {"commits": [{**commit, "message": "Add the merged post (#70)"}], "complete": True}

    monkeypatch.setattr("tin_lite.content_repository_delivery.saved_manifest", manifest)
    env.acts.integrations.github_recent_commits = commits
    await env.acts.prepare(str(env.run_id))
    await env.acts.gather(str(env.run_id))
    pages = json.loads((await pack_of(db, env))[linking.NAME])["pages"]
    assert [p["url"] for p in pages if p["what"].startswith("Blog post")] == [
        "https://claw.example/blog/a-merged-post"
    ]


async def test_a_run_posts_the_links_the_pack_holds(db):  # noqa: F811
    env, _lead, viewer, customer = await linked_week(db)
    update = good_update()
    update["header"] = wu.header("Claw Messenger", date(2026, 12, 7))
    update["highlights"][0]["links"] = [
        {"words": "pricing page", "to": "https://claw.example/pricing"}
    ]
    update["highlights"][1]["links"] = [{"words": "pricing page", "to": str(viewer)}]
    update["highlights"][2]["links"] = [{"words": "pricing page", "to": str(customer)}]
    await write_and_publish(db, env, doc(update))
    path = f"{wu.folder(MONDAY)}/update.md"
    text = env.storage.repo.trees[env.storage.repo.head][path][1].decode()
    lines = text.split("## Highlights\n\n")[1].splitlines()
    assert "[pricing page](https://claw.example/pricing)" in lines[0]
    assert f"/leads?project={env.project.id}&person={viewer})" in lines[1]
    assert "](" not in lines[2]
    notes = env.home.trees[env.home.head][f"{env.folder}/notes.md"][1].decode()
    assert "link dropped" in notes and str(customer) in notes
