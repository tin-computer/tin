#!/usr/bin/env python3
"""Check a blog post's words and the run's other outputs, and report what to fix. Never edits.

    python3 check.py --post post.md --outputs outputs.json [--all] [--json]

`post.md` is the post's text as a reader sees it. `outputs.json` holds the other outputs:

    {"title": "...", "description": "...", "intro": "...",
     "survey": {"questions": [{"id": "...", "text": "...", "standing": true,
                               "options": [{"id": "...", "label": "..."}]}, ...]},
     "linkedin": {"text": "...", "image_headline": "...", "image_highlight": "..."},
     "slack_summary": "..."}

Either file may be left out, and any field may be missing or null (no LinkedIn draft today,
a site without a survey). Two levels:

- fix: a rule the outputs break, or a hard entry of the slop list.
- check: worth a look, and fine when the sense is literal (rounded numbers; the slop list's
  context entries, shown with --all only).

Quoted text, inline code, code blocks, table rows, lines starting with "> " and addresses
are not checked against the slop list: they are someone else's words or literal strings.
The slop list is slop_terms.json beside this file. For the post it also prints Voice: where the
text sounds like compressed notes instead of someone explaining (voice.py). Standard library
only; exits 0.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

import voice

HERE = pathlib.Path(__file__).resolve().parent
DATA = json.loads((HERE / "slop_terms.json").read_text(encoding="utf-8"))

LINKEDIN_WORDS = (120, 220)
HEADLINE_WORDS = 14
HIGHLIGHT_WORDS = (2, 4)
QUESTION_WORDS = 8
OPTION_WORDS = 4
SUMMARY_WORDS = 40
DESCRIPTION_CHARS = (120, 155)
INTRO_WORDS = 110
INTRO_SENTENCE_WORDS = 25

CALL = re.compile(
    r"\bbook (?:a |an |your )?(?:free )?(?:\d+[- ]minute )?(?:call|demo|meeting)\b"
    r"|\b(?:calendly\.com|cal\.com)/|/book\b|\blink below\b|\blink in (?:the )?comments\b",
    re.I,
)
YES_NO = {"yes", "no", "unsure", "not sure", "maybe", "don't know"}
# Numbers a reader would rather see rounded: 6,412 or 6412 or 37.4, but not a year.
UNROUNDED = re.compile(r"(?<![\w.,-])(?:\d{1,3}(?:,\d{3})+|\d{4,}|\d+\.\d+)(?![\w,]|\.\d)")
YEAR = re.compile(r"(?:19|20)\d\d")
STANDARD = re.compile(r"(?:ISO|IEC|NIST|SOC|CVE|RFC|PCI|SP|GDPR)[\s-]*$")


def _form_rx(form: str) -> str:
    parts = re.split(r"[- ]", form)
    return r"(?<![\w-])" + r"[-\s]+".join(re.escape(part) for part in parts) + r"(?![\w-])"


TERMS = [
    (kind[:-1], entry, re.compile("|".join(_form_rx(f) for f in entry["forms"]), re.I))
    for kind in ("words", "phrases")
    for entry in DATA["words" if kind == "words" else "phrases"]
]
PATTERNS = [(entry, re.compile(entry["regex"])) for entry in DATA["patterns"]]


def prose(text: str) -> list[str]:
    """The text's lines with everything that isn't the writer's own prose blanked, so line
    numbers stay true."""
    lines = text.replace("’", "'").replace("‘", "'").splitlines()
    out, fenced = [], False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            fenced = not fenced
            out.append("")
            continue
        if fenced or stripped.startswith(">") or stripped.startswith("|"):
            out.append("")
            continue
        line = re.sub(r"`[^`]*`", " ", line)
        line = re.sub(r"\]\([^)]*\)", "]", line)
        line = re.sub(r"https?://\S+", " ", line)
        line = re.sub(r"\"[^\"\n]*\"|“[^”\n]*”", " ", line)
        out.append(line)
    return out


SOURCES_HEADING = re.compile(
    r"\b(?:sources?|references|citations|further reading|bibliography)\b", re.I
)
FAQ_HEADING = re.compile(r"\b(?:faqs?|frequently asked|questions)\b", re.I)


def _sections(lines: list[str], heading: re.Pattern) -> set[int]:
    """Line numbers under a heading that matches, down to the next heading of the same or a
    higher level."""
    level_open, inside = 0, set()
    for n, line in enumerate(lines, 1):
        found = re.match(r"^(#{1,6}) ", line.strip())
        if found:
            level = len(found.group(1))
            if level_open and level <= level_open:
                level_open = 0
            if not level_open and heading.search(line):
                level_open = level
                continue
        if level_open:
            inside.add(n)
    return inside


def _a_name(line: str, start: int, matched: str) -> bool:
    """A capitalised match in the middle of a sentence is a name (GA4 Enhanced Measurement,
    Thought Leader ads), not the writer's word."""
    if not matched[:1].isupper():
        return False
    before = line[:start].rstrip()
    return bool(before) and before[-1] not in ".!?:" and not re.fullmatch(r"[#*>\-\d.\s]*", before)


