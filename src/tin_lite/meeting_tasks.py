"""Work items from a client call, filed by Tin as soon as Circleback's notes land.

When `circleback.py` files a meeting under `meetings/<folder>/` in the team project, Tin starts
`meetings.tasks` for it. The folder names the client: its `work_clients` slug, so `zerotb` is
ZeroTB's project and `tin` is the team project itself. One Gemini call (Neon) reads the call
next to what the team already knows about that client:

- the meeting file (notes, action items, transcript),
- the client's company.md and the last week of its log.md,
- the client's Work board: open items in full, and what closed in the last 30 days,
- its streams with their steps and circles, and what each stream is for,
- the team members who can own work there.

It answers with new tasks, changes to open ones, circles it thinks moved, changes it suggests
to company.md section 13 (what the team told the client looks promising), and what it left out
on purpose. Code then checks every answer before anything is written: each one must quote the
call, name a real stream, member, item or circle, and not repeat an open item. New tasks and
notes on open items are written straight to the client's Work board as the member who set up
Circleback (`source` meeting, dated the day of the call); a task the call says is done and a
circle it says moved are listed for a person to confirm, never applied, and so are the
suggested section 13 lines: Tin never changes company.md. The run writes what it
did next to the meeting, `<meeting>.tasks.md`.

Only identifiers pass through Temporal; the meeting, the board and the model's answer stay in
Postgres and project files.
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import date, timedelta
from typing import Any
from uuid import UUID

from tin_lite.domain import MEETING_TASKS_WORKFLOW_NAME
from tin_lite.model_providers import ModelCapability, ModelRoute, ProviderName, ReasoningEffort

KEY = MEETING_TASKS_WORKFLOW_NAME
WORKFLOW_ID = UUID("6f0d3b52-8e1a-4c97-b2d4-5a9e7c13f086")
INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "project_id": {"type": "string", "format": "uuid"},
        "meeting": {"type": "string", "format": "uuid"},
    },
    "required": ["project_id", "meeting"],
}
ROUTE = ModelRoute(
    key="meetings.tasks",
    provider=ProviderName.GEMINI,
    model="gemini-4-neon",
    capabilities=frozenset(
        {ModelCapability.TEXT, ModelCapability.JSON_SCHEMA, ModelCapability.REASONING_EFFORT}
    ),
)
REASONING = ReasoningEffort.HIGH
MODEL_SECONDS = 300
MAX_OUTPUT_TOKENS = 32_000
# What the model reads: runaway guards well above a long call and a full client file.
MEETING_CHARS = 240_000
COMPANY_CHARS = 60_000
LOG_DAYS = 7
LOG_CHARS = 16_000
BRIEF_CHARS = 6_000
CLOSED_DAYS = 30
DETAIL_READ = 700
RESULT_READ = 300
ITEMS_PER_STEP = 20
# What one call may file or change: runaway guards, far above a busy call.
MAX_TASKS = 25
MAX_UPDATES = 25
MAX_CIRCLES = 40
MAX_PROMISING = 10
PROMISING_CHARS = 300
TITLE_CHARS = 160
DETAIL_CHARS = 3_000
WAITING_CHARS = 200
NOTE_CHARS = 1_500
EVIDENCE_CHARS = 400
# A task whose title shares this much with an open item's is the same work.
SAME_TITLE = 0.7
# How much of a quote must be found in the call, as word triples.
QUOTED = 0.5
STATUSES = ("green", "yellow", "red")
CHANGES = ("note", "waiting", "open", "done")
PROMISING_CHANGES = ("add", "change", "remove")
CLIENT_ID = "tin:meeting-tasks"


def report_path(meeting_path: str) -> str:
    """Where the run says what it did: next to the meeting, `<meeting>.tasks.md`."""

    base = meeting_path[:-3] if meeting_path.endswith(".md") else meeting_path
    return base + ".tasks.md"


# ---- what the model reads ----------------------------------------------------------------------


def _cut(text: Any, limit: int) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[:limit].rstrip() + " …[cut]"


def log_tail(text: str | None, day: date, days: int = LOG_DAYS) -> str:
    """The log's sections from `days` before the call up to its day, newest last, within
    LOG_CHARS."""

    if not text:
        return ""
    sections = re.split(r"(?m)^(?=## \d{4}-\d{2}-\d{2})", text)
    since, until = (day - timedelta(days=days)).isoformat(), day.isoformat()
    kept = [s for s in sections if s.startswith("## ") and since <= s[3:13] <= until]
    joined = "".join(kept).strip()
    return joined if len(joined) <= LOG_CHARS else "…" + joined[-LOG_CHARS:]


def board_view(items: list[dict], day: date) -> dict[str, list[dict]]:
    """The client's Work items as the model reads them: every open one, and those closed in
    the last CLOSED_DAYS (so it doesn't file finished work again)."""

    open_items, closed = [], []
    since = (day - timedelta(days=CLOSED_DAYS)).isoformat()
    for item in sorted(items, key=lambda i: i.get("number") or 0):
        row = {
            "number": item.get("number"),
            "title": item.get("title"),
            "detail": _cut(item.get("detail"), DETAIL_READ),
            "stream": item.get("stream"),
            "side": item.get("side"),
            "state": item.get("state"),
            "waiting_on": item.get("waiting_on"),
            "assignee": (item.get("assignee") or {}).get("name")
            if isinstance(item.get("assignee"), dict)
            else item.get("assignee"),
            "from_call_on": item.get("meeting_on"),
        }
        if item.get("state") in ("open", "doing", "waiting"):
            open_items.append({k: v for k, v in row.items() if v not in (None, "")})
        else:
            changed = str(item.get("since") or item.get("updated_at") or "")[:10]
            if changed and changed < since:
                continue
            row["result"] = _cut(item.get("result"), RESULT_READ)
            closed.append({k: v for k, v in row.items() if v not in (None, "")})
    return {"open": open_items, "closed_recently": closed}


def streams_view(streams: dict | None) -> list[dict]:
    """The client's streams from `Hub.streams_for`, compact: each step's circles, the first
    ITEMS_PER_STEP of a long step with counts for the rest."""

    out = []
    for stream in (streams or {}).get("streams", []):
        steps = []
        for step in stream.get("steps", []):
            items = step.get("items") or []
            shown = [
                {"key": i.get("key"), "text": i.get("text"), "status": i.get("status")}
                for i in items[:ITEMS_PER_STEP]
            ]
            entry = {
                "key": step.get("key"),
                "title": step.get("title"),
                "status": step.get("status"),
                "circles": shown,
            }
            total = step.get("items_total") or len(items)
            if total > len(shown):
                counts: dict[str, int] = dict(step.get("item_counts") or {})
                if not counts:
                    for i in items:
                        status = i.get("status") or "none"
                        counts[status] = counts.get(status, 0) + 1
                entry["more_circles"] = {"total": total, "by_status": counts}
            steps.append(entry)
        out.append(
            {
                "name": stream.get("name"),
                "id": stream.get("stream"),
                "state": stream.get("state"),
                "owner": stream.get("owner"),
                "steps": steps,
            }
        )
    return out


def model_input(
    *,
    client: str,
    meeting_path: str,
    meeting: str,
    day: date,
    company: str | None,
    log: str | None,
    board: dict[str, list[dict]],
    streams: list[dict],
    team: list[str],
    brief: str | None,
) -> str:
    """Everything the model reads, as one message: the call last, after what it builds on."""

    parts = [
        f"Client: {client}",
        f"Date of the call: {day.isoformat()}",
        "Tin team members who can own work for this client: " + (", ".join(team) or "none"),
        "## What each stream is for\n\n" + (_cut(brief, BRIEF_CHARS) or "(not written)"),
        "## The client's company.md\n\n" + (_cut(company, COMPANY_CHARS) or "(none)"),
        "## The client's log, the last week before the call\n\n"
        + (log_tail(log, day) or "(nothing logged)"),
        "## The client's Work board\n\n" + json.dumps(board, ensure_ascii=False, indent=1),
        "## The client's streams, steps and circles\n\n"
        + (json.dumps(streams, ensure_ascii=False, indent=1) if streams else "(no streams)"),
        f"## The call: {meeting_path}\n\n" + _cut(meeting, MEETING_CHARS),
    ]
    return "\n\n".join(parts)


INSTRUCTIONS = """\
You keep a growth team's Work board up to date after a call with one of its clients.

The team is Tin: a small team that runs a client's growth in streams (AEO/SEO, LinkedIn branding,
cold and warm outreach, podcasts and others; what each is for is below). Each client has a Work
board: tasks the team owns, each with a title, a detail, an owner, a state (open, doing,
waiting, done) and often a stream. Each stream also has steps, and each step has circles that
are green (done), yellow (in progress), red (blocked) or none (not started).

You get the client's company.md, its last week of log, its board, its streams, and then the call:
Circleback's or CraftNote's notes, action items and transcript. Decide what the board needs
because of this call.

Start from the notes' action items: they are usually right about what was agreed and who owes
it. Check each against the transcript and the board, then file it, fold it into another task,
or skip it with the reason. They can miss things said late in the call or put an item on the
wrong person; the transcript decides then.

A weekly call usually needs zero to six tasks, and a call that only catches up on work the
board already holds needs none. Fewer, larger tasks beat many small ones. Never pad.

Tasks (`tasks`): work the team now owes because of the call.
- File only what was agreed, promised or asked for on the call: by the client, or by a team
  member who said they'd do it. Not ideas that were floated and dropped, not general advice,
  not the client's own work that the team doesn't need to chase.
- One task per outcome, not per sentence. Fold small steps toward the same outcome into one.
- When the client owes the team something it needs (a write-up, access, a file, an approval),
  file it as a waiting task for the team member who will chase it: state "waiting" and
  waiting_on "<their name>: <what they owe>". Not as the client's own task.
- Never file what the board already holds, open or closed in the last month: change that item
  instead (see updates), or leave it. Never file what was finished before or during the call.
- title: one line, under 80 characters, saying what gets done, starting with a verb ("Send
  Paloma the AEO report"). detail: two to four sentences: why, what was said and who asked,
  where things are, then "Done when ..." with the result that closes it. Plain words; no
  internal jargon the client's team wouldn't use; never a price, a credential or a password.
- assignee: the team member who said they'd do it; else who leads that work on the call; else
  the stream's owner; else null. Only names from the team list.
- stream: the stream's name when the task clearly belongs to one, else null.
- due_on: only when a date or deadline was said (YYYY-MM-DD), else null.

Updates (`updates`): changes the call makes to the board's open items, by number.
- "note": the call adds something someone picking the item up must know (a decision, a new
  detail, a changed plan). Say it in one to three sentences.
- "waiting": it is now blocked on someone; give waiting_on as for tasks.
- "open": it was waiting and is now unblocked.
- "done": the call says it is finished. A person confirms this; say what was said as the note.

Circles (`circles`): a stream circle whose status the call shows has changed, by its key from
the streams list (a circle's key or a step's key), with the new status and why. Only when the
call says it happened: green when it is done, yellow when work on it started, red when it is
blocked. Asking for access is not access given; a plan is not a result. Each circle once.

Promising (`promising`): company.md section 13, "What we told them looks promising", lists the
bets the team told the client look promising, in order, one line each: the bet, the call's date
(MM-DD) and "Watch:" what shows it moving, for example "- Cold email to freight companies
(12-08). Watch: replies, meetings booked." The weekly update frames its highlights around it.
The list stays short, a few lines: a new bet in the same area as a listed one changes that line
rather than adding one. Suggest a change only when a team member told the client on this call that something looks
promising (add), changed what a listed bet is or what shows it moving (change), or said a listed
bet stopped or the client dropped it (remove). Give the whole line as it should read, with this
call's date for a new bet, and for change or remove the current line copied from company.md.
Usually none. These are suggestions for a person; Tin never edits company.md.

Skipped (`skipped`): each action item in the notes you did not file, and anything else someone
might expect a task for, with the reason (already #12 on the board, done on the call, the
client's own work, floated not agreed).

Evidence: every task, update and circle quotes the call: a short phrase (five to twenty-five
words) copied exactly from the notes or the transcript, the words as written there. It is how a
person checks you.

Transcripts are machine-made: names can be wrong ("Participant 3", or a line credited to the
person who was speaking before), words can be misheard, and Turkish and English can be mixed.
Judge who committed to what from what was said. Write every field in English.
"""


def schema(team: list[str], streams: list[str]) -> dict[str, Any]:
    """The answer's shape. Owners and streams are limited to the real ones."""

    def nullable(inner: dict) -> dict:
        return {"anyOf": [inner, {"type": "null"}]}

    member = {"type": "string", "enum": team} if team else {"type": "string", "maxLength": 1}
    stream = {"type": "string", "enum": streams} if streams else {"type": "string", "maxLength": 1}
    quote = {"type": "string", "maxLength": EVIDENCE_CHARS}
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["tasks", "updates", "circles", "promising", "skipped"],
        "properties": {
            "tasks": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "title",
                        "detail",
                        "stream",
                        "assignee",
                        "state",
                        "waiting_on",
                        "due_on",
                        "evidence",
                    ],
                    "properties": {
                        "title": {"type": "string", "maxLength": TITLE_CHARS},
                        "detail": {"type": "string", "maxLength": DETAIL_CHARS},
                        "stream": nullable(stream),
                        "assignee": nullable(member),
                        "state": {"type": "string", "enum": ["open", "waiting"]},
                        "waiting_on": nullable({"type": "string", "maxLength": WAITING_CHARS}),
                        "due_on": nullable({"type": "string", "maxLength": 10}),
                        "evidence": quote,
                    },
                },
            },
            "updates": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["number", "change", "note", "waiting_on", "evidence"],
                    "properties": {
                        "number": {"type": "integer"},
                        "change": {"type": "string", "enum": list(CHANGES)},
                        "note": {"type": "string", "maxLength": NOTE_CHARS},
                        "waiting_on": nullable({"type": "string", "maxLength": WAITING_CHARS}),
                        "evidence": quote,
                    },
                },
            },
            "circles": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["stream", "key", "status", "why", "evidence"],
                    "properties": {
                        "stream": {"type": "string", "maxLength": 60},
                        "key": {"type": "string", "maxLength": 200},
                        "status": {"type": "string", "enum": list(STATUSES)},
                        "why": {"type": "string", "maxLength": NOTE_CHARS},
                        "evidence": quote,
                    },
                },
            },
            "promising": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["change", "line", "current", "evidence"],
                    "properties": {
                        "change": {"type": "string", "enum": list(PROMISING_CHANGES)},
                        "line": {"type": "string", "maxLength": PROMISING_CHARS},
                        "current": nullable({"type": "string", "maxLength": PROMISING_CHARS}),
                        "evidence": quote,
                    },
                },
            },
            "skipped": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["what", "why"],
                    "properties": {
                        "what": {"type": "string", "maxLength": 300},
                        "why": {"type": "string", "maxLength": 300},
                    },
                },
            },
        },
    }


