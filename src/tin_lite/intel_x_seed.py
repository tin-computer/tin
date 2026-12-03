"""A client's X List, created and seeded by intel.sources_seed's agent through Tin's own X.

The agent finds the accounts and calls `seed_x_list` once (run_tools). Tin then:

1. records the seeding (`intel_x_seeds`) before anything reaches X. A client gets one List, and
   Tin seeds at most one List a UTC day across every client, because each seeding is a burst of
   writes on the one @tincomputer session that reads every client's daily X;
2. starts `intel.x_list_seed`, which creates the private List (one attempt: CreateList isn't
   idempotent, so an answer that never came is `unknown`), pins it for the client so its daily
   brief reads it, then adds the accounts one at a time, far apart;
3. stops at the first sign of trouble (a rate limit, a session problem, X's client changed) and
   records why. `tin-lite intel-x-seed <project>` continues it on a later day.

Only a client an operator set up (an `intel_projects` row, made by `tin-lite intel-channel`) can
seed, and only when it has no List yet: a List is read through Tin's own X for that client.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import asyncpg
from temporalio import activity

from tin_lite import intel_store, x_web, x_web_lists
from tin_lite.intel_sources_tools import PROVIDER, SEED_CAPABILITY, Refused
from tin_lite.intel_x_seed_flow import GAP_SECONDS, MAX_ACCOUNTS, WORKFLOW_NAME

logger = logging.getLogger(__name__)

NAME_MAX = x_web_lists.NAME_MAX
USER_ID = re.compile(r"^[0-9]{1,19}$")

NOT_MANAGED = (
    "Tin seeds an X List only for a client an operator set up; leave the accounts in "
    "x-candidates.json"
)


def workflow_id(seed_id: UUID | str, day: str) -> str:
    return f"intel-x-seed:{seed_id}:{day}"


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


async def blocker(conn, project_id: UUID) -> str | None:
    """Why this project can't seed a List, or None."""
    setup = await intel_store.client_setup(conn, project_id)
    if setup is None:
        return NOT_MANAGED
    if setup.get("x_list_id"):
        return (
            f"this client already reads X List {setup['x_list_id']}; Tin seeds a client's List "
            "once, so leave the accounts in x-candidates.json"
        )
    seeded = await conn.fetchrow(
        "SELECT status, list_id FROM intel_x_seeds WHERE project_id = $1", project_id
    )
    if seeded is not None:
        return (
            f"this client's List is already being seeded ({seeded['status']}); leave the "
            "accounts in x-candidates.json"
        )
    return None


def _accounts(value: Any) -> list[str]:
    if not isinstance(value, list) or not value:
        raise Refused(f"user_ids must list 1 to {MAX_ACCOUNTS} X account IDs (digits)")
    found: list[str] = []
    for item in value:
        if not isinstance(item, str) or not USER_ID.match(item):
            raise Refused("every user_id is the account's numeric ID from search_x's author id")
        if item not in found:
            found.append(item)
    if len(found) > MAX_ACCOUNTS:
        raise Refused(f"a client's List holds at most {MAX_ACCOUNTS} accounts; keep the strongest")
    return found


