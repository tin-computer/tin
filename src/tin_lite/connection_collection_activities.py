"""Identifier-only durable orchestration for extension collection."""

from __future__ import annotations

import csv
import io
import logging
import re
from datetime import UTC, datetime
from uuid import UUID

from temporalio import activity
from temporalio.exceptions import ApplicationError

from tin_lite import people_records as records
from tin_lite import record_degrees
from tin_lite.connection_collection import (
    KEY,
    TERMINAL,
    CollectionError,
    account_of,
    canonical_json,
)
from tin_lite.connection_collection_store import CollectionStore, record
from tin_lite.failures import Failure, failure_projection, payload_failure, split_failure_input
from tin_lite.organic_audit_publication import publish_artifacts
from tin_lite.workflow_packages import load_workflow_source

logger = logging.getLogger(__name__)
# People one run writes to People: a runaway guard above what a policy lets a run read (three
# friends of 200 people each). Past it, the people with the most mutual connections are kept.
RECORDED_PEOPLE = 1000


def found_people(pages) -> list[dict]:
    """Each person the pages showed, once: the newest card's words, the most mutual connections
    any card counted, and who connects them to the member: the friends whose connections
    listed them first, then the names on their cards."""

    people: dict[str, dict] = {}
    for page in pages:
        source = page["source"]
        for card in page["records"]:
            person = people.setdefault(
                card["profile_url"],
                {
                    "profile_url": card["profile_url"],
                    "friends": [],
                    "named": [],
                    "mutual_count": 0,
                    "read_at": page["observed_at"],
                },
            )
            if page["observed_at"] >= person["read_at"]:
                person["read_at"] = page["observed_at"]
                for field in ("name", "headline", "location"):
                    person[field] = card.get(field) or person.get(field) or ""
            person["mutual_count"] = max(person["mutual_count"], card.get("mutual_count") or 0)
            # The whole-network view has no friend: its cards alone name who connects them.
            if source.get("friend_url") and source.get("friend_name"):
                person["friends"].append(
                    {"name": source["friend_name"], "profile_url": source.get("friend_url")}
                )
            person["named"].extend(card.get("mutual_names") or [])
    return sorted(people.values(), key=lambda person: -person["mutual_count"])


async def record_people(db, run, pages) -> int:
    """Write the second-degree people a collection found to People, each with the collecting
    member's degree and their mutual connections. Nothing is rated or bought for them: they
    did nothing Tin saw. Returns how many were written."""

    member = account_of(run)
    people = found_people(pages)[:RECORDED_PEOPLE]
    if not people:
        return 0
    written = 0
    async with db.pool.acquire() as conn:
        await records.ensure_fields(conn, run.project_id)
        known = await record_degrees.mutual_records(
            conn, run.project_id, member, [name for person in people for name in person["named"]]
        )
        friends: dict[str, str | None] = {}
        for person in people:
            for friend in person["friends"]:
                url = friend["profile_url"]
                if url and url not in friends:
                    friends[url] = await _known_record(conn, run.project_id, url)
        for person in people:
            try:
                record_id = await records.upsert_person(
                    conn,
                    run.project_id,
                    records.linkedin_identifiers(person["profile_url"]),
                    source=KEY,
                    run_id=run.id,
                )
            except records.RecordError:
                continue
            if record_id is None:
                continue
            values = [
                records.Value(field, person[field], "")
                for field in ("name", "headline", "location")
                if person.get(field)
            ]
            if values:
                await records.set_values(
                    conn, run.project_id, record_id, values, set_by_kind="run", set_by=str(run.id)
                )
            mutuals = [
                {**friend, "record_id": friends.get(friend["profile_url"])}
                for friend in person["friends"]
            ] + person["named"]
            await record_degrees.set_degree(
                conn,
                run.project_id,
                record_id,
                member,
                2,
                source="connections_collect",
                mutual_count=person["mutual_count"],
                mutuals=mutuals,
                read_at=person["read_at"],
                known=known,
            )
            written += 1
    return written


async def _known_record(conn, project_id, profile_url: str) -> str | None:
    """The People record a profile link already names, without making one."""

    try:
        identifiers = records.linkedin_identifiers(profile_url)
    except records.RecordError:
        return None
    return await conn.fetchval(
        """SELECT COALESCE(r.merged_into, r.id)::text FROM record_identifiers i
           JOIN records r ON r.id = i.record_id
           WHERE i.project_id = $1
             AND (i.kind, i.value) IN (SELECT * FROM unnest($2::text[], $3::text[]))
           LIMIT 1""",
        project_id,
        list(identifiers),
        list(identifiers.values()),
    )


