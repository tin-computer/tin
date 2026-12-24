"""Continuing, project-bound collection permission and encrypted session lifecycle."""

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from tin_lite.connection_collection import (
    MODES,
    Actor,
    CollectionError,
    canonical_json,
    cloud_ready,
)
from tin_lite.connection_collection_store import document

logger = logging.getLogger(__name__)

CONSENT_VERSION = 1
# Session cookies without a declared expiration_date are kept for one day until verified again.
SESSION_COOKIE_DAYS = 1
KEEPALIVE_INTERVAL = timedelta(hours=24)
KEEPALIVE_RETRY_AFTER = timedelta(hours=6)
KEEPALIVE_SOON_WINDOW = timedelta(hours=12)
KEEPALIVE_EXTEND_DAYS = 7
KEEPALIVE_LOOP_SECONDS = 900
KEEPALIVE_BATCH_LIMIT = 20
KEEPALIVE_DELAY_SECONDS = 2.0
KEEPALIVE_RECONNECT_ERRORS = frozenset({"session_expired", "account_changed", "challenge"})
# SQL for the configuration of a connection that lost its saved session. session_lost_at is when
# a working one was lost; marking the connection again keeps the first time, so an ops alert
# (ops_watch.linkedin_dropped) is posted once per saved session.
# Statements take it as :session_lost, so each stays one literal the WHERE check can read.
SESSION_LOST = """configuration || '{"session_state":"reconnect"}'::jsonb
            || CASE WHEN configuration->>'session_state'='available'
                    THEN jsonb_build_object('session_lost_at',now()) ELSE '{}'::jsonb END"""


def _li_at_expiry(raw_cookies, now: datetime) -> tuple[datetime, bool]:
    """Derive the stored session's expiry from the chosen www.linkedin.com li_at cookie.

    Returns (expiry, has_cookie_expiry). Persistent li_at cookies keep their own expiry;
    session-only cookies without expiration_date default to SESSION_COOKIE_DAYS.
    """
    from tin_lite.linkedin_session import COOKIE_DOMAINS

    chosen = None
    best_rank = None
    for cookie in raw_cookies:
        if cookie.get("name") != "li_at":
            continue
        domain = cookie.get("domain")
        if domain not in COOKIE_DOMAINS or cookie.get("path") != "/":
            continue
        rank = COOKIE_DOMAINS.index(domain)
        if best_rank is None or rank < best_rank:
            best_rank = rank
            chosen = cookie
    if chosen is None:
        raise CollectionError("invalid_session")
    stamp = chosen.get("expiration_date")
    if type(stamp) not in {int, float}:
        return now + timedelta(days=SESSION_COOKIE_DAYS), False
    try:
        return datetime.fromtimestamp(stamp, UTC), True
    except (ValueError, OverflowError, OSError):
        raise CollectionError("invalid_session") from None


def permission(configuration):
    value = document(configuration).get("collection_permission", {})
    return value if value.get("version") == CONSENT_VERSION else {}


def named(config: dict, facts: dict) -> None:
    """Give the connection the member's LinkedIn name when it has none. Tin for Chrome doesn't
    always send one, and LinkedIn analytics matches a founder's account to it by name."""

    actor = config.get("actor")
    if facts.get("name") and isinstance(actor, dict) and not actor.get("name"):
        config["actor"] = {**actor, "name": facts["name"]}


def setup_choice(value):
    if not isinstance(value, dict) or set(value) != {"actor", "mode", "consent_version"}:
        raise CollectionError("invalid_setup")
    if (
        type(value["consent_version"]) is not int
        or value["consent_version"] != CONSENT_VERSION
        or value["mode"] not in MODES
    ):
        raise CollectionError("invalid_setup")
    return {
        "actor": Actor.model_validate(value["actor"]).model_dump(),
        "mode": value["mode"],
        "version": CONSENT_VERSION,
        "confirmed_at": datetime.now(UTC).isoformat(),
    }


