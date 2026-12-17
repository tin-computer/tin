"""A deploy stops Tin's worker while procedures run (prod 2026-12-03 to 12-08: intel judges were
killed mid-run by five deploys). The procedure runs on in its sandbox: the stopping worker lets
go of it, and the next attempt of the same activity follows that same paid attempt to its
result, redacting with the secrets the sandbox holds."""

from __future__ import annotations

import asyncio
import base64
import json
import secrets
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from e2b import NotFoundException, TimeoutException
from pydantic import SecretStr
from temporalio.activity import ActivityCancellationDetails
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment
from test_codex_recovery import pin_api, procedure_input
from test_procedure_publication import activity_fixture
from test_procedure_publication import publication_db as publication_db
from test_rollouts import base_values

from tin_lite import e2b_runtime
from tin_lite.codex_api import (
    ATTEMPT,
    AttemptCustody,
    CodexAttemptStopped,
    attempt_key,
    custody_cipher,
    follow_plan,
    run_api_attempt,
)
from tin_lite.e2b_runtime import (
    PROCEDURE_COMMAND,
    PROCEDURE_EXIT_PATH,
    PROCEDURE_STDOUT_PATH,
    E2BRuntime,
    ProcedureDetached,
    ProcedureFollow,
    SandboxProcedureInput,
    SandboxProcedureResult,
)
from tin_lite.proxy_grants import grant_digest, proxy_grant, revoke_proxy_grant

KEY = base64.urlsafe_b64encode(b"k" * 32).decode()
SECRET = "synthetic-run-secret-" + "x" * 30


def progress(text):
    return "TIN_CODEX_PROGRESS=" + json.dumps({"text": text})


def final_lines(summary="done"):
    payload = base64.b64encode(json.dumps({"summary": summary, "message": "ok"}).encode())
    return [
        progress("one"),
        progress("two"),
        f"TIN_PROCEDURE_COMMIT_SHA={'c' * 40}",
        f"TIN_PROCEDURE_RESULT={payload.decode()}",
    ]


class LiveSandbox:
    """A sandbox whose procedure runs until told to finish, whoever is watching it."""

    def __init__(self, summary="done"):
        self.lines = final_lines(summary)
        self.files_on_disk: dict[str, str] = {}
        self.started = 0
        self.finished = False
        self.handle = None
        self.commands = SimpleNamespace(run=self.run, list=self.list)
        self.files = SimpleNamespace(
            write=self.write,
            read=self.read,
            get_info=self.get_info,
            list=AsyncMock(return_value=[]),
        )
        self.kill = AsyncMock()

    async def write(self, path, data):
        self.files_on_disk[path] = data

    async def get_info(self, path):
        if path not in self.files_on_disk:
            raise NotFoundException("missing")
        return SimpleNamespace(path=path)

    async def read(self, path):
        if path == PROCEDURE_STDOUT_PATH and self.finished:
            self.files_on_disk[PROCEDURE_STDOUT_PATH] = "\n".join(self.lines) + "\n"
            self.files_on_disk[PROCEDURE_EXIT_PATH] = "0\n"
        if path not in self.files_on_disk:
            raise NotFoundException("missing")
        return self.files_on_disk[path]

    async def list(self):
        return [] if self.finished else [SimpleNamespace(pid=7)]

    async def run(self, cmd, **kwargs):
        if cmd.endswith("isolated-procedure check"):
            return SimpleNamespace(stdout="TIN_ISOLATION_READY_V1")
        if cmd.endswith("codex_api_config.py --check"):
            return SimpleNamespace(stdout="TIN_CODEX_API_READY_V1")
        assert cmd == PROCEDURE_COMMAND and kwargs["background"]
        self.started += 1
        # The first line reaches Tin; the procedure is still working.
        self.files_on_disk[PROCEDURE_STDOUT_PATH] = self.lines[0] + "\n"
        await kwargs["on_stdout"](self.lines[0] + "\n")
        forever = asyncio.Event()
        self.handle = SimpleNamespace(pid=7, wait=forever.wait, disconnect=AsyncMock())
        return self.handle


