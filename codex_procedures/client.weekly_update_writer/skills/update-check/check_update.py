#!/usr/bin/env python3
"""Check the weekly update's JSON block and report what to fix. Never edits.

    python3 check_update.py --document update.md --client "Claw Messenger" --week 2026-12-01 \
        --people pack/people.json --links pack/links.json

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
LINKS_PER_LINE = 2
LINK_WORDS = 8
# One point per sentence: a longer one reads as a run-on on a phone.
SENTENCE_WORDS = 25
SENTENCE = re.compile(r"(?<=[.?])\s+(?=[A-Z0-9\"'])")
LEAD_WORDS = {"who": 10, "did": 16, "company": 8}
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
# One word per thing, the same as the Campaigns page and the daily posts.
WARM = re.compile(r"\bwarm(?:er)? leads?\b", re.I)
# A rate with the counts it was worked out from: "17% (3 of 18)".
RATE = re.compile(r"\b(?:acceptance|accept|reply|response) rate\b", re.I)
RATE_COUNTS = re.compile(r"\d\s?% \([\d,]+ of [\d,]+\)")
# The only comparison is with last week, so the text can't disagree with the image.
AVERAGE = re.compile(r"\b(?:\d+-(?:wk|week)|weekly|usual) average\b|\bon average\b", re.I)
QUEUED = re.compile(r"\bqueued?\b", re.I)
UNFINISHED = re.compile(
    r"\b(?:scheduled|drafted|draft|planned|in review|will go live|coming soon|next week)\b", re.I
)
# Work done may say what the team wrote or planned in the week (outbound research, emails
# written); what gets published still counts only once it is live.
UNFINISHED_IN_WORK = re.compile(
    r"\b(?:scheduled|in review|will go live|coming soon|next week)\b", re.I
)
# Something said to wait on the client: true only when slack.md shows the team asked them.
CLIENT_REVIEW = re.compile(
    r"\b(?:wait(?:s|ing)? (?:for|on)|awaiting|pending|ready for|sent for|with (?:you|them) for)\b"
    r"[^.]{0,40}\b(?:review|approval|feedback|sign-?off|go-ahead)\b|"
    r"\bfor (?:your|their|[\w&.-]+'s) (?:review|approval|feedback|sign-?off)\b",
    re.I,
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


def page_key(url: str) -> str:
    """The same page with or without www. and a slash at the end."""
    return re.sub(r"^https://(?:www\.)?", "", url.strip()).rstrip("/")


def linkable(document: object) -> set[str]:
    """links.json's page addresses and person ids, as `to` may name them."""
    found: set[str] = set()
    if isinstance(document, dict):
        for page in document.get("pages") or []:
            found.add(page_key(str(page.get("url") or "")))
        for person in document.get("people") or []:
            found.add(str(person.get("person") or ""))
    return found - {""}


def check_links(where: str, item: dict, known: set[str] | None) -> list[dict]:
    """`links`: words of the line, each to something in links.json."""
    given = item.get("links")
    if given is None:
        return []
    if not isinstance(given, list):
        return [problem("fix", where, "links is not a list", 'a list of {"words", "to"}')]
    text, bold = item["text"], item.get("bold")
    out: list[dict] = []
    if len(given) > LINKS_PER_LINE:
        out.append(problem("fix", where, f"{len(given)} links", f"at most {LINKS_PER_LINE}"))
    strong = None
    if isinstance(bold, str) and bold and bold in text:
        strong = (text.index(bold), text.index(bold) + len(bold))
    spans: list[tuple[int, int]] = []
    for link in given:
        said = link.get("words") if isinstance(link, dict) else None
        to = link.get("to") if isinstance(link, dict) else None
        if not isinstance(said, str) or not said.strip() or not isinstance(to, str):
            out.append(problem("fix", where, "a link without `words` or `to`", "both, as text"))
            continue
        if known is not None and to.strip() not in known and page_key(to) not in known:
            out.append(
                problem("fix", where, "a link to nothing in links.json", "copy one or drop it", to)
            )
        match = re.search(rf"(?<!\w){re.escape(said.strip())}(?!\w)", text)
        if match is None:
            out.append(
                problem("fix", where, "link words not in the text", "copy them word for word", said)
            )
            continue
        start, end = match.span()
        if any(start < b and a < end for a, b in spans):
            out.append(problem("fix", where, "two links on the same words", "keep one", said))
        spans.append((start, end))
        if strong and start < strong[1] and strong[0] < end:
            if not (strong[0] <= start and end <= strong[1]):
                out.append(
                    problem("fix", where, "a link partly in the bold", "inside it or apart", said)
                )
        if words(said) > LINK_WORDS:
            out.append(
                problem(
                    "check", where, f"a link on {words(said)} words", "the words that name it", said
                )
            )
    return out


