"""client.weekly_update's steps against Postgres and an in-memory code.storage history.

Synthetic client and data; every provider is a fake. The writer child is stood in for by a
succeeded run whose document is in the team project's files, as its publication leaves it
(test_weekly_update_files runs that part).
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from disposable_db import migrated_database
from intel_fixtures import run
from temporalio.exceptions import ApplicationError
from test_linkedin_engagers import Storage
from test_procedure_publication import HistoryRepo

from tin_lite import people_records
from tin_lite import weekly_update as wu
from tin_lite.code_storage import ProjectStateChangedError
from tin_lite.integrations import IntegrationAuthorizationError
from tin_lite.weekly_update_activities import WeeklyUpdateActivities, check_parent

CREATED = datetime(2026, 12, 14, 5, 0, tzinfo=UTC)  # Monday 08:00 in Istanbul
MONDAY = date(2026, 12, 7)
COMPANY = b"# Claw Messenger\n\n## 7. Hard rules\n\nNever name a customer.\n"


class WeeklyStorage(Storage):
    """Project commits on each project's own history repo (`repo` is the client's), with the
    head check code.storage makes; `race` lands another commit first in the client's, once."""

    race = False

    def __init__(self):
        super().__init__()
        self.others = {}

    def at(self, repo_id):
        if repo_id == self.repo.id:
            return self.repo
        if repo_id not in self.others:
            self.others[repo_id] = HistoryRepo()
            self.others[repo_id].id = self.others[repo_id].salt = repo_id
        return self.others[repo_id]

    async def get_repo(self, repo_id):
        return self.at(repo_id)

    async def read_canonical_artifact(self, *, repo_id, commit_sha, path):
        return self.at(repo_id).trees[commit_sha][path][1]

    async def read_canonical_artifact_if_exists(self, *, repo_id, commit_sha, path):
        tree = self.at(repo_id).trees.get(commit_sha, {})
        return tree[path][1] if path in tree else None

    async def commit_project_changes(
        self, *, repo_id, branch, expected_head_sha, request_id, message, changes
    ):
        repo = self.at(repo_id)
        if self.race and repo is self.repo:
            self.race = False
            repo.edit({"other.md": b"someone else"})
        if repo.head != expected_head_sha:
            raise ProjectStateChangedError("changed")
        sha = repo.edit(
            {c.path: (c.content if c.operation == "upsert" else None) for c in changes},
            message,
        )
        return sha, tuple(c.path for c in changes)


async def commits(*, project_id, since, until, limit):
    return {
        "repository": "claw/site",
        "commits": [
            {
                "sha": "abc",
                "at": "2026-12-09T10:00:00Z",
                "author": "tin-lite[bot]",
                "message": "Add the pricing comparison",
            },
        ],
        "complete": True,
    }


@pytest.fixture
async def db():
    async with migrated_database(max_size=8) as database:
        yield database


class Slack:
    def __init__(self, refuse_thread=False, history=None):
        self.posts = []
        self.refuse_thread = refuse_thread
        self.messages = history or {}
        self.read = []
        self.ours = set()

    async def shared_externally(self, project_id, *, channel_id):
        return channel_id not in self.ours

    async def history(self, project_id, *, channel_id, oldest, cursor=""):
        self.read.append((project_id, channel_id, oldest, cursor))
        found = self.messages.get(channel_id)
        if isinstance(found, Exception):
            raise found
        pages = found or [[]]
        page = int(cursor or 0)
        more = page + 1 < len(pages)
        return {"messages": pages[page], "next_cursor": str(page + 1) if more else ""}

    async def post(self, project_id, *, channel_id, text, blocks, thread_ts=None):
        self.posts.append(
            {
                "channel": channel_id,
                "poster": project_id,
                "text": text,
                "blocks": blocks,
                "thread_ts": thread_ts,
            }
        )
        return f"1765700000.00010{len(self.posts)}"


class Traffic:
    """Tin Analytics: a stored week report for every Sunday asked for."""

    def __init__(self):
        self.days = []

    async def report(self, project_id, *, period, day):
        assert period == "week"
        self.days.append(day)
        visits = 400 + 10 * len(self.days)
        return {
            "report": {
                "period": "week",
                "date": day.isoformat(),
                "complete": True,
                "totals": {"visits": visits, "page_views": 2 * visits, "assistant_visits": 3},
                "came_from": [{"source": "chatgpt.com", "visits": 3}],
                "requests": ["never copied into the pack"],
            }
        }


class PostHog:
    def __init__(self):
        self.queries = []

    async def call(self, operation, arguments, **kwargs):
        assert operation == "query.hogql"
        self.queries.append(arguments["query"])
        return {
            "rows": [
                ["$pageview", "2026-12-07", 900, 300],
                ["$pageview", "2026-11-30", 800, 280],
                ["signed_up", "2026-12-07", 4, 4],
            ]
        }


async def gsc(
    *,
    project_id,
    start_date,
    end_date,
    dimensions,
    row_limit,
    execution_key,
    run_id,
    scope="overall",
):
    if dimensions == ("date",):
        first = date.fromisoformat(start_date)
        days = (date.fromisoformat(end_date) - first).days + 1
        return {
            "rows": [
                {
                    "keys": [(first + timedelta(days=n)).isoformat()],
                    "clicks": 10 if scope == "overall" else 1,
                    "impressions": 100,
                    **({"position": 8.0} if scope == "overall" else {}),
                }
                for n in range(days)
            ]
        }
    if scope == "generativeAi" and dimensions == ("query",):
        raise IntegrationAuthorizationError("not offered")
    key = "pricing" if dimensions == ("query",) else "https://claw.example/pricing"
    position = 6.0 if start_date == MONDAY.isoformat() else 14.0
    return {"rows": [{"keys": [key], "clicks": 5, "impressions": 50, "position": position}]}


