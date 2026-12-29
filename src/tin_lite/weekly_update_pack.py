"""The week's data for the weekly update's writer: read by code before the agent starts.

Each source is read on its own and says how it went (`ok`, `not connected`, or what failed);
one missing source never stops the others. The pack is a few JSON and Markdown files kept with
the update's working files in the team project (weekly_update_files), where the team can see what
the update was written from; the writer gets a copy in its sandbox. Without a team project the
pack stays in the run's own project, so calls, the board and Slack are never read and their files
are left out (weekly_update.TEAM_SOURCES).

- metrics.json: 13 weeks of each weekly number, oldest first, None for a week with no data;
- search.json: this week's Google queries and pages against the week before, overall and in
  Google's AI features;
- site.json: this week's Tin Analytics report;
- people.json: this week's leads, all of them with names for the update's thread, the companies
  seen, and the week's outreach, all counted by outreach_numbers;
- conversions.json: PostHog's events, week by week;
- shipped.json: pages Google was asked to index and the site repository's commits this week;
- work.json: the Work board, the log and Tin's runs this week;
- meetings.md: the client's calls in the week, whole with their transcripts, and the last call
  before it, its summary only; any line about Tin's fees left out;
- slack.md: the week's messages in the client's channels in the team's Slack, each marked as
  the team's, the client's or a bot's;
- links.json: the only pages and people a line of the update may link to, gathered from all of
  the above and the week's own posts (weekly_update_links).

The meetings folder, the client's Slack channels and who is on the team come from the team
project's own files (meetings/routing.json and reports/weekly-update/slack.json), which only
the team can change, never from the client's project.
"""

from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from tin_lite import campaigns, people_icp, people_intent, posthog_visits
from tin_lite import outreach_numbers as numbers
from tin_lite import weekly_update as wu
from tin_lite import weekly_update_links as linking
from tin_lite.agent_traffic_connection import site_url
from tin_lite.domain import LINKEDIN_CONNECTIONS_WORKFLOW_NAME
from tin_lite.people_records import COMPANY_VISIT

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
    "AND event NOT IN ({noise}) GROUP BY event, week ORDER BY people DESC LIMIT 1000"
)
MAX_EVENTS = 25
# People a week from which a source with nobody in a week has stopped, not had a quiet week.
USUAL = 5
# Earlier leads who came back, shown to the writer.
MAX_RETURNED = 30
MAX_QUERIES = 150
MAX_RUNS = 80
# Calls: every call in the week whole, transcript and all, within these bounds, and the
# summary of the last call before it.
MAX_WEEK_CALLS = 6
WEEK_CALL_CHARS = 40_000
WEEK_CALLS_CHARS = 120_000
MEETING_CHARS = 6000
DATED = re.compile(r"(\d{4}-\d{2}-\d{2})")
# Slack: the client's channels in the team's workspace, read from the week's Monday to when the
# run started. Runaway guards, well above a busy week.
SLACK_CONFIG_PATH = "reports/weekly-update/slack.json"
ROUTING_PATH = "meetings/routing.json"
MAX_CHANNELS = 6
SLACK_PAGES = 15
SLACK_MESSAGE_CHARS = 1500
SLACK_CHARS = 150_000
NO_TEAM = "left out: no team project is set"
# Anything shaped like a credential: Slack tokens, key prefixes, and long strings of letters
# and digits (a pasted API key or reporter token). The writer reads the pack.
SECRETISH = re.compile(
    r"\bxox[a-z]-[A-Za-z0-9-]{8,}"
    r"|\b(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{32,}\b"
)
MENTION = re.compile(r"<@([A-Z0-9]{2,40})(?:\|[^>]*)?>")
FILE_LIMIT = 400_000
# The pull request a commit merged, as GitHub writes it: "Add a post (#70)".
MERGED = re.compile(r"\(#(\d{1,7})\)|^Merge pull request #(\d{1,7})\b")
# What the pack calls a person's two scores: fit 0 to 100, intent 0 to 99.
LEAD_KEYS = {people_icp.FIT: "fit", people_intent.FIELD: "intent"}
MAX_COMMITS = 100
MAX_INDEXED = 100
MAX_POSTS = 60
# A blog run may have finished, and its pull request been merged, days after it started.
POST_LOOKBACK = timedelta(days=7)
# What people did that Tin reads for the week. A lead is outreach_numbers' to say: these are the
# sources behind it, the companies seen and the connections nobody asked for.
PEOPLE_EVENTS = ("viewed", "visited", "new_connection")
SOURCE_WORDS = {
    "accepted": "connection requests",
    "viewed": "profile viewers",
    "visited": "website visitors",
}
# A line of call notes about what the client pays Tin never reaches the writer.
FEES = re.compile(
    r"[$€£]\s?\d|\b\d[\d,.]*\s?(?:k\s?)?(?:usd|eur|gbp|dollars|euros)\b|\bretainer\b|"
    r"\b(?:our|tin'?s|monthly|agency|management) fees?\b|\binvoic",
    re.I,
)
# What a lead did, strongest first: wrote back, asked for something on the site, came back to a
# profile, visited the site, accepted a request, viewed a profile once, or only others at their
# company did something. An accepted request ranks below a visit because Tin did the asking.
SIGNALS = ("replied", "asked", "viewed again", "visited", "accepted", "viewed", "company")
# The source each of outreach_numbers.LEAD_KINDS is read from: without it in a week, that part
# of the week's leads isn't known.
LEAD_SOURCE = {
    "replied": "accepted",
    "accepted": "accepted",
    "visited": "visited",
    "viewed": "viewed",
    "company": "visited",
}
# Words that don't tell two companies apart: "Tom James" and "Tom James Company" are one.
COMPANY_WORDS = re.compile(
    r"\b(?:the|company|co|corp|corporation|inc|incorporated|llc|ltd|limited|plc|gmbh|ag|sa|"
    r"group|holdings|hq)\b"
)
DOMAIN_TAIL = re.compile(r"^(?:https?://)?(?:www\.)?([^/\s]+?)\.[a-z.]{2,12}(?:/.*)?$")
# Runs that report on the week: what they found can be a highlight, but making them is not
# work done, so the writer never sees them as work.
REPORT_RUNS = (
    "organic.traffic_snapshot",
    "organic.content_efficacy",
    "organic.error_surface",
    "product.visitor_journeys",
    "product.analytics_brief",
    "social.linkedin_results",
)
GSC_LAG_NOTE = (
    "Search Console data lags two to three days: the week's last days may be partial, so "
    "compare it with care."
)
GSC_LAG = timedelta(days=3)
GOOGLE_SERIES = (
    "google_clicks",
    "google_impressions",
    "google_position",
    "ai_feature_impressions",
    "ai_feature_clicks",
)
AI_SCOPE_SINCE = date(2026, 5, 18)


def zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def company_key(name: str | None) -> str:
    """One key per company: 'eposnow.com', 'Epos Now' and 'Epos Now Ltd' all read 'eposnow'."""
    value = (name or "").strip().lower()
    if domain := DOMAIN_TAIL.match(value):
        value = domain.group(1).rsplit(".", 1)[-1]
    value = COMPANY_WORDS.sub(" ", value.replace("&", " "))
    return re.sub(r"[^a-z0-9]", "", value)


def _measured_weeks(weeks: list[date], seen: dict[date, int]) -> list[date]:
    """The weeks a source was running, oldest first, from how many people it saw in each. From
    its first week on, a week with nobody is a real 0 where the source sees only a few people a
    week, and a source that stopped where it usually sees USUAL or more."""
    found: list[date] = []
    for week in weeks:
        usual = [seen.get(w, 0) for w in found[-4:]]
        if seen.get(week) or (usual and sum(usual) / len(usual) < USUAL):
            found.append(week)
    return found


def signal(lead: dict[str, Any]) -> str | None:
    """The strongest thing a lead did this week (SIGNALS), or None for a company-only visit."""
    did = lead.get("did") or {}
    if did.get("replied"):
        return "replied"
    if did and lead.get("web_tier") == "lead":
        return "asked"
    if did.get("viewed", 0) > 1:
        return "viewed again"
    return next(
        (kind for kind in ("visited", "accepted", "viewed", "company") if did.get(kind)), None
    )


def top_leads(leads: list[dict[str, Any]], count: int | None = None) -> list[dict[str, Any]]:
    """The update thread's table: every lead of the week, so the count and the names are the
    same thing. The strongest signal first, then intent, fit and the latest activity. `count`
    keeps the first few."""

    # Newest first, then a stable sort on the rest: the latest activity breaks a tie.
    eligible = sorted(leads, key=lambda lead: lead.get("last_this_week") or "", reverse=True)
    ranked = sorted(
        ({**lead, "signal": signal(lead) or "accepted"} for lead in eligible),
        key=lambda lead: (
            SIGNALS.index(lead["signal"]),
            -float(lead.get("intent") or 0),
            -_fit_value(lead),
        ),
    )
    return ranked[:count]


def _fit_value(lead: dict[str, Any]) -> float:
    fit = lead.get("fit")
    value = fit.get("value") if isinstance(fit, dict) else fit
    return float(value) if isinstance(value, int | float) else 0.0


def _failed(exc: BaseException) -> str:
    from tin_lite.integrations import IntegrationAuthorizationError

    if isinstance(exc, IntegrationAuthorizationError):
        return f"not connected: {str(exc)[:160]}"
    return f"failed: {type(exc).__name__}: {str(exc)[:200]}"