def artifacts(job, pages):
    """Deduplicate people, preserve every observed friend path, and bound each JSON read."""
    root = f"connections/{job['run_id']}"
    people, paths = {}, []
    for page in pages:
        source = page["source"]
        for person in page["records"]:
            people.setdefault(person["profile_url"], person)
            paths.append(
                {
                    "person_profile_url": person["profile_url"],
                    "friend_profile_url": source["friend_url"],
                    "friend_name": source["friend_name"],
                    "page": page["page"],
                    "observed_at": page["observed_at"].isoformat(),
                    "degree": "2nd",
                }
            )
    documents = {}
    chunks = []
    for label, rows in [("people", list(people.values())), ("paths", paths)]:
        chunk, number = [], 1
        for row in rows:
            if len(canonical_json([*chunk, row]).encode()) > 60_000 and chunk:
                path = f"{root}/{label}-{number:03}.json"
                documents[path] = canonical_json(chunk).encode()
                chunks.append(path)
                chunk, number = [], number + 1
            chunk.append(row)
        path = f"{root}/{label}-{number:03}.json"
        documents[path] = canonical_json(chunk).encode()
        chunks.append(path)
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(
        [
            "name",
            "profile_url",
            "headline",
            "location",
            "mutual_count",
            "mutual_names",
            "friend_name",
            "friend_profile_url",
            "degree",
            "source_page",
            "observed_at",
        ]
    )

    def safe(value):
        text = str(value)
        return (
            "'" + text
            if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n"))
            else text
        )

    # Most mutual connections first: the people someone you know can introduce. Ties keep the
    # order LinkedIn listed them in.
    for path in sorted(
        paths, key=lambda path: -people[path["person_profile_url"]].get("mutual_count", 0)
    ):
        p = people[path["person_profile_url"]]
        writer.writerow(
            [
                safe(value)
                for value in (
                    p["name"],
                    p["profile_url"],
                    p["headline"],
                    p["location"],
                    p.get("mutual_count", 0),
                    "; ".join(p.get("mutual_names", [])),
                    path["friend_name"],
                    path["friend_profile_url"] or "",
                    "2nd",
                    path["page"],
                    path["observed_at"],
                )
            ]
        )
    documents[f"{root}/connections.csv"] = out.getvalue().encode()
    documents[f"{root}/manifest.json"] = canonical_json(
        {
            "schema": "tin.connections.v1",
            "run_id": str(job["run_id"]),
            "status": job["state"],
            "reason": job["reason"],
            "coverage": job["coverage"],
            "scope": {
                "search": "friends" if job["inputs"]["friends"] else "whole_network",
                "friends": job["inputs"]["friends"],
                "keywords": job["inputs"]["keywords"],
                "location": job["inputs"].get("location", ""),
                "degree": "2nd",
                "evidence": "visible_results_only",
            },
            "limits": job["policy"],
            "people_count": len(people),
            "path_count": len(paths),
            "chunks": chunks,
            "csv": f"{root}/connections.csv",
        }
    ).encode()
    return documents


def _friends(count):
    return "1 friend" if count == 1 else f"{count} friends"


# Friends a run leaves out and goes on without, with the sentence the founder reads.
SKIPPED = {
    "friend_not_prepared": lambda count: (
        f"Skipped {_friends(count)} whose connections Tin couldn't open while Chrome was "
        "closed. Run again with Chrome open to include them."
    ),
    "friend_not_connected": lambda count: (
        f"Skipped {_friends(count)} who {'is' if count == 1 else 'are'} not your LinkedIn "
        f"connection{'' if count == 1 else 's'}."
    ),
}

# What stopped a paused collection before its time ran out, for the run's line. Any other reason
# reads as a plain partial collection.
STOPPED = {
    "rate_limited": "LinkedIn limited searches on this account. Start it again later.",
    "challenge": "LinkedIn needs your attention. Open LinkedIn in Chrome, then start it again.",
    "access_denied": "LinkedIn did not allow this collection.",
    "session_expired": "Reconnect LinkedIn in Integrations, then start it again.",
    "account_changed": (
        "The LinkedIn account changed. Check it in Integrations, then start it again."
    ),
}

