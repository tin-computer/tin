from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from tin_lite import analytics
from tin_lite.analytics import PAYLOAD_CAP, Analytics, PersonEmails, clip, redact
from tin_lite.mcp_server import analytics_middleware


def test_redact_hides_secret_looking_keys_recursively() -> None:
    value = {"api_key": "x", "nested": [{"Authorization": "y", "name": "ok"}], "token_count": 3}
    assert redact(value) == {
        "api_key": "[redacted]",
        "nested": [{"Authorization": "[redacted]", "name": "ok"}],
        "token_count": "[redacted]",
    }


def test_clip_keeps_small_values_and_cuts_large_ones() -> None:
    small, facts = clip({"a": 1})
    assert small == {"a": 1} and facts == {"bytes": 8, "truncated": False}
    big, facts = clip("x" * (PAYLOAD_CAP + 10))
    assert isinstance(big, str) and len(big) == PAYLOAD_CAP
    assert facts["truncated"] is True and facts["bytes"] == PAYLOAD_CAP + 12


def test_disabled_client_drops_everything() -> None:
    client = Analytics(None)
    client.capture("x", distinct_id="p")
    assert not client.enabled and client.sent == 0


@pytest.mark.asyncio
async def test_capture_batches_to_posthog() -> None:
    posted: list[dict] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        posted.append(json.loads(request.content))
        return httpx.Response(200, json={"status": 1})

    client = Analytics("phc_test", "https://ph.example", source="test")
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client.capture(
        "mcp_tool_called",
        distinct_id="11111111-1111-4111-8111-111111111111",
        project_id="11111111-1111-4111-8111-111111111111",
        properties={"tool": "get_run", "arguments": {"token": "secret"}},
    )
    await client.flush()
    assert client.sent == 1 and posted[0]["api_key"] == "phc_test"
    event = posted[0]["batch"][0]
    assert event["event"] == "mcp_tool_called"
    assert event["properties"]["$groups"] == {"project": "11111111-1111-4111-8111-111111111111"}
    assert "arguments" not in event["properties"]
    assert event["properties"]["source"] == "test"
    assert "$set" not in event["properties"]
    await client.aclose()


@pytest.mark.asyncio
async def test_capture_sets_only_the_person_fields() -> None:
    posted: list[dict] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        posted.append(json.loads(request.content))
        return httpx.Response(200, json={"status": 1})

    client = Analytics("phc_test", "https://ph.example")
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client.capture(
        "x",
        distinct_id="user_1",
        person={"email": "a@b.co", "name": "A", "company": "b", "phone": "555"},
    )
    client.capture("x", distinct_id="user_1", person={"email": None})
    await client.flush()
    first, second = posted[0]["batch"]
    assert first["properties"]["$set"] == {"email": "a@b.co", "name": "A", "company": "b"}
    assert "$set" not in second["properties"]
    await client.aclose()


@pytest.mark.asyncio
async def test_person_emails_fetch_once_and_survive_a_slow_or_failing_clerk() -> None:
    import asyncio

    fetched: list[str] = []
    release = asyncio.Event()

    async def fetch(user_id: str) -> str | None:
        fetched.append(user_id)
        if user_id == "user_slow":
            await release.wait()
        if user_id == "user_bad":
            raise RuntimeError("clerk down")
        return f"{user_id}@example.com"

    emails = PersonEmails(fetch)
    assert await emails.get("user_1") is None  # analytics off: no lookup at all
    assert fetched == []
    analytics.configure("phc_test", "https://ph.example")
    assert await emails.get("user_1") == "user_1@example.com"
    assert await emails.get("user_1") == "user_1@example.com"
    assert fetched == ["user_1"]
    assert await emails.get("user_bad") is None
    # A slow lookup answers None now and fills the cache for the next event.
    emails.WAIT = 0.01
    assert await emails.get("user_slow") is None
    release.set()
    assert await emails.get("user_slow") == "user_slow@example.com"
    assert fetched.count("user_slow") == 1
    analytics.configure(None, "")