def usable(configuration, now=None):
    config = document(configuration)
    grant = permission(config)
    if not grant or grant["mode"] == "local_only" or config.get("session_state") != "available":
        return False
    try:
        return datetime.fromisoformat(config["session_expires_at"]) > (now or datetime.now(UTC))
    except (KeyError, TypeError, ValueError):
        return False


def status(configuration, settings):
    config = document(configuration)
    grant = permission(config)
    return {
        "permission": grant,
        "cloud_available": cloud_ready(settings),
        "session_available": usable(config),
        "session_expires_at": config.get("session_expires_at"),
        "session_generation": config.get("session_generation"),
        "session_state": config.get("session_state", "missing"),
    }


async def default_inputs(database, project_id, inputs, *, member):
    """Apply the saved choice of the account the run reads (the member's own, or the member
    named by `account`) only to new configurations with no explicit mode."""
    if "execution" in inputs:
        return inputs
    account = inputs.get("account")
    owner = account if isinstance(account, str) and account else member
    configuration = await database.pool.fetchval(
        "SELECT configuration FROM integration_connections WHERE project_id=$1 "
        "AND provider_key='network.linkedin' AND connected_by_clerk_user_id=$2",
        project_id,
        owner,
    )
    mode = permission(configuration).get("mode") if configuration else None
    if owner != member and mode == "local_only":
        # Their Chrome isn't the starter's: leave the mode for check_account to refuse.
        mode = None
    return {**inputs, "execution": mode} if mode in MODES else inputs


# What a member reads when the account they picked can't run their job.
NOT_A_MEMBER = "That LinkedIn account isn't a member of this project. Choose a current member."
NOT_CONNECTED = (
    "That member hasn't connected their LinkedIn on this project. Ask them to connect it under "
    "Integrations with cloud reading on, or leave the account empty to use yours."
)
NO_CLOUD = (
    "That member's LinkedIn reads only in their own Chrome. Ask them to turn on cloud reading "
    "on the LinkedIn card, or leave the account empty to use yours."
)
CLOUD_ONLY = (
    "Another member's LinkedIn runs in the cloud: local collection needs their own Chrome. "
    "Choose Cloud only or Cloud preferred."
)


async def check_account(database, project_id, starter: str, inputs: dict) -> None:
    """Refuse a run that names another member's LinkedIn it can't use. Any member may pick any
    other member's connected LinkedIn on the same project; it runs in the cloud with that
    member's saved session, under the cloud permission they chose. No account, or the starter's
    own, changes nothing."""
    from tin_lite.workflow_inputs import WorkflowInputError

    account = inputs.get("account")
    if account is None or account == starter:
        return
    if not isinstance(account, str) or not account:
        raise WorkflowInputError(NOT_A_MEMBER)
    if not await database.has_project_access(project_id=project_id, clerk_user_id=account):
        raise WorkflowInputError(NOT_A_MEMBER)
    row = await database.pool.fetchrow(
        "SELECT status,configuration FROM integration_connections WHERE project_id=$1 "
        "AND provider_key='network.linkedin' AND connected_by_clerk_user_id=$2",
        project_id,
        account,
    )
    if row is None or row["status"] != "connected":
        raise WorkflowInputError(NOT_CONNECTED)
    if permission(row["configuration"]).get("mode") in (None, "local_only"):
        raise WorkflowInputError(NO_CLOUD)
    if inputs.get("execution", "cloud_only") == "local_only":
        raise WorkflowInputError(CLOUD_ONLY)


async def linkedin_accounts(database, project_id, viewer: str, names=None) -> list[dict]:
    """The LinkedIn accounts a member can pick for `account`: every current project member who
    connected their LinkedIn here, the viewer's own first. `cloud` says whether it can run
    another member's job now (cloud reading on, a live saved session); `names` maps members to
    first names, from their Tin accounts."""

    rows = await database.pool.fetch(
        """SELECT c.connected_by_clerk_user_id AS member,c.configuration,
                  c.external_account_label
           FROM integration_connections c
           JOIN project_memberships m ON m.project_id=c.project_id
                AND m.clerk_user_id=c.connected_by_clerk_user_id
           WHERE c.project_id=$1 AND c.provider_key='network.linkedin'
             AND c.status='connected'
           ORDER BY c.created_at, c.connected_by_clerk_user_id""",
        project_id,
    )
    accounts = [
        {
            "account": row["member"],
            "name": (names or {}).get(row["member"]),
            "linkedin": row["external_account_label"],
            "you": row["member"] == viewer,
            "cloud": usable(row["configuration"]),
        }
        for row in rows
    ]
    return sorted(accounts, key=lambda item: not item["you"])


