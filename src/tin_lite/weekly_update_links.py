"""What the weekly update may link to: the pack's links.json, and the writer's picks from it.

The update posts in a client's Slack, often with nobody reading it first, so an address is never
the writer's to type. Code lists the week's own addresses while it reads the pack: the client's
pages, their posts, results the team published, and the people who did something that week. The
writer picks one for the words of a line; Tin keeps it only when it is on the list, and posts
the list's own address.

What comes from where only the team can read (the Work board and the log) has to be on the
client's site or a site anyone can open (PUBLIC), so an internal document never reaches a
client. A link the team already posted in the client's own channel may be any page that needs
no key in its address; one anybody else posted there counts only on the client's own site.
"""

from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

from tin_lite.redaction import redact_token_shapes

NAME = "links.json"
MAX_PAGES = 600
MAX_PEOPLE = 200
# Links one line may carry, and the longest words one may sit on.
PER_LINE = 2
WORDS_LIMIT = 80
URL_LIMIT = 500

# Sites whose pages anyone can open: where a result the team published is found.
PUBLIC = frozenset(
    {
        "alternativeto.net",
        "bsky.app",
        "capterra.com",
        "crunchbase.com",
        "dev.to",
        "g2.com",
        "getapp.com",
        "hackernoon.com",
        "indiehackers.com",
        "linkedin.com",
        "medium.com",
        "news.ycombinator.com",
        "open.spotify.com",
        "podcasts.apple.com",
        "producthunt.com",
        "quora.com",
        "reddit.com",
        "saashub.com",
        "softwareadvice.com",
        "sourceforge.net",
        "substack.com",
        "trustpilot.com",
        "trustradius.com",
        "twitter.com",
        "x.com",
        "youtu.be",
        "youtube.com",
    }
)
# The one part of a query each of these needs to name a page. Any other query (a preview, a
# friend link, a session) leaves the page out.
PAGE_QUERY = {"news.ycombinator.com": "id", "youtube.com": "v"}
# Names its public pages by an id that looks like a key.
ID_PATHS = frozenset({"open.spotify.com"})
# Never linked, wherever the address came from: chat, calls and calendars, and tools that open
# only for whoever is signed in.
PRIVATE = frozenset(
    {
        "ads.google.com",
        "analytics.google.com",
        "calendar.google.com",
        "chatgpt.com",
        "circleback.ai",
        "claude.ai",
        "github.com",
        "mail.google.com",
        "meet.google.com",
        "posthog.com",
        "search.google.com",
        "slack.com",
        "teams.microsoft.com",
        "app.tin.computer",
        "staging.tin.computer",
        "vercel.app",
        "vercel.com",
        "zoom.us",
    }
)
# On LinkedIn, posts, articles and companies: never a person's profile, since the update names
# companies and not people, nor a page of somebody's own account.
LINKEDIN_PAGES = re.compile(r"/(?:posts|pulse|company|feed/update)/[^/]+", re.I)
TRACKING = re.compile(r"^(?:utm_\w+|gclid|fbclid|msclkid|mc_[ce]id|trk|trackingid|rcm|si)$", re.I)
SAFE_HOST = re.compile(r"(?=.{4,200}\Z)(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]+")
# Nothing that could end a Markdown or Slack link early, or read as bold inside one.
SAFE_REST = re.compile(r"[A-Za-z0-9._~!$&',;=:@%/?+-]*")
# What joins the words of an address, or the pieces of a key.
JOINS = re.compile(r"[-_.~=+:,;@ ]+")
KEY_LENGTH = 16
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
FOUND = re.compile(r"https://[^\s<>|()\[\]\"'`*]+")
TRAILING = ".,;:!?"
MARKDOWN = re.compile(r"!?\[([^\]\n]*)\]\([^)\n]*\)")


def _within(host: str, sites: frozenset[str]) -> bool:
    return any(host == site or host.endswith("." + site) for site in sites)


def host_of(value: Any) -> str | None:
    """The host of an address or a bare domain, lower case."""
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    try:
        host = (urlsplit(value if "://" in value else f"https://{value}").hostname or "").lower()
    except ValueError:
        return None
    return host if SAFE_HOST.fullmatch(host) else None


