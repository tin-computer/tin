"""The run tools intel.sources_seed's agent uses to choose a client's sources.

A procedure that declares `intel_sources` gets one run-tool grant (provider `tin.intel_sources`)
carrying three things, because one sandbox carries exactly one grant:

- `check_sources`: Tin's own source checks and, when asked, a live read of each source with
  Tin's own fetchers (intel_fetch), on the switchboard. Daily intelligence reads from there, so
  a source that refuses the switchboard's address is seen here exactly as the daily run will
  see it, and is labelled `blocked` rather than `empty`. Those labels are what a later move to a
  residential proxy is judged by, so they are kept apart from ordinary failures.
- `search_x`, through Tin's own X web session (x_search_tools), counted against the grant.
- `read_client_slack`, the one Slack channel the run names, through the project's own Slack
  connection (slack_connection.history). The channel is pinned in the grant, never chosen by
  the agent.

The counts are runaway guards. Everything a source returns is untrusted data; the agent gets
titles and counts, never instructions.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from tin_lite import intel_daily, intel_store
from tin_lite.intel_fetch import config as source_config
from tin_lite.intel_fetch import group, run_sources
from tin_lite.intel_fetch.http import PublicReader
from tin_lite.intel_fetch.items import Window

logger = logging.getLogger(__name__)

PROVIDER = "tin.intel_sources"
PROBE_CAPABILITY = "intel.sources.probe"
PROBE_LIMIT_PREFIX = "intel.sources.probe.limit."
SLACK_CAPABILITY = "slack.history.read"
SEED_CAPABILITY = "x.list.seed"
SLACK_CHANNEL_PREFIX = "slack.channel."
CHANNEL = re.compile(r"^[A-Z0-9]{1,32}$")

FILES = {"rss": intel_daily.RSS_PATH, "hn-reddit": intel_daily.HN_REDDIT_PATH}
MAX_CONFIG_BYTES = intel_daily.CONFIG_MAX_BYTES
# Sources one call reads live. A config of any size can be checked without reading.
MAX_LIVE = 20
# Feeds are read over 30 days; Hacker News and Reddit over 7, without their threads, because
# a busy subreddit's month is many pages.
FEED_DAYS = 30
DISCUSSION_DAYS = 7
SOURCE_SECONDS = 90
REDDIT_SECONDS = 150
CALL_SECONDS = 240
TITLES = 5
TITLE_CHARS = 140
# The answer stays under the harness's ~10 KB tool output.
ANSWER_BYTES = 8_500
SLACK_DAYS = 90
SLACK_PAGE = 15
SLACK_ANSWER_BYTES = 8_500

# What a refusal of the switchboard's address looks like: the status, or a challenge page.
BLOCKED_STATUS = frozenset({401, 403, 407, 429, 451})
HTTP_CODE = re.compile(r"\bHTTP ([0-9]{3})\b")
CHALLENGE = re.compile(
    r"(?i)captcha|cf-chl|just a moment|attention required|access denied|request blocked|"
    r"are you a robot|unusual traffic|perimeterx|datadome|akamai|incapsula"
)


class Refused(Exception):
    """A refusal the agent can act on, in one sentence."""


async def readable_channel(conn, project_id, requested: Any) -> str | None:
    """The Slack channel this run may read, or None. Only the channel an operator set for the
    client in its own workspace (`tin-lite intel-channel --client-slack`), so a project member
    can't point the run at another channel the project's Slack connection can see."""
    if not isinstance(requested, str) or not requested:
        return None
    setup = await intel_store.client_setup(conn, project_id)
    if not setup or not setup.get("slack_via_client"):
        return None
    return requested if setup.get("slack_channel_id") == requested else None


def capabilities(
    max_probes: int,
    *,
    max_x_searches: int = 0,
    slack_channel: str | None = None,
    x_list_seed: bool = False,
) -> tuple[str, ...]:
    """The grant's capabilities: source checks with their pinned count, X search with its own
    when the procedure declares it, the run's Slack channel when it names one, and seeding the
    client's X List when an operator set the client up and it has none yet (intel_x_seed)."""
    found = [PROBE_CAPABILITY, f"{PROBE_LIMIT_PREFIX}{max_probes}"]
    if x_list_seed:
        found.append(SEED_CAPABILITY)
    if max_x_searches:
        from tin_lite.x_search_tools import X_SEARCH_CAPABILITY
        from tin_lite.x_search_tools import capabilities as x_capabilities

        found += [c for c in x_capabilities(max_x_searches) if c != X_SEARCH_CAPABILITY]
        found.append(X_SEARCH_CAPABILITY)
    if slack_channel:
        if not CHANNEL.fullmatch(slack_channel):
            raise ValueError("the Slack channel is not a channel ID")
        found += [SLACK_CAPABILITY, f"{SLACK_CHANNEL_PREFIX}{slack_channel}"]
    return tuple(found)