async def setup(db, *, destinations=True, inputs=None, team=True):
    """`team`: True makes a team project, a project's ID uses that one, None sets none."""
    storage = WeeklyStorage()
    if team is True:
        made = await db.create_project(name="Tin", state_repo_id=f"projects/{uuid4().hex}")
        team = made.id
    storage.repo.id = f"projects/{uuid4().hex}"
    project = await db.create_project(name="Claw", state_repo_id=storage.repo.id)
    await db.pool.execute(
        "UPDATE projects SET timezone = 'Europe/Istanbul' WHERE id = $1", project.id
    )
    storage.repo.edit({"company.md": COMPANY}, message="client files")
    slug = f"claw-{uuid4().hex[:8]}"
    await db.pool.execute(
        "INSERT INTO work_clients (project_id, slug, name) VALUES ($1, $2, 'Claw Messenger')",
        project.id,
        slug,
    )
    run_id = await run(db, project.id, wu.KEY, status="pending", inputs=inputs or {})
    await db.pool.execute(
        "UPDATE workflow_runs SET created_at = $2, summary_destinations = $3::jsonb, "
        "review_required = true WHERE id = $1",
        run_id,
        CREATED,
        json.dumps(
            [{"provider_key": "messaging.slack", "channel_id": "C0GROWTH", "channel_name": "g"}]
            if destinations
            else []
        ),
    )
    slack, traffic, posthog = Slack(), Traffic(), PostHog()
    connected = SimpleNamespace(
        created_at=datetime(2026, 11, 1, tzinfo=UTC), status="connected", configuration={}
    )

    async def connection(*, project_id, provider_key):
        return connected

    db.get_integration_connection = connection
    acts = WeeklyUpdateActivities(
        database=db,
        storage=storage,
        settings=SimpleNamespace(
            app_url="https://app.example",
            switchboard_public_url="https://app.example",
            work_team_project_id=team,
        ),
        integrations=SimpleNamespace(
            slack=slack,
            agent_traffic=traffic,
            posthog=posthog,
            search_console_analytics=gsc,
            github_recent_commits=commits,
        ),
    )
    home = storage.repo
    if team is not None:
        home = storage.at((await db.get_project(team)).state_repo_id)
    return SimpleNamespace(
        acts=acts,
        storage=storage,
        project=project,
        run_id=run_id,
        slack=slack,
        traffic=traffic,
        slug=slug,
        team=team,
        home=home,  # the repo that keeps the working files
        folder=wu.team_folder(slug, MONDAY) if team is not None else wu.folder(MONDAY),
    )


async def person(
    conn,
    project_id,
    *,
    fit,
    headline,
    company="",
    kind="visited",
    source=None,
    email=None,
    customer=None,
    web_tier=None,
    before=None,
):
    record = uuid4()
    await conn.execute(
        "INSERT INTO records (id, project_id, type, source, created_at) "
        "VALUES ($1, $2, 'person', 'test', $3)",
        record,
        project_id,
        datetime(2026, 10, 1, tzinfo=UTC),
    )
    for field, text, number in (
        ("fit_score", None, fit),
        ("headline", headline, None),
        ("company", company or None, None),
        ("name", "Never Shown", None),
        ("customer", customer, None),
        ("web_tier", web_tier, None),
    ):
        if text is None and number is None:
            continue
        await conn.execute(
            "INSERT INTO record_values (project_id, record_id, field, value_text, "
            "value_number, set_by_kind, set_by) VALUES ($1, $2, $3, $4, $5, 'run', 'x')",
            project_id,
            record,
            field,
            text,
            number,
        )
    # Someone who visited came twice, which is what makes a good fit a lead.
    days = (8, 9) if kind == "visited" and not source else (9,)
    did = [(kind, datetime(2026, 12, day, 12, tzinfo=UTC)) for day in days]
    if before:
        did.append((before, datetime(2026, 12, 1, 12, tzinfo=UTC)))
    for what, at in did:
        await conn.execute(
            "INSERT INTO record_events (id, project_id, record_id, kind, event_key, occurred_at, "
            "detail) VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb)",
            uuid4(),
            project_id,
            record,
            what,
            f"{what}:{record}@{at:%Y-%m-%d}",
            at,
            json.dumps({"source": source} if source else {}),
        )
    if email:
        await conn.execute(
            "INSERT INTO record_identifiers (project_id, kind, value, record_id) "
            "VALUES ($1, 'email', $2, $3)",
            project_id,
            email,
            record,
        )
    return record


async def accepted(conn, project_id, record, at):
    """A request that went out two weeks before `at`, when LinkedIn says they accepted."""
    batch = uuid4()
    await conn.execute(
        "INSERT INTO linkedin_request_batches (id, project_id, member, status) "
        "VALUES ($1, $2, 'user_x', 'approved')",
        batch,
        project_id,
    )
    await conn.execute(
        "INSERT INTO linkedin_requests (id, project_id, batch_id, record_id, member, target, "
        "status, attempted_at, sent_at, accepted_at, settled_at) "
        "VALUES ($1, $2, $3, $4, 'user_x', $5, 'accepted', $6, $6, $7, $8)",
        uuid4(),
        project_id,
        batch,
        record,
        f"ACo{uuid4().hex}",
        at - timedelta(days=14),
        at,
        # Tin noticed a week later: the date LinkedIn gives is the one that counts.
        at + timedelta(days=7),
    )


