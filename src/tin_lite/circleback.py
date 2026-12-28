"""Circleback meetings filed in a project's files.

A Circleback automation's "Send webhook request" step posts each meeting it matches to
`POST /webhooks/circleback/{token}`: notes, action items, attendees and transcript. Tin keeps
the meeting, answers, and then files it as one Markdown file under `meetings/<folder>/`, in the
layout the team's earlier call notes use, with a line in the project's `log.md` when it has one.

Which folder is decided by who was invited. `meetings/routing.json` in the project maps each
client folder to the email domains (or whole addresses) of its people; a meeting goes to the
folder with the most attendees, and one with nobody from a client (the team's own calls, Slack
huddles, prospects) goes to the default folder. Without that file every meeting goes to the
default, `tin`.

When several members record the same call, each recording arrives on its own, within minutes of
the first. The first is kept and the others as duplicates of it: same calendar event (iCal UID)
on the same day, or, for calls without an invite such as huddles, started within minutes of each
other and lasting about as long. A call is filed once SETTLE has passed since its first
recording arrived, from its longest recording (one member may have joined late or left early),
with the other recordings' notes and action items under it: two notetakers often catch
different action items. When one recorder stops early, a call can be filed while it still goes on;
a much longer recording that arrives later then takes the file's place, and the call's tasks are
read again.

Circleback signs each request: an HMAC-SHA256 of the body under the webhook step's secret, in
`X-Signature`. Once the project's secret is stored (`tin-lite circleback secret`), Tin refuses
any request without a valid signature. The webhook intake answers while the main process
restarts for a deploy; the main process's sweep files what it kept.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import hmac
import json
import logging
import re
import secrets
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request, Response

from tin_lite import work_log

logger = logging.getLogger(__name__)
router = APIRouter()

ROUTING_PATH = "meetings/routing.json"
DEFAULT_FOLDER = "tin"
LOG_PATH = work_log.LOG_PATH
# A meeting with its whole transcript: a runaway guard well above a three-hour call.
MAX_BODY = 8_000_000
# Keeping the meeting must finish well inside Circleback's five minutes.
RECEIVE_SECONDS = 20
# How often the main process files meetings still waiting.
SWEEP_SECONDS = 60
# Every recording of one call arrives within a few minutes of the first (seen: under three); the
# call is filed this long after its first recording arrived, so it is filed from all of them.
SETTLE = timedelta(minutes=10)
# Attempts before a meeting stops being retried; its error stays on the row.
MAX_ATTEMPTS = 20
# Two recordings without a calendar event are one call when they start this close together...
SAME_CALL_START = timedelta(minutes=10)
# ...and last about as long: within this many seconds, or this share of the longer one.
SAME_CALL_SECONDS = 300
SAME_CALL_SHARE = 0.25
# Two recordings of one calendar event: the same event on the same day (a weekly call shares
# its UID across weeks).
SAME_EVENT_WITHIN = timedelta(hours=12)
FOLDER = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
TURKISH = str.maketrans("ıİşŞğĞüÜöÖçÇ", "iIsSgGuUoOcC")


class CirclebackError(Exception):
    """A refusal with Tin's own reason."""


# The meeting as Circleback sends it.


@dataclass(frozen=True)
class Meeting:
    meeting_id: str
    name: str
    started_at: datetime
    duration_seconds: int
    ical_uid: str | None
    attendees: tuple[tuple[str, str], ...]  # (name, email), email lowercased, may be ""
    notes: str
    action_items: tuple[dict[str, Any], ...]
    transcript: tuple[dict[str, Any], ...]


