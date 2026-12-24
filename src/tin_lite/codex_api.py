"""Opt-in Codex API attempts. Credentials and execution stay separate from pricing."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta

from tin_lite.agent_harness import is_agent_contract, is_agent_session_contract
from tin_lite.domain import SideEffectConflictError

MODE = "openai_api_v1"
ATTEMPT = "codex_api_attempt_v1"
USAGE = "codex_api_usage_v1"
STOP_MESSAGES = {
    "run_limit": "Codex stopped at this run's quoted spending maximum.",
    "project_limit": "Codex stopped because the project's spending limit was reached.",
    "insufficient_funds": "Codex stopped because no credits remained for the next step.",
    "spending_stopped": "Further paid work was no longer authorized.",
    "request_limit": "Codex reached this run's pinned request limit.",
    "token_limit": "Codex reached this run's pinned token limit.",
}


class CodexAttemptStopped(SideEffectConflictError):
    """A paid attempt has no completed checkpoint; automatic repurchase is forbidden."""


# A procedure is followed after a restart only while this much of its time is left.
FOLLOW_MARGIN_SECONDS = 60
_DIGEST = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class AttemptCustody:
    """How a procedure's paid attempt outlives the worker that started it.

    A deploy stops the worker; the procedure runs on in its sandbox. ``detach_when`` resolves
    when this worker stops, and the runtime then lets go of the procedure instead of killing
    it. The next worker's attempt of the same activity follows it to its result
    (``follow_plan``). The secrets the sandbox holds are kept on the attempt's receipt only
    sealed (``seal``/``unseal``, bound to the run), so the follower redacts the result and the
    rollouts exactly as the starting worker would have; they are dropped when the attempt ends.
    """

    seal: Callable[[str, tuple[str, ...]], str]
    unseal: Callable[[str, str], tuple[str, ...]]
    detach_when: Callable[[], Awaitable[None]]


def follow_plan(existing, *, run, sandbox_id, custody):
    """The procedure to follow when a running attempt's worker stopped, or None.

    Only a procedure attempt that is still running, holds its sealed custody, belongs to this
    run's generation, lease and sandbox, and has time left is followed. Anything else keeps
    the established rule: the paid attempt is not repeated, and the run says why.
    """
    from tin_lite.e2b_runtime import ProcedureFollow

    if custody is None or existing is None or existing.status != "started":
        return None
    record = existing.result or {}
    held = record.get("custody")
    if (
        existing.operation != ATTEMPT
        or record.get("outcome") != "running"
        or not isinstance(held, dict)
        or not isinstance(held.get("sealed"), str)
        or "turn_number" in record
        or not sandbox_id
        or record.get("sandbox_id") != sandbox_id
        or any(
            str(record.get(name)) != str(getattr(run, name))
            for name in ("generation", "fencing_token", "lease_owner", "definition_commit_sha")
        )
    ):
        return None
    try:
        # expires_at is the attempt's start plus its timeout plus 60 seconds.
        deadline = datetime.fromisoformat(record["expires_at"]).timestamp() - 60
    except (KeyError, TypeError, ValueError):
        return None
    if deadline - time.time() < FOLLOW_MARGIN_SECONDS:
        return None
    try:
        held_secrets = custody.unseal(str(run.id), held["sealed"])
    except Exception:  # noqa: BLE001 — an unreadable seal means the attempt cannot be followed
        return None
    pid, lines = held.get("pid"), record.get("lines_seen", 0)
    grant = held.get("proxy_grant")
    return ProcedureFollow(
        pid=pid if type(pid) is int else None,
        lines_seen=lines if type(lines) is int and lines >= 0 else 0,
        secrets=held_secrets,
        deadline=deadline,
        proxy_grant=grant if isinstance(grant, str) and _DIGEST.fullmatch(grant) else None,
    )


def custody_cipher(encoded_key: str):
    """Seal and unseal a run's sandbox secrets with Tin's credential key, bound to the run."""
    from tin_lite.integrations import CredentialCipher

    cipher = CredentialCipher(encoded_key)

    def context(run_id):
        return f"procedure-custody:v1:{run_id}"

    def seal(run_id, values):
        payload = json.dumps([str(value) for value in values], separators=(",", ":"))
        return base64.b64encode(cipher.encrypt(payload, context=context(run_id))).decode()

    def unseal(run_id, sealed):
        values = json.loads(cipher.decrypt(base64.b64decode(sealed), context=context(run_id)))
        if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
            raise ValueError("sealed custody is not a list of secrets")
        return tuple(values)

    return seal, unseal


async def record_custody(conn, key, held):
    """Keep what a later worker needs to follow the running procedure on its attempt."""
    await conn.execute(
        """UPDATE effect_receipts SET result=result || jsonb_build_object('custody', $2::jsonb)
           WHERE execution_key=$1 AND status='started' AND result->>'outcome'='running'""",
        key,
        json.dumps(held),
    )


async def record_detached(conn, key, lines_seen):
    """The attempt keeps running in its sandbox; note where its stdout was handled to."""
    await conn.execute(
        """UPDATE effect_receipts SET result=result || jsonb_build_object(
               'lines_seen', $2::int, 'detached_at', $3::text)
           WHERE execution_key=$1 AND status='started' AND result->>'outcome'='running'""",
        key,
        int(lines_seen),
        datetime.now(UTC).isoformat(),
    )


# Relay rejection causes are Tin's own snake_case codes (e.g. context_bound,
# request_too_large, contract_mismatch, request_limit, upstream_rejected), never
# provider or request text.
_REJECTION_REASON = re.compile(r"[a-z][a-z0-9_]{0,47}")
# Fallback codes for a rejection raised without a named reason.
REJECTION_STATUS_REASONS = {
    400: "invalid_request",
    403: "not_authorized",
    404: "unsupported_operation",
    409: "conflict",
    413: "context_bound",
    415: "invalid_request",
    422: "contract_rejected",
    429: "rate_limited",
    502: "upstream_failed",
    504: "relay_timeout",
}


# Plain causes for rejections a founder should read as such; others name the code.
REJECTION_MESSAGES = {
    "model_unanswered": "The model provider left too many of this run's requests unanswered.",
    "rate_limited": "OpenAI rate-limited this run's model calls.",
    "upstream_failed": "OpenAI failed one of this run's model requests.",
}


# Why a run's controller says it failed (sandbox: boundary.RunFailed, common.sh's fail), in the
# founder's words. Only a code leaves the sandbox; one missing here is not recorded.
FAILURE_CAUSES = {
    "agent_idle": "The agent stopped responding.",
    "agent_stopped": "The agent stopped before it finished.",
    "baseline_changed": "The agent rewrote the repository's history, so its change can't be used.",
    "diagram_rejected": "The diagram still failed its visual checks after its repairs.",
    "files_deleted": "The agent deleted or renamed repository files, which Tin doesn't deliver.",
    "incomplete_result": "The agent's work was still incomplete after three corrections.",
    "missing_output": "The agent didn't write the file this workflow delivers.",
    "model_limit": "The model provider refused the request because a usage limit was reached.",
    "model_turn_failed": "The model provider ended the agent's turn with an error.",
    "model_unauthorized": "The model provider refused Tin's credential.",
    "no_changes": "The agent finished without changing any files.",
    "output_leak": "The result held a test password or card, so Tin didn't save it.",
    "output_too_large": "The result was larger than this workflow allows.",
    "protected_path": "The agent changed a file Tin never edits (GitHub workflows or submodules).",
    "relay_refused": "Tin couldn't send the agent's next model request.",
    "too_many_files": "The agent changed more files than this workflow allows.",
    "unexpected_changes": "The agent said nothing needed changing, but had changed files.",
    "unreadable_file": "One of the files the agent changed couldn't be read.",
    "verification_failed": "The agent's work didn't pass this workflow's own check.",
    "workspace_busy": "The agent's programs couldn't be stopped, so Tin couldn't save the work.",
    "workspace_too_large": "The agent left too many files in the workspace for Tin to save.",
    "workspace_unsafe": "The agent left files in the workspace that Tin can't save safely.",
}


def is_rejection_reason(value):
    return isinstance(value, str) and _REJECTION_REASON.fullmatch(value) is not None


async def record_relay_rejection(
    pool, run_id, grant, *, status, reason, operation, upstream_status=None
):
    """Name why the relay refused this attempt's request on its receipt, in Postgres.

    Additive: only the running attempt holding this grant is updated, and only Tin's own
    code, HTTP statuses and the operation name are stored. The first rejection wins: later
    refusals are consequences, not the cause. A lost connection the run came back from is
    dropped when its next request is admitted (codex_api_relay.RECOVERABLE).
    """
    if not is_rejection_reason(reason):
        reason = REJECTION_STATUS_REASONS.get(status, "rejected")
    facts = {
        "status": int(status),
        "reason": reason,
        "operation": operation if operation in {"responses", "responses/compact"} else "other",
        "at": datetime.now(UTC).isoformat(),
    }
    if type(upstream_status) is int:
        facts["upstream_status"] = upstream_status
    await pool.execute(
        """UPDATE effect_receipts
           SET result=result || jsonb_build_object('relay_rejection', $3::jsonb)
           WHERE operation=$4 AND status='started' AND result->>'run_id'=$1
             AND result->>'grant_sha256'=$2 AND result->>'outcome'='running'
             AND NOT result ? 'relay_rejection'""",
        str(run_id),
        token_hash(grant),
        json.dumps(facts),
        ATTEMPT,
    )


def attempt_failure(record):
    reason = STOP_MESSAGES.get(record.get("stop_reason"))
    if reason is None and record.get("failure_type") == "TimeoutError":
        reason = "Codex execution timed out."
    if reason is None:
        reason = {
            "cancelled": "Codex execution was interrupted.",
            "timed_out": "Codex execution timed out.",
            "failed": "Codex execution failed before a completed result was recovered.",
        }.get(record.get("outcome"), "Codex execution ended without a confirmed result.")
    if cause := FAILURE_CAUSES.get(record.get("failure_cause")):
        reason += f" {cause}"
    rejection = record.get("relay_rejection")
    if isinstance(rejection, dict) and is_rejection_reason(rejection.get("reason")):
        # Allowlisted code and HTTP status only, so the run's failure names its cause.
        reason += " " + REJECTION_MESSAGES.get(
            rejection["reason"],
            f"The model relay rejected a request ({rejection['reason']}, "
            f"HTTP {int(rejection.get('status') or 0)}).",
        )
    if is_agent_contract(record.get("contract")):
        # The same causes, named for the harness and provider that ran.
        reason = reason.replace("Codex", "The agent").replace("OpenAI", "Google")
    return CodexAttemptStopped(reason + " The paid attempt will not be repeated automatically.")


async def record_attempt_failure(conn, key, exc=None, *, stop_reason=None, cause=None):
    # A previously running attempt without a surviving controller is unconfirmed.
    outcome = (
        "unconfirmed"
        if exc is None
        else ("cancelled" if isinstance(exc, asyncio.CancelledError) else "failed")
    )
    facts = {"outcome": outcome, "finished_at": datetime.now(UTC).isoformat()}
    if exc is not None:
        # Keep the established attempt outcome/type contract for task turns too.
        # Exception bodies can contain provider payloads and are never stored here.
        facts["failure_type"] = type(exc).__name__
    if cause in FAILURE_CAUSES:
        facts["failure_cause"] = cause
    # A relay stop recorded first stays authoritative; only fill a missing reason.
    await conn.execute(
        """UPDATE effect_receipts
           SET result=(result - 'custody') || $2::jsonb || CASE
               WHEN $3::text IS NOT NULL AND NOT result ? 'stop_reason'
               THEN jsonb_build_object('stop_reason', $3::text) ELSE '{}'::jsonb END
           WHERE execution_key=$1 AND status='started' AND result->>'outcome'='running'""",
        key,
        json.dumps(facts),
        stop_reason,
    )


MODEL = "gpt-6.1-sol"
# Models earlier admissions pinned, newest first. A pinned contract is never reinterpreted: a
# run admitted before 2026-10-21 keeps gpt-6-sol and the card it pinned. Its contract matches
# today's in every other field, so contract checks compare it as if it named MODEL.
PINNED_MODELS = (MODEL, "gpt-6-sol")
# Execution bounds; enrolled API runs separately pin their billing terms.
CONTRACT = {
    "mode": MODE,
    "model": MODEL,
    "protocol": "tin-codex-api-v1",
    "max_requests": 8,
    "max_request_bytes": 262_144,
    "max_output_tokens": 4096,
    "max_observed_tokens": 100_000,
}
# A new contract, not a reinterpretation of admitted pilot runs/quotes.
PROCEDURE_CONTRACT_V2 = {
    **CONTRACT,
    "protocol": "tin-codex-api-v2",
    "max_requests": 64,
    "max_request_bytes": 1_048_576,
    "max_output_tokens": 8192,
    "max_observed_tokens": 2_000_000,
    "context_window": 128_000,
    "auto_compact_tokens": 96_000,
}
# Search may search, open, and find within one response. Keep old admitted
# contracts intact; v3 removes only the per-response built-in tool-call ceiling.
PROCEDURE_CONTRACT = {**PROCEDURE_CONTRACT_V2, "protocol": "tin-codex-api-v3"}
# Same protocol and token/spending limits, with room for the bounded diagram
# render/repair loop's inline images. Historical text-only grants stay unchanged.
DIAGRAM_CONTRACT = {
    **PROCEDURE_CONTRACT,
    "max_request_bytes": 8 * 1024 * 1024,
    "max_non_image_bytes": PROCEDURE_CONTRACT["max_request_bytes"],
}
# Ordinary, funded procedures use the model's per-response/context capacity.
# Session spend and the existing sandbox timeout bound the job, not lifetime tokens.
# Keep v1-v4 byte-for-byte intact for admitted runs: a pin is never reinterpreted.
SESSION_CONTRACT_V4 = {
    "mode": MODE,
    "model": MODEL,
    "protocol": "tin-codex-api-v4",
    "max_request_bytes": 8 * 1024 * 1024,
    "max_output_tokens": 128_000,
    "context_window": 1_050_000,
    "auto_compact_tokens": 922_000,
}
# v5 keeps v4's per-response output and request size but bounds the model's context:
# the controller declares a 256,000-token window and compacts from 200,000 tokens, so an
# ordinary request stays below the 272,000-token long-context price band.
SESSION_CONTRACT = {
    **SESSION_CONTRACT_V4,
    "protocol": "tin-codex-api-v5",
    "context_window": 256_000,
    "auto_compact_tokens": 200_000,
}
# The same v5 shape for Codex work that is not session-funded: included (Tin-funded)
# onboarding and its setup children, child budgets, Studio, diagrams/video, design and
# interactive tasks. Their funding is unchanged, so they keep request and lifetime-token
# runaway stops, set at four times the most seen on v3 (64 requests, 2.04M tokens).
# Diagrams need no separate image allowance: every v5 request may carry 8 MiB.
PROCEDURE_CONTRACT_V5 = {
    **SESSION_CONTRACT,
    "max_requests": 256,
    "max_observed_tokens": 8_000_000,
}
# A procedure whose research fans out to subagents (content.plan_research's competitor
# channels) may keep this many model requests in flight at once. Every request still reserves
# its own maximum before dispatch, so the run's ceiling, request and token stops hold; only the
# one-request-at-a-time rule is relaxed. The controller enables Codex subagents only under it.
PARALLEL_PROCEDURE_CONTRACT = {**PROCEDURE_CONTRACT_V5, "parallel_requests": 5}
PARALLEL_VALIDATORS = frozenset({"content-plan-portfolio.v1"})
DIAGRAM_VALIDATORS = frozenset(
    {
        "tin-diagram.reviewed.v1",
        "tin-diagram.branded.v1",
        "tin-diagram.branded.v2",
        "demo-video.v1",
    }
)
SESSION_CONTRACTS = (SESSION_CONTRACT_V4, SESSION_CONTRACT)
# Contracts whose relay lets one response search, open and find in pages.
MULTI_TOOL_CONTRACTS = (
    PROCEDURE_CONTRACT,
    DIAGRAM_CONTRACT,
    *SESSION_CONTRACTS,
    PROCEDURE_CONTRACT_V5,
    PARALLEL_PROCEDURE_CONTRACT,
)


def procedure_contract(validator=None):
    """The contract a new admission without session funding pins.

    Diagrams used to need DIAGRAM_CONTRACT's larger image allowance; v5 requests all
    carry 8 MiB. Already pinned v1-v4 contracts are never upgraded by this function. A
    procedure that fans out to subagents pins the parallel variant.
    """
    if validator in PARALLEL_VALIDATORS:
        return PARALLEL_PROCEDURE_CONTRACT
    return PROCEDURE_CONTRACT_V5


def parallel_requests(contract):
    """How many model requests a run's contract lets it keep in flight at once."""
    value = (contract or {}).get("parallel_requests", 1)
    return value if type(value) is int and 1 <= value <= 8 else 1


