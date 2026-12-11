"""client.weekly_update's steps against Postgres and an in-memory code.storage history.

Synthetic client and data; every provider is a fake. The writer child is stood in for by a
succeeded run whose document is in the project's files.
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

from tin_lite import people_records
from tin_lite import weekly_update as wu
from tin_lite.integrations import IntegrationAuthorizationError
from tin_lite.weekly_update_activities import WeeklyUpdateActivities, check_parent

CREATED = datetime(2026, 12, 14, 5, 0, tzinfo=UTC)  # Monday 08:00 in Istanbul
MONDAY = date(2026, 12, 7)
COMPANY = b"# Claw Messenger\n\n## 7. Hard rules\n\nNever name a customer.\n"


@pytest.fixture
async def db():
    async with migrated_database(max_size=8) as database:
        yield database


class Slack:
    def __init__(self, refuse_thread=False):
        self.posts = []
        self.refuse_thread = refuse_thread

    async def post(self, project_id, *, channel_id, text, blocks, thread_ts=None):
        self.posts.append(
            {"channel": channel_id, "text": text, "blocks": blocks, "thread_ts": thread_ts}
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


async def setup(db, *, destinations=True, inputs=None):
    storage = Storage()
    storage.repo.id = f"projects/{uuid4().hex}"
    project = await db.create_project(name="Claw", state_repo_id=storage.repo.id)
    await db.pool.execute(
        "UPDATE projects SET timezone = 'Europe/Istanbul' WHERE id = $1", project.id
    )
    storage.repo.edit({"company.md": COMPANY}, message="client files")
    await db.pool.execute(
        "INSERT INTO work_clients (project_id, slug, name) VALUES ($1, $2, 'Claw Messenger')",
        project.id,
        f"claw-{uuid4().hex[:8]}",
    )
    run_id = await run(db, project.id, wu.KEY, status="pending", inputs=inputs or {})
    await db.pool.execute(
        "UPDATE workflow_runs SET created_at = $2, summary_destinations = $3::jsonb WHERE id = $1",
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
            work_team_project_id=None,
        ),
        integrations=SimpleNamespace(
            slack=slack, agent_traffic=traffic, posthog=posthog, search_console_analytics=gsc
        ),
    )
    return SimpleNamespace(
        acts=acts, storage=storage, project=project, run_id=run_id, slack=slack, traffic=traffic
    )


async def people(db, project_id):
    """Two people who match the buyer and one who doesn't, active in the reported week."""
    async with db.pool.acquire() as conn:
        await people_records.ensure_fields(conn, project_id)
        for fit, headline in ((4, "Head of Support at Lorry"), (3, "CTO at Fleet"), (1, "Student")):
            record = uuid4()
            await conn.execute(
                "INSERT INTO records (id, project_id, type, source, created_at) "
                "VALUES ($1, $2, 'person', 'test', $3)",
                record,
                project_id,
                datetime(2026, 10, 1, tzinfo=UTC),
            )
            for field, text, number in (
                ("icp_fit", None, fit),
                ("headline", headline, None),
                ("name", "Never Shown", None),
            ):
                await conn.execute(
                    "INSERT INTO record_values (project_id, record_id, field, value_text, "
                    "value_number, set_by_kind, set_by) VALUES ($1, $2, $3, $4, $5, 'run', 'x')",
                    project_id,
                    record,
                    field,
                    text,
                    number,
                )
            await conn.execute(
                "INSERT INTO record_events (id, project_id, record_id, kind, event_key, "
                "occurred_at) VALUES ($1, $2, $3, 'visited', $4, $5)",
                uuid4(),
                project_id,
                record,
                f"visit:{record}",
                datetime(2026, 12, 9, 12, tzinfo=UTC),
            )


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


def update_document() -> str:
    update = {
        "header": "Claw Messenger, week of Dec 7",
        "highlights": [
            {"text": f"Highlight {n} with 9 warm leads.", "bold": "9 warm leads", "source": "m"}
            for n in range(5)
        ],
        "lowlights": [{"text": "Clicks fell to 70.", "bold": "fell to 70"}],
        "work_done": [{"text": f"Work {n}."} for n in range(5)],
    }
    return f"## Notes\n\nAll from the pack.\n\n```json\n{json.dumps(update)}\n```\n"


async def writer_succeeded(db, env, document: str | None):
    """Stand in for the writer: a succeeded child run whose document is in Files."""
    child = await run(db, env.project.id, wu.WRITER_KEY + "_judge", status="succeeded")
    path = f"reports/weekly-update/{child}.md"
    if document is not None:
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


