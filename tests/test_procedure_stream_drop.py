"""E2B's stream to a live sandbox drops now and then while the procedure inside runs on (prod
2026-11-30, 2026-12-03 and 2026-12-09). Tin follows the process through its stdout and exit
files instead of killing a healthy sandbox, whatever error the SDK raised for the drop, and
retries setup steps E2B could not deliver for a moment."""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pyqwest
import pytest
from connectrpc.code import Code
from connectrpc.errors import ConnectError
from e2b import (
    CommandExitException,
    NotFoundException,
    SandboxException,
    SandboxNotFoundException,
    TimeoutException,
)
from test_codex_isolation import base_values

from tin_lite import e2b_runtime
from tin_lite.e2b_runtime import (
    PROCEDURE_COMMAND,
    PROCEDURE_EXIT_PATH,
    PROCEDURE_STDOUT_PATH,
    E2BRuntime,
    SandboxProcedureInput,
    is_transient,
)

PAYLOAD = base64.b64encode(json.dumps({"summary": "done", "message": "ok"}).encode()).decode()


def progress(text):
    return "TIN_CODEX_PROGRESS=" + json.dumps({"text": text})


FINAL = [progress("one"), progress("two"), f"TIN_PROCEDURE_COMMIT_SHA={'c' * 40}"]
FINAL.append(f"TIN_PROCEDURE_RESULT={PAYLOAD}")


def stream_reset():
    """What E2B 2.46 raised on prod 2026-12-09 when a load balancer reset the connection
    under a healthy sandbox's stream: pyqwest's ReadError wrapped in connectrpc's ConnectError,
    neither an httpx nor a builtin connection error."""
    try:
        raise pyqwest.ReadError("Error reading content: request or response body error")
    except pyqwest.ReadError as cause:
        try:
            raise ConnectError(Code.UNAVAILABLE, str(cause)) from cause
        except ConnectError as error:
            return error


class Sandbox:
    """A sandbox whose procedure keeps running after its stream to Tin drops."""

    def __init__(
        self,
        *,
        exit_code="0",
        vanish=False,
        flaky=0,
        start_fails=False,
        drop=None,
        read_failures=(),
        first_line=None,
    ):
        self.files_on_disk: dict[str, str] = {}
        # What the stream raises when it ends; reads that fail while Tin follows, in order.
        self.drop = drop or (
            lambda: TimeoutException("the connection ended before the stream completed")
        )
        self.read_failures = list(read_failures)
        self.first_line = first_line or FINAL[0]
        self.exit_code = exit_code
        self.vanish = vanish
        self.flaky = flaky
        self.start_fails = start_fails
        self.started = 0
        self.polls = 0
        self.commands = SimpleNamespace(run=self.run, list=self.list)
        self.files = SimpleNamespace(write=self.write, read=self.read, get_info=self.get_info)
        self.kill = AsyncMock()

    async def write(self, path, data):
        self.files_on_disk[path] = data

    async def get_info(self, path):
        if path not in self.files_on_disk:
            raise NotFoundException("missing")
        return SimpleNamespace(path=path)

    async def read(self, path):
        if self.read_failures:
            raise self.read_failures.pop(0)()
        if path == PROCEDURE_STDOUT_PATH:
            # The process finishes while Tin follows it.
            self.polls += 1
            if self.polls >= 2:
                self.files_on_disk[PROCEDURE_STDOUT_PATH] = "\n".join(FINAL) + "\n"
                if not self.vanish:
                    self.files_on_disk[PROCEDURE_EXIT_PATH] = self.exit_code + "\n"
        if path not in self.files_on_disk:
            raise NotFoundException("missing")
        return self.files_on_disk[path]

    async def list(self):
        return [] if self.vanish and self.polls >= 2 else [SimpleNamespace(pid=7)]

    async def run(self, cmd, **kwargs):
        if cmd.endswith("isolated-procedure check"):
            if self.flaky:
                self.flaky -= 1
                if self.flaky % 2:
                    raise stream_reset()
                raise TimeoutException("upstream connect error or disconnect/reset before headers")
            return SimpleNamespace(stdout="TIN_ISOLATION_READY_V1")
        if cmd.endswith("codex_api_config.py --check"):
            return SimpleNamespace(stdout="TIN_CODEX_API_READY_V1")
        assert cmd == PROCEDURE_COMMAND and kwargs["background"]
        self.started += 1
        # The first line and half of the second reach Tin before the stream ends.
        self.files_on_disk[PROCEDURE_STDOUT_PATH] = self.first_line + "\n" + FINAL[1][:10]
        if self.start_fails:
            raise TimeoutException("the connection ended before the stream completed")
        refused = None
        try:
            # E2B calls on_stdout from its own task and wait() re-raises what it raised.
            await kwargs["on_stdout"](self.first_line + "\n" + FINAL[1][:10])
        except Exception as exc:  # noqa: BLE001
            refused = exc

        async def dropped():
            raise refused or self.drop()

        return SimpleNamespace(pid=7, wait=dropped)


@pytest.fixture
def quick(monkeypatch):
    sleeps = []

    async def no_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(e2b_runtime, "_pause", no_sleep)
    return sleeps