async def request(runtime, settings, *, token: str, list_name: Any, user_ids: Any) -> dict:
    """The agent's one call: record the seeding and start it. Returns at once; Tin creates the
    List and adds the accounts after the run, over about half an hour."""
    database = runtime.database
    grant = await database.authorize_run_tool_grant(token=token, capability=SEED_CAPABILITY)
    if grant is None or grant.provider_key != PROVIDER:
        raise Refused(NOT_MANAGED)
    if not x_web.configured(settings):
        raise Refused("Tin's X session isn't set up here; leave the accounts in x-candidates.json")
    if not isinstance(list_name, str) or not 0 < len(list_name.strip()) <= NAME_MAX:
        raise Refused(f"list_name must be 1 to {NAME_MAX} characters, like '<Client> market'")
    accounts = _accounts(user_ids)
    seed_id = uuid4()
    day = _today()
    async with database.pool.acquire() as conn, conn.transaction():
        if reason := await blocker(conn, grant.project_id):
            raise Refused(reason)
        try:
            await conn.execute(
                """INSERT INTO intel_x_seeds (id, project_id, run_id, day, list_name, user_ids)
                   VALUES ($1, $2, $3, $4::date, $5, $6)""",
                seed_id,
                grant.project_id,
                grant.run_id,
                datetime.fromisoformat(day).date(),
                list_name.strip(),
                accounts,
            )
        except asyncpg.UniqueViolationError as exc:
            if "day" in str(exc.constraint_name or ""):
                raise Refused(
                    "Tin already seeded another client's X List today (one a day keeps Tin's "
                    "X account safe); leave the accounts in x-candidates.json and an operator "
                    "seeds it on a later day"
                ) from None
            raise Refused("this client's List is already being seeded") from None
    await runtime.temporal.start_workflow(
        WORKFLOW_NAME,
        str(seed_id),
        id=workflow_id(seed_id, day),
        task_queue=settings.task_queue,
    )
    minutes = round(len(accounts) * sum(GAP_SECONDS) / 2 / 60)
    return {
        "status": "seeding",
        "list_name": list_name.strip(),
        "accounts": len(accounts),
        "note": (
            f"Tin creates the private List and adds the accounts over about {minutes} minutes, "
            "after your run if need be; nothing more is needed from you"
        ),
    }


class IntelXSeedActivities:
    """The seeding's two steps. Each makes at most one write to X per call and records what it
    did before returning; neither is retried, so no write is ever sent twice by Temporal."""

    def __init__(self, *, database, settings, writer_factory=None) -> None:
        self.db = database
        self.settings = settings
        self._writer = writer_factory or x_web_lists.writer

    async def _row(self, seed_id: str):
        return await self.db.pool.fetchrow(
            "SELECT * FROM intel_x_seeds WHERE id = $1", UUID(seed_id)
        )

    async def _set(self, seed_id: str, *, status: str, reason: str | None) -> None:
        await self.db.pool.execute(
            "UPDATE intel_x_seeds SET status = $2, reason = $3, updated_at = now() WHERE id = $1",
            UUID(seed_id),
            status,
            reason,
        )

    @activity.defn(name="intel_x_seed_create")
    async def create(self, seed_id: str) -> dict:
        """Create and pin the List when it isn't yet; the seeding's status either way."""
        # Recorded as sent before X is asked: a retry or a second start never creates twice.
        claimed = await self.db.pool.fetchrow(
            """UPDATE intel_x_seeds SET status = 'unknown',
                   reason = 'X was asked to create the List and no answer was recorded',
                   updated_at = now()
               WHERE id = $1 AND status = 'creating' AND list_id IS NULL
               RETURNING list_name, project_id""",
            UUID(seed_id),
        )
        if claimed is None:
            row = await self._row(seed_id)
            return {"status": row["status"] if row else "stopped"}
        writer = self._writer(self.settings)
        if writer is None:
            await self._set(seed_id, status="stopped", reason="Tin's X session isn't set up")
            return {"status": "stopped"}
        try:
            list_id = await writer.create_list(
                claimed["list_name"], "Tin's daily market reading for this client"
            )
        except x_web.XWebError as exc:
            # Only an answer that never came may have created it; everything else didn't.
            status = "unknown" if exc.kind == "unknown" else "stopped"
            await self._set(seed_id, status=status, reason=f"create {exc.kind}: {exc}"[:300])
            logger.warning("intel x seed %s: create %s", seed_id, exc.kind)
            return {"status": status}
        async with self.db.pool.acquire() as conn, conn.transaction():
            await conn.execute(
                """UPDATE intel_x_seeds SET list_id = $2, status = 'adding', reason = NULL,
                       updated_at = now() WHERE id = $1""",
                UUID(seed_id),
                list_id,
            )
            # The client's daily brief reads it from now on, as members arrive.
            await intel_store.set_x_list(conn, project_id=claimed["project_id"], list_id=list_id)
        return {"status": "adding", "list_id": list_id}

    @activity.defn(name="intel_x_seed_add")
    async def add(self, seed_id: str) -> dict:
        """Add the next account; the seeding's status after it."""
        row = await self._row(seed_id)
        if row is None or row["status"] != "adding":
            return {"status": row["status"] if row else "stopped"}
        index = row["added"]
        if index >= len(row["user_ids"]):
            await self._set(seed_id, status="done", reason=None)
            return {"status": "done"}
        writer = self._writer(self.settings)
        if writer is None:
            await self._set(seed_id, status="stopped", reason="Tin's X session isn't set up")
            return {"status": "stopped"}
        user_id = row["user_ids"][index]
        try:
            await writer.add_member(row["list_id"], user_id)
        except x_web.XWebError as exc:
            if exc.kind == "refused":
                # X won't add this one account (gone, protected, blocks Tin): skip it.
                await self.db.pool.execute(
                    """UPDATE intel_x_seeds SET added = added + 1,
                           refused = refused || jsonb_build_array(
                               jsonb_build_object('user_id', $2::text, 'reason', $3::text)),
                           updated_at = now()
                       WHERE id = $1 AND added = $4""",
                    UUID(seed_id),
                    user_id,
                    str(exc)[:200],
                    index,
                )
                return {"status": "adding"}
            # Anything else is the account or X itself: stop, never push through it. Adding a
            # member twice is harmless, so a continuation resends this one.
            await self._set(seed_id, status="stopped", reason=f"add {exc.kind}: {exc}"[:300])
            logger.warning("intel x seed %s: stopped at %d (%s)", seed_id, index, exc.kind)
            return {"status": "stopped"}
        await self.db.pool.execute(
            "UPDATE intel_x_seeds SET added = added + 1, updated_at = now() "
            "WHERE id = $1 AND added = $2",
            UUID(seed_id),
            index,
        )
        if index + 1 >= len(row["user_ids"]):
            await self._set(seed_id, status="done", reason=None)
            return {"status": "done"}
        return {"status": "adding"}


