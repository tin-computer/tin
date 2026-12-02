"""The judges' structured briefs, the story tag taxonomy, and the briefs Tin builds itself.

A judge writes its Slack brief as JSON (`intel brief put`), never as Slack markup: code checks
it here and renders the message (intel_slack, intel_daily_slack). What code owns, the brief
can't claim: whether a story is sensitive, which outlets carried it and the default link all
come from the story rows. A link inside the brief's text must lead to an item the run saw, or
it is dropped with a warning the agent can act on. A brief that breaks the shape is refused
with a sentence that says how to fix it. When no usable brief arrives, Tin builds one from the
day's high stories (`fallback_world_brief`, `fallback_client_brief`), so the day still posts.
A fallback carries no note of its own: the renderers say that Tin wrote it (the brief's
source is "fallback").
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from tin_lite.intel_fetch.items import canon

WORLD_SCHEMA = "intel-world-brief/1"
CLIENT_SCHEMA = "intel-brief/1"
SCHEMAS = (WORLD_SCHEMA, CLIENT_SCHEMA)

WORLD_TAGS = (
    "ai",
    "tech",
    "devtools",
    "enterprise-software",
    "security",
    "outages",
    "business",
    "markets",
    "m-and-a",
    "funding",
    "earnings",
    "labor",
    "policy",
    "regulation",
    "legal",
    "elections",
    "geopolitics",
    "conflict",
    "disasters",
    "health",
    "healthcare-industry",
    "science",
    "space",
    "climate",
    "energy",
    "crypto",
    "consumer",
    "gaming",
    "entertainment",
    "sports",
    "culture",
    "media",
)
CLIENT_TAGS = WORLD_TAGS + (
    "competitor",
    "platform",
    "buyer-voice",
    "product-launch",
    "pricing",
    "partnership",
    "hiring",
    "event",
    "research",
)
TAGS = {"world": WORLD_TAGS, "client": CLIENT_TAGS}
# The world summary's sections, in order, and the tags that place a story in each. Tin's
# clients are tech and consumer companies: tech, business and entertainment lead, world
# politics comes last and holds at most MAX_WORLD_ITEMS lines.
WORLD_GROUPS = {
    "tech_ai": ("ai", "tech", "devtools", "enterprise-software", "security", "outages", "crypto"),
    "business": ("business", "markets", "m-and-a", "funding", "earnings", "labor", "energy"),
    "culture": ("consumer", "gaming", "entertainment", "sports", "culture", "media"),
    "science_health": ("science", "space", "health", "healthcare-industry"),
    "world": (
        "geopolitics",
        "conflict",
        "elections",
        "disasters",
        "policy",
        "regulation",
        "legal",
        "climate",
    ),
}
MAX_WORLD_ITEMS = 2
KINDS = ("competitor", "platform", "buyer", "regulation", "market", "world", "other")
MAX_TAGS = 12

LINK = re.compile(r"\[([^\]\n]{1,200})\]\(([^()\s]{1,2000})\)")
# Anything outside a checked [words](url) link that a reader's client could turn into a link:
# a scheme URL anywhere (even glued to a word or a bracket), or a domain with a path.
BARE_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s<>]*|\b[\w-]+(?:\.[\w-]+)+/[^\s<>]*")


class BriefError(ValueError):
    """A brief that breaks the schema, said as a fix the agent can make."""


class _Problems:
    """Every fix a brief needs, so the agent sends it again once rather than once per field
    (prod 2026-11-26: Tin's analyst was refused three times in a row, one field at a time)."""

    def __init__(self) -> None:
        self.found: list[str] = []

    def check(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except BriefError as exc:
            self.found.append(str(exc))
            return None

    def add(self, message: str) -> None:
        self.found.append(message)

    def raise_any(self) -> None:
        if len(self.found) == 1:
            raise BriefError(self.found[0])
        if self.found:
            raise BriefError(
                f"The brief needs {len(self.found)} fixes; make them all and send it again: "
                + " | ".join(self.found)
            )


def visible(text: str) -> str:
    """What a reader sees: a [words](url) link shows only its words."""
    return LINK.sub(lambda match: match.group(1), text)


class LinkIndex:
    """The canonical URLs a brief may link to: the run's items and earlier stories' items."""

    def __init__(self, urls: Iterable[str | None] = ()) -> None:
        self._canon: set[str] = set()
        for url in urls:
            self.add(url)

    def add(self, url: str | None) -> None:
        if url:
            self._canon.add(canon(url))

    def __contains__(self, url: str) -> bool:
        return canon(url) in self._canon

    def __len__(self) -> int:
        return len(self._canon)


def clean_tags(scope: str, tags: Iterable[object]) -> tuple[list[str], list[str]]:
    """The tags in the scope's taxonomy (at most 12, lowercase, deduped) and the ones dropped."""
    allowed = set(TAGS[scope])
    kept: list[str] = []
    dropped: list[str] = []
    for raw in tags:
        tag = str(raw).strip().lower()
        if not tag:
            continue
        if tag in allowed and tag not in kept and len(kept) < MAX_TAGS:
            kept.append(tag)
        elif tag not in kept:
            dropped.append(tag[:40])
    return kept, dropped


def check_links(text: str, links: LinkIndex, *, where: str) -> tuple[str, list[str]]:
    """Keep `[words](url)` links that lead to an item the run saw; others lose their URL."""
    warnings: list[str] = []

    def keep(match: re.Match) -> str:
        words, url = match.group(1), match.group(2)
        if not url.startswith("https://"):
            warnings.append(f"{where}: the link on '{words[:40]}' is not https, so Tin removed it.")
            return words
        if url not in links:
            warnings.append(
                f"{where}: the link on '{words[:40]}' isn't an item from today's data or an "
                "earlier story, so Tin removed it. Link only URLs that `intel read` shows."
            )
            return words
        return f"[{words}]({url})"

    text = LINK.sub(keep, text)
    # A URL outside [words](url) would post unchecked: Slack links bare URLs itself.
    parts: list[str] = []
    last = 0
    removed = False
    for match in [*LINK.finditer(text), None]:
        end = match.start() if match else len(text)
        plain, count = BARE_URL.subn("", text[last:end])
        removed = removed or bool(count)
        parts.append(plain)
        if match:
            parts.append(match.group(0))
            last = match.end()
    if removed:
        warnings.append(
            f"{where}: write links as [a few words](https://...); Tin removed the bare URL."
        )
        text = re.sub(r"[ \t]{2,}", " ", "".join(parts)).strip()
    return text, warnings


def _text(value: object, *, field: str, limit: int, required: bool = True) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        raise BriefError(f"`{field}` must be text" + (" and can't be empty." if required else "."))
    value = " ".join(value.split())
    # Limits count what a reader sees: a link's URL can run to 300 characters on its own.
    shown = len(visible(value))
    if shown > limit:
        raise BriefError(
            f"`{field}` is {shown} characters of visible text (link URLs not counted); keep it "
            f"to {limit} or fewer, so cut about {shown - limit}."
        )
    return value


def _story(value: object, stories: dict[str, dict] | None, *, where: str, required: bool) -> str:
    if value in (None, "") and not required:
        return ""
    if not isinstance(value, str):
        raise BriefError(f"{where}: `story` must be a story key from `intel stories`.")
    key = value.strip().removeprefix("s-")
    if stories is not None and key not in stories:
        raise BriefError(
            f"{where}: there is no story '{key}' today. Record it with `intel story put` first, "
            "or name an existing story's key."
        )
    return key


def _style(text: str, where: str) -> list[str]:
    return [f"{where}: Tin's briefs use no em dashes; rewrite it."] if "—" in text else []


# A client brief item that tells the client what to do ("Worth refreshing our pricing page",
# "We should answer the thread"). Staging 2026-11-25: Databasin's brief carried these although
# worth_doing was empty. A warning back to the analyst, never a refusal.
SUGGESTION = re.compile(
    r"\b(?:worth (?:doing|refreshing|updating|revisiting|adding|writing|publishing|keeping|"
    r"checking|considering|a (?:post|reply|page|look))|(?:we|you) (?:should|could|"
    r"ought to|might want to)|consider (?:adding|updating|refreshing|writing|"
    r"publishing|replying)|time to (?:refresh|update|write|publish|reply)|next step)\b",
    re.IGNORECASE,
)


def _suggestion(text: str, where: str) -> list[str]:
    if SUGGESTION.search(text) is None:
        return []
    return [
        f"{where} reads as a suggestion: a brief item says what happened and why it matters to "
        "the client, nothing to do. Move the suggestion to report.md section 5 and send the "
        "brief again."
    ]


# A client brief line about Tin's plumbing or the day's sources rather than the market. Staging
# 2026-11-27: "Holiday volume was light (282 items across 65 sources) and Tin's private X List
# was skipped because X is not connected on Tin's host". A warning, never a refusal.
PLUMBING = re.compile(
    r"\b(?:host project|(?:is ?n[o']t|not) connected|connection|operator|X List|"
    r"\d[\d,]* items across|sources? (?:failed|w(?:as|ere) (?:empty|skipped))|"
    r"holiday (?:volume|lull)|quiet (?:day|holiday))\b",
    re.IGNORECASE,
)


def _plumbing(text: str, where: str) -> list[str]:
    if PLUMBING.search(text) is None:
        return []
    return [
        f"{where} talks about Tin or the day's sources: founders read the brief, so leave out "
        "how Tin fetched, missing sources and item counts, and never guess why a day was thin. "
        "Gaps go in report.md Source notes, in plain words."
    ]


def validate(
    schema: str,
    value: object,
    *,
    links: LinkIndex,
    stories: dict[str, dict] | None = None,
) -> tuple[dict, list[str]]:
    """The brief as Tin keeps it, and warnings for the agent. Raises BriefError (one sentence
    the agent can act on) when the brief breaks the schema. `stories` maps today's story keys
    to their rows; when given, every `story` must name one of them."""
    if not isinstance(value, dict):
        raise BriefError(
            "The brief must be one JSON object; run `intel brief schema` for its shape."
        )
    declared = value.get("schema", schema)
    if declared != schema:
        raise BriefError(f"This run's brief uses schema {schema}, not {str(declared)[:40]}.")
    allowed = (
        {"schema", "headline", "groups", "note"}
        if schema == WORLD_SCHEMA
        else {"schema", "headline", "items", "worth_doing", "note"}
    )
    extra = sorted(set(value) - allowed)
    if extra:
        raise BriefError(
            f"The brief has fields Tin doesn't use: {', '.join(extra[:5])}. "
            "Run `intel brief schema` for its shape."
        )
    if schema == WORLD_SCHEMA:
        return _world(value, links=links, stories=stories)
    if schema == CLIENT_SCHEMA:
        return _client(value, links=links, stories=stories)
    raise BriefError(f"Unknown brief schema {schema!r}.")


def _world(value: dict, *, links: LinkIndex, stories) -> tuple[dict, list[str]]:
    warnings: list[str] = []
    problems = _Problems()
    headline = problems.check(_text, value.get("headline"), field="headline", limit=200) or ""
    groups = value.get("groups")
    if not isinstance(groups, list) or not groups:
        problems.add("`groups` must list the sections, each with its stories.")
        problems.raise_any()
    seen_groups: set[str] = set()
    seen_stories: set[str] = set()
    kept_groups = []
    total = 0
    for index, group in enumerate(groups, 1):
        where = f"group {index}"
        if not isinstance(group, dict) or set(group) - {"group", "items"}:
            problems.add(f'{where} must be {{"group": ..., "items": [...]}}.')
            continue
        name = group.get("group")
        if name not in WORLD_GROUPS:
            problems.add(f"{where}: `group` must be one of {', '.join(WORLD_GROUPS)}.")
            continue
        if name in seen_groups:
            problems.add(f"{where}: the {name} section appears twice; merge them.")
            continue
        seen_groups.add(name)
        items = group.get("items")
        if not isinstance(items, list) or not items:
            problems.add(f"{where} ({name}) has no items; leave out an empty section.")
            continue
        kept_items = []
        for number, item in enumerate(items, 1):
            at = f"{name} item {number}"
            if not isinstance(item, dict) or set(item) - {"story", "line"}:
                problems.add(f'{at} must be {{"story": "<key>", "line": "..."}}.')
                continue
            key = problems.check(_story, item.get("story"), stories, where=at, required=True)
            if key is not None and key in seen_stories:
                problems.add(f"{at}: story '{key}' is already in the brief.")
                continue
            if key is not None:
                seen_stories.add(key)
            line = problems.check(_text, item.get("line"), field=f"{at} line", limit=240)
            if key is None or line is None:
                continue
            line, found = check_links(line, links, where=at)
            warnings += found + _style(line, at)
            kept_items.append({"story": key, "line": line})
        if name == "world" and len(kept_items) > MAX_WORLD_ITEMS:
            dropped = [item["story"] for item in kept_items[MAX_WORLD_ITEMS:]]
            kept_items = kept_items[:MAX_WORLD_ITEMS]
            warnings.append(
                f"The world section holds at most {MAX_WORLD_ITEMS} stories; Tin dropped "
                + ", ".join(dropped)
                + ". Put tech, entertainment or business stories in their place."
            )
        total += len(kept_items)
        if kept_items:
            kept_groups.append({"group": name, "items": kept_items})
    if not problems.found and not 5 <= total <= 8:
        problems.add(
            f"The brief has {total} stories; pick the 5 to 8 that matter most today, at most "
            f"{MAX_WORLD_ITEMS} of them in the world section."
        )
    note = problems.check(_text, value.get("note"), field="note", limit=300, required=False)
    problems.raise_any()
    order = list(WORLD_GROUPS)
    kept_groups.sort(key=lambda group: order.index(group["group"]))
    warnings += _style(headline, "headline")
    brief = {"schema": WORLD_SCHEMA, "headline": headline, "groups": kept_groups}
    if note:
        brief["note"] = note
    return brief, warnings


MIN_CLIENT_ITEMS, MAX_CLIENT_ITEMS = 1, 5
# A client item's body is two or three short sentences, one fact each (Emre, 2026-12-01: the
# brief read long on a phone). 300 visible characters holds three sentences of about 15 words.
CLIENT_BODY_LIMIT = 300
SENTENCE_WORDS = 20
SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def _long_sentences(body: str, where: str) -> list[str]:
    """A warning, never a refusal, for each body sentence well past about 15 words."""
    long = [s for s in SENTENCE_END.split(visible(body)) if len(s.split()) > SENTENCE_WORDS]
    if not long:
        return []
    return [
        f"{where} body has {len(long)} sentence(s) over {SENTENCE_WORDS} words; split them so "
        "each sentence holds one fact in about 15 words."
    ]


def _client(value: dict, *, links: LinkIndex, stories) -> tuple[dict, list[str]]:
    warnings: list[str] = []
    problems = _Problems()
    headline = problems.check(_text, value.get("headline"), field="headline", limit=220) or ""
    items = value.get("items")
    if not isinstance(items, list) or not MIN_CLIENT_ITEMS <= len(items) <= MAX_CLIENT_ITEMS:
        # A thin day is one item; a fixed count pushed weak items into the brief.
        problems.add(
            f"`items` must hold the {MIN_CLIENT_ITEMS} to {MAX_CLIENT_ITEMS} developments that "
            "matter most today; on a thin day, fewer is right."
        )
        if not isinstance(items, list):
            problems.raise_any()
    kept = []
    for number, item in enumerate(items, 1):
        at = f"item {number}"
        if not isinstance(item, dict) or set(item) - {
            "lead",
            "body",
            "kind",
            "verify",
            "verify_note",
            "story",
        }:
            problems.add(f"{at} has fields Tin doesn't use; run `intel brief schema`.")
            continue
        lead = problems.check(_text, item.get("lead"), field=f"{at} lead", limit=120)
        body = problems.check(_text, item.get("body"), field=f"{at} body", limit=CLIENT_BODY_LIMIT)
        kind = item.get("kind", "other")
        if kind not in KINDS:
            problems.add(f"{at}: `kind` must be one of {', '.join(KINDS)}.")
        verify = item.get("verify", False)
        if not isinstance(verify, bool):
            problems.add(f"{at}: `verify` is true or false.")
        note = problems.check(
            _text, item.get("verify_note"), field=f"{at} verify_note", limit=160, required=False
        )
        story = problems.check(_story, item.get("story"), stories, where=at, required=False)
        if lead is None or body is None or problems.found:
            continue
        body, found = check_links(body, links, where=at)
        warnings += found + _style(lead + body, at) + _suggestion(f"{lead}. {body}", at)
        warnings += _plumbing(f"{lead}. {visible(body)}", at)
        warnings += _long_sentences(body, at)
        if verify and not note:
            warnings.append(f"{at}: say in `verify_note` what needs checking.")
        entry = {"lead": lead, "body": body, "kind": kind, "verify": verify}
        if note:
            entry["verify_note"] = note
        if story:
            entry["story"] = story
        kept.append(entry)
    note = problems.check(_text, value.get("note"), field="note", limit=300, required=False)
    problems.raise_any()
    if value.get("worth_doing") not in (None, []):
        # Suggestions live in report.md section 5; no brief renders them.
        warnings.append(
            "worth_doing: leave it empty; suggestions go in report.md section 5. Tin dropped "
            "them from the brief."
        )
    warnings += _style(headline, "headline") + _plumbing(headline, "headline")
    if note:
        warnings += _plumbing(note, "note")
    brief = {
        "schema": CLIENT_SCHEMA,
        "headline": headline,
        "items": kept,
        "worth_doing": [],
    }
    if note:
        brief["note"] = note
    return brief, warnings


# A story's links: what code owns, the brief can't claim.


def story_links(story: dict | None, links: dict[str, str] | None = None) -> list[tuple[str, str]]:
    """A story's items as (outlet, https URL), strongest first: the order the judge attached
    them. `links` swaps a Google News link for the publisher URL Tin unwrapped. The one rule
    the default link, a client brief's outlets and a world story's item in a client's day use."""
    found = []
    for entry in (story or {}).get("items") or []:
        url = (links or {}).get(entry.get("url"), entry.get("url"))
        if isinstance(url, str) and url.startswith("https://"):
            found.append(((entry.get("source") or "").strip(), url))
    return found


def default_link(story: dict | None, links: dict[str, str] | None = None) -> str | None:
    """A story's strongest item: the first one the judge attached that has an https URL."""
    found = story_links(story, links)
    return found[0][1] if found else None


def brief_links(schema: str, brief: dict | None, stories: dict[str, dict]) -> list[str]:
    """Every link a rendered brief shows, in order: the [words](url) links in its text and the
    links code adds from its stories (a world line's default link, a client item's outlets).
    Which of them to unwrap is gnews.resolve_many's call."""
    brief = brief or {}
    texts = [brief.get("headline") or "", brief.get("note") or ""]
    found: list[str] = []
    if schema == WORLD_SCHEMA:
        for group in brief.get("groups") or []:
            for entry in group.get("items") or []:
                texts.append(entry.get("line") or "")
                url = default_link(stories.get(entry.get("story") or ""))
                if url:
                    found.append(url)
    else:
        for entry in brief.get("items") or []:
            texts.append(entry.get("body") or "")
            found += [url for _name, url in story_links(stories.get(entry.get("story") or ""))]
    for text in texts:
        found += [match.group(2) for match in LINK.finditer(text)]
    return list(dict.fromkeys(found))


# Tin's own briefs, when the judge's is missing or unusable.

_RELEVANCE = {"high": 0, "medium": 1, "low": 2}


def _ranked(stories: Iterable[dict]) -> list[dict]:
    return sorted(
        stories,
        key=lambda s: (
            _RELEVANCE.get(s.get("relevance") or "", 3),
            -len(s.get("items") or []),
            s.get("key") or "",
        ),
    )


def _first_sentence(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    match = re.match(r"(.+?[.!?])(\s|$)", text)
    sentence = match.group(1) if match else text
    return sentence if len(sentence) <= limit else sentence[: limit - 1].rstrip() + "…"


def group_of(tags: Iterable[str]) -> str | None:
    tags = list(tags or [])
    for tag in tags:
        for name, members in WORLD_GROUPS.items():
            if tag in members:
                return name
    return None


def fallback_world_brief(stories: list[dict], *, headline_hint: str | None = None) -> dict | None:
    """Up to 8 of the day's stories, high ones first, in their sections. None with no stories."""
    chosen: dict[str, list[dict]] = {name: [] for name in WORLD_GROUPS}
    count = 0
    for story in _ranked(s for s in stories if s.get("relevance") in {"high", "medium"}):
        name = group_of(story.get("tags") or []) or "world"
        if count >= 8:
            break
        if name == "world" and len(chosen["world"]) >= MAX_WORLD_ITEMS:
            continue
        # The renderers put the story's title before its line, so the line is the summary's.
        line = _first_sentence(story.get("summary") or "", 240)
        chosen[name].append({"story": story["key"], "line": line})
        count += 1
    if not count:
        return None
    lead = headline_hint or _ranked(stories)[0]["title"]
    return {
        "schema": WORLD_SCHEMA,
        "headline": lead[:200],
        "groups": [{"group": name, "items": items} for name, items in chosen.items() if items],
    }


_KIND_TAGS = (
    ("competitor", "competitor"),
    ("platform", "platform"),
    ("buyer-voice", "buyer"),
    ("regulation", "regulation"),
    ("policy", "regulation"),
    ("markets", "market"),
    ("funding", "market"),
    ("m-and-a", "market"),
)


def fallback_client_brief(stories: list[dict], *, headline_hint: str | None = None) -> dict | None:
    """Up to 5 of the day's high and medium stories. None with no stories."""
    picked = _ranked(s for s in stories if s.get("relevance") in {"high", "medium"})[:5]
    if not picked:
        return None
    items = []
    for story in picked:
        tags = set(story.get("tags") or [])
        kind = next((kind for tag, kind in _KIND_TAGS if tag in tags), "other")
        items.append(
            {
                "lead": story["title"][:120],
                "body": _first_sentence(story.get("summary") or "", CLIENT_BODY_LIMIT),
                "kind": kind,
                "verify": False,
                "story": story["key"],
            }
        )
    return {
        "schema": CLIENT_SCHEMA,
        "headline": (headline_hint or picked[0]["title"])[:220],
        "items": items,
        "worth_doing": [],
    }


def schema_text(schema: str) -> str:
    """What `intel brief schema` prints: the shape, the limits and one full example."""
    if schema == WORLD_SCHEMA:
        return WORLD_SCHEMA_TEXT
    return CLIENT_SCHEMA_TEXT


WORLD_SCHEMA_TEXT = """intel-world-brief/1: the world summary Tin posts in Slack.

{"schema": "intel-world-brief/1",
 "headline": "<the day in one line, at most 200 characters>",
 "groups": [{"group": "tech_ai|business|culture|science_health|world",
             "items": [{"story": "<story key>", "line": "<at most 240 visible characters>"}]}],
 "note": "<optional, at most 300 characters>"}

5 to 8 stories in total, each once, most important first within a section, at most 2 in
world (Tin drops the rest). Sections show in the order above: tech and AI, business,
entertainment and culture (gaming, internet culture, consumer launches), science and health,
world.
Leave out empty sections. Limits count visible text, not link URLs. A line may link a few
words to an item URL:
[a few words](https://...). Only links to items in today's data (or earlier stories) are
kept. Tin adds each story's outlets, marks sensitive stories from the story itself and renders
the Slack message; send plain text, no Slack markup, no em dashes.

Example:
{"schema": "intel-world-brief/1",
 "headline": "Chip stocks slide on export curbs as OpenAI shows its first device",
 "groups": [
  {"group": "tech_ai", "items": [
    {"story": "us-chip-export-curbs",
     "line": "New US rules cover more Nvidia parts; Nvidia fell 4% before the open."},
    {"story": "openai-device-launch",
     "line": "OpenAI shows its first device, a screenless assistant shipping in March."}]},
  {"group": "business", "items": [
    {"story": "fed-minutes",
     "line": "Minutes show most members expect one more cut this year."}]},
  {"group": "culture", "items": [
    {"story": "gta-vi-launch-week",
     "line": "39 million players in four days, [Polygon reports](https://www.polygon.com/...)."}]},
  {"group": "world", "items": [
    {"story": "gaza-ceasefire-talks",
     "line": "Talks resume in Cairo, [Reuters reports](https://www.reuters.com/world/...)."}]}]}
"""

CLIENT_SCHEMA_TEXT = """intel-brief/1: the client's executive brief Tin posts in Slack.

{"schema": "intel-brief/1",
 "headline": "<the day in one line, at most 220 characters>",
 "items": [{"lead": "<at most 120>", "body": "<at most 300 visible characters, may link [a few words](https://...)>",
            "kind": "competitor|platform|buyer|regulation|market|world|other",
            "verify": false,
            "story": "<story key>"}],
 "worth_doing": [],
 "note": "<optional, at most 300 characters>"}

1 to 5 items: only developments where today adds a fact, so a thin day has fewer. Each says
what happened and one concrete consequence for the client: no suggestions, no to-dos, no
"worth doing". A body is two or three short sentences, one fact each, about 15 words or fewer
per sentence; Tin warns about a sentence over 20 words. Leave worth_doing empty: suggestions
go in report.md section 5, and Tin drops any sent here and warns about an item that reads as
one. Only links to items in
today's data (or earlier stories) are kept. No meta comments: keep verify false, send no
verify_note, and attribute a single-source item in plain words ("one post on X says") or
leave it out. Nothing about Tin or the day's sources (missing sources, item counts, quiet days)
in the headline, items or note: those go in report.md Source notes. Character limits count
what a reader sees, so a link's URL doesn't count. Tin adds each story's outlets and renders
the Slack message; send plain text, no Slack markup, no em dashes. Tin lists every problem
with a brief at once.
"""