def renamed_actor(actor: dict, key: str) -> dict:
    """The account as Tin for Chrome now names it: a profile link, or the profile photo's marker
    when the page shows no link. The display name stays."""

    url = key if key.startswith("https://www.linkedin.com/in/") else None
    return {**actor, "key": key, "profile_url": url}


class CollectionConnection:
    def __init__(self, store, cipher=None, *, verify=None):
        from tin_lite.linkedin_session import check_account

        self.verify = verify or check_account
        self.store, self.db, self.settings, self.cipher = store, store.db, store.settings, cipher

    async def device_status(self, project_id, bearer):
        async with self.db.pool.acquire() as conn, conn.transaction():
            device = await self.store.device(conn, bearer, project_id)
            config = await conn.fetchval(
                "SELECT configuration FROM integration_connections WHERE id=$1",
                device["connection_id"],
            )
            await conn.execute(
                "UPDATE connection_extension_devices SET last_seen_at=now() WHERE id=$1",
                device["id"],
            )
            return status(config, self.settings)

    async def save_session(self, project_id, bearer, value):
        from tin_lite.linkedin_session import validate_session

        if not cloud_ready(self.settings) or self.cipher is None:
            raise CollectionError("cloud_unavailable")
        if not isinstance(value, dict) or set(value) != {
            "actor_key",
            "session",
            "query_id",
            "expected_generation",
        }:
            raise CollectionError("invalid_session")
        from tin_lite.connection_collection import CollectionSource

        query_id = CollectionSource.query_valid(value["query_id"])
        session = validate_session(value["session"])
        now = datetime.now(UTC)
        expiry, has_cookie_expiry = _li_at_expiry(value["session"]["cookies"], now)
        if expiry <= now + timedelta(minutes=1):
            raise CollectionError("session_expired")
        async with self.db.pool.acquire() as conn, conn.transaction():
            await conn.fetchval("SELECT id FROM projects WHERE id=$1 FOR UPDATE", project_id)
            device = await self.store.device(conn, bearer, project_id)
            row = await conn.fetchrow(
                "SELECT * FROM integration_connections WHERE id=$1 FOR UPDATE",
                device["connection_id"],
            )
            config = document(row["configuration"])
            grant = permission(config)
            if not grant or grant["mode"] == "local_only":
                raise CollectionError("cloud_permission_required")
            # The member ID recorded with the last saved session, when there is one. Tin for
            # Chrome names the account by its profile link or photo, which can change; the ID
            # can't, so a new link or photo with the same ID is still this member.
            known = self._known_member(project_id, row)
            renamed = (
                value["actor_key"] != device["actor"]["key"]
                or value["actor_key"] != grant["actor"]["key"]
            )
            if renamed and not known:
                raise CollectionError("account_changed")
            if value["expected_generation"] != config.get("session_generation"):
                raise CollectionError("session_superseded")
            # A running attempt pins its exact credential. Refresh only between attempts.
            if await conn.fetchval(
                "SELECT EXISTS(SELECT 1 FROM connection_collection_jobs WHERE connection_id=$1 "
                "AND state NOT IN ('completed','partial','failed','stopped') "
                "AND (lease_expires_at>now() OR (cloud_deadline IS NOT NULL "
                "AND NOT cloud_cleanup_confirmed)))",
                row["id"],
            ):
                raise CollectionError("collection_active")
            # This fixed read checks the transferred login, not a submitted account label.
            # Keep the connection lock until storage commits so replacement cannot race it.
            actor = (
                renamed_actor(device["actor"], value["actor_key"]) if renamed else device["actor"]
            )
            facts: dict = {}
            member = await self.verify(
                session, {**actor, "member": known} if known else device["actor"], facts=facts
            )
            if facts.get("premium") is not None:
                # Without Premium, LinkedIn lists only a member's latest few profile viewers.
                config["premium"] = facts["premium"]
            if renamed:
                # The same member under a new link or photo: everything that names the account
                # follows it.
                await conn.execute(
                    "UPDATE connection_extension_devices SET actor=$2::jsonb WHERE id=$1",
                    device["id"],
                    canonical_json(actor),
                )
                grant["actor"] = actor
                config["collection_permission"] = grant
                if isinstance(config.get("actor"), dict):
                    config["actor"] = {**config["actor"], **actor}
            named(config, facts)
            if member:
                actor = {**actor, "member": member}
            generation = str(uuid4())
            sealed = {
                "version": 2,
                "generation": generation,
                "session": session,
                "actor": actor,
                "device_id": str(device["id"]),
                "query_id": query_id,
                "expires_at": expiry.isoformat(),
                **({"li_at_expires_at": expiry.isoformat()} if has_cookie_expiry else {}),
            }
            config.update(
                {
                    "session_generation": generation,
                    "session_expires_at": expiry.isoformat(),
                    "session_state": "available",
                    "session_refreshed_at": now.isoformat(),
                    "session_verified_at": datetime.now(UTC).isoformat(),
                }
            )
            config.pop("cloud_run_id", None)
            config.pop("session_keepalive_attempted_at", None)
            await conn.execute(
                "UPDATE integration_connections SET "
                "credential_ciphertext=$2,credential_key_version=$3,"
                "configuration=$4::jsonb,updated_at=now() WHERE id=$1",
                row["id"],
                self.cipher.encrypt(
                    canonical_json(sealed), context=f"credential:{project_id}:network.linkedin"
                ),
                self.cipher.version,
                canonical_json(config),
            )
            return status(config, self.settings)

    def _known_member(self, project_id, row) -> str | None:
        """The member ID sealed with the connection's last saved session, if any."""

        if not row["credential_ciphertext"]:
            return None
        try:
            sealed = json.loads(
                self.cipher.decrypt(
                    row["credential_ciphertext"],
                    context=f"credential:{project_id}:network.linkedin",
                )
            )
        except Exception:  # noqa: BLE001 — an unreadable old credential names no member
            return None
        member = (sealed.get("actor") or {}).get("member") if isinstance(sealed, dict) else None
        return member if isinstance(member, str) and member else None

    async def preferences(self, project_id, user, value):
        choice = setup_choice(value)
        async with self.db.pool.acquire() as conn, conn.transaction():
            await self.store.access(conn, project_id, user)
            await conn.fetchval("SELECT id FROM projects WHERE id=$1 FOR UPDATE", project_id)
            # Match run operations' job-before-connection lock order when revoking.
            await conn.fetch(
                "SELECT run_id FROM connection_collection_jobs WHERE project_id=$1 "
                "AND state NOT IN ('completed','partial','failed','stopped') "
                "ORDER BY run_id FOR UPDATE",
                project_id,
            )
            # Each member sets the choice on their own LinkedIn connection.
            row = await conn.fetchrow(
                "SELECT * FROM integration_connections WHERE project_id=$1 AND "
                "provider_key='network.linkedin' AND connected_by_clerk_user_id=$2 FOR UPDATE",
                project_id,
                user,
            )
            if not row or row["connected_by_clerk_user_id"] != user or row["status"] != "connected":
                raise CollectionError("account_owner_required")
            config = document(row["configuration"])
            if config.get("actor", {}).get("key") != choice["actor"]["key"]:
                raise CollectionError("account_changed")
            choice["actor"] = config["actor"]
            config["collection_permission"] = choice
            revoke = choice["mode"] == "local_only"
            if revoke:
                for key in (
                    "session_generation",
                    "session_expires_at",
                    "session_refreshed_at",
                    "session_verified_at",
                    "session_keepalive_attempted_at",
                    "cloud_run_id",
                ):
                    config.pop(key, None)
                config["session_state"] = "missing"
            await conn.execute(
                "UPDATE integration_connections SET configuration=$2::jsonb,"
                "credential_ciphertext=CASE WHEN $3 THEN NULL ELSE credential_ciphertext END,"
                "credential_key_version=CASE WHEN $3 THEN NULL ELSE "
                "credential_key_version END,updated_at=now() WHERE id=$1",
                row["id"],
                canonical_json(config),
                revoke,
            )
            if revoke:
                await conn.execute(
                    "UPDATE connection_collection_jobs SET "
                    "state='paused',reason='cloud_permission_required',"
                    "generation=generation+1,lease_hash=NULL,lease_expires_at=NULL "
                    "WHERE connection_id=$1 AND cloud_transport IN ('http_v1','http_v2') "
                    "AND state NOT IN ('completed','partial','failed','stopped')",
                    row["id"],
                )
            return status(config, self.settings)


