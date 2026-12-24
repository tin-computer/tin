#!/usr/bin/env python3
"""Root-owned boundary between a run's trusted controller and the agent's worker user.

The controller holds the run's grants; whatever an agent harness executes runs as tin-work. No
worker-controlled command runs as the controller, including verification. This helper never
implements model authentication.
"""

from __future__ import annotations

import json
import os
import pwd
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

WORKER = "tin-work"
CONTROLLER = "user"
ROOTS = (Path("/home/user/project"), Path("/home/user/state"))
EXEC_URL = "ws://127.0.0.1:8788"
# Per workspace root, counting directories and the .git objects of the pinned commit:
# a repository snapshot of 100,000 files (repository_limits) needs about 2.2x that.
MAX_ENTRIES = 400_000
STUDIO_CONFIG = Path("/home/user/.tin-lite/studio-worker.json")
PROXY_CONFIG = Path("/home/user/.tin-lite/proxy-worker.json")
PROXY_KEYS = frozenset(
    {"HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "NO_PROXY", "no_proxy"}
)
# The controller's programs: root's, so nothing a run starts can change what the next step runs.
TRUSTED_FILES = (
    "sandbox_guard.py",
    "boundary.py",
    "procedure.py",
    "procedure_brief.py",
    "procedure_result.py",
    "pull_request.py",
    "harness.py",
    "harness_codex.py",
    "harness_antigravity.py",
    "task.py",
    "codex_usage.py",
    "codex_api_config.py",
    "common.sh",
)
# Another agent harness (Tin's agent_harness): Google's Antigravity CLI, pinned in the image.
AGENT_CONFIG = Path("/home/user/.tin-lite/agent-worker.json")
AGENT_BINARY = Path("/usr/local/bin/agy")
AGENT_VERSION = "1.5.16"
AGENT_HOME = Path("/home/tin-work")
# The worker's own folder, whichever harness runs: notes, downloads and screenshots.
AGENT_SCRATCH = AGENT_HOME / "scratch"
AGENT_SKILLS = Path("/home/user/.agents/skills")
AGENT_REQUIRED = frozenset(
    {"GEMINI_API_KEY", "GOOGLE_GEMINI_BASE_URL", "TIN_AGENT_MODEL", "TIN_AGENT_SCHEMA"}
)
AGENT_OPTIONAL = frozenset(
    {"TIN_RUN_TOOLS_URL", "TIN_RUN_TOOLS_GRANT", "TIN_RUN_ID", "TIN_AGENT_STATE_DIR"}
)
# Daily intelligence's judges (Tin's intel_judge): the run's snapshot, loaded by the CLI as the
# worker into a file only root can change, and the run's intel grant for the CLI's writes.
INTEL_CONFIG = Path("/home/user/.tin-lite/intel-worker.json")
INTEL_INPUT = Path("/home/user/.tin-lite/intel-input.jsonl.gz")
INTEL_BINARY = Path("/usr/local/bin/intel")
INTEL_DIR = Path("/opt/tin-intel")
INTEL_DB = INTEL_DIR / "day.db"
INTEL_VERSION = "2"
INTEL_MAX_INPUT = 64 * 1024 * 1024
SQLITE_SHELL = Path("/usr/bin/sqlite3")
INTEL_KEYS = frozenset({"INTEL_DB", "INTEL_URL", "INTEL_GRANT", "INTEL_SCOPE", "INTEL_DAY"})
# The harness's own telemetry and self-update hosts, and Gemini itself, go direct instead of
# through the run's proxy, so the egress fence refuses them: the harness reaches Gemini only
# through Tin's relay, reports nothing to Google and never replaces its pinned binary.
AGENT_FENCED_HOSTS = (
    "play.googleapis.com",
    "generativelanguage.googleapis.com",
    "antigravity-cli-auto-updater-974169037036.us-central1.run.app",
)


class Refused(RuntimeError):
    """A refusal the controller tells apart by exit status (boundary.GUARD_REFUSALS)."""

    status = 1


class WorkspaceBusy(Refused):
    status = 81


class WorkspaceTooLarge(Refused):
    status = 82


class WorkspaceUnsafe(Refused):
    status = 83


class VerificationFailed(Refused):
    status = 84


def trusted_config(path: Path, label: str) -> dict | None:
    """A small JSON file only the controller can have written, or None when absent."""
    if not path.exists():
        return None
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_uid != pwd.getpwnam(CONTROLLER).pw_uid
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_size > 8192
    ):
        raise RuntimeError(f"invalid trusted {label} configuration")
    value = json.loads(path.read_text())
    if not isinstance(value, dict) or any(
        not isinstance(v, str) or not v or "\x00" in v or "\n" in v for v in value.values()
    ):
        raise RuntimeError(f"invalid trusted {label} configuration")
    return value


def studio_environment() -> list[str]:
    """Delegate only this run's bounded voice capability, never model/storage auth."""
    value = trusted_config(STUDIO_CONFIG, "Studio")
    if value is None:
        return []
    if set(value) != {"TIN_RUN_TOOLS_URL", "TIN_RUN_TOOLS_GRANT"}:
        raise RuntimeError("invalid Studio voice capability")
    if not value["TIN_RUN_TOOLS_URL"].startswith("https://"):
        raise RuntimeError("Studio voice requires HTTPS")
    return [f"{key}={value[key]}" for key in sorted(value)]


