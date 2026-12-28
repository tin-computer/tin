"""meetings.tasks: a filed call becomes tasks on its client's Work board, checked and once.

The model is synthetic; the board, the files and the receipts are real.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from test_connection_collection import collection_db as collection_db
from test_procedure_publication import HistoryStorage
from test_work import ALP, EGE, EMRE, Profiles

from tin_lite import circleback, meeting_tasks
from tin_lite import work as work_module
from tin_lite.meeting_tasks_activities import MeetingTasksActivities
from tin_lite.work import Work

DAY = date(2026, 12, 9)
PATH = "meetings/cruvo/2026-12-09-cruvo-weekly-482913.md"
CALL = """# Cruvo weekly

## Transcript

Ege Demir: Let's go through the question pages first.
Kaan: We agreed the question pages go live on Friday, after Selin reviews the copy.
Ege Demir: Good. I'll send the AI visibility panel for last week by Thursday.
Kaan: We still owe you access to the Search Console property, I'll ask our IT person.
Ege Demir: And the outreach list is finished, we sent all forty emails yesterday.
"""
STREAMS = [
    {
        "name": "AEO/SEO",
        "id": "aeo-seo",
        "state": "yellow",
        "steps": [
            {
                "key": "audit",
                "title": "Audit",
                "status": "yellow",
                "circles": [
                    {"key": "r:audit:gsc", "text": "Search Console access", "status": "red"},
                    {"key": "r:audit:titles", "text": "Titles", "status": "green"},
                ],
            }
        ],
    }
]
TEAM = ["Ege Demir", "Emre Sarbak"]
BOARD = {
    "open": [
        {"number": 3, "title": "Send weekly AI visibility panel", "state": "open"},
        {"number": 4, "title": "Get Search Console access", "state": "open"},
    ],
    "closed_recently": [],
}


def answer(**changes):
    base = {
        "tasks": [
            {
                "title": "Publish the question pages after Selin's review",
                "detail": "Ship the pages. Done when they're live.",
                "stream": "aeo-seo",
                "assignee": "ege demir",
                "state": "open",
                "waiting_on": None,
                "due_on": "2026-12-11",
                "evidence": "We agreed the question pages go live on Friday",
            },
            {
                # Already #3 on the board.
                "title": "Send the weekly AI visibility panel",
                "detail": "",
                "stream": None,
                "assignee": "Ege Demir",
                "state": "open",
                "waiting_on": None,
                "due_on": None,
                "evidence": "I'll send the AI visibility panel for last week by Thursday",
            },
            {
                # Nobody said this.
                "title": "Rebuild the pricing page",
                "detail": "",
                "stream": None,
                "assignee": None,
                "state": "open",
                "waiting_on": None,
                "due_on": None,
                "evidence": "we should rebuild the whole pricing page this month",
            },
        ],
        "updates": [
            {
                "number": 4,
                "change": "waiting",
                "note": "Kaan is asking their IT person.",
                "waiting_on": "Kaan: Search Console access",
                "evidence": "We still owe you access to the Search Console property",
            },
            {
                "number": 99,
                "change": "note",
                "note": "x",
                "waiting_on": None,
                "evidence": "Let's go through the question pages first",
            },
        ],
        "circles": [
            {
                "stream": "AEO/SEO",
                "key": "r:audit:gsc",
                "status": "green",
                "why": "Access is coming.",
                "evidence": "I'll ask our IT person",
            },
            {
                "stream": "AEO/SEO",
                "key": "r:audit:gsc",
                "status": "green",
                "why": "Twice.",
                "evidence": "I'll ask our IT person",
            },
        ],
        "skipped": [{"what": "Outreach emails", "why": "Already done, nothing to file."}],
    }
    base.update(changes)
    return base


def checked(output=None, **kwargs):
    return meeting_tasks.plan(
        answer() if output is None else output,
        meeting=CALL,
        day=DAY,
        board=kwargs.get("board", BOARD),
        streams=kwargs.get("streams", STREAMS),
        team=TEAM,
    )


# The checks on the model's answer.


def test_agreed_work_is_filed_and_duplicates_and_inventions_are_left_out():
    out = checked()
    assert [t["title"] for t in out["add"]] == ["Publish the question pages after Selin's review"]
    task = out["add"][0]
    assert task["assignee"] == "Ege Demir" and task["stream"] == "AEO/SEO"
    assert task["due_on"] == "2026-12-11"
    reasons = {d["what"]: d["why"] for d in out["dropped"]}
    assert reasons["Send the weekly AI visibility panel"] == "already on the board as #3"
    assert reasons["Rebuild the pricing page"] == "its quote isn't in the call"
    assert reasons["#99: note"] == "no such open item"
    assert out["skipped"] == [{"what": "Outreach emails", "why": "Already done, nothing to file."}]


def test_waiting_changes_apply_and_circles_and_done_wait_for_a_person():
    done = {
        "number": 3,
        "change": "done",
        "note": "Sent.",
        "waiting_on": None,
        "evidence": "we sent all forty emails yesterday",
    }
    out = checked(answer(updates=[*answer()["updates"], done]))
    assert out["states"] == [
        {
            "number": 4,
            "title": "Get Search Console access",
            "note": "Kaan is asking their IT person.",
            "evidence": "We still owe you access to the Search Console property",
            "state": "waiting",
            "waiting_on": "Kaan: Search Console access",
        }
    ]
    kinds = [(c["kind"], c.get("key") or c.get("number")) for c in out["confirm"]]
    # The same circle proposed twice is put to a person once.
    assert kinds == [("done", 3), ("circle", "r:audit:gsc")]
    assert out["confirm"][1]["now"] == "red" and out["confirm"][1]["status"] == "green"


def test_a_circle_already_at_that_status_or_unknown_is_not_proposed():
    out = checked(
        answer(
            circles=[
                {
                    "stream": "AEO/SEO",
                    "key": "r:audit:titles",
                    "status": "green",
                    "why": "",
                    "evidence": "Let's go through the question pages first",
                },
                {
                    "stream": "AEO/SEO",
                    "key": "r:nope",
                    "status": "green",
                    "why": "",
                    "evidence": "Let's go through the question pages first",
                },
            ]
        )
    )
    assert out["confirm"] == []
    assert {d["what"]: d["why"] for d in out["dropped"]}["AEO/SEO / r:nope"] == "no such circle"


# A team call: client work goes on that client's board.

TEAM_CALL = """# Daily check-in

