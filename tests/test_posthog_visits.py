"""A person's visits from PostHog, one event a session, and the intent they add up to."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from test_connection_collection import collection_db as collection_db
from test_linkedin_engagers import Router
from test_rb2b import client, payload, rb2b_fixture, set_up

from tin_lite import people_intent, posthog_connection, posthog_visits, rb2b, visit_engagement
from tin_lite import people_records as records
from tin_lite.integrations import POSTHOG_PROVIDER
from tin_lite.rb2b_activities import RB2BActivities

NOW = datetime(2026, 12, 17, 12, tzinfo=UTC)
PERSON = "0190aaaa-bbbb-7ccc-8ddd-eeeeeeeeeeee"
BASE = "https://us.posthog.com/project/1/replay/"


def at(days: float = 0, seconds: float = 0, *, now: datetime = NOW) -> str:
    return (now - timedelta(days=days) + timedelta(seconds=seconds)).isoformat()


def row(when, event, path, *, before=None, seconds=None, scroll=None, session="s-0001-aaaa", **x):
    """One event in rb2b.EVENT_COLUMNS order."""

    return [
        when,
        event,
        path,
        before,
        seconds,
        x.get("utm_source"),
        None,
        None,
        None,
        x.get("referrer"),
        f"https://acme.test{path}",
        x.get("title"),
        scroll,
        x.get("city", "Nashville"),
        x.get("region", "Tennessee"),
        x.get("country", "United States"),
        x.get("device", "Desktop"),
        x.get("browser", "Chrome"),
        session,
        x.get("person", PERSON),
        x.get("distinct", "anon-1"),
    ]


def session(session_id: str, days: float, pages: list[tuple], *, now: datetime = NOW, **x):
    """A session's page views and its page leave: pages are (path, seconds, scroll)."""

    rows, clock, before = [], 0.0, None
    for path, seconds, scroll in pages:
        rows.append(
            row(
                at(days, clock, now=now),
                "$pageview",
                path,
                before=before and before[0],
                seconds=before and before[1],
                scroll=before and before[2],
                session=session_id,
                **x,
            )
        )
        clock += seconds
        before = (path, seconds, scroll)
    rows.append(
        row(
            at(days, clock, now=now),
            "$pageleave",
            before[0],
            before=before[0],
            seconds=before[1],
            scroll=before[2],
            session=session_id,
            **x,
        )
    )
    return rows


def visited(days, *, active=None, opened=0, pages=(), session_id="", source="rb2b", **numbers):
    return {
        "kind": "visited",
        "at": NOW - timedelta(days=days),
        "detail": {
            "source": source,
            **({"session_id": session_id} if session_id else {}),
            "open_seconds": opened,
            "active_seconds": active,
            "clicks": numbers.get("clicks"),
            "keys": numbers.get("keys"),
            "mouse": numbers.get("mouse"),
            "stops": [
                {"path": path, "seconds": seconds, **({"scroll": scroll} if scroll else {})}
                for path, seconds, scroll in pages
            ],
        },
    }


# The visits, counted.


def test_a_visitor_with_no_mouse_or_keys_and_no_active_time_is_no_person():
    def bot(events):
        return visit_engagement.measures(events, now=NOW)["bot"]

    read = [("/pricing", 1, 100), ("/demo", 1, 0)]
    seen = [visited(d, active=1, clicks=0, keys=0, mouse=0, pages=read) for d in range(6)]
    assert bot(seen)
    # Visits nobody recorded prove nothing either way.
    assert not bot([visited(d, pages=read) for d in range(6)])
    moved = [{**seen[0], "detail": {**seen[0]["detail"], "mouse": 40}}, *seen[1:]]
    assert not bot(moved)
    assert not bot([visited(1, active=30, clicks=0, keys=0, mouse=0, pages=read)])