def intel_environment() -> list[str]:
    """This run's intel CLI settings: the read-only day file and the run's intel grant, which
    writes only this run's stories and brief and expires with the run."""
    value = trusted_config(INTEL_CONFIG, "intel")
    if value is None:
        return []
    if (
        set(value) != INTEL_KEYS
        or value["INTEL_DB"] != str(INTEL_DB)
        or not value["INTEL_URL"].startswith("https://")
        or not value["INTEL_URL"].rstrip("/").endswith("/internal/run-tools/intel")
        or value["INTEL_SCOPE"] not in {"world", "client"}
        or len(value["INTEL_DAY"]) != 10
        or not value["INTEL_DAY"].replace("-", "").isdecimal()
    ):
        raise RuntimeError("invalid intel configuration")
    return [f"{key}={value[key]}" for key in sorted(value)]


def intel_load() -> None:
    """Load the run's snapshot into /opt/tin-intel/day.db, root:root 0444.

    The CLI parses the controller's file as the worker, with no network settings, from a
    private copy; root then installs the result where the worker can read and not change it.
    """
    info = INTEL_INPUT.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_uid != pwd.getpwnam(CONTROLLER).pw_uid
        or not 0 < info.st_size <= INTEL_MAX_INPUT
    ):
        raise RuntimeError("invalid intel input")
    worker = pwd.getpwnam(WORKER)
    work = Path(tempfile.mkdtemp(prefix="tin-intel-"))
    try:
        os.chown(work, worker.pw_uid, worker.pw_gid)
        os.chmod(work, 0o700)
        source = work / "input.jsonl.gz"
        shutil.copyfile(INTEL_INPUT, source, follow_symlinks=False)
        os.chown(source, worker.pw_uid, worker.pw_gid)
        os.chmod(source, 0o400)
        built = work / "day.db"
        subprocess.run(  # noqa: S603 — the fixed CLI, after setpriv, without network settings
            [
                "/usr/bin/setpriv",
                f"--reuid={WORKER}",
                f"--regid={WORKER}",
                "--init-groups",
                "--no-new-privs",
                "--bounding-set=-all",
                "/usr/bin/env",
                "-i",
                "PATH=/usr/local/bin:/usr/bin:/bin",
                "LANG=C.UTF-8",
                "HOME=/home/tin-work",
                str(INTEL_BINARY),
                "load",
                "--input",
                str(source),
                "--db",
                str(built),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=300,
            check=True,
        )
        info = built.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != worker.pw_uid:
            raise RuntimeError("the intel CLI did not build the day file")
        INTEL_DIR.mkdir(mode=0o755, exist_ok=True)
        os.chown(INTEL_DIR, 0, 0)
        os.chmod(INTEL_DIR, 0o755)  # noqa: S103 — readable, never writable, day file
        staged = INTEL_DIR / ".day.db.tmp"
        staged.unlink(missing_ok=True)
        with open(built, "rb") as reader, open(staged, "xb") as writer:
            shutil.copyfileobj(reader, writer)
        os.chown(staged, 0, 0)
        os.chmod(staged, 0o444)
        os.replace(staged, INTEL_DB)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def check_intel() -> str:
    """The image carries the pinned intel CLI, SQLite with FTS5, and no sqlite3 shell."""
    info = INTEL_BINARY.lstat()
    if info.st_uid != 0 or not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o755:
        raise RuntimeError("the intel CLI is not protected")
    version = subprocess.check_output(  # noqa: S603 — the fixed pinned CLI
        [str(INTEL_BINARY), "--version"],
        text=True,
        env={"PATH": "/usr/bin:/bin", "HOME": "/root"},
        timeout=30,
    )
    if version.strip() != INTEL_VERSION:
        raise RuntimeError("isolated runtime requires the pinned intel CLI")
    import sqlite3

    sqlite3.connect(":memory:").execute("CREATE VIRTUAL TABLE t USING fts5(x)")
    if SQLITE_SHELL.exists():
        raise RuntimeError("the isolated image must not carry the sqlite3 shell")
    return f"TIN_INTEL_READY_V1 {INTEL_VERSION}"


def proxy_environment() -> list[str]:
    """This run's forward-proxy grant, so commands can reach public pages through it."""
    value = trusted_config(PROXY_CONFIG, "proxy")
    if value is None:
        return []
    if set(value) != PROXY_KEYS or not value["HTTPS_PROXY"].startswith("https://"):
        raise RuntimeError("invalid run proxy")
    return [f"{key}={value[key]}" for key in sorted(value)]


def protect_runtime() -> None:
    # E2B's finalization recursively makes /usr/local world-writable *after* image
    # build steps. Harden at runtime, before starting any author process. Never follow
    # symlinks out of this exact installation tree.
    for parent, directories, files in os.walk("/usr/local", followlinks=False):
        for path in (Path(parent), *(Path(parent) / name for name in directories + files)):
            info = path.lstat()
            if info.st_mode & 0o022 and (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                os.chmod(path, stat.S_IMODE(info.st_mode) & ~0o022)


def agent_values() -> dict[str, str]:
    """This run's harness settings, written only by the controller. The model grant in it is
    the run's: it expires with the run, buys only its pinned model and stops at its ceiling."""
    value = trusted_config(AGENT_CONFIG, "agent")
    if value is None or not AGENT_REQUIRED <= set(value) <= AGENT_REQUIRED | AGENT_OPTIONAL:
        raise RuntimeError("invalid agent configuration")
    url = value["GOOGLE_GEMINI_BASE_URL"]
    if (
        not url.startswith("https://")
        or "/internal/agent-api/" not in url
        or not url.endswith("/gemini")
    ):
        raise RuntimeError("invalid agent model route")
    model = value["TIN_AGENT_MODEL"]
    if not model.startswith("gemini-") or not all(c.isalnum() or c in ".-" for c in model):
        raise RuntimeError("invalid agent model")
    schema = Path(value["TIN_AGENT_SCHEMA"])
    if schema.parent != Path("/home/user/.agents") or not schema.is_file():
        raise RuntimeError("invalid agent result schema")
    if ("TIN_RUN_TOOLS_URL" in value) != ("TIN_RUN_TOOLS_GRANT" in value) or not value.get(
        "TIN_RUN_TOOLS_URL", "https://"
    ).startswith("https://"):
        raise RuntimeError("invalid agent run tools")
    if value.get("TIN_AGENT_STATE_DIR", "/home/user/project") not in {
        "/home/user/project",
        "/home/user/state",
    }:
        raise RuntimeError("invalid agent state directory")
    return value


def prepare_agent(value: dict[str, str], *, resume: bool = False) -> None:
    """The worker's harness home: settings, Tin's skills (read-only) and the run's tools.

    A resumed harness gets them afresh: the worker owns the directory they sit in, so what
    the first one left there is replaced, not trusted."""
    worker = pwd.getpwnam(WORKER)
    config = AGENT_HOME / ".gemini" / "config"
    cli = AGENT_HOME / ".gemini" / "antigravity-cli"
    for path in (AGENT_HOME / ".gemini", config, cli, AGENT_HOME / "scratch"):
        if path.is_symlink():
            raise RuntimeError("agent home is not a directory")
        path.mkdir(parents=True, exist_ok=True)
        os.chown(path, worker.pw_uid, worker.pw_gid)
        os.chmod(path, 0o755)  # noqa: S103 — the worker's own harness home
    skills = config / "skills"
    if resume and (skills.is_symlink() or skills.is_file()):
        skills.unlink()
    elif resume and skills.is_dir():
        shutil.rmtree(skills)
    if skills.exists() or skills.is_symlink():
        raise RuntimeError("agent skills already exist")
    # A copy the worker can read and not change: instructions are Tin's, not the agent's.
    shutil.copytree(AGENT_SKILLS, skills, symlinks=False)
    for parent, _directories, files in os.walk(skills):
        os.chown(parent, 0, 0)
        os.chmod(parent, 0o755)  # noqa: S103 — readable, never writable, instructions
        for name in files:
            os.chown(Path(parent) / name, 0, 0)
            os.chmod(Path(parent) / name, 0o644)
    settings = {
        "modelProvider": "gemini",
        "toolPermission": "always-proceed",
        "allowNonWorkspaceAccess": True,
        "enableTerminalSandbox": False,
    }
    servers = {}
    if "TIN_RUN_TOOLS_URL" in value:
        servers["tin-run"] = {
            "serverUrl": value["TIN_RUN_TOOLS_URL"],
            "headers": {"Authorization": f"Bearer {value['TIN_RUN_TOOLS_GRANT']}"},
            "timeoutSeconds": 300,
        }
    for path, content in (
        (cli / "settings.json", settings),
        (config / "mcp_config.json", {"mcpServers": servers}),
    ):
        path.write_text(json.dumps(content))
        os.chown(path, worker.pw_uid, worker.pw_gid)
        os.chmod(path, 0o600)


def agent_command(value: dict[str, str], conversation: str | None = None) -> list[str]:
    state = value.get("TIN_AGENT_STATE_DIR", "/home/user/project")
    command = [
        str(AGENT_BINARY),
        *(["--conversation", conversation] if conversation else []),
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--model",
        value["TIN_AGENT_MODEL"],
        "--dangerously-skip-permissions",
        "--json-schema",
        value["TIN_AGENT_SCHEMA"],
    ]
    for directory in (state, "/home/user/repos", str(AGENT_HOME / "scratch")):
        if directory != "/home/user/project" and Path(directory).is_dir():
            command += ["--add-dir", directory]
    environment = [
        f"GEMINI_API_KEY={value['GEMINI_API_KEY']}",
        f"GOOGLE_GEMINI_BASE_URL={value['GOOGLE_GEMINI_BASE_URL']}",
        "AGY_CLI_DISABLE_AUTO_UPDATE=true",
        # Google refuses some requests outright (429/503) and bills nothing for them; the
        # relay admits a bounded number of identical retries.
        "AGY_CLI_MODEL_API_MAX_RETRIES=4",
    ]
    if run_id := value.get("TIN_RUN_ID"):
        environment.append(f"TIN_RUN_ID={run_id}")
    return worker_command(*environment, *command, fenced_hosts=AGENT_FENCED_HOSTS)


# How far a process's start may sit from the step's start and still be that step's command:
# the controller timestamps the step when its event arrives, a little after or before the
# harness spawned the process.
STOP_SLACK_SECONDS = 5

STALLED_COMMAND_NOTE = (
    "\n[Tin] This command was still running after {minutes} minutes, so Tin stopped it. A "
    "command that keeps running (a dev server, a watcher, `tail -f`) blocks you until it "
    "exits: start it with IsDaemon, or in the background (`command > "
    "/home/tin-work/scratch/server.log 2>&1 &`), wait until it answers, and stop it when you "
    "have finished.\n"
)


def _processes() -> dict[int, tuple[int, int, int]]:
    """Every process as pid -> (parent pid, owner uid, start time in clock ticks since boot)."""
    found = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            stat_line = (entry / "stat").read_text()
            uid = entry.stat().st_uid
        except OSError:
            continue
        # The command name may hold spaces and parentheses; the fields follow the last ")".
        fields = stat_line.rsplit(")", 1)[1].split()
        found[int(entry.name)] = (int(fields[1]), uid, int(fields[19]))
    return found


def stalled_command_roots(
    processes: dict[int, tuple[int, int, int]],
    agent: int,
    since_ticks: int,
    worker_uid: int,
    slack_ticks: int = 0,
) -> list[int]:
    """The stalled command's process tree root: of the worker processes under the harness
    whose parent started before them, the one that started closest to the command's start
    (`since_ticks`, give or take `slack_ticks` for the time the event took to arrive).

    Only that one: the harness runs every shell command as its own child, subagents' commands
    included, so a process that merely started later belongs to someone else's work. Neither
    the harness nor the servers and shells it started before the command are candidates."""
    lower = since_ticks - slack_ticks
    upper = since_ticks + slack_ticks
    children: dict[int, list[int]] = {}
    for pid, (parent, _uid, _start) in processes.items():
        children.setdefault(parent, []).append(pid)
    candidates = []
    pending = list(children.get(agent, []))
    while pending:
        pid = pending.pop()
        parent, uid, start = processes[pid]
        if (
            uid == worker_uid
            and start >= lower
            and (parent == agent or processes.get(parent, (0, 0, 0))[2] < lower)
        ):
            if start <= upper:
                candidates.append(pid)
            continue
        pending.extend(children.get(pid, []))
    if not candidates:
        return []
    return [min(candidates, key=lambda pid: (abs(processes[pid][2] - since_ticks), pid))]


def _subtree(processes: dict[int, tuple[int, int, int]], root: int) -> list[int]:
    children: dict[int, list[int]] = {}
    for pid, (parent, _uid, _start) in processes.items():
        children.setdefault(parent, []).append(pid)
    tree, pending = [], [root]
    while pending:
        pid = pending.pop()
        tree.append(pid)
        pending.extend(children.get(pid, []))
    return tree


def _write_note_as_worker(pid: int, note: bytes) -> None:
    """Write `note` to the command's standard output as the worker, never as root.

    The worker decides what its fd 1 is; reopening it through /proc as root could write to a
    file the worker may only read. A child that has dropped to the worker opens it with the
    worker's own rights, and writes only to the pipe, socket or terminal the harness reads."""
    worker = pwd.getpwnam(WORKER)
    child = os.fork()
    if child == 0:
        code = 1
        try:
            if os.geteuid() == 0:
                os.setgroups([])
                os.setresgid(worker.pw_gid, worker.pw_gid, worker.pw_gid)
                os.setresuid(worker.pw_uid, worker.pw_uid, worker.pw_uid)
            if os.geteuid() == worker.pw_uid:
                fd = os.open(f"/proc/{pid}/fd/1", os.O_WRONLY | os.O_NONBLOCK | os.O_NOCTTY)
                mode = os.fstat(fd).st_mode
                if stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode) or stat.S_ISCHR(mode):
                    os.write(fd, note)
                    code = 0
                os.close(fd)
        except OSError:
            pass
        finally:
            os._exit(code)
    try:
        os.waitpid(child, 0)
    except ChildProcessError:
        pass


def stop_command(agent: int, since: float, minutes: int) -> int:
    """Stop the command the harness has waited on since `since` (epoch seconds, when its step
    began), and only that command, so its tool
    call returns and the agent carries on. Writes a note to the command's own output first,
    which the harness reads back to the agent. Returns how many processes were stopped."""
    worker_uid = pwd.getpwnam(WORKER).pw_uid
    info = Path(f"/proc/{agent}")
    if info.stat().st_uid != worker_uid or os.readlink(info / "exe") != str(AGENT_BINARY):
        raise RuntimeError("stop-command needs the running agent harness")
    # Process start times count clock ticks since boot; /proc/stat's btime is whole seconds,
    # so measure back from the boot clock instead.
    ago = time.time() - since
    ticks = os.sysconf("SC_CLK_TCK")
    since_ticks = int((time.clock_gettime(time.CLOCK_BOOTTIME) - ago) * ticks)
    processes = _processes()
    roots = stalled_command_roots(
        processes, agent, since_ticks, worker_uid, int(STOP_SLACK_SECONDS * ticks)
    )
    note = STALLED_COMMAND_NOTE.format(minutes=minutes).encode()
    for root in roots:
        _write_note_as_worker(root, note)
    targets = [pid for root in roots for pid in _subtree(processes, root)]
    for sig in (signal.SIGTERM, signal.SIGKILL):
        current = processes if sig == signal.SIGTERM else _processes()
        for pid in targets:
            # The same process (owner and start time), never a reused pid.
            if pid in current and current[pid][1:] == processes[pid][1:] == (
                worker_uid,
                processes[pid][2],
            ):
                try:
                    os.kill(pid, sig)
                except OSError:
                    pass
        if sig == signal.SIGTERM and targets:
            time.sleep(3)
    return len(targets)


def worker_command(*command: str, fenced_hosts: tuple[str, ...] = ()) -> list[str]:
    # An allowlist, not an expanding credential denylist. No broker, storage, provider or
    # integration credential reaches commands or repository build hooks. The only grants
    # are this run's forward-proxy grant and, in Studio, its voice capability.
    return [
        "/usr/bin/setpriv",
        f"--reuid={WORKER}",
        f"--regid={WORKER}",
        "--init-groups",
        "--no-new-privs",
        "--bounding-set=-all",
        "/usr/bin/env",
        "-i",
        "PATH=/usr/local/bin:/usr/bin:/bin",
        "LANG=C.UTF-8",
        "HOME=/home/tin-work",
        "GIT_CONFIG_COUNT=2",
        "GIT_CONFIG_KEY_0=safe.directory",
        "GIT_CONFIG_VALUE_0=/home/user/project",
        "GIT_CONFIG_KEY_1=safe.directory",
        "GIT_CONFIG_VALUE_1=/home/user/state",
        *(
            f"{entry},{','.join(fenced_hosts)}"
            if fenced_hosts and entry.split("=", 1)[0] in {"NO_PROXY", "no_proxy"}
            else entry
            for entry in proxy_environment()
        ),
        *studio_environment(),
        *intel_environment(),
        *command,
    ]


def entries(root: Path):
    """No links/devices/FIFOs: trusted final readers must never follow an author link.

    Called before author execution and after every author process has been killed.
    This is deliberately not a racy attempt to validate an actively changing tree.
    """
    count = 0
    pending = [root]
    while pending:
        path = pending.pop()
        info = path.lstat()
        count += 1
        if count > MAX_ENTRIES:
            raise WorkspaceTooLarge("isolated workspace has too many entries")
        if not stat.S_ISDIR(info.st_mode) and not stat.S_ISREG(info.st_mode):
            raise WorkspaceUnsafe("isolated workspace contains a non-regular path")
        if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
            raise WorkspaceUnsafe("isolated workspace contains a hard-linked file")
        yield path, info
        if stat.S_ISDIR(info.st_mode):
            pending.extend(path.iterdir())


def drop_links(root: Path, worker_uid: int) -> int:
    """Remove the links, sockets and other special files the worker left, so none is followed.

    Only for a tree no worker process can change any more. Dependencies installed in a checkout
    bring links by the thousand, and a finished run is not lost over them: a link is never part
    of a deliverable, and removing one touches only its name, not what it points at. A file the
    worker hard-linked keeps its content as a file of its own.
    """
    changed = count = 0
    pending = [root]
    while pending:
        path = pending.pop()
        info = path.lstat()
        count += 1
        if count > MAX_ENTRIES:
            raise WorkspaceTooLarge("isolated workspace has too many entries")
        if stat.S_ISDIR(info.st_mode):
            pending.extend(path.iterdir())
        elif not stat.S_ISREG(info.st_mode):
            path.unlink()
            changed += 1
        elif info.st_nlink != 1:
            if info.st_uid == worker_uid:
                copy = path.with_name(f".tin-{uuid.uuid4().hex}")
                shutil.copyfile(path, copy, follow_symlinks=False)
                os.chmod(copy, stat.S_IMODE(info.st_mode) & 0o777)
                os.replace(copy, path)
            else:
                path.unlink()
            changed += 1
    return changed


def output_size(path: Path) -> int:
    """The size of a file in a workspace, 0 when there is none. Never through a link: the
    worker may still be running, and the controller only needs to know what it would find."""
    root = next((root for root in ROOTS if path != root and path.is_relative_to(root)), None)
    if root is None or ".." in path.parts:
        raise RuntimeError("invalid output path")
    *folders, name = path.relative_to(root).parts
    try:
        top = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return 0
    folder = top
    try:
        folder = _open_below(top, tuple(folders))
        info = os.stat(name, dir_fd=folder, follow_symlinks=False)
        return info.st_size if stat.S_ISREG(info.st_mode) else 0
    except OSError:
        return 0
    finally:
        if folder != top:
            os.close(folder)
        os.close(top)


def prepare() -> None:
    protect_runtime()
    author = pwd.getpwnam(WORKER)
    controller = pwd.getpwnam(CONTROLLER)
    if author.pw_uid == 0 or author.pw_uid == controller.pw_uid:
        raise RuntimeError("isolated workspace needs a distinct unprivileged user")
    os.chmod("/home/user", 0o711)  # noqa: S103 — traverse to explicit shared workspaces only
    for value in (".codex", ".tin-lite"):
        path = Path("/home/user") / value
        path.mkdir(exist_ok=True)
        os.chown(path, controller.pw_uid, controller.pw_gid)
        os.chmod(path, 0o700)
    control_dir = Path("/home/user/.tin-lite/controller")
    control_dir.mkdir(exist_ok=True)
    os.chown(control_dir, controller.pw_uid, controller.pw_gid)
    os.chmod(control_dir, 0o700)
    if AGENT_SCRATCH.is_symlink():
        raise RuntimeError("the worker's scratch folder is not a directory")
    AGENT_SCRATCH.mkdir(parents=True, exist_ok=True)
    os.chown(AGENT_SCRATCH, author.pw_uid, author.pw_gid)
    git_config = Path("/home/user/.gitconfig")
    if git_config.exists():
        os.chmod(git_config, 0o600)
    for root in ROOTS:
        if not root.exists():
            continue
        for path, info in entries(root):
            relative = path.relative_to(root)
            trusted = not relative.parts or relative.parts[0] == ".git"
            owner = controller if trusted else author
            os.chown(path, owner.pw_uid, owner.pw_gid)
            if path == root:
                # The worker can create files, but cannot replace the controller's .git.
                os.chmod(path, 0o1777)  # noqa: S103 — sticky bit protects controller-owned .git
            elif trusted:
                os.chmod(path, 0o755 if stat.S_ISDIR(info.st_mode) else 0o644)
            else:
                os.chmod(
                    path, 0o755 if stat.S_ISDIR(info.st_mode) or info.st_mode & 0o111 else 0o644
                )


def worker_pids() -> list[int]:
    uid = pwd.getpwnam(WORKER).pw_uid
    result = []
    for path in Path("/proc").iterdir():
        if path.name.isdecimal():
            try:
                if path.stat().st_uid == uid:
                    # Zombies cannot change the filesystem and need their parent to reap.
                    if path.joinpath("stat").read_text().rsplit(")", 1)[1].split()[0] != "Z":
                        result.append(int(path.name))
            except (FileNotFoundError, ProcessLookupError):
                continue
    return result


SCREENSHOTS_FROM = AGENT_SCRATCH / "screenshots"
SCREENSHOTS_TO = Path("/home/user/.tin-lite/screenshots")
# Runaway guards, far above the handful of screenshots a finished page needs.
SCREENSHOTS_MAX_FILES = 12
SCREENSHOTS_MAX_BYTES = 5_000_000
SCREENSHOTS_MAX_TOTAL = 12_000_000


def collect_screenshots() -> None:
    """Copy the PNGs the agent saved for the run's note to where the controller reads them.

    Called after the freeze, when no author process is left to swap a file. Only regular,
    unlinked PNG files with plain names are copied, never followed links; anything else is
    left behind. The worker's scratch is its own, so the controller cannot read it directly.
    """
    import re

    shutil.rmtree(SCREENSHOTS_TO, ignore_errors=True)
    SCREENSHOTS_TO.mkdir(parents=True, mode=0o755)
    controller = pwd.getpwnam(CONTROLLER)
    os.chown(SCREENSHOTS_TO, controller.pw_uid, controller.pw_gid)
    # Walk down from the worker's home one component at a time, refusing a link at every
    # step, so the worker cannot point this read at another directory.
    folder = -1
    try:
        folder = os.open(SCREENSHOTS_FROM.parents[1], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        for part in SCREENSHOTS_FROM.parts[-2:]:
            below = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=folder)
            os.close(folder)
            folder = below
        names = sorted(os.listdir(folder))
    except OSError:
        if folder >= 0:
            os.close(folder)
        return
    kept = total = 0
    for name in names:
        if kept == SCREENSHOTS_MAX_FILES or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,48}\.png", name):
            continue
        try:
            descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=folder)
        except OSError:
            continue
        with os.fdopen(descriptor, "rb") as source:
            info = os.fstat(source.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or not 8 <= info.st_size <= SCREENSHOTS_MAX_BYTES
                or total + info.st_size > SCREENSHOTS_MAX_TOTAL
            ):
                continue
            raw = source.read(SCREENSHOTS_MAX_BYTES + 1)
        if not raw.startswith(b"\x89PNG\r\n\x1a\n") or len(raw) != info.st_size:
            continue
        target = SCREENSHOTS_TO / name
        target.write_bytes(raw)
        os.chown(target, controller.pw_uid, controller.pw_gid)
        os.chmod(target, 0o644)
        kept += 1
        total += len(raw)
    os.close(folder)