# ---- checking the answer -----------------------------------------------------------------------

_TURKISH = str.maketrans("ıİşŞğĞüÜöÖçÇ’‘“”", "iIsSgGuUoOcC''\"\"")
_STOP = frozenset(
    "a an and the to of for in on with from by at as is are be it its this that our their "
    "your ve ile bir bu".split()
)


def words(text: Any) -> list[str]:
    plain = unicodedata.normalize("NFKD", str(text or "").translate(_TURKISH))
    plain = "".join(c for c in plain if not unicodedata.combining(c)).casefold()
    return re.findall(r"[a-z0-9]+", plain)


def _triples(tokens: list[str]) -> set[tuple[str, ...]]:
    return {tuple(tokens[i : i + 3]) for i in range(len(tokens) - 2)}


class Quotes:
    """Whether a quote comes from the call: most of its word triples appear there, so a quote
    with its filler words ("uh", "like") dropped still counts and an invented one doesn't."""

    def __init__(self, meeting: str) -> None:
        self.tokens = words(meeting)
        self.joined = " " + " ".join(self.tokens) + " "
        self.triples = _triples(self.tokens)

    def found(self, quote: Any) -> bool:
        tokens = words(quote)
        if not tokens:
            return False
        if len(tokens) < 4:
            return f" {' '.join(tokens)} " in self.joined
        triples = _triples(tokens)
        return len(triples & self.triples) / len(triples) >= QUOTED