def meeting(payload: dict[str, Any], *, now: datetime | None = None) -> Meeting:
    """Read Circleback's payload leniently; only a meeting ID is required."""

    meeting_id = str(payload.get("id") or "").strip()
    if not meeting_id or len(meeting_id) > 200:
        raise CirclebackError("the payload has no meeting id")
    name = " ".join(str(payload.get("name") or "").split())[:500] or "Untitled meeting"
    started = _when(payload.get("createdAt")) or now or datetime.now(UTC)
    try:
        duration = max(0, int(float(payload.get("duration") or 0)))
    except (TypeError, ValueError):
        duration = 0
    ical = str(payload.get("icalUid") or "").strip()[:1000] or None
    attendees = []
    for person in payload.get("attendees") or []:
        if not isinstance(person, dict):
            continue
        email = str(person.get("email") or "").strip().lower()
        attendees.append((" ".join(str(person.get("name") or "").split()), email))
    items = tuple(item for item in payload.get("actionItems") or [] if isinstance(item, dict))
    transcript = tuple(part for part in payload.get("transcript") or [] if isinstance(part, dict))
    notes = payload.get("notes")
    return Meeting(
        meeting_id=meeting_id,
        name=name,
        started_at=started,
        duration_seconds=duration,
        ical_uid=ical,
        attendees=tuple(attendees),
        notes=notes.strip() if isinstance(notes, str) else "",
        action_items=items,
        transcript=transcript,
    )


def _when(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def signature_ok(secret: str, body: bytes, header: str | None) -> bool:
    if not header:
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.strip().lower().removeprefix("sha256="))


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# Where a meeting goes.


@dataclass(frozen=True)
class Routing:
    default: str = DEFAULT_FOLDER
    # folder -> domains and whole addresses, lowercased, in the file's order
    clients: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # our own people's addresses (or domains) that never count for a client: a teammate who
    # came from a client and is still invited at the client's address
    team: tuple[str, ...] = ()


def routing(text: str | None) -> Routing:
    """Read meetings/routing.json; a missing or unreadable file routes everything to `tin`.

    {"default": "tin", "team": ["alp@cruvo.app"],
     "clients": {"cruvo": ["getcruvo.com", "cruvo.app", "kaan@gmail.com"], ...}}
    """

    if not text:
        return Routing()
    try:
        data = json.loads(text)
    except ValueError:
        logger.warning("meetings/routing.json is not JSON; filing to the default folder")
        return Routing()
    if not isinstance(data, dict):
        return Routing()
    default = str(data.get("default") or DEFAULT_FOLDER).strip().lower()
    if not FOLDER.fullmatch(default):
        default = DEFAULT_FOLDER
    team = data.get("team")
    team = tuple(
        str(entry).strip().lower().lstrip("@")
        for entry in (team if isinstance(team, list) else [])
        if str(entry).strip()
    )
    clients = []
    listed = data.get("clients")
    for folder, entries in (listed if isinstance(listed, dict) else {}).items():
        folder = str(folder).strip().lower()
        if not FOLDER.fullmatch(folder) or not isinstance(entries, list):
            continue
        cleaned = tuple(
            str(entry).strip().lower().lstrip("@") for entry in entries if str(entry).strip()
        )
        if cleaned:
            clients.append((folder, cleaned))
    return Routing(default=default, clients=tuple(clients), team=team)


def _matches(email: str, entries: tuple[str, ...]) -> bool:
    """Whether an address is one of `entries`: a whole address, or a domain or its subdomain."""

    domain = email.rsplit("@", 1)[1]
    return any(
        email == entry if "@" in entry else domain == entry or domain.endswith("." + entry)
        for entry in entries
    )


def folder_for(found: Meeting, rules: Routing) -> str:
    """The client folder with the most invited people, else the default folder. Addresses on
    the team list never count."""

    counts: dict[str, int] = {}
    for _, email in found.attendees:
        if "@" not in email or _matches(email, rules.team):
            continue
        for folder, entries in rules.clients:
            if _matches(email, entries):
                counts[folder] = counts.get(folder, 0) + 1
                break
    if not counts:
        return rules.default
    order = [folder for folder, _ in rules.clients]
    return max(counts, key=lambda folder: (counts[folder], -order.index(folder)))


def much_longer(duration: int, filed: int) -> bool:
    """Whether a recording holds a real part of the call the filed one doesn't."""

    return duration - filed > max(SAME_CALL_SECONDS, SAME_CALL_SHARE * duration)


def same_call(a: Meeting, started: datetime, duration: int, ical_uid: str | None) -> bool:
    """Whether a kept recording (started, duration, ical_uid) is the same call as `a`."""

    if a.ical_uid or ical_uid:
        return a.ical_uid == ical_uid and abs(a.started_at - started) <= SAME_EVENT_WITHIN
    if abs(a.started_at - started) > SAME_CALL_START:
        return False
    longer = max(a.duration_seconds, duration)
    return abs(a.duration_seconds - duration) <= max(SAME_CALL_SECONDS, SAME_CALL_SHARE * longer)


