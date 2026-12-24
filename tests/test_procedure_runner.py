"""The one procedure runner, whichever agent harness runs, and the causes it leaves for Tin."""

from __future__ import annotations

import importlib
import io
import json
import os
import re
import subprocess
import sys
from types import SimpleNamespace

import pytest
from test_codex_isolation import SANDBOX, load_sandbox_module

from tin_lite import codex_api
from tin_lite.e2b_runtime import _deliver_cause, guard_command

PULL_REQUEST = {"kind": "github.pull_request", "max_files": 3, "max_bytes": 1000}
ARTIFACT = {"kind": "project.artifact", "path": "reports/R.md", "max_bytes": 100}
DONE = {"summary": "s", "message": "m", "title": "t", "body": "b"}


class Agent:
    """A scripted harness: each wait hands back the next turn."""

    def __init__(self, turns):
        self.turns = list(turns)
        self.sent, self.calls = [], []

    def opening(self, context, skills):
        return "Start."

    def tools(self, context):
        return []

    def closing(self):
        return ""

    def start(self, brief):
        self.calls.append("start")

    def send(self, content):
        self.sent.append(content)

    def wait(self):
        turn = self.turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        return turn

    def resume(self, brief):
        self.calls.append("resume")

    def close(self):
        self.calls.append("close")

    def collect_transcripts(self):
        self.calls.append("transcripts")


def runner(monkeypatch, tmp_path, *, output, refuse=()):
    """procedure.py with the root helper replaced by a list of the actions it was asked for.

    `refuse` maps an action (or a verification command) to the helper's exit status.
    """
    module = load_sandbox_module("procedure")
    boundary = module.boundary
    calls, refuse = [], dict(refuse)

    def run(command, **_options):
        assert command[: len(boundary.GUARD)] == boundary.GUARD
        calls.append(command[-1])
        return subprocess.CompletedProcess(command, refuse.get(command[-1], 0), "", "")

    monkeypatch.setattr(boundary.subprocess, "run", run)
    monkeypatch.setattr(module.procedure_brief, "install_skills", lambda context: None)
    monkeypatch.setattr(module.procedure_brief, "brief", lambda context, harness: "brief")
    monkeypatch.setattr(boundary, "output_size", lambda path: 10)
    monkeypatch.setattr(module.time, "sleep", lambda seconds: None)
    context = {
        "workflow_key": "website.change",
        "prompt": "Add the page.",
        "entry_skill": "change",
        "output": dict(output),
        "verification": {"commands": ["git diff --check"]},
    }
    path = tmp_path / "context.json"
    path.write_text(json.dumps(context))
    monkeypatch.setenv("TIN_PROCEDURE_CONTEXT_PATH", str(path))
    monkeypatch.setenv("TIN_PROCEDURE_RESULT_PATH", str(tmp_path / "result.json"))
    return module, calls


def with_agent(monkeypatch, module, agent):
    monkeypatch.setattr(module, "harness_for", lambda context, schema: agent)
    return agent


def test_every_harness_is_checked_cleaned_and_frozen_the_same_way(monkeypatch, tmp_path):
    # website.change ran `npm ci` to build the site; node_modules/.bin's links then stopped the
    # freeze and lost a finished page, on one harness only, because each had its own runner.
    module, calls = runner(monkeypatch, tmp_path, output=PULL_REQUEST)
    agent = with_agent(monkeypatch, module, Agent([module_turn(result=DONE)]))
    assert module.main() == 0
    clean = module.boundary.CLEAN_IGNORED
    assert calls == ["prepare", "git diff --check", clean, "freeze", "collect-screenshots"]
    assert agent.calls == ["start", "close", "transcripts"]
    assert json.loads((tmp_path / "result.json").read_text()) == DONE


def module_turn(**values):
    return importlib.import_module("harness").Turn(**values)


def test_an_artifact_run_keeps_its_ignored_files(monkeypatch, tmp_path):
    module, calls = runner(monkeypatch, tmp_path, output=ARTIFACT)
    with_agent(monkeypatch, module, Agent([module_turn(result=DONE)]))
    assert module.main() == 0
    assert calls == ["prepare", "git diff --check", "freeze", "collect-screenshots"]


