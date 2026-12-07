"""Sending a daily blog post's pitches once the post is live.

`content.blog_post`'s agent ends its notes with a `share` JSON block (the blog-post skill's
"Where to share"): emails to editors, X posts to reply to or quote, and places only a person
can post to (Hacker News, Reddit, forums). After the client's note (blog_announce), Tin sends
what it can from its own accounts, all on one project an operator names
(`TIN_LITE_OUTREACH_PROJECT_ID`), the way Tin's X reader serves every client:

- each email from that project's Google Workspace connection, as `TIN_LITE_OUTREACH_SENDER`
  (an address that account may send as);
- each X reply or quote from that project's X connection;
- then one message in that project's Slack, `TIN_LITE_OUTREACH_SLACK_CHANNEL_ID`: what was
  sent, and everything else with its text, ready to post.

Nothing goes out before the post is live: Tin merged it (blog_publish) and its address
answers. A post waiting for review in its pull request gets the Slack message with every
draft. An email goes only to an address the page the agent found it on shows, so a guessed
address is never written to. Each send is receipted before dispatch and never repeated, and
nothing here fails the run: the post is delivered either way.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import re
from collections.abc import Callable
from typing import Any

from tin_lite import intel_slack

# Long enough for a static site or a Vercel build to put the merged post live.
LIVE_WAIT_SECONDS = 20 * 60
LIVE_POLL_SECONDS = 60
# Runaway guards, far above the three places a post names.
MAX_ITEMS = 10
MAX_SUBJECT = 200
MAX_BODY = 5000
MAX_TEXT = 3000
X_OPERATION = "blog_share_x_v1"
# A browser's, as the intel feeds send: many editors' contact pages refuse a bot's.
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

_BLOCK = re.compile(r"```json[ \t]+share[ \t]*\r?\n(.*?)\r?\n[ \t]*```", re.S)
_POST_LINE = re.compile(r"^[ \t]*Post:[ \t]*(https://[^\s<>()\[\]\"'`]+)", re.M)
EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}")
X_POST = re.compile(
    r"https://(?:www\.|mobile\.)?(?:x|twitter)\.com/[A-Za-z0-9_]{1,15}/status/([0-9]{1,19})"
    r"(?:[/?#]\S*)?"
)
_HTTPS = re.compile(r"https://[^\s<>\"'`]{4,500}")
_CFEMAIL = re.compile(r"(?:data-cfemail=\"|/cdn-cgi/l/email-protection#)([0-9a-fA-F]{4,400})")


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _items(value: Any) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def pitches(notes: Any) -> dict[str, list[dict]]:
    """The share block in the agent's notes, as {emails, x, manual}. An item that doesn't fit
    its shape is left out, never refused."""
    plan: dict[str, list[dict]] = {"emails": [], "x": [], "manual": []}
    found = _BLOCK.search(notes) if isinstance(notes, str) else None
    if not found:
        return plan
    try:
        data = json.loads(found.group(1))
    except ValueError:
        return plan
    if not isinstance(data, dict):
        return plan
    for item in _items(data.get("emails")):
        to, page = _text(item.get("to")), _text(item.get("found_on"))
        subject, body = " ".join(_text(item.get("subject")).split()), _text(item.get("body"))
        if (
            EMAIL.fullmatch(to)
            and _HTTPS.fullmatch(page)
            and 0 < len(subject) <= MAX_SUBJECT
            and 0 < len(body) <= MAX_BODY
        ):
            plan["emails"].append({"to": to, "found_on": page, "subject": subject, "body": body})
    for item in _items(data.get("x")):
        post, kind, text = _text(item.get("post")), _text(item.get("kind")), _text(item.get("text"))
        match = X_POST.fullmatch(post)
        if match and kind in ("reply", "quote") and 0 < len(text) <= MAX_TEXT:
            plan["x"].append({"post": post, "post_id": match.group(1), "kind": kind, "text": text})
    for item in _items(data.get("manual")):
        where, text = _text(item.get("where")), _text(item.get("text"))
        if _HTTPS.fullmatch(where) and len(text) <= MAX_TEXT:
            plan["manual"].append({"where": where, "text": text})
    return {kind: items[:MAX_ITEMS] for kind, items in plan.items()}


def post_url(body: Any) -> str | None:
    """The post's live address: the `Post: https://...` line the agent opens its pull request
    description with."""
    found = _POST_LINE.search(body) if isinstance(body, str) else None
    return found.group(1).rstrip(".,;:") if found else None


def _cloudflare_emails(page: str) -> list[str]:
    """Addresses Cloudflare's email protection encodes on a page (XOR with the first byte)."""
    decoded = []
    for encoded in _CFEMAIL.findall(page):
        try:
            raw = bytes.fromhex(encoded)
        except ValueError:
            continue
        decoded.append(bytes(byte ^ raw[0] for byte in raw[1:]).decode("utf-8", "replace"))
    return decoded


