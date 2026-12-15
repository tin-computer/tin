"""A slot handing over moves to a small database pool and closes the large one."""

from __future__ import annotations

import asyncio

import pytest

from tin_lite import db


class FakePool:
    def __init__(self, max_size: int) -> None:
        self.max_size = max_size
        self.closed = asyncio.Event()

    async def close(self) -> None:
        self.closed.set()


@pytest.fixture
def pools(monkeypatch: pytest.MonkeyPatch) -> list[FakePool]:
    made: list[FakePool] = []

    async def create_pool(dsn: str, *, min_size: int, max_size: int, init=None) -> FakePool:
        made.append(FakePool(max_size))
        return made[-1]

    monkeypatch.setattr(db.asyncpg, "create_pool", create_pool)
    monkeypatch.setattr(db, "RETIRING_POOL_GRACE_SECONDS", 0)
    return made


def test_retiring_serves_from_a_small_pool_and_closes_the_large_one(pools):
    async def scenario() -> None:
        database = db.Database("postgresql://x", pool_max=10)
        await database.connect()
        large = database.pool
        await database.retire_to()
        assert database.pool is not large
        assert database.pool.max_size == db.RETIRING_POOL_MAX
        await asyncio.wait_for(large.closed.wait(), timeout=1)
        assert not database.pool.closed.is_set()

        # The SIGTERM after a hand-over drains again: nothing more changes.
        small = database.pool
        await database.retire_to()
        assert database.pool is small
        assert len(pools) == 2

    asyncio.run(scenario())


def test_a_pool_already_small_or_not_connected_stays(pools):
    async def scenario() -> None:
        intake = db.Database("postgresql://x", pool_max=db.RETIRING_POOL_MAX)
        await intake.retire_to()  # not connected yet: nothing to retire
        await intake.connect()
        own = intake.pool
        await intake.retire_to()
        assert intake.pool is own
        assert len(pools) == 1

    asyncio.run(scenario())


def test_the_deploy_overlap_fits_postgres():
    # Production allows 25 connections with 3 reserved. During a deploy the new app slot
    # (10) and intake slot (3) run beside the retiring ones; leave room for migrations,
    # the replay check and the host's timers.
    usable = 25 - 3
    overlap = 10 + db.RETIRING_POOL_MAX + 3 + 3
    assert overlap <= usable - 3
