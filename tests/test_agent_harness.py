"""Procedures another agent harness runs (Antigravity on Gemini), beside Codex."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from test_codex_isolation import load_sandbox_module
from test_codex_procedure import _procedure_source
from test_procedure_publication import activity_fixture
from test_procedure_publication import publication_db as publication_db

from tin_lite import agent_harness
from tin_lite.agent_api_relay import (
    GeminiAgentRelay,
    gemini_body,
    router,
    search_queries,
    split_target,
    usage_facts,
)
from tin_lite.agent_harness import (
    ANTIGRAVITY,
    CONTRACTS,
    GEMINI_AGENT_CARD,
    AgentSelection,
    contract,
    is_agent_contract,
    parse_agent,
    price_response,
    request_maximum,
)
from tin_lite.codex_api import (
    ATTEMPT,
    PROCEDURE_CONTRACT_V5,
    SESSION_CONTRACT,
    USAGE,
    attempt_failure,
    attempt_key,
    execution_profile,
    is_api_contract,
    is_procedure_contract,
    is_session_contract,
    select_contract,
    token_hash,
)
from tin_lite.codex_api_pricing import RATE_CARD, api_terms
from tin_lite.codex_api_pricing import price_response as price_any
from tin_lite.codex_api_relay import CODEX_ROUTE
from tin_lite.domain import CODEX_PROCEDURE_EXECUTOR
from tin_lite.procedures import (
    PinnedCodexProcedure,
    SandboxProfile,
    validate_codex_procedure_definition,
)

ROOT = Path(__file__).parents[1]
NEON = AgentSelection(ANTIGRAVITY, "gemini-4-neon", "high")
GRANT = "synthetic-run-bound-agent-grant-for-tests"


def definition(tmp_path, agent=None, **procedure_updates):
    source = _procedure_source(tmp_path / uuid4().hex)
    if agent is not None:
        source = replace(source, agent=agent)
    procedure, _files = source.materialize("research.deep_dive")
    procedure.update(procedure_updates)
    return {
        "key": "research.deep_dive",
        "executor": CODEX_PROCEDURE_EXECUTOR,
        "procedure": procedure,
    }


# Selection and contracts


@pytest.mark.parametrize(
    "value",
    [
        "antigravity",
        {"harness": "codex"},
        {"harness": "antigravity", "model": "gpt-6.1-sol"},
        {"harness": "antigravity", "model": "gemini-4-neon", "effort": "max"},
        {"harness": "antigravity", "model": "gemini-4-neon", "temperature": 1},
    ],
)
def test_only_known_harness_models_and_efforts_are_accepted(value):
    with pytest.raises(ValueError):
        parse_agent(value)


def test_absent_agent_is_codex_and_effort_defaults_to_high():
    assert parse_agent(None) is None
    assert parse_agent({"harness": "antigravity", "model": "gemini-4-neon"}) == NEON


def test_agent_contracts_are_api_contracts_and_never_codex_ones():
    session, operation = contract(NEON, session=True), contract(NEON, session=False)
    assert all(is_agent_contract(value) for value in CONTRACTS)
    assert is_api_contract(session) and is_session_contract(session)
    assert is_api_contract(operation) and not is_session_contract(operation)
    assert operation["max_requests"] > 1000 and "max_requests" not in session
    assert not is_procedure_contract(session) and not is_procedure_contract(operation)
    # Codex contracts keep their exact meaning.
    for codex in (SESSION_CONTRACT, PROCEDURE_CONTRACT_V5):
        assert not is_agent_contract(codex)
        assert CODEX_ROUTE.accepts(codex)
    assert not CODEX_ROUTE.accepts(session)
    # A tampered contract is no contract.
    assert not is_agent_contract({**session, "max_output_tokens": 10_000_000})
    assert not is_api_contract({**session, "model": "gemini-4-carbon"})


def test_agent_runs_are_isolated_and_fenced():
    value = contract(NEON, session=True)
    assert execution_profile(SandboxProfile(), value).profile == "isolated"
    with pytest.raises(ValueError):
        execution_profile(SandboxProfile(profile="browser", egress="open"), value)


def test_agent_failures_name_the_agent_not_codex():
    error = attempt_failure(
        {
            "contract": contract(NEON, session=True),
            "stop_reason": "run_limit",
            "relay_rejection": {"reason": "rate_limited", "status": 429},
        }
    )
    assert "Codex" not in str(error) and "OpenAI" not in str(error)
    assert "The agent stopped" in str(error) and "Google rate-limited" in str(error)
    assert "Codex" in str(attempt_failure({"stop_reason": "run_limit"}))


# Pricing


def gemini_record(**updates):
    record = {
        "pricing": GEMINI_AGENT_CARD,
        "provider": "gemini",
        "model": "gemini-4-neon",
        "service_tier": "standard",
        "outcome": "response_received",
        "endpoint": "streamGenerateContent",
        "usage": {
            "input_tokens": 10_000,
            "cached_input_tokens": 8_000,
            "output_tokens": 600,
            "total_tokens": 10_600,
            "search_queries": 0,
        },
    }
    record.update(updates)
    return record


def test_gemini_usage_is_priced_on_the_pinned_card():
    nanos, observation = price_response(GEMINI_AGENT_CARD, gemini_record())
    # 2,000 uncached at $3, 8,000 cached at $0.15, 600 output at $15 per million.
    assert nanos == 2_000 * 3_000 + 8_000 * 150 + 600 * 15_000
    assert observation["rate_card"] == GEMINI_AGENT_CARD["id"]
    search = gemini_record(
        model="gemini-3.1-flash-lite-preview",
        endpoint="generateContent",
        usage={
            "input_tokens": 300,
            "cached_input_tokens": 0,
            "output_tokens": 40,
            "total_tokens": 340,
            "search_queries": 2,
        },
    )
    assert price_any(GEMINI_AGENT_CARD, search)[0] == 300 * 250 + 40 * 1_500 + 2 * 14_000_000


@pytest.mark.parametrize(
    "updates",
    [
        {"model": "gemini-4-carbon"},
        {"provider": "openai"},
        {"outcome": "unconfirmed"},
        {"pricing": RATE_CARD},
        {"usage": {"input_tokens": 1, "cached_input_tokens": 2, "output_tokens": 0}},
        {
            "usage": {
                "input_tokens": 1,
                "cached_input_tokens": 0,
                "output_tokens": 1,
                "total_tokens": 5,
                "search_queries": 0,
            }
        },
    ],
)
def test_incomplete_or_foreign_facts_are_never_priced(updates):
    assert price_response(GEMINI_AGENT_CARD, gemini_record(**updates)) is None


def test_refused_requests_cost_nothing_and_codex_cards_keep_their_pricer():
    refused = gemini_record(outcome="upstream_rejected", usage=None, upstream_status=503)
    assert price_any(GEMINI_AGENT_CARD, refused)[0] == 0
    assert price_any(GEMINI_AGENT_CARD, {**refused, "upstream_status": 200}) is None
    codex = {
        "pricing": RATE_CARD,
        "provider": "openai",
        "model": RATE_CARD["model"],
        "service_tier": "default",
        "outcome": "response_received",
        "endpoint": "responses",
        "usage": {
            "input_tokens": 100,
            "output_tokens": 10,
            "total_tokens": 110,
            "cached_input_tokens": 0,
            "cache_write_input_tokens": 0,
            "web_search_calls": 0,
        },
    }
    assert price_any(RATE_CARD, codex)[0] == 100 * 2_000 + 10 * 10_000


def test_agent_terms_pin_the_gemini_card_and_contract(tmp_path):
    codex = api_terms(definition(tmp_path), session_budget=True)
    neon = api_terms(definition(tmp_path, NEON), session_budget=True)
    assert codex["pricing"] == RATE_CARD and not is_agent_contract(codex["codex_contract"])
    assert neon["pricing"] == GEMINI_AGENT_CARD
    assert neon["codex_contract"] == contract(NEON, session=True)
    assert neon["maximum_nanos"] == codex["maximum_nanos"]
    assert neon["funding"] == codex["funding"] and "request_maximum_nanos" not in neon
    child = api_terms(definition(tmp_path, NEON), child=True)
    assert child["codex_contract"] == contract(NEON, session=False)
    assert child["request_maximum_nanos"] == request_maximum(child["codex_contract"])
    assert child["request_maximum_nanos"] < child["maximum_nanos"]


# Procedure definitions


def test_agent_is_pinned_in_the_definition_with_an_isolated_hour(tmp_path):
    codex = validate_codex_procedure_definition(definition(tmp_path))
    assert codex.agent is None and codex.sandbox == SandboxProfile()
    value = definition(tmp_path, NEON)
    assert value["procedure"]["agent"] == NEON.definition()
    spec = validate_codex_procedure_definition(value)
    assert spec.agent == NEON
    assert spec.sandbox.isolated and spec.sandbox.timeout_seconds == 3600
    longer = definition(
        tmp_path / "long",
        NEON,
        sandbox={"profile": "isolated", "egress": "fenced", "timeout_seconds": 7200},
    )
    assert validate_codex_procedure_definition(longer).sandbox.timeout_seconds == 7200


@pytest.mark.parametrize(
    "updates",
    [
        {"sandbox": {"profile": "browser", "egress": "open", "timeout_seconds": 900}},
        {"identity": {"reuse": "none"}},
    ],
)
def test_codex_only_capabilities_refuse_another_harness(tmp_path, updates):
    with pytest.raises(ValueError):
        validate_codex_procedure_definition(definition(tmp_path, NEON, **updates))


def test_agent_reaches_the_sandbox_context():
    pinned = PinnedCodexProcedure(
        workflow_key="research.deep_dive",
        prompt="Research.",
        entry_skill="research-deep-dive",
        skill_files={"research-deep-dive/SKILL.md": b"x"},
        output_path="reports/R.md",
        agent=NEON,
    )
    assert pinned.sandbox_context(inputs={})["agent"] == NEON.definition()
    assert "agent" not in replace(pinned, agent=None).sandbox_context(inputs={})


async def test_unbudgeted_admission_selects_the_agent_contract_and_its_key():
    procedure = SimpleNamespace(sandbox=SandboxProfile(), agent=NEON, output_validator=None)
    conn = SimpleNamespace(fetchval=_fetchval)
    run = SimpleNamespace(id=uuid4(), project_id=uuid4())
    settings = SimpleNamespace(
        codex_api_projects=(run.project_id,), luna_api_key=None, gemini_api_key="key"
    )
    db = SimpleNamespace(get_effect=_no_effect)
    value = await select_contract(db=db, conn=conn, run=run, procedure=procedure, settings=settings)
    assert value == contract(NEON, session=False)
    with pytest.raises(ValueError, match="Gemini"):
        await select_contract(
            db=db,
            conn=conn,
            run=run,
            procedure=procedure,
            settings=replace_settings(settings, gemini_api_key=None),
        )


async def _no_effect(*args, **kwargs):
    return None


async def _fetchval(query, *args):
    return None if "billing_run_budgets" in query else False


def replace_settings(settings, **updates):
    return SimpleNamespace(**{**vars(settings), **updates})


# Relay


def test_gemini_requests_are_checked_and_bounded():
    value = contract(NEON, session=True)
    body = gemini_body(
        json.dumps(
            {
                "contents": [{"role": "user", "parts": [{"text": "hi"}]}],
                "tools": [{"functionDeclarations": []}, {"googleSearch": {}}],
                "generationConfig": {"maxOutputTokens": 10_000_000},
                "sessionId": "s",
            }
        ).encode(),
        value,
    )
    assert body["generationConfig"]["maxOutputTokens"] == value["max_output_tokens"]
    thinking = gemini_body(
        json.dumps(
            {"contents": [], "generationConfig": {"thinkingConfig": {"thinkingBudget": 10**9}}}
        ).encode(),
        value,
    )
    assert (
        thinking["generationConfig"]["thinkingConfig"]["thinkingBudget"]
        == (value["max_output_tokens"])
    )
    for bad in (
        {"contents": [], "cachedContent": "cachedContents/other"},
        {"contents": [{"parts": [{"fileData": {"fileUri": "files/other"}}]}]},
        {"contents": [], "tools": [{"codeExecution": {}}]},
        {"contents": "text"},
        {"contents": [], "cached_content": "cachedContents/other"},
        {"contents": [{"parts": [{"file_data": {"file_uri": "files/other"}}]}]},
        {"contents": [], "generation_config": {"max_output_tokens": 10_000_000}},
        {"contents": [], "generationConfig": {"max_output_tokens": 10_000_000}},
        {"contents": [], "generationConfig": {"candidateCount": 8}},
        {"contents": [], "generationConfig": {"thinkingConfig": {"thinking_budget": 10**9}}},
    ):
        with pytest.raises(Exception):  # noqa: B017, PT011 — HTTPException
            gemini_body(json.dumps(bad).encode(), value)
    assert split_target("gemini-4-neon:streamGenerateContent") == (
        "gemini-4-neon",
        "streamGenerateContent",
    )
    for target in ("gemini-4-carbon:generateContent", "gemini-4-neon:countTokens", "../x:y"):
        with pytest.raises(Exception):  # noqa: B017, PT011
            split_target(target)


def test_usage_and_search_facts():
    facts = usage_facts(
        {
            "promptTokenCount": 1000,
            "toolUsePromptTokenCount": 50,
            "cachedContentTokenCount": 400,
            "candidatesTokenCount": 30,
            "thoughtsTokenCount": 70,
            "totalTokenCount": 1150,
        },
        2,
    )
    assert facts["input_tokens"] == 1050 and facts["output_tokens"] == 100
    assert facts["total_tokens"] == 1150 and facts["search_queries"] == 2
    message = {
        "candidates": [{"groundingMetadata": {"webSearchQueries": ["a", "b"]}}, {"content": {}}]
    }
    assert search_queries(message) == 2


def sse(*messages):
    return b"".join(b"data: " + json.dumps(m).encode() + b"\r\n\r\n" for m in messages)


USAGE_EVENT = {
    "candidates": [{"content": {"parts": [{"text": ""}]}, "finishReason": "STOP"}],
    "usageMetadata": {
        "promptTokenCount": 1000,
        "cachedContentTokenCount": 800,
        "candidatesTokenCount": 20,
        "thoughtsTokenCount": 30,
        "totalTokenCount": 1050,
        "serviceTier": "standard",
    },
    "modelVersion": "gemini-4-neon",
}
REQUEST = {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]}


async def setup_relay(db, handler=None, value=None):
    _, _, run, _ = await activity_fixture(db)
    record = {
        "run_id": str(run.id),
        "outcome": "running",
        "contract": value or contract(NEON, session=False),
        "pricing": GEMINI_AGENT_CARD,
        "grant_sha256": token_hash(GRANT),
        "expires_at": (datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
        "project_id": str(run.project_id),
        "sandbox_id": run.sandbox_id,
        "generation": run.generation,
        "fencing_token": run.fencing_token,
        "thread_id": str(run.thread_id),
        "lease_owner": run.lease_owner,
    }
    async with db.pool.acquire() as conn:
        await db.start_effect(conn, execution_key=attempt_key(run.id), operation=ATTEMPT)
        await db.save_effect_progress(conn, execution_key=attempt_key(run.id), result=record)
    sent = []

    async def upstream(request):
        sent.append(request)
        assert request.headers["x-goog-api-key"] == "synthetic-gemini-key"
        assert request.url.host == "generativelanguage.googleapis.com"
        if handler:
            return await handler(request)
        return httpx.Response(200, content=sse({"candidates": []}, USAGE_EVENT))

    relay = GeminiAgentRelay(
        database=db,
        api_key="synthetic-gemini-key",
        client=httpx.AsyncClient(transport=httpx.MockTransport(upstream)),
    )
    app = FastAPI()
    app.state.runtime = SimpleNamespace(agent_api=relay)
    app.include_router(router)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://tin.test")
    return run, relay, client, sent


async def post(client, run, body=None, grant=GRANT, target="gemini-4-neon:streamGenerateContent"):
    return await client.post(
        f"/internal/agent-api/{run.id}/gemini/v1beta/models/{target}",
        content=json.dumps(body or REQUEST).encode(),
        headers={"x-goog-api-key": grant, "content-type": "application/json"},
    )


async def test_streams_settle_usage_and_identical_bytes_are_bought_once(publication_db):
    run, relay, client, sent = await setup_relay(publication_db)
    try:
        response = await post(client, run)
        assert response.status_code == 200 and b"usageMetadata" in response.content
        assert sent[0].url.params["alt"] == "sse"
        assert (await post(client, run)).status_code == 409
        assert len(sent) == 1
        receipt = json.loads(
            await publication_db.pool.fetchval(
                "SELECT result FROM effect_receipts WHERE operation=$1 AND status='completed'",
                USAGE,
            )
        )
        assert receipt["provider"] == "gemini" and receipt["model"] == "gemini-4-neon"
        assert receipt["execution_kind"] == "agent_gemini_api"
        assert receipt["usage"]["input_tokens"] == 1000
        assert receipt["usage"]["output_tokens"] == 50
        assert price_any(GEMINI_AGENT_CARD, receipt)[0] > 0
        assert "synthetic-gemini-key" not in json.dumps(receipt) and '"hi"' not in json.dumps(
            receipt
        )
    finally:
        await client.aclose()
        await relay.close()


async def test_a_stream_may_stay_silent_while_a_long_tool_call_generates(publication_db):
    """Gemini sends a function call's arguments whole: the stream's idle limit is the agent
    route's own, not the client's 180 s, and a non-stream call keeps the client's default."""
    from tin_lite.agent_api_relay import STREAM_IDLE_SECONDS

    async def handler(request):
        if request.url.path.endswith(":generateContent"):
            return httpx.Response(200, json=USAGE_EVENT)
        return httpx.Response(200, content=sse(USAGE_EVENT))

    run, relay, client, sent = await setup_relay(publication_db, handler)
    try:
        assert (await post(client, run)).status_code == 200
        assert sent[0].extensions["timeout"]["read"] == STREAM_IDLE_SECONDS > 180
        assert sent[0].extensions["timeout"]["connect"] == 15
        helper = "gemini-3.1-flash-lite-preview:generateContent"
        assert (await post(client, run, target=helper)).status_code == 200
        assert sent[1].extensions["timeout"]["read"] == relay.client.timeout.read
    finally:
        await client.aclose()
        await relay.close()