def _pinned(grant, prefix: str) -> str | None:
    for capability in grant.capabilities:
        if capability.startswith(prefix):
            return capability[len(prefix) :]
    return None


async def _grant(database, token: str, capability: str):
    grant = await database.authorize_run_tool_grant(token=token, capability=capability)
    if grant is None or grant.provider_key != PROVIDER:
        return None
    return grant


async def _count(database, run_id, n: int, limit: int) -> None:
    count = await database.pool.fetchval(
        """INSERT INTO effect_receipts (execution_key, operation, status, result)
           VALUES ($1, 'intel.sources.probe', 'started', jsonb_build_object('n', $2::int))
           ON CONFLICT (execution_key) DO UPDATE SET
               result = jsonb_build_object(
                   'n', COALESCE((effect_receipts.result->>'n')::int, 0) + $2::int),
               updated_at = now()
           RETURNING (result->>'n')::int""",
        f"intel-sources:{run_id}:probes",
        n,
    )
    if count > limit:
        raise Refused(
            f"this run has read {limit} sources live, Tin's limit for one run; check the rest "
            "without reading (live=false) and say which ones you couldn't read"
        )


def _parse(file: Any, config: Any) -> tuple[dict, list[dict]]:
    """The config as intel.daily reads it, and the problems that stop a file or a source."""
    if file not in FILES:
        raise Refused('file must be "rss" or "hn-reddit"')
    if isinstance(config, str):
        raw = config.encode()
    elif isinstance(config, dict):
        raw = json.dumps(config).encode()
    else:
        raise Refused("config must be the file's JSON object")
    if len(raw) > MAX_CONFIG_BYTES:
        raise Refused(f"the config is over {MAX_CONFIG_BYTES // 1000} KB; split it")
    try:
        combined, problems = intel_daily.combine({FILES[file]: raw})
    except intel_daily.ConfigMissing:
        raise Refused("the config is empty") from None
    ready, skipped = source_config.select(combined, intel_daily.SCOPE)
    return {**combined, "sources": ready}, [*problems, *skipped]


def blocked(status: dict) -> bool:
    """Whether a source's failure is the site refusing the switchboard rather than the source
    being wrong: the status code, or a challenge page in the error."""
    if status.get("status") != "failed":
        return False
    code = status.get("http")
    if isinstance(code, int) and code in BLOCKED_STATUS:
        return True
    # A failed read keeps its status code only in the error's text ("FetchError: HTTP 403").
    error = str(status.get("error") or "")
    found = HTTP_CODE.search(error)
    if found and int(found.group(1)) in BLOCKED_STATUS:
        return True
    return bool(CHALLENGE.search(error))


