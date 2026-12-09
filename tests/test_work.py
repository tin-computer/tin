"""Work: items members' agents and the /work page share, their history and the log line."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from test_procedure_publication import publication_db as publication_db

from tin_lite import work as work_module
from tin_lite.work import UNCHANGED, Work, WorkError, append_log, log_line

EGE, EMRE, ALP, OUTSIDER = "user_ege", "user_emre", "user_alp", "user_outsider"
NAMES = {EGE: "Ege Demir", EMRE: "Emre Sarbak", ALP: "Alp Atamer", "user_ege2": "Ege Ozgirin"}


class Profiles:
    async def member_profile(self, member):
        return {"display_name": NAMES.get(member, "Project member"), "email": "x@example.com"}


@pytest.fixture(autouse=True)
def _fresh_names():
    work_module._names.clear()
    _teams.clear()


# The Tin team: members of the team project (Tin Computer). OUTSIDER and CLIENT aren't.
TEAM = (EGE, EMRE, ALP, "user_ege2")
CLIENT = "user_client"
_teams: dict[int, object] = {}


async def team(db):
    # Keyed by the object's id, which a later database can reuse once this one is gone, so a
    # cached project must still exist in this database.
    cached = _teams.get(id(db))
    if cached is None or await db.get_project(cached) is None:
        created = await db.create_project(name="Tin Computer", state_repo_id="p/" + uuid4().hex)
        for member in TEAM:
            await db.grant_project_membership(project_id=created.id, clerk_user_id=member)
        _teams[id(db)] = created.id
    return _teams[id(db)]


async def project(db, *members, name="Paloma"):
    await team(db)
    created = await db.create_project(name=name, state_repo_id="p/" + uuid4().hex)
    for member in members:
        await db.grant_project_membership(project_id=created.id, clerk_user_id=member)
    return created.id


def service(db, storage=None):
    return Work(db, storage, Profiles(), team_project_id=_teams[id(db)])


def test_a_shared_first_name_gets_the_last_initial():
    assert work_module.short_name("Ege Ozgirin", ["Ege Demir", "Emre Sarbak"]) == "Ege O."
    assert work_module.short_name("Emre Sarbak", ["Ege Demir", "Emre Sarbak"]) == "Emre"


def test_log_lines_go_under_todays_heading():
    line = log_line("Ege's agent", "Send the AEO report.", "sent to Selin", "https://x.test/r")
    assert line == "- (Ege's agent) Send the AEO report: sent to Selin. https://x.test/r"
    assert append_log("", "2026-12-08", line) == f"## 2026-12-08\n\n{line}\n"
    earlier = "# Log\n\n## 2026-12-07\n\n- (Emre) older\n"
    assert append_log(earlier, "2026-12-08", line) == f"{earlier}\n## 2026-12-08\n\n{line}\n"
    today = "## 2026-12-08\n\n- (Emre) first\n\n"
    assert append_log(today, "2026-12-08", line) == f"## 2026-12-08\n\n- (Emre) first\n{line}\n"


async def test_emre_files_work_for_ege_and_ege_sees_it_as_new(publication_db):
    db = publication_db
    paloma = await project(db, EGE, EMRE, ALP)
    cruvo = await project(db, EGE, EMRE, name="Cruvo")
    work = service(db)
    added = await work.add(
        paloma, EMRE, via="mcp", title="Send the AEO report", assignee="Ege", stream="AEO/SEO"
    )
    assert added["item"]["assignee"]["name"] == "Ege Demir"
    assert added["item"]["number"] == 1
    await work.add(cruvo, EGE, via="web", title="Own note", assignee="me")
    await work.add(paloma, EMRE, via="mcp", title="Emre's own", assignee="me")

    mine = await work.list(EGE, mark_read=True)
    assert [(i["project"], i["title"], i["new"]) for i in mine["items"]] == [
        ("Cruvo", "Own note", False),
        ("Paloma", "Send the AEO report", True),
    ]
    # Seen now: the next list marks nothing new.
    again = await work.list(EGE, mark_read=True)
    assert [i["new"] for i in again["items"]] == [False, False]
    everyone = await work.list(EGE, assignee="anyone", project_id=paloma)
    assert {i["title"] for i in everyone["items"]} == {"Send the AEO report", "Emre's own"}
    by_name = await work.list(EGE, assignee="Emre")
    assert [i["title"] for i in by_name["items"]] == ["Emre's own"]


async def test_doing_then_done_needs_a_result_and_records_history(publication_db):
    db = publication_db
    paloma = await project(db, EGE, EMRE)
    work = service(db)
    item = (await work.add(paloma, EMRE, via="mcp", title="Fix the logo", assignee="none"))["item"]
    started = await work.update(item["id"], EGE, via="mcp", state="doing")
    assert started["item"]["state"] == "doing"
    assert started["item"]["assignee"]["name"] == "Ege Demir"
    with pytest.raises(WorkError) as refused:
        await work.update(item["id"], EGE, via="mcp", state="done")
    assert "needs a result" in refused.value.message
    done = await work.update(
        item["id"],
        EGE,
        via="mcp",
        state="done",
        result="New logo live",
        result_url="https://p.test",
    )
    assert done["item"]["state"] == "done"
    assert done["log"] == "not written: project files aren't available here"
    history = await work.history(item["id"], EMRE)
    assert [event["kind"] for event in history] == ["created", "changed", "changed"]
    assert history[1]["changes"]["assignee"] == [None, "Ege Demir"]
    assert history[2]["changes"]["state"] == ["doing", "done"]
    assert history[2]["by"]["name"] == "Ege Demir" and history[2]["via"] == "mcp"
    # Reopening clears the result from the item; the history keeps it.
    reopened = await work.update(item["id"], EGE, via="web", state="open")
    assert reopened["item"]["result"] is None


async def test_waiting_and_dropping_say_why(publication_db):
    db = publication_db
    paloma = await project(db, EGE)
    work = service(db)
    item = (await work.add(paloma, EGE, via="web", title="Publish the page"))["item"]
    # Agents say why; a person setting a circle on the page doesn't have to.
    with pytest.raises(WorkError):
        await work.update(item["id"], EGE, via="mcp", state="waiting")
    waiting = await work.update(
        item["id"], EGE, via="mcp", state="waiting", waiting_on="Paloma: logo files"
    )
    assert waiting["item"]["waiting_on"] == "Paloma: logo files"
    back = await work.update(item["id"], EGE, via="web", state="open")
    assert back["item"]["waiting_on"] is None
    with pytest.raises(WorkError):
        await work.update(item["id"], EGE, via="mcp", state="dropped")
    dropped = await work.update(item["id"], EGE, via="mcp", state="dropped", note="Client paused")
    assert dropped["item"]["state"] == "dropped"
    clicked = (await work.add(paloma, EGE, via="web", title="From the page"))["item"]
    for state in ("waiting", "dropped", "done"):
        changed = await work.update(clicked["id"], EGE, via="web", state=state)
        assert changed["item"]["state"] == state
    # Done without a result writes no log line.
    assert "log" not in changed


async def test_a_stale_version_is_refused(publication_db):
    db = publication_db
    paloma = await project(db, EGE, EMRE)
    work = service(db)
    item = (await work.add(paloma, EGE, via="web", title="One"))["item"]
    await work.update(item["id"], EMRE, via="mcp", title="One, renamed", expected_version=1)
    with pytest.raises(WorkError) as refused:
        await work.update(item["id"], EGE, via="mcp", title="Mine", expected_version=1)
    assert refused.value.status == 409


async def test_only_the_tin_team_uses_work(publication_db):
    db = publication_db
    # The client's own person is a member of their project, not of Tin Computer.
    paloma = await project(db, EGE, CLIENT)
    await project(db, OUTSIDER, name="Theirs")
    work = service(db)
    item = (await work.add(paloma, EGE, via="web", title="Internal"))["item"]
    for viewer in (CLIENT, OUTSIDER):
        for call in (
            work.list(viewer, assignee="anyone"),
            work.board(viewer),
            work.history(item["id"], viewer),
            work.update(item["id"], viewer, via="mcp", state="doing"),
            work.add(paloma, viewer, via="mcp", title="Sneak"),
            work.project_members(paloma, viewer),
        ):
            with pytest.raises(WorkError) as refused:
                await call
            assert refused.value.status == 403
    # A teammate who isn't in a client's project doesn't reach its work either.
    with pytest.raises(WorkError) as refused:
        await work.update(item["id"], ALP, via="mcp", state="doing")
    assert refused.value.status == 404
    assert (await work.list(ALP, assignee="anyone"))["items"] == []
    with pytest.raises(WorkError):
        # Only the project's members can be assigned.
        await work.add(paloma, EGE, via="web", title="X", assignee=OUTSIDER)
    # Without a team project, Work is off for everyone.
    with pytest.raises(WorkError) as off:
        await Work(db, None, Profiles()).list(EGE)
    assert off.value.status == 403


async def test_ambiguous_names_ask_for_the_full_name(publication_db):
    db = publication_db
    paloma = await project(db, EGE, "user_ege2")
    work = service(db)
    with pytest.raises(WorkError) as refused:
        await work.add(paloma, EGE, via="mcp", title="X", assignee="Ege")
    assert "Ege Demir (ED)" in refused.value.message and "Ege Ozgirin (EO)" in refused.value.message
    added = await work.add(paloma, EGE, via="mcp", title="X", assignee="EO")
    assert added["item"]["assignee"]["name"] == "Ege Ozgirin"


async def test_an_idempotency_key_returns_the_first_item(publication_db):
    db = publication_db
    paloma = await project(db, EGE)
    work = service(db)
    first = await work.add(paloma, EGE, via="mcp", title="Once", idempotency_key="meeting:1:a")
    second = await work.add(paloma, EGE, via="mcp", title="Once", idempotency_key="meeting:1:a")
    assert second["replayed"] and second["item"]["id"] == first["item"]["id"]
    assert len((await work.list(EGE))["items"]) == 1


async def test_the_board_shows_open_and_recently_closed_work(publication_db):
    db = publication_db
    paloma = await project(db, EGE, EMRE)
    await project(db, EGE, name="Quiet")
    work = service(db)
    old = (await work.add(paloma, EGE, via="web", title="Old"))["item"]
    await work.update(old["id"], EGE, via="web", state="done", result="Shipped")
    await db.pool.execute(
        "UPDATE work_items SET updated_at = $2 WHERE id = $1",
        old["id"] and __import__("uuid").UUID(old["id"]),
        datetime.now(UTC) - timedelta(days=90),
    )
    await work.add(paloma, EMRE, via="mcp", title="Open one", assignee="Ege")
    stuck = (await work.add(paloma, EMRE, via="mcp", title="Stuck", state="doing"))["item"]
    await db.pool.execute(
        "UPDATE work_items SET updated_at = $2 WHERE id = $1",
        __import__("uuid").UUID(stuck["id"]),
        datetime.now(UTC) - timedelta(days=3),
    )
    board = await work.board(EGE)
    assert [p["name"] for p in board["projects"]] == ["Paloma", "Quiet", "Tin Computer"]
    assert {m["name"] for m in board["projects"][0]["members"]} == {"Ege Demir", "Emre Sarbak"}
    assert board["projects"][1]["members"] == []
    titles = {i["title"]: i for i in board["items"]}
    assert set(titles) == {"Open one", "Stuck"}
    assert titles["Stuck"]["stale"] is True
    assert board["me"]["initials"] == "ED"


class Storage:
    def __init__(self, files):
        self.files = dict(files)
        self.head = "a" * 40
        self.commits = []

    async def list_canonical_files(self, *, repo_id, branch):
        return list(self.files), self.head

    async def read_canonical_artifact(self, *, repo_id, commit_sha, path):
        return self.files[path].encode()

    async def commit_project_changes(
        self, *, repo_id, branch, expected_head_sha, request_id, message, changes
    ):
        assert expected_head_sha == self.head
        for change in changes:
            self.files[change.path] = change.content
        self.head = f"{len(self.commits) + 1:040d}"
        self.commits.append(message)
        return self.head, tuple(change.path for change in changes)


async def test_done_appends_the_log_line(publication_db):
    db = publication_db
    paloma = await project(db, EGE)
    storage = Storage({"log.md": "# Paloma log\n\n## 2026-12-01\n\n- (Emre) earlier\n"})
    work = service(db, storage)
    item = (await work.add(paloma, EGE, via="mcp", title="Ship the FAQ page"))["item"]
    done = await work.update(
        item["id"], EGE, via="mcp", state="done", result="live", result_url="https://p.test/faq"
    )
    assert done["log"] == "written"
    log = storage.files["log.md"]
    assert log.endswith("- (Ege's agent) Ship the FAQ page: live. https://p.test/faq\n")
    assert "## 2026-12-01\n\n- (Emre) earlier\n\n## " in log
    assert storage.commits == [f"Log work #{item['number']} done"]
    # A project without a log.md keeps its files as they are.
    bare = Storage({"company.md": "x"})
    other = await project(db, EGE, name="Bare")
    added = await service(db, bare).add(
        other, EGE, via="web", title="Done already", state="done", result="ok"
    )
    assert added["log"] == "no log.md" and bare.commits == []


async def test_only_a_note_is_still_an_event(publication_db):
    db = publication_db
    paloma = await project(db, EGE)
    work = service(db)
    item = (await work.add(paloma, EGE, via="web", title="T"))["item"]
    noted = await work.update(item["id"], EGE, via="mcp", note="Asked Selin", title=UNCHANGED)
    assert noted["item"]["version"] == 2
    events = await db.pool.fetch("SELECT kind, changes FROM work_events ORDER BY id")
    assert [(e["kind"], json.loads(e["changes"])) for e in events][-1] == ("note", {})


def http(db, user):
    from types import SimpleNamespace

    import httpx
    from fastapi import FastAPI

    from tin_lite.auth import AuthContext, require_user
    from tin_lite.work_api import router

    app = FastAPI()
    app.include_router(router)
    app.state.runtime = SimpleNamespace(database=db, storage=None)
    app.state.settings = SimpleNamespace(work_team_project_id=_teams[id(db)])
    app.state.auth = Profiles()
    app.dependency_overrides[require_user] = lambda: AuthContext(
        clerk_user_id=user,
        token_type="session_token",  # noqa: S106
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://tin.test")


async def test_the_page_routes_keep_to_the_items_project(publication_db):
    db = publication_db
    paloma = await project(db, EGE, EMRE)
    other = await project(db, EGE, name="Other")
    async with http(db, EGE) as client:
        added = await client.post(
            f"/api/projects/{paloma}/work", json={"title": "Page item", "assignee": EMRE}
        )
        assert added.status_code == 201
        item = added.json()["item"]
        assert item["assignee"]["name"] == "Emre Sarbak"
        # The same item under another project's path is not found.
        wrong = await client.patch(
            f"/api/projects/{other}/work/{item['id']}", json={"state": "doing"}
        )
        assert wrong.status_code == 404
        done = await client.patch(
            f"/api/projects/{paloma}/work/{item['id']}",
            json={"state": "done", "result": "ok", "expected_version": 1},
        )
        assert done.status_code == 200 and done.json()["item"]["state"] == "done"
        stale = await client.patch(
            f"/api/projects/{paloma}/work/{item['id']}",
            json={"title": "x", "expected_version": 1},
        )
        assert stale.status_code == 409
        board = (await client.get("/api/work")).json()
        assert [i["title"] for i in board["items"]] == ["Page item"]
        history = await client.get(f"/api/projects/{paloma}/work/{item['id']}/history")
        assert [e["kind"] for e in history.json()] == ["created", "changed"]
    async with http(db, OUTSIDER) as client:
        assert (await client.get("/api/work")).status_code == 403
        refused = await client.patch(
            f"/api/projects/{paloma}/work/{item['id']}", json={"state": "doing"}
        )
        assert refused.status_code == 403
