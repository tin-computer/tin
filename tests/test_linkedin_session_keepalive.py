"""Unit tests for LinkedIn session expiry, Set-Cookie rotation and keep-alive."""

from __future__ import annotations

import base64
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from test_connection_collection import ACTOR, session_envelope

from tin_lite.connection_collection import CollectionError
from tin_lite.connection_collection_connection import (
    KEEPALIVE_EXTEND_DAYS,
    SESSION_COOKIE_DAYS,
    _li_at_expiry,
    keepalive_sessions,
)
from tin_lite.integrations import CredentialCipher
from tin_lite.linkedin_session import apply_set_cookies, check_account, headers, validate_session

NOW = datetime(2026, 12, 8, 12, 0, 0, tzinfo=UTC)


def _cookie(name, value, *, domain=".www.linkedin.com", path="/", expiration_date=None):
    item = {
        "name": name,
        "value": value,
        "domain": domain,
        "path": path,
        "secure": True,
        "http_only": name == "li_at",
        "same_site": "lax",
    }
    if expiration_date is not None:
        item["expiration_date"] = expiration_date
    return item


def test_li_at_expiry_keeps_full_cookie_lifetime_and_domain_precedence():
    year_out = NOW + timedelta(days=365)
    month_out = NOW + timedelta(days=30)
    day_out = NOW + timedelta(days=1)
    cookies = [
        _cookie("li_at", "sales", domain="sales.linkedin.com", expiration_date=day_out.timestamp()),
        _cookie("li_at", "broad", domain=".linkedin.com", expiration_date=month_out.timestamp()),
        _cookie(
            "li_at", "specific", domain=".www.linkedin.com", expiration_date=year_out.timestamp()
        ),
        _cookie("JSESSIONID", '"ajax:1"'),
    ]
    expiry, declared = _li_at_expiry(cookies, NOW)
    assert declared is True
    assert abs((expiry - year_out).total_seconds()) < 1


def test_li_at_expiry_falls_back_for_session_cookie_and_rejects_bad_stamps():
    expiry, declared = _li_at_expiry([_cookie("li_at", "session-only")], NOW)
    assert declared is False
    assert expiry == NOW + timedelta(days=SESSION_COOKIE_DAYS)

    # Booleans are not timestamps.
    expiry_bool, declared_bool = _li_at_expiry(
        [_cookie("li_at", "session-only", expiration_date=True)], NOW
    )
    assert declared_bool is False
    assert expiry_bool == NOW + timedelta(days=SESSION_COOKIE_DAYS)

    with pytest.raises(CollectionError, match="invalid_session"):
        _li_at_expiry([_cookie("li_at", "bad", expiration_date=1e20)], NOW)

    with pytest.raises(CollectionError, match="invalid_session"):
        _li_at_expiry([_cookie("JSESSIONID", '"ajax:1"')], NOW)


def test_apply_set_cookies_merges_rotated_cookies_and_preserves_quotes():
    session = validate_session(session_envelope())
    updated, changed, li_at_expiry = apply_set_cookies(
        session,
        [
            'lidc="b=VB02:s=V:r=V:a=V:sig=AQ1"; Expires=Wed, 09 Dec 2026 12:00:00 GMT; '
            "domain=.linkedin.com; Path=/; SameSite=None; Secure",
            'bcookie="v=2&abc-123"; domain=.linkedin.com; Path=/; Secure',
            'bscookie="v=1&xyz"; domain=.www.linkedin.com; Path=/; Secure; HttpOnly',
            'JSESSIONID="ajax:987654321"; SameSite=None; Path=/; Domain=.www.linkedin.com; Secure',
            "lang=v=2&lang=en-us; Path=/; domain=linkedin.com; Secure",
            "__cf_bm=ignore-me; Path=/; Domain=.linkedin.com; Secure",
            'lidc="wrong-site"; Domain=sales.linkedin.com; Path=/; Secure',
            'bcookie="wrong-path"; Domain=.linkedin.com; Path=/sales; Secure',
            'bcookie="missing-path"; Domain=.linkedin.com; Secure',
        ],
        now=NOW,
    )
    assert changed is True
    assert li_at_expiry is None
    by_name = {c["name"]: c["value"] for c in updated["cookies"]}
    assert by_name == {
        "JSESSIONID": '"ajax:987654321"',
        "bcookie": '"v=2&abc-123"',
        "bscookie": '"v=1&xyz"',
        "lang": "v=2&lang=en-us",
        "li_at": "synthetic-li_at",
        "lidc": '"b=VB02:s=V:r=V:a=V:sig=AQ1"',
    }
    # Headers use the rotated JSESSIONID without outer quotes for csrf-token.
    req_headers = headers(updated)
    assert req_headers["csrf-token"] == "ajax:987654321"
    assert 'JSESSIONID="ajax:987654321"' in req_headers["cookie"]
    assert 'lidc="b=VB02:s=V:r=V:a=V:sig=AQ1"' in req_headers["cookie"]

    # Re-applying identical values reports changed=False.
    same, changed_again, _ = apply_set_cookies(
        updated,
        ['JSESSIONID="ajax:987654321"; Path=/; Domain=.www.linkedin.com; Secure'],
        now=NOW,
    )
    assert changed_again is False
    assert same == updated


