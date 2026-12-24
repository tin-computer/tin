"""A customer is a company, and one person is one record.

Real migrations and SQL in a disposable database; synthetic people.
"""

from __future__ import annotations

from uuid import uuid4

from test_connection_collection import USER
from test_connection_collection import collection_db as collection_db
from test_leads import client, lead
from test_linkedin_engagers import fixture
from test_procedure_publication import publication_db as publication_db

from tin_lite import customers, people_match, visitor_people
from tin_lite import people_records as records
from tin_lite.customers import company_of
from tin_lite.people_records import Value

ME = "user_me"


def test_a_company_is_its_name_or_its_domain():
    def same(one, other):
        return company_of(*one).same(company_of(*other))

    assert same(("Quanta", []), ("quanta.vc", ["ana@quanta.vc"]))
    assert same(("Acme, Inc.", []), ("ACME", []))
    assert same((None, ["ana@acme.com"]), ("Something else", ["ben@acme.com"]))
    # Two domains are two companies, until a name joins them.
    assert not same((None, ["ana@orbit.io"]), (None, ["ben@orbit.com"]))
    assert same(("Orbit", ["ana@orbit.io"]), (None, ["ben@orbit.com"]))
    assert not same((None, ["ana@gmail.com"]), (None, ["ben@gmail.com"]))
    assert not same(("Self-employed", []), ("Self-employed", []))


def test_a_domain_names_a_company_when_a_full_name_agrees_too():
    assert people_match.at_company("getfielding.com", "Fielding AI")
    assert people_match.at_company("kestrel.vc", "Kestrel Ventures")
    assert people_match.at_company("quanta.vc", "Quanta")
    assert people_match.at_company("kestrel.co.uk", "Kestrel International")
    for other in ("kestrel-mail.com", "kestrelventures-login.com", "mykestrel.com"):
        assert not people_match.at_company(other, "Kestrel Ventures")
    assert not people_match.at_company("fielding.com", "Northvale")
    assert not people_match.at_company("fielding.com", None)
    assert people_match.full_name("Yaşar Işık") == ("yasar", "isik")
    assert people_match.full_name("Can") is None and people_match.full_name("Can D.") is None
    assert people_match.spelled("Deniz.Caliskan+tin@getfielding.com") == "denizcaliskan"


def test_an_address_nobody_is_behind():
    assert visitor_people.made_up("aaa@gmail.com") and visitor_people.made_up("x@mailinator.com")
    assert not visitor_people.made_up("jj@acme.com") and not visitor_people.made_up("ana@acme.com")


async def project(db):
    return (await db.create_project(name="Synthetic", state_repo_id="p/" + uuid4().hex)).id


async def person(conn, project_id, slug=None, *, email=None, **values):
    identifiers = {
        **({"linkedin_slug": slug} if slug else {}),
        **({"email": email} if email else {}),
    }
    record_id = await records.upsert_person(conn, project_id, identifiers, source="test")
    await records.ensure_fields(conn, project_id)
    await records.set_values(
        conn,
        project_id,
        record_id,
        [Value("web_summary", "Seen."), *(Value(key, value) for key, value in values.items())],
        set_by_kind="run",
        set_by="test",
    )
    return record_id


async def state(conn, record_id):
    row = await conn.fetchrow(
        """SELECT r.lead_status, r.close_reason, v.value_text, v.set_by_kind, v.reason
           FROM records r LEFT JOIN record_values v ON v.record_id = r.id AND v.field = 'customer'
           WHERE r.id = $1""",
        record_id,
    )
    return tuple(row)


OPEN = ("open", None, None, None, None)
COVERED = ("closed", "customer", "yes", "run", "Quanta is a customer")


async def test_marking_one_person_covers_their_company_now_and_later(publication_db):
    project_id = await project(publication_db)
    async with publication_db.pool.acquire() as conn:
        mira = await person(conn, project_id, "mira", name="Mira S", company="Quanta")
        leo = await person(conn, project_id, "leo", company="Quanta")
        nils = await person(conn, project_id, email="nils@quanta.vc")
        other = await person(conn, project_id, "other", company="Northvale")
        taken = await person(conn, project_id, "taken", company="Quanta")
        await records.set_lead_status(
            conn, project_id, taken, "handed_over", set_by_kind="member", set_by=ME
        )
        done = await customers.mark(conn, project_id, [mira, uuid4()], True, member=ME)
        assert done["marked"] == [mira] and len(done["gone"]) == 1 and done["covered"] == 3
        assert await state(conn, mira) == ("closed", "customer", "yes", "member", "")
        assert await state(conn, leo) == await state(conn, nils) == COVERED
        assert await state(conn, other) == OPEN
        # Someone a teammate took over keeps that status, and still counts as a customer.
        assert (await state(conn, taken))[:3] == ("handed_over", None, "yes")

        # A colleague who signs up later is one from their first visit.
        ada = await person(conn, project_id, email="ada@quanta.vc")
        assert await state(conn, ada) == COVERED
        # So is someone Tin knew by a company name first and an email later.
        late = await person(conn, project_id, "late", company="Stealth")
        assert await state(conn, late) == OPEN
        await records.upsert_person(
            conn, project_id, {"linkedin_slug": "late", "email": "late@quanta.vc"}, source="test"
        )
        assert await state(conn, late) == COVERED

        # A member's no about one of them stands, whatever is written later.
        await customers.mark(conn, project_id, [nils], False, member=ME)
        await records.set_values(
            conn, project_id, nils, [Value("company", "Quanta")], set_by_kind="run", set_by="test"
        )
        assert (await state(conn, nils))[:4] == ("open", None, "no", "member")
        assert await state(conn, leo) == COVERED

        # A colleague who moves is a lead again; the customer moving takes nobody along.
        for who in (leo, mira):
            await records.set_values(
                conn,
                project_id,
                who,
                [Value("company", "Northvale")],
                set_by_kind="run",
                set_by="test",
            )
        assert await state(conn, leo) == OPEN and await state(conn, other) == OPEN
        assert await state(conn, ada) == COVERED

        # Taking the mark back lets go of everyone it covered.
        await customers.mark(conn, project_id, [mira], False, member=ME)
        assert await state(conn, ada) == await state(conn, late) == OPEN