async def purge_sessions(database):
    """Erase expired or unauthorized credentials even when no collection is running."""
    await database.pool.execute(
        """UPDATE integration_connections c SET credential_ciphertext=NULL,
        credential_key_version=NULL,
        configuration=:session_lost
        WHERE c.provider_key='network.linkedin' AND c.credential_ciphertext IS NOT NULL
        AND c.configuration->'collection_permission'->>'version'='1'
        AND ((c.configuration->>'session_expires_at')::timestamptz<=now()
          OR c.configuration->'collection_permission'->>'mode'='local_only'
          OR NOT EXISTS (SELECT 1 FROM project_memberships m WHERE m.project_id=c.project_id
                         AND m.clerk_user_id=c.connected_by_clerk_user_id)
          OR NOT EXISTS (SELECT 1 FROM connection_extension_devices d WHERE d.connection_id=c.id
                         AND d.revoked_at IS NULL))""".replace(":session_lost", SESSION_LOST),
    )


async def session_cleanup_loop(database):
    while True:
        try:
            await purge_sessions(database)
        except Exception:  # noqa: BLE001 — cleanup retries on the next pass
            logger.warning("Connection session cleanup will retry.")
        await asyncio.sleep(60)


async def _claim_keepalive(database, now: datetime):
    verified_before = now - KEEPALIVE_INTERVAL
    retry_before = now - KEEPALIVE_RETRY_AFTER
    soon_before = now + KEEPALIVE_SOON_WINDOW
    async with database.pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            """SELECT c.id, c.project_id, c.credential_ciphertext, c.configuration
            FROM integration_connections c
            WHERE c.provider_key='network.linkedin'
              AND c.status='connected'
              AND c.credential_ciphertext IS NOT NULL
              AND c.configuration->'collection_permission'->>'version'='1'
              AND c.configuration->'collection_permission'->>'mode'<>'local_only'
              AND c.configuration->>'session_state'='available'
              AND (c.configuration->>'session_expires_at')::timestamptz>$1
              AND EXISTS (SELECT 1 FROM project_memberships m
                          WHERE m.project_id=c.project_id
                            AND m.clerk_user_id=c.connected_by_clerk_user_id)
              AND EXISTS (SELECT 1 FROM connection_extension_devices d
                          WHERE d.connection_id=c.id AND d.revoked_at IS NULL)
              AND NOT EXISTS (SELECT 1 FROM connection_collection_jobs j
                              WHERE j.connection_id=c.id
                                AND j.state NOT IN ('completed','partial','failed','stopped'))
              AND COALESCE((c.configuration->>'session_keepalive_attempted_at')::timestamptz,
                           to_timestamp(0))<=$3
              AND (
                  COALESCE((c.configuration->>'session_verified_at')::timestamptz,
                           to_timestamp(0))<=$2
                  OR (
                      (c.configuration->>'session_expires_at')::timestamptz<=$4
                      AND COALESCE((c.configuration->>'session_verified_at')::timestamptz,
                                   to_timestamp(0))<=$3
                  )
              )
            ORDER BY COALESCE((c.configuration->>'session_verified_at')::timestamptz,
                              to_timestamp(0)) ASC
            LIMIT 1
            FOR UPDATE OF c SKIP LOCKED""",
            now,
            verified_before,
            retry_before,
            soon_before,
        )
        if not row:
            return None
        await conn.execute(
            """UPDATE integration_connections
            SET configuration=jsonb_set(
                configuration,
                '{session_keepalive_attempted_at}',
                to_jsonb($2::text)
            )
            WHERE id=$1""",
            row["id"],
            now.isoformat(),
        )
        return dict(row)