def current_form(value):
    """A pinned contract with an earlier pinned model, compared as if it named MODEL."""
    if isinstance(value, dict) and value.get("model") in PINNED_MODELS:
        return {**value, "model": MODEL}
    return value


def is_session_contract(value):
    return current_form(value) in SESSION_CONTRACTS or is_agent_session_contract(value)


def api_enabled(settings, project_id):
    return bool(getattr(settings, "billing_hosted_defaults_enabled", False)) or (
        project_id in getattr(settings, "codex_api_projects", ())
    )


def supports_api_definition(definition):
    return (
        definition.get("executor") == "codex.procedure"
        and definition.get("procedure", {}).get("sandbox", {}).get("profile", "default")
        in {"default", "isolated", "browser", "studio"}
    ) or (
        definition.get("key") == definition.get("executor")
        and definition.get("key") in {"content.design_md", "project.task"}
    )


def is_procedure_contract(value):
    return current_form(value) in (PROCEDURE_CONTRACT_V2, *MULTI_TOOL_CONTRACTS)


def is_multi_tool_contract(value):
    return current_form(value) in MULTI_TOOL_CONTRACTS


def is_api_contract(value):
    """Any pinned API contract: Codex's, or another harness's (agent_harness)."""
    return (
        current_form(value) == CONTRACT or is_procedure_contract(value) or is_agent_contract(value)
    )


