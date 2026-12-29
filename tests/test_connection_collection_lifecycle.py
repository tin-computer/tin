"""Continuing consent, encrypted reuse and unattended preparation, using synthetic accounts."""

import csv
import io
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from temporalio.exceptions import ApplicationError
from test_connection_collection import (
    ACTOR,
    FRIEND,
    TOKEN,
    USER,
    cloud_fixture,
    session_envelope,
    source,
)
from test_connection_collection import collection_db as collection_db

from tin_lite.connection_collection import POLICY_V2, CollectionError
from tin_lite.connection_collection_activities import CollectionActivities
from tin_lite.connection_collection_cloud import step
from tin_lite.connection_collection_connection import (
    CollectionConnection,
    keepalive_sessions,
    purge_sessions,
)
from tin_lite.connection_collection_store import document, record, token_hash
from tin_lite.linkedin_session import read_page, resolved_source

QUERY = "voyagerSearchDashClusters." + "a" * 32


def choice(mode="cloud_preferred"):
    return {"actor": ACTOR, "mode": mode, "consent_version": 1}


async def verified(*_, **__):
    return None


async def prepared(db):
    f = await cloud_fixture(db)
    await db.pool.execute(
        "UPDATE connection_collection_jobs SET state='completed' WHERE run_id=$1", f.run.id
    )
    await db.pool.execute(
        "DELETE FROM connection_collection_account_leases WHERE run_id=$1", f.run.id
    )
    f.connection = CollectionConnection(f.store, f.cipher, verify=verified)
    await f.connection.preferences(f.project.id, USER, choice())
    envelope = session_envelope()
    envelope["cookies"][0]["expiration_date"] = (datetime.now(UTC) + timedelta(days=3)).timestamp()
    f.upload = {
        "actor_key": ACTOR["key"],
        "session": envelope,
        "query_id": QUERY,
        "expected_generation": None,
    }
    f.status = await f.connection.save_session(f.project.id, TOKEN, f.upload)
    return f


async def new_run(f, *, friends=None, mode="cloud_preferred", **extra):
    identifier = uuid4()
    inputs = {
        "friends": [FRIEND] if friends is None else friends,
        "keywords": "",
        "execution": mode,
        **extra,
    }
    await f.db.pool.execute(
        """INSERT INTO workflow_runs
        (id,project_id,workflow_id,executor,definition_commit_sha,temporal_workflow_id,thread_id,
         generation,fencing_token,status,started_by_clerk_user_id,input)
        SELECT $2,project_id,workflow_id,executor,definition_commit_sha,$3,$3,
          1,1,'running',started_by_clerk_user_id,$4::jsonb FROM workflow_runs WHERE id=$1""",
        f.run.id,
        identifier,
        "collection-" + str(identifier),
        json.dumps(inputs),
    )
    run = await f.db.get_run(identifier)
    return await f.store.prepare(run, POLICY_V2)


async def config(f):
    return await f.db.pool.fetchrow(
        "SELECT * FROM integration_connections WHERE project_id=$1 "
        "AND provider_key='network.linkedin'",
        f.project.id,
    )


async def test_setup_grant_binds_account_and_does_not_upgrade_old_permission(collection_db):
    f = await cloud_fixture(collection_db)
    assert not (await CollectionConnection(f.store).device_status(f.project.id, TOKEN))[
        "permission"
    ]
    grant = await f.store.grant(f.project.id, USER, choice())
    with pytest.raises(CollectionError, match="account_changed"):
        await f.store.pair(
            grant["grant"],
            token_hash("new-device"),
            {**ACTOR, "key": FRIEND, "profile_url": FRIEND},
        )
    with pytest.raises(CollectionError, match="project_unavailable"):
        await f.store.grant(f.project.id, "unrelated-member", choice())


async def test_reusable_session_retained_after_cleanup_and_next_run(collection_db):
    f = await prepared(collection_db)
    before = await config(f)
    assert "synthetic-li_at" not in json.dumps(f.status)
    assert "cookies" not in before["configuration"]
    sealed = json.loads(
        f.cipher.decrypt(
            before["credential_ciphertext"], context=f"credential:{f.project.id}:network.linkedin"
        )
    )
    assert sealed["version"] == 2 and "run_id" not in sealed
    assert (
        2.9
        < (datetime.fromisoformat(sealed["expires_at"]) - datetime.now(UTC)).total_seconds() / 86400
        <= 3
    )
    activity = CollectionActivities(database=f.db, storage=None, settings=f.store.settings)
    await activity.release(f.run.id)
    assert (await config(f))["credential_ciphertext"] == before["credential_ciphertext"]
    first = await new_run(f)
    assert first["state"] == "cloud_ready" and first["sources"] == {}
    assert first["credential_generation"] == sealed["generation"]
    await f.db.pool.execute(
        "UPDATE connection_collection_jobs SET state='completed' WHERE run_id=$1", first["run_id"]
    )
    await activity.release(first["run_id"])
    second = await new_run(f, friends=["https://www.linkedin.com/in/another-friend"])
    assert second["state"] == "cloud_ready" and second["sources"] == {}
    assert (await config(f))["credential_ciphertext"] == before["credential_ciphertext"]


async def test_consent_revocation_fences_pending_and_rejects_transfer(collection_db):
    f = await prepared(collection_db)
    job = await new_run(f)
    await f.connection.preferences(f.project.id, USER, choice("local_only"))
    assert (await config(f))["credential_ciphertext"] is None
    job = await f.db.pool.fetchrow(
        "SELECT * FROM connection_collection_jobs WHERE run_id=$1", job["run_id"]
    )
    assert job["state"] == "paused" and job["reason"] == "cloud_permission_required"
    with pytest.raises(CollectionError, match="cloud_permission_required"):
        await f.connection.save_session(f.project.id, TOKEN, f.upload)
    with pytest.raises(CollectionError, match="account_owner_required"):
        await f.db.grant_project_membership(
            project_id=f.project.id, clerk_user_id="user_othermember"
        )
        await f.connection.preferences(f.project.id, "user_othermember", choice())


