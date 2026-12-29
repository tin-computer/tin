"""Tin-owned E2B launcher, uploaded from the installed worker; Python stdlib only.

Only --worker imports customer code, after network isolation and a UID drop.
No customer output or exception is a controller command or product log.
"""

from __future__ import annotations

import asyncio
import base64
import importlib.machinery
import importlib.util
import inspect
import json
import os
import pwd
import resource
import runpy
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path("/home/user/project")
CONTROL = Path("/root/tin-code")
PYTHON = "/opt/tin-lite/metadata-venv/bin/python"
# A 1,000,000-byte artifact (workflow_code.MAX_OUTPUT_BYTES) with every byte JSON-escaped.
MAX_RESULT = 1_000_000 * 6 + 2048
# One bridge message either way. The largest replies are a 1,000,000-byte file read as base64
# (about 1.34 MB) and a 1,000,000-byte model or service response; requests are re-encoded as
# ASCII JSON on their way out, which can triple non-ASCII text. Must match
# e2b_runtime.CODE_BRIDGE_MAX_BYTES.
MAX_RPC = 4_000_000
FILE_CALLS = 256
SERVICE_CALLS = 128
# How long the author's side waits for one reply; the worker sets it to its execution window.
_reply_seconds = 60
SOCKET = "/run/tin-code-model.sock"
SERVICE_ERROR_EXIT = 3
"""Exit status when authored code let a service error from the bridge escape.

Only that fact crosses back, so the host may report its own stored error for the run; any
other failure keeps the generic status. Must match e2b_runtime.SERVICE_ERROR_EXIT.
"""


class ServiceError(ValueError):
    """A service error Tin handed to authored code, as the documented ValueError.

    `code` names Tin's refusal kind (for example `query_error`); `provider_error` is what the
    provider said when it refused: {provider, status, type, code, message}, redacted.
    """

    def __init__(self, message, code=None, provider_error=None):
        super().__init__(message)
        self.code, self.provider_error = code, provider_error


class ServiceErrorEscaped(Exception):
    """Authored code let a ServiceError escape; the runner exits with SERVICE_ERROR_EXIT."""


class Models:
    async def generate(self, *, route, step, instructions, data, output_schema=None):
        return await asyncio.to_thread(
            self._call,
            {
                "route": route,
                "step": step,
                "instructions": instructions,
                "data": data,
                "output_schema": output_schema,
            },
        )

    def _call(self, request):
        raw = json.dumps(request, ensure_ascii=False, allow_nan=False).encode() + b"\n"
        if len(raw) > MAX_RPC:
            raise ValueError("Model request exceeds its bound.")
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(_reply_seconds)
            client.connect(SOCKET)
            client.sendall(raw)
            response = json.loads(client.makefile("rb").readline(MAX_RPC + 1))
        if response.get("error"):
            if request.get("kind") == "file":
                if response["error"] == "file_not_found":
                    section = request.get("section")
                    raise FileNotFoundError(
                        f"{request['path']} {section}" if section else request["path"]
                    )
                raise ValueError(response["error"].replace("_", " "))
            if request.get("kind") == "service":
                raise ServiceError(
                    response["error"], response.get("code"), response.get("provider_error")
                )
            raise ValueError(response["error"])
        return response["result"]


class Files(Models):
    """Read a pinned project snapshot through Tin's protected, read-only bridge."""

    def read_text(self, path):
        encoded = self._call({"kind": "file", "operation": "read_text", "path": path})
        return base64.b64decode(encoded, validate=True).decode("utf-8")

    def read_bytes(self, path):
        encoded = self._call({"kind": "file", "operation": "read_bytes", "path": path})
        return base64.b64decode(encoded, validate=True)

    def glob(self, pattern):
        return self._call({"kind": "file", "operation": "glob", "path": pattern})

    def read_section(self, heading):
        """One owned section of project memory, such as "### Code map", from wiki/INDEX.md.

        Found where its workflow wrote it, without reading the whole index.
        """
        encoded = self._call(
            {
                "kind": "file",
                "operation": "read_section",
                "path": "wiki/INDEX.md",
                "section": heading,
            }
        )
        return base64.b64decode(encoded, validate=True).decode("utf-8")


class Context(dict):
    models = Models()
    files = Files()

    class Services(Models):
        async def call(self, *, service, step, operation, arguments=None):
            return await asyncio.to_thread(
                self._call,
                {
                    "kind": "service",
                    "payload": {
                        "service": service,
                        "step": step,
                        "operation": operation,
                        "arguments": arguments or {},
                    },
                },
            )

        async def request(self, *, service, step, path, method="GET", params=None, body=None):
            return await self.call(
                service=service,
                step=step,
                operation="http.request",
                arguments={
                    "method": method,
                    "path": path,
                    "params": params or {},
                    "body": body,
                },
            )

    services = Services()