def test_only_the_persons_own_visits_of_the_last_90_days_count():
    old = [visited(91, active=300), visited(3, active=300, source="rb2b_company")]
    numbers = visit_engagement.measures(old, now=NOW)["numbers"]
    assert numbers["visits"] == 0 and numbers["last_visit"] is None


def test_buying_pages_are_the_projects_own_or_the_usual_ones():
    page = visit_engagement.buying_page
    assert page("/Pricing/") == "/pricing" and page("/book-a-demo?x=1") == "/book"
    assert page("/contact-us") == "/contact" and page("/blog/pricing-tips") is None
    assert page("/pricing", ("/talk-to-sales",)) is None
    assert page("/talk-to-sales", ("/talk-to-sales",)) == "/talk-to-sales"


def test_the_panes_numbers_and_one_session_kept_twice():
    events = [
        visited(
            5, active=30, opened=90, session_id="s1", pages=[("/", 40, 95), ("/pricing", 50, 0)]
        ),
        # The same session under RB2B's second hit: one visit, the fuller one.
        visited(5, active=10, opened=40, session_id="s1", pages=[("/", 40, 95)]),
        visited(2, active=20, opened=60, session_id="s2", pages=[("/docs/", 60, 100)]),
        # A visit RB2B named that PostHog had no session for.
        {"kind": "visited", "at": at(1), "detail": {"source": "rb2b", "stopped_at": "/demo"}},
    ]
    numbers = visit_engagement.measures(events, now=NOW)["numbers"]
    assert numbers["visits"] == 3
    assert (numbers["active_seconds"], numbers["open_seconds"]) == (50, 150)
    assert (numbers["pages_read"], numbers["pages_read_to_end"]) == (4, 2)
    assert numbers["buying_pages"] == ["/pricing", "/demo"]


def test_a_projects_own_buying_pages_are_read_from_its_file():
    text = "# Buying pages\n\n- /pricing\n- `/Book-a-Call/`: the calendar\nnot/a/path\n* /pricing\n"
    assert visit_engagement.buying_pages(text) == ("/pricing", "/book-a-call")
    assert visit_engagement.buying_pages("Nothing here yet.") == visit_engagement.BUYING_PAGES
    assert visit_engagement.buying_pages(None) == visit_engagement.BUYING_PAGES


# A session as a visit.


def test_a_session_keeps_its_numbers_place_device_and_scroll_on_each_page():
    events = session("s-0001-aaaa", 1, [("/", 30, 0.4), ("/pricing", 45.4, 0.92), ("/", 10, 1)])
    seen = posthog_visits.session_visit(
        "s-0001-aaaa", events, ["s-0001-aaaa", 53_400, 7, 0, 212], BASE
    )
    assert seen["stops"] == [
        {"path": "/", "url": "https://acme.test/", "seconds": 30, "scroll": 40},
        {"path": "/pricing", "url": "https://acme.test/pricing", "seconds": 45, "scroll": 92},
        {"path": "/", "url": "https://acme.test/", "seconds": 10, "scroll": 100},
    ]
    detail = posthog_visits.detail_of(seen)
    assert {key: detail[key] for key in rb2b.NUMBERS} == {
        "open_seconds": 85,
        "active_seconds": 53,
        "clicks": 7,
        "keys": 0,
        "mouse": 212,
        "city": "Nashville",
        "region": "Tennessee",
        "country": "United States",
        "device": "Desktop",
        "browser": "Chrome",
    }
    assert detail["session_id"] == "s-0001-aaaa" and detail["source"] == "posthog"
    assert detail["replay_url"] == BASE + "s-0001-aaaa"
    assert detail["summary"] == "Direct · read / → /pricing → / (3 pages)"
    assert records.visit_numbers(detail) == {
        "open_seconds": 85,
        "active_seconds": 53,
        "location": "Nashville, Tennessee, United States",
        "device": "Desktop · Chrome",
    }
    assert records.visit_pages(detail)[1]["scroll"] == 92