def slop(where: str, text: str, *, show_context: bool) -> list[dict]:
    lines = prose(text)
    # A source list carries other people's titles: not checked.
    for n in _sections(lines, SOURCES_HEADING):
        lines[n - 1] = ""
    # FAQ questions stay questions.
    in_faq = _sections(lines, FAQ_HEADING)
    hits, seen = [], set()

    def add(n: int, level: str, term: str, fix: str, line: str) -> None:
        if (n, term) in seen or (level == "context" and not show_context):
            return
        seen.add((n, term))
        hits.append(
            {
                "level": "fix" if level == "hard" else "check",
                "where": f"{where} line {n}" if len(lines) > 1 else where,
                "what": f"slop '{term}'",
                "fix": fix,
                "text": line.strip()[:140],
            }
        )

    for n, line in enumerate(lines, 1):
        if not line.strip():
            continue
        for _kind, entry, rx in TERMS:
            if any(not _a_name(line, m.start(), m.group(0)) for m in rx.finditer(line)):
                add(n, entry["level"], entry["term"], entry.get("replace", ""), line)
        for entry, rx in PATTERNS:
            if entry["name"] == "question_heading" and n in in_faq:
                continue  # FAQ questions stay questions
            if rx.search(line):
                add(n, entry["level"], entry["name"], entry.get("fix", ""), line)
    # Patterns that span lines (a label above a heading) read the whole text.
    joined = "\n".join(lines)
    for entry, rx in PATTERNS:
        spans_lines = "\\n" in entry["regex"].replace("[^\\n]", "")
        if (
            spans_lines
            and rx.search(joined)
            and not any(h["what"] == f"slop '{entry['name']}'" for h in hits)
        ):
            add(0, entry["level"], entry["name"], entry.get("fix", ""), rx.search(joined).group(0))
    return hits


def _words(text: str) -> int:
    return len(re.findall(r"\S+", text or ""))


def _problem(level: str, where: str, what: str, fix: str = "", text: str = "") -> dict:
    return {"level": level, "where": where, "what": what, "fix": fix, "text": text[:140]}


def unrounded(where: str, text: str) -> list[dict]:
    found = []
    for match in UNROUNDED.finditer(text or ""):
        number = match.group(0)
        if YEAR.fullmatch(number) or STANDARD.search(text[: match.start()]):
            continue
        found.append(
            _problem(
                "check", where, f"unrounded number {number}", "round it (6k+, 900+, about a third)"
            )
        )
    return found