# The file.


def slug(text: str, limit: int = 60) -> str:
    plain = unicodedata.normalize("NFKD", text.translate(TURKISH))
    plain = plain.encode("ascii", "ignore").decode().lower()
    words = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")
    return (words[:limit].rstrip("-")) or "meeting"


def file_path(found: Meeting, folder: str, zone: ZoneInfo) -> str:
    day = found.started_at.astimezone(zone).date().isoformat()
    short = re.sub(r"[^A-Za-z0-9]", "", found.meeting_id)[-8:] or "meeting"
    return f"meetings/{folder}/{day}-{slug(found.name)}-{short}.md"


def _clock(seconds: Any) -> str:
    try:
        total = max(0, int(float(seconds)))
    except (TypeError, ValueError):
        return ""
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def _line(text: Any) -> str:
    return " ".join(str(text or "").split())


def _action_items(items: tuple[dict[str, Any], ...]) -> list[str]:
    out = []
    for item in items:
        done = "x" if str(item.get("status") or "").upper() == "DONE" else " "
        title = _line(item.get("title")) or "Untitled"
        assignee = item.get("assignee") if isinstance(item.get("assignee"), dict) else {}
        who = _line(assignee.get("name") or assignee.get("email"))
        out.append(f"- [{done}] {title}" + (f" ({who})" if who else ""))
        description = _line(item.get("description"))
        if description and description != title:
            out.append(f"  {description}")
    return out or ["None."]


def earlier_notes(text: str) -> str:
    """The notes and action items of a call's file as it was first written, as another
    recording's under the longer one that takes its place."""

    title = text.split("\n", 1)[0].removeprefix("# ").strip() or "Untitled meeting"
    body = text.split("\n## Transcript", 1)[0]
    found = re.search(r"(?m)^## Summary$", body)
    body = body[found.start() :] if found else ""
    body = re.sub(r"(?m)^## (.+)$", r"\1:", body).strip()
    return f"### {title} (filed first)\n\n{body or 'No notes from Circleback.'}"


def render(
    found: Meeting, zone: ZoneInfo, others: tuple[Meeting, ...] = (), earlier: str | None = None
) -> str:
    """The call's file: `found`, its longest recording, in full; the notes and action items of
    any other recordings of it (`others`, and `earlier` from the file it replaces) under it,
    before the transcript."""

    day = found.started_at.astimezone(zone).date().isoformat()
    minutes = (found.duration_seconds + 30) // 60
    out = [
        f"# {found.name}",
        "",
        f"Date: {day} · Recorded with Circleback ({minutes} min) · Filed by Tin from Circleback",
    ]
    people = [
        f"{name} ({email})" if name and email else name or email
        for name, email in found.attendees
        if name or email
    ]
    if people:
        out.append(f"Attendees: {', '.join(people)}")
    out += ["", "## Summary", "", found.notes or "No notes from Circleback."]
    out += ["", "## Action items", "", *_action_items(found.action_items)]
    if others or earlier:
        out += [
            "",
            "## Other recordings of this call",
            "",
            "Someone else recorded this call too. Their notetaker's notes and action items "
            "follow; the transcript below is the longer recording's.",
        ]
        for other in others:
            minutes_other = (other.duration_seconds + 30) // 60
            began = other.started_at.astimezone(zone).strftime("%H:%M")
            out += ["", f"### {other.name} (from {began}, {minutes_other} min)", ""]
            out += [other.notes or "No notes from Circleback.", "", "Action items:", ""]
            out += _action_items(other.action_items)
        if earlier:
            out += ["", earlier]
    out += ["", "## Transcript", ""]
    if found.transcript:
        for part in found.transcript:
            text = _line(part.get("text"))
            if not text:
                continue
            speaker = _line(part.get("speaker")) or "Speaker"
            at = _clock(part.get("timestamp"))
            out += [f"**{speaker}** [{at}] {text}" if at else f"**{speaker}** {text}", ""]
    else:
        out += ["No transcript from Circleback.", ""]
    return "\n".join(out).rstrip() + "\n"


def log_line(folder: str, path: str) -> str:
    # Fixed form: the meeting's title is the invite's, written by whoever sent it, so it stays
    # in the meeting's own file and out of the log agents read first.
    return f"Call notes filed in meetings/{folder}/. `{path}`"


