"""Work's hub: tracker files from the team project, circles set on the pages, streams and tasks."""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_procedure_publication import publication_db as publication_db
from test_work import ALP, CLIENT, EGE, EMRE, OUTSIDER, Profiles, team

from tin_lite import work as work_module
from tin_lite import work_hub, work_log
from tin_lite import work_tracker as tracker_module
from tin_lite.work import WorkError
from tin_lite.work_hub import Hub, HubError
from tin_lite.work_tracker import (
    apply_marks,
    each_circle,
    file_status,
    has_export_file,
    page_items,
    summary,
)

TRACKER = {
    "title": "AEO/SEO",
    "updated": "2026-12-05",
    "groups": [
        {"name": "Setup", "pages": ["audit"]},
        {"name": "Weeks", "pages": ["week-1"]},
        {"name": "Run", "pages": ["outreach"]},
    ],
    "pages": [
        {
            "id": "audit",
            "title": "Audit",
            "status": "yellow",
            "blocks": [
                {
                    "type": "table",
                    "columns": [{"label": "Fix"}, {"label": "Prepared", "kind": "status"}],
                    "rows": [
                        {"cells": ["Titles", {"status": "green"}]},
                        {"cells": ["Schema", {"status": "none"}]},
                    ],
                },
                {"type": "group", "title": "Launch", "status": "none", "items": []},
            ],
        },
        {"id": "week-1", "title": "Week 1", "status": "green", "blocks": []},
        {
            "id": "outreach",
            "title": "Outreach",
            "status": "none",
            "blocks": [
                {
                    "type": "list",
                    "exportFile": "targets",
                    "columns": [{"label": "Name"}],
                    "rows": [{"key": "ada", "cells": ["Ada"]}, {"key": "bo", "cells": ["Bo"]}],
                },
                {
                    "type": "process",
                    "stages": ["Asked", "Replied"],
                    "columns": [{"label": "Name"}],
                    "rows": [{"key": "ada", "cells": ["Ada"], "stages": [{"status": "green"}]}],
                },
            ],
        },
    ],
}


def marks(**pairs):
    return {
        f"aeo-seo|{key.replace('__', ':')}": {"v": v, "at": at}
        for at, (key, v) in enumerate(pairs.items(), 1)
    }


def test_circle_keys_follow_the_hub():
    keys = []
    each_circle(copy.deepcopy(TRACKER), lambda key, *_: keys.append(key))
    assert keys == [
        "r:audit:titles",
        "r:audit:schema",
        "s:outreach:ada:asked",
        "s:outreach:ada:replied",
    ]


def test_marks_win_over_the_file_and_rows_roll_up_the_page():
    t = apply_marks(copy.deepcopy(TRACKER), "aeo-seo", {})
    assert t["pages"][0]["status"] == "yellow"
    # A row set after the page's own circle: the page shows its rows' rollup.
    t = apply_marks(
        copy.deepcopy(TRACKER),
        "aeo-seo",
        {
            "aeo-seo|audit": {"v": "none", "at": 1},
            "aeo-seo|r:audit:schema": {"v": "green", "at": 2},
            "aeo-seo|audit:launch": {"v": "green", "at": 3},
        },
    )
    assert t["pages"][0]["status"] == "green"
    assert t["pages"][0]["blocks"][0]["rows"][1]["cells"][1]["status"] == "green"
    # The page's own circle set last wins.
    t = apply_marks(
        copy.deepcopy(TRACKER),
        "aeo-seo",
        {"aeo-seo|r:audit:schema": {"v": "green", "at": 1}, "aeo-seo|audit": {"v": "red", "at": 2}},
    )
    assert t["pages"][0]["status"] == "red"
    crossed = apply_marks(
        copy.deepcopy(TRACKER), "aeo-seo", {"aeo-seo|x:ada": {"v": "closed", "at": 1}}
    )
    assert crossed["pages"][2]["blocks"][0]["rows"][0]["crossed"] is True


def test_summary_skips_weeks_and_file_status_reads_the_file():
    shape = summary(apply_marks(copy.deepcopy(TRACKER), "aeo-seo", {}))
    assert [g["name"] for g in shape["groups"]] == ["Setup", "Run"]
    assert shape["groups"][0]["rows"][0] == {
        "key": "audit",
        "page": "audit",
        "title": "Audit",
        "status": "yellow",
        "tip": "",
    }
    assert file_status(TRACKER, "r:audit:titles") == "green"
    assert file_status(TRACKER, "audit:launch") == "none"
    assert file_status(TRACKER, "x:ada") == "none"
    assert file_status(TRACKER, "audit") == "yellow"
    assert file_status(TRACKER, "r:audit:nothing") is None
    assert has_export_file(TRACKER, "targets") and not has_export_file(TRACKER, "other")
    assert tracker_module.slug("  AEO / SEO!! ") == "aeo-seo"