def test_a_recording_answer_that_isnt_numbers_reads_as_no_recording():
    assert (
        rb2b.activity(None)
        == rb2b.activity(["s", "soon", None, True, -4])
        == {
            "active_seconds": None,
            "clicks": None,
            "keys": None,
            "mouse": None,
        }
    )
    events = session("s-0001-aaaa", 1, [("/", 30, "far")])
    seen = posthog_visits.session_visit("s-0001-aaaa", events, ["s-0001-aaaa", "x"], BASE)
    assert seen["active_seconds"] is None and seen["replay_url"] == ""
    assert "scroll" not in seen["stops"][0]
    # A session with no page view is no visit.
    assert posthog_visits.session_visit("s-0001-aaaa", events[-1:], None, BASE) is None


def test_the_queries_pass_tins_hogql_checks_and_quote_what_they_are_given():
    queries = [
        posthog_visits.sessions_query([PERSON], ["it's@acme.test"]),
        posthog_visits.sessions_query([], ["anon-1"]),
        posthog_visits.events_query(["s-0001-aaaa", "s-0002-bbbb"]),
        rb2b.session_query("s-0001-aaaa"),
        rb2b.replay_query("s-0001-aaaa"),
        rb2b.active_query(["s-0001-aaaa"]),
    ]
    for query in queries:
        posthog_connection.check_hogql(query)
    assert "'it\\'s@acme.test'" in queries[0]
    assert all("raw_session_replay_events" not in query for query in queries)
    assert "$prev_pageview_max_scroll_percentage" in queries[3]
    # Ids that aren't ids never reach a query.
    assert posthog_visits.clean_ids([PERSON, "x' OR 1=1", None], ["a", "", 7, "b" * 300]) == (
        [PERSON],
        ["a"],
    )


def test_answers_that_arent_the_rows_asked_for_are_left_out():
    rows = [["s-0001-aaaa", at(2), at(2, 60)], [None, at(1)], ["s-0002-bbbb", "soon", 5], "x"]
    assert [found[0] for found in posthog_visits.sessions_from(rows)] == ["s-0001-aaaa"]
    events = [*session("s-0001-aaaa", 2, [("/", 5, 0)]), ["short"], None]
    assert list(posthog_visits.by_session(events)) == ["s-0001-aaaa"]
    # An answer filled to PostHog's limit may have cut its last session short.
    full = [
        *session("s-0001-aaaa", 2, [("/", 5, 0)]),
        *[row(at(1, n), "$pageview", "/", session="s-0002-bbbb") for n in range(998)],
    ]
    assert len(full) == posthog_visits.ROWS
    assert list(posthog_visits.by_session(full)) == ["s-0001-aaaa"]


def test_a_session_is_the_event_tin_already_keeps_for_it():
    start, end = NOW - timedelta(days=3), NOW - timedelta(days=3) + timedelta(minutes=4)
    this = ("s-0001-aaaa", start, end)
    by_id = {"id": 1, "at": start, "detail": {"session_id": "s-0001-aaaa", "source": "rb2b"}}
    by_replay = {"id": 2, "at": start, "detail": {"replay_url": BASE + "s-0001-aaaa"}}
    by_time = {"id": 3, "at": start + timedelta(seconds=90), "detail": {"source": "rb2b"}}
    other = {"id": 4, "at": start, "detail": {"session_id": "s-0002-bbbb", "source": "rb2b"}}
    journeys = {"id": 5, "at": start, "detail": {"tier": "user"}}
    kept = [journeys, other, by_time, by_replay, by_id]
    assert posthog_visits.kept_for(this, kept, set())["id"] == 1
    assert posthog_visits.kept_for(this, kept, {1})["id"] == 2
    assert posthog_visits.kept_for(this, kept, {1, 2})["id"] == 3
    assert posthog_visits.kept_for(this, kept, {1, 2, 3}) is None


# Kept in People.