def similar(a: Any, b: Any) -> float:
    left = {w for w in words(a) if w not in _STOP}
    right = {w for w in words(b) if w not in _STOP}
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def _line(value: Any, limit: int) -> str | None:
    text = " ".join(str(value or "").split())
    if not text:
        return None
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _text(value: Any, limit: int) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _due(value: Any, day: date) -> str | None:
    try:
        when = date.fromisoformat(str(value or "").strip())
    except ValueError:
        return None
    if day - timedelta(days=1) <= when <= day + timedelta(days=366):
        return when.isoformat()
    return None


def _stream_keys(streams: list[dict]) -> dict[tuple[str, str], dict]:
    """Every step and circle the streams list shows, by (stream name, key)."""

    keys: dict[tuple[str, str], dict] = {}
    for stream in streams:
        for name in {stream.get("name"), stream.get("id")} - {None}:
            for step in stream.get("steps", []):
                keys[(str(name).casefold(), str(step.get("key")))] = {
                    "stream": stream.get("name"),
                    "key": step.get("key"),
                    "text": step.get("title"),
                    "status": step.get("status"),
                }
                for circle in step.get("circles", []):
                    keys[(str(name).casefold(), str(circle.get("key")))] = {
                        "stream": stream.get("name"),
                        "key": circle.get("key"),
                        "text": circle.get("text"),
                        "status": circle.get("status"),
                    }
    return keys