async def test_session_refresh_cannot_overwrite_newer_capture_or_active_lease(collection_db):
    f = await prepared(collection_db)
    with pytest.raises(CollectionError, match="session_superseded"):
        await f.connection.save_session(f.project.id, TOKEN, f.upload)
    job = await new_run(f, mode="local_only")
    await f.store.claim(job["run_id"], f.project.id, TOKEN, ACTOR["key"])
    with pytest.raises(CollectionError, match="collection_active"):
        await f.connection.save_session(
            f.project.id, TOKEN, {**f.upload, "expected_generation": f.status["session_generation"]}
        )


@pytest.mark.parametrize("reason", ["expiry", "membership", "device"])
async def test_retained_sessions_are_erased_without_a_new_run(collection_db, reason):
    f = await prepared(collection_db)
    if reason == "expiry":
        await f.db.pool.execute(
            "UPDATE integration_connections SET configuration=jsonb_set(configuration,"
            "'{session_expires_at}',to_jsonb((now()-interval '1 minute')::text)) "
            "WHERE project_id=$1",
            f.project.id,
        )
    elif reason == "membership":
        await f.db.pool.execute("DELETE FROM project_memberships WHERE project_id=$1", f.project.id)
    else:
        await f.db.pool.execute(
            "UPDATE connection_extension_devices SET revoked_at=now() WHERE project_id=$1",
            f.project.id,
        )
    await purge_sessions(f.db)
    assert (await config(f))["credential_ciphertext"] is None
    assert document((await config(f))["configuration"])["session_state"] == "reconnect"


async def test_waiting_does_not_spend_the_active_collection_time(collection_db):
    f = await prepared(collection_db)
    job = await new_run(f, mode="local_only")
    assert job["collection_started_at"] is None
    assert job["deadline"] - datetime.now(UTC) > timedelta(hours=23)
    claim = await f.store.claim(job["run_id"], f.project.id, TOKEN, ACTOR["key"])
    deadline = datetime.fromisoformat(claim["deadline"])
    assert timedelta(minutes=44) < deadline - datetime.now(UTC) <= timedelta(minutes=45)
    await f.db.pool.execute(
        "UPDATE connection_collection_jobs SET lease_expires_at=now()-interval '1 second' "
        "WHERE run_id=$1",
        job["run_id"],
    )
    again = await f.store.claim(job["run_id"], f.project.id, TOKEN, ACTOR["key"])
    assert again["deadline"] == claim["deadline"]


def profile_response():
    return {
        "included": [
            {
                "entityUrn": "urn:li:fsd_profile:member1",
                "publicIdentifier": "friend",
                "firstName": "Test",
                "lastName": "Friend",
                "*memberRelationship": "urn:relation:1",
                "connectionsUrl": source()["collection_url"],
            },
            {"entityUrn": "urn:relation:1", "distance": "DISTANCE_1"},
        ]
    }


def unresolved():
    return {"friend_url": FRIEND, "actor": ACTOR, "query_id": QUERY}


def test_profile_resolver_requires_evidence_linked_to_exact_friend():
    raw = profile_response()
    result = resolved_source(raw, unresolved(), "founder")
    assert "keywords=founder" in result["collection_url"] and result["first_degree"]
    hidden = profile_response()
    hidden["included"].append({"connectionsUrl": hidden["included"][0].pop("connectionsUrl")})
    with pytest.raises(CollectionError, match="browser_preparation_required"):
        resolved_source(hidden, unresolved(), "")
    raw["included"][0]["*memberRelationship"] = "urn:missing"
    with pytest.raises(CollectionError, match="browser_preparation_required"):
        resolved_source(raw, unresolved(), "")
    raw = profile_response()
    raw["included"][1]["distance"] = "DISTANCE_2"
    with pytest.raises(CollectionError, match="friend_not_connected"):
        resolved_source(raw, unresolved(), "")
    raw["included"][0]["publicIdentifier"] = "unrelated"
    with pytest.raises(CollectionError, match="browser_preparation_required"):
        resolved_source(raw, unresolved(), "")


async def chrome(f, *, seen):
    """When the member's Tin for Chrome last checked in: `seen` ago, or never."""
    await f.db.pool.execute(
        "UPDATE connection_extension_devices SET last_seen_at=$2 WHERE project_id=$1",
        f.project.id,
        None if seen is None else datetime.now(UTC) - seen,
    )


async def job_row(f, job):
    return record(
        await f.db.pool.fetchrow(
            "SELECT * FROM connection_collection_jobs WHERE run_id=$1", job["run_id"]
        )
    )


async def test_cloud_prepares_new_friend_and_collects_without_browser(collection_db):
    f = await prepared(collection_db)
    job = await new_run(f)
    requests = []

    def respond(request):
        requests.append(request.url.path)
        assert request.method == "GET"
        if request.url.path.endswith("/me"):
            return httpx.Response(
                200, json={"data": {"miniProfile": {"publicIdentifier": "owner"}}}
            )
        if request.url.path.endswith("/profiles"):
            return httpx.Response(200, json=profile_response())
        assert (
            "connectionOf" in request.url.params["variables"]
            and "List(S)" in request.url.params["variables"]
        )
        return httpx.Response(
            200,
            json={
                "included": [],
                "data": {
                    "data": {
                        "searchDashClustersByAll": {
                            "paging": {"start": 0, "count": 10, "total": 0},
                            "elements": [],
                        }
                    }
                },
            },
        )

    class Cloud:
        async def page(self, job, session, source):
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                result = await read_page(session, source, "", 1, client=client)
                return {**result, "observed_at": datetime.now(UTC).isoformat()}

    await step(f.store, Cloud(), f.cipher, job["run_id"])
    result = record(
        await f.db.pool.fetchrow(
            "SELECT * FROM connection_collection_jobs WHERE run_id=$1", job["run_id"]
        )
    )
    assert result["state"] == "completed"
    assert result["sources"]["0"]["friend_url"] == FRIEND
    assert requests == [
        "/voyager/api/me",
        "/voyager/api/identity/dash/profiles",
        "/voyager/api/graphql",
    ]