def same_site(a: str | None, b: str | None) -> bool:
    return bool(a and b) and a.removeprefix("www.") == b.removeprefix("www.")


def clean(value: Any) -> str | None:
    """An address fit to post: https, no sign-in, port, fragment or tracking, and nothing that
    breaks a link's markup. None when it can't be one."""
    if not isinstance(value, str):
        return None
    try:
        parts = urlsplit(value.strip())
        port = parts.port
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if (
        parts.scheme != "https"
        or not SAFE_HOST.fullmatch(host)
        or parts.username is not None
        or parts.password is not None
        or port not in {None, 443}
    ):
        return None
    query = urlencode(
        [
            (name, text)
            for name, text in parse_qsl(parts.query, keep_blank_values=True)
            if not TRACKING.match(name)
        ]
    )
    rest = (parts.path or "/") + (f"?{query}" if query else "")
    url = f"https://{host}{rest}"
    return url if SAFE_REST.fullmatch(rest) and len(url) <= URL_LIMIT else None


def key(url: str) -> str:
    """What makes two addresses the same page: not `www.`, nor a slash at the end."""
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    host = (parts.hostname or "").removeprefix("www.")
    return f"{host}{path}" + (f"?{parts.query}" if parts.query else "")


def _odd(piece: str) -> bool:
    """Not a word or a number: letters with digits, or capitals inside it (`a1b2`, `hIjK`)."""
    digits = any(c.isdigit() for c in piece) and any(c.isalpha() for c in piece)
    return digits or (piece != piece.upper() and piece[1:] != piece[1:].lower())


def _key(part: str) -> bool:
    """A key or an id rather than a page's name: `best-tools-2026` is words and numbers, a key
    is mostly odd pieces, however it is joined."""
    if UUID.fullmatch(part.lower()) or redact_token_shapes(part)[0] != part:
        return True
    return sum(len(piece) for piece in JOINS.split(part) if piece and _odd(piece)) >= KEY_LENGTH


def _keyed(path: str) -> bool:
    """Whether a part of the path is a key or an id: an invite, a session, somebody's record."""
    return any(_key(part) for part in unquote(path).split("/"))


def on_site(value: Any, site: str | None) -> str | None:
    """A page of the client's own site, else None. One with a query or a key in its path is a
    search, a session or somebody's own page, never one to point a channel at."""
    url = clean(value)
    if url is None or not same_site(host_of(url), site):
        return None
    parts = urlsplit(url)
    return None if parts.query or _keyed(parts.path) else url


def public(value: Any, site: str | None) -> str | None:
    """A page on the client's site or on a site anyone can open (PUBLIC)."""
    if url := on_site(value, site):
        return url
    url = clean(value)
    host = host_of(url)
    if url is None or host is None or not _within(host, PUBLIC):
        return None
    parts = urlsplit(url)
    names = [name for name, _ in parse_qsl(parts.query, keep_blank_values=True)]
    if names and names != [PAGE_QUERY.get(host.removeprefix("www."))]:
        return None
    if _within(host, frozenset({"linkedin.com"})):
        return url if LINKEDIN_PAGES.match(parts.path) else None
    if parts.path == "/" or (host not in ID_PATHS and _keyed(parts.path)):
        return None
    return url


def shared(value: Any, site: str | None) -> str | None:
    """A page the client was already sent: anything public, or any other page whose address
    holds no key and isn't a tool only its members open."""
    if url := public(value, site):
        return url
    url = clean(value)
    host = host_of(url)
    if url is None or host is None or _within(host, PRIVATE | PUBLIC) or same_site(host, site):
        return None
    parts = urlsplit(url)
    return None if parts.query or parts.path == "/" or _keyed(parts.path) else url


def in_text(text: Any) -> list[str]:
    """The https addresses in a message or a log line. One the pack's masking cut short, at its
    "[redacted]", is left out whole."""
    text = html.unescape(text) if isinstance(text, str) else ""
    return [
        match.group(0).rstrip(TRAILING)
        for match in FOUND.finditer(text)
        if text[match.end() : match.end() + 1] != "["
    ]