async def run(monkeypatch, sandbox):
    monkeypatch.setattr(
        "tin_lite.e2b_runtime.AsyncSandbox.connect", AsyncMock(return_value=sandbox)
    )
    runtime = E2BRuntime(
        api_key="synthetic",
        template="default",
        timeout_seconds=900,
        egress_allow_hosts=("proxy.test",),
    )
    shown = []

    async def sink(text):
        shown.append(text)

    run_input = SandboxProcedureInput(
        **base_values(),
        context={"prompt": "x", "inputs": {}},
        output_path="report.md",
        output_max_bytes=1000,
        isolated=True,
        usage_sink=AsyncMock(),
        progress_sink=sink,
        api_url="https://tin.test/relay",
        api_grant="synthetic-relay-grant",
    )
    result = await runtime.run_procedure_and_kill(sandbox_id="sandbox", run_input=run_input)
    return result, shown


async def test_a_dropped_stream_is_followed_to_the_procedures_result(monkeypatch, quick):
    sandbox = Sandbox()
    result, shown = await run(monkeypatch, sandbox)
    assert result.summary == "done" and sandbox.started == 1
    # The line Tin had is not shown twice, the half line is read whole, nothing is lost.
    assert shown == ["one", "two"]


async def test_a_followed_procedure_that_fails_keeps_its_exit_code(monkeypatch, quick):
    with pytest.raises(CommandExitException) as failed:
        await run(monkeypatch, Sandbox(exit_code="3"))
    assert failed.value.exit_code == 3


async def test_a_process_that_vanished_without_an_exit_status_fails_plainly(monkeypatch, quick):
    with pytest.raises(RuntimeError, match="ended without an exit status"):
        await run(monkeypatch, Sandbox(vanish=True))


async def test_a_setup_step_e2b_could_not_deliver_is_retried(monkeypatch, quick):
    sandbox = Sandbox(flaky=2)
    result, _ = await run(monkeypatch, sandbox)
    assert result.summary == "done" and quick[:2] == [2.0, 4.0]


async def test_a_start_e2b_cut_off_is_followed_and_never_started_twice(monkeypatch, quick):
    sandbox = Sandbox(start_fails=True)
    result, shown = await run(monkeypatch, sandbox)
    assert result.summary == "done" and sandbox.started == 1
    assert shown == ["one", "two"]


async def test_the_prod_stream_reset_is_followed_not_killed(monkeypatch, quick):
    sandbox = Sandbox(drop=stream_reset)
    result, shown = await run(monkeypatch, sandbox)
    assert result.summary == "done" and sandbox.started == 1
    assert shown == ["one", "two"]


async def test_a_stream_ended_by_an_error_tin_has_never_seen_is_still_followed(monkeypatch, quick):
    class NewSdkError(Exception):
        pass

    for drop in (
        lambda: Exception("Command ended without an end event"),
        lambda: NewSdkError("stream closed"),
        lambda: SandboxException("unknown: stream reset"),
    ):
        sandbox = Sandbox(drop=drop)
        result, shown = await run(monkeypatch, sandbox)
        assert result.summary == "done" and shown == ["one", "two"]


async def test_a_line_tin_refused_ends_the_run_and_is_never_followed(monkeypatch, quick):
    bad = "TIN_CODEX_USAGE=" + json.dumps({"source": "agent"})
    sandbox = Sandbox(drop=stream_reset, first_line=bad)
    with pytest.raises(RuntimeError, match="invalid isolated controller observation"):
        await run(monkeypatch, sandbox)
    assert sandbox.polls == 0


async def test_reads_that_fail_while_following_are_retried(monkeypatch, quick):
    sandbox = Sandbox(
        drop=stream_reset,
        read_failures=[stream_reset, lambda: SandboxException("502: Bad Gateway"), stream_reset],
    )
    result, shown = await run(monkeypatch, sandbox)
    assert result.summary == "done" and shown == ["one", "two"]


async def test_a_follow_that_never_reads_stops_after_its_window(monkeypatch, quick):
    monkeypatch.setattr(e2b_runtime, "FOLLOW_UNREACHABLE_SECONDS", 0)
    sandbox = Sandbox(drop=stream_reset, read_failures=[lambda: ValueError("bad key")])
    with pytest.raises(ValueError, match="bad key"):
        await run(monkeypatch, sandbox)


async def test_a_sandbox_gone_while_following_fails_plainly(monkeypatch, quick):
    sandbox = Sandbox(drop=stream_reset, read_failures=[lambda: SandboxNotFoundException("gone")])
    with pytest.raises(RuntimeError, match="sandbox ended while Tin followed it"):
        await run(monkeypatch, sandbox)


def test_transient_errors_are_told_apart_through_the_cause_chain():
    assert is_transient(stream_reset())
    assert is_transient(TimeoutException("upstream connect error"))
    assert is_transient(SandboxException("503: Service Unavailable"))
    assert is_transient(ConnectError(Code.DEADLINE_EXCEEDED, "late"))
    wrapped = RuntimeError("step failed")
    wrapped.__cause__ = stream_reset()
    assert is_transient(wrapped)
    assert not is_transient(NotFoundException("missing"))
    assert not is_transient(ConnectError(Code.PERMISSION_DENIED, "no"))
    assert not is_transient(SandboxException("400: bad request"))
    assert not is_transient(ValueError("bad key"))