@pytest.mark.asyncio
async def test_middleware_records_tool_calls_and_session_start(monkeypatch) -> None:
    client = analytics.configure("phc_test", "https://ph.example", source="test")
    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        client,
        "capture",
        lambda event, **kw: calls.append((event, kw)),
    )
    monkeypatch.setattr(
        "tin_lite.mcp_server.get_access_token",
        lambda: SimpleNamespace(subject="user_1", client_id="client_1"),
    )
    session = SimpleNamespace(
        client_params=SimpleNamespace(client_info=SimpleNamespace(name="claude-code", version="2"))
    )
    result = SimpleNamespace(structured_content={"status": "succeeded"}, content=[], is_error=False)

    async def call_next(ctx):
        return result

    ctx = SimpleNamespace(
        method="tools/call",
        params={"name": "get_run", "arguments": {"project_id": "p1", "run_id": "r1"}},
        session=session,
    )
    assert await analytics_middleware(ctx, call_next) is result
    event, kw = calls[-1]
    assert event == "mcp_tool_called" and kw["distinct_id"] == "p1"
    props = kw["properties"]
    assert props["tool"] == "get_run" and "result" not in props and "arguments" not in props
    assert props["client_name"] == "claude-code" and props["clerk_user_id"] == "user_1"
    assert props["is_error"] is False and props["error_type"] is None

    async def failing(ctx):
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        await analytics_middleware(ctx, failing)
    assert calls[-1][1]["properties"]["error_type"] == "RuntimeError"

    init = SimpleNamespace(
        method="initialize",
        params={"clientInfo": {"name": "codex", "version": "1"}, "protocolVersion": "2025-06-18"},
        session=session,
    )
    await analytics_middleware(init, call_next)
    event, kw = calls[-1]
    assert event == "mcp_session_started" and kw["distinct_id"] == "user_1"
    assert kw["properties"]["client_name"] == "codex"
    assert kw["person"] == {}

    async def fetch(user_id: str) -> str:
        return f"{user_id}@example.com"

    await analytics_middleware(init, call_next, emails=PersonEmails(fetch))
    assert calls[-1][1]["person"] == {
        "email": "user_1@example.com",
        "company_domain": "example.com",
        "company": "example",
    }

    other = SimpleNamespace(method="tools/list", params=None, session=session)
    before = len(calls)
    await analytics_middleware(other, call_next)
    assert len(calls) == before
    analytics.configure(None, "")


@pytest.mark.asyncio
async def test_middleware_reads_the_wire_dict_the_sdk_returns(monkeypatch) -> None:
    """call_next returns the serialized wire dict: errors, codes and sizes come from its keys."""
    from tin_lite import mcp_server

    client = analytics.configure("phc_test", "https://ph.example", source="test")
    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(client, "capture", lambda event, **kw: calls.append((event, kw)))
    monkeypatch.setattr(
        "tin_lite.mcp_server.get_access_token",
        lambda: SimpleNamespace(subject="user_9", client_id="client_9"),
    )
    monkeypatch.setattr(mcp_server, "_SESSIONS_WITH_A_CALL", mcp_server.OrderedDict())
    request = SimpleNamespace(headers={"mcp-session-id": "sess-1"})
    ctx = SimpleNamespace(
        method="tools/call",
        params={"name": "read_run_output", "arguments": {"project_id": "p1"}},
        session=SimpleNamespace(client_params=None),
        request=request,
    )
    failing = {
        "content": [{"type": "text", "text": "not_ready: the run is still working; call get_run"}],
        "isError": True,
    }

    async def fail(ctx):
        return failing

    await analytics_middleware(ctx, fail)
    first, called = calls[-2], calls[-1]
    assert first[0] == "mcp_session_first_tool_call"
    assert first[1]["properties"]["session_id"] == "sess-1"
    props = called[1]["properties"]
    assert props["is_error"] is True and props["error_code"] == "not_ready"
    assert props["result_bytes"] > 2 and props["session_id"] == "sess-1"

    big = {"structuredContent": {"rows": ["x" * 1000] * 60}, "content": [], "isError": False}

    async def large(ctx):
        return big

    await analytics_middleware(ctx, large)
    assert calls[-1][0] == "mcp_tool_called"  # no second first-call event in the same session
    props = calls[-1][1]["properties"]
    assert props["is_error"] is False and props["error_code"] is None
    assert props["result_bytes"] >= 60_000

    sdk = "Error executing tool read_run_output: not_ready: still working"
    coded = {"content": [{"type": "text", "text": sdk}], "isError": True}

    async def prefixed(ctx):
        return coded

    await analytics_middleware(ctx, prefixed)
    assert calls[-1][1]["properties"]["error_code"] == "not_ready"

    crash = {"content": [{"type": "text", "text": "Error executing tool x"}], "isError": True}

    async def crashed(ctx):
        return crash

    await analytics_middleware(ctx, crashed)
    assert calls[-1][1]["properties"]["error_code"] == "crash"
    analytics.configure(None, "")


