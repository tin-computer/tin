"""Project-owned HubSpot connection: add Tin's leads to a client's HubSpot.

A HubSpot admin adds Tin's app to their account through OAuth (client secret on the token
exchange; HubSpot's flow has no PKCE). Access tokens last 30 minutes, so the refresh token is
kept beside them and renewed under the per-connection refresh lock. The client reads owners and
contacts and sends three writes: create a contact, a note or a task. Tin never changes or
deletes what is already in HubSpot. Tokens are stored encrypted and never leave the switchboard;
`people.hubspot_handover` works through `HubSpotClient`.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlencode
from uuid import UUID, uuid4

import httpx

from tin_lite.connection_records import open_credential, read_bounded_json, seal_credential
from tin_lite.integrations import (
    HUBSPOT_PROVIDER,
    IntegrationAuthorizationError,
    IntegrationRateLimitedError,
    IntegrationUpstreamError,
    ServiceCallRefused,
)
from tin_lite.workflow_inputs import WorkflowInputError

AUTHORIZE = "https://app.hubspot.com/oauth/authorize"
API = "https://api.hubapi.com"
VERSION = "2026-09"
TOKEN_URL = f"{API}/oauth/{VERSION}/token"  # noqa: S105
CALLBACK = "hubspot"
CONTACTS = f"/crm/objects/{VERSION}/contacts"
NOTES = f"/crm/objects/{VERSION}/notes"
TASKS = f"/crm/objects/{VERSION}/tasks"
OWNERS = f"/crm/owners/{VERSION}"
# Notes and tasks on a contact come with the contact scopes; owners need their own. HubSpot adds
# "oauth" to every app's required scopes, and the consent link must name every required one.
SCOPES = (
    "oauth",
    "crm.objects.contacts.read",
    "crm.objects.contacts.write",
    "crm.objects.owners.read",
)
CAPABILITIES = ("leads.write",)
# HubSpot's own association types: a note, and a task, on a contact.
NOTE_TO_CONTACT, TASK_TO_CONTACT = 202, 204
WRITES = frozenset({CONTACTS, NOTES, TASKS})
READS = (
    ("GET", re.compile(rf"^{re.escape(OWNERS)}$")),
    ("GET", re.compile(rf"^{re.escape(CONTACTS)}/[0-9]{{1,20}}$")),
    ("POST", re.compile(rf"^{re.escape(CONTACTS)}/search$")),
    ("POST", re.compile(rf"^({re.escape(NOTES)}|{re.escape(TASKS)})/batch/read$")),
)
REFRESH_MARGIN_SECONDS = 120
MAX_BYTES = 4_000_000
SEARCH_LIMIT = 100
BATCH = 100
# HubSpot allows five searches a second; a refused call was never carried out, so it is sent
# again after a short wait.
RATE_TRIES, RATE_WAIT = 4, 10


class HubSpotWriteRefused(Exception):
    """HubSpot refused one write (a value it won't take). The rest of a handover goes on."""


def oauth_ready(settings: Any) -> bool:
    return bool(
        getattr(settings, "hubspot_oauth_enabled", False)
        and getattr(settings, "hubspot_client_id", None)
        and getattr(settings, "hubspot_client_secret", None)
    )


def authorization_url(settings: Any, *, state: str, redirect: str) -> str:
    query = urlencode(
        {
            "client_id": settings.hubspot_client_id,
            "redirect_uri": redirect,
            "scope": " ".join(SCOPES),
            "state": state,
        }
    )
    return f"{AUTHORIZE}?{query}"


def _tokens(value: Any, *, previous_refresh: str | None = None) -> dict[str, Any]:
    value = value if isinstance(value, dict) else {}
    access = value.get("access_token")
    refresh = value.get("refresh_token") or previous_refresh
    expires = value.get("expires_in")
    if (
        not isinstance(access, str)
        or not access
        or not isinstance(refresh, str)
        or not refresh
        or type(expires) is not int
        or expires <= 0
    ):
        raise IntegrationUpstreamError("HubSpot returned an incomplete token response")
    return {
        "access_token": access,
        "refresh_token": refresh,
        "expires_at": time.time() + expires,
    }


class HubSpotClient:
    """Reads, and three writes. `token` returns a live access token; given the one HubSpot just
    rejected it renews it."""

    def __init__(
        self, http: httpx.AsyncClient, token: Callable[[str | None], Awaitable[str]]
    ) -> None:
        self._http, self._token = http, token

    async def _call(
        self, method: str, path: str, *, params: dict | None = None, body: dict | None = None
    ) -> dict[str, Any]:
        write = method == "POST" and path in WRITES
        if not write and not any(method == verb and pattern.match(path) for verb, pattern in READS):
            raise ServiceCallRefused(
                "Tin reads contacts and owners in HubSpot and only adds contacts, notes and tasks",
                code="refused",
            )
        token = await self._token(None)
        renewed = False
        for attempt in range(RATE_TRIES):
            status, retry_after, payload = await self._send(method, path, token, params, body)
            if status == 401 and not renewed:
                # A definite refusal, so sending it again is safe even for a write.
                renewed = True
                token = await self._token(token)
                status, retry_after, payload = await self._send(method, path, token, params, body)
            if status != 429:
                break
            if attempt + 1 < RATE_TRIES:
                await asyncio.sleep(min(retry_after or 1, RATE_WAIT))
        if status in {401, 403}:
            raise IntegrationAuthorizationError(
                "HubSpot no longer gives Tin the access it needs; reconnect HubSpot in Integrations"
            )
        if status == 429:
            raise IntegrationRateLimitedError(
                "HubSpot rate-limited Tin", retry_after=min(retry_after or 30, 3600)
            )
        if write and status in {400, 409, 422}:
            # HubSpot's own text may name a person; keep only that it refused.
            raise HubSpotWriteRefused("HubSpot did not accept what Tin tried to add")
        if status not in {200, 201} or not isinstance(payload, dict):
            if status == 400:
                raise WorkflowInputError(
                    "HubSpot could not search its contacts; check `linkedin_property` in "
                    "crm/handover.yaml"
                )
            raise IntegrationUpstreamError("HubSpot is temporarily unavailable")
        return payload

    async def _send(
        self, method: str, path: str, token: str, params: dict | None, body: dict | None
    ) -> tuple[int, int | None, Any]:
        try:
            async with self._http.stream(
                method,
                f"{API}{path}",
                params=params,
                json=body,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json",
                    "Accept-Encoding": "identity",
                },
                follow_redirects=False,
                timeout=60.0,
            ) as response:
                raw = response.headers.get("retry-after", "")
                retry_after = int(raw) if raw.isdigit() else None
                if response.status_code not in {200, 201}:
                    return response.status_code, retry_after, None
                payload = await read_bounded_json(response, maximum=MAX_BYTES, provider="HubSpot")
                return response.status_code, retry_after, payload
        except httpx.HTTPError:
            raise IntegrationUpstreamError("HubSpot could not be reached") from None

    async def owners(self) -> dict[str, str]:
        """Every current owner's id, by lowercase email."""

        found: dict[str, str] = {}
        after = None
        while True:
            params = {"limit": 100, **({"after": after} if after else {})}
            page = await self._call("GET", OWNERS, params=params)
            for owner in page.get("results") or []:
                if isinstance(owner, dict) and owner.get("email") and owner.get("id"):
                    found[str(owner["email"]).lower()] = str(owner["id"])
            following = ((page.get("paging") or {}).get("next") or {}).get("after")
            if not following or following == after:
                return found
            after = following

    async def search_contacts(
        self, groups: list[list[dict[str, str]]], properties: list[str]
    ) -> tuple[list[dict[str, Any]], bool]:
        """Contacts matching any group of filters, and whether that is all of them."""

        page = await self._call(
            "POST",
            f"{CONTACTS}/search",
            body={
                "filterGroups": [{"filters": filters} for filters in groups],
                "properties": properties,
                "limit": SEARCH_LIMIT,
            },
        )
        rows = [
            row
            for row in page.get("results") or []
            if isinstance(row, dict) and str(row.get("id") or "").isdigit()
        ]
        return rows, int(page.get("total") or 0) <= len(rows)

    async def activity_bodies(self, contact_id: str) -> tuple[list[str], list[str]]:
        """The text of the notes, and of the tasks, on a contact."""

        contact = await self._call(
            "GET", f"{CONTACTS}/{contact_id}", params={"associations": "notes,tasks"}
        )
        linked = contact.get("associations") or {}
        bodies = []
        for kind, path, field in (
            ("notes", NOTES, "hs_note_body"),
            ("tasks", TASKS, "hs_task_body"),
        ):
            ids = list(
                dict.fromkeys(
                    str(row["id"])
                    for row in (linked.get(kind) or {}).get("results") or []
                    if isinstance(row, dict) and row.get("id")
                )
            )
            texts: list[str] = []
            for start in range(0, len(ids), BATCH):
                page = await self._call(
                    "POST",
                    f"{path}/batch/read",
                    body={
                        "inputs": [{"id": item} for item in ids[start : start + BATCH]],
                        "properties": [field],
                        "propertiesWithHistory": [],
                    },
                )
                texts += [
                    str((row.get("properties") or {}).get(field) or "")
                    for row in page.get("results") or []
                ]
            bodies.append(texts)
        return bodies[0], bodies[1]

    async def _create(self, path: str, properties: dict[str, str], to: tuple | None = None) -> str:
        associations = []
        if to is not None:
            contact_id, type_id = to
            associations = [
                {
                    "to": {"id": contact_id},
                    "types": [
                        {"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": type_id}
                    ],
                }
            ]
        made = await self._call(
            "POST", path, body={"properties": properties, "associations": associations}
        )
        if not str(made.get("id") or "").isdigit():
            raise IntegrationUpstreamError("HubSpot returned an invalid response")
        return str(made["id"])

    async def create_contact(self, properties: dict[str, str]) -> str:
        return await self._create(CONTACTS, properties)

    async def add_note(self, contact_id: str, properties: dict[str, str]) -> str:
        return await self._create(NOTES, properties, (contact_id, NOTE_TO_CONTACT))

    async def add_task(self, contact_id: str, properties: dict[str, str]) -> str:
        return await self._create(TASKS, properties, (contact_id, TASK_TO_CONTACT))


