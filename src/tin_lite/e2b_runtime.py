from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import shlex
import socket
import ssl
import time
from collections.abc import Awaitable, Callable
from contextlib import ExitStack, asynccontextmanager, suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
from e2b import (
    AsyncCommandHandle,
    AsyncSandbox,
    CommandExitException,
    CommandResult,
    FileType,
    NotFoundException,
    SandboxException,
    SandboxNotFoundException,
    SandboxQuery,
    TimeoutException,
)

from tin_lite.agent_harness import agent_ready_line, is_agent_contract
from tin_lite.procedures import RUN_ID_ENV, SandboxProfile, procedure_state_dir
from tin_lite.proxy_grants import grant_digest, proxy_grant, revoke_proxy_grant
from tin_lite.rollouts import (
    RolloutCapture,
    RolloutFile,
    parse_rollout_filename,
    redact_rollout,
    redact_text,
    sandbox_secrets,
)
from tin_lite.usage_capture import observe_sandbox

logger = logging.getLogger(__name__)

CONTEXT_PATH = "/home/user/.tin-lite/procedure-context.json"
# The procedure's stdout, also kept in a file, and its exit status once it ends. E2B's stream to
# a live sandbox drops now and then while the process inside runs on (prod 2026-11-30 and
# 2026-12-03: envd logged the client's context cancelled, the sandbox was idle and healthy, and
# Tin killed it). Tin then follows the process through these files instead.
PROCEDURE_STDOUT_PATH = "/home/user/.tin-lite/procedure-stdout"
PROCEDURE_EXIT_PATH = "/home/user/.tin-lite/procedure-exit"
PROCEDURE_COMMAND = (
    f"/opt/tin-lite/run-procedure | tee {PROCEDURE_STDOUT_PATH}; status=${{PIPESTATUS[0]}}; "
    f"echo $status > {PROCEDURE_EXIT_PATH}.tmp && mv {PROCEDURE_EXIT_PATH}.tmp "
    f"{PROCEDURE_EXIT_PATH}; exit $status"
)
PROCEDURE_STDOUT_MAX = 16 * 1024 * 1024
FAILURE_LINE = "TIN_RUN_FAILURE="


def guard_command(action: str) -> str:
    """A root helper action (sandbox/sandbox_guard.py). Images built before 2026-12-24, and
    sandboxes started from them, carry it as isolated-procedure."""
    return (
        "guard=/opt/tin-lite/sandbox_guard.py; "
        "test -e $guard || guard=/opt/tin-lite/isolated-procedure; "
        f"/usr/bin/sudo -n $guard {action}"
    )


class ProcedureDetached(Exception):  # noqa: N818 — an outcome, not an error
    """Tin's worker is stopping (a deploy): Tin let go of a procedure that runs on in its sandbox.

    The sandbox and its proxy grant stay for the next worker, which follows the procedure from
    the line this worker had reached (ProcedureFollow). Nothing is killed and nothing is bought
    again; the paid attempt is the same one.
    """

    keeps_proxy_grant = True

    def __init__(self, lines_seen: int) -> None:
        super().__init__("Tin let go of a running procedure while its worker stopped")
        self.lines_seen = lines_seen


@dataclass(frozen=True)
class ProcedureFollow:
    """What a worker needs to follow a procedure an earlier worker let go of."""

    pid: int | None
    lines_seen: int
    # The run's secrets as the sandbox holds them, so its result and rollouts are redacted
    # exactly as the worker that started it would have.
    secrets: tuple[str, ...]
    # Epoch seconds when the attempt's own time ends.
    deadline: float
    # The proxy grant file the procedure uses, revoked when it ends.
    proxy_grant: str | None = None


# How long Tin keeps trying to reach a sandbox E2B can't reach for a moment, for a step before
# the procedure starts (each is safe to repeat) and while it follows a running procedure.
TRANSIENT_SECONDS = 120
FOLLOW_POLL_SECONDS = 5
# How long a follow keeps trying when E2B fails to read the sandbox in a way that does not look
# transient. Transient failures are retried until the sandbox's own time is up.
FOLLOW_UNREACHABLE_SECONDS = 15 * 60
# The intel CLI version an image must carry (sandbox/intel/intel.py VERSION), and where an intel
# judge's snapshot lands for the root helper to load.
INTEL_CLI_VERSION = "2"
INTEL_INPUT_PATH = "/home/user/.tin-lite/intel-input.jsonl.gz"
SERVICE_ERROR_EXIT = 3
"""code_runner's exit status when authored code let a forwarded service error escape."""
CODE_BRIDGE_MAX_BYTES = 4_000_000
"""code_runner.MAX_RPC: the largest code bridge request Tin reads from the sandbox."""


def _being_deleted(exc: SandboxException) -> bool:
    text = str(exc)
    return text.startswith("409") and "delet" in text.lower()


TRANSIENT_ERRORS = (
    TimeoutException,
    httpx.TransportError,
    ConnectionError,
    TimeoutError,
    ssl.SSLError,
    socket.gaierror,
)
# The libraries under E2B's SDK that only ever raise for the connection itself. The SDK reports
# a connection reset mid-stream as connectrpc's ConnectError caused by pyqwest's ReadError, and
# neither derives from anything above (prod 2026-12-09: a healthy sandbox's stream dropped and
# Tin killed it). Matching them by module keeps an SDK upgrade from reopening the gap.
_TRANSPORT_MODULES = frozenset({"pyqwest", "httpcore", "httpcore2", "httpx2", "h2", "h11"})
# Connect RPC codes for "not reached" rather than "refused": worth asking the sandbox again.
_TRANSIENT_RPC_CODES = frozenset(
    {"unavailable", "deadline_exceeded", "aborted", "resource_exhausted", "unknown", "internal"}
)
_GATEWAY_STATUS = re.compile(r"^\s*(408|425|429|500|502|503|504)\b")


def is_transient(exc: BaseException | None) -> bool:
    """Whether E2B failed to reach the sandbox for a moment, whichever layer reported it.

    Walks the cause chain: the SDK wraps transport errors in RPC errors and its own exceptions.
    """
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen and len(seen) < 12:
        seen.add(id(exc))
        if isinstance(exc, TRANSIENT_ERRORS):
            return True
        root = type(exc).__module__.partition(".")[0]
        if root in _TRANSPORT_MODULES:
            return True
        if root == "connectrpc":
            code = getattr(getattr(exc, "code", None), "value", None)
            if code in _TRANSIENT_RPC_CODES:
                return True
        if isinstance(exc, SandboxException) and not isinstance(exc, NotFoundException):
            if _GATEWAY_STATUS.match(str(exc)):
                return True
        exc = exc.__cause__ or exc.__context__
    return False


async def _pause(seconds: float) -> None:
    """The waits between attempts to reach a sandbox (replaced in tests)."""
    await asyncio.sleep(seconds)


async def retry_transient(make, *, what: str, seconds: float = TRANSIENT_SECONDS):
    """A step that is safe to repeat, retried while E2B can't reach the sandbox for a moment
    (prod 2026-12-03: "upstream connect error ... connection timeout" 9 s into a run, before
    anything was bought)."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    delay = 2.0
    while True:
        try:
            return await make()
        except Exception as exc:
            if not is_transient(exc) or loop.time() + delay > deadline:
                raise
            logger.warning("E2B step %s failed (%s); retrying", what, type(exc).__name__)
            await _pause(delay)
            delay = min(delay * 2, 30)


class CodeExecutionError(RuntimeError):
    """A trusted failure description without sandbox output or provider payloads."""

    def __init__(self, message: str, *, deterministic: bool = False) -> None:
        super().__init__(message)
        # The package itself exited non-zero: retrying the same code and inputs repeats it.
        self.deterministic = deterministic


CONTEXT_ENV_MAX = 96 * 1024
"""Largest base64 context still passed as a variable, under the 128 KiB per-string cap."""

SANDBOX_ENDS_AT_ENV = "TIN_SANDBOX_ENDS_AT"
"""Epoch seconds at which E2B ends the procedure's sandbox."""


async def _sandbox_end(sandbox: Any, *, fallback: float) -> float:
    """The sandbox's own end time as E2B reports it, or `fallback` when it can't be read."""
    try:
        async with asyncio.timeout(10):
            info = await sandbox.get_info()
        end = info.end_at.timestamp()
    except Exception:  # noqa: BLE001 — a hint for the agent, never a reason to fail the run
        return fallback
    return min(end, fallback) if end > time.time() else fallback


RolloutSink = Callable[[RolloutCapture], Awaitable[None]]
CodexUsageSink = Callable[[dict[str, Any]], Awaitable[None]]

# Codex writes one rollout per thread here; CODEX_HOME is unset in every runner, so the
# sandbox user's default home applies. The switchboard reads this tree before killing the
# sandbox, on success and failure alike, within the bounds below so capture can never
# hold a sandbox open for long or fail a run.
CODEX_SESSIONS_DIR = "/home/user/.codex/sessions"