def test_page_items_list_every_circle_in_page_order():
    tracker = copy.deepcopy(TRACKER)
    tracker["pages"].append(
        {
            "id": "decisions",
            "title": "Key decisions",
            "status": "none",
            "blocks": [
                {
                    "type": "group",
                    "title": "Ideal customer profile",
                    "status": "green",
                    "items": [
                        {
                            "type": "table",
                            "columns": [{"label": "Item"}, {"label": "Done", "kind": "status"}],
                            "rows": [
                                {"cells": ["Founders", {"status": "yellow", "tip": "Ask Ada"}]}
                            ],
                        }
                    ],
                },
                {
                    "type": "tree",
                    "branches": [
                        {"title": "Proof", "items": [{"text": "Case study", "status": "red"}]}
                    ],
                },
            ],
        }
    )
    items = page_items(apply_marks(tracker, "aeo-seo", marks(r__audit__schema="green")))
    assert items["audit"] == [
        {"key": "r:audit:titles", "text": "Titles", "status": "green"},
        {"key": "r:audit:schema", "text": "Schema", "status": "green"},
        {"key": "audit:launch", "text": "Launch", "status": "none"},
    ]
    assert items["outreach"] == [
        {"key": "s:outreach:ada:asked", "text": "Ada: Asked", "status": "green"},
        {"key": "s:outreach:ada:replied", "text": "Ada: Replied", "status": "none"},
    ]
    assert items["decisions"] == [
        {
            "key": "decisions:ideal-customer-profile",
            "text": "Ideal customer profile",
            "status": "green",
        },
        {"key": "r:decisions:founders", "text": "Founders", "status": "yellow", "tip": "Ask Ada"},
        {"key": "i:decisions:proof:case-study", "text": "Case study", "status": "red"},
    ]
    assert items["week-1"] == []
    for page in items.values():
        for item in page:
            assert file_status(tracker, item["key"]) is not None


class Storage:
    def __init__(self, files):
        self.files = dict(files)
        self.head = "c" * 40

    async def list_canonical_files(self, *, repo_id, branch):
        return list(self.files), self.head

    async def read_canonical_artifact(self, *, repo_id, commit_sha, path):
        body = self.files[path]
        return body if isinstance(body, bytes) else body.encode()


@pytest.fixture(autouse=True)
def _fresh():
    work_hub._snapshots.clear()
    work_module._names.clear()


async def setup(db):
    tin = await team(db)
    acme = await db.create_project(name="Acme", state_repo_id="p/" + uuid4().hex)
    for member in (EGE, EMRE, CLIENT):
        await db.grant_project_membership(project_id=acme.id, clerk_user_id=member)
    await db.pool.execute(
        """INSERT INTO work_clients (project_id, slug, name, logo, position)
           VALUES ($1, 'acme', 'Acme', 'acme.svg', 1), ($2, 'tin', 'Tin', NULL, 0)""",
        acme.id,
        tin,
    )
    await db.pool.execute(
        """INSERT INTO work_streams (project_id, stream, name, assignee_clerk_user_id, position)
           VALUES ($1, 'aeo-seo', 'AEO/SEO', $2, 0), ($1, 'onboarding', 'Onboarding', NULL, 1)""",
        acme.id,
        EMRE,
    )
    template = {**copy.deepcopy(TRACKER), "title": "Onboarding"}
    storage = Storage(
        {
            "client-work/acme/aeo-seo.json": json.dumps(TRACKER),
            "client-work/templates/aeo-seo.json": json.dumps(TRACKER),
            "client-work/templates/onboarding.json": json.dumps(template),
            "client-work/acme/weekly.json": json.dumps(
                {"weeks": [{"id": "2026-11-30", "title": "Week of 30 Nov"}, {"id": "2026-12-07"}]}
            ),
            "client-work/acme/exports/targets.csv": "name\nAda\n",
            "client-work/acme/exports/secret.csv": "nope",
            "client-work/logos/acme.svg": "<svg/>",
            "log.md": "# log\n",
        }
    )
    return tin, acme.id, Hub(db, storage, Profiles(), team_project_id=tin)


