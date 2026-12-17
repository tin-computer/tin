"""How far each member is from a person on LinkedIn, and who they know in common.

`record_degrees` holds one row per person and member: 1st, 2nd or 3rd degree, and for a 2nd
degree the mutual connections the read showed. `set_degree` is the only writer; every read that
already sees a degree calls it (the connections collection, an RB2B warm path, the connections
export, an accepted request, a reaction's or a profile view's badge). Nothing here reads
LinkedIn.

The newest read wins. A read that shows the same degree with less (no count, no names) keeps
what an earlier read found; a changed degree drops the earlier mutual connections, which were
another degree's.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

DEGREES = (1, 2, 3)
# LinkedIn's badge, as the reads that parse it return it.
BADGES = {"1st": 1, "2nd": 2, "3rd": 3}
LABELS = {1: "1st", 2: "2nd", 3: "3rd"}
SOURCES = (
    "connections_collect",
    "rb2b_warm",
    "linkedin_connections",
    "request_accepted",
    "profile_read",
    "tag",
)
MUTUALS = 10
NAME_LIMIT = 200
URL_LIMIT = 500
COUNT_LIMIT = 100_000
PROVIDER = "network.linkedin"
# A tag the team wrote by hand: "2nd-degree · Jake". Migration 120 reads the same shape.
TAG = re.compile(r"^([123])(?:st|nd|rd)[ -]degree\s*[·•:|/–—-]\s*(\S+)$", re.I)


def closest_sql(record: str = "r.id") -> str:
    """SQL for a person's closest degree across members (1, 2, 3 or NULL), to filter or sort a
    list by: `{closest_sql()} = 2`, `ORDER BY {closest_sql()} ASC NULLS LAST`. `record` is the
    SQL for the record's id; pass only your own text, never a caller's."""

    return f"(SELECT min(d.degree) FROM record_degrees d WHERE d.record_id = {record})"  # noqa: S608


CLOSEST = closest_sql()


def _key(name: str) -> str:
    return " ".join(name.split()).lower()


def _mutuals(mutuals) -> list[dict[str, Any]]:
    """Up to ten mutual connections as {name, profile_url?, record_id?}, each name once."""

    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for mutual in mutuals or []:
        if isinstance(mutual, str):
            mutual = {"name": mutual}
        if not isinstance(mutual, dict) or not isinstance(mutual.get("name"), str):
            continue
        name = " ".join(mutual["name"].split())[:NAME_LIMIT]
        if not name or _key(name) in seen:
            continue
        seen.add(_key(name))
        entry: dict[str, Any] = {"name": name}
        url = mutual.get("profile_url")
        if isinstance(url, str) and url.startswith("https://") and len(url) <= URL_LIMIT:
            entry["profile_url"] = url
        if mutual.get("record_id"):
            entry["record_id"] = str(mutual["record_id"])
        found.append(entry)
        if len(found) == MUTUALS:
            break
    return found


async def mutual_records(conn, project_id: UUID, member: str, names) -> dict[str, UUID]:
    """The member's own connections in People with exactly these names, by lowercased name. A
    mutual connection is the member's connection, so a name only one of them has is that
    person; a name two share is left out."""

    wanted = sorted({_key(name) for name in names if isinstance(name, str) and name.strip()})
    if not wanted:
        return {}
    rows = await conn.fetch(
        """SELECT lower(v.value_text) AS name, min(x.record_id::text) AS record_id
           FROM record_relationships x
           JOIN records r ON r.id = x.record_id AND r.merged_into IS NULL
           JOIN record_values v ON v.record_id = x.record_id AND v.field = 'name'
           WHERE x.project_id = $1 AND x.member = $2 AND x.state = 'connected'
             AND lower(v.value_text) = ANY($3::text[])
           GROUP BY 1 HAVING count(*) = 1""",
        project_id,
        member,
        wanted,
    )
    return {row["name"]: UUID(row["record_id"]) for row in rows}


async def set_degree(
    conn,
    project_id: UUID,
    record_id: UUID,
    member: str,
    degree: int,
    *,
    source: str,
    mutual_count: int | None = None,
    mutuals=None,
    read_at: datetime | None = None,
    known: dict[str, UUID] | None = None,
) -> bool:
    """Record a member's degree with a person, as one read saw it; returns whether the row
    changed. `mutuals` are names or {name, profile_url, record_id}; a mutual without a
    record_id gets the one of the member's connection with that name (`known` from
    `mutual_records` when a caller writes many people, else read here).

    An older read than the row's changes nothing. A read of the same degree keeps the count or
    the names an earlier read found when it brings none; another degree replaces both."""

    if degree not in DEGREES or source not in SOURCES:
        raise ValueError("invalid_degree")
    if not member:
        raise ValueError("invalid_member")
    named = _mutuals(mutuals)
    count = None
    if mutual_count is not None or named:
        count = min(max(int(mutual_count or 0), len(named)), COUNT_LIMIT)
        # A card without a mutual-connections line shows nothing, not that there are none.
        count = count or None
    unresolved = [m["name"] for m in named if "record_id" not in m]
    if unresolved:
        if known is None:
            known = await mutual_records(conn, project_id, member, unresolved)
        for mutual in named:
            match = known.get(_key(mutual["name"]))
            if "record_id" not in mutual and match:
                mutual["record_id"] = str(match)
    target = await conn.fetchval(
        "SELECT COALESCE(merged_into, id) FROM records WHERE project_id = $1 AND id = $2",
        project_id,
        record_id,
    )
    if target is None:
        return False
    return bool(
        await conn.fetchval(
            """INSERT INTO record_degrees (project_id, record_id, member, degree, mutual_count,
                   mutuals, source, read_at)
               VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7, $8)
               ON CONFLICT (record_id, member) DO UPDATE SET
                   degree = EXCLUDED.degree,
                   mutual_count = CASE WHEN EXCLUDED.degree = record_degrees.degree
                       THEN COALESCE(EXCLUDED.mutual_count, record_degrees.mutual_count)
                       ELSE EXCLUDED.mutual_count END,
                   mutuals = CASE WHEN EXCLUDED.degree = record_degrees.degree
                                   AND EXCLUDED.mutuals = '[]'::jsonb
                       THEN record_degrees.mutuals ELSE EXCLUDED.mutuals END,
                   source = EXCLUDED.source, read_at = EXCLUDED.read_at
               WHERE record_degrees.read_at <= EXCLUDED.read_at
               RETURNING true""",
            project_id,
            target,
            member[:200],
            degree,
            count,
            json.dumps(named),
            source,
            read_at or datetime.now(UTC),
        )
    )


async def not_connected(conn, record_id: UUID, member: str) -> bool:
    """A read found the member is not (or no longer) connected to the person: a 1st degree is
    no longer true, and the read doesn't say whether they are 2nd or 3rd."""

    return bool(
        await conn.fetchval(
            "DELETE FROM record_degrees WHERE record_id = $1 AND member = $2 AND degree = 1 "
            "RETURNING true",
            record_id,
            member,
        )
    )


