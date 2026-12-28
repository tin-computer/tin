"""HubSpot's OAuth connection, token renewal and closed client, against a mocked HubSpot."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from pydantic import SecretStr
from test_integrations import PROJECT_ID, USER_ID, FakeIntegrationDatabase, settings

from tin_lite import hubspot_connection as hubspot
from tin_lite.integrations import (
    HUBSPOT_PROVIDER,
    IntegrationAuthorizationError,
    IntegrationRateLimitedError,
    IntegrationService,
    ServiceCallRefused,
)
from tin_lite.workflow_inputs import WorkflowInputError

CLIENT_ID = "00000000-0000-4000-8000-0000000b5b07"


def hubspot_settings():
    return settings(
        hubspot_oauth_enabled=True,
        hubspot_client_id=CLIENT_ID,
        hubspot_client_secret=SecretStr("hubspot-app-secret"),
    )


def reply(status: int, body: dict, **headers) -> httpx.Response:
    return httpx.Response(
        status,
        headers={"content-type": "application/json", **headers},
        stream=httpx.ByteStream(json.dumps(body).encode()),
    )


def mocked(seen, *, scopes=hubspot.SCOPES, expires=1800, refresh=200, api=None):
    """Token exchange, introspection, renewal, and `api` for the CRM calls."""

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path == "/oauth/2026-09/token":
            form = parse_qs(request.content.decode())
            if form["grant_type"] == ["refresh_token"]:
                if refresh != 200:
                    return reply(refresh, {"error": "invalid_grant"})
                return reply(200, {"access_token": "access-2", "expires_in": 1800})
            return reply(
                200,
                {"access_token": "access-1", "refresh_token": "refresh-1", "expires_in": expires},
            )
        if path == "/oauth/2026-09/token/introspect":
            form = parse_qs(request.content.decode())
            if not {"client_id", "client_secret", "token"} <= form.keys():
                return reply(400, {"status": "error"})
            return reply(
                200,
                {
                    "active": True,
                    "hub_id": 123,
                    "hub_domain": "client.example",
                    "scopes": [*scopes],
                },
            )
        return api(request)

    return httpx.MockTransport(handler)


async def _connect(service):
    started = await service.start_connect(
        project_id=PROJECT_ID, provider_key=HUBSPOT_PROVIDER, clerk_user_id=USER_ID
    )
    query = parse_qs(urlsplit(started.authorization_url).query)
    connection = await service.hubspot.complete(
        state=query["state"][0], code="one-time", clerk_user_id=USER_ID
    )
    return query, connection


def _service(database, client):
    return IntegrationService(database=database, settings=hubspot_settings(), client=client)  # type: ignore[arg-type]


async def test_connect_asks_for_its_scopes_and_seals_both_tokens():
    database, seen = FakeIntegrationDatabase(), []
    async with httpx.AsyncClient(transport=mocked(seen)) as client:
        query, connection = await _connect(_service(database, client))
    assert query["client_id"] == [CLIENT_ID]
    assert query["scope"] == [" ".join(hubspot.SCOPES)]
    assert query["redirect_uri"][0].endswith("/integrations/callback/hubspot")
    exchange = parse_qs(seen[0].content.decode())
    assert exchange["client_secret"] == ["hubspot-app-secret"] and exchange["code"] == ["one-time"]
    assert "hubspot-app-secret" not in str(seen[0].url)
    assert connection.external_account_id == "123"
    assert connection.external_account_label == "client.example"
    assert connection.configuration["granted_capabilities"] == ["leads.write"]
    for secret in (b"access-1", b"refresh-1"):
        assert secret not in connection.credential_ciphertext


async def test_connect_refuses_a_partial_grant():
    database = FakeIntegrationDatabase()
    async with httpx.AsyncClient(transport=mocked([], scopes=hubspot.SCOPES[:2])) as client:
        with pytest.raises(IntegrationAuthorizationError, match="did not grant"):
            await _connect(_service(database, client))
    assert (PROJECT_ID, HUBSPOT_PROVIDER) not in database.connections


async def test_an_expiring_token_is_renewed_once_and_kept():
    database, seen = FakeIntegrationDatabase(), []
    transport = mocked(seen, expires=60, api=lambda r: reply(200, {"results": []}))
    async with httpx.AsyncClient(transport=transport) as http:
        service = _service(database, http)
        await _connect(service)
        client = await service.hubspot.client(PROJECT_ID)
        await client.owners()
        await client.owners()
    calls = [r for r in seen if r.url.path == hubspot.OWNERS]
    assert [r.headers["authorization"] for r in calls] == ["Bearer access-2"] * 2
    renewals = [r for r in seen if b"grant_type=refresh_token" in r.content]
    assert len(renewals) == 1 and b"refresh-1" in renewals[0].content


async def test_a_rejected_token_is_renewed_and_the_call_sent_again():
    database, seen = FakeIntegrationDatabase(), []

    def api(request):
        old = request.headers["authorization"] == "Bearer access-1"
        return reply(401, {}) if old else reply(201, {"id": "9"})

    async with httpx.AsyncClient(transport=mocked(seen, api=api)) as http:
        service = _service(database, http)
        await _connect(service)
        client = await service.hubspot.client(PROJECT_ID)
        assert await client.create_contact({"firstname": "Ada"}) == "9"


async def test_a_revoked_app_marks_the_connection_for_reconnect():
    database = FakeIntegrationDatabase()
    async with httpx.AsyncClient(transport=mocked([], expires=60, refresh=400)) as http:
        service = _service(database, http)
        await _connect(service)
        client = await service.hubspot.client(PROJECT_ID)
        with pytest.raises(IntegrationAuthorizationError):
            await client.owners()
    connection = database.connections[(PROJECT_ID, HUBSPOT_PROVIDER)]
    assert connection.last_error_code == "reauthorization_required"


def direct(api, seen=None):
    """A client with a fixed token over `api`."""

    async def token(rejected):
        return "t"

    async def handler(request):
        if seen is not None:
            seen.append(request)
        return api(request)

    return hubspot.HubSpotClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)), token)


async def test_the_client_adds_a_contact_a_note_and_a_task_and_nothing_else():
    seen = []
    client = direct(lambda r: reply(201, {"id": "7"}), seen)
    await client.create_contact({"firstname": "Ada"})
    await client.add_note("7", {"hs_note_body": "why"})
    await client.add_task("7", {"hs_task_subject": "Reply"})
    kinds = [json.loads(r.content)["associations"] for r in seen]
    assert kinds[0] == []
    assert [k[0]["types"][0]["associationTypeId"] for k in kinds[1:]] == [202, 204]
    assert all(k[0]["to"] == {"id": "7"} for k in kinds[1:])
    for method, path in (
        ("PATCH", f"{hubspot.CONTACTS}/7"),
        ("DELETE", f"{hubspot.CONTACTS}/7"),
        ("POST", f"{hubspot.CONTACTS}/merge"),
        ("POST", f"{hubspot.CONTACTS}/batch/update"),
        ("GET", "/crm/objects/2026-09/deals"),
        ("GET", f"{hubspot.CONTACTS}/7/../../deals"),
    ):
        with pytest.raises(ServiceCallRefused):
            await client._call(method, path)
    assert len(seen) == 3


async def test_refusals_are_named_and_carry_nothing_hubspot_said():
    client = direct(lambda r: reply(409, {"message": "Ada Lovelace exists"}))
    with pytest.raises(hubspot.HubSpotWriteRefused) as refused:
        await client.create_contact({"firstname": "Ada"})
    assert "Ada" not in str(refused.value)
    with pytest.raises(WorkflowInputError, match="linkedin_property"):
        await direct(lambda r: reply(400, {})).search_contacts([[]], [])
    with pytest.raises(IntegrationAuthorizationError, match="reconnect HubSpot"):
        await direct(lambda r: reply(403, {})).owners()


async def test_a_rate_limited_call_waits_and_goes_again(monkeypatch):
    waits = []

    async def sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(hubspot.asyncio, "sleep", sleep)
    answers = [reply(429, {}, **{"retry-after": "2"}), reply(201, {"id": "7"})]
    assert await direct(lambda r: answers.pop(0)).create_contact({}) == "7"
    assert waits == [2]
    with pytest.raises(IntegrationRateLimitedError):
        await direct(lambda r: reply(429, {})).owners()


async def test_owners_read_every_page():
    def api(request):
        if "after" in request.url.params:
            return reply(200, {"results": [{"id": "2", "email": "Alex@client.example"}]})
        return reply(
            200,
            {
                "results": [{"id": "1", "email": "sam@client.example"}],
                "paging": {"next": {"after": "x"}},
            },
        )

    assert await direct(api).owners() == {"sam@client.example": "1", "alex@client.example": "2"}


def test_the_app_definition_asks_for_the_scopes_the_code_uses():
    path = Path(__file__).parents[1] / "infra/hubspot-app/src/app/app-hsmeta.json"
    auth = json.loads(path.read_text())["config"]["auth"]
    assert auth["requiredScopes"] == list(hubspot.SCOPES)
    assert all(
        u.endswith(f"/integrations/callback/{hubspot.CALLBACK}") for u in auth["redirectUrls"]
    )