# Only executed after the root-owned isolation helper has frozen the author.
# Compare to the checkout itself so an unchanged old report is not a new draft.
_INTERRUPTED_OUTPUT_READER = r"""
import base64, os, stat, subprocess, sys
from pathlib import Path
relative, limit, *roots = sys.argv[1:]
limit = int(limit)
for root in roots:
    path = Path(root) / relative
    try:
        if any(p.is_symlink() for p in (path, *path.parents)):
            continue
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= limit:
            continue
        with open(path, 'rb') as stream:
            content = stream.read(limit + 1)
        content.decode('utf-8')
        if len(content) > limit:
            continue
        head = subprocess.run(['git', '-C', root, 'rev-parse', '--verify', 'HEAD'],
                              capture_output=True, timeout=3)
        if head.returncode:
            continue
        previous = subprocess.run(['git', '-C', root, 'rev-parse', '--verify', 'HEAD:' + relative],
                                  capture_output=True, timeout=3)
        if previous.returncode == 0:
            current = subprocess.run(['git', '-C', root, 'hash-object', '--stdin'], input=content,
                                     capture_output=True, timeout=3, check=True)
            if previous.stdout == current.stdout:
                continue
        print(base64.b64encode(content).decode())
        break
    except (OSError, UnicodeError, subprocess.SubprocessError):
        continue
"""
ROLLOUT_FILE_MAX_BYTES = 16 * 1024 * 1024
ROLLOUT_TOTAL_MAX_BYTES = 48 * 1024 * 1024
ROLLOUT_MAX_FILES = 32
ROLLOUT_MAX_DIR_LISTS = 32
ROLLOUT_MAX_DEPTH = 5
ROLLOUT_LIST_TIMEOUT_SECONDS = 20.0
ROLLOUT_READ_TIMEOUT_SECONDS = 45.0
ROLLOUT_CAPTURE_BUDGET_SECONDS = 90.0
ROLLOUT_SNAPSHOT_SECONDS = 300.0
# Controller narration frames; the dashboard stores a shorter projection.
PROGRESS_MAX_CHARS = 1000


@dataclass(frozen=True, kw_only=True)
class SandboxRunInput:
    execution_key: str
    canonical_url: str
    canonical_auth_header: str
    canonical_branch: str
    ephemeral_url: str
    ephemeral_auth_header: str
    ephemeral_branch: str
    proxy_url: str | None
    no_proxy: str
    redact: tuple[str, ...] = ()
    rollout_sink: RolloutSink | None = None


@dataclass(frozen=True)
class SandboxTaskInput(SandboxRunInput):
    run_id: str
    context: dict[str, Any]
    context_delivery_ids: tuple[str, ...] = ()
    isolated: bool = False
    timeout_seconds: int = 900
    api_url: str | None = None
    api_contract: dict | None = None
    api_grant: str | None = None
    usage_sink: CodexUsageSink | None = None
    cause_sink: Callable[[str], None] | None = None


@dataclass(frozen=True)
class SandboxProcedureInput(SandboxRunInput):
    context: dict[str, Any]
    output_path: str
    output_max_bytes: int
    run_tools_url: str | None = None
    run_tools_grant: str | None = None
    # An intel judge's day (intel_snapshot) and its grant for the /intel routes, not a tin-run
    # MCP server: the CLI in the image calls them.
    intel_input: bytes | None = None
    intel_url: str | None = None
    intel_grant: str | None = None
    # The repository snapshot: its temporary file, or bytes.
    workspace_archive: Any = None
    workspace_evidence: bytes | None = None
    # (owner/name, snapshot) for each connected repository beside the workspace, unpacked
    # read-only under procedures.REFERENCE_ROOT.
    workspace_references: tuple[tuple[str, Any], ...] = ()
    browser: bool = False
    studio: bool = False
    timeout_seconds: int | None = None
    result_kind: str = "project.artifact"
    isolated: bool = False
    usage_sink: CodexUsageSink | None = None
    api_url: str | None = None
    api_contract: dict | None = None
    api_grant: str | None = None
    project_revision: str | None = None
    failure_sink: Callable[[BaseException], Awaitable[None]] | None = None
    # Told the cause a controller names when it fails (a code, never text from the run).
    cause_sink: Callable[[str], None] | None = None
    interrupted_output_sink: Callable[[bytes], Awaitable[None]] | None = None
    progress_sink: Callable[[str], Awaitable[None]] | None = None
    # Resolves when Tin's worker is stopping: the procedure is let go of (ProcedureDetached),
    # never killed, so the next worker can follow it.
    detach_when: Callable[[], Awaitable[None]] | None = None
    # Told once the procedure has started: its pid, the secrets the sandbox holds and the
    # digest of its proxy grant, which a later worker needs to follow it.
    started_sink: Callable[[dict[str, Any]], Awaitable[None]] | None = None
    # Set when this worker follows a procedure an earlier worker let go of.
    follow: ProcedureFollow | None = None


@dataclass(frozen=True)
class SandboxTaskResult:
    outcome: str
    summary: str
    message: str
    question: str | None
    has_changes: bool
    delivered_entry_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class SandboxTaskEvent:
    sequence: int
    kind: str
    message: str


@dataclass(frozen=True)
class SandboxProcedureResult:
    ephemeral_commit_sha: str
    summary: str
    message: str
    diagram_review: dict | None = None