class PostHog:
    """PostHog's query API over a few sessions; `refuse` names query kinds it answers 400."""

    def __init__(self, sessions: dict[str, list], replays: dict[str, list], *, now: datetime):
        self.sessions, self.replays, self.now = sessions, replays, now
        self.matched = "s-0001-aaaa"
        self.refuse: set[str] = set()
        self.junk: set[str] = set()
        self.asked: list[str] = []
        self.keys: dict[str, str] = {}

    def kind(self, query: str) -> str:
        if "FROM persons" in query:
            return "first"
        if "FROM session_replay_events" in query:
            return "replay"
        if "groupArrayIf" in query:
            return "others"
        if "max(timestamp)" in query:
            return "sessions"
        if "event IN ('$pageview', '$pageleave')" in query:
            return "events"
        return "match" if "WHERE event = '$pageview'" in query else "session"

    async def call(self, operation, arguments, *, connection, run_id, execution_key, **_):
        query = posthog_connection.check_hogql(arguments["query"])
        assert posthog_connection.QUERY_NAME.fullmatch(arguments["name"])
        # One receipt key never stands for two different requests.
        assert self.keys.setdefault(execution_key, query) == query
        kind = self.kind(query)
        self.asked.append(kind)
        if kind in self.refuse:
            raise RuntimeError("PostHog answered 400")
        if kind in self.junk:
            return {"rows": [[None, "soon"], ["s-0009-zzzz", "x", 4], [7]]}
        named = [sid for sid in self.sessions if f"'{sid}'" in query]
        if kind == "match":
            first = self.sessions[self.matched][0]
            return {"rows": [[self.matched, first[0], "Nashville", PERSON, "203.0.113.9"]]}
        if kind == "session":
            return {"rows": self.sessions[named[0]]}
        if kind == "replay":
            return {"rows": [self.replays[sid] for sid in named if sid in self.replays]}
        if kind == "sessions":
            rows = [[sid, events[0][0], events[-1][0]] for sid, events in self.sessions.items()]
            return {"rows": sorted(rows, key=lambda found: found[1], reverse=True)}
        if kind == "events":
            return {"rows": [event for sid in sorted(named) for event in self.sessions[sid]]}
        return {"rows": []}


def connected(f, monkeypatch) -> None:
    real = f.db.get_integration_connection

    async def connection(*, project_id, provider_key, **rest):
        if provider_key != POSTHOG_PROVIDER:
            return await real(project_id=project_id, provider_key=provider_key, **rest)
        return SimpleNamespace(
            status="connected",
            project_id=project_id,
            configuration={"selected_project_id": "1", "api_host": "https://us.posthog.com"},
        )

    monkeypatch.setattr(f.db, "get_integration_connection", connection)


async def visitor(collection_db, monkeypatch, posthog, *, now):
    """Jane, named by RB2B on /pricing fifteen minutes ago, recorded and read."""

    f = await rb2b_fixture(collection_db)
    connected(f, monkeypatch)
    seen = (now - timedelta(minutes=15)).isoformat()
    async with client(f, monkeypatch) as http:
        hook = (await set_up(http, f)).removeprefix("https://tin.test")
        await http.post(hook, json=payload(**{"Seen At": seen}))
    run_id = str(await f.db.pool.fetchval("SELECT run_id FROM rb2b_visits"))
    work = RB2BActivities(
        database=f.db,
        storage=f.storage,
        router=Router(),
        integrations=SimpleNamespace(posthog=posthog),
    )
    assert (await work.record(run_id))["outcome"] == "person"
    await work.enrich(run_id)
    record_id = await f.db.pool.fetchval("SELECT id FROM records WHERE merged_into IS NULL")
    return f, work, run_id, record_id


async def visits(f) -> list[dict]:
    rows = await f.db.pool.fetch(
        """SELECT event_key, occurred_at, detail FROM record_events
           WHERE kind = 'visited' ORDER BY occurred_at DESC"""
    )
    import json

    return [
        {"key": r["event_key"], "at": r["occurred_at"], **json.loads(r["detail"])} for r in rows
    ]