FAILURE_FALLBACK = "Connection collection could not finish. Accepted pages were retained."
# Founder wording for the finite codes a collection stops with. Any other code is Tin's own
# state and reads as the fallback.
COLLECTION_REFUSALS = {
    "account_owner_required": Failure(
        "needs_you",
        "Only the person who connected LinkedIn can collect from it. Connect your own "
        "LinkedIn account in Integrations, then start the collection again.",
        action="integrations",
        code="account_owner_required",
    ),
    "browser_unavailable": Failure(
        "needs_you",
        "Tin could not reach Chrome. Open Chrome with LinkedIn signed in and the Tin "
        "extension connected, then start the collection again.",
        action="integrations",
        code="browser_unavailable",
    ),
    "account_busy": Failure(
        "transient",
        "Another collection is using this LinkedIn account. Start this one again when it finishes.",
        code="account_busy",
    ),
    "project_unavailable": Failure(
        "explained", "Project access is no longer available.", code="project_unavailable"
    ),
    "unsupported_collection_contract": Failure(
        "explained",
        "This collection's saved setup is no longer supported. Start a new collection.",
        code="unsupported_collection_contract",
    ),
    "collection_stopped": Failure(
        "explained", "This collection is no longer active.", code="collection_stopped"
    ),
    "unsupported_search_contract": Failure(
        "explained",
        "Tin couldn't read LinkedIn's results page. Any people it had read are saved in Files.",
        code="unsupported_search_contract",
    ),
    "place_unavailable": Failure(
        "transient",
        "LinkedIn's place search was busy, so Tin couldn't look up the location. Start the "
        "collection again in a few minutes.",
        code="place_unavailable",
    ),
    "cloud_failed": Failure(
        "explained",
        "Tin's LinkedIn read stopped before it finished. Any people it had read are saved in "
        "Files. Start the collection again.",
        code="cloud_failed",
    ),
    "collection_failed": Failure(
        "explained",
        "Connection collection failed. Saved results include its coverage and reason.",
        code="collection_failed",
    ),
}


def collection_failure(code: str) -> Failure:
    return COLLECTION_REFUSALS.get(code) or Failure("internal", FAILURE_FALLBACK, code=code)


def founder_cause(passed: dict | None) -> dict | None:
    """A passed cause whose text is a bare CollectionError code (an older history, or one
    raised outside prepare) gets its founder sentence, or the fallback for an unknown code."""
    failure = payload_failure(passed)
    if failure is None or not re.fullmatch(r"[a-z][a-z_]*", failure.message):
        return passed
    mapped = collection_failure(failure.message)
    cause = {**passed, "reason": mapped.message, "kind": mapped.kind}
    cause.pop("action", None)
    if mapped.action:
        cause["action"] = mapped.action
    return cause