# Project files, behind a small seam the tests replace.


class Files(Protocol):
    async def snapshot(self, project) -> tuple[list[str], str]: ...

    async def read(self, project, revision: str, path: str) -> str: ...

    async def commit(
        self, project, actor: str, request_id: UUID, revision: str, message: str, changes: list
    ) -> None: ...


# Commits here render log.md from the project's log rows (work_log.py).
StorageFiles = work_log.StorageFiles


# The service.


class Meetings:
    def __init__(self, database, cipher, files: Files | None) -> None:
        self.db, self.cipher, self.files = database, cipher, files

    async def set_up(self, project_id: UUID, member: str) -> str:
        """A new token for the project (the old address stops working); shown only now."""

        if not await self.db.has_project_access(project_id=project_id, clerk_user_id=member):
            raise CirclebackError(f"{member} is not a member of project {project_id}")
        token = new_token()
        await self.db.pool.execute(
            """INSERT INTO circleback_hooks (project_id, token_hash, created_by)
               VALUES ($1, $2, $3)
               ON CONFLICT (project_id) DO UPDATE SET token_hash = EXCLUDED.token_hash,
                   created_by = EXCLUDED.created_by, created_at = now()""",
            project_id,
            token_hash(token),
            member,
        )
        return token

    async def set_secret(self, project_id: UUID, secret: str | None) -> None:
        secret = (secret or "").strip()
        sealed = self.cipher.encrypt(secret, context=f"circleback:{project_id}") if secret else None
        updated = await self.db.pool.fetchval(
            """UPDATE circleback_hooks SET secret_ciphertext = $2 WHERE project_id = $1
               RETURNING project_id""",
            project_id,
            sealed,
        )
        if updated is None:
            raise CirclebackError(f"project {project_id} has no Circleback address; set one up")

    async def set_tasks(self, project_id: UUID, on: bool) -> None:
        """Whether Tin files each new call's tasks on the Work board (meeting_tasks.py)."""

        updated = await self.db.pool.fetchval(
            "UPDATE circleback_hooks SET tasks = $2 WHERE project_id = $1 RETURNING project_id",
            project_id,
            on,
        )
        if updated is None:
            raise CirclebackError(f"project {project_id} has no Circleback address; set one up")

    async def status(self, project_id: UUID) -> dict[str, Any]:
        hook = await self.db.pool.fetchrow(
            "SELECT * FROM circleback_hooks WHERE project_id = $1", project_id
        )
        if hook is None:
            return {"set_up": False}
        counts = await self.db.pool.fetchrow(
            """SELECT count(*) FILTER (WHERE filed_at IS NOT NULL) AS filed,
                      count(*) FILTER (WHERE duplicate_of IS NOT NULL) AS duplicates,
                      count(*) FILTER (WHERE filed_at IS NULL AND duplicate_of IS NULL) AS waiting,
                      (SELECT file_error FROM circleback_meetings e WHERE e.project_id = $1
                         AND e.filed_at IS NULL AND e.file_error IS NOT NULL
                       ORDER BY e.received_at DESC LIMIT 1) AS last_error
               FROM circleback_meetings WHERE project_id = $1""",
            project_id,
        )
        tasks = await self.db.pool.fetchrow(
            """SELECT count(*) FILTER (WHERE tasks_run_id IS NOT NULL) AS tasks_started,
                      (SELECT tasks_error FROM circleback_meetings e WHERE e.project_id = $1
                         AND e.tasks_run_id IS NULL AND e.tasks_error IS NOT NULL
                       ORDER BY e.received_at DESC LIMIT 1) AS tasks_last_error
               FROM circleback_meetings WHERE project_id = $1""",
            project_id,
        )
        return {
            "set_up": True,
            "signed": hook["secret_ciphertext"] is not None,
            "tasks": hook["tasks"],
            **dict(tasks),
            "created_by": hook["created_by"],
            "last_received_at": hook["last_received_at"] and hook["last_received_at"].isoformat(),
            **dict(counts),
        }

    async def receive(self, token: str, body: bytes, signature: str | None) -> UUID | None:
        """Keep a posted meeting; the row to file, or None for a redelivery or a duplicate.
        Raises CirclebackError for a request Tin refuses."""

        if not token or len(token) > 200:
            raise CirclebackError("unknown address")
        if len(body) > MAX_BODY:
            raise CirclebackError("the meeting is larger than Tin accepts")
        hook = await self.db.pool.fetchrow(
            "SELECT * FROM circleback_hooks WHERE token_hash = $1", token_hash(token)
        )
        if hook is None:
            raise CirclebackError("unknown address")
        project_id = hook["project_id"]
        if hook["secret_ciphertext"] is not None:
            secret = self.cipher.decrypt(
                bytes(hook["secret_ciphertext"]), context=f"circleback:{project_id}"
            )
            if not signature_ok(secret, body, signature):
                raise CirclebackError("bad signature")
        try:
            payload = json.loads(body or b"{}")
        except ValueError as exc:
            raise CirclebackError("the body is not JSON") from exc
        if not isinstance(payload, dict):
            raise CirclebackError("the body is not a meeting")
        found = meeting(payload)
        async with self.db.pool.acquire() as conn, conn.transaction():
            # One project's meetings are kept one at a time, so two recorders of one call
            # arriving together still find each other.
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                f"circleback:{project_id}",
            )
            await conn.execute(
                "UPDATE circleback_hooks SET last_received_at = now() WHERE project_id = $1",
                project_id,
            )
            if await conn.fetchval(
                "SELECT true FROM circleback_meetings WHERE project_id = $1 AND meeting_id = $2",
                project_id,
                found.meeting_id,
            ):
                return None
            nearby = await conn.fetch(
                """SELECT id, started_at, duration_seconds, ical_uid, filed_at
                   FROM circleback_meetings
                   WHERE project_id = $1 AND duplicate_of IS NULL
                     AND started_at BETWEEN $2 AND $3
                   ORDER BY received_at""",
                project_id,
                found.started_at - SAME_EVENT_WITHIN,
                found.started_at + SAME_EVENT_WITHIN,
            )
            first = next(
                (
                    row
                    for row in nearby
                    if same_call(found, row["started_at"], row["duration_seconds"], row["ical_uid"])
                ),
                None,
            )
            original = first["id"] if first else None
            # A second recording is kept until the call is filed, which reads it too. One that
            # comes after waits for the sweep, which files the call again if it is much longer.
            row_id = uuid4()
            await conn.execute(
                """INSERT INTO circleback_meetings
                   (id, project_id, meeting_id, ical_uid, name, started_at, duration_seconds,
                    payload, duplicate_of)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8::jsonb, $9)""",
                row_id,
                project_id,
                found.meeting_id,
                found.ical_uid,
                found.name,
                found.started_at,
                found.duration_seconds,
                json.dumps(payload),
                original,
            )
        return None if original else row_id

    async def file(self, row_id: UUID) -> str | None:
        """Write one kept meeting into the project's files: its path, or None when it is
        already filed. Records the reason on the row when it can't."""

        row = await self.db.pool.fetchrow(
            """SELECT m.*, h.created_by FROM circleback_meetings m
               JOIN circleback_hooks h ON h.project_id = m.project_id WHERE m.id = $1""",
            row_id,
        )
        if row is None or row["filed_at"] is not None or row["payload"] is None:
            return None
        duplicates = await self.db.pool.fetch(
            """SELECT id, payload FROM circleback_meetings
               WHERE duplicate_of = $1 AND payload IS NOT NULL ORDER BY received_at""",
            row_id,
        )
        try:
            path, folder = await self._write(row, [d["payload"] for d in duplicates])
        except Exception as error:  # noqa: BLE001 - kept on the row; the sweep tries again
            reason = str(error)[:500] or type(error).__name__
            logger.warning("Circleback meeting not filed: %s", type(error).__name__)
            await self.db.pool.execute(
                """UPDATE circleback_meetings SET attempts = attempts + 1, file_error = $2
                   WHERE id = $1""",
                row_id,
                reason,
            )
            return None
        async with self.db.pool.acquire() as conn, conn.transaction():
            await conn.execute(
                """UPDATE circleback_meetings SET filed_at = now(), folder = $2, path = $3,
                       payload = NULL, file_error = NULL, attempts = attempts + 1
                   WHERE id = $1""",
                row_id,
                folder,
                path,
            )
            # Only those read: one that arrived meanwhile is looked at as a late one.
            await self._let_go(conn, duplicates)
        return path

    async def _let_go(self, conn, recordings) -> None:
        await conn.execute(
            "UPDATE circleback_meetings SET payload = NULL WHERE id = ANY($1::uuid[])",
            [r["id"] for r in recordings],
        )

    async def refile(self, row_id: UUID) -> str | None:
        """Look at the recordings that arrived after their call was filed. When one is much
        longer than what was filed, it takes the file's place and the call's tasks run again:
        the file's path. Else None, and only their rows are kept."""

        row = await self.db.pool.fetchrow(
            """SELECT m.*, h.created_by,
                      (SELECT max(r.duration_seconds) FROM circleback_meetings r
                       WHERE r.id = m.id OR (r.duplicate_of = m.id AND r.payload IS NULL)
                      ) AS filed_seconds
               FROM circleback_meetings m
               JOIN circleback_hooks h ON h.project_id = m.project_id
               WHERE m.id = $1 AND m.filed_at IS NOT NULL""",
            row_id,
        )
        if row is None:
            return None
        late = await self.db.pool.fetch(
            """SELECT id, payload, duration_seconds FROM circleback_meetings
               WHERE duplicate_of = $1 AND payload IS NOT NULL ORDER BY received_at""",
            row_id,
        )
        path = None
        if late and much_longer(max(r["duration_seconds"] for r in late), row["filed_seconds"]):
            try:
                path, folder = await self._write(row, [r["payload"] for r in late])
            except Exception as error:  # noqa: BLE001 - kept on the rows; the sweep tries again
                logger.warning("Circleback meeting not filed again: %s", type(error).__name__)
                await self.db.pool.execute(
                    """UPDATE circleback_meetings SET attempts = attempts + 1, file_error = $2
                       WHERE id = ANY($1::uuid[])""",
                    [r["id"] for r in late],
                    str(error)[:500] or type(error).__name__,
                )
                return None
        async with self.db.pool.acquire() as conn, conn.transaction():
            if path is not None:
                await conn.execute(
                    """UPDATE circleback_meetings SET refiled_at = now(), folder = $2, path = $3,
                           tasks_run_id = NULL, tasks_error = NULL, tasks_attempts = 0
                       WHERE id = $1""",
                    row_id,
                    folder,
                    path,
                )
            await self._let_go(conn, late)
        return path

    async def _write(self, row, duplicates: list = ()) -> tuple[str | None, str | None]:
        """Write the call's file from its recordings: its path and folder. A call filed before
        (refile) keeps its place, wherever someone has moved it; (None, None) when they
        deleted it, which stands."""

        from tin_lite.project_files import StaleProjectRevisionError

        if self.files is None:
            raise CirclebackError("project files aren't available here")
        project = await self.db.get_project(row["project_id"])
        if project is None:
            raise CirclebackError("project not found")
        if not await self.db.has_project_access(
            project_id=project.id, clerk_user_id=row["created_by"]
        ):
            raise CirclebackError("the member who set up Circleback has left the project")
        recordings = [
            meeting(json.loads(raw) if isinstance(raw, str) else raw)
            for raw in [row["payload"], *duplicates]
            if raw is not None
        ]
        # The longest recording is the call's; the first to arrive wins a tie.
        found = max(recordings, key=lambda r: r.duration_seconds)
        others = tuple(r for r in recordings if r is not found)
        # Who came, as every recorder saw it (each address once), decides the folder.
        people = {email: (name, email) for r in reversed(recordings) for name, email in r.attendees}
        everyone = dataclasses.replace(found, attendees=tuple(people.values()))
        try:
            zone = ZoneInfo(project.timezone or "UTC")
        except Exception:  # noqa: BLE001
            zone = ZoneInfo("UTC")
        again = row["filed_at"] is not None
        request_id = uuid4() if again else uuid5(NAMESPACE_URL, f"tin:circleback:{row['id']}")
        for _ in range(3):
            paths, revision = await self.files.snapshot(project)
            if again:
                path = _still_at(row["path"], paths)
                if path is None:
                    return None, None
                earlier = earlier_notes(await self.files.read(project, revision, path))
                content = render(found, zone, others, earlier)
                changes = [{"operation": "upsert", "path": path, "content": content}]
                try:
                    await self.files.commit(
                        project,
                        row["created_by"],
                        request_id,
                        revision,
                        f"File the longer recording of {path}",
                        changes,
                    )
                    return path, path.split("/")[1]
                except StaleProjectRevisionError:
                    request_id = uuid4()
                    continue
            rules = routing(
                await self.files.read(project, revision, ROUTING_PATH)
                if ROUTING_PATH in paths
                else None
            )
            folder = folder_for(everyone, rules)
            path = file_path(found, folder, zone)
            changes = [
                {"operation": "upsert", "path": path, "content": render(found, zone, others)}
            ]
            if await work_log.ensure_log(
                self.db, self.files, project, create=False, snapshot=(paths, revision)
            ):
                # The line is a row; log.md is rendered from the rows in the same commit.
                async with self.db.pool.acquire() as conn, conn.transaction():
                    await work_log.add_line(
                        conn,
                        project.id,
                        day=datetime.now(zone).date(),
                        author="Circleback",
                        text=log_line(folder, path),
                        via="tin",
                        actor=row["created_by"],
                        source=f"circleback:{row['id']}",
                    )
                changes.append(
                    {
                        "operation": "upsert",
                        "path": LOG_PATH,
                        "content": await work_log.log_text(self.db, project.id),
                    }
                )
            try:
                await self.files.commit(
                    project,
                    row["created_by"],
                    request_id,
                    revision,
                    f"File Circleback meeting {path}",
                    changes,
                )
                return path, folder
            except StaleProjectRevisionError:
                # Someone committed in between; a fresh request ID retries on the new head.
                request_id = uuid4()
        raise CirclebackError("the project's files kept changing; filing again shortly")

    async def waiting(self, limit: int = 20) -> list[UUID]:
        """Calls to file: their first recording came SETTLE ago or more, so the others have."""

        rows = await self.db.pool.fetch(
            """SELECT id FROM circleback_meetings
               WHERE filed_at IS NULL AND duplicate_of IS NULL AND payload IS NOT NULL
                 AND attempts < $1 AND received_at <= now() - $3::interval
               ORDER BY received_at LIMIT $2""",
            MAX_ATTEMPTS,
            limit,
            SETTLE,
        )
        return [row["id"] for row in rows]

    async def late(self, limit: int = 20) -> list[UUID]:
        """Filed calls with recordings that arrived after, SETTLE ago or more, and whose tasks
        aren't being filed right now."""

        rows = await self.db.pool.fetch(
            """SELECT m.id FROM circleback_meetings m
               JOIN circleback_meetings d ON d.duplicate_of = m.id
               LEFT JOIN workflow_runs r ON r.id = m.tasks_run_id
               WHERE m.filed_at IS NOT NULL AND d.payload IS NOT NULL AND d.attempts < $1
                 AND (r.id IS NULL OR r.status NOT IN ('pending', 'running'))
               GROUP BY m.id HAVING min(d.received_at) <= now() - $3::interval
               ORDER BY min(d.received_at) LIMIT $2""",
            MAX_ATTEMPTS,
            limit,
            SETTLE,
        )
        return [row["id"] for row in rows]


