"""Work's hub: the client-work pages inside Tin, for the Tin team.

Three levels, as on the hub they replace:
- the team overview: System (the team's own tasks), then every client with its streams and its
  Other tasks; an owner filter; the Growth stack and Templates pages;
- a client's overview: each stream with a row per step (a page of its tracker);
- a stream's tracker: its pages and blocks, every circle settable.

Tracker files (structure and content) are the team project's files under client-work/:
<client>/<stream>.json, templates/<stream>.json, <client>/weekly.json, <client>/exports/*.csv
and logos/. What people and agents set on the pages wins over the files: circles are marks
(newest per key), streams and their owners are rows, tasks are work items without a stream.
"""

from __future__ import annotations

import json
import re
import time
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from tin_lite.work import UNCHANGED, Work, WorkError, initials, member_names
from tin_lite.work_tracker import (
    apply_marks,
    file_status,
    has_export_file,
    page_items,
    rollup,
    step_label,
    summary,
)

ROOT = "client-work"
STATUSES = ("none", "yellow", "red", "green", "closed")
# A task's circle and its state.
TASK_DOT = {
    "open": "none",
    "doing": "yellow",
    "waiting": "red",
    "done": "green",
    "dropped": "closed",
}
DOT_TASK = {dot: state for state, dot in TASK_DOT.items()}
ID = re.compile(r"^[a-z0-9-]{1,60}$")
KEY = re.compile(r"^[A-Za-z0-9:._-]{1,120}$")
# Streams renamed in the files: the old id still opens, and marks under it count for the new one.
ALIAS = {"cold-outbound": "cold-outreach", "organic": "aeo-seo", "trendjacking": "trendposting"}
RESERVED = {"templates", "growth-stack", "system", "weekly"}
LOGO_TYPES = {
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".webp": "image/webp",
}
SNAPSHOT_SECONDS = 10


def canon(stream: str) -> str:
    return ALIAS.get(stream, stream)


class HubError(WorkError):
    pass


NOT_FOUND = HubError(404, "not found")


# ---- the team project's client-work files -----------------------------------------------------

_snapshots: dict[str, tuple[float, str, frozenset[str]]] = {}


class HubFiles:
    """client-work/ in the team project's files, read at one revision per request."""

    def __init__(self, database, storage, project_id: UUID | None):
        self.db, self.storage, self.project_id = database, storage, project_id
        self.revision: str | None = None
        self.paths: frozenset[str] = frozenset()
        self._project = None

    async def load(self) -> HubFiles:
        if self.storage is None or self.project_id is None:
            return self
        self._project = await self.db.get_project(self.project_id)
        if self._project is None:
            return self
        repo = self._project.state_repo_id
        hit = _snapshots.get(repo)
        if hit and time.monotonic() - hit[0] < SNAPSHOT_SECONDS:
            _, self.revision, self.paths = hit
            return self
        paths, revision = await self.storage.list_canonical_files(
            repo_id=repo, branch=self._project.canonical_branch
        )
        self.revision = revision
        self.paths = frozenset(p for p in paths if p.startswith(f"{ROOT}/"))
        _snapshots[repo] = (time.monotonic(), revision, self.paths)
        return self

    def has(self, path: str) -> bool:
        return f"{ROOT}/{path}" in self.paths

    async def raw(self, path: str) -> bytes | None:
        if not self.has(path) or self._project is None or self.revision is None:
            return None
        return await self.storage.read_canonical_artifact(
            repo_id=self._project.state_repo_id, commit_sha=self.revision, path=f"{ROOT}/{path}"
        )

    async def json(self, path: str) -> dict | None:
        body = await self.raw(path)
        if body is None:
            return None
        try:
            value = json.loads(body)
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    def under(self, folder: str) -> list[str]:
        prefix = f"{ROOT}/{folder}/"
        return sorted(p[len(prefix) :] for p in self.paths if p.startswith(prefix))


# ---- the hub ---------------------------------------------------------------------------------


def _day(value) -> str:
    return value.isoformat() if isinstance(value, (date, datetime)) else (value or "")