# With and without the member ID a save records: the job pins the device's account.
@pytest.mark.parametrize("member", [None, "ACoAAOwner0001"])
async def test_document_cloud_preparation_without_query_preserves_pages_and_deduplicates(
    collection_db, member
):
    from test_linkedin_document import PROFILE, friend_html, results

    f = await prepared(collection_db)

    async def verify(*_, **__):
        return member

    f.connection.verify = verify
    await f.connection.save_session(
        f.project.id,
        TOKEN,
        {**f.upload, "query_id": None, "expected_generation": f.status["session_generation"]},
    )
    job = await new_run(f)

    def respond(request):
        if request.url.path == "/voyager/api/me":
            return httpx.Response(200, json={"miniProfile": {"publicIdentifier": "owner"}})
        if request.url.path.endswith("/profiles"):
            return httpx.Response(200, json={"included": [PROFILE]})
        if request.url.path == "/in/friend":
            return httpx.Response(200, text=friend_html())
        assert request.url.path == "/search/results/people/"
        page = int(request.url.params["page"])
        return httpx.Response(200, text=results(page, more=page == 1))

    class Cloud:
        async def page(self, job, session, source):
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                result = await read_page(
                    session, source, "", job["next_page"], client=client, document=True
                )
                return {**result, "observed_at": datetime.now(UTC).isoformat()}

    await step(f.store, Cloud(), f.cipher, job["run_id"])
    first = record(
        await f.db.pool.fetchrow(
            "SELECT * FROM connection_collection_jobs WHERE run_id=$1", job["run_id"]
        )
    )
    assert first["next_page"] == 2 and first["state"] == "collecting"
    assert first["sources"]["0"]["query_id"] is None
    await step(f.store, Cloud(), f.cipher, job["run_id"])
    final = record(
        await f.db.pool.fetchrow(
            "SELECT * FROM connection_collection_jobs WHERE run_id=$1", job["run_id"]
        )
    )
    assert final["state"] == "completed" and final["deadline"] == first["deadline"]
    assert final["coverage"]["0"] == {
        "reason": "visible_results_exhausted",
        "pages": 2,
        "people": 3,
    }


@pytest.mark.parametrize("query_present", [True, False])
async def test_unsupported_cloud_preparation_waits_for_browser_without_resetting_progress(
    collection_db,
    query_present,
):
    f = await prepared(collection_db)
    if not query_present:
        status = await f.connection.save_session(
            f.project.id,
            TOKEN,
            {**f.upload, "query_id": None, "expected_generation": f.status["session_generation"]},
        )
        assert status["session_available"]
    job = await new_run(f)
    await chrome(f, seen=timedelta(seconds=20))
    calls = []

    class Cloud:
        async def page(self, *_):
            calls.append(True)
            return {"error": "browser_preparation_required"}

    await step(f.store, Cloud(), f.cipher, job["run_id"])
    assert len(calls) == 1
    pending = await f.store.pending(f.project.id, TOKEN)
    assert (
        pending["state"] == "waiting_browser"
        and pending["reason"] == "browser_preparation_required"
    )
    await f.store.activate_cloud(job["run_id"])
    assert (await f.store.pending(f.project.id, TOKEN))["state"] == "waiting_browser"
    claim = await f.store.claim(job["run_id"], f.project.id, TOKEN, ACTOR["key"])
    result = await f.store.cloud_source(
        job["run_id"],
        f.project.id,
        TOKEN,
        claim["generation"],
        claim["lease"],
        {**source(), "query_id": QUERY},
    )
    assert result["state"] == "cloud_ready" and result["friend_index"] == 0
    assert result["deadline"] == claim["deadline"]


async def test_reusable_session_rejects_wrong_account_and_expired_auth_cookie(collection_db):
    f = await prepared(collection_db)
    packet = {**f.upload, "expected_generation": f.status["session_generation"]}
    with pytest.raises(CollectionError, match="account_changed"):
        await f.connection.save_session(f.project.id, TOKEN, {**packet, "actor_key": FRIEND})
    packet["session"]["cookies"][0]["expiration_date"] = datetime.now(UTC).timestamp() - 60
    with pytest.raises(CollectionError, match="session_expired"):
        await f.connection.save_session(f.project.id, TOKEN, packet)


async def test_connection_endpoints_keep_user_device_and_project_authority_separate(
    collection_db, monkeypatch
):
    from types import SimpleNamespace

    from fastapi import FastAPI

    from tin_lite.auth import AuthContext
    from tin_lite.connection_collection_api import router
    from tin_lite.project_connections_api import setup_user

    f = await prepared(collection_db)
    monkeypatch.setattr("tin_lite.linkedin_session.check_account", verified)
    f.store.settings.linkedin_extension_ids = ["fixture-extension"]
    app = FastAPI()
    app.include_router(router)
    app.state.settings = f.store.settings
    app.state.runtime = SimpleNamespace(
        database=f.db, integrations=SimpleNamespace(_cipher=f.cipher)
    )
    app.dependency_overrides[setup_user] = lambda: AuthContext(
        clerk_user_id=USER,
        token_type="session_token",  # noqa: S106
    )
    headers = {
        "Authorization": "Bearer " + TOKEN,
        "X-Tin-Extension-Id": "fixture-extension",
        "Origin": "chrome-extension://fixture-extension",
    }
    prefix = f"/api/projects/{f.project.id}"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://tin.test"
    ) as client:
        for suffix in ("status", "session"):
            path = prefix + "/connection-extension/" + suffix
            request = client.get if suffix == "status" else client.post
            assert (await request(path)).status_code == 403
            assert (
                await request(path, headers={**headers, "Origin": "https://untrusted.test"})
            ).status_code == 403
            assert (
                await request(
                    path,
                    headers={**headers, "Authorization": "Bearer wrong"},
                    **({"json": f.upload} if suffix == "session" else {}),
                )
            ).status_code == 409
        response = await client.get(prefix + "/connection-extension/status", headers=headers)
        assert response.status_code == 200 and response.json()["session_available"]
        assert "cookies" not in response.text and "ciphertext" not in response.text
        response = await client.post(
            prefix + "/connection-extension/session",
            headers=headers,
            json={**f.upload, "expected_generation": f.status["session_generation"]},
        )
        assert response.status_code == 200 and response.json()["session_available"]
        response = await client.get(
            f"/api/projects/{uuid4()}/connection-extension/status", headers=headers
        )
        assert response.status_code == 409
        # Old installed versions send either no content type or an empty JSON body.
        for extra in ({}, {"Content-Type": "application/json"}):
            response = await client.post(prefix + "/connection-collection/pairing", headers=extra)
            assert response.status_code == 200
        response = await client.post(
            prefix + "/connection-collection/pairing",
            json={**choice(), "consent_version": True},
        )
        assert response.status_code == 409 and "invalid_setup" in response.text
        response = await client.put(
            prefix + "/connection-collection/preferences", json=choice("local_only")
        )
        assert response.status_code == 200 and not response.json()["session_available"]
        assert (await config(f))["credential_ciphertext"] is None


