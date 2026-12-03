"""A client's X List seeded by intel.sources_seed's agent: only for a client an operator set up,
once per client and at most one a day across Tin, created once, added one account at a time and
stopped at the first sign of trouble."""

from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import UUID

import pytest
from disposable_db import migrated_database
from intel_fixtures import project, run

from tin_lite import intel_store, intel_x_seed
from tin_lite.intel_sources_tools import PROVIDER, SEED_CAPABILITY, Refused
from tin_lite.x_web import XWebError

LIST = "2125213001850495223"
SETTINGS = SimpleNamespace(
    x_web_auth_token="auth",  # noqa: S106 — a fake session
    x_web_ct0="ct0",
    task_queue="tin-lite",
)


@pytest.fixture
async def db():
    async with migrated_database(max_size=5) as database:
        yield database


class Temporal:
    def __init__(self) -> None:
        self.started = []

    async def start_workflow(self, name, arg, *, id, task_queue):
        self.started.append((name, arg, id))


class Grants:
    """The real pool, with the run's grant faked."""

    def __init__(self, db, *, project_id, run_id, capabilities=(SEED_CAPABILITY,)) -> None:
        self.pool = db.pool
        self.grant = SimpleNamespace(
            provider_key=PROVIDER, project_id=project_id, run_id=run_id, capabilities=capabilities
        )

    async def authorize_run_tool_grant(self, *, token, capability=None):
        if capability is not None and capability not in self.grant.capabilities:
            return None
        return self.grant


async def managed(db, name="Acme"):
    """A client an operator set up with tin-lite intel-channel, and a run of the workflow."""
    project_id = await project(db, name)
    await db.pool.execute(
        "INSERT INTO intel_projects (project_id, slack_channel_id, slack_channel_name) "
        "VALUES ($1, 'C0TEST', 'acme')",
        project_id,
    )
    run_id = await run(db, project_id, "intel.sources_seed")
    temporal = Temporal()
    runtime = SimpleNamespace(
        database=Grants(db, project_id=project_id, run_id=run_id), temporal=temporal
    )
    return project_id, runtime, temporal


async def ask(runtime, *, list_name="Acme market", user_ids=("11", "12", "13")):
    return await intel_x_seed.request(
        runtime,
        SETTINGS,
        token="t",  # noqa: S106 — a test grant
        list_name=list_name,
        user_ids=list(user_ids),
    )


async def seed_row(db, project_id):
    return await db.pool.fetchrow("SELECT * FROM intel_x_seeds WHERE project_id = $1", project_id)


class Writer:
    def __init__(self, *, create=LIST, fail_on=None) -> None:
        self.create = create
        self.fail_on = fail_on or {}
        self.calls = []

    async def create_list(self, name, description=""):
        self.calls.append(("create", name))
        if isinstance(self.create, XWebError):
            raise self.create
        return self.create

    async def add_member(self, list_id, user_id):
        self.calls.append(("add", list_id, user_id))
        if user_id in self.fail_on:
            raise self.fail_on[user_id]


def activities(db, writer):
    return intel_x_seed.IntelXSeedActivities(
        database=db, settings=SETTINGS, writer_factory=lambda settings: writer
    )


async def test_a_managed_client_records_the_seeding_and_starts_it(db):
    project_id, runtime, temporal = await managed(db)
    answer = await ask(runtime, user_ids=("11", "12", "11"))
    assert answer["status"] == "seeding" and answer["accounts"] == 2
    row = await seed_row(db, project_id)
    assert row["status"] == "creating" and list(row["user_ids"]) == ["11", "12"]
    [(name, arg, workflow_id)] = temporal.started
    assert name == "intel.x_list_seed" and arg == str(row["id"])
    assert workflow_id.startswith(f"intel-x-seed:{row['id']}:")


async def test_a_client_an_operator_didnt_set_up_cannot_seed(db):
    project_id = await project(db, "Stranger")
    run_id = await run(db, project_id, "intel.sources_seed")
    runtime = SimpleNamespace(
        database=Grants(db, project_id=project_id, run_id=run_id), temporal=Temporal()
    )
    with pytest.raises(Refused, match="operator set up"):
        await ask(runtime)
    # A grant without the seed capability is refused the same way.
    _, runtime, _ = await managed(db)
    runtime.database.grant.capabilities = ()
    with pytest.raises(Refused, match="operator set up"):
        await ask(runtime)


async def test_a_client_with_a_list_or_a_seeding_cannot_seed_again(db):
    project_id, runtime, _ = await managed(db)
    await intel_store.set_x_list(db.pool, project_id=project_id, list_id=LIST)
    with pytest.raises(Refused, match="already reads X List"):
        await ask(runtime)
    other_id, other, _ = await managed(db, "Other")
    await ask(other)
    await db.pool.execute("UPDATE intel_x_seeds SET day = day - 1")
    with pytest.raises(Refused, match="already being seeded"):
        await ask(other)