async def test_helper_models_are_admitted_and_others_refused(publication_db):
    async def handler(request):
        return httpx.Response(
            200,
            json={
                **USAGE_EVENT,
                "candidates": [{"groundingMetadata": {"webSearchQueries": ["q"]}}],
            },
        )

    run, relay, client, sent = await setup_relay(publication_db, handler)
    try:
        search = await post(client, run, target="gemini-3.1-flash-lite-preview:generateContent")
        assert search.status_code == 200 and "alt" not in sent[0].url.params
        receipt = json.loads(
            await publication_db.pool.fetchval(
                "SELECT result FROM effect_receipts WHERE operation=$1", USAGE
            )
        )
        assert receipt["usage"]["search_queries"] == 1
        refused = await post(client, run, target="gemini-4-carbon:generateContent")
        assert refused.status_code == 404
        rater = await post(client, run, target="gemini-3.8-flash:streamGenerateContent")
        assert rater.status_code == 400 and rater.json()["error"]["status"] == "INVALID_ARGUMENT"
        assert len(sent) == 1
    finally:
        await client.aclose()
        await relay.close()


async def _usage_rows(db):
    return [
        json.loads(row["result"])
        for row in await db.pool.fetch(
            "SELECT result FROM effect_receipts WHERE operation=$1 ORDER BY created_at", USAGE
        )
    ]