def check_linkedin(draft: dict) -> list[dict]:
    out: list[dict] = []
    text = str(draft.get("text") or "")
    if text:
        n = _words(text)
        if not LINKEDIN_WORDS[0] <= n <= LINKEDIN_WORDS[1]:
            out.append(_problem("fix", "linkedin", f"{n} words", "120 to 220 words"))
        lines = text.strip().splitlines()
        for a, b in zip(lines, lines[1:], strict=False):
            if a.strip() and b.strip():
                out.append(
                    _problem(
                        "fix",
                        "linkedin",
                        "paragraphs without a blank line between",
                        "one blank line between every paragraph",
                        a,
                    )
                )
                break
        hook = "\n".join(p for p in re.split(r"\n\s*\n", text.strip())[:3])
        out += unrounded("linkedin hook", hook)
        for match in CALL.finditer(text):
            out.append(
                _problem(
                    "fix",
                    "linkedin",
                    f"call to action '{match.group(0)}'",
                    "a plain pointer to the article",
                )
            )
    headline = str(draft.get("image_headline") or "")
    if text and not headline:
        out.append(_problem("fix", "image", "no image_headline", "at most 14 words"))
    if headline:
        n = _words(headline)
        if n > HEADLINE_WORDS:
            out.append(
                _problem("fix", "image headline", f"{n} words", "at most 14 words", headline)
            )
        out += unrounded("image headline", headline)
        highlight = str(draft.get("image_highlight") or "")
        if highlight:
            if highlight not in headline:
                out.append(
                    _problem(
                        "fix",
                        "image highlight",
                        "not in the headline",
                        "copy the words exactly from the headline",
                        highlight,
                    )
                )
            if not HIGHLIGHT_WORDS[0] <= _words(highlight) <= HIGHLIGHT_WORDS[1]:
                out.append(
                    _problem(
                        "check",
                        "image highlight",
                        f"{_words(highlight)} words",
                        "two to four words, or empty",
                        highlight,
                    )
                )
    return out


def check_survey(survey: dict) -> list[dict]:
    out: list[dict] = []
    questions = survey.get("questions")
    if not isinstance(questions, list):
        return [_problem("fix", "survey", "no questions list")]
    if len(questions) != 3:
        out.append(_problem("fix", "survey", f"{len(questions)} questions", "exactly three"))
    ids = [q.get("id") for q in questions if isinstance(q, dict)]
    if len(set(ids)) != len(ids):
        out.append(_problem("fix", "survey", "repeated question ids"))
    flagged = any(
        isinstance(q, dict) and (q.get("standing") or q.get("segment")) for q in questions
    )
    if flagged and len(questions) == 3:
        if not questions[0].get("standing"):
            out.append(
                _problem(
                    "fix",
                    "survey",
                    "Q1 is not the standing question",
                    "Q1 is the standing question from blog.md, unchanged",
                )
            )
        if not questions[2].get("segment"):
            out.append(
                _problem(
                    "fix",
                    "survey",
                    "Q3 is not the role question",
                    "Q3 is the role question from blog.md, unchanged",
                )
            )
    for i, q in enumerate(questions, 1):
        if not isinstance(q, dict):
            out.append(_problem("fix", f"survey Q{i}", "not an object"))
            continue
        where = f"survey Q{i}"
        text = str(q.get("text") or "")
        if _words(text) > QUESTION_WORDS:
            out.append(_problem("fix", where, f"{_words(text)} words", "at most 8 words", text))
        options = q.get("options") if isinstance(q.get("options"), list) else []
        if len(options) != 3:
            out.append(_problem("fix", where, f"{len(options)} options", "exactly three"))
        labels = [str(o.get("label") or "") if isinstance(o, dict) else str(o) for o in options]
        for label in labels:
            if _words(label) > OPTION_WORDS:
                out.append(
                    _problem(
                        "fix", where, f"option of {_words(label)} words", "at most 4 words", label
                    )
                )
            if "/" in label:
                out.append(
                    _problem("fix", where, "slash inside an option", "one answer per option", label)
                )
        if sum(label.strip().lower().rstrip(".") in YES_NO for label in labels) >= 2:
            out.append(
                _problem(
                    "fix",
                    where,
                    "a yes / no set",
                    "options that describe how teams handle it",
                    " / ".join(labels),
                )
            )
        for label in [text, *labels]:
            for match in CALL.finditer(label):
                out.append(
                    _problem(
                        "fix", where, f"call to action '{match.group(0)}'", "no call in the survey"
                    )
                )
    return out


def check_intro(intro: str) -> list[dict]:
    """A reader meets the subject here, so each sentence carries one thing."""
    out: list[dict] = []
    if _words(intro) > INTRO_WORDS:
        out.append(
            _problem(
                "check",
                "intro",
                f"{_words(intro)} words",
                "60 to 100 is usual: leave out what the story can do without",
            )
        )
    for sentence in re.split(r"(?<=[.!?])[\"'\u201d\u2019)]*\s+", intro.strip()):
        if _words(sentence) > INTRO_SENTENCE_WORDS:
            out.append(
                _problem(
                    "fix",
                    "intro",
                    f"a sentence of {_words(sentence)} words",
                    "one thing to a sentence: leave something out, or make it two",
                    sentence,
                )
            )
    return out