def three_sessions(now: datetime) -> PostHog:
    minutes = 15 / 1440
    return PostHog(
        {
            "s-0001-aaaa": session(
                "s-0001-aaaa", minutes, [("/pricing", 40, 0.95), ("/demo", 20, 0.5)], now=now
            ),
            "s-0002-bbbb": session("s-0002-bbbb", 3, [("/", 30, 0.2)], now=now, distinct="jane"),
            "s-0003-cccc": session("s-0003-cccc", 20, [("/blog/x", 90, 1)], now=now),
        },
        {
            "s-0001-aaaa": ["s-0001-aaaa", 31_000, 4, 2, 90],
            "s-0003-cccc": ["s-0003-cccc", 12_000, 0, 0, 30],
        },
        now=now,
    )


async def test_every_visit_of_a_visitor_is_kept_once_and_counts(collection_db, monkeypatch):
    now = datetime.now(UTC)
    posthog = three_sessions(now)
    f, work, run_id, record_id = await visitor(collection_db, monkeypatch, posthog, now=now)
    kept = await visits(f)
    assert [visit["key"].split(":")[0] for visit in kept] == ["rb2b", "posthog", "posthog"]
    named, back, first = kept
    # RB2B's visit keeps its own words and takes the session's numbers.
    assert named["source"] == "rb2b" and named["summary"].endswith("identified by RB2B")
    assert named["session_id"] == "s-0001-aaaa"
    assert (named["open_seconds"], named["active_seconds"]) == (60, 31)
    assert (named["clicks"], named["keys"], named["mouse"]) == (4, 2, 90)
    assert (named["city"], named["device"], named["browser"]) == ("Nashville", "Desktop", "Chrome")
    assert [stop.get("scroll") for stop in named["stops"]] == [95, 50]
    # The visits only PostHog showed, each one event on its session.
    assert back["key"] == "posthog:s-0002-bbbb" and back["source"] == "posthog"
    assert back["active_seconds"] is None and back["open_seconds"] == 30
    assert first["key"] == "posthog:s-0003-cccc" and first["active_seconds"] == 12
    ids = await f.db.pool.fetchrow("SELECT * FROM record_posthog WHERE record_id=$1", record_id)
    assert ids["person_ids"] == [PERSON] and ids["distinct_ids"] == ["anon-1", "jane"]
    assert ids["read_at"] is not None

    # Intent, from all three: they came back, read buying pages and were here today.
    person = (await records.people(f.db.pool, f.project.id))[0]
    intent = person["fields"]["intent_score"]
    assert intent["number"] == 39 and intent["set_by"] == people_intent.WRITER
    assert intent["reason"].startswith("Visited 3 times, last on ")
    assert intent["reason"].endswith(", read /pricing")
    assert person["events"] == {"visited": 3}

    # Reading again adds nothing, and a visit gave nobody a fit.
    await work.enrich(run_id)
    assert len(await visits(f)) == 3
    assert "fit_score" not in person["fields"]

    # The panel shows each visit's place, device and times.
    shown = await records.person(f.db.pool, f.project.id, record_id, viewer="user_x")
    latest = shown["events"][0]
    assert latest["location"] == "Nashville, Tennessee, United States"
    assert (latest["open_seconds"], latest["active_seconds"]) == (60, 31)
    assert latest["pages"][0]["scroll"] == 95