## Transcript

Alp Atamer: For Databasin, I'll launch the cold email campaign in Instantly once Jake approves.
Emre Sarbak: And Kruvo's FTE sequence went out this morning, so that one's finished.
Ege Demir: I'll rewrite Tin's own pricing page this week.
Emre Sarbak: Jake still hasn't sent the messages back, so Databasin's outreach waits on him.
"""
DATABASIN = {
    "name": "Databasin",
    "board": {
        "open": [{"number": 21, "title": "Review Jake's LinkedIn network", "state": "doing"}],
        "closed_recently": [],
    },
    "streams": [{"name": "Cold outreach", "id": "cold-outreach"}],
    "team": ["Alp Atamer", "Ege Demir"],
}
CRUVO = {
    "name": "Cruvo",
    "board": {
        "open": [],
        "closed_recently": [
            {
                "number": 10,
                "title": "Launch Cruvo's FTE email sequence in Instantly",
                "state": "done",
            }
        ],
    },
    "streams": [],
    "team": ["Alp Atamer", "Emre Sarbak"],
}


def team_task(title, evidence, board=None, **changes):
    return {
        "board": board,
        "title": title,
        "detail": "",
        "stream": None,
        "assignee": None,
        "state": "open",
        "waiting_on": None,
        "due_on": None,
        "evidence": evidence,
        **changes,
    }


def team_checked(output):
    return meeting_tasks.plan(
        output,
        meeting=TEAM_CALL,
        day=DAY,
        board={"open": [], "closed_recently": []},
        streams=[],
        team=["Ege Demir", "Emre Sarbak", "Alp Atamer"],
        client="Tin Computer",
        others=[DATABASIN, CRUVO],
    )


def test_a_team_call_files_client_work_on_the_clients_board():
    out = team_checked(
        {
            "tasks": [
                team_task(
                    "Launch Databasin's cold email campaign in Instantly",
                    "I'll launch the cold email campaign in Instantly once Jake approves",
                    board="databasin",
                    assignee="Alp Atamer",
                    stream="cold-outreach",
                ),
                # Cruvo's board finished this already.
                team_task(
                    "Launch Cruvo's FTE email sequence",
                    "Kruvo's FTE sequence went out this morning",
                    board="Cruvo",
                ),
                team_task(
                    "Rewrite Tin's pricing page",
                    "I'll rewrite Tin's own pricing page this week",
                    assignee="Ege Demir",
                ),
                team_task("Call Paloma", "I'll rewrite Tin's own pricing page", board="Paloma"),
            ],
            "updates": [
                {
                    "board": "Databasin",
                    "number": 21,
                    "change": "waiting",
                    "note": "Jake owes the messages.",
                    "waiting_on": "Jake: approve the messages",
                    "evidence": "Jake still hasn't sent the messages back",
                },
                {
                    # Not an item on the team's own board.
                    "board": None,
                    "number": 21,
                    "change": "note",
                    "note": "x",
                    "waiting_on": None,
                    "evidence": "Jake still hasn't sent the messages back",
                },
            ],
            "circles": [],
            "skipped": [],
        }
    )
    added = {t["title"]: t for t in out["add"]}
    databasin = added["Launch Databasin's cold email campaign in Instantly"]
    assert databasin["board"] == "Databasin" and databasin["assignee"] == "Alp Atamer"
    assert databasin["stream"] == "Cold outreach"
    own = added["Rewrite Tin's pricing page"]
    assert "board" not in own and own["assignee"] == "Ege Demir"
    reasons = {d["what"]: d["why"] for d in out["dropped"]}
    assert reasons["Launch Cruvo's FTE email sequence"] == "already on Cruvo's board as #10"
    assert reasons["Call Paloma"] == "no client board named Paloma"
    assert reasons["#21: note"] == "no such open item"
    assert out["states"] == [
        {
            "board": "Databasin",
            "number": 21,
            "title": "Review Jake's LinkedIn network",
            "note": "Jake owes the messages.",
            "evidence": "Jake still hasn't sent the messages back",
            "state": "waiting",
            "waiting_on": "Jake: approve the messages",
        }
    ]
    # An owner from another client's team only counts on that client's board.
    wrong = team_checked(
        {
            "tasks": [
                team_task(
                    "Launch Databasin's cold email campaign in Instantly",
                    "I'll launch the cold email campaign in Instantly once Jake approves",
                    board="Databasin",
                    assignee="Emre Sarbak",
                )
            ]
        }
    )
    assert wrong["add"][0]["assignee"] is None


def test_the_schema_and_input_name_the_other_boards_on_a_team_call():
    schema = meeting_tasks.schema(TEAM, [], ["Databasin", "Cruvo"])
    task = schema["properties"]["tasks"]["items"]
    assert "board" in task["required"] and "Cruvo" in json.dumps(task["properties"]["board"])
    assert "board" not in meeting_tasks.schema(TEAM, [])["properties"]["tasks"]["items"]["required"]
    sent = meeting_tasks.model_input(
        client="Tin Computer",
        meeting_path="meetings/tin/x.md",
        meeting=TEAM_CALL,
        day=DAY,
        company=None,
        log=None,
        board={"open": [], "closed_recently": []},
        streams=[],
        team=TEAM,
        brief=None,
        others=[DATABASIN, CRUVO],
    )
    assert (
        "## The other Work boards" in sent
        and "Launch Cruvo's FTE email sequence in Instantly" in sent
    )
    assert sent.index("## The other Work boards") < sent.index("## The call:")


def test_the_report_lists_other_clients_tasks_under_their_names():
    text = meeting_tasks.report(
        client="Tin Computer",
        meeting_path="meetings/tin/x.md",
        day=DAY,
        filed=[
            {"title": "Own", "number": 70, "assignee": "Ege Demir"},
            {"board": "Databasin", "title": "Theirs", "number": 22, "assignee": "Alp Atamer"},
        ],
        changed=[{"board": "Databasin", "number": 21, "title": "Review", "note": "x"}],
        confirm=[],
        dropped=[],
        skipped=[],
        failed=[],
    )
    assert "## New tasks on Tin Computer's board\n\n- #70 Own (Ege Demir)" in text
    assert "## New tasks on Databasin's board\n\n- #22 Theirs (Alp Atamer)" in text
    assert "- Databasin #21 Review: note added" in text


def test_open_items_reach_the_model_whole_with_their_newest_notes_on_every_board():
    # "Done when" ends a long detail, and says whether the item covers what a call promised.
    detail = "x" * 2000 + " Done when the campaigns are sending."
    items = [
        {"id": "a", "number": 1, "title": "A", "detail": detail, "state": "open"},
        {"id": "b", "number": 2, "title": "B", "detail": detail, "state": "done"},
        {"id": "c", "number": 3, "title": "C", "state": "done", "result": "y" * 900},
    ]
    view = meeting_tasks.board_view(items, DAY, {"a": ["2026-12-08: " + "n" * 900]})
    (item,) = view["open"]
    assert item["detail"] == detail
    assert len(item["newest_notes"][0]) < meeting_tasks.NOTE_READ + 20
    assert "Done when" not in view["closed_recently"][0]["detail"]
    other = meeting_tasks.other_board_view(view)
    assert other["open"] == view["open"]
    assert "detail" not in other["closed_recently"][0]
    assert len(other["closed_recently"][1]["result"]) < meeting_tasks.OTHER_RESULT_READ + 20


def test_a_note_is_only_for_an_item_that_covers_the_work():
    # Wrapped prompt text, read as one line.
    said = " ".join(meeting_tasks.INSTRUCTIONS.split())
    assert "An item holds the work only when it can't be finished without it" in said
    assert "zero to six" not in said


def test_unknown_owners_and_streams_are_dropped_not_guessed_and_waiting_needs_whom():
    task = dict(answer()["tasks"][0], assignee="Kaan", stream="Paid", state="waiting")
    out = checked(answer(tasks=[task], updates=[], circles=[]))
    filed = out["add"][0]
    assert filed["assignee"] is None and filed["stream"] is None
    assert filed["state"] == "open" and filed["waiting_on"] is None


def test_a_due_date_far_from_the_call_is_dropped():
    task = dict(answer()["tasks"][0], due_on="2024-01-01")
    assert checked(answer(tasks=[task]))["add"][0]["due_on"] is None


def test_a_plausible_but_unusable_answer_is_an_empty_plan():
    empty = {"add": [], "notes": [], "states": [], "confirm": [], "dropped": [], "skipped": []}
    assert checked("I couldn't find tasks.") == empty
    assert checked({"tasks": "none", "updates": {}, "circles": 3}) == empty
    # Well formed, but every task is the board's already, every quote invented.
    bad = {
        "tasks": [
            {"title": "Get Search Console access", "evidence": "access to the Search Console"},
            {"title": "Write ten blog posts", "evidence": "ten blog posts by next week please"},
            {"title": "", "evidence": "Let's go through"},
            "not a task",
        ],
        "updates": [{"number": "4", "change": "waiting"}],
        "circles": [{"stream": None}],
        "skipped": [{"what": ""}],
    }
    out = checked(bad)
    assert out["add"] == [] and out["states"] == [] and out["confirm"] == []
    assert len(out["dropped"]) == 4


def test_quotes_survive_dropped_filler_and_turkish_letters_but_not_invention():
    quotes = meeting_tasks.Quotes("Kaan: Evet, soru sayfaları Cuma günü yayına giriyor, tamam mı?")
    assert quotes.found("soru sayfalari cuma gunu yayina giriyor")
    assert quotes.found("Cuma")
    assert not quotes.found("pricing page goes live on Monday")
    assert not quotes.found("")


def test_the_log_the_model_reads_stops_at_the_call():
    log = (
        "# Log\n\n## 2026-11-20\n\n- old\n\n## 2026-12-03\n\n- before\n\n"
        "## 2026-12-09\n\n- same day\n\n## 2026-12-10\n\n- after the call\n"
    )
    tail = meeting_tasks.log_tail(log, DAY)
    assert "before" in tail and "same day" in tail
    assert "old" not in tail and "after the call" not in tail


def test_the_board_view_keeps_open_items_and_only_recent_closed_ones():
    items = [
        {"number": 1, "title": "A", "state": "open", "assignee": {"id": "u", "name": "Ege Demir"}},
        {"number": 2, "title": "B", "state": "done", "since": "2026-12-01T10:00:00Z"},
        {"number": 3, "title": "C", "state": "done", "since": "2026-09-01T10:00:00Z"},
    ]
    view = meeting_tasks.board_view(items, DAY)
    assert view["open"] == [{"number": 1, "title": "A", "state": "open", "assignee": "Ege Demir"}]
    assert [i["number"] for i in view["closed_recently"]] == [2]


def test_a_long_step_shows_its_first_circles_and_counts_the_rest():
    many = [{"key": f"r:{i}", "text": str(i), "status": "green"} for i in range(30)]
    raw = {
        "streams": [
            {
                "name": "AEO/SEO",
                "stream": "aeo-seo",
                "steps": [{"key": "list", "title": "List", "status": "green", "items": many}],
            }
        ]
    }
    step = meeting_tasks.streams_view(raw)[0]["steps"][0]
    assert len(step["circles"]) == meeting_tasks.ITEMS_PER_STEP
    assert step["more_circles"] == {"total": 30, "by_status": {"green": 30}}


def test_the_schema_names_only_the_team_and_streams():
    schema = meeting_tasks.schema(TEAM, ["AEO/SEO"])
    task = schema["properties"]["tasks"]["items"]["properties"]
    assert json.dumps(task["assignee"]).count("Ege Demir") == 1
    assert "AEO/SEO" in json.dumps(task["stream"])


def test_the_report_and_summary_say_what_was_done():
    out = checked()
    filed = [{**out["add"][0], "number": 12}]
    text = meeting_tasks.report(
        client="Cruvo",
        meeting_path=PATH,
        day=DAY,
        filed=filed,
        changed=out["states"],
        confirm=out["confirm"],
        dropped=out["dropped"],
        skipped=out["skipped"],
        failed=[],
    )
    assert "- #12 Publish the question pages after Selin's review (Ege Demir)" in text
    assert "#4 Get Search Console access: now waiting on Kaan: Search Console access" in text
    assert "AEO/SEO / Search Console access (`r:audit:gsc`): red → green" in text
    assert "Rebuild the pricing page: its quote isn't in the call" in text
    assert meeting_tasks.report_path(PATH).endswith("482913.tasks.md")
    said = meeting_tasks.summary(filed=1, changed=1, confirm=1, available=True, no_board=False)
    assert (
        said
        == "Filed 1 task from the call, changed 1 open item; 1 thing needs a person to confirm."
    )
    assert "no Work board" in meeting_tasks.summary(
        filed=0, changed=0, confirm=0, available=True, no_board=True
    )


# The run, against a real database.


class Storage(HistoryStorage):
    """One synthetic repository holds both projects' files."""

    async def read_canonical_artifact(self, *, repo_id, commit_sha, path):
        return self.repo.trees[commit_sha][path][1]

    async def read_canonical_artifact_if_exists(self, *, repo_id, commit_sha, path):
        tree = self.repo.trees.get(commit_sha, {})
        return tree[path][1] if path in tree else None