class E2BRuntime:
    def __init__(
        self,
        *,
        api_key: str,
        template: str,
        timeout_seconds: int,
        egress_allow_hosts: tuple[str, ...],
        browser_template: str | None = None,
        studio_template: str | None = None,
        isolated_template: str | None = None,
        browser_api_template: str = "tin-lite-codex-browser-api",
        studio_api_template: str = "tin-lite-codex-studio-api",
        usage_database=None,
        proxy_grant_dir: Path | None = None,
    ) -> None:
        self._proxy_grant_dir = proxy_grant_dir
        self._api_key = api_key
        self._usage_database = usage_database
        self._studio_template = studio_template
        self._isolated_template = isolated_template
        self._template = template
        self._browser_template = browser_template
        self._browser_api_template = browser_api_template
        self._studio_api_template = studio_api_template
        self._timeout_seconds = timeout_seconds
        self._egress_allow_hosts = egress_allow_hosts
        self._task_handles: dict[str, AsyncCommandHandle] = {}

    def template_for(self, profile: SandboxProfile | None) -> str:
        if profile is not None and profile.profile == "studio_api":
            return self._studio_api_template
        if profile is not None and profile.profile == "browser_api":
            return self._browser_api_template
        if profile is not None and profile.isolated:
            if not self._isolated_template:
                raise RuntimeError("isolated sandbox profile is not configured")
            return self._isolated_template
        if profile is not None and profile.studio:
            if not self._studio_template:
                raise RuntimeError("studio sandbox profile requires a studio template alias")
            return self._studio_template
        if profile is None or not profile.browser:
            return self._template
        if not self._browser_template:
            raise RuntimeError("browser sandbox profile requires a browser template alias")
        return self._browser_template

    async def create(
        self,
        *,
        execution_key: str,
        run_id: str,
        profile: SandboxProfile | None = None,
        code_only: bool = False,
        following: bool = False,
    ) -> str:
        template = self.template_for(profile)
        open_egress = profile is not None and profile.open_egress
        if (
            profile is not None
            and profile.isolated
            and not profile.browser
            and not profile.studio
            and (open_egress or (not code_only and not self._egress_allow_hosts))
        ):
            raise RuntimeError("isolated sandbox profile requires an explicit egress fence")
        # A follower takes the run's own sandbox whatever template it was made from: a deploy
        # can move the template alias while the procedure runs on (prod 2026-12-10, a blog post
        # refused its own sandbox eight times and failed).
        existing = await self._find(execution_key, template=None if following else template)
        if existing is not None:
            return existing
        timeout = profile.timeout_seconds if profile is not None else self._timeout_seconds
        network = None
        if self._egress_allow_hosts and not open_egress:
            network = {
                "allow_out": list(self._egress_allow_hosts),
                "deny_out": lambda context: [context.all_traffic],
            }
        if code_only:
            from tin_lite.workflow_code import MAX_TIMEOUT_SECONDS

            if profile is None or not profile.isolated or not 1 <= timeout <= MAX_TIMEOUT_SECONDS:
                raise ValueError("code execution requires a bounded isolated profile")
            network = {"deny_out": lambda context: [context.all_traffic]}
        metadata = {"execution_key": execution_key, "run_id": run_id, "template": template}
        if profile is not None:
            metadata["profile"] = profile.profile
        sandbox = await AsyncSandbox.create(
            template,
            timeout=timeout,
            metadata=metadata,
            lifecycle={"on_timeout": "pause", "auto_resume": False},
            network=network,
            api_key=self._api_key,
        )
        try:
            await self._observe_sandbox(sandbox)
        except asyncio.CancelledError:
            await sandbox.kill()
            raise
        return sandbox.sandbox_id

    async def run_code_and_kill(self, *, sandbox_id: str, packet: dict, model_call=None) -> bytes:
        from pathlib import Path

        from tin_lite.code_models import CodeModelError
        from tin_lite.code_project_files import CodeProjectFileError
        from tin_lite.code_services import CodeServiceError

        sandbox = forwarded = None
        try:
            sandbox = await AsyncSandbox.connect(
                sandbox_id, timeout=packet["timeout_seconds"] + 30, api_key=self._api_key
            )
            await sandbox.commands.run("mkdir -m 700 -p /root/tin-code", user="root", timeout=10)
            await sandbox.files.write(
                "/root/tin-code/runner.py",
                Path(__file__).with_name("code_runner.py").read_bytes(),
                user="root",
            )
            await sandbox.files.write("/root/tin-code/packet.json", json.dumps(packet), user="root")
            buffer = ""

            async def model_notice(chunk):
                nonlocal buffer, forwarded
                buffer += chunk
                if len(buffer) > 128:
                    raise RuntimeError("Invalid code control notification.")
                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    if line != "TIN_MODEL_REQUEST" or model_call is None:
                        raise RuntimeError("Invalid code control notification.")
                    raw = await sandbox.files.read(
                        "/root/tin-code/request.json", format="bytes", user="root"
                    )
                    if len(raw) > CODE_BRIDGE_MAX_BYTES:
                        raise CodeModelError("invalid_model_request")
                    try:
                        response = {"result": await model_call(json.loads(raw))}
                    except CodeModelError as exc:
                        if exc.code != "model_output_invalid":
                            raise
                        # A schema rejection may be handled by authored code. A corrective
                        # request needs a different step and another declared allowance.
                        response = {"error": exc.code}
                    except CodeServiceError as exc:
                        if exc.fatal:
                            raise
                        # Settled refusals and uncertain results are the package's to handle;
                        # the gateway already blocks any step that must not be retried. The
                        # provider's own (redacted) words ride along as `provider_error`.
                        forwarded, response = exc, {"error": str(exc)}
                        if exc.code:
                            response["code"] = exc.code
                        if exc.provider_error:
                            response["provider_error"] = exc.provider_error
                    except CodeProjectFileError as exc:
                        if exc.code == "file_access_revoked":
                            raise
                        response = {"error": exc.code}
                    await sandbox.files.write(
                        "/root/tin-code/response.tmp",
                        json.dumps(response, ensure_ascii=False),
                        user="root",
                    )
                    await sandbox.files.rename(
                        "/root/tin-code/response.tmp", "/root/tin-code/response.json", user="root"
                    )

            await sandbox.commands.run(
                "/opt/tin-lite/metadata-venv/bin/python -I -S /root/tin-code/runner.py",
                user="root",
                timeout=packet["timeout_seconds"] + 20,
                on_stdout=model_notice if model_call is not None else None,
            )
            raw = await sandbox.files.read(
                "/root/tin-code/result.json", format="bytes", user="root"
            )
            return bytes(raw)
        except asyncio.CancelledError:
            raise
        except (CodeModelError, CodeServiceError, CodeProjectFileError):
            raise
        except Exception as exc:
            escaped = isinstance(exc, CommandExitException) and exc.exit_code == SERVICE_ERROR_EXIT
            if forwarded is not None and escaped:
                # The package let the service error escape, so the run fails for Tin's named
                # reason. A package that handled it and failed later keeps the generic failure.
                raise forwarded from None
            reason = (
                "the sandbox timed out"
                if isinstance(exc, (TimeoutError, TimeoutException))
                else "the package exited without a valid result"
                if isinstance(exc, CommandExitException)
                else "the sandbox could not return its result"
            )
            raise CodeExecutionError(
                f"Code workflow failed: {reason}.",
                deterministic=isinstance(exc, CommandExitException),
            ) from None
        finally:
            if sandbox is not None:
                await self._delete_sandbox(sandbox)
            else:
                await self.kill(sandbox_id)

    @asynccontextmanager
    async def _proxy_input(self, *, sandbox_id: str, run_input):
        if self._proxy_grant_dir is None or run_input.proxy_url is None:
            yield run_input
            return
        timeout = getattr(run_input, "timeout_seconds", None) or self._timeout_seconds
        with ExitStack() as grants:
            try:
                url = grants.enter_context(
                    proxy_grant(
                        directory=self._proxy_grant_dir,
                        proxy_url=run_input.proxy_url,
                        execution_key=run_input.execution_key,
                        sandbox_id=sandbox_id,
                        ttl_seconds=timeout + 60,
                    )
                )
            except BaseException:
                # No command has started, but the activity already created its
                # sandbox. A grant/transport configuration failure must still kill it.
                await self.kill(sandbox_id)
                raise
            scoped = replace(run_input, proxy_url=url)
            try:
                yield scoped
            except Exception as exc:
                # SDK command errors can include echoed environment values. The
                # activity cannot redact a credential created only in this scope.
                message = _redact(str(exc), _run_secrets(scoped))
                if message != str(exc):
                    raise RuntimeError(f"{type(exc).__name__}: {message}") from None
                raise

    async def run_and_kill(self, *, sandbox_id: str, run_input: SandboxRunInput) -> str:
        await self.kill(sandbox_id)
        raise ValueError("The legacy pooled OAuth design runner is disabled")

    async def run_task_and_kill(
        self,
        *,
        sandbox_id: str,
        run_input: SandboxTaskInput,
        on_event: Callable[[SandboxTaskEvent], Awaitable[None]] | None = None,
    ) -> SandboxTaskResult:
        if not run_input.isolated or not run_input.api_url or not run_input.api_grant:
            await self.kill(sandbox_id)
            raise ValueError("Tasks require protected Codex API execution")
        async with self._proxy_input(sandbox_id=sandbox_id, run_input=run_input) as scoped:
            return await self._run_task_and_kill(
                sandbox_id=sandbox_id, run_input=scoped, on_event=on_event
            )

    async def run_procedure_and_kill(
        self, *, sandbox_id: str, run_input: SandboxProcedureInput
    ) -> SandboxProcedureResult:
        if (
            not run_input.isolated
            or not run_input.api_url
            or (not run_input.api_grant and run_input.follow is None)
        ):
            await self.kill(sandbox_id)
            raise ValueError("Codex procedures require a protected controller")
        if run_input.follow is not None:
            # The procedure is already running under its own grants; nothing is started.
            return await self._follow_procedure_and_kill(sandbox_id=sandbox_id, run_input=run_input)
        async with self._proxy_input(sandbox_id=sandbox_id, run_input=run_input) as scoped:
            return await self._run_procedure_and_kill(sandbox_id=sandbox_id, run_input=scoped)

    async def _run_task_and_kill(
        self,
        *,
        sandbox_id: str,
        run_input: SandboxTaskInput,
        on_event: Callable[[SandboxTaskEvent], Awaitable[None]] | None = None,
    ) -> SandboxTaskResult:
        sandbox = await AsyncSandbox.connect(
            sandbox_id,
            timeout=self._timeout_seconds,
            api_key=self._api_key,
        )
        envs = self._run_env(sandbox_id=sandbox_id, run_input=run_input)
        context = json.dumps(run_input.context, separators=(",", ":")).encode()
        envs["TIN_TASK_CONTEXT_B64"] = base64.b64encode(context).decode()
        if run_input.isolated:
            envs["TIN_PROCEDURE_ISOLATED"] = "1"
        secrets = _run_secrets(run_input)
        stdout_buffer = ""

        async def receive_stdout(chunk: str) -> None:
            nonlocal stdout_buffer
            stdout_buffer += chunk
            while "\n" in stdout_buffer:
                line, stdout_buffer = stdout_buffer.split("\n", 1)
                _deliver_cause(line, run_input)
                event = _task_event(line)
                if event is not None and on_event is not None:
                    await on_event(event)

        try:
            if run_input.isolated:
                if not run_input.api_url or not run_input.api_grant:
                    raise ValueError("isolated tasks require their API contract")
                ready = await sandbox.commands.run(guard_command("check"), timeout=45)
                if ready.stdout.strip() != "TIN_ISOLATION_READY_V1":
                    raise RuntimeError("isolated task runtime is unavailable")
                ready = await sandbox.commands.run("/opt/tin-lite/run-task --check-api", timeout=15)
                if ready.stdout.strip() != "TIN_TASK_API_READY_V1":
                    raise RuntimeError("sandbox lacks API task support")
            handle = await sandbox.commands.run(
                "/opt/tin-lite/run-task",
                background=True,
                stdin=True,
                envs=envs,
                timeout=self._timeout_seconds,
                on_stdout=receive_stdout,
            )
            self._task_handles[run_input.run_id] = handle
            result = await handle.wait()
            payload: dict[str, Any] | None = None
            has_changes: bool | None = None
            delivered_entry_ids: list[str] = []
            for line in result.stdout.splitlines():
                if line.startswith("TIN_TASK_RESULT="):
                    raw = base64.b64decode(line.partition("=")[2], validate=True)
                    decoded = json.loads(raw)
                    if isinstance(decoded, dict):
                        payload = decoded
                elif line == "TIN_TASK_HAS_CHANGES=1":
                    has_changes = True
                elif line == "TIN_TASK_HAS_CHANGES=0":
                    has_changes = False
                elif line.startswith("TIN_TASK_STEERED="):
                    entry_id = line.partition("=")[2]
                    if entry_id:
                        delivered_entry_ids.append(entry_id)
            if payload is None or has_changes is None:
                raise RuntimeError("sandbox completed without a valid task result")
            outcome = str(payload.get("outcome", ""))
            if outcome == "completed" and has_changes:
                outcome = "review"
            if outcome not in {"completed", "needs_input", "paused", "stopped", "review"}:
                raise RuntimeError("sandbox returned an invalid task outcome")
            return SandboxTaskResult(
                outcome=outcome,
                summary=_redact(str(payload.get("summary", "")).strip()[:1000], secrets),
                message=_redact(str(payload.get("message", "")).strip()[:32000], secrets),
                question=(
                    _redact(str(payload["question"]).strip()[:4000], secrets)
                    if payload.get("question") is not None
                    else None
                ),
                has_changes=has_changes,
                delivered_entry_ids=tuple(delivered_entry_ids),
            )
        finally:
            self._task_handles.pop(run_input.run_id, None)
            try:
                await self._capture_rollouts(sandbox, sandbox_id=sandbox_id, run_input=run_input)
            finally:
                await self._delete_sandbox(sandbox)

    async def _run_procedure_and_kill(
        self,
        *,
        sandbox_id: str,
        run_input: SandboxProcedureInput,
    ) -> SandboxProcedureResult:
        timeout = run_input.timeout_seconds or self._timeout_seconds
        started = asyncio.get_running_loop().time()
        sandbox = await retry_transient(
            lambda: AsyncSandbox.connect(sandbox_id, timeout=timeout, api_key=self._api_key),
            what="connect",
        )
        envs = self._run_env(sandbox_id=sandbox_id, run_input=run_input)
        # When E2B ends the sandbox, whatever the run is doing; the agent is told, so it can
        # finish in time instead of losing its work.
        envs[SANDBOX_ENDS_AT_ENV] = str(
            int(await _sandbox_end(sandbox, fallback=time.time() + timeout))
        )
        run_context = run_input.context.get("run")
        if isinstance(run_context, dict) and run_context.get("id"):
            # The same ID the brief names; the controller hands it to the agent's commands.
            envs[RUN_ID_ENV] = str(UUID(str(run_context["id"])))
        context = json.dumps(run_input.context, separators=(",", ":")).encode()
        # The context goes to a file in the sandbox: Linux caps one environment string at
        # 128 KiB (MAX_ARG_STRLEN), which a procedure package plus tin_state exceeds. The
        # variable is still set while it fits, so images built before the file reader work.
        encoded = base64.b64encode(context).decode()
        if len(encoded) <= CONTEXT_ENV_MAX:
            envs["TIN_PROCEDURE_CONTEXT_B64"] = encoded
        envs["TIN_PROCEDURE_CONTEXT_PATH"] = CONTEXT_PATH
        envs["TIN_PROCEDURE_OUTPUT_PATH"] = run_input.output_path
        companion = run_input.context.get("output", {}).get("companion_path")
        if companion:
            envs["TIN_PROCEDURE_COMPANION_PATH"] = companion
            if run_input.context["output"].get("reviewed_documents"):
                envs["TIN_PROCEDURE_DOCUMENT_PAIR"] = "1"
                envs["TIN_PROCEDURE_COMPANION_MAX_BYTES"] = str(
                    run_input.context["output"]["companion_max_bytes"]
                )
        assets = run_input.context.get("output", {}).get("assets")
        if assets:
            envs["TIN_PROCEDURE_ASSETS_FOLDER"] = str(assets["folder"])
            envs["TIN_PROCEDURE_ASSETS_MAX_FILES"] = str(assets["max_files"])
            envs["TIN_PROCEDURE_ASSETS_MAX_BYTES"] = str(assets["max_bytes"])
        envs["TIN_PROCEDURE_OUTPUT_MAX_BYTES"] = str(run_input.output_max_bytes)
        envs["TIN_PROCEDURE_RESULT_KIND"] = run_input.result_kind
        if run_input.project_revision is not None:
            envs["TIN_PROCEDURE_PROJECT_REVISION"] = run_input.project_revision
        if run_input.isolated:
            envs["TIN_PROCEDURE_ISOLATED"] = "1"
        # With a repository snapshot the project-state checkout moves aside; the artifact
        # branch of the runner and the bridge must both address it explicitly.
        envs["TIN_PROCEDURE_STATE_DIR"] = procedure_state_dir(
            run_input.workspace_archive is not None
        )
        if run_input.browser:
            envs["TIN_PROCEDURE_BROWSER"] = "1"
        if run_input.studio:
            envs["TIN_PROCEDURE_STUDIO"] = "1"
        if (run_input.run_tools_url is None) != (run_input.run_tools_grant is None):
            raise ValueError("procedure run tools require both a URL and grant")
        if run_input.run_tools_url is not None and run_input.run_tools_grant is not None:
            envs["TIN_RUN_TOOLS_URL"] = run_input.run_tools_url
            envs["TIN_RUN_TOOLS_GRANT"] = run_input.run_tools_grant

        stdout_buffer = ""
        # Complete stdout lines handled so far, so a followed procedure resumes after them.
        seen = {"lines": 0}
        receive_line = _line_reader(run_input, seen)
        detached = False
        # Tin's own refusal of a stdout line. It ends the stream too, but unlike E2B losing the
        # stream it is a verdict on the procedure, so it is never followed past.
        refused: list[BaseException] = []

        async def receive_stdout(chunk: str) -> None:
            nonlocal stdout_buffer
            try:
                stdout_buffer += chunk
                if len(stdout_buffer) > 128_000:
                    raise RuntimeError("isolated controller stream exceeded its bound")
                while "\n" in stdout_buffer:
                    line, stdout_buffer = stdout_buffer.split("\n", 1)
                    await receive_line(line)
            except BaseException as exc:
                refused.append(exc)
                raise

        async def check(command: str, seconds: float):
            return await retry_transient(
                lambda: sandbox.commands.run(command, timeout=seconds), what="check"
            )

        try:
            if run_input.context.get("output", {}).get("validator") == "content-draft.v3":
                ready = await check("/opt/tin-lite/run-procedure --check-editorial", 15)
                if ready.stdout.strip() != "TIN_PROCEDURE_EDITORIAL_V1":
                    raise RuntimeError("Sandbox image lacks editorial assessment support")
            if run_input.context.get("output", {}).get("reviewed_documents"):
                ready = await check("/opt/tin-lite/run-procedure --check-reviewed-documents", 15)
                if ready.stdout.strip() != "TIN_PROCEDURE_DOCUMENTS_V1":
                    raise RuntimeError("Sandbox image lacks reviewed document support")
            if companion:
                ready = await check("/opt/tin-lite/run-procedure --check-companion", 15)
                if ready.stdout.strip() != "TIN_PROCEDURE_COMPANION_V1":
                    raise RuntimeError("Sandbox image lacks companion document support")
            if assets:
                ready = await check("/opt/tin-lite/run-procedure --check-assets", 15)
                if ready.stdout.strip() != "TIN_PROCEDURE_ASSETS_V1":
                    raise RuntimeError("Sandbox image lacks article assets support")
            if run_input.isolated:
                if run_input.usage_sink is None:
                    raise ValueError("isolated procedures require their own profile and usage sink")
                if (run_input.browser or run_input.studio) and run_input.api_url is None:
                    raise ValueError("isolated browser execution requires the API controller")
                # Before any broker credential is fetched, fail closed on an old/missing
                # image. Merely passing an env flag to the legacy runner is not isolation.
                ready = await check(guard_command("check"), 45)
                if ready.stdout.strip() != "TIN_ISOLATION_READY_V1":
                    raise RuntimeError("isolated sandbox did not confirm its runtime protocol")
                if run_input.api_url is not None and is_agent_contract(run_input.api_contract):
                    # Another harness: the image must carry its pinned CLI and the helper that
                    # starts it as the worker. An older image fails closed before any spend.
                    ready = await check(
                        guard_command("check-agent"),
                        45,
                    )
                    expected = agent_ready_line(run_input.api_contract)
                    if ready.stdout.strip() != expected:
                        raise RuntimeError("isolated sandbox lacks the pinned agent harness")
                    if run_input.context.get("intel"):
                        # The judge's CLI and read-only SQLite must be in the image before
                        # any spend; an older image fails closed here.
                        ready = await check(
                            guard_command("check-intel"),
                            45,
                        )
                        if ready.stdout.strip() != f"TIN_INTEL_READY_V1 {INTEL_CLI_VERSION}":
                            raise RuntimeError("isolated sandbox lacks the intel CLI")
                elif run_input.api_url is not None:
                    protocol = (run_input.api_contract or {}).get("protocol")
                    version = {
                        "tin-codex-api-v2": 2,
                        "tin-codex-api-v3": 3,
                        "tin-codex-api-v4": 4,
                        "tin-codex-api-v5": 5,
                    }.get(protocol, 1)
                    ready = await check(
                        "python3 /opt/tin-lite/codex_api_config.py "
                        + (f"--check-v{version}" if version > 1 else "--check"),
                        15,
                    )
                    expected = f"TIN_CODEX_API_READY_V{version}"
                    if ready.stdout.strip() != expected:
                        raise RuntimeError("isolated sandbox lacks the Codex API protocol")
            await retry_transient(
                lambda: sandbox.files.write(CONTEXT_PATH, context), what="write context"
            )
            if run_input.context.get("intel"):
                if not (run_input.intel_input and run_input.intel_url and run_input.intel_grant):
                    raise ValueError("intel procedures require their snapshot and grant")
                if not (run_input.isolated and is_agent_contract(run_input.api_contract)):
                    raise ValueError("intel procedures run on an agent harness in isolation")
                await retry_transient(
                    lambda: sandbox.files.write(INTEL_INPUT_PATH, run_input.intel_input),
                    what="write intel input",
                )
                envs["TIN_INTEL_INPUT"] = INTEL_INPUT_PATH
                envs["TIN_INTEL_URL"] = run_input.intel_url
                envs["TIN_INTEL_GRANT"] = run_input.intel_grant
            if run_input.workspace_archive is not None:
                archive = run_input.workspace_archive

                async def write_archive():
                    if not isinstance(archive, bytes):
                        # The snapshot's temporary file streams to the sandbox in chunks
                        # instead of being read into memory (snapshots reach hundreds of MB).
                        archive.seek(0)
                    return await sandbox.files.write(
                        "/home/user/.tin-lite/procedure-workspace.tar.gz", archive
                    )

                await retry_transient(write_archive, what="write workspace")
                envs["TIN_PROCEDURE_WORKSPACE_ARCHIVE"] = (
                    "/home/user/.tin-lite/procedure-workspace.tar.gz"
                )
            await retry_transient(
                lambda: self._unpack_references(sandbox, run_input.workspace_references),
                what="unpack references",
            )
            if run_input.workspace_evidence is not None:
                await retry_transient(
                    lambda: sandbox.files.write(
                        "/home/user/.tin-lite/open-pull-requests.json",
                        run_input.workspace_evidence,
                    ),
                    what="write evidence",
                )
                envs["TIN_PROCEDURE_WORKSPACE_EVIDENCE"] = (
                    "/home/user/.tin-lite/open-pull-requests.json"
                )
            deadline = started + timeout
            handle = await self._start_procedure(
                sandbox_id, sandbox, envs=envs, seconds=timeout, on_stdout=receive_stdout
            )
            if run_input.started_sink is not None:
                await run_input.started_sink(
                    {
                        "pid": handle.pid if handle is not None else None,
                        "secrets": _run_secrets(run_input),
                        "proxy_grant": (
                            grant_digest(run_input.proxy_url) if run_input.proxy_url else None
                        ),
                    }
                )

            async def outcome():
                try:
                    result = await handle.wait() if handle is not None else None
                except CommandExitException:
                    raise  # The procedure itself ended and said how.
                except Exception as exc:
                    # Anything else ended only the stream to the sandbox, whatever the SDK
                    # called it: the procedure inside may well run on, and its stdout and exit
                    # files say whether it does. The follow decides from those, not from the
                    # error's type, so a new SDK error never kills a healthy procedure.
                    if refused:
                        raise
                    if asyncio.get_running_loop().time() >= deadline - 60:
                        raise  # The sandbox's own time is up; nothing is left to follow.
                    logger.warning(
                        "E2B procedure stream ended (%s); following sandbox=%s",
                        type(exc).__name__,
                        sandbox_id,
                    )
                    result = None
                if result is None:
                    return await self._follow_procedure(
                        sandbox_id,
                        pid=handle.pid if handle is not None else None,
                        seen=seen,
                        receive_line=receive_line,
                        deadline=deadline,
                    )
                return sandbox, result

            snapshots = self._rollout_snapshots(sandbox, sandbox_id=sandbox_id, run_input=run_input)
            try:
                sandbox, result = await _until_detached(outcome(), run_input, seen, handle)
            finally:
                snapshots.cancel()
            return _procedure_result(result, run_input, _run_secrets(run_input))
        except ProcedureDetached:
            detached = True
            logger.info("Let go of a running procedure for the next worker sandbox=%s", sandbox_id)
            raise
        except BaseException as exc:
            # Close the paid capability first, then salvage only a frozen file.
            # Neither failed retention nor cleanup may replace the original cause.
            try:
                if run_input.failure_sink is not None:
                    await asyncio.wait_for(run_input.failure_sink(exc), timeout=5)
                if run_input.interrupted_output_sink is not None and run_input.isolated:
                    await asyncio.wait_for(
                        self._capture_interrupted_output(sandbox, run_input), timeout=45
                    )
            except BaseException:  # noqa: S110 — best effort; original failure remains authoritative
                pass
            raise
        finally:
            if not detached:
                try:
                    await self._capture_rollouts(
                        sandbox, sandbox_id=sandbox_id, run_input=run_input
                    )
                finally:
                    await self._delete_sandbox(sandbox)

    async def _follow_procedure_and_kill(
        self, *, sandbox_id: str, run_input: SandboxProcedureInput
    ) -> SandboxProcedureResult:
        """Follow a procedure an earlier worker let go of, through its stdout and exit files, to
        the same result, cleanup and failure handling as the worker that started it."""
        follow = run_input.follow
        assert follow is not None
        seen = {"lines": follow.lines_seen}
        receive_line = _line_reader(run_input, seen)
        detached = False
        sandbox = None
        try:
            remaining = follow.deadline - time.time()
            if remaining <= 0:
                raise TimeoutException("The procedure's time ran out while Tin restarted")
            sandbox = await retry_transient(
                lambda: AsyncSandbox.connect(sandbox_id, api_key=self._api_key), what="connect"
            )
            followed = self._follow_procedure(
                sandbox_id,
                pid=follow.pid,
                seen=seen,
                receive_line=receive_line,
                deadline=asyncio.get_running_loop().time() + remaining,
            )
            snapshots = self._rollout_snapshots(
                sandbox, sandbox_id=sandbox_id, run_input=run_input, secrets=follow.secrets
            )
            try:
                sandbox, result = await _until_detached(followed, run_input, seen)
            finally:
                snapshots.cancel()
            return _procedure_result(result, run_input, follow.secrets)
        except ProcedureDetached:
            detached = True
            logger.info("Let go of a followed procedure for the next worker sandbox=%s", sandbox_id)
            raise
        except BaseException as exc:
            try:
                if run_input.failure_sink is not None:
                    await asyncio.wait_for(run_input.failure_sink(exc), timeout=5)
                if (
                    sandbox is not None
                    and run_input.interrupted_output_sink is not None
                    and run_input.isolated
                ):
                    await asyncio.wait_for(
                        self._capture_interrupted_output(sandbox, run_input), timeout=45
                    )
            except BaseException:  # noqa: S110 — best effort; original failure remains authoritative
                pass
            raise
        finally:
            if not detached:
                try:
                    if sandbox is not None:
                        await self._capture_rollouts(
                            sandbox,
                            sandbox_id=sandbox_id,
                            run_input=run_input,
                            secrets=follow.secrets,
                        )
                finally:
                    try:
                        if sandbox is not None:
                            await self._delete_sandbox(sandbox)
                        else:
                            await self.kill(sandbox_id)
                    finally:
                        if follow.proxy_grant and self._proxy_grant_dir is not None:
                            revoke_proxy_grant(self._proxy_grant_dir, follow.proxy_grant)

    async def _start_procedure(self, sandbox_id, sandbox, *, envs, seconds, on_stdout):
        """Start the procedure once. When E2B fails the start itself, its stdout file says
        whether the process began; a procedure that began is followed, never started twice."""
        for tries in range(1, 4):
            try:
                return await sandbox.commands.run(
                    PROCEDURE_COMMAND,
                    background=True,
                    envs=envs,
                    timeout=seconds,
                    on_stdout=on_stdout,
                )
            except Exception:
                # Whatever E2B said, the stdout file decides whether the process began.
                if tries == 3:
                    raise
                await _pause(3 * tries)
                began = await retry_transient(
                    lambda: self._procedure_began(sandbox_id), what="check start"
                )
                if began:
                    return None
        raise AssertionError("unreachable")

    async def _procedure_began(self, sandbox_id) -> bool:
        sandbox = await AsyncSandbox.connect(sandbox_id, api_key=self._api_key)
        try:
            await sandbox.files.get_info(PROCEDURE_STDOUT_PATH)
        except NotFoundException:
            return False
        return True

    async def _follow_procedure(self, sandbox_id, *, pid, seen, receive_line, deadline):
        """Follow a procedure whose stream dropped, through its stdout and exit files, until
        it ends or the sandbox's time is up. Lines already handled are not handled again.

        Only the procedure's own files end the follow: an exit status, a process gone without
        one, or a sandbox E2B no longer has. Failing to read them is never a verdict. A
        transient failure is retried for as long as the sandbox has time; any other failure
        to read for FOLLOW_UNREACHABLE_SECONDS in a row, so a broken key or API cannot hold a
        run until its sandbox expires.
        """
        loop = asyncio.get_running_loop()
        delay = FOLLOW_POLL_SECONDS
        missing = 0
        unreachable_since: float | None = None
        while True:
            if loop.time() >= deadline:
                raise TimeoutException("The procedure's sandbox time ran out while Tin followed it")
            try:
                sandbox, status, stdout, running = await self._read_procedure(sandbox_id, pid)
            except SandboxNotFoundException:
                raise RuntimeError("The procedure's sandbox ended while Tin followed it") from None
            except Exception as exc:
                # E2B can't reach the sandbox; the procedure inside runs on.
                now = loop.time()
                if unreachable_since is None:
                    unreachable_since = now
                if not is_transient(exc) and now - unreachable_since >= FOLLOW_UNREACHABLE_SECONDS:
                    raise
                logger.warning("E2B follow of %s failed (%s)", sandbox_id, type(exc).__name__)
                delay = min(delay * 2, 30)
                await _pause(delay)
                continue
            unreachable_since = None
            delay = FOLLOW_POLL_SECONDS
            if len(stdout) > PROCEDURE_STDOUT_MAX:
                raise RuntimeError("isolated controller stream exceeded its bound")
            lines = stdout.split("\n")
            # The last piece is a line still being written, unless the process ended.
            complete = lines[:-1] if status is None or not lines[-1] else lines
            for line in complete[seen["lines"] :]:
                await receive_line(line)
            if status is not None:
                code = int(status) if status.lstrip("-").isdigit() else 1
                if code != 0:
                    raise CommandExitException(stderr="", stdout=stdout, exit_code=code, error=None)
                return sandbox, CommandResult(stderr="", stdout=stdout, exit_code=0, error=None)
            if not running:
                # It may have ended between the reads; look once more before failing.
                missing += 1
                if missing > 1:
                    raise RuntimeError("The procedure's process ended without an exit status")
            else:
                missing = 0
            await _pause(delay)

    async def _read_procedure(self, sandbox_id, pid):
        """One look at a followed procedure: its exit status (None while it runs), its stdout
        so far, and whether its process is still listed."""
        sandbox = await AsyncSandbox.connect(sandbox_id, api_key=self._api_key)
        try:
            status = (await sandbox.files.read(PROCEDURE_EXIT_PATH)).strip()
        except SandboxNotFoundException:
            raise  # The sandbox is gone, not just the file.
        except NotFoundException:
            status = None
        stdout = await sandbox.files.read(PROCEDURE_STDOUT_PATH)
        running = (
            status is not None
            or pid is None
            or any(p.pid == pid for p in await sandbox.commands.list())
        )
        return sandbox, status, stdout, running

    async def _unpack_references(self, sandbox, references) -> None:
        """Unpack each connected repository's snapshot read-only beside the workspace.

        The controller owns the files, so an isolated author can read them and change
        nothing; nothing under REFERENCE_ROOT is read back, so an edit there goes nowhere.
        """
        from tin_lite.procedures import REFERENCE_ROOT, reference_path

        for index, (repository, archive) in enumerate(references):
            if not isinstance(archive, bytes):
                archive.seek(0)
            source = f"/home/user/.tin-lite/reference-{index}.tar.gz"
            await sandbox.files.write(source, archive)
            target = shlex.quote(reference_path(repository))
            await sandbox.commands.run(
                "set -e; "
                f"rm -rf {target}; mkdir -p {target}; "
                f"tar --extract --gzip --file {shlex.quote(source)} --directory {target} "
                "--no-same-owner --no-same-permissions; "
                f"rm -f {shlex.quote(source)}; "
                f"chmod -R u=rwX,go=rX {shlex.quote(REFERENCE_ROOT)}",
                timeout=300,
            )

    async def _capture_interrupted_output(self, sandbox, run_input):
        from tin_lite.project_files import safe_project_file_path

        if not safe_project_file_path(run_input.output_path):
            return
        # This installed root-owned helper kills the author and rejects symlinks,
        # hardlinks and special files before giving files to the controller.
        await sandbox.commands.run(guard_command("freeze"), timeout=20)
        roots = ["/home/user/project"]
        if run_input.workspace_archive is not None:
            roots.insert(0, "/home/user/state")
        result = await sandbox.commands.run(
            "python3 -c "
            + shlex.quote(_INTERRUPTED_OUTPUT_READER)
            + " "
            + shlex.join(
                [run_input.output_path, str(min(run_input.output_max_bytes, 1_000_000)), *roots]
            ),
            timeout=15,
        )
        if not result.stdout.strip() or len(result.stdout) > 1_400_000:
            return
        content = base64.b64decode(result.stdout.strip(), validate=True)
        if not 0 < len(content) <= min(run_input.output_max_bytes, 1_000_000):
            return
        content.decode("utf-8")
        if any(secret.encode() in content for secret in _run_secrets(run_input) if secret):
            return
        await run_input.interrupted_output_sink(content)

    async def prepare_diagram(self, *, sandbox_id: str, brand_validator: str | None = None) -> None:
        # Read-only startup checks precede the paid-attempt receipt. A transient
        # envd stream timeout must remain retryable without implying a model call.
        sandbox = await AsyncSandbox.connect(
            sandbox_id,
            timeout=self._timeout_seconds,
            api_key=self._api_key,
        )
        ready = await sandbox.commands.run(
            "node /opt/tin-lite/diagram/scripts/check_diagram.mjs --version",
            timeout=45,
            request_timeout=30,
        )
        if ready.stdout.strip() != "tin-diagram-check.v1":
            raise RuntimeError("sandbox lacks the offline diagram checker")
        if brand_validator:
            support = await sandbox.commands.run(
                "node /opt/tin-lite/diagram/scripts/check_diagram.mjs --brand-version",
                timeout=45,
                request_timeout=30,
            )
            supported = {"tin-diagram.branded.v2"}
            if brand_validator == "tin-diagram.branded.v1":
                supported.add("tin-diagram.branded.v1")
            if support.stdout.strip() not in supported:
                raise RuntimeError("sandbox lacks the branded diagram checker; rebuild its image")
        await self._diagram_product_styles(sandbox)

    async def validate_diagram(self, *, content: str | bytes, run_id: str, revision: str) -> dict:
        """Re-render exact checkpoint bytes in a clean, credential-free offline sandbox.

        Both normal execution and checkpoint recovery use this boundary. No agent
        process, checkout scripts, or supplied report can influence its result.
        """
        import hashlib
        from pathlib import Path

        from tin_lite.brand_diagrams import parse_diagram

        raw = content.encode("utf-8") if isinstance(content, str) else content
        if not 0 < len(raw) <= 64_000:
            raise ValueError("diagram source exceeds its byte bound")
        parse_diagram(raw.decode("utf-8"))
        source_sha = hashlib.sha256(raw).hexdigest()
        assets = Path(__file__).parent / "static"
        names = [
            "app.css",
            "diagram-renderer.js",
            "diagram-routing.wasm",
            "fonts/geist-sans-regular.woff2",
            "fonts/geist-sans-bold.woff2",
            "fonts/geist-mono-regular.woff2",
            "fonts/geist-mono-bold.woff2",
        ]
        renderer_sha = hashlib.sha256(
            b"".join((assets / name).read_bytes() for name in names)
        ).hexdigest()
        sandbox = await AsyncSandbox.create(
            self._isolated_template or self._template,
            timeout=120,
            metadata={"run_id": run_id, "execution_key": f"{run_id}:diagram_check:{source_sha}"},
            network={"deny_out": lambda context: [context.all_traffic]},
            api_key=self._api_key,
        )
        try:
            await self._observe_sandbox(sandbox)
            await self._diagram_product_styles(sandbox)
            await sandbox.files.write("/tmp/tin-candidate.mmd", raw)  # noqa: S108 — fresh private sandbox
            result = await sandbox.commands.run(
                "node /opt/tin-lite/diagram/scripts/check_diagram.mjs check "
                "/tmp/tin-candidate.mmd --out /tmp/tin-final-check --no-previews",
                timeout=90,
            )
            if len(result.stdout) > 64000:
                raise RuntimeError("diagram check diagnostics exceed their bound")
            report = json.loads(result.stdout)
            themes = report.get("themes")
            # Layout quality is advisory metadata. Keep both theme proofs mandatory
            # without treating additive diagnostics as a failed visual audit.
            themes_passed = (
                isinstance(themes, list)
                and len(themes) == 2
                and all(
                    isinstance(theme, dict)
                    and theme.get("theme") == name
                    and theme.get("issues") == []
                    for theme, name in zip(themes, ("light", "dark"), strict=True)
                )
            )
            if (
                report.get("checker") != "tin-diagram-check.v1"
                or report.get("source_sha256") != source_sha
                or report.get("source_bytes") != len(raw)
                or report.get("renderer_sha256") != renderer_sha
                or report.get("passed") is not True
                or report.get("issues") != []
                or not themes_passed
            ):
                raise RuntimeError("The saved diagram failed independent visual validation")
            return {
                "checker": report["checker"],
                "source_sha256": source_sha,
                "source_bytes": len(raw),
                "renderer_sha256": renderer_sha,
                "revision": revision,
                "themes": ["light", "dark"],
                "browser_version": report["browser_version"],
            }
        finally:
            await self._delete_sandbox(sandbox)

    @staticmethod
    async def _diagram_product_styles(sandbox) -> None:
        from pathlib import Path

        # Ordinary UI color/CSS changes must not require rebuilding the compute
        # image. Only trusted packaged product CSS is refreshed, before any author
        # starts. Fonts, renderer, checker and browser remain template-pinned.
        await sandbox.files.write(
            "/opt/tin-lite/diagram/src/tin_lite/static/app.css",
            (Path(__file__).parent / "static" / "app.css").read_bytes(),
            user="root",
        )

    def _rollout_snapshots(
        self,
        sandbox: Any,
        *,
        sandbox_id: str,
        run_input: SandboxRunInput,
        secrets: tuple[str, ...] | None = None,
    ) -> asyncio.Task[None]:
        """Capture the rollouts every few minutes while the procedure runs, so a sandbox that
        ends before the run can hand anything back (E2B's hour, a crash) still leaves its
        transcript up to the last snapshot. Each capture replaces a shorter earlier copy."""

        async def snapshot() -> None:
            while True:
                await asyncio.sleep(ROLLOUT_SNAPSHOT_SECONDS)
                await self._capture_rollouts(
                    sandbox, sandbox_id=sandbox_id, run_input=run_input, secrets=secrets
                )

        return asyncio.create_task(snapshot())

    async def _capture_rollouts(
        self,
        sandbox: Any,
        *,
        sandbox_id: str,
        run_input: SandboxRunInput,
        secrets: tuple[str, ...] | None = None,
    ) -> None:
        """Pull Codex rollouts out of a live sandbox and hand them to the run's sink.

        Runs inside the runner's ``finally`` before ``kill()``, so it sees the transcript
        of failed runs too. Every failure here is logged with identifiers only and
        swallowed: capture is diagnostics, never part of the run's effect.
        """
        sink = run_input.rollout_sink
        if sink is None:
            return
        try:
            async with asyncio.timeout(ROLLOUT_CAPTURE_BUDGET_SECONDS):
                capture = await collect_rollouts(
                    sandbox.files,
                    sandbox_id=sandbox_id,
                    redact=_run_secrets(run_input) if secrets is None else secrets,
                )
                await sink(capture)
        except Exception:
            logger.warning(
                "rollout capture failed",
                extra={"sandbox_id": sandbox_id, "execution_key": run_input.execution_key},
                exc_info=True,
            )

    async def control_task(self, *, run_id: str, control: dict[str, Any]) -> bool:
        handle = self._task_handles.get(run_id)
        if handle is None:
            return False
        await handle.send_stdin(json.dumps(control, separators=(",", ":")) + "\n")
        return True

    def _run_env(self, *, sandbox_id: str, run_input: SandboxRunInput) -> dict[str, str]:
        envs = {
            "TIN_EXECUTION_KEY": run_input.execution_key,
            "TIN_SANDBOX_ID": sandbox_id,
            "TIN_CANONICAL_URL": run_input.canonical_url,
            "TIN_CANONICAL_AUTH_HEADER": run_input.canonical_auth_header,
            "TIN_CANONICAL_BRANCH": run_input.canonical_branch,
            "TIN_EPHEMERAL_URL": run_input.ephemeral_url,
            "TIN_EPHEMERAL_AUTH_HEADER": run_input.ephemeral_auth_header,
            "TIN_EPHEMERAL_BRANCH": run_input.ephemeral_branch,
            "NO_PROXY": run_input.no_proxy,
            "no_proxy": run_input.no_proxy,
        }
        if run_input.proxy_url:
            envs.update(
                {
                    "HTTP_PROXY": run_input.proxy_url,
                    "HTTPS_PROXY": run_input.proxy_url,
                    "http_proxy": run_input.proxy_url,
                    "https_proxy": run_input.proxy_url,
                }
            )
        if isinstance(run_input, (SandboxProcedureInput, SandboxTaskInput)) and (
            run_input.api_url is not None or run_input.api_grant is not None
        ):
            if not run_input.isolated or not run_input.api_url or not run_input.api_grant:
                raise ValueError("Codex API execution requires an isolated, run-bound grant")
            envs.update(
                TIN_CODEX_API_URL=run_input.api_url, TIN_CODEX_API_GRANT=run_input.api_grant
            )
            if run_input.api_contract is not None:
                envs["TIN_CODEX_API_CONTRACT"] = json.dumps(run_input.api_contract)
        return envs

    async def is_running(self, sandbox_id: str) -> bool:
        try:
            sandbox = await AsyncSandbox.connect(sandbox_id, api_key=self._api_key)
            return await sandbox.is_running()
        except SandboxNotFoundException:
            return False

    async def kill(self, sandbox_id: str) -> None:
        """Idempotently remove a sandbox left behind by worker or activity failure."""
        try:
            sandbox = await AsyncSandbox.connect(sandbox_id, api_key=self._api_key)
            await self._delete_sandbox(sandbox)
        except SandboxNotFoundException:
            await self._observe_sandbox(None, sandbox_id=sandbox_id, absent=True)
            return
        except SandboxException as exc:
            # A concurrent kill (two Stops, or Stop racing activity cleanup) already started
            # deletion; E2B answers 409. That deletion records its own observation.
            if not _being_deleted(exc):
                raise

    async def _observe_sandbox(self, sandbox, *, sandbox_id=None, ended=False, absent=False):
        if self._usage_database is None:
            return
        try:
            async with asyncio.timeout(3):
                info = await sandbox.get_info() if sandbox is not None else None
                await observe_sandbox(
                    self._usage_database,
                    sandbox.sandbox_id if sandbox is not None else sandbox_id,
                    info=info,
                    ended=ended,
                    absent=absent,
                )
        except Exception:
            # Observability cannot strand a paid sandbox or undo successful deletion.
            # Missing observations are a visible coverage gap, never invented zero usage.
            logger.warning("Sandbox usage observation unavailable")

    async def _delete_sandbox(self, sandbox):
        try:
            await self._observe_sandbox(sandbox)
        finally:
            killed = await sandbox.kill()
        if self._usage_database is not None:
            await self._observe_sandbox(
                None, sandbox_id=sandbox.sandbox_id, ended=killed is True, absent=killed is False
            )

    async def _find(self, execution_key: str, *, template: str | None = None) -> str | None:
        paginator = AsyncSandbox.list(
            SandboxQuery(metadata={"execution_key": execution_key}),
            limit=10,
            api_key=self._api_key,
        )
        items = await paginator.next_items(api_key=self._api_key)
        for item in items:
            try:
                sandbox = await AsyncSandbox.connect(item.sandbox_id, api_key=self._api_key)
                if not await sandbox.is_running():
                    continue
            except SandboxNotFoundException:
                continue
            recorded = (getattr(item, "metadata", None) or {}).get("template")
            if template is not None and recorded is not None and recorded != template:
                raise RuntimeError("a running sandbox for this execution uses a different template")
            return item.sandbox_id
        return None


