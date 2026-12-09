"""Work: a project's open work, shared by its members' agents and the /work page.

An item is open, doing (someone is on it now), waiting (on someone, with a reason), done (with
a result) or dropped (with a reason). Agents read and change items over MCP (list_work, add_work,
update_work) and people on the /work page; both go through this service, which checks project
membership and records every change as an event naming who made it and how. A write may name
the version it read; when the item changed since, Tin refuses it rather than overwrite.

Marking an item done appends one line to the project's root `log.md`, when it has one, so the
running log stays the narrative while the state lives here. A log line that can't be written
never undoes the item's change; the result says what happened.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

STATES = ("open", "doing", "waiting", "done", "dropped")
OPEN_STATES = ("doing", "open", "waiting")
SIDES = ("us", "client")
SOURCES = ("person", "agent", "meeting", "slack", "import")
# Someone on an item this long without a change shows as stale, and anyone may take it over.
STALE_AFTER = timedelta(hours=48)
# Done and dropped items the page keeps showing behind its eye.
CLOSED_SHOWN = timedelta(days=60)
# A member's first list marks what others filed for them this recently as new.
FIRST_READ = timedelta(days=3)
LIST_LIMIT = 300
LOG_PATH = "log.md"
LIMITS = {
    "title": 200,
    "detail": 4000,
    "stream": 60,
    "waiting_on": 200,
    "result": 2000,
    "result_url": 2000,
    "note": 2000,
    "source_ref": 500,
    "idempotency_key": 200,
}
# Fields a write may change, in the order the event lists them.
FIELDS = (
    "title",
    "detail",
    "stream",
    "side",
    "state",
    "waiting_on",
    "assignee",
    "due_on",
    "result",
    "result_url",
)
UNCHANGED = object()


ITEMS = """
    SELECT work_items.*, projects.name AS project_name
    FROM work_items JOIN projects ON projects.id = work_items.project_id
    WHERE projects.deleted_at IS NULL AND {where}
    ORDER BY projects.name, projects.id,
      array_position(ARRAY['doing','open','waiting','done','dropped'], work_items.state),
      work_items.due_on NULLS LAST, work_items.number
    LIMIT {limit}
"""


class WorkError(Exception):
    """A request Tin refuses, with an HTTP status and the sentence the caller reads."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


GONE = WorkError(404, "work item not found")


# ---- member names ------------------------------------------------------------------------------

NAME_SECONDS = 600
_names: dict[str, tuple[str | None, float]] = {}


def _display(profile: dict) -> str | None:
    name = str(profile.get("display_name") or "").strip()
    if not name or "@" in name or name == "Project member":
        return None
    return name[:80]


def initials(name: str) -> str:
    words = [word for word in re.split(r"[\s\-]+", name) if word]
    if not words:
        return "?"
    if len(words) == 1:
        return words[0][:2].upper()
    return (words[0][0] + words[-1][0]).upper()


async def member_names(profiles, members: set[str]) -> dict[str, str]:
    """Members' full names from their Tin accounts, kept ten minutes. A member without a name,
    or whose profile can't be read, is left out; never their email."""

    now = time.monotonic()
    found: dict[str, str] = {}

    async def one(member: str) -> None:
        cached = _names.get(member)
        if cached and cached[1] > now:
            value = cached[0]
        else:
            try:
                value = _display(await profiles.member_profile(member))
            except Exception as error:  # noqa: BLE001
                logger.info("Tin couldn't read a member's name: %s", type(error))
                return
            _names[member] = (value, now + NAME_SECONDS)
        if value:
            found[member] = value

    if profiles is not None and members:
        await asyncio.gather(*(one(member) for member in sorted(members)))
    return found


# Tin itself writes some items (from a call it filed, meeting_tasks.py): via "tin". The member
# whose access it acted under is kept as the actor; Tin is who the board shows.
TIN = {"id": "tin", "name": "Tin", "initials": "T"}
TIN_MEETING = {"id": "tin", "name": "Tin (meeting)", "initials": "T"}


