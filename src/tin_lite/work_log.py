"""A client project's running log: rows in Postgres that Tin renders into the root log.md.

Agents add lines with log_work and read the recent ones with read_log; marking a task done and a
filed Circleback meeting add theirs. Each line is an insert, so two agents logging at once never
collide, and nobody reads the whole file to add one line or sends it back. Tin is log.md's only
writer: it renders the file from the rows after each change and refuses other edits to it
(project_files.py). A project with a log.md and no rows yet has its file imported on first use,
lines and authors as they were.

Agents change or remove only their own lines. An imported line counts as the reader's when its
author is their name or their agent ("Ege's agent").
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from tin_lite.work import Work, WorkError, _since, done_text, member_names, short_name

logger = logging.getLogger(__name__)

LOG_PATH = "log.md"
# read_log shows this much by default: most agents start fresh and want the last two days.
RECENT = timedelta(hours=48)
# ... and at least this many of the newest lines, so a quiet project still shows its latest.
FLOOR = 10
# Characters of log per answer, under the MCP answer budget with room for the rest.
LOG_BUDGET = 16_000
TEXT_LIMIT = 2000
MAX_LINES = 20
RENDER_TRIES = 4
DEFAULT_HEADER = (
    "# {name} log\n"
    "One section per day, oldest first. Each line: whose agent, what was done, the result, "
    "where it lives."
)

DAY = re.compile(r"^## (\d{4}-\d{2}-\d{2})\s*$")
LINE = re.compile(r"^- \(([^()\n]{1,80})\) (\S.*)$")


# ---- the file ----------------------------------------------------------------------------------


def parse_log(text: str) -> tuple[str, list[tuple[date, str | None, str]]]:
    """A log.md as its header (everything above the first day) and its lines in order. A line
    that doesn't name an author is kept as written, with author None."""

    header: list[str] = []
    entries: list[tuple[date, str | None, str]] = []
    day: date | None = None
    for raw in text.replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        found = DAY.match(line)
        if found:
            try:
                day = date.fromisoformat(found.group(1))
                continue
            except ValueError:
                pass
        if day is None:
            header.append(line)
        elif line.strip():
            named = LINE.match(line)
            if named:
                entries.append((day, named.group(1).strip(), named.group(2).strip()))
            else:
                entries.append((day, None, line))
    return "\n".join(header).strip("\n"), entries


def entry_line(author: str | None, text: str) -> str:
    return f"- ({author}) {text}" if author else text


def render_log(header: str, entries) -> str:
    """The log.md text: the header, then one `## YYYY-MM-DD` section per day, oldest first."""

    sections: dict[date, list[str]] = {}
    for entry in entries:
        sections.setdefault(entry["day"], []).append(entry_line(entry["author"], entry["text"]))
    parts = [header.strip("\n")] if header.strip() else []
    for day in sorted(sections):
        parts.append(f"## {day.isoformat()}\n" + "\n".join(sections[day]))
    return "\n\n".join(parts) + "\n"


def clean_line(value: Any, field: str = "line") -> str:
    """One line of log text: a single line, without the bullet or author Tin adds."""

    from tin_lite.project_files import credential_findings

    if not isinstance(value, str):
        raise WorkError(422, f"each {field} must be text.")
    text = " ".join(value.split())
    if text.startswith("- "):
        if LINE.match(text):
            raise WorkError(422, f"Leave the author out of the {field}: Tin adds it.")
        text = text[2:].lstrip()
    if not text:
        raise WorkError(422, f"a {field} can't be empty.")
    if len(text) > TEXT_LIMIT:
        raise WorkError(422, f"a {field} can be up to {TEXT_LIMIT:,} characters.")
    if found := credential_findings(text):
        raise WorkError(422, f"a {field} looks like it holds {found[0]}; keep it out of the log.")
    return text


def project_zone(project) -> ZoneInfo:
    try:
        return ZoneInfo(project.timezone or "UTC")
    except Exception:  # noqa: BLE001
        return ZoneInfo("UTC")


# ---- rows and the file, for anything that writes the log ----------------------------------------


class StorageFiles:
    """Project files through code.storage and the project file service. Commits may write
    log.md: whoever commits through this renders it from the rows."""

    def __init__(self, database, storage) -> None:
        self.database, self.storage = database, storage

    async def snapshot(self, project) -> tuple[list[str], str]:
        return await self.storage.list_canonical_files(
            repo_id=project.state_repo_id, branch=project.canonical_branch
        )

    async def read(self, project, revision: str, path: str) -> str:
        data = await self.storage.read_canonical_artifact(
            repo_id=project.state_repo_id, commit_sha=revision, path=path
        )
        return data.decode("utf-8", errors="replace")

    async def commit(self, project, actor, request_id, revision, message, changes) -> None:
        from tin_lite.project_files import ProjectFileService

        await ProjectFileService(database=self.database, storage=self.storage).commit(
            project=project,
            actor_clerk_user_id=actor,
            client_id=None,
            request_id=request_id,
            expected_revision=revision,
            message=message,
            changes=changes,
            log_writer=True,
        )