async def merge(conn, survivor: UUID, others: list[UUID]) -> None:
    """Carry degrees across a People merge (people_records._merge): per member, the closer
    degree, then the newer read; the survivor's row when both say the same."""

    await conn.execute(
        """WITH best AS (
               SELECT DISTINCT ON (member) record_id, member FROM record_degrees
               WHERE record_id = $2 OR record_id = ANY($1::uuid[])
               ORDER BY member, degree, read_at DESC, record_id = $2 DESC),
           gone AS (
               DELETE FROM record_degrees d
               WHERE (d.record_id = $2 OR d.record_id = ANY($1::uuid[]))
                 AND NOT EXISTS (SELECT 1 FROM best b
                                 WHERE b.record_id = d.record_id AND b.member = d.member)
               RETURNING 1)
           SELECT count(*) FROM gone""",
        others,
        survivor,
    )
    await conn.execute(
        "UPDATE record_degrees SET record_id = $2 WHERE record_id = ANY($1::uuid[])",
        others,
        survivor,
    )
    # A mutual connection who was one of the merged records is the survivor now.
    await conn.execute(
        """UPDATE record_degrees d SET mutuals = (
               SELECT jsonb_agg(CASE WHEN m->>'record_id' = ANY($1::text[])
                                     THEN m || jsonb_build_object('record_id', $2::text)
                                     ELSE m END ORDER BY n)
               FROM jsonb_array_elements(d.mutuals) WITH ORDINALITY AS e(m, n))
           WHERE d.project_id = (SELECT project_id FROM records WHERE id = $3)
             AND EXISTS (SELECT 1 FROM jsonb_array_elements(d.mutuals) m
                         WHERE m->>'record_id' = ANY($1::text[]))""",
        [str(other) for other in others],
        str(survivor),
        survivor,
    )