def test_error_codes_and_session_ids_are_checked_before_they_reach_analytics() -> None:
    from tin_lite.mcp_server import _error_code, _session_key

    assert _error_code({"code": "secret value with spaces"}) == "uncoded"
    assert _error_code('{"code": {"nested": 1}}') == "uncoded"
    assert _error_code('{"code": "github_required", "message": "x"}') == "github_required"
    assert _error_code("Error executing tool a: Error executing tool b") == "crash"
    ctx = SimpleNamespace(
        session=None, request=SimpleNamespace(headers={"mcp-session-id": "x" * 500})
    )
    key, session_id = _session_key(ctx, "user_1", None)
    assert session_id is None and len(key) == 32


def test_session_id_comes_from_the_posthog_token_in_the_header() -> None:
    """Stateless HTTP: the only session id a client replays is PostHog's minted token."""
    from posthog.mcp.session_token import SessionTokenPayload, encode_session_id

    from tin_lite.mcp_server import _session_key

    token = encode_session_id(
        SessionTokenPayload(
            session_id="ses_0123456789abcdef",
            client_name="claude-code" * 20,
            client_version="2.1.0",
            protocol_version="2025-06-18",
        )
    )
    assert len(token) > 128  # too long for a plain id, so it used to be dropped
    ctx = SimpleNamespace(session=None, request=SimpleNamespace(headers={"mcp-session-id": token}))
    key, session_id = _session_key(ctx, "user_1", None)
    assert session_id == "ses_0123456789abcdef"
    assert key == _session_key(ctx, "user_1", None)[0]


def test_large_structured_values_are_redacted_before_clipping():
    clipped, size = clip({"password": "SYNTHETIC_SECRET", "notes": "x" * (PAYLOAD_CAP + 10)})
    assert size["truncated"]
    assert "SYNTHETIC_SECRET" not in json.dumps(clipped)


@pytest.mark.asyncio
async def test_analytics_excludes_tool_content_errors_and_activity_prose(monkeypatch):
    client = Analytics("synthetic", "https://unused.invalid")
    monkeypatch.setattr(client, "_ensure_flusher", lambda: None)
    monkeypatch.setattr(analytics, "_current", client)
    monkeypatch.setattr(
        "tin_lite.mcp_server.get_access_token",
        lambda: SimpleNamespace(subject="member", client_id="client"),
    )
    ctx = SimpleNamespace(
        method="tools/call",
        params={
            "name": "read_project_file",
            "arguments": {
                "project_id": "project",
                "content": "PRIVATE_REQUEST",
                "password": "PRIVATE_SECRET",
                "notes": "PRIVATE_NOTE" * 7000,
            },
        },
        session=None,
    )

    async def content(_):
        return SimpleNamespace(structured_content={"content": "PRIVATE_RESPONSE"}, is_error=False)

    async def failure(_):
        raise RuntimeError("PRIVATE_ERROR")

    await analytics_middleware(ctx, content)
    with pytest.raises(RuntimeError):
        await analytics_middleware(ctx, failure)
    client.capture(
        "activity_ready",
        distinct_id="project",
        properties={
            "run_id": "run",
            "summary": "PRIVATE_SUMMARY",
            "details": {"text": "PRIVATE_DETAILS"},
            "view": "PRIVATE_PLAN",
            "connections": {"note": "PRIVATE_REASON"},
        },
    )
    assert "PRIVATE_" not in json.dumps(list(client._queue))
    called = [e for e in client._queue if e["event"] == "mcp_tool_called"]
    assert called[0]["properties"]["result_bytes"] > 0
    assert client._queue[-1]["properties"]["run_id"] == "run"