async def collect_rollouts(
    files: Any, *, sandbox_id: str, redact: tuple[str, ...]
) -> RolloutCapture:
    """Bounded walk of the Codex sessions tree, returning redacted rollout files.

    The tree is ``sessions/YYYY/MM/DD/rollout-*.jsonl``; a breadth-first walk with
    ``depth=1`` listings keeps every step small and stubbable. Files beyond the caps are
    recorded as metadata only, and a failing read never hides the other files.
    """
    error: str | None = None
    entries: list[Any] = []
    pending: list[tuple[str, int]] = [(CODEX_SESSIONS_DIR, 0)]
    lists = 0
    while pending and lists < ROLLOUT_MAX_DIR_LISTS:
        directory, depth = pending.pop(0)
        lists += 1
        try:
            listed = await files.list(
                directory, depth=1, request_timeout=ROLLOUT_LIST_TIMEOUT_SECONDS
            )
        except NotFoundException:
            if depth == 0:
                return RolloutCapture(sandbox_id=sandbox_id, files=())
            continue
        for entry in listed:
            if entry.type == FileType.DIR:
                if depth + 1 < ROLLOUT_MAX_DEPTH:
                    pending.append((entry.path, depth + 1))
            elif entry.type == FileType.FILE and parse_rollout_filename(entry.name):
                entries.append(entry)
    entries.sort(key=lambda entry: entry.name)
    skipped = max(0, len(entries) - ROLLOUT_MAX_FILES)
    collected: list[RolloutFile] = []
    total = 0
    for entry in entries[:ROLLOUT_MAX_FILES]:
        parsed = parse_rollout_filename(entry.name)
        thread_id = parsed[1] if parsed else None
        size = int(entry.size or 0)
        if size > ROLLOUT_FILE_MAX_BYTES or total + size > ROLLOUT_TOTAL_MAX_BYTES:
            if size <= ROLLOUT_FILE_MAX_BYTES:
                skipped += 1
            collected.append(
                RolloutFile(
                    path=entry.path,
                    filename=entry.name,
                    thread_id=thread_id,
                    content=b"",
                    size_bytes=size,
                    truncated=True,
                )
            )
            continue
        try:
            raw = await files.read(
                entry.path, format="bytes", request_timeout=ROLLOUT_READ_TIMEOUT_SECONDS
            )
        except Exception as exc:
            error = type(exc).__name__
            continue
        content = bytes(raw)
        truncated = len(content) > ROLLOUT_FILE_MAX_BYTES
        if truncated:
            content = content[:ROLLOUT_FILE_MAX_BYTES]
        total += len(content)
        redacted, redactions = redact_rollout(content, redact)
        collected.append(
            RolloutFile(
                path=entry.path,
                filename=entry.name,
                thread_id=thread_id,
                content=redacted,
                size_bytes=max(size, len(content)),
                truncated=truncated,
                redactions=redactions,
            )
        )
    return RolloutCapture(
        sandbox_id=sandbox_id, files=tuple(collected), skipped=skipped, error=error
    )


