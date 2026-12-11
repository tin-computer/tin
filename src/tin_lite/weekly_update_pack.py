"""The week's data for the weekly update's writer: read by code before the agent starts.

Each source is read on its own and says how it went (`ok`, `not connected`, or what failed);
one missing source never stops the others. The pack is a few JSON files and one Markdown file
committed beside the week's update (weekly_update.pack_path), so the writer reads it from its
checkout and the team can see what the update was written from.

- metrics.json: 13 weeks of each weekly number, oldest first, None for a week with no data;
- search.json: this week's Google queries and pages against the week before, overall and in
  Google's AI features;
- site.json: this week's Tin Analytics report;
- people.json: this week's warm leads, described without their names;
- conversions.json: PostHog's events, week by week;
- work.json: the Work board, the log and Tin's runs this week;
- meetings.md: the client's calls in the last two weeks, their summaries and action items.
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from tin_lite import weekly_update as wu

logger = logging.getLogger(__name__)

# PostHog's own events, never a conversion.
POSTHOG_NOISE = (
    "$autocapture",
    "$pageleave",
    "$feature_flag_called",
    "$web_vitals",
    "$set",
    "$identify",
    "$groupidentify",
    "$rageclick",
    "$dead_click",
    "$exception",
    "$opt_in",
    "$create_alias",
    "survey shown",
    "$heatmap",
    "$snapshot",
)
EVENTS_QUERY = (
    "SELECT event, toStartOfWeek(timestamp, 1) AS week, count() AS events, "
    "count(DISTINCT person_id) AS people FROM events "
    "WHERE timestamp >= toDateTime('{since}', 'UTC') AND timestamp < toDateTime('{until}', 'UTC') "
    "AND event NOT IN ({noise}) GROUP BY event, week ORDER BY event, week LIMIT 5000"
)
MAX_EVENTS = 25
MAX_LEADS = 60
MAX_QUERIES = 150
MAX_RUNS = 80
MAX_MEETINGS = 6
MEETING_CHARS = 6000
FILE_LIMIT = 400_000
WARM_FIT = 3
GSC_LAG_NOTE = (
    "Search Console data lags two to three days: the week's last days may be partial, so "
    "compare it with care."
)
AI_SCOPE_SINCE = date(2026, 5, 18)


def zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def _failed(exc: BaseException) -> str:
    from tin_lite.integrations import IntegrationAuthorizationError

    if isinstance(exc, IntegrationAuthorizationError):
        return f"not connected: {str(exc)[:160]}"
    return f"failed: {type(exc).__name__}: {str(exc)[:200]}"


def _dump(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, indent=1, default=str)
    if len(text) > FILE_LIMIT:
        text = json.dumps(
            {"truncated": True, "note": "Too large for the pack; read the source directly."}
        )
    return text + "\n"


def weekly(rows: dict[date, float], weeks: list[tuple[date, date]]) -> list[float | None]:
    return [rows.get(start) for start, _end in weeks]


class PackReader:
    """Reads one client's week. `run_id` keys every provider call's receipt."""

    def __init__(self, *, database, storage, integrations, settings, run, project, start: date):
        self.db, self.storage, self.integrations = database, storage, integrations
        self.settings, self.run, self.project = settings, run, project
        self.start = start
        self.end = start + timedelta(days=6)
        self.weeks = wu.weeks(start)
        self.first = self.weeks[0][0]
        self.tz = zone(project.timezone)
        self.status: dict[str, str] = {}
        self.series: dict[str, list[float | None]] = {}

    def _bounds(self, first: date, last: date) -> tuple[datetime, datetime]:
        """[first 00:00, the day after last 00:00) in the project's timezone, as UTC."""
        since = datetime.combine(first, time(), self.tz).astimezone(UTC)
        until = datetime.combine(last + timedelta(days=1), time(), self.tz).astimezone(UTC)
        return since, until

    def _key(self, name: str) -> str:
        return f"weekly:{self.run.id}:{name}"

    async def read(self, config: dict[str, Any]) -> dict[str, str]:
        """Every source, then the pack's files by name."""
        files: dict[str, Any] = {}
        for name, reader in (
            ("site", self.site),
            ("search", self.search),
            ("people", self.people),
            ("conversions", lambda: self.conversions(config["conversion_events"])),
            ("work", self.work),
        ):
            try:
                files[name] = await reader()
                self.status.setdefault(name, "ok")
            except Exception as exc:  # noqa: BLE001 — one source missing is a recorded gap
                logger.warning("weekly update source %s failed: %s", name, type(exc).__name__)
                self.status[name] = _failed(exc)
                files[name] = None
        try:
            meetings = await self.meetings()
            self.status.setdefault("meetings", "ok")
        except Exception as exc:  # noqa: BLE001
            self.status["meetings"] = _failed(exc)
            meetings = ""
        metrics = {
            "weeks": [s.isoformat() for s, _e in self.weeks],
            "week_start": self.start.isoformat(),
            "week_end": self.end.isoformat(),
            "timezone": str(self.tz),
            "series": self.series,
            "sources": dict(self.status),
            "labels": {k: wu.METRICS.get(k, k) for k in self.series},
            "notes": {
                "warm_leads": "People rated fit 3 or 4 who did something Tin saw that week: a "
                "visit, a LinkedIn reaction, comment, profile view or new connection, a "
                "GitHub star. Rated by today's rating.",
                "google": GSC_LAG_NOTE,
                "ai_feature": "Google's AI Overviews and AI Mode, from Search Console's "
                f"generative AI report; it has data from {AI_SCOPE_SINCE.isoformat()} only.",
            },
        }
        out = {
            "metrics.json": _dump(metrics),
            "meetings.md": meetings or "No calls with the client in the last two weeks.\n",
        }
        for name in ("site", "search", "people", "conversions", "work"):
            out[f"{name}.json"] = _dump(
                files[name] if files[name] is not None else {"status": self.status[name]}
            )
        out["README.md"] = self.readme()
        return out

    def readme(self) -> str:
        lines = [
            f"# The week of {wu.short_day(self.start)} to {wu.short_day(self.end)}",
            "",
            "What Tin read before the writer started. Each source's status:",
            "",
            *(f"- {name}: {status}" for name, status in self.status.items()),
            "",
            "metrics.json has 13 weeks of every weekly number, oldest first; null is a week "
            "with no data, not a zero.",
            "",
        ]
        return "\n".join(lines)

    # Tin Analytics.

    async def site(self) -> dict[str, Any]:
        traffic = self.integrations.agent_traffic
        connection = await self.db.get_integration_connection(
            project_id=self.project.id, provider_key="analytics.agent_traffic"
        )
        if connection is None:
            self.status["site"] = "not connected"
            return {"status": "not connected"}
        installed = connection.created_at.astimezone(self.tz).date()
        series = {"visits": [], "page_views": [], "assistant_visits": []}
        this_week: dict[str, Any] | None = None
        for start, end in self.weeks:
            # The week it was connected in is partial: no data, rather than a low bar.
            if start < installed:
                for values in series.values():
                    values.append(None)
                continue
            found = await traffic.report(self.project.id, period="week", day=end)
            report = (found or {}).get("report") or {}
            totals = report.get("totals") or {}
            for name, values in series.items():
                value = totals.get(name)
                values.append(value if isinstance(value, int | float) else None)
            if start == self.start:
                this_week = report
        self.series.update(series)
        if not this_week:
            return {"status": "no report for this week"}
        kept = {
            key: this_week.get(key)
            for key in (
                "period",
                "date",
                "complete",
                "totals",
                "kinds",
                "came_from",
                "assistants",
                "top_pages",
                "landing_pages",
                "previous",
            )
            if key in this_week
        }
        kept["installed_on"] = installed.isoformat()
        return kept

    # Search Console.

    async def _gsc(self, name: str, first: date, last: date, dims, *, scope="overall", limit=1000):
        return await self.integrations.search_console_analytics(
            project_id=self.project.id,
            start_date=first.isoformat(),
            end_date=last.isoformat(),
            dimensions=tuple(dims),
            row_limit=limit,
            execution_key=self._key(f"gsc:{name}"),
            run_id=self.run.id,
            scope=scope,
        )

    def _by_week(self, rows: list[dict]) -> dict[str, dict[date, float]]:
        clicks: dict[date, float] = defaultdict(float)
        impressions: dict[date, float] = defaultdict(float)
        weighted: dict[date, float] = defaultdict(float)
        for row in rows:
            day = date.fromisoformat(row["keys"][0])
            week = day - timedelta(days=day.weekday())
            clicks[week] += row.get("clicks") or 0
            impressions[week] += row.get("impressions") or 0
            if row.get("position") is not None:
                weighted[week] += (row.get("position") or 0) * (row.get("impressions") or 0)
        position = {
            week: round(weighted[week] / impressions[week], 1)
            for week in weighted
            if impressions.get(week)
        }
        return {"clicks": clicks, "impressions": impressions, "position": position}

    def _compare(self, now: list[dict], before: list[dict]) -> list[dict]:
        earlier = {tuple(r["keys"]): r for r in before}
        rows = []
        for row in now:
            was = earlier.get(tuple(row["keys"])) or {}
            rows.append(
                {
                    "key": row["keys"][0],
                    "clicks": row.get("clicks"),
                    "clicks_before": was.get("clicks", 0),
                    "impressions": row.get("impressions"),
                    "impressions_before": was.get("impressions", 0),
                    **(
                        {
                            "position": round(row["position"], 1),
                            "position_before": round(was["position"], 1)
                            if was.get("position")
                            else None,
                        }
                        if row.get("position") is not None
                        else {}
                    ),
                }
            )
        return rows[:MAX_QUERIES]

    async def search(self) -> dict[str, Any]:
        found: dict[str, Any] = {"note": GSC_LAG_NOTE}
        daily = await self._gsc("daily", self.first, self.end, ("date",))
        weeks = self._by_week(daily.get("rows") or [])
        self.series["google_clicks"] = weekly(weeks["clicks"], self.weeks)
        self.series["google_impressions"] = weekly(weeks["impressions"], self.weeks)
        self.series["google_position"] = weekly(weeks["position"], self.weeks)
        before = self.start - timedelta(days=7)
        for dimension in ("query", "page"):
            now = await self._gsc(dimension, self.start, self.end, (dimension,), limit=500)
            was = await self._gsc(
                f"{dimension}:before", before, before + timedelta(days=6), (dimension,), limit=1000
            )
            found[f"{dimension}_this_week_vs_before"] = self._compare(
                now.get("rows") or [], was.get("rows") or []
            )
        # Queries in Google's top 10 this week that were not in the four weeks before.
        month = await self._gsc(
            "query:month",
            self.start - timedelta(days=28),
            before + timedelta(days=6),
            ("query",),
            limit=5000,
        )
        top_before = {
            r["keys"][0] for r in month.get("rows") or [] if (r.get("position") or 99) <= 10
        }
        found["new_top_10_queries"] = [
            row
            for row in found["query_this_week_vs_before"]
            if (row.get("position") or 99) <= 10 and row["key"] not in top_before
        ][:50]
        try:
            ai = await self._gsc(
                "ai:daily",
                max(self.first, AI_SCOPE_SINCE),
                self.end,
                ("date",),
                scope="generativeAi",
            )
            weeks = self._by_week(ai.get("rows") or [])
            self.series["ai_feature_impressions"] = [
                weeks["impressions"].get(s, 0 if s >= AI_SCOPE_SINCE else None)
                for s, _e in self.weeks
            ]
            self.series["ai_feature_clicks"] = [
                weeks["clicks"].get(s, 0 if s >= AI_SCOPE_SINCE else None) for s, _e in self.weeks
            ]
            pages = await self._gsc(
                "ai:page", self.start, self.end, ("page",), scope="generativeAi", limit=200
            )
            pages_before = await self._gsc(
                "ai:page:before",
                before,
                before + timedelta(days=6),
                ("page",),
                scope="generativeAi",
                limit=500,
            )
            found["ai_feature_pages_this_week_vs_before"] = self._compare(
                pages.get("rows") or [], pages_before.get("rows") or []
            )
            try:
                queries = await self._gsc(
                    "ai:query", self.start, self.end, ("query",), scope="generativeAi", limit=200
                )
                found["ai_feature_queries_this_week"] = self._compare(queries.get("rows") or [], [])
            except Exception as exc:  # noqa: BLE001 — Google may not break AI features down by query
                found["ai_feature_queries_this_week"] = _failed(exc)
        except Exception as exc:  # noqa: BLE001
            found["ai_feature"] = _failed(exc)
        return found

    # People.

    async def people(self) -> dict[str, Any]:
        from tin_lite.people_records import ACTIVE

        since, until = self._bounds(self.first, self.end)
        rows = await self.db.pool.fetch(
            """WITH ev AS (
                   SELECT COALESCE(r.merged_into, r.id) AS person,
                          COALESCE(e.occurred_at, e.recorded_at) AS at
                   FROM record_events e JOIN records r ON r.id = e.record_id
                   WHERE e.project_id = $1 AND e.kind = ANY($2::text[])
                     AND COALESCE(e.occurred_at, e.recorded_at) >= $3
                     AND COALESCE(e.occurred_at, e.recorded_at) < $4)
               SELECT (date_trunc('week', ev.at AT TIME ZONE $5))::date AS week,
                      count(DISTINCT ev.person) AS people
               FROM ev JOIN record_values v ON v.record_id = ev.person AND v.field = 'icp_fit'
               WHERE v.value_number >= $6
               GROUP BY 1""",
            self.project.id,
            list(ACTIVE),
            since,
            until,
            str(self.tz),
            WARM_FIT,
        )
        counts = {row["week"]: row["people"] for row in rows}
        known = await self.db.pool.fetchval(
            "SELECT min(created_at) FROM records WHERE project_id = $1", self.project.id
        )
        if known is None:
            self.status["people"] = "no people yet"
            return {"status": "no people yet"}
        known_week = known.astimezone(self.tz).date()
        self.series["warm_leads"] = [
            counts.get(s, 0) if e >= known_week else None for s, e in self.weeks
        ]
        week_since, week_until = self._bounds(self.start, self.end)
        leads = await self.db.pool.fetch(
            """WITH ev AS (
                   SELECT COALESCE(r.merged_into, r.id) AS person, e.kind,
                          COALESCE(e.occurred_at, e.recorded_at) AS at, e.detail
                   FROM record_events e JOIN records r ON r.id = e.record_id
                   WHERE e.project_id = $1 AND e.kind = ANY($2::text[])
                     AND COALESCE(e.occurred_at, e.recorded_at) >= $3
                     AND COALESCE(e.occurred_at, e.recorded_at) < $4)
               SELECT ev.person,
                      max(v.value_number) AS fit,
                      array_agg(ev.kind ORDER BY ev.at) AS kinds,
                      min(ev.at) AS first_at,
                      (array_agg(left(ev.detail::text, 300) ORDER BY ev.at DESC))[1:3] AS details,
                      (SELECT min(created_at) FROM records WHERE id = ev.person) AS known_since
               FROM ev JOIN record_values v ON v.record_id = ev.person AND v.field = 'icp_fit'
               WHERE v.value_number >= $5
               GROUP BY ev.person ORDER BY max(v.value_number) DESC, min(ev.at) LIMIT $6""",
            self.project.id,
            list(ACTIVE),
            week_since,
            week_until,
            WARM_FIT,
            MAX_LEADS,
        )
        values = await self.db.pool.fetch(
            """SELECT record_id, field, value_text, value_number, reason FROM record_values
               WHERE record_id = ANY($1::uuid[])
                 AND field IN ('headline', 'company', 'position', 'location', 'intent',
                               'web_source', 'web_tier', 'web_summary', 'customer', 'icp_fit')""",
            [row["person"] for row in leads],
        )
        fields: dict[UUID, dict[str, Any]] = defaultdict(dict)
        for value in values:
            shown = (
                value["value_text"] if value["value_text"] is not None else value["value_number"]
            )
            if value["field"] in {"web_source", "icp_fit"} and value["reason"]:
                shown = {"value": shown, "why": value["reason"][:300]}
            fields[value["record_id"]][value["field"]] = shown
        new = await self.db.pool.fetchval(
            """SELECT count(*) FROM records WHERE project_id = $1 AND merged_into IS NULL
               AND created_at >= $2 AND created_at < $3""",
            self.project.id,
            week_since,
            week_until,
        )
        customers = await self.db.pool.fetchval(
            """SELECT count(*) FROM record_values WHERE project_id = $1 AND field = 'customer'
               AND value_text = 'yes' AND set_at >= $2 AND set_at < $3""",
            self.project.id,
            week_since,
            week_until,
        )
        return {
            "warm_leads_this_week": len(leads),
            "people_added_this_week": new,
            "marked_customer_this_week": customers,
            "leads": [
                {
                    "lead": index + 1,
                    **fields.get(row["person"], {}),
                    "did": dict(
                        sorted({k: row["kinds"].count(k) for k in set(row["kinds"])}.items())
                    ),
                    "first_this_week": row["first_at"].astimezone(self.tz).date().isoformat(),
                    "known_since": row["known_since"].astimezone(self.tz).date().isoformat()
                    if row["known_since"]
                    else None,
                    "recent_detail": list(row["details"] or []),
                }
                for index, row in enumerate(leads)
            ],
            "note": "Leads are described without their names; never name a person in the update.",
        }

    # PostHog.

    async def conversions(self, configured: list[str]) -> dict[str, Any]:
        from tin_lite.integrations import POSTHOG_PROVIDER

        connection = await self.db.get_integration_connection(
            project_id=self.project.id, provider_key=POSTHOG_PROVIDER
        )
        if connection is None or connection.status != "connected":
            self.status["conversions"] = "not connected"
            return {"status": "not connected"}
        since, until = self._bounds(self.first, self.end)
        noise = ", ".join("'" + name.replace("'", "") + "'" for name in POSTHOG_NOISE)
        # Built from Tin's own constants and dates only, never from the agent or a file.
        query = EVENTS_QUERY.format(
            since=f"{since:%Y-%m-%d %H:%M:%S}", until=f"{until:%Y-%m-%d %H:%M:%S}", noise=noise
        )
        result = await self.integrations.posthog.call(
            "query.hogql",
            {"query": query, "name": "weekly update events"},
            connection=connection,
            run_id=self.run.id,
            execution_key=self._key("posthog:events"),
            max_response_bytes=None,
        )
        by_event: dict[str, dict[date, dict[str, int]]] = defaultdict(dict)
        for event, week, events, people in result.get("rows") or []:
            try:
                start = date.fromisoformat(str(week)[:10])
            except ValueError:
                continue
            by_event[str(event)][start] = {"events": int(events), "people": int(people)}
        totals = {
            event: sum(v["people"] for v in weeks.values()) for event, weeks in by_event.items()
        }
        chosen = [e for e in configured if e in by_event]
        chosen += [
            e for e, _n in sorted(totals.items(), key=lambda item: -item[1]) if e not in chosen
        ][: max(0, MAX_EVENTS - len(chosen))]
        series = {
            event: [by_event[event].get(s, {}).get("people", 0) for s, _e in self.weeks]
            for event in chosen
        }
        if "$pageview" in by_event:
            self.series["posthog_visitors"] = series.get("$pageview") or [
                by_event["$pageview"].get(s, {}).get("people", 0) for s, _e in self.weeks
            ]
        for event in configured:
            if event in series:
                self.series[f"event:{event}"] = series[event]
        return {
            "configured_conversion_events": configured,
            "note": "People who did each event, week by week (oldest first). With no events "
            "configured, decide which of these are conversions (a signup, a booked call, a "
            "form) and say which in your notes.",
            "people_per_week": series,
        }

    # The Work board, the log and Tin's runs.

    async def work(self) -> dict[str, Any]:
        since, until = self._bounds(self.start, self.end)
        items = await self.db.pool.fetch(
            """SELECT number, title, left(detail, 600) AS detail, stream, side, state,
                      result, result_url, created_at, state_changed_at, meeting_on
               FROM work_items WHERE project_id = $1
                 AND ((state_changed_at >= $2 AND state_changed_at < $3)
                      OR (created_at >= $2 AND created_at < $3)
                      OR state IN ('doing', 'waiting'))
               ORDER BY state = 'done' DESC, state_changed_at DESC LIMIT 120""",
            self.project.id,
            since,
            until,
        )
        marks = await self.db.pool.fetch(
            """SELECT DISTINCT ON (m.stream, m.key) m.stream, s.name AS stream_name, m.key,
                      m.status, m.created_at
               FROM work_marks m LEFT JOIN work_streams s
                 ON s.project_id = m.project_id AND s.stream = m.stream
               WHERE m.project_id = $1 AND m.created_at >= $2 AND m.created_at < $3
               ORDER BY m.stream, m.key, m.id DESC""",
            self.project.id,
            since,
            until,
        )
        log = await self.db.pool.fetch(
            """SELECT day, author, text FROM work_log_entries
               WHERE project_id = $1 AND day BETWEEN $2 AND $3 AND removed_at IS NULL
               ORDER BY day, id""",
            self.project.id,
            self.start,
            self.end,
        )
        runs = await self.db.pool.fetch(
            """SELECT w.key, w.title, r.status, r.created_at, r.artifact_path, r.artifact_title,
                      left(r.error_message, 300) AS error
               FROM workflow_runs r JOIN workflows w ON w.id = r.workflow_id
               WHERE r.project_id = $1 AND r.created_at >= $2 AND r.created_at < $3
                 AND NOT (r.input ? 'parent_run_id')
                 AND w.key NOT IN ($4, $5)
               ORDER BY r.created_at LIMIT $6""",
            self.project.id,
            since,
            until,
            wu.KEY,
            wu.WRITER_KEY,
            MAX_RUNS,
        )

        def local(value):
            return value.astimezone(self.tz).date().isoformat() if value else None

        return {
            "work_items": [
                {
                    **{k: row[k] for k in ("number", "title", "detail", "stream", "side", "state")},
                    "result": row["result"],
                    "result_url": row["result_url"],
                    "opened": local(row["created_at"]),
                    "state_since": local(row["state_changed_at"]),
                    "from_call_on": row["meeting_on"].isoformat() if row["meeting_on"] else None,
                }
                for row in items
            ],
            "stream_steps_marked": [
                {
                    "stream": row["stream_name"] or row["stream"],
                    "step": row["key"],
                    "status": row["status"],
                    "on": local(row["created_at"]),
                }
                for row in marks
            ],
            "log": [
                {"day": row["day"].isoformat(), "by": row["author"], "text": row["text"]}
                for row in log
            ],
            "runs": [
                {
                    "workflow": row["title"],
                    "key": row["key"],
                    "status": row["status"],
                    "on": local(row["created_at"]),
                    "output": row["artifact_path"],
                    "output_title": row["artifact_title"],
                    **({"error": row["error"]} if row["error"] else {}),
                }
                for row in runs
            ],
            "note": "side 'client' items are the client's own to-dos, not work the team did.",
        }

    # Calls.

    async def meetings(self) -> str:
        team = getattr(self.settings, "work_team_project_id", None)
        slug = await self.db.pool.fetchval(
            "SELECT slug FROM work_clients WHERE project_id = $1", self.project.id
        )
        # The team's own project files its calls under meetings/tin/.
        folder = "tin" if team is not None and self.project.id == team else slug
        if team is None or folder is None:
            self.status["meetings"] = "no meetings folder for this client"
            return ""
        since, until = self._bounds(self.end - timedelta(days=13), self.end)
        rows = await self.db.pool.fetch(
            """SELECT name, started_at, path FROM circleback_meetings
               WHERE project_id = $1 AND folder = $2 AND path IS NOT NULL
                 AND duplicate_of IS NULL AND started_at >= $3 AND started_at < $4
               ORDER BY started_at DESC LIMIT $5""",
            team,
            folder,
            since,
            until,
            MAX_MEETINGS,
        )
        if not rows:
            return ""
        project = await self.db.get_project(team)
        repo = await self.storage.get_repo(project.state_repo_id)
        head = await self.storage.head_sha(repo, project.canonical_branch)
        parts = ["# The client's calls in the last two weeks", ""]
        for row in rows:
            body = await self.storage.read_canonical_artifact_if_exists(
                repo_id=project.state_repo_id, commit_sha=head, path=row["path"]
            )
            if not body:
                continue
            text = body.decode("utf-8", "replace").split("\n## Transcript", 1)[0]
            parts += [text.strip()[:MEETING_CHARS], "", "---", ""]
        return "\n".join(parts).rstrip("-\n ") + "\n"