async def people(db, project_id):
    """Who counts as a lead in the reported week, and who doesn't."""
    async with db.pool.acquire() as conn:
        await people_records.ensure_fields(conn, project_id)
        # Leads: good fits who came back to the site, or whose second sign fell in the week.
        await person(conn, project_id, fit=87, headline="Head of Support at Lorry")
        await person(conn, project_id, fit=74, headline="CTO at Fleet")
        await person(
            conn, project_id, fit=74, headline="Ops lead", kind="viewed", before="accepted"
        )
        sales = await person(
            conn,
            project_id,
            fit=87,
            headline="VP Sales",
            kind="new_connection",
            before="reacted",
        )
        await accepted(conn, project_id, sales, datetime(2026, 12, 9, 12, tzinfo=UTC))
        # Each its own number: someone who connected with no request of ours, and two people
        # looked up for one company's visit ("Acme" and "Acme Ltd").
        await person(conn, project_id, fit=87, headline="Old friend", kind="new_connection")
        for headline, company in (("Analyst at Acme", "Acme"), ("Engineer at Acme", "Acme Ltd")):
            await person(
                conn,
                project_id,
                fit=74,
                headline=headline,
                company=company,
                source=people_records.COMPANY_VISIT,
            )
        # Not counted: a poor-fit visitor and viewer, an unrated viewer, a single reaction.
        await person(conn, project_id, fit=0, headline="Student")
        await person(conn, project_id, fit=45, headline="Recruiter", kind="viewed")
        await person(conn, project_id, fit=None, headline="Human", kind="viewed")
        await person(conn, project_id, fit=87, headline="Fan", kind="reacted")


async def work(db, project_id):
    await db.pool.execute(
        """INSERT INTO work_items (id, project_id, number, title, state, result, state_changed_at,
               created_at, created_by_clerk_user_id, created_via)
           VALUES ($1, $2, 1, 'Rebuild the pricing page', 'done', 'Live', $3, $5, 'user_x', 'mcp'),
                  ($4, $2, 2, 'Old task', 'done', 'Done long ago', $5, $5, 'user_x', 'mcp')""",
        uuid4(),
        project_id,
        datetime(2026, 12, 9, tzinfo=UTC),
        uuid4(),
        datetime(2026, 10, 1, tzinfo=UTC),
    )
    await db.pool.execute("INSERT INTO work_logs (project_id) VALUES ($1)", project_id)
    await db.pool.execute(
        "INSERT INTO work_log_entries (project_id, day, author, text, via) "
        "VALUES ($1, '2026-12-10', 'Ege', 'Sent 20 outreach emails', 'mcp')",
        project_id,
    )
    # A blog post is work; the week's visitor report is not.
    for key in ("content.blog_post", "product.visitor_journeys"):
        made = await run(db, project_id, key, status="succeeded")
        await db.pool.execute(
            "UPDATE workflow_runs SET created_at = $2 WHERE id = $1",
            made,
            datetime(2026, 12, 9, 10, tzinfo=UTC),
        )


def update_document(leads=None) -> str:
    update = {
        "header": "Claw Messenger, week of Dec 7",
        "highlights": [
            {"text": f"Highlight {n} with 9 leads.", "bold": "9 leads", "source": "m"}
            for n in range(5)
        ],
        "lowlights": [{"text": "Clicks fell to 70.", "bold": "fell to 70"}],
        "work_done": [{"text": f"Work {n}."} for n in range(5)],
        "leads": leads or [],
    }
    return f"## Notes\n\nAll from the pack.\n\n```json\n{json.dumps(update)}\n```\n"


async def writer_succeeded(db, env, document: str | None):
    """Stand in for the writer: a succeeded child run whose document is with the working files."""
    child = await run(db, env.project.id, wu.WRITER_KEY + "_judge", status="succeeded")
    path = f"reports/weekly-update/{child}.md"
    if document is not None and env.team is not None:
        path = f"{env.folder}/writer-{child}.md"
        sha = env.home.edit({path: document.encode()}, message="writer")
        key = f"{child}:procedure_canonical_commit"
        async with db.effect_lock(key, "test") as (conn, _saved):
            await db.start_effect(conn, execution_key=key, operation="test")
            await db.complete_effect(
                conn,
                execution_key=key,
                result={
                    "team_output": {"project_id": str(env.team), "path": path, "revision": sha}
                },
            )
    elif document is not None:
        sha = env.storage.repo.edit({path: document.encode()}, message="writer")
        await db.pool.execute(
            "UPDATE workflow_runs SET artifact_path = $2, canonical_commit_sha = $3 WHERE id = $1",
            child,
            path,
            sha,
        )
    key = f"weekly:{env.run_id}:writer_child:1"
    async with db.effect_lock(key, wu.KEY) as (conn, _saved):
        await db.start_effect(conn, execution_key=key, operation=wu.KEY)
        await db.complete_effect(
            conn,
            execution_key=key,
            result={"run_id": str(child), "executor": "codex.procedure", "attempt": 1},
        )
    return child


def files_at(storage, sha):
    return storage.repo.trees[sha]


async def pack_of(db, env, run_id=None):
    """The committed pack, file name to bytes, read from where the run keeps it."""
    kept = (await db.get_effect(f"weekly:{run_id or env.run_id}:pack")).result
    tree = env.home.trees[kept["canonical_commit_sha"]]
    assert kept["paths"] == {name: f"{env.folder}/pack/{name}" for name in kept["paths"]}
    return {name: tree[path][1] for name, path in kept["paths"].items()}


async def write_and_publish(db, env, document):
    await env.acts.prepare(str(env.run_id))
    await env.acts.gather(str(env.run_id))
    await writer_succeeded(db, env, document)
    await env.acts.collect(str(env.run_id))
    await env.acts.publish(str(env.run_id))
    await env.acts.request_review(str(env.run_id))
    return (await db.get_effect(f"weekly:{env.run_id}:review_files")).result