class Router:
    configured_providers = frozenset({meeting_tasks.ROUTE.provider})

    def __init__(self, parsed):
        self.parsed, self.requests = parsed, []

    async def generate(self, route, request, *, timeout_seconds):
        assert route == meeting_tasks.ROUTE.key
        self.requests.append(request)
        return SimpleNamespace(parsed=self.parsed, usage=None, text="", model="gemini-4-neon")


@pytest.fixture(autouse=True)
def _fresh_names():
    work_module._names.clear()


async def board(db, *, folder="cruvo", slug="cruvo"):
    storage = Storage()
    storage.repo.edit(
        {
            PATH: CALL.encode(),
            "company.md": b"# Cruvo\n\nAEO for a Turkish SaaS.\n",
            "log.md": b"# Log\n\n## 2026-12-08\n\n- (Ege's agent) Sent the panel.\n",
        }
    )
    team = await db.create_project(name="Tin Computer", state_repo_id=storage.repo.id)
    client = await db.create_project(name="Cruvo", state_repo_id="projects/" + uuid4().hex)
    for member in (EGE, EMRE, ALP):
        await db.grant_project_membership(project_id=team.id, clerk_user_id=member)
    for member in (EGE, EMRE):
        await db.grant_project_membership(project_id=client.id, clerk_user_id=member)
    await db.pool.execute(
        "INSERT INTO work_clients (project_id, slug, name) VALUES ($1, $2, 'Cruvo')",
        client.id,
        slug,
    )
    await db.pool.execute(
        "INSERT INTO circleback_hooks (project_id, token_hash, created_by) VALUES ($1, $2, $3)",
        team.id,
        "f" * 64,
        EGE,
    )
    meeting = uuid4()
    await db.pool.execute(
        """INSERT INTO circleback_meetings
           (id, project_id, meeting_id, name, started_at, folder, path, filed_at)
           VALUES ($1, $2, '482913', 'Cruvo weekly', $3, $4, $5, now())""",
        meeting,
        team.id,
        datetime(2026, 12, 9, 9, tzinfo=UTC),
        folder,
        PATH,
    )
    work = Work(db, storage, Profiles(), team_project_id=team.id)
    await work.add(client.id, EMRE, via="mcp", title="Send weekly AI visibility panel")
    await work.add(client.id, EMRE, via="mcp", title="Get Search Console access")
    return SimpleNamespace(
        db=db, storage=storage, team=team, client=client, meeting=meeting, work=work
    )


