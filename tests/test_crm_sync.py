"""people.crm_sync's CRM-neutral part: the mapping, who is selected, and keeping People in step."""

from __future__ import annotations

from uuid import uuid4

import pytest
from test_connection_collection import USER
from test_connection_collection import collection_db as collection_db

from tin_lite import crm_sync
from tin_lite import people_records as records
from tin_lite.workflow_inputs import WorkflowInputError

MAPPING = """
crm: attio
lists:
  - list: hr_wave_1
    segment_field: segment
    universes:
      In-house TA: [In-house TA, Fractional / independent]
      Agency: [Agency]
      VCs: [VC talent]
    include:
      tier_prefix: ["01", "02", "08"]
accounts:
  - list: target_accounts
    segment_field: segment
"""


def _row(**kw):
    base = dict(
        crm_id=uuid4().hex,
        linkedin_url=None,
        email=None,
        name="Ada",
        headline="Head of Talent",
        company=None,
        company_id=None,
        segment="In-house TA",
        tier="01 Hot",
        signal=None,
    )
    return crm_sync.PersonRow(**{**base, **kw})


def test_mapping_reads_lists_and_refuses_bad_files():
    mapping = crm_sync.load_mapping(MAPPING)
    assert mapping.lists[0].universes["Fractional / independent"] == "In-house TA"
    assert mapping.lists[0].tier_prefixes == ("01", "02", "08")
    assert mapping.accounts[0].list == "target_accounts"
    for text in ("crm: hubspot\nlists: []", "crm: attio\nlists: []", ":\n- [", "- 1"):
        with pytest.raises(WorkflowInputError):
            crm_sync.load_mapping(text)
    with pytest.raises(WorkflowInputError, match="two universes"):
        crm_sync.load_mapping(
            "crm: attio\nlists:\n  - list: a\n    segment_field: s\n"
            "    universes:\n      X: [One]\n      Y: [One]\n"
        )


def test_select_skips_without_identifier_and_filters_tiers():
    rule = crm_sync.load_mapping(MAPPING).lists[0]
    rows = [
        _row(linkedin_url="linkedin.com/in/ada-l?utm=x"),
        _row(linkedin_url="https://www.linkedin.com/sales/lead/ACw123"),  # not a profile
        _row(linkedin_url=None, email="not an email"),
        _row(linkedin_url="https://linkedin.com/in/bob", tier="09 Too large"),
        _row(linkedin_url="https://linkedin.com/in/cy", segment="Role unclear"),
        _row(email="dee@vc.example", segment="VC talent", tier="02", signal="x" * 80),
    ]
    kept, skipped = crm_sync.select(rule, rows, {})
    assert [p.universe for p in kept] == ["In-house TA", "VCs"]
    assert kept[0].row.linkedin_url == "https://www.linkedin.com/in/ada-l"
    assert kept[0].tags == ("universe: In-house TA", "tier 01", "from: attio/hr_wave_1")
    assert all(len(t) <= crm_sync.MAX_TAG for p in kept for t in p.tags)
    assert skipped == {
        "no LinkedIn profile or email": 2,
        "tier not included": 1,
        "segment not mapped": 1,
    }


def test_company_from_fit():
    assert crm_sync.company_from_fit("Too large at Anthropic") == "Anthropic"
    assert crm_sync.company_from_fit("at Talentful") == "Talentful"
    assert crm_sync.company_from_fit("employer unknown") is None


class FakeAttio:
    """Attio's shapes for a records and entries query; records every list read."""

    def __init__(self, entries):
        self._entries = entries
        self.read: list[str] = []

    async def records(self, slug):
        if slug == "companies":
            return {"c1": {"values": {"name": [{"value": "Acme"}]}}}
        return {
            "p1": {
                "values": {
                    "name": [{"full_name": "Ada Lovelace"}],
                    "linkedin": [{"value": "https://www.linkedin.com/in/ada"}],
                    "company": [{"target_record_id": "c1"}],
                    "job_title": [{"value": "Head of Talent"}],
                }
            },
            "p2": {"values": {"linkedin": [{"value": "https://linkedin.com/in/bo"}]}},
        }

    async def entries(self, slug):
        self.read.append(slug)
        return self._entries[slug]


def _entry(pid, segment, tier="01 Hot", **extra):
    values = {
        "segment": [{"option": {"title": segment}}],
        "tier": [{"option": {"title": tier}}],
    }
    values.update({k: [{"value": v}] for k, v in extra.items()})
    return {"parent_record_id": pid, "entry_values": values}