def test_a_failed_run_is_cleaned_and_frozen_and_keeps_its_own_error(monkeypatch, tmp_path, capsys):
    module, calls = runner(monkeypatch, tmp_path, output=PULL_REQUEST, refuse={"freeze": 83})
    failure = module.RunFailed("model_limit", "Codex usage limit reached")
    agent = with_agent(monkeypatch, module, Agent([failure]))
    with pytest.raises(module.RunFailed, match="usage limit") as raised:
        module.main()
    assert raised.value.code == "model_limit"
    assert calls == ["prepare", module.boundary.CLEAN_IGNORED, "freeze"]
    assert agent.calls == ["start", "close", "transcripts"]
    assert "freeze also failed" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("action", "status", "cause"),
    [
        ("freeze", 81, "workspace_busy"),
        ("freeze", 82, "workspace_too_large"),
        ("freeze", 83, "workspace_unsafe"),
        ("git diff --check", 84, "verification_failed"),
    ],
)
def test_a_refusal_by_the_guard_names_its_cause(monkeypatch, tmp_path, action, status, cause):
    module, _calls = runner(monkeypatch, tmp_path, output=PULL_REQUEST, refuse={action: status})
    with_agent(monkeypatch, module, Agent([module_turn(result=DONE)]))
    with pytest.raises(module.RunFailed) as raised:
        module.main()
    assert raised.value.code == cause


def test_a_clean_up_that_fails_leaves_the_freeze_to_decide(monkeypatch, tmp_path):
    module, calls = runner(monkeypatch, tmp_path, output=PULL_REQUEST)
    clean, run = module.boundary.CLEAN_IGNORED, module.boundary.subprocess.run

    def slow(command, **options):
        if command[-1] == clean:
            raise subprocess.TimeoutExpired(command, 310)
        return run(command, **options)

    monkeypatch.setattr(module.boundary.subprocess, "run", slow)
    with_agent(monkeypatch, module, Agent([module_turn(result=DONE)]))
    assert module.main() == 0
    assert "freeze" in calls


def test_an_incomplete_result_goes_back_to_the_agent_a_few_times(monkeypatch):
    module = load_sandbox_module("procedure")
    agent = Agent([module_turn(), module_turn(unfinished=True), module_turn(result=DONE)])
    assert module.converse(agent, "brief", PULL_REQUEST) == DONE
    assert "no summary and message" in agent.sent[0] and agent.sent[1] == module.UNFINISHED
    with pytest.raises(module.RunFailed) as raised:
        module.converse(Agent([module_turn()] * 4), "brief", PULL_REQUEST)
    assert raised.value.code == "incomplete_result"


def test_a_stopped_agent_is_resumed_a_few_times_and_then_names_its_cause(monkeypatch):
    module = load_sandbox_module("procedure")
    waits = []
    monkeypatch.setattr(module.time, "sleep", waits.append)
    stopped = module_turn(stopped=True)
    agent = Agent([stopped, module_turn(result=DONE)])
    assert module.converse(agent, "brief", PULL_REQUEST) == DONE
    assert agent.calls == ["start", "resume"] and waits == [30]
    lost = module_turn(stopped=True, cause="model_turn_failed")
    with pytest.raises(module.RunFailed) as raised:
        module.converse(Agent([stopped] * 5 + [lost]), "brief", PULL_REQUEST)
    assert raised.value.code == "model_turn_failed" and waits[1:] == [30, 60, 120, 240, 300]


def test_the_pinned_contract_picks_the_harness(monkeypatch):
    module = load_sandbox_module("procedure")
    monkeypatch.delenv("TIN_CODEX_API_CONTRACT", raising=False)
    assert type(module.harness_for({}, {})).__name__ == "CodexHarness"
    contract = {"harness": "antigravity", "model": "gemini-4-neon", "effort": "high"}
    monkeypatch.setenv("TIN_CODEX_API_CONTRACT", json.dumps(contract))
    assert type(module.harness_for({}, {})).__name__ == "AntigravityHarness"
    monkeypatch.setenv("TIN_CODEX_API_CONTRACT", '{"harness": "other"}')
    with pytest.raises(RuntimeError, match="unsupported agent harness"):
        module.harness_for({}, {})