def managed_process(command, timeout):
    """Bridge bounded local IPC through the protected E2B control channel.

    The author UID can ask for model calls, but never gets an E2B/Tin/provider key.
    Only a fixed notification reaches stdout; payloads stay in protected files.
    """
    deadline = time.monotonic() + timeout
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(SOCKET)
        os.chown(SOCKET, 0, pwd.getpwnam("tin-work").pw_gid)
        os.chmod(SOCKET, 0o660)
        server.listen(4)
        server.settimeout(0.1)
        with subprocess.Popen(  # noqa: S603 — trusted UID-drop command
            command,
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as process:
            service_calls = 0
            file_calls = 0
            try:
                while process.poll() is None:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("code execution timed out")
                    try:
                        client, _ = server.accept()
                    except TimeoutError:
                        continue
                    with client:
                        client.settimeout(min(2, max(0.01, deadline - time.monotonic())))
                        raw = client.makefile("rb").readline(MAX_RPC + 1)
                        if len(raw) > MAX_RPC or not raw.endswith(b"\n"):
                            raise ValueError("invalid code bridge request envelope")
                        request = json.loads(raw)
                        if isinstance(request, dict) and request.get("kind") == "file":
                            file_calls += 1
                        else:
                            service_calls += 1
                        if file_calls > FILE_CALLS or service_calls > SERVICE_CALLS:
                            raise ValueError("code bridge call limit exceeded")
                        (CONTROL / "request.json").write_text(json.dumps(request), encoding="utf-8")
                        print("TIN_MODEL_REQUEST", flush=True)
                        reply = CONTROL / "response.json"
                        while not reply.exists():
                            if time.monotonic() >= deadline:
                                raise TimeoutError("model request timed out")
                            time.sleep(0.02)
                        response = reply.read_bytes()
                        reply.unlink()
                        if len(response) > MAX_RPC:
                            raise ValueError("model response exceeds its bound")
                        client.sendall(response + b"\n")
                if process.returncode == SERVICE_ERROR_EXIT:
                    raise ServiceErrorEscaped
                if process.returncode:
                    raise RuntimeError("code worker failed")
            finally:
                if process.poll() is None:
                    process.kill()


def worker():
    # -I -S excludes user sites and installed dependencies; only stdlib and package files.
    resource.setrlimit(resource.RLIMIT_AS, (256 * 1024 * 1024,) * 2)
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_RESULT,) * 2)
    resource.setrlimit(resource.RLIMIT_NOFILE, (64,) * 2)
    resource.setrlimit(resource.RLIMIT_NPROC, (16,) * 2)
    context = json.loads(Path("/run/tin-code-context.json").read_bytes())
    timeout = context["timeout_seconds"]
    resource.setrlimit(resource.RLIMIT_CPU, (timeout, timeout))
    # A model call may take most of the window; the controller enforces the deadline itself.
    global _reply_seconds
    _reply_seconds = max(60, timeout)
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    namespace = runpy.run_path(str(ROOT / context["entrypoint"]))
    ctx = Context(context["context"]) if context.get("model_client") else context["context"]
    try:
        result = namespace["run"](ctx, context["inputs"])
        if inspect.isawaitable(result):
            result = asyncio.run(result)
    except ServiceError:
        raise ServiceErrorEscaped from None
    raw = json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(raw) > MAX_RESULT:
        raise ValueError("result too large")
    (ROOT / "_tin_result.json").write_bytes(raw)


def controller():
    if os.geteuid() != 0 or sys.version_info[:3] != (3, 12, 8):
        raise RuntimeError("code runtime version or identity mismatch")
    # The existing image's protected helper owns UID separation and whole-UID cleanup.
    guard = Path("/opt/tin-lite/sandbox_guard.py")
    if not guard.exists():
        guard = Path("/opt/tin-lite/isolated-procedure")  # Images built before 2026-12-24.
    loader = importlib.machinery.SourceFileLoader("tin_isolation", str(guard))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    isolation = importlib.util.module_from_spec(spec)
    loader.exec_module(isolation)
    isolation.protect_runtime()
    packet = json.loads((CONTROL / "packet.json").read_bytes())
    ROOT.mkdir(exist_ok=True)
    # A bounded scratch filesystem prevents an untrusted loop filling the sandbox disk.
    subprocess.run(  # noqa: S603 — fixed trusted launcher, isolated author UID
        ["/usr/bin/mount", "-t", "tmpfs", "-o", "size=16m,nosuid,nodev", "tmpfs", str(ROOT)],
        check=True,
        capture_output=True,
    )
    try:
        for name, content in packet["files"].items():
            destination = ROOT / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(content, encoding="utf-8")
        context = {
            key: packet[key] for key in ("entrypoint", "timeout_seconds", "context", "inputs")
        }
        context["model_client"] = packet.get("model_client", False)
        Path("/run/tin-code-context.json").write_text(json.dumps(context), encoding="utf-8")
        Path("/run/tin-code-context.json").chmod(0o444)
        # Worker must be able to read this trusted launcher, but cannot replace it.
        script = Path("/run/tin-code-runner.py")
        script.write_bytes(Path(__file__).read_bytes())
        script.chmod(0o444)
        isolation.prepare()
        try:
            command = [
                "/usr/bin/unshare",
                "--net",
                *isolation.worker_command(PYTHON, "-I", "-S", str(script), "--worker"),
            ]
            if context["model_client"]:
                managed_process(command, packet["timeout_seconds"])
            else:
                subprocess.run(  # noqa: S603 — fixed trusted launcher, isolated author UID
                    command,
                    cwd=ROOT,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=packet["timeout_seconds"],
                    check=True,
                )
        finally:
            isolation.freeze()
        result = ROOT / "_tin_result.json"
        if result.stat().st_size > MAX_RESULT:
            raise ValueError("result too large")
        (CONTROL / "result.json").write_bytes(result.read_bytes())
    finally:
        subprocess.run(  # noqa: S603 — fixed trusted mount point
            ["/usr/bin/umount", str(ROOT)], check=True, capture_output=True
        )


if __name__ == "__main__":
    try:
        worker() if sys.argv[1:] == ["--worker"] else controller()
    except ServiceErrorEscaped:
        raise SystemExit(SERVICE_ERROR_EXIT) from None
    except BaseException:
        # Do not propagate customer exceptions/source/terminal output to trusted logs.
        raise SystemExit("Code workflow failed or exceeded its execution limits.") from None