@pytest.fixture
def quick(monkeypatch):
    async def no_sleep(seconds):
        return None

    monkeypatch.setattr(e2b_runtime, "_pause", no_sleep)


def runtime_for(monkeypatch, sandbox, grant_dir=None):
    monkeypatch.setattr(
        "tin_lite.e2b_runtime.AsyncSandbox.connect", AsyncMock(return_value=sandbox)
    )
    return E2BRuntime(
        api_key="synthetic",
        template="default",
        timeout_seconds=900,
        egress_allow_hosts=("proxy.test",),
        proxy_grant_dir=grant_dir,
    )


def runtime_input(shown, **kwargs):
    async def sink(text):
        shown.append(text)

    return SandboxProcedureInput(
        **base_values(),
        context={"prompt": "x", "inputs": {}},
        output_path="report.md",
        output_max_bytes=1000,
        isolated=True,
        usage_sink=AsyncMock(),
        progress_sink=sink,
        failure_sink=AsyncMock(),
        rollout_sink=AsyncMock(),
        api_url="https://tin.test/relay",
        **kwargs,
    )


async def test_a_stopping_worker_lets_go_of_a_running_procedure(monkeypatch, quick, tmp_path):
    sandbox = LiveSandbox()
    runtime = runtime_for(monkeypatch, sandbox, tmp_path)
    stopping = asyncio.Event()
    told = []

    async def started(facts):
        told.append(facts)
        stopping.set()  # The deploy begins while the procedure works.

    run_input = replace(
        runtime_input([], api_grant="synthetic-relay-grant"),
        proxy_url="https://proxy.test:8888",
        detach_when=stopping.wait,
        started_sink=started,
    )
    with pytest.raises(ProcedureDetached) as detached:
        await runtime.run_procedure_and_kill(sandbox_id="sandbox", run_input=run_input)
    assert detached.value.lines_seen == 1
    # Nothing is killed, failed or captured; the stream is only disconnected.
    sandbox.kill.assert_not_awaited()
    run_input.failure_sink.assert_not_awaited()
    run_input.rollout_sink.assert_not_awaited()
    sandbox.handle.disconnect.assert_awaited_once()
    # The proxy grant stays for the procedure, and the worker was told its name and secrets.
    (fact,) = told
    assert fact["pid"] == 7 and fact["proxy_grant"]
    assert [path.name for path in tmp_path.iterdir()] == [fact["proxy_grant"]]
    assert "synthetic-relay-grant" in fact["secrets"]


async def test_the_next_worker_follows_it_to_its_result(monkeypatch, quick, tmp_path):
    sandbox = LiveSandbox(summary=f"done with {SECRET}")
    sandbox.files_on_disk[PROCEDURE_STDOUT_PATH] = sandbox.lines[0] + "\n"
    sandbox.finished = True
    grant = "a" * 64
    (tmp_path / grant).write_text("{}")
    runtime = runtime_for(monkeypatch, sandbox, tmp_path)
    shown = []
    run_input = runtime_input(
        shown,
        follow=ProcedureFollow(
            pid=7,
            lines_seen=1,
            secrets=(SECRET,),
            deadline=time.time() + 600,
            proxy_grant=grant,
        ),
    )
    result = await runtime.run_procedure_and_kill(sandbox_id="sandbox", run_input=run_input)
    # Never started again; the line the first worker had is not shown twice.
    assert sandbox.started == 0 and shown == ["two"]
    # Redacted with the secrets the sandbox holds, then cleaned up as usual.
    assert SECRET not in result.summary and "[redacted]" in result.summary
    sandbox.kill.assert_awaited_once()
    run_input.rollout_sink.assert_awaited_once()
    assert not list(tmp_path.iterdir())


async def test_a_procedure_whose_time_ran_out_during_the_restart_fails_plainly(monkeypatch, quick):
    sandbox = LiveSandbox()
    runtime = runtime_for(monkeypatch, sandbox)
    run_input = runtime_input(
        [],
        follow=ProcedureFollow(pid=7, lines_seen=0, secrets=(), deadline=time.time() - 1),
    )
    with pytest.raises(TimeoutException):
        await runtime.run_procedure_and_kill(sandbox_id="sandbox", run_input=run_input)
    run_input.failure_sink.assert_awaited_once()
    sandbox.kill.assert_awaited_once()