def _person(member: str | None, names: dict[str, str]) -> dict[str, str] | None:
    if not member:
        return None
    name = names.get(member, "A teammate")
    return {"id": member, "name": name, "initials": initials(name) if member in names else "?"}


# ---- validation --------------------------------------------------------------------------------


def _text(field: str, value: Any, *, required: bool = False, multiline: bool = False):
    if value is None:
        if required:
            raise WorkError(422, f"{field} is required.")
        return None
    if not isinstance(value, str):
        raise WorkError(422, f"{field} must be text.")
    value = value.strip() if multiline else " ".join(value.split())
    if not value:
        if required:
            raise WorkError(422, f"{field} can't be empty.")
        return None
    if len(value) > LIMITS[field]:
        raise WorkError(422, f"{field} can be up to {LIMITS[field]:,} characters.")
    return value


def _url(value: Any):
    value = _text("result_url", value)
    if value is not None and not re.match(r"^https?://\S+$", value):
        raise WorkError(422, "result_url must be an http(s) link.")
    return value


def _day(value: Any, field: str = "due_on"):
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise WorkError(422, f"{field} must be a date like 2026-12-31.") from None


def _choice(field: str, value: Any, allowed: tuple[str, ...]):
    if value not in allowed:
        raise WorkError(422, f"{field} must be one of: {', '.join(allowed)}.")
    return value