@pytest.fixture
def no_backoff(monkeypatch):
    from tin_lite import agent_api_relay

    monkeypatch.setattr(agent_api_relay, "retry_delay", lambda tries, after: 0.0)
    return agent_api_relay


async def test_the_relay_retries_what_google_refused_before_the_harness_sees_it(
    publication_db, no_backoff
):
    """Prod 2026-12-03: Antigravity gives a failing call 4 retries over about 47 s and then
    exits, ending the run. A refusal bought nothing, so the relay sends it again itself."""
    answers = iter(
        [
            httpx.Response(503),
            httpx.Response(429, headers={"retry-after": "1"}),
            httpx.Response(200, content=sse(USAGE_EVENT)),
        ]
    )

    async def handler(request):
        return next(answers)

    run, relay, client, sent = await setup_relay(publication_db, handler)
    try:
        assert (await post(client, run)).status_code == 200
        assert len(sent) == 3
        [receipt] = await _usage_rows(publication_db)
        assert receipt["outcome"] == "response_received" and receipt["upstream_tries"] == 3
    finally:
        await client.aclose()
        await relay.close()


async def test_a_long_refusal_reaches_the_harness_as_retryable_and_costs_nothing(
    publication_db, no_backoff, monkeypatch
):
    monkeypatch.setattr(no_backoff, "UPSTREAM_RETRY_SECONDS", -1)
    answers = iter([httpx.Response(503), httpx.Response(200, content=sse(USAGE_EVENT))])

    async def handler(request):
        return next(answers)

    run, relay, client, sent = await setup_relay(publication_db, handler)
    try:
        refused = await post(client, run)
        assert refused.status_code == 503
        # The harness retries the same bytes, which bought nothing the first time.
        assert (await post(client, run)).status_code == 200
        assert len(sent) == 2
        rejected, received = await _usage_rows(publication_db)
        assert rejected["outcome"] == "upstream_rejected" and received["outcome"] == (
            "response_received"
        )
        assert price_any(GEMINI_AGENT_CARD, rejected)[0] == 0
        attempt = json.loads(
            await publication_db.pool.fetchval(
                "SELECT result FROM effect_receipts WHERE operation=$1", ATTEMPT
            )
        )
        assert "relay_rejection" not in attempt
    finally:
        await client.aclose()
        await relay.close()


