"""Each member's LinkedIn degree with a person, and who they know in common."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from test_procedure_publication import publication_db as publication_db

from tin_lite import people_records as records
from tin_lite import record_degrees as degrees
from tin_lite.people_records import Value

JAKE, MIRA = "user_jake", "user_mira"
NOW = datetime(2026, 12, 17, 12, tzinfo=UTC)


async def project(db) -> UUID:
    created = await db.create_project(name="Synthetic degrees", state_repo_id="p/" + uuid4().hex)
    async with db.pool.acquire() as conn:
        await records.ensure_fields(conn, created.id)
    return created.id


async def person(conn, project_id, slug, name=None, *, connected=()) -> UUID:
    record_id = await records.upsert_person(conn, project_id, {"linkedin_slug": slug}, source="t")
    if name:
        await records.set_values(
            conn, project_id, record_id, [Value("name", name)], set_by_kind="run", set_by="t"
        )
    for member in connected:
        await records.set_relationship(conn, project_id, record_id, member, "connected", set_by="t")
    return record_id


async def row(conn, record_id, member):
    found = await conn.fetchrow(
        "SELECT * FROM record_degrees WHERE record_id = $1 AND member = $2", record_id, member
    )
    return found and {**dict(found), "mutuals": json.loads(found["mutuals"])}


async def linkedin(db, project_id, member, name):
    # One LinkedIn connection per project in this schema; tests name one teammate.
    await db.pool.execute(
        """INSERT INTO integration_connections
           (id, project_id, provider_key, configuration, connected_by_clerk_user_id)
           VALUES ($1, $2, 'network.linkedin', $3::jsonb, $4)""",
        uuid4(),
        project_id,
        json.dumps({"actor": {"key": "https://www.linkedin.com/in/x", "name": name}}),
        member,
    )


def test_via_names_the_first_mutual_and_counts_the_rest():
    assert degrees.via(1, None, None) == "1st"
    assert degrees.via(2, "Mark Metzgar", 12) == "2nd · via Mark Metzgar and 11 others"
    assert degrees.via(2, "Mark Metzgar", 2) == "2nd · via Mark Metzgar and 1 other"
    assert degrees.via(2, "Mark Metzgar", 1) == "2nd · via Mark Metzgar"
    assert degrees.via(2, "Mark Metzgar", None) == "2nd · via Mark Metzgar"
    assert degrees.via(2, None, 12) == "2nd · 12 mutual connections"
    assert degrees.via(2, None, None) == "2nd"
    assert degrees.via(3, "Nobody", 4) == "3rd"


async def test_the_newest_read_wins_and_a_thinner_one_keeps_what_was_found(publication_db):
    project_id = await project(publication_db)
    async with publication_db.pool.acquire() as conn:
        lead = await person(conn, project_id, "lead", "Lea Dorn")
        mark = await person(conn, project_id, "mark", "Mark Metzgar", connected=[JAKE])
        # Two of Jake's connections share a name: neither is taken for the mutual.
        await person(conn, project_id, "sam-1", "Sam Twin", connected=[JAKE])
        await person(conn, project_id, "sam-2", "Sam Twin", connected=[JAKE])
        assert await degrees.set_degree(
            conn, project_id, lead, JAKE, 2, source="connections_collect", mutual_count=12,
            mutuals=["mark  metzgar", "Sam Twin", "Mark Metzgar"], read_at=NOW,
        )  # fmt: skip
        kept = await row(conn, lead, JAKE)
        assert kept["degree"] == 2 and kept["mutual_count"] == 12
        assert kept["mutuals"] == [
            {"name": "mark metzgar", "record_id": str(mark)},
            {"name": "Sam Twin"},
        ]
        # A later badge alone: still 2nd, and the mutual connections stay.
        await degrees.set_degree(
            conn, project_id, lead, JAKE, 2, source="profile_read",
            read_at=NOW + timedelta(days=1),
        )  # fmt: skip
        kept = await row(conn, lead, JAKE)
        assert kept["source"] == "profile_read" and kept["mutual_count"] == 12
        assert len(kept["mutuals"]) == 2
        # An older read changes nothing.
        assert not await degrees.set_degree(
            conn, project_id, lead, JAKE, 3, source="profile_read", read_at=NOW
        )
        assert (await row(conn, lead, JAKE))["degree"] == 2
        # Another degree drops the mutual connections, which were the 2nd degree's.
        await degrees.set_degree(
            conn, project_id, lead, JAKE, 3, source="profile_read",
            read_at=NOW + timedelta(days=2),
        )  # fmt: skip
        kept = await row(conn, lead, JAKE)
        assert (kept["degree"], kept["mutual_count"], kept["mutuals"]) == (3, None, [])
        # A card without a mutual-connections line says nothing about them.
        await degrees.set_degree(
            conn, project_id, lead, MIRA, 2, source="rb2b_warm", mutual_count=0, mutuals=[]
        )
        assert (await row(conn, lead, MIRA))["mutual_count"] is None
        with pytest.raises(ValueError):
            await degrees.set_degree(conn, project_id, lead, JAKE, 4, source="profile_read")
        with pytest.raises(ValueError):
            await degrees.set_degree(conn, project_id, lead, JAKE, 2, source="guess")
        assert not await degrees.set_degree(
            conn, project_id, uuid4(), JAKE, 2, source="profile_read"
        )


async def test_a_connection_is_a_first_degree_until_a_read_says_otherwise(publication_db):
    project_id = await project(publication_db)
    async with publication_db.pool.acquire() as conn:
        lead = await person(conn, project_id, "lead", "Lea Dorn")
        await records.set_relationship(
            conn, project_id, lead, JAKE, "connected", set_by="t",
            degree_source="linkedin_connections",
        )  # fmt: skip
        kept = await row(conn, lead, JAKE)
        assert (kept["degree"], kept["source"]) == (1, "linkedin_connections")
        assert (await records.relationships(conn, project_id, JAKE))[lead]["state"] == "connected"
        # A pending request isn't a connection, and says nothing of 2nd or 3rd.
        await records.set_relationship(conn, project_id, lead, JAKE, "pending", set_by="t")
        assert await row(conn, lead, JAKE) is None
        # A reaction's badge: 2nd, and the pending request stays pending.
        await records.set_relationship(
            conn, project_id, lead, JAKE, "none", set_by="t", keep_pending=True, degree=2
        )
        assert (await row(conn, lead, JAKE))["degree"] == 2
        assert (await records.relationships(conn, project_id, JAKE))[lead]["state"] == "pending"
        await records.set_relationship(
            conn, project_id, lead, JAKE, "connected", set_by="t", degree_source="request_accepted"
        )
        kept = await row(conn, lead, JAKE)
        assert (kept["degree"], kept["source"]) == (1, "request_accepted")


async def test_the_list_reads_the_senders_degree_or_the_closest(publication_db):
    project_id = await project(publication_db)
    await linkedin(publication_db, project_id, MIRA, "Mira Chen")
    async with publication_db.pool.acquire() as conn:
        lead = await person(conn, project_id, "lead", "Lea Dorn")
        other = await person(conn, project_id, "other", "Otto Renn")
        nobody = await person(conn, project_id, "nobody", "No Body")
        customer = await person(conn, project_id, "cara", "Cara Customer", connected=[JAKE])
        await records.set_by_member(
            conn, project_id, customer, [Value("customer", "yes")], member=JAKE
        )
        await degrees.set_degree(
            conn, project_id, lead, JAKE, 2, source="connections_collect", mutual_count=12,
            mutuals=["Mark Metzgar", "Cara Customer", "Mira Chen"],
        )  # fmt: skip
        await degrees.set_degree(conn, project_id, lead, MIRA, 1, source="linkedin_connections")
        await degrees.set_degree(conn, project_id, other, JAKE, 3, source="profile_read")
        found = await degrees.for_records(conn, project_id, [lead, other, nobody])
        assert set(found) == {lead, other}
        assert found[lead]["degree"] == 1 and found[lead]["member"] == MIRA
        assert found[lead]["via"] == "1st" and found[lead]["of_sender"] is False
        assert found[other]["via"] == "3rd"
        # In Jake's campaign the lead reads as Jake's: a teammate first, then a customer.
        found = await degrees.for_records(
            conn, project_id, [lead, other], senders={lead: JAKE, other: MIRA}
        )
        mine = found[lead]
        assert (mine["degree"], mine["member"], mine["of_sender"]) == (2, JAKE, True)
        assert mine["mutual_name"] == "Mira Chen" and mine["mutual_count"] == 12
        assert mine["via"] == "2nd · via Mira Chen and 11 others"
        assert [m["name"] for m in mine["mutuals"]] == [
            "Mira Chen", "Cara Customer", "Mark Metzgar",
        ]  # fmt: skip
        assert mine["mutuals"][1]["customer"] and mine["mutuals"][1]["record_id"] == str(customer)
        # Mira has no degree with Otto: the closest anyone has, and it says it isn't hers.
        assert found[other]["member"] == JAKE and found[other]["of_sender"] is False
        assert await degrees.mutual_name(conn, project_id, lead, JAKE) == "Mira Chen"
        assert await degrees.mutual_name(conn, project_id, lead, MIRA) is None
        assert await degrees.mutual_name(conn, project_id, other, JAKE) is None
        assert [d["member"] for d in await degrees.for_record(conn, project_id, lead)] == [
            MIRA, JAKE,
        ]  # fmt: skip
        # The list filters and sorts by the closest degree in SQL.
        listed = (
            f"SELECT r.id, {degrees.CLOSEST} AS degree FROM records r WHERE r.project_id = $1 "  # noqa: S608
            f"AND r.id = ANY($2::uuid[]) ORDER BY {degrees.CLOSEST} ASC NULLS LAST"
        )
        rows = await conn.fetch(listed, project_id, [lead, other, nobody])
        assert [(r["id"], r["degree"]) for r in rows] == [(lead, 1), (other, 3), (nobody, None)]
        third = f"SELECT count(*) FROM records r WHERE r.project_id = $1 AND {degrees.CLOSEST} = 3"  # noqa: S608
        assert await conn.fetchval(third, project_id) == 1


async def test_a_merge_keeps_the_closer_degree_and_forgetting_drops_them(publication_db):
    project_id = await project(publication_db)
    member_id = "ACoAAB" + "x" * 30
    async with publication_db.pool.acquire() as conn:
        mark = await person(conn, project_id, "mark", "Mark Metzgar", connected=[JAKE])
        older = await person(conn, project_id, "lead", "Lea Dorn")
        newer = await records.upsert_person(
            conn, project_id, {"linkedin_member": member_id}, source="t"
        )
        watcher = await person(conn, project_id, "watcher", "Wat Cher")
        await degrees.set_degree(conn, project_id, older, JAKE, 3, source="profile_read")
        await degrees.set_degree(
            conn, project_id, newer, JAKE, 2, source="rb2b_warm", mutual_count=4,
            mutuals=["Mark Metzgar"],
        )  # fmt: skip
        await degrees.set_degree(conn, project_id, older, MIRA, 2, source="profile_read")
        await degrees.set_degree(
            conn, project_id, newer, MIRA, 2, source="profile_read",
            read_at=NOW - timedelta(days=30),
        )  # fmt: skip
        # Someone else's mutual connection is the record about to merge away.
        await degrees.set_degree(
            conn, project_id, watcher, JAKE, 2, source="connections_collect",
            mutuals=[{"name": "Lea Dorn", "record_id": newer}],
        )  # fmt: skip
        merged = await records.upsert_person(
            conn, project_id, {"linkedin_slug": "lead", "linkedin_member": member_id}, source="t"
        )
        assert merged == older
        rows = await conn.fetch("SELECT record_id FROM record_degrees WHERE record_id = $1", newer)
        assert rows == []
        jake = await row(conn, older, JAKE)
        assert (jake["degree"], jake["mutual_count"]) == (2, 4)
        assert jake["mutuals"] == [{"name": "Mark Metzgar", "record_id": str(mark)}]
        assert (await row(conn, older, MIRA))["read_at"] > NOW - timedelta(days=1)
        assert (await row(conn, watcher, JAKE))["mutuals"][0]["record_id"] == str(older)

        assert await records.forget(conn, project_id, older)
        assert await conn.fetchval("SELECT count(*) FROM record_degrees WHERE record_id = $1",
                                   older) == 0  # fmt: skip
        assert (await row(conn, watcher, JAKE))["mutuals"] == []
        # Mark's own 1st degree and the watcher's row are all that is left.
        assert await conn.fetchval(
            "SELECT count(*) FROM record_degrees WHERE project_id = $1", project_id
        ) == 2  # fmt: skip


async def test_hand_written_degree_tags_become_rows(publication_db):
    project_id = await project(publication_db)
    await linkedin(publication_db, project_id, JAKE, "Jake Harlow")
    async with publication_db.pool.acquire() as conn:
        lead = await person(conn, project_id, "lead", "Lea Dorn")
        other = await person(conn, project_id, "other", "Otto Renn")
        known = await person(conn, project_id, "known", "Kno Wn", connected=[JAKE])
        await records.add_tags(conn, project_id, [lead, known], ["2nd-degree · Jake"], member=MIRA)
        await records.add_tags(
            conn, project_id, [other], ["3rd degree: jake", "2nd-degree · Mira", "2nd degree"],
            member=MIRA,
        )  # fmt: skip
        # The migration's own statement: Jake is the one member whose LinkedIn name starts so.
        sql = Path("migrations/120_record_degrees.sql").read_text()  # noqa: ASYNC240
        statement = sql[sql.rindex("INSERT INTO record_degrees") :]
        await conn.execute(statement)
        assert (await row(conn, lead, JAKE))["source"] == "tag"
        assert (await row(conn, other, JAKE))["degree"] == 3
        # Already his connection: the tag doesn't undo it. Mira has no LinkedIn here.
        assert (await row(conn, known, JAKE))["degree"] == 1
        assert await row(conn, other, MIRA) is None
        # By hand, with the members' names from their Tin accounts.
        counts = await degrees.from_tags(conn, project_id, {JAKE: "Jake", MIRA: "Mira"})
        assert counts == {"tags": 4, "written": 1, "unnamed": 0, "ambiguous": 0}
        assert (await row(conn, other, MIRA))["degree"] == 2
        counts = await degrees.from_tags(conn, project_id, {JAKE: "Jake", "user_j2": "jake"})
        assert counts["ambiguous"] == 3 and counts["unnamed"] == 1 and counts["written"] == 0


async def test_a_collection_writes_the_people_it_found_with_who_connects_them(publication_db):
    from test_connection_collection import USER, seed

    from tin_lite import connection_collection_activities as activities

    f = await seed(publication_db)
    friend = "https://www.linkedin.com/in/mark-metzgar"
    async with publication_db.pool.acquire() as conn:
        await records.ensure_fields(conn, f.project.id)
        mark = await person(conn, f.project.id, "mark-metzgar", "Mark Metzgar", connected=[USER])
        cara = await person(conn, f.project.id, "cara", "Cara Lund", connected=[USER])

    def card(slug, name, count=0, names=()):
        return {
            "profile_url": f"https://www.linkedin.com/in/{slug}", "name": name,
            "headline": f"Founder at {slug}", "location": "Istanbul", "mutual_count": count,
            "mutual_names": list(names),
        }  # fmt: skip

    pages = [
        {   # One friend's connections: the friend connects them, whatever the card says.
            "source": {"friend_url": friend, "friend_name": "Mark Metzgar"},
            "observed_at": NOW,
            "records": [card("lea", "Lea Dorn", 12, ["Cara Lund", "Mark Metzgar"]),
                        card("otto", "Otto Renn")],
        },
        {   # The whole network has no friend: the cards alone name people.
            "source": {"friend_url": None, "friend_name": ""},
            "observed_at": NOW + timedelta(minutes=1),
            "records": [card("lea", "Lea Dorn", 9, ["Cara Lund"]), card("nia", "Nia Ode")],
        },
    ]  # fmt: skip
    assert await activities.record_people(publication_db, f.run, pages) == 3
    # A retried publish writes the same people again, not more of them.
    assert await activities.record_people(publication_db, f.run, pages) == 3
    async with publication_db.pool.acquire() as conn:
        people = {
            r["value_text"]: r["record_id"]
            for r in await conn.fetch(
                "SELECT record_id, value_text FROM record_values WHERE project_id = $1 "
                "AND field = 'name'",
                f.project.id,
            )
        }
        assert {"Lea Dorn", "Otto Renn", "Nia Ode"} <= set(people)
        assert await conn.fetchval(
            "SELECT value_text FROM record_values WHERE record_id = $1 AND field = 'headline'",
            people["Lea Dorn"],
        ) == "Founder at lea"  # fmt: skip
        lea = await row(conn, people["Lea Dorn"], USER)
        assert (lea["degree"], lea["mutual_count"], lea["source"]) == (
            2, 12, "connections_collect",
        )  # fmt: skip
        assert lea["mutuals"] == [
            {"name": "Mark Metzgar", "profile_url": friend, "record_id": str(mark)},
            {"name": "Cara Lund", "record_id": str(cara)},
        ]
        otto = await row(conn, people["Otto Renn"], USER)
        assert otto["mutual_count"] == 1 and otto["mutuals"][0]["name"] == "Mark Metzgar"
        nia = await row(conn, people["Nia Ode"], USER)
        assert (nia["degree"], nia["mutual_count"], nia["mutuals"]) == (2, None, [])
        assert await conn.fetchval(
            "SELECT count(*) FROM record_degrees WHERE project_id = $1 AND degree = 2",
            f.project.id,
        ) == 3  # fmt: skip


def test_a_collection_keeps_the_people_with_the_most_mutual_connections():
    from tin_lite import connection_collection_activities as activities

    cards = [
        {"profile_url": f"https://www.linkedin.com/in/p{n}", "name": f"P {n}", "mutual_count": n}
        for n in range(activities.RECORDED_PEOPLE + 5)
    ]
    page = {"source": {"friend_url": None, "friend_name": ""}, "observed_at": NOW, "records": cards}
    kept = activities.found_people([page])[: activities.RECORDED_PEOPLE]
    assert len(kept) == activities.RECORDED_PEOPLE and kept[-1]["mutual_count"] == 5
