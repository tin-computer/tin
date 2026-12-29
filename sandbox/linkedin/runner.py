"""Trusted, fixed program. No agent or user-authored code runs in this image. It reads, and
sends one connection request a member approved, with its note when it has one, or one message
a member asked for to one of their connections, or withdraws a few of the member's own old
requests, each to one fixed LinkedIn path."""

import asyncio
import json
import os
import signal
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, "/opt/tin-collection")
from tin_lite.connection_collection import CollectionError
from tin_lite.linkedin_session import read_page

# A search page answers within 90 seconds; a paced engagement read takes up to five minutes,
# a relationship read of a few people as long, and one connection request two minutes. A read
# of profile viewers (a few pages) and a lookup of a few profile IDs take up to five minutes.
SECONDS = {
    "search": 90,
    "linkedin_posts": 300,
    "linkedin_reactions": 300,
    # A company page's own posts, and who commented on one post.
    "linkedin_company_posts": 300,
    "linkedin_comments": 300,
    "linkedin_relationships": 300,
    "linkedin_invite": 120,
    # Up to a dozen old requests withdrawn, each between two reads of the person's top card.
    "linkedin_withdraw": 300,
    # One message to one connection, after a fresh read of their top card and, for a
    # campaign's message, of the thread with them since the run began.
    "linkedin_message": 270,
    "linkedin_viewers": 300,
    "linkedin_profile_ids": 300,
    # A read of up to ten pages of the member's connections, or of up to 20 of their profiles.
    "linkedin_connections": 300,
    "linkedin_positions": 300,
    # Up to three pages of the member's feed, or the first comments and reactors of a few posts.
    "linkedin_feed": 300,
    "linkedin_feed_details": 300,
    # Up to five pages of inbox conversations, or recent messages for a batch of conversations.
    "linkedin_inbox_conversations": 300,
    "linkedin_inbox_messages": 300,
}