async def tasks_run(b):
    workflow = await b.db.pool.fetchval(
        "SELECT id FROM workflows WHERE id=$1", meeting_tasks.WORKFLOW_ID
    )
    if workflow is None:
        await b.db.pool.execute(
            """INSERT INTO workflows (id,key,title,executor,definition_repo_id,
                    definition_path,current_commit_sha,version_label,definition)
               VALUES ($1,$2,$2,$2,'registry/workflows','m.json',$3,'1','{}')""",
            meeting_tasks.WORKFLOW_ID,
            meeting_tasks.KEY,
            "d" * 40,
        )
    run_id = uuid4()
    await b.db.pool.execute(
        """INSERT INTO workflow_runs
           (id,project_id,workflow_id,executor,definition_commit_sha,temporal_workflow_id,
            thread_id,generation,fencing_token,status,lease_active,started_by_clerk_user_id,input)
           VALUES ($1,$2,$3,$4,$5,$6,$7,1,1,'pending',false,$8,$9::jsonb)""",
        run_id,
        b.team.id,
        meeting_tasks.WORKFLOW_ID,
        meeting_tasks.KEY,
        "d" * 40,
        f"{meeting_tasks.KEY}:{run_id}",
        str(run_id),
        EGE,
        json.dumps({"project_id": str(b.team.id), "meeting": str(b.meeting)}),
    )
    return str(run_id)


