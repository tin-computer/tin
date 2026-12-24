"""people.triggers: what is new at a lead's company, from synthetic providers and pages."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from test_connection_collection import USER
from test_connection_collection import collection_db as collection_db
from test_linkedin_engagers import Router as Rater
from test_linkedin_engagers import fixture
from test_people_rate import person, rate_run, through

from tin_lite import people_records as records
from tin_lite import people_triggers as pt
from tin_lite import people_triggers_activities as activities
from tin_lite import people_triggers_sources as src
from tin_lite.delegate import DelegateError
from tin_lite.model_providers import (
    FlexRequest,
    ModelCapabilityError,
    ModelProviderError,
    ModelRequest,
)
from tin_lite.people_rate_activities import PeopleRateActivities
from tin_lite.people_records import Value

TODAY = datetime.now(UTC).date()


def ago(days: int) -> str:
    return (TODAY - timedelta(days=days)).isoformat()


def post(number: int) -> str:
    return f"https://www.linkedin.com/feed/update/urn:li:activity:75000000000000{number:05d}"


# The rules, without I/O.


def test_role_words_match_word_starts_and_short_ones_whole():
    roles = pt.role_families(
        json.dumps(
            {
                "country": "United Kingdom",
                "families": [
                    {"name": "people", "keyword": "talent", "titles": ["Recruit", "AI", "(x+)+$"]},
                    {"name": "no words", "keyword": "x", "titles": []},
                    "junk",
                ],
            }
        ).encode()
    )
    assert roles["country"] == "United Kingdom" and len(roles["families"]) == 1
    family = roles["families"][0]
    assert pt.matches(family, "Senior Recruiter") and pt.matches(family, "Head of AI")
    # "AI" is no part of "Retail" or "Maintenance", and a pattern is only its own letters.
    assert not pt.matches(family, "Retail Maintenance Lead") and not pt.matches(family, "xxxx")
    assert (
        pt.role_families(b"not json") == pt.role_families(None) == {"country": "", "families": []}
    )
    assert pt.role_families(b"[1]")["families"] == []


FACTS = {"company": "Northwind", "slug": "northwind", "school": False, "role_started_at": "2026-03"}


@pytest.mark.parametrize(
    ("facts", "stored", "how", "name", "moved"),
    [
        (FACTS, None, "page", "Northwind", False),
        (FACTS, ("Northwind Ltd", False, "2026-05"), "page", "Northwind", False),
        # The role began before the stored company was set: a second current role, not a move.
        (FACTS, ("Contoso", False, "2026-05"), "search", "Contoso", False),
        # It began after: the lead moved, unless a teammate typed the company.
        (FACTS, ("Contoso", False, "2026-01"), "page", "Northwind", True),
        (FACTS, ("Contoso", True, "2026-01"), "differs", "Contoso", False),
        ({**FACTS, "company": "Stealth Startup"}, None, "none", "", False),
        ({**FACTS, "company": ""}, ("Contoso", False, "2026-01"), "name", "Contoso", False),
        (None, ("Contoso", False, "2026-01"), "name", "Contoso", False),
        (None, ("Self-employed", False, "2026-01"), "none", "", False),
        ({**FACTS, "slug": ""}, None, "name", "Northwind", False),
    ],
)
def test_which_company_a_lead_is_at(facts, stored, how, name, moved):
    stored = stored and dict(zip(("name", "by_member", "since"), stored, strict=True))
    found = src.employer(facts, stored)
    assert (found["how"], found["name"], found["moved"]) == (how, name, moved)


def test_addresses_names_and_boards():
    assert src.domain_of("www.northwind.com ") == src.domain_of("https://Northwind.com/en")
    assert src.domain_of("Northwind") == ""
    pages = [{"name": "Contoso Ltd", "universalName": "contoso"}, {"name": "Contoso AI"}]
    assert src.exact_page("Contoso", pages)["universalName"] == "contoso"
    assert src.exact_page("Contoso", [*pages, {"name": "CONTOSO", "universalName": "c2"}]) is None
    assert (
        src.country_of("Leeds, England, United Kingdom") == "GB" and src.country_of("Leeds") == ""
    )
    embedded = '<script src="https://boards.greenhouse.io/embed/job_board/js?for=northwind">'
    assert src.board_link(embedded) == ("greenhouse", "northwind")
    assert src.board_link('<a href="https://jobs.ashbyhq.com/north%20wind">') == (
        "ashby",
        "north wind",
    )
    home = (
        '<a href="/careers">Jobs</a><a href="https://jobs.northwind.com/">x</a>'
        '<a href="https://evil.example/careers">y</a><a href="/about">z</a>'
    )
    assert src.careers_pages(home, "https://northwind.com", "northwind.com") == [
        "https://northwind.com/careers",
        "https://jobs.northwind.com/",
    ]
    assert pt.post_url(
        "https://www.linkedin.com/posts/jane-doe_hi-activity-7500000000000000001-x"
    ) == ("https://www.linkedin.com/feed/update/urn:li:activity:7500000000000000001")
    assert pt.post_url("https://www.linkedin.com/posts/jane-doe") == ""


def test_every_board_reads_into_one_shape():
    ms = int(datetime(2026, 11, 2, tzinfo=UTC).timestamp() * 1000)
    link = "https://jobs.example/1"
    answers = {
        "greenhouse": {
            "jobs": [
                {"id": 1, "title": "Analyst", "first_published": "2026-11-02T10:00:00-05:00",
                 "location": {"name": "Leeds"}, "absolute_url": link}
            ]
        },
        "lever": [
            {"id": "a", "text": "Analyst", "createdAt": ms, "categories": {"location": "Leeds"},
             "hostedUrl": link, "descriptionPlain": "Own reports", "lists": None}
        ],
        "ashby": {
            "jobs": [
                {"title": "Analyst", "publishedAt": "2026-11-02T01:00:00Z", "location": "Leeds",
                 "jobUrl": link, "descriptionPlain": "Own reports"}
            ]
        },
        "workable": {
            "jobs": [
                {"title": "Analyst", "published_on": "2026-11-02", "city": "Leeds", "country": None,
                 "url": link, "description": "<p>Own reports</p>"}
            ]
        },
    }  # fmt: skip
    for board, answer in answers.items():
        [row] = src.board_rows(board, json.dumps(answer).encode())
        assert {k: row[k] for k in ("title", "on", "loc", "url")} == {
            "title": "Analyst",
            "on": "2026-11-02",
            "loc": "Leeds",
            "url": link,
        }, board
        assert row["text"] == ("" if board == "greenhouse" else "Own reports")
    assert src.board_rows("ashby", b"<html>") is None and src.board_rows("lever", b"{}") is None


REGISTER = """<ul>
<li class="type-company"><h3><a href="/company/01234567">NORTHWIND LIMITED</a></h3>
 <p>01234567 - Incorporated on 1 May 2001</p><p>1 High Street, Leeds, LS1 4AB</p></li>