def execution_profile(profile, contract):
    """Protect the controller without changing the workflow's workspace/result contract."""
    if is_agent_contract(contract):
        # Another harness runs as the worker in the isolated image; no browser/Studio images.
        if profile.profile not in {"default", "isolated"} or profile.egress != "fenced":
            raise ValueError("This procedure profile is not supported by its agent harness")
        return replace(profile, profile="isolated")
    if is_api_contract(contract):
        if profile.profile in {"browser", "studio"} and profile.egress == "open":
            return replace(profile, profile=f"{profile.profile}_api")
        if profile.profile not in {"default", "isolated"} or profile.egress != "fenced":
            raise ValueError("This procedure profile is not supported by the Codex API route")
        return replace(profile, profile="isolated")
    if contract != {"mode": "chatgpt_oauth"}:
        raise ValueError("Unknown pinned Codex authentication contract")
    raise ValueError("Pooled OAuth execution is retired; start a new protected API run")


def attempt_key(run_id, turn_number=None):
    if turn_number is not None:
        return f"{run_id}:task_turn:{turn_number}:codex-api-attempt"
    return f"{run_id}:procedure_artifact_persist:codex-api-attempt"


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


async def select_contract(*, db, conn, run, procedure, settings):
    from tin_lite.free_workflows import api_terms_for_included

    budget = await conn.fetchval("SELECT terms FROM billing_run_budgets WHERE run_id=$1", run.id)
    terms = (
        decode_record(budget)
        if budget is not None
        else (await api_terms_for_included(db, run.id, conn=conn) or {})
    )
    # Admission fixes the auth path too. An operator flag change cannot reprice
    # an already admitted OAuth run, or strand an already reserved API run.
    # Hosted defaults apply at admission, where new runs receive pinned terms.
    # An older unbudgeted/queued run must not change auth when that switch flips.
    enabled = (
        terms.get("codex_auth") == MODE
        if terms
        else run.project_id in getattr(settings, "codex_api_projects", ())
    )
    if procedure.sandbox.profile not in {"default", "isolated", "browser", "studio"} or not enabled:
        return {"mode": "chatgpt_oauth"}
    agent = getattr(procedure, "agent", None)
    if agent is None and settings.luna_api_key is None:
        raise ValueError("Codex API execution requires Tin's server-side OpenAI credential")
    if agent is not None and getattr(settings, "gemini_api_key", None) is None:
        raise ValueError("This procedure's agent requires Tin's server-side Gemini credential")
    # Never bypass a workspace that enrolled after an unbilled run was admitted.
    if (
        await conn.fetchval(
            """SELECT EXISTS(SELECT 1 FROM projects p JOIN billing_accounts b
           ON b.workspace_id=p.workspace_id WHERE p.id=$1 AND b.run_billing_enabled)""",
            run.project_id,
        )
        and terms.get("kind") != "codex_api"
    ):
        raise ValueError("Codex API execution requires its reserved credit budget")
    contract = terms.get("codex_contract") if terms else None
    if terms:
        # Missing on v1 credit quotes. Never upgrade those implicitly.
        contract = contract or CONTRACT
        if not is_api_contract(contract):
            raise ValueError("Unknown reserved Codex execution contract")
    elif agent is not None:
        from tin_lite.agent_harness import contract as agent_contract

        contract = agent_contract(agent, session=False)
    else:
        contract = procedure_contract(getattr(procedure, "output_validator", None))
    if (agent is not None) != is_agent_contract(contract):
        raise ValueError("The reserved execution contract does not match the procedure's agent")
    execution_profile(procedure.sandbox, contract)
    return dict(contract)