async def test_one_seeding_a_day_across_every_client(db):
    _, first, _ = await managed(db, "First")
    second_id, second, temporal = await managed(db, "Second")
    await ask(first)
    with pytest.raises(Refused, match="today"):
        await ask(second)
    assert temporal.started == [] and await seed_row(db, second_id) is None


@pytest.mark.parametrize(
    ("user_ids", "match"),
    [((), "1 to 119"), (("@jdoe",), "numeric ID"), (tuple(str(i) for i in range(120)), "119")],
)
async def test_accounts_are_checked_before_anything_is_recorded(db, user_ids, match):
    project_id, runtime, _ = await managed(db)
    with pytest.raises(Refused, match=match):
        await ask(runtime, user_ids=user_ids)
    with pytest.raises(Refused, match="list_name"):
        await ask(runtime, list_name="A" * 26)
    assert await seed_row(db, project_id) is None


async def test_create_pins_the_list_and_adds_each_account_once(db):
    project_id, runtime, _ = await managed(db)
    await ask(runtime)
    seed_id = str((await seed_row(db, project_id))["id"])
    writer = Writer()
    steps = activities(db, writer)
    assert await steps.create(seed_id) == {"status": "adding", "list_id": LIST}
    assert (await intel_store.client_setup(db.pool, project_id))["x_list_id"] == LIST
    # A second start never creates a second List.
    assert await steps.create(seed_id) == {"status": "adding"}
    statuses = [(await steps.add(seed_id))["status"] for _ in range(3)]
    assert statuses == ["adding", "adding", "done"]
    assert writer.calls == [
        ("create", "Acme market"),
        ("add", LIST, "11"),
        ("add", LIST, "12"),
        ("add", LIST, "13"),
    ]
    row = await seed_row(db, project_id)
    assert row["status"] == "done" and row["added"] == 3
    assert await steps.add(seed_id) == {"status": "done"}


async def test_a_lost_create_answer_is_unknown_and_never_sent_again(db):
    project_id, runtime, _ = await managed(db)
    await ask(runtime)
    seed_id = str((await seed_row(db, project_id))["id"])
    writer = Writer(create=XWebError("unknown", "no answer"))
    steps = activities(db, writer)
    assert await steps.create(seed_id) == {"status": "unknown"}
    assert await steps.create(seed_id) == {"status": "unknown"}
    assert writer.calls == [("create", "Acme market")]
    assert (await intel_store.client_setup(db.pool, project_id))["x_list_id"] is None
    message = await intel_x_seed.resume(db, Temporal(), SETTINGS, project_id)
    assert "check @tincomputer's Lists" in message


async def test_a_refused_account_is_skipped_and_trouble_stops_the_seeding(db):
    project_id, runtime, _ = await managed(db)
    await ask(runtime)
    seed_id = str((await seed_row(db, project_id))["id"])
    writer = Writer(
        fail_on={
            "11": XWebError("refused", "user not found"),
            "12": XWebError("rate_limited", "slow down"),
        }
    )
    steps = activities(db, writer)
    await steps.create(seed_id)
    assert await steps.add(seed_id) == {"status": "adding"}
    assert await steps.add(seed_id) == {"status": "stopped"}
    row = await seed_row(db, project_id)
    assert row["added"] == 1 and json.loads(row["refused"])[0]["user_id"] == "11"
    assert row["reason"].startswith("add rate_limited")
    # Stopped means stopped: no further writes until an operator continues it.
    assert await steps.add(seed_id) == {"status": "stopped"}
    assert writer.calls[-1] == ("add", LIST, "12")
    # The operator continues it on a later day; it resends the account it stopped at.
    await db.pool.execute("UPDATE intel_x_seeds SET day = day - 1 WHERE id = $1", UUID(seed_id))
    temporal = Temporal()
    message = await intel_x_seed.resume(db, temporal, SETTINGS, project_id)
    assert message == "continuing: 2 accounts left to add to 'Acme market'"
    assert len(temporal.started) == 1
    writer.fail_on = {}
    assert [(await steps.add(seed_id))["status"] for _ in range(2)] == ["adding", "done"]


async def test_resume_waits_for_a_day_no_other_client_seeded(db):
    first_id, first, _ = await managed(db, "First")
    await ask(first)
    await db.pool.execute("UPDATE intel_x_seeds SET day = day - 1, status = 'stopped'")
    _, second, _ = await managed(db, "Second")
    await ask(second)
    temporal = Temporal()
    message = await intel_x_seed.resume(db, temporal, SETTINGS, first_id)
    assert "try again tomorrow" in message and temporal.started == []