async def test_the_overview_shows_system_clients_streams_and_tasks(publication_db):
    db = publication_db
    tin, acme, hub = await setup(db)
    await hub.work.add(acme, EGE, via="mcp", title="Send the report", meeting_on="2026-12-04")
    await hub.work.add(tin, EMRE, via="mcp", title="Team chore")
    view = await hub.overview(EGE)
    assert [p["name"] for p in view["people"]] == [
        "Alp Atamer",
        "Ege Demir",
        "Ege Ozgirin",
        "Emre Sarbak",
    ]
    assert view["me"] == EGE
    assert [t["text"] for t in view["system"]["commitments"]] == ["Team chore"]
    assert [t["id"] for t in view["templates"]] == ["aeo-seo", "onboarding"]
    assert view["templates"][1]["name"] == "Onboarding"
    tin_view, acme_view = view["clients"]
    assert tin_view["own"] and tin_view["commitments"] == []
    assert [s["stream"] for s in acme_view["items"]] == ["aeo-seo", "onboarding"]
    aeo = acme_view["items"][0]
    assert aeo["owner"]["name"] == "Emre Sarbak" and aeo["state"] == "yellow"
    assert [r["title"] for g in aeo["groups"] for r in g["rows"]] == ["Audit", "Outreach"]
    # The onboarding stream has no file of its own: it reads the template.
    assert acme_view["items"][1]["ready"] and acme_view["items"][1]["owner"] is None
    task = acme_view["commitments"][0]
    assert task["text"] == "Send the report" and task["meeting"] == "2026-12-04"
    assert task["added"] is False and task["status"] == "none"
    # Owners are Tin team members only, never the client's people.
    assert [p["name"] for p in acme_view["assignable"]] == ["Ege Demir", "Emre Sarbak"]
    assert CLIENT not in json.dumps(view)
    assert [w["id"] for w in acme_view["weeks"]] == ["2026-12-07", "2026-11-30"]


async def test_a_client_overview_and_its_tracker(publication_db):
    db = publication_db
    _, acme, hub = await setup(db)
    one = await hub.overview(EGE, "acme")
    assert [c["id"] for c in one["clients"]] == ["acme"]
    assert one["clients"][0]["commitments"] == []
    assert [s["id"] for s in one["streams"]] == ["aeo-seo", "onboarding", "weekly"]
    await hub.set_status(EGE, "acme", "aeo-seo", "r:audit:schema", "green")
    await hub.set_status(EGE, "acme", "aeo-seo", "audit:launch", "green")
    tracked = await hub.tracker(EGE, "acme", "aeo-seo")
    audit = tracked["tracker"]["pages"][0]
    assert audit["status"] == "green" and tracked["client"]["logo"] is True
    assert audit["blocks"][0]["rows"][1]["sk"] == "r:audit:schema"
    # The overview follows: every step of Setup is done.
    again = await hub.overview(EGE, "acme")
    assert again["clients"][0]["items"][0]["groups"][0]["rows"][0]["status"] == "green"
    weekly = await hub.tracker(EGE, "acme", "weekly")
    assert [w["id"] for w in weekly["weekly"]["weeks"]] == ["2026-12-07", "2026-11-30"]
    template = await hub.tracker(EGE, "templates", "onboarding")
    assert template["tracker"]["title"] == "Onboarding" and template["client"]["id"] == "templates"
    for missing in (("acme", "nothing"), ("nobody", "aeo-seo")):
        with pytest.raises(HubError) as gone:
            await hub.tracker(EGE, *missing)
        assert gone.value.status == 404


async def test_a_stream_closes_and_comes_back(publication_db):
    db = publication_db
    _, acme, hub = await setup(db)
    await hub.set_status(EGE, "acme", "aeo-seo", "_state", "closed")
    view = await hub.overview(EGE)
    assert view["clients"][1]["items"][0]["state"] == "closed"
    assert [s["stream"] for s in (await hub.overview(EGE, "acme"))["clients"][0]["items"]] == [
        "onboarding"
    ]
    # Adding it again brings it back, not started.
    await hub.add_stream(EGE, "acme", "aeo-seo")
    assert (await hub.overview(EGE))["clients"][1]["items"][0]["state"] == "none"
    with pytest.raises(HubError):
        await hub.add_stream(EGE, "acme", "not-a-template")
    await hub.set_owner(EGE, "acme", "aeo-seo", ALP)
    assert (await hub.overview(EGE))["clients"][1]["items"][0]["owner"]["name"] == "Alp Atamer"
    with pytest.raises(HubError):
        await hub.set_owner(EGE, "acme", "aeo-seo", CLIENT)


