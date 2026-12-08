#!/usr/bin/env bash
# Activate an uploaded release on this host. deploy.sh uploads everything into a private
# per-deploy directory and runs this script as root; everything below happens under one host
# lock, so deploys by people and by CI never interleave.
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "run as root" >&2
  exit 64
fi
if [[ ! "${1:-}" =~ ^[0-9a-f]{40}$ ]]; then
  echo "a full git SHA is required" >&2
  exit 64
fi

# deploy.sh uploads into a private per-deploy directory; /tmp is the older layout.
upload_dir="${TIN_LITE_UPLOAD_DIR:-/tmp}"
if [[ "${upload_dir}" != /tmp && ! "${upload_dir}" =~ ^/tmp/tin-deploy\.[A-Za-z0-9]{10}$ ]]; then
  echo "TIN_LITE_UPLOAD_DIR must be /tmp or a deploy directory under it" >&2
  exit 64
fi

cleanup() {
  rm -f "${upload_dir}/tin-lite-github-app.pem"
}
trap cleanup EXIT

exec 9>/run/tin-lite-deploy.lock
if ! flock -w 1800 9; then
  echo "another deploy holds the host lock" >&2
  exit 75
fi

# The root disk has run out of inodes before (hundreds of releases); stop before it does.
inode_use="$(df --output=ipcent /opt/tin-lite | tail -n 1 | tr -dc '0-9')"
if (( inode_use >= 90 )); then
  echo "inode use on /opt/tin-lite is ${inode_use}%; prune releases before deploying" >&2
  exit 74
fi

# Host setup (Caddy, forward proxy, units) runs only when its scripts changed: it restarts
# the proxy that in-flight sandboxes use. TIN_LITE_FORCE_HOST_INSTALL=1 forces it.
if [[ -f "${upload_dir}/install_switchboard.sh" ]]; then
  infra_hash="$(cd "${upload_dir}" && cat install_switchboard.sh install_forward_proxy.sh \
    proxy_policy.py proxy_grants.py | sha256sum | cut -d' ' -f1)"
  if [[ "${TIN_LITE_FORCE_HOST_INSTALL:-0}" == "1" ]] ||
    [[ "$(cat /etc/tin-lite/host-install.sha256 2>/dev/null)" != "${infra_hash}" ]]; then
    echo "host setup changed; installing"
    bash "${upload_dir}/install_switchboard.sh"
    printf '%s\n' "${infra_hash}" > /etc/tin-lite/host-install.sha256
  fi
fi

release_sha="$1"
release_dir="/opt/tin-lite/releases/${release_sha}"
previous="$(readlink /opt/tin-lite/current || true)"
echo "current release: ${previous:-none}"
install -d -m 750 -o tinlite -g tinlite "${release_dir}"
tar -xzf "${upload_dir}/tin-lite-release.tar.gz" -C "${release_dir}"
if [[ -f "${upload_dir}/tin-lite-github-app.pem" ]]; then
  install -m 640 -o root -g tinlite \
    "${upload_dir}/tin-lite-github-app.pem" /etc/tin-lite/github-app.pem
  sed -i \
    's#^TIN_LITE_GITHUB_APP_PRIVATE_KEY_PATH=.*#TIN_LITE_GITHUB_APP_PRIVATE_KEY_PATH=/etc/tin-lite/github-app.pem#' \
    "${upload_dir}/tin-lite.env"
fi
# An uploaded .env wins; otherwise the release env kept on the host is used.
release_env="${upload_dir}/tin-lite.env"
if [[ ! -f "${release_env}" ]]; then
  release_env=/etc/tin-lite/release.env
fi
if [[ ! -f "${release_env}" ]]; then
  echo "no release env: upload .env or keep /etc/tin-lite/release.env on the host" >&2
  exit 66
fi
install -m 640 -o tinlite -g tinlite "${release_env}" "${release_dir}/.env"
chown -R tinlite:tinlite "${release_dir}"

sudo -u tinlite env UV_CACHE_DIR=/var/cache/tin-lite-uv \
  /usr/local/bin/uv sync --frozen --no-dev --directory "${release_dir}"

# Migrations run from the new release, under the service env, before it goes live.
if [[ "${TIN_LITE_RUN_MIGRATIONS:-0}" == "1" ]]; then
  systemd-run --wait --pipe --collect -p User=tinlite -p WorkingDirectory="${release_dir}" \
    -p EnvironmentFile=/etc/tin-lite/clerk.env -p EnvironmentFile=/etc/tin-lite/runtime.env \
    -E UV_CACHE_DIR=/var/cache/tin-lite-uv \
    /usr/local/bin/uv run --frozen --no-dev tin-lite migrate
fi

ln -sfn "${release_dir}" /opt/tin-lite/current
systemctl enable tin-lite-switchboard
restarts_before="$(systemctl show -p NRestarts --value tin-lite-switchboard)"
restarted_at="$(date '+%Y-%m-%d %H:%M:%S')"
restart_began=${SECONDS}
# A restart drains the Temporal worker first (up to the unit's stop timeout).
systemctl restart tin-lite-switchboard

rm -f "${upload_dir}/tin-lite-release.tar.gz" "${upload_dir}/tin-lite.env"