def shows_address(page: str, address: str) -> bool:
    """Whether a page shows an email address, as written, as an entity-encoded or mailto
    link, or behind Cloudflare's email protection."""
    wanted = address.lower()
    text = html.unescape(page or "").lower()
    return wanted in text or any(wanted == item.lower() for item in _cloudflare_emails(page))


def _key(run_id: Any, kind: str, *parts: str) -> str:
    digest = hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]
    return f"blog-share:{run_id}:{kind}:{digest}"


async def wait_until_live(reader, url: str, *, beat: Callable[[], None], sleep=asyncio.sleep):
    """Whether the post's address answers 200 within LIVE_WAIT_SECONDS."""
    for _attempt in range(LIVE_WAIT_SECONDS // LIVE_POLL_SECONDS + 1):
        response = await reader.get(url, retries=0)
        if response.status == 200:
            return True
        beat()
        await sleep(LIVE_POLL_SECONDS)
    return False


async def send_email(integrations, reader, *, project_id, run_id, sender: str, item: dict) -> dict:
    """Send one pitch, once, when its page shows the address."""
    from tin_lite.integrations import IntegrationDeliveryUnknownError, IntegrationError

    page = await reader.get(item["found_on"], retries=1)
    if page.status != 200:
        return {"status": "not_sent", "reason": f"{item['found_on']} didn't load"}
    if not shows_address(page.body.decode("utf-8", "replace"), item["to"]):
        return {"status": "not_sent", "reason": f"{item['found_on']} doesn't show this address"}
    try:
        await integrations.workspace_send_message(
            project_id=project_id,
            run_id=run_id,
            execution_key=_key(run_id, "email", item["to"], item["subject"], item["body"]),
            recipient_email=item["to"],
            recipient_name="",
            subject=item["subject"],
            body=item["body"],
            sender=sender,
        )
    except IntegrationDeliveryUnknownError:
        return {"status": "unknown", "reason": "Gmail didn't confirm it; check Sent first"}
    except IntegrationError as exc:
        return {"status": "not_sent", "reason": str(exc)[:200]}
    return {"status": "sent"}


async def post_x(db, x, connection, *, run_id, item: dict) -> dict:
    """Post one reply or quote, once. A post X may have taken is never sent again."""
    from tin_lite.integrations import IntegrationDeliveryUnknownError, IntegrationError

    key = _key(run_id, "x", item["post"], item["kind"], item["text"])
    async with db.effect_lock(key, X_OPERATION) as (conn, receipt):
        if receipt and receipt.status == "completed":
            return {"status": "sent", "url": (receipt.result or {}).get("url")}
        if receipt and receipt.status == "started":
            return {"status": "unknown", "reason": "X may have posted it; check the account"}
        if receipt and receipt.status == "failed":
            return {"status": "not_sent", "reason": receipt.error_message or "X refused it"}
        await db.start_effect(conn, execution_key=key, operation=X_OPERATION)
        try:
            value = await x.create_post(
                connection,
                text=item["text"],
                reply_to=item["post_id"] if item["kind"] == "reply" else None,
                quote=item["post_id"] if item["kind"] == "quote" else None,
            )
        except IntegrationDeliveryUnknownError:
            return {"status": "unknown", "reason": "X didn't confirm it; check the account"}
        except IntegrationError as exc:
            await db.fail_effect(conn, execution_key=key, error_message=str(exc)[:200])
            return {"status": "not_sent", "reason": str(exc)[:200]}
        result = {"url": value.get("url"), "post_id": value.get("post_id")}
        await db.complete_effect(conn, execution_key=key, result=result)
        return {"status": "sent", "url": result["url"]}


def _shown(url: str) -> str:
    """The address as a reader sees it: host and path, so a link can't pose as another."""
    return intel_slack.cut(url.removeprefix("https://").removeprefix("www."), 70)


def _quoted(text: str) -> str:
    """Text a person copies, in a code block: escaped, but without the zero-width spaces
    `plain` adds, which would ride along into the paste. Slack links nothing in code."""
    return "```" + intel_slack.escape(text.replace("```", "'''")) + "```"


def _code(text: str) -> str:
    return "`" + intel_slack.escape(text.replace("`", "'")) + "`"


def message(
    *,
    client_name: str,
    title: str,
    url: str | None,
    held: str | None,
    plan: dict[str, list[dict]],
    outcomes: dict[str, list[dict]],
) -> dict:
    """The Slack message for Tin's channel: what went out, and every draft still to send."""
    title = " ".join(title.split())
    blocks: list[dict] = [intel_slack.header(intel_slack.cut(f"Pitches: {title}", 150))]
    where = intel_slack.link(url, _shown(url)) if url else "no address"
    blocks.append(intel_slack.context(f"{intel_slack.plain(client_name)}'s blog post · {where}"))
    if held:
        blocks.append(intel_slack.section(f"*Nothing was sent:* {intel_slack.plain(held)}."))
    limit = intel_slack.SECTION_LIMIT
    for item, outcome in zip(plan["emails"], outcomes["emails"], strict=True):
        to, subject = _code(item["to"]), intel_slack.plain(item["subject"])
        if outcome["status"] == "sent":
            blocks.append(intel_slack.section(f"Emailed {to}: {subject}"))
            continue
        reason = f" ({intel_slack.plain(outcome['reason'])})" if outcome.get("reason") else ""
        page = intel_slack.link(item["found_on"], _shown(item["found_on"]))
        lead = f"*Email to {to}*{reason}, found on {page}"
        draft = _quoted(f"To: {item['to']}\nSubject: {item['subject']}\n\n{item['body']}")
        blocks.append(intel_slack.section(intel_slack.cut(f"{lead}\n{draft}", limit)))
    for item, outcome in zip(plan["x"], outcomes["x"], strict=True):
        target = intel_slack.link(item["post"], _shown(item["post"]))
        if outcome["status"] == "sent" and outcome.get("url"):
            posted = intel_slack.link(outcome["url"], "posted")
            blocks.append(intel_slack.section(f"X {item['kind']} to {target}: {posted}"))
            continue
        reason = f" ({intel_slack.plain(outcome['reason'])})" if outcome.get("reason") else ""
        text = f"*X {item['kind']} to {target}*{reason}\n{_quoted(item['text'])}"
        blocks.append(intel_slack.section(intel_slack.cut(text, limit)))
    for item in plan["manual"]:
        lead = f"*Post on {intel_slack.link(item['where'], _shown(item['where']))}*"
        text = f"{lead}\n{_quoted(item['text'])}" if item["text"] else lead
        blocks.append(intel_slack.section(intel_slack.cut(text, limit)))
    text = intel_slack.cut(f"Pitches for {client_name}'s post: {title}", intel_slack.TEXT_LIMIT)
    return {"text": intel_slack.plain(text), "blocks": blocks[: intel_slack.MAX_BLOCKS]}


async def share(
    *,
    db,
    integrations,
    reader,
    outreach_project_id,
    sender: str,
    run,
    notes: Any,
    body: Any,
    merged: bool,
    held_reason: str | None,
    beat: Callable[[], None],
    sleep=asyncio.sleep,
) -> tuple[dict[str, list[dict]], dict[str, list[dict]], str | None, str | None]:
    """Send what can be sent. Returns (plan, outcomes, post address, why nothing was sent)."""
    plan = pitches(notes)
    url = post_url(body)
    held = None
    if not merged:
        held = held_reason or "the post is waiting for review in its pull request"
    elif url is None:
        held = "the run gave no address for the post"
    elif (plan["emails"] or plan["x"]) and not await wait_until_live(
        reader, url, beat=beat, sleep=sleep
    ):
        held = "the post wasn't live 20 minutes after Tin merged it"
    outcomes: dict[str, list[dict]] = {"emails": [], "x": []}
    if held:
        outcomes["emails"] = [{"status": "not_sent"} for _ in plan["emails"]]
        outcomes["x"] = [{"status": "not_sent"} for _ in plan["x"]]
        return plan, outcomes, url, held
    for item in plan["emails"]:
        outcomes["emails"].append(
            await send_email(
                integrations,
                reader,
                project_id=outreach_project_id,
                run_id=run.id,
                sender=sender,
                item=item,
            )
        )
        beat()
    if plan["x"]:
        from tin_lite.integrations import IntegrationError

        try:
            connection = await integrations.x.connection(outreach_project_id, "x.posts.publish")
        except IntegrationError as exc:
            reason = str(exc)[:200]
            outcomes["x"] = [{"status": "not_sent", "reason": reason} for _ in plan["x"]]
        else:
            for item in plan["x"]:
                outcomes["x"].append(
                    await post_x(db, integrations.x, connection, run_id=run.id, item=item)
                )
                beat()
    return plan, outcomes, url, held
