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

COUNTS = {"highlights": (5, 7), "lowlights": (1, 2), "work_done": (5, 10)}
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
SMALL_PERCENT = re.compile(r"\b\d{3,}%")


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
    if field != "work_done" or bold:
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
    for rx, what, fix in (
        (DASH, "a dash", "a comma, a full stop or 'to'"),
        (MARKUP, "Markdown, a link or markup", "plain text; Tin bolds the bold words"),
        (CALLS, "mentions a call or meeting", "say the fact without where it came up"),
        (INTERNALS, "Tin's workings", "say what changed for the client"),
        (EXCLAIM, "an exclamation mark", "a full stop"),
    ):
        for match in rx.finditer(text):
            out.append(problem("fix", where, f"{what} '{match.group(0)}'", fix, text))
    for match in JARGON.finditer(text):
        out.append(problem("check", where, f"jargon '{match.group(0)}'", "the founder's words"))
    for match in SMALL_PERCENT.finditer(text):
        out.append(
            problem(
                "check",
                where,
                f"large percentage {match.group(0)}",
                "on a small base say 'up from 3 to 9'",
            )
        )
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
        if not low <= len(items) <= high:
            out.append(problem("fix", field, f"{len(items)} items", f"{low} to {high}"))
        for n, item in enumerate(items, 1):
            out += check_item(f"{field} {n}", item, field)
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