def activities(b, router):
    return MeetingTasksActivities(
        database=b.db,
        storage=b.storage,
        router=router,
        profiles=Profiles(),
        team_project_id=b.team.id,
    )


def on_the_board():
    """The answer as it reads against the fixture's board: Search Console access is #2 there,
    and the client has no streams, so the circle can't be proposed."""

    updates = [dict(u, number=2) if u["number"] == 4 else u for u in answer()["updates"]]
    return answer(updates=updates)


async def test_a_call_files_its_tasks_once_and_says_what_it_did(collection_db):
    b = await board(collection_db)
    router = Router(on_the_board())
    steps = activities(b, router)
    run_id = await tasks_run(b)

    counts = await steps.propose(run_id)
    assert counts == {"add": 1, "changes": 1, "confirm": 0}
    sent = router.requests[0].messages[0].content
    assert "Send weekly AI visibility panel" in sent and "AEO for a Turkish SaaS." in sent
    assert "Sent the panel." in sent and "Ege Demir, Emre Sarbak" in sent
    assert "Alp Atamer" not in sent  # not on Cruvo's project
    # The step retried: the model isn't asked again.
    assert await steps.propose(run_id) == counts
    assert len(router.requests) == 1

    assert await steps.file(run_id) == {"filed": 1, "changed": 1, "failed": 0}
    items = {
        i["title"]: i
        for i in (await b.work.list(EGE, project_id=b.client.id, state="all", assignee="anyone"))[
            "items"
        ]
    }
    filed = items["Publish the question pages after Selin's review"]
    assert filed["assignee"]["name"] == "Ege Demir" and filed["state"] == "open"
    # Tin filed it, not the member whose access the run used; so it's new to them too.
    assert filed["created_by"]["name"] == "Tin (meeting)" and filed["created_via"] == "tin"
    assert filed["source"] == "meeting"
    seen = await b.work.list(EGE, project_id=b.client.id, assignee="anyone", mark_read=True)
    fresh = {i["title"]: i["new"] for i in seen["items"]}
    assert fresh["Publish the question pages after Selin's review"] is True
    assert str(filed["meeting_on"])[:10] == "2026-12-09"
    assert PATH in filed["detail"] and "go live on Friday" in filed["detail"]
    waiting = items["Get Search Console access"]
    assert waiting["state"] == "waiting" and waiting["waiting_on"] == "Kaan: Search Console access"
    changed = (await b.work.history(UUID(waiting["id"]), EGE))[-1]
    assert changed["by"]["name"] == "Tin" and changed["via"] == "tin"
    assert changed["note"].startswith(f"From the Dec 9 call ({PATH}): ")
    assert items["Send weekly AI visibility panel"]["state"] == "open"  # nothing marked done

    report = b.storage.repo.trees[b.storage.repo.head][meeting_tasks.report_path(PATH)][1].decode()
    assert "AEO/SEO / r:audit:gsc: no such circle" in report
    assert "#2 Get Search Console access: now waiting on Kaan" in report
    run = await b.db.pool.fetchrow(
        "SELECT status, result_summary FROM workflow_runs WHERE id=$1", UUID(run_id)
    )
    assert run["status"] == "succeeded"
    assert run["result_summary"].startswith("Filed 1 task from the call, changed 1 open item")

    # Filing retried after its writes landed (a worker lost mid-step): nothing twice.
    await b.db.pool.execute("UPDATE workflow_runs SET status='running' WHERE id=$1", UUID(run_id))
    assert await steps.file(run_id) == {"filed": 1, "changed": 1, "failed": 0}
    rows = await b.work.list(EGE, project_id=b.client.id, state="all", assignee="anyone")
    assert len(rows["items"]) == len(items) == 3