async def test_tasks_from_the_page(publication_db):
    db = publication_db
    tin, acme, hub = await setup(db)
    added = await hub.save_task(EGE, "acme", key=None, text="Ask for logos", tip="SVG please")
    task = (await hub.overview(EGE))["clients"][1]["commitments"][0]
    assert task["key"] == added["key"] and task["owner"]["name"] == "Ege Demir"
    assert task["added"] is True and task["tip"] == "SVG please"
    await hub.save_task(EGE, "acme", key=added["key"], text="Ask for logo files", owner="")
    await hub.set_status(EGE, "acme", "_commitments", added["key"], "green")
    task = (await hub.overview(EGE))["clients"][1]["commitments"][0]
    assert task["text"] == "Ask for logo files" and task["owner"] is None
    assert task["status"] == "green"
    # A task of one client isn't reachable through another.
    system = await hub.save_task(EGE, "system", key=None, text="Team task")
    with pytest.raises(HubError):
        await hub.set_status(EGE, "acme", "_commitments", system["key"], "green")
    assert (await hub.overview(EGE))["system"]["commitments"][0]["text"] == "Team task"
    with pytest.raises(HubError):
        await hub.save_task(EGE, "acme", key=None, text="x", owner=CLIENT)


async def test_exports_and_logos_are_only_what_the_pages_name(publication_db):
    db = publication_db
    _, _, hub = await setup(db)
    assert await hub.export(EGE, "acme", "aeo-seo", "targets") == "name\nAda\n"
    with pytest.raises(HubError):
        await hub.export(EGE, "acme", "aeo-seo", "secret")
    body, kind = await hub.logo(EGE, "acme")
    assert body == b"<svg/>" and kind == "image/svg+xml"
    with pytest.raises(HubError):
        await hub.logo(EGE, "tin")


async def test_only_the_tin_team_reaches_the_hub(publication_db):
    db = publication_db
    _, _, hub = await setup(db)
    for viewer in (CLIENT, OUTSIDER):
        with pytest.raises(WorkError) as refused:
            await hub.overview(viewer)
        assert refused.value.status == 403
        with pytest.raises(WorkError):
            await hub.set_status(viewer, "acme", "aeo-seo", "audit", "green")
    # A team member who isn't in the client's project doesn't see it.
    view = await hub.overview(ALP)
    assert [c["id"] for c in view["clients"]] == ["tin"]
    with pytest.raises(HubError) as hidden:
        await hub.tracker(ALP, "acme", "aeo-seo")
    assert hidden.value.status == 404


async def test_agents_list_streams_and_set_known_steps(publication_db):
    db = publication_db
    _, acme, hub = await setup(db)
    listed = await hub.streams_for(EGE, acme)
    assert listed["client"] == "acme"
    steps = listed["streams"][0]["steps"]
    assert steps[0] == {
        "key": "audit",
        "title": "Audit",
        "status": "yellow",
        "items": [
            {"key": "r:audit:titles", "text": "Titles", "status": "green"},
            {"key": "r:audit:schema", "text": "Schema", "status": "none"},
            {"key": "audit:launch", "text": "Launch", "status": "none"},
        ],
    }
    assert steps[1]["group"] == "Run"
    assert [i["key"] for i in steps[1]["items"]] == [
        "s:outreach:ada:asked",
        "s:outreach:ada:replied",
    ]
    assert await hub.set_status(EGE, "acme", "aeo-seo", "r:audit:schema", "green", via="mcp")
    listed = await hub.streams_for(EGE, acme)
    audit = listed["streams"][0]["steps"][0]
    schema = audit["items"][1]
    assert schema["status"] == "green" and schema["changed_at"]
    assert "changed_at" not in audit["items"][0]
    assert audit["changed_at"] == schema["changed_at"]
    assert "changed_at" not in listed["streams"][0]["steps"][1]
    assert await hub.file_status("acme", "aeo-seo", "audit") == "yellow"
    assert await hub.file_status("acme", "aeo-seo", "made-up") is None