def _still_at(path: str, paths: list[str]) -> str | None:
    """Where a filed call's file is now: its own path, or the client folder someone moved it to."""

    if path in paths:
        return path
    name = path.rsplit("/", 1)[1]
    return next((p for p in paths if re.fullmatch(rf"meetings/[^/]+/{re.escape(name)}", p)), None)


def _meetings(runtime) -> Meetings:
    cipher = getattr(getattr(runtime, "integrations", None), "_cipher", None)
    storage = getattr(runtime, "storage", None)
    files = StorageFiles(runtime.database, storage) if storage is not None else None
    return Meetings(runtime.database, cipher, files)


async def _bounded_body(request: Request) -> bytes | None:
    """The body, or None as soon as it passes MAX_BODY (whatever Content-Length said)."""

    parts, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY:
            return None
        parts.append(chunk)
    return b"".join(parts)


@router.post("/webhooks/circleback/{token}", include_in_schema=False)
async def circleback_webhook(token: str, request: Request) -> Response:
    service = _meetings(request.app.state.runtime)
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > MAX_BODY:
        return Response(status_code=413)
    try:
        async with asyncio.timeout(RECEIVE_SECONDS):
            body = await _bounded_body(request)
            if body is None:
                return Response(status_code=413)
            # Kept only: the sweep files the call once its other recordings are in.
            await service.receive(token, body, request.headers.get("x-signature"))
    except CirclebackError as refusal:
        reason = str(refusal)
        status = 404 if reason == "unknown address" else 401 if "signature" in reason else 400
        return Response(status_code=status)
    except Exception:  # noqa: BLE001 - Circleback retries on anything but 2xx
        logger.exception("Circleback webhook failed")
        return Response(status_code=503)
    return Response(status_code=200)