def _run_secrets(run_input: SandboxRunInput) -> tuple[str, ...]:
    values = sandbox_secrets(
        canonical_auth_header=run_input.canonical_auth_header,
        ephemeral_auth_header=run_input.ephemeral_auth_header,
        proxy_url=run_input.proxy_url,
        run_tools_grant=getattr(run_input, "run_tools_grant", None),
        extra=run_input.redact
        + ((run_input.api_grant,) if getattr(run_input, "api_grant", None) else ())
        + ((run_input.intel_grant,) if getattr(run_input, "intel_grant", None) else ()),
    )

    # Explicit secrets include short payment security codes.
    return tuple(dict.fromkeys((*values, *(value for value in run_input.redact if value))))


# Codex names the files it wrote by their sandbox paths, often as Markdown links. Founders know
# them by their project path, and a sandbox link leads nowhere.
SANDBOX_LINK = re.compile(r"\[([^\]\n]+)\]\(/home/user/(?:project|state)/([^)\s]+)\)")
SANDBOX_PATH = re.compile(r"/home/user/(?:project|state)/")


def _redact(value: str, secrets: tuple[str, ...]) -> str:
    """Sandbox text as founders read it: secrets removed, files named by their project path."""
    value = SANDBOX_PATH.sub("", SANDBOX_LINK.sub(r"\1 (\2)", value))
    return redact_text(value, secrets)[0]


