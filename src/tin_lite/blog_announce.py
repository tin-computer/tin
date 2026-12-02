"""The Slack note that says today's blog post is drafted.

After `content.blog_post` opens its pull request, Tin posts once in the client's channel, the
one its daily brief goes to (`intel_projects`, set by an operator): the post's title, its
introduction, the screenshots the agent took of the finished page, a button to the pull
request and, when the site's host built one, a button to the preview.

Slack shows an image only from a public address, and Tin's Slack app has no file upload. So
each screenshot is kept in Postgres and served at an address nobody can guess
(`/api/procedure-screenshots/<token>.png`, blog_announce_api.py). A screenshot shows a page
that is about to be public, and nothing else is ever served there.

Nothing here fails a run: no channel, no screenshots, no preview or a refused post all leave
the pull request as the result.
"""

from __future__ import annotations

import base64
import re
import secrets
from typing import Any
from uuid import UUID

from tin_lite import intel_slack

# Runaway guards, far above the handful of screenshots a post needs.
MAX_SCREENSHOTS = 12
MAX_SCREENSHOT_BYTES = 5_000_000
KEEP_DAYS = 60
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,48}\.png")
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
# Deploy previews a site's host links from the pull request (a status or a bot's comment).
PREVIEW_URL = re.compile(
    r"https://[a-z0-9][a-z0-9.-]{0,200}\."
    r"(?:vercel\.app|netlify\.app|pages\.dev|onrender\.com|amplifyapp\.com|azurestaticapps\.net)"
    r"(?:/[^\s)\]\"'<>|]*)?"
)
PREVIEW_SKIP = ("vercel.com/", "app.netlify.com/")
TITLE_LIMIT = 150
# The note shows two screenshots: the top of the page and the one part worth seeing. The
# agent still looks at the page on a phone; those shots are for its own checking.
NOTE_SCREENSHOTS = 2
PHONE_SHOT = re.compile(r"phone|mobile|390")
# How long the note waits for the site's host to post a preview link: about four minutes.
PREVIEW_TRIES = 8
PREVIEW_WAIT_SECONDS = 30


def screenshots(manifest: dict[str, Any]) -> list[tuple[str, bytes]]:
    """The usable screenshots in a run's result: PNGs with plain names, under the size guard.
    Anything else is left out, never refused."""
    kept: list[tuple[str, bytes]] = []
    for item in manifest.get("screenshots") or []:
        if not isinstance(item, dict) or len(kept) == MAX_SCREENSHOTS:
            continue
        name, content = item.get("name"), item.get("content")
        if not isinstance(name, str) or not NAME.fullmatch(name) or not isinstance(content, str):
            continue
        try:
            raw = base64.b64decode(content, validate=True)
        except ValueError:
            continue
        if raw.startswith(PNG_MAGIC) and len(raw) <= MAX_SCREENSHOT_BYTES:
            kept.append((name, raw))
    return kept


async def keep(pool, *, run_id: UUID, project_id: UUID, shots: list[tuple[str, bytes]]) -> list:
    """Store a run's screenshots once and return [(name, token)], in order."""
    await pool.execute(
        "DELETE FROM procedure_screenshots WHERE created_at < now() - make_interval(days => $1)",
        KEEP_DAYS,
    )
    saved = []
    for position, (name, raw) in enumerate(shots):
        token = await pool.fetchval(
            """INSERT INTO procedure_screenshots (token, run_id, project_id, position, name, png)
               VALUES ($1, $2, $3, $4, $5, $6)
               ON CONFLICT (run_id, name) DO UPDATE SET name = EXCLUDED.name
               RETURNING token""",
            secrets.token_urlsafe(32),
            run_id,
            project_id,
            position,
            name,
            raw,
        )
        saved.append((name, token))
    return saved


async def read(pool, token: str) -> bytes | None:
    if not TOKEN.fullmatch(token or ""):
        return None
    return await pool.fetchval("SELECT png FROM procedure_screenshots WHERE token = $1", token)


def preview_url(texts: list[str]) -> str | None:
    """The first deploy-preview address in what the site's host said on the pull request.
    `texts` must come from the host's own bot (integrations.github_pull_request_comments),
    never from a person's comment or the agent."""
    for text in texts:
        for match in PREVIEW_URL.finditer(text or ""):
            url = match.group(0).rstrip(".,")
            if not any(skip in url for skip in PREVIEW_SKIP):
                return url
    return None


WHY_LIMIT = 700
_LABEL = re.compile(r"^(?:\*\*|__)?why[^:\n]{0,40}:(?:\*\*|__)?\s*", re.IGNORECASE)


def why(notes: Any) -> str:
    """Why the agent chose this subject: the first paragraph of its notes on the run, which
    the skill asks it to open with. Headings and a leading "Why this subject:" are dropped."""
    if not isinstance(notes, str):
        return ""
    for paragraph in re.split(r"\n\s*\n", notes.strip()):
        lines = [line.strip() for line in paragraph.splitlines() if line.strip()]
        lines = [line for line in lines if not line.startswith("#")]
        text = " ".join(lines)
        text = _LABEL.sub("", text).replace("**", "").replace("`", "").strip()
        if text:
            return intel_slack.cut(text, WHY_LIMIT)
    return ""