async def _apply_keepalive_success(
    database,
    cipher,
    *,
    connection_id,
    project_id,
    expected_generation: str,
    sealed: dict,
    member: str | None,
    facts: dict,
    raw_set_cookies: list[str],
    checked_at: datetime,
) -> tuple[bool, bool]:
    from tin_lite.linkedin_session import apply_set_cookies

    updated_session, rotated, li_at_expires_at = apply_set_cookies(
        sealed["session"], raw_set_cookies, now=checked_at
    )
    updated_actor = dict(sealed["actor"])
    if member and not updated_actor.get("member"):
        updated_actor["member"] = member

    current_expiry = datetime.fromisoformat(sealed["expires_at"])
    sealed_li_at_expires_at = sealed.get("li_at_expires_at")
    if li_at_expires_at is not None and li_at_expires_at > checked_at + timedelta(minutes=1):
        new_expiry = li_at_expires_at
        sealed_li_at_expires_at = li_at_expires_at.isoformat()
    elif sealed_li_at_expires_at:
        new_expiry = datetime.fromisoformat(sealed_li_at_expires_at)
    else:
        # Pre-change sessions had an artificial 7-day cap (or a session-only li_at cookie);
        # LinkedIn just accepted this session, so roll its expiry forward.
        new_expiry = max(current_expiry, checked_at + timedelta(days=KEEPALIVE_EXTEND_DAYS))

    updated_sealed = {
        **sealed,
        "session": updated_session,
        "actor": updated_actor,
        "expires_at": new_expiry.isoformat(),
    }
    if sealed_li_at_expires_at is not None:
        updated_sealed["li_at_expires_at"] = sealed_li_at_expires_at

    async with database.pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            "SELECT * FROM integration_connections WHERE id=$1 FOR UPDATE",
            connection_id,
        )
        if not row or row["status"] != "connected" or not row["credential_ciphertext"]:
            return False, False
        current_config = document(row["configuration"])
        grant = permission(current_config)
        if (
            not grant
            or grant["mode"] == "local_only"
            or current_config.get("session_state") != "available"
            or current_config.get("session_generation") != expected_generation
        ):
            return False, False
        if await conn.fetchval(
            "SELECT EXISTS(SELECT 1 FROM connection_collection_jobs WHERE connection_id=$1 "
            "AND state NOT IN ('completed','partial','failed','stopped') "
            "AND (lease_expires_at>now() OR (cloud_deadline IS NOT NULL "
            "AND NOT cloud_cleanup_confirmed)))",
            connection_id,
        ):
            return False, False
        current_config["session_expires_at"] = new_expiry.isoformat()
        current_config["session_verified_at"] = checked_at.isoformat()
        current_config.pop("session_keepalive_attempted_at", None)
        if facts.get("premium") is not None:
            current_config["premium"] = facts["premium"]
        named(current_config, facts)
        await conn.execute(
            "UPDATE integration_connections SET "
            "credential_ciphertext=$2,credential_key_version=$3,"
            "configuration=$4::jsonb,updated_at=now() WHERE id=$1",
            connection_id,
            cipher.encrypt(
                canonical_json(updated_sealed),
                context=f"credential:{project_id}:network.linkedin",
            ),
            cipher.version,
            canonical_json(current_config),
        )
        return True, rotated