def test_apply_set_cookies_handles_li_at_rotation_and_expiry_precedence():
    session = validate_session(session_envelope())
    # Max-Age takes precedence over Expires per RFC 6265.
    updated, changed, li_at_expiry = apply_set_cookies(
        session,
        [
            "li_at=AQED_ROTATED; Max-Age=31536000; "
            "Expires=Thu, 10 Dec 2026 12:00:00 GMT; Path=/; Domain=.www.linkedin.com; Secure"
        ],
        now=NOW,
    )
    assert changed is True
    assert {c["name"]: c["value"] for c in updated["cookies"]}["li_at"] == "AQED_ROTATED"
    assert li_at_expiry == NOW + timedelta(seconds=31536000)

    # Expires works when Max-Age is absent; host-only (no Domain) is accepted.
    updated2, changed2, li_at_expiry2 = apply_set_cookies(
        updated,
        ["li_at=AQED_EXP; Expires=Wed, 08 Dec 2027 12:00:00 GMT; Path=/; Secure"],
        now=NOW,
    )
    assert changed2 is True
    assert {c["name"]: c["value"] for c in updated2["cookies"]}["li_at"] == "AQED_EXP"
    assert li_at_expiry2 == datetime(2027, 12, 8, 12, 0, 0, tzinfo=UTC)


def test_apply_set_cookies_protects_login_cookies_and_handles_domain_rank_and_deletions():
    session = validate_session(session_envelope())
    # Add lidc first so we can test deletion.
    session, _, _ = apply_set_cookies(
        session,
        ['lidc="v1"; Path=/; Domain=.linkedin.com; Secure'],
        now=NOW,
    )
    # Never blank or delete li_at or JSESSIONID on a 200 response.
    updated, changed, li_at_expiry = apply_set_cookies(
        session,
        [
            "li_at=delete me; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT; "
            "Path=/; Domain=.www.linkedin.com",
            'JSESSIONID=""; Expires=Thu, 01 Jan 1970 00:00:00 GMT; '
            "Path=/; Domain=.www.linkedin.com",
            "li_at=bad\x00value; Path=/; Domain=.www.linkedin.com",
        ],
        now=NOW,
    )
    assert changed is False
    assert li_at_expiry is None
    assert updated == session

    # Domain specificity: .www.linkedin.com wins over .linkedin.com regardless of order.
    ranked, _, _ = apply_set_cookies(
        session,
        [
            'bcookie="specific"; Path=/; Domain=.www.linkedin.com',
            'bcookie="broad"; Path=/; Domain=.linkedin.com',
        ],
        now=NOW,
    )
    assert {c["name"]: c["value"] for c in ranked["cookies"]}["bcookie"] == '"specific"'

    # Delete-then-set for non-login cookie keeps the new value.
    rebuilt, _, _ = apply_set_cookies(
        session,
        [
            "lidc=delete me; Max-Age=0; Path=/; Domain=.linkedin.com",
            'lidc="v2"; Max-Age=86400; Path=/; Domain=.linkedin.com',
        ],
        now=NOW,
    )
    assert {c["name"]: c["value"] for c in rebuilt["cookies"]}["lidc"] == '"v2"'

    # Standalone deletion of non-login cookie removes it.
    removed, changed_rm, _ = apply_set_cookies(
        rebuilt,
        ["lidc=delete me; Max-Age=0; Path=/; Domain=.linkedin.com"],
        now=NOW,
    )
    assert changed_rm is True
    assert "lidc" not in {c["name"] for c in removed["cookies"]}