async def test_a_second_run_for_the_same_call_files_nothing_new(collection_db):
    b = await board(collection_db)
    first = await tasks_run(b)
    steps = activities(b, Router(on_the_board()))
    await steps.propose(first)
    await steps.file(first)
    # The board now holds the task, so a rerun drops it as already there.
    again = await tasks_run(b)
    second = activities(b, Router(answer(updates=[], circles=[])))
    assert (await second.propose(again))["add"] == 0


async def test_a_model_that_gives_nothing_usable_files_nothing_and_says_so(collection_db):
    b = await board(collection_db)
    run_id = await tasks_run(b)
    steps = activities(b, Router("Here are the tasks: none."))
    assert await steps.propose(run_id) == {"add": 0, "changes": 0, "confirm": 0}
    assert await steps.file(run_id) == {"filed": 0, "changed": 0, "failed": 0}
    summary = await b.db.pool.fetchval(
        "SELECT result_summary FROM workflow_runs WHERE id=$1", UUID(run_id)
    )
    assert summary == "Filed no new tasks from the call."


async def test_a_call_for_a_folder_without_a_board_files_nothing(collection_db):
    b = await board(collection_db, folder="tin")
    run_id = await tasks_run(b)
    router = Router(answer())
    steps = activities(b, router)
    await steps.propose(run_id)
    await steps.file(run_id)
    assert router.requests == []
    summary = await b.db.pool.fetchval(
        "SELECT result_summary FROM workflow_runs WHERE id=$1", UUID(run_id)
    )
    assert "no Work board" in summary


