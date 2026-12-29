"""People who viewed the founder's LinkedIn profile: reads, records, scores, IDs and the list.

The founder's saved LinkedIn session is a real one from the collection fixtures; the sandbox
reads and the model are synthetic.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker
from test_connection_collection import USER
from test_connection_collection import collection_db as collection_db
from test_linkedin_engagers import NOW, Router, fixture, member
from test_linkedin_requests_flow import STARTED, recorded_start

from tin_lite import linkedin_profile_viewers as viewers
from tin_lite import people_records as records
from tin_lite.connection_collection import CollectionError
from tin_lite.integrations import IntegrationAuthorizationError
from tin_lite.linkedin_cloud import ENGAGEMENT_OPERATION
from tin_lite.linkedin_profile_viewers_activities import LinkedInProfileViewersActivities
from tin_lite.linkedin_requests_service import ConnectionRequests
from tin_lite.linkedin_viewers import PAGER, PAGINATION
from tin_lite.people_records import Value
from tin_lite.workflows import LinkedInProfileViewersWorkflow


@pytest.fixture(autouse=True)
def sending_runs(monkeypatch):
    """A read that asks people starts their sending run; here a pending run is recorded."""

    STARTED.clear()
    monkeypatch.setattr(ConnectionRequests, "_start", recorded_start)


def request(start: int) -> dict:
    return {
        "$type": PAGINATION,
        "pagerId": PAGER,
        "requestedArguments": {"payload": {"start": start, "count": 10}},
    }


def viewer(
    name, *, slug=None, who=None, headline="Founder at Startup", degree="2nd", age="1d", at=None
):
    return {
        "member": who,
        "slug": slug,
        "name": name,
        "headline": headline,
        "degree": degree,
        "age": None if at else age,
        "viewed_at": at.isoformat() if at else None,
    }


class Cloud:
    """The LinkedIn sandbox: the overview, the list's pages, profile IDs by slug, and where
    the member stands with people they asked."""

    def __init__(self, pages, *, overview=(), ids=None, errors=None, reason=None, states=None):
        self.pages, self.overview, self.ids = pages, list(overview), ids or {}
        self.errors, self.reason, self.now = errors or {}, reason, NOW
        self.states = states or {}
        self.calls, self.cleaned = [], []

    async def engagement(self, conn, *, execution_key, run_id, session, packet, seconds=270):
        assert session["cookies"] and packet["actor"]["key"]
        self.calls.append(packet)
        if packet["kind"] == "linkedin_profile_ids":
            return {
                "people": [
                    {"slug": s, "member": self.ids.get(s), "state": "none"} for s in packet["slugs"]
                ]
            }
        if packet["kind"] == "linkedin_relationships":
            return {
                "people": [
                    {"member": m, "state": self.states.get(m, "invited")} for m in packet["members"]
                ]
            }
        assert packet["kind"] == "linkedin_viewers"
        index = (
            packet["request"]["requestedArguments"]["payload"]["start"] // 10
            if packet["request"]
            else 0
        )
        if index in self.errors:
            raise CollectionError(self.errors[index])
        taken = self.pages[index : index + packet["pages"]]
        after = index + len(taken)
        return {
            "viewers": (self.overview if packet["overview"] else [])
            + [v for page in taken for v in page],
            "anonymous": len(taken),
            "pages": len(taken),
            "total_views": 455 if packet["overview"] else None,
            "next": request(after * 10) if after < len(self.pages) and not self.reason else None,
            "reason": self.reason,
            "read_at": self.now.isoformat(),
        }

    async def cleanup(self, sandbox_id):
        self.cleaned.append(sandbox_id)


async def viewers_run(f, *, by=None, **extra):
    workflow_id = await f.db.pool.fetchval("SELECT id FROM workflows WHERE key=$1", viewers.KEY)
    if workflow_id is None:
        workflow_id = uuid4()
        await f.db.pool.execute(
            """INSERT INTO workflows (id,key,title,executor,definition_repo_id,
                    definition_path,current_commit_sha,version_label,definition)
               VALUES ($1,$2,$2,$2,'registry/workflows','v.json',$3,'1','{}')""",
            workflow_id,
            viewers.KEY,
            "d" * 40,
        )
    run_id = uuid4()
    await f.db.pool.execute(
        """INSERT INTO workflow_runs
           (id,project_id,workflow_id,executor,definition_commit_sha,temporal_workflow_id,
            thread_id,generation,fencing_token,status,lease_active,started_by_clerk_user_id,input)
           VALUES ($1,$2,$3,$4,$5,$6,$7,1,1,'pending',false,$8,$9::jsonb)""",
        run_id,
        f.project.id,
        workflow_id,
        viewers.KEY,
        "d" * 40,
        f"{viewers.KEY}:{run_id}",
        str(run_id),
        by or USER,
        json.dumps({"project_id": str(f.project.id), **extra}),
    )
    return str(run_id)


def work(f, cloud, router=None):
    return LinkedInProfileViewersActivities(
        database=f.db,
        storage=f.storage,
        settings=f.store.settings,
        cipher=f.cipher,
        cloud=cloud,
        router=router or Router(),
    )


async def run_through(w, run_id, *, reads=viewers.MAX_READS):
    """What the Temporal workflow does, called directly."""

    await w.viewers_prepare(run_id)
    notes = {"viewers": 0, "new": 0, "anonymous": 0, "reads": 0}
    for index in range(reads):
        read = await w.viewers_read({"run_id": run_id, "read": index})
        notes["reads"] += 1
        notes["viewers"] += read["people"] or 0
        notes["new"] += read["new"] or 0
        notes["anonymous"] += read["anonymous"] or 0
        if read.get("total_views") is not None:
            notes.setdefault("total_views", read["total_views"])
        if read.get("reason") == "viewers_format_changed":
            notes["format_changed"] = True
        if read["outcome"] == "stopped":
            notes["stopped"] = read["reason"]
            break
        if read["outcome"] != "read" or not read["more"] or not read["new"]:
            break
    await w.viewers_score(run_id)
    if not notes.get("stopped"):
        notes["looked_up"] = (await w.viewers_ids(run_id))["looked_up"]
        notes["accepted"] = (await w.viewers_accepted(run_id))["accepted"]
    await w.viewers_publish({"run_id": run_id, "notes": notes})
    return notes


def listed(storage):
    tree = storage.repo.trees[storage.repo.head]
    rows = list(csv.DictReader(io.StringIO(tree[viewers.CSV_PATH][1].decode())))
    return rows, tree[viewers.SUMMARY_PATH][1].decode()


def sample():
    first = member(1)
    return Cloud(
        [
            [
                viewer("Ada Lovelace", slug="ada-lovelace", age="1h"),
                # The overview's viewer, named here only by slug: the same view.
                viewer("Person One", slug="person-one", age="1h"),
                viewer("Bob Builder", slug="bob", headline="Designer", degree="1st", age="3d"),
            ],
            [viewer("Carol Shannon", slug="carol", degree="3rd", age="2w")],
        ],
        overview=[viewer("Person One", slug="person-one", who=first, at=NOW - timedelta(hours=2))],
        ids={"ada-lovelace": member(10)},
    )


async def test_a_run_keeps_who_viewed_scores_them_finds_their_ids_and_asks_them(
    collection_db, monkeypatch
):
    f = await fixture(collection_db)
    cloud = sample()
    # One page a read, so the second page takes a second read from where the first stopped.
    monkeypatch.setattr(viewers, "PAGES_PER_READ", 1)
    run_id = await viewers_run(f)
    notes = await run_through(work(f, cloud), run_id)
    assert notes["new"] == 4 and notes["reads"] == 2 and notes["anonymous"] == 2
    assert notes["total_views"] == 455 and notes["looked_up"] == 1
    # LinkedIn's 90-day count is kept per day for the member's weekly analytics.
    views = await f.db.pool.fetch(
        "SELECT member, views FROM linkedin_profile_views WHERE project_id=$1", f.project.id
    )
    assert [(row["member"], row["views"]) for row in views] == [(USER, 455)]
    reads = [c for c in cloud.calls if c["kind"] == "linkedin_viewers"]
    assert [(c["overview"], c["request"]) for c in reads] == [(True, None), (False, request(10))]

    people = {p["fields"]["name"]["text"]: p for p in await records.people(f.db.pool, f.project.id)}
    assert set(people) == {"Ada Lovelace", "Person One", "Bob Builder", "Carol Shannon"}
    # The overview's profile ID and the list's slug are one person, viewing once.
    one = people["Person One"]
    assert one["identifiers"] == {"linkedin_member": member(1), "linkedin_slug": "person-one"}
    assert one["events"] == {"viewed": 1}
    # A viewer who fits and is known only by slug got their profile ID, so a campaign can ask them.
    assert people["Ada Lovelace"]["identifiers"]["linkedin_member"] == member(10)
    assert "linkedin_member" not in people["Carol Shannon"]["identifiers"]
    lookups = [c for c in cloud.calls if c["kind"] == "linkedin_profile_ids"]
    assert [c["slugs"] for c in lookups] == [["ada-lovelace", "carol"]]
    mine = await records.relationships(f.db.pool, f.project.id, USER)
    assert mine[people["Bob Builder"]["id"]]["state"] == "connected"
    assert mine[people["Ada Lovelace"]["id"]]["state"] == "none"
    # The view's date is as exact as LinkedIn says it.
    when = await f.db.pool.fetchval(
        "SELECT occurred_at FROM record_events WHERE record_id=$1 AND kind='viewed'",
        people["Carol Shannon"]["id"],
    )
    assert abs(when - (NOW - timedelta(weeks=2))) < timedelta(minutes=1)

    # Nobody is asked to connect: viewers are asked through a campaign.
    assert await f.db.pool.fetchval("SELECT count(*) FROM linkedin_requests") == 0
    assert await f.db.pool.fetchval("SELECT count(*) FROM linkedin_sending") == 0
    assert STARTED == []

    rows, summary = listed(f.storage)
    assert [r["Name"] for r in rows][:3] == ["Ada Lovelace", "Person One", "Carol Shannon"]
    assert rows[-1]["Name"] == "Bob Builder" and rows[-1]["Connected"] == "yes"
    assert (
        rows[0]["Views"] == "1" and rows[0]["Last viewed"] == f"{NOW - timedelta(hours=1):%Y-%m-%d}"
    )
    assert "4 people in the list, 3 not connected to you yet." in summary
    state = await f.db.pool.fetchrow(
        "SELECT status, artifact_path, result_summary FROM workflow_runs WHERE id=$1",
        UUID(run_id),
    )
    assert state["status"] == "succeeded" and state["artifact_path"] == viewers.SUMMARY_PATH
    assert state["result_summary"] == "4 new profile views, 4 people new to Tin."
    # LinkedIn's count is views, not people: said beside it, so the list doesn't look short.
    assert (
        "LinkedIn counts 455 views in the last 90 days. Someone who views twice counts twice, so "
        "LinkedIn's list of viewers is shorter. 2 of the viewers Tin read browsed privately"
    ) in summary
    # No receipt keeps anyone's name once their page is written.
    kept = await f.db.pool.fetch(
        "SELECT result::text AS result FROM effect_receipts WHERE operation=$1",
        ENGAGEMENT_OPERATION,
    )
    assert kept and not any(name in row["result"] for name in people for row in kept)

    # The next day LinkedIn says each view is a day older: nothing new, so one read is enough.
    cloud.calls.clear()
    cloud.now = NOW + timedelta(days=1)
    for page in cloud.pages:
        for item in page:
            item["age"] = {"1h": "1d", "3d": "4d", "2w": "2w"}[item["age"]]
    again = await viewers_run(f)
    notes = await run_through(work(f, cloud), again)
    assert notes["new"] == 0 and notes["reads"] == 1
    # Read before, so the run starts with the newest pages only.
    assert [c["pages"] for c in cloud.calls if c["kind"] == "linkedin_viewers"] == [
        viewers.LATER_PAGES
    ]
    assert (
        await f.db.pool.fetchval(
            "SELECT count(*) FROM record_events WHERE project_id=$1 AND kind='viewed'", f.project.id
        )
        == 4
    )


async def older_lead(f) -> UUID:
    """Someone already in People, from a website visit, who was never rated."""

    async with f.db.pool.acquire() as conn:
        await records.ensure_fields(conn, f.project.id)
        record_id = await records.upsert_person(
            conn, f.project.id, {"linkedin_slug": "old-lead"}, source="test"
        )
        await records.set_values(
            conn,
            f.project.id,
            record_id,
            [Value("name", "Old Lead"), Value("headline", "Founder at Elsewhere")],
            set_by_kind="run",
            set_by="test",
        )
        await records.add_event(
            conn, f.project.id, record_id, kind="visited", event_key="visited:old-lead"
        )
    return record_id


def rated(router) -> set[str]:
    return {json.loads(r.messages[0].content)["person"]["fields"]["name"] for r in router.requests}


@pytest.mark.parametrize(
    ("rating", "expected"),
    [
        # A workflow saved before the input: as before, the backlog too.
        ({}, {"Ada Lovelace", "Person One", "Bob Builder", "Carol Shannon", "Old Lead"}),
        ({"rating": "newcomers"}, {"Ada Lovelace", "Person One", "Bob Builder", "Carol Shannon"}),
        (
            {"rating": "backlog"},
            {"Ada Lovelace", "Person One", "Bob Builder", "Carol Shannon", "Old Lead"},
        ),
        ({"rating": "none"}, set()),
    ],
)
async def test_a_run_rates_only_whom_its_rating_input_names(collection_db, rating, expected):
    f = await fixture(collection_db)
    await older_lead(f)
    router = Router()
    run_id = await viewers_run(f, connection_requests=False, **rating)
    notes = await run_through(work(f, sample(), router), run_id)
    # Counting goes on whatever is rated: the weekly analytics read LinkedIn's count.
    assert notes["new"] == 4 and notes["total_views"] == 455
    assert rated(router) == expected
    rows, _summary = listed(f.storage)
    assert {r["Name"] for r in rows} == {
        "Ada Lovelace",
        "Person One",
        "Bob Builder",
        "Carol Shannon",
    }


async def test_a_later_newcomers_run_leaves_the_backlog_and_rates_only_whom_it_read(
    collection_db,
):
    f = await fixture(collection_db)
    router = Router()
    await run_through(work(f, sample(), router), await viewers_run(f, rating="none"))
    old = await older_lead(f)
    # The next day someone new views the profile.
    cloud = Cloud([[viewer("Dana New", slug="dana", age="1h")]])
    await run_through(work(f, cloud, router), await viewers_run(f, rating="newcomers"))
    assert rated(router) == {"Dana New"}
    fit = await f.db.pool.fetchval(
        "SELECT count(*) FROM record_values WHERE record_id=$1 AND field='fit_score'", old
    )
    assert fit == 0


def test_new_saves_rate_newcomers_and_older_saved_workflows_keep_the_backlog():
    from tin_lite import people_rating
    from tin_lite.workflow_inputs import normalize_workflow_inputs

    # A workflow saved now gets the default.
    saved = normalize_workflow_inputs(schema=viewers.INPUT_SCHEMA, project_id=uuid4(), inputs={})
    assert saved["rating"] == "newcomers" and saved["connection_requests"] is True
    assert people_rating.rating_of(SimpleNamespace(input=saved)) == "newcomers"
    # One saved before the input runs with none: it rates as it always did.
    assert people_rating.rating_of(SimpleNamespace(input={})) == "backlog"
    assert people_rating.rating_of(SimpleNamespace(input={"rating": "none"})) == "none"


async def test_a_view_on_a_later_day_counts_again(collection_db):
    f = await fixture(collection_db)
    cloud = Cloud([[viewer("Ada Lovelace", slug="ada-lovelace", age="1d")]])
    await run_through(work(f, cloud), await viewers_run(f))
    cloud.now = NOW + timedelta(days=4)
    cloud.pages[0].insert(0, viewer("Ada Lovelace", slug="ada-lovelace", age="2h"))
    cloud.pages[0][1]["age"] = "5d"
    notes = await run_through(work(f, cloud), await viewers_run(f))
    assert notes["new"] == 1
    person = (await records.people(f.db.pool, f.project.id))[0]
    assert person["events"] == {"viewed": 2}


async def test_a_list_tin_cant_read_keeps_the_overview_and_says_so(collection_db):
    f = await fixture(collection_db)
    cloud = Cloud(
        [],
        overview=[viewer("Person One", slug="person-one", who=member(1), at=NOW)],
        reason="viewers_format_changed",
    )
    run_id = await viewers_run(f)
    notes = await run_through(work(f, cloud), run_id)
    assert notes["format_changed"] and notes["new"] == 1
    summary = await f.db.pool.fetchval(
        "SELECT result_summary FROM workflow_runs WHERE id=$1", UUID(run_id)
    )
    assert summary.startswith("1 new profile view, 1 person new to Tin.")
    assert "queued" not in summary
    # Tin's own problem to fix: said in the list, not put to the founder as a step. Whether the
    # account has Premium isn't known yet, so the list names both causes.
    text = listed(f.storage)[1]
    assert "Tin couldn't read LinkedIn's full list of viewers this time" in text
    assert "Without Premium this is expected" in text
    assert "its overview names only a few. 0 of the viewers in the overview" in text

    # Once LinkedIn has said the account has no Premium, that is the reason given.
    await f.db.pool.execute(
        "UPDATE integration_connections SET configuration = configuration || "
        "'{\"premium\": false}'::jsonb WHERE provider_key = 'network.linkedin'"
    )
    await run_through(work(f, cloud), await viewers_run(f))
    text = listed(f.storage)[1]
    assert "This LinkedIn account has no Premium, and LinkedIn shows accounts without" in text
    assert "Tin is looking into it" not in text


async def two_requests_out(f):
    """Ada and Bob, asked to connect two days ago and still unanswered as far as Tin knows."""

    batch = uuid4()
    await f.db.pool.execute(
        """INSERT INTO linkedin_request_batches (id, project_id, member, status, decided_at)
           VALUES ($1, $2, $3, 'approved', now() - interval '2 days')""",
        batch,
        f.project.id,
        USER,
    )
    for who in (member(1), member(2)):
        await f.db.pool.execute(
            """INSERT INTO linkedin_requests
               (id, project_id, batch_id, record_id, member, target, status, attempted_at, sent_at)
               SELECT $1, $2, $3, record_id, $4, $5, 'sent', now() - interval '2 days',
                      now() - interval '2 days'
               FROM record_identifiers
               WHERE project_id = $2 AND kind = 'linkedin_member' AND value = $5""",
            uuid4(),
            f.project.id,
            batch,
            USER,
            who,
        )
    return batch


async def test_the_daily_read_says_who_accepted_your_connection_requests(collection_db):
    f = await fixture(collection_db)
    cloud = Cloud([[viewer("Ada", who=member(1)), viewer("Bob", who=member(2))]])
    w = work(f, cloud)
    await run_through(w, await viewers_run(f))
    # Ada has accepted since.
    batch = await two_requests_out(f)
    cloud.states = {member(1): "connected"}
    run_id = await viewers_run(f)
    notes = await run_through(w, run_id)
    assert notes["accepted"] == 1
    reads = [c for c in cloud.calls if c["kind"] == "linkedin_relationships"]
    assert [sorted(c["members"]) for c in reads] == [[member(1), member(2)]]
    summary = await f.db.pool.fetchval(
        "SELECT result_summary FROM workflow_runs WHERE id=$1", UUID(run_id)
    )
    assert summary.startswith("0 new profile views. 1 person accepted your connection request.")
    statuses = await f.db.pool.fetch(
        "SELECT target, status FROM linkedin_requests WHERE batch_id = $1 ORDER BY target", batch
    )
    assert [(r["target"], r["status"]) for r in statuses] == [
        (member(1), "accepted"),
        (member(2), "sent"),
    ]
    # The next run the same day leaves it for tomorrow.
    await run_through(w, await viewers_run(f))
    assert len([c for c in cloud.calls if c["kind"] == "linkedin_relationships"]) == 1


async def test_a_long_read_of_who_accepted_heartbeats_while_it_waits(collection_db, monkeypatch):
    """20 people take about three minutes, longer than the workflow's heartbeat timeout: 28 of 36
    real reads were cancelled that way before this one heartbeated."""

    import tin_lite.linkedin_engagers_activities as acts

    f = await fixture(collection_db)
    cloud = Cloud([[viewer("Ada", who=member(1)), viewer("Bob", who=member(2))]])
    w = work(f, cloud)
    await run_through(w, await viewers_run(f))
    await two_requests_out(f)
    cloud.states = {member(1): "connected"}
    quick = cloud.engagement
    beats = []
    monkeypatch.setattr(acts, "BEAT_SECONDS", 0.01)
    monkeypatch.setattr(acts, "_heartbeat", beats.append)

    async def engagement(*args, **kwargs):
        await asyncio.sleep(0.1)
        return await quick(*args, **kwargs)

    cloud.engagement = engagement
    run = await f.db.get_run(UUID(await viewers_run(f)))
    read = await acts.read_accepted(
        w.db, w.settings, w.cipher, cloud, run, key=f"{run.id}:viewers:accepted"
    )
    assert read["outcome"] == "read" and read["accepted"] == 1
    assert beats.count({"waiting": "linkedin_relationships"}) >= 3


@pytest.mark.parametrize("sandbox", ["sandbox-1", None])
async def test_a_read_of_who_accepted_lost_on_the_way_is_read_again_once(collection_db, sandbox):
    f = await fixture(collection_db)
    cloud = Cloud([[viewer("Ada", who=member(1)), viewer("Bob", who=member(2))]])
    w = work(f, cloud)
    await run_through(w, await viewers_run(f))
    await two_requests_out(f)
    cloud.states = {member(1): "connected"}
    whole, lost = cloud.engagement, []

    async def engagement(conn, *, execution_key, **kwargs):
        # The answer came back, but the database connection had dropped while it waited.
        await f.db.save_effect_progress(
            conn, execution_key=execution_key, result={"sandbox_id": sandbox} if sandbox else {}
        )
        lost.append(execution_key)
        raise RuntimeError("connection has been released back to the pool")

    cloud.engagement = engagement
    run_id = await viewers_run(f)
    with pytest.raises(RuntimeError):
        await w.viewers_accepted(run_id)
    cloud.engagement = whole
    assert (await w.viewers_accepted(run_id))["accepted"] == 1
    assert cloud.cleaned == (["sandbox-1"] if sandbox else [])
    row = await f.db.pool.fetchrow("SELECT * FROM linkedin_accept_reads WHERE member=$1", USER)
    assert row["daily_ok_at"] is not None and row["daily_failed_at"] is None

    # Lost twice, it waits for tomorrow's read and says why.
    await f.db.pool.execute("UPDATE linkedin_request_batches SET checked_at=NULL")
    cloud.engagement = engagement
    run_id = await viewers_run(f)
    lost.clear()
    for _ in range(2):
        with pytest.raises(RuntimeError):
            await w.viewers_accepted(run_id)
    assert (await w.viewers_accepted(run_id)) == {"outcome": "unread", "accepted": 0}
    assert lost == [f"{run_id}:viewers:accepted", f"{run_id}:viewers:accepted:again"]
    row = await f.db.pool.fetchrow("SELECT * FROM linkedin_accept_reads WHERE member=$1", USER)
    assert row["daily_reason"] == "interrupted"


async def test_a_signed_out_session_stops_the_run_with_what_to_do(collection_db):
    f = await fixture(collection_db)
    cloud = Cloud([[viewer("Ada", slug="ada")]], errors={0: "session_expired"})
    w = work(f, cloud)
    run_id = await viewers_run(f)
    await w.viewers_prepare(run_id)
    with pytest.raises(IntegrationAuthorizationError, match="saved LinkedIn session has expired"):
        await w.viewers_read({"run_id": run_id, "read": 0})


async def test_linkedin_objecting_later_keeps_what_was_read(collection_db, monkeypatch):
    f = await fixture(collection_db)
    monkeypatch.setattr(viewers, "PAGES_PER_READ", 1)
    cloud = Cloud(
        [[viewer("Ada", slug="ada")], [viewer("Bob", slug="bob")]], errors={1: "rate_limited"}
    )
    run_id = await viewers_run(f)
    notes = await run_through(work(f, cloud), run_id)
    assert notes["stopped"] == "rate_limited" and notes["new"] == 1
    # Looking up profile IDs waits for the next run.
    assert not [c for c in cloud.calls if c["kind"] == "linkedin_profile_ids"]
    summary = await f.db.pool.fetchval(
        "SELECT result_summary FROM workflow_runs WHERE id=$1", UUID(run_id)
    )
    assert summary.startswith("LinkedIn asked Tin to slow down")


async def test_a_member_sees_their_own_viewers_and_a_teammates(collection_db):
    f = await fixture(collection_db)
    cloud = Cloud([[viewer("Ada Lovelace", slug="ada-lovelace", who=member(3))]])
    await run_through(work(f, cloud), await viewers_run(f))
    person = (await records.people(f.db.pool, f.project.id))[0]
    async with f.db.pool.acquire() as conn:
        mine = await records.person(conn, f.project.id, person["id"], viewer=USER)
        theirs = await records.person(conn, f.project.id, person["id"], viewer="someone-else")
        listing = await records.directory(conn, f.project.id, viewer=USER)
    assert [e["kind"] for e in mine["events"]] == ["viewed"]
    # Whose profile: the run read the LinkedIn of the member who started it.
    assert mine["events"][0]["yours"] is True and theirs["events"][0]["yours"] is False
    listed_person = next(p for p in listing if p["id"] == person["id"])
    assert listed_person["last_touch"]["kind"] == "viewed"
    assert listed_person["added"]["by"] == "profile viewers"


async def test_a_teammate_counts_a_founders_views_without_asking_anyone(collection_db):
    f = await fixture(collection_db)
    teammate = "user_teammate"
    await f.db.grant_project_membership(project_id=f.project.id, clerk_user_id=teammate)
    cloud = sample()
    run_id = await viewers_run(f, by=teammate, account=USER, connection_requests=False)
    notes = await run_through(work(f, cloud), run_id)
    assert notes["new"] == 4 and notes["total_views"] == 455
    # The founder's LinkedIn was read, so the count and the views are theirs, not the teammate's.
    views = await f.db.pool.fetch(
        "SELECT member, views FROM linkedin_profile_views WHERE project_id=$1", f.project.id
    )
    assert [(row["member"], row["views"]) for row in views] == [(USER, 455)]
    people = {p["fields"]["name"]["text"]: p for p in await records.people(f.db.pool, f.project.id)}
    founders = await records.relationships(f.db.pool, f.project.id, USER)
    assert founders[people["Bob Builder"]["id"]]["state"] == "connected"
    assert await records.relationships(f.db.pool, f.project.id, teammate) == {}
    async with f.db.pool.acquire() as conn:
        seen = await records.person(conn, f.project.id, people["Ada Lovelace"]["id"], viewer=USER)
    assert seen["events"][0]["yours"] is True
    # Counting only: no profile-ID lookups, no acceptances read, no requests from anyone.
    assert [c["kind"] for c in cloud.calls if c["kind"] != "linkedin_viewers"] == []
    assert notes["looked_up"] == 0 and notes["accepted"] == 0
    assert await f.db.pool.fetchval("SELECT count(*) FROM linkedin_requests") == 0
    assert STARTED == []
    rows, _summary = listed(f.storage)
    assert {r["Name"] for r in rows} == set(people)
    summary = await f.db.pool.fetchval(
        "SELECT result_summary FROM workflow_runs WHERE id=$1", UUID(run_id)
    )
    assert summary == "4 new profile views, 4 people new to Tin."

    # The founder's own run next day knows these views: they were read on their account.
    again = await viewers_run(f)
    cloud.calls.clear()
    cloud.now = NOW + timedelta(days=1)
    for page in cloud.pages:
        for item in page:
            item["age"] = {"1h": "1d", "3d": "4d", "2w": "2w"}[item["age"]]
    notes = await run_through(work(f, cloud), again)
    assert notes["new"] == 0
    assert [c["pages"] for c in cloud.calls if c["kind"] == "linkedin_viewers"] == [
        viewers.LATER_PAGES
    ]


def test_only_a_run_on_its_starters_own_linkedin_looks_up_ids_and_reads_acceptances():
    def run(by="founder", **inputs):
        return SimpleNamespace(executor=viewers.KEY, started_by_clerk_user_id=by, input=inputs)

    # The old input changes nothing: a run on the starter's own LinkedIn reads acceptances
    # whatever it says, so a saved workflow that turned requests off still sees who accepted.
    assert viewers.own(run()) and viewers.own(run(connection_requests=True))
    assert viewers.own(run(account="founder"))
    assert viewers.own(run(connection_requests=False))
    # On a teammate's LinkedIn a run only counts.
    assert not viewers.own(run(by="teammate", account="founder", connection_requests=True))
    assert not viewers.own(run(by="teammate", account="founder"))


async def test_a_teammates_run_never_asks_from_the_founders_linkedin(collection_db):
    f = await fixture(collection_db)
    teammate = "user_teammate"
    await f.db.grant_project_membership(project_id=f.project.id, clerk_user_id=teammate)
    cloud = sample()
    run_id = await viewers_run(f, by=teammate, account=USER, connection_requests=True)
    await run_through(work(f, cloud), run_id)
    assert [c["kind"] for c in cloud.calls if c["kind"] != "linkedin_viewers"] == []
    assert await f.db.pool.fetchval("SELECT count(*) FROM linkedin_requests") == 0
    assert await f.db.pool.fetchval("SELECT count(*) FROM linkedin_sending") == 0
    assert STARTED == []


def stubs(calls, reads):
    @activity.defn(name="linkedin_viewers_prepare")
    async def prepare(run_id):
        calls.append("prepare")

    @activity.defn(name="linkedin_viewers_read")
    async def read(control):
        calls.append(("read", control["read"]))
        return reads[control["read"]]

    @activity.defn(name="linkedin_viewers_score")
    async def score(run_id):
        calls.append("score")

    @activity.defn(name="linkedin_viewers_ids")
    async def ids(run_id):
        calls.append("ids")
        return {"looked_up": 2, "reason": None}

    @activity.defn(name="linkedin_viewers_accepted")
    async def accepted(run_id):
        calls.append("accepted")
        return {"outcome": "read", "accepted": 1}

    @activity.defn(name="linkedin_requests_withdraw")
    async def withdraw(control):
        calls.append(("withdraw", control["read"]))
        return {"withdrawn": 12 if control["read"] == 0 else 3, "more": control["read"] == 0}

    @activity.defn(name="linkedin_viewers_publish")
    async def publish(control):
        calls.append(("publish", control["notes"]))

    @activity.defn(name="linkedin_viewers_failure")
    async def failure(argument):
        raise AssertionError("The run must not fail")

    return [prepare, read, score, ids, accepted, withdraw, publish, failure]


def outcome(*, new=5, more=True, kind="read", reason=None):
    return {
        "outcome": kind,
        "reason": reason,
        "people": new,
        "new": new,
        "anonymous": 1,
        "pages": 10,
        "total_views": 455,
        "more": more,
    }


@pytest.mark.parametrize(
    ("reads", "expected"),
    [
        # Reads go on while they find someone new and LinkedIn has more, up to three.
        ([outcome(), outcome(), outcome()], [0, 1, 2]),
        # A read with nobody new means the rest is older: stop there.
        ([outcome(), outcome(new=0), outcome()], [0, 1]),
        ([outcome(more=False), outcome(), outcome()], [0]),
        # LinkedIn objecting stops reading, and the lookups wait for the next run.
        ([outcome(), outcome(kind="stopped", reason="rate_limited", new=0), outcome()], [0, 1]),
    ],
)
async def test_the_workflow_reads_until_nobody_new_and_keeps_only_counts(reads, expected):
    calls = []
    async with await WorkflowEnvironment.start_time_skipping() as env:
        queue, run_id = f"viewers-{uuid4()}", str(uuid4())
        async with Worker(
            env.client,
            task_queue=queue,
            workflows=[LinkedInProfileViewersWorkflow],
            activities=stubs(calls, reads),
        ):
            handle = await env.client.start_workflow(
                LinkedInProfileViewersWorkflow.run,
                run_id,
                id=f"{viewers.KEY}:{run_id}",
                task_queue=queue,
            )
            await handle.result()
            history = await handle.fetch_history()
    await Replayer(workflows=[LinkedInProfileViewersWorkflow]).replay_workflow(history)
    assert [c[1] for c in calls if isinstance(c, tuple) and c[0] == "read"] == expected
    stopped = any(r["outcome"] == "stopped" for r in reads[: len(expected)])
    # Who accepted is read after the lookups, unless LinkedIn objected.
    assert ("ids" in calls) is not stopped and ("accepted" in calls) is not stopped
    # Old requests are withdrawn after that, a dozen at a time while a full read went through.
    withdrawn = [c[1] for c in calls if isinstance(c, tuple) and c[0] == "withdraw"]
    assert withdrawn == ([] if stopped else [0, 1])
    notes = next(c[1] for c in calls if isinstance(c, tuple) and c[0] == "publish")
    assert notes.get("accepted") == (None if stopped else 1)
    assert notes["new"] == sum(reads[i]["new"] for i in expected) and notes["total_views"] == 455
    # History holds counts only: no names, headlines or LinkedIn's next-page request.
    events = json.dumps([e.to_json() if hasattr(e, "to_json") else str(e) for e in history.events])
    assert PAGINATION not in events


def test_a_view_dates_as_exactly_as_linkedin_says():
    read = NOW
    assert viewers.viewed_when({"age": "3h"}, read) == (read - timedelta(hours=3), 1)
    assert viewers.viewed_when({"age": "2w"}, read) == (read - timedelta(weeks=2), 4)
    assert viewers.viewed_when({"age": "1mo"}, read) == (read - timedelta(days=30), 15)
    exact = NOW - timedelta(minutes=7)
    assert viewers.viewed_when({"viewed_at": exact.isoformat()}, read) == (exact, 1)
