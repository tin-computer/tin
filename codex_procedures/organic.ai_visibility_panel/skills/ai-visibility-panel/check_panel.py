#!/usr/bin/env python3
"""Check an AI Visibility panel and report what to fix. Never edits.

    python3 check_panel.py panel.json

Two levels:

- fix: the measuring run would refuse the panel, or it breaks the panel's rules (25 questions,
  20 recommend and 5 cite, rivals and pages, cite groups out of the score).
- check: worth a look, and fine when you meant it (a question outside 16-30 words, a brand name
  in more than three questions).

Standard library only. Exits 1 when there is anything to fix, else 0.
"""

from __future__ import annotations

import json
import re
import sys

MARKETS = ("US", "GB", "CA", "AU")
KEY = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
YEAR = re.compile(r"\b(19|20)\d\d\b")
RECOMMEND, CITE = 20, 5
MAX_TEXT = 500


def problems(panel: object) -> tuple[list[str], list[str]]:
    fix: list[str] = []
    check: list[str] = []
    if not isinstance(panel, dict):
        return ["the panel is not a JSON object"], check
    version = panel.get("version")
    if not isinstance(version, str) or not 1 <= len(version) <= 120:
        fix.append("version: 1-120 characters, like <client>-v<N>-<YYYY-MM-DD>")
    brand = panel.get("brand") if isinstance(panel.get("brand"), dict) else {}
    name = brand.get("name")
    if not isinstance(name, str) or not 2 <= len(name) <= 100:
        fix.append("brand.name: the client's name, 2-100 characters")
        name = ""
    if not isinstance(brand.get("domain"), str) or "." not in brand.get("domain", ""):
        fix.append("brand.domain: the client's domain, like example.com")
    config = panel.get("config") if isinstance(panel.get("config"), dict) else {}
    if config.get("market") not in MARKETS:
        fix.append("config.market: one of " + ", ".join(MARKETS))
    description = config.get("description")
    if not isinstance(description, str) or not 20 <= len(description) <= 4000:
        fix.append("config.description: 20-4000 characters the judge reads about the client")
    domains = config.get("domains", [])
    if not isinstance(domains, list) or len(domains) > 10:
        fix.append("config.domains: a list of at most 10 domains")
    sections = config.get("sections", {})
    if not isinstance(sections, dict) or len(sections) > 20:
        fix.append("config.sections: at most 20, each an icp key with its title")
        sections = {}
    out = config.get("out_of_score", {})
    if not isinstance(out, dict):
        fix.append("config.out_of_score: an object of group key to reason")
        out = {}

    prompts = panel.get("prompts")
    if not isinstance(prompts, list) or not prompts:
        fix.append("prompts: a list of 25 questions")
        return fix, check
    ids, texts, measures = set(), set(), {"recommend": 0, "cite": 0}
    group_measures: dict[str, set[str]] = {}
    branded = 0
    for index, prompt in enumerate(prompts, 1):
        if not isinstance(prompt, dict):
            fix.append(f"question {index}: not an object")
            continue
        label = str(prompt.get("id") or f"question {index}")
        for field in ("id", "group", "icp"):
            if not isinstance(prompt.get(field), str) or not KEY.fullmatch(prompt[field]):
                fix.append(f"{label}: {field} is 1-64 letters, digits, _ . or -")
        if prompt.get("id") in ids:
            fix.append(f"{label}: the id is used twice")
        ids.add(prompt.get("id"))
        title = prompt.get("group_title")
        if not isinstance(title, str) or not 1 <= len(title) <= 300:
            fix.append(f"{label}: group_title is 1-300 characters")
        text = prompt.get("text")
        if not isinstance(text, str) or not 1 <= len(text) <= MAX_TEXT:
            fix.append(f"{label}: text is 1-{MAX_TEXT} characters")
            text = ""
        if text.casefold() in texts:
            fix.append(f"{label}: another question has the same text")
        texts.add(text.casefold())
        if YEAR.search(text):
            fix.append(f"{label}: no year in a question; it rots")
        if prompt.get("icp") not in sections and sections:
            fix.append(f"{label}: icp {prompt.get('icp')!r} has no title in config.sections")
        measure = prompt.get("measure")
        if measure not in measures:
            fix.append(f"{label}: measure is recommend or cite")
            continue
        measures[measure] += 1
        group_measures.setdefault(str(prompt.get("group")), set()).add(measure)
        names_client = bool(name) and bool(
            re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.IGNORECASE)
        )
        if measure == "recommend":
            rivals = prompt.get("rivals")
            if not isinstance(rivals, list) or len([r for r in rivals if r]) < 3:
                fix.append(f"{label}: a recommendation question names three or more rivals")
            branded += names_client
            words = len(text.split())
            if 7 <= words <= 15 and not names_client:
                check.append(f"{label}: {words} words; generic mid-length questions did worst")
        else:
            if not isinstance(prompt.get("page"), str) or not prompt["page"].strip():
                fix.append(f"{label}: a citation question names the page that should be cited")
            if names_client:
                fix.append(f"{label}: a citation question doesn't name the client")
    if measures != {"recommend": RECOMMEND, "cite": CITE}:
        fix.append(
            f"{measures['recommend']} recommend and {measures['cite']} cite questions; "
            f"the panel has {RECOMMEND} and {CITE}"
        )
    for group, kinds in group_measures.items():
        if len(kinds) > 1:
            fix.append(f"group {group}: holds both measures; give cite questions their own groups")
    cite_groups = {g for g, kinds in group_measures.items() if kinds == {"cite"}}
    if set(out) != cite_groups:
        missing = sorted(cite_groups - set(out))
        extra = sorted(set(out) - cite_groups)
        if missing:
            fix.append(f"config.out_of_score: add the cite groups {missing}")
        if extra:
            fix.append(f"config.out_of_score: only cite groups belong here, not {extra}")
    if branded > 3:
        check.append(f"{branded} questions name the client; two or three branded is the aim")
    if branded == 0:
        check.append("no question names the client; two or three branded is the aim")
    return fix, check


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    try:
        panel = json.loads(open(sys.argv[1], encoding="utf-8").read())
    except (OSError, ValueError) as exc:
        print(f"fix: {sys.argv[1]} isn't readable JSON: {exc}")
        return 1
    fix, check = problems(panel)
    for line in fix:
        print(f"fix: {line}")
    for line in check:
        print(f"check: {line}")
    if not fix:
        print("ok: the measuring run will accept this panel")
    return 1 if fix else 0


if __name__ == "__main__":
    sys.exit(main())