async def test_plan_reads_only_mapped_lists():
    client = FakeAttio(
        {
            "hr_wave_1": [_entry("p1", "In-house TA"), _entry("p2", "Agency", "08 Agency")],
            "target_accounts": [
                {"parent_record_id": "c1", "entry_values": {"segment": [{"value": "Exec"}]}}
            ],
            "candidates_longlist": [_entry("p1", "In-house TA")],
        }
    )
    plan = await crm_sync.plan_attio(crm_sync.load_mapping(MAPPING), client)
    assert client.read == ["target_accounts", "hr_wave_1"]
    ada = plan.people[0]
    assert ada.row.company == "Acme" and ada.row.name == "Ada Lovelace"
    assert "account: Exec" in ada.tags
    assert [p.universe for p in plan.people] == ["In-house TA", "Agency"]


def _plan(*people):
    plan = crm_sync.Plan()
    rule = crm_sync.load_mapping(MAPPING).lists[0]
    plan.people, plan.skipped = crm_sync.select(rule, list(people), {})
    return plan


async def _tags(db, project_id, link):
    record_id = await db.pool.fetchval(
        "SELECT record_id FROM record_identifiers WHERE project_id=$1 AND value=$2",
        project_id,
        link,
    )
    rows = await db.pool.fetch(
        "SELECT tag FROM record_tags WHERE record_id=$1 ORDER BY tag",
        await records.current(db.pool, project_id, record_id) if record_id else None,
    )
    return [r["tag"] for r in rows]


async def _project(db):
    project = await db.create_project(name="CRM sync", state_repo_id="projects/" + uuid4().hex)
    await db.grant_project_membership(project_id=project.id, clerk_user_id=USER)
    return project


async def test_sync_adds_then_moves_universe_and_keeps_people(collection_db):
    db = collection_db
    project = await _project(db)
    ada = _row(linkedin_url="https://linkedin.com/in/ada")
    async with db.pool.acquire() as conn:
        first = await crm_sync.apply(conn, project.id, USER, _plan(ada))
    assert first["added"] == 1 and first["universes"] == {"In-house TA": 1}
    moved = _row(linkedin_url="https://linkedin.com/in/ada", segment="Agency", tier="08")
    async with db.pool.acquire() as conn:
        second = await crm_sync.apply(conn, project.id, USER, _plan(moved))
    assert second["matched"] == 1 and second["retagged"] == 1
    assert await _tags(db, project.id, "ada") == [
        "from: attio/hr_wave_1",
        "tier 08",
        "universe: Agency",
    ]


async def test_sync_left_list_keeps_other_tags(collection_db):
    db = collection_db
    project = await _project(db)
    ada = _row(linkedin_url="https://linkedin.com/in/ada")
    bo = _row(linkedin_url="https://linkedin.com/in/bo", segment="VC talent")
    async with db.pool.acquire() as conn:
        await crm_sync.apply(conn, project.id, USER, _plan(ada, bo))
        target = await conn.fetchval(
            "SELECT record_id FROM record_identifiers WHERE project_id=$1 AND value='bo'",
            project.id,
        )
        await records.add_tags(conn, project.id, [target], ["met at SaaStr"], member=USER)
        counts = await crm_sync.apply(conn, project.id, USER, _plan(ada))
    assert counts["retagged"] == 1 and counts["in_people"] == 1
    assert await _tags(db, project.id, "bo") == ["met at SaaStr"]
    still = await db.pool.fetchval(
        "SELECT count(*) FROM records WHERE project_id=$1 AND merged_into IS NULL", project.id
    )
    assert still == 2


def test_report_differs_per_run_and_repeats_within_one():
    counts = {"added": 0, "matched": 2, "universes": {"Agency": 2}, "skipped": {}}
    first = crm_sync.report({**counts, "synced_at": "2026-12-08T15:43:00+00:00"}, run_id=uuid4())
    second = crm_sync.report({**counts, "synced_at": "2026-12-09T06:30:00+00:00"}, run_id=uuid4())
    assert first != second
    assert "Synced 2026-12-08 15:43 UTC, run `" in first
    run_id = uuid4()
    assert crm_sync.report(counts, run_id=run_id) == crm_sync.report(counts, run_id=run_id)
    assert str(run_id) in crm_sync.report(counts, run_id=run_id)