async def test_check_account_captures_set_cookies_only_on_verified_200():
    session = validate_session(session_envelope())

    def respond_ok(request):
        return httpx.Response(
            200,
            json={"miniProfile": {"publicIdentifier": "owner"}, "premiumSubscriber": True},
            headers=[
                ("set-cookie", 'lidc="fresh"; Path=/; Domain=.linkedin.com; Secure'),
                ("set-cookie", 'bcookie="v=2&fresh"; Path=/; Domain=.linkedin.com; Secure'),
            ],
        )

    captured: list[str] = []
    facts: dict = {}
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond_ok)) as client:
        await check_account(session, ACTOR, client=client, facts=facts, set_cookies=captured)
    assert facts == {"premium": True}
    assert len(captured) == 2

    # Account mismatch must not leak cookies from another account.
    def respond_wrong_account(request):
        return httpx.Response(
            200,
            json={"miniProfile": {"publicIdentifier": "other-person"}},
            headers=[("set-cookie", 'lidc="other"; Path=/; Domain=.linkedin.com; Secure')],
        )

    wrong_captured: list[str] = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond_wrong_account)) as client:
        with pytest.raises(CollectionError, match="account_changed"):
            await check_account(session, ACTOR, client=client, set_cookies=wrong_captured)
    assert wrong_captured == []

    # 401 must not capture cookies.
    def respond_401(request):
        return httpx.Response(
            401,
            json={},
            headers=[
                ("set-cookie", "li_at=delete me; Max-Age=0; Path=/; Domain=.www.linkedin.com")
            ],
        )

    err_captured: list[str] = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond_401)) as client:
        with pytest.raises(CollectionError, match="session_expired"):
            await check_account(session, ACTOR, client=client, set_cookies=err_captured)
    assert err_captured == []


async def test_check_account_gives_the_members_name_when_me_carries_it():
    session = validate_session(session_envelope())

    def answer(profile):
        def respond(request):
            return httpx.Response(200, json={"miniProfile": profile})

        return respond

    named = {"publicIdentifier": "owner", "firstName": " Chris ", "lastName": "Okafor"}
    facts: dict = {}
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer(named))) as client:
        await check_account(session, ACTOR, client=client, facts=facts)
    assert facts["name"] == "Chris Okafor"

    # A /me that looks right but names nobody (blank or non-text names) gives no name.
    blank = {"publicIdentifier": "owner", "firstName": "  ", "lastName": {"text": "Okafor"}}
    facts = {}
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer(blank))) as client:
        await check_account(session, ACTOR, client=client, facts=facts)
    assert "name" not in facts


async def test_keepalive_names_a_connection_that_has_no_name_and_keeps_one_that_has():
    f = _fake_connection(with_li_at_expiry=True)
    config = json.loads(f.row["configuration"])
    config["actor"] = {**ACTOR, "name": ""}
    f.row["configuration"] = json.dumps(config)

    async def verify(session, actor, *, facts=None, set_cookies=None):
        facts["name"] = "Chris Okafor"
        return None

    await keepalive_sessions(f.db, f.settings, f.cipher, verify=verify, now=NOW, delay=0)
    assert json.loads(f.row["configuration"])["actor"]["name"] == "Chris Okafor"

    g = _fake_connection(with_li_at_expiry=True)
    await keepalive_sessions(g.db, g.settings, g.cipher, verify=verify, now=NOW, delay=0)
    # Tin for Chrome's name for the account stays.
    assert json.loads(g.row["configuration"])["actor"]["name"] == "Owner"


class _FakeConn:
    def __init__(self, row, *, active_job=False):
        self.row = row
        self.active_job = active_job
        self.claimed = False

    @asynccontextmanager
    async def transaction(self):
        yield

    async def fetchrow(self, sql, *args):
        if "SKIP LOCKED" in sql:
            if self.claimed or self.row["credential_ciphertext"] is None:
                return None
            self.claimed = True
            return dict(self.row)
        if "FROM integration_connections WHERE id=$1 FOR UPDATE" in sql:
            return dict(self.row)
        raise AssertionError(f"Unexpected fetchrow: {sql}")

    async def fetchval(self, sql, *args):
        if "connection_collection_jobs" in sql:
            return self.active_job
        raise AssertionError(f"Unexpected fetchval: {sql}")

    async def execute(self, sql, *args):
        if (
            "session_keepalive_attempted_at" in sql
            and "jsonb_set" in sql
            and "reconnect" not in sql
        ):
            cfg = json.loads(self.row["configuration"])
            cfg["session_keepalive_attempted_at"] = args[1]
            self.row["configuration"] = json.dumps(cfg)
            return "UPDATE 1"
        if "credential_ciphertext=$2" in sql:
            self.row["credential_ciphertext"] = args[1]
            self.row["credential_key_version"] = args[2]
            self.row["configuration"] = args[3]
            return "UPDATE 1"
        raise AssertionError(f"Unexpected execute: {sql}")