async def has_log(db, project_id: UUID) -> bool:
    return bool(
        await db.pool.fetchval("SELECT true FROM work_logs WHERE project_id = $1", project_id)
    )


async def ensure_log(db, files, project, *, create: bool, snapshot=None) -> bool:
    """Whether the project has a log, importing its log.md the first time. With `create`, a
    project without one starts it. `snapshot` is the (paths, revision) already read, if any."""

    if await has_log(db, project.id):
        return True
    header, entries, revision = None, [], None
    if files is not None:
        paths, revision = snapshot or await files.snapshot(project)
        if LOG_PATH in paths:
            header, entries = parse_log(await files.read(project, revision, LOG_PATH))
    if header is None:
        if not create:
            return False
        header, revision = DEFAULT_HEADER.format(name=project.name), None
    async with db.pool.acquire() as conn, conn.transaction():
        made = await conn.fetchval(
            """INSERT INTO work_logs (project_id, header, imported_from)
               VALUES ($1, $2, $3) ON CONFLICT (project_id) DO NOTHING RETURNING true""",
            project.id,
            header[:4000],
            revision,
        )
        if made and entries:
            await conn.executemany(
                """INSERT INTO work_log_entries (project_id, day, author, text, via)
                   VALUES ($1, $2, $3, $4, 'import')""",
                [(project.id, day, author, text[:4000]) for day, author, text in entries],
            )
    return True


async def add_line(
    conn,
    project_id: UUID,
    *,
    day: date,
    author: str,
    text: str,
    via: str,
    actor: str | None = None,
    client_id: str | None = None,
    source: str | None = None,
) -> int:
    """Insert one line. A line with a `source` already logged is that line, not a second one."""

    entry_id = await conn.fetchval(
        """INSERT INTO work_log_entries
             (project_id, day, author, author_clerk_user_id, text, via, client_id, source)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
           ON CONFLICT (project_id, source) DO UPDATE SET text = EXCLUDED.text
           RETURNING id""",
        project_id,
        day,
        author,
        actor,
        text[:4000],
        via,
        (client_id or None) and client_id[:200],
        source,
    )
    await conn.execute("UPDATE work_logs SET changed_at = now() WHERE project_id = $1", project_id)
    return entry_id


async def log_text(db, project_id: UUID) -> str:
    log = await db.pool.fetchrow("SELECT header FROM work_logs WHERE project_id = $1", project_id)
    entries = await db.pool.fetch(
        """SELECT day, author, text FROM work_log_entries
           WHERE project_id = $1 AND removed_at IS NULL ORDER BY day, id""",
        project_id,
    )
    return render_log(log["header"] if log else "", entries)


async def render(db, files, project, actor: str) -> str:
    """Write log.md from the rows: "written" or "not updated: <why>". The revision is read
    before the rows, so a commit racing another is refused and redone with what both added."""

    if files is None:
        return "not updated: project files aren't available here"
    from tin_lite.project_files import StaleProjectRevisionError

    for _ in range(RENDER_TRIES):
        try:
            paths, revision = await files.snapshot(project)
            started = datetime.now(UTC)
            content = await log_text(db, project.id)
            current = await files.read(project, revision, LOG_PATH) if LOG_PATH in paths else None
            if current != content:
                await files.commit(
                    project,
                    actor,
                    uuid4(),
                    revision,
                    "Update log.md from the project's log",
                    [{"operation": "upsert", "path": LOG_PATH, "content": content}],
                )
            await db.pool.execute(
                """UPDATE work_logs SET rendered_at = $2
                   WHERE project_id = $1 AND changed_at <= $2""",
                project.id,
                started,
            )
            return "written"
        except StaleProjectRevisionError:
            continue
        except Exception as error:  # noqa: BLE001
            logger.warning("log.md not rendered: %s", type(error).__name__)
            return f"not updated: {str(error)[:200] or type(error).__name__}"
    return "not updated: the project's files kept changing; the next line will update it"


# ---- the service agents and the Work page use ---------------------------------------------------