async def test_agents_change_a_streams_owner(publication_db):
    db = publication_db
    _, acme, hub = await setup(db)

    async def owner():
        return (await hub.streams_for(EGE, acme))["streams"][0]["owner"]

    # By full name, initials or first name; a team member outside the client's project counts.
    assert await hub.set_owner_for(EGE, acme, "aeo-seo", "Alp Atamer") == {
        "stream": "aeo-seo",
        "owner": "Alp Atamer",
    }
    assert await owner() == "Alp Atamer"
    assert (await hub.set_owner_for(EGE, acme, "aeo-seo", "es"))["owner"] == "Emre Sarbak"
    assert (await hub.set_owner_for(EGE, acme, "aeo-seo", "me"))["owner"] == "Ege Demir"
    # "none" clears it.
    assert (await hub.set_owner_for(EGE, acme, "aeo-seo", "none"))["owner"] is None
    assert await owner() is None
    # Unknown, ambiguous and client people are refused, and nothing changes.
    for name in ("Nobody Here", "Ege", CLIENT):
        with pytest.raises(HubError) as refused:
            await hub.set_owner_for(EGE, acme, "aeo-seo", name)
        assert refused.value.status == 422
    assert await owner() is None
    with pytest.raises(HubError) as missing:
        await hub.set_owner_for(EGE, acme, "made-up", "Alp")
    assert missing.value.status == 404 and "list_work_streams" in missing.value.message
    # Only the Tin team, and only members of the client's project.
    for viewer, status in ((CLIENT, 403), (OUTSIDER, 403), (ALP, 404)):
        with pytest.raises(WorkError) as refused:
            await hub.set_owner_for(viewer, acme, "aeo-seo", "Alp")
        assert refused.value.status == status
    assert await owner() is None


def http(db, user, hub):
    import httpx
    from fastapi import FastAPI

    from tin_lite.auth import AuthContext, require_user
    from tin_lite.work_api import router

    app = FastAPI()
    app.include_router(router)
    app.state.runtime = SimpleNamespace(database=db, storage=hub.storage)
    app.state.settings = SimpleNamespace(work_team_project_id=hub.team_project_id)
    app.state.auth = Profiles()
    app.dependency_overrides[require_user] = lambda: AuthContext(
        clerk_user_id=user,
        token_type="session_token",  # noqa: S106
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://tin.test")


async def test_the_hub_routes(publication_db):
    db = publication_db
    _, _, hub = await setup(db)
    async with http(db, EGE, hub) as client:
        overview = await client.get("/api/work/hub")
        assert overview.status_code == 200 and overview.json()["system"]["id"] == "system"
        tracked = await client.get("/api/work/hub", params={"client": "acme", "stream": "aeo-seo"})
        assert tracked.json()["tracker"]["title"] == "AEO/SEO"
        csv = await client.get(
            "/api/work/hub", params={"client": "acme", "stream": "aeo-seo", "export": "targets"}
        )
        assert csv.text == "name\nAda\n" and csv.headers["content-type"].startswith("text/csv")
        saved = await client.post(
            "/api/work/hub",
            json={
                "op": "status",
                "client": "acme",
                "stream": "aeo-seo",
                "key": "audit",
                "status": "red",
            },
        )
        assert saved.json() == {"ok": True}
        bad = await client.post(
            "/api/work/hub",
            json={
                "op": "status",
                "client": "acme",
                "stream": "aeo-seo",
                "key": "a b",
                "status": "red",
            },
        )
        assert bad.status_code == 422
        logo = await client.get("/api/work/logos/acme")
        assert logo.headers["content-type"] == "image/svg+xml"
        assert "sandbox" in logo.headers["content-security-policy"]
    async with http(db, OUTSIDER, hub) as client:
        assert (await client.get("/api/work/hub")).status_code == 403


async def test_a_step_turned_green_writes_its_log_line_once(publication_db):
    db = publication_db
    _, acme, hub = await setup(db)
    green = await hub.set_status(EGE, "acme", "aeo-seo", "r:audit:schema", "green", via="mcp")
    assert green["log"].startswith(("written", "saved"))
    # Green again, or back and forth the same day, keeps one line; other colours write none.
    await hub.set_status(EGE, "acme", "aeo-seo", "r:audit:schema", "green", via="mcp")
    await hub.set_status(EGE, "acme", "aeo-seo", "r:audit:schema", "yellow", via="mcp")
    again = await hub.set_status(EGE, "acme", "aeo-seo", "r:audit:schema", "green", via="mcp")
    assert "log" in again
    await hub.set_status(EGE, "acme", "aeo-seo", "audit:launch", "yellow")
    # A circle the file already shows green isn't news.
    assert (await hub.set_status(EGE, "acme", "aeo-seo", "r:audit:titles", "green"))["log"] == (
        "already done"
    )
    await hub.set_status(EGE, "acme", "aeo-seo", "_state", "green")
    text = await work_log.log_text(db, acme)
    assert text.count("AEO/SEO, Audit: Schema done") == 1
    assert "- (Ege's agent) AEO/SEO, Audit: Schema done\n" in text
    assert "- (Ege) AEO/SEO done\n" in text
    assert "Launch" not in text and "Titles" not in text