async def test_the_week_is_read_written_reviewed_and_posted(db):
    env = await setup(db)
    await people(db, env.project.id)
    await work(db, env.project.id)
    await db.pool.execute(
        "INSERT INTO search_indexing_requests (id, project_id, url, property, requested_by, "
        "source, status, outcome, finished_at) VALUES ($1, $2, 'https://claw.example/pricing', "
        "'sc-domain:claw.example', 'u', 'mcp', 'done', 'requested', $3)",
        uuid4(),
        env.project.id,
        datetime(2026, 12, 10, tzinfo=UTC),
    )
    acts = env.acts

    assert await acts.prepare(str(env.run_id)) == {"week_start": "2026-12-07"}
    pinned = (await db.get_effect(f"weekly:{env.run_id}:prepare")).result
    assert pinned["client_name"] == "Claw Messenger"
    assert pinned["destinations"] == [{"channel_id": "C0GROWTH", "channel_name": "g"}]

    await acts.gather(str(env.run_id))
    pack = await pack_of(db, env)
    metrics = json.loads(pack["metrics.json"])
    assert len(metrics["series"]["visits"]) == 13
    # Weeks that ended before Tin Analytics was connected (Nov 1) have no data, not zeros.
    assert metrics["series"]["visits"][:7] == [None] * 7 and metrics["series"]["visits"][-1]
    assert metrics["series"]["leads"][-1] == 4
    assert {part: values[-1] for part, values in metrics["lead_parts"].items()} == {
        "replied": 0,
        "accepted": 1,
        "visited": 2,
        "viewed": 1,
        "company": 0,
    }
    assert metrics["series"]["companies_seen"][-1] == 1
    assert metrics["series"]["new_connections"][-1] == 1
    # Nobody viewed or visited the week before: Tin wasn't measuring, so nothing is compared.
    assert metrics["series"]["leads"][0] is None
    assert metrics["comparisons"]["leads"]["not_compared"] == (
        "some sources not measured last week"
    )
    assert metrics["series"]["google_clicks"][-1] == 70
    assert metrics["comparisons"]["google_clicks"]["vs_last_week"]["change_percent"] == 0
    assert metrics["series"]["ai_feature_impressions"][-1] == 700
    assert metrics["series"]["posthog_visitors"][-1] == 300
    assert metrics["sources"]["site"] == "ok"
    search = json.loads(pack["search.json"])
    assert search["new_top_10_queries"][0]["key"] == "pricing"
    assert search["ai_feature_queries_this_week"].startswith("not connected")
    people_pack = json.loads(pack["people.json"])
    shown = json.dumps(people_pack["leads"])
    assert "Head of Support at Lorry" in shown and "Never Shown" not in shown
    assert "Student" not in shown and "Recruiter" not in shown and "Fan" not in shown
    assert "Human" not in shown
    assert people_pack["engaged_on_linkedin_this_week"] == 1
    # The thread's table: the visitors, then who accepted and the viewer; never a company-only
    # visit. Names are there for the table only, and there are as many as the count says.
    top_leads = people_pack["top_leads"]
    assert [lead["signal"] for lead in top_leads] == ["visited", "visited", "accepted", "viewed"]
    assert len(top_leads) == people_pack["leads_this_week"] == metrics["series"]["leads"][-1]
    assert people_pack["profile_viewers_this_week"] == {"named": 3, "fit": 1}
    assert people_pack["companies_seen_this_week"] == ["Acme"]
    assert people_pack["outreach"]["this_week"]["accepted"] == 1
    assert people_pack["outreach"]["last_week"]["sent"] == 0
    assert people_pack["outreach"]["so_far"][-1] == {
        "campaign": "Everything",
        "sent": 1,
        "accepted": 1,
        "acceptance_rate": "100% (1 of 1)",
        "replied": 0,
    }
    assert "Old friend" not in shown
    assert top_leads[2]["headline"] == "VP Sales" and top_leads[2]["name"] == "Never Shown"
    shipped = json.loads(pack["shipped.json"])
    assert shipped["indexing_requested"][0]["url"] == "https://claw.example/pricing"
    assert shipped["site_commits"]["commits"][0]["on"] == "2026-12-09"
    work_pack = json.loads(pack["work.json"])
    assert [item["number"] for item in work_pack["work_items"]] == [1]
    # A report about the week is never work done.
    assert [r["key"] for r in work_pack["runs"]] == ["content.blog_post"]
    assert work_pack["work_items"][0]["finished_this_week"] is True
    assert work_pack["log"][0]["text"] == "Sent 20 outreach emails"
    site = json.loads(pack["site.json"])
    assert "requests" not in site
    readme = pack["README.md"].decode()
    assert "- meetings: no calls filed for this client" in readme

    # A retry reads nothing again.
    asked = len(env.traffic.days)
    await acts.gather(str(env.run_id))
    assert len(env.traffic.days) == asked

    connection = top_leads[2]["person_id"]
    await writer_succeeded(
        db,
        env,
        update_document(
            leads=[{"person": connection, "who": "Head of sales", "did": "Connected with Kaan"}]
        ),
    )
    assert await acts.collect(str(env.run_id)) == {"highlights": 5, "unusable": False}
    env.storage.race = True  # someone commits while the chart is saved: it tries again
    await acts.publish(str(env.run_id))
    files = (await db.get_effect(f"weekly:{env.run_id}:review_files")).result
    tree = files_at(env.storage, files["revision"])
    folder = "reports/weekly-update/2026-12-07"
    text = tree[f"{folder}/update.md"][1].decode()
    assert text.startswith("# Claw Messenger, week of Dec 7\n\n## Highlights")
    assert "procedure-screenshots" not in text
    assert tree[f"{folder}/chart.png"][1].startswith(b"\x89PNG")
    chart = json.loads(tree[f"{folder}/chart.json"][1])
    assert [p["metric"] for p in chart["panels"]] == ["google_clicks", "leads"]
    # The image says the same as the writer was told: these two weeks can't be compared.
    assert chart["panels"][1]["line"] == "some sources not measured last week"
    notes = env.home.trees[env.home.head][f"{env.folder}/notes.md"][1].decode()
    assert "## Sources this week" in notes
    people_link = f"https://app.example/leads?project={env.project.id}&person={connection}"
    row = (
        f"| [Never Shown]({people_link}) | — | Head of sales | Connected with Kaan | 87 · Strong |"
    )
    assert row in text
    # Lowlights carry no bold.
    assert "**fell to 70**" not in text

    await acts.request_review(str(env.run_id))
    waiting = await db.get_run(env.run_id)
    assert waiting.status.value == "needs_input"
    assert waiting.artifact_path == f"{folder}/update.md"
    decision = await db.pool.fetchrow(
        "SELECT kind, explanation FROM run_decisions WHERE run_id = $1 AND status = 'pending'",
        env.run_id,
    )
    assert decision["kind"] == "review" and "chart.png" in decision["explanation"]
    # The card's sentence: what the update holds and what approving does, no file names.
    card = decision["explanation"].split(". ")[0]
    assert card.startswith("5 highlights, ") and " 4 leads;" in card
    assert "approving posts it to" in card and ".md" not in card

    # The reviewer edits the message and the chart's numbers in Files, then approves.
    edited = text.replace("Highlight 0 with", "Edited highlight with")
    chart["panels"] = chart["panels"][:1]
    chart["panels"][0]["title"] = "People on the site"
    env.storage.repo.edit(
        {
            f"{folder}/update.md": edited.encode(),
            f"{folder}/chart.json": json.dumps(chart).encode(),
        }
    )
    assert await acts.record_approval(str(env.run_id)) == {"chart": True, "edited": True}
    approved = (await db.get_effect(f"weekly:{env.run_id}:approved")).result
    assert approved["chart_source"] == "redrawn from chart.json"
    assert approved["alt"].startswith("People on the site:")
    assert await acts.post(str(env.run_id)) == {"outcome": "sent"}
    top, thread, leads = env.slack.posts
    assert top["thread_ts"] is None and top["blocks"][1]["type"] == "image"
    assert "procedure-screenshots" in top["blocks"][1]["image_url"]
    assert "• Edited highlight with *9 leads*" in top["blocks"][2]["text"]["text"]
    assert thread["thread_ts"] == "1765700000.000101"
    assert thread["blocks"][0]["text"]["text"].startswith("*Work done*")
    assert leads["thread_ts"] == "1765700000.000101"
    table = leads["blocks"][1]
    assert table["type"] == "table" and len(table["rows"]) == 5
    # The header, then the leads in Tin's order: the connection is third.
    assert table["rows"][3][0]["elements"][0]["elements"][0]["url"] == people_link
    # Posted once: a retry finds every post recorded.
    assert await acts.post(str(env.run_id)) == {"outcome": "already"}
    assert len(env.slack.posts) == 3

    await acts.finish(str(env.run_id))
    finished = await db.get_run(env.run_id)
    assert finished.status.value == "succeeded"
    assert finished.artifact_path == f"{folder}/update.md"
    assert "approved with edits and posted to g" in finished.result_summary