async def test_cloud_only_permission_does_not_silently_authorize_browser_backup(collection_db):
    f = await prepared(collection_db)
    await f.connection.preferences(f.project.id, USER, choice("cloud_only"))
    f.store.settings.linkedin_cloud_enabled = False
    job = await new_run(f)
    assert job["state"] == "paused" and job["reason"] == "local_permission_required"
    assert job["collection_started_at"] is None


async def test_explicit_refresh_resumes_cloud_only_without_resetting_checkpoint(collection_db):
    f = await prepared(collection_db)
    job = await new_run(f, mode="cloud_only")
    await f.db.pool.execute(
        "UPDATE connection_collection_jobs SET state='paused',reason='session_expired',"
        "execution_mode='cloud',next_page=2,collection_started_at=now(),"
        "deadline=now()+interval '10 minutes' WHERE run_id=$1",
        job["run_id"],
    )
    refreshed = await f.connection.save_session(
        f.project.id, TOKEN, {**f.upload, "expected_generation": f.status["session_generation"]}
    )
    await f.store.resume(job["run_id"], f.project.id, USER)
    current = record(
        await f.db.pool.fetchrow(
            "SELECT * FROM connection_collection_jobs WHERE run_id=$1", job["run_id"]
        )
    )
    assert current["state"] == "cloud_ready" and current["next_page"] == 2
    assert current["credential_generation"] == refreshed["session_generation"]
    assert current["deadline"] - datetime.now(UTC) < timedelta(minutes=10)


async def test_cloud_dispatch_rechecks_revocation_before_purchasing_compute(collection_db):
    from tin_lite.linkedin_cloud import LinkedInCloud

    f = await prepared(collection_db)
    job = await new_run(f)
    await f.db.pool.execute(
        "UPDATE connection_collection_jobs SET state='collecting',execution_mode='cloud',"
        "lease_expires_at=now()+interval '90 seconds' WHERE run_id=$1",
        job["run_id"],
    )
    runtime = LinkedInCloud(f.db, f.store.settings)
    await runtime.authorize(job)
    await f.connection.preferences(f.project.id, USER, choice("local_only"))
    # page checks authority before entering the receipt / E2B purchase path.
    with pytest.raises(CollectionError, match="cloud_permission_required"):
        await runtime.page(job, session_envelope(), source())


