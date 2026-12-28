"""Project-owned Attio connection: read the lists a project maps into People, and add leads.

The founder adds Tin's Attio app to their workspace through OAuth (a workspace-level token, PKCE
S256, the client secret on the token exchange). Attio tokens do not expire and have no refresh
token, so there is no refresh lock or rotation. Reading needs the read scopes; a grant that
also holds `WRITE_SCOPES` lets Tin hand its leads over (crm_handover.py). The client sends GET,
the read-only `query` endpoints and three writes: create a person, put a person on a list, add
a note. Tin never changes or deletes what is already in Attio. The token is stored encrypted
and never leaves the switchboard; `people.crm_sync` reads and writes through `AttioClient`.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode
from uuid import UUID, uuid4

import httpx

from tin_lite.connection_records import open_credential, read_bounded_json, seal_credential
from tin_lite.integrations import (
    ATTIO_PROVIDER,
    IntegrationAuthorizationError,
    IntegrationRateLimitedError,
    IntegrationUpstreamError,
    ServiceCallRefused,
)
from tin_lite.workflow_inputs import WorkflowInputError


class AttioWriteRefused(Exception):
    """Attio refused one write (a value it won't take). The rest of a handover goes on."""


AUTHORIZE = "https://app.attio.com/authorize"
EXCHANGE = "https://app.attio.com/oauth/token"
REVOKE = "https://app.attio.com/oauth/revoke"
API = "https://api.attio.com/v2"
CALLBACK = "attio"
# What Tin's app asks for (set on the app at build.attio.com, not in the authorize URL), and
# what a grant must hold to read lists of people.
REQUIRED_SCOPES = frozenset(
    {
        "record_permission:read",
        "object_configuration:read",
        "list_entry:read",
        "list_configuration:read",
    }
)
# What handing leads over needs on top: create a person, put them on a list, add a note. A
# grant without these still reads; Tin then skips the handover and says so.
WRITE_SCOPES = frozenset(
    {"record_permission:read-write", "list_entry:read-write", "note:read-write"}
)
CAPABILITIES = ("lists.read",)
WRITE_CAPABILITY = "leads.write"
# The only paths Tin writes to, by method.
WRITES = (
    ("POST", re.compile(r"^/objects/people/records$")),
    ("PUT", re.compile(r"^/lists/[A-Za-z0-9_-]{1,100}/entries$")),
    ("POST", re.compile(r"^/notes$")),
)
PAGE = 500
# A runaway guard far above any list a client keeps (Cruvo's largest holds about 6,000).
MAX_ROWS = 100_000
MAX_BYTES = 16_000_000


def oauth_ready(settings: Any) -> bool:
    return bool(
        getattr(settings, "attio_oauth_enabled", False)
        and getattr(settings, "attio_client_id", None)
        and getattr(settings, "attio_client_secret", None)
    )


def authorization_url(settings: Any, *, state: str, challenge: str, redirect: str) -> str:
    query = urlencode(
        {
            "client_id": settings.attio_client_id,
            "response_type": "code",
            "redirect_uri": redirect,
            "state": state,
            "token_level": "workspace",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    return f"{AUTHORIZE}?{query}"


def _scopes(value: Any) -> set[str]:
    return {part for part in str(value or "").split() if part}


def holds(granted: Any, needed: frozenset[str]) -> bool:
    """Whether a grant covers `needed`. `x:read-write` covers `x:read`."""

    have = set(granted or ())
    return all(
        scope in have or (scope.endswith(":read") and f"{scope}-write" in have) for scope in needed
    )


def can_write(connection: Any) -> bool:
    """Whether this connection's grant lets Tin add leads to the workspace."""

    return holds((connection.configuration or {}).get("granted_scopes"), WRITE_SCOPES)


class AttioClient:
    """Reads, and three writes, with one token. `on_unauthorized` runs once when Attio rejects
    the token."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        token: str,
        *,
        on_unauthorized: Callable[[], Any] | None = None,
    ) -> None:
        self._http, self._token, self._on_unauthorized = http, token, on_unauthorized

    async def _call(self, method: str, path: str, body: dict | None = None) -> dict[str, Any]:
        write = any(method == verb and pattern.match(path) for verb, pattern in WRITES)
        read = method == "GET" or (method == "POST" and path.endswith("/query"))
        if not (read or write):
            raise ServiceCallRefused(
                "Tin reads from Attio and only adds people, list entries and notes",
                code="refused",
            )
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
            "Accept-Encoding": "identity",
        }
        try:
            async with self._http.stream(
                method,
                f"{API}{path}",
                headers=headers,
                json=body,
                follow_redirects=False,
                timeout=60.0,
            ) as response:
                if response.status_code in {401, 403}:
                    if self._on_unauthorized is not None:
                        await self._on_unauthorized()
                    raise IntegrationAuthorizationError(
                        "Attio no longer accepts Tin's access; reconnect Attio in Integrations"
                    )
                if response.status_code == 404:
                    # A list or object crm/universes.yaml names that this workspace doesn't have.
                    parts = path.split("/")
                    raise WorkflowInputError(
                        f"This Attio workspace has no list or object `{parts[2]}`; "
                        "check the slug in crm/universes.yaml"
                        if len(parts) > 2
                        else "Attio no longer has the person this note is for"
                    )
                if response.status_code == 429:
                    raw = response.headers.get("retry-after", "")
                    raise IntegrationRateLimitedError(
                        "Attio rate-limited Tin",
                        retry_after=min(int(raw), 3600) if raw.isdigit() else 30,
                    )
                if write and response.status_code in {400, 409, 422}:
                    # Attio's own text may name a person; keep only that it refused.
                    raise AttioWriteRefused("Attio did not accept what Tin tried to add")
                if response.status_code != 200:
                    raise IntegrationUpstreamError("Attio is temporarily unavailable")
                payload = await read_bounded_json(response, maximum=MAX_BYTES, provider="Attio")
        except httpx.HTTPError:
            raise IntegrationUpstreamError("Attio could not be reached") from None
        if not isinstance(payload, dict):
            raise IntegrationUpstreamError("Attio returned an invalid response")
        return payload

    async def create_person(self, values: dict[str, Any]) -> str:
        """A new person record; returns its record id."""

        data = (
            await self._call("POST", "/objects/people/records", {"data": {"values": values}})
        ).get("data")
        record = ((data or {}).get("id") or {}).get("record_id") if isinstance(data, dict) else None
        if not isinstance(record, str):
            raise IntegrationUpstreamError("Attio returned an invalid response")
        return record

    async def put_on_list(self, list_slug: str, record_id: str) -> None:
        """Put a person on a list, once: Attio keeps one entry per person for this call."""

        await self._call(
            "PUT",
            f"/lists/{list_slug}/entries",
            {
                "data": {
                    "parent_object": "people",
                    "parent_record_id": record_id,
                    "entry_values": {},
                }
            },
        )

    async def add_note(self, record_id: str, *, title: str, content: str) -> None:
        await self._call(
            "POST",
            "/notes",
            {
                "data": {
                    "parent_object": "people",
                    "parent_record_id": record_id,
                    "title": title,
                    "format": "markdown",
                    "content": content,
                }
            },
        )

    async def identify(self) -> dict[str, Any]:
        return await self._call("GET", "/self")

    async def query(self, path: str) -> list[dict]:
        """Every row of a records or entries query, page by page."""

        rows: list[dict] = []
        offset = 0
        while True:
            data = (await self._call("POST", path, {"limit": PAGE, "offset": offset})).get("data")
            if not isinstance(data, list):
                raise IntegrationUpstreamError("Attio returned an invalid response")
            rows.extend(item for item in data if isinstance(item, dict))
            if len(data) < PAGE:
                return rows
            if len(rows) >= MAX_ROWS:
                raise IntegrationUpstreamError("An Attio list is larger than Tin reads")
            offset += PAGE

    async def entries(self, list_slug: str) -> list[dict]:
        return await self.query(f"/lists/{list_slug}/entries/query")

    async def records(self, object_slug: str) -> dict[str, dict]:
        rows = await self.query(f"/objects/{object_slug}/records/query")
        return {
            row["id"]["record_id"]: row
            for row in rows
            if isinstance(row.get("id"), dict) and isinstance(row["id"].get("record_id"), str)
        }


class AttioConnection:
    def __init__(self, integrations: Any) -> None:
        self.integrations = integrations
        self.db = integrations._database

    @property
    def _http(self) -> httpx.AsyncClient:
        return self.integrations._client

    async def _attempt(self, state: str, clerk_user_id: str, *, include_used: bool):
        if not isinstance(state, str) or not 1 <= len(state) <= 256:
            raise IntegrationAuthorizationError("Attio connection attempt has expired")
        attempt = await self.db.get_integration_auth_attempt(
            token_hash=hashlib.sha256(state.encode()).hexdigest(),
            provider_key=ATTIO_PROVIDER,
            clerk_user_id=clerk_user_id,
            include_used=include_used,
        )
        if attempt is None:
            raise IntegrationAuthorizationError("Attio connection attempt has expired")
        return attempt

    async def pending_project(self, *, state: str, clerk_user_id: str) -> UUID:
        return (await self._attempt(state, clerk_user_id, include_used=True)).project_id

    async def _exchange(self, *, code: str, verifier: str) -> dict[str, Any]:
        settings = self.integrations._settings
        try:
            async with self._http.stream(
                "POST",
                EXCHANGE,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "client_id": settings.attio_client_id,
                    "client_secret": settings.attio_client_secret.get_secret_value(),
                    "redirect_uri": self.integrations._callback_url(CALLBACK),
                    "code_verifier": verifier,
                },
                headers={"Accept": "application/json", "Accept-Encoding": "identity"},
                follow_redirects=False,
                timeout=20.0,
            ) as response:
                if response.status_code in {400, 401}:
                    raise IntegrationAuthorizationError(
                        "Attio did not accept the connection; connect Attio again"
                    )
                if response.status_code != 200:
                    raise IntegrationUpstreamError("Attio is temporarily unavailable")
                payload = await read_bounded_json(response, maximum=64_000, provider="Attio")
        except httpx.HTTPError:
            raise IntegrationUpstreamError("Attio could not be reached") from None
        if not isinstance(payload, dict) or not isinstance(payload.get("access_token"), str):
            raise IntegrationAuthorizationError("Attio did not return an access token")
        return payload

    async def complete(self, *, state: str, code: str, clerk_user_id: str):
        self.integrations._require_configured(ATTIO_PROVIDER)
        state_hash = hashlib.sha256((state or "").encode()).hexdigest()
        attempt = await self.db.consume_integration_auth_attempt(
            token_hash=state_hash, provider_key=ATTIO_PROVIDER, clerk_user_id=clerk_user_id
        )
        if attempt is None:
            used = await self._attempt(state, clerk_user_id, include_used=True)
            existing = await self.db.get_integration_connection(
                project_id=used.project_id, provider_key=ATTIO_PROVIDER
            )
            if existing is not None and existing.configuration.get("auth_attempt") == state_hash:
                return existing
            raise IntegrationAuthorizationError("Attio connection attempt has expired")
        if not isinstance(code, str) or not 1 <= len(code) <= 2048:
            raise IntegrationAuthorizationError("Attio did not return an authorization code")
        cipher = self.integrations._cipher
        if attempt.pkce_verifier_ciphertext is None or cipher is None:
            raise IntegrationAuthorizationError("Attio connection attempt is invalid")
        verifier = cipher.decrypt(
            attempt.pkce_verifier_ciphertext, context=f"auth:{attempt.project_id}:{ATTIO_PROVIDER}"
        )
        payload = await self._exchange(code=code, verifier=verifier)
        token = payload["access_token"]
        me = await AttioClient(self._http, token).identify()
        if me.get("active") is not True or not isinstance(me.get("workspace_id"), str):
            raise IntegrationAuthorizationError("Attio did not confirm the workspace")
        scopes = _scopes(me.get("scope"))
        if not holds(scopes, REQUIRED_SCOPES):
            raise IntegrationAuthorizationError("Attio did not grant the read access Tin asks for")
        workspace = me["workspace_id"][:64]
        name = str(me.get("workspace_name") or me.get("workspace_slug") or workspace)[:100]
        async with self.db.integration_refresh_lock(
            project_id=attempt.project_id, provider_key=ATTIO_PROVIDER
        ):
            ciphertext, version = seal_credential(
                self.integrations,
                project_id=attempt.project_id,
                provider_key=ATTIO_PROVIDER,
                value=token,
            )
            connection = await self.db.upsert_integration_connection(
                project_id=attempt.project_id,
                provider_key=ATTIO_PROVIDER,
                external_account_id=workspace,
                external_account_label=name,
                configuration={
                    "workspace_id": workspace,
                    "workspace_name": name,
                    "workspace_slug": str(me.get("workspace_slug") or "")[:100],
                    "granted_scopes": sorted(scopes),
                    "granted_capabilities": [
                        *CAPABILITIES,
                        *([WRITE_CAPABILITY] if holds(scopes, WRITE_SCOPES) else []),
                    ],
                    "oauth_client_id": self.integrations._settings.attio_client_id,
                    "auth_attempt": state_hash,
                },
                credential_ciphertext=ciphertext,
                credential_key_version=version,
                connected_by_clerk_user_id=clerk_user_id,
            )
        await self.integrations._record_activity(
            connection,
            "integration_connected",
            f"Attio workspace {name} connected.",
            suffix=str(uuid4()),
        )
        return connection

    async def connection(self, project_id: UUID):
        self.integrations._require_configured(ATTIO_PROVIDER)
        connection = await self.db.get_integration_connection(
            project_id=project_id, provider_key=ATTIO_PROVIDER
        )
        if (
            connection is None
            or connection.status != "connected"
            or connection.credential_ciphertext is None
        ):
            raise IntegrationAuthorizationError("Connect or reconnect Attio in this project")
        return connection

    async def client(self, project_id: UUID) -> AttioClient:
        connection = await self.connection(project_id)
        try:
            token = open_credential(self.integrations, connection)
        except (ValueError, TypeError):
            raise IntegrationAuthorizationError(
                "Reconnect Attio to restore its credential"
            ) from None

        async def needs_attention() -> None:
            await self.db.mark_integration_attention(
                project_id=project_id,
                provider_key=ATTIO_PROVIDER,
                error_code="reauthorization_required",
            )

        return AttioClient(self._http, token, on_unauthorized=needs_attention)

    async def revoke(self, connection: Any) -> None:
        try:
            token = open_credential(self.integrations, connection)
            await self._http.post(
                REVOKE,
                data={"token": token},
                headers={"Accept-Encoding": "identity"},
                follow_redirects=False,
                timeout=20.0,
            )
        except Exception:  # noqa: BLE001 - the local disconnect remains authoritative
            return