async def test_a_project_started_after_the_week_still_counts_the_leads_it_names(db):
    env = await setup(db)
    await people(db, env.project.id)
    async with db.pool.acquire() as conn:
        # Read back from LinkedIn's dates: weeks before Tin kept anyone hold only some of them.
        early = await person(conn, env.project.id, fit=87, headline="COO", kind="new_connection")
        await accepted(conn, env.project.id, early, datetime(2026, 11, 25, tzinfo=UTC))
        await conn.execute(
            "UPDATE records SET created_at = $2 WHERE project_id = $1",
            env.project.id,
            datetime(2026, 12, 15, tzinfo=UTC),
        )
    await env.acts.prepare(str(env.run_id))
    await env.acts.gather(str(env.run_id))
    pack = await pack_of(db, env)
    metrics = json.loads(pack["metrics.json"])
    named = json.loads(pack["people.json"])
    assert metrics["series"]["leads"] == [None] * 12 + [4]
    assert named["leads_this_week"] == len(named["top_leads"]) == 4
    parts = metrics["lead_parts"]
    assert sum(values[-1] for values in parts.values()) == 4
    assert all(values[:-1] == [None] * 12 for values in parts.values())
    assert "leads" in metrics["not_compared"]


async def test_an_untouched_update_posts_tins_chart_and_an_upload_replaces_it(db):
    env = await setup(db)
    files = await write_and_publish(db, env, update_document())
    assert await env.acts.record_approval(str(env.run_id)) == {"chart": True, "edited": False}
    first = (await db.get_effect(f"weekly:{env.run_id}:approved")).result
    assert first["chart_source"] == "chart.png"

    other = await setup(db)
    files = await write_and_publish(db, other, update_document())
    png = files_at(other.storage, files["revision"])[files["paths"]["chart.png"]][1]
    from tin_lite.weekly_update_chart import render

    uploaded = render([wu.panel("visits", [1] * 13)])
    assert uploaded != png
    other.storage.repo.edit({files["paths"]["chart.png"]: uploaded})
    assert await other.acts.record_approval(str(other.run_id)) == {"chart": True, "edited": True}
    stored = await db.pool.fetchval(
        "SELECT png FROM procedure_screenshots WHERE run_id = $1", other.run_id
    )
    assert stored == uploaded


async def test_an_unreadable_update_waits_with_the_header_and_is_never_posted_empty(db):
    env = await setup(db)
    # A plausible but unusable writer result: the JSON is there, its highlights are empty.
    files = await write_and_publish(db, env, '```json\n{"header": "x", "highlights": []}\n```\n')
    tree = files_at(env.storage, files["revision"])
    assert (
        tree[files["paths"]["update.md"]][1].decode().startswith("# Claw Messenger, week of Dec 7")
    )
    kept = env.home.trees[env.home.head]
    assert b"could not be read" in kept[f"{env.folder}/notes.md"][1]
    explanation = await db.pool.fetchval(
        "SELECT explanation FROM run_decisions WHERE run_id = $1 AND status = 'pending'",
        env.run_id,
    )
    assert explanation.startswith("The writer's update couldn't be read, so update.md")
    with pytest.raises(ApplicationError, match="nothing to post"):
        await env.acts.record_approval(str(env.run_id))
    assert env.slack.posts == []


async def test_an_unanswered_review_closes_unposted(db):
    env = await setup(db)
    await write_and_publish(db, env, update_document())
    assert await env.acts.expire(str(env.run_id)) is True
    closed = await db.get_run(env.run_id)
    assert closed.status.value == "stopped"
    assert "not approved within 6 days" in closed.result_summary
    assert await db.get_pending_decision_for_run(run_id=env.run_id) is None
    assert await env.acts.expire(str(env.run_id)) is False


