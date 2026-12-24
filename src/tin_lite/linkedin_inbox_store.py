"""Conversations and messages from a member's LinkedIn inbox.

`social.linkedin_inbox` reads conversations active within the last `days` days (default 14)
with the member's saved LinkedIn session, fetches messages for conversations that are new or
have activity since they were last synced, keeps them in Postgres, and writes the window's
conversations and messages to project Files (`social/linkedin/inbox/<date>-<run>.json` and
`.md`). The MCP tool `read_linkedin_inbox` reads the same Postgres projection directly.

Only counts and pagination cursors pass through Temporal. Conversations and messages stay in
Postgres and project Files.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from uuid import UUID

from tin_lite.connection_collection import ACCOUNT_FIELD
from tin_lite.domain import LINKEDIN_INBOX_WORKFLOW_NAME
from tin_lite.linkedin_inbox import CONVERSATIONS_PER_BATCH

KEY = LINKEDIN_INBOX_WORKFLOW_NAME
WORKFLOW_ID = UUID("4e9a7c3d-6b12-4f80-9a51-2d8e4b6c1f09")
SCHEMA = "tin.social.linkedin_inbox.v1"
DAYS_DEFAULT = 14
DAYS_MAX = 90
# Conversation list reads per run: 4 reads * 5 pages * 20 = up to 400 conversations scanned.
CONVERSATION_READS = 4
# Message batch reads per run: a runaway guard well above two weeks of active threads.
MESSAGE_READS = 20
FOLDER = "social/linkedin/inbox"
LIMITS = {"inbox.json": 8_000_000, "inbox.md": 1_000_000}
BODY_EXCERPT = 500
INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "project_id": {"type": "string", "format": "uuid"},
        "days": {
            "type": "integer",
            "minimum": 1,
            "maximum": DAYS_MAX,
            "default": DAYS_DEFAULT,
            "description": "How many recent days of LinkedIn inbox conversations to read.",
        },
        "account": ACCOUNT_FIELD,
    },
    "required": ["project_id"],
}


def options(run_input) -> int:
    """The run's window in days, from its pinned input."""
    run_input = run_input or {}
    days = run_input.get("days", DAYS_DEFAULT)
    days = days if type(days) is int else DAYS_DEFAULT
    return max(1, min(days, DAYS_MAX))


def paths(run_id, now: datetime) -> dict[str, str]:
    stem = f"{FOLDER}/{now.date().isoformat()}-{str(run_id)[:8]}"
    return {"inbox.json": f"{stem}.json", "inbox.md": f"{stem}.md"}


def _loaded(value):
    return json.loads(value) if isinstance(value, str) else value


async def record_conversations(
    conn,
    *,
    project_id,
    run_id,
    member: str,
    conversations: list[dict],
) -> dict[str, int]:
    """Upsert conversation metadata for this member's inbox; returns seen and new counts."""
    seen = new = 0
    for conv in conversations:
        inserted = await conn.fetchval(
            """INSERT INTO linkedin_inbox_conversations
                 (project_id, member, conversation_id, url, title, group_chat, unread_count,
                  read, muted, participants, last_activity_at, last_run_id)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10::jsonb, $11, $12)
               ON CONFLICT (project_id, member, conversation_id) DO UPDATE
                 SET url = EXCLUDED.url,
                     title = EXCLUDED.title,
                     group_chat = EXCLUDED.group_chat,
                     unread_count = EXCLUDED.unread_count,
                     read = EXCLUDED.read,
                     muted = EXCLUDED.muted,
                     participants = EXCLUDED.participants,
                     last_activity_at = GREATEST(
                         linkedin_inbox_conversations.last_activity_at,
                         EXCLUDED.last_activity_at
                     ),
                     last_run_id = EXCLUDED.last_run_id,
                     last_seen_at = now()
               RETURNING xmax = 0""",
            project_id,
            member,
            conv["id"],
            conv["url"],
            conv.get("title"),
            bool(conv.get("group_chat", False)),
            int(conv.get("unread_count", 0)),
            bool(conv.get("read", True)),
            bool(conv.get("muted", False)),
            json.dumps(conv.get("participants") or []),
            datetime.fromisoformat(conv["last_activity_at"]),
            run_id,
        )
        seen += 1
        new += bool(inserted)
    return {"conversations": seen, "new": new}


_NEED_MESSAGES = """
    FROM linkedin_inbox_conversations
    WHERE project_id = $1
      AND member = $2
      AND last_activity_at >= $3
      AND (
          messages_read_at IS NULL
          OR last_activity_at > messages_read_at
          OR messages_since IS NULL
          OR messages_since > $3
      )"""


async def need_messages(
    conn,
    *,
    project_id,
    member: str,
    since: datetime,
    limit: int = CONVERSATIONS_PER_BATCH,
) -> list[str]:
    """Next conversation IDs whose messages need syncing for the window starting at `since`."""
    rows = await conn.fetch(
        f"""SELECT conversation_id {_NEED_MESSAGES}
            ORDER BY last_activity_at DESC, conversation_id
            LIMIT $4""",
        project_id,
        member,
        since,
        limit,
    )
    return [row["conversation_id"] for row in rows]


