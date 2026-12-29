"""Attio's OAuth connection and read-only client, against a mocked Attio."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from pydantic import SecretStr
from test_integrations import PROJECT_ID, USER_ID, FakeIntegrationDatabase, settings

from tin_lite import attio_connection
from tin_lite.integrations import (
    ATTIO_PROVIDER,
    IntegrationAuthorizationError,
    IntegrationService,
    ServiceCallRefused,
)

CLIENT_ID = "00000000-0000-4000-8000-00000000a771"
SCOPES = " ".join(sorted(attio_connection.REQUIRED_SCOPES))


def attio_settings():
    return settings(
        attio_oauth_enabled=True,
        attio_client_id=CLIENT_ID,
        attio_client_secret=SecretStr("attio-app-secret"),
    )


def reply(status: int, body: dict) -> httpx.Response:
    """A streamed JSON response, as Tin reads Attio's with a byte bound."""

    raw = json.dumps(body).encode()
    return httpx.Response(
        status, headers={"content-type": "application/json"}, stream=httpx.ByteStream(raw)
    )


def attio(*, me: dict | None = None, exchange: int = 200, api: int = 200, seen=None):
    """A mocked Attio: token exchange, /v2/self, one-page queries and revoke."""

    async def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.url.path == "/oauth/token":
            if exchange != 200:
                return reply(exchange, {"error": "invalid_grant"})
            return reply(200, {"access_token": "attio-token", "token_type": "Bearer"})
        if request.url.path == "/oauth/revoke":
            return reply(200, {})
        if api != 200:
            return reply(api, {"message": "nope"})
        if request.url.path == "/v2/self":
            return reply(
                200,
                me
                or {
                    "active": True,
                    "scope": SCOPES,
                    "workspace_id": "ws-cruvo",
                    "workspace_name": "Cruvo",
                    "workspace_slug": "cruvo",
                },
            )
        if request.url.path.endswith("/query"):
            return reply(200, {"data": [{"id": {"record_id": "r1"}}]})
        if request.method == "POST" and request.url.path == "/v2/objects/people/records":
            if b"refuse" in request.content:
                return reply(400, {"message": "Ada Lovelace is not valid"})
            return reply(200, {"data": {"id": {"record_id": "r-new"}}})
        if request.method == "PUT" and request.url.path == "/v2/lists/tin_leads/entries":
            return reply(200, {"data": {}})
        if request.method == "POST" and request.url.path == "/v2/notes":
            return reply(200, {"data": {}})
        raise AssertionError(f"unexpected Attio request {request.method} {request.url}")

    return httpx.MockTransport(handler)


async def _connect(service) -> tuple[str, object]:
    started = await service.start_connect(
        project_id=PROJECT_ID, provider_key=ATTIO_PROVIDER, clerk_user_id=USER_ID
    )
    query = parse_qs(urlsplit(started.authorization_url).query)
    state = query["state"][0]
    connection = await service.attio.complete(state=state, code="one-time", clerk_user_id=USER_ID)
    return started.authorization_url, connection


@pytest.mark.asyncio
async def test_connect_uses_pkce_exchanges_with_the_secret_and_seals_the_token() -> None:
    database, seen = FakeIntegrationDatabase(), []
    async with httpx.AsyncClient(transport=attio(seen=seen)) as client:
        service = IntegrationService(database=database, settings=attio_settings(), client=client)  # type: ignore[arg-type]
        url, connection = await _connect(service)

    assert url.startswith(attio_connection.AUTHORIZE + "?")
    query = parse_qs(urlsplit(url).query)
    assert query["client_id"] == [CLIENT_ID]
    assert query["response_type"] == ["code"]
    assert query["token_level"] == ["workspace"]
    assert query["code_challenge_method"] == ["S256"]
    assert query["redirect_uri"][0].endswith("/integrations/callback/attio")
    exchange = parse_qs(seen[0].content.decode())
    assert exchange["client_secret"] == ["attio-app-secret"]
    assert exchange["code"] == ["one-time"] and exchange["code_verifier"][0]
    assert exchange["redirect_uri"] == query["redirect_uri"]
    assert seen[1].headers["authorization"] == "Bearer attio-token"
    assert connection.external_account_label == "Cruvo"
    assert connection.configuration["granted_capabilities"] == ["lists.read"]
    assert b"attio-token" not in connection.credential_ciphertext


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "me",
    [
        {"active": False, "scope": SCOPES, "workspace_id": "ws"},
        {"active": True, "scope": "record_permission:read", "workspace_id": "ws"},
    ],
    ids=["inactive", "missing-scope"],
)
async def test_connect_refuses_an_inactive_token_or_a_partial_grant(me) -> None:
    database = FakeIntegrationDatabase()
    async with httpx.AsyncClient(transport=attio(me=me)) as client:
        service = IntegrationService(database=database, settings=attio_settings(), client=client)  # type: ignore[arg-type]
        with pytest.raises(IntegrationAuthorizationError):
            await _connect(service)
    assert (PROJECT_ID, ATTIO_PROVIDER) not in database.connections


