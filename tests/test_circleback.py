"""Circleback's webhook: meetings kept, deduplicated across recorders, and filed by who came."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from test_connection_collection import USER
from test_connection_collection import collection_db as collection_db

from tin_lite import circleback
from tin_lite.integrations import CredentialCipher

STARTED = datetime(2026, 12, 9, 21, 30, tzinfo=UTC)
ISTANBUL = ZoneInfo("Europe/Istanbul")
RULES = json.dumps(
    {
        "default": "tin",
        "clients": {
            "cruvo": ["getcruvo.com"],
            "databasin": ["databasin.ai", "chris@gmail.com"],
        },
    }
)


def payload(**changes):
    base = {
        "id": 482913,
        "name": "Cruvo weekly: AI görünürlük",
        "createdAt": STARTED.isoformat().replace("+00:00", "Z"),
        "duration": 1830.4,
        "url": "https://meet.google.com/abc-defg-hij",
        "recordingUrl": "https://app.circleback.ai/recording/482913",
        "tags": ["client"],
        "icalUid": "weekly-cruvo@google.com",
        "attendees": [
            {"name": "Ege Demir", "email": "ege@tin.computer"},
            {"name": "Kaan", "email": "Kaan@GetCruvo.com"},
        ],
        "notes": "#### Overview\n- Agreed the question pages go live Friday.",
        "actionItems": [
            {
                "id": 1,
                "title": "Ship question pages",
                "description": "Ship question pages",
                "assignee": {"name": "Ege Demir", "email": "ege@tin.computer"},
                "status": "PENDING",
            },
            {
                "id": 2,
                "title": "Send the panel",
                "description": "Share last week's AI visibility panel",
                "assignee": None,
                "status": "DONE",
            },
        ],
        "transcript": [
            {"speaker": "Ege Demir", "text": "Let's start.", "timestamp": 3.2},
            {"speaker": "Kaan", "text": "  Sounds   good. ", "timestamp": 3725},
        ],
        "insights": {},
    }
    base.update(changes)
    return base


def sign(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


# The payload.


def test_a_meeting_reads_leniently():
    found = circleback.meeting(payload())
    assert found.meeting_id == "482913" and found.duration_seconds == 1830
    assert found.started_at == STARTED and found.ical_uid == "weekly-cruvo@google.com"
    assert found.attendees[1] == ("Kaan", "kaan@getcruvo.com")


def test_a_plausible_but_unusable_payload_still_reads_or_is_refused_by_name():
    # A huddle: no invite, no attendees, no notes yet, odd types where numbers belong.
    found = circleback.meeting(
        {"id": "h-1", "name": None, "duration": "n/a", "attendees": [None, "x"], "notes": 3}
    )
    assert found.name == "Untitled meeting" and found.duration_seconds == 0
    assert found.attendees == () and found.notes == "" and found.ical_uid is None
    with pytest.raises(circleback.CirclebackError, match="no meeting id"):
        circleback.meeting({"name": "No id"})


def test_signatures_are_hmac_sha256_of_the_raw_body():
    body = b'{"id": 1}'
    assert circleback.signature_ok("s3cret", body, sign("s3cret", body))
    assert circleback.signature_ok("s3cret", body, "sha256=" + sign("s3cret", body).upper())
    assert not circleback.signature_ok("s3cret", body, sign("other", body))
    assert not circleback.signature_ok("s3cret", body, None)


# Where it goes.


def test_the_client_with_most_attendees_wins_and_subdomains_count():
    rules = circleback.routing(RULES)
    assert circleback.folder_for(circleback.meeting(payload()), rules) == "cruvo"
    people = [
        {"email": "ege@tin.computer"},
        {"email": "a@eu.databasin.ai"},
        {"email": "chris@gmail.com"},
        {"email": "kaan@getcruvo.com"},
    ]
    assert circleback.folder_for(circleback.meeting(payload(attendees=people)), rules) == (
        "databasin"
    )


def test_team_calls_huddles_and_strangers_go_to_the_default_folder():
    rules = circleback.routing(RULES)
    team = payload(attendees=[{"email": "ege@tin.computer"}, {"email": "emre@tin.computer"}])
    assert circleback.folder_for(circleback.meeting(team), rules) == "tin"
    assert circleback.folder_for(circleback.meeting(payload(attendees=[])), rules) == "tin"
    # A personal address that only matches as a whole address doesn't match its domain.
    stranger = payload(attendees=[{"email": "someone@gmail.com"}])
    assert circleback.folder_for(circleback.meeting(stranger), rules) == "tin"


def test_a_teammate_at_a_clients_address_does_not_count_for_the_client():
    rules = circleback.routing(
        json.dumps({"team": ["alp@cruvo.app"], "clients": {"cruvo": ["cruvo.app", "getcruvo.com"]}})
    )
    team = payload(attendees=[{"email": "ege@tin.computer"}, {"email": "Alp@cruvo.app"}])
    assert circleback.folder_for(circleback.meeting(team), rules) == "tin"
    client = payload(attendees=[{"email": "alp@cruvo.app"}, {"email": "kaan@cruvo.app"}])
    assert circleback.folder_for(circleback.meeting(client), rules) == "cruvo"


def test_routing_without_a_usable_file_files_everything_to_tin():
    for text in (None, "", "{not json", "[]", json.dumps({"default": "../etc", "clients": 3})):
        assert circleback.routing(text) == circleback.Routing()
    rules = circleback.routing(json.dumps({"clients": {"../x": ["a.com"], "ok": "b.com"}}))
    assert rules.clients == ()


# The file.


def test_the_path_uses_the_projects_day_and_a_turkish_safe_slug():
    found = circleback.meeting(payload())
    # 21:30 UTC is already the next day in Istanbul.
    assert circleback.file_path(found, "cruvo", ISTANBUL) == (
        "meetings/cruvo/2026-12-10-cruvo-weekly-ai-gorunurluk-482913.md"
    )
    assert circleback.slug("Şirket içi ğüıöç") == "sirket-ici-guioc"
    assert circleback.slug("!!!") == "meeting"


def test_the_file_has_summary_action_items_and_transcript():
    text = circleback.render(circleback.meeting(payload()), ISTANBUL)
    assert text.startswith("# Cruvo weekly: AI görünürlük\n\nDate: 2026-12-10 · ")
    assert "Recorded with Circleback (31 min)" in text
    assert "Attendees: Ege Demir (ege@tin.computer), Kaan (kaan@getcruvo.com)" in text
    assert "- [ ] Ship question pages (Ege Demir)\n" in text
    assert "- [x] Send the panel\n  Share last week's AI visibility panel" in text
    assert "**Ege Demir** [0:03] Let's start." in text
    assert "**Kaan** [1:02:05] Sounds good." in text
    empty = circleback.render(circleback.meeting({"id": "h"}), ISTANBUL)
    assert "No notes from Circleback." in empty and "None." in empty


# Same call, several recorders.


def test_recordings_of_one_event_are_the_same_call_only_on_the_same_day():
    found = circleback.meeting(payload())
    uid = "weekly-cruvo@google.com"
    assert circleback.same_call(found, STARTED + timedelta(minutes=2), 1700, uid)
    assert not circleback.same_call(found, STARTED - timedelta(days=7), 1830, uid)
    assert not circleback.same_call(found, STARTED, 1830, "other@google.com")
    assert not circleback.same_call(found, STARTED, 1830, None)


def test_huddles_match_by_start_and_length():
    huddle = circleback.meeting(payload(icalUid=None, duration=1800))
    assert circleback.same_call(huddle, STARTED + timedelta(minutes=4), 1500, None)
    assert not circleback.same_call(huddle, STARTED + timedelta(minutes=15), 1800, None)
    assert not circleback.same_call(huddle, STARTED, 600, None)


# The webhook, kept and filed.


class FakeFiles:
    def __init__(self, files=None):
        self.files = dict(files or {})
        self.revision = "a" * 40
        self.commits = []
        self.stale = 0

    async def snapshot(self, project):
        return sorted(self.files), self.revision

    async def read(self, project, revision, path):
        return self.files[path]

    async def commit(self, project, actor, request_id, revision, message, changes):
        from tin_lite.project_files import StaleProjectRevisionError

        if self.stale:
            self.stale -= 1
            self.revision = uuid4().hex + "b" * 8
            raise StaleProjectRevisionError("moved")
        assert revision == self.revision
        self.commits.append({"actor": actor, "message": message, "changes": changes})
        for change in changes:
            self.files[change["path"]] = change["content"]
        self.revision = uuid4().hex + "c" * 8


def cipher():
    return CredentialCipher(base64.urlsafe_b64encode(b"k" * 32).decode())


@pytest.fixture
async def hook(collection_db, monkeypatch):
    db = collection_db
    project = await db.create_project(
        name="Synthetic meetings", state_repo_id="projects/" + uuid4().hex
    )
    await db.pool.execute(
        "UPDATE projects SET timezone = 'Europe/Istanbul' WHERE id = $1", project.id
    )
    await db.grant_project_membership(project_id=project.id, clerk_user_id=USER)
    files = FakeFiles({"meetings/routing.json": RULES, "log.md": "# Log\n\n## 2026-12-09\n\n- x\n"})
    service = circleback.Meetings(db, cipher(), files)
    monkeypatch.setattr(circleback, "_meetings", lambda runtime: service)
    token = await service.set_up(project.id, USER)
    app = FastAPI()
    app.include_router(circleback.router)
    app.state.runtime = SimpleNamespace()
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://tin.test")

    async def post(body, *, headers=None, address=None):
        response = await http.post(
            f"/webhooks/circleback/{address or token}",
            content=body if isinstance(body, bytes) else json.dumps(body).encode(),
            headers=headers or {},
        )
        return response

    async def sweep():
        """File what waits as the sweep would once SETTLE has passed."""

        await db.pool.execute(
            "UPDATE circleback_meetings SET received_at = received_at - $1::interval",
            circleback.SETTLE,
        )
        for row_id in await service.waiting():
            await service.file(row_id)
        for row_id in await service.late():
            await service.refile(row_id)

    yield SimpleNamespace(
        db=db, project=project, files=files, service=service, post=post, sweep=sweep
    )
    await http.aclose()


async def test_a_meeting_is_filed_once_with_a_log_line(hook):
    response = await hook.post(payload())
    assert response.status_code == 200
    # Kept, and filed only once any other recordings of the call have had time to arrive.
    assert not hook.files.commits and await hook.service.waiting() == []
    await hook.sweep()
    path = "meetings/cruvo/2026-12-10-cruvo-weekly-ai-gorunurluk-482913.md"
    assert path in hook.files.files and len(hook.files.commits) == 1
    assert hook.files.commits[0]["actor"] == USER
    assert (
        f"- (Circleback) Call notes filed in meetings/cruvo/. `{path}`"
        in (hook.files.files["log.md"])
    )
    row = await hook.db.pool.fetchrow("SELECT * FROM circleback_meetings")
    assert row["path"] == path and row["folder"] == "cruvo" and row["payload"] is None
    # Circleback retries: the same meeting again is answered and not filed twice.
    assert (await hook.post(payload())).status_code == 200
    await hook.sweep()
    assert len(hook.files.commits) == 1


async def test_a_second_recorder_of_the_same_call_is_kept_as_a_duplicate(hook):
    await hook.post(payload())
    later = payload(id=482950, createdAt=(STARTED + timedelta(minutes=1)).isoformat())
    assert (await hook.post(later)).status_code == 200
    rows = await hook.db.pool.fetch("SELECT * FROM circleback_meetings ORDER BY received_at")
    assert rows[1]["duplicate_of"] == rows[0]["id"] and rows[1]["payload"] is not None
    await hook.sweep()
    assert len(hook.files.commits) == 1
    kept = await hook.db.pool.fetch("SELECT payload FROM circleback_meetings")
    assert all(row["payload"] is None for row in kept)
    # A recording no longer than the filed one that comes after keeps only its row.
    late = payload(id=482990, createdAt=(STARTED + timedelta(minutes=2)).isoformat())
    await hook.post(late)
    await hook.sweep()
    assert len(hook.files.commits) == 1
    assert await hook.db.pool.fetchval(
        "SELECT payload IS NULL AND duplicate_of IS NOT NULL FROM circleback_meetings"
        " WHERE meeting_id = '482990'"
    )
    # Next week's call on the same invite is a new meeting.
    next_week = payload(id=483100, createdAt=(STARTED + timedelta(days=7)).isoformat())
    await hook.post(next_week)
    await hook.sweep()
    assert len(hook.files.commits) == 2


async def test_the_longest_recording_is_filed_with_the_others_action_items(hook):
    # One recorder joined late: the first to arrive has the last 17 minutes of the call.
    short = payload(
        id="late-joiner",
        createdAt=(STARTED + timedelta(minutes=14)).isoformat(),
        duration=1029,
        notes="Second half only.",
        actionItems=[{"title": "Tell Cruvo about the backlink exchange", "status": "PENDING"}],
        attendees=[{"name": "Emre", "email": "emre@tin.computer"}],
    )
    full = payload(
        id="whole-call",
        name="Daily check-in (full)",
        duration=1569,
        actionItems=[{"title": "Talk to Kaan about Unipile", "status": "PENDING"}],
    )
    await hook.post(short)
    await hook.post(full)
    await hook.sweep()
    assert len(hook.files.commits) == 1
    row = await hook.db.pool.fetchrow(
        "SELECT * FROM circleback_meetings WHERE duplicate_of IS NULL"
    )
    # The file is the longer recording's, under the first one's row; the folder counts the
    # people either recorder saw.
    assert row["meeting_id"] == "late-joiner"
    assert row["path"] == "meetings/cruvo/2026-12-10-daily-check-in-full-holecall.md"
    text = hook.files.files[row["path"]]
    assert text.startswith("# Daily check-in (full)\n") and "(26 min)" in text
    assert "- [ ] Talk to Kaan about Unipile\n" in text
    others = text.split("## Other recordings of this call", 1)[1].split("## Transcript", 1)[0]
    assert "### Cruvo weekly: AI görünürlük (from 00:44, 17 min)" in others
    assert "Second half only." in others
    assert "- [ ] Tell Cruvo about the backlink exchange" in others


async def cut_short(hook):
    """A call filed from a recorder that stopped after 48 seconds, its tasks run done."""

    await hook.post(
        payload(
            id="cut-short",
            name="Daily check-in",
            duration=48,
            notes="#### Links\n* Still being built.",
            actionItems=[{"title": "Finish the link list", "status": "PENDING"}],
            transcript=[{"speaker": "Mira", "timestamp": 0, "text": "Only the first minute."}],
        )
    )
    await hook.sweep()
    row = await hook.db.pool.fetchrow("SELECT * FROM circleback_meetings")
    await hook.db.pool.execute("UPDATE circleback_meetings SET tasks_error = 'done'")
    return row


def whole_call(**changes):
    return payload(
        **{
            "id": "whole-call",
            "name": "Daily check-in (full)",
            "duration": 3688,
            "actionItems": [{"title": "Open the ads account", "status": "PENDING"}],
            **changes,
        }
    )


async def test_a_much_longer_recording_that_comes_late_takes_the_files_place(hook):
    first = await cut_short(hook)
    await hook.post(whole_call())
    # Other late recordings get the same time to arrive.
    assert await hook.service.late() == []
    await hook.post(whole_call(id="also-whole", duration=3600, notes="Another notetaker."))
    await hook.sweep()
    assert len(hook.files.commits) == 2
    row = await hook.db.pool.fetchrow(
        "SELECT * FROM circleback_meetings WHERE duplicate_of IS NULL"
    )
    # Same file, so the tasks and log lines that name it still lead to the call.
    assert row["path"] == first["path"] and row["refiled_at"] is not None
    assert row["tasks_error"] is None and row["tasks_run_id"] is None
    text = hook.files.files[row["path"]]
    assert text.startswith("# Daily check-in (full)\n") and "(61 min)" in text
    assert "- [ ] Open the ads account" in text and "Another notetaker." in text
    others = text.split("## Other recordings of this call", 1)[1].split("## Transcript", 1)[0]
    assert "### Daily check-in (filed first)" in others and "* Still being built." in others
    assert "Action items:\n\n- [ ] Finish the link list" in others
    assert "Only the first minute." not in text and text.count("## Transcript") == 1
    assert await hook.db.pool.fetchval("SELECT bool_and(payload IS NULL) FROM circleback_meetings")
    # Nothing more to do, and an equally long one after that changes nothing.
    await hook.post(whole_call(id="third", duration=3700))
    await hook.sweep()
    assert len(hook.files.commits) == 2 and await hook.service.late() == []


async def test_a_late_recording_follows_a_moved_file_and_leaves_a_deleted_one_deleted(hook):
    first = await cut_short(hook)
    moved = "meetings/databasin/" + first["path"].rsplit("/", 1)[1]
    hook.files.files[moved] = hook.files.files.pop(first["path"])
    await hook.post(whole_call())
    await hook.sweep()
    row = await hook.db.pool.fetchrow(
        "SELECT * FROM circleback_meetings WHERE duplicate_of IS NULL"
    )
    assert (row["path"], row["folder"]) == (moved, "databasin")
    assert first["path"] not in hook.files.files
    del hook.files.files[moved]
    await hook.post(whole_call(id="longer-still", duration=7200))
    await hook.sweep()
    assert moved not in hook.files.files and await hook.service.late() == []


async def test_a_late_recording_waits_while_the_first_tasks_run_and_retries_a_moving_repo(hook):
    await cut_short(hook)
    await hook.post(whole_call())
    hook.files.stale = 3
    await hook.sweep()
    late = await hook.db.pool.fetchrow(
        "SELECT * FROM circleback_meetings WHERE meeting_id = 'whole-call'"
    )
    assert late["payload"] is not None and "kept changing" in late["file_error"]
    await hook.sweep()
    assert len(hook.files.commits) == 2


async def test_a_call_with_one_recording_has_no_other_recordings_section(hook):
    await hook.post(payload())
    await hook.sweep()
    (text,) = [v for k, v in hook.files.files.items() if k.startswith("meetings/cruvo/")]
    assert "Other recordings" not in text


async def test_unknown_addresses_and_bad_signatures_are_refused(hook):
    assert (await hook.post(payload(), address="not-a-token")).status_code == 404
    await hook.service.set_secret(hook.project.id, "s3cret\n")
    body = json.dumps(payload()).encode()
    assert (await hook.post(body)).status_code == 401
    assert (await hook.post(body, headers={"X-Signature": sign("wrong", body)})).status_code == 401
    assert not hook.files.commits
    ok = await hook.post(body, headers={"X-Signature": sign("s3cret", body)})
    await hook.sweep()
    assert ok.status_code == 200 and len(hook.files.commits) == 1
    assert (
        await hook.post(b"[1]", headers={"X-Signature": sign("s3cret", b"[1]")})
    ).status_code == 400


async def test_a_meeting_that_cant_be_filed_waits_for_the_sweep(hook):
    hook.files.stale = 3
    await hook.post(payload())
    await hook.sweep()
    row = await hook.db.pool.fetchrow("SELECT * FROM circleback_meetings")
    assert row["filed_at"] is None and "kept changing" in row["file_error"]
    assert await hook.service.waiting() == [row["id"]]
    assert (await hook.service.file(row["id"])).startswith("meetings/cruvo/")
    assert await hook.service.waiting() == []
    status = await hook.service.status(hook.project.id)
    assert status["filed"] == 1 and status["waiting"] == 0 and status["signed"] is False


async def test_an_oversized_meeting_is_refused_before_it_is_kept(hook, monkeypatch):
    monkeypatch.setattr(circleback, "MAX_BODY", 100)
    assert (await hook.post(payload())).status_code == 413
    assert await hook.db.pool.fetchval("SELECT count(*) FROM circleback_meetings") == 0


async def test_setting_up_needs_a_project_member(hook):
    with pytest.raises(circleback.CirclebackError, match="not a member"):
        await hook.service.set_up(hook.project.id, "user_stranger")