async def keepalive_sessions(
    database,
    settings,
    cipher,
    *,
    verify=None,
    now: datetime | None = None,
    limit: int = KEEPALIVE_BATCH_LIMIT,
    delay: float = KEEPALIVE_DELAY_SECONDS,
) -> dict[str, int]:
    """Check due saved LinkedIn sessions with one /voyager/api/me read each, persisting any
    rotated cookies and marking invalidated sessions for reconnect."""
    stats = {"checked": 0, "kept": 0, "rotated": 0, "reconnect": 0, "transient": 0}
    if not cloud_ready(settings) or cipher is None:
        return stats
    if verify is None:
        from tin_lite.linkedin_session import check_account as verify_account

        verify = verify_account

    for index in range(limit):
        current_now = now or datetime.now(UTC)
        claimed = await _claim_keepalive(database, current_now)
        if claimed is None:
            break
        if index > 0 and delay > 0:
            await asyncio.sleep(delay)
        connection_id = claimed["id"]
        project_id = claimed["project_id"]
        config = document(claimed["configuration"])
        expected_generation = config.get("session_generation")
        try:
            sealed = json.loads(
                cipher.decrypt(
                    claimed["credential_ciphertext"],
                    context=f"credential:{project_id}:network.linkedin",
                )
            )
        except Exception:  # noqa: BLE001 — unreadable ciphertext is skipped without crashing
            logger.warning("LinkedIn keep-alive skipped unreadable session %s.", connection_id)
            continue
        if (
            not isinstance(sealed, dict)
            or sealed.get("version") != 2
            or not isinstance(sealed.get("session"), dict)
            or not isinstance(sealed.get("actor"), dict)
            or not expected_generation
            or sealed.get("generation") != expected_generation
        ):
            continue
        stats["checked"] += 1
        facts: dict = {}
        raw_set_cookies: list[str] = []
        try:
            member = await verify(
                sealed["session"],
                sealed["actor"],
                facts=facts,
                set_cookies=raw_set_cookies,
            )
        except CollectionError as exc:
            outcome = exc.code
        except Exception:  # noqa: BLE001 — unexpected errors back off without erasing session
            outcome = "cloud_failed"
        else:
            outcome = "ok"

        if outcome == "ok":
            saved, rotated = await _apply_keepalive_success(
                database,
                cipher,
                connection_id=connection_id,
                project_id=project_id,
                expected_generation=expected_generation,
                sealed=sealed,
                member=member,
                facts=facts,
                raw_set_cookies=raw_set_cookies,
                checked_at=now or datetime.now(UTC),
            )
            if saved:
                stats["kept"] += 1
                if rotated:
                    stats["rotated"] += 1
                    logger.info(
                        "LinkedIn keep-alive rotated cookies for connection %s.", connection_id
                    )
        elif outcome in KEEPALIVE_RECONNECT_ERRORS:
            result = await database.pool.execute(
                """UPDATE integration_connections
                SET credential_ciphertext=NULL,
                    credential_key_version=NULL,
                    configuration=(:session_lost) - 'session_keepalive_attempted_at',
                    updated_at=now()
                WHERE id=$1
                  AND status='connected'
                  AND configuration->>'session_generation'=$2""".replace(
                    ":session_lost", SESSION_LOST
                ),
                connection_id,
                expected_generation,
            )
            if result != "UPDATE 0":
                stats["reconnect"] += 1
                logger.info(
                    "LinkedIn keep-alive marked connection %s for reconnect (%s).",
                    connection_id,
                    outcome,
                )
        else:
            stats["transient"] += 1
            logger.warning(
                "LinkedIn keep-alive will retry connection %s later (%s).",
                connection_id,
                outcome,
            )
    return stats


async def session_keepalive_loop(runtime, settings):
    while True:
        try:
            await keepalive_sessions(
                runtime.database,
                settings,
                getattr(runtime.integrations, "_cipher", None),
            )
        except Exception:  # noqa: BLE001 — one failed pass never stops the next
            logger.warning("Connection session keep-alive will retry.")
        await asyncio.sleep(KEEPALIVE_LOOP_SECONDS)