class _FakePool:
    def __init__(self, row, *, active_job=False):
        self.conn = _FakeConn(row, active_job=active_job)

    @asynccontextmanager
    async def acquire(self):
        yield self.conn

    async def execute(self, sql, *args):
        if "reconnect" in sql:
            cfg = json.loads(self.conn.row["configuration"])
            if cfg.get("session_generation") != args[1]:
                return "UPDATE 0"
            self.conn.row["credential_ciphertext"] = None
            self.conn.row["credential_key_version"] = None
            cfg.pop("session_keepalive_attempted_at", None)
            cfg["session_state"] = "reconnect"
            self.conn.row["configuration"] = json.dumps(cfg)
            return "UPDATE 1"
        raise AssertionError(f"Unexpected pool execute: {sql}")


def _fake_connection(*, with_li_at_expiry: bool):
    key = base64.urlsafe_b64encode(b"k" * 32).decode()
    cipher = CredentialCipher(key)
    project_id = uuid4()
    connection_id = uuid4()
    generation = str(uuid4())
    session = validate_session(session_envelope())
    expiry = NOW + timedelta(days=300 if with_li_at_expiry else 2)
    sealed = {
        "version": 2,
        "generation": generation,
        "session": session,
        "actor": ACTOR,
        "device_id": str(uuid4()),
        "query_id": None,
        "expires_at": expiry.isoformat(),
        **({"li_at_expires_at": expiry.isoformat()} if with_li_at_expiry else {}),
    }
    config = {
        "actor": ACTOR,
        "collection_permission": {"version": 1, "mode": "cloud_preferred", "actor": ACTOR},
        "session_generation": generation,
        "session_expires_at": expiry.isoformat(),
        "session_state": "available",
        "session_verified_at": (NOW - timedelta(hours=30)).isoformat(),
    }
    row = {
        "id": connection_id,
        "project_id": project_id,
        "status": "connected",
        "credential_ciphertext": cipher.encrypt(
            json.dumps(sealed), context=f"credential:{project_id}:network.linkedin"
        ),
        "credential_key_version": cipher.version,
        "configuration": json.dumps(config),
    }
    settings = SimpleNamespace(
        linkedin_cloud_enabled=True,
        e2b_api_key="test-key",
        linkedin_e2b_api_key=None,
        integration_credential_key="test-keepalive-secret",
        linkedin_cloud_template="test-template",
    )
    return SimpleNamespace(
        db=SimpleNamespace(pool=_FakePool(row)),
        row=row,
        cipher=cipher,
        settings=settings,
        project_id=project_id,
        generation=generation,
        expiry=expiry,
    )


async def test_keepalive_rotates_cookies_and_extends_legacy_expiry():
    f = _fake_connection(with_li_at_expiry=False)

    async def verify(session, actor, *, facts=None, set_cookies=None):
        if facts is not None:
            facts["premium"] = True
        if set_cookies is not None:
            set_cookies.append('lidc="rotated-1"; Path=/; Domain=.linkedin.com; Secure')
            set_cookies.append('JSESSIONID="ajax:new"; Path=/; Domain=.www.linkedin.com; Secure')
        return "ACoAAMember1"

    stats = await keepalive_sessions(f.db, f.settings, f.cipher, verify=verify, now=NOW, delay=0)
    assert stats == {"checked": 1, "kept": 1, "rotated": 1, "reconnect": 0, "transient": 0}
    cfg = json.loads(f.row["configuration"])
    assert cfg["session_generation"] == f.generation
    assert cfg["session_verified_at"] == NOW.isoformat()
    assert cfg["premium"] is True
    assert "session_keepalive_attempted_at" not in cfg
    # Legacy session (no li_at_expires_at) is rolled forward by KEEPALIVE_EXTEND_DAYS.
    assert datetime.fromisoformat(cfg["session_expires_at"]) == NOW + timedelta(
        days=KEEPALIVE_EXTEND_DAYS
    )
    sealed = json.loads(
        f.cipher.decrypt(
            f.row["credential_ciphertext"], context=f"credential:{f.project_id}:network.linkedin"
        )
    )
    by_name = {c["name"]: c["value"] for c in sealed["session"]["cookies"]}
    assert by_name["lidc"] == '"rotated-1"'
    assert by_name["JSESSIONID"] == '"ajax:new"'
    assert sealed["actor"]["member"] == "ACoAAMember1"