async def pinned_contract(db, run_id, *, conn, create_operation="procedure_sandbox_create"):
    receipt = await db.get_effect(f"{run_id}:{create_operation}", conn=conn)
    value = (receipt.result or {}).get("codex_auth") if receipt is not None else None
    if value is None:
        return {"mode": "chatgpt_oauth"}  # Old persisted histories keep their original path.
    if value == {"mode": "chatgpt_oauth"} or is_api_contract(value):
        return value
    raise ValueError("Unknown pinned Codex authentication contract")


async def run_api_attempt(
    *, db, conn, run, sandbox_id, run_input, call, turn_number=None, custody=None
):
    """A retry must recover a durable checkpoint before it can reach this function.

    The one exception is a procedure whose worker stopped while it ran: with ``custody``, the
    next attempt follows that same paid attempt to its result (``follow_plan``).
    """
    key = attempt_key(run.id, turn_number)
    async with db.effect_lock(key, ATTEMPT, conn=conn) as (locked, existing):
        follow = None
        if existing is not None:
            if turn_number is None:
                follow = follow_plan(existing, run=run, sandbox_id=sandbox_id, custody=custody)
            if follow is None:
                raise attempt_failure(existing.result or {})
        if follow is not None:
            record = dict(existing.result or {})
            contract = record["contract"]
            grant = None
        else:
            contract, grant, record = await _start_attempt(
                db,
                locked,
                key,
                run=run,
                sandbox_id=sandbox_id,
                run_input=run_input,
                turn_number=turn_number,
            )
        return await _run_attempt(
            db,
            locked,
            key,
            run=run,
            run_input=run_input,
            call=call,
            turn_number=turn_number,
            contract=contract,
            grant=grant,
            record=record,
            follow=follow,
            custody=custody,
        )