async def test_a_request_google_never_received_is_sent_again(publication_db, no_backoff):
    answers = iter([httpx.ConnectError("refused"), httpx.Response(200, content=sse(USAGE_EVENT))])

    async def handler(request):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    run, relay, client, sent = await setup_relay(publication_db, handler)
    try:
        assert (await post(client, run)).status_code == 200 and len(sent) == 2
    finally:
        await client.aclose()
        await relay.close()


async def test_a_request_google_rejects_as_invalid_is_not_retried(publication_db, no_backoff):
    async def handler(request):
        return httpx.Response(400)

    run, relay, client, sent = await setup_relay(publication_db, handler)
    try:
        assert (await post(client, run)).status_code == 502 and len(sent) == 1
    finally:
        await client.aclose()
        await relay.close()


async def test_an_unanswered_request_is_abandoned_and_may_be_bought_again_a_few_times(
    publication_db, no_backoff, monkeypatch
):
    """Google has the request and sends nothing back (prod 2026-12-03, eight runs ended). The
    relay gives up on it without ending the run: the receipt is closed as abandoned, its cost
    stays unknown, and the harness may resend the same bytes up to MAX_ABANDONED times."""
    monkeypatch.setattr(no_backoff, "HEADERS_SECONDS", 0.05)

    async def slow(request):
        await no_backoff.asyncio.wait_for(no_backoff.asyncio.Event().wait(), 1)
        raise AssertionError("never answered")

    run, relay, client, sent = await setup_relay(publication_db, slow)
    try:
        for _ in range(no_backoff.MAX_ABANDONED):
            assert (await post(client, run)).status_code == 503
        rows = await _usage_rows(publication_db)
        assert [row["outcome"] for row in rows] == ["abandoned"] * no_backoff.MAX_ABANDONED
        assert price_any(GEMINI_AGENT_CARD, rows[0]) is None
        stopped = await post(client, run)
        assert stopped.status_code == 409
        assert len(sent) == no_backoff.MAX_ABANDONED
        attempt = json.loads(
            await publication_db.pool.fetchval(
                "SELECT result FROM effect_receipts WHERE operation=$1", ATTEMPT
            )
        )
        assert attempt["relay_rejection"]["reason"] == "model_unanswered"
    finally:
        await client.aclose()
        await relay.close()


async def test_a_request_cut_off_by_the_relays_guard_does_not_keep_its_slot(
    publication_db, no_backoff, monkeypatch
):
    monkeypatch.setattr(no_backoff, "REQUEST_SECONDS", 0.2)

    async def slow(request):
        await no_backoff.asyncio.sleep(5)
        raise AssertionError("never answered")

    run, relay, client, sent = await setup_relay(publication_db, slow)
    try:
        assert (await post(client, run)).status_code == 504
        [receipt] = await _usage_rows(publication_db)
        assert receipt["outcome"] == "abandoned" and receipt["abandoned_reason"] == "cancelled"
    finally:
        await client.aclose()
        await relay.close()


async def test_a_broken_stream_is_abandoned_and_its_slot_freed(publication_db, no_backoff):
    answers = iter(
        [
            httpx.Response(200, content=b"data: {not json}\n\n"),
            httpx.Response(200, content=sse(USAGE_EVENT)),
        ]
    )

    async def handler(request):
        return next(answers)

    run, relay, client, sent = await setup_relay(publication_db, handler)
    try:
        broken = await post(client, run)
        assert b'"code":502' in broken.content
        assert (await post(client, run)).status_code == 200 and len(sent) == 2
        abandoned, received = await _usage_rows(publication_db)
        assert abandoned["outcome"] == "abandoned"
        assert abandoned["abandoned_reason"] == "broken_stream"
        assert received["outcome"] == "response_received"
        # A received answer is still bought once.
        assert (await post(client, run)).status_code == 409 and len(sent) == 2
    finally:
        await client.aclose()
        await relay.close()


@pytest.mark.parametrize("grant", ["wrong-grant-of-sufficient-length-000000", "short"])
async def test_grants_fail_closed(publication_db, grant):
    run, relay, client, sent = await setup_relay(publication_db)
    try:
        assert (await post(client, run, grant=grant)).status_code == 403 and not sent
    finally:
        await client.aclose()
        await relay.close()


async def test_a_codex_grant_cannot_buy_gemini(publication_db):
    run, relay, client, sent = await setup_relay(publication_db, value=SESSION_CONTRACT)
    try:
        assert (await post(client, run)).status_code == 403 and not sent
    finally:
        await client.aclose()
        await relay.close()


# Sandbox


def test_image_pins_the_same_harness_the_contract_names():
    template = load_sandbox_module("template")
    helper = load_sandbox_module("isolated_procedure")
    assert template.ANTIGRAVITY_VERSION == agent_harness.ANTIGRAVITY_VERSION
    assert template.ANTIGRAVITY_SHA512 == agent_harness.ANTIGRAVITY_SHA512
    assert template.ANTIGRAVITY_URL == agent_harness.ANTIGRAVITY_URL
    assert helper.AGENT_VERSION == agent_harness.ANTIGRAVITY_VERSION
    value = contract(NEON, session=True)
    assert agent_harness.agent_ready_line(value) == (
        f"TIN_AGENT_READY_V1 antigravity {helper.AGENT_VERSION}"
    )
    assert "agent_procedure.py" in (ROOT / "sandbox" / "template.py").read_text()