DIAGRAM_REVIEW_VALIDATORS = frozenset(
    {"tin-diagram.reviewed.v1", "tin-diagram.branded.v1", "tin-diagram.branded.v2"}
)


def _procedure_result(
    result: CommandResult, run_input: SandboxProcedureInput, secrets: tuple[str, ...]
) -> SandboxProcedureResult:
    """The procedure's result from its complete stdout, redacted with the run's secrets."""
    commit_sha: str | None = None
    payload: dict[str, Any] | None = None
    for line in result.stdout.splitlines():
        if line.startswith("TIN_PROCEDURE_COMMIT_SHA="):
            commit_sha = line.partition("=")[2]
        elif line.startswith("TIN_PROCEDURE_RESULT="):
            raw = base64.b64decode(line.partition("=")[2], validate=True)
            value = json.loads(raw)
            if isinstance(value, dict):
                payload = value
    if not commit_sha or payload is None:
        raise RuntimeError("sandbox completed without a valid procedure result")
    summary = payload.get("summary")
    message = payload.get("message")
    if not isinstance(summary, str) or not summary.strip():
        raise RuntimeError("sandbox procedure result has no summary")
    if not isinstance(message, str) or not message.strip():
        raise RuntimeError("sandbox procedure result has no message")
    return SandboxProcedureResult(
        ephemeral_commit_sha=commit_sha,
        summary=_redact(summary.strip()[:1000], secrets),
        message=_redact(message.strip()[:32000], secrets),
        diagram_review=(
            payload.get("diagram_review")
            if run_input.context.get("output", {}).get("validator") in DIAGRAM_REVIEW_VALIDATORS
            else None
        ),
    )