def _when(item: dict) -> datetime | None:
    value = item.get("published_at")
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def _summary(src: dict, items: list[dict], status: dict, now: datetime, titles: int) -> dict:
    week = now - timedelta(days=7)
    dated = sorted(
        ((_when(item), item) for item in items), key=lambda pair: pair[0] or now, reverse=True
    )
    found: dict[str, Any] = {
        "id": src["id"],
        "method": src["method"],
        "status": "blocked" if blocked(status) else status["status"],
        "days_read": DISCUSSION_DAYS if src["method"] in {"hn", "reddit"} else FEED_DAYS,
        "items": len(items),
        "items_7d": sum(1 for when, _item in dated if when is None or when >= week),
    }
    code = status.get("http") or (
        int(m.group(1)) if (m := HTTP_CODE.search(str(status.get("error") or ""))) else None
    )
    if code:
        found["http"] = code
    if status.get("error"):
        found["error"] = str(status["error"])[:200]
    if status.get("excluded_outlets"):
        found["excluded"] = status["excluded_outlets"]
    found["titles"] = [
        " · ".join(
            part
            for part in (
                when.date().isoformat() if when else "undated",
                str(item.get("source") or "")[:40] if src["method"] == "google_news" else "",
                re.sub(r"\s+", " ", str(item.get("title") or item.get("text") or ""))[:TITLE_CHARS],
            )
            if part
        )
        for when, item in dated[:titles]
    ]
    return found


def _check_settings(name: str, config: dict, now: datetime, keys: dict) -> dict:
    return {
        **intel_daily.group_settings(name, config),
        **keys,
        "fetched_at": now.isoformat(),
        "hn_trees": {},
        "reddit_trees": {},
        # Counting, not reading: no threads, no publisher pages.
        "skip_threads": True,
        "enrich_text_below_chars": 0,
        "google_news_text_items": 0,
        "source_timeout": SOURCE_SECONDS,
        "method_timeouts": {"reddit": REDDIT_SECONDS},
    }


async def _read(
    sources: list[dict], config: dict, now: datetime, reader_factory, keys: dict
) -> list:
    """Read each source live with the fetchers intel.daily runs, grouped as it groups them.
    Returns (source, its own items, status) in the sources' order; a source the call's deadline
    cut off is failed with a reason, never dropped."""
    own: dict[str, list] = {}
    statuses: dict[str, dict] = {}

    async def keep(src: dict, items: list, status: dict) -> None:
        # run_sources dedupes items across sources; a check wants each source's own.
        own[src["id"]] = items
        statuses[src["id"]] = status

    async def one_group(name: str) -> None:
        select, methods = group(intel_daily.SCOPE, name)
        chosen = select(sources)
        if not chosen:
            return
        days = DISCUSSION_DAYS if name in {"hn", "reddit"} else FEED_DAYS
        chosen = [{k: v for k, v in s.items() if k != "enrich_text_below_chars"} for s in chosen]
        reader = reader_factory(intel_daily.GROUP_USER_AGENT[name])
        try:
            await run_sources(
                methods,
                chosen,
                Window(now - timedelta(days=days), now),
                reader,
                settings=_check_settings(name, config, now, keys),
                on_done=keep,
            )
        finally:
            await reader.aclose()

    try:
        async with asyncio.timeout(CALL_SECONDS):
            await asyncio.gather(*(one_group(name) for name in intel_daily.GROUP_METHODS))
    except TimeoutError:
        pass
    late = {"status": "failed", "error": f"not finished within {CALL_SECONDS} s; check it alone"}
    return [(s, own.get(s["id"], []), statuses.get(s["id"], late)) for s in sources]


def _fit(answer: dict, results: list, now: datetime) -> dict:
    """The answer, with as many titles per source as fit the harness's tool output."""
    for titles in (TITLES, 3, 1, 0):
        answer["sources"] = [
            _summary(src, items, status, now, titles) for src, items, status in results
        ]
        if len(json.dumps(answer, ensure_ascii=False).encode()) <= ANSWER_BYTES:
            return answer
    return answer