@pytest.mark.asyncio
async def test_connect_refuses_a_code_attio_rejects() -> None:
    async with httpx.AsyncClient(transport=attio(exchange=400)) as client:
        service = IntegrationService(
            database=FakeIntegrationDatabase(),  # type: ignore[arg-type]
            settings=attio_settings(),  # type: ignore[arg-type]
            client=client,
        )
        with pytest.raises(IntegrationAuthorizationError, match="connect Attio again"):
            await _connect(service)


@pytest.mark.asyncio
async def test_a_rejected_token_marks_the_connection_for_reconnect() -> None:
    database = FakeIntegrationDatabase()
    async with httpx.AsyncClient(transport=attio()) as client:
        service = IntegrationService(database=database, settings=attio_settings(), client=client)  # type: ignore[arg-type]
        await _connect(service)
    async with httpx.AsyncClient(transport=attio(api=401)) as client:
        service = IntegrationService(database=database, settings=attio_settings(), client=client)  # type: ignore[arg-type]
        reader = await service.attio.client(PROJECT_ID)
        with pytest.raises(IntegrationAuthorizationError, match="reconnect Attio"):
            await reader.entries("hr_wave_1")
    connection = database.connections[(PROJECT_ID, ATTIO_PROVIDER)]
    assert connection.last_error_code == "reauthorization_required"


@pytest.mark.asyncio
async def test_client_only_reads_and_queries_page_by_page() -> None:
    seen = []
    async with httpx.AsyncClient(transport=attio(seen=seen)) as client:
        reader = attio_connection.AttioClient(client, "attio-token")
        assert await reader.records("people") == {"r1": {"id": {"record_id": "r1"}}}
        for method, path in (("POST", "/lists/x/entries"), ("DELETE", "/lists/x/entries/query")):
            with pytest.raises(ServiceCallRefused):
                await reader._call(method, path)
    assert [r.method for r in seen] == ["POST"]
    assert json.loads(seen[0].content) == {"limit": attio_connection.PAGE, "offset": 0}


@pytest.mark.asyncio
async def test_disconnect_revokes_the_token() -> None:
    database, seen = FakeIntegrationDatabase(), []
    async with httpx.AsyncClient(transport=attio(seen=seen)) as client:
        service = IntegrationService(database=database, settings=attio_settings(), client=client)  # type: ignore[arg-type]
        await _connect(service)
        await service.disconnect(project_id=PROJECT_ID, provider_key=ATTIO_PROVIDER)
    revoke = [r for r in seen if r.url.path == "/oauth/revoke"]
    assert len(revoke) == 1 and parse_qs(revoke[0].content.decode())["token"] == ["attio-token"]


@pytest.mark.asyncio
async def test_client_adds_a_person_a_list_entry_and_a_note_and_nothing_else() -> None:
    seen = []
    async with httpx.AsyncClient(transport=attio(seen=seen)) as client:
        writer = attio_connection.AttioClient(client, "attio-token")
        assert await writer.create_person({"linkedin": ["https://www.linkedin.com/in/ada"]}) == (
            "r-new"
        )
        await writer.put_on_list("tin_leads", "r-new")
        await writer.add_note("r-new", title="Lead from Tin", content="**why**")
        with pytest.raises(attio_connection.AttioWriteRefused) as refusal:
            await writer.create_person({"linkedin": ["refuse"]})
        assert "Ada" not in str(refusal.value)
        for method, path in (
            ("PATCH", "/objects/people/records/r-new"),
            ("PUT", "/objects/people/records"),
            ("DELETE", "/lists/tin_leads/entries/e1"),
            ("POST", "/objects/companies/records"),
            ("POST", "/lists"),
        ):
            with pytest.raises(ServiceCallRefused):
                await writer._call(method, path)
    assert [(r.method, r.url.path) for r in seen] == [
        ("POST", "/v2/objects/people/records"),
        ("PUT", "/v2/lists/tin_leads/entries"),
        ("POST", "/v2/notes"),
        ("POST", "/v2/objects/people/records"),
    ]
    assert json.loads(seen[1].content)["data"]["parent_record_id"] == "r-new"
    assert json.loads(seen[2].content)["data"]["format"] == "markdown"


def test_a_read_write_grant_reads_too_and_only_a_full_grant_writes() -> None:
    read = attio_connection.REQUIRED_SCOPES
    write = {
        "record_permission:read-write",
        "object_configuration:read",
        "list_entry:read-write",
        "list_configuration:read",
        "note:read-write",
    }
    assert attio_connection.holds(write, read)
    assert attio_connection.holds(write, attio_connection.WRITE_SCOPES)
    assert not attio_connection.holds(read, attio_connection.WRITE_SCOPES)
    assert not attio_connection.holds(write - {"note:read-write"}, attio_connection.WRITE_SCOPES)
    assert not attio_connection.holds({"record_permission:read-write"}, read)