def _since(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise WorkError(
            422, "since must be a date or time like 2026-12-07 or 2026-12-07T09:00Z."
        ) from None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _plain(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    return value


# ---- the service -------------------------------------------------------------------------------


class Work:
    def __init__(self, database, storage=None, profiles=None, *, team_project_id=None):
        self.db, self.storage, self.profiles = database, storage, profiles
        self.team_project_id = team_project_id

    # Access and people.

    async def _team(self, viewer: str) -> None:
        """Work is internal: only members of the team project (Tin Computer) use it at all."""

        if self.team_project_id is None:
            raise WorkError(403, "Work isn't turned on here.")
        if not await self.db.has_project_access(
            project_id=self.team_project_id, clerk_user_id=viewer
        ):
            raise WorkError(403, "Work is for the Tin team only.")

    async def _project(self, conn, project_id: UUID, viewer: str):
        if not await self.db.has_project_access(
            project_id=project_id, clerk_user_id=viewer, conn=conn
        ):
            raise WorkError(404, "project not found")

    async def _members(self, conn, project_ids: list[UUID]) -> dict[UUID, set[str]]:
        rows = await conn.fetch(
            "SELECT project_id, clerk_user_id FROM project_memberships WHERE project_id = ANY($1)",
            project_ids,
        )
        members: dict[UUID, set[str]] = {project_id: set() for project_id in project_ids}
        for row in rows:
            members[row["project_id"]].add(row["clerk_user_id"])
        return members

    async def _assignee(self, conn, project_id: UUID, viewer: str, value: Any) -> str | None:
        """Who an item is for: "me", nobody ("" or "none"), or a project member by name,
        first name, initials or Tin user ID."""

        if value is None:
            return None
        if not isinstance(value, str):
            raise WorkError(422, "assignee must be text.")
        wanted = " ".join(value.split()).casefold()
        if wanted in ("", "none", "nobody", "unassigned"):
            return None
        if wanted == "me":
            return viewer
        members = (await self._members(conn, [project_id]))[project_id]
        if value.strip() in members:
            return value.strip()
        names = await member_names(self.profiles, members)
        for match in (
            lambda name: name.casefold() == wanted,
            lambda name: initials(name).casefold() == wanted,
            lambda name: name.split()[0].casefold() == wanted,
        ):
            found = [member for member, name in names.items() if match(name)]
            if len(found) == 1:
                return found[0]
            if len(found) > 1:
                listed = ", ".join(f"{names[m]} ({initials(names[m])})" for m in found)
                raise WorkError(422, f"{value!r} could be {listed}. Use the full name.")
        known = ", ".join(sorted(f"{name} ({initials(name)})" for name in names.values()))
        raise WorkError(
            422,
            f"No member of this project is called {value!r}."
            + (f" Members: {known}." if known else ""),
        )

    # Reading.

    def _row(self, item, names: dict[str, str], *, now: datetime, read_at=None, viewer=None):
        stale = item["state"] == "doing" and now - item["updated_at"] > STALE_AFTER
        row = {
            "id": str(item["id"]),
            "project_id": str(item["project_id"]),
            "project": item["project_name"],
            "number": item["number"],
            "title": item["title"],
            "detail": item["detail"] or None,
            "stream": item["stream"],
            "side": item["side"],
            "state": item["state"],
            "waiting_on": item["waiting_on"],
            "assignee": _person(item["assignee_clerk_user_id"], names),
            "due_on": _plain(item["due_on"]),
            "meeting_on": _plain(item["meeting_on"]),
            "result": item["result"],
            "result_url": item["result_url"],
            "source": item["source_kind"],
            "source_ref": item["source_ref"],
            "created_by": (
                (TIN_MEETING if item["source_kind"] == "meeting" else TIN)
                if item["created_via"] == "tin"
                else _person(item["created_by_clerk_user_id"], names)
            ),
            "created_via": item["created_via"],
            "created_at": _plain(item["created_at"]),
            "updated_at": _plain(item["updated_at"]),
            "since": _plain(item["state_changed_at"]),
            "version": item["version"],
            "stale": stale,
        }
        if viewer is not None:
            mine = item["created_by_clerk_user_id"] == viewer and item["created_via"] != "tin"
            row["new"] = not mine and item["created_at"] > (read_at or now - FIRST_READ)
        return row

    async def _items(self, conn, where: str, args: list) -> list:
        # `where` is built only from this module's fixed clauses; values go in as arguments.
        query = ITEMS.replace("{where}", where).replace("{limit}", str(LIST_LIMIT + 1))
        return await conn.fetch(query, *args)

    async def list(
        self,
        viewer: str,
        *,
        project_id: UUID | None = None,
        assignee: str | None = "me",
        state: str = "open",
        stream: str | None = None,
        since: Any = None,
        mark_read: bool = False,
    ) -> dict[str, Any]:
        """Items across the viewer's projects, or one project's, compact enough for an agent."""

        await self._team(viewer)
        allowed = ("open", "all", *STATES)
        _choice("state", state, allowed)
        changed_since = _since(since)
        now = datetime.now(UTC)
        async with self.db.pool.acquire() as conn:
            if project_id is not None:
                await self._project(conn, project_id, viewer)
                projects = [project_id]
            else:
                projects = [
                    row["project_id"]
                    for row in await conn.fetch(
                        """SELECT project_id FROM project_memberships
                           JOIN projects ON projects.id = project_memberships.project_id
                           WHERE clerk_user_id = $1 AND projects.deleted_at IS NULL""",
                        viewer,
                    )
                ]
            where, args = ["work_items.project_id = ANY($1)"], [projects]

            def match(clause: str, value) -> None:
                args.append(value)
                where.append(clause.replace("?", f"${len(args)}"))

            if state == "open":
                match("work_items.state = ANY(?)", list(OPEN_STATES))
            elif state != "all":
                match("work_items.state = ?", state)
            who = "anyone"
            if assignee not in (None, "anyone", "everyone", "all"):
                if isinstance(assignee, str) and assignee.strip().casefold() in (
                    "",
                    "none",
                    "nobody",
                    "unassigned",
                ):
                    where.append("work_items.assignee_clerk_user_id IS NULL")
                    who = "nobody"
                else:
                    resolved = await self._assignee_anywhere(conn, projects, viewer, assignee)
                    match("work_items.assignee_clerk_user_id = ?", resolved)
                    who = "me" if resolved == viewer else resolved
            if stream:
                match("lower(work_items.stream) = lower(?)", " ".join(stream.split()))
            if changed_since:
                match("work_items.updated_at >= ?", changed_since)
            items = await self._items(conn, " AND ".join(where), args)
            read_at = None
            if mark_read and who == "me":
                read_at = await conn.fetchval(
                    "SELECT read_at FROM work_reads WHERE clerk_user_id = $1", viewer
                )
                await conn.execute(
                    """INSERT INTO work_reads (clerk_user_id, read_at) VALUES ($1, $2)
                       ON CONFLICT (clerk_user_id) DO UPDATE SET read_at = EXCLUDED.read_at""",
                    viewer,
                    now,
                )
        truncated = len(items) > LIST_LIMIT
        items = items[:LIST_LIMIT]
        names = await member_names(
            self.profiles,
            {
                member
                for item in items
                for member in (item["assignee_clerk_user_id"], item["created_by_clerk_user_id"])
                if member
            },
        )
        rows = [
            self._row(item, names, now=now, read_at=read_at, viewer=viewer if mark_read else None)
            for item in items
        ]
        return {"items": rows, "truncated": truncated}

    async def _assignee_anywhere(self, conn, projects: list[UUID], viewer: str, value) -> str:
        if isinstance(value, str) and value.strip().casefold() == "me":
            return viewer
        # A name is a member of any of the viewer's projects.
        found: set[str] = set()
        errors = []
        for project_id in projects:
            try:
                member = await self._assignee(conn, project_id, viewer, value)
            except WorkError as error:
                errors.append(error)
                continue
            if member:
                found.add(member)
        if len(found) == 1:
            return found.pop()
        if len(found) > 1:
            raise WorkError(422, f"{value!r} names more than one person. Use the full name.")
        raise errors[0] if errors else WorkError(422, f"No one called {value!r}.")

    async def board(self, viewer: str) -> dict[str, Any]:
        """Everything the /work page shows: each of the viewer's projects with its open items and
        recently closed ones, and the members who can take work in each."""

        await self._team(viewer)
        now = datetime.now(UTC)
        async with self.db.pool.acquire() as conn:
            projects = await conn.fetch(
                """SELECT projects.id, projects.name FROM project_memberships
                   JOIN projects ON projects.id = project_memberships.project_id
                   WHERE clerk_user_id = $1 AND projects.deleted_at IS NULL
                   ORDER BY projects.name, projects.id""",
                viewer,
            )
            ids = [row["id"] for row in projects]
            items = await self._items(
                conn,
                "work_items.project_id = ANY($1) AND (work_items.state = ANY($2) "
                "OR work_items.updated_at >= $3)",
                [ids, list(OPEN_STATES), now - CLOSED_SHOWN],
            )
            members = await self._members(conn, ids)
        busy = {item["project_id"] for item in items}
        everyone = {member for project_id in busy for member in members[project_id]} | {
            member
            for item in items
            for member in (item["assignee_clerk_user_id"], item["created_by_clerk_user_id"])
            if member
        }
        names = await member_names(self.profiles, everyone | {viewer})
        return {
            "me": _person(viewer, names),
            "projects": [
                {
                    "id": str(project["id"]),
                    "name": project["name"],
                    "members": [
                        _person(member, names)
                        for member in sorted(
                            members[project["id"]], key=lambda m: names.get(m, "~")
                        )
                    ]
                    if project["id"] in busy
                    else [],
                }
                for project in projects
            ],
            "items": [self._row(item, names, now=now) for item in items[:LIST_LIMIT]],
            "truncated": len(items) > LIST_LIMIT,
        }

    async def project_members(self, project_id: UUID, viewer: str) -> list[dict]:
        await self._team(viewer)
        async with self.db.pool.acquire() as conn:
            await self._project(conn, project_id, viewer)
            members = (await self._members(conn, [project_id]))[project_id]
        names = await member_names(self.profiles, members)
        return [
            _person(member, names) for member in sorted(members, key=lambda m: names.get(m, "~"))
        ]

    async def history(self, item_id: UUID, viewer: str) -> list[dict[str, Any]]:
        await self._team(viewer)
        async with self.db.pool.acquire() as conn:
            item = await conn.fetchrow("SELECT project_id FROM work_items WHERE id = $1", item_id)
            if item is None:
                raise GONE
            try:
                await self._project(conn, item["project_id"], viewer)
            except WorkError:
                raise GONE from None
            events = await conn.fetch(
                "SELECT * FROM work_events WHERE item_id = $1 ORDER BY id", item_id
            )
        names = await member_names(
            self.profiles, {event["actor_clerk_user_id"] for event in events}
        )
        assignees = {
            member
            for event in events
            for member in (json.loads(event["changes"]).get("assignee") or [])
            if member
        }
        names |= await member_names(self.profiles, assignees - set(names))
        out = []
        for event in events:
            changes = json.loads(event["changes"])
            if "assignee" in changes:
                changes["assignee"] = [
                    (_person(member, names) or {}).get("name") for member in changes["assignee"]
                ]
            out.append(
                {
                    "kind": event["kind"],
                    "changes": changes,
                    "note": event["note"],
                    "by": TIN
                    if event["via"] == "tin"
                    else _person(event["actor_clerk_user_id"], names),
                    "via": event["via"],
                    "at": _plain(event["created_at"]),
                }
            )
        return out

    # Writing.

    async def add(
        self,
        project_id: UUID,
        viewer: str,
        *,
        via: str,
        title: Any,
        detail: Any = None,
        stream: Any = None,
        side: Any = "us",
        assignee: Any = "me",
        state: Any = "open",
        due_on: Any = None,
        waiting_on: Any = None,
        result: Any = None,
        result_url: Any = None,
        source: Any = None,
        source_ref: Any = None,
        idempotency_key: Any = None,
        note: Any = None,
        meeting_on: Any = None,
        client_id: str | None = None,
    ) -> dict[str, Any]:
        await self._team(viewer)
        values = {
            "title": _text("title", title, required=True),
            "detail": _text("detail", detail, multiline=True) or "",
            "stream": _text("stream", stream),
            "side": _choice("side", side or "us", SIDES),
            "state": _choice("state", state or "open", STATES),
            "waiting_on": _text("waiting_on", waiting_on),
            "due_on": _day(due_on),
            "result": _text("result", result, multiline=True),
            "result_url": _url(result_url),
        }
        # A task from a meeting carries the meeting's date.
        source = source or (
            "meeting" if meeting_on else "agent" if via in ("mcp", "tin") else "person"
        )
        _choice("source", source, SOURCES)
        source_ref = _text("source_ref", source_ref)
        key = _text("idempotency_key", idempotency_key)
        note = _text("note", note, multiline=True)
        meeting_on = _day(meeting_on, "meeting_on")
        _check_state(values["state"], values, note, via=via)
        if values["state"] != "waiting":
            values["waiting_on"] = None
        now = datetime.now(UTC)
        async with self.db.pool.acquire() as conn:
            await self._project(conn, project_id, viewer)
            values["assignee"] = await self._assignee(conn, project_id, viewer, assignee)
            if values["state"] == "doing" and values["assignee"] is None:
                values["assignee"] = viewer
            async with conn.transaction():
                await conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                    f"work:{project_id}",
                )
                if key is not None:
                    existing = await conn.fetchval(
                        "SELECT id FROM work_items WHERE project_id = $1 AND idempotency_key = $2",
                        project_id,
                        key,
                    )
                    if existing is not None:
                        item = await self._one(conn, existing)
                        names = await member_names(self.profiles, _members_of(item))
                        return {"item": self._row(item, names, now=now), "replayed": True}
                number = await conn.fetchval(
                    "SELECT coalesce(max(number), 0) + 1 FROM work_items WHERE project_id = $1",
                    project_id,
                )
                item_id = uuid4()
                await conn.execute(
                    """
                    INSERT INTO work_items (
                      id, project_id, number, title, detail, stream, side, state, waiting_on,
                      assignee_clerk_user_id, due_on, result, result_url, source_kind, source_ref,
                      idempotency_key, created_by_clerk_user_id, created_via, created_at,
                      updated_at, state_changed_at, meeting_on
                    ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,
                              $19,$19,$19,$20)
                    """,
                    item_id,
                    project_id,
                    number,
                    values["title"],
                    values["detail"],
                    values["stream"],
                    values["side"],
                    values["state"],
                    values["waiting_on"],
                    values["assignee"],
                    values["due_on"],
                    values["result"],
                    values["result_url"],
                    source,
                    source_ref,
                    key,
                    viewer,
                    via,
                    now,
                    meeting_on,
                )
                created = {
                    field: [None, _plain(values[field])]
                    for field in FIELDS
                    if values.get(field) not in (None, "")
                }
                event_id = await self._event(
                    conn, item_id, project_id, "created", created, note, viewer, via, client_id
                )
                item = await self._one(conn, item_id)
        names = await member_names(self.profiles, _members_of(item) | {viewer})
        out = {"item": self._row(item, names, now=now), "replayed": False}
        if item["state"] == "done" and item["result"]:
            out["log"] = await self._log_done(item, viewer, names, via, event_id, client_id)
        return out

    async def update(
        self,
        item_id: UUID,
        viewer: str,
        *,
        via: str,
        expected_version: int | None = None,
        note: Any = None,
        client_id: str | None = None,
        **changes: Any,
    ) -> dict[str, Any]:
        await self._team(viewer)
        unknown = set(changes) - set(FIELDS)
        if unknown:
            raise WorkError(422, f"Can't change {', '.join(sorted(unknown))}.")
        given = {field: value for field, value in changes.items() if value is not UNCHANGED}
        cleaners = {
            "title": lambda v: _text("title", v, required=True),
            "detail": lambda v: _text("detail", v, multiline=True) or "",
            "stream": lambda v: _text("stream", v),
            "side": lambda v: _choice("side", v, SIDES),
            "state": lambda v: _choice("state", v, STATES),
            "waiting_on": lambda v: _text("waiting_on", v),
            "due_on": _day,
            "result": lambda v: _text("result", v, multiline=True),
            "result_url": _url,
        }
        wanted = {
            field: (cleaners[field](value) if field != "assignee" else value)
            for field, value in given.items()
        }
        note = _text("note", note, multiline=True)
        if not wanted and not note:
            raise WorkError(422, "Nothing to change: give a field or a note.")
        now = datetime.now(UTC)
        async with self.db.pool.acquire() as conn:
            async with conn.transaction():
                item = await conn.fetchrow(
                    """SELECT work_items.*, projects.name AS project_name FROM work_items
                       JOIN projects ON projects.id = work_items.project_id
                       WHERE work_items.id = $1 AND projects.deleted_at IS NULL FOR UPDATE""",
                    item_id,
                )
                if item is None:
                    raise GONE
                try:
                    await self._project(conn, item["project_id"], viewer)
                except WorkError:
                    raise GONE from None
                if expected_version is not None and expected_version != item["version"]:
                    raise WorkError(
                        409,
                        f"#{item['number']} changed since you read it (you read version "
                        f"{expected_version}, it is now {item['version']}). Read it again with "
                        "list_work and retry if your change still applies.",
                    )
                current = {
                    field: item[field if field != "assignee" else "assignee_clerk_user_id"]
                    for field in FIELDS
                }
                after = dict(current)
                for field, value in wanted.items():
                    if field == "assignee":
                        value = await self._assignee(conn, item["project_id"], viewer, value)
                    after[field] = value
                state = after["state"]
                if wanted.get("state") == "doing" and "assignee" not in wanted:
                    # Starting an item makes it yours, unless the write names someone.
                    after["assignee"] = viewer
                if state != "waiting":
                    after["waiting_on"] = None
                if state not in ("done",) and current["state"] == "done" and "state" in wanted:
                    # Reopened: the old result stays in the history, not on the item.
                    after["result"] = after["result"] if "result" in wanted else None
                    after["result_url"] = after["result_url"] if "result_url" in wanted else None
                _check_state(state, after, note, was=current["state"], via=via)
                diff = {
                    field: [_plain(current[field]), _plain(after[field])]
                    for field in FIELDS
                    if current[field] != after[field]
                }
                if not diff and not note:
                    names = await member_names(self.profiles, _members_of(item))
                    return {"item": self._row(item, names, now=now), "changed": False}
                if diff:
                    await conn.execute(
                        """
                        UPDATE work_items SET title = $2, detail = $3, stream = $4, side = $5,
                          state = $6, waiting_on = $7, assignee_clerk_user_id = $8, due_on = $9,
                          result = $10, result_url = $11, version = version + 1, updated_at = $12,
                          state_changed_at = CASE WHEN state <> $6 THEN $12
                                                  ELSE state_changed_at END
                        WHERE id = $1
                        """,
                        item_id,
                        after["title"],
                        after["detail"],
                        after["stream"],
                        after["side"],
                        after["state"],
                        after["waiting_on"],
                        after["assignee"],
                        after["due_on"],
                        after["result"],
                        after["result_url"],
                        now,
                    )
                else:
                    await conn.execute(
                        "UPDATE work_items SET updated_at = $2, version = version + 1 "
                        "WHERE id = $1",
                        item_id,
                        now,
                    )
                event_id = await self._event(
                    conn,
                    item_id,
                    item["project_id"],
                    "changed" if diff else "note",
                    diff,
                    note,
                    viewer,
                    via,
                    client_id,
                )
                fresh = await self._one(conn, item_id)
        names = await member_names(self.profiles, _members_of(fresh) | {viewer})
        out = {"item": self._row(fresh, names, now=now), "changed": True}
        if "state" in diff and fresh["state"] == "done" and fresh["result"]:
            out["log"] = await self._log_done(fresh, viewer, names, via, event_id, client_id)
        return out

    async def _one(self, conn, item_id: UUID):
        return await conn.fetchrow(
            """SELECT work_items.*, projects.name AS project_name FROM work_items
               JOIN projects ON projects.id = work_items.project_id WHERE work_items.id = $1""",
            item_id,
        )

    async def _event(
        self, conn, item_id, project_id, kind, changes, note, viewer, via, client_id
    ) -> int:
        return await conn.fetchval(
            """INSERT INTO work_events
                 (item_id, project_id, kind, changes, note, actor_clerk_user_id, via, client_id)
               VALUES ($1, $2, $3, $4::jsonb, $5, $6, $7, $8) RETURNING id""",
            item_id,
            project_id,
            kind,
            json.dumps(changes),
            note,
            viewer,
            via,
            (client_id or None) and client_id[:200],
        )

    # The project's running log.

    async def _log_done(self, item, viewer, names, via, event_id, client_id) -> str:
        """Append the done item to the project's root log.md: "written", "no log.md", or why
        not. The item stays done either way."""

        if self.storage is None:
            return "not written: project files aren't available here"
        from tin_lite.project_files import ProjectFileService, StaleProjectRevisionError

        project = await self.db.get_project(item["project_id"])
        if project is None:
            return "not written: project not found"
        async with self.db.pool.acquire() as conn:
            members = (await self._members(conn, [item["project_id"]]))[item["project_id"]]
        everyone = await member_names(self.profiles, members | {viewer})
        who = short_name(everyone.get(viewer, "A teammate"), everyone.values())
        author = "Tin" if via == "tin" else f"{who}'s agent" if via == "mcp" else who
        line = log_line(author, item["title"], item["result"], item["result_url"])
        try:
            zone = ZoneInfo(project.timezone or "UTC")
        except Exception:  # noqa: BLE001
            zone = ZoneInfo("UTC")
        today = datetime.now(zone).date().isoformat()
        files = ProjectFileService(database=self.db, storage=self.storage)
        request_id = uuid5(NAMESPACE_URL, f"tin:work-log:{item['id']}:{event_id}")
        for _ in range(3):
            try:
                paths, revision = await self.storage.list_canonical_files(
                    repo_id=project.state_repo_id, branch=project.canonical_branch
                )
                if LOG_PATH not in paths:
                    return "no log.md"
                current = (
                    await self.storage.read_canonical_artifact(
                        repo_id=project.state_repo_id, commit_sha=revision, path=LOG_PATH
                    )
                ).decode()
                await files.commit(
                    project=project,
                    actor_clerk_user_id=viewer,
                    client_id=client_id,
                    request_id=request_id,
                    expected_revision=revision,
                    message=f"Log work #{item['number']} done",
                    changes=[
                        {
                            "operation": "upsert",
                            "path": LOG_PATH,
                            "content": append_log(current, today, line),
                        }
                    ],
                )
                return "written"
            except StaleProjectRevisionError:
                # Someone committed in between; a fresh request ID retries on the new revision.
                request_id = uuid4()
                continue
            except Exception as error:  # noqa: BLE001
                logger.warning("Work log line not written: %s", type(error).__name__)
                return f"not written: {str(error)[:200] or type(error).__name__}"
        return "not written: the project's files kept changing; add the line by hand"


def _members_of(item) -> set[str]:
    return {m for m in (item["assignee_clerk_user_id"], item["created_by_clerk_user_id"]) if m}


def _check_state(
    state: str, values: dict, note: str | None, *, was: str | None = None, via: str = "mcp"
) -> None:
    """Agents say what was delivered, what an item waits on and why it was dropped. People set
    a task's circle on the page without them."""

    if via == "web":
        return
    if state == "done" and not values.get("result"):
        raise WorkError(
            422,
            "Marking done needs a result: one line on what was delivered (and result_url when "
            "there's a link). Ask the person you work with to confirm it's done first.",
        )
    if state == "waiting" and not values.get("waiting_on"):
        raise WorkError(422, "Waiting needs waiting_on: who or what it waits for, and why.")
    if state == "dropped" and was != "dropped" and not note:
        raise WorkError(422, "Dropping needs a note saying why.")


def short_name(name: str, others) -> str:
    """A first name, with the last name's initial when another member shares it ("Ege Ö.")."""

    words = name.split()
    if len(words) < 2:
        return name
    same = [other for other in others if other != name and other.split()[0] == words[0]]
    return f"{words[0]} {words[-1][0]}." if same else words[0]


def log_line(author: str, title: str, result: str, url: str | None) -> str:
    text = " ".join(f"{title.rstrip('. ')}: {result}".split()).rstrip()
    if url:
        text = f"{text.rstrip('.')}. {url}"
    return f"- ({author}) {text}"


def append_log(current: str, today: str, line: str) -> str:
    """The log with `line` added under today's `## YYYY-MM-DD` section, made if missing."""

    lines = current.rstrip("\n").split("\n") if current.strip() else []
    heading = f"## {today}"
    if heading in lines:
        start = lines.index(heading)
        end = next(
            (i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines)
        )
        last = end
        while last > start + 1 and not lines[last - 1].strip():
            last -= 1
        lines.insert(last, line)
    else:
        if lines:
            lines.append("")
        lines += [heading, "", line]
    return "\n".join(lines) + "\n"