async def test_a_team_call_run_writes_on_the_clients_board_and_its_own(collection_db):
    b = await board(collection_db)
    db = collection_db
    team_path = "meetings/tin/2026-12-09-daily-check-in-abc.md"
    b.storage.repo.edit({team_path: TEAM_CALL.encode()})
    await db.pool.execute(
        "INSERT INTO work_clients (project_id, slug, name) VALUES ($1, 'tin', 'Tin Computer')",
        b.team.id,
    )
    await db.pool.execute(
        "UPDATE circleback_meetings SET folder = 'tin', path = $2 WHERE id = $1",
        b.meeting,
        team_path,
    )
    # A client the member can't open stays out of what the model reads.
    hidden = await db.create_project(name="Hidden", state_repo_id="projects/" + uuid4().hex)
    await db.pool.execute(
        "INSERT INTO work_clients (project_id, slug, name) VALUES ($1, 'hidden', 'Hidden')",
        hidden.id,
    )
    output = {
        "tasks": [
            team_task(
                "Write Cruvo's FTE report outline",
                "Kruvo's FTE sequence went out this morning",
                board="Cruvo",
                assignee="Emre Sarbak",
            ),
            team_task(
                "Rewrite Tin's pricing page",
                "I'll rewrite Tin's own pricing page this week",
                assignee="Ege Demir",
            ),
        ],
        "updates": [
            {
                "board": "Cruvo",
                "number": 2,
                "change": "note",
                "note": "Jake owes the messages.",
                "waiting_on": None,
                "evidence": "Jake still hasn't sent the messages back",
            }
        ],
        "circles": [],
        "skipped": [],
    }
    router = Router(output)
    steps = activities(b, router)
    run_id = await tasks_run(b)
    assert (await steps.propose(run_id))["add"] == 2
    request = router.requests[0]
    sent = request.messages[0].content
    assert "## The other Work boards" in sent and "Get Search Console access" in sent
    assert "Hidden" not in sent
    assert request.output_schema["properties"]["tasks"]["items"]["properties"]["board"]
    assert await steps.file(run_id) == {"filed": 2, "changed": 1, "failed": 0}

    cruvo = {
        i["title"]: i
        for i in (await b.work.list(EGE, project_id=b.client.id, state="all", assignee="anyone"))[
            "items"
        ]
    }
    assert cruvo["Write Cruvo's FTE report outline"]["assignee"]["name"] == "Emre Sarbak"
    note = (await b.work.history(UUID(cruvo["Get Search Console access"]["id"]), EGE))[-1]
    assert note["note"].startswith(f"From the Dec 9 call ({team_path}): ")
    own = (await b.work.list(EGE, project_id=b.team.id, state="all", assignee="anyone"))["items"]
    assert [i["title"] for i in own] == ["Rewrite Tin's pricing page"]
    report = b.storage.repo.trees[b.storage.repo.head][meeting_tasks.report_path(team_path)][1]
    text = report.decode()
    assert "## New tasks on Cruvo's board" in text and "- Cruvo #2 Get Search Console" in text


async def test_a_clients_call_can_file_the_teams_own_work_on_the_teams_board(collection_db):
    b = await board(collection_db)
    await collection_db.pool.execute(
        "INSERT INTO work_clients (project_id, slug, name) VALUES ($1, 'tin', 'Tin')", b.team.id
    )
    # Another client's board stays out of a client's call, even one the member can open.
    another = await collection_db.create_project(
        name="Quanta", state_repo_id="projects/" + uuid4().hex
    )
    await collection_db.grant_project_membership(project_id=another.id, clerk_user_id=EGE)
    await collection_db.pool.execute(
        "INSERT INTO work_clients (project_id, slug, name) VALUES ($1, 'quanta', 'Quanta')",
        another.id,
    )
    await b.work.add(another.id, EGE, via="mcp", title="Confidential launch")
    held = await b.work.add(b.team.id, EGE, via="mcp", title="Rework client messages in Slack")
    await b.work.update(UUID(held["item"]["id"]), EGE, via="mcp", note="Waits for the review.")
    quote = "I'll send the AI visibility panel for last week by Thursday"
    output = {
        "tasks": [
            team_task(
                "Write a panel guide for all clients", quote, board="Tin", assignee="Alp Atamer"
            ),
            team_task("Send Dana last week's numbers", quote, assignee="Ege Demir"),
        ],
        "updates": [],
        "circles": [],
        "skipped": [],
    }
    router = Router(output)
    steps = activities(b, router)
    run_id = await tasks_run(b)
    assert (await steps.propose(run_id))["add"] == 2
    sent = router.requests[0].messages[0].content
    assert "This call was filed under Cruvo because of who was invited" in sent
    assert "goes on Tin's board" in sent
    assert "Quanta" not in sent and "Confidential launch" not in sent
    # The team's items come without their notes: a client's call has no use for them.
    assert "Rework client messages in Slack" in sent and "Waits for the review." not in sent
    assert await steps.file(run_id) == {"filed": 2, "changed": 0, "failed": 0}
    own = (await b.work.list(EGE, project_id=b.team.id, state="all", assignee="anyone"))["items"]
    filed = next(i for i in own if i["title"] == "Write a panel guide for all clients")
    assert filed["assignee"]["name"] == "Alp Atamer"
    theirs = (await b.work.list(EGE, project_id=b.client.id, assignee="anyone"))["items"]
    assert "Send Dana last week's numbers" in {i["title"] for i in theirs}


async def test_a_call_filed_again_files_its_new_tasks_beside_the_first_ones(collection_db):
    b = await board(collection_db)
    first = await tasks_run(b)
    steps = activities(b, Router(on_the_board()))
    await steps.propose(first)
    await steps.file(first)
    await collection_db.pool.execute(
        "UPDATE circleback_meetings SET refiled_at = now() WHERE id = $1", b.meeting
    )
    # The whole call's first task, at the place the fragment's first task had.
    task = dict(answer()["tasks"][0], title="Send Dana last week's numbers")
    again = await tasks_run(b)
    steps = activities(b, Router(answer(tasks=[task], updates=[], circles=[])))
    await steps.propose(again)
    assert (await steps.file(again))["filed"] == 1
    items = (await b.work.list(EGE, project_id=b.client.id, assignee="anyone"))["items"]
    titles = {i["title"] for i in items}
    assert {
        "Send Dana last week's numbers",
        "Publish the question pages after Selin's review",
    } <= titles


# Starting the run when a call is filed.