def _clean(text: str) -> str:
    """Text from a call or Slack, as the writer may read it: lines about Tin's fees left out,
    and anything shaped like a credential masked."""
    from tin_lite.redaction import REDACTED, redact_token_shapes, scrub_secrets

    kept = "\n".join(line for line in (text or "").splitlines() if not FEES.search(line))
    kept, _ = redact_token_shapes(kept)
    return SECRETISH.sub(REDACTED, scrub_secrets(kept))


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
        self.has_team = getattr(settings, "work_team_project_id", None) is not None
        self.start = start
        self.end = start + timedelta(days=6)
        self.weeks = wu.weeks(start)
        self.first = self.weeks[0][0]
        self.today = datetime.now(UTC).date()
        self.tz = zone(project.timezone)
        self.status: dict[str, str] = {}
        self.series: dict[str, list[float | None]] = {}
        self.lead_parts: dict[str, list[int | None]] = {}
        # Numbers whose two last weeks can't be set side by side, and why.
        self.not_compared: dict[str, str] = {}
        # For links.json: the client's site, the addresses sent in their channels this week (and
        # whether by the team), and everyone who did something this week.
        self.site_host: str | None = None
        self.sent: list[tuple[str, bool]] = []
        self.linkable: list[dict[str, Any]] = []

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
            ("people", lambda: self.people(config.get("not_leads") or [])),
            ("conversions", lambda: self.conversions(config["conversion_events"])),
            *((("work", self.work),) if self.has_team else ()),
        ):
            try:
                files[name] = await reader()
                self.status.setdefault(name, "ok")
            except Exception as exc:  # noqa: BLE001 — one source missing is a recorded gap
                logger.warning("weekly update source %s failed: %s", name, type(exc).__name__)
                self.status[name] = _failed(exc)
                files[name] = None
        meetings = slack = ""
        if self.has_team:
            try:
                meetings = await self.meetings()
                self.status.setdefault("meetings", "ok")
            except Exception as exc:  # noqa: BLE001
                self.status["meetings"] = _failed(exc)
            try:
                slack = await self.slack()
                self.status.setdefault("slack", "ok")
            except Exception as exc:  # noqa: BLE001
                logger.warning("weekly update source slack failed: %s", type(exc).__name__)
                self.status["slack"] = _failed(exc)
        else:
            self.status.update(dict.fromkeys(("work", "meetings", "slack"), NO_TEAM))
        try:
            files["shipped"] = await self.shipped()
            self.status.setdefault("shipped", "ok")
        except Exception as exc:  # noqa: BLE001
            self.status["shipped"] = _failed(exc)
            files["shipped"] = None
        try:
            links = await self.links(files)
            self.status.setdefault(
                "links", f"ok: {len(links['pages'])} pages, {len(links['people'])} people"
            )
        except Exception as exc:  # noqa: BLE001 — the update then posts without links
            logger.warning("weekly update links failed: %s", type(exc).__name__)
            self.status["links"] = _failed(exc)
            links = {"pages": [], "people": []}
        metrics = {
            "weeks": [s.isoformat() for s, _e in self.weeks],
            "week_start": self.start.isoformat(),
            "week_end": self.end.isoformat(),
            "timezone": str(self.tz),
            "series": self.series,
            "comparisons": wu.comparisons(self.series, self.not_compared),
            "not_compared": self.not_compared,
            "floors": {
                "rule": "A percentage only when the earlier value is at least the floor: 100 for "
                "visits, page views and impressions, 20 for clicks, people, leads and posts. "
                "Below it, plain counts, and never in bold.",
                "by_number": {k: wu.floor(k) for k in self.series},
            },
            "lead_parts": self.lead_parts,
            "sources": dict(self.status),
            "labels": {k: wu.METRICS.get(k, k) for k in self.series},
            "notes": {
                "leads": "Each person once, ever, in the week they became a lead: a good fit "
                "(70 or more of 100) who showed real interest (an intent of 20 or more): they "
                "wrote back, came back to the site or read a buying page, or did two different "
                "things, such as accepting our request and viewing a profile. Accepting alone "
                "isn't enough: accepted requests are their own number. people.json's "
                "top_leads names every one of this week's. Never counted: customers, people who "
                "already use the product, the team, the client's own team, other clients of the "
                "team and config.json's not_leads; people.json's not_counted_this_week says how "
                "many were left out and why. lead_parts splits them by what made them a lead.",
                "companies_seen": "Companies that fit whose visit Tin could match to the company "
                "but to no person. Its own number: never add it to leads.",
                "new_connections": "People who connected with a team member without a request "
                "from us. Its own number: never add it to leads.",
                "google": GSC_LAG_NOTE,
                "ai_feature": "Google's AI Overviews and AI Mode, from Search Console's "
                f"generative AI report; it has data from {AI_SCOPE_SINCE.isoformat()} only.",
            },
        }
        out = {
            "metrics.json": _dump(metrics),
            "meetings.md": meetings or "No calls with the client before this week ended.\n",
            "slack.md": slack or "No messages in the client's channels this week.\n",
            linking.NAME: _dump(links),
        }
        for name in ("site", "search", "people", "conversions", "shipped", "work"):
            found = files.get(name)
            out[f"{name}.json"] = _dump(
                found if found is not None else {"status": self.status[name]}
            )
        out["README.md"] = self.readme()
        if not self.has_team:
            for name in wu.TEAM_SOURCES:
                del out[name]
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
            "with no data, not a zero. Its comparisons give this week against the week "
            "before, with a percentage only above that number's floor.",
            "",
        ]
        return "\n".join(lines)

    # The team project's own files: where its calls are filed, its Slack and who is on it.

    async def _team(self) -> tuple[Any, str] | None:
        """The team project and its head, read once; None without a team project."""
        if hasattr(self, "_team_head"):
            return self._team_head
        self._team_head = None
        team = getattr(self.settings, "work_team_project_id", None)
        if team is not None:
            project = await self.db.get_project(team)
            if project is not None:
                repo = await self.storage.get_repo(project.state_repo_id)
                head = await self.storage.head_sha(repo, project.canonical_branch)
                if head:
                    self._team_head = (project, head)
        return self._team_head

    async def _team_file(self, path: str) -> str | None:
        found = await self._team()
        if found is None:
            return None
        project, head = found
        body = await self.storage.read_canonical_artifact_if_exists(
            repo_id=project.state_repo_id, commit_sha=head, path=path
        )
        return body.decode("utf-8", "replace") if body else None

    async def _folder(self) -> str | None:
        """The client's folder under the team project's meetings/."""
        from tin_lite.weekly_update_files import client_slug

        return await client_slug(self.db, self.settings, self.project.id)

    async def not_leads(self, persons: set[UUID], listed: list[str]) -> dict[UUID, str]:
        """Who is never a lead, with why: customers, people who already use the product,
        the team, the client's own team, other clients (on the team's own project), and the
        client's not_leads (domains, addresses or company names)."""
        from tin_lite import circleback

        if not persons:
            return {}
        routing = circleback.routing(await self._team_file(ROUTING_PATH))
        folder = await self._folder()
        team = getattr(self.settings, "work_team_project_id", None)
        own = self.project.id == team
        # The client's own people, or on the team's project every client's people.
        clients = tuple(
            entry for name, entries in routing.clients if own or name == folder for entry in entries
        )
        names = {
            str(name).strip().lower()
            for name in await self.db.pool.fetchval(
                """SELECT COALESCE(array_agg(name), '{}') FROM work_clients
                   WHERE ($2 AND project_id <> $1) OR (NOT $2 AND project_id = $1)""",
                self.project.id,
                own,
            )
            if name
        }
        if own:
            names |= {name for name, _entries in routing.clients}
        listed_entries = tuple(e for e in listed if "@" in e or "." in e)
        listed_names = {e for e in listed if "@" not in e and "." not in e}
        values = await self.db.pool.fetch(
            """SELECT record_id, field, lower(btrim(value_text)) AS value FROM record_values
               WHERE project_id = $1 AND record_id = ANY($2::uuid[])
                 AND field IN ('customer', 'web_tier', 'company')""",
            self.project.id,
            list(persons),
        )
        emails = await self.db.pool.fetch(
            """SELECT record_id, lower(value) AS value FROM record_identifiers
               WHERE project_id = $1 AND kind = 'email' AND record_id = ANY($2::uuid[])""",
            self.project.id,
            list(persons),
        )
        found: dict[UUID, str] = {}
        for row in values:
            value = row["value"] or ""
            if row["field"] == "customer" and value == "yes":
                found[row["record_id"]] = "a customer"
            elif row["field"] == "web_tier" and value == "user":
                found.setdefault(row["record_id"], "already uses the product")
            elif row["field"] == "company" and value:
                if value in listed_names:
                    found.setdefault(row["record_id"], "on config.json's not_leads")
                elif value in names:
                    found.setdefault(
                        row["record_id"], "another client" if own else "the client's own team"
                    )
        for row in emails:
            email = row["value"] or ""
            if "@" not in email:
                continue
            if routing.team and circleback._matches(email, routing.team):
                found.setdefault(row["record_id"], "the team")
            elif clients and circleback._matches(email, clients):
                found.setdefault(
                    row["record_id"], "another client" if own else "the client's own team"
                )
            elif listed_entries and circleback._matches(email, listed_entries):
                found.setdefault(row["record_id"], "on config.json's not_leads")
        return found

    # Tin Analytics.

    # What a line may link to.

    async def links(self, files: dict[str, Any]) -> dict[str, Any]:
        """links.json: pages from the week's data with what each is, and the people who did
        something this week, by company and role. Never a name, so none reaches the update."""

        def rows(name: str, *keys: str) -> list[dict[str, Any]]:
            source = files.get(name)
            found = source if isinstance(source, dict) else {}
            listed = [found.get(key) for key in keys]
            return [row for part in listed if isinstance(part, list) for row in part]

        googled = [
            row.get("key")
            for row in rows(
                "search", "page_this_week_vs_before", "ai_feature_pages_this_week_vs_before"
            )
        ]
        # Without Search Console, the site is where the pages Tin asked Google to index are: they
        # are only ever on a property the team opened to the project.
        ours = googled or [row["url"] for row in rows("shipped", "indexing_requested")]
        hosts = [host for url in ours if (host := linking.host_of(url))]
        site = self.site_host or (max(set(hosts), key=hosts.count) if hosts else None)
        # Google's own spelling of the host, with or without www.
        site = next((host for host in hosts if linking.same_site(host, site)), site)
        pages = linking.Pages()
        for post in await self._posts(files.get("shipped"), site):
            pages.add(*post)
        for item in rows("work", "work_items"):
            if item["finished_this_week"] and item["result_url"]:
                pages.add(
                    linking.public(item["result_url"], site), f"Finished task: {item['title']}"
                )
        for row in rows("shipped", "indexing_requested"):
            pages.add(linking.on_site(row["url"], site), "Google was asked to index it this week")
        for url in googled:
            pages.add(linking.on_site(url, site), "A page Google showed this week")
        for row in rows("site", "top_pages", "landing_pages"):
            path = row.get("path") if isinstance(row, dict) else None
            if site and isinstance(path, str) and path.startswith("/"):
                pages.add(
                    linking.on_site(f"https://{site}{path}", site), "A page visited this week"
                )
        for url, by_team in self.sent:
            # Anyone in the channel can post a link; only the team's may lead off the site.
            page = linking.shared(url, site) if by_team else linking.on_site(url, site)
            pages.add(page, "Sent in the client's Slack channel this week")
        for line in rows("work", "log"):
            for url in linking.in_text(line["text"]):
                pages.add(linking.public(url, site), f"In the log: {line['text']}")
        return {
            "note": "The only addresses a line may link to: `to` is a page's `url` or a "
            "person's `person` id, copied from here. Anything else is dropped.",
            "pages": pages.listed(),
            "people": self.linkable[: linking.MAX_PEOPLE],
        }

    async def _posts(self, shipped: Any, site: str | None) -> list[tuple[str | None, str]]:
        """The week's own posts that are live, address and what it is: on LinkedIn, and the
        blog posts Tin wrote."""
        from tin_lite.blog_publish import merge_key
        from tin_lite.blog_share import post_url
        from tin_lite.content_repository_delivery import saved_manifest

        since, until = self._bounds(self.start, self.end)
        found: list[tuple[str | None, str]] = []
        for row in await self.db.pool.fetch(
            """SELECT url, account_name, excerpt, published_at FROM linkedin_posts
               WHERE project_id = $1 AND url IS NOT NULL AND removed_at IS NULL
                 AND published_at >= $2 AND published_at < $3
               ORDER BY published_at LIMIT $4""",
            self.project.id,
            since,
            until,
            MAX_POSTS,
        ):
            day = row["published_at"].astimezone(self.tz).date()
            found.append(
                (
                    linking.public(row["url"], site),
                    f"LinkedIn post by {row['account_name']}, {wu.short_day(day)}: "
                    f"{_clean(row['excerpt'])}",
                )
            )
        commits = shipped.get("site_commits") if isinstance(shipped, dict) else None
        commits = commits.get("commits") if isinstance(commits, dict) else None
        merged = {
            int(number)
            for commit in commits or []
            for found_numbers in MERGED.findall(str(commit.get("message") or ""))
            for number in found_numbers
            if number
        }
        for row in await self.db.pool.fetch(
            """SELECT r.id, r.artifact_title AS title FROM workflow_runs r
               JOIN workflows w ON w.id = r.workflow_id AND w.key = 'content.blog_post'
               WHERE r.project_id = $1 AND r.status = 'succeeded'
                 AND r.created_at >= $2 AND r.created_at < $3
               ORDER BY r.created_at DESC LIMIT $4""",
            self.project.id,
            since - POST_LOOKBACK,
            until,
            MAX_POSTS,
        ):
            try:
                merge = await self.db.get_effect(merge_key(row["id"]))
                result = (merge.result or {}) if merge and merge.status == "completed" else {}
                url = result.get("post_url") if result.get("status") == "merged" else None
                if url is None:
                    # A pull request somebody merged: live once this week's commits hold it.
                    saved = await self.db.get_effect(f"{row['id']}:procedure_canonical_commit")
                    number = ((saved.result or {}) if saved else {}).get("pull_request_number")
                    if number not in merged:
                        continue
                    run = await self.db.get_run(row["id"])
                    url = post_url((await saved_manifest(self.db, self.storage, run)).get("body"))
            except Exception as exc:  # noqa: BLE001 — one post without a link is no loss
                logger.warning("weekly update post address failed: %s", type(exc).__name__)
                continue
            found.append((linking.on_site(url, site), f"Blog post: {row['title'] or 'new'}"))
        return found

    async def site(self) -> dict[str, Any]:
        traffic = self.integrations.agent_traffic
        connection = await self.db.get_integration_connection(
            project_id=self.project.id, provider_key="analytics.agent_traffic"
        )
        if connection is None:
            self.status["site"] = "not connected"
            return {"status": "not connected"}
        self.site_host = linking.host_of(site_url(connection.configuration or {}))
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

    def _google_through(self, rows: list[dict]) -> None:
        """Google fills a day two to three days late. While the week's last days are missing its
        numbers are a part of a week, so they aren't compared with a whole one."""
        last = max((date.fromisoformat(row["keys"][0]) for row in rows), default=None)
        # Past the lag, a missing day is a day without impressions.
        if last is None or last >= self.end or self.today > self.end + GSC_LAG:
            return
        why = f"so far, to {last:%a %b} {last.day}"
        for metric in GOOGLE_SERIES:
            self.not_compared[metric] = why
        self.status["search"] = f"ok, but Google's numbers for the week run only to {last}"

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
        # The weeks Google had anything for: a feature with no rows in one of them is a real 0.
        counted = set(weeks["impressions"])
        self._google_through(daily.get("rows") or [])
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
                weeks["impressions"].get(s, 0 if s >= AI_SCOPE_SINCE and s in counted else None)
                for s, _e in self.weeks
            ]
            self.series["ai_feature_clicks"] = [
                weeks["clicks"].get(s, 0 if s >= AI_SCOPE_SINCE and s in counted else None)
                for s, _e in self.weeks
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

    async def people(self, not_leads: list[str]) -> dict[str, Any]:
        known = await self.db.pool.fetchval(
            "SELECT min(created_at) FROM records WHERE project_id = $1", self.project.id
        )
        if known is None:
            self.status["people"] = "no people yet"
            return {"status": "no people yet"}
        since, until = self._bounds(self.first, self.end)
        week_since, week_until = self._bounds(self.start, self.end)
        buying = await posthog_visits.buying_pages(self.storage, self.project)
        async with self.db.pool.acquire() as conn:
            everyone = await numbers.leads(conn, self.project.id, buying=buying)
            reached = await numbers.contacts(conn, self.project.id)
            written = await numbers.messages(conn, self.project.id, since, until)
            # Whoever sent lately: someone who stopped long ago has nothing left to read.
            lately = week_until - timedelta(days=numbers.HAND_DAYS)
            asked_by = {c["sender"] for c in reached if c["sent_at"] >= lately}
            read = [await numbers.reads(conn, self.project.id, who) for who in sorted(asked_by)]
            lists = await conn.fetchrow(
                "SELECT min(finished_at) AS first, max(finished_at) AS last FROM workflow_runs "
                "WHERE project_id = $1 AND executor = $2 AND status = 'succeeded'",
                self.project.id,
                LINKEDIN_CONNECTIONS_WORKFLOW_NAME,
            )
            events = await conn.fetch(
                """SELECT COALESCE(r.merged_into, r.id) AS person, e.kind,
                          COALESCE(e.occurred_at, e.recorded_at) AS at,
                          e.detail->>'source' AS source,
                          (SELECT v.value_number FROM record_values v
                           WHERE v.record_id = COALESCE(r.merged_into, r.id)
                             AND v.field = $5) AS fit,
                          (SELECT v.value_text FROM record_values v
                           WHERE v.record_id = COALESCE(r.merged_into, r.id)
                             AND v.field = 'company') AS company
                   FROM record_events e JOIN records r ON r.id = e.record_id
                   WHERE e.project_id = $1 AND e.kind = ANY($2::text[])
                     AND COALESCE(e.occurred_at, e.recorded_at) >= $3
                     AND COALESCE(e.occurred_at, e.recorded_at) < $4""",
                self.project.id,
                list(PEOPLE_EVENTS),
                since,
                until,
                people_icp.FIT,
            )
        left_out = await self.not_leads(
            {lead["person"] for lead in everyone} | {event["person"] for event in events},
            not_leads,
        )

        def monday(at: datetime) -> date:
            local = at.astimezone(self.tz).date()
            return local - timedelta(days=local.weekday())

        # Leads: each once, in the week they became one.
        by_week: dict[date, list[dict[str, Any]]] = defaultdict(list)
        not_counted: dict[str, set[UUID]] = defaultdict(set)
        for lead in everyone:
            week = monday(lead["at"])
            if lead["person"] not in left_out:
                by_week[week].append(lead)
            elif week == self.start:
                not_counted[left_out[lead["person"]]].add(lead["person"])

        # Which sources had anything to say, week by week. A week without one isn't a 0 there.
        seen_from: dict[str, dict[date, int]] = defaultdict(lambda: defaultdict(int))
        companies: dict[date, dict[str, str]] = defaultdict(dict)
        connected: dict[date, set[UUID]] = defaultdict(set)
        viewers: dict[UUID, bool] = {}
        did: dict[UUID, dict[str, Any]] = {}

        def note(person: UUID, kind: str, at: datetime) -> None:
            seen = did.setdefault(person, {"did": defaultdict(int), "first": at, "last": at})
            seen["did"][kind] += 1
            seen["first"], seen["last"] = min(seen["first"], at), max(seen["last"], at)

        accepted = {c["person"] for c in reached if c["accepted_at"] is not None}
        for event in events:
            person, kind, week = event["person"], event["kind"], monday(event["at"])
            fits = (event["fit"] or 0) >= people_icp.FIT_SHOWN
            if kind == "new_connection":
                if person not in accepted and person not in left_out:
                    connected[week].add(person)
                continue
            seen_from[kind][week] += 1
            if person in left_out:
                continue
            if kind == "visited" and event["source"] == COMPANY_VISIT:
                if fits and (key := company_key(event["company"])):
                    companies[week].setdefault(key, " ".join(event["company"].split()))
                continue
            if week == self.start:
                note(person, kind, event["at"])
                if kind == "viewed":
                    viewers[person] = fits
        for contact in reached:
            if contact["accepted_at"] and week_since <= contact["accepted_at"] < week_until:
                note(contact["person"], "accepted", contact["accepted_at"])
            if contact["replied_at"] and week_since <= contact["replied_at"] < week_until:
                note(contact["person"], "replied", contact["replied_at"])
        # What made someone a lead can be something nothing above read: a reply in a thread
        # they started, or a colleague's visit.
        for lead in by_week[self.start]:
            if lead["kind"] not in (did.get(lead["person"]) or {"did": {}})["did"]:
                note(lead["person"], lead["kind"], lead["at"])
        bounds = {s: self._bounds(s, e) for s, e in self.weeks}
        weekly_outreach = {s: numbers.period(reached, written, *b) for s, b in bounds.items()}
        ran = {s: set() for s, _e in self.weeks}
        for kind, by in seen_from.items():
            for week in _measured_weeks([s for s, _e in self.weeks], by):
                ran[week].add(kind)
        first_asked = min((c["sent_at"] for c in reached if c["how"] == "request"), default=None)

        def was_read(source: str, week: date) -> bool:
            return all(r[source] is not None and r[source] >= bounds[week][1] for r in read)

        asking = [s for s, _e in self.weeks if first_asked and monday(first_asked) <= s]
        for week in asking:
            if weekly_outreach[week]["accepted"] or was_read("accepts", week):
                ran[week].add("accepted")

        # Weeks before Tin kept this project's people hold only what was read back later, so they
        # have no number. The week reported always has one: the update names its leads.
        known_week = min(known.astimezone(self.tz).date(), self.end)
        for week, last in self.weeks:
            if last < known_week:
                ran[week].clear()
        self.series["leads"] = [len(by_week[s]) if ran[s] else None for s, _e in self.weeks]
        self.lead_parts = {
            kind: [
                sum(lead["kind"] == kind for lead in by_week[s])
                if LEAD_SOURCE[kind] in ran[s]
                else None
                for s, _e in self.weeks
            ]
            for kind in numbers.LEAD_KINDS
        }
        self.series["companies_seen"] = [
            len(companies[s]) if "visited" in ran[s] else None for s, _e in self.weeks
        ]
        # Each read of a member's connections list dates everyone new on it, so the weeks from
        # the first read to the last are known.
        self.series["new_connections"] = [
            len(connected[s])
            if connected[s] or (lists["first"] and lists["first"] < bounds[s][1] <= lists["last"])
            else None
            for s, _e in self.weeks
        ]
        self.series["connection_requests_sent"] = [
            weekly_outreach[s]["sent"] if s in asking else None for s, _e in self.weeks
        ]
        self.series["connection_requests_accepted"] = [
            weekly_outreach[s]["accepted"] if "accepted" in ran[s] else None for s, _e in self.weeks
        ]
        not_measured = self._people_sources(ran)

        def week_line(week: date) -> dict[str, Any]:
            line = weekly_outreach[week]
            read_accepts = "accepted" in ran[week] or not asking
            read_inbox = line["replied"] or was_read("inbox", week)
            return {
                **line,
                "accepted": line["accepted"] if read_accepts else numbers.NOT_MEASURED,
                "replied": line["replied"] if read_inbox else numbers.NOT_MEASURED,
            }

        titles = {}
        if reached:
            async with self.db.pool.acquire() as conn:
                titles = {c["id"]: c["name"] for c in await campaigns.listed(conn, self.project.id)}
        outreach = {
            "this_week": week_line(self.start),
            "last_week": week_line(self.start - timedelta(days=7)),
            "so_far": self._so_far(reached, titles),
        }

        leads_now = {lead["person"]: lead for lead in by_week[self.start]}
        fit = {
            row["record_id"]: row["value_number"]
            for row in await self.db.pool.fetch(
                "SELECT record_id, value_number FROM record_values "
                "WHERE field = $1 AND record_id = ANY($2::uuid[])",
                people_icp.FIT,
                list(leads_now),
            )
        }
        chosen = sorted(leads_now, key=lambda p: (-(fit.get(p) or 0), leads_now[p]["at"]))
        chosen = chosen[: wu.MAX_TABLE_ROWS]
        earlier = {lead["person"] for lead in everyone if monday(lead["at"]) < self.start}
        returned = sorted(
            (p for p in did if p in earlier and p not in left_out),
            key=lambda p: did[p]["last"],
            reverse=True,
        )
        values = await self.db.pool.fetch(
            """SELECT record_id, field, value_text, value_number, reason FROM record_values
               WHERE record_id = ANY($1::uuid[])
                 AND field IN ('name', 'headline', 'company', 'position', 'location',
                               'web_source', 'web_tier', 'web_summary', 'customer',
                               'fit_score', 'intent_score')""",
            [*chosen, *returned[:MAX_RETURNED]],
        )
        fields: dict[UUID, dict[str, Any]] = defaultdict(dict)
        for value in values:
            shown = (
                value["value_text"] if value["value_text"] is not None else value["value_number"]
            )
            if value["field"] in {"web_source", people_icp.FIT} and value["reason"]:
                shown = {"value": shown, "why": value["reason"][:300]}
            key = LEAD_KEYS.get(value["field"], value["field"])
            fields[value["record_id"]][key] = shown
        new = await self.db.pool.fetchval(
            """SELECT count(*) FROM records WHERE project_id = $1 AND merged_into IS NULL
               AND created_at >= $2 AND created_at < $3""",
            self.project.id,
            week_since,
            week_until,
        )
        customers = await self.db.pool.fetchval(
            """SELECT count(*) FROM record_values WHERE project_id = $1 AND field = 'customer'
               AND value_text = 'yes' AND set_by_kind = 'member'
               AND set_at >= $2 AND set_at < $3""",
            self.project.id,
            week_since,
            week_until,
        )
        engaged = await self.db.pool.fetchval(
            """SELECT count(DISTINCT COALESCE(r.merged_into, r.id))
               FROM record_events e JOIN records r ON r.id = e.record_id
               WHERE e.project_id = $1 AND e.kind IN ('reacted', 'commented')
                 AND COALESCE(e.occurred_at, e.recorded_at) >= $2
                 AND COALESCE(e.occurred_at, e.recorded_at) < $3""",
            self.project.id,
            week_since,
            week_until,
        )

        def day(value) -> str:
            return value.astimezone(self.tz).date().isoformat()

        def about(person: UUID) -> dict[str, Any]:
            seen = did[person]
            return {
                "person_id": str(person),
                **fields.get(person, {}),
                "did": dict(sorted(seen["did"].items())),
                "first_this_week": day(seen["first"]),
                "last_this_week": day(seen["last"]),
            }

        await self._keep_linkable(did, left_out, leads_now)
        leads = [
            {"lead": index + 1, "lead_since": day(leads_now[person]["at"]), **about(person)}
            for index, person in enumerate(chosen)
        ]
        back = [about(person) for person in returned[:MAX_RETURNED]]
        top = [
            {
                key: lead.get(key)
                for key in (
                    "lead",
                    "person_id",
                    "name",
                    "company",
                    "headline",
                    "position",
                    "intent",
                    "fit",
                    "web_summary",
                    "did",
                    "signal",
                    "last_this_week",
                )
                if lead.get(key) is not None
            }
            for lead in top_leads(leads)
        ]
        # Names stay in top_leads, for the thread's table; the lists go without them.
        for lead in (*leads, *back):
            lead.pop("name", None)
        return {
            "leads_this_week": self.series["leads"][-1],
            "parts_this_week": {part: v[-1] for part, v in self.lead_parts.items()},
            "not_measured_this_week": not_measured,
            "profile_viewers_this_week": {"named": len(viewers), "fit": sum(viewers.values())}
            if "viewed" in ran[self.start]
            else numbers.NOT_MEASURED,
            "companies_seen_this_week": sorted(companies[self.start].values(), key=str.casefold),
            "new_connections_this_week": self.series["new_connections"][-1],
            "outreach": outreach if reached else "no outreach yet",
            "engaged_on_linkedin_this_week": engaged,
            "people_added_this_week": new,
            "marked_customer_this_week": customers,
            "not_counted_this_week": {why: len(who) for why, who in sorted(not_counted.items())},
            "leads": leads,
            "top_leads": top,
            "earlier_leads_back_this_week": {"count": len(returned), "people": back},
            "note": "Name a lead's company in the update, never the person. top_leads are the "
            "week's leads, all of leads_this_week, and Tin posts them as a table in the thread; "
            "give each its who and what they did. A person is a lead once: "
            "earlier_leads_back_this_week were counted in an earlier week and came back, worth a "
            "highlight when they did something strong, never added to this week's leads. "
            "companies_seen, new_connections and engaged_on_linkedin are each their own number. "
            "'not measured' means Tin couldn't read it: never write it as 0 or as a fall.",
        }

    async def _keep_linkable(
        self, did: dict[UUID, dict[str, Any]], left_out: dict[UUID, str], leads: Any
    ) -> None:
        """Everyone who did something this week and may be named by company, the leads first,
        then by fit: more people than the thread's table, such as someone who only accepted."""
        known: dict[UUID, dict[str, Any]] = defaultdict(dict)
        for value in await self.db.pool.fetch(
            """SELECT record_id, field, value_text, value_number FROM record_values
               WHERE record_id = ANY($1::uuid[])
                 AND field IN ('company', 'position', 'headline', $2)""",
            [person for person in did if person not in left_out],
            people_icp.FIT,
        ):
            shown = value["value_text"] or value["value_number"]
            if shown is not None:
                known[value["record_id"]][value["field"]] = shown
        ranked = sorted(
            known, key=lambda p: (p not in leads, -(known[p].get(people_icp.FIT) or 0), str(p))
        )
        self.linkable = [
            {
                "person": str(person),
                "company": about.get("company"),
                "role": about.get("position") or about.get("headline"),
                "did": dict(sorted(did[person]["did"].items())),
            }
            for person in ranked
            if (about := known[person]).get("company") or about.get("headline")
        ]

    def _so_far(self, reached: list[dict[str, Any]], titles: dict[UUID, str]) -> list[dict]:
        """Each campaign so far, and everything sent, as the Campaigns page and the daily post
        say it on the day this is read."""
        now = datetime.now(UTC)

        def line(name: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
            found = numbers.standing(rows, now)
            return {
                "campaign": name,
                "sent": found["sent"],
                "accepted": found["accepted"],
                "acceptance_rate": numbers.acceptance_words(found),
                "replied": found["replied"],
            }

        groups = numbers.by_campaign(reached)
        outside = groups.pop(None, [])
        lines = [line(titles.get(key, "An earlier campaign"), rows) for key, rows in groups.items()]
        if outside:
            lines.append(line("Outside a campaign", outside))
        return [*lines, line("Everything", reached)]

    def _people_sources(self, ran: dict[date, set[str]]) -> list[str]:
        """What wasn't measured this week, by name. Weeks that didn't have the same sources
        aren't compared: the chart has room to name one of them, so more are only said."""
        now, last = ran[self.start], ran[self.start - timedelta(days=7)]
        ever = set().union(*ran.values())
        stopped = [words for kind, words in SOURCE_WORDS.items() if kind in ever - now]
        if stopped:
            self.status["people"] = f"ok, but not measured this week: {', '.join(stopped)}"
        for kinds, week in ((last - now, "this week"), (now - last, "last week")):
            if kinds:
                names = [SOURCE_WORDS[kind] for kind in kinds]
                what = names[0] if len(names) == 1 else "some sources"
                self.not_compared["leads"] = f"{what} not measured {week}"
                break
        return stopped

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
        # A week PostHog got nothing at all is a week it wasn't measuring, not a week of zeros.
        measured = {start for weeks in by_event.values() for start in weeks}

        def people(event: str) -> list[int | None]:
            return [
                by_event[event].get(s, {}).get("people", 0) if s in measured else None
                for s, _e in self.weeks
            ]

        series = {event: people(event) for event in chosen}
        if "$pageview" in by_event:
            self.series["posthog_visitors"] = people("$pageview")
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
                 AND w.key <> ALL($4::text[])
               ORDER BY r.created_at LIMIT $5""",
            self.project.id,
            since,
            until,
            [wu.KEY, wu.WRITER_KEY, *REPORT_RUNS],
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
                    # Done inside the week; anything else was not finished in it.
                    "finished_this_week": row["state"] == "done"
                    and row["state_changed_at"] is not None
                    and since <= row["state_changed_at"] < until,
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
            "note": "Only items with finished_this_week true are finished work; the rest were "
            "open, waiting or finished after the week and never count as done. side 'client' "
            "items are the client's own to-dos, not work the team did. Log lines are dated "
            "inside the week.",
        }

    # What shipped: indexing requests and the site's commits.

    async def shipped(self) -> dict[str, Any]:
        from tin_lite.integrations import GITHUB_PROVIDER

        since, until = self._bounds(self.start, self.end)
        indexed = await self.db.pool.fetch(
            """SELECT url, finished_at FROM search_indexing_requests
               WHERE project_id = $1 AND outcome = 'requested'
                 AND finished_at >= $2 AND finished_at < $3
               ORDER BY finished_at LIMIT $4""",
            self.project.id,
            since,
            until,
            MAX_INDEXED,
        )
        found: dict[str, Any] = {
            "indexing_requested": [
                {"url": row["url"], "on": row["finished_at"].astimezone(self.tz).date().isoformat()}
                for row in indexed
            ],
        }
        connection = await self.db.get_integration_connection(
            project_id=self.project.id, provider_key=GITHUB_PROVIDER
        )
        if connection is None or connection.status != "connected":
            found["site_commits"] = "not connected"
            return found
        try:
            commits = await self.integrations.github_recent_commits(
                project_id=self.project.id, since=since, until=until, limit=MAX_COMMITS
            )
        except Exception as exc:  # noqa: BLE001 — the commits are one part of this source
            found["site_commits"] = _failed(exc)
            return found
        for commit in commits["commits"]:
            try:
                at = datetime.fromisoformat(str(commit.pop("at")).replace("Z", "+00:00"))
                commit["on"] = at.astimezone(self.tz).date().isoformat()
            except ValueError:
                commit["on"] = None
        found["site_commits"] = commits
        found["note"] = (
            "Commits on the site's default branch this week, so live. A commit by a [bot] "
            "login merged from Tin's pull request is the team's work; one by a person on the "
            "client's team is theirs unless the log or the board says the team did it."
        )
        return found

    # Calls.

    async def meetings(self) -> str:
        """The client's calls in the week, whole, and the summary of the last call before it,
        from the team project's meetings/<client>/ folder: every call filed there, whether
        Circleback, another recorder or a teammate filed it, by the date its name starts with."""
        folder = await self._folder()
        found = await self._team()
        if found is None or folder is None:
            self.status["meetings"] = "no meetings folder for this client"
            return ""
        project, head = found
        prefix = f"meetings/{folder}/"
        dated: list[tuple[date, str]] = []
        for path in await self.storage.list_canonical_files_at(
            repo_id=project.state_repo_id, revision=head
        ):
            if (
                not path.startswith(prefix)
                or not path.endswith(".md")
                or "/" in path[len(prefix) :]
            ):
                continue
            match = DATED.match(path[len(prefix) :])
            if not match:
                continue
            try:
                dated.append((date.fromisoformat(match.group(1)), path))
            except ValueError:
                continue
        dated.sort()
        in_week = [path for day, path in dated if self.start <= day <= self.end][:MAX_WEEK_CALLS]
        before = [path for day, path in dated if day < self.start][-1:]
        if not in_week and not before:
            self.status["meetings"] = "no calls filed for this client"
            return ""

        async def read(path: str) -> str:
            body = await self.storage.read_canonical_artifact_if_exists(
                repo_id=project.state_repo_id, commit_sha=head, path=path
            )
            return _clean((body or b"").decode("utf-8", "replace")).strip()

        parts = [
            "# The client's calls",
            "",
            "The calls in the week are whole, with their transcripts: what the team showed, "
            "delivered and agreed there is the team's work, and what the client said shows what "
            "they care about and what they liked. A number said on a call is never a source for "
            "the update; it comes from the data or not at all. Never mention a call in the update.",
            "",
        ]
        left = WEEK_CALLS_CHARS
        if in_week:
            parts += ["## Calls in the week", ""]
            for path in in_week:
                text = (await read(path))[: min(WEEK_CALL_CHARS, max(left, 0))]
                left -= len(text)
                if text:
                    parts += [text, "", "---", ""]
        if before:
            text = (await read(before[0])).split("\n## Transcript", 1)[0][:MEETING_CHARS]
            if text:
                parts += ["## The last call before the week, its summary", "", text, ""]
        self.status["meetings"] = f"ok: {len(in_week)} in the week"
        return "\n".join(parts).rstrip("-\n ") + "\n"

    # Slack.

    async def slack(self) -> str:
        """The week's messages in the client's channels in the team's Slack, from the week's
        Monday to when the run started, oldest first. The channels and who is on the team come
        from the team project's reports/weekly-update/slack.json:
        {"team": {"U0...": "Ege Demir"}, "clients": {"cruvo": ["C0..."]}}."""
        folder = await self._folder()
        found = await self._team()
        if found is None or folder is None:
            self.status["slack"] = "no team project"
            return ""
        team_project, _head = found
        raw = await self._team_file(SLACK_CONFIG_PATH)
        try:
            listed = json.loads(raw) if raw else {}
        except ValueError:
            self.status["slack"] = f"{SLACK_CONFIG_PATH} in the team project is not JSON"
            return ""
        listed = listed if isinstance(listed, dict) else {}
        clients = listed.get("clients") if isinstance(listed.get("clients"), dict) else {}
        channels = [
            c
            for c in (clients.get(folder) or [])
            if isinstance(c, str) and re.fullmatch(r"[CG][A-Z0-9]{2,40}", c)
        ][:MAX_CHANNELS]
        if not channels:
            self.status["slack"] = "no channels listed for this client"
            return ""
        people = listed.get("team") if isinstance(listed.get("team"), dict) else {}
        people = {str(k): str(v)[:60] for k, v in people.items()}

        def who(user: str) -> str:
            if user in people:
                return f"team ({people[user]})"
            if user.startswith("B"):
                return "a bot"
            return "client"

        def plain(text: str) -> str:
            text = MENTION.sub(lambda m: "@" + people.get(m.group(1), "someone"), text or "")
            return " ".join(_clean(text).split())[:SLACK_MESSAGE_CHARS]

        def keep(message: dict) -> None:
            by_team = message["user"] in people
            self.sent += [(url, by_team) for url in linking.in_text(_clean(message["text"]))]

        since, until = self._bounds(self.start, self.end)
        oldest = since.timestamp()
        parts = [
            "# Slack this week",
            "",
            "The week's messages in the client's channels with the team, oldest first, with "
            "their thread replies. `team (name)` is someone on the team, `client` someone on the "
            "client's side, `a bot` a tool's post (Tin's own reports among them). What the team "
            "sent or delivered here is the team's work; what the client said shows what they "
            "care about. Messages after Sunday are marked: context only, never this week's work. "
            "Never contradict what the team told the client here; use the same counts. Lines about "
            "fees are left out and anything shaped like a credential is masked.",
            "",
        ]
        read, problems, total = 0, [], 0
        for channel in channels:
            messages: list[dict] = []
            cursor = ""
            try:
                # The writer turns the pack into words for the client: only a channel the
                # client's workspace shares, where they already see every message, is read.
                if not await self.integrations.slack.shared_externally(
                    team_project.id, channel_id=channel
                ):
                    problems.append(f"{channel}: not shared with the client, left out")
                    continue
                for _page in range(SLACK_PAGES):
                    page = await self.integrations.slack.history(
                        team_project.id, channel_id=channel, oldest=oldest, cursor=cursor
                    )
                    messages += page["messages"]
                    cursor = page["next_cursor"]
                    if not cursor:
                        break
            except Exception as exc:  # noqa: BLE001 — one channel missing is a recorded gap
                problems.append(f"{channel}: {_failed(exc)}")
                continue
            read += 1
            lines = [f"## Channel {channel}", ""]
            for message in sorted(messages, key=lambda m: float(m["ts"])):
                at = datetime.fromtimestamp(float(message["ts"]), UTC)
                local = at.astimezone(self.tz)
                late = " (after the week)" if at >= until else ""
                text = plain(message["text"])
                if not text:
                    continue
                lines.append(f"- {local:%a %b %d %H:%M}{late} · {who(message['user'])}: {text}")
                if not late:
                    keep(message)
                for reply in message.get("replies") or []:
                    if said := plain(reply["text"]):
                        lines.append(f"  - reply · {who(reply['user'])}: {said}")
                        if not late:
                            keep(reply)
            block = "\n".join(lines) + "\n"
            if total + len(block) > SLACK_CHARS:
                block = block[: max(SLACK_CHARS - total, 0)] + "\n(cut here)\n"
            total += len(block)
            parts.append(block)
        status = f"ok: {read} of {len(channels)} channels"
        if problems:
            status += "; " + "; ".join(problems)
        self.status["slack"] = status[:400]
        return "\n".join(parts) if read else ""