async def forget(conn, record_ids: list[UUID]) -> None:
    """Drop a forgotten person's rows (people_records.forget), and their name wherever they
    were someone else's mutual connection."""

    if not record_ids:
        return
    await conn.execute("DELETE FROM record_degrees WHERE record_id = ANY($1::uuid[])", record_ids)
    await conn.execute(
        """UPDATE record_degrees d SET mutuals = COALESCE((
               SELECT jsonb_agg(m ORDER BY n)
               FROM jsonb_array_elements(d.mutuals) WITH ORDINALITY AS e(m, n)
               WHERE NOT (m->>'record_id' = ANY($1::text[]))
                  OR m->>'record_id' IS NULL), '[]'::jsonb)
           WHERE d.project_id = (SELECT project_id FROM records WHERE id = $2)
             AND EXISTS (SELECT 1 FROM jsonb_array_elements(d.mutuals) m
                         WHERE m->>'record_id' = ANY($1::text[]))""",
        [str(record_id) for record_id in record_ids],
        record_ids[0],
    )


# Reads.


def via(degree: int, mutual: str | None, mutual_count: int | None) -> str:
    """The list's words: "1st", "2nd · via Mark Metzgar and 11 others", "2nd · 12 mutual
    connections", "3rd"."""

    label = LABELS[degree]
    if degree != 2:
        return label
    count = int(mutual_count or 0)
    if mutual:
        rest = max(count - 1, 0)
        tail = f" and {rest} other{'' if rest == 1 else 's'}" if rest else ""
        return f"{label} · via {mutual}{tail}"
    if count:
        return f"{label} · {count} mutual connection{'' if count == 1 else 's'}"
    return label


def mutuals_of(value) -> list[dict[str, Any]]:
    value = json.loads(value) if isinstance(value, str) else value
    return [m for m in value or [] if isinstance(m, dict) and m.get("name")]


async def _marks(conn, project_id: UUID, rows) -> tuple[set[str], set[str]]:
    """Who among these rows' mutual connections is a teammate (a project member's own LinkedIn
    name) and who is a customer (their People record says so)."""

    mutuals = [m for row in rows for m in mutuals_of(row["mutuals"])]
    if not mutuals:
        return set(), set()
    teammates = {
        _key(row["name"])
        for row in await conn.fetch(
            """SELECT configuration->'actor'->>'name' AS name FROM integration_connections
               WHERE project_id = $1 AND provider_key = $2
                 AND connected_by_clerk_user_id IS NOT NULL
                 AND configuration->'actor'->>'name' IS NOT NULL""",
            project_id,
            PROVIDER,
        )
    }
    ids = list({UUID(m["record_id"]) for m in mutuals if m.get("record_id")})
    customers: set[str] = set()
    if ids:
        customers = {
            str(row["id"])
            for row in await conn.fetch(
                """SELECT m.id FROM records m
                   JOIN record_values v ON v.record_id = COALESCE(m.merged_into, m.id)
                    AND v.field = 'customer' AND v.value_text = 'yes'
                   WHERE m.project_id = $1 AND m.id = ANY($2::uuid[])""",
                project_id,
                ids,
            )
        }
    return teammates, customers


def _shown(row, teammates: set[str], customers: set[str]) -> dict[str, Any]:
    """One row as the list and the pane read it: a teammate first among the mutual
    connections, then a customer, then the order LinkedIn named them in."""

    mutuals = [
        {
            "name": m["name"],
            "profile_url": m.get("profile_url"),
            "record_id": m.get("record_id"),
            "teammate": _key(m["name"]) in teammates,
            "customer": m.get("record_id") in customers,
        }
        for m in mutuals_of(row["mutuals"])
    ]
    mutuals.sort(key=lambda m: 0 if m["teammate"] else 1 if m["customer"] else 2)
    first = mutuals[0] if mutuals and row["degree"] == 2 else None
    return {
        "degree": row["degree"],
        "label": LABELS[row["degree"]],
        "member": row["member"],
        "mutual_count": row["mutual_count"],
        "mutual_name": first["name"] if first else None,
        "mutual": first,
        "mutuals": mutuals,
        "via": via(row["degree"], first["name"] if first else None, row["mutual_count"]),
        "source": row["source"],
        "read_at": row["read_at"],
    }