async def _start_attempt(db, locked, key, *, run, sandbox_id, run_input, turn_number):
    """Pin the attempt's contract and receipt it as running, before any paid work."""
    contract = await pinned_contract(
        db,
        run.id,
        conn=locked,
        create_operation=(
            "task_codex_auth"
            if turn_number is not None
            else "sandbox_create"
            if run.executor == "content.design_md"
            else "procedure_sandbox_create"
        ),
    )
    if not is_api_contract(contract) or not run_input.isolated:
        raise ValueError("Codex API requires its pinned isolated execution contract")
    grant = secrets.token_urlsafe(32)
    from tin_lite.agent_harness import GEMINI_AGENT_CARD
    from tin_lite.codex_api_pricing import RATE_CARD

    terms = decode_record(
        await locked.fetchval("SELECT terms FROM billing_run_budgets WHERE run_id=$1", run.id)
    )
    if not terms:
        from tin_lite.free_workflows import api_terms_for_included

        terms = await api_terms_for_included(db, run.id, conn=locked) or {}
    record = {
        "version": 1,
        "execution_kind": (
            "agent_gemini_api" if is_agent_contract(contract) else "codex_openai_api"
        ),
        "run_id": str(run.id),
        "project_id": str(run.project_id),
        "generation": run.generation,
        "fencing_token": run.fencing_token,
        "sandbox_id": sandbox_id,
        "thread_id": str(run.thread_id),
        "lease_owner": run.lease_owner,
        "definition_commit_sha": run.definition_commit_sha,
        "grant_sha256": token_hash(grant),
        "expires_at": (
            datetime.now(UTC) + timedelta(seconds=run_input.timeout_seconds + 60)
        ).isoformat(),
        "contract": contract,
        "pricing": terms.get(
            "pricing", GEMINI_AGENT_CARD if is_agent_contract(contract) else RATE_CARD
        ),
        "outcome": "running",
        "attempted_at": datetime.now(UTC).isoformat(),
    }
    if turn_number is not None:
        if run.executor != "project.task" or turn_number != run.task_turn_number + 1:
            raise ValueError("Codex API task attempt must match the next active turn")
        record["turn_number"] = turn_number
    await db.start_effect(locked, execution_key=key, operation=ATTEMPT)
    await db.save_effect_progress(locked, execution_key=key, result=record)
    return contract, grant, record


