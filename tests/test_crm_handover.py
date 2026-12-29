"""Handing Tin's leads over to the CRM: what is written, once, and what a refusal leaves."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from test_connection_collection import collection_db as collection_db
from test_crm_sync import MAPPING, USER, _project

from tin_lite import attio_connection, crm_handover, crm_sync
from tin_lite import people_records as records
from tin_lite.workflow_inputs import WorkflowInputError


class FakeAttio:
    def __init__(self, refuse: str | None = None):
        self.calls: list[tuple] = []
        self.refuse = refuse

    async def create_person(self, values):
        if self.refuse and self.refuse in values["linkedin"][0]:
            raise attio_connection.AttioWriteRefused("no")
        self.calls.append(("person", values))
        return "new-" + values["linkedin"][0].rsplit("/", 1)[-1]

    async def add_note(self, record_id, *, title, content):
        self.calls.append(("note", record_id, title, content))

    async def put_on_list(self, list_slug, record_id):
        self.calls.append(("list", list_slug, record_id))


def _lead(slug, **kw):
    base = {
        "id": uuid4(),
        "name": "Ada Lovelace",
        "position": "Head of Talent",
        "profile_url": f"https://www.linkedin.com/in/{slug}",
        "fit": 85,
        "fit_reason": "Runs hiring at a 50-person startup",
        "campaign": "Warm intro",
        "last": None,
        "visits": 0,
    }
    return {**base, **kw}


def test_mapping_reads_the_handover_list_and_refuses_a_read_list():
    assert crm_sync.load_mapping(MAPPING).handover is None
    assert crm_sync.load_mapping(MAPPING + "handover:\n  list: tin_leads\n").handover == "tin_leads"
    for bad in ("handover: tin_leads\n", "handover:\n  list: hr_wave_1\n"):
        with pytest.raises(WorkflowInputError):
            crm_sync.load_mapping(MAPPING + bad)


def test_note_says_why_what_and_the_conversation():
    thread = [
        {
            "direction": "outbound",
            "body": "Hi Ada",
            "created_at": datetime(2026, 12, 17, tzinfo=UTC),
        },
        {"direction": "inbound", "body": "Happy to\nchat", "created_at": None},
    ]
    text = crm_handover.note(_lead("ada"), thread, link="https://app.example/leads?person=1")
    assert "**Why a good fit (85/100):** Runs hiring at a 50-person startup" in text
    assert "- Us (17 Dec): Hi Ada" in text and "- Them: Happy to chat" in text
    assert text.endswith("[Open in Tin](https://app.example/leads?person=1)")
    assert "conversation" not in crm_handover.note(_lead("ada"), [], link="x")


def test_person_values_hold_only_what_tin_knows():
    values = crm_handover.person_values(_lead("ada", position=None, headline=None))
    assert values == {
        "linkedin": ["https://www.linkedin.com/in/ada"],
        "name": [{"first_name": "Ada", "last_name": "Lovelace", "full_name": "Ada Lovelace"}],
    }


async def test_push_matches_by_linkedin_adds_once_and_keeps_going_after_a_refusal():
    plan = crm_sync.Plan()
    plan.crm_people = {
        "https://www.linkedin.com/in/ada": "p-ada",
        "https://www.linkedin.com/in/cy": "p-cy",
    }
    plan.handed = {"p-cy"}
    ada, bo, cy, dee, none = (
        _lead("ada", profile_url="linkedin.com/in/Ada?x=1"),
        _lead("bo"),
        _lead("cy"),
        _lead("dee"),
        _lead("x", profile_url=""),
    )
    client = FakeAttio(refuse="dee")
    items = [(lead, "note") for lead in (ada, bo, cy, dee, none)]
    done, refused = await crm_handover.push(client, "tin_leads", plan, items)
    assert done == [ada["id"], bo["id"], cy["id"]] and refused == 2
    # Ada was in Attio: no new person. Cy was on the list already: nothing written at all.
    assert [call[:3] for call in client.calls if call[0] != "person"] == [
        ("note", "p-ada", "Lead from Tin"),
        ("list", "tin_leads", "p-ada"),
        ("note", "new-bo", "Lead from Tin"),
        ("list", "tin_leads", "new-bo"),
    ]
    assert [call[1]["linkedin"] for call in client.calls if call[0] == "person"] == [
        ["https://www.linkedin.com/in/bo"]
    ]
    # A second run writes nothing more.
    client.calls.clear()
    await crm_handover.push(client, "tin_leads", plan, items[:3])
    assert client.calls == []


async def test_mark_hands_the_lead_over_as_the_run(collection_db):
    db = collection_db
    project = await _project(db)
    workflow_id = uuid4()
    await db.pool.execute(
        """INSERT INTO workflows (id, key, title, executor, definition_repo_id,
               definition_path, current_commit_sha, version_label, definition)
           VALUES ($1, 'people.crm_sync', 'Attio', 'people.crm_sync', 'registry/workflows',
                   'crm.json', $2, '1', '{}')""",
        workflow_id,
        "a" * 40,
    )
    run, _ = await db.create_run(project_id=project.id, workflow_id=workflow_id)
    run_id = run.id
    async with db.pool.acquire() as conn:
        await records.ensure_fields(conn, project.id)
        found = await records.add_person(
            conn, project.id, USER, {"linkedin_url": "https://linkedin.com/in/ada", "name": "Ada"}
        )
        assert await crm_handover.mark(conn, project.id, run_id, [found["id"], uuid4()]) == 1
        row = await conn.fetchrow(
            "SELECT lead_status, status_note, status_set_by_kind, status_set_by FROM records "
            "WHERE id = $1",
            found["id"],
        )
    assert tuple(row) == ("handed_over", "Added to Attio", "run", str(run_id))


def test_conversation_reads_as_the_pane_does():
    at = datetime(2026, 12, 11, tzinfo=UTC)
    later = datetime(2026, 12, 12, tzinfo=UTC)
    said = crm_handover.conversation(
        {"note": "Hi  Ada", "sent_at": at},
        [
            {"direction": "outbound", "body": "", "created_at": datetime(2026, 12, 6, tzinfo=UTC)},
            # LinkedIn repeats an accepted request's note in the thread.
            {"direction": "inbound", "body": "Hi Ada", "created_at": at},
            {"direction": "inbound", "body": "Sure", "created_at": later},
        ],
        [{"body": "Sure", "at": later}, {"body": "Following up", "at": later}],
    )
    assert [(m["direction"], m["body"]) for m in said] == [
        ("outbound", "Hi Ada"),
        ("inbound", "Sure"),
        ("outbound", "Following up"),
    ]
    assert crm_handover.conversation(None, [], []) == []


def test_the_report_counts_one_lead_as_one():
    assert crm_sync.handover_line({"handed": 1}) == "1 lead handed over to Attio."
    assert crm_sync.handover_line({"handed": 2, "refused": 1}) == (
        "2 leads handed over to Attio, 1 Attio didn't accept."
    )
    assert crm_sync.handover_line({"off": "no grant"}) == "No leads handed over: no grant."
