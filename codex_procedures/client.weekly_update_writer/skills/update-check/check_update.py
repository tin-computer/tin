#!/usr/bin/env python3
"""Check the weekly update's JSON block and report what to fix. Never edits.

    python3 check_update.py --document update.md --client "Claw Messenger" --week 2026-12-01

Reads the last ```json block of the document. Two levels: fix (a rule the update breaks, or a
hard entry of the slop list) and check (worth a look; fine when the sense is literal).
Standard library only; exits 0.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from slop import slop  # noqa: E402  (beside this file)

# (fewest, most): fewer highlights than five is a check (write fewer rather than pad); the
# rest are rules.
COUNTS = {"highlights": (5, 8), "lowlights": (0, 2), "work_done": (5, 10)}
WORDS = {"highlights": 40, "lowlights": 45, "work_done": 30}
BOLD_WORDS = 8
JSON_BLOCK = re.compile(r"```json\s*\n(.*?)\n```", re.S)
DASH = re.compile(r"[—–]|\s-\s|\s--\s")
MARKUP = re.compile(r"\*\*|__|\[[^\]]+\]\([^)]+\)|https?://|<[^>]+>|`")
CALLS = re.compile(
    r"\b(?:on|in|from|during|after|since|at|before) (?:the|our|your|last|this week's|"
    r"yesterday's|monday's|tuesday's|wednesday's|thursday's|friday's) "
    r"(?:call|meeting|sync|catch-up|check-in)s?\b"
    r"|\bas (?:we )?(?:discussed|agreed|mentioned)\b|\btranscripts?\b|\bmeeting notes\b",
    re.I,
)
INTERNALS = re.compile(
    r"\b(?:workflows?|sandbox(?:es)?|pipelines?|LLMs?|Gemini|Neon|Codex|Antigravity|the agent|"
    r"agents? (?:ran|wrote|found)|metrics\.json|search\.json|people\.json|work\.json|"
    r"site\.json|the pack|credits?|run ids?|Tin's runs?)\b",
    re.I,
)
JARGON = re.compile(r"\b(?:SERPs?|ICP|CTR|impression share|MoM|WoW|QoQ)\b")
EXCLAIM = re.compile(r"!")
QUEUED = re.compile(r"\bqueued?\b", re.I)
UNFINISHED = re.compile(
    r"\b(?:scheduled|drafted|draft|planned|in review|will go live|coming soon|next week)\b", re.I
)
SIGNOFF = re.compile(r"\b(?:let us know|reach out|stay tuned|happy to|any questions)\b", re.I)
PERCENT = re.compile(r"\b(\d[\d,]*)\s?%")
# "up from 18", "from 18 to 40", "18 to 40": the earlier value of a change.
EARLIER = re.compile(
    r"\b(?:up|down|rose|fell|grew|dropped|climbed)?\s*from\s+(\d[\d,]*)\b|\b(\d[\d,]*)\s+to\s+\d",
    re.I,
)
HANDWORK = re.compile(r"\b(?:by hand|hand-?picked|hand-?checked|manually)\b", re.I)
# An average position is never a rank: "top 10" and "first page" claim one.
RANK = re.compile(r"\btop[- ]?(?:10|ten|3|three|5|five)\b|\bfirst page\b|\bpage one\b", re.I)
ORGANIC = re.compile(r"\borganic(?:ally)?\b", re.I)
FIRST = re.compile(r"\bfirst\b", re.I)
SINCE = re.compile(r"\bsince\b|\bever\b", re.I)
BIG_FLOOR_WORDS = re.compile(r"\b(?:impressions?|visits?|page ?views?|page loads?)\b", re.I)


def problem(level: str, where: str, what: str, fix: str = "", text: str = "") -> dict:
    return {"level": level, "where": where, "what": what, "fix": fix, "text": text[:140]}


def words(text: str) -> int:
    return len(re.findall(r"\S+", text or ""))


def expected_header(client: str, week: str) -> str:
    day = dt.date.fromisoformat(week)
    return f"{client}, week of {day:%b} {day.day}"


def check_item(where: str, item: object, field: str) -> list[dict]:
    out: list[dict] = []
    if not isinstance(item, dict) or not isinstance(item.get("text"), str):
        return [problem("fix", where, "not an object with text")]
    text = item["text"].strip()
    if not text:
        return [problem("fix", where, "empty text")]
    if words(text) > WORDS[field]:
        out.append(problem("fix", where, f"{words(text)} words", f"at most {WORDS[field]}", text))
    bold = item.get("bold")
    if field != "highlights":
        if bold:
            out.append(
                problem("fix", where, "bold outside the highlights", "remove `bold`", str(bold))
            )
    else:
        if not isinstance(bold, str) or not bold.strip():
            out.append(problem("fix", where, "no bold", "the key fact, copied from the text"))
        elif bold not in text:
            out.append(
                problem("fix", where, "bold is not in the text", "copy it word for word", bold)
            )
        elif words(bold) > BOLD_WORDS:
            out.append(problem("fix", where, f"bold of {words(bold)} words", "a few words", bold))
    if field == "highlights" and not item.get("source"):
        out.append(problem("fix", where, "no source", "the file and field, or the call"))
    floor = 100 if BIG_FLOOR_WORDS.search(text) else 20
    for match in EARLIER.finditer(text):
        earlier = int((match.group(1) or match.group(2)).replace(",", ""))
        if earlier >= floor:
            continue
        if PERCENT.search(text):
            out.append(
                problem(
                    "fix",
                    where,
                    f"a percentage on an earlier value of {earlier}",
                    f"below {floor}, plain counts only",
                    text,
                )
            )
        # A line with a change below the floor bolds no number at all: the bold would read as
        # the change, wherever in the line it sits.
        if isinstance(bold, str) and re.search(r"\d", bold):
            out.append(
                problem(
                    "fix",
                    where,
                    f"a number in bold in a line with a change from {earlier}",
                    f"below {floor}: bold a fact without a number, or none",
                    bold,
                )
            )
            break
    if PERCENT.search(text) and not any(EARLIER.finditer(text)):
        out.append(
            problem(
                "check",
                where,
                "a percentage",
                "only from metrics.json comparisons, or on an earlier value at its floor",
                text,
            )
        )
    for rx, what, fix in (
        (QUEUED, "'queued'", "finished outcomes only: leave it out"),
        (DASH, "a dash", "a comma, a full stop or 'to'"),
        (MARKUP, "Markdown, a link or markup", "plain text; Tin bolds the bold words"),
        (CALLS, "mentions a call or meeting", "say the fact without where it came up"),
        (INTERNALS, "Tin's workings", "say what changed for the client"),
        (EXCLAIM, "an exclamation mark", "a full stop"),
        (HANDWORK, "says how it was done", "say what was done"),
    ):
        for match in rx.finditer(text):
            out.append(problem("fix", where, f"{what} '{match.group(0)}'", fix, text))
    for match in JARGON.finditer(text):
        out.append(problem("check", where, f"jargon '{match.group(0)}'", "the founder's words"))
    for match in UNFINISHED.finditer(text):
        out.append(
            problem("check", where, f"unfinished '{match.group(0)}'", "finished outcomes only")
        )
    for match in RANK.finditer(text):
        out.append(
            problem(
                "check",
                where,
                f"a rank '{match.group(0)}'",
                "google_position is an average: 'about position 8'; a rank only from a "
                "query's own position",
                text,
            )
        )
    for match in ORGANIC.finditer(text):
        out.append(
            problem(
                "check",
                where,
                f"'{match.group(0)}'",
                "Tin Analytics' Google visits include ads: 'visits from Google'",
                text,
            )
        )
    if FIRST.search(text) and not SINCE.search(text):
        out.append(
            problem("check", where, "'first'", "first since when, from data that far back", text)
        )
    for match in SIGNOFF.finditer(text):
        out.append(problem("check", where, f"a sign-off '{match.group(0)}'", "leave it out"))
    for hit in slop(where, text, show_context=False):
        out.append(hit)
    return out


def check(document: str, client: str, week: str) -> list[dict]:
    blocks = JSON_BLOCK.findall(document)
    if not blocks:
        return [problem("fix", "document", "no ```json block", "end with the update's JSON")]
    try:
        update = json.loads(blocks[-1])
    except ValueError as exc:
        return [problem("fix", "json", f"does not parse: {exc}")]
    if not isinstance(update, dict):
        return [problem("fix", "json", "not an object")]
    out: list[dict] = []
    header = expected_header(client, week)
    if update.get("header") != header:
        out.append(problem("fix", "header", "not the header Tin expects", header))
    for field, (low, high) in COUNTS.items():
        items = update.get(field)
        if not isinstance(items, list):
            out.append(problem("fix", field, "missing or not a list"))
            continue
        if field == "highlights" and len(items) < low:
            out.append(
                problem(
                    "check", field, f"{len(items)} items", "five or more when the week holds them"
                )
            )
        elif not low <= len(items) <= high:
            out.append(problem("fix", field, f"{len(items)} items", f"{low} to {high}"))
        for n, item in enumerate(items, 1):
            out += check_item(f"{field} {n}", item, field)
    lows, highs = update.get("lowlights"), update.get("highlights")
    if isinstance(lows, list) and isinstance(highs, list) and len(lows) == 2 and len(highs) < 6:
        out.append(
            problem("fix", "lowlights", "two lowlights", "one, unless there are six highlights")
        )
    extra = set(update) - {"header", *COUNTS, "notes_for_reviewer"}
    if extra:
        out.append(problem("check", "json", f"unknown fields {sorted(extra)}", "Tin ignores them"))
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--document", required=True)
    parser.add_argument("--client", required=True)
    parser.add_argument("--week", required=True, help="the week's Monday, YYYY-MM-DD")
    args = parser.parse_args()
    found = check(pathlib.Path(args.document).read_text(encoding="utf-8"), args.client, args.week)
    if not found:
        print("Clean.")
    for title, level in (("Fix", "fix"), ("Check (fine when the sense is literal)", "check")):
        group = [p for p in found if p["level"] == level]
        if group:
            print(f"{title}: {len(group)}")
            for p in group:
                fix = f" -> {p['fix']}" if p["fix"] else ""
                text = f": {p['text']}" if p["text"] else ""
                print(f"  {p['where']}: {p['what']}{fix}{text}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
