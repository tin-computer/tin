"""Handing leads over to HubSpot: who is matched, what is added once, and what is left alone."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_connection_collection import collection_db as collection_db
from test_crm_sync import USER, _project

from tin_lite import crm_report
from tin_lite import hubspot_handover as handover
from tin_lite import hubspot_handover_activities as activities
from tin_lite import people_records as records
from tin_lite.hubspot_connection import HubSpotWriteRefused
from tin_lite.integrations import IntegrationUpstreamError
from tin_lite.workflow_inputs import WorkflowInputError

RULES = """
crm: hubspot
owners:
  default: sam@client.example
  linkedin:
    Alex Doe: alex@client.example
"""
LINK = "https://app.example/leads?project=p&person={}"


class FakeHubSpot:
    """Contacts, notes and tasks in memory; search returns every contact, as a loose one may."""

    def __init__(self, contacts=None, refuse=None, fail_on=None):
        self.contacts = dict(contacts or {})
        self.notes, self.tasks = {}, {}
        self.refuse, self.fail_on = refuse, fail_on
        self.complete = True

    async def owners(self):
        return {"sam@client.example": "1", "alex@client.example": "2"}

    async def search_contacts(self, groups, properties):
        self.groups = groups
        return [{"id": k, "properties": v} for k, v in self.contacts.items()], self.complete

    async def activity_bodies(self, contact):
        return (
            [n["hs_note_body"] for n in self.notes.get(contact, [])],
            [t["hs_task_body"] for t in self.tasks.get(contact, [])],
        )

    async def create_contact(self, properties):
        if self.refuse and self.refuse == properties.get("firstname"):
            raise HubSpotWriteRefused("no")
        key = str(100 + len(self.contacts))
        self.contacts[key] = properties
        return key

    async def add_note(self, contact, properties):
        self.notes.setdefault(contact, []).append(properties)

    async def add_task(self, contact, properties):
        if self.fail_on == "task":
            self.fail_on = None
            raise IntegrationUpstreamError("HubSpot could not be reached")
        self.tasks.setdefault(contact, []).append(properties)


def _lead(name="Ada Lovelace", slug="ada", **kw):
    base = {
        "id": uuid4(),
        "name": name,
        "position": "CFO",
        "company": "Engines",
        "profile_url": f"https://www.linkedin.com/in/{slug}" if slug else "",
        "email": "",
        "fit": 85,
        "fit_reason": "Runs finance <b>alone</b>",
        "campaign": None,
        "sender": None,
        "connected": [],
        "last": None,
        "visits": 0,
    }
    return {**base, **kw}


async def _run(client, leads, *, send=True, rules=RULES, threads=None):
    done = []

    async def mark(lead_id):
        done.append(lead_id)

    rows = await handover.hand_over(
        client,
        handover.load_rules(rules),
        [(x, (threads or {}).get(x["id"], []), LINK.format(x["id"])) for x in leads],
        accounts={"user_alex": "Alex  Doe"},
        send=send,
        done=mark,
    )
    return rows, done


def test_rules_read_owners_and_refuse_bad_files():
    rules = handover.load_rules(RULES)
    assert rules.default_owner == "sam@client.example"
    assert rules.by_linkedin == {"alex doe": "alex@client.example"}
    for text in (
        ":\n- [",
        "- 1",
        "crm: attio\nowners: {default: a@b.co}",
        "crm: hubspot",
        "crm: hubspot\nowners: {default: Sam}",
        "crm: hubspot\nowners: {default: a@b.co, linkedin: [x]}",
        "crm: hubspot\nowners: {default: a@b.co}\nlinkedin_property: 'Bad Name'",
    ):
        with pytest.raises(WorkflowInputError):
            handover.load_rules(text)


def test_the_linkedin_a_lead_came_through_decides_the_owner():
    rules = handover.load_rules(RULES)
    accounts = {"user_alex": "Alex Doe", "user_sam": "Sam"}

    def owner(**kw):
        return handover.owner_of(_lead(**kw), rules, accounts).split("@")[0]

    assert owner(sender="user_alex") == "alex"
    assert owner(sender="user_sam", last={"member": "user_alex"}) == "sam"
    assert owner(last={"member": "user_alex"}) == "alex"
    assert owner(connected=["user_alex"]) == "alex"
    assert owner(connected=["user_alex", "user_sam"]) == "sam"
    # A website visitor: nobody's LinkedIn.
    assert owner(last={"member": None}, visits=3) == "sam"


async def test_a_teammate_whose_linkedin_has_no_name_is_named_by_id():
    by_id = RULES.replace("Alex Doe", "user_Alex")
    rules = handover.load_rules(by_id)
    accounts = {"user_Alex": "", "user_Sam": ""}
    assert handover.owner_of(_lead(sender="user_Alex"), rules, accounts) == "alex@client.example"
    assert handover.owner_of(_lead(sender="user_Sam"), rules, accounts) == "sam@client.example"
    handover.check_accounts(rules, {})


async def test_a_linkedin_nobody_connected_stops_the_run_before_any_write():
    client = FakeHubSpot()
    with pytest.raises(WorkflowInputError, match="alex d"):
        await _run(client, [_lead()], rules=RULES.replace("Alex Doe", "Alex D"))
    assert client.contacts == {}


async def test_a_new_lead_gets_a_contact_a_note_and_a_task():
    lead = _lead(sender="user_alex")
    thread = [
        {
            "direction": "inbound",
            "body": "Call me <script>",
            "created_at": datetime(2026, 12, 17, tzinfo=UTC),
        }
    ]
    client = FakeHubSpot()
    rows, done = await _run(client, [lead], threads={lead["id"]: thread})
    assert done == [lead["id"]] and rows[0]["outcome"] == "new"
    assert client.contacts["100"] == {
        "firstname": "Ada",
        "lastname": "Lovelace",
        "jobtitle": "CFO",
        "company": "Engines",
        "hs_linkedin_url": "https://www.linkedin.com/in/ada",
        "hubspot_owner_id": "2",
    }
    note, task = client.notes["100"][0], client.tasks["100"][0]
    assert "Why a good fit (85/100):</strong> Runs finance &lt;b&gt;alone" in note["hs_note_body"]
    assert "Them (17 Dec): Call me &lt;script&gt;" in note["hs_note_body"]
    assert task["hs_task_subject"] == "Reply to Ada Lovelace on LinkedIn"
    assert note["hubspot_owner_id"] == task["hubspot_owner_id"] == "2"
    assert task["hs_timestamp"] > note["hs_timestamp"]


async def test_someone_already_there_keeps_their_contact_unchanged():
    by_link = {
        "firstname": "A",
        "lastname": "L",
        "hs_linkedin_url": "http://linkedin.com/in/ADA/?x=1",
    }
    by_mail = {"firstname": "B", "lastname": "B", "email": "Bo@x.co"}
    client = FakeHubSpot({"5": dict(by_link), "6": dict(by_mail)})
    leads = [_lead(), _lead("Bo Bee", "bo", email="bo@x.co")]
    rows, done = await _run(client, leads)
    assert [(r["outcome"], r["contacts"]) for r in rows] == [("existing", "5"), ("existing", "6")]
    assert client.contacts == {"5": by_link, "6": by_mail}
    assert len(done) == 2 and set(client.notes) == set(client.tasks) == {"5", "6"}


async def test_a_namesake_is_left_for_a_person_until_settled():
    namesake = {"firstname": "ada", "lastname": "M. Lovelace"}
    lead = _lead()
    client = FakeHubSpot({"5": namesake})
    rows, done = await _run(client, [lead])
    assert rows[0]["outcome"] == "unsure" and rows[0]["contacts"] == "5"
    assert not done and not client.notes and len(client.contacts) == 1
    settled = RULES + f"different_people: [{lead['id']}]\n"
    rows, done = await _run(client, [lead], rules=settled)
    assert rows[0]["outcome"] == "new" and done == [lead["id"]]


async def test_a_namesake_with_another_profile_is_someone_else():
    other = {
        "firstname": "Ada",
        "lastname": "Lovelace",
        "hs_linkedin_url": "https://linkedin.com/in/other-ada",
    }
    rows, _ = await _run(FakeHubSpot({"5": other}), [_lead()])
    assert rows[0]["outcome"] == "new"


async def test_two_contacts_for_one_profile_or_too_many_results_are_left_alone():
    twin = {"hs_linkedin_url": "https://linkedin.com/in/ada"}
    rows, done = await _run(FakeHubSpot({"5": twin, "6": twin}), [_lead()])
    assert rows[0]["outcome"] == "unsure" and not done
    crowded = FakeHubSpot()
    crowded.complete = False
    rows, done = await _run(crowded, [_lead()])
    assert rows[0]["outcome"] == "unsure" and not done


async def test_a_preview_writes_nothing():
    client = FakeHubSpot()
    rows, done = await _run(client, [_lead()], send=False)
    assert rows[0]["outcome"] == "new" and not done
    assert not client.contacts and not client.notes and not client.tasks


async def test_a_run_that_stopped_halfway_adds_only_what_is_missing():
    client, lead = FakeHubSpot(fail_on="task"), _lead()
    with pytest.raises(IntegrationUpstreamError):
        await _run(client, [lead])
    assert len(client.notes["100"]) == 1 and not client.tasks
    _, done = await _run(client, [lead])
    assert done == [lead["id"]]
    assert len(client.contacts) == len(client.notes["100"]) == len(client.tasks["100"]) == 1


async def test_a_refused_lead_stays_open_and_the_rest_go_on():
    ada, bo = _lead(), _lead("Bo Bee", "bo")
    rows, done = await _run(FakeHubSpot(refuse="Ada"), [ada, bo])
    assert [r["outcome"] for r in rows] == ["refused", "new"] and done == [bo["id"]]


async def test_an_owner_who_is_not_in_hubspot_stops_the_run_before_any_write():
    client = FakeHubSpot()
    with pytest.raises(WorkflowInputError, match="nobody@client.example"):
        await _run(client, [_lead()], rules=RULES.replace("sam@", "nobody@"))
    assert not client.contacts


async def test_the_report_links_leads_and_names_nobody():
    client = FakeHubSpot({"5": {"firstname": "Ada", "lastname": "Lovelace"}})
    rows, _ = await _run(client, [_lead(), _lead("Bo Bee", "bo")], send=False)
    counts = handover.counts_of(rows, send=False)
    text = handover.report(
        counts, rows, run_id=uuid4(), portal="123", at="2026-12-28T16:00:00+00:00"
    )
    assert "Preview: 1 lead is ready for HubSpot, 1 to check first." in text
    assert "Nothing was written to HubSpot." in text
    assert "https://app.hubspot.com/contacts/123/record/0-1/5" in text
    assert "Ada" not in text and "Bo" not in text


def test_a_long_report_fits_and_lists_what_needs_a_person_first():
    row = {
        "link": LINK.format(uuid4()),
        "owner": "someone.with.a.long.name@client.example",
        "step": "Follow up with them: no reply on LinkedIn yet",
        "contacts": "123456789012",
        "outcome": "new",
    }
    rows = [row] * 999 + [{**row, "outcome": "unsure"}]
    counts = handover.counts_of(rows, send=False)
    text = handover.report(counts, rows, run_id=uuid4(), portal="1", at="2026-12-28T16:00")
    assert len(text.encode()) < crm_report.MAX_BYTES
    assert "more aren't listed here" in text
    assert text.index("Check who this is") < text.index("New contact")


async def _handover_run(db, project, mode):
    workflow_id = await db.pool.fetchval("SELECT id FROM workflows WHERE key = $1", handover.KEY)
    if workflow_id is None:
        workflow_id = uuid4()
        await db.pool.execute(
            """INSERT INTO workflows (id, key, title, executor, definition_repo_id,
                   definition_path, current_commit_sha, version_label, definition)
               VALUES ($1, $2, 'HubSpot', $2, 'registry/workflows', 'h.json', $3, '1', '{}')""",
            workflow_id,
            handover.KEY,
            "a" * 40,
        )
    run, _ = await db.create_run(
        project_id=project.id,
        workflow_id=workflow_id,
        input_payload={"project_id": str(project.id), "mode": mode},
    )
    return run


async def test_the_activity_previews_then_sends_and_marks_the_lead(collection_db, monkeypatch):
    db = collection_db
    project = await _project(db)
    async with db.pool.acquire() as conn:
        await records.ensure_fields(conn, project.id)
        found = await records.add_person(
            conn, project.id, USER, {"linkedin_url": "https://linkedin.com/in/ada", "name": "Ada L"}
        )
        await conn.execute(
            """INSERT INTO record_values (record_id, project_id, field, value_number, reason,
                   set_by_kind, set_by)
               SELECT $1, $2, f, 90, 'Good', 'run', 'test'
               FROM unnest(ARRAY['fit_score', 'intent_score']) f""",
            found["id"],
            project.id,
        )
    client = FakeHubSpot()

    async def value(result):
        return result

    hubspot = SimpleNamespace(
        connection=lambda _: value(SimpleNamespace(external_account_id="123")),
        client=lambda _: value(client),
    )
    integrations = SimpleNamespace(hubspot=hubspot, _settings=SimpleNamespace())
    acts = activities.HubSpotHandoverActivities(
        database=db, storage=None, integrations=integrations
    )
    monkeypatch.setattr(activities, "dashboard_url", lambda _: "https://app.example")
    monkeypatch.setattr(
        acts, "_rules", lambda _: value(handover.load_rules(RULES.replace("Alex Doe", "user_alex")))
    )

    preview = await _handover_run(db, project, "preview")
    counts = await acts.run(str(preview.id))
    assert counts["new"] == 1 and not counts["send"] and not client.contacts

    send = await _handover_run(db, project, "send")
    counts = await acts.run(str(send.id))
    assert counts["handed"] == 1 and len(client.contacts) == 1
    # The same activity delivered again answers from its receipt.
    assert await acts.run(str(send.id)) == counts and len(client.notes["100"]) == 1
    row = await db.pool.fetchrow(
        "SELECT lead_status, status_note FROM records WHERE id = $1", found["id"]
    )
    assert tuple(row) == ("handed_over", "Added to HubSpot")

    # The report is written once, and the run finishes on its line.
    commits = []

    async def publish_artifacts(**kw):
        await kw["validate_active"]()
        commits.append(kw["documents"][handover.REPORT].decode())
        return "b" * 40

    monkeypatch.setattr(crm_report, "publish_artifacts", publish_artifacts)
    await acts.publish(str(send.id))
    assert len(commits) == 1 and "1 lead handed over to HubSpot." in commits[0]
    finished = await db.get_run(send.id)
    assert finished.status.value == "succeeded"
    assert finished.canonical_commit_sha == "b" * 40