async def messages_left(conn, *, project_id, member: str, since: datetime) -> bool:
    return bool(
        await conn.fetchval(
            f"SELECT EXISTS (SELECT 1 {_NEED_MESSAGES})",
            project_id,
            member,
            since,
        )
    )


async def record_messages(
    conn,
    *,
    project_id,
    member: str,
    since: datetime,
    conversations: list[dict],
) -> tuple[int, int, int]:
    """Persist fetched messages and advance each conversation's sync marker.

    Returns (synced_conversations, failed_conversations, stored_messages).
    A conversation whose messages could not be read is still marked synced for this pass so
    the run does not loop on it. New messages make the intent of whoever the conversation is
    with due (people_intent).
    """
    synced = failed = stored = 0
    news = []
    for item in conversations:
        conv_id = item["id"]
        unread = item.get("unread")
        if unread:
            failed += 1
        else:
            synced += 1
            before = stored
            for msg in item.get("messages") or []:
                status = await conn.execute(
                    """INSERT INTO linkedin_inbox_messages
                         (project_id, member, conversation_id, message_id, created_at,
                          direction, sender, subject, body, subtype, attachments)
                       VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb, $8, $9, $10, $11::jsonb)
                       ON CONFLICT (project_id, member, conversation_id, message_id) DO NOTHING""",
                    project_id,
                    member,
                    conv_id,
                    msg["id"],
                    datetime.fromisoformat(msg["created_at"]),
                    msg["direction"],
                    json.dumps(msg["sender"]) if msg.get("sender") is not None else None,
                    msg.get("subject"),
                    msg["body"],
                    msg.get("subtype"),
                    json.dumps(msg.get("attachments") or []),
                )
                if status == "INSERT 0 1":
                    stored += 1
            if stored > before:
                news.append(conv_id)
        await conn.execute(
            """UPDATE linkedin_inbox_conversations
               SET messages_read_at = GREATEST(now(), last_activity_at),
                   messages_since = LEAST(COALESCE(messages_since, $4), $4)
               WHERE project_id = $1 AND member = $2 AND conversation_id = $3""",
            project_id,
            member,
            conv_id,
            since,
        )
    if news:
        await conn.execute(
            """UPDATE records r SET intent_at = NULL
               FROM linkedin_inbox_conversations c
               CROSS JOIN LATERAL jsonb_array_elements(
                   CASE WHEN jsonb_typeof(c.participants) = 'array' THEN c.participants
                        ELSE '[]'::jsonb END) p
               JOIN record_identifiers i ON i.project_id = c.project_id
                AND ((i.kind = 'linkedin_member' AND i.value = p.value->>'member')
                  OR (i.kind = 'linkedin_slug' AND lower(i.value) = lower(p.value->>'slug')))
               WHERE c.project_id = $1 AND c.member = $2 AND c.conversation_id = ANY($3::text[])
                 AND NOT c.group_chat AND r.id = i.record_id""",
            project_id,
            member,
            news,
        )
    return synced, failed, stored


async def inbox_conversations(
    conn,
    *,
    project_id,
    member: str,
    since: datetime,
    unread_only: bool = False,
    query: str | None = None,
    limit: int = 200,
) -> list[dict]:
    """Conversations active since `since`, newest first, with their messages since `since`
    in chronological order."""
    conv_rows = await conn.fetch(
        """SELECT conversation_id, url, title, group_chat, unread_count, read, muted,
                  participants, last_activity_at, messages_read_at
           FROM linkedin_inbox_conversations
           WHERE project_id = $1
             AND member = $2
             AND last_activity_at >= $3
             AND (NOT $4 OR unread_count > 0 OR NOT read)
           ORDER BY last_activity_at DESC, conversation_id
           LIMIT $5""",
        project_id,
        member,
        since,
        unread_only,
        # Fetch extra before optional Python text filtering so `limit` still returns full matches.
        limit * 4 if query else limit,
    )
    if not conv_rows:
        return []
    conv_ids = [row["conversation_id"] for row in conv_rows]
    msg_rows = await conn.fetch(
        """SELECT conversation_id, message_id, created_at, direction, sender,
                  subject, body, subtype, attachments
           FROM linkedin_inbox_messages
           WHERE project_id = $1
             AND member = $2
             AND conversation_id = ANY($3::text[])
             AND created_at >= $4
           ORDER BY created_at ASC, message_id ASC""",
        project_id,
        member,
        conv_ids,
        since,
    )
    by_conv: dict[str, list[dict]] = {cid: [] for cid in conv_ids}
    for row in msg_rows:
        by_conv[row["conversation_id"]].append(
            {
                "id": row["message_id"],
                "created_at": row["created_at"].isoformat(),
                "direction": row["direction"],
                "sender": _loaded(row["sender"]),
                "subject": row["subject"],
                "body": row["body"],
                "subtype": row["subtype"],
                "attachments": _loaded(row["attachments"]) or [],
            }
        )

    needle = (query or "").strip().lower()
    results: list[dict] = []
    for row in conv_rows:
        participants = _loaded(row["participants"]) or []
        messages = by_conv.get(row["conversation_id"], [])
        item = {
            "id": row["conversation_id"],
            "url": row["url"],
            "title": row["title"],
            "group_chat": bool(row["group_chat"]),
            "unread_count": int(row["unread_count"]),
            "read": bool(row["read"]),
            "muted": bool(row["muted"]),
            "last_activity_at": row["last_activity_at"].isoformat(),
            "participants": participants,
            "messages": messages,
        }
        if needle and not _matches(item, needle):
            continue
        results.append(item)
        if len(results) >= limit:
            break
    return results