def test_helper_starts_the_harness_as_the_worker_with_fenced_google_hosts(monkeypatch):
    helper = load_sandbox_module("isolated_procedure")
    monkeypatch.setattr(
        helper,
        "proxy_environment",
        lambda: ["HTTPS_PROXY=https://tin-run:p@proxy.test", "NO_PROXY=tin.test,127.0.0.1"],
    )
    monkeypatch.setattr(helper, "studio_environment", list)
    command = helper.agent_command(
        {
            "GEMINI_API_KEY": GRANT,
            "GOOGLE_GEMINI_BASE_URL": "https://tin.test/internal/agent-api/r/gemini",
            "TIN_AGENT_MODEL": "gemini-4-neon-high",
            "TIN_AGENT_SCHEMA": "/home/user/.agents/agent-result-schema.json",
            "TIN_RUN_ID": "00000000-0000-0000-0000-000000000001",
        }
    )
    assert command[:3] == ["/usr/bin/setpriv", "--reuid=tin-work", "--regid=tin-work"]
    assert "--no-new-privs" in command
    no_proxy = next(item for item in command if item.startswith("NO_PROXY="))
    assert "play.googleapis.com" in no_proxy and "generativelanguage.googleapis.com" in no_proxy
    assert f"GEMINI_API_KEY={GRANT}" in command and "AGY_CLI_DISABLE_AUTO_UPDATE=true" in command
    agy = command.index("/usr/local/bin/agy")
    assert command[agy + 1 :][:4] == [
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
    ]
    assert "gemini-4-neon-high" in command and "--dangerously-skip-permissions" in command


def test_a_resumed_harness_continues_its_conversation_with_fresh_skills(monkeypatch, tmp_path):
    helper = load_sandbox_module("isolated_procedure")
    monkeypatch.setattr(helper, "proxy_environment", list)
    monkeypatch.setattr(helper, "studio_environment", list)
    value = {
        "GEMINI_API_KEY": GRANT,
        "GOOGLE_GEMINI_BASE_URL": "https://tin.test/internal/agent-api/r/gemini",
        "TIN_AGENT_MODEL": "gemini-4-neon-high",
        "TIN_AGENT_SCHEMA": "/home/user/.agents/agent-result-schema.json",
    }
    conversation = str(uuid4())
    command = helper.agent_command(value, conversation)
    agy = command.index("/usr/local/bin/agy")
    assert command[agy + 1 : agy + 3] == ["--conversation", conversation]
    assert "--conversation" not in helper.agent_command(value)
    # Tin's skills are copied in again: the worker owns the folder they sit in.
    source = tmp_path / "skills"
    (source / "tin").mkdir(parents=True)
    (source / "tin" / "SKILL.md").write_text("Tin's")
    monkeypatch.setattr(helper, "AGENT_SKILLS", source)
    monkeypatch.setattr(helper, "AGENT_HOME", tmp_path / "home")
    monkeypatch.setattr(helper.pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=0, pw_gid=0))
    monkeypatch.setattr(helper.os, "chown", lambda *args: None)
    helper.prepare_agent(value)
    planted = tmp_path / "home" / ".gemini" / "config" / "skills" / "tin"
    os.chmod(planted / "SKILL.md", 0o644)
    (planted / "SKILL.md").write_text("the agent's own")
    with pytest.raises(RuntimeError, match="already exist"):
        helper.prepare_agent(value)
    helper.prepare_agent(value, resume=True)
    assert (planted / "SKILL.md").read_text() == "Tin's"


def test_helper_refuses_untrusted_agent_settings(monkeypatch, tmp_path):
    helper = load_sandbox_module("isolated_procedure")
    good = {
        "GEMINI_API_KEY": GRANT,
        "GOOGLE_GEMINI_BASE_URL": "https://tin.test/internal/agent-api/r/gemini",
        "TIN_AGENT_MODEL": "gemini-4-neon-high",
        "TIN_AGENT_SCHEMA": "/home/user/.agents/agent-result-schema.json",
    }
    monkeypatch.setattr(helper.Path, "is_file", lambda self: True)
    for bad in (
        {**good, "GOOGLE_GEMINI_BASE_URL": "https://attacker.test/gemini"},
        {**good, "TIN_AGENT_MODEL": "gemini; rm -rf /"},
        {**good, "TIN_AGENT_SCHEMA": "/etc/passwd"},
        {**good, "OPENAI_API_KEY": "x"},
        {**good, "TIN_RUN_TOOLS_URL": "https://tools.test"},
    ):
        monkeypatch.setattr(helper, "trusted_config", lambda path, label, bad=bad: bad)
        with pytest.raises(RuntimeError):
            helper.agent_values()
    monkeypatch.setattr(helper, "trusted_config", lambda path, label: good)
    assert helper.agent_values() == good


def controller():
    return load_sandbox_module("agent_procedure")


def context(**updates):
    value = {
        "workflow_key": "research.deep_dive",
        "prompt": "Research the topic.\n\nRUN CONTEXT: run 1",
        "entry_skill": "research-deep-dive",
        "skill_files": {"research-deep-dive/SKILL.md": "---\nname: x\n---\n"},
        "workspace": {"kind": "project.state"},
        "output": {"kind": "project.artifact", "path": "reports/R.md", "max_bytes": 100},
        "verification": {"commands": []},
        "project_skills": [],
        "inputs": {"topic": "agents"},
    }
    value.update(updates)
    return value


def test_brief_gives_a_goal_and_tools_not_a_method():
    module = controller()
    text = module.brief(context(), "project.artifact", "reports/R.md")
    assert "Research the topic." in text and '"topic": "agents"' in text
    assert "research-deep-dive" in text and "subagents" in text
    assert "/home/tin-work/scratch" in text and "reports/R.md" in text
    assert "don't publish, post, send, merge, push or contact anyone" in text
    assert "$research-deep-dive" not in text and "exec_command" not in text


def test_missing_or_oversized_deliverables_send_the_agent_back(monkeypatch, tmp_path):
    module = controller()
    monkeypatch.setattr(module, "STATE_DIR", tmp_path)
    value = context()
    problems = module.deliverable_problems(value, "project.artifact", {"summary": "s"})
    assert problems and "does not exist" in problems[0]
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports" / "R.md").write_text("x" * 200)
    assert (
        "at most 100 bytes"
        in module.deliverable_problems(value, "project.artifact", {"summary": "s"})[0]
    )
    (tmp_path / "reports" / "R.md").write_text("done")
    assert module.deliverable_problems(value, "project.artifact", {"summary": "s"}) == []
    assert module.deliverable_problems(value, "project.artifact", None)
    pull = context(output={"kind": "github.pull_request", "max_files": 3, "max_bytes": 100})
    assert module.deliverable_problems(pull, "github.pull_request", {"summary": ""})
    # A pull request's title and body fall back to the summary and message, as for Codex.
    assert not module.deliverable_problems(pull, "github.pull_request", {"summary": "s"})


FAKE_HARNESS = """
import json, sys
args = sys.argv[1:]
log = open(sys.argv[0] + ".log", "a")
log.write(json.dumps(args) + "\\n")
first = json.loads(sys.stdin.readline())["message"]["content"]
log.write(json.dumps(first) + "\\n")
log.flush()
if "--conversation" not in args:
    # agy 1.5.16 after a model call failed past its retries: an ERROR result, then exit 3.
    print(json.dumps({"event": "init", "init": {"conversation_id": CONVERSATION}}), flush=True)
    print(json.dumps({"event": "result", "result": {"status": "ERROR", "error": "503"}}),
          flush=True)
    sys.exit(3)
result = {"status": "SUCCESS", "conversation_id": CONVERSATION,
          "structured_output": {"summary": "done", "message": "all of it"}}
print(json.dumps({"event": "result", "result": result}), flush=True)
sys.stdin.read()
"""