class CollectionActivities:
    def __init__(self, *, database, storage, settings, cloud=None, cipher=None):
        self.cloud, self.cipher = cloud, cipher
        self.db, self.storage = database, storage
        self.store = CollectionStore(database, settings)

    async def run(self, run_id):
        run = await self.db.get_run(UUID(run_id))
        if (
            not run
            or run.executor != KEY
            or run.status.value in {"failed", "stopped", "superseded"}
        ):
            raise CollectionError("collection_stopped")
        return run

    @activity.defn(name="collection_prepare")
    async def prepare(self, run_id: str):
        try:
            run = await self.run(run_id)
            workflow = await self.db.get_workflow(run.workflow_id)
            source = await load_workflow_source(
                storage=self.storage,
                repo_id=workflow.definition_repo_id,
                commit_sha=run.definition_commit_sha,
                definition_path=workflow.definition_path,
            )
            if source.definition.get("executor") != KEY:
                raise CollectionError("unsupported_collection_contract")
            await self.store.prepare(run, source.definition.get("collection_policy"))
            await self.db.mark_run_running(run.id)
        except CollectionError as exc:
            # The message stays the finite code; the details carry what the founder reads.
            raise ApplicationError(
                exc.code, collection_failure(exc.code).details(), non_retryable=True
            ) from None

    @activity.defn(name="collection_poll")
    async def poll(self, run_id: str) -> bool:
        run = await self.run(run_id)
        await self.store.activate_cloud(run.id)
        pending = await self.db.pool.fetchrow(
            "SELECT * FROM connection_collection_jobs WHERE run_id=$1", run.id
        )
        if pending and (
            pending["state"] == "cloud_ready"
            or (pending["state"] == "collecting" and pending["execution_mode"] == "cloud")
        ):
            from tin_lite.connection_collection_cloud import step

            await step(self.store, self.cloud, self.cipher, run.id)
        async with self.store.locked(run.id) as (conn, job):
            if job["deadline"] <= datetime.now(UTC) and job["state"] not in TERMINAL:
                row = await conn.fetchrow(
                    """UPDATE connection_collection_jobs SET state='partial',
                    reason=CASE WHEN waiting_deadline IS NOT NULL AND collection_started_at IS NULL
                    THEN 'browser_wait_expired'
                    WHEN state='paused' AND reason=ANY($2::text[]) THEN reason
                    ELSE 'time_limit' END,
                    generation=generation+1,lease_hash=NULL,lease_expires_at=NULL
                    WHERE run_id=$1 RETURNING *""",
                    run.id,
                    list(STOPPED),
                )
                job = record(row)
            if job["state"] in TERMINAL:
                return True
            count = await conn.fetchval(
                "SELECT count(*) FROM connection_collection_pages WHERE run_id=$1", run.id
            )
        summary = {
            "waiting_browser": "Waiting for your browser. Open Chrome with LinkedIn signed in.",
            "paused": "Collection paused. Check LinkedIn in Integrations.",
            "handoff_pending": "Waiting to continue in Chrome. Your saved pages are kept.",
        }.get(
            job["state"],
            f"Collecting connections. {count} {'page' if count == 1 else 'pages'} saved.",
        )
        if job["state"] == "paused" and not job["inputs"]["friends"]:
            summary = (
                "Searching your whole network needs cloud collection. Check that cloud "
                "collection is allowed in LinkedIn settings, then resume."
            )
        if job["state"] == "waiting_browser" and job["reason"] == "cloud_unavailable":
            summary = (
                "Cloud collection is unavailable. Tin will collect in Chrome; "
                "keep Chrome open and awake."
            )
        reasons = {
            "local_permission_required": "Allow browser backup in LinkedIn settings to continue.",
            "cloud_permission_required": "Allow cloud collection in LinkedIn settings.",
            "browser_preparation_required": (
                "Preparing the LinkedIn search in Chrome."
                if job["state"] == "collecting"
                else "Waiting for Chrome to prepare the LinkedIn search."
            ),
            "browser_unavailable": (
                "Tin could not read the LinkedIn page. Refresh it in Chrome, then retry."
            ),
            "session_expired": "Reconnect LinkedIn in Integrations to continue.",
            "location_not_found": (
                "LinkedIn found no place by that name. Start again with another location, such "
                "as a city or a country."
            ),
            "account_changed": "The LinkedIn account changed. Check the account in Integrations.",
            "challenge": "LinkedIn needs your attention. Open LinkedIn in Chrome.",
            "rate_limited": "LinkedIn asked us to wait. Saved pages are kept.",
            "access_denied": "LinkedIn did not allow this collection. Saved pages are kept.",
        }
        summary = reasons.get(job["reason"], summary)
        # Earlier extensions reported missing page identity as an expired login.
        # A local page read does not establish that the saved cloud session expired.
        if job["reason"] == "session_expired" and job["execution_mode"] == "local":
            summary = (
                "Tin could not confirm the account on the LinkedIn page. "
                "Refresh it in Chrome, then retry."
            )
        await self.db.project_run_progress(
            run_id=run.id, mode="indeterminate", step="collect", summary=summary
        )
        return False

    @activity.defn(name="collection_publish")
    async def publish(self, run_id: str):
        run = await self.run(run_id)
        if run.status.value == "succeeded":
            return
        async with self.store.locked(run.id) as (conn, job):
            if job["state"] not in TERMINAL:
                raise CollectionError("collection_active")
            pages = [
                record(row)
                for row in await conn.fetch(
                    "SELECT * FROM connection_collection_pages WHERE run_id=$1 ORDER BY "
                    "friend_index,page",
                    run.id,
                )
            ]
        documents = artifacts(job, pages)
        project = await self.db.get_project(run.project_id)
        key = f"collection:{run.id}:publish"
        async with self.db.effect_lock(key, KEY) as (conn, receipt):
            if receipt and receipt.status == "completed":
                revision = receipt.result["canonical_commit_sha"]
            else:
                await self.db.start_effect(conn, execution_key=key, operation=KEY)

                async def save_intent(intent):
                    await self.db.save_publication_intent(conn, execution_key=key, intent=intent)

                async def validate_active():
                    current = await self.db.get_run(run.id, conn=conn)
                    await self.store.access(conn, run.project_id, run.started_by_clerk_user_id)
                    if current.status.value not in {"pending", "running"}:
                        raise CollectionError("collection_stopped")

                async with self.db.project_state_lock(conn, project.id):
                    revision = await publish_artifacts(
                        storage=self.storage,
                        repo_id=project.state_repo_id,
                        branch=project.canonical_branch,
                        documents=documents,
                        paths={p: p for p in documents},
                        limits={p: 8_000_000 if p.endswith(".csv") else 64_000 for p in documents},
                        message=f"{KEY} {run.id} [{key}]",
                        intent=(receipt.result or {}).get("publication") if receipt else None,
                        save_intent=save_intent,
                        validate_active=validate_active,
                    )
                await self.db.complete_effect(
                    conn, execution_key=key, result={"canonical_commit_sha": revision}
                )
        if job["state"] == "failed":
            # Keep the diagnostic and any accepted rows discoverable without reporting
            # a failed collection as a successful run.
            await self.db.pool.execute(
                """UPDATE workflow_runs SET canonical_commit_sha=$2,artifact_ref=$2,
                artifact_path=$3 WHERE id=$1 AND status IN ('pending','running')""",
                run.id,
                revision,
                f"connections/{run.id}/manifest.json",
            )
            reason = job["reason"] or "collection_failed"
            failed = COLLECTION_REFUSALS.get(reason) or collection_failure("collection_failed")
            # Operators read which check stopped it, the founder what it means for them.
            missed = job["coverage"].get(str(job["friend_index"]), {}).get("detail")
            await self.db.project_failure(
                run_id=run.id,
                error_message=failed.message,
                error_kind=failed.kind,
                error_detail=f"LinkedIn collection: {reason}" + (f" ({missed})" if missed else ""),
            )
            await self.release(run.id)
            raise ApplicationError("collection_failed", failed.details(), non_retryable=True)
        try:
            # A collection that didn't reach People still delivers its files.
            await record_people(self.db, run, pages)
        except Exception as error:  # noqa: BLE001
            logger.warning("A collection's people weren't written: %s", type(error).__name__)
        people_count = len({person["profile_url"] for page in pages for person in page["records"]})
        summary = f"Collected {people_count} people. Results are in Files."
        reasons = [value["reason"] for value in job["coverage"].values()]
        skipped = {key: reasons.count(key) for key in SKIPPED if key in reasons}
        if job["state"] != "completed":
            summary = f"Partial collection: {people_count} people saved. " + STOPPED.get(
                job["reason"], "Collection stopped before all results were read."
            )
        if skipped and all(r == "visible_results_exhausted" or r in SKIPPED for r in reasons):
            # Every friend was read to the end or left out for a named reason: say which.
            summary = f"Collected {people_count} people."
        for key, count in skipped.items():
            summary += " " + SKIPPED[key](count)
        await self.db.project_run_progress(
            run_id=run.id,
            mode="indeterminate",
            step="collect",
            summary=summary,
        )
        await self.db.project_success(
            run_id=run.id,
            canonical_commit_sha=revision,
            artifact_ref=revision,
            artifact_path=f"connections/{run.id}/manifest.json",
        )
        await self.release(run.id)

    @activity.defn(name="collection_failure")
    async def failure(self, value: str | dict):
        run_id, passed = split_failure_input(value)
        identifier = UUID(run_id)
        await self.db.pool.execute(
            """UPDATE connection_collection_jobs SET state='failed',
            generation=generation+1,lease_hash=NULL,lease_expires_at=NULL,reason='collection_failed'
            WHERE run_id=$1 AND state NOT IN ('completed','partial','stopped','failed')""",
            identifier,
        )
        await self.release(identifier)
        # A job that failed while publishing already recorded its own message; the run keeps it.
        await self.db.project_failure(
            run_id=identifier, **failure_projection(founder_cause(passed), FAILURE_FALLBACK)
        )

    async def release(self, run_id):
        job = await self.db.pool.fetchrow(
            "SELECT * FROM connection_collection_jobs WHERE run_id=$1", run_id
        )
        clean = not job or job["cloud_deadline"] is None or job["cloud_cleanup_confirmed"]
        if not clean and job["cloud_sandbox_id"] and self.cloud:
            try:
                import asyncio

                async with asyncio.timeout(20):
                    await self.cloud.cleanup(job["cloud_sandbox_id"])
                clean = True
            except Exception:
                # Keep the account locked while cleanup remains unconfirmed.
                clean = False
        if clean:
            await self.db.pool.execute(
                "DELETE FROM connection_collection_account_leases WHERE run_id=$1", run_id
            )
        await self.db.pool.execute(
            """UPDATE integration_connections SET credential_ciphertext=NULL,
            credential_key_version=NULL,configuration=configuration-'cloud_run_id'
            WHERE provider_key='network.linkedin' AND configuration->>'cloud_run_id'=$1""",
            str(run_id),
        )