async def engagement(packet):
    import httpx

    from tin_lite.linkedin_connections import (
        PAGES_PER_READ,
        read_connections,
        read_positions,
    )
    from tin_lite.linkedin_engagement import read_company_posts, read_posts, read_reactions
    from tin_lite.linkedin_feed import read_comments, read_details, read_feed
    from tin_lite.linkedin_inbox import (
        CONVERSATIONS_PAGES_PER_READ,
        read_conversations,
        read_messages,
    )
    from tin_lite.linkedin_invitations import (
        read_relationships,
        send_invitation,
        withdraw_invitations,
    )
    from tin_lite.linkedin_messages import send_message
    from tin_lite.linkedin_viewers import read_profile_ids, read_viewers

    async with httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False) as client:
        if packet["kind"] == "linkedin_inbox_conversations":
            return await read_conversations(
                packet["session"],
                packet["actor"],
                client=client,
                since_ms=packet["since_ms"],
                before_ms=packet.get("before_ms"),
                pages=packet.get("pages", CONVERSATIONS_PAGES_PER_READ),
            )
        if packet["kind"] == "linkedin_inbox_messages":
            return await read_messages(
                packet["session"],
                packet["actor"],
                client=client,
                conversation_ids=packet["conversation_ids"],
                since_ms=packet["since_ms"],
            )
        if packet["kind"] == "linkedin_feed":
            return await read_feed(
                packet["session"],
                packet["actor"],
                client=client,
                start=packet["start"],
                token=packet["token"],
                pages=packet["pages"],
            )
        if packet["kind"] == "linkedin_feed_details":
            return await read_details(
                packet["session"], packet["actor"], client=client, posts=packet["posts"]
            )
        if packet["kind"] == "linkedin_connections":
            return await read_connections(
                packet["session"],
                packet["actor"],
                client=client,
                start=packet["start"],
                # One page is the quick read of who accepted (rb2b_alerts); a run reads ten.
                pages=packet.get("pages", PAGES_PER_READ),
            )
        if packet["kind"] == "linkedin_positions":
            return await read_positions(
                packet["session"], packet["actor"], client=client, members=packet["members"]
            )
        if packet["kind"] == "linkedin_viewers":
            return await read_viewers(
                packet["session"],
                packet["actor"],
                client=client,
                request=packet.get("request"),
                include_overview=packet.get("overview") is True,
                pages=packet["pages"],
            )
        if packet["kind"] == "linkedin_profile_ids":
            return await read_profile_ids(
                packet["session"], packet["actor"], client=client, slugs=packet["slugs"]
            )
        if packet["kind"] == "linkedin_relationships":
            return await read_relationships(
                packet["session"], packet["actor"], client=client, members=packet["members"]
            )
        if packet["kind"] == "linkedin_invite":
            return await send_invitation(
                packet["session"],
                packet["actor"],
                client=client,
                member=packet["member"],
                note=packet.get("note"),
            )
        if packet["kind"] == "linkedin_withdraw":
            return await withdraw_invitations(
                packet["session"],
                packet["actor"],
                client=client,
                requests=packet["requests"],
                deadline=packet["deadline"],
            )
        if packet["kind"] == "linkedin_message":
            return await send_message(
                packet["session"],
                packet["actor"],
                client=client,
                profile=packet["profile"],
                message=packet["message"],
                origin_token=packet["origin_token"],
                guard=packet.get("guard"),
                # The reads stop in time for the POST to finish before the alarm.
                deadline=packet["deadline"],
            )
        if packet["kind"] == "linkedin_posts":
            return await read_posts(
                packet["session"],
                packet["actor"],
                client=client,
                now=datetime.now(UTC),
                window_days=packet["window_days"],
                limit=packet["limit"],
            )
        if packet["kind"] == "linkedin_company_posts":
            return await read_company_posts(
                packet["session"],
                packet["actor"],
                client=client,
                company=packet["company"],
                now=datetime.now(UTC),
                window_days=packet["window_days"],
                limit=packet["limit"],
            )
        if packet["kind"] == "linkedin_comments":
            return await read_comments(
                packet["session"],
                packet["actor"],
                client=client,
                activity_urn=packet["activity_urn"],
                thread_urn=packet["thread_urn"],
                start=packet["start"],
            )
        if packet["kind"] != "linkedin_reactions":
            raise ValueError
        return await read_reactions(
            packet["session"],
            packet["actor"],
            client=client,
            activity_urn=packet["activity_urn"],
            thread_urn=packet["thread_urn"],
            start=packet["start"],
        )


signal.alarm(45)
request = Path("/run/tin-collection/request.json")
result = {"error": "cloud_failed"}
try:
    raw = request.read_bytes()
    request.unlink()
    if len(raw) > 200_000:
        raise ValueError
    packet = json.loads(raw)
    kind = packet.get("kind", "search")
    if kind not in SECONDS or not time.time() < packet["expires_at"] <= time.time() + SECONDS[kind]:
        raise ValueError
    budget = int(packet["expires_at"] - time.time())
    # A paced engagement read is cut off well before its sandbox is.
    alarm = max(1, min(45, budget)) if kind == "search" else max(1, min(260, budget - 20))
    signal.alarm(alarm)
    # A message's reads leave its POST (a pause and LinkedIn's answer) half a minute, and
    # withdrawals stop in time to say which were done.
    packet["deadline"] = time.monotonic() + alarm - 30
    if kind == "search":
        result = asyncio.run(
            read_page(
                packet["session"],
                packet["source"],
                packet["keywords"],
                packet["page"],
                document=packet.get("document") is True,
            )
        )
    else:
        result = asyncio.run(engagement(packet))
except CollectionError as exc:
    # The check that stopped a friend's preparation, by its finite name, when there is one.
    result = {"error": exc.code, **({"detail": exc.detail} if exc.detail else {})}
except Exception:
    result = {"error": "cloud_failed"}
finally:
    request.unlink(missing_ok=True)
    destination = Path("/run/tin-collection/result.json")
    descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        json.dump(result, stream, separators=(",", ":"))