# Antigravity keeps every conversation, each subagent's included, at
# <appData>/brain/<conversation>/.system_generated/logs/transcript_full.jsonl (alongside a
# compact transcript.jsonl that trims fields past ~4 KB). Its stream to the controller carries
# the lead conversation only, so the full transcripts are copied to where Tin collects rollouts,
# falling back to transcript.jsonl when absent. Bounds match Tin's rollout capture.
TRANSCRIPTS_FROM = AGENT_HOME / ".gemini"
TRANSCRIPT_APPS = ("antigravity-cli", "antigravity")
TRANSCRIPT_DIR = (".system_generated", "logs")
TRANSCRIPT_FILES = ("transcript_full.jsonl", "transcript.jsonl")
TRANSCRIPTS_TO = Path("/home/user/.codex/sessions/agy")
TRANSCRIPT_MAX_BYTES = 16 * 1024 * 1024
TRANSCRIPTS_MAX_FILES = 24


def _open_below(folder: int, parts: tuple[str, ...]) -> int:
    """Open a directory below ``folder`` one component at a time, refusing a link at each."""
    current = folder
    try:
        for part in parts:
            below = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
            if current != folder:
                os.close(current)
            current = below
    except OSError:
        if current != folder:
            os.close(current)
        raise
    return current


def _read_transcript(conversation: int) -> bytes | None:
    """A conversation's full transcript (falling back to the compact one), cut at a line end
    within the cap; None when unreadable."""
    logs = -1
    try:
        logs = _open_below(conversation, TRANSCRIPT_DIR)
        for filename in TRANSCRIPT_FILES:
            try:
                # Non-blocking, so a FIFO the worker left in its place cannot hold the root helper.
                descriptor = os.open(
                    filename,
                    os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY,
                    dir_fd=logs,
                )
            except FileNotFoundError:
                continue
            except OSError:
                return None
            with os.fdopen(descriptor, "rb") as source:
                info = os.fstat(source.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    return None
                if info.st_size == 0:
                    continue
                raw = source.read(TRANSCRIPT_MAX_BYTES + 1)
            if len(raw) > TRANSCRIPT_MAX_BYTES:
                raw = raw[: raw.rfind(b"\n", 0, TRANSCRIPT_MAX_BYTES) + 1]
            return raw or None
        return None
    except OSError:
        return None
    finally:
        if logs >= 0:
            os.close(logs)


def collect_transcripts() -> int:
    """Copy each Antigravity conversation's transcript to the controller's rollout tree.

    Safe while the worker still runs: every directory is opened without following links,
    only regular unlinked files are read, and each copy lands under a fixed name through a
    rename, so a capture never sees half a file. A conversation keeps its file name across
    calls, so a later copy replaces the earlier one. Returns how many were copied."""
    import re

    controller = pwd.getpwnam(CONTROLLER)
    sessions = TRANSCRIPTS_TO.parent
    for path in (sessions.parent, sessions, TRANSCRIPTS_TO):
        if path.is_symlink():
            raise RuntimeError("rollout directory is not a directory")
        if not path.exists():
            path.mkdir(mode=0o755)
            os.chown(path, controller.pw_uid, controller.pw_gid)
    target = os.open(TRANSCRIPTS_TO, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    named = {}
    for name in os.listdir(target):
        match = re.fullmatch(r"rollout-[0-9T-]{19}-([0-9a-f-]{36})\.jsonl", name)
        if match:
            named[match.group(1)] = name
    copied = 0
    home = -1
    try:
        home = os.open(TRANSCRIPTS_FROM, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        for app in TRANSCRIPT_APPS:
            try:
                brain = _open_below(home, (app, "brain"))
            except OSError:
                continue
            try:
                for name in sorted(os.listdir(brain)):
                    if copied == TRANSCRIPTS_MAX_FILES:
                        break
                    try:
                        conversation_id = str(uuid.UUID(name))
                    except ValueError:
                        continue
                    if conversation_id != name:
                        continue
                    try:
                        conversation = _open_below(brain, (name,))
                    except OSError:
                        continue
                    try:
                        raw = _read_transcript(conversation)
                    finally:
                        os.close(conversation)
                    if raw is None:
                        continue
                    stamp = time.strftime("%Y-%m-%dT%H-%M-%S", time.gmtime())
                    final = named.setdefault(name, f"rollout-{stamp}-{name}.jsonl")
                    partial = f".partial-{name}"
                    descriptor = os.open(
                        partial,
                        os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW,
                        0o644,
                        dir_fd=target,
                    )
                    with os.fdopen(descriptor, "wb") as handle:
                        handle.write(raw)
                        os.fchown(handle.fileno(), controller.pw_uid, controller.pw_gid)
                    os.replace(partial, final, src_dir_fd=target, dst_dir_fd=target)
                    copied += 1
            finally:
                os.close(brain)
    except OSError:
        pass
    finally:
        if home >= 0:
            os.close(home)
        os.close(target)
    return copied


def freeze() -> None:
    # Stop first so descendants cannot keep forking while we remove the author UID.
    # Include detached processes, not merely the exec-server process group.
    for _ in range(10):
        for pid in worker_pids():
            try:
                os.kill(pid, signal.SIGSTOP)
            except ProcessLookupError:
                pass
    for _ in range(10):
        pids = worker_pids()
        if not pids:
            break
        for pid in pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        time.sleep(0.01)
    if worker_pids():
        raise WorkspaceBusy("isolated workspace still has author processes")
    worker_uid = pwd.getpwnam(WORKER).pw_uid
    dropped = sum(drop_links(root, worker_uid) for root in ROOTS if root.exists())
    if dropped:
        print(f"sandbox guard: removed {dropped} links from the workspace", file=sys.stderr)
    # Validate all workspaces before changing any ownership. The author may have
    # created private (0700/0600) directories/files under the runner's umask. Once
    # every author process is gone, hand the validated tree back to the controller
    # for result reads and Git checkpointing; do not relax the live worker boundary.
    frozen = [entry for root in ROOTS if root.exists() for entry in entries(root)]
    controller = pwd.getpwnam(CONTROLLER)
    for path, info in frozen:
        os.chown(path, controller.pw_uid, controller.pw_gid)
        mode = (stat.S_IMODE(info.st_mode) & 0o777 & ~0o022) | 0o600
        if stat.S_ISDIR(info.st_mode):
            mode |= 0o100
        os.chmod(path, mode)


def main() -> None:
    if os.geteuid() != 0:
        raise RuntimeError("isolated helper requires the trusted launcher")
    action, *args = sys.argv[1:]
    if action == "check" and not args:
        protect_runtime()
        if pwd.getpwnam(WORKER).pw_uid in {0, pwd.getpwnam(CONTROLLER).pw_uid}:
            raise RuntimeError("isolated execution user is invalid")
        for value in TRUSTED_FILES:
            info = Path("/opt/tin-lite", value).lstat()
            if info.st_uid != 0 or not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022:
                raise RuntimeError("isolated runtime resources are not protected")
        version = subprocess.check_output(["/usr/local/bin/codex", "--version"], text=True)
        if version.strip() != "codex-cli 0.159.1":
            raise RuntimeError("isolated runtime requires the pinned Codex CLI")
        print("TIN_ISOLATION_READY_V1")
    elif action == "check-agent" and not args:
        protect_runtime()
        info = AGENT_BINARY.lstat()
        if info.st_uid != 0 or not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022:
            raise RuntimeError("agent harness is not protected")
        version = subprocess.check_output(  # noqa: S603 — the fixed pinned binary
            [str(AGENT_BINARY), "--version"],
            text=True,
            env={"PATH": "/usr/bin:/bin", "HOME": "/root", "AGY_CLI_DISABLE_AUTO_UPDATE": "true"},
            timeout=30,
        )
        if version.strip() != AGENT_VERSION:
            raise RuntimeError("isolated runtime requires the pinned agent harness")
        print(f"TIN_AGENT_READY_V1 antigravity {AGENT_VERSION}")
    elif action == "check-intel" and not args:
        protect_runtime()
        print(check_intel())
    elif action == "intel-load" and not args:
        intel_load()
    elif action == "agent" and (not args or (len(args) == 2 and args[0] == "--conversation")):
        # The whole harness runs as the worker; its stdin/stdout are the controller's pipes.
        # With a conversation it resumes the one the harness left (harness_antigravity.py).
        conversation = str(uuid.UUID(args[1])) if args else None
        value = agent_values()
        prepare_agent(value, resume=conversation is not None)
        os.chdir("/home/user/project")
        os.execv(  # noqa: S606 — drops identity first
            "/usr/bin/setpriv", agent_command(value, conversation)
        )
    elif action == "stop-command" and len(args) == 3:
        # The controller's watchdog: one command the harness has waited on too long.
        agent, since, minutes = int(args[0]), float(args[1]), int(args[2])
        if agent <= 1 or not 0 < time.time() - since < 2 * 3600 or not 0 < minutes < 120:
            raise RuntimeError("invalid stop-command arguments")
        print(stop_command(agent, since, minutes))
    elif action == "prepare" and not args:
        prepare()
    elif action == "serve" and not args:
        os.execv(  # noqa: S606 — fixed setpriv binary drops identity before author execution
            "/usr/bin/setpriv",
            worker_command("/usr/local/bin/codex", "exec-server", "--listen", EXEC_URL),
        )
    elif action == "freeze" and not args:
        freeze()
    elif action == "output-size" and len(args) == 1:
        print(output_size(Path(args[0])))
    elif action == "collect-screenshots" and not args:
        collect_screenshots()
    elif action == "collect-transcripts" and not args:
        print(collect_transcripts())
    elif action == "diagram-check" and len(args) == 2:
        candidate, output = map(Path, args)
        if (
            not any(candidate.is_relative_to(root) for root in ROOTS)
            or ".." in candidate.parts
            or output.parent.parent != Path("/tmp")  # noqa: S108 — constrained ephemeral previews
            or not output.parent.name.startswith("tin-diagram-review-")
            or not output.name.isdecimal()
        ):
            raise RuntimeError("invalid diagram preview paths")
        # Read the author's files as the author, never as root/controller. Returned
        # diagnostics are advisory; publication uses a separate clean sandbox.
        result = subprocess.run(  # noqa: S603 — fixed checker, unprivileged execution
            worker_command(
                "/usr/bin/env",
                "node",
                "/opt/tin-lite/diagram/scripts/check_diagram.mjs",
                "check",
                str(candidate),
                "--out",
                str(output),
            ),
            cwd=ROOTS[0],
            timeout=90,
            check=False,
        )
        raise SystemExit(result.returncode)
    elif action == "verify" and len(args) == 1:
        # Verification may run repository code. Its output is not a control channel.
        try:
            subprocess.run(  # noqa: S603 — intentional untrusted execution, after setpriv
                worker_command("/bin/bash", "--noprofile", "--norc", "-c", args[0]),
                cwd=ROOTS[0],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=300,
                check=True,
            )
        except subprocess.SubprocessError:
            raise VerificationFailed("the declared check did not pass") from None
    else:
        raise RuntimeError("unsupported isolated helper action")


if __name__ == "__main__":
    try:
        main()
    except Refused as exc:
        print(f"sandbox guard refused: {exc}", file=sys.stderr)
        raise SystemExit(exc.status) from None