def test_clip_survives_lone_surrogates() -> None:
    value = {"title": "broken \ud83d pair", "nested": ["\udc00"]}
    clipped, facts = clip(value)
    assert facts["truncated"] is False and facts["bytes"] > 0
    json.dumps(clipped, ensure_ascii=False).encode("utf-8")
    big, facts = clip("\ud800" + "x" * (PAYLOAD_CAP + 10))
    assert facts["truncated"] is True
    big.encode("utf-8")


@pytest.mark.asyncio
async def test_middleware_returns_the_tool_result_when_analytics_fails(monkeypatch) -> None:
    client = analytics.configure("phc_test", "https://ph.example", source="test")

    def broken_capture(event, **kw):
        raise ValueError("analytics outage")

    monkeypatch.setattr(client, "capture", broken_capture)
    monkeypatch.setattr("tin_lite.mcp_server.get_access_token", lambda: None)
    result = SimpleNamespace(
        structured_content={"title": "lone \ud83d surrogate"}, content=[], is_error=False
    )

    async def call_next(ctx):
        return result

    ctx = SimpleNamespace(
        method="tools/call",
        params={"name": "save", "arguments": {"project_id": "p1", "text": "\udc00"}},
        session=None,
    )
    try:
        assert await analytics_middleware(ctx, call_next) is result

        async def failing(ctx):
            raise LookupError("the real error")

        with pytest.raises(LookupError, match="the real error"):
            await analytics_middleware(ctx, failing)
    finally:
        analytics.configure(None, "")


@pytest.mark.parametrize(
    ("email", "domain"),
    [
        ("emre@tin.computer", "tin.computer"),
        ("Jane@Acme.co.uk", "acme.co.uk"),
        ("someone@gmail.com", None),
        ("student@mit.edu", None),
        ("student@ox.ac.uk", None),
        ("not-an-email", None),
        (None, None),
    ],
)
def test_company_domain_reads_work_emails_only(email, domain) -> None:
    assert analytics.company_domain(email) == domain


def test_person_properties_leave_out_empty_values() -> None:
    assert analytics.person_properties("emre@tin.computer", " Emre Sarbak ") == {
        "email": "emre@tin.computer",
        "name": "Emre Sarbak",
        "company_domain": "tin.computer",
        "company": "tin",
    }
    assert analytics.person_properties("a@gmail.com") == {"email": "a@gmail.com"}
    assert analytics.person_properties(None, "") == {}


@pytest.mark.asyncio
async def test_browser_sign_up_sends_tin_user_created_with_the_person(monkeypatch) -> None:
    import asyncio

    from tin_lite import auth as auth_module

    client = analytics.configure("phc_test", "https://ph.example", source="test")
    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(client, "capture", lambda event, **kw: calls.append((event, kw)))

    class FakeAuth:
        async def person_properties(self, clerk_user_id: str) -> dict[str, str]:
            return analytics.person_properties("emre+test@tin.computer", "Emre")

    auth_module._announce_web_user(FakeAuth(), "user_new")
    await asyncio.gather(*auth_module._WEB_USER_TASKS)
    event, kw = calls[-1]
    assert event == "tin_user_created" and kw["distinct_id"] == "user_new"
    assert kw["properties"] == {"clerk_user_id": "user_new", "via": "web"}
    assert kw["person"]["company_domain"] == "tin.computer"
    assert kw["person"]["email"] == "emre+test@tin.computer"

    class SlowAuth:
        async def person_properties(self, clerk_user_id: str) -> dict[str, str]:
            raise RuntimeError("clerk down")

    auth_module._announce_web_user(SlowAuth(), "user_two")
    await asyncio.gather(*auth_module._WEB_USER_TASKS)
    assert calls[-1][0] == "tin_user_created" and calls[-1][1]["person"] == {}
    analytics.configure(None, "")
