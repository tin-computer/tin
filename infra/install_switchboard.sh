#!/usr/bin/env bash
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "run as root" >&2
  exit 64
fi
if [[ -z "${TIN_LITE_STATIC_IP:-}" ]]; then
  echo "TIN_LITE_STATIC_IP is required" >&2
  exit 64
fi

# Drain sandbox work before this migration. Close the old plaintext listener
# first; an incomplete install must not leave the vulnerable proxy available.
if systemctl cat tinyproxy.service >/dev/null 2>&1; then
  systemctl disable --now tinyproxy.service
  systemctl mask tinyproxy.service
fi
# Prevent the distribution package from starting an unfenced default listener.
systemctl mask squid.service

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y ca-certificates curl debian-archive-keyring debian-keyring git gnupg \
  openssl squid-openssl nftables certbot python3

if ! command -v caddy >/dev/null 2>&1; then
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key |
    gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt \
    -o /etc/apt/sources.list.d/caddy-stable.list
  chmod 644 /usr/share/keyrings/caddy-stable-archive-keyring.gpg \
    /etc/apt/sources.list.d/caddy-stable.list
  apt-get update
  apt-get install -y caddy
fi

if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh
fi
uv python install 3.12

if ! id tinlite >/dev/null 2>&1; then
  useradd --system --create-home --home-dir /var/lib/tin-lite --shell /usr/sbin/nologin tinlite
fi
install -d -m 750 -o tinlite -g tinlite /opt/tin-lite /opt/tin-lite/releases
install -d -m 750 -o tinlite -g tinlite /var/cache/tin-lite-uv
install -d -m 750 -o root -g tinlite /etc/tin-lite
install -d -m 750 -o caddy -g caddy /var/log/caddy

install -d -m 755 /var/lib/tin-lite-proxy-acme

technical_host="tin-lite-switchboard.${TIN_LITE_STATIC_IP//./-}.sslip.io"
product_host="${TIN_LITE_PRODUCT_HOST:-app.tin.computer}"
proxy_host="tin-lite-proxy.${TIN_LITE_STATIC_IP//./-}.sslip.io"
# The browser app may move without moving MCP, callbacks or existing sandboxes.
# Preserve the operator's app setting on subsequent installs.
app_url="${TIN_LITE_APP_URL:-}"
if [[ -z "${app_url}" && -f /etc/tin-lite/runtime.env ]]; then
  app_url="$(sed -n 's/^TIN_LITE_APP_URL=//p' /etc/tin-lite/runtime.env | tail -n 1)"