def test_a_harness_that_exits_after_a_model_failure_resumes_its_conversation(monkeypatch, tmp_path):
    """Prod 2026-12-03: a model call failed past agy's own retries, agy exited and the run
    failed with it. The controller now resumes the same conversation after a pause."""
    import sys

    module = controller()
    conversation = str(uuid4())
    script = tmp_path / "harness.py"
    script.write_text(f"CONVERSATION = {conversation!r}\n" + FAKE_HARNESS)
    monkeypatch.setattr(module, "ISOLATION_HELPER", [sys.executable, str(script)])
    monkeypatch.setattr(module, "RESUME_DELAYS", (0, 0))
    monkeypatch.setattr(module, "TRANSCRIPTS", tmp_path / "sessions")
    monkeypatch.setattr(module, "_contract", lambda: {"model": "gemini-4-neon", "effort": "high"})
    monkeypatch.setattr(module, "_write_agent_config", lambda schema, model: None)
    monkeypatch.setattr(module, "deliverable_problems", lambda *args: [])
    monkeypatch.setattr(module.pas, "_decode_context", context)
    monkeypatch.setattr(module.pas, "_install_skills", lambda value: None)
    shown = []
    monkeypatch.setattr(module.pas, "_progress", shown.append)
    result_path = tmp_path / "result.json"
    monkeypatch.setenv("TIN_PROCEDURE_RESULT_PATH", str(result_path))
    assert module.execute() == 0
    assert json.loads(result_path.read_text()) == {"summary": "done", "message": "all of it"}
    lines = [json.loads(line) for line in (tmp_path / "harness.py.log").read_text().splitlines()]
    assert lines[0] == ["agent"] and "Research the topic." in lines[1]
    assert lines[2] == ["agent", "--conversation", conversation]
    assert lines[3] == module.RESUME_NOTE
    assert "Waiting for the model service to recover, then continuing" in shown


def test_a_harness_that_keeps_failing_ends_the_run_after_its_resumes(monkeypatch, tmp_path):
    import sys

    module = controller()
    script = tmp_path / "harness.py"
    script.write_text("import sys\nsys.stdin.readline()\nsys.exit(3)\n")
    monkeypatch.setattr(module, "ISOLATION_HELPER", [sys.executable, str(script)])
    monkeypatch.setattr(module, "RESUME_DELAYS", (0, 0))
    monkeypatch.setattr(module, "TRANSCRIPTS", tmp_path / "sessions")
    monkeypatch.setattr(module, "_contract", lambda: {"model": "gemini-4-neon", "effort": "high"})
    monkeypatch.setattr(module, "_write_agent_config", lambda schema, model: None)
    monkeypatch.setattr(module.pas, "_decode_context", context)
    monkeypatch.setattr(module.pas, "_install_skills", lambda value: None)
    monkeypatch.setattr(module.pas, "_progress", lambda text: None)
    with pytest.raises(RuntimeError, match="harness stopped before the procedure finished"):
        module.execute()


def test_a_request_the_relay_refused_ends_the_run_without_resuming(monkeypatch, tmp_path):
    """Prod 2026-12-03: after the relay refused a request Google had left unanswered too often,
    each resume sent the same request, was refused again, and the run sat idle for 25 minutes.
    agy reports the relay's 409 in its result and exits."""
    import sys

    module = controller()
    script = tmp_path / "harness.py"
    error = (
        "agent executor error: generating and executing: Error 409, Message: "
        '{"detail": "Google left too many of this run\'s model requests unanswered"}, '
        "Status: 409 Conflict, Details: []"
    )
    script.write_text(
        "import json, sys\n"
        "open(sys.argv[0] + '.log', 'a').write('started\\n')\n"
        "sys.stdin.readline()\n"
        f"result = {{'status': 'ERROR', 'error': {error!r}}}\n"
        "print(json.dumps({'event': 'result', 'result': result}), flush=True)\n"
        "sys.exit(3)\n"
    )
    monkeypatch.setattr(module, "ISOLATION_HELPER", [sys.executable, str(script)])
    monkeypatch.setattr(module, "RESUME_DELAYS", (0, 0))
    monkeypatch.setattr(module, "TRANSCRIPTS", tmp_path / "sessions")
    monkeypatch.setattr(module, "_contract", lambda: {"model": "gemini-4-neon", "effort": "high"})
    monkeypatch.setattr(module, "_write_agent_config", lambda schema, model: None)
    monkeypatch.setattr(module.pas, "_decode_context", context)
    monkeypatch.setattr(module.pas, "_install_skills", lambda value: None)
    monkeypatch.setattr(module.pas, "_progress", lambda text: None)
    with pytest.raises(RuntimeError, match="relay refused the agent's next request"):
        module.execute()
    assert (tmp_path / "harness.py.log").read_text() == "started\n"


def test_the_idle_stop_outlasts_the_longest_wait_at_the_relay():
    from tin_lite import agent_api_relay as relay

    module = controller()
    # agy retries an abandoned request 4 times, and each waits for a first answer again.
    assert module.IDLE_SECONDS > 4 * relay.HEADERS_SECONDS
    assert relay.REQUEST_SECONDS > relay.UPSTREAM_RETRY_SECONDS + relay.HEADERS_SECONDS


def test_progress_follows_the_agents_own_plan():
    module = controller()
    info = {
        "name": "update_steps",
        "parameters": {
            "steps": [
                {"status": "completed", "title": "Read the project"},
                {"status": "in_progress", "title": "Read competitors' pricing pages"},
                {"status": "pending", "title": "Write the report"},
            ]
        },
    }
    step = {"step_type": "tool", "tool_name": "update_steps", "state": "ACTIVE"}
    # agy reports tool_info as a Python repr; JSON is read as well.
    assert module.plan_progress({**step, "tool_info": repr(info)}) == (
        "Read competitors' pricing pages"
    )
    assert module.plan_progress({**step, "tool_info": json.dumps(info)}) == (
        "Read competitors' pricing pages"
    )
    for bad in (
        {**step, "tool_info": "__import__('os').system('x')"},
        {**step, "tool_name": "run_command", "tool_info": repr(info)},
        {**step, "tool_info": repr({"parameters": {"steps": [{"status": "pending"}]}})},
    ):
        assert module.plan_progress(bad) is None


def test_the_brief_says_how_to_run_servers_without_blocking():
    text = controller().brief(context(), "project.artifact", "reports/R.md")
    assert "IsDaemon" in text and "10 minutes" in text