def activities_of(instance: IntelXSeedActivities) -> list:
    return [instance.create, instance.add]


async def resume(database, temporal, settings, project_id: UUID) -> str:
    """Operator-only: continue a client's stopped seeding today, if no other seeding has. A
    seeding stopped before X created its List starts over from creating it; one whose create
    got no answer (`unknown`) needs an operator to look at @tincomputer's Lists first."""
    row = await database.pool.fetchrow(
        "SELECT * FROM intel_x_seeds WHERE project_id = $1", project_id
    )
    if row is None:
        return "this client has no X List seeding; run intel.sources_seed"
    if row["status"] == "done":
        return f"done: List {row['list_id']} has its {row['added']} accounts"
    if row["status"] == "unknown":
        return (
            "X may or may not have created the List: check @tincomputer's Lists, then pin it "
            "with tin-lite intel-x-list and set this seeding's list_id, or delete the row"
        )
    day = _today()
    status = "adding" if row["list_id"] else "creating"
    try:
        await database.pool.execute(
            """UPDATE intel_x_seeds SET day = $2::date, status = $3, reason = NULL,
                   updated_at = now() WHERE id = $1""",
            row["id"],
            datetime.fromisoformat(day).date(),
            status,
        )
    except asyncpg.UniqueViolationError:
        return "another client's List was seeded today; try again tomorrow (UTC)"
    await temporal.start_workflow(
        WORKFLOW_NAME,
        str(row["id"]),
        id=workflow_id(row["id"], day),
        task_queue=settings.task_queue,
    )
    left = len(row["user_ids"]) - row["added"]
    return f"continuing: {left} accounts left to add to '{row['list_name']}'"
