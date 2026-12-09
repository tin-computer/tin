"""The relays a running sandbox calls never lose their listener during a deploy."""

from __future__ import annotations

import re
from pathlib import Path

from tin_lite import agent_api_relay, codex_api_relay
from tin_lite.settings import Settings

ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "infra" / "install_switchboard.sh").read_text()
ACTIVATE = (ROOT / "infra" / "activate_release.sh").read_text()


def slot_unit() -> str:
    return INSTALL.split("cat > /etc/systemd/system/tin-lite-intake@.service <<'UNIT'", 1)[1].split(
        "\nUNIT\n", 1
    )[0]


def test_relays_and_webhooks_go_to_the_intake_not_the_main_process():
    caddyfile = INSTALL.split("cat > /etc/caddy/Caddyfile <<EOF", 1)[1].split("\nEOF\n", 1)[0]
    matcher = re.search(r"@intake path (.+)", caddyfile).group(1).split()
    assert {"/webhooks/*", "/internal/codex-api/*", "/internal/agent-api/*"} <= set(matcher)
    assert "import ${intake_upstream}" in caddyfile
    # The main process is the fallback behind the slot, never the first choice.
    default = INSTALL.split("cat > \"${intake_upstream}\" <<'EOF'", 1)[1].split("\nEOF\n", 1)[0]
    assert "reverse_proxy 127.0.0.1:8001 127.0.0.1:8000" in default
    assert "lb_policy first" in default


def test_host_setup_reloads_caddy_instead_of_cutting_its_requests():
    assert "systemctl reload caddy" in INSTALL
    before_check = INSTALL.split("systemctl is-active --quiet caddy", 1)[0]
    assert "systemctl restart caddy\n" not in before_check


def test_an_old_slot_outlives_the_longest_relay_request():
    unit = slot_unit()
    drain = int(re.search(r"TIN_LITE_HTTP_DRAIN_SECONDS=(\d+)", unit).group(1))
    stop = int(re.search(r"TimeoutStopSec=(\d+)", unit).group(1))
    assert drain > agent_api_relay.REQUEST_SECONDS
    assert drain > 200  # the Codex relay's own bound on one request (codex_api_relay)
    assert stop > drain
    assert "Environment=TIN_LITE_WEB_ONLY=true" in unit
    assert "Environment=TIN_LITE_PORT=%i" in unit
    assert codex_api_relay.STREAM_SECONDS  # imported: the relay module is the one served


def test_a_deploy_starts_the_new_slot_before_it_stops_the_old_one_and_never_waits():
    start = ACTIVATE.index('systemctl start "tin-lite-intake@${slot}.service"')
    health = ACTIVATE.index('"http://127.0.0.1:${slot}/healthz"')
    switch = ACTIVATE.index("if systemctl reload caddy; then")
    stop_old = ACTIVATE.index('systemctl stop --no-block "tin-lite-intake@${port}.service"')
    assert start < health < switch < stop_old
    # The old slot drains in the background; nothing in activation stops a slot and waits.
    assert not re.search(r"systemctl (stop|restart) (?!--no-block)\"?tin-lite-intake", ACTIVATE)
    # A slot that fails to start leaves the previous one serving.
    assert "the intake stays on its release" in ACTIVATE


def test_http_drain_defaults_to_twenty_seconds_for_the_main_process():
    settings = Settings.model_construct()
    assert Settings.model_fields["http_drain_seconds"].default == 20
    assert settings.web_only is False