def test_the_brief_says_when_the_sandbox_ends(monkeypatch):
    import time

    module = controller()
    monkeypatch.setenv("TIN_SANDBOX_ENDS_AT", str(int(time.time()) + 50 * 60 + 30))
    text = module.brief(context(), "project.artifact", "reports/R.md")
    assert "This sandbox ends at" in text and "about 50 minutes from now" in text
    assert "give subagents a time to report back by" in text
    # No end, an unreadable one or one already past: the brief says nothing about it.
    for value in (None, "soon", str(int(time.time()) - 60)):
        if value is None:
            monkeypatch.delenv("TIN_SANDBOX_ENDS_AT")
        else:
            monkeypatch.setenv("TIN_SANDBOX_ENDS_AT", value)
        assert "This sandbox ends" not in module.brief(context(), "project.artifact", "R.md")


def _main_with(monkeypatch, module, *, execute, freeze_fails):
    calls = []

    def run(command, **_kwargs):
        calls.append(command[-1] if command[-1] != "freeze" else "freeze")
        if command[-1] == "freeze" and freeze_fails:
            raise module.subprocess.CalledProcessError(1, command)
        return module.subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(module.pas, "ISOLATED", True)
    monkeypatch.setenv("TIN_CODEX_API_URL", "https://tin.test/relay")
    monkeypatch.setattr(module.subprocess, "run", run)
    monkeypatch.setattr(module.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(module, "execute", execute)
    monkeypatch.setattr(module.pas, "pull_request_output", lambda: True)
    monkeypatch.setattr(module.pas, "_decode_context", lambda: {"verification": {}})
    return calls


def test_a_failed_run_still_cleans_ignored_files_and_keeps_its_own_error(monkeypatch, capsys):
    module = controller()

    def execute():
        raise RuntimeError("the agent stopped")

    calls = _main_with(monkeypatch, module, execute=execute, freeze_fails=True)
    with pytest.raises(RuntimeError, match="the agent stopped"):
        module.main()
    assert calls == ["prepare", module.pas.CLEAN_IGNORED, "freeze", "collect-transcripts"]
    assert "freeze also failed" in capsys.readouterr().err


def test_a_finished_run_still_fails_on_a_freeze_it_cannot_do(monkeypatch):
    module = controller()
    calls = _main_with(monkeypatch, module, execute=lambda: 0, freeze_fails=True)
    with pytest.raises(module.subprocess.CalledProcessError):
        module.main()
    assert calls == ["prepare", module.pas.CLEAN_IGNORED, "freeze"]
    calls = _main_with(monkeypatch, module, execute=lambda: 0, freeze_fails=False)
    assert module.main() == 0
    assert calls == [
        "prepare",
        module.pas.CLEAN_IGNORED,
        "freeze",
        "collect-transcripts",
        "collect-screenshots",
    ]


def test_the_watch_finds_the_one_command_that_blocks_the_agent(monkeypatch):
    module = controller()
    clock = {"now": 1000.0}
    monkeypatch.setattr(module.time, "monotonic", lambda: clock["now"])
    watch = module.CommandWatch(limit=600)
    command = {"step_type": "tool", "tool_name": "run_command", "step_index": 98}
    watch.update({**command, "state": "ACTIVE", "conversation_id": "main"}, None)
    # Its later updates keep the first start; other tools and other conversations are apart.
    clock["now"] += 300
    watch.update({**command, "state": "ACTIVE", "conversation_id": "main"}, None)
    watch.update({**command, "state": "ACTIVE", "conversation_id": "sub"}, None)
    watch.update({"step_type": "tool", "tool_name": "read_file", "step_index": 5}, "main")
    assert watch.stalled() is None
    clock["now"] += 300
    key, _since = watch.stalled()
    assert key == ("main", 98)
    watch.stopped.add(key)
    assert watch.stalled() is None
    # A command that finishes is forgotten.
    watch.update({**command, "state": "DONE", "conversation_id": "sub"}, None)
    clock["now"] += 600
    assert watch.stalled() is None


def test_only_the_stalled_commands_processes_are_chosen():
    helper = load_sandbox_module("isolated_procedure")
    worker, other = 1001, 0
    processes = {
        100: (1, worker, 10),  # the harness
        101: (100, worker, 20),  # its long-lived shell
        102: (101, worker, 30),  # a server started in the background earlier
        103: (101, worker, 600),  # npx next dev, the command it waits on
        104: (103, worker, 601),  # next's own child
        105: (100, other, 610),  # not the worker's
        106: (100, worker, 650),  # another command, started in its own shell half a second on
        107: (106, worker, 651),
        108: (102, worker, 6000),  # a worker the background server forked a minute later
        109: (100, worker, 9000),  # a subagent's command, started a while later
    }
    # The step began at tick 598; only the process that started closest to it is stopped.
    assert helper.stalled_command_roots(processes, 100, 598, worker, 500) == [103]
    assert sorted(helper._subtree(processes, 103)) == [103, 104]


def test_a_late_event_still_finds_its_command_and_nothing_else():
    helper = load_sandbox_module("isolated_procedure")
    worker = 1001
    processes = {
        100: (1, worker, 10),
        103: (100, worker, 600),  # the command
        109: (100, worker, 4000),  # a subagent's command 34 seconds later
    }
    # The controller read the step's event 2 seconds after the command started.
    assert helper.stalled_command_roots(processes, 100, 800, worker, 500) == [103]
    # Nothing started near the step: nothing is stopped, not the next command along.
    assert helper.stalled_command_roots(processes, 100, 2000, worker, 500) == []


def test_stopping_a_command_returns_the_call_with_tins_note(monkeypatch):
    import getpass
    import subprocess
    import sys
    import time

    helper = load_sandbox_module("isolated_procedure")
    since = time.time() - 0.5
    agent = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import subprocess; p = subprocess.Popen(['sleep', '300']); "
            "print('started', flush=True); p.wait(); print('returned', p.returncode, flush=True)",
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert agent.stdout.readline().strip() == "started"
        monkeypatch.setattr(helper, "WORKER", getpass.getuser())
        monkeypatch.setattr(helper, "AGENT_BINARY", Path(os.readlink(f"/proc/{agent.pid}/exe")))
        assert helper.stop_command(agent.pid, since, 10) == 1
        output, _ = agent.communicate(timeout=10)
    finally:
        agent.kill()
    assert "[Tin] This command was still running after 10 minutes" in output
    assert "IsDaemon" in output and "returned -15" in output
    # The harness itself carries on.
    assert agent.returncode == 0


def test_the_note_never_goes_to_a_file_the_command_points_its_output_at(monkeypatch, tmp_path):
    import getpass
    import subprocess
    import sys
    import time

    helper = load_sandbox_module("isolated_procedure")
    target = tmp_path / "readonly.txt"
    target.write_text("keep\n")
    since = time.time() - 0.5
    agent = subprocess.Popen(  # noqa: S603 — a fixed test script
        [
            sys.executable,
            "-c",
            "import subprocess, sys; "
            f"p = subprocess.Popen(['sleep', '300'], stdout=open({str(target)!r})); "
            "print('started', flush=True); p.wait()",
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert agent.stdout.readline().strip() == "started"
        monkeypatch.setattr(helper, "WORKER", getpass.getuser())
        monkeypatch.setattr(helper, "AGENT_BINARY", Path(os.readlink(f"/proc/{agent.pid}/exe")))
        assert helper.stop_command(agent.pid, since, 10) == 1
        agent.communicate(timeout=10)
    finally:
        agent.kill()
    assert target.read_text() == "keep\n"


def test_stop_command_refuses_anything_but_the_harness(monkeypatch):
    import getpass
    import time

    helper = load_sandbox_module("isolated_procedure")
    monkeypatch.setattr(helper, "WORKER", getpass.getuser())
    with pytest.raises(RuntimeError):
        helper.stop_command(os.getpid(), time.time() - 5, 10)


async def test_the_escalation_rater_is_refused_before_anything_is_bought():
    from fastapi import FastAPI

    from tin_lite.agent_api_relay import router

    class Relay:
        def __getattr__(self, name):
            raise AssertionError(f"the relay was reached: {name}")

    app = FastAPI()
    app.include_router(router)
    app.state.runtime = SimpleNamespace(agent_api=Relay())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://tin.test"
    ) as client:
        response = await client.post(
            f"/internal/agent-api/{uuid4()}/gemini/v1beta/models/"
            "gemini-3.8-flash:streamGenerateContent",
            content=b"{}",
            headers={"x-goog-api-key": "g" * 40},
        )
    assert response.status_code == 400
    assert response.json()["error"]["status"] == "INVALID_ARGUMENT"


def _isolation_helper():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "isolated_procedure_transcripts_test",
        Path(__file__).resolve().parents[1] / "sandbox" / "isolated_procedure.py",
    )
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    return helper


def test_every_conversations_transcript_is_kept_as_a_rollout(tmp_path, monkeypatch):
    import os
    import pwd

    from tin_lite.rollouts import parse_rollout_filename

    helper = _isolation_helper()
    home, sessions = tmp_path / "gemini", tmp_path / "user" / ".codex" / "sessions"
    lead, sub, linked = (
        "11111111-1111-4111-8111-111111111111",
        "22222222-2222-4222-8222-222222222222",
        "33333333-3333-4333-8333-333333333333",
    )
    brain = home / "antigravity-cli" / "brain"
    # When both exist, transcript_full.jsonl wins; when only transcript.jsonl exists, it falls back.
    lead_logs = brain / lead / ".system_generated" / "logs"
    lead_logs.mkdir(parents=True)
    (lead_logs / "transcript.jsonl").write_bytes(b'{"lead":"compact"}\n')
    (lead_logs / "transcript_full.jsonl").write_bytes(b'{"lead":"full"}\n')
    sub_logs = brain / sub / ".system_generated" / "logs"
    sub_logs.mkdir(parents=True)
    (sub_logs / "transcript.jsonl").write_bytes(b'{"sub":1}\n')
    # A conversation whose logs are a link elsewhere, and a name that is not one, are skipped.
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "logs").mkdir(parents=True)
    (elsewhere / "logs" / "transcript_full.jsonl").write_bytes(b"secret\n")
    (brain / linked).mkdir()
    (brain / linked / ".system_generated").symlink_to(elsewhere)
    (brain / "notes").mkdir()
    # A FIFO in transcript_full.jsonl's place is skipped without waiting or falling back.
    fifo = "55555555-5555-4555-8555-555555555555"
    fifo_logs = brain / fifo / ".system_generated" / "logs"
    fifo_logs.mkdir(parents=True)
    os.mkfifo(fifo_logs / "transcript_full.jsonl")
    (fifo_logs / "transcript.jsonl").write_bytes(b'{"fallback":"must-not-read"}\n')
    # A symlink in transcript_full.jsonl's place is also refused without falling back.
    sym_file = "66666666-6666-4666-8666-666666666666"
    sym_logs = brain / sym_file / ".system_generated" / "logs"
    sym_logs.mkdir(parents=True)
    (sym_logs / "transcript_full.jsonl").symlink_to(elsewhere / "logs" / "transcript_full.jsonl")
    (sym_logs / "transcript.jsonl").write_bytes(b'{"fallback":"must-not-read"}\n')
    monkeypatch.setattr(helper, "TRANSCRIPTS_FROM", home)
    monkeypatch.setattr(helper, "TRANSCRIPTS_TO", sessions / "agy")
    monkeypatch.setattr(helper, "CONTROLLER", pwd.getpwuid(os.getuid()).pw_name)
    (tmp_path / "user").mkdir(exist_ok=True)

    assert helper.collect_transcripts() == 2
    first = sorted(path.name for path in (sessions / "agy").iterdir())
    assert [parse_rollout_filename(name)[1] for name in first] == [lead, sub]
    lead_copy = next(path for path in (sessions / "agy").iterdir() if lead in path.name)
    assert lead_copy.read_bytes() == b'{"lead":"full"}\n'

    # A later copy keeps each file's name and replaces its content, upgrading to full once written.
    (sub_logs / "transcript_full.jsonl").write_bytes(b'{"sub":1}\n{"sub":2,"full":true}\n')
    assert helper.collect_transcripts() == 2
    assert sorted(path.name for path in (sessions / "agy").iterdir()) == first
    copy = next(path for path in (sessions / "agy").iterdir() if sub in path.name)
    assert copy.read_bytes() == b'{"sub":1}\n{"sub":2,"full":true}\n'