class Pages:
    """The pages the update may link to, each once, with what Tin knows about it."""

    def __init__(self) -> None:
        self._found: dict[str, dict[str, str]] = {}

    def add(self, url: str | None, what: str) -> None:
        if url is None:
            return
        # The first to name a page keeps it, so callers go from the surest to the least sure.
        self._found.setdefault(key(url), {"url": url, "what": " ".join(what.split())[:160]})

    def listed(self) -> list[dict[str, str]]:
        return list(self._found.values())[:MAX_PAGES]


def allowed(document: Any, people_url: str) -> dict[str, str]:
    """links.json as what a writer may name (a page's address or a person's id) to the address
    Tin posts. `people_url` has `{person}` for the person's id in Leads."""
    found: dict[str, str] = {}
    document = document if isinstance(document, dict) else {}
    pages, people = document.get("pages"), document.get("people")
    for page in pages if isinstance(pages, list) else []:
        # Read again as strictly as it was written: the file could be edited in between.
        url = clean(page.get("url")) if isinstance(page, dict) else None
        if url:
            found.setdefault(key(url), url)
    for person in people if isinstance(people, list) else []:
        who = person.get("person") if isinstance(person, dict) else None
        if people_url and isinstance(who, str) and UUID.fullmatch(who):
            found[who] = people_url.format(person=who)
    return found


def _place(words: str, text: str) -> tuple[int, int] | None:
    """Where the words first stand in the text as whole words."""
    match = re.search(rf"(?<!\w){re.escape(words)}(?!\w)", text)
    return match.span() if match else None


def _overlap(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def choose(
    text: str, bold: str | None, given: Any, known: dict[str, str]
) -> tuple[list[dict[str, str]], list[str]]:
    """The links a line keeps, and why each other one was dropped. Dropping one never costs the
    line its words."""
    kept: list[dict[str, str]] = []
    dropped: list[str] = []
    spans: list[tuple[int, int]] = []
    strong = (text.find(bold), text.find(bold) + len(bold)) if bold and bold in text else None
    for entry in given if isinstance(given, list) else []:
        words = entry.get("words") if isinstance(entry, dict) else None
        to = entry.get("to") if isinstance(entry, dict) else None
        if not isinstance(words, str) or not isinstance(to, str) or not words.strip():
            dropped.append("a link without its words or its address")
            continue
        words, to = " ".join(words.split()), to.strip()
        shown = f"“{words[:60]}”"
        address = clean(to)
        url = known.get(to) or (known.get(key(address)) if address else None)
        span = _place(words, text)
        if url is None:
            dropped.append(f"{shown}: not one of the week's addresses ({to[:120]})")
        elif span is None or len(words) > WORDS_LIMIT or "[" in words or "]" in words:
            dropped.append(f"{shown}: not words of its line that a link can sit on")
        elif any(link["url"] == url for link in kept):
            dropped.append(f"{shown}: the line links there already")
        elif any(_overlap(span, other) for other in spans):
            dropped.append(f"{shown}: over another link")
        elif (
            strong
            and _overlap(span, strong)
            and not (strong[0] <= span[0] and span[1] <= strong[1])
        ):
            dropped.append(f"{shown}: partly in the bold words")
        elif len(kept) == PER_LINE:
            dropped.append(f"{shown}: more than {PER_LINE} in one line")
        else:
            kept.append({"words": words, "url": url})
            spans.append(span)
    return kept, dropped


def unlinked(text: str) -> str:
    """The writer's words with any Markdown link they typed reduced to its words, so only a
    checked link is ever one."""
    return MARKDOWN.sub(lambda match: match.group(1), text).replace("](", "] (")


def marked(item: dict[str, Any]) -> str:
    """A line in update.md's Markdown: its bold words and its links."""
    text = item["text"]
    # (where, order there, mark): marks that close come before marks that open, and a link in
    # the bold words stays inside them.
    marks: list[tuple[int, int, str]] = []
    if (bold := item.get("bold")) and bold in text:
        start = text.find(bold)
        marks += [(start, 2, "**"), (start + len(bold), 1, "**")]
    for link in item.get("links") or []:
        if span := _place(link["words"], text):
            marks += [(span[0], 3, "["), (span[1], 0, f"]({link['url']})")]
    out, last = [], 0
    for at, _order, mark in sorted(marks):
        out += [text[last:at], mark]
        last = at
    return "".join(out) + text[last:]