class Hub:
    def __init__(self, database, storage=None, profiles=None, *, team_project_id=None):
        self.db, self.storage, self.profiles = database, storage, profiles
        self.team_project_id = team_project_id
        self.work = Work(database, storage, profiles, team_project_id=team_project_id)

    # People and access.

    async def _people(self, conn, viewer: str) -> dict[str, dict]:
        """The team project's members: everyone who can own work, by user ID."""

        await self.work._team(viewer)
        members = (await self.work._members(conn, [self.team_project_id]))[self.team_project_id]
        names = await member_names(self.profiles, members)
        people, by_name = {}, {}
        for member in sorted(members, key=lambda m: (names.get(m, "~"), m)):
            name = names.get(member)
            if not name:
                continue
            # A person with two accounts shows once; work owned by either account is theirs.
            if name not in by_name:
                by_name[name] = {"id": member, "initials": initials(name), "name": name}
            people[member] = by_name[name]
        return people

    async def _clients(self, conn, viewer: str, slug: str | None = None) -> list:
        """The clients a Tin team member is in. Everyone else is refused: a client's own people
        never reach these pages, even for their own project."""

        await self.work._team(viewer)
        rows = await conn.fetch(
            """SELECT work_clients.*, projects.name AS project_name FROM work_clients
               JOIN projects ON projects.id = work_clients.project_id
               JOIN project_memberships ON project_memberships.project_id = projects.id
                 AND project_memberships.clerk_user_id = $1
               WHERE projects.deleted_at IS NULL AND ($2::text IS NULL OR work_clients.slug = $2)
               ORDER BY work_clients.position, work_clients.slug""",
            viewer,
            slug,
        )
        return list(rows)

    async def _client(self, conn, viewer: str, slug: str):
        if not ID.match(slug or "") or slug in RESERVED:
            raise NOT_FOUND
        rows = await self._clients(conn, viewer, slug)
        if not rows:
            raise NOT_FOUND
        return rows[0]

    async def _marks(self, conn, project_ids: list[UUID]) -> dict[UUID, dict[str, dict]]:
        rows = await conn.fetch(
            """SELECT DISTINCT ON (project_id, stream, key) project_id, stream, key, status, id,
                      created_at
               FROM work_marks WHERE project_id = ANY($1)
               ORDER BY project_id, stream, key, id DESC""",
            project_ids,
        )
        out: dict[UUID, dict[str, dict]] = {pid: {} for pid in project_ids}
        for row in rows:
            mine = out[row["project_id"]]
            stream = canon(row["stream"])
            entry = {"v": row["status"], "at": row["id"], "when": row["created_at"]}
            key = f"{stream}|{row['key']}"
            if key not in mine or mine[key]["at"] < entry["at"]:
                mine[key] = entry
        return out

    def _assignable(self, people: dict, project_members: set[str]) -> list[dict]:
        return _unique(person for member, person in people.items() if member in project_members)

    # Reading.

    async def _catalog(self, files: HubFiles) -> list[dict]:
        """The streams a client can have: streams.json's order and names, else the templates."""

        named = await files.json("streams.json") or {}
        templates = [p[:-5] for p in files.under("templates") if p.endswith(".json")]
        order = [s for s in named if s in templates] + [s for s in templates if s not in named]
        out = []
        for stream in order:
            name = named.get(stream)
            if not name:
                template = await files.json(f"templates/{stream}.json") or {}
                name = template.get("title") or stream
            out.append({"id": stream, "name": str(name)[:60]})
        return out

    async def _tracker(self, files: HubFiles, slug: str, stream: str) -> dict | None:
        own = await files.json(f"{slug}/{stream}.json")
        if own is not None:
            return own
        template = await files.json(f"templates/{stream}.json")
        return {**template, "client": slug} if template else None

    async def _streams(self, conn, project_id: UUID) -> list:
        return list(
            await conn.fetch(
                "SELECT * FROM work_streams WHERE project_id = $1 ORDER BY position, created_at",
                project_id,
            )
        )

    async def _client_view(
        self,
        conn,
        files,
        client,
        people,
        marks,
        *,
        team: bool,
        viewer: str,
        tasks: bool,
        trackers: dict | None = None,
    ) -> dict:
        project_id = client["project_id"]
        members = (await self.work._members(conn, [project_id]))[project_id]
        items = []
        for row in await self._streams(conn, project_id):
            stream = row["stream"]
            owner = people.get(row["assignee_clerk_user_id"])
            tracker = await self._tracker(files, client["slug"], stream)
            mark = marks.get(f"{stream}|_state")
            clicked = mark["v"] if mark else ""
            if not team and clicked == "closed":
                continue

            def state_of(groups, clicked=clicked) -> str:
                s = clicked or rollup([g["status"] for g in groups if g["kind"] == "steps"])
                return s if s in ("green", "none", "closed") else "yellow"

            if tracker is None:
                items.append(
                    {
                        "stream": stream,
                        "name": row["name"],
                        "owner": owner,
                        "ready": False,
                        "state": state_of([]),
                    }
                )
                continue
            marked = apply_marks(tracker, stream, marks)
            if trackers is not None:
                trackers[stream] = marked
            shape = summary(marked)
            items.append(
                {
                    "stream": stream,
                    "name": row["name"],
                    "owner": owner,
                    "ready": True,
                    "state": state_of(shape["groups"]),
                    **shape,
                }
            )
        weekly = await files.json(f"{client['slug']}/weekly.json")
        view = {
            "id": client["slug"],
            "name": client["name"],
            # The team's own project: its tasks are System's, not a client's Other tasks.
            "own": project_id == self.team_project_id,
            "logo": bool(client["logo"]),
            "since": _day(client["since"]),
            "items": items,
            "commitments": await self._tasks(conn, project_id, people) if tasks else [],
            "weeks": _weeks(weekly),
            "assignable": self._assignable(people, members),
        }
        return view

    async def _tasks(self, conn, project_id: UUID, people: dict) -> list[dict]:
        rows = await conn.fetch(
            """SELECT id, title, detail, state, assignee_clerk_user_id, meeting_on, source_kind,
                      created_at
               FROM work_items WHERE project_id = $1
               ORDER BY coalesce(meeting_on, created_at::date), number""",
            project_id,
        )
        return [
            {
                "key": str(row["id"]),
                "text": row["title"],
                "tip": row["detail"] or "",
                "meeting": _day(row["meeting_on"] or row["created_at"].date()),
                "added": row["source_kind"] != "meeting",
                "status": TASK_DOT[row["state"]],
                "owner": people.get(row["assignee_clerk_user_id"]),
            }
            for row in rows
        ]

    async def overview(self, viewer: str, client: str | None = None) -> dict:
        """The team overview (every client and System), or one client's overview."""

        files = await HubFiles(self.db, self.storage, self.team_project_id).load()
        async with self.db.pool.acquire() as conn:
            people = await self._people(conn, viewer)
            rows = (
                [await self._client(conn, viewer, client)]
                if client
                else await self._clients(conn, viewer)
            )
            marks = await self._marks(conn, [row["project_id"] for row in rows])
            views = [
                await self._client_view(
                    conn,
                    files,
                    row,
                    people,
                    marks[row["project_id"]],
                    team=client is None,
                    viewer=viewer,
                    # The team's own project keeps its tasks under System.
                    tasks=client is None and row["project_id"] != self.team_project_id,
                )
                for row in rows
            ]
            out = {
                "people": _unique(people.values()),
                "assignable": _unique(people.values()),
                "me": people[viewer]["id"] if viewer in people else None,
                "team": True,
                "clients": views,
            }
            if client is None:
                out["system"] = {
                    "id": "system",
                    "commitments": await self._tasks(conn, self.team_project_id, people),
                    "assignable": _unique(people.values()),
                }
                out["templates"] = await self._catalog(files)
            else:
                out["streams"] = await self._stream_menu(files, views[0])
        return out

    async def _stream_menu(self, files: HubFiles, view: dict) -> list[dict]:
        out = [
            {"id": it["stream"], "name": it["name"]}
            for it in view["items"]
            if it["ready"] and it["state"] != "closed"
        ]
        if view["weeks"]:
            out.append({"id": "weekly", "name": "Weekly"})
        return out

    async def tracker(self, viewer: str, client: str, stream: str) -> dict:
        """One stream's tracker with every circle as the page shows it."""

        stream = canon(stream)
        if not ID.match(stream or ""):
            raise NOT_FOUND
        files = await HubFiles(self.db, self.storage, self.team_project_id).load()
        async with self.db.pool.acquire() as conn:
            people = await self._people(conn, viewer)
            if client == "templates":
                tracker = await files.json(f"templates/{stream}.json")
                if tracker is None:
                    raise NOT_FOUND
                return {
                    "people": _unique(people.values()),
                    "team": True,
                    "client": {"id": "templates", "name": "Templates", "logo": False},
                    "streams": [],
                    "stream": stream,
                    "tracker": tracker,
                }
            row = await self._client(conn, viewer, client)
            marks = (await self._marks(conn, [row["project_id"]]))[row["project_id"]]
            view = await self._client_view(
                conn, files, row, people, marks, team=False, viewer=viewer, tasks=False
            )
            if stream == "weekly":
                weekly = await files.json(f"{row['slug']}/weekly.json")
                if weekly is None:
                    raise NOT_FOUND
                weeks = sorted(
                    (w for w in weekly.get("weeks") or [] if isinstance(w, dict) and w.get("id")),
                    key=lambda w: str(w["id"]),
                    reverse=True,
                )
                return {
                    "people": _unique(people.values()),
                    "team": True,
                    "client": _client_head(row),
                    "streams": await self._stream_menu(files, view),
                    "stream": "weekly",
                    "weekly": {**weekly, "weeks": weeks},
                }
            listed = await conn.fetchval(
                "SELECT 1 FROM work_streams WHERE project_id = $1 AND stream = $2",
                row["project_id"],
                stream,
            )
            tracker = (
                await self._tracker(files, row["slug"], stream)
                if listed
                else await files.json(f"{row['slug']}/{stream}.json")
            )
            if tracker is None:
                raise NOT_FOUND
        return {
            "people": _unique(people.values()),
            "team": True,
            "client": _client_head(row),
            "streams": await self._stream_menu(files, view),
            "stream": stream,
            "tracker": apply_marks(tracker, stream, marks),
        }

    async def export(self, viewer: str, client: str, stream: str, name: str) -> str:
        """A ranked list's full export, only a file a block of this tracker names."""

        stream = canon(stream)
        if not ID.match(stream or "") or not ID.match(name or "") or client == "templates":
            raise NOT_FOUND
        files = await HubFiles(self.db, self.storage, self.team_project_id).load()
        async with self.db.pool.acquire() as conn:
            await self.work._team(viewer)
            row = await self._client(conn, viewer, client)
        tracker = await self._tracker(files, row["slug"], stream)
        if not has_export_file(tracker, name):
            raise NOT_FOUND
        body = await files.raw(f"{row['slug']}/exports/{name}.csv")
        if body is None:
            raise NOT_FOUND
        return body.decode("utf-8", errors="replace")

    async def logo(self, viewer: str, client: str) -> tuple[bytes, str]:
        files = await HubFiles(self.db, self.storage, self.team_project_id).load()
        async with self.db.pool.acquire() as conn:
            await self.work._team(viewer)
            row = await self._client(conn, viewer, client)
        name = row["logo"] or ""
        kind = LOGO_TYPES.get(name[name.rfind(".") :] if "." in name else "")
        body = await files.raw(f"logos/{name}") if kind else None
        if body is None:
            raise NOT_FOUND
        return body, kind

    # Writing.

    async def _target(self, conn, viewer: str, client: str):
        """The project a write goes to: a client's, or the team's own for "system"."""

        if client == "system":
            await self.work._team(viewer)
            return {"project_id": self.team_project_id, "slug": "system"}
        return await self._client(conn, viewer, client)

    async def set_status(
        self, viewer: str, client: str, stream: str, key: str, status: str, *, via: str = "web"
    ) -> dict:
        """One circle: a task's (stream "_commitments", key = the task), else a mark."""

        if status not in STATUSES:
            raise HubError(422, f"status must be one of: {', '.join(STATUSES)}.")
        if not isinstance(key, str) or not KEY.match(key):
            raise HubError(422, "key must be a circle's key.")
        if stream == "_commitments":
            try:
                item_id = UUID(key)
            except ValueError:
                raise NOT_FOUND from None
            async with self.db.pool.acquire() as conn:
                target = await self._target(conn, viewer, client)
                owned = await conn.fetchval(
                    "SELECT 1 FROM work_items WHERE id = $1 AND project_id = $2",
                    item_id,
                    target["project_id"],
                )
            if not owned:
                raise NOT_FOUND
            await self.work.update(item_id, viewer, via=via, state=DOT_TASK[status])
            return {"ok": True}
        stream = canon(stream)
        if not ID.match(stream or ""):
            raise HubError(422, "stream must be a stream id.")
        async with self.db.pool.acquire() as conn:
            target = await self._client(conn, viewer, client)
            before = await conn.fetchval(
                """SELECT status FROM work_marks WHERE project_id = $1 AND stream = $2
                   AND key = $3 ORDER BY id DESC LIMIT 1""",
                target["project_id"],
                stream,
                key,
            )
            await conn.execute(
                """INSERT INTO work_marks
                     (project_id, stream, key, status, actor_clerk_user_id, via)
                   VALUES ($1, $2, $3, $4, $5, $6)""",
                target["project_id"],
                stream,
                key,
                status,
                viewer,
                via,
            )
        out: dict[str, Any] = {"ok": True}
        if status == "green" and before != "green" and not key.startswith("x:"):
            out["log"] = await self._log_step(viewer, target, stream, key, via, before)
        return out

    async def _log_step(self, viewer: str, target, stream: str, key: str, via: str, before):
        """A step turned green writes its line in the client's log, once a day per step."""

        from tin_lite.work_log import WorkLog

        files = await HubFiles(self.db, self.storage, self.team_project_id).load()
        tracker = await self._tracker(files, target["slug"], stream)
        if before is None and file_status(tracker, key) == "green":
            return "already done"
        name = await self.db.pool.fetchval(
            "SELECT name FROM work_streams WHERE project_id = $1 AND stream = $2",
            target["project_id"],
            stream,
        )
        name = name or (tracker or {}).get("title") or stream
        label = None if key == "_state" else step_label(tracker, key)
        text = f"{name}, {label} done" if label else f"{name} done"
        return await WorkLog(self.work).board_line(
            target["project_id"],
            viewer,
            via,
            text,
            source=f"work-step:{stream}:{key}",
            daily=True,
        )

    async def save_task(
        self,
        viewer: str,
        client: str,
        *,
        key: str | None,
        text: Any = None,
        tip: Any = None,
        owner: Any = None,
        day: Any = None,
    ) -> dict:
        """Add a task (no key) or edit one: its text, description and owner."""

        async with self.db.pool.acquire() as conn:
            target = await self._target(conn, viewer, client)
            people = await self._people(conn, viewer)
        assignee = UNCHANGED if owner is None else (owner or "none")
        if assignee not in (UNCHANGED, "none") and assignee not in people:
            raise HubError(422, "owner must be a member of the Tin team.")
        if not key:
            today = datetime.now(UTC).date()
            meeting = today
            try:
                asked = date.fromisoformat(str(day)) if day else None
            except ValueError:
                asked = None
            # The browser's own day, so a task added late in the evening isn't dated tomorrow.
            if asked and abs((asked - today).days) <= 1:
                meeting = asked
            added = await self.work.add(
                target["project_id"],
                viewer,
                via="web",
                title=text,
                detail=tip,
                assignee="me" if assignee is UNCHANGED else assignee,
                source="person",
                meeting_on=meeting,
            )
            return {"ok": True, "key": added["item"]["id"]}
        try:
            item_id = UUID(str(key))
        except ValueError:
            raise NOT_FOUND from None
        async with self.db.pool.acquire() as conn:
            owned = await conn.fetchval(
                "SELECT 1 FROM work_items WHERE id = $1 AND project_id = $2",
                item_id,
                target["project_id"],
            )
        if not owned:
            raise NOT_FOUND
        await self.work.update(
            item_id,
            viewer,
            via="web",
            title=UNCHANGED if text is None else text,
            detail=UNCHANGED if tip is None else tip,
            assignee=assignee,
        )
        return {"ok": True, "key": str(item_id)}

    async def set_owner(self, viewer: str, client: str, stream: str, owner: Any) -> dict:
        stream = canon(stream)
        async with self.db.pool.acquire() as conn:
            target = await self._client(conn, viewer, client)
            people = await self._people(conn, viewer)
            if owner and owner not in people:
                raise HubError(422, "owner must be a member of the Tin team.")
            done = await conn.execute(
                """UPDATE work_streams SET assignee_clerk_user_id = $3, updated_at = now()
                   WHERE project_id = $1 AND stream = $2""",
                target["project_id"],
                stream,
                owner or None,
            )
        if done.endswith(" 0"):
            raise NOT_FOUND
        return {"ok": True}

    async def add_stream(self, viewer: str, client: str, stream: str) -> dict:
        """Add a stream from the templates; adding a closed one brings it back, not started."""

        stream = canon(stream)
        files = await HubFiles(self.db, self.storage, self.team_project_id).load()
        catalog = {entry["id"]: entry["name"] for entry in await self._catalog(files)}
        if stream not in catalog:
            raise HubError(422, "stream must be one of the templates.")
        async with self.db.pool.acquire() as conn:
            target = await self._client(conn, viewer, client)
            people = await self._people(conn, viewer)
            async with conn.transaction():
                added = await conn.execute(
                    """INSERT INTO work_streams (project_id, stream, name, assignee_clerk_user_id,
                         position)
                       SELECT $1, $2, $3, $4, coalesce(max(position), -1) + 1
                       FROM work_streams WHERE project_id = $1
                       ON CONFLICT (project_id, stream) DO NOTHING""",
                    target["project_id"],
                    stream,
                    catalog[stream],
                    viewer if viewer in people else None,
                )
                mark = await conn.fetchval(
                    """SELECT status FROM work_marks WHERE project_id = $1 AND stream = $2
                       AND key = '_state' ORDER BY id DESC LIMIT 1""",
                    target["project_id"],
                    stream,
                )
                if added.endswith(" 0") and mark == "closed":
                    await conn.execute(
                        """INSERT INTO work_marks
                             (project_id, stream, key, status, actor_clerk_user_id, via)
                           VALUES ($1, $2, '_state', 'none', $3, 'web')""",
                        target["project_id"],
                        stream,
                        viewer,
                    )
        return {"ok": True}

    # For agents.

    async def streams_for(self, viewer: str, project_id: UUID) -> dict:
        """A client's streams and steps with their circles, for list_work_streams."""

        files = await HubFiles(self.db, self.storage, self.team_project_id).load()
        async with self.db.pool.acquire() as conn:
            await self.work._team(viewer)
            await self.work._project(conn, project_id, viewer)
            row = await conn.fetchrow(
                "SELECT * FROM work_clients WHERE project_id = $1", project_id
            )
            if row is None:
                return {"client": None, "streams": []}
            people = await self._people(conn, viewer)
            marks = (await self._marks(conn, [project_id]))[project_id]
            trackers: dict[str, dict] = {}
            view = await self._client_view(
                conn,
                files,
                row,
                people,
                marks,
                team=True,
                viewer=viewer,
                tasks=False,
                trackers=trackers,
            )

        def when(stream: str, key: str):
            mark = marks.get(f"{stream}|{key}")
            return mark["when"] if mark and mark.get("when") else None

        def step(stream: str, group: str, r: dict, items: dict[str, list[dict]]) -> dict:
            listed = []
            times = [t for t in [when(stream, r["key"])] if t]
            for item in items.get(r["page"], []):
                at = when(stream, item["key"])
                if at:
                    times.append(at)
                    item = {**item, "changed_at": at.isoformat()}
                listed.append(item)
            return {
                "key": r["key"],
                "title": r["title"],
                "status": r["status"],
                **({"group": group} if group and group != "Setup" else {}),
                **({"changed_at": max(times).isoformat()} if times else {}),
                "items": listed,
            }

        streams = []
        for it in view["items"]:
            items = page_items(trackers[it["stream"]]) if it["stream"] in trackers else {}
            streams.append(
                {
                    "stream": it["stream"],
                    "name": it["name"],
                    "state": it["state"],
                    "owner": (it["owner"] or {}).get("name"),
                    "steps": [
                        step(it["stream"], g["name"], r, items)
                        for g in it.get("groups", [])
                        for r in g["rows"]
                    ],
                }
            )
        return {"client": row["slug"], "streams": streams}

    async def file_status(self, client_slug: str, stream: str, key: str) -> str | None:
        files = await HubFiles(self.db, self.storage, self.team_project_id).load()
        return file_status(await self._tracker(files, client_slug, stream), key)

    async def set_owner_for(self, viewer: str, project_id: UUID, stream: str, owner: Any) -> dict:
        """Make a Tin team member (by name, first name, initials or user ID; "me"; or "none"
        for nobody) the owner of one of a client project's streams, for set_stream_owner."""

        if not isinstance(owner, str):
            raise HubError(422, "owner must be text.")
        async with self.db.pool.acquire() as conn:
            await self.work._team(viewer)
            await self.work._project(conn, project_id, viewer)
            slug = await conn.fetchval(
                "SELECT slug FROM work_clients WHERE project_id = $1", project_id
            )
            if slug is None:
                raise HubError(404, "this project has no streams on the Work pages")
            people = await self._people(conn, viewer)
        person = _owner(viewer, owner, people)
        try:
            await self.set_owner(viewer, slug, stream, person["id"] if person else "")
        except HubError as error:
            if error.status != 404:
                raise
            raise HubError(404, "no such stream: take stream from list_work_streams") from None
        return {"stream": canon(stream), "owner": person["name"] if person else None}