def check_outputs(outputs: dict, *, show_context: bool) -> list[dict]:
    out: list[dict] = []
    description = str(outputs.get("description") or "")
    if description and not DESCRIPTION_CHARS[0] <= len(description) <= DESCRIPTION_CHARS[1]:
        out.append(_problem("fix", "description", f"{len(description)} characters", "120 to 155"))
    for field in ("title", "intro"):
        out += unrounded(field, str(outputs.get(field) or ""))
    out += check_intro(str(outputs.get("intro") or ""))
    summary = str(outputs.get("slack_summary") or "")
    if summary:
        if _words(summary) > SUMMARY_WORDS:
            out.append(
                _problem("fix", "slack_summary", f"{_words(summary)} words", "at most 40 words")
            )
        sentences = [s for s in re.split(r"(?<=[.!?])\s+", summary.strip()) if s]
        if len(sentences) > 2:
            out.append(
                _problem("fix", "slack_summary", f"{len(sentences)} sentences", "two sentences")
            )
        out += unrounded("slack_summary", summary)
    if isinstance(outputs.get("linkedin"), dict):
        out += check_linkedin(outputs["linkedin"])
    if isinstance(outputs.get("survey"), dict):
        out += check_survey(outputs["survey"])
    texts = {
        "title": outputs.get("title"),
        "description": description,
        "intro": outputs.get("intro"),
        "slack_summary": summary,
    }
    if isinstance(outputs.get("linkedin"), dict):
        texts["linkedin"] = outputs["linkedin"].get("text")
        texts["image headline"] = outputs["linkedin"].get("image_headline")
    if isinstance(outputs.get("survey"), dict):
        for i, q in enumerate(outputs["survey"].get("questions") or [], 1):
            if isinstance(q, dict):
                labels = [o.get("label", "") for o in q.get("options") or [] if isinstance(o, dict)]
                texts[f"survey Q{i}"] = "\n".join([str(q.get("text") or ""), *map(str, labels)])
    for where, text in texts.items():
        if isinstance(text, str) and text.strip():
            out += slop(where, text, show_context=show_context)
    return out


def check_post(text: str, *, show_context: bool) -> list[dict]:
    out = slop("post", text, show_context=show_context)
    for n, line in enumerate(text.splitlines(), 1):
        for match in CALL.finditer(line):
            out.append(
                _problem(
                    "fix",
                    f"post line {n}",
                    f"call to action '{match.group(0)}'",
                    "no call or booking anywhere; the email capture is the only ask",
                    line,
                )
            )
    return out


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--post", help="the post's text as a reader sees it (Markdown)")
    parser.add_argument("--outputs", help="outputs.json")
    parser.add_argument(
        "--all", action="store_true", help="also show the slop list's context entries"
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    problems: list[dict] = []
    sounds: list[str] = []
    if args.post:
        post = pathlib.Path(args.post).read_text(encoding="utf-8")
        problems += check_post(post, show_context=args.all)
        sounds = voice.report(post)
    if args.outputs:
        try:
            outputs = json.loads(pathlib.Path(args.outputs).read_text(encoding="utf-8"))
        except ValueError as exc:
            problems.append(_problem("fix", "outputs.json", f"not valid JSON: {exc}"))
            outputs = {}
        if isinstance(outputs, dict):
            problems += check_outputs(outputs, show_context=args.all)
    if args.json:
        print(json.dumps(problems, ensure_ascii=False, indent=1))
        return 0
    fixes = [p for p in problems if p["level"] == "fix"]
    checks = [p for p in problems if p["level"] == "check"]
    if not problems:
        print("Clean.")
    for title, group in (("Fix", fixes), ("Check (fine when the sense is literal)", checks)):
        if group:
            print(f"{title}: {len(group)}")
            for p in group:
                fix = f" -> {p['fix']}" if p["fix"] else ""
                text = f": {p['text']}" if p["text"] else ""
                print(f"  {p['where']}: {p['what']}{fix}{text}")
    if sounds:
        print("Voice (rewrite the passage, never slip words in to move a measure)")
        for line in sounds:
            print(f"  {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
