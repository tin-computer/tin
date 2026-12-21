"""Timing for Campaigns UX 15 (not collected by pytest: run by hand with -s).

A Cruvo-sized synthetic project: 5,000 people, two campaigns with 1,150 people, 350 requests
that went out, and the sender's inbox with 183 one-to-one threads and 697 messages.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from test_connection_collection import USER
from test_connection_collection import collection_db as collection_db
from test_linkedin_engagers import fixture, member

from tin_lite import campaigns
from tin_lite import people_records as records

pytestmark = pytest.mark.asyncio


async def seed(f):
    db, pid = f.db, f.project.id
    now = datetime.now(UTC)
    async with db.pool.acquire() as conn:
        await records.ensure_fields(conn, pid)
        ids = [uuid4() for _ in range(5000)]
        await conn.executemany(
            "INSERT INTO records (id, project_id, type, source) VALUES ($1, $2, 'person', 'test')",
            [(i, pid) for i in ids],
        )
        await conn.executemany(
            "INSERT INTO record_identifiers (project_id, kind, value, record_id) "
            "VALUES ($1, $2, $3, $4)",
            [(pid, "linkedin_member", member(n), i) for n, i in enumerate(ids)]
            + [(pid, "linkedin_slug", f"person-{n}", i) for n, i in enumerate(ids)],
        )
        await conn.executemany(
            "INSERT INTO record_values (project_id, record_id, field, value_text, set_by_kind,"
            " set_by) VALUES ($1, $2, 'name', $3, 'run', 'test')",
            [(pid, i, f"Person {n}") for n, i in enumerate(ids)],
        )
        made = []
        for name, people in (("warm: 2nd degree", ids[:400]), ("universe", ids[400:1150])):
            cid = await campaigns.create(conn, pid, name=name, sender=USER, member=USER)
            await campaigns.save_steps(
                conn, pid, cid, [{"kind": "connection_request", "body": "Hi"}], member=USER
            )
            batch = uuid4()
            await conn.execute(
                "INSERT INTO linkedin_request_batches (id, project_id, member, status,"
                " campaign_id) VALUES ($1, $2, $3, 'approved', $4)",
                batch,
                pid,
                USER,
                cid,
            )
            await conn.executemany(
                "INSERT INTO campaign_enrollments (id, project_id, record_id, campaign_id,"
                " enrolled_by_kind, enrolled_by, reason) VALUES ($1, $2, $3, $4, 'run', 'x', '')",
                [(uuid4(), pid, i, cid) for i in people],
            )
            sent = people[: len(people) * 350 // 1150]
            await conn.executemany(
                "INSERT INTO linkedin_requests (id, project_id, batch_id, record_id, member,"
                " target, status, queued_at, sent_at, note) VALUES ($1, $2, $3, $4, $5, $6,"
                " $7, $8, $8, 'Hi')",
                [
                    (uuid4(), pid, batch, i, USER, member(ids.index(i)),
                     "accepted" if n % 3 else "sent", now - timedelta(days=20))
                    for n, i in enumerate(sent)
                ],
            )  # fmt: skip
            made.append(cid)
        # 183 threads: 150 with people whose request went out (every third by slug alone),
        # 33 with strangers; 697 messages.
        threads = []
        for n in range(183):
            index = n * 2 if n < 150 else 9000 + n
            person = {"member": None if n % 3 == 0 else member(index), "slug": f"person-{index}"}
            threads.append((f"t{n}", person))
        await conn.executemany(
            "INSERT INTO linkedin_inbox_conversations (project_id, member, conversation_id, url,"
            " participants, last_activity_at) VALUES ($1, $2, $3, 'https://x', $4::jsonb, $5)",
            [(pid, USER, t, json.dumps([p]), now) for t, p in threads],
        )
        await conn.executemany(
            "INSERT INTO linkedin_inbox_messages (project_id, member, conversation_id,"
            " message_id, created_at, direction, body) VALUES ($1, $2, $3, $4, $5, $6, 'x')",
            [
                (pid, USER, f"t{m % 183}", f"m{m}", now - timedelta(hours=m),
                 "inbound" if m % 2 else "outbound")
                for m in range(697)
            ],
        )  # fmt: skip
        await conn.execute("ANALYZE")
    return made


async def test_time_the_campaigns_list(collection_db):
    f = await fixture(collection_db)
    made = await seed(f)
    pid = f.project.id

    async def old():
        async with f.db.pool.acquire() as conn:
            return {c: campaigns.numbers(await campaigns.people(conn, pid, c)) for c in made}

    async def new():
        async with f.db.pool.acquire() as conn:
            rows = await campaigns.people_of(conn, pid, made)
        return {c: campaigns.numbers([r for r in rows if r["campaign_id"] == c]) for c in made}

    async def timed(label, read):
        start = time.perf_counter()
        found = await read()
        print(f"{label}: {time.perf_counter() - start:.2f}s {found}")
        return found

    print()
    with_index = await timed("old path, with the new index", old)
    await f.db.pool.execute("DROP INDEX record_identifiers_lower_value")
    without = await timed("old path, without the index (before)", old)
    await f.db.pool.execute(
        "CREATE INDEX record_identifiers_lower_value ON record_identifiers "
        "(project_id, kind, lower(value))"
    )
    await f.db.pool.execute("ANALYZE")
    after = await timed("new path, one query (after)", new)
    assert without == with_index == after