def test_a_let_go_procedure_keeps_its_proxy_grant_and_nothing_else_does(tmp_path):
    with pytest.raises(ProcedureDetached):
        with proxy_grant(
            directory=tmp_path,
            proxy_url="https://proxy.test:8888",
            execution_key="run:persist",
            sandbox_id="sandbox",
            ttl_seconds=60,
        ) as url:
            raise ProcedureDetached(0)
    (kept,) = tmp_path.iterdir()
    assert kept.name == grant_digest(url)
    revoke_proxy_grant(tmp_path, kept.name)
    assert not list(tmp_path.iterdir())
    with pytest.raises(RuntimeError):
        with proxy_grant(
            directory=tmp_path,
            proxy_url="https://proxy.test:8888",
            execution_key="run:persist",
            sandbox_id="sandbox",
            ttl_seconds=60,
        ):
            raise RuntimeError("an ordinary failure")
    assert not list(tmp_path.iterdir())
    with pytest.raises(ValueError):
        revoke_proxy_grant(tmp_path, "../escape")
    assert grant_digest("https://proxy.test:8888") is None


def test_sealed_secrets_open_only_for_their_run():
    seal, unseal = custody_cipher(KEY)
    sealed = seal("run-a", (SECRET,))
    assert SECRET not in sealed
    assert unseal("run-a", sealed) == (SECRET,)
    with pytest.raises(Exception):  # noqa: B017, PT011 — any refusal is right here
        unseal("run-b", sealed)


def custody(**kwargs):
    seal, unseal = custody_cipher(KEY)
    return AttemptCustody(
        seal=seal, unseal=unseal, detach_when=kwargs.get("detach_when", asyncio.Event().wait)
    )


async def detach_once(db, run, held_secrets=(SECRET,)):
    """The first worker starts the paid procedure and lets go of it when it stops."""

    async def call(api_input):
        assert api_input.api_grant and api_input.follow is None
        await api_input.started_sink({"pid": 7, "secrets": held_secrets, "proxy_grant": "b" * 64})
        raise ProcedureDetached(3)

    paid = AsyncMock(side_effect=call)
    async with db.pool.acquire() as conn:
        with pytest.raises(ProcedureDetached):
            await run_api_attempt(
                db=db,
                conn=conn,
                run=run,
                sandbox_id=run.sandbox_id,
                run_input=procedure_input(),
                call=paid,
                custody=custody(),
            )
    return paid


async def test_the_same_paid_attempt_is_followed_once_and_then_completes(publication_db):
    db = publication_db
    _, _, run, checkpoint = await activity_fixture(db)
    await pin_api(db, run)
    await detach_once(db, run)
    held = await db.get_effect(attempt_key(run.id))
    record = held.result
    assert held.status == "started" and record["outcome"] == "running"
    assert record["lines_seen"] == 3 and record["custody"]["pid"] == 7
    assert SECRET not in json.dumps(record)
    granted = record["grant_sha256"]

    seen = []

    async def follow(api_input):
        seen.append(api_input.follow)
        assert api_input.api_grant is None and api_input.started_sink is None
        return SandboxProcedureResult(
            ephemeral_commit_sha=checkpoint.ephemeral_commit_sha, summary="Ready", message="Ready"
        )

    async with db.pool.acquire() as conn:
        await run_api_attempt(
            db=db,
            conn=conn,
            run=run,
            sandbox_id=run.sandbox_id,
            run_input=procedure_input(),
            call=AsyncMock(side_effect=follow),
            custody=custody(),
        )
    (plan,) = seen
    assert plan.secrets == (SECRET,) and plan.lines_seen == 3 and plan.pid == 7
    assert plan.proxy_grant == "b" * 64
    done = await db.get_effect(attempt_key(run.id))
    assert done.status == "completed" and done.result["outcome"] == "checkpoint_returned"
    # One paid attempt: the grant never changed, and the sealed secrets are gone.
    assert done.result["grant_sha256"] == granted and "custody" not in done.result