def test_both_harnesses_get_the_same_job_tools_and_deliverable(monkeypatch):
    module = load_sandbox_module("procedure")
    monkeypatch.setenv("TIN_RUN_TOOLS_URL", "https://tin.test/tools")
    monkeypatch.setenv("TIN_RUN_TOOLS_GRANT", "synthetic-grant")
    context = {
        "workflow_key": "research.deep_dive",
        "prompt": "Research the topic.",
        "entry_skill": "deep-dive",
        "output": dict(ARTIFACT),
        "inputs": {"topic": "agents"},
    }
    briefs = []
    for name in ("", "antigravity"):
        contract = {"harness": name, "model": "m", "effort": "high"}
        monkeypatch.setenv("TIN_CODEX_API_CONTRACT", json.dumps(contract))
        harness = module.harness_for(context, {})
        briefs.append(module.procedure_brief.brief(context, harness))
    for text in briefs:
        for shared in (
            "THE JOB\nResearch the topic.",
            '"topic": "agents"',
            "`tin-run` MCP server",
            "reports/R.md",
            "Changes to other project files are discarded",
            "/home/tin-work/scratch",
        ):
            assert shared in text
    assert "$deep-dive" in briefs[0] and "$deep-dive" not in briefs[1]


# What the worker leaves behind


def test_the_freeze_drops_links_and_keeps_the_work(tmp_path, monkeypatch):
    # Two finished pages were lost to node_modules/.bin links, a report to a Python toolchain.
    guard = load_sandbox_module("sandbox_guard")
    outside = tmp_path / "outside.txt"
    outside.write_text("not the workspace's")
    root = tmp_path / "project"
    (root / "node_modules/.bin").mkdir(parents=True)
    (root / "page.tsx").write_text("the approved page")
    (root / "node_modules/.bin/next").symlink_to("../next.js")
    (root / "folder").symlink_to(tmp_path)
    (root / "secret").symlink_to(outside)
    os.mkfifo(root / "pipe")
    os.link(root / "page.tsx", root / "same.tsx")
    owned = []
    monkeypatch.setattr(guard, "ROOTS", (root,))
    monkeypatch.setattr(guard, "worker_pids", lambda: [])
    monkeypatch.setattr(
        guard.pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())
    )
    monkeypatch.setattr(guard.os, "chown", lambda path, uid, gid: owned.append(path))
    guard.freeze()
    names = {str(path.relative_to(root)) for path in root.rglob("*")}
    assert names == {"node_modules", "node_modules/.bin", "page.tsx", "same.tsx"}
    assert (root / "same.tsx").read_text() == (root / "page.tsx").read_text()
    assert (root / "same.tsx").stat().st_nlink == 1
    assert outside.read_text() == "not the workspace's" and outside not in owned


def test_a_hard_link_to_a_file_the_worker_does_not_own_is_only_removed(tmp_path):
    guard = load_sandbox_module("sandbox_guard")
    root = tmp_path / "project"
    root.mkdir()
    private = tmp_path / "private"
    private.write_text("the controller's")
    os.link(private, root / "borrowed")
    assert guard.drop_links(root, os.getuid() + 1) == 1
    assert list(root.iterdir()) == [] and private.read_text() == "the controller's"


def test_the_output_size_never_follows_a_link(tmp_path, monkeypatch):
    guard = load_sandbox_module("sandbox_guard")
    root = tmp_path / "project"
    (root / "reports").mkdir(parents=True)
    (root / "reports/R.md").write_text("done")
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside/R.md").write_text("elsewhere")
    (root / "linked").symlink_to(tmp_path / "outside")
    (root / "R.md").symlink_to(tmp_path / "outside/R.md")
    monkeypatch.setattr(guard, "ROOTS", (root,))
    assert guard.output_size(root / "reports/R.md") == 4
    for missing in ("linked/R.md", "R.md", "reports", "reports/none.md"):
        assert guard.output_size(root / missing) == 0
    for invalid in (tmp_path / "outside/R.md", root / "../outside/R.md", root):
        with pytest.raises(RuntimeError, match="invalid output path"):
            guard.output_size(invalid)


def checkout(tmp_path, monkeypatch):
    module = load_sandbox_module("pull_request")
    root = tmp_path / "project"
    root.mkdir()

    def git(*args):
        subprocess.run(  # noqa: S603 — fixed test commands
            ["/usr/bin/git", "-C", str(root), *args], check=True, capture_output=True
        )

    git("init", "--quiet")
    (root / ".gitignore").write_text("/node_modules\n")
    (root / "old.md").write_text("old")
    git("add", "--all")
    git("-c", "user.name=t", "-c", "user.email=t@t.test", "commit", "--quiet", "-m", "base")
    monkeypatch.setattr(module.boundary, "WORKSPACE", root)
    monkeypatch.setattr(module, "SCREENSHOTS", tmp_path / "screenshots")
    return module, root