class HubSpotConnection:
    def __init__(self, integrations: Any) -> None:
        self.integrations = integrations
        self.db = integrations._database

    @property
    def _http(self) -> httpx.AsyncClient:
        return self.integrations._client

    async def _attempt(self, state: str, clerk_user_id: str, *, include_used: bool):
        if not isinstance(state, str) or not 1 <= len(state) <= 256:
            raise IntegrationAuthorizationError("HubSpot connection attempt has expired")
        attempt = await self.db.get_integration_auth_attempt(
            token_hash=hashlib.sha256(state.encode()).hexdigest(),
            provider_key=HUBSPOT_PROVIDER,
            clerk_user_id=clerk_user_id,
            include_used=include_used,
        )
        if attempt is None:
            raise IntegrationAuthorizationError("HubSpot connection attempt has expired")
        return attempt

    async def pending_project(self, *, state: str, clerk_user_id: str) -> UUID:
        return (await self._attempt(state, clerk_user_id, include_used=True)).project_id

    async def _token_request(self, path: str, values: dict[str, str]) -> dict[str, Any]:
        settings = self.integrations._settings
        try:
            async with self._http.stream(
                "POST",
                path,
                data={
                    **values,
                    "client_id": settings.hubspot_client_id,
                    "client_secret": settings.hubspot_client_secret.get_secret_value(),
                },
                headers={"Accept": "application/json", "Accept-Encoding": "identity"},
                follow_redirects=False,
                timeout=20.0,
            ) as response:
                if response.status_code in {400, 401, 403}:
                    raise IntegrationAuthorizationError(
                        "HubSpot did not accept the connection; connect HubSpot again"
                    )
                if response.status_code != 200:
                    raise IntegrationUpstreamError("HubSpot is temporarily unavailable")
                payload = await read_bounded_json(response, maximum=64_000, provider="HubSpot")
        except httpx.HTTPError:
            raise IntegrationUpstreamError("HubSpot could not be reached") from None
        if not isinstance(payload, dict):
            raise IntegrationUpstreamError("HubSpot returned an invalid response")
        return payload

    async def complete(self, *, state: str, code: str, clerk_user_id: str):
        self.integrations._require_configured(HUBSPOT_PROVIDER)
        state_hash = hashlib.sha256((state or "").encode()).hexdigest()
        attempt = await self.db.consume_integration_auth_attempt(
            token_hash=state_hash, provider_key=HUBSPOT_PROVIDER, clerk_user_id=clerk_user_id
        )
        if attempt is None:
            used = await self._attempt(state, clerk_user_id, include_used=True)
            existing = await self.db.get_integration_connection(
                project_id=used.project_id, provider_key=HUBSPOT_PROVIDER
            )
            if existing is not None and existing.configuration.get("auth_attempt") == state_hash:
                return existing
            raise IntegrationAuthorizationError("HubSpot connection attempt has expired")
        if not isinstance(code, str) or not 1 <= len(code) <= 2048:
            raise IntegrationAuthorizationError("HubSpot did not return an authorization code")
        tokens = _tokens(
            await self._token_request(
                TOKEN_URL,
                {
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": self.integrations._callback_url(CALLBACK),
                },
            )
        )
        about = await self._token_request(
            f"{TOKEN_URL}/introspect",
            {"token_type_hint": "access_token", "access_token": tokens["access_token"]},
        )
        portal = about.get("hub_id")
        if about.get("active") is not True or type(portal) is not int:
            raise IntegrationAuthorizationError("HubSpot did not confirm the account")
        scopes = {item for item in about.get("scopes") or [] if isinstance(item, str)}
        if not set(SCOPES) <= scopes:
            raise IntegrationAuthorizationError("HubSpot did not grant the access Tin asks for")
        name = str(about.get("hub_domain") or portal)[:100]
        async with self.db.integration_refresh_lock(
            project_id=attempt.project_id, provider_key=HUBSPOT_PROVIDER
        ):
            ciphertext, version = self._seal(attempt.project_id, tokens)
            connection = await self.db.upsert_integration_connection(
                project_id=attempt.project_id,
                provider_key=HUBSPOT_PROVIDER,
                external_account_id=str(portal),
                external_account_label=name,
                configuration={
                    "portal_id": portal,
                    "granted_scopes": sorted(scopes),
                    "granted_capabilities": list(CAPABILITIES),
                    "oauth_client_id": self.integrations._settings.hubspot_client_id,
                    "auth_attempt": state_hash,
                },
                credential_ciphertext=ciphertext,
                credential_key_version=version,
                connected_by_clerk_user_id=clerk_user_id,
            )
        await self.integrations._record_activity(
            connection,
            "integration_connected",
            f"HubSpot account {name} connected.",
            suffix=str(uuid4()),
        )
        return connection

    def _seal(self, project_id: UUID, tokens: dict[str, Any]):
        return seal_credential(
            self.integrations,
            project_id=project_id,
            provider_key=HUBSPOT_PROVIDER,
            value=json.dumps(tokens),
        )

    def _open(self, connection: Any) -> dict[str, Any]:
        try:
            tokens = json.loads(open_credential(self.integrations, connection))
            if tokens["access_token"] and tokens["refresh_token"]:
                return tokens
        except (ValueError, TypeError, KeyError):
            pass
        raise IntegrationAuthorizationError("Reconnect HubSpot to restore its credential")

    async def connection(self, project_id: UUID):
        self.integrations._require_configured(HUBSPOT_PROVIDER)
        connection = await self.db.get_integration_connection(
            project_id=project_id, provider_key=HUBSPOT_PROVIDER
        )
        if (
            connection is None
            or connection.status != "connected"
            or connection.credential_ciphertext is None
        ):
            raise IntegrationAuthorizationError("Connect or reconnect HubSpot in this project")
        return connection

    async def access_token(self, connection: Any, *, rejected: str | None = None) -> str:
        """A live access token, renewed when it is about to expire or HubSpot rejected it."""

        def live(tokens: dict[str, Any]) -> bool:
            if rejected is not None:
                return tokens["access_token"] != rejected
            return tokens.get("expires_at", 0) - time.time() > REFRESH_MARGIN_SECONDS

        async with self.db.integration_refresh_lock(
            project_id=connection.project_id, provider_key=HUBSPOT_PROVIDER
        ):
            current = await self.connection(connection.project_id)
            if current.id != connection.id:
                raise IntegrationAuthorizationError("HubSpot connection changed; start again")
            tokens = self._open(current)
            if live(tokens):
                return tokens["access_token"]
            try:
                payload = await self._token_request(
                    TOKEN_URL,
                    {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]},
                )
            except IntegrationAuthorizationError:
                await self.db.mark_integration_attention(
                    project_id=current.project_id,
                    provider_key=HUBSPOT_PROVIDER,
                    error_code="reauthorization_required",
                )
                raise
            renewed = _tokens(payload, previous_refresh=tokens["refresh_token"])
            ciphertext, version = self._seal(current.project_id, renewed)
            stored = await self.db.update_integration_credential(
                project_id=current.project_id,
                provider_key=HUBSPOT_PROVIDER,
                connection_id=current.id,
                credential_ciphertext=ciphertext,
                credential_key_version=version,
            )
            if not stored:
                raise IntegrationAuthorizationError("HubSpot connection changed; start again")
            return renewed["access_token"]

    async def client(self, project_id: UUID) -> HubSpotClient:
        connection = await self.connection(project_id)

        async def token(rejected: str | None) -> str:
            return await self.access_token(connection, rejected=rejected)

        return HubSpotClient(self._http, token)