class WorkLog:
    def __init__(self, work: Work):
        self.work, self.db = work, work.db
        self.files = StorageFiles(work.db, work.storage) if work.storage is not None else None

    async def _project(self, project_id: UUID, viewer: str):
        await self.work._team(viewer)
        async with self.db.pool.acquire() as conn:
            await self.work._project(conn, project_id, viewer)
        project = await self.db.get_project(project_id)
        if project is None:
            raise WorkError(404, "project not found")
        return project

    async def _names(self, project_id: UUID, viewer: str) -> tuple[str, set[str]]:
        """The viewer's short name among the project's members ("Ege D." when another Ege is
        one), and every name their lines may carry."""

        async with self.db.pool.acquire() as conn:
            members = (await self.work._members(conn, [project_id]))[project_id]
        everyone = await member_names(self.work.profiles, members | {viewer})
        if viewer not in everyone:
            return "A teammate", set()
        full = everyone[viewer]
        short = short_name(full, everyone.values())
        names = {short, full.split()[0]}
        return short, {label for name in names for label in (name, f"{name}'s agent")}

    async def add(
        self,
        project_id: UUID,
        viewer: str,
        *,
        via: str,
        lines: Any = None,
        fix: Any = None,
        client_id: str | None = None,
    ) -> dict[str, Any]:
        """Add the viewer's lines under today, and change or remove (text "") their own."""

        lines, fix = list(lines or []), list(fix or [])
        if not lines and not fix:
            raise WorkError(422, "Give lines to add, or fix to change your own.")
        if len(lines) + len(fix) > MAX_LINES:
            raise WorkError(422, f"Up to {MAX_LINES} lines a call.")
        texts = [clean_line(line) for line in lines]
        fixes = []
        for change in fix:
            if not isinstance(change, dict) or set(change) - {"id", "text"} or "id" not in change:
                raise WorkError(422, 'each fix is {"id": <line id>, "text": "..."}.')
            try:
                entry_id = int(change["id"])
            except (TypeError, ValueError):
                raise WorkError(422, "a fix's id is the number read_log shows.") from None
            text = change.get("text")
            fixes.append((entry_id, None if text in (None, "") else clean_line(text, "fix")))
        project = await self._project(project_id, viewer)
        await ensure_log(self.db, self.files, project, create=True)
        short, mine = await self._names(project_id, viewer)
        author = f"{short}'s agent" if via == "mcp" else short
        today = datetime.now(project_zone(project)).date()
        added, already, changed = [], 0, []
        async with self.db.pool.acquire() as conn, conn.transaction():
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", f"work-log:{project.id}"
            )
            for text in texts:
                # The same line from the same author on the same day is a retry, not news.
                if await conn.fetchval(
                    """SELECT true FROM work_log_entries WHERE project_id = $1 AND day = $2
                       AND author = $3 AND text = $4 AND removed_at IS NULL""",
                    project.id,
                    today,
                    author,
                    text,
                ):
                    already += 1
                    continue
                added.append(
                    await add_line(
                        conn,
                        project.id,
                        day=today,
                        author=author,
                        text=text,
                        via=via,
                        actor=viewer,
                        client_id=client_id,
                    )
                )
            for entry_id, text in fixes:
                row = await conn.fetchrow(
                    """SELECT author, author_clerk_user_id FROM work_log_entries
                       WHERE id = $1 AND project_id = $2 AND removed_at IS NULL FOR UPDATE""",
                    entry_id,
                    project.id,
                )
                if row is None:
                    raise WorkError(404, f"no line {entry_id} in this project's log.")
                owner = row["author_clerk_user_id"]
                if owner != viewer and (owner is not None or row["author"] not in mine):
                    raise WorkError(
                        403,
                        f"line {entry_id} is {row['author'] or 'someone else'}'s: "
                        "change only your own lines.",
                    )
                if text is None:
                    await conn.execute(
                        "UPDATE work_log_entries SET removed_at = now() WHERE id = $1", entry_id
                    )
                else:
                    await conn.execute(
                        "UPDATE work_log_entries SET text = $2, edited_at = now() WHERE id = $1",
                        entry_id,
                        text,
                    )
                changed.append(entry_id)
            if changed:
                await conn.execute(
                    "UPDATE work_logs SET changed_at = now() WHERE project_id = $1", project.id
                )
        out: dict[str, Any] = {"day": today.isoformat(), "added": added}
        if already:
            out["already_there"] = already
        if changed:
            out["changed"] = changed
        if added or changed:
            out["log_md"] = await render(self.db, self.files, project, viewer)
        return out

    async def done(self, item, viewer: str, via: str, event_id: int, client_id) -> str:
        """The done task's line, however it was closed (an agent, or a person on the page)."""

        return await self.board_line(
            item["project_id"],
            viewer,
            via,
            done_text(item["title"], item["result"], item["result_url"]),
            source=f"work-event:{event_id}",
            client_id=client_id,
        )

    async def board_line(
        self,
        project_id: UUID,
        viewer: str,
        via: str,
        text: str,
        *,
        source: str,
        daily: bool = False,
        client_id: str | None = None,
    ) -> str:
        """A line the Work board writes for what was finished on it: "written", "no log.md", or
        what went wrong. The board change stands either way, and a line saved here reaches
        log.md with the next change if not now. `daily` keeps one line per source a day."""

        project = await self.db.get_project(project_id)
        if project is None:
            return "not written: project not found"
        try:
            if self.files is None and not await has_log(self.db, project.id):
                return "not written: project files aren't available here"
            if not await ensure_log(self.db, self.files, project, create=False):
                return "no log.md"
            short, _ = await self._names(project.id, viewer)
            today = datetime.now(project_zone(project)).date()
            if daily:
                source = f"{source}:{today.isoformat()}"
            if len(source) > 200:  # never truncate: two long keys would share a line
                source = "sha256:" + hashlib.sha256(source.encode()).hexdigest()
            async with self.db.pool.acquire() as conn, conn.transaction():
                await add_line(
                    conn,
                    project.id,
                    day=today,
                    author="Tin" if via == "tin" else f"{short}'s agent" if via == "mcp" else short,
                    text=text,
                    via=via,
                    actor=viewer,
                    client_id=client_id,
                    source=source,
                )
        except Exception as error:  # noqa: BLE001
            logger.warning("Work log line not saved: %s", type(error).__name__)
            return f"not written: {str(error)[:200] or type(error).__name__}"
        rendered = await render(self.db, self.files, project, viewer)
        return "written" if rendered == "written" else f"saved; log.md {rendered}"

    async def read(
        self, project_id: UUID, viewer: str, *, since: Any = None, offset: int = 0
    ) -> dict[str, Any]:
        """The newest lines, oldest first, as log.md shows them, within LOG_BUDGET."""

        if offset < 0:
            raise WorkError(422, "offset is 0 or more.")
        given = _since(since)
        project = await self._project(project_id, viewer)
        if not await ensure_log(self.db, self.files, project, create=False):
            return {
                "project": project.name,
                "log": "",
                "lines": 0,
                "note": "This project has no log yet; log_work starts one.",
            }
        zone = project_zone(project)
        now = datetime.now(zone)
        if given and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(since).strip()):
            start = given.date()  # a bare date is that day in the project's own timezone
        else:
            start = given.astimezone(zone).date() if given else (now - RECENT).date()
        rows = await self.db.pool.fetch(
            """SELECT id, day, author, author_clerk_user_id, text FROM work_log_entries
                WHERE project_id = $1 AND removed_at IS NULL AND day >= $2
                ORDER BY day DESC, id DESC LIMIT 5000""",
            project.id,
            start,
        )
        if len(rows) < FLOOR and given is None:
            rows = await self.db.pool.fetch(
                """SELECT id, day, author, author_clerk_user_id, text FROM work_log_entries
                    WHERE project_id = $1 AND removed_at IS NULL
                    ORDER BY day DESC, id DESC LIMIT $2""",
                project.id,
                FLOOR,
            )
            if rows:
                start = min(start, rows[-1]["day"])
        _, mine = await self._names(project_id, viewer)
        page, used = [], 0
        for row in rows[offset:]:
            line = entry_line(row["author"], row["text"])
            owner = row["author_clerk_user_id"]
            if owner == viewer or (owner is None and row["author"] in mine):
                line += f" [{row['id']}]"
            if page and used + len(line) + 16 > LOG_BUDGET:
                break
            page.append((row["day"], line))
            used += len(line) + 1
        sections: dict[date, list[str]] = {}
        for day, line in reversed(page):
            sections.setdefault(day, []).append(line)
        # Lines older than the ones this read covers (since= reaches them).
        older = await self.db.pool.fetchval(
            """SELECT count(*) FROM work_log_entries
                   WHERE project_id = $1 AND removed_at IS NULL""",
            project.id,
        ) - len(rows)
        following = offset + len(page)
        return {
            "project": project.name,
            "today": now.date().isoformat(),
            "from": start.isoformat(),
            "log": "\n\n".join(
                f"## {day.isoformat()}\n" + "\n".join(lines)
                for day, lines in sorted(sections.items())
            ),
            "lines": len(page),
            **({"next": following} if following < len(rows) else {}),
            **({"older_lines": older} if older else {}),
        }