fi
app_url="${app_url%/}"
if [[ -n "${app_url}" && ! "${app_url}" =~ ^https://[a-zA-Z0-9.-]+$ ]]; then
  echo "TIN_LITE_APP_URL must be an HTTPS origin with a DNS hostname" >&2
  exit 64
fi
public_hosts="${product_host}"
if [[ -n "${app_url}" && "${app_url}" != "https://${product_host}" ]]; then
  public_hosts="${product_host}, ${app_url#https://}"
fi
legacy_url="${TIN_LITE_LEGACY_PUBLIC_URL:-}"
if [[ -z "${legacy_url}" && -f /etc/tin-lite/runtime.env ]]; then
  legacy_url="$(sed -n 's/^TIN_LITE_LEGACY_PUBLIC_URL=//p' /etc/tin-lite/runtime.env | tail -n 1)"
fi
legacy_url="${legacy_url%/}"
if [[ -n "${legacy_url}" && ! "${legacy_url}" =~ ^https://[a-zA-Z0-9.-]+$ ]]; then
  echo "TIN_LITE_LEGACY_PUBLIC_URL must be an HTTPS origin with a DNS hostname" >&2
  exit 64
fi
if [[ -n "${legacy_url}" && "${legacy_url}" != "https://${product_host}" && "${legacy_url}" != "${app_url}" ]]; then
  public_hosts="${public_hosts}, ${legacy_url#https://}"
fi
intake_upstream=/etc/caddy/tin-lite-intake.caddy
app_upstream=/etc/caddy/tin-lite-app.caddy
# Logs never keep a credential. Caddy already hides Authorization and cookies; this drops the
# run grants sandboxes send to the relays (X-Tin-Codex-Grant, and X-Goog-Api-Key for the agent
# relay) and the extension's identity, and masks the RB2B webhook token in its path and the
# OAuth code and state in callback query strings. The access log and the default log (the
# proxy's error lines carry the request) both import it; it is written below.
redact=/etc/caddy/tin-lite-redact.caddy
cat > /etc/caddy/Caddyfile <<EOF
{
    log default {
        output stderr
        format filter {
            import ${redact}
        }
    }
}

http://${proxy_host} {
    handle /.well-known/acme-challenge/* {
        root * /var/lib/tin-lite-proxy-acme
        file_server
    }
    handle {
        respond 404
    }
}

${technical_host} {
    @health path /healthz
    handle @health {
        import ${app_upstream}
    }
    handle {
        redir https://${product_host}{uri} permanent
    }
    header {
        Strict-Transport-Security "max-age=31536000; includeSubDomains"
        X-Content-Type-Options "nosniff"
        X-Frame-Options "DENY"
    }
}

${public_hosts} {
    encode zstd gzip
    # Webhooks (RB2B, Stripe, GitHub, Twilio) and the relays that running sandboxes call for
    # their model requests go to the intake: a web-only slot that a deploy replaces without a
    # gap (activate_release.sh writes the upstream into ${intake_upstream}). The app answers
    # when no slot does. A procedure never retries a refused model request, so the relays
    # must never be without a listener.
    @intake path /webhooks/* /internal/codex-api/* /internal/agent-api/*
    handle @intake {
        import ${intake_upstream}
    }
    # Everything else goes to the app slot of the current release (${app_upstream}).
    handle {
        import ${app_upstream}
    }
    header {
        Strict-Transport-Security "max-age=31536000; includeSubDomains"
        X-Content-Type-Options "nosniff"
        X-Frame-Options "DENY"
    }
    log {
        output file /var/log/caddy/tin-lite-access.log
        format filter {
            import ${redact}
        }
    }
}
EOF
cat > "${redact}" <<'EOF'
wrap json
fields {
    request>headers>X-Tin-Codex-Grant delete
    request>headers>X-Goog-Api-Key delete
    request>headers>X-Tin-Extension-Id delete
    request>uri regexp "(/webhooks/rb2b/)[^/?]+|([?&](?:code|state)=)[^&]*" "${1}${2}REDACTED"
}
EOF
# The app's and the intake's upstreams live in their own files; each deploy points them at
# its new slots. A host from before the slots keeps its app on 8000 until then.
if [[ ! -f "${app_upstream}" ]]; then
  cat > "${app_upstream}" <<'EOF'
reverse_proxy 127.0.0.1:8000 {
    lb_try_duration 30s
    lb_try_interval 250ms
}
EOF
fi
if [[ ! -f "${intake_upstream}" ]]; then
  cat > "${intake_upstream}" <<'EOF'
reverse_proxy 127.0.0.1:8001 127.0.0.1:8000 {
    lb_policy first
    lb_try_duration 30s
    lb_try_interval 250ms
    fail_duration 10s
}
EOF
fi
caddy validate --config /etc/caddy/Caddyfile
touch /var/log/caddy/tin-lite-access.log
chown caddy:caddy /var/log/caddy/tin-lite-access.log
chmod 640 /var/log/caddy/tin-lite-access.log

# The template owns these keys; operator-added lines (billing, Stripe, pilot templates,
# private-workflow projects) are preserved so a redeploy cannot silently drop them.
runtime_env=/etc/tin-lite/runtime.env
runtime_env_next="$(mktemp /etc/tin-lite/.runtime.env.XXXXXX)"
authorized_parties="https://${product_host},http://127.0.0.1:8000,http://localhost:8000"
if [[ -f "${runtime_env}" ]]; then
  existing_parties="$(sed -n 's/^CLERK_AUTHORIZED_PARTIES=//p' "${runtime_env}" | tail -n 1)"
  if [[ -n "${existing_parties}" ]]; then
    authorized_parties="${existing_parties},${authorized_parties}"
  fi
fi
if [[ -n "${app_url:-}" ]]; then
  authorized_parties="${authorized_parties},${app_url}"
fi
if [[ -n "${legacy_url:-}" ]]; then
  authorized_parties="${authorized_parties},${legacy_url}"
fi
proxy_host="tin-lite-proxy.${TIN_LITE_STATIC_IP//./-}.sslip.io"
egress_hosts="${TIN_LITE_STATIC_IP},${technical_host},${product_host},${proxy_host}"
if [[ -n "${legacy_url:-}" ]]; then
  egress_hosts="${egress_hosts},${legacy_url#https://}"
fi
authorized_parties="$(printf '%s' "${authorized_parties}" | awk -v RS=, '!seen[$0]++ {printf "%s%s", sep, $0; sep=","}')"
cat > "${runtime_env_next}" <<EOF
TIN_LITE_PUBLIC_URL=https://${product_host}
CLERK_AUTHORIZED_PARTIES=${authorized_parties}
TIN_LITE_PROXY_URL=https://${proxy_host}:8888
TIN_LITE_PROXY_GRANT_DIR=/var/lib/tin-lite-proxy-grants
TIN_LITE_EGRESS_ALLOW_HOSTS=${egress_hosts}
UV_CACHE_DIR=/var/cache/tin-lite-uv
EOF
if [[ -n "${app_url:-}" ]]; then
  printf '%s\n' "TIN_LITE_APP_URL=${app_url}" >> "${runtime_env_next}"
fi
if [[ -n "${legacy_url:-}" ]]; then
  printf '%s\n' "TIN_LITE_LEGACY_PUBLIC_URL=${legacy_url}" >> "${runtime_env_next}"
fi
if [[ -f "${runtime_env}" ]]; then
  while IFS= read -r line; do
    key="${line%%=*}"
    case "${key}" in TIN_LITE_AUTH_JSON_PATHS|TIN_LITE_BROKER_GRANT_TTL|TIN_LITE_CODEX_AUTH_JSON) continue ;; esac
    if [[ -n "${key}" && "${key}" != \#* && "${line}" == *=* ]] \
      && ! grep -q "^${key}=" "${runtime_env_next}"; then
      printf '%s\n' "${line}" >> "${runtime_env_next}"
    fi
  done < "${runtime_env}"
  cp -p "${runtime_env}" "${runtime_env}.before-$(date -u +%Y%m%dT%H%M%SZ)"
fi
# Sandbox selection is operator-owned, just like isolated/browser profiles. Only
# supply the bootstrap default when no selection has been configured yet.
if ! grep -q '^TIN_LITE_E2B_TEMPLATE=' "${runtime_env_next}"; then
  printf '%s\n' 'TIN_LITE_E2B_TEMPLATE=tin-lite-codex' >> "${runtime_env_next}"
fi
mv "${runtime_env_next}" "${runtime_env}"
chmod 640 /etc/tin-lite/runtime.env
chown root:tinlite /etc/tin-lite/runtime.env

# The app (HTTP, the Temporal worker and the background loops) runs in slots, one per port, so
# a deploy never waits for the work a release holds. activate_release.sh hands the old slot
# over (SIGUSR1: its worker stops taking work and finishes what it holds, its loops stop, HTTP
# keeps serving), starts the new release in a free slot, points Caddy at it, then stops the
# old slot without waiting. The old slot finishes its activities within
# TIN_LITE_WORKER_GRACEFUL_SHUTDOWN_SECONDS (the longest native activity is 85 minutes), then
# stops HTTP. The venv's own entry point runs as the main process, so the hand-over signal
# reaches the server itself.
cat > /etc/systemd/system/tin-lite-app@.service <<'UNIT'
[Unit]
Description=Tin Lite app on port %i (API, Temporal worker and background loops)
After=network-online.target tin-lite-proxy.service caddy.service
Wants=network-online.target

[Service]
Type=simple
User=tinlite
Group=tinlite
WorkingDirectory=/opt/tin-lite/current
EnvironmentFile=/etc/tin-lite/clerk.env
EnvironmentFile=/etc/tin-lite/runtime.env
Environment=TIN_LITE_PORT=%i
Environment=TIN_LITE_WORKER_GRACEFUL_SHUTDOWN_SECONDS=5400
# A procedure running across a restart keeps its proxy grant; only grants older than any can
# live (proxy_grants.MAX_TTL_SECONDS, 121 minutes) are removed here.
ExecStartPre=/usr/bin/find /var/lib/tin-lite-proxy-grants -type f -mmin +125 -delete
ExecStart=/opt/tin-lite/current/.venv/bin/tin-lite serve
Restart=always
RestartSec=5
# The worker's drain (5400s) and its margin (60s), then HTTP's 20s.
TimeoutStopSec=5700
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/var/cache/tin-lite-uv /var/lib/tin-lite-proxy-grants

[Install]
WantedBy=multi-user.target
UNIT

# The intake: the same release, web-only (no Temporal worker, no background loops), one slot
# per port. activate_release.sh starts a slot on a free port for each release, points Caddy at
# it, then stops the old slot without waiting: the old slot stops listening at once and gets
# TIN_LITE_HTTP_DRAIN_SECONDS to finish the requests it holds. An agent's relay request can
# take 25 minutes (agent_api_relay.REQUEST_SECONDS).
cat > /etc/systemd/system/tin-lite-intake@.service <<'UNIT'
[Unit]
Description=Tin Lite intake on port %i (webhooks and sandbox relays, web-only)
After=network-online.target caddy.service
Wants=network-online.target

[Service]
Type=simple
User=tinlite
Group=tinlite
WorkingDirectory=/opt/tin-lite/current
EnvironmentFile=/etc/tin-lite/clerk.env
EnvironmentFile=/etc/tin-lite/runtime.env
Environment=TIN_LITE_WEB_ONLY=true
Environment=TIN_LITE_PORT=%i
Environment=TIN_LITE_DB_POOL_MAX=3
Environment=TIN_LITE_HTTP_DRAIN_SECONDS=1560
ExecStart=/usr/local/bin/uv run --frozen --no-dev tin-lite serve
# uv exits 143 after the server inside it has shut down cleanly on SIGTERM.
SuccessExitStatus=143
Restart=always
RestartSec=5
TimeoutStopSec=1620
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/var/cache/tin-lite-uv

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
# A new host has no app or intake slot yet; the first release activation starts them. A host
# with the older single units (tin-lite-switchboard, tin-lite-intake) keeps them until
# activate_release.sh replaces them.
systemctl enable caddy
# A reload keeps proxied requests running (a sandbox's model request among them); a restart
# would cut them.
if systemctl is-active --quiet caddy; then
  systemctl reload caddy
else
  systemctl restart caddy
fi
source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
bash "${source_dir}/install_forward_proxy.sh"
# Old values may remain in root-owned runtime backups, but no service accepts them.
rm -f /etc/tin-lite/proxy-password /etc/tinyproxy/tinyproxy.conf