async def test_each_filed_call_starts_one_tasks_run_and_failures_give_up_by_name(
    collection_db, monkeypatch
):
    b = await board(collection_db)
    await tasks_run(b)  # makes sure the workflow row exists
    started = []

    async def start_workflow_run(**kwargs):
        started.append(kwargs)
        return SimpleNamespace(id=UUID(await tasks_run(b)))

    from tin_lite import run_service

    monkeypatch.setattr(run_service, "start_workflow_run", start_workflow_run)
    runtime = SimpleNamespace(database=collection_db)
    settings = SimpleNamespace(work_team_project_id=b.team.id)
    # Without a team project nothing starts.
    assert await circleback.start_tasks(runtime, SimpleNamespace()) == 0
    assert await circleback.start_tasks(runtime, settings) == 1
    assert started[0]["_meeting_tasks"] is True
    assert started[0]["input_payload"] == {"meeting": str(b.meeting)}
    assert started[0]["start_idempotency_key"] == f"meeting-tasks:{b.meeting}"
    assert await circleback.start_tasks(runtime, settings) == 0

    # Filed again from a longer recording: a run of its own, however old the first filing.
    await collection_db.pool.execute(
        """UPDATE circleback_meetings SET tasks_run_id = NULL, refiled_at = now(),
               filed_at = now() - interval '5 days' WHERE id = $1""",
        b.meeting,
    )
    assert await circleback.start_tasks(runtime, settings) == 1
    again = started[1]["start_idempotency_key"]
    assert again.startswith(f"meeting-tasks:{b.meeting}:") and started[1] != started[0]

    # A call filed before this existed, an old one, and one whose starts keep failing.
    old = uuid4()
    await collection_db.pool.execute(
        """INSERT INTO circleback_meetings
           (id, project_id, meeting_id, name, started_at, folder, path, filed_at)
           VALUES ($1, $2, 'old', 'Old', now(), 'cruvo', 'meetings/cruvo/old.md',
                   now() - interval '5 days')""",
        old,
        b.team.id,
    )
    failing = uuid4()
    await collection_db.pool.execute(
        """INSERT INTO circleback_meetings
           (id, project_id, meeting_id, name, started_at, folder, path, filed_at)
           VALUES ($1, $2, 'f', 'F', now(), 'cruvo', 'meetings/cruvo/f.md', now())""",
        failing,
        b.team.id,
    )

    async def refused(**kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(run_service, "start_workflow_run", refused)
    for _ in range(circleback.TASKS_ATTEMPTS):
        assert await circleback.start_tasks(runtime, settings) == 0
    row = await collection_db.pool.fetchrow(
        "SELECT tasks_attempts, tasks_error FROM circleback_meetings WHERE id=$1", failing
    )
    assert row["tasks_attempts"] == circleback.TASKS_ATTEMPTS and row["tasks_error"]
    untouched = await collection_db.pool.fetchrow(
        "SELECT tasks_attempts, tasks_run_id FROM circleback_meetings WHERE id=$1", old
    )
    assert untouched["tasks_attempts"] == 0 and untouched["tasks_run_id"] is None

    # Switched off, nothing starts.
    await collection_db.pool.execute(
        "UPDATE circleback_meetings SET tasks_error = NULL, tasks_attempts = 0 WHERE id=$1",
        failing,
    )
    await circleback.Meetings(collection_db, None, None).set_tasks(b.team.id, False)
    monkeypatch.setattr(run_service, "start_workflow_run", start_workflow_run)
    assert await circleback.start_tasks(runtime, settings) == 0


async def test_a_call_filed_outside_the_team_project_never_reaches_a_clients_board(
    collection_db, monkeypatch
):
    b = await board(collection_db)
    other = await collection_db.create_project(
        name="Someone else", state_repo_id="projects/" + uuid4().hex
    )
    await collection_db.grant_project_membership(project_id=other.id, clerk_user_id=EGE)
    await collection_db.pool.execute(
        "INSERT INTO circleback_hooks (project_id, token_hash, created_by) VALUES ($1, $2, $3)",
        other.id,
        "e" * 64,
        EGE,
    )
    await collection_db.pool.execute(
        "UPDATE circleback_meetings SET project_id=$1 WHERE id=$2", other.id, b.meeting
    )
    started = []

    async def start_workflow_run(**kwargs):
        started.append(kwargs)

    from tin_lite import run_service

    monkeypatch.setattr(run_service, "start_workflow_run", start_workflow_run)
    runtime = SimpleNamespace(database=collection_db)
    settings = SimpleNamespace(work_team_project_id=b.team.id)
    assert await circleback.start_tasks(runtime, settings) == 0 and started == []

    # Even a run started there by hand reads nothing of the client's.
    run_id = await tasks_run(b)
    await collection_db.pool.execute(
        "UPDATE workflow_runs SET project_id=$1 WHERE id=$2", other.id, UUID(run_id)
    )
    router = Router(answer())
    steps = activities(b, router)
    await steps.propose(run_id)
    await steps.file(run_id)
    assert router.requests == []
    rows = await b.work.list(EGE, project_id=b.client.id, state="all", assignee="anyone")
    assert len(rows["items"]) == 2