def test_a_transcript_past_the_cap_is_cut_at_a_line_end(tmp_path, monkeypatch):
    import os
    import pwd

    helper = _isolation_helper()
    conversation = "44444444-4444-4444-8444-444444444444"
    logs = tmp_path / "gemini" / "antigravity-cli" / "brain" / conversation
    logs = logs / ".system_generated" / "logs"
    logs.mkdir(parents=True)
    (logs / "transcript_full.jsonl").write_bytes(b"a" * 9 + b"\n" + b"b" * 9 + b"\n")
    monkeypatch.setattr(helper, "TRANSCRIPTS_FROM", tmp_path / "gemini")
    monkeypatch.setattr(helper, "TRANSCRIPTS_TO", tmp_path / "user" / ".codex" / "sessions" / "agy")
    monkeypatch.setattr(helper, "CONTROLLER", pwd.getpwuid(os.getuid()).pw_name)
    monkeypatch.setattr(helper, "TRANSCRIPT_MAX_BYTES", 15)
    (tmp_path / "user").mkdir()
    assert helper.collect_transcripts() == 1
    (copy,) = (tmp_path / "user" / ".codex" / "sessions" / "agy").iterdir()
    assert copy.read_bytes() == b"a" * 9 + b"\n"


def test_no_antigravity_home_copies_nothing(tmp_path, monkeypatch):
    import os
    import pwd

    helper = _isolation_helper()
    monkeypatch.setattr(helper, "TRANSCRIPTS_FROM", tmp_path / "missing")
    monkeypatch.setattr(helper, "TRANSCRIPTS_TO", tmp_path / "user" / ".codex" / "sessions" / "agy")
    monkeypatch.setattr(helper, "CONTROLLER", pwd.getpwuid(os.getuid()).pw_name)
    (tmp_path / "user").mkdir()
    assert helper.collect_transcripts() == 0