async def _run_attempt(
    db,
    locked,
    key,
    *,
    run,
    run_input,
    call,
    turn_number,
    contract,
    grant,
    record,
    follow,
    custody,
):
    from tin_lite.e2b_runtime import ProcedureDetached

    controller_stop = {}

    async def controller_usage(value):
        # The isolated stream is still checked by E2BRuntime. API response receipts,
        # not this overlapping thread total, are the supplier usage authority. Its
        # limit flag only explains why the controller interrupted the turn.
        if value.get("limit_reached") is True:
            controller_stop["reason"] = "token_limit"

    def controller_cause(code):
        controller_stop["cause"] = code

    async def failed(exc):
        # Revoke admission before salvage/cleanup. Merge in SQL so a relay's
        # independently recorded budget stop cannot be overwritten here.
        await record_attempt_failure(
            locked,
            key,
            exc,
            stop_reason=controller_stop.get("reason"),
            cause=controller_stop.get("cause"),
        )

    if is_agent_contract(contract) and getattr(run_input, "api_url", None):
        # The run's model requests go to its harness's provider route on the same relay.
        from tin_lite.agent_harness import relay_url

        public = run_input.api_url.split("/internal/", 1)[0]
        run_input = replace(run_input, api_url=relay_url(public, run.id, contract))
    custody_inputs = {}
    if custody is not None and turn_number is None and hasattr(run_input, "follow"):
        custody_inputs["detach_when"] = custody.detach_when
        if follow is not None:
            custody_inputs["follow"] = follow
        else:

            async def started(facts):
                # Sealed before the procedure can be let go of, so a later worker can
                # follow it; a failure here stops the attempt like any other.
                await record_custody(
                    locked,
                    key,
                    {
                        "sealed": custody.seal(str(run.id), tuple(facts["secrets"])),
                        "pid": facts.get("pid"),
                        "proxy_grant": facts.get("proxy_grant"),
                    },
                )

            custody_inputs["started_sink"] = started
    try:
        result = await call(
            replace(
                run_input,
                api_grant=grant,
                api_contract=contract,
                usage_sink=controller_usage,
                **({"cause_sink": controller_cause} if hasattr(run_input, "cause_sink") else {}),
                **(
                    {"failure_sink": failed}
                    if turn_number is None and hasattr(run_input, "failure_sink")
                    else {}
                ),
                **custody_inputs,
            )
        )
    except ProcedureDetached as exc:
        # Not a failure: the procedure runs on and the next worker follows it.
        try:
            await asyncio.wait_for(record_detached(locked, key, exc.lines_seen), timeout=5)
        except Exception:  # noqa: BLE001, S110 — the follower then replays narration only
            pass
        raise
    except BaseException as exc:
        try:
            await asyncio.wait_for(failed(exc), timeout=5)
        except BaseException:  # noqa: S110 — retain original error; never log raw transport
            pass
        raise
    else:
        latest = await db.get_effect(key, conn=locked)
        record = latest.result or record
        record.pop("custody", None)
        record.update(outcome="checkpoint_returned", finished_at=datetime.now(UTC).isoformat())
        if turn_number is not None:
            # A completed turn can replay its sanitized result/projection without
            # buying another response or needing its already-deleted sandbox.
            result = replace(
                result,
                delivered_entry_ids=tuple(
                    sorted(set(result.delivered_entry_ids) | set(run_input.context_delivery_ids))
                ),
            )
            record["task_result"] = asdict(result)
        elif run.executor == "codex.procedure":
            # Immutable recovery does not depend on the discovery branch remaining visible.
            record["procedure_revision"] = result.ephemeral_commit_sha
        await db.complete_effect(locked, execution_key=key, result=record)
        return result


def decode_record(value):
    return json.loads(value) if isinstance(value, str) else dict(value or {})