async def test_a_refused_recording_query_leaves_the_visit_its_pages(collection_db, monkeypatch):
    now = datetime.now(UTC)
    posthog = three_sessions(now)
    posthog.refuse = {"replay"}
    f, work, run_id, record_id = await visitor(collection_db, monkeypatch, posthog, now=now)
    kept = await visits(f)
    assert len(kept) == 3
    named = kept[0]
    assert "PostHog didn't answer" not in named["summary"]
    assert named["session_id"] == "s-0001-aaaa" and named["open_seconds"] == 60
    assert named["active_seconds"] is None and "replay_url" not in named
    # A read with a failed query isn't dated: the next refresh reads everything again.
    assert await f.db.pool.fetchval("SELECT read_at FROM record_posthog") is None
    person = (await records.people(f.db.pool, f.project.id))[0]
    assert person["fields"]["intent_score"]["number"] == 39

    # Once PostHog answers, the same events take their activity; none is added.
    posthog.refuse = set()
    counts = await work.refresh_engagement({"project_id": str(f.project.id)})
    assert counts == {"people": 1, "visits": 0, "updated": 2, "failed": 0, "left": 0}
    kept = await visits(f)
    assert [visit["active_seconds"] for visit in kept] == [31, None, 12]
    assert kept[0]["replay_url"].endswith("/replay/s-0001-aaaa")
    assert kept[0]["summary"].endswith("identified by RB2B")


async def test_unusable_answers_keep_the_visit_rb2b_named(collection_db, monkeypatch):
    now = datetime.now(UTC)
    posthog = three_sessions(now)
    # Plausible rows that are not what Tin asked for: no dates, no events, no counts.
    posthog.junk = {"sessions", "replay"}
    f, work, run_id, record_id = await visitor(collection_db, monkeypatch, posthog, now=now)
    kept = await visits(f)
    assert len(kept) == 1 and kept[0]["session_id"] == "s-0001-aaaa"
    assert kept[0]["open_seconds"] == 60 and kept[0]["active_seconds"] is None
    person = (await records.people(f.db.pool, f.project.id))[0]
    # One visit, on a buying page.
    assert person["fields"]["intent_score"]["number"] == 29
    posthog.junk = {"events"}
    counts = await work.refresh_engagement({"project_id": str(f.project.id)})
    assert counts["visits"] == 0 and counts["people"] == 1
    assert len(await visits(f)) == 1


async def test_the_refresh_reads_open_leads_again_when_they_come_back(collection_db, monkeypatch):
    now = datetime.now(UTC)
    posthog = three_sessions(now)
    f, work, run_id, record_id = await visitor(collection_db, monkeypatch, posthog, now=now)
    control = {"project_id": str(f.project.id)}
    # Nothing new: one query lists their sessions and nothing is read again.
    posthog.asked.clear()
    assert await work.refresh_engagement(control) == {
        "people": 1,
        "visits": 0,
        "updated": 0,
        "failed": 0,
        "left": 0,
    }
    # The visit RB2B just named ended inside the settling hour, so it is read once more.
    assert posthog.asked == ["sessions", "events", "replay"]

    # They come back and RB2B doesn't fire.
    posthog.sessions["s-0004-dddd"] = session(
        "s-0004-dddd", 0.005, [("/contact", 50, 0.9), ("/pricing", 20, 0.3)], now=now
    )
    posthog.replays["s-0004-dddd"] = ["s-0004-dddd", 64_000, 9, 30, 400]
    counts = await work.refresh_engagement(control)
    assert counts["visits"] == 1 and counts["failed"] == 0
    kept = await visits(f)
    assert len(kept) == 4 and kept[0]["key"] == "posthog:s-0004-dddd"
    person = (await records.people(f.db.pool, f.project.id))[0]
    reason = person["fields"]["intent_score"]["reason"]
    assert reason.startswith("Visited 4 times, last on ")
    assert "/contact" in reason and "/pricing" in reason

    # RB2B then names the visit the refresh already kept: still one event for the session,
    # now RB2B's.
    posthog.matched = "s-0004-dddd"
    seen = (now - timedelta(days=0.005)).isoformat()
    async with client(f, monkeypatch) as http:
        hook = (await set_up(http, f)).removeprefix("https://tin.test")
        await http.post(
            hook, json=payload(**{"Seen At": seen, "Captured URL": "https://acme.test/contact"})
        )
    again = str(
        await f.db.pool.fetchval("SELECT run_id FROM rb2b_visits ORDER BY received_at DESC LIMIT 1")
    )
    assert again != run_id and (await work.record(again))["outcome"] == "person"
    await work.enrich(again)
    kept = await visits(f)
    assert len(kept) == 4 and kept[0]["session_id"] == "s-0004-dddd"
    assert kept[0]["key"].startswith("rb2b:") and kept[0]["active_seconds"] == 64

    # A lead someone took over, or closed, is left alone; without PostHog nothing is asked.
    async with f.db.pool.acquire() as conn:
        await records.set_lead_status(
            conn, f.project.id, record_id, "handed_over", set_by_kind="member", set_by="user_x"
        )
        assert await posthog_visits.due(conn, f.project.id) == []
    posthog.asked.clear()
    assert (await work.refresh_engagement(control))["people"] == 0 and posthog.asked == []