<li class="type-company"><h3><a href="/company/07654321">NORTHWIND LTD</a></h3>
 <p>07654321 - Incorporated on 1 May 2015</p><p>9 Low Road, Bath, BA1 1AA</p></li>
<li class="type-company"><h3><a href="/company/07654322">NORTHWIND LTD</a></h3>
 <p>07654322 - Dissolved on 1 May 2019</p><p>2 High Street, Leeds, LS1 4AB</p></li></ul>"""
FILINGS = """<table>
<tr><td>02 Nov 2026</td><td>MR01</td><td>Registration of charge 012345670003
 <a href="/company/01234567/filing-history/abc/document?format=pdf">View</a></td></tr>
<tr><td>01 Nov 2026</td><td>AP01</td><td>Appointment of Jane Roe
 as a director on 1 November 2026</td></tr>
<tr><td>31 Oct 2026</td><td>AA</td><td>Full accounts made up to 31 March 2026</td></tr></table>"""


def test_a_uk_company_needs_its_name_and_its_postcode():
    office = "GB, Leeds, 1 High Street, LS1 4AB"
    assert src.registered(REGISTER, "Northwind", office)["number"] == "01234567"
    # A namesake elsewhere, and a head office nobody knows, match nothing.
    assert src.registered(REGISTER, "Northwind", "GB, York, YO1 7HH") is None
    assert src.registered(REGISTER, "Northwind", "") is None
    charge, director = src.filing_rows(FILINGS, "01234567")
    assert charge["type"] == "MR01" and charge["url"].endswith("/filing-history/abc/document")
    assert director["what"] == "Appointment of a director on 1 November 2026"


def lead(**given):
    return {"record_id": "r1", "name": "Jane Roe", "title": "Head of Data", "posts": [],
            "role_started_at": "", "profile_url": "https://www.linkedin.com/in/jane-roe",
            **given}  # fmt: skip


COMPANY = {
    "name": "Northwind",
    "domain": "northwind.com",
    "headcount": 80,
    "industry": "",
    "hq": "",
}


def job(title, on, url, loc="Leeds"):
    return {"title": title, "on": on, "loc": loc, "url": url, "text": "Runs Epic Clarity"}


def rows(**given):
    return {"board": None, "linkedin_jobs": None, "job_text": [], "news": [], "company_posts": [],
            "filings": None, **given}  # fmt: skip


def board(*listed):
    return {"board": "ashby", "url": "https://jobs.ashbyhq.com/northwind", "rows": list(listed),
            "open_total": len(listed), "complete": True}  # fmt: skip


def test_a_row_is_sent_once():
    first = job("Data Lead", ago(10), "https://jobs.example/1")
    found = rows(
        board=board(first),
        news=[{"on": ago(3), "title": "Raise", "desc": "", "url": "https://n/1"}],
    )
    leads = [
        lead(role_started_at=ago(20)[:7], posts=[{"at": ago(2), "url": post(1), "text": "Hi"}])
    ]
    sent, ids = pt.bundle(COMPANY, leads, found, seen=set(), lines=[], today=TODAY)
    assert len(sent["jobs_board"]["posted_last_90d"]) == len(sent["news"]) == 1
    assert sent["leads"][0]["posts"] and sent["leads"][0]["role_started_at"]

    # Nothing new: no digests, so no model call. A job listed again under a new number is old.
    again = rows(
        board=board({**first, "url": "https://jobs.example/2", "on": ago(1)}), news=found["news"]
    )
    sent, ids_again = pt.bundle(COMPANY, leads, again, seen=set(ids), lines=[], today=TODAY)
    assert ids_again == [] and "jobs_board" not in sent and sent["news"] == []
    assert sent["leads"][0]["role_started_at"] == ""

    # The newest are sent when there are many, and the rest count as read too.
    many = rows(
        news=[
            {"on": ago(n), "title": f"N{n}", "desc": "", "url": f"https://n/{n}"}
            for n in range(30, 1, -1)
        ]
    )
    sent, ids_many = pt.bundle(COMPANY, [lead()], many, seen=set(), lines=[], today=TODAY)
    assert [row["title"] for row in sent["news"]] == [f"N{n}" for n in range(2, 12)]
    assert pt.bundle(COMPANY, [lead()], many, seen=set(ids_many), lines=[], today=TODAY)[1] == []

    # A row from before the window is never sent.
    old = rows(news=[{"on": ago(91), "title": "Old", "desc": "", "url": "https://n/0"}])
    assert pt.bundle(COMPANY, [lead()], old, seen=set(), lines=[], today=TODAY)[1] == []


def line(what, on, url, source="news", kind="other"):
    return {"what": what, "on": on, "url": url, "source": source, "kind": kind}


def test_what_code_keeps_of_an_answer():
    text = [{**job("Compliance Program Manager", ago(9), "https://jobs.example/7")}]
    found = rows(
        job_text=text,
        board=board(text[0]),
        news=[{"on": ago(3), "title": "Raise", "desc": "", "url": "https://n/1"}],
    )
    started = (TODAY - timedelta(days=30)).isoformat()[:7]
    leads = [lead(role_started_at=started, posts=[{"at": ago(2), "url": post(1), "text": "Hi"}])]
    sent, _ = pt.bundle(COMPANY, leads, found, seen=set(), lines=[], today=TODAY)
    answer = {
        "triggers": [
            line("Jane Roe raised $5m", ago(3), "https://n/1"),
            line("Invented", ago(3), "https://n/999"),
            line("No day", "", "https://n/1"),
            line("Not yet", (TODAY + timedelta(days=2)).isoformat(), "https://n/1"),
            line(
                "Hiring a Compliance Program Manager for SOC 2",
                ago(9),
                text[0]["url"],
                "job_text",
                "hiring",
            ),
            line(
                "Compliance Program Manager role opened",
                ago(9),
                text[0]["url"],
                "jobs_board",
                "hiring",
            ),
            line("New Head of Data started", f"{started}-15", "", "lead_profile", "people"),
        ],
        "own_posts": [
            {"record_id": "r1", "what": "Asked about reports", "on": ago(2), "url": post(1)},
            {"record_id": "r2", "what": "Someone else", "on": ago(2), "url": post(1)},
            {"record_id": "r1", "what": "Invented", "on": ago(2), "url": post(9)},
        ],
    }
    lines, own = pt.checked(answer, sent, leads, today=TODAY)
    assert [item["what"] for item in lines] == [
        "Head of Data raised $5m",
        "Hiring a Compliance Program Manager for SOC 2",
        "New Head of Data started",
    ]
    assert lines[-1]["on"] == f"{started}-01" and lines[-1]["url"] == leads[0]["profile_url"]
    assert [item["what"] for item in own["r1"]] == ["Asked about reports"] and list(own) == ["r1"]
    # A role start is news on the row of the lead who started, not on a colleague's.
    assert len(pt.for_lead(lines, "r1")) == 3 and len(pt.for_lead(lines, "r2")) == 2


def test_a_line_stands_until_its_job_is_gone_or_ninety_days_pass():
    first = job("Data Lead", ago(40), "https://jobs.example/1")
    [kept] = pt.with_jobs(
        [line("Hiring a Data Lead", ago(40), first["url"], "jobs_by_company_id", "hiring")],
        rows(board=board(first)),
    )
    news = line("Raised", ago(89), "https://n/1")
    old = line("Raised before", ago(91), "https://n/2")
    listed = pt.open_jobs(rows(board=board({**first, "url": "https://jobs.example/2"})))
    assert pt.standing([kept, news, old], today=TODAY, listed=listed) == [kept, news]
    gone = pt.open_jobs(rows(board=board()))
    assert pt.standing([kept, news], today=TODAY, listed=gone) == [news]
    # An answer that doesn't hold every job says nothing about a missing one.
    assert pt.standing([kept, news], today=TODAY, listed=pt.open_jobs(rows())) == [kept, news]


def test_the_rater_and_the_job_keep_each_others_lines():
    ours = line("Raised $5m", ago(3), "https://n/1")
    theirs = [
        {"what": "Raised", "on": ago(3), "url": "https://n/1"},
        {"what": "Opened Leeds", "on": ago(5), "url": "https://n/2"},
        {"what": "Old", "on": ago(95), "url": "https://n/3"},
    ]
    merged = pt.merge(theirs, [ours], job=True, today=TODAY)
    assert merged == [ours, theirs[1]]
    # The rater finds nothing this time: its line goes, the job's stays.
    assert pt.merge(merged, [], job=False, today=TODAY) == [ours]


def test_only_a_flex_request_asks_for_the_cheaper_tier():
    sent = {"company": COMPANY, "leads": []}
    flex = pt.request(sent, "ICP", today=TODAY, flex=True)
    plain = pt.request(sent, "ICP", today=TODAY, flex=False)
    assert isinstance(flex, FlexRequest) and type(plain) is ModelRequest
    assert flex.required_capabilities() <= pt.ROUTE.capabilities
    assert pt.model_usd(1_000_000, 0, today=date(2027, 1, 1), flex=False) == 1.5
    assert pt.most_usd(flex, today=TODAY) == pytest.approx(pt.most_usd(plain, today=TODAY) / 2)


async def test_gemini_is_asked_for_the_tier_and_says_which_it_was():
    from tin_lite import model_providers as mp

    asked = []

    class Models:
        async def generate_content(self, **given):
            asked.append(given)
            raise RuntimeError("enough")

    client = SimpleNamespace(aio=SimpleNamespace(models=Models()))
    provider = mp.GeminiModelProvider(api_key="k", client=client)
    for flex in (True, False):
        with pytest.raises(Exception):  # noqa: B017 - only the request matters here
            await provider.generate(
                model="m", request=pt.request({}, "ICP", today=TODAY, flex=flex)
            )
    tiers = [str(getattr(a["config"], "service_tier", a["config"])).lower() for a in asked]
    assert "flex" in tiers[0] and "flex" not in tiers[1]
    router = mp.ModelRouter(
        routes=(
            mp.ModelRoute(
                key="r",
                provider=mp.ProviderName.OPENAI,
                model="m",
                capabilities=pt.ROUTE.capabilities - {mp.ModelCapability.FLEX},
            ),
        ),
        providers={
            mp.ProviderName.OPENAI: SimpleNamespace(capabilities=pt.ROUTE.capabilities),
        },
    )
    with pytest.raises(ModelCapabilityError):
        await router.generate("r", pt.request({}, "ICP", today=TODAY, flex=True))


# A run, on a database.


def wrapped(value):
    return {"result_json": json.dumps(value)}


class Delegate:
    """The lookups of one made-up world: one company page, its jobs, news and posts."""

    def __init__(self, profiles, **answers):
        self.profiles, self.answers, self.orders, self.jobs = profiles, answers, [], {}

    async def order(self, service, given, *, max_usd, idempotency_key, scope=None):
        assert max_usd == src.MAX_USD
        if self.answers.get(service) == "refused":
            raise DelegateError("refused", code="invalid_input", status=422)
        self.orders.append((service, given))
        number = str(uuid4())
        self.jobs[number] = (service, given)
        return {"conversation_id": number, "order_id": "o", "price_usd": 0.004}

    async def result(self, conversation_id, *, wait=30):
        service, given = self.jobs[conversation_id]
        if service == src.PROFILE:
            found = self.profiles[given["url"].rsplit("/", 1)[-1]]
        else:
            found = self.answers.get(service) or DEFAULTS[service]
        return {"state": "delivered", "result": {"artifacts": found}}

    def count(self, service):
        return sum(1 for name, _ in self.orders if name == service)


def profile(company="Northwind", slug="northwind", started="2024-01", posts=()):
    url = f"https://www.linkedin.com/company/{slug}/" if slug else None
    return {
        "record": {"company": company, "company_url": url, "title": "Head of Data",
                   "role_started_at": started, "location": "Leeds, England, United Kingdom"},
        "posts": [
            {"url": post(n), "text_excerpt": f"Post {n}", "posted_at": f"{ago(2)}T08:00:00Z"}
            for n in posts
        ],
    }  # fmt: skip


def listing(title="Data Engineer", days=6, number=4000000001):
    return {"title": title, "postedDate": f"{ago(days)}T00:00:00Z",
            "location": {"linkedinText": "Leeds"}, "company": {"universalName": "northwind"},
            "url": f"https://www.linkedin.com/jobs/view/{number}/?x=1"}  # fmt: skip


ARTICLE = {"url": "https://news.example/1", "title": "Northwind raises", "description": "Round",
           "published_at": f"{ago(4)}T09:00:00Z"}  # fmt: skip
DEFAULTS = {
    src.PAGE: {
        "record": {"website": "www.northwind.com ", "headcount": 80, "industry": "Health",
                   "headquarters": "US, Boston"}
    },
    src.COMPANY_SEARCH: wrapped(
        {"elements": [{"id": 77, "universalName": "northwind", "name": "Northwind"}]}
    ),
    src.JOB_SEARCH: wrapped({"pagination": {"totalElements": 1}, "elements": [listing()]}),
    src.JOB: wrapped({"element": {"descriptionText": "Move the reports to Snowflake"}}),
    src.NEWS: {"result": {"articles": [ARTICLE]}},
    src.COMPANY_POSTS: wrapped({"posts": []}),
    src.DOMAIN_FINDER: {"candidates": []},
}  # fmt: skip


class Pages:
    """Public pages: nothing but an empty home page, unless given."""

    def __init__(self, pages=None):
        self.pages, self.read = pages or {}, []

    async def get(self, url, **_):
        self.read.append(url)
        body = self.pages.get(url)
        return SimpleNamespace(status=404 if body is None else 200, body=(body or "").encode())


class Router:
    """The trigger model: a line per news row and job text, one per post of a lead."""

    configured_providers = frozenset({pt.ROUTE.provider})

    def __init__(self, fail=0):
        self.fail, self.requests = fail, []

    async def generate(self, route, request, *, timeout_seconds):
        assert route == pt.ROUTE.key
        self.requests.append(request)
        if self.fail:
            self.fail -= 1
            raise ModelProviderError("busy")
        sent = json.loads(request.messages[0].content)["bundle"]
        found = [line(row["title"], row["on"], row["url"]) for row in sent["news"]]
        found += [
            line(f"Hiring: {row['text']}", row["on"], row["url"], "job_text", "hiring")
            for row in sent.get("job_text", [])
        ]
        own = [
            {"record_id": who["record_id"], "what": p["text"], "on": p["at"], "url": p["url"]}
            for who in sent["leads"]
            for p in who["posts"]
        ]
        return SimpleNamespace(parsed={"triggers": found, "own_posts": own})


ROLES = {"country": "United States",
         "families": [{"name": "data", "keyword": "data", "titles": ["data"]}]}  # fmt: skip


async def world(db, monkeypatch, *names, fit=80):
    monkeypatch.setattr(activities, "WAITS", (0, 0, 0))

    async def nothing(*_, **__):
        return None

    monkeypatch.setattr(activities.model_logs, "record", nothing)
    f = await fixture(db)
    f.storage.repo.edit({pt.ROLES_PATH: json.dumps(ROLES).encode()}, message="Roles")
    ids = []
    for name in names:
        ids.append(await person(f, name, "Analyst"))
        await rate(f, ids[-1], fit)
    return f, ids


async def rate(f, record_id, fit, *more, by="run"):
    async with f.db.pool.acquire() as conn:
        await records.set_values(
            conn,
            f.project.id,
            record_id,
            [Value("fit_score", fit, "r"), *more],
            set_by_kind=by,
            set_by="earlier",
        )


async def run_it(f, delegate, router, *, pages=None, month=None, **given):
    workflow_id = await f.db.pool.fetchval("SELECT id FROM workflows WHERE key=$1", pt.KEY)
    if workflow_id is None:
        workflow_id = uuid4()
        await f.db.pool.execute(
            """INSERT INTO workflows (id,key,title,executor,definition_repo_id,
                    definition_path,current_commit_sha,version_label,definition)
               VALUES ($1,$2,$2,$2,'registry/workflows','t.json',$3,'1','{}')""",
            workflow_id,
            pt.KEY,
            "d" * 40,
        )
    run_id = uuid4()
    await f.db.pool.execute(
        """INSERT INTO workflow_runs
           (id,project_id,workflow_id,executor,definition_commit_sha,temporal_workflow_id,
            thread_id,generation,fencing_token,status,lease_active,started_by_clerk_user_id,
            input,created_at)
           VALUES ($1,$2,$3,$4,$5,$6,$7,1,1,'pending',false,$8,$9::jsonb,
                   COALESCE($10::timestamptz, now()))""",
        run_id,
        f.project.id,
        workflow_id,
        pt.KEY,
        "d" * 40,
        f"{pt.KEY}:{run_id}",
        str(run_id),
        USER,
        json.dumps({"project_id": str(f.project.id), **given}),
        month,
    )
    work = activities.PeopleTriggersActivities(
        database=f.db,
        storage=f.storage,
        router=router,
        delegate=delegate,
        reader_factory=lambda: pages or Pages(),
    )
    run_id = str(run_id)
    counts = await work.profiles(run_id)
    if counts["held"]:
        return counts, work, run_id
    if counts["leads"]:
        counts = {**counts, **await work.companies(run_id)}
        if counts["held"]:
            return counts, work, run_id
    await work.publish({"run_id": run_id, **counts})
    return counts, work, run_id


async def fields(f, record_id):
    people = {p["id"]: p for p in await records.people(f.db.pool, f.project.id)}
    return people[record_id]["fields"]


async def detail(f, record_id, field="company_trigger"):
    raw = await f.db.pool.fetchval(
        "SELECT detail FROM record_values WHERE record_id=$1 AND field=$2", record_id, field
    )
    return json.loads(raw) if isinstance(raw, str) else raw


async def summary_of(f, run_id):
    return await f.db.pool.fetchval(
        "SELECT result_summary FROM workflow_runs WHERE id=$1", UUID(run_id)
    )


async def test_a_company_is_read_once_and_next_month_only_for_what_is_new(
    collection_db, monkeypatch
):
    f, (ada, bob) = await world(collection_db, monkeypatch, "Ada Byron", "Bob Stone")
    low = await person(f, "Low Fit", "Analyst")
    await rate(f, low, 50)
    profiles = {"ada-byron": profile(posts=[1]), "bob-stone": profile()}
    delegate, router = Delegate(profiles), Router()
    _, _, run_id = await run_it(f, delegate, router)

    # Two leads there, one read of the company; whoever is under the fit cut costs nothing.
    assert delegate.count(src.PROFILE) == 2 and len(router.requests) == 1
    assert {service for service, _ in delegate.orders} == {
        src.PROFILE, src.PAGE, src.COMPANY_SEARCH, src.JOB_SEARCH, src.JOB, src.NEWS,
        src.COMPANY_POSTS,
    }  # fmt: skip
    assert all(delegate.count(s) == 1 for s, _ in delegate.orders if s != src.PROFILE)
    assert isinstance(router.requests[0], FlexRequest)
    for record_id in (ada, bob):
        news = await detail(f, record_id)
        assert [item["what"] for item in news["triggers"]] == [
            "Northwind raises",
            "Hiring: Move the reports to Snowflake",
        ]
        assert news["checked_on"] == TODAY.isoformat()
    now = await fields(f, ada)
    assert (
        now["company"]["text"] == "Northwind" and now["company_domain"]["text"] == "northwind.com"
    )
    assert now["company_staff"]["number"] == 80
    assert (await detail(f, ada, "own_posts"))["posts"][0]["url"] == post(1)
    assert not (await detail(f, bob, "own_posts"))["posts"]
    listed = f.storage.repo.trees[f.storage.repo.head][pt.PATH][1].decode()
    assert "[Northwind raises](<https://news.example/1>)" in listed and "Ada" not in listed
    assert await summary_of(f, run_id) == "Read 1 company of 2 leads: 1 has company news."

    # The same month again: every lookup's answer is already paid for, and nothing is new.
    bought = len(delegate.orders)
    await run_it(f, delegate, router)
    assert len(delegate.orders) == bought and len(router.requests) == 1

    # Next month: no company page, number or job text is bought again; the lines stand. News is
    # asked from a week before the last read.
    later = datetime.now(UTC) + timedelta(days=31)
    await run_it(f, delegate, router, month=later)
    new = [service for service, _ in delegate.orders[bought:]]
    assert sorted(new) == sorted(
        [src.PROFILE, src.PROFILE, src.JOB_SEARCH, src.NEWS, src.COMPANY_POSTS]
    )
    assert len(router.requests) == 1
    assert next(g for s, g in reversed(delegate.orders) if s == src.NEWS)["published_from"] == ago(
        7
    )
    assert len((await detail(f, ada))["triggers"]) == 2

    # Something new: the model reads that alone, and is told the lines there are.
    fresh = {**ARTICLE, "url": "https://news.example/2", "title": "Northwind opens Leeds"}
    delegate.answers[src.NEWS] = {"result": {"articles": [ARTICLE, fresh]}}
    await run_it(f, delegate, router, month=later + timedelta(days=31))
    sent = json.loads(router.requests[-1].messages[0].content)["bundle"]
    assert [row["url"] for row in sent["news"]] == [fresh["url"]] and len(sent["already"]) == 2
    assert "job_text" not in sent and "jobs_by_company_id" not in sent
    assert [t["what"] for t in (await detail(f, ada))["triggers"]] == [
        "Northwind opens Leeds",
        "Northwind raises",
        "Hiring: Move the reports to Snowflake",
    ]


async def test_a_trial_changes_no_lead_and_marks_nothing_read(collection_db, monkeypatch):
    f, (ada,) = await world(collection_db, monkeypatch, "Ada Byron")
    delegate, router = Delegate({"ada-byron": profile()}), Router()
    before = await fields(f, ada)
    _, _, run_id = await run_it(f, delegate, router, dry_run=True)
    assert await fields(f, ada) == before
    assert await f.db.pool.fetchval("SELECT count(*) FROM people_trigger_companies") == 0
    assert "Northwind raises" in f.storage.repo.trees[f.storage.repo.head][pt.PATH][1].decode()
    assert (await summary_of(f, run_id)).endswith("Trial: no lead was changed.")
    # The real run buys no lookup again.
    bought = len(delegate.orders)
    await run_it(f, delegate, router)
    assert len(delegate.orders) == bought and (await detail(f, ada))["triggers"]


async def test_the_rater_keeps_the_jobs_lines(collection_db, monkeypatch):
    f, (ada,) = await world(collection_db, monkeypatch, "Ada Byron")
    await run_it(f, Delegate({"ada-byron": profile()}), Router())
    rater = PeopleRateActivities(database=f.db, storage=f.storage, router=Rater())
    counts = await through(rater, await rate_run(f))
    assert counts["rated"] == 1
    news = await detail(f, ada)
    assert len(news["triggers"]) == 2 and news["checked_on"] == TODAY.isoformat()
    assert (await fields(f, ada))["company_trigger"]["text"].startswith("Northwind raises")


async def test_a_lead_who_moved_loses_the_old_companys_news(collection_db, monkeypatch):
    f, (ada, bob) = await world(collection_db, monkeypatch, "Ada Byron", "Bob Stone")
    old = Value("company_trigger", "Old", "", {"triggers": [line("Old", ago(5), "https://n/1")]})
    await rate(f, ada, 80, Value("company", "Contoso"), old)
    await rate(f, bob, 80, Value("company", "Contoso"), by="member")
    soon = (TODAY.replace(day=1) + timedelta(days=40)).isoformat()[:7]
    moved = profile(started=soon)
    delegate = Delegate({"ada-byron": moved, "bob-stone": moved})
    await run_it(f, delegate, Router())
    assert (await fields(f, ada))["company"]["text"] == "Northwind"
    assert "Old" not in [t["what"] for t in (await detail(f, ada))["triggers"]]
    # A teammate wrote Bob's company: Tin says so and changes nothing.
    assert (await fields(f, bob))["company"]["text"] == "Contoso"
    assert await detail(f, bob) is None
    listed = f.storage.repo.trees[f.storage.repo.head][pt.PATH][1].decode()
    assert "Works somewhere else than your team wrote\n\n- Contoso" in listed


async def test_the_model_is_tried_on_flex_twice_then_on_standard(collection_db, monkeypatch):
    f, (ada,) = await world(collection_db, monkeypatch, "Ada Byron")
    delegate, router = Delegate({"ada-byron": profile()}), Router(fail=2)
    await run_it(f, delegate, router)
    assert [type(r) for r in router.requests] == [FlexRequest, FlexRequest, ModelRequest]
    assert (await detail(f, ada))["triggers"]


async def test_what_the_model_never_read_is_sent_again_next_time(collection_db, monkeypatch):
    f, (ada,) = await world(collection_db, monkeypatch, "Ada Byron")
    delegate, router = Delegate({"ada-byron": profile()}), Router(fail=3)
    await run_it(f, delegate, router)
    assert await detail(f, ada) is None
    listed = f.storage.repo.trees[f.storage.repo.head][pt.PATH][1].decode()
    assert "the model gave no usable answer\n\n- Northwind" in listed
    await run_it(f, delegate, router)
    assert len((await detail(f, ada))["triggers"]) == 2


async def test_a_name_with_a_page_in_another_country_is_not_read(collection_db, monkeypatch):
    f, (ada,) = await world(collection_db, monkeypatch, "Ada Byron")
    await rate(f, ada, 80, Value("company", "Northwind"))
    # A second current role elsewhere: the stored company is looked up by name. The one page
    # with that name is American and the lead is in the UK.
    delegate = Delegate({"ada-byron": profile("Harbour Alliance", "harbour", "2020-01")})
    await run_it(f, delegate, Router())
    bought = {service for service, _ in delegate.orders}
    assert src.COMPANY_POSTS not in bought and src.JOB_SEARCH not in bought
    listed = f.storage.repo.trees[f.storage.repo.head][pt.PATH][1].decode()
    assert "Not sure which company it is\n\n- Northwind" in listed


async def test_a_board_on_the_companys_site_spares_the_paid_job_calls(collection_db, monkeypatch):
    f, (ada,) = await world(collection_db, monkeypatch, "Ada Byron")
    jobs = {"jobs": [{"title": "Data Engineer", "publishedAt": f"{ago(5)}T00:00:00Z",
                      "location": "Leeds", "jobUrl": "https://jobs.ashbyhq.com/northwind/1",
                      "descriptionPlain": "Build it on dbt"}]}  # fmt: skip
    pages = Pages(
        {
            "https://northwind.com": '<a href="/careers">Careers</a>',
            "https://northwind.com/careers": '<a href="https://jobs.ashbyhq.com/northwind">',
            "https://api.ashbyhq.com/posting-api/job-board/northwind": json.dumps(jobs),
        }
    )
    delegate = Delegate({"ada-byron": profile()})
    await run_it(f, delegate, Router(), pages=pages)
    bought = {service for service, _ in delegate.orders}
    assert not bought & {src.JOB_SEARCH, src.JOB, src.COMPANY_SEARCH}
    assert "Hiring: Build it on dbt" in [t["what"] for t in (await detail(f, ada))["triggers"]]


async def test_a_source_that_fails_leaves_the_others(collection_db, monkeypatch):
    f, (ada,) = await world(collection_db, monkeypatch, "Ada Byron")
    delegate = Delegate({"ada-byron": profile()}, **{src.NEWS: "refused"})
    _, _, run_id = await run_it(f, delegate, Router())
    assert [t["source"] for t in (await detail(f, ada))["triggers"]] == ["job_text"]
    assert (await summary_of(f, run_id)).endswith("; 1 lookup gave no answer.")


async def test_the_daily_guard_pauses_and_the_run_goes_on_later(collection_db, monkeypatch):
    f, (ada, _) = await world(collection_db, monkeypatch, "Ada Byron", "Bob Stone")
    monkeypatch.setattr(src, "USD_PER_DAY", 0.021)
    monkeypatch.setattr(activities, "PROFILES_AT_ONCE", 1)
    delegate = Delegate({"ada-byron": profile(), "bob-stone": profile()})
    counts, work, run_id = await run_it(f, delegate, Router())
    assert counts["held"] == "daily" and counts["left"] == 1 and len(delegate.orders) == 1
    monkeypatch.setattr(src, "USD_PER_DAY", 20)
    assert (await work.profiles(run_id))["left"] == 0
    assert (await work.companies(run_id)) == {"left": 0, "held": ""}
    assert (await detail(f, ada))["triggers"] and delegate.count(src.PROFILE) == 2


async def test_without_a_key_an_icp_or_leads_the_run_says_why(collection_db, monkeypatch):
    f, _ = await world(collection_db, monkeypatch, "Ada Byron", fit=40)
    _, _, run_id = await run_it(f, None, Router())
    assert "isn't available" in await summary_of(f, run_id)
    _, _, run_id = await run_it(f, Delegate({}), Router())
    assert await summary_of(f, run_id) == "No open lead has a high enough fit yet."


async def test_the_workflow_goes_round_waits_out_the_guard_and_always_lists():
    from temporalio import activity
    from temporalio.testing import WorkflowEnvironment
    from temporalio.worker import Worker

    from tin_lite.workflows import PeopleTriggersWorkflow

    said = {"available": True, "has_icp": True, "leads": 3}
    rounds = [
        {**said, "left": 2, "held": ""},
        {**said, "left": 1, "held": "daily"},
        {**said, "left": 0, "held": ""},
    ]
    seen = []

    @activity.defn(name="people_triggers_profiles")
    async def profiles(run_id: str) -> dict:
        seen.append("profiles")
        return rounds[seen.count("profiles") - 1]

    @activity.defn(name="people_triggers_companies")
    async def companies(run_id: str) -> dict:
        seen.append("companies")
        return {"left": 0, "held": ""}

    @activity.defn(name="people_triggers_publish")
    async def publish(control: dict) -> None:
        seen.append(("publish", control["run_id"], control["leads"]))

    async with await WorkflowEnvironment.start_time_skipping() as env:
        async with Worker(
            env.client,
            task_queue="triggers",
            workflows=[PeopleTriggersWorkflow],
            activities=[profiles, companies, publish],
        ):
            began = await env.get_current_time()
            await env.client.execute_workflow(
                PeopleTriggersWorkflow.run, "run-1", id="triggers-1", task_queue="triggers"
            )
            assert await env.get_current_time() - began >= timedelta(hours=6)
    assert seen == ["profiles"] * 3 + ["companies", ("publish", "run-1", 3)]