async def test_an_emailed_user_joins_the_one_person_they_are(publication_db):
    project_id = await project(publication_db)
    async with publication_db.pool.acquire() as conn:
        deniz = await person(
            conn, project_id, "deniz", name="Deniz Çalışkan", company="Fielding", fit_score=45
        )
        user = await person(conn, project_id, email="deniz.caliskan@getfielding.com")
        await records.add_event(conn, project_id, user, kind="visited", event_key="v1")
        # The product gave a full name; the address alone says less.
        named = await person(conn, project_id, "named", name="Çiğdem Örnek", company="Quanta")
        await person(conn, project_id, email="cigdem@quanta.vc", name="Cigdem Ornek")
        # Not enough to go on: a first name, two people of one name, another company, free mail.
        await person(conn, project_id, "can", name="Can Example", company="Quanta")
        first = await person(conn, project_id, email="can@quanta.vc")
        for slug in ("ana-1", "ana-2"):
            await person(conn, project_id, slug, name="Ana Souza", company="Acme")
        twice = await person(conn, project_id, email="ana.souza@acme.com")
        away = await person(conn, project_id, email="ana.souza@northvale.com")
        free = await person(conn, project_id, email="denizcaliskan@gmail.com")
        # Typed into a form, never signed in with.
        await person(conn, project_id, "ben", name="Ben Ode", company="Acme")
        typed = await person(conn, project_id, email="ben.ode@acme.com", web_tier="lead")

        assert await people_match.match(conn, project_id) == 2
        assert await people_match.match(conn, project_id) == 0
        assert await records.current(conn, project_id, user) == deniz
        for alone in (first, twice, away, free, typed):
            assert await records.current(conn, project_id, alone) == alone
        listed = {p["id"]: p for p in await records.directory(conn, project_id, viewer=ME)}
        assert listed[deniz]["email"] == "deniz.caliskan@getfielding.com"
        assert listed[deniz]["name"] == "Deniz Çalışkan" and listed[deniz]["visited"]
        assert listed[deniz]["company"] == "Fielding"
        assert listed[named]["email"] == "cigdem@quanta.vc"


async def test_a_merge_keeps_what_members_said(publication_db):
    project_id = await project(publication_db)
    async with publication_db.pool.acquire() as conn:
        kept = await person(conn, project_id, "kept", company="Acme", fit_score=80)
        other = await person(conn, project_id, email="kept@acme.com", fit_score=60)
        await records.set_by_member(conn, project_id, other, [Value("fit_score", 10)], member=ME)
        await records.set_lead_status(
            conn,
            project_id,
            other,
            "closed",
            set_by_kind="member",
            set_by=ME,
            close_reason="dont_contact",
        )
        assert await records.merge(conn, project_id, kept, other)
        assert not await records.merge(conn, project_id, kept, other)
        fit = await conn.fetchval(
            "SELECT value_number FROM record_values WHERE record_id = $1 AND field = 'fit_score'",
            kept,
        )
        assert fit == 10
        assert (await state(conn, kept))[:2] == ("closed", "dont_contact")

        # Do not contact wins over any other status, whichever record has it.
        async def closed(record_id, status, why=None):
            await records.set_lead_status(
                conn,
                project_id,
                record_id,
                status,
                set_by_kind="member",
                set_by=ME,
                close_reason=why,
            )

        taken = await person(conn, project_id, "taken")
        asked = await person(conn, project_id, email="asked@acme.com")
        await closed(taken, "handed_over")
        await closed(asked, "closed", "dont_contact")
        assert await records.merge(conn, project_id, taken, asked)
        assert (await state(conn, taken))[:2] == ("closed", "dont_contact")
        lost = await person(conn, project_id, email="lost@acme.com")
        await closed(lost, "closed", "lost")
        assert await records.merge(conn, project_id, taken, lost)
        assert (await state(conn, taken))[:2] == ("closed", "dont_contact")


async def test_a_merge_that_closes_a_lead_stops_what_waits_for_them(collection_db):
    f = await fixture(collection_db)
    kept = await lead(f, 1, fit=87, company="Acme")
    base = f"/api/projects/{f.project.id}"
    async with client(f) as http:
        made = (await http.post(f"{base}/campaigns", json={"name": "Hello", "sender": USER})).json()
        steps = [{"kind": "connection_request", "note": "Hi"}]
        await http.put(f"{base}/campaigns/{made['id']}/sequence", json={"steps": steps})
        joined = await http.patch(
            f"{base}/leads", json={"people": [str(kept)], "campaign": made["id"]}
        )
        assert joined.json()["results"] == {str(kept): "enrolled"}
    async with f.db.pool.acquire() as conn:
        other = await person(conn, f.project.id, email="asked@acme.com")
        await records.set_lead_status(
            conn,
            f.project.id,
            other,
            "closed",
            set_by_kind="member",
            set_by=ME,
            close_reason="dont_contact",
        )
        assert await records.merge(conn, f.project.id, kept, other)
        ended = await conn.fetchrow(
            "SELECT ended_at, end_reason FROM campaign_enrollments WHERE record_id = $1", kept
        )
    assert ended["ended_at"] is not None and ended["end_reason"] == "closed"