# /healthz stays 200 from the old process while it drains, so judge the new one by its own
# startup line and the restart counter. A failure stops here and is reported; nothing is
# rolled back automatically, because a release may have changed the catalog for good.
deadline=$((SECONDS + ${TIN_LITE_STARTUP_TIMEOUT:-420}))
# grep -c reads the whole journal: grep -q would stop early, journalctl would get SIGPIPE,
# and pipefail would turn a found line into a failure.
started() {
  local count
  count="$(journalctl -u tin-lite-switchboard --since "${restarted_at}" --no-pager -q |
    grep -c "Application startup complete" || true)"
  (( count > 0 ))
}
until started; do
  if [[ "$(systemctl show -p NRestarts --value tin-lite-switchboard)" != "${restarts_before}" ]]; then
    echo "the new release is restarting; it did not start cleanly (previous: ${previous})" >&2
    journalctl -u tin-lite-switchboard --since "${restarted_at}" --no-pager -q | tail -n 40 >&2
    exit 71
  fi
  if (( SECONDS > deadline )); then
    echo "the new release did not report startup in time (previous: ${previous})" >&2
    journalctl -u tin-lite-switchboard --since "${restarted_at}" --no-pager -q | tail -n 40 >&2
    exit 72
  fi
  sleep 5
done
echo "release ${release_sha} started after $((SECONDS - restart_began))s"

# The intake (webhooks, and the relays running sandboxes call for every model request) moves to
# the release without a gap. A new slot starts on a free port while the old one keeps serving;
# once it answers, Caddy is pointed at it (a reload keeps proxied requests running) and the old
# slot is stopped without waiting. It stops listening at once and finishes the requests it
# holds within its drain (tin-lite-intake@.service). Any failure here is reported, not fatal:
# the old slot, or the main process behind it, keeps answering.
intake_upstream=/etc/caddy/tin-lite-intake.caddy
if systemctl cat tin-lite-intake@.service >/dev/null 2>&1 && [[ -f "${intake_upstream}" ]]; then
  old_slots=()
  while read -r unit _; do
    [[ "${unit}" =~ ^tin-lite-intake@([0-9]+)\.service$ ]] && old_slots+=("${BASH_REMATCH[1]}")
  done < <(systemctl list-units 'tin-lite-intake@*.service' --all --plain --no-legend \
    --state=active,activating,reloading)
  slot=""
  for port in 8001 8002 8003 8004 8005 8006; do
    unit="tin-lite-intake@${port}.service"
    state="$(systemctl show -p ActiveState --value "${unit}")"
    if [[ "${state}" != inactive && "${state}" != failed ]]; then
      continue  # serving, or still finishing an older release's requests
    fi
    if ss -Hltn "sport = :${port}" | grep -q .; then
      continue  # the older single intake unit, or anything else, listens here
    fi
    slot="${port}"
    break
  done
  if [[ -z "${slot}" ]]; then
    echo "every intake slot is still finishing requests; the intake stays on its release" >&2
  else
    systemctl reset-failed "tin-lite-intake@${slot}.service" 2>/dev/null || true
    systemctl start "tin-lite-intake@${slot}.service" || true
    intake_deadline=$((SECONDS + 180))
    until curl -fsS -o /dev/null --max-time 5 "http://127.0.0.1:${slot}/healthz"; do
      if (( SECONDS > intake_deadline )) ||
        [[ "$(systemctl show -p ActiveState --value "tin-lite-intake@${slot}.service")" == failed ]]; then
        echo "intake slot ${slot} did not answer; the intake stays on its release" >&2
        journalctl -u "tin-lite-intake@${slot}.service" --since "-5min" --no-pager -q |
          tail -n 20 >&2
        systemctl stop --no-block "tin-lite-intake@${slot}.service"
        slot=""
        break
      fi
      sleep 2
    done
  fi
  if [[ -n "${slot}" ]]; then
    cp -p "${intake_upstream}" "${intake_upstream}.previous"
    cat > "${intake_upstream}.next" <<EOF
reverse_proxy 127.0.0.1:${slot} 127.0.0.1:8000 {
    lb_policy first
    lb_try_duration 30s
    lb_try_interval 250ms
    fail_duration 10s
}
EOF
    mv "${intake_upstream}.next" "${intake_upstream}"
    if systemctl reload caddy; then
      echo "intake moved to slot ${slot}"
      systemctl enable "tin-lite-intake@${slot}.service" 2>/dev/null || true
      for port in "${old_slots[@]}"; do
        if [[ "${port}" != "${slot}" ]]; then
          systemctl disable "tin-lite-intake@${port}.service" 2>/dev/null || true
          systemctl stop --no-block "tin-lite-intake@${port}.service"
        fi
      done
      # The older single intake unit (port 8001) is replaced by the slots.
      if [[ -f /etc/systemd/system/tin-lite-intake.service ]]; then
        systemctl disable tin-lite-intake.service 2>/dev/null || true
        systemctl stop --no-block tin-lite-intake.service
        rm -f /etc/systemd/system/tin-lite-intake.service
        systemctl daemon-reload
        systemctl reset-failed tin-lite-intake.service 2>/dev/null || true
      fi
    else
      echo "Caddy did not take the new intake slot; it stays on the previous one" >&2
      mv "${intake_upstream}.previous" "${intake_upstream}"
      systemctl reload caddy || true
      systemctl stop --no-block "tin-lite-intake@${slot}.service"
    fi
  fi
fi

# Keep the newest 20 releases, plus whatever current and the previous release point at.
keep_current="$(readlink -f /opt/tin-lite/current)"
keep_previous="$(readlink -f "${previous:-/nonexistent}" 2>/dev/null || true)"
ls -1dt /opt/tin-lite/releases/*/ 2>/dev/null | tail -n +21 | while read -r old; do
  old="${old%/}"
  if [[ "${old}" != "${keep_current}" && "${old}" != "${keep_previous}" ]]; then
    rm -rf --one-file-system "${old}"
  fi
done