async def for_records(
    conn,
    project_id: UUID,
    record_ids: list[UUID],
    *,
    senders: dict[UUID, str] | None = None,
) -> dict[UUID, dict[str, Any]]:
    """Each listed person's degree and "via", in three reads for the whole page. For a person
    in `senders` (their campaign's sender) it is that member's row, with `of_sender` true; a
    person with no sender, or whose sender has no row, gets the closest degree across members
    (then the most mutual connections, then the newest read) with `of_sender` false. A person
    nobody has a degree with is left out. Ids are current records, not merged ones."""

    if not record_ids:
        return {}
    senders = senders or {}
    rows = await conn.fetch(
        """SELECT record_id, member, degree, mutual_count, mutuals, source, read_at
           FROM record_degrees
           WHERE project_id = $1 AND record_id = ANY($2::uuid[])
           ORDER BY record_id, degree, mutual_count DESC NULLS LAST, read_at DESC, member""",
        project_id,
        list(record_ids),
    )
    chosen: dict[UUID, Any] = {}
    for row in rows:
        record_id = row["record_id"]
        mine = senders.get(record_id) == row["member"]
        if record_id not in chosen or mine:
            chosen[record_id] = row
    teammates, customers = await _marks(conn, project_id, list(chosen.values()))
    return {
        record_id: {
            **_shown(row, teammates, customers),
            "of_sender": senders.get(record_id) == row["member"],
        }
        for record_id, row in chosen.items()
    }


async def for_record(conn, project_id: UUID, record_id: UUID) -> list[dict[str, Any]]:
    """Every member's degree with one person, closest first, for the pane."""

    rows = await conn.fetch(
        """SELECT record_id, member, degree, mutual_count, mutuals, source, read_at
           FROM record_degrees WHERE project_id = $1 AND record_id = $2
           ORDER BY degree, mutual_count DESC NULLS LAST, read_at DESC, member""",
        project_id,
        record_id,
    )
    teammates, customers = await _marks(conn, project_id, rows)
    return [_shown(row, teammates, customers) for row in rows]


async def mutual_name(conn, project_id: UUID, record_id: UUID, member: str) -> str | None:
    """Who to name in a message's {mutual_name}: the first mutual connection of this sender
    and lead (a teammate first, then a customer), or None when the sender isn't their 2nd
    degree or no read named anyone."""

    row = await conn.fetchrow(
        """SELECT record_id, member, degree, mutual_count, mutuals, source, read_at
           FROM record_degrees
           WHERE project_id = $1 AND record_id = $2 AND member = $3 AND degree = 2""",
        project_id,
        record_id,
        member,
    )
    if row is None:
        return None
    teammates, customers = await _marks(conn, project_id, [row])
    return _shown(row, teammates, customers)["mutual_name"]


async def from_tags(conn, project_id: UUID, names: dict[str, str]) -> dict[str, int]:
    """One-off, run by hand: turn the team's "2nd-degree · Jake" tags into rows, for tags
    migration 120 couldn't place from the members' LinkedIn names. `names` maps each member to
    their first name (from their Tin account). A first name two members share is skipped, and
    a person the member already has a row for keeps it. The tags stay."""

    by_name: dict[str, list[str]] = {}
    for member, name in names.items():
        by_name.setdefault(_key(name), []).append(member)
    counts = {"tags": 0, "written": 0, "unnamed": 0, "ambiguous": 0}
    rows = await conn.fetch(
        """SELECT COALESCE(r.merged_into, r.id) AS record_id, t.tag, t.added_at
           FROM record_tags t JOIN records r ON r.id = t.record_id
           WHERE t.project_id = $1 AND t.tag ~* '^[123](st|nd|rd)[ -]degree'
           ORDER BY t.added_at""",
        project_id,
    )
    for row in rows:
        match = TAG.match(row["tag"])
        if not match:
            continue
        counts["tags"] += 1
        members = by_name.get(_key(match[2]), [])
        if len(members) != 1:
            counts["ambiguous" if members else "unnamed"] += 1
            continue
        counts["written"] += bool(
            await conn.fetchval(
                """INSERT INTO record_degrees (project_id, record_id, member, degree, source,
                       read_at)
                   VALUES ($1, $2, $3, $4, 'tag', $5)
                   ON CONFLICT (record_id, member) DO NOTHING RETURNING true""",
                project_id,
                row["record_id"],
                members[0],
                int(match[1]),
                row["added_at"],
            )
        )
    return counts