def _line_reader(
    run_input: SandboxProcedureInput, seen: dict[str, int]
) -> Callable[[str], Awaitable[None]]:
    """Handle one complete controller stdout line and count it, so a follower resumes after it."""

    async def receive_line(line: str) -> None:
        seen["lines"] += 1
        # Only the isolated controller can write this stream. Legacy sandbox output
        # and worker-authored rollouts are never admitted as trusted accounting.
        if not run_input.isolated:
            return
        if line.startswith("TIN_CODEX_USAGE="):
            value = json.loads(line.partition("=")[2])
            if not isinstance(value, dict) or value.get("source") != "isolated_codex_controller":
                raise RuntimeError("invalid isolated controller observation")
            assert run_input.usage_sink is not None
            await run_input.usage_sink(value)
        elif line.startswith("TIN_CODEX_PROGRESS="):
            await _deliver_progress(line.partition("=")[2], run_input)
        else:
            _deliver_cause(line, run_input)

    return receive_line


def _deliver_cause(line: str, run_input: SandboxProcedureInput | SandboxTaskInput) -> None:
    """Why the controller says the run failed, as its code. A malformed line is dropped."""
    if not line.startswith(FAILURE_LINE) or run_input.cause_sink is None:
        return
    try:
        value = json.loads(line.removeprefix(FAILURE_LINE))
    except ValueError:
        return
    if isinstance(value, dict) and isinstance(value.get("code"), str):
        run_input.cause_sink(value["code"])