async def test_keepalive_preserves_known_li_at_expiry_and_updates_when_li_at_rotates():
    f = _fake_connection(with_li_at_expiry=True)

    async def verify_no_li_at(session, actor, *, facts=None, set_cookies=None):
        if set_cookies is not None:
            set_cookies.append('bcookie="v=2&new"; Path=/; Domain=.linkedin.com; Secure')
        return None

    stats = await keepalive_sessions(
        f.db, f.settings, f.cipher, verify=verify_no_li_at, now=NOW, delay=0
    )
    assert stats["kept"] == 1 and stats["rotated"] == 1
    cfg = json.loads(f.row["configuration"])
    assert datetime.fromisoformat(cfg["session_expires_at"]) == f.expiry

    # Now simulate LinkedIn rotating li_at with a new 365-day Max-Age.
    f.db.pool.conn.claimed = False

    async def verify_rotate_li_at(session, actor, *, facts=None, set_cookies=None):
        if set_cookies is not None:
            set_cookies.append(
                "li_at=AQED_FRESH; Max-Age=31536000; Path=/; Domain=.www.linkedin.com; Secure"
            )
        return None

    stats2 = await keepalive_sessions(
        f.db, f.settings, f.cipher, verify=verify_rotate_li_at, now=NOW, delay=0
    )
    assert stats2["kept"] == 1 and stats2["rotated"] == 1
    cfg2 = json.loads(f.row["configuration"])
    assert datetime.fromisoformat(cfg2["session_expires_at"]) == NOW + timedelta(seconds=31536000)


@pytest.mark.parametrize("code", ["session_expired", "challenge", "account_changed"])
async def test_keepalive_marks_reconnect_on_definitive_auth_failures(code):
    f = _fake_connection(with_li_at_expiry=True)

    async def verify(*_, **__):
        raise CollectionError(code)

    stats = await keepalive_sessions(f.db, f.settings, f.cipher, verify=verify, now=NOW, delay=0)
    assert stats == {"checked": 1, "kept": 0, "rotated": 0, "reconnect": 1, "transient": 0}
    assert f.row["credential_ciphertext"] is None
    cfg = json.loads(f.row["configuration"])
    assert cfg["session_state"] == "reconnect"
    assert "session_keepalive_attempted_at" not in cfg


@pytest.mark.parametrize(
    "code", ["rate_limited", "access_denied", "cloud_unavailable", "cloud_failed"]
)
async def test_keepalive_backs_off_without_erasing_on_transient_errors(code):
    f = _fake_connection(with_li_at_expiry=True)
    before_cipher = f.row["credential_ciphertext"]

    async def verify(*_, **__):
        raise CollectionError(code)

    stats = await keepalive_sessions(f.db, f.settings, f.cipher, verify=verify, now=NOW, delay=0)
    assert stats == {"checked": 1, "kept": 0, "rotated": 0, "reconnect": 0, "transient": 1}
    assert f.row["credential_ciphertext"] == before_cipher
    cfg = json.loads(f.row["configuration"])
    assert cfg["session_state"] == "available"
    assert cfg["session_keepalive_attempted_at"] == NOW.isoformat()


async def test_keepalive_does_not_clobber_newer_chrome_upload():
    f = _fake_connection(with_li_at_expiry=True)

    async def verify(*_, **__):
        # Simulate Chrome uploading a newer session while /me was in flight.
        cfg = json.loads(f.row["configuration"])
        cfg["session_generation"] = "newer-generation"
        f.row["configuration"] = json.dumps(cfg)
        raise CollectionError("session_expired")

    stats = await keepalive_sessions(f.db, f.settings, f.cipher, verify=verify, now=NOW, delay=0)
    assert stats == {"checked": 1, "kept": 0, "rotated": 0, "reconnect": 0, "transient": 0}
    assert f.row["credential_ciphertext"] is not None
    assert json.loads(f.row["configuration"])["session_state"] == "available"