async def check(
    runtime,
    settings,
    *,
    token: str,
    file: Any,
    config: Any,
    live: Any,
    only: Any = None,
    reader_factory=None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Check a config the way intel.daily will read it and, when `live`, read the named
    sources (`only`, or all of them up to MAX_LIVE) with Tin's own fetchers."""
    database = runtime.database
    grant = await _grant(database, token, PROBE_CAPABILITY)
    if grant is None:
        raise Refused("this run has no source checks")
    limit = int(_pinned(grant, PROBE_LIMIT_PREFIX) or 0)
    if not limit:
        raise Refused("this run has no source checks")
    combined, problems = _parse(file, config)
    ready = combined["sources"]
    answer: dict[str, Any] = {
        "file": file,
        "ready": len(ready),
        "problems": [
            {"id": p.get("id"), "error": str(p.get("error") or "")[:200]} for p in problems[:60]
        ],
    }
    if len(problems) > 60:
        answer["more_problems"] = len(problems) - 60
    if live is not True:
        return answer
    if only is not None:
        if not isinstance(only, list) or not all(isinstance(i, str) for i in only):
            raise Refused("only must be a list of source ids")
        wanted = set(only)
        ready = [s for s in ready if s["id"] in wanted]
        missing = sorted(wanted - {s["id"] for s in ready})
        if missing:
            answer["not_ready"] = missing[:40]
    if len(ready) > MAX_LIVE:
        raise Refused(
            f"read at most {MAX_LIVE} sources live per call; name them with `only`, or send a "
            "smaller config"
        )
    if not ready:
        return answer
    await _count(database, grant.run_id, len(ready), limit)
    now = now or datetime.now(UTC)
    results = await _read(
        ready,
        combined,
        now,
        reader_factory or (lambda agent: PublicReader(user_agent=agent)),
        intel_daily.reader_keys(settings),
    )
    found = sum(1 for _src, _items, status in results if blocked(status))
    if found:
        # Kept in the logs so the address question is answered across runs, not by memory.
        logger.info(
            "intel.sources_seed run %s: %d of %d sources refused Tin's address",
            grant.run_id,
            found,
            len(results),
        )
    return _fit(answer, results, now)


async def read_slack(runtime, *, token: str, cursor: Any = "") -> dict[str, Any]:
    """One page of the run's Slack channel over the last 90 days, newest first, through the
    project's own Slack connection; `next_cursor` continues it."""
    from tin_lite.integrations import (
        IntegrationAuthorizationError,
        IntegrationInputError,
        IntegrationRateLimitedError,
        IntegrationUpstreamError,
    )

    grant = await _grant(runtime.database, token, SLACK_CAPABILITY)
    channel = _pinned(grant, SLACK_CHANNEL_PREFIX) if grant else None
    if grant is None or not channel:
        raise Refused("this run has no Slack channel to read")
    if not isinstance(cursor, str) or len(cursor) > 512:
        raise Refused("cursor must be the next_cursor of the last page")
    oldest = (datetime.now(UTC) - timedelta(days=SLACK_DAYS)).timestamp()
    try:
        page = await runtime.integrations.slack.history(
            grant.project_id, channel_id=channel, oldest=oldest, cursor=cursor, limit=SLACK_PAGE
        )
    except IntegrationInputError as exc:
        raise Refused(str(exc)) from None
    except IntegrationAuthorizationError:
        raise Refused(
            "the project's Slack connection needs reconnecting; go on without it"
        ) from None
    except (IntegrationRateLimitedError, IntegrationUpstreamError):
        raise Refused("Slack didn't answer; try once more later, then go on without it") from None
    answer: dict[str, Any] = {"channel": channel, "messages": _slack_fit(page["messages"])}
    if page["next_cursor"]:
        answer["next_cursor"] = page["next_cursor"]
    return answer


def _slack_fit(messages: list[dict]) -> list[dict]:
    """A page of messages under the tool output budget: every message is kept, and long texts
    are cut harder until the page fits, so no message is lost between pages."""
    for chars, replies in ((1500, 10), (700, 6), (300, 3), (120, 1)):
        page = [
            {
                "ts": m["ts"],
                "user": m["user"],
                "text": m["text"][:chars],
                **(
                    {
                        "replies": [
                            {"user": r["user"], "text": r["text"][: chars // 2]}
                            for r in m["replies"][:replies]
                        ]
                    }
                    if m.get("replies")
                    else {}
                ),
            }
            for m in messages
        ]
        if len(json.dumps(page, ensure_ascii=False).encode()) <= SLACK_ANSWER_BYTES:
            return page
    return page