async def test_a_failed_writer_fails_the_run_with_its_reason(db):
    env = await setup(db)
    await env.acts.prepare(str(env.run_id))
    await env.acts.gather(str(env.run_id))
    child = await writer_succeeded(db, env, None)
    await db.pool.execute(
        "UPDATE workflow_runs SET status = 'failed', error_message = 'The model stopped.' "
        "WHERE id = $1",
        child,
    )
    with pytest.raises(ApplicationError, match="The model stopped."):
        await env.acts.collect(str(env.run_id))


async def test_no_channel_and_unfinished_weeks(db):
    env = await setup(db, destinations=False)
    await write_and_publish(db, env, update_document())
    await env.acts.record_approval(str(env.run_id))
    assert await env.acts.post(str(env.run_id)) == {"outcome": "no_destination"}

    from tin_lite.workflow_inputs import WorkflowInputError

    current = await setup(db, inputs={"week_of": "2026-12-14"})
    with pytest.raises(WorkflowInputError, match="hasn't ended"):
        await current.acts.prepare(str(current.run_id))


async def test_a_scheduled_run_reads_last_week_on_the_schedules_clock(db, monkeypatch):
    """Monday 09:00 Istanbul is still Sunday in Los Angeles: the week is the one that just
    ended on the schedule's clock, not the one before it."""
    from dataclasses import replace

    env = await setup(db)
    await db.pool.execute(
        "UPDATE projects SET timezone = 'America/Los_Angeles' WHERE id = $1", env.project.id
    )
    saved_id = uuid4()
    active = env.acts._active

    async def scheduled(run_id):
        run = await active(run_id)
        return replace(
            run,
            project_workflow_id=saved_id,
            scheduled_for=datetime(2026, 12, 14, 6, 0, tzinfo=UTC),
        )

    async def saved(project_workflow_id, *, include_archived=False):
        assert project_workflow_id == saved_id and include_archived
        return SimpleNamespace(schedule={"timezone": "Europe/Istanbul"})

    monkeypatch.setattr(env.acts, "_active", scheduled)
    monkeypatch.setattr(env.acts.db, "get_project_workflow", saved)
    assert await env.acts.prepare(str(env.run_id)) == {"week_start": "2026-12-07"}


async def approved_by(db, env, clerk_user_id):
    await db.pool.execute(
        "UPDATE workflow_runs SET reviewed_by_clerk_user_id = $2 WHERE id = $1",
        env.run_id,
        clerk_user_id,
    )
    await env.acts.record_approval(str(env.run_id))


async def test_a_team_channel_posts_through_the_tin_teams_slack(db):
    team = (await db.create_project(name="Tin", state_repo_id=f"projects/{uuid4().hex}")).id
    await db.grant_project_membership(project_id=team, clerk_user_id="user_team")
    env = await setup(db, destinations=False, inputs={"team_channel": "C0TEAM"}, team=team)
    await write_and_publish(db, env, update_document())
    pinned = (await db.get_effect(f"weekly:{env.run_id}:prepare")).result
    assert pinned["destinations"] == [
        {"channel_id": "C0TEAM", "channel_name": "the Tin team's Slack", "via_team": True}
    ]
    await approved_by(db, env, "user_team")
    assert await env.acts.post(str(env.run_id)) == {"outcome": "sent"}
    assert [(p["channel"], p["poster"]) for p in env.slack.posts] == [("C0TEAM", team)] * 2
    await env.acts.finish(str(env.run_id))
    finished = await db.get_run(env.run_id)
    assert "posted to the Tin team's Slack" in finished.result_summary

    # The client's own member can't post in the team's Slack, even by naming its channel.
    client = await setup(db, destinations=False, inputs={"team_channel": "C0TEAM"}, team=team)
    await write_and_publish(db, client, update_document())
    await approved_by(db, client, "user_client")
    assert await client.acts.post(str(client.run_id)) == {"outcome": "no_destination"}
    assert client.slack.posts == []

    # Without a team project there is nowhere to post it.
    alone = await setup(db, destinations=False, inputs={"team_channel": "C0TEAM"}, team=None)
    await write_and_publish(db, alone, update_document())
    await approved_by(db, alone, "user_team")
    assert await alone.acts.post(str(alone.run_id)) == {"outcome": "no_destination"}


async def started_by(db, env, clerk_user_id):
    await db.pool.execute(
        "UPDATE workflow_runs SET started_by_clerk_user_id = $2 WHERE id = $1",
        env.run_id,
        clerk_user_id,
    )


async def pending(db, env):
    return await db.pool.fetchval(
        "SELECT explanation FROM run_decisions WHERE run_id = $1 AND status = 'pending'",
        env.run_id,
    )


async def test_an_automatic_update_posts_without_a_decision(db):
    env = await setup(db, inputs={"posting": "automatic"})
    files = await write_and_publish(db, env, update_document())
    running = await db.get_run(env.run_id)
    assert running.status.value == "running" and not running.review_required
    assert await pending(db, env) is None
    # A retry says the same.
    assert await env.acts.request_review(str(env.run_id)) == {"automatic": True}

    # Nobody approves it, so an edit made before it posts never goes out.
    path = files["paths"]["update.md"]
    env.storage.repo.edit({path: b"# Claw\n\n## Highlights\n\n- Slipped in.\n"})

    assert await env.acts.record_approval(str(env.run_id)) == {"chart": True, "edited": False}
    assert await env.acts.post(str(env.run_id)) == {"outcome": "sent"}
    assert env.slack.posts[0]["channel"] == "C0GROWTH"
    assert "Slipped in" not in json.dumps(env.slack.posts, default=str)
    await env.acts.finish(str(env.run_id))
    finished = await db.get_run(env.run_id)
    assert finished.status.value == "succeeded" and finished.review_decision is None
    assert finished.artifact_path == files["paths"]["update.md"]
    assert finished.result_summary == "Claw Messenger, week of Dec 7: posted to g"