async def test_without_custody_a_let_go_attempt_is_still_never_bought_again(publication_db):
    db = publication_db
    _, _, run, _ = await activity_fixture(db)
    await pin_api(db, run)
    await detach_once(db, run)
    again = AsyncMock()
    async with db.pool.acquire() as conn:
        with pytest.raises(CodexAttemptStopped):
            await run_api_attempt(
                db=db,
                conn=conn,
                run=run,
                sandbox_id=run.sandbox_id,
                run_input=procedure_input(),
                call=again,
            )
    again.assert_not_awaited()


async def test_a_failed_attempt_drops_its_sealed_secrets_and_is_not_followed(publication_db):
    db = publication_db
    _, _, run, _ = await activity_fixture(db)
    await pin_api(db, run)

    async def call(api_input):
        await api_input.started_sink({"pid": 7, "secrets": (SECRET,), "proxy_grant": None})
        await api_input.failure_sink(RuntimeError("the procedure failed"))
        raise RuntimeError("the procedure failed")

    async with db.pool.acquire() as conn:
        with pytest.raises(RuntimeError):
            await run_api_attempt(
                db=db,
                conn=conn,
                run=run,
                sandbox_id=run.sandbox_id,
                run_input=procedure_input(),
                call=AsyncMock(side_effect=call),
                custody=custody(),
            )
    failed = await db.get_effect(attempt_key(run.id))
    assert failed.result["outcome"] == "failed" and "custody" not in failed.result
    assert follow_plan(failed, run=run, sandbox_id=run.sandbox_id, custody=custody()) is None


def held_attempt(run, **changes):
    seal, _ = custody_cipher(KEY)
    record = {
        "outcome": "running",
        "generation": run.generation,
        "fencing_token": run.fencing_token,
        "lease_owner": run.lease_owner,
        "definition_commit_sha": run.definition_commit_sha,
        "sandbox_id": run.sandbox_id,
        "expires_at": "2999-01-01T00:00:00+00:00",
        "custody": {"sealed": seal(str(run.id), (SECRET,)), "pid": 7, "proxy_grant": None},
    }
    record.update(changes)
    return SimpleNamespace(operation=ATTEMPT, status="started", result=record)


async def test_only_this_runs_live_unexpired_attempt_is_followed(publication_db):
    _, _, run, _ = await activity_fixture(publication_db)
    held = custody()
    assert follow_plan(held_attempt(run), run=run, sandbox_id=run.sandbox_id, custody=held)
    for changes in (
        {"generation": run.generation + 1},
        {"fencing_token": run.fencing_token + 1},
        {"sandbox_id": "another"},
        {"expires_at": "2000-01-01T00:00:00+00:00"},
        {"outcome": "cancelled"},
        {"turn_number": 2},
        {"custody": None},
        {"custody": {"sealed": "not sealed"}},
    ):
        attempt = held_attempt(run, **changes)
        assert follow_plan(attempt, run=run, sandbox_id=run.sandbox_id, custody=held) is None
    assert follow_plan(held_attempt(run), run=run, sandbox_id=run.sandbox_id, custody=None) is None


async def persist_in_activity(activities, run, *, stopping=False):
    env = ActivityEnvironment()
    if stopping:
        env.worker_shutdown()
    return await env.run(activities.persist_codex_procedure_artifact, str(run.id))


async def followable_fixture(db, *, running=True):
    activities, storage, run, _ = await activity_fixture(db)
    activities._settings = SimpleNamespace(integration_credential_key=SecretStr(KEY))
    await pin_api(db, run)
    await db.pool.execute(
        "DELETE FROM effect_receipts WHERE execution_key=$1", f"{run.id}:procedure_artifact_persist"
    )
    storage.branch_revision = None
    async with db.pool.acquire() as conn:
        await db.start_effect(conn, execution_key=attempt_key(run.id), operation=ATTEMPT)
        await db.save_effect_progress(
            conn, execution_key=attempt_key(run.id), result=held_attempt(run).result
        )
    activities._sandboxes.is_running = AsyncMock(return_value=running)
    return activities, run