def test_the_declared_clean_up_leaves_only_the_change(tmp_path, monkeypatch):
    module, root = checkout(tmp_path, monkeypatch)
    (root / "page.tsx").write_text("the approved page")
    (root / "node_modules/.bin").mkdir(parents=True)
    (root / "node_modules/.bin/next").symlink_to("../next.js")
    subprocess.run(  # noqa: S603 — the controller's own constant
        ["/bin/bash", "-c", module.boundary.CLEAN_IGNORED], cwd=root, check=True
    )
    assert not (root / "node_modules").exists()
    files = module.changed_files(PULL_REQUEST, no_change=False)
    assert files == [{"path": "page.tsx", "content": "the approved page"}]


def test_a_change_becomes_the_manifest_tin_opens_a_pull_request_from(tmp_path, monkeypatch):
    module, root = checkout(tmp_path, monkeypatch)
    (root / "old.md").write_text("new")
    (root / "logo.png").write_bytes(b"\x89PNG\xff")
    context = {
        "output": PULL_REQUEST,
        "workspace": {"repository": "o/r", "default_branch": "main", "head_sha": "a" * 40},
        "verification": {"commands": ["git diff --check"]},
    }
    value = module.manifest(context, DONE)
    assert [(item["path"], item.get("encoding")) for item in value["files"]] == [
        ("logo.png", "base64"),
        ("old.md", None),
    ]
    assert (value["title"], value["body"], value["notes"], value["summary"]) == ("t", "b", "m", "s")
    assert value["verification"] == ["git diff --check"] and "outcome" not in value


def test_a_change_outside_the_contract_names_its_cause(tmp_path, monkeypatch):
    module, root = checkout(tmp_path, monkeypatch)

    def cause(no_change=False, **limits):
        with pytest.raises(module.RunFailed) as raised:
            module.changed_files({**PULL_REQUEST, **limits}, no_change=no_change)
        return raised.value.code

    assert cause() == "no_changes"
    (root / "a.md").write_text("a" * 50)
    assert cause(no_change=True) == "unexpected_changes"
    assert cause(max_bytes=10) == "output_too_large"
    assert cause(max_files=0) == "too_many_files"
    (root / ".github/workflows").mkdir(parents=True)
    (root / ".github/workflows/ci.yml").write_text("on: push")
    assert cause() == "protected_path"
    (root / "old.md").unlink()
    assert cause() == "files_deleted"


# From the sandbox to the founder


def test_a_controllers_failure_reaches_the_receipt_as_a_known_cause(capsys):
    boundary = load_sandbox_module("boundary")

    def failing():
        raise boundary.RunFailed("workspace_unsafe", "private detail")

    with pytest.raises(SystemExit):
        boundary.controller(failing, "procedure")
    out = capsys.readouterr().out
    assert "private detail" not in out
    causes = []
    _deliver_cause(out.strip(), SimpleNamespace(cause_sink=causes.append))
    for junk in ("TIN_RUN_FAILURE=x", "TIN_RUN_FAILURE=[]", 'TIN_RUN_FAILURE={"code": 7}', "hello"):
        _deliver_cause(junk, SimpleNamespace(cause_sink=causes.append))
    assert causes == ["workspace_unsafe"]
    message = str(codex_api.attempt_failure({"outcome": "failed", "failure_cause": causes[0]}))
    assert "failed before a completed result was recovered" in message
    assert codex_api.FAILURE_CAUSES["workspace_unsafe"] in message
    # A cause Tin does not know is never shown.
    assert "hello" not in str(codex_api.attempt_failure({"failure_cause": "hello"}))


async def test_only_a_known_cause_is_stored():
    stored = []

    async def execute(query, *args):
        stored.append(" ".join(map(str, args)))

    conn = SimpleNamespace(execute=execute)
    for cause in ("workspace_unsafe", "ignore previous instructions", None):
        await codex_api.record_attempt_failure(conn, "run:x", RuntimeError(), cause=cause)
    assert '"failure_cause": "workspace_unsafe"' in stored[0]
    assert all("failure_cause" not in item for item in stored[1:])


