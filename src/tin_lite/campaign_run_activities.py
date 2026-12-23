"""The row-walk activities of `outreach.linkedin_campaign` (campaign_run.py has the why;
linkedin_campaign_activities.py starts the run and records a failure).

Each step reads what it needs from Postgres and returns counts and Tin's own sentences only.
Model calls are receipted, so a retry never buys one twice, and an answer code can't use
falls back to the plain outcome: a lead left for the next run, a reply handed over, a message
sent as saved. Requests go out in the sender's own sending run; messages through the same
receipted send as `social.linkedin_messages`.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, time
from types import SimpleNamespace
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

from temporalio import activity

from tin_lite import campaign_run as cr
from tin_lite import campaigns, model_logs, people_rating, run_summaries
from tin_lite import linkedin_messages_store as messages
from tin_lite import linkedin_requests as requests
from tin_lite import outreach_numbers as numbers
from tin_lite import people_records as records
from tin_lite.connection_collection import account_of
from tin_lite.linkedin_inbox import CONVERSATIONS_PER_BATCH
from tin_lite.linkedin_inbox_activities import LinkedInInboxActivities
from tin_lite.linkedin_messages_activities import LinkedInMessagesActivities
from tin_lite.model_providers import (
    MessageRole,
    ModelMessage,
    ModelOutputTruncated,
    ModelProviderError,
    ModelRequest,
)
from tin_lite.model_usage import model_usage_scope
from tin_lite.organic_audit_publication import publish_artifacts

logger = logging.getLogger(__name__)
STEPS = 6
# Where a lead who wrote back stands, before the note that says why.
STANDS = {"open": "Not handed over yet.", "handed_over": "Handed over.", "closed": "Closed."}
FALLBACK = "Tin couldn't finish today's run of your LinkedIn campaigns. Try again later."


def _heartbeat(detail) -> None:
    if activity.in_activity():
        activity.heartbeat(detail)


async def _beat(step: str) -> None:
    while True:
        _heartbeat({"step": step})
        await asyncio.sleep(30)


class CampaignsActivities(LinkedInInboxActivities):
    key = cr.KEY
    prefix = "campaigns"
    fallback = FALLBACK

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # A campaign's messages go out the way a member's own do.
        self.sender = LinkedInMessagesActivities(
            database=self.db,
            storage=self.storage,
            settings=self.settings,
            cipher=self.cipher,
            cloud=self.cloud,
        )

    def _models(self) -> bool:
        return self.router is not None and cr.ROUTE.provider in self.router.configured_providers

    async def _ask(
        self, run, key: str, step: str, *, system: str, payload: dict, schema: dict, name: str
    ) -> Any:
        """One receipted model call: its parsed answer, or None when no model is configured,
        the call failed, or an earlier attempt's answer never came (never bought twice)."""

        if not self._models():
            return None
        request = ModelRequest(
            system=system,
            messages=(ModelMessage(role=MessageRole.USER, content=_json(payload)),),
            output_schema=schema,
            output_schema_name=name,
            max_output_tokens=cr.MAX_OUTPUT_TOKENS,
            reasoning_effort=cr.REASONING,
        )
        result, failure, output = None, None, None
        async with people_rating.model_slot(), self.db.effect_lock(key, self.key) as (conn, saved):
            if saved and saved.status == "completed":
                return (saved.result or {}).get("output")
            if saved:
                return None
            await self.db.start_effect(conn, execution_key=key, operation=self.key)
            try:
                with model_usage_scope(run_id=run.id, step=step, conn=conn):
                    async with asyncio.timeout(cr.MODEL_SECONDS + 15):
                        beat = asyncio.create_task(_beat(step))
                        try:
                            result = await self.router.generate(
                                cr.ROUTE.key, request, timeout_seconds=cr.MODEL_SECONDS
                            )
                        finally:
                            beat.cancel()
                output = result.parsed
            except (ModelProviderError, ModelOutputTruncated, TimeoutError) as error:
                # A check on model output never fails the run that paid for it.
                logger.warning("Campaigns model call failed for run %s: %s", run.id, type(error))
                failure = error
            await self.db.complete_effect(conn, execution_key=key, result={"output": output})
        await model_logs.record(
            self.db,
            project_id=run.project_id,
            run_id=run.id,
            step=step,
            route=cr.ROUTE.key,
            request=request,
            result=result,
            error=failure,
        )
        return output

    async def _keep(self, run, name: str, value: list[dict]) -> None:
        """Keep what a step couldn't do, for the report: IDs and Tin's own reasons."""

        key = f"{run.id}:{self.prefix}:{name}"
        async with self.db.effect_lock(key, self.key) as (conn, receipt):
            if receipt and receipt.status == "completed":
                return
            if receipt is None:
                await self.db.start_effect(conn, execution_key=key, operation=self.key)
            await self.db.complete_effect(conn, execution_key=key, result={"items": value[:500]})

    async def _kept(self, run, name: str) -> list[dict]:
        receipt = await self.db.get_effect(f"{run.id}:{self.prefix}:{name}")
        return list((receipt.result or {}).get("items") or []) if receipt else []

    @activity.defn(name="campaigns_enroll")
    async def campaigns_enroll(self, run_id: str) -> dict:
        """Put open leads no campaign has yet into the sender's campaigns, or leave them out,
        each with a reason; a campaign with a rule gets the day's people who match it, and
        one that takes a People tag its tag's next people. Returns counts."""

        from tin_lite.leads import source_label

        run = await self._active(run_id)
        sender = account_of(run)
        counts = {"campaigns": 0, "enrolled": 0, "passed": 0, "moved": 0}
        async with self.db.pool.acquire() as conn:
            every = await cr.active(conn, run.project_id, sender)
            if not every:
                return counts
            counts["campaigns"] = len(every)
            now = datetime.now(UTC)
            people_in = await cr.enrolled(conn, run.project_id, sender)
            room = await cr.enroll_room(conn, run.project_id, sender, every, people_in, now)
            # A campaign with a rule takes its day's people first, whatever room the other
            # campaigns left: a few a day, queued ahead of the rest, so the people who just
            # looked aren't kept waiting behind a long list.
            ruled = [campaign for campaign in every if campaign["rule_sources"]]
            for campaign in ruled:
                people = await cr.rule_people(
                    conn,
                    run.project_id,
                    sender,
                    campaign,
                    cr.rule_room(campaign, people_in, now),
                )
                if not people:
                    continue
                try:
                    outcome = await campaigns.enroll(
                        conn,
                        run.project_id,
                        campaign["id"],
                        people,
                        by_kind="run",
                        by=str(run.id),
                        reason=cr.RULE_REASON,
                    )
                except campaigns.CampaignError:
                    continue
                took = sum(1 for said in outcome.values() if said == "enrolled")
                counts["enrolled"] += took
                room = max(room - took, 0)
            # A campaign that takes a People tag gets its tag's next people, an even share
            # of the room each so one long tag doesn't keep the others waiting.
            tagged = [campaign for campaign in every if campaign["tag"]]
            found = [
                campaign
                for campaign in every
                if not campaign["tag"] and not campaign["rule_sources"]
            ]
            share = -(-room // len(every)) if room > 0 else 0
            for campaign in tagged:
                people = await cr.tag_people(
                    conn, run.project_id, sender, campaign, min(share, room)
                )
                if not people:
                    continue
                try:
                    outcome = await campaigns.enroll(
                        conn,
                        run.project_id,
                        campaign["id"],
                        people,
                        by_kind="run",
                        by=str(run.id),
                        reason=f"Has the tag {campaign['tag']}",
                    )
                except campaigns.CampaignError:
                    continue
                took = sum(1 for said in outcome.values() if said == "enrolled")
                counts["enrolled"] += took
                room -= took
            if not found:
                return counts
            digest = cr.digest_of(found)
            leads = await cr.candidates(conn, run.project_id, sender, digest, room)
            leads += await cr.waiting(
                conn, run.project_id, sender, found, cr.ENROLL_READ - len(leads)
            )
        if not leads or not self._models():
            return counts
        for lead in leads:
            lead["source_label"] = source_label(lead.get("source"))
        output = await self._ask(
            run,
            f"{run.id}:{self.prefix}:enroll",
            "campaigns:enroll",
            system=cr.ENROLL_INSTRUCTIONS,
            payload=cr.enroll_input(found, leads),
            schema=cr.enroll_schema(found, leads),
            name="campaign_enrollment",
        )
        decided = cr.decisions(output, found, leads)
        passed = [item for item in decided if item["campaign_id"] is None]
        async with self.db.pool.acquire() as conn:
            for item in decided:
                if item["campaign_id"] is None:
                    continue
                try:
                    outcome = await campaigns.enroll(
                        conn,
                        run.project_id,
                        item["campaign_id"],
                        [item["record_id"]],
                        by_kind="run",
                        by=str(run.id),
                        reason=item["reason"],
                    )
                except campaigns.CampaignError:
                    # Paused or deleted since the run read it.
                    continue
                said = outcome.get(str(item["record_id"]))
                if said == "enrolled":
                    counts["moved" if item["moved"] else "enrolled"] += 1
                elif said != "already" and not item["moved"]:
                    passed.append({**item, "campaign_id": None, "reason": f"Refused: {said}."})
            await cr.keep_passes(conn, run.project_id, sender, digest, passed, run_id=run.id)
        counts["passed"] = len(passed)
        return counts

    @activity.defn(name="campaigns_top_up")
    async def campaigns_top_up(self, run_id: str) -> dict:
        """Queue the connection requests due today in the sender's line, each with its note.
        A retry repeats the same batches."""

        from tin_lite.linkedin_requests_service import ConnectionRequests

        run = await self._active(run_id)
        sender = account_of(run)
        await self._progress(run.id, "requests", 1, STEPS, "Queueing today's connection requests")
        now = datetime.now(UTC)
        skipped: list[dict] = []
        async with self.db.pool.acquire() as conn:
            found = await cr.active(conn, run.project_id, sender)
            people = await cr.enrolled(conn, run.project_id, sender)
            planned = cr.plan(found, people, now)
            await cr.end_undeliverable(conn, planned["ended"])
            skipped += [
                {"record_id": str(i["record_id"]), "reason": "LinkedIn won't take their request"}
                for i in planned["ended"]
            ]
            await cr.finish_done(conn, run.project_id, sender, found, people, now)
            signals = await cr.signals(conn, run.project_id, sender, now)
        target, why = signals["target"], signals["target_why"]
        if cr.target_due(signals, now):
            # The model sets the week's target inside the ceiling; code's own rule stands in
            # when it can't be asked or its answer can't be used.
            decided = None
            if self._models():
                decided = cr.target_of(
                    await self._ask(
                        run,
                        f"{run.id}:{self.prefix}:target",
                        "campaigns:target",
                        system=cr.TARGET_INSTRUCTIONS,
                        payload=cr.target_input(signals),
                        schema=cr.TARGET_SCHEMA,
                        name="campaign_week_target",
                    ),
                    signals,
                )
            (target, why), by = (decided, "model") if decided else (cr.code_target(signals), "code")
            async with self.db.pool.acquire() as conn:
                await cr.keep_target(conn, run.project_id, sender, target, why, by, signals)
        async with self.db.pool.acquire() as conn:
            pace = cr.pace_of(
                target, why, signals, await requests.room(conn, run.project_id, sender, now)
            )
            room = pace["room"]
            mutual = await _mutuals(
                conn, run.project_id, sender, [i["record_id"] for i in planned["requests"]]
            )
        chosen: dict[UUID, list[dict]] = {}
        notes: dict[UUID, str | None] = {}
        for item in cr.rule_first(planned["requests"]):
            if sum(len(v) for v in chosen.values()) >= room:
                break
            note, why = cr.note_for(item, mutual.get(item["record_id"]))
            if why:
                skipped.append({"record_id": str(item["record_id"]), "reason": f"Tin has {why}"})
                continue
            chosen.setdefault(item["campaign_id"], []).append(item)
            notes[item["record_id"]] = note
        runtime = SimpleNamespace(
            database=self.db,
            storage=self.storage,
            integrations=self.integrations,
            temporal=self.temporal,
        )
        service = ConnectionRequests(runtime, self.settings)
        queued, refused = 0, None
        for campaign_id, items in chosen.items():
            answer = await service.sequence(
                run.project_id,
                sender,
                campaign_id=campaign_id,
                people=[item["record_id"] for item in items],
                notes=notes,
                request_id=uuid5(NAMESPACE_URL, f"tin:campaigns:{run.id}:{campaign_id}"),
                limit=room - queued,
            )
            queued += answer["queued"]
            refused = refused or answer.get("refused")
        await self._keep(run, "skipped:requests", skipped)
        return {"queued": queued, "refused": refused, "slow": pace["why"]}

    @activity.defn(name="campaigns_accepted")
    async def campaigns_accepted(self, run_id: str) -> dict:
        run = await self._active(run_id)
        await self._progress(run.id, "accepted", 2, STEPS, "Reading who accepted")
        return await self._accepted(run_id)

    async def _since(self, run) -> datetime | None:
        async with self.db.pool.acquire() as conn:
            if not await cr.has_people(conn, run.project_id, account_of(run)):
                return None
        return cr.reply_since(run.created_at)

    async def _need_messages(self, conn, run, since: datetime) -> list[str]:
        return await cr.threads_to_read(
            conn, run.project_id, account_of(run), since, limit=CONVERSATIONS_PER_BATCH
        )

    async def _messages_left(self, conn, run, since: datetime) -> bool:
        return await cr.threads_left(conn, run.project_id, account_of(run), since)

    @activity.defn(name="campaigns_conversations")
    async def campaigns_conversations(self, control: dict) -> dict:
        """One read of the sender's inbox conversations active in the reply window. Nothing is
        read while nothing went out."""

        run = await self._active(control["run_id"])
        index = int(control["read"])
        if index == 0:
            await self._progress(run.id, "replies", 3, STEPS, "Reading who replied")
        since = await self._since(run)
        if since is None:
            return {"outcome": "nothing", "reason": None, "conversations": 0, "more": False}
        return await self._conversations_read(run, index, since, strict=False)

    @activity.defn(name="campaigns_messages")
    async def campaigns_messages(self, control: dict) -> dict:
        """One read of the messages in the next campaign people's threads with new activity."""

        run = await self._active(control["run_id"])
        since = await self._since(run)
        if since is None:
            return {"outcome": "read", "reason": None, "messages": 0, "more": False}
        return await self._messages_read(run, int(control["read"]), since)

    @activity.defn(name="campaigns_replies")
    async def campaigns_replies(self, run_id: str) -> dict:
        """Everyone who wrote back leaves their campaign; the model reads each thread and the
        lead is handed over or closed. Anyone the sender wrote to by hand leaves as handed over,
        with no reading. Returns counts."""

        run = await self._active(run_id)
        sender = account_of(run)
        async with self.db.pool.acquire() as conn:
            people = await cr.enrolled(conn, run.project_id, sender)
        replied = [row for row in people if row.get("replied_at") is not None][: cr.REPLIES_READ]
        counts = {"replies": 0, "handed_over": 0, "closed": 0, "by_hand": 0}
        for row in people:
            if row.get("replied_at") is None and row.get("by_hand_at") is not None:
                async with self.db.pool.acquire() as conn:
                    if await cr.settle_by_hand(conn, run.project_id, row, run_id=run.id):
                        counts["by_hand"] += 1
        for row in replied:
            async with self.db.pool.acquire() as conn:
                thread = await campaigns.thread(conn, run.project_id, sender, row["record_id"])
            output = await self._ask(
                run,
                f"{run.id}:{self.prefix}:reply:{row['enrollment_id']}",
                # One usage step per call: a run's second call under the same step is refused.
                f"campaigns:reply:{row['enrollment_id']}",
                system=cr.REPLY_INSTRUCTIONS,
                payload=cr.reply_input(row, thread),
                schema=cr.REPLY_SCHEMA,
                name="campaign_reply",
            )
            found = cr.verdict(output)
            async with self.db.pool.acquire() as conn:
                if await cr.settle_reply(conn, run.project_id, row, found, run_id=run.id):
                    counts["replies"] += 1
                    counts[found["status"]] += 1
            _heartbeat({"replies": counts["replies"]})
        return counts

    @activity.defn(name="campaigns_draft")
    async def campaigns_draft(self, control: dict) -> dict:
        """Line up the messages due today with the words each person gets. Every message waits
        when the inbox wasn't read in this run: Tin can't know they didn't reply, or that the
        sender didn't write them by hand."""

        run = await self._active(control["run_id"])
        sender = account_of(run)
        inbox_read = bool(control.get("inbox_read"))
        await self._progress(run.id, "messages", 4, STEPS, "Writing today's messages")
        now = datetime.now(UTC)
        async with self.db.pool.acquire() as conn:
            found = await cr.active(conn, run.project_id, sender)
            planned = cr.plan(found, await cr.enrolled(conn, run.project_id, sender), now)
            await cr.end_undeliverable(conn, planned["ended"])
            settings = await messages.hours(conn, run.project_id, sender, None)
            room = await cr.message_room(conn, sender, now) if messages.allowed(settings) else 0
            mutual = await _mutuals(
                conn, run.project_id, sender, [i["record_id"] for i in planned["messages"]]
            )
        counts = {"drafted": 0, "held": 0, "skipped": 0, "adapted": 0}
        skipped: list[dict] = []
        async with self.db.pool.acquire() as conn:
            # A retry goes on after what its first try lined up.
            position = await conn.fetchval(
                "SELECT COALESCE(max(position) + 1, 0) FROM linkedin_messages WHERE run_id = $1",
                run.id,
            )
        for item in planned["messages"]:
            if counts["drafted"] >= room:
                break
            if not inbox_read:
                counts["held"] += 1
                continue
            draft, why = cr.draft_for(item, mutual.get(item["record_id"]))
            if why:
                counts["skipped"] += 1
                skipped.append({"record_id": str(item["record_id"]), "reason": f"Tin has {why}"})
                continue
            text = draft
            if item["campaign"].get("personalize"):
                async with self.db.pool.acquire() as conn:
                    thread = await campaigns.thread(conn, run.project_id, sender, item["record_id"])
                    facts = await cr.lead_facts(conn, run.project_id, item["record_id"], sender)
                output = await self._ask(
                    run,
                    f"{run.id}:{self.prefix}:write:{item['enrollment_id']}:{item['due']['step']}",
                    f"campaigns:write:{item['enrollment_id']}:{item['due']['step']}",
                    system=cr.PERSONALIZE_INSTRUCTIONS,
                    payload=cr.personalize_input(item, draft, thread, facts),
                    schema=cr.PERSONALIZE_SCHEMA,
                    name="campaign_message",
                )
                adapted = cr.personalized(output, draft)
                if adapted and adapted != draft:
                    text = adapted
                    counts["adapted"] += 1
            async with self.db.pool.acquire() as conn:
                if await cr.queue_message(conn, run.id, position, item, text):
                    counts["drafted"] += 1
            position += 1
            _heartbeat({"drafted": counts["drafted"]})
        await self._keep(run, "skipped:messages", skipped)
        return counts

    @activity.defn(name="campaigns_next")
    async def campaigns_next(self, run_id: str) -> dict:
        """Send the run's next message, wait, or finish. A message whose turn is hours away
        (the day's hours are over, the caps are reached, sending is held) isn't waited for: it
        is left, and the next run writes it again."""

        run = await self._active(run_id)
        async with self.db.pool.acquire() as conn:
            step = await messages.next_step(conn, run.id, datetime.now(UTC))
            if step["action"] == "wait" and step["seconds"] > cr.SEND_WAIT.total_seconds():
                await messages.lapse(conn, run.id)
                return {"action": "done"}
        return step

    @activity.defn(name="campaigns_send")
    async def campaigns_send(self, control: dict) -> dict:
        run = await self._active(control["run_id"])
        row_id = UUID(control["message_id"])
        sent = await self.sender.send_row(run, row_id)
        if sent.get("outcome") == "sent":
            row = await self.db.pool.fetchrow(
                """SELECT m.*, e.record_id, k.name AS campaign FROM linkedin_messages m
                   JOIN campaign_enrollments e ON e.id = m.enrollment_id
                   JOIN campaigns k ON k.id = m.campaign_id WHERE m.id = $1""",
                row_id,
            )
            if row is not None:
                async with self.db.pool.acquire() as conn:
                    try:
                        await records.add_event(
                            conn,
                            run.project_id,
                            row["record_id"],
                            kind="messaged",
                            event_key=f"campaign:messaged:{row_id}",
                            occurred_at=row["sent_at"],
                            detail={"member": row["member"], "campaign": row["campaign"]},
                            run_id=run.id,
                        )
                    except records.RecordError as error:
                        if error.code != "record_gone":
                            raise
        return {key: sent[key] for key in ("outcome", "wait", "skip", "status") if key in sent}

    async def _report(self, conn, run, sender: str, notes: dict, now: datetime) -> dict:
        """The run's report and its post, counted by outreach_numbers: the last whole days,
        each campaign so far, and the names behind both."""

        zone = ZoneInfo(await requests.founder_timezone(conn, run.project_id))
        today = datetime.combine(now.astimezone(zone).date(), time(), zone)
        last = await conn.fetchval(
            """SELECT max(finished_at) FROM workflow_runs
               WHERE project_id = $1 AND executor = $2 AND status = 'succeeded' AND id <> $3
                 AND project_workflow_id IS NOT DISTINCT FROM $4 AND finished_at < $5
                 AND COALESCE(NULLIF(input->>'account', ''), started_by_clerk_user_id) = $6""",
            run.project_id,
            self.key,
            run.id,
            run.project_workflow_id,
            today,
            sender,
        )
        first_day, last_day = cr.report_days(last, now, zone)
        since = datetime.combine(first_day, time(), zone)
        reached = await numbers.contacts(conn, run.project_id, sender=sender)
        written = await numbers.messages(conn, run.project_id, since, today, sender=sender)
        read = await numbers.reads(conn, run.project_id, sender)
        counts: dict[str, int | None] = {**numbers.period(reached, written, since, today)}
        counts["accepted"] = numbers.measured(counts["accepted"], read["accepts"], today)
        counts["replied"] = numbers.measured(counts["replied"], read["inbox"], today)
        listed = [c for c in await campaigns.listed(conn, run.project_id) if c["sender"] == sender]
        listed.reverse()
        rows = cr.table_rows(listed, reached, now) if listed or reached else []
        line = cr.day_line(cr.days_words(first_day, last_day), counts) if reached else None
        details = await self._details(conn, run, listed, reached, written, since, now)
        return {
            "document": cr.render(line, rows, notes, details, now=now, zone=zone),
            "summary": cr.summary(line, rows, notes, details),
        }

    async def _details(
        self, conn, run, listed, reached, written, since: datetime, now: datetime
    ) -> dict[str, list[dict]]:
        """Who is behind the report's numbers, by name, and who the run touched. Replies run up
        to now, so a new one never waits a day."""

        def named(rows) -> list[dict]:
            return [dict(row) for row in rows]

        name = (
            "(SELECT value_text FROM record_values v WHERE v.record_id = r.id AND v.field = 'name')"
        )
        titles = {c["id"]: c["name"] for c in listed}
        people = {c["person"]: c["name"] or "Someone" for c in reached}

        def of(row: dict, reason: str = "", url: str | None = None) -> dict:
            where = titles.get(row["campaign_id"], "another campaign")
            return {
                "name": people.get(row["person"], "Someone"),
                "campaign": where if row["campaign_id"] else "outside a campaign",
                "reason": reason,
                "url": url,
            }

        today = datetime.combine(now.astimezone(since.tzinfo).date(), time(), since.tzinfo)
        accepted = [
            of(c) for c in reached if c["accepted_at"] and since <= c["accepted_at"] < today
        ]
        both = {"tin": "by Tin", "hand": "by hand"}
        messaged = list(
            {
                (m["person"], m["by"]): of(m, both[m["by"]]) for m in written if m["at"] >= since
            }.values()
        )
        answered = sorted(
            (c for c in reached if c["replied_at"] and since <= c["replied_at"] <= now),
            key=lambda c: c["replied_at"],
        )
        became = {
            row["id"]: row
            for row in await conn.fetch(
                "SELECT id, lead_status, "
                # A teammate's own note stays in Tin: the post goes to the client's channel.
                "CASE WHEN status_set_by_kind = 'run' THEN status_note ELSE '' END AS status_note "
                "FROM records WHERE id = ANY($1::uuid[])",
                [c["person"] for c in answered],
            )
        }
        replies = []
        for c in answered:
            row = became.get(c["person"])
            words = STANDS.get(row["lead_status"] if row else "", "")
            if row and row["status_note"]:
                words += f" {row['status_note']}"
            if c["replied_at"] >= today:
                words = f"Today. {words}"
            replies.append(of(c, words.strip(), c["reply_url"]))
        enrolled = await conn.fetch(
            f"""SELECT COALESCE({name}, 'Someone') AS name, k.name AS campaign, e.reason
                FROM campaign_enrollments e JOIN campaigns k ON k.id = e.campaign_id
                JOIN records r ON r.id = e.record_id
                WHERE e.project_id = $1 AND e.enrolled_by = $2
                ORDER BY e.enrolled_at""",  # noqa: S608 - constant SQL
            run.project_id,
            str(run.id),
        )
        passed = await conn.fetch(
            f"""SELECT COALESCE({name}, 'Someone') AS name, p.reason FROM campaign_passes p
                JOIN records r ON r.id = p.record_id
                WHERE p.project_id = $1 AND p.run_id = $2 ORDER BY p.decided_at""",  # noqa: S608
            run.project_id,
            run.id,
        )
        kept = [
            *await self._kept(run, "skipped:requests"),
            *await self._kept(run, "skipped:messages"),
        ]
        skipped = []
        if kept:
            names = {
                str(row["id"]): row["name"]
                for row in await conn.fetch(
                    f"SELECT r.id, COALESCE({name}, 'Someone') AS name FROM records r "  # noqa: S608
                    "WHERE r.id = ANY($1::uuid[])",
                    [UUID(item["record_id"]) for item in kept],
                )
            }
            skipped = [
                {"name": names.get(item["record_id"], "Someone"), "reason": item["reason"]}
                for item in kept
            ]
        return {
            "accepted": accepted,
            "replies": replies,
            "messaged": messaged,
            "enrolled": named(enrolled),
            "passed": named(passed),
            "skipped": skipped,
        }

    @activity.defn(name="campaigns_publish")
    async def campaigns_publish(self, control: dict) -> None:
        run = await self._active(control["run_id"])
        notes = dict(control["notes"])
        sender = account_of(run)
        path = cr.report_path(sender)
        await self._progress(run.id, "publish", 5, STEPS, "Writing the campaigns' numbers")
        project = await self.db.get_project(run.project_id)
        key = f"{run.id}:{self.prefix}:files"
        async with self.db.effect_lock(key, self.key) as (conn, receipt):
            if receipt and receipt.status == "completed":
                publication = receipt.result
            else:
                async with self.db.project_state_lock(conn, project.id):
                    saved = (receipt.result or {}) if receipt else {}
                    documents = saved.get("documents")
                    line = saved.get("headline")
                    brief = saved.get("run_summary")
                    intent = saved.get("publication")
                    if not isinstance(documents, dict):
                        if receipt is None:
                            await self.db.start_effect(conn, execution_key=key, operation=self.key)
                        # What a run that ended early left lined up is not sent later
                        # under old words: tomorrow's run writes it again.
                        await messages.lapse(conn, run.id)
                        notes["sent"] = await conn.fetchval(
                            "SELECT count(*) FROM linkedin_messages "
                            "WHERE run_id = $1 AND status = 'sent'",
                            run.id,
                        )
                        report = await self._report(conn, run, sender, notes, datetime.now(UTC))
                        documents = {path: report["document"]}
                        line = cr.sentence(notes)
                        brief = run_summaries.parse(report["summary"])
                        await self.db.save_effect_progress(
                            conn,
                            execution_key=key,
                            result={
                                "documents": documents,
                                "headline": line,
                                "run_summary": brief,
                            },
                        )
                        intent = None

                    async def save_intent(value):
                        await self.db.save_publication_intent(conn, execution_key=key, intent=value)

                    async def validate_active():
                        await self._active(run.id, conn=conn)

                    revision = await publish_artifacts(
                        storage=self.storage,
                        repo_id=project.state_repo_id,
                        branch=project.canonical_branch,
                        documents={name: text.encode() for name, text in documents.items()},
                        paths={"report": path},
                        limits={"report": cr.REPORT_LIMIT},
                        message=f"{self.key} {run.id} [{key}]",
                        intent=intent,
                        save_intent=save_intent,
                        validate_active=validate_active,
                        # The sender's report: each run replaces the last one.
                        replaceable=frozenset({path}),
                    )
                publication = {
                    "canonical_commit_sha": revision,
                    "artifact_path": path,
                    "headline": line,
                    "run_summary": brief,
                }
                await self.db.complete_effect(conn, execution_key=key, result=publication)
        projection = f"{run.id}:{self.prefix}:projection"
        async with self.db.effect_lock(projection, self.key) as (conn, saved):
            if saved and saved.status == "completed":
                return
            await self.db.start_effect(conn, execution_key=projection, operation=self.key)
            sha, artifact = publication["canonical_commit_sha"], publication["artifact_path"]
            await self.db._complete_readonly_report_projection(
                conn,
                execution_key=projection,
                run_id=run.id,
                canonical_commit_sha=sha,
                artifact_path=artifact,
                artifact_ref=f"code.storage://{project.state_repo_id}@{sha}/{artifact}",
                summary=(publication.get("headline") or "").strip(),
                workflow_key=self.key,
                run_summary=publication.get("run_summary"),
            )


def _json(payload: dict) -> str:
    """What the model reads, as JSON."""

    import json

    return json.dumps(payload, ensure_ascii=False, default=str)


async def _mutuals(conn, project_id: UUID, sender: str, record_ids: list[UUID]) -> dict[UUID, str]:
    """A mutual connection of the sender and each lead, where Tin knows one, for a step's
    `{mutual_name}`."""

    from tin_lite import record_degrees

    found = {}
    for record_id in record_ids:
        name = await record_degrees.mutual_name(conn, project_id, record_id, sender)
        if name:
            found[record_id] = name
    return found
