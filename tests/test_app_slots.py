"""A deploy never waits for the work the old release holds, and never cuts it."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "infra" / "install_switchboard.sh").read_text()
ACTIVATE = (ROOT / "infra" / "activate_release.sh").read_text()
WORKFLOWS = (ROOT / "src" / "tin_lite" / "workflows.py").read_text()


def heredoc(script: str, opener: str, end: str) -> str:
    return script.split(opener, 1)[1].split(f"\n{end}\n", 1)[0]


def app_unit() -> str:
    return heredoc(INSTALL, "cat > /etc/systemd/system/tin-lite-app@.service <<'UNIT'", "UNIT")


def caddyfile() -> str:
    return heredoc(INSTALL, "cat > /etc/caddy/Caddyfile <<EOF", "EOF")


def test_caddy_sends_the_app_to_the_current_slot():
    config = caddyfile()
    assert "reverse_proxy 127.0.0.1:8000" not in config
    # The public hosts and the technical host's health check both follow the app's slot.
    assert config.count("import ${app_upstream}") == 2
    # A host from before the slots keeps its app on 8000 until its first activation.
    default = heredoc(INSTALL, "cat > \"${app_upstream}\" <<'EOF'", "EOF")
    assert "reverse_proxy 127.0.0.1:8000" in default


def test_the_old_slot_finishes_the_longest_native_activity():
    unit = app_unit()
    graceful = int(re.search(r"TIN_LITE_WORKER_GRACEFUL_SHUTDOWN_SECONDS=(\d+)", unit).group(1))
    stop = int(re.search(r"TimeoutStopSec=(\d+)", unit).group(1))
    timeouts = re.findall(r"start_to_close_timeout=timedelta\(minutes=(\d+)\)", WORKFLOWS)
    longest = max(int(minutes) for minutes in timeouts)
    assert graceful >= longest * 60
    # The worker's margin (cli._serve) and HTTP's drain come after it.
    assert stop > graceful + 60 + 20
    assert "Environment=TIN_LITE_PORT=%i" in unit
    assert "TIN_LITE_WEB_ONLY" not in unit
    # The server is the main process, so the hand-over signal reaches it (uv run is a parent
    # that does not pass SIGUSR1 on).
    assert "ExecStart=/opt/tin-lite/current/.venv/bin/tin-lite serve" in unit
    assert (
        "ExecStartPre=/usr/bin/find /var/lib/tin-lite-proxy-grants -type f -mmin +125 -delete"
        in unit
    )


def test_a_deploy_hands_over_starts_the_release_then_stops_the_old_slot_without_waiting():
    order = [
        "tin-lite replay-check",
        "tin-lite migrate",
        'app_port="$(free_slot tin-lite-app',
        'ln -sfn "${release_dir}" /opt/tin-lite/current',
        '--signal=SIGUSR1 "tin-lite-app@${port}.service"',
        'systemctl start "${app_unit}"',
        '"http://127.0.0.1:${app_port}/healthz"',
        "if ! systemctl reload caddy; then",
        'systemctl stop --no-block "tin-lite-app@${port}.service"',
    ]
    positions = [ACTIVATE.index(step) for step in order]
    assert positions == sorted(positions)
    # Nothing in activation stops or restarts an app slot and waits for it.
    assert not re.search(r"systemctl (stop|restart) (?!--no-block)\"?tin-lite-app", ACTIVATE)
    assert "systemctl restart tin-lite-switchboard" not in ACTIVATE
    # The unit from before the slots cannot hand over and its loops run until it exits: it is
    # stopped once, before the first slot starts, and replaced.
    legacy_stop = ACTIVATE.index("systemctl stop tin-lite-switchboard")
    assert legacy_stop < ACTIVATE.index('systemctl start "${app_unit}"')
    assert "rm -f /etc/systemd/system/tin-lite-switchboard.service" in ACTIVATE
    assert "cat > /etc/systemd/system/tin-lite-switchboard.service" not in INSTALL
    # The intake falls back to the app's new slot.
    assert "reverse_proxy 127.0.0.1:${slot} 127.0.0.1:${app_port}" in ACTIVATE


def test_an_open_workflow_that_would_not_replay_stops_the_deploy_before_anything_switches():
    check = ACTIVATE.split("tin-lite replay-check", 1)[1].split("fi\nfi\n", 1)[0]
    assert "(( replay_status == 1 ))" in check and "exit 76" in check
    assert "deploying without it" in check  # a check that cannot finish does not block
    assert ACTIVATE.index("exit 76") < ACTIVATE.index("ln -sfn")
    assert 'TIN_LITE_SKIP_REPLAY_CHECK:-0}" == "1"' in ACTIVATE


def _helpers() -> str:
    return ACTIVATE[ACTIVATE.index("free_slot() {") : ACTIVATE.index("# Open workflows replay")]


def test_a_free_slot_is_neither_running_nor_listened_on(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    states = {"8010": "active", "8011": "deactivating", "8012": "failed", "8013": "inactive"}
    (bin_dir / "systemctl").write_text(
        "#!/bin/bash\n"
        'if [[ "$1" == show ]]; then\n'
        '  case "${@: -1}" in\n'
        + "".join(f"    *@{port}.service) echo {state} ;;\n" for port, state in states.items())
        + "    *) echo inactive ;;\n  esac\n"
        'elif [[ "$1" == list-units ]]; then\n'
        '  echo "tin-lite-app@8010.service loaded active running Tin"\n'
        '  echo "tin-lite-app@8014.service loaded activating start Tin"\n'
        "fi\n"
    )
    # Something else listens on 8012.
    (bin_dir / "ss").write_text('#!/bin/bash\n[[ "$*" == *":8012"* ]] && echo LISTEN\nexit 0\n')
    for tool in ("systemctl", "ss"):
        (bin_dir / tool).chmod(0o755)
    result = subprocess.run(  # noqa: S603 — the activation's own helpers against fakes
        [
            "/bin/bash",
            "-euo",
            "pipefail",
            "-c",
            _helpers()
            + "free_slot tin-lite-app 8010 8011 8012 8013 8014\n"
            + "serving_slots tin-lite-app | paste -sd,\n",
        ],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.split() == ["8013", "8010,8014"]


def test_logs_keep_no_grant_token_or_code():
    redact = heredoc(INSTALL, "cat > \"${redact}\" <<'EOF'", "EOF")
    for header in ("X-Tin-Codex-Grant", "X-Goog-Api-Key", "X-Tin-Extension-Id"):
        assert f"request>headers>{header} delete" in redact
    # The access log and the default log, which carries the proxy's error lines.
    assert caddyfile().count("import ${redact}") == 2
    assert "format json" not in caddyfile()
    pattern, replacement = re.search(r'request>uri regexp "(.+)" "(.+)"', redact).groups()
    replacement = replacement.replace("${1}", r"\1").replace("${2}", r"\2")

    def masked(uri: str) -> str:
        return re.sub(pattern, replacement, uri)

    assert masked("/webhooks/rb2b/s3cret") == "/webhooks/rb2b/REDACTED"
    assert masked("/webhooks/rb2b/s3cret?x=1") == "/webhooks/rb2b/REDACTED?x=1"
    assert (
        masked("/integrations/callback/google?code=abc&state=def&scope=email")
        == "/integrations/callback/google?code=REDACTED&state=REDACTED&scope=email"
    )
    assert masked("/internal/agent-api/run/gemini/x?alt=sse") == (
        "/internal/agent-api/run/gemini/x?alt=sse"
    )