async def test_an_automatic_update_changed_while_it_was_saved_posts_nothing(db):
    env = await setup(db, inputs={"posting": "automatic"})
    files = await write_and_publish(db, env, update_document())
    path = files["paths"]["update.md"]
    changed = env.storage.repo.edit({path: b"# Claw\n\n## Highlights\n\n- Slipped in.\n"})
    await db.pool.execute(
        "UPDATE effect_receipts SET result = jsonb_set(result, '{revision}', to_jsonb($2::text)) "
        "WHERE execution_key = $1",
        f"weekly:{env.run_id}:review_files",
        changed,
    )
    with pytest.raises(ApplicationError, match="while Tin was saving it"):
        await env.acts.record_approval(str(env.run_id))
    assert env.slack.posts == []


async def test_an_automatic_update_tin_cannot_read_waits_and_the_team_hears(db):
    from tin_lite import ops_checks

    env = await setup(db, inputs={"posting": "automatic"})
    await db.pool.execute(
        """INSERT INTO work_clients (project_id, slug, name) VALUES ($1, 'example', 'Example')
           ON CONFLICT DO NOTHING""",
        env.project.id,
    )
    await write_and_publish(db, env, '```json\n{"header": "x", "highlights": []}\n```\n')
    assert (await db.get_run(env.run_id)).status.value == "needs_input"
    assert (await pending(db, env)).startswith("The writer's update couldn't be read")
    # The run is dated CREATED; the check only looks 14 days back, so read it as of that day.
    [held] = await ops_checks.weekly_updates(db, None, now=CREATED + timedelta(hours=1))
    assert "waits in Decisions" in held.title and "couldn't be read" in held.detail


async def test_an_automatic_update_reaches_the_teams_slack_only_on_the_teams_word(db):
    team = (await db.create_project(name="Tin", state_repo_id=f"projects/{uuid4().hex}")).id
    await db.grant_project_membership(project_id=team, clerk_user_id="user_team")
    inputs = {"team_channel": "C0TEAM", "posting": "automatic"}

    env = await setup(db, destinations=False, inputs=inputs, team=team)
    await started_by(db, env, "user_team")
    await write_and_publish(db, env, update_document())
    await env.acts.record_approval(str(env.run_id))
    assert await env.acts.post(str(env.run_id)) == {"outcome": "sent"}
    assert {(p["channel"], p["poster"]) for p in env.slack.posts} == {("C0TEAM", team)}

    # A client's member who starts one gets a Decision, and only the team can approve it there.
    client = await setup(db, destinations=False, inputs=inputs, team=team)
    await started_by(db, client, "user_client")
    await write_and_publish(db, client, update_document())
    assert (await db.get_run(client.run_id)).status.value == "needs_input"
    assert "outside the Tin team" in await pending(db, client)
    await approved_by(db, client, "user_client")
    assert await client.acts.post(str(client.run_id)) == {"outcome": "no_destination"}
    assert client.slack.posts == []


async def test_a_client_who_changed_the_channel_is_behind_the_automatic_post(db, monkeypatch):
    from dataclasses import replace

    env = await setup(db)
    saved_id = uuid4()

    async def saved(project_workflow_id, *, include_archived=False):
        return SimpleNamespace(created_by_clerk_user_id="user_team")

    monkeypatch.setattr(env.acts.db, "get_project_workflow", saved)

    async def changed(person, field):
        await db.pool.execute(
            "INSERT INTO activity_events (project_id, event_type, details, summary, audience) "
            "VALUES ($1, 'workflow_settings_updated', $2::jsonb, 's', 'product')",
            env.project.id,
            json.dumps(
                {
                    "actor_clerk_user_id": person,
                    "project_workflow_id": str(saved_id),
                    "changed_fields": [field],
                }
            ),
        )

    run = replace(
        await db.get_run(env.run_id),
        project_workflow_id=saved_id,
        started_by_clerk_user_id="user_team",
    )
    await changed("user_scheduler", "schedule")
    assert await env.acts._set_by(run) == {"user_team"}
    await changed("user_client", "team channel")
    assert await env.acts._set_by(run) == {"user_team", "user_client"}


async def test_a_post_slack_refused_is_not_reported_as_posted(db):
    env = await setup(db, inputs={"posting": "automatic"})
    await write_and_publish(db, env, update_document())
    await env.acts.record_approval(str(env.run_id))
    await env.acts.finish(str(env.run_id))
    assert (await db.get_run(env.run_id)).result_summary.endswith("not confirmed in g")


async def test_the_writer_runs_only_inside_its_weekly_update(db):
    from tin_lite.workflow_inputs import WorkflowInputError

    env = await setup(db)
    await env.acts.prepare(str(env.run_id))
    good = SimpleNamespace(
        project_id=env.project.id,
        input={"parent_run_id": str(env.run_id), "week_start": "2026-12-07"},
    )
    await db.pool.execute("UPDATE workflow_runs SET status = 'running' WHERE id = $1", env.run_id)
    await check_parent(db, good)
    for bad in (
        {**good.input, "week_start": "2026-11-30"},
        {**good.input, "parent_run_id": str(uuid4())},
        {"week_start": "2026-12-07"},
    ):
        with pytest.raises(WorkflowInputError):
            await check_parent(db, SimpleNamespace(project_id=env.project.id, input=bad))


def ts(at: datetime) -> str:
    return f"{at.timestamp():.6f}"