class ReachedPreparation(Exception):
    pass


async def test_the_activity_prepares_again_to_follow_a_live_attempt(publication_db):
    activities, run = await followable_fixture(publication_db)
    # Past the refusal: the retried activity looks for the same sandbox to follow.
    activities._sandboxes.create = AsyncMock(side_effect=ReachedPreparation)
    with pytest.raises(ReachedPreparation):
        await persist_in_activity(activities, run)
    activities._sandboxes.create.assert_awaited_once()
    # It asks for the run's own sandbox, whatever template a deploy has moved to since.
    assert activities._sandboxes.create.await_args.kwargs["following"] is True
    events = await publication_db.pool.fetch(
        "SELECT event_type FROM activity_events WHERE run_id=$1", run.id
    )
    assert "procedure_followed_after_restart" in {row["event_type"] for row in events}


async def test_the_activity_refuses_an_attempt_whose_sandbox_is_gone(publication_db):
    activities, run = await followable_fixture(publication_db, running=False)
    activities._sandboxes.create = AsyncMock(side_effect=AssertionError("never allocated"))
    with pytest.raises(ApplicationError) as refused:
        await persist_in_activity(activities, run)
    assert refused.value.non_retryable
    attempt = await publication_db.get_effect(attempt_key(run.id))
    assert attempt.result["outcome"] == "unconfirmed" and "custody" not in attempt.result


async def test_a_let_go_procedure_is_a_retryable_restart_not_a_failure(publication_db):
    activities, run = await followable_fixture(publication_db)
    activities._sandboxes.create = AsyncMock(side_effect=ProcedureDetached(5))
    with pytest.raises(ApplicationError) as restarting:
        await persist_in_activity(activities, run)
    assert restarting.value.type == "ProcedureDetached"
    assert not restarting.value.non_retryable
    # Nothing was killed and the persist receipt was not failed.
    assert activities._sandboxes.calls == 0
    persist = await publication_db.get_effect(f"{run.id}:procedure_artifact_persist")
    assert persist.status == "started"


def test_secrets_module_makes_grants_the_follow_plan_accepts():
    # The digests a follower revokes are the proxy helper's file names: 64 hex characters.
    token = secrets.token_urlsafe(32)
    digest = grant_digest(f"https://tin-run:{token}@proxy.test:8888")
    assert digest is not None and len(digest) == 64


async def cancel_follower(activities, run, details):
    """Cancel a follower while it prepares, as on staging 2026-12-09 while the new worker
    rebuilt the procedure's inputs."""
    env = ActivityEnvironment()
    started = asyncio.Event()

    async def hangs(**_):
        started.set()
        await asyncio.Event().wait()

    activities._sandboxes.create = hangs
    attempt = asyncio.ensure_future(
        env.run(activities.persist_codex_procedure_artifact, str(run.id))
    )
    await asyncio.wait_for(started.wait(), 5)
    env.cancel(details)
    return attempt


async def test_a_follower_temporal_gives_up_on_lets_the_procedure_run_on(publication_db):
    activities, run = await followable_fixture(publication_db)
    attempt = await cancel_follower(activities, run, ActivityCancellationDetails(timed_out=True))
    with pytest.raises(ApplicationError) as restarting:
        await attempt
    assert restarting.value.type == "ProcedureDetached"
    assert activities._sandboxes.calls == 0
    persist = await publication_db.get_effect(f"{run.id}:procedure_artifact_persist")
    assert persist.status == "started"


async def test_a_follower_someone_stopped_still_ends_the_procedure(publication_db):
    activities, run = await followable_fixture(publication_db)
    attempt = await cancel_follower(
        activities, run, ActivityCancellationDetails(cancel_requested=True)
    )
    with pytest.raises(asyncio.CancelledError):
        await attempt
    persist = await publication_db.get_effect(f"{run.id}:procedure_artifact_persist")
    assert persist.status == "failed"
