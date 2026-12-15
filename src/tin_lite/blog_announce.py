"""The Slack note that says today's blog post is drafted.

After `content.blog_post` opens its pull request, Tin posts once in the client's channel, the
one its daily brief goes to (`intel_projects`, set by an operator): the post's title, a
two-sentence summary, a screenshot of the top of the page, a button to the pull request and,
when the site's host built one, a button to the preview. Then one line on the pitches Tin will
send, the places the client's founder posts from their own account, and the LinkedIn draft with
its image when the run wrote one. Nothing posts the draft; the client's team decides.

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
from tin_lite.blog_share import _code, _quoted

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
# The note shows one screenshot, the top of the page. The agent still looks at the page on a
# phone; those shots are for its own checking. The LinkedIn image is shown with its draft.
NOTE_SCREENSHOTS = 1
PHONE_SHOT = re.compile(r"phone|mobile|390")
CARD = "linkedin-card.png"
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


DRAFT_LIMIT = 2500
_DRAFT = re.compile(r"^##[ \t]+LinkedIn draft[ \t]*$(.*?)(?=^##?[ \t]|\Z)", re.M | re.S | re.I)
_IMAGE_FIELD = re.compile(r"^[ \t]*[`*_]*image_(?:headline|highlight)\b", re.I)


def linkedin_draft(notes: Any) -> str:
    """The LinkedIn draft from the agent's notes, without its image fields, or "" when the run
    wrote none (the subject failed the LinkedIn test)."""
    found = _DRAFT.search(notes) if isinstance(notes, str) else None
    if not found:
        return ""
    lines = [line.rstrip() for line in found.group(1).strip().splitlines()]
    lines = [line for line in lines if not _IMAGE_FIELD.match(line) and line.strip() != "```"]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return intel_slack.cut(text, DRAFT_LIMIT)


_FOR = re.compile(r"\bfor\s+(.{2,60}?)\s*:", re.I)


def _outlet(item: dict) -> str:
    """Who an email pitches: the newsletter its subject names ("Post for <name>: ..."), else
    the host of the page that shows the address."""
    named = _FOR.search(str(item.get("subject") or ""))
    if named:
        return " ".join(named.group(1).split())
    host = str(item.get("found_on") or "").removeprefix("https://").split("/")[0]
    return host.removeprefix("www.")


def _listed(names: list[str]) -> str:
    names = list(dict.fromkeys(name for name in names if name))
    if len(names) < 2:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def pitch_line(plan: dict[str, list[dict]] | None, *, published: bool) -> str:
    """One line on the editors Tin will email, from the agent's share block. The note goes out
    when the pull request opens, so nothing has been sent yet."""
    emails = (plan or {}).get("emails") or []
    if not emails:
        return ""
    when = "once the post is live" if published else "once the post is merged and live"
    return f"Tin pitches it to {_listed([_outlet(item) for item in emails])} {when}."


def _caption(name: str) -> str:
    words = name.removesuffix(".png").replace("-", " ").strip()
    return (words[:1].upper() + words[1:]) or "The page"


def message(
    *,
    client_name: str,
    title: str,
    summary: str,
    pull_request_url: str,
    preview: str | None,
    images: list[tuple[str, str]],
    merge: dict[str, Any] | None = None,
    plan: dict[str, list[dict]] | None = None,
    linkedin: str = "",
) -> dict:
    """The Slack message: "Blog published: <title>", the summary, the top of the page, the
    buttons, the pitches Tin will send, the founder's own places, and the LinkedIn draft with
    its image. The full pitches go to Tin's own channel instead (blog_share).
    `merge` is the outcome when the project asked Tin to merge the post (blog_publish); a post
    left as an open pull request is headed as ready for review, not published."""
    title = " ".join(title.split())
    published = bool(merge and merge.get("status") == "merged")
    lead = "Blog published: " if published else "Blog ready for review: "
    blocks: list[dict] = [intel_slack.header(intel_slack.cut(lead + title, TITLE_LIMIT))]
    summary = " ".join((summary or "").split())
    if summary and summary != title:
        # The agent's words, shown as written: nothing in them becomes a link.
        shown = intel_slack.cut(summary, intel_slack.SECTION_LIMIT)
        blocks.append(intel_slack.section(intel_slack.plain(shown)))
    page = [item for item in images if item[0] != CARD and not PHONE_SHOT.search(item[0])]
    for name, url in page[:NOTE_SCREENSHOTS]:
        blocks.append(_image(name, url))
    buttons = [intel_slack.button("Open pull request", pull_request_url, "blog_pr", primary=True)]
    if preview:
        buttons.append(intel_slack.button("Open preview", preview, "blog_preview"))
    blocks.append({"type": "actions", "elements": buttons})
    if not published and merge:
        # Tin's own sentence for why the pull request is still open.
        reason = intel_slack.plain(" ".join(str(merge.get("reason") or "").split()))
        blocks.append(intel_slack.section(f"*Not merged.* {reason}"))
    pitched = pitch_line(plan, published=published)
    if pitched:
        blocks.append(intel_slack.section(intel_slack.plain(pitched)))
    for item in (plan or {}).get("manual") or []:
        if item.get("founder"):
            # The agent's address, shown whole and never linked: the client's channel gets
            # no link whose words could pose as another site.
            text = f"*For the founder:* post on {_code(item['where'])}"
            if item.get("text"):
                text += "\n" + _quoted(item["text"])
            blocks.append(intel_slack.section(intel_slack.cut(text, intel_slack.SECTION_LIMIT)))
    if linkedin:
        draft = f"*LinkedIn draft*, for your team to post if you want it:\n{_quoted(linkedin)}"
        blocks.append(intel_slack.section(intel_slack.cut(draft, intel_slack.SECTION_LIMIT)))
        for name, url in images:
            if name == CARD:
                blocks.append(_image(name, url, "The LinkedIn image"))
    status = "drafted by Tin"
    if published:
        status = "merged by Tin; it goes live with your site's next deploy"
    blocks.append(intel_slack.context(f"Today's blog post for {client_name}, {status}"))
    text = intel_slack.cut(f"Today's blog post for {client_name}: {title}", intel_slack.TEXT_LIMIT)
    return {"text": intel_slack.plain(text), "blocks": blocks[: intel_slack.MAX_BLOCKS]}


def _image(name: str, url: str, caption: str | None = None) -> dict:
    caption = caption or _caption(name)
    return {
        "type": "image",
        "image_url": url,
        "alt_text": caption,
        "title": {"type": "plain_text", "text": caption},
    }