async def test_the_pack_reads_the_weeks_calls_and_slack_and_never_counts_the_team(db):
    env = await setup(db)
    slug = env.slug
    async with db.pool.acquire() as conn:
        await people_records.ensure_fields(conn, env.project.id)
        await person(conn, env.project.id, fit=87, headline="Head of Support at Lorry")
        # Never leads: a customer, a user, the team, the client's own team, and a
        # company the client listed.
        await person(conn, env.project.id, fit=87, headline="Buyer", customer="yes")
        await person(conn, env.project.id, fit=87, headline="User", web_tier="user")
        await person(conn, env.project.id, fit=87, headline="Ege", email="ege@tin.example")
        await person(conn, env.project.id, fit=87, headline="Founder", email="max@claw.example")
        await person(conn, env.project.id, fit=87, headline="CTO at Partner", company="Partner Co")
    week_call = (
        "# Weekly sync\n\n## Summary\n\nThe team presented the new pricing page.\n"
        "Our fee is 5,000 a month.\n\n## Transcript\n\nMax: I love the explainer.\n"
    )
    env.storage.repo.edit(
        {wu.CONFIG_PATH: json.dumps({"not_leads": ["Partner Co", "@other.example"]}).encode()},
        message="client files",
    )
    env.home.edit(
        {
            "meetings/routing.json": json.dumps(
                {"team": ["tin.example"], "clients": {slug: ["claw.example"]}}
            ).encode(),
            "reports/weekly-update/slack.json": json.dumps(
                {"team": {"U0EGE": "Ege"}, "clients": {slug: ["C0CLAW", "C0GONE", "C0OURS"]}}
            ).encode(),
            f"meetings/{slug}/2026-12-09-weekly-sync.md": week_call.encode(),
            f"meetings/{slug}/2026-12-02-kickoff.md": (
                b"# Kickoff\n\n## Summary\n\nAgreed on three pages.\n\n"
                b"## Transcript\n\nNot carried for an earlier call.\n"
            ),
            f"meetings/{slug}/2026-11-20-intro.md": b"# Intro\n\nToo old.\n",
            "meetings/other/2026-12-09-call.md": b"# Another client\n",
        },
        message="team files",
    )
    env.slack.messages = {
        "C0CLAW": [
            [
                {
                    "ts": ts(datetime(2026, 12, 14, 3, tzinfo=UTC)),
                    "user": "U0MAX",
                    "text": "Monday news",
                    "replies": [],
                },
                {
                    "ts": ts(datetime(2026, 12, 9, 9, tzinfo=UTC)),
                    "user": "U0EGE",
                    "text": "Sent the 86 sources to <@U0MAX>",
                    "replies": [
                        {"user": "U0MAX", "text": "Thanks <@U0EGE>"},
                        {"user": "U0EGE", "text": "Invoice for this month is attached"},
                        {"user": "U0EGE", "text": "token xoxb-1234567890-abcdefghij"},
                    ],
                },
            ],
            [{"ts": ts(datetime(2026, 12, 8, 9, tzinfo=UTC)), "user": "B0BOT", "text": "Alert"}],
        ],
        "C0GONE": IntegrationAuthorizationError("not_in_channel"),
        "C0OURS": [[{"ts": ts(datetime(2026, 12, 9, tzinfo=UTC)), "user": "U0EGE", "text": "x"}]],
    }
    env.slack.ours = {"C0OURS"}

    await env.acts.prepare(str(env.run_id))
    await env.acts.gather(str(env.run_id))
    pack = await pack_of(db, env)

    metrics = json.loads(pack["metrics.json"])
    assert metrics["series"]["leads"][-1] == 1
    people_pack = json.loads(pack["people.json"])
    assert people_pack["not_counted_this_week"] == {
        "a customer": 1,
        "already uses the product": 1,
        "the team": 1,
        "the client's own team": 1,
        "on config.json's not_leads": 1,
    }

    meetings = pack["meetings.md"].decode()
    assert "## Calls in the week" in meetings and "I love the explainer" in meetings
    assert "5,000" not in meetings
    assert "Agreed on three pages" in meetings and "Not carried" not in meetings
    assert "Too old" not in meetings and "Another client" not in meetings

    slack = pack["slack.md"].decode()
    lines = slack.splitlines()
    alert = next(n for n, line in enumerate(lines) if "a bot: Alert" in line)
    sent = next(n for n, line in enumerate(lines) if "Sent the 86 sources to @someone" in line)
    assert alert < sent and "team (Ege)" in lines[sent]
    assert "  - reply · client: Thanks @Ege" in slack
    assert "(after the week) · client: Monday news" in slack
    assert "Invoice" not in slack and "xoxb-1234" not in slack and "[redacted]" in slack
    # A channel only the team is in is never read: the writer writes for the client.
    assert "C0OURS" not in {r[1] for r in env.slack.read}
    # Read through the team's Slack, from the week's Monday in the client's time zone.
    assert {r[0] for r in env.slack.read} == {env.team}
    assert env.slack.read[0][2] == datetime(2026, 12, 6, 21, tzinfo=UTC).timestamp()
    readme = pack["README.md"].decode()
    assert "- meetings: ok: 1 in the week" in readme
    assert "- slack: ok: 1 of 3 channels; C0GONE: not connected" in readme
    assert "C0OURS: not shared with the client, left out" in readme


async def test_a_second_run_over_the_same_unchanged_week_publishes_nothing_new(db):
    # code.storage refuses an empty commit: a rerun whose pack matches what is in Files
    # must not try to write it again, and goes on with the head as it is.
    env = await setup(db)
    await env.acts.prepare(str(env.run_id))
    await env.acts.gather(str(env.run_id))
    first = (await db.get_effect(f"weekly:{env.run_id}:pack")).result
    again = await run(db, env.project.id, wu.KEY, status="pending", inputs={})
    await db.pool.execute(
        "UPDATE workflow_runs SET created_at = $2, review_required = true WHERE id = $1",
        again,
        CREATED,
    )
    env.traffic.days.clear()
    writes = env.home.writes
    assert writes
    await env.acts.prepare(str(again))
    await env.acts.gather(str(again))
    second = (await db.get_effect(f"weekly:{again}:pack")).result
    assert env.home.writes == writes
    assert second["canonical_commit_sha"] == first["canonical_commit_sha"]