def check_item(where: str, item: object, field: str, known: set[str] | None = None) -> list[dict]:
    out: list[dict] = []
    if not isinstance(item, dict) or not isinstance(item.get("text"), str):
        return [problem("fix", where, "not an object with text")]
    text = item["text"].strip()
    if not text:
        return [problem("fix", where, "empty text")]
    if words(text) > WORDS[field]:
        out.append(problem("fix", where, f"{words(text)} words", f"at most {WORDS[field]}", text))
    out += check_links(where, item, known)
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
    for sentence in SENTENCE.split(text):
        if words(sentence) > SENTENCE_WORDS:
            out.append(
                problem(
                    "fix",
                    where,
                    f"a sentence of {words(sentence)} words",
                    f"at most {SENTENCE_WORDS}: split it with a full stop",
                    sentence,
                )
            )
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
        (MARKUP, "Markdown, an address or markup", "plain text; links go in `links`"),
        (CALLS, "mentions a call or meeting", "say the fact without where it came up"),
        (INTERNALS, "Tin's workings", "say what changed for the client"),
        (EXCLAIM, "an exclamation mark", "a full stop"),
        (HANDWORK, "says how it was done", "say what was done"),
    ):
        for match in rx.finditer(text):
            out.append(problem("fix", where, f"{what} '{match.group(0)}'", fix, text))
    for match in WARM.finditer(text):
        out.append(problem("fix", where, f"'{match.group(0)}'", "'leads'", text))
    if RATE.search(text) and not RATE_COUNTS.search(text):
        out.append(
            problem(
                "fix",
                where,
                "a rate without its counts",
                "the acceptance_rate in people.json outreach.so_far as it is: '17% (3 of 18)'",
                text,
            )
        )
    for match in AVERAGE.finditer(text):
        out.append(
            problem("fix", where, f"against an average '{match.group(0)}'", "last week only", text)
        )
    for match in JARGON.finditer(text):
        out.append(problem("check", where, f"jargon '{match.group(0)}'", "the founder's words"))
    unfinished = UNFINISHED_IN_WORK if field == "work_done" else UNFINISHED
    for match in unfinished.finditer(text):
        out.append(
            problem("check", where, f"unfinished '{match.group(0)}'", "finished outcomes only")
        )
    for match in CLIENT_REVIEW.finditer(text):
        out.append(
            problem(
                "check",
                where,
                f"waits on the client '{match.group(0)}'",
                "only when slack.md shows the team asked them in the week; else say what was done",
                text,
            )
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


def check_leads(given: object, top: list[dict] | None) -> list[dict]:
    """`leads` against people.json's top_leads: one entry per top lead, by its person_id, with
    a few words of `who` and `did`."""
    out: list[dict] = []
    if given is None:
        given = []
    if not isinstance(given, list):
        return [problem("fix", "leads", "not a list", "one entry per top_leads lead, or []")]
    ids = {str(lead.get("person_id")) for lead in top or [] if isinstance(lead, dict)}
    seen = set()
    for n, entry in enumerate(given, 1):
        where = f"leads {n}"
        if not isinstance(entry, dict) or not isinstance(entry.get("person"), str):
            out.append(problem("fix", where, "no person", "the lead's person_id from top_leads"))
            continue
        seen.add(entry["person"])
        if top is not None and entry["person"] not in ids:
            out.append(
                problem("fix", where, "not in top_leads", "only ranked leads", entry["person"])
            )
        for key, most in LEAD_WORDS.items():
            value = entry.get(key)
            if value is None and key == "company":
                continue
            if not isinstance(value, str) or not value.strip():
                out.append(problem("fix", where, f"no {key}", "a few plain words"))
                continue
            if words(value) > most:
                found = f"{key} of {words(value)} words"
                out.append(problem("fix", where, found, f"at most {most}"))
            if MARKUP.search(value) or DASH.search(value):
                found = f"markup or a dash in {key}"
                out.append(problem("fix", where, found, "plain words", value))
    for missing in sorted(ids - seen):
        out.append(
            problem("check", "leads", "a top lead with no words", "Tin writes its own", missing)
        )
    return out


def check(
    document: str,
    client: str,
    week: str,
    top: list[dict] | None = None,
    known: set[str] | None = None,
) -> list[dict]:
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
            out += check_item(f"{field} {n}", item, field, known)
    lows, highs = update.get("lowlights"), update.get("highlights")
    if isinstance(lows, list) and isinstance(highs, list) and len(lows) == 2 and len(highs) < 6:
        out.append(
            problem("fix", "lowlights", "two lowlights", "one, unless there are six highlights")
        )
    lines = [i for f in COUNTS for i in update.get(f) or [] if isinstance(i, dict)]
    if known and lines and not any(line.get("links") for line in lines):
        out.append(
            problem(
                "check", "links", "no line links to anything", "links.json has what you may use"
            )
        )
    out += check_leads(update.get("leads"), top)
    extra = set(update) - {"header", *COUNTS, "leads", "notes_for_reviewer"}
    if extra:
        out.append(problem("check", "json", f"unknown fields {sorted(extra)}", "Tin ignores them"))
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--document", required=True)
    parser.add_argument("--client", required=True)
    parser.add_argument("--week", required=True, help="the week's Monday, YYYY-MM-DD")
    parser.add_argument("--people", help="the week's pack/people.json, for top_leads")
    parser.add_argument("--links", help="the week's pack/links.json, for links")
    args = parser.parse_args()
    top = None
    if args.people:
        try:
            people = json.loads(pathlib.Path(args.people).read_text(encoding="utf-8"))
            top = (people.get("top_leads") or []) if isinstance(people, dict) else []
        except (OSError, ValueError):
            print(f"Couldn't read {args.people}; leads checked for shape only.")
    known = None
    if args.links:
        try:
            known = linkable(json.loads(pathlib.Path(args.links).read_text(encoding="utf-8")))
        except (OSError, ValueError):
            print(f"Couldn't read {args.links}; links checked for shape only.")
    document = pathlib.Path(args.document).read_text(encoding="utf-8")
    found = check(document, args.client, args.week, top, known)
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