def _owner(viewer: str, value: str, people: dict[str, dict]) -> dict | None:
    """The Tin team member a stream's owner names, or None for nobody."""

    wanted = " ".join(value.split()).casefold()
    if wanted in ("", "none", "nobody", "unassigned"):
        return None
    member = viewer if wanted == "me" else value.strip()
    if member in people:
        return people[member]
    persons = _unique(people.values())
    for match in (
        lambda p: p["name"].casefold() == wanted,
        lambda p: p["initials"].casefold() == wanted,
        lambda p: p["name"].split()[0].casefold() == wanted,
    ):
        found = [p for p in persons if match(p)]
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            listed = ", ".join(f"{p['name']} ({p['initials']})" for p in found)
            raise HubError(422, f"{value!r} could be {listed}. Use the full name.")
    known = ", ".join(f"{p['name']} ({p['initials']})" for p in persons)
    raise HubError(422, f"No member of the Tin team is called {value!r}. Members: {known}.")


def _unique(people) -> list[dict]:
    seen, out = set(), []
    for person in people:
        if person["id"] not in seen:
            seen.add(person["id"])
            out.append(person)
    return out


def _client_head(row) -> dict:
    return {"id": row["slug"], "name": row["name"], "logo": bool(row["logo"])}


def _weeks(weekly: dict | None) -> list[dict]:
    if not weekly:
        return []
    weeks = [w for w in weekly.get("weeks") or [] if isinstance(w, dict) and w.get("id")]
    weeks.sort(key=lambda w: str(w["id"]), reverse=True)
    return [
        {"id": w["id"], "title": w.get("title") or w["id"], "state": w.get("state") or "none"}
        for w in weeks
    ]