@pytest.mark.parametrize(
    ("status_code", "payload", "expected"),
    [
        (200, {"miniProfile": {"publicIdentifier": "owner"}}, None),
        (200, {"miniProfile": {"publicIdentifier": "someone-else"}}, "account_changed"),
        (200, {"included": []}, "unsupported_identity"),
        (401, {}, "session_expired"),
        (403, {}, "access_denied"),
        (429, {}, "rate_limited"),
        (302, {}, "challenge"),
    ],
)
async def test_setup_checks_the_transferred_account_without_following_redirects(
    status_code, payload, expected
):
    from tin_lite.linkedin_session import check_account, validate_session

    calls = []

    def respond(request):
        calls.append(request)
        assert request.method == "GET" and request.url.path == "/voyager/api/me"
        assert request.url.host == "www.linkedin.com"
        assert request.headers["x-li-track"] and request.headers["csrf-token"]
        return httpx.Response(
            status_code,
            json=payload,
            headers={"location": "https://www.linkedin.com/checkpoint/private-token"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        if expected:
            with pytest.raises(CollectionError, match=expected):
                await check_account(validate_session(session_envelope()), ACTOR, client=client)
        else:
            facts = {}
            await check_account(
                validate_session(session_envelope()), ACTOR, client=client, facts=facts
            )
            # The /me answer says whether the member has Premium only when it says so.
            assert facts == {"premium": payload.get("premiumSubscriber")}
    assert len(calls) == 1


def test_premium_is_read_only_from_a_true_or_false_answer():
    from tin_lite.linkedin_session import premium

    assert premium({"premiumSubscriber": True}) is True
    assert premium({"premiumSubscriber": False}) is False
    assert premium({"premiumSubscriber": "yes"}) is None
    assert premium({}) is None and premium(None) is None


@pytest.mark.parametrize("existing", [False, True])
async def test_failed_setup_check_cannot_mark_a_session_ready(collection_db, existing):
    f = await prepared(collection_db)
    if not existing:
        await f.connection.preferences(f.project.id, USER, choice("local_only"))
        await f.connection.preferences(f.project.id, USER, choice())
    before = await config(f)

    async def rejected(*_, **__):
        raise CollectionError("account_changed")

    f.connection.verify = rejected
    with pytest.raises(CollectionError, match="account_changed"):
        await f.connection.save_session(
            f.project.id,
            TOKEN,
            {
                **f.upload,
                "expected_generation": f.status["session_generation"] if existing else None,
            },
        )
    after = await config(f)
    assert after["credential_ciphertext"] == before["credential_ciphertext"]
    assert after["configuration"] == before["configuration"]


async def test_a_new_photo_or_link_for_the_same_member_keeps_the_connection(collection_db):
    """Tin for Chrome names the account by its profile link or photo; LinkedIn's member ID
    decides. A new photo with the same ID is still the member; another ID never is."""

    f = await prepared(collection_db)
    signed_in = {"member": "ACoAAMember0001", "premium": True}

    async def me(session, actor, facts=None):
        # What /me answers for the uploaded session, checked as check_account checks it.
        if actor.get("member") and actor["member"] != signed_in["member"]:
            raise CollectionError("account_changed")
        if facts is not None:
            facts["premium"] = signed_in["premium"]
        return signed_in["member"]

    f.connection.verify = me

    def sealed():
        return json.loads(
            f.cipher.decrypt(
                f.db_row["credential_ciphertext"],
                context=f"credential:{f.project.id}:network.linkedin",
            )
        )

    async def saved(**changes):
        packet = {**f.upload, "expected_generation": f.status["session_generation"], **changes}
        f.status = await f.connection.save_session(f.project.id, TOKEN, packet)
        f.db_row = await f.db.pool.fetchrow(
            "SELECT * FROM integration_connections WHERE project_id=$1", f.project.id
        )

    # A save records the member's ID with the session, and whether they have Premium.
    await saved()
    assert sealed()["actor"]["member"] == "ACoAAMember0001"
    assert document(f.db_row["configuration"])["premium"] is True
    signed_in["premium"] = False
    await saved()
    assert document(f.db_row["configuration"])["premium"] is False

    # A new profile photo: Tin for Chrome names the account anew, LinkedIn's ID is the same.
    photo = "avatar:/dms/image/v2/new-photo"
    await saved(actor_key=photo)
    assert sealed()["actor"]["key"] == photo and sealed()["actor"]["member"] == "ACoAAMember0001"
    device = await f.db.pool.fetchval(
        "SELECT actor FROM connection_extension_devices WHERE project_id=$1", f.project.id
    )
    assert json.loads(device)["key"] == photo
    assert document(f.db_row["configuration"])["collection_permission"]["actor"]["key"] == photo
    # The next save under the new name is ordinary.
    await saved(actor_key=photo)

    # Another account under another name is refused, and nothing changes.
    signed_in["member"] = "ACoAAOther00002"
    with pytest.raises(CollectionError, match="account_changed"):
        await saved(actor_key=FRIEND)
    assert sealed()["actor"]["key"] == photo and sealed()["actor"]["member"] == "ACoAAMember0001"


async def test_the_whole_network_is_one_cloud_search_with_its_place_and_mutuals(collection_db):
    from test_linkedin_document import network_results

    from tin_lite.connection_collection_activities import artifacts

    f = await prepared(collection_db)
    job = await new_run(f, friends=[], keywords="founder", location="Istanbul")
    assert job["state"] == "cloud_ready"
    # Chrome searches a friend's connections; it never takes the whole network.
    with pytest.raises(CollectionError, match="collection_paused"):
        await f.store.claim(job["run_id"], f.project.id, TOKEN, ACTOR["key"])
    searches = []

    def respond(request):
        if request.url.path == "/voyager/api/me":
            return httpx.Response(200, json={"miniProfile": {"publicIdentifier": "owner"}})
        if request.url.path == "/jobs-guest/api/typeaheadHits":
            assert "cookie" not in request.headers
            return httpx.Response(200, json=[{"id": "90010422", "type": "GEO"}])
        assert request.url.path == "/search/results/people/"
        searches.append(dict(request.url.params))
        page = int(request.url.params.get("page", "1"))
        return httpx.Response(200, text=network_results(page, more=page == 1))

    class Cloud:
        async def page(self, job, session, source):
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                result = await read_page(
                    session,
                    source,
                    job["inputs"]["keywords"],
                    job["next_page"],
                    client=client,
                    document=True,
                )
                return {**result, "observed_at": datetime.now(UTC).isoformat()}

    await step(f.store, Cloud(), f.cipher, job["run_id"])
    await step(f.store, Cloud(), f.cipher, job["run_id"])
    final = record(
        await f.db.pool.fetchrow(
            "SELECT * FROM connection_collection_jobs WHERE run_id=$1", job["run_id"]
        )
    )
    assert final["state"] == "completed"
    assert final["coverage"]["0"] == {
        "reason": "visible_results_exhausted",
        "pages": 2,
        "people": 6,
    }
    assert final["sources"]["0"]["friend_url"] is None
    assert all(
        s["network"] == '["S"]' and s["keywords"] == "founder" and s["geoUrn"] == '["90010422"]'
        for s in searches
    )
    assert not any("connectionOf" in s for s in searches)

    pages = [
        record(row)
        for row in await f.db.pool.fetch(
            "SELECT * FROM connection_collection_pages WHERE run_id=$1 ORDER BY friend_index,page",
            job["run_id"],
        )
    ]
    files = artifacts(final, pages)
    rows = list(
        csv.reader(io.StringIO(files[f"connections/{job['run_id']}/connections.csv"].decode()))
    )
    assert rows[0][4:6] == ["mutual_count", "mutual_names"]
    # Most mutual connections first: the people someone you know can introduce.
    assert [row[0] for row in rows[1:3]] == ["Person 1", "Person 4"]
    assert rows[1][2:6] == [
        "Founder at Company 1",
        "Istanbul, Türkiye",
        "14",
        "Mutual 1.0; Mutual 1.1",
    ]
    assert [row[4] for row in rows[1:]] == ["14", "14", "1", "1", "0", "0"]
    manifest = json.loads(files[f"connections/{job['run_id']}/manifest.json"])
    assert manifest["scope"]["search"] == "whole_network"
    assert manifest["scope"]["location"] == "Istanbul"


async def test_a_network_search_never_waits_for_chrome(collection_db):
    f = await prepared(collection_db)
    job = await new_run(f, friends=[], mode="cloud_preferred")

    class Down:
        async def page(self, job, session, source):
            raise CollectionError("cloud_failed")

    await step(f.store, Down(), f.cipher, job["run_id"])
    state = await f.db.pool.fetchrow(
        "SELECT state, reason FROM connection_collection_jobs WHERE run_id=$1", job["run_id"]
    )
    # A friend's search would move to Chrome here; the whole network pauses for the member.
    assert state["state"] == "paused" and state["reason"] == "cloud_failed"


async def test_a_search_that_fits_on_one_page_completes(collection_db):
    from test_linkedin_document import document as html
    from test_linkedin_document import one_page

    f = await prepared(collection_db)
    job = await new_run(f, friends=[], keywords="founder")

    def respond(request):
        if request.url.path == "/voyager/api/me":
            return httpx.Response(200, json={"miniProfile": {"publicIdentifier": "owner"}})
        if request.url.params.get("page", "1") == "1":
            return httpx.Response(200, text=one_page(*range(1, 11)))
        return httpx.Response(200, text=html("<p>No results found</p>"))

    class Cloud:
        async def page(self, job, session, source):
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                found = await read_page(
                    session, source, "founder", job["next_page"], client=client, document=True
                )
                return {**found, "observed_at": datetime.now(UTC).isoformat()}

    await step(f.store, Cloud(), f.cipher, job["run_id"])
    await step(f.store, Cloud(), f.cipher, job["run_id"])
    final = record(
        await f.db.pool.fetchrow(
            "SELECT * FROM connection_collection_jobs WHERE run_id=$1", job["run_id"]
        )
    )
    assert final["state"] == "completed"
    assert final["coverage"]["0"]["reason"] == "visible_results_exhausted"
    assert final["coverage"]["0"]["people"] == 10


async def finish(f, run_id, monkeypatch):
    """The run's last step, with its files kept here instead of in Files."""

    from tin_lite import connection_collection_activities as activities

    saved = {}

    async def publish(**kwargs):
        saved.update(kwargs["documents"])
        return "f" * 40

    monkeypatch.setattr(activities, "publish_artifacts", publish)
    acts = CollectionActivities(
        database=f.db, storage=None, settings=f.store.settings, cipher=f.cipher
    )
    try:
        await acts.publish(str(run_id))
    except ApplicationError:
        await acts.failure({"run_id": str(run_id), "reason": "x", "kind": "internal"})
    return await f.db.get_run(run_id), json.loads(saved[f"connections/{run_id}/manifest.json"])


@pytest.mark.parametrize("mode", ["cloud_only", "cloud_preferred"])
async def test_a_page_tin_cannot_read_says_so_on_the_run(collection_db, monkeypatch, mode):
    f = await prepared(collection_db)
    job = await new_run(f, friends=[], mode=mode, keywords="founder")

    class Unknown:
        async def page(self, job, session, source):
            raise CollectionError("unsupported_search_contract", "no_next_control")

    await step(f.store, Unknown(), f.cipher, job["run_id"])
    run, manifest = await finish(f, job["run_id"], monkeypatch)
    assert run.status.value == "failed"
    assert run.error_message.startswith("Tin couldn't read LinkedIn's results page.")
    detail = await f.db.pool.fetchval(
        "SELECT error_detail FROM workflow_runs WHERE id=$1", job["run_id"]
    )
    assert detail == "LinkedIn collection: unsupported_search_contract (no_next_control)"
    # The failure step that runs after publishing keeps the reason too.
    kept = await f.db.pool.fetchval(
        "SELECT reason FROM connection_collection_jobs WHERE run_id=$1", job["run_id"]
    )
    assert kept == manifest["reason"] == "unsupported_search_contract"
    assert manifest["coverage"]["0"] == {
        "reason": "unsupported_search_contract",
        "pages": 0,
        "people": 0,
        "detail": "no_next_control",
    }


async def test_a_busy_place_search_ends_the_run_at_once(collection_db, monkeypatch):
    f = await prepared(collection_db)
    job = await new_run(f, friends=[], keywords="founder", location="Istanbul")

    class Busy:
        async def page(self, job, session, source):
            assert "geo" not in source
            raise CollectionError("place_unavailable")

    await step(f.store, Busy(), f.cipher, job["run_id"])
    run, _ = await finish(f, job["run_id"], monkeypatch)
    assert run.status.value == "failed" and run.error_kind == "transient"
    assert run.error_message.startswith("LinkedIn's place search was busy")


async def test_a_place_found_before_is_sent_with_the_next_search(collection_db):
    f = await prepared(collection_db)
    first = await new_run(f, friends=[], keywords="founder", location="Istanbul")
    await f.db.pool.execute(
        "UPDATE connection_collection_jobs SET state='completed', sources=$2::jsonb "
        "WHERE run_id=$1",
        first["run_id"],
        json.dumps(
            {
                "0": {
                    "collection_url": "https://www.linkedin.com/search/results/people/"
                    "?network=%5B%22S%22%5D&keywords=%2212345%22&geoUrn=%5B%22100170895%22%5D"
                }
            }
        ),
    )
    await f.db.pool.execute(
        "DELETE FROM connection_collection_account_leases WHERE run_id=$1", first["run_id"]
    )
    job = await new_run(f, friends=[], keywords="CTO", location=" istanbul ")
    sent = []

    class Cloud:
        async def page(self, job, session, source):
            sent.append(source)
            raise CollectionError("cloud_failed")

    await step(f.store, Cloud(), f.cipher, job["run_id"])
    assert sent[0]["geo"] == "100170895"


async def test_a_limit_that_outlasts_the_run_is_named_in_its_line(collection_db, monkeypatch):
    f = await prepared(collection_db)
    job = await new_run(f, friends=[], keywords="founder")

    class Limited:
        async def page(self, job, session, source):
            raise CollectionError("rate_limited")

    await step(f.store, Limited(), f.cipher, job["run_id"])
    await f.db.pool.execute(
        "UPDATE connection_collection_jobs SET deadline=now() WHERE run_id=$1", job["run_id"]
    )
    acts = CollectionActivities(
        database=f.db, storage=None, settings=f.store.settings, cipher=f.cipher
    )
    assert await acts.poll(str(job["run_id"])) is True
    run, manifest = await finish(f, job["run_id"], monkeypatch)
    assert manifest["reason"] == "rate_limited"
    assert run.status.value == "succeeded"
    assert run.progress_summary == (
        "Partial collection: 0 people saved. LinkedIn limited searches on this account. "
        "Start it again later."
    )


OTHER = "https://www.linkedin.com/in/other-friend"


@pytest.mark.parametrize("seen", [None, timedelta(minutes=5)])
async def test_a_friend_the_cloud_cannot_prepare_is_skipped_while_chrome_is_closed(
    collection_db, seen
):
    from test_linkedin_document import PROFILE, friend_html, results

    f = await prepared(collection_db)
    await chrome(f, seen=seen)
    job = await new_run(f, friends=[OTHER, FRIEND])
    reads = []

    def respond(request):
        if request.url.path == "/voyager/api/me":
            return httpx.Response(200, json={"miniProfile": {"publicIdentifier": "owner"}})
        if request.url.path.endswith("/profiles"):
            return httpx.Response(200, json={"included": [PROFILE]})
        if request.url.path == "/in/friend":
            return httpx.Response(200, text=friend_html())
        page = int(request.url.params["page"])
        return httpx.Response(200, text=results(page, more=page == 1))

    class Cloud:
        async def page(self, job, session, source):
            reads.append(source.get("friend_url"))
            if source.get("friend_url") == OTHER:
                return {"error": "browser_preparation_required", "detail": "name_heading_missing"}
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                result = await read_page(
                    session, source, "", job["next_page"], client=client, document=True
                )
                return {**result, "observed_at": datetime.now(UTC).isoformat()}

    await step(f.store, Cloud(), f.cipher, job["run_id"])
    skipped = await job_row(f, job)
    # No wait for a browser that isn't there: the next friend is up, still in the cloud.
    assert skipped["state"] == "cloud_ready" and skipped["friend_index"] == 1
    # The friend's coverage keeps which check the cloud missed.
    assert skipped["coverage"] == {
        "0": {
            "reason": "friend_not_prepared",
            "pages": 0,
            "people": 0,
            "detail": "name_heading_missing",
        }
    }
    for _ in range(2):
        await step(f.store, Cloud(), f.cipher, job["run_id"])
    final = await job_row(f, job)
    assert reads == [OTHER, FRIEND, FRIEND]
    assert final["state"] == "partial" and final["reason"] is None
    assert final["coverage"]["1"]["reason"] == "visible_results_exhausted"
    assert final["sources"]["1"]["friend_url"] == FRIEND and "0" not in final["sources"]


async def test_chrome_prepares_a_friend_only_while_it_is_open(collection_db):
    f = await prepared(collection_db)
    await chrome(f, seen=timedelta(seconds=20))
    job = await new_run(f, friends=[OTHER, FRIEND])

    class Cloud:
        async def page(self, *_):
            return {"error": "browser_preparation_required"}

    await step(f.store, Cloud(), f.cipher, job["run_id"])
    await f.store.activate_cloud(job["run_id"])
    waiting = await job_row(f, job)
    assert waiting["state"] == "waiting_browser" and waiting["friend_index"] == 0
    # Chrome closes before it picks the friend up: the run goes on without that friend.
    await chrome(f, seen=timedelta(minutes=3))
    await f.store.activate_cloud(job["run_id"])
    moved = await job_row(f, job)
    assert moved["state"] == "cloud_ready" and moved["friend_index"] == 1
    assert moved["coverage"]["0"]["reason"] == "friend_not_prepared"
    assert moved["credential_generation"] == waiting["credential_generation"]


async def test_chrome_that_never_picks_a_friend_up_is_not_waited_on_forever(collection_db):
    f = await prepared(collection_db)
    await chrome(f, seen=timedelta(seconds=20))
    job = await new_run(f)

    class Cloud:
        async def page(self, *_):
            return {"error": "browser_preparation_required"}

    await step(f.store, Cloud(), f.cipher, job["run_id"])
    await f.db.pool.execute(
        "UPDATE connection_collection_jobs SET friend_started_at=now()-interval '11 minutes' "
        "WHERE run_id=$1",
        job["run_id"],
    )
    await f.store.activate_cloud(job["run_id"])
    final = await job_row(f, job)
    assert final["state"] == "partial" and final["friend_index"] == 1
    assert final["coverage"] == {"0": {"reason": "friend_not_prepared", "pages": 0, "people": 0}}


async def test_a_friend_who_is_not_a_connection_is_skipped_not_paused(collection_db):
    f = await prepared(collection_db)
    await chrome(f, seen=timedelta(seconds=20))
    job = await new_run(f)

    class Cloud:
        async def page(self, *_):
            return {"error": "friend_not_connected"}

    await step(f.store, Cloud(), f.cipher, job["run_id"])
    final = await job_row(f, job)
    assert final["state"] == "partial"
    assert final["coverage"] == {"0": {"reason": "friend_not_connected", "pages": 0, "people": 0}}


async def test_session_uses_li_at_expiry_and_device_does_not_expire_after_30_days(collection_db):
    from tin_lite.linkedin_cloud import LinkedInCloud
    from tin_lite.linkedin_engagers_activities import saved_session

    f = await prepared(collection_db)
    # Historical 30-day device expiry in the past does not invalidate an unrevoked pairing.
    await f.db.pool.execute(
        "UPDATE connection_extension_devices SET expires_at=now()-interval '5 days' "
        "WHERE project_id=$1",
        f.project.id,
    )
    envelope = session_envelope()
    year_out = datetime.now(UTC) + timedelta(days=365)
    envelope["cookies"][0]["expiration_date"] = year_out.timestamp()
    saved = await f.connection.save_session(
        f.project.id,
        TOKEN,
        {
            "actor_key": ACTOR["key"],
            "session": envelope,
            "query_id": QUERY,
            "expected_generation": f.status["session_generation"],
        },
    )
    assert saved["session_available"]
    stored_expiry = datetime.fromisoformat(saved["session_expires_at"])
    assert 364 < (stored_expiry - datetime.now(UTC)).total_seconds() / 86400 <= 365.1

    # Purge, device_status, saved_session, prepare and LinkedInCloud.authorize all accept it.
    await purge_sessions(f.db)
    row = await config(f)
    assert row["credential_ciphertext"] is not None
    sealed = json.loads(
        f.cipher.decrypt(
            row["credential_ciphertext"], context=f"credential:{f.project.id}:network.linkedin"
        )
    )
    assert sealed["li_at_expires_at"] == saved["session_expires_at"]
    assert (await f.connection.device_status(f.project.id, TOKEN))["session_available"]
    session_data, _actor = await saved_session(f.db, f.store.settings, f.cipher, f.project.id, USER)
    assert session_data["cookies"]
    job = await new_run(f)
    assert job["state"] == "cloud_ready"
    await f.db.pool.execute(
        "UPDATE connection_collection_jobs SET state='collecting',execution_mode='cloud',"
        "lease_expires_at=now()+interval '90 seconds' WHERE run_id=$1",
        job["run_id"],
    )
    await LinkedInCloud(f.db, f.store.settings).authorize(job)


async def test_keepalive_sessions_rotates_cookies_respects_cadence_and_handles_failures(
    collection_db,
):
    f = await prepared(collection_db)
    # Recently verified session is not due yet.
    calls = []

    async def verify_ok(session, actor, *, facts=None, set_cookies=None):
        calls.append(session)
        if facts is not None:
            facts["premium"] = True
        if set_cookies is not None:
            set_cookies.append('lidc="rotated-db"; Path=/; Domain=.linkedin.com; Secure')
        return "ACoAAKeepalive1"

    early = await keepalive_sessions(f.db, f.store.settings, f.cipher, verify=verify_ok, delay=0)
    assert early == {"checked": 0, "kept": 0, "rotated": 0, "reconnect": 0, "transient": 0}
    assert calls == []

    # Age session_verified_at past 24 hours; an active job still prevents keep-alive.
    old_verified = (datetime.now(UTC) - timedelta(hours=25)).isoformat()
    await f.db.pool.execute(
        "UPDATE integration_connections SET configuration=jsonb_set(configuration,"
        "'{session_verified_at}',to_jsonb($2::text)) WHERE project_id=$1",
        f.project.id,
        old_verified,
    )
    job = await new_run(f)
    skipped = await keepalive_sessions(f.db, f.store.settings, f.cipher, verify=verify_ok, delay=0)
    assert skipped["checked"] == 0
    await f.db.pool.execute(
        "UPDATE connection_collection_jobs SET state='completed' WHERE run_id=$1", job["run_id"]
    )

    # Once idle, keep-alive checks /me, persists rotated cookies, and keeps generation intact.
    done = await keepalive_sessions(f.db, f.store.settings, f.cipher, verify=verify_ok, delay=0)
    assert done == {"checked": 1, "kept": 1, "rotated": 1, "reconnect": 0, "transient": 0}
    row = await config(f)
    cfg = document(row["configuration"])
    assert cfg["session_generation"] == f.status["session_generation"]
    assert cfg["session_verified_at"] != old_verified
    assert cfg["premium"] is True
    assert "session_keepalive_attempted_at" not in cfg
    sealed = json.loads(
        f.cipher.decrypt(
            row["credential_ciphertext"], context=f"credential:{f.project.id}:network.linkedin"
        )
    )
    assert {c["name"]: c["value"] for c in sealed["session"]["cookies"]}["lidc"] == '"rotated-db"'
    assert sealed["actor"]["member"] == "ACoAAKeepalive1"

    # Transient failure keeps the session and backs off for KEEPALIVE_RETRY_AFTER.
    await f.db.pool.execute(
        "UPDATE integration_connections SET configuration=jsonb_set(configuration,"
        "'{session_verified_at}',to_jsonb($2::text)) WHERE project_id=$1",
        f.project.id,
        old_verified,
    )

    async def verify_rate_limited(*_, **__):
        raise CollectionError("rate_limited")

    transient = await keepalive_sessions(
        f.db, f.store.settings, f.cipher, verify=verify_rate_limited, delay=0
    )
    assert transient == {"checked": 1, "kept": 0, "rotated": 0, "reconnect": 0, "transient": 1}
    assert (await config(f))["credential_ciphertext"] is not None
    # Immediately re-running backs off instead of hammering LinkedIn.
    backoff = await keepalive_sessions(
        f.db, f.store.settings, f.cipher, verify=verify_rate_limited, delay=0
    )
    assert backoff["checked"] == 0

    # Once backoff expires, a definitive session_expired marks the connection for reconnect.
    old_attempt = (datetime.now(UTC) - timedelta(hours=7)).isoformat()
    await f.db.pool.execute(
        "UPDATE integration_connections SET configuration=jsonb_set(configuration,"
        "'{session_keepalive_attempted_at}',to_jsonb($2::text)) WHERE project_id=$1",
        f.project.id,
        old_attempt,
    )

    async def verify_expired(*_, **__):
        raise CollectionError("session_expired")

    ended = await keepalive_sessions(
        f.db, f.store.settings, f.cipher, verify=verify_expired, delay=0
    )
    assert ended == {"checked": 1, "kept": 0, "rotated": 0, "reconnect": 1, "transient": 0}
    final_row = await config(f)
    assert final_row["credential_ciphertext"] is None
    assert document(final_row["configuration"])["session_state"] == "reconnect"