async def test_an_older_rb2b_visit_takes_its_session_instead_of_a_second_event(
    collection_db, monkeypatch
):
    now = datetime.now(UTC)
    posthog = three_sessions(now)
    f, work, run_id, record_id = await visitor(collection_db, monkeypatch, posthog, now=now)
    # A visit kept before sessions were: RB2B's time falls inside a session PostHog has.
    posthog.sessions["s-0005-eeee"] = session("s-0005-eeee", 6, [("/demo", 70, 0.8)], now=now)
    old_at = now - timedelta(days=6) + timedelta(seconds=30)
    async with f.db.pool.acquire() as conn:
        await records.add_event(
            conn,
            f.project.id,
            record_id,
            kind="visited",
            event_key="rb2b:old:1",
            occurred_at=old_at,
            detail={"source": "rb2b", "summary": "Direct · read /demo · identified by RB2B"},
        )

    async def query(name, hogql):
        return (await posthog.call("query.hogql", {"query": hogql, "name": name}, **KEYED(hogql)))[
            "rows"
        ]

    counts = await posthog_visits.read_person(
        f.db, query, f.project.id, record_id, replay_base=BASE
    )
    assert counts["added"] == 0 and counts["updated"] >= 1
    kept = {visit["key"]: visit for visit in await visits(f)}
    assert "posthog:s-0005-eeee" not in kept and len(kept) == 4
    old = kept["rb2b:old:1"]
    assert old["session_id"] == "s-0005-eeee" and old["open_seconds"] == 70
    assert old["summary"] == "Direct · read /demo · identified by RB2B"
    assert old["stops"][0]["scroll"] == 80

    # Forgetting the person forgets their PostHog ids.
    async with f.db.pool.acquire() as conn:
        await records.forget(conn, f.project.id, record_id)
    assert await f.db.pool.fetchval("SELECT count(*) FROM record_posthog") == 0


def KEYED(hogql: str) -> dict:
    return {"connection": None, "run_id": None, "execution_key": f"test:{hash(hogql)}"}


async def test_a_refresh_stops_asking_a_posthog_that_keeps_refusing(collection_db, monkeypatch):
    f = await rb2b_fixture(collection_db)
    async with f.db.pool.acquire() as conn:
        await records.ensure_fields(conn, f.project.id)
        people = []
        for n in range(5):
            found = await records.upsert_person(
                conn, f.project.id, {"linkedin_slug": f"lead-{n}-1234"}, source="test"
            )
            await posthog_visits.keep_ids(conn, f.project.id, found, [str(uuid4())], [f"d{n}"])
            people.append(found)
    asked = []

    async def query(name, hogql):
        asked.append(name)
        raise RuntimeError("PostHog is away")

    counts = await posthog_visits.refresh_project(f.db, query, f.project.id)
    assert len(asked) == posthog_visits.REFUSALS
    assert counts == {"people": 5, "visits": 0, "updated": 0, "failed": 3, "left": 0}
    # Everyone was still worked out from what Tin keeps: nothing, which is no score.
    assert not await f.db.pool.fetch("SELECT 1 FROM record_values WHERE field = 'intent_score'")
    assert not await f.db.pool.fetchval("SELECT count(*) FROM records WHERE intent_at IS NULL")
