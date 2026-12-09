"""A client project's log as rows: lines go in one at a time, Tin renders log.md from them."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from test_procedure_publication import publication_db as publication_db
from test_work import (  # noqa: F401 - _fresh_names is an autouse fixture
    EGE,
    EMRE,
    OUTSIDER,
    Storage,
    _fresh_names,
    project,
    service,
)

from tin_lite import work_log
from tin_lite.code_storage import ProjectStateChangedError
from tin_lite.project_files import ProjectFileService
from tin_lite.work import WorkError
from tin_lite.work_log import WorkLog, parse_log, render_log

TODAY = datetime.now(UTC).date()


def day(back: int) -> str:
    return (TODAY - timedelta(days=back)).isoformat()


def rows(text: str) -> list[dict]:
    header, entries = parse_log(text)
    return header, [{"day": d, "author": a, "text": t} for d, a, t in entries]


def test_a_log_reads_back_as_it_was_written():
    text = (
        "# Paloma log\nOne section per day, oldest first.\n\n"
        "## 2026-12-01\n- (Emre's agent) Sent the plan: approved. `plan.md`\n"
        "- loose note without an author\n\n"
        "## 2026-12-02\n- (Ege's agent) Shipped it. https://p.test\n"
    )
    header, entries = rows(text)
    assert header == "# Paloma log\nOne section per day, oldest first."
    assert entries[0] == {
        "day": date(2026, 12, 1),
        "author": "Emre's agent",
        "text": "Sent the plan: approved. `plan.md`",
    }
    assert entries[1]["author"] is None and entries[1]["text"] == "- loose note without an author"
    assert render_log(header, entries) == text
    # Blank lines under a heading and days out of order come back tidy, nothing lost.
    messy = "# Log\n\n## 2026-12-02\n\n- (A) two\n\n## 2026-12-01\n\n- (B) one\n"
    assert (
        render_log(*rows(messy))
        == "# Log\n\n## 2026-12-01\n- (B) one\n\n## 2026-12-02\n- (A) two\n"
    )


def files_log(storage) -> str:
    return storage.files["log.md"]


async def test_lines_go_in_without_the_file_and_log_md_follows(publication_db):
    db = publication_db
    paloma = await project(db, EGE, EMRE)
    before = f"# Paloma log\n\n## {day(1)}\n- (Emre's agent) Wrote the brief. `brief.md`\n"
    storage = Storage({"log.md": before, "company.md": "x"})
    log = WorkLog(service(db, storage))

    added = await log.add(
        paloma, EGE, via="mcp", lines=["Published the FAQ: live. https://p.test/faq"]
    )
    assert added["log_md"] == "written" and len(added["added"]) == 1
    assert files_log(storage) == (
        f"{before}\n## {TODAY.isoformat()}\n"
        "- (Ege's agent) Published the FAQ: live. https://p.test/faq\n"
    )
    # A retry of the same line the same day is kept once; a bullet or stray spaces are fine.
    again = await log.add(
        paloma, EGE, via="mcp", lines=["- Published the FAQ:  live. https://p.test/faq"]
    )
    assert again == {"day": TODAY.isoformat(), "added": [], "already_there": 1}
    assert len(storage.commits) == 1

    # The file is Tin's now: an agent's own upsert of log.md is refused, other files aren't.
    files = ProjectFileService(database=db, storage=storage)
    record = await db.get_project(paloma)
    with pytest.raises(ValueError, match="log_work"):
        await files.commit(
            project=record,
            actor_clerk_user_id=EGE,
            client_id=None,
            request_id=uuid4(),
            expected_revision=storage.head,
            message="Append",
            changes=[{"operation": "upsert", "path": "log.md", "content": "gone\n"}],
        )
    await files.commit(
        project=record,
        actor_clerk_user_id=EGE,
        client_id=None,
        request_id=uuid4(),
        expected_revision=storage.head,
        message="Company",
        changes=[{"operation": "upsert", "path": "company.md", "content": "y"}],
    )


async def test_an_author_is_never_typed_and_credentials_stay_out(publication_db):
    db = publication_db
    paloma = await project(db, EGE)
    log = WorkLog(service(db, Storage({})))
    with pytest.raises(WorkError, match="author"):
        await log.add(paloma, EGE, via="mcp", lines=["- (Emre's agent) did it"])
    with pytest.raises(WorkError, match="GitHub token"):
        await log.add(paloma, EGE, via="mcp", lines=["token ghp_" + "a" * 36])
    with pytest.raises(WorkError):
        await log.add(paloma, OUTSIDER, via="mcp", lines=["hello"])
    # A project with no log.md starts one with a header.
    storage = Storage({})
    started = await WorkLog(service(db, storage)).add(paloma, EGE, via="web", lines=["Kickoff"])
    assert started["log_md"] == "written"
    assert files_log(storage) == (
        "# Paloma log\nOne section per day, oldest first. Each line: whose agent, what was done, "
        f"the result, where it lives.\n\n## {TODAY.isoformat()}\n- (Ege) Kickoff\n"
    )


async def test_agents_fix_only_their_own_lines(publication_db):
    db = publication_db
    paloma = await project(db, EGE, EMRE)
    storage = Storage(
        {
            "log.md": f"# Log\n\n## {day(1)}\n- (Ege's agent) PR open, not merged yet\n"
            "- (Emre's agent) Call notes\n"
        }
    )
    log = WorkLog(service(db, storage))
    read = await log.read(paloma, EGE)
    # Imported lines carry their author's name, so Ege's agent's old line is Ege's to fix.
    assert "- (Ege's agent) PR open, not merged yet [" in read["log"]
    assert "- (Emre's agent) Call notes\n" in read["log"] + "\n"
    mine = int(read["log"].split("not merged yet [")[1].split("]")[0])
    emre_line = mine + 1
    fixed = await log.add(paloma, EGE, via="mcp", fix=[{"id": mine, "text": "PR merged"}])
    assert fixed["changed"] == [mine] and "- (Ege's agent) PR merged\n" in files_log(storage)
    with pytest.raises(WorkError) as refused:
        await log.add(paloma, EGE, via="mcp", fix=[{"id": emre_line, "text": "nope"}])
    assert refused.value.status == 403
    # Emre removes his own line with empty text.
    await log.add(paloma, EMRE, via="mcp", fix=[{"id": emre_line, "text": ""}])
    assert "Call notes" not in files_log(storage)


async def test_read_log_shows_two_days_or_the_newest_ten(publication_db):
    db = publication_db
    paloma = await project(db, EGE, EMRE)
    old = "\n".join(f"- (Emre's agent) old {n}" for n in range(30))
    recent = "\n".join(f"- (Emre's agent) recent {n}" for n in range(12))
    storage = Storage({"log.md": f"# Log\n\n## {day(9)}\n{old}\n\n## {day(1)}\n{recent}\n"})
    log = WorkLog(service(db, storage))
    read = await log.read(paloma, EGE)
    assert read["lines"] == 12 and read["older_lines"] == 30 and "old" not in read["log"]
    assert read["log"].startswith(f"## {day(1)}\n- (Emre's agent) recent 0\n")
    assert "[" not in read["log"]  # none of these are Ege's
    since = await log.read(paloma, EGE, since=day(10))
    assert since["lines"] == 42 and "older_lines" not in since
    # A quiet project still shows its newest lines.
    quiet = await project(db, EGE, name="Quiet")
    quiet_log = WorkLog(service(db, Storage({"log.md": f"# Log\n\n## {day(20)}\n{old}\n"})))
    shown = await quiet_log.read(quiet, EGE)
    assert shown["lines"] == 10 and "old 29" in shown["log"] and "old 19" not in shown["log"]
    assert shown["from"] == day(20) and shown["older_lines"] == 20
    # No log at all says so.
    bare = await project(db, EGE, name="Bare")
    assert (await WorkLog(service(db, Storage({}))).read(bare, EGE))["lines"] == 0


async def test_a_long_log_comes_in_parts(publication_db, monkeypatch):
    monkeypatch.setattr(work_log, "LOG_BUDGET", 400)
    db = publication_db
    paloma = await project(db, EGE)
    lines = "\n".join(f"- (Emre's agent) line {n:02d} " + "x" * 60 for n in range(20))
    log = WorkLog(service(db, Storage({"log.md": f"# Log\n\n## {day(0)}\n{lines}\n"})))
    first = await log.read(paloma, EGE)
    assert 0 < first["lines"] < 20 and "line 19" in first["log"] and "line 00" not in first["log"]
    seen, offset = first["lines"], first["next"]
    while offset is not None:
        part = await log.read(paloma, EGE, offset=offset)
        assert len(part["log"]) <= 400
        seen += part["lines"]
        offset = part.get("next")
    assert seen == 20


async def test_a_race_with_another_commit_keeps_both(publication_db):
    db = publication_db
    paloma = await project(db, EGE, EMRE)
    storage = Racing({"log.md": f"# Log\n\n## {day(0)}\n- (Emre's agent) first\n"})
    log = WorkLog(service(db, storage))
    await log.add(paloma, EGE, via="mcp", lines=["second"])
    # The first try met someone else's commit; the retry rendered on top of it.
    assert storage.raced == 1 and storage.files["other.md"] == "theirs"
    assert files_log(storage).endswith("- (Emre's agent) first\n- (Ege's agent) second\n")


async def test_done_logs_once_even_when_retried(publication_db):
    db = publication_db
    paloma = await project(db, EGE)
    storage = Storage({"log.md": "# Log\n"})
    work = service(db, storage)
    item = (await work.add(paloma, EGE, via="mcp", title="Ship"))["item"]
    done = await work.update(item["id"], EGE, via="mcp", state="done", result="live")
    assert done["log"] == "written"
    event = await db.pool.fetchval("SELECT max(id) FROM work_events")
    again = await WorkLog(work).done(
        await db.pool.fetchrow(
            "SELECT work_items.*, '' AS project_name FROM work_items WHERE id = $1",
            UUID(item["id"]),
        ),
        EGE,
        "mcp",
        event,
        None,
    )
    assert again == "written"
    assert files_log(storage).count("Ship: live") == 1


class Racing(Storage):
    """Someone else commits once between Tin reading the revision and committing."""

    def __init__(self, files):
        super().__init__(files)
        self.raced = 0

    async def commit_project_changes(self, *, expected_head_sha, **kwargs):
        if not self.raced:
            self.raced = 1
            self.files["other.md"] = "theirs"
            self.head = "f" * 40
            raise ProjectStateChangedError("moved")
        return await super().commit_project_changes(expected_head_sha=expected_head_sha, **kwargs)


async def test_edits_change_part_of_a_file_on_top_of_a_teammates_commit(publication_db):
    db = publication_db
    paloma = await project(db, EGE, EMRE)
    company = "# Paloma\n\n## Competitors\n- Acme\n\n## Rules\n- No prices\n"
    storage = Storage({"company.md": company, "wiki/a.md": "one\none\n", "log.md": "# Log\n"})
    files = ProjectFileService(database=db, storage=storage)
    record = await db.get_project(paloma)
    read_at = storage.head

    async def commit(changes, revision=read_at):
        return await files.commit(
            project=record,
            actor_clerk_user_id=EGE,
            client_id=None,
            request_id=uuid4(),
            expected_revision=revision,
            message="Edit",
            changes=changes,
        )

    # A teammate commits after this agent read the file; its edit still lands on top.
    storage.files["company.md"] = company.replace("- Acme\n", "- Acme\n- Globex\n")
    storage.head = "b" * 40
    edit = {"operation": "edit", "path": "company.md"}
    done = await commit(
        [{**edit, "edits": [{"old": "- No prices\n", "new": "- No prices\n- No logos\n"}]}]
    )
    assert storage.files["company.md"] == (
        "# Paloma\n\n## Competitors\n- Acme\n- Globex\n\n## Rules\n- No prices\n- No logos\n"
    )
    assert done.revision == storage.head and done.changed_paths == ("company.md",)

    with pytest.raises(ValueError, match="isn't in the file"):
        await commit([{**edit, "edits": [{"old": "- Initech\n", "new": ""}]}])
    with pytest.raises(ValueError, match="appears 2 times"):
        await commit(
            [{"operation": "edit", "path": "wiki/a.md", "edits": [{"old": "one", "new": "two"}]}]
        )
    with pytest.raises(ValueError, match="doesn't exist"):
        await commit([{"operation": "edit", "path": "new.md", "edits": [{"old": "a", "new": "b"}]}])
    with pytest.raises(ValueError, match="GitHub token"):
        await commit([{**edit, "edits": [{"old": "- Acme\n", "new": "ghp_" + "a" * 36}]}])
    # An upsert in the same commit keeps the strict revision check.
    from tin_lite.project_files import StaleProjectRevisionError

    with pytest.raises(StaleProjectRevisionError):
        await commit(
            [
                {**edit, "edits": [{"old": "- Acme\n", "new": "- ACME\n"}]},
                {"operation": "upsert", "path": "new.md", "content": "x"},
            ]
        )
    # log.md stays Tin's, edits included.
    await WorkLog(service(db, storage)).add(paloma, EGE, via="mcp", lines=["started"])
    with pytest.raises(ValueError, match="log_work"):
        await commit(
            [{"operation": "edit", "path": "log.md", "edits": [{"old": "started", "new": "x"}]}],
            storage.head,
        )


async def test_an_edit_retries_when_another_commit_lands_first(publication_db):
    db = publication_db
    paloma = await project(db, EGE)
    storage = Racing({"company.md": "a\nb\n"})
    files = ProjectFileService(database=db, storage=storage)
    await files.commit(
        project=await db.get_project(paloma),
        actor_clerk_user_id=EGE,
        client_id=None,
        request_id=uuid4(),
        expected_revision=storage.head,
        message="Edit",
        changes=[{"operation": "edit", "path": "company.md", "edits": [{"old": "b", "new": "c"}]}],
    )
    assert storage.raced == 1 and storage.files["company.md"] == "a\nc\n"
    assert storage.files["other.md"] == "theirs"


async def test_a_task_closed_on_the_page_logs_without_a_result(publication_db):
    db = publication_db
    paloma = await project(db, EGE)
    storage = Storage({"log.md": "# Log\n"})
    work = service(db, storage)
    item = (await work.add(paloma, EGE, via="web", title="Send the brief"))["item"]
    done = await work.update(item["id"], EGE, via="web", state="done")
    assert done["log"] == "written"
    assert files_log(storage).endswith(f"## {TODAY.isoformat()}\n- (Ege) Send the brief: done\n")
    # since= with a bare date reads from that day in the project's timezone.
    today = (await WorkLog(work).read(paloma, EGE))["today"]
    assert (await WorkLog(work).read(paloma, EGE, since=today))["from"] == today