async def _until_detached(work, run_input: SandboxProcedureInput, seen, handle=None):
    """Await the procedure's outcome, unless Tin's worker stops first: then let go of it.

    Letting go disconnects from the command without killing it (E2B keeps a background
    command running without its client) and raises ProcedureDetached with the lines handled.
    """
    if run_input.detach_when is None:
        return await work
    task = asyncio.ensure_future(work)
    stop = asyncio.ensure_future(run_input.detach_when())
    try:
        await asyncio.wait({task, stop}, return_when=asyncio.FIRST_COMPLETED)
        if task.done():
            return task.result()
    finally:
        stop.cancel()
        if not task.done():
            task.cancel()
            with suppress(BaseException):
                await task
    if handle is not None:
        with suppress(Exception):
            await handle.disconnect()
    raise ProcedureDetached(seen["lines"])


async def _deliver_progress(encoded: str, run_input: SandboxProcedureInput) -> None:
    """Narration is display text, not accounting: drop malformed frames, never fail."""
    sink = getattr(run_input, "progress_sink", None)
    if sink is None:
        return
    try:
        value = json.loads(encoded)
    except ValueError:
        return
    text = value.get("text") if isinstance(value, dict) else None
    if not isinstance(text, str) or not text.strip():
        return
    try:
        await sink(_redact(text[:PROGRESS_MAX_CHARS], _run_secrets(run_input)))
    except Exception:
        logger.warning(
            "procedure progress update failed",
            extra={"execution_key": run_input.execution_key},
            exc_info=True,
        )


def _task_event(line: str) -> SandboxTaskEvent | None:
    if not line.startswith("TIN_TASK_EVENT="):
        return None
    encoded = line.partition("=")[2]
    try:
        raw = base64.b64decode(encoded, validate=True)
        payload = json.loads(raw)
    except (ValueError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    sequence = payload.get("sequence")
    kind = payload.get("kind")
    message = payload.get("message")
    if (
        not isinstance(sequence, int)
        or sequence < 1
        or not isinstance(kind, str)
        or not kind
        or not isinstance(message, str)
        or not message.strip()
    ):
        return None
    return SandboxTaskEvent(
        sequence=sequence,
        kind=kind[:80],
        message=message.strip()[:1000],
    )