async def waiting_meetings_loop(runtime, settings=None) -> None:
    """File the calls whose recordings are all in (and those that failed to file before), file
    again those a much longer recording came for, then start the tasks of each."""

    while True:
        await asyncio.sleep(SWEEP_SECONDS)
        try:
            service = _meetings(runtime)
            for row_id in await service.waiting():
                await service.file(row_id)
            for row_id in await service.late():
                await service.refile(row_id)
            if settings is not None:
                await start_tasks(runtime, settings)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("Circleback sweep failed")


# Each filed call gets one tasks run (meeting_tasks.py), started by the main process's sweep;
# a start that fails is tried again on later sweeps, then its reason is kept.
TASKS_ATTEMPTS = 5
TASKS_WITHIN = timedelta(days=2)


async def start_tasks(runtime, settings, limit: int = 10) -> int:
    """Start the tasks run of calls filed recently that have none: as the member who set up
    Circleback, on the project the call is filed in. Returns how many started."""

    from tin_lite import meeting_tasks
    from tin_lite.failures import public_error_text
    from tin_lite.run_service import start_workflow_run

    db = runtime.database
    team = getattr(settings, "work_team_project_id", None)
    if team is None:
        return 0
    # Only calls filed in the team's project: the Work board is the team's.
    rows = await db.pool.fetch(
        """SELECT m.id, m.project_id, m.refiled_at, h.created_by FROM circleback_meetings m
           JOIN circleback_hooks h ON h.project_id = m.project_id
           WHERE h.tasks AND m.project_id = $3 AND m.filed_at IS NOT NULL
             AND m.duplicate_of IS NULL
             AND m.tasks_run_id IS NULL AND m.tasks_error IS NULL
             AND coalesce(m.refiled_at, m.filed_at) > now() - $1::interval
           ORDER BY m.filed_at LIMIT $2""",
        TASKS_WITHIN,
        limit,
        UUID(str(team)),
    )
    if not rows:
        return 0
    workflow = await db.get_workflow(meeting_tasks.WORKFLOW_ID)
    started = 0
    for row in rows:
        # A call filed again gets a run of its own, not the first filing's.
        edition = f":{row['refiled_at'].isoformat()}" if row["refiled_at"] else ""
        try:
            if workflow is None:
                raise RuntimeError("Filing a call's tasks isn't available here.")
            if not await db.has_project_access(
                project_id=row["project_id"], clerk_user_id=row["created_by"]
            ):
                raise PermissionError("the member who set up Circleback has left the project")
            run = await start_workflow_run(
                runtime=runtime,
                settings=settings,
                workflow=workflow,
                project_id=row["project_id"],
                started_by_clerk_user_id=row["created_by"],
                start_idempotency_key=f"meeting-tasks:{row['id']}{edition}",
                input_payload={"meeting": str(row["id"])},
                trigger_source="api",
                _meeting_tasks=True,
            )
        except Exception as exc:  # noqa: BLE001 - kept with its reason; later sweeps retry
            logger.warning("Tasks for a Circleback call didn't start: %s", type(exc).__name__)
            reason = public_error_text(exc, "Tin couldn't start filing this call's tasks.")
            await db.pool.execute(
                """UPDATE circleback_meetings SET tasks_attempts = tasks_attempts + 1,
                       tasks_error = CASE WHEN tasks_attempts + 1 >= $3 THEN $2 END
                   WHERE id = $1""",
                row["id"],
                (reason or type(exc).__name__)[:500],
                TASKS_ATTEMPTS,
            )
            continue
        await db.pool.execute(
            "UPDATE circleback_meetings SET tasks_run_id = $2 WHERE id = $1", row["id"], run.id
        )
        started += 1
    return started