def _matches(conversation: dict, needle: str) -> bool:
    if conversation.get("title") and needle in conversation["title"].lower():
        return True
    for person in conversation.get("participants") or []:
        if needle in (person.get("name") or "").lower():
            return True
        if needle in (person.get("headline") or "").lower():
            return True
    for msg in conversation.get("messages") or []:
        if needle in (msg.get("body") or "").lower():
            return True
        if msg.get("subject") and needle in msg["subject"].lower():
            return True
    return False


async def last_synced_at(conn, *, project_id, member: str) -> str | None:
    stamp = await conn.fetchval(
        """SELECT MAX(last_seen_at) FROM linkedin_inbox_conversations
           WHERE project_id = $1 AND member = $2""",
        project_id,
        member,
    )
    return stamp.isoformat() if stamp is not None else None


def sentence(notes: dict) -> str:
    """The run's one line: what it read."""
    convs = notes.get("conversations", 0)
    messages = notes.get("messages", 0)
    days = notes.get("days", DAYS_DEFAULT)
    text = (
        f"{convs} conversation{'s' if convs != 1 else ''} read from your LinkedIn inbox "
        f"(last {days} day{'s' if days != 1 else ''})"
    )
    if messages:
        text += f", {messages} new message{'s' if messages != 1 else ''}"
    if notes.get("failed"):
        text += f" ({notes['failed']} couldn't be read)"
    return text + "."


def _conversation_heading(conv: dict) -> str:
    if conv.get("title"):
        return conv["title"]
    names = [p["name"] for p in (conv.get("participants") or []) if p.get("name")]
    if names:
        return ", ".join(names[:3]) + (f" +{len(names) - 3}" if len(names) > 3 else "")
    return "LinkedIn conversation"


def render(
    conversations: list[dict],
    *,
    run_id,
    days: int,
    since: datetime,
    notes: dict,
    now: datetime,
) -> dict[str, str]:
    """The run's files: conversations and messages as JSON, and a Markdown digest."""
    document = {
        "schema": SCHEMA,
        "run_id": str(run_id),
        "read_at": now.isoformat(),
        "days": days,
        "since": since.isoformat(),
        "conversations": conversations,
    }
    day = f"{now.day} {now.strftime('%B %Y')}"
    lines = [f"# Your LinkedIn inbox, {day}", ""]
    summary = sentence({**notes, "days": days})
    if notes.get("notice"):
        summary = f"{notes['notice']} {summary}"
    lines += [summary, ""]
    if not conversations:
        lines += [f"No active conversations in the last {days} days.", ""]
    for index, conv in enumerate(conversations, 1):
        lines += [f"## {index}. {_conversation_heading(conv)}", ""]
        facts = [
            f"[Open on LinkedIn]({conv['url']})",
            conv["last_activity_at"][:16].replace("T", " "),
        ]
        if conv.get("unread_count"):
            facts.append(f"{conv['unread_count']} unread")
        elif not conv.get("read", True):
            facts.append("unread")
        if conv.get("group_chat"):
            facts.append("group")
        lines += [" · ".join(facts), ""]
        for person in conv.get("participants") or []:
            if person.get("headline"):
                lines.append(f"- {person['name']} — {person['headline']}")
        if any(p.get("headline") for p in conv.get("participants") or []):
            lines.append("")
        msgs = conv.get("messages") or []
        if not msgs:
            lines += ["_No messages in this window._", ""]
        for msg in msgs:
            who = (msg.get("sender") or {}).get("name") or (
                "You" if msg["direction"] == "outbound" else "Sender"
            )
            tag = "You" if msg["direction"] == "outbound" else who
            stamp = msg["created_at"][:16].replace("T", " ")
            subject = f" ({msg['subject']})" if msg.get("subject") else ""
            body = msg.get("body") or ""
            excerpt = body[:BODY_EXCERPT] + ("…" if len(body) > BODY_EXCERPT else "")
            lines.append(f"**{tag}** · {stamp}{subject}")
            if excerpt:
                lines.append("\n".join("> " + part for part in excerpt.splitlines() or [""]))
            if msg.get("attachments"):
                att_names = ", ".join(
                    a.get("name") or a.get("media_type") or "attachment" for a in msg["attachments"]
                )
                lines.append(f"_Attachments: {att_names}_")
            lines.append("")
    return {
        "inbox.json": json.dumps(document, ensure_ascii=False, indent=1),
        "inbox.md": "\n".join(lines).rstrip() + "\n",
    }