def plan(
    output: Any,
    *,
    meeting: str,
    day: date,
    board: dict[str, list[dict]],
    streams: list[dict],
    team: list[str],
) -> dict[str, list[dict]]:
    """The model's answer, checked: what to file, what to change, what to put to a person, and
    what was left out and why. An answer that can't be used is an empty plan, never an error."""

    out: dict[str, list[dict]] = {
        "add": [],
        "notes": [],
        "states": [],
        "confirm": [],
        "promising": [],
        "dropped": [],
        "skipped": [],
    }
    if not isinstance(output, dict):
        return out
    quotes = Quotes(meeting)
    open_items = {i["number"]: i for i in board.get("open", []) if isinstance(i.get("number"), int)}
    names = {name.casefold(): name for name in team}
    stream_names: dict[str, str] = {}
    for s in streams:
        if s.get("name"):
            for label in (s.get("name"), s.get("id")):
                if label:
                    stream_names[str(label).casefold()] = s["name"]
    keys = _stream_keys(streams)

    def drop(kind: str, what: Any, why: str) -> None:
        out["dropped"].append({"kind": kind, "what": _line(what, 200) or "(empty)", "why": why})

    tasks = output.get("tasks") if isinstance(output.get("tasks"), list) else []
    for task in tasks[: MAX_TASKS * 2]:
        if not isinstance(task, dict):
            continue
        title = _line(task.get("title"), TITLE_CHARS)
        if not title:
            continue
        if len(out["add"]) >= MAX_TASKS:
            drop("task", title, f"more than {MAX_TASKS} tasks from one call")
            continue
        if not quotes.found(task.get("evidence")):
            drop("task", title, "its quote isn't in the call")
            continue
        same = next(
            (n for n, i in open_items.items() if similar(title, i.get("title")) >= SAME_TITLE),
            None,
        )
        if same is not None:
            drop("task", title, f"already on the board as #{same}")
            continue
        if any(similar(title, kept["title"]) >= SAME_TITLE for kept in out["add"]):
            drop("task", title, "the same as another task from this call")
            continue
        assignee = names.get(str(task.get("assignee") or "").casefold())
        stream = stream_names.get(str(task.get("stream") or "").casefold())
        waiting_on = _line(task.get("waiting_on"), WAITING_CHARS)
        state = "waiting" if task.get("state") == "waiting" and waiting_on else "open"
        out["add"].append(
            {
                "title": title,
                "detail": _text(task.get("detail"), DETAIL_CHARS) or "",
                "stream": stream,
                "assignee": assignee,
                "state": state,
                "waiting_on": waiting_on if state == "waiting" else None,
                "due_on": _due(task.get("due_on"), day),
                "evidence": _line(task.get("evidence"), EVIDENCE_CHARS),
            }
        )

    updates = output.get("updates") if isinstance(output.get("updates"), list) else []
    seen: set[tuple[int, str]] = set()
    for update in updates[: MAX_UPDATES * 2]:
        if not isinstance(update, dict):
            continue
        number, change = update.get("number"), update.get("change")
        item = open_items.get(number) if isinstance(number, int) else None
        what = f"#{number}: {change}"
        if item is None or change not in CHANGES:
            drop("update", what, "no such open item")
            continue
        if (number, change) in seen:
            continue
        if len(seen) >= MAX_UPDATES:
            drop("update", what, f"more than {MAX_UPDATES} changes from one call")
            continue
        if not quotes.found(update.get("evidence")):
            drop("update", what, "its quote isn't in the call")
            continue
        seen.add((number, change))
        note = _text(update.get("note"), NOTE_CHARS)
        waiting_on = _line(update.get("waiting_on"), WAITING_CHARS)
        entry = {
            "number": number,
            "title": item.get("title"),
            "note": note,
            "evidence": _line(update.get("evidence"), EVIDENCE_CHARS),
        }
        if change == "done":
            out["confirm"].append({**entry, "kind": "done"})
        elif change == "note":
            if note:
                out["notes"].append(entry)
        elif change == "waiting":
            if not waiting_on:
                drop("update", what, "waiting without saying on whom")
            elif item.get("state") == "waiting" and item.get("waiting_on") == waiting_on:
                continue
            else:
                out["states"].append({**entry, "state": "waiting", "waiting_on": waiting_on})
        elif change == "open":
            if item.get("state") != "waiting":
                continue
            out["states"].append({**entry, "state": "open", "waiting_on": None})

    circles = output.get("circles") if isinstance(output.get("circles"), list) else []
    proposed: set[tuple[str, str]] = set()
    for circle in circles[:MAX_CIRCLES]:
        if not isinstance(circle, dict):
            continue
        found = keys.get((str(circle.get("stream") or "").casefold(), str(circle.get("key"))))
        what = f"{circle.get('stream')} / {circle.get('key')}"
        if found is None or circle.get("status") not in STATUSES:
            drop("circle", what, "no such circle")
            continue
        if found["status"] == circle["status"] or (found["stream"], found["key"]) in proposed:
            continue
        proposed.add((found["stream"], found["key"]))
        if not quotes.found(circle.get("evidence")):
            drop("circle", what, "its quote isn't in the call")
            continue
        out["confirm"].append(
            {
                "kind": "circle",
                **found,
                "now": found["status"],
                "status": circle["status"],
                "note": _text(circle.get("why"), NOTE_CHARS),
                "evidence": _line(circle.get("evidence"), EVIDENCE_CHARS),
            }
        )

    promising = output.get("promising") if isinstance(output.get("promising"), list) else []
    for entry in promising[: MAX_PROMISING * 2]:
        if not isinstance(entry, dict) or entry.get("change") not in PROMISING_CHANGES:
            continue
        line = _line(str(entry.get("line") or "").lstrip("-* "), PROMISING_CHARS)
        current = _line(str(entry.get("current") or "").lstrip("-* "), PROMISING_CHARS)
        if not (current if entry["change"] == "remove" else line):
            continue
        what = f"company.md section 13: {entry['change']} {line or current}"
        if len(out["promising"]) >= MAX_PROMISING:
            drop("promising", what, f"more than {MAX_PROMISING} suggestions from one call")
            continue
        if not quotes.found(entry.get("evidence")):
            drop("promising", what, "its quote isn't in the call")
            continue
        out["promising"].append(
            {
                "change": entry["change"],
                "line": line if entry["change"] != "remove" else None,
                "current": current if entry["change"] != "add" else None,
                "evidence": _line(entry.get("evidence"), EVIDENCE_CHARS),
            }
        )

    skipped = output.get("skipped") if isinstance(output.get("skipped"), list) else []
    for entry in skipped[:60]:
        if isinstance(entry, dict) and _line(entry.get("what"), 300):
            out["skipped"].append(
                {"what": _line(entry.get("what"), 300), "why": _line(entry.get("why"), 300) or ""}
            )
    return out