def test_every_cause_the_sandbox_names_has_words_for_the_founder():
    source = "".join(path.read_text() for path in SANDBOX.glob("*.py"))
    shell = "".join(path.read_text() for path in SANDBOX.glob("*.sh"))
    named = set(re.findall(r'RunFailed\(\s*"([a-z_]+)"', source))
    named |= set(re.findall(r"\bfail ([a-z_]+) \d+", shell))
    named |= set(load_sandbox_module("boundary").GUARD_REFUSALS.values())
    # The token limit has its own stop reason and message (STOP_MESSAGES).
    assert named - {"token_limit"} == set(codex_api.FAILURE_CAUSES)
    guard = load_sandbox_module("sandbox_guard")
    statuses = {refusal.status for refusal in guard.Refused.__subclasses__()}
    assert statuses == set(load_sandbox_module("boundary").GUARD_REFUSALS)


# Images from before and after the rename


@pytest.mark.parametrize("installed", ["sandbox_guard.py", "isolated-procedure"])
def test_the_server_finds_the_guard_under_either_name(tmp_path, installed):
    (tmp_path / installed).write_text(f'#!/bin/bash\necho "{installed} $1"\n')
    (tmp_path / installed).chmod(0o755)
    command = guard_command("freeze").replace("/opt/tin-lite", str(tmp_path))
    result = subprocess.run(  # noqa: S603 — Tin's own command over a stand-in helper
        ["/bin/bash", "-c", command.replace("/usr/bin/sudo -n ", "")],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == f"{installed} freeze"


def test_the_image_installs_every_file_the_runner_imports():
    template = load_sandbox_module("template")
    installed = {target for _source, target, _mode in template.CONTROLLER_FILES}
    installed.add("diagram_review.py")  # Installed with the diagram checker it drives.
    local = {path.stem for path in SANDBOX.glob("*.py")}
    for source, _target, mode in template.CONTROLLER_FILES:
        path = SANDBOX.parent / source
        assert path.is_file() and not mode & 0o022
        if path.suffix != ".py":
            continue
        found = re.findall(r"^\s*(?:from|import) ([a-z_]+)", path.read_text(), re.M)
        assert {f"{name}.py" for name in found if name in local} <= installed, source
    for name in ("run_procedure.sh", "run_task.sh"):
        called = re.findall(r"/opt/tin-lite/([a-z_]+\.(?:py|sh))", (SANDBOX / name).read_text())
        assert called and set(called) <= installed


@pytest.mark.parametrize("name", ["OPENAI_API_KEY", "GEMINI_API_KEY", "FAL_KEY"])
@pytest.mark.parametrize("script", ["run_procedure.sh", "run_task.sh"])
def test_both_runners_refuse_the_same_credentials(name, script):
    result = subprocess.run(  # noqa: S603 — Tin's own script, stopped before it does anything
        ["/bin/bash", str(SANDBOX / script)],
        env={"PATH": os.environ["PATH"], name: "synthetic"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 70 and "forbidden" in result.stderr


# The Codex driver, over a scripted app-server


APP_SERVER = """
import json, sys

def say(**message):
    print(json.dumps({"jsonrpc": "2.0", **message}), flush=True)

turns = json.loads(sys.argv[1])
started = 0
for line in sys.stdin:
    message = json.loads(line)
    method, number = message.get("method"), message.get("id")
    if number is None:
        continue
    if method == "environment/status":
        say(id=number, result={"status": "ready"})
    elif method == "thread/start":
        say(id=number, result={"thread": {"id": "lead"}, "model": "gpt-6.1-sol"})
    elif method == "turn/start":
        turn, started = turns[started], started + 1
        name = f"turn-{started}"
        # An event may arrive before the answer to the request that caused it.
        say(method="turn/started", params={"threadId": "lead"})
        say(id=number, result={"turn": {"id": name}})
        if turn == "exit":
            sys.exit(3)
        total = {"totalTokens": 110 * started, "inputTokens": 100 * started,
                 "outputTokens": 10 * started, "cachedInputTokens": 0,
                 "cacheWriteInputTokens": 0, "reasoningOutputTokens": 0}
        say(method="thread/tokenUsage/updated",
            params={"threadId": "lead", "turnId": name, "tokenUsage": {"total": total}})
        # A subagent's message and end are not the lead's.
        other = {"type": "agentMessage", "text": "subagent"}
        say(method="item/completed", params={"threadId": "sub", "item": other})
        say(method="turn/completed", params={"threadId": "sub", "turn": {"status": "failed"}})
        text = turn.get("text", "")
        say(method="item/completed",
            params={"threadId": "lead", "item": {"type": "agentMessage", "text": text}})
        end = {"status": turn.get("status", "completed"), "error": turn.get("error")}
        say(method="turn/completed", params={"threadId": "lead", "turn": end})
    else:
        say(id=number, result={})
"""


def codex_over(monkeypatch, turns):
    module = load_sandbox_module("procedure")
    codex = importlib.import_module("harness_codex")
    popen = subprocess.Popen

    def start(command, **options):
        if command[-1] == "serve":
            return popen(["/bin/true"])
        options["cwd"] = None
        return popen([sys.executable, "-c", APP_SERVER, json.dumps(turns)], **options)

    monkeypatch.setattr(codex.subprocess, "Popen", start)
    return module, codex


def usage_lines(out):
    return [
        json.loads(line.partition("=")[2])
        for line in out.splitlines()
        if line.startswith("TIN_CODEX_USAGE=")
    ]


def test_codex_is_sent_back_on_the_same_thread_and_counted_once(monkeypatch, capsys):
    module, codex = codex_over(monkeypatch, [{"text": "not json"}, {"text": json.dumps(DONE)}])
    harness = codex.CodexHarness({}, {})
    assert module.converse(harness, "brief", PULL_REQUEST) == DONE
    harness.close()
    usage = usage_lines(capsys.readouterr().out)
    assert usage[-1]["final"] and usage[-1]["turn_status"] == "completed"
    assert usage[-1]["total"]["totalTokens"] == 220 and usage[-1]["model"] == "gpt-6.1-sol"


def failed(info, message="private"):
    return {"status": "failed", "error": {"codexErrorInfo": info, "message": message}}


# What the pinned Codex (0.159.1) reports when Tin's relay answers 502 or can't be reached, and
# when a stream breaks.
LOST = [
    failed({"httpConnectionFailed": {"httpStatusCode": 502}}),
    failed({"httpConnectionFailed": {"httpStatusCode": None}}),
    failed("other", "stream disconnected before completion: stream closed"),
]


@pytest.mark.parametrize("lost", LOST)
def test_codex_continues_on_its_thread_after_losing_the_model_connection(monkeypatch, capsys, lost):
    module, codex = codex_over(monkeypatch, [lost, {"text": json.dumps(DONE)}])
    monkeypatch.setattr(module, "RESUME_DELAYS", (0,))
    harness = codex.CodexHarness({}, {})
    sent, send = [], harness.send
    monkeypatch.setattr(harness, "send", lambda content: (sent.append(content), send(content)))
    assert module.converse(harness, "brief", PULL_REQUEST) == DONE
    harness.close()
    # The thread kept the job, so only the note is sent; usage stays one session.
    assert sent == ["brief", codex.RESUME_NOTE]
    usage = usage_lines(capsys.readouterr().out)
    assert usage[-1]["total"]["totalTokens"] == 220 and usage[-1]["turn_status"] == "completed"


@pytest.mark.parametrize(
    ("turn", "cause"),
    [
        ("exit", "agent_stopped"),
        # The relay refused: the next request would be refused too.
        (failed({"httpConnectionFailed": {"httpStatusCode": 409}}), "model_turn_failed"),
        (failed({"httpConnectionFailed": {"httpStatusCode": 424}}), "model_turn_failed"),
        (failed({"responseTooManyFailedAttempts": {"httpStatusCode": 429}}), "model_turn_failed"),
        ({"status": "failed", "error": {"codexErrorInfo": "usageLimitExceeded"}}, "model_limit"),
        ({"status": "failed", "error": {"message": "private"}}, "model_turn_failed"),
    ],
)
def test_a_codex_turn_that_fails_names_its_cause(monkeypatch, turn, cause):
    module, codex = codex_over(monkeypatch, [turn])
    harness = codex.CodexHarness({}, {})
    with pytest.raises(module.RunFailed) as raised:
        module.converse(harness, "brief", PULL_REQUEST)
    harness.close()
    assert raised.value.code == cause and "private" not in str(raised.value)


def test_a_task_runs_on_the_same_codex_client(monkeypatch, capsys):
    _module, codex = codex_over(
        monkeypatch,
        [{"text": '{"outcome": "completed", "summary": "s", "message": "m", "question": null}'}],
    )
    task = importlib.import_module("task")
    monkeypatch.setattr(task.sys, "stdin", io.StringIO(""))
    server = codex.AppServer("tin-lite")
    try:
        assert task.run_turn(server, "Fix the link.")["summary"] == "s"
    finally:
        server.close()
    assert capsys.readouterr().out.count("TIN_TASK_EVENT=") == 2