async def test_the_week_is_read_written_published_and_posted(db):
    env = await setup(db)
    await people(db, env.project.id)
    await work(db, env.project.id)
    acts = env.acts

    assert await acts.prepare(str(env.run_id)) == {"week_start": "2026-12-07"}
    pinned = (await db.get_effect(f"weekly:{env.run_id}:prepare")).result
    assert pinned["client_name"] == "Claw Messenger"
    assert pinned["destinations"] == [{"channel_id": "C0GROWTH", "channel_name": "g"}]

    await acts.gather(str(env.run_id))
    pack = (await db.get_effect(f"weekly:{env.run_id}:pack")).result
    tree = files_at(env.storage, pack["canonical_commit_sha"])
    metrics = json.loads(tree[wu.pack_path(MONDAY, "metrics.json")][1])
    assert len(metrics["series"]["visits"]) == 13
    # Weeks that ended before Tin Analytics was connected (Nov 1) have no data, not zeros.
    assert metrics["series"]["visits"][:7] == [None] * 7 and metrics["series"]["visits"][-1]
    assert metrics["series"]["warm_leads"][-1] == 2
    assert metrics["series"]["google_clicks"][-1] == 70
    assert metrics["series"]["ai_feature_impressions"][-1] == 700
    assert metrics["series"]["posthog_visitors"][-1] == 300
    assert metrics["sources"]["site"] == "ok"
    search = json.loads(tree[wu.pack_path(MONDAY, "search.json")][1])
    assert search["new_top_10_queries"][0]["key"] == "pricing"
    assert search["ai_feature_queries_this_week"].startswith("not connected")
    people_pack = tree[wu.pack_path(MONDAY, "people.json")][1].decode()
    assert "Head of Support at Lorry" in people_pack and "Never Shown" not in people_pack
    assert "Student" not in people_pack
    work_pack = json.loads(tree[wu.pack_path(MONDAY, "work.json")][1])
    assert [item["number"] for item in work_pack["work_items"]] == [1]
    assert work_pack["log"][0]["text"] == "Sent 20 outreach emails"
    site = json.loads(tree[wu.pack_path(MONDAY, "site.json")][1])
    assert "requests" not in site
    readme = tree[wu.pack_path(MONDAY, "README.md")][1].decode()
    assert "- meetings: no meetings folder for this client" in readme

    # A retry reads nothing again.
    asked = len(env.traffic.days)
    await acts.gather(str(env.run_id))
    assert len(env.traffic.days) == asked

    await writer_succeeded(db, env, update_document())
    assert await acts.collect(str(env.run_id)) == {"highlights": 5, "unusable": False}
    await acts.publish(str(env.run_id))
    published = (await db.get_effect(f"weekly:{env.run_id}:publish")).result
    tree = files_at(env.storage, published["canonical_commit_sha"])
    text = tree["reports/weekly-update/2026-12-07/update.md"][1].decode()
    assert text.startswith("# Claw Messenger, week of Dec 7")
    assert "https://app.example/api/procedure-screenshots/" in text
    record = json.loads(tree["reports/weekly-update/2026-12-07/update.json"][1])
    assert [p["metric"] for p in record["chart"]["panels"]] == ["visits", "warm_leads"]
    png = await db.pool.fetchval(
        "SELECT png FROM procedure_screenshots WHERE run_id = $1", env.run_id
    )
    assert png.startswith(b"\x89PNG")

    assert await acts.post(str(env.run_id)) == {"outcome": "sent"}
    top, thread = env.slack.posts
    assert top["thread_ts"] is None and top["blocks"][1]["type"] == "image"
    assert thread["thread_ts"] == "1765700000.000101"
    assert thread["blocks"][0]["text"]["text"].startswith("*Work done*")
    # Posted once: a retry finds both posts recorded.
    assert await acts.post(str(env.run_id)) == {"outcome": "already"}
    assert len(env.slack.posts) == 2

    await acts.finish(str(env.run_id))
    finished = await db.get_run(env.run_id)
    assert finished.status.value == "succeeded"
    assert finished.artifact_path == "reports/weekly-update/2026-12-07/update.md"


async def test_an_unpostable_update_is_kept_and_not_posted(db):
    env = await setup(db)
    acts = env.acts
    await acts.prepare(str(env.run_id))
    await acts.gather(str(env.run_id))
    # A plausible but unusable writer result: the JSON is there, its highlights are empty.
    await writer_succeeded(db, env, '```json\n{"header": "x", "highlights": []}\n```\n')
    assert await acts.collect(str(env.run_id)) == {"highlights": 0, "unusable": True}
    await acts.publish(str(env.run_id))
    assert await acts.post(str(env.run_id)) == {"outcome": "not_postable"}
    assert env.slack.posts == []
    await acts.finish(str(env.run_id))
    finished = await db.get_run(env.run_id)
    assert finished.status.value == "succeeded"
    published = (await db.get_effect(f"weekly:{env.run_id}:publish")).result
    text = files_at(env.storage, published["canonical_commit_sha"])[finished.artifact_path][1]
    assert b"Not posted: the writer's update has no highlights" in text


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
    await env.acts.prepare(str(env.run_id))
    await env.acts.gather(str(env.run_id))
    await writer_succeeded(db, env, update_document())
    await env.acts.collect(str(env.run_id))
    await env.acts.publish(str(env.run_id))
    assert await env.acts.post(str(env.run_id)) == {"outcome": "no_destination"}

    from tin_lite.workflow_inputs import WorkflowInputError

    current = await setup(db, inputs={"week_of": "2026-12-14"})
    with pytest.raises(WorkflowInputError, match="hasn't ended"):
        await current.acts.prepare(str(current.run_id))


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