# ---- what the run writes -----------------------------------------------------------------------


def task_detail(task: dict, meeting_path: str, day: date) -> str:
    """A filed task's detail: the model's, then where it came from."""

    said = ""
    if task.get("evidence"):
        said = f'On the {day.strftime("%b %-d")} call: "{task["evidence"]}"'
    parts = [task.get("detail") or "", said, f"From {meeting_path} in the Tin Computer project."]
    return _cut("\n\n".join(p for p in parts if p), 4000)


def report(
    *,
    client: str,
    meeting_path: str,
    day: date,
    filed: list[dict],
    changed: list[dict],
    confirm: list[dict],
    dropped: list[dict],
    skipped: list[dict],
    failed: list[dict],
    promising: list[dict] | None = None,
    available: bool = True,
    no_board: bool = False,
) -> str:
    """`<meeting>.tasks.md`: what Tin did on the Work board because of this call."""

    lines = [f"# Work from the {day.isoformat()} call", "", f"Call notes: `{meeting_path}`", ""]
    if no_board:
        lines.append(f"{client} has no Work board, so Tin filed nothing from this call.")
        return "\n".join(lines) + "\n"
    if not available:
        lines.append("Tin couldn't read this call (no model was available), so it filed nothing.")
        return "\n".join(lines) + "\n"
    lines += [f"## New tasks on {client}'s board", ""]
    if filed:
        for task in filed:
            owner = task.get("assignee") or "nobody yet"
            state = f", waiting on {task['waiting_on']}" if task.get("state") == "waiting" else ""
            lines.append(f"- #{task['number']} {task['title']} ({owner}{state})")
    else:
        lines.append("None: nothing new was agreed that the board doesn't already hold.")
    if changed:
        lines += ["", "## Changed", ""]
        for change in changed:
            what = (
                f"now waiting on {change['waiting_on']}"
                if change.get("state") == "waiting"
                else "no longer waiting"
                if change.get("state") == "open"
                else "note added"
            )
            lines.append(f"- #{change['number']} {change['title']}: {what}")
    if confirm:
        lines += ["", "## For a person to confirm", ""]
        for entry in confirm:
            if entry["kind"] == "done":
                note = entry.get("note") or ""
                lines.append(f"- #{entry['number']} {entry['title']}: done? {note}".rstrip())
            else:
                lines.append(
                    f"- {entry['stream']} / {entry.get('text') or entry['key']} "
                    f"(`{entry['key']}`): {entry['now'] or 'none'} → {entry['status']}. "
                    f"{entry.get('note') or ''}".rstrip()
                )
            if entry.get("evidence"):
                lines.append(f'  "{entry["evidence"]}"')
    if promising:
        lines += ["", "## Suggested for company.md section 13", ""]
        for entry in promising:
            if entry["change"] == "add":
                lines.append(f"- Add: {entry['line']}")
            elif entry["change"] == "change":
                lines.append(f"- Change: {entry['current']}")
                lines.append(f"  To: {entry['line']}")
            else:
                lines.append(f"- Remove: {entry['current']}")
            if entry.get("evidence"):
                lines.append(f'  "{entry["evidence"]}"')
    if failed:
        lines += ["", "## Couldn't write", ""]
        lines += [f"- {entry['what']}: {entry['why']}" for entry in failed]
    left = [*dropped, *({"what": s["what"], "why": s["why"]} for s in skipped)]
    if left:
        lines += ["", "## Left out", ""]
        lines += [f"- {entry['what']}: {entry['why']}" for entry in left]
    return "\n".join(lines) + "\n"


def summary(*, filed: int, changed: int, confirm: int, available: bool, no_board: bool) -> str:
    if no_board:
        return "This call's client has no Work board, so nothing was filed."
    if not available:
        return "Tin couldn't read this call, so nothing was filed."
    said = (
        f"Filed {filed} {'task' if filed == 1 else 'tasks'} from the call"
        if filed
        else "Filed no new tasks from the call"
    )
    if changed:
        said += f", changed {changed} open {'item' if changed == 1 else 'items'}"
    if confirm:
        things = "thing needs" if confirm == 1 else "things need"
        said += f"; {confirm} {things} a person to confirm"
    return said + "."