SHARE_LIMIT = 3
SHARE_ITEM_LIMIT = 320
_SHARE_HEADING = re.compile(
    r"^(?:#{1,6}\s*)?(?:\*\*|__)?where to share(?: it)?:?(?:\*\*|__)?:?\s*$", re.IGNORECASE
)
_ITEM = re.compile(r"^(?:[-*•]|\d+[.)])\s+(.*)$")
_MD_LINK = re.compile(r"\[([^\]\n]{1,200})\]\((https://[^\s)<>|]{1,500})\)")
_BARE_URL = re.compile(r"https://[^\s)<>|\]]{1,500}")


def share_places(notes: Any) -> list[str]:
    """Where the agent suggests posting the link: the list under the "Where to share" heading
    of its notes, at most three, as Slack text. A place's first https link stays a link,
    labelled with its own address so the agent's words can't disguise where it goes;
    everything else is shown as written."""
    if not isinstance(notes, str):
        return []
    items: list[str] = []
    found = False
    for line in notes.splitlines():
        text = line.strip()
        if not found:
            found = bool(_SHARE_HEADING.match(text))
            continue
        if text.startswith("#"):
            break
        item = _ITEM.match(text)
        if item:
            items.append(item.group(1))
        elif text and items and line[:1] in (" ", "\t"):
            items[-1] += " " + text
        elif text and items:
            break
    return [_share_line(item) for item in items[:SHARE_LIMIT] if item.strip()]


def _shown(url: str) -> str:
    """The address as a reader sees it: host and path, so a link can't pose as another."""
    return intel_slack.cut(url.removeprefix("https://").removeprefix("www."), 70)


def _share_line(item: str) -> str:
    item = " ".join(item.replace("**", "").replace("`", "").split())
    found = _MD_LINK.search(item)
    if found:
        url, end = found.group(2), found.end()
        # The agent's words for the place, as written, then the real address as the link.
        name = found.group(1) + " "
    else:
        found = _BARE_URL.search(item)
        if not found:
            return intel_slack.plain(intel_slack.cut(item, SHARE_ITEM_LIMIT))
        # Punctuation after a bare address belongs to the sentence, not the address.
        url = found.group(0).rstrip(".,;:")
        end, name = found.start() + len(url), ""
    # Each run of the agent's words is escaped in one piece, so no address can be stitched
    # together across two pieces; the link's own markup separates them.
    lead = intel_slack.plain(intel_slack.cut(item[: found.start()], 80) + name)
    after = intel_slack.plain(intel_slack.cut(item[end:], SHARE_ITEM_LIMIT))
    # Only the address Tin links is a link, labelled with itself; the rest is shown as written.
    link = intel_slack.link(url, _shown(url))
    return lead + (f"({link})" if name else link) + after


def _caption(name: str) -> str:
    words = name.removesuffix(".png").replace("-", " ").strip()
    return (words[:1].upper() + words[1:]) or "The page"


def message(
    *,
    client_name: str,
    title: str,
    intro: str,
    why: str = "",
    share: list[str] | None = None,
    pull_request_url: str,
    preview: str | None,
    images: list[tuple[str, str]],
    merge: dict[str, Any] | None = None,
) -> dict:
    """The Slack message: "Blog published: <title>", the introduction in italics, why this
    subject, where to share it (lines from `share_places`), two screenshots, the buttons.
    `merge` is the outcome when the project asked Tin to merge the post (blog_publish); a post
    left as an open pull request is headed as ready for review, not published."""
    title = " ".join(title.split())
    published = bool(merge and merge.get("status") == "merged")
    lead = "Blog published: " if published else "Blog ready for review: "
    blocks: list[dict] = [intel_slack.header(intel_slack.cut(lead + title, TITLE_LIMIT))]
    intro = " ".join((intro or "").split())
    if intro:
        # The agent's words, shown as written: nothing in them becomes a link. Underscores
        # would end the italics early, so they are shown as spaces.
        shown = intel_slack.cut(intro.replace("_", " "), intel_slack.SECTION_LIMIT - 2)
        blocks.append(intel_slack.section(f"_{intel_slack.plain(shown)}_"))
    reason = " ".join((why or "").split())
    if reason:
        blocks.append(intel_slack.section("*Why this subject:* " + intel_slack.plain(reason)))
    if share:
        places = "\n".join(f"• {line}" for line in share[:SHARE_LIMIT])
        blocks.append(intel_slack.section("*Where to share it:*\n" + places))
    shown_images = [item for item in images if not PHONE_SHOT.search(item[0])]
    for name, url in shown_images[:NOTE_SCREENSHOTS]:
        caption = _caption(name)
        blocks.append(
            {
                "type": "image",
                "image_url": url,
                "alt_text": caption,
                "title": {"type": "plain_text", "text": caption},
            }
        )
    buttons = [intel_slack.button("Open pull request", pull_request_url, "blog_pr", primary=True)]
    if preview:
        buttons.append(intel_slack.button("Open preview", preview, "blog_preview"))
    blocks.append({"type": "actions", "elements": buttons})
    status = "drafted by Tin"
    if published:
        status = "merged by Tin; it goes live with your site's next deploy"
    elif merge:
        # Tin's own sentence for why the pull request is still open.
        reason = intel_slack.plain(" ".join(str(merge.get("reason") or "").split()))
        blocks.append(intel_slack.section(f"*Not merged.* {reason}"))
    blocks.append(intel_slack.context(f"Today's blog post for {client_name}, {status}"))
    text = intel_slack.cut(f"Today's blog post for {client_name}: {title}", intel_slack.TEXT_LIMIT)
    return {"text": intel_slack.plain(text), "blocks": blocks[: intel_slack.MAX_BLOCKS]}
