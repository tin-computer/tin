"""intel.sources_seed's source checks: configs read as intel.daily reads them, live reads with
Tin's own fetchers, blocked sources told apart from wrong ones, bounded answers and grants."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from intel_client_fakes import FIXTURES, FakeReader, rss_reader

from tin_lite import intel_sources_tools as tools
from tin_lite.intel_fetch.http import Response

NOW = datetime(2026, 11, 24, 13, 0, tzinfo=UTC)


class FakePool:
    def __init__(self) -> None:
        self.n = 0

    async def fetchval(self, sql, key, n):
        self.n += n
        return self.n


class FakeDatabase:
    def __init__(self, capabilities, provider=tools.PROVIDER) -> None:
        self.pool = FakePool()
        self.grant = SimpleNamespace(
            provider_key=provider,
            capabilities=tuple(capabilities),
            run_id=uuid4(),
            project_id=uuid4(),
        )

    async def authorize_run_tool_grant(self, *, token, capability=None):
        if capability is not None and capability not in self.grant.capabilities:
            return None
        return self.grant


def runtime(limit=400, provider=tools.PROVIDER):
    return SimpleNamespace(
        database=FakeDatabase(tools.capabilities(limit), provider=provider), integrations=None
    )


def rss_config():
    return json.loads((FIXTURES / "rss-sources.json").read_text())


async def check(rt, **kwargs):
    kwargs.setdefault("file", "rss")
    kwargs.setdefault("config", rss_config())
    kwargs.setdefault("live", True)
    kwargs.setdefault("reader_factory", lambda agent: rss_reader())
    return await tools.check(rt, None, token="t", now=NOW, **kwargs)  # noqa: S106 — a test grant


def test_capabilities_carry_the_counts_the_channel_and_the_seed():
    found = tools.capabilities(300, max_x_searches=120, slack_channel="C0123", x_list_seed=True)
    assert tools.PROBE_CAPABILITY in found
    assert "intel.sources.probe.limit.300" in found
    assert "x.search" in found and "x.search.limit.120" in found
    assert "slack.history.read" in found and "slack.channel.C0123" in found
    assert tools.SEED_CAPABILITY in found
    bare = tools.capabilities(10)
    assert "x.search" not in bare and tools.SEED_CAPABILITY not in bare
    assert not any(c.startswith("slack.") for c in bare)
    with pytest.raises(ValueError):
        tools.capabilities(10, slack_channel="#general")


async def test_without_live_it_checks_every_source_and_names_problems():
    config = rss_config()
    config["sources"].append({"id": "bad", "name": "Bad", "method": "html_links", "url": "x"})
    config["sources"].append(
        {
            "id": "regex",
            "name": "Old",
            "method": "sitemap",
            "url": "https://a.example/s.xml",
            "url_pattern": ".*",
        }
    )
    answer = await check(runtime(), config=config, live=False)
    assert answer["ready"] == 5
    errors = {p["id"]: p["error"] for p in answer["problems"]}
    assert "public http(s)" in errors["bad"]
    assert "regex" in errors["regex"]


async def test_live_reads_each_source_with_its_own_items_and_titles():
    answer = await check(runtime())
    by_id = {s["id"]: s for s in answer["sources"]}
    assert set(by_id) == {s["id"] for s in rss_config()["sources"]}
    weekly = by_id["health-weekly"]
    # A month of the feed, not the daily run's one day.
    assert weekly["status"] == "ok" and weekly["items"] >= weekly["items_7d"] >= 3
    assert weekly["days_read"] == tools.FEED_DAYS
    assert weekly["titles"] and weekly["titles"][0].startswith("2026-11-")
    assert len(json.dumps(answer).encode()) <= tools.ANSWER_BYTES


async def test_a_site_that_refuses_tins_servers_is_blocked_not_empty():
    fixtures = rss_reader()

    def route(url):
        if "feeds.example/health.xml" in url:
            return Response(403, b"<title>Just a moment...</title>", url, "HTTP 403")
        return fixtures.route(url)

    answer = await check(
        runtime(), only=["health-weekly"], reader_factory=lambda a: FakeReader(route)
    )
    [source] = answer["sources"]
    assert source["status"] == "blocked"
    assert source["http"] == 403


def test_blocked_reads_status_codes_and_challenge_pages():
    assert tools.blocked({"status": "failed", "http": 429})
    assert tools.blocked({"status": "failed", "http": None, "error": "Attention Required"})
    assert tools.blocked({"status": "failed", "http": None, "error": "FetchError: HTTP 403: no"})
    assert not tools.blocked({"status": "failed", "http": 404, "error": "HTTP 404"})
    assert not tools.blocked({"status": "empty", "http": 403})


async def test_live_reads_are_bounded_per_call_and_per_run():
    config = rss_config()
    config["sources"] = [
        {**config["sources"][0], "id": f"feed-{i}", "name": f"Feed {i}"} for i in range(21)
    ]
    with pytest.raises(tools.Refused, match="at most 20"):
        await check(runtime(), config=config)
    rt = runtime(limit=6)
    await check(rt)
    with pytest.raises(tools.Refused, match="Tin's limit"):
        await check(rt)


async def test_only_this_provider_s_grant_checks_sources():
    with pytest.raises(tools.Refused, match="no source checks"):
        await check(runtime(provider="tin.x"))


async def test_files_and_configs_are_checked_before_anything_runs():
    with pytest.raises(tools.Refused, match='"rss" or "hn-reddit"'):
        await check(runtime(), file="world")
    with pytest.raises(tools.Refused, match="JSON object"):
        await check(runtime(), config=["not", "an", "object"])
    answer = await check(runtime(), config="{not json", live=False)
    assert answer["ready"] == 0
    assert "not valid JSON" in answer["problems"][0]["error"]


async def test_hn_reddit_configs_expand_as_the_daily_run_expands_them():
    config = {
        "hn": {"queries": [{"q": "SOC 2", "tags": ["story"]}, {"q": "", "tags": ["story"]}]},
        "reddit": {"subreddits": [{"name": "soc2", "all_posts": True}, {"name": "r/bad"}]},
    }
    answer = await check(runtime(), file="hn-reddit", config=config, live=False)
    assert answer["ready"] == 2
    assert len(answer["problems"]) == 2


def test_slack_pages_keep_every_message_and_fit_the_budget():
    messages = [
        {
            "ts": f"1700000{i:03d}.000100",
            "user": "U1",
            "text": "x" * 4000,
            "replies": [{"user": "U2", "text": "y" * 4000}] * 20,
        }
        for i in range(15)
    ]
    page = tools._slack_fit(messages)
    assert len(page) == 15
    assert len(json.dumps(page).encode()) <= tools.SLACK_ANSWER_BYTES


class SetupConn:
    def __init__(self, row) -> None:
        self.row = row

    async def fetchrow(self, sql, project_id):
        return self.row


async def test_only_the_channel_an_operator_set_in_the_clients_slack_is_read():
    project_id = uuid4()
    own = {
        "slack_channel_id": "C0CLIENT",
        "slack_channel_name": "tin",
        "slack_via_client": True,
        "x_list_id": None,
    }
    assert await tools.readable_channel(SetupConn(own), project_id, "C0CLIENT") == "C0CLIENT"
    # Any other channel the project's Slack connection can see is not read.
    assert await tools.readable_channel(SetupConn(own), project_id, "C0OTHER") is None
    # A channel in Tin's own Slack, or a client no operator set up, is never read here.
    hosts = {**own, "slack_via_client": False}
    assert await tools.readable_channel(SetupConn(hosts), project_id, "C0CLIENT") is None
    assert await tools.readable_channel(SetupConn(None), project_id, "C0CLIENT") is None
    assert await tools.readable_channel(SetupConn(own), project_id, "") is None
