"""One problem, one issue and one Slack message (ops_issues.py), the morning digest
(ops_digest.py), the watcher's pulse and the team's tools (ops_mcp.py)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from disposable_db import migrated_database
from fastapi import FastAPI
from intel_fixtures import project
from mcp.server.mcpserver.exceptions import ToolError
from ops_fixtures import client, scheduled

from tin_lite import ops_digest, ops_issues, ops_mcp
from tin_lite.api import router
from tin_lite.integrations import IntegrationDeliveryRefusedError
from tin_lite.ops_issues import Problem

CHANNEL = "C0OPS0001"
NOW = datetime(2026, 12, 11, 1, 0, tzinfo=UTC)
MIN = timedelta(minutes=1)


@pytest.fixture
async def db():
    async with migrated_database(max_size=5) as database:
        yield database


class Slack:
    def __init__(self):
        self.posts, self.edits, self.refuse = [], [], False

    async def post(self, project_id, *, channel_id, text, blocks):
        if self.refuse:
            raise IntegrationDeliveryRefusedError("Slack refused the message", status=200)
        self.posts.append((text, blocks))
        return f"1765000000.{len(self.posts):06d}"

    async def update(self, project_id, *, channel_id, ts, text, blocks):
        if self.refuse:
            raise IntegrationDeliveryRefusedError("Slack refused the edit", status=200)
        self.edits.append((ts, text, blocks))


class Ops:
    """The issue store with one check, `check`, whose problems a test sets."""

    def __init__(self, db, host):
        self.db, self.slack = db, Slack()
        self.settings = SimpleNamespace(intel_host_project_id=host, ops_slack_channel=CHANNEL)

    async def see(self, *problems, now=NOW, source="check"):
        await ops_issues.reconcile(self.db, {source: list(problems)}, now=now)
        out = await ops_issues.publish(
            self.db,
            self.slack,
            target=lambda check: ops_issues.target(self.settings, check),
            tz=ops_issues.zone(self.settings),
            now=now,
        )
        await ops_issues.beat(self.db, now=now, posted=out.values())
        return out

    async def rows(self):
        return await self.db.pool.fetch("SELECT * FROM ops_issues ORDER BY number")


@pytest.fixture
async def ops(db):
    return Ops(db, await project(db))


def problem(subject="a", title="Reddit gives nothing", **extra):
    return Problem("source", subject, title, extra.pop("detail", "HTTP 500"), "fix it", **extra)


async def test_one_problem_is_one_message_that_is_edited_and_closed(ops):
    await ops.see(problem(clients=("Cruvo", "Harla"), urgent=True))
    text, blocks = ops.slack.posts[0]
    assert text.startswith("Urgent: Reddit gives nothing")
    said = json.dumps(blocks, ensure_ascii=False)
    assert "Clients: Cruvo, Harla" in said and "To fix: fix it" in said
    assert "Issue 1 · since Dec 11, 04:00" in said  # Istanbul's clock
    # Nothing changed: no edit, no new post, however many days go by.
    await ops.see(problem(clients=("Cruvo", "Harla"), urgent=True), now=NOW + timedelta(days=2))
    assert len(ops.slack.posts) == 1 and ops.slack.edits == []
    # Its words changed twice within half an hour: one edit.
    for minutes in (0, 5):
        await ops.see(
            problem(detail=f"HTTP {minutes}"), now=NOW + timedelta(days=2) + minutes * MIN
        )
    assert len(ops.slack.edits) == 1
    # Gone for two passes: closed at once, whatever was edited last.
    for minutes in (10, 15):
        await ops.see(now=NOW + timedelta(days=2) + minutes * MIN)
    assert ops.slack.edits[-1][1].startswith("Fixed after 2 days: Reddit gives nothing")
    await ops.see(now=NOW + timedelta(days=3))
    assert len(ops.slack.edits) == 2 and len(ops.slack.posts) == 1


async def test_a_problem_that_comes_back(ops):
    await ops.see(problem())
    for minutes in (5, 10):
        await ops.see(now=NOW + minutes * MIN)
    # Within two hours: the same message, no new one.
    await ops.see(problem(), now=NOW + 60 * MIN)
    assert len(ops.slack.posts) == 1
    assert "opened 2 times" in json.dumps(ops.slack.edits[-1][2])
    for minutes in (65, 70):
        await ops.see(now=NOW + minutes * MIN)
    # Within a week: the same number, told again.
    await ops.see(problem(), now=NOW + timedelta(days=3))
    assert len(ops.slack.posts) == 2 and "Issue 1" in json.dumps(ops.slack.posts[-1][1])
    for minutes in (5, 10):
        await ops.see(now=NOW + timedelta(days=3) + minutes * MIN)
    # Later than that it is a new one.
    await ops.see(problem(), now=NOW + timedelta(days=12))
    assert [row["state"] for row in await ops.rows()] == ["resolved", "open"]
    assert len(ops.slack.posts) == 3


async def test_what_happened_once_closes_without_being_called_fixed(ops):
    await ops.see(problem(event=True))
    for minutes in (5, 10):
        await ops.see(now=NOW + minutes * MIN)
    [row] = await ops.rows()
    assert (row["state"], row["resolution"]) == ("resolved", "quiet")
    assert len(ops.slack.posts) == 1 and ops.slack.edits == []


async def test_a_stale_problem_closes_without_being_called_fixed(ops):
    await ops.see(problem())
    await ops.see(problem(stale=True), now=NOW + timedelta(days=3))
    assert ops.slack.edits[-1][1].startswith("Closed, not seen again: Reddit")


async def test_a_problem_that_has_to_last_is_nobodys_until_it_did(ops):
    held = problem(hold=timedelta(hours=1))
    await ops.see(held)
    await ops.see(held, now=NOW + 30 * MIN)
    assert ops.slack.posts == [] and await ops_issues.listed(ops.db) == []
    await ops.see(now=NOW + 35 * MIN)
    assert await ops.rows() == []
    await ops.see(held, now=NOW + 40 * MIN)
    await ops.see(held, now=NOW + 100 * MIN)
    assert len(ops.slack.posts) == 1


async def test_old_news_opens_nothing_and_an_unsure_check_changes_nothing(ops):
    await ops.see(problem(opens=False))
    assert await ops.rows() == []
    await ops.see(problem())
    unsure = Problem("source", "a", "", "", opens=False)
    for hours in (1, 2, 3):
        await ops.see(unsure, now=NOW + timedelta(hours=hours))
    [row] = await ops.rows()
    assert row["state"] == "open" and row["title"] == "Reddit gives nothing"
    assert ops.slack.edits == []


async def test_a_crashed_check_closes_nothing_and_a_removed_one_does(ops):
    await ops.see(problem())
    other = {"other": []}
    for minutes in (5, 10, 15):
        await ops_issues.reconcile(ops.db, other, now=NOW + minutes * MIN, known=("check",))
    assert [row["state"] for row in await ops.rows()] == ["open"]
    await ops_issues.reconcile(ops.db, other, now=NOW + 20 * MIN)
    assert [row["resolution"] for row in await ops.rows()] == ["quiet"]


async def test_digest_items_stay_out_of_slack_until_they_matter(ops):
    await ops.see(problem(level="digest"))
    assert ops.slack.posts == [] and len(await ops.rows()) == 1
    await ops.see(problem(), now=NOW + 5 * MIN)
    assert len(ops.slack.posts) == 1


async def test_a_flood_is_posted_a_few_at_a_time_urgent_first(ops):
    many = [problem(str(n), f"Problem {n}") for n in range(14)] + [
        problem("z", "The worst", urgent=True)
    ]
    await ops.see(*many)
    assert len(ops.slack.posts) == ops_issues.POSTS_A_PASS
    assert ops.slack.posts[0][0].startswith("Urgent: The worst")
    await ops.see(*many, now=NOW + 5 * MIN)
    assert len(ops.slack.posts) == 15


async def test_two_processes_post_an_issue_once(ops):
    await ops_issues.reconcile(ops.db, {"check": [problem()]}, now=NOW)
    [row] = await ops.rows()
    await ops.see(problem())
    # The other process read the row before the first one marked it.
    await ops.db.pool.execute("UPDATE ops_issues SET posted_at = NULL, message_ts = NULL")
    assert await ops.see(problem()) == {row["number"]: "already"}
    assert len(ops.slack.posts) == 1
    assert (await ops.rows())[0]["message_ts"] == "1765000000.000001"


async def test_a_snooze_keeps_quiet_until_its_date(ops):
    await ops.see(problem(level="digest"))
    until = NOW + timedelta(days=2)
    assert await ops_issues.snooze(ops.db, 1, until=until, reason="held on purpose")
    await ops.see(problem(), now=NOW + timedelta(days=1))
    assert ops.slack.posts == []
    await ops.see(problem(), now=NOW + timedelta(days=2, hours=1))
    assert len(ops.slack.posts) == 1
    assert await ops_issues.snooze(ops.db, 99, until=until, reason="x") is None


# The pulse.


async def test_the_pulse_says_what_is_wrong_with_the_watcher(ops):
    async def pulse(now):
        return await ops_issues.pulse(ops.db, ops.settings, now=now)

    assert await pulse(NOW) == "late"  # no pass ever finished
    await ops.see()
    assert await pulse(NOW + 5 * MIN) == "ok"
    assert await pulse(NOW + 25 * MIN) == "late"
    ops.slack.refuse = True
    for minutes in (30, 35, 50):
        await ops.see(problem(), now=NOW + minutes * MIN)
    assert await pulse(NOW + 51 * MIN) == "slack"
    # Slack refused it for hours; another day it is tried under a new key and gets through.
    ops.slack.refuse = False
    tomorrow = NOW + timedelta(days=1)
    await ops.see(problem(), now=tomorrow)
    assert len(ops.slack.posts) == 1 and await pulse(tomorrow) == "ok"
    late = datetime(2026, 12, 12, 6, 31, tzinfo=UTC)  # 09:31 in Istanbul, and no digest
    await ops.see(problem(), now=late)
    assert await pulse(late) == "digest"
    await ops_digest.post_due(ops.db, ops.slack, ops.settings, now=late)
    assert await pulse(late) == "ok"


async def test_the_outside_check_reads_the_pulse(ops):
    app = FastAPI()
    app.include_router(router)
    app.state.settings = ops.settings
    app.state.runtime = SimpleNamespace(database=ops.db)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/healthz/ops")).status_code == 503
        now = datetime.now(UTC)
        await ops.see(now=now)
        await ops.db.pool.execute(
            "UPDATE ops_watch_state SET digest_day = $1",
            now.astimezone(ops_issues.zone(ops.settings)).date(),
        )
        assert (await client.get("/healthz/ops")).json() == {"status": "ok"}
        app.state.settings = SimpleNamespace(intel_host_project_id=None, ops_slack_channel=None)
        assert (await client.get("/healthz/ops")).json() == {"status": "off"}


# The digest.


async def test_the_digest_goes_out_once_each_morning_even_on_a_quiet_day(ops):
    nine = datetime(2026, 12, 11, 6, 0, tzinfo=UTC)

    async def due(now):
        return await ops_digest.post_due(ops.db, ops.slack, ops.settings, now=now)

    assert await due(nine - MIN) is None
    assert await due(nine) == "sent" and await due(nine + 5 * MIN) is None
    assert ops.slack.posts[0][0] == "Tin on Friday 11 December: nothing open"
    assert await due(nine + timedelta(days=1)) == "sent"


async def test_the_digest_says_what_clients_got_and_what_is_open(ops):
    db = ops.db
    now = datetime(2026, 12, 11, 6, 0, tzinfo=UTC)
    cruvo, harla = await client(db, "Cruvo", 1), await client(db, "Harla", 2)
    await client(db, "Paloma", 3)
    at = now - timedelta(hours=5)
    main = {"delivery": "main"}
    live = await scheduled(db, cruvo, "content.blog_post", at, inputs=main)
    brief = await scheduled(db, cruvo, "intel.daily", at)
    await db.pool.execute(
        """INSERT INTO intel_slack_posts (id, project_id, post_key, channel_id, status)
           VALUES ($1, $2, $3, 'C1', 'sent')""",
        uuid4(),
        cruvo,
        f"brief:{brief}",
    )
    failed = await scheduled(db, cruvo, "competitor.watch", at, status="failed")
    await scheduled(db, cruvo, "competitor.watch", at + 3 * MIN, retry_of=failed)
    await scheduled(db, harla, "content.blog_post", at, inputs=main)
    await scheduled(db, harla, "intel.daily", at)
    got, harlas, idle = await ops_digest.results(db, now=now, live={live})
    assert got.startswith("Cruvo: ") and set(got.split(": ")[1].split(", ")) == {
        "blog post published",
        "brief posted",
        "1 of 1 other run finished",
    }
    assert set(harlas.split(": ")[1].split(", ")) == {"blog post NOT published", "brief NOT posted"}
    assert idle == "Nothing scheduled: Paloma"
    assert await ops_digest.recovered(db, now=now) == 1
    await ops.see(
        problem(urgent=True),
        problem("b", "Held post"),
        problem("c", "Small", level="digest"),
        problem("d", "Once", event=True),
        now=now - timedelta(days=2),
    )
    await ops_issues.snooze(db, 2, until=now + timedelta(days=1), reason="on purpose")
    body = await ops_digest.build(db, tz=ops_issues.zone(ops.settings), now=now)
    said = json.dumps(body, ensure_ascii=False)
    assert "1 open" in body["text"]
    assert "1. Urgent: Reddit gives nothing, 2 days" in said
    assert "Smaller, only listed here" in said and "Snoozed: 2 until Dec 12, 09:00" in said
    assert "Once" not in said and "1 failed runs went through" in said
    assert len(body["blocks"]) <= 50


# The team's tools.


class Server:
    def __init__(self):
        self.tools, self.hidden = {}, None

    def hide_unless(self, names, allowed):
        self.hidden = names

    def tool(self):
        return lambda fn: self.tools.setdefault(fn.__name__, fn)


async def test_the_team_lists_and_snoozes_issues_and_nobody_else(ops):
    team = await project(ops.db, "Tin Computer")
    who = SimpleNamespace(subject="user_inteltest", client_id="client")
    server = Server()

    async def caller():
        return who

    ops_mcp.register_ops_tools(
        server,
        runtime=lambda: SimpleNamespace(database=ops.db),
        settings=SimpleNamespace(work_team_project_id=team),
        caller=caller,
    )
    listing, snoozing = server.tools["list_ops_issues"], server.tools["snooze_ops_issue"]
    assert server.hidden == {"list_ops_issues", "snooze_ops_issue"}
    await ops.see(*[problem(str(n), f"P{n}", detail="x" * 1900) for n in range(12)], now=NOW)
    first = await listing()
    assert first["total"] == 12 and first["next"] == len(first["issues"]) < 12
    assert len(json.dumps(first)) < 20_000
    rest = await listing(offset=first["next"])
    assert len(first["issues"]) + len(rest["issues"]) == 12 and "next" not in rest
    [one] = (await listing(number=3))["issues"]
    assert one["title"] == "P2" and one["state"] == "open" and one["check"] == "source"

    day = (datetime.now(UTC) + timedelta(days=3)).date().isoformat()
    slept = await snoozing(3, until=day, reason="held on purpose")
    assert slept["state"] == "snoozed" and slept["snooze_reason"] == "held on purpose"
    assert (await snoozing(3))["state"] == "open"
    for bad in (
        {"until": day},
        {"until": "2020-01-01", "reason": "x"},
        {"until": "soon", "reason": "x"},
        {"until": (date.today() + timedelta(days=200)).isoformat(), "reason": "x"},
    ):
        with pytest.raises(ToolError, match="invalid"):
            await snoozing(3, **bad)
    with pytest.raises(ToolError, match="not_found"):
        await snoozing(99)

    who.subject = "user_outsider"
    for call in (listing(), snoozing(3)):
        with pytest.raises(ToolError, match="forbidden"):
            await call
