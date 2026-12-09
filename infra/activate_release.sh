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

# A slot is free when its unit is neither serving nor finishing an older release's work and
# nothing else listens on its port. Prints the first free port of those given.
free_slot() {
  local prefix="$1" port state
  shift
  for port in "$@"; do
    state="$(systemctl show -p ActiveState --value "${prefix}@${port}.service")"
    if [[ "${state}" != inactive && "${state}" != failed ]]; then
      continue
    fi
    if ss -Hltn "sport = :${port}" | grep -q .; then
      continue
    fi
    echo "${port}"
    return 0
  done
  return 1
}

# The ports of a template's slots that are serving (not the ones already stopping).
serving_slots() {
  local prefix="$1" unit
  while read -r unit _; do
    if [[ "${unit}" =~ ^${prefix}@([0-9]+)\.service$ ]]; then
      echo "${BASH_REMATCH[1]}"
    fi
  done < <(systemctl list-units "${prefix}@*.service" --all --plain --no-legend \
    --state=active,activating,reloading)
}

# Open workflows replay against the new code before anything changes (replay_check.py). A
# deploy no longer waits for running work, so a change that breaks a waiting history would
# hang that run on the new worker. An incompatible change stops the deploy here; a check that
# cannot finish is reported and the deploy goes on, since the new worker meets the same
# Temporal.
if [[ "${TIN_LITE_SKIP_REPLAY_CHECK:-0}" == "1" ]]; then
  echo "the replay check was skipped (TIN_LITE_SKIP_REPLAY_CHECK=1)"
else
  replay_status=0
  systemd-run --wait --pipe --collect --quiet -p User=tinlite -p WorkingDirectory="${release_dir}" \
    -p EnvironmentFile=/etc/tin-lite/clerk.env -p EnvironmentFile=/etc/tin-lite/runtime.env \
    -E UV_CACHE_DIR=/var/cache/tin-lite-uv \
    /usr/local/bin/uv run --frozen --no-dev tin-lite replay-check || replay_status=$?
  if (( replay_status == 1 )); then
    echo "open workflows would not replay on this release; nothing was switched. Keep their" \
      "history with workflow.patched, or deploy anyway with TIN_LITE_SKIP_REPLAY_CHECK=1" >&2
    exit 76
  elif (( replay_status != 0 )); then
    echo "the replay check did not finish (status ${replay_status}); deploying without it" >&2
  fi
fi

# Migrations run from the new release, under the service env, before it goes live.
if [[ "${TIN_LITE_RUN_MIGRATIONS:-0}" == "1" ]]; then
  systemd-run --wait --pipe --collect -p User=tinlite -p WorkingDirectory="${release_dir}" \
    -p EnvironmentFile=/etc/tin-lite/clerk.env -p EnvironmentFile=/etc/tin-lite/runtime.env \
    -E UV_CACHE_DIR=/var/cache/tin-lite-uv \
    /usr/local/bin/uv run --frozen --no-dev tin-lite migrate
fi

# The app (HTTP, the Temporal worker and the background loops) moves to the release without
# waiting for the work the old one holds (tin-lite-app@.service):
#   1. the old slot hands over (SIGUSR1): its worker stops taking work and finishes what it
#      holds, its loops stop, and its HTTP keeps serving;
#   2. the release starts in a free slot and its worker takes the work from there (a running
#      procedure is followed where the old worker let go);
#   3. once it answers, Caddy points at it (a reload keeps proxied requests running);
#   4. the old slot is stopped without waiting: it finishes its activities, then stops HTTP.
app_upstream=/etc/caddy/tin-lite-app.caddy
if ! systemctl cat tin-lite-app@.service >/dev/null 2>&1 || [[ ! -f "${app_upstream}" ]]; then
  echo "host setup has no app slots yet; deploy with TIN_LITE_FORCE_HOST_INSTALL=1" >&2
  exit 69
fi
mapfile -t old_apps < <(serving_slots tin-lite-app)
if ! app_port="$(free_slot tin-lite-app 8010 8011 8012 8013 8014 8015)"; then
  echo "every app slot is still finishing an older release's work; nothing was switched" >&2
  exit 73
fi
app_unit="tin-lite-app@${app_port}.service"

ln -sfn "${release_dir}" /opt/tin-lite/current
rm -f "${upload_dir}/tin-lite-release.tar.gz" "${upload_dir}/tin-lite.env"

for port in "${old_apps[@]}"; do
  systemctl kill --kill-whom=main --signal=SIGUSR1 "tin-lite-app@${port}.service" || true
done
if [[ -f /etc/systemd/system/tin-lite-switchboard.service ]]; then
  # The single unit from before the slots cannot hand over, and its background loops run until
  # it exits. Once, it is stopped before the first slot starts, as a restart did: its worker
  # drains (up to 300s) while its HTTP serves, then the app is down until the slot answers.
  systemctl disable tin-lite-switchboard 2>/dev/null || true
  systemctl stop tin-lite-switchboard || true
fi

systemctl reset-failed "${app_unit}" 2>/dev/null || true
restarts_before="$(systemctl show -p NRestarts --value "${app_unit}")"
started_at="$(date '+%Y-%m-%d %H:%M:%S')"
start_began=${SECONDS}
systemctl start "${app_unit}" || true

# The slot listens only once its startup is complete. A failure stops here and is reported;
# nothing is rolled back automatically, because a release may have changed the catalog for
# good. The old slot has handed over: its HTTP keeps serving, but its worker takes no work.
failed_start() {
  echo "$1 (previous: ${previous}; the old slot serves HTTP but takes no work)" >&2
  journalctl -u "${app_unit}" --since "${started_at}" --no-pager -q | tail -n 40 >&2
}
deadline=$((SECONDS + ${TIN_LITE_STARTUP_TIMEOUT:-420}))
until curl -fsS -o /dev/null --max-time 5 "http://127.0.0.1:${app_port}/healthz" 2>/dev/null; do
  if [[ "$(systemctl show -p NRestarts --value "${app_unit}")" != "${restarts_before}" ]] ||
    [[ "$(systemctl show -p ActiveState --value "${app_unit}")" == failed ]]; then
    failed_start "the new release is restarting; it did not start cleanly"
    exit 71
  fi
  if (( SECONDS > deadline )); then
    failed_start "the new release did not report startup in time"
    exit 72
  fi
  sleep 3
done

cp -p "${app_upstream}" "${app_upstream}.previous"
cat > "${app_upstream}.next" <<EOF
reverse_proxy 127.0.0.1:${app_port} {
    lb_try_duration 30s
    lb_try_interval 250ms
}
EOF
mv "${app_upstream}.next" "${app_upstream}"
if ! systemctl reload caddy; then
  mv "${app_upstream}.previous" "${app_upstream}"
  systemctl reload caddy || true
  echo "Caddy did not take app slot ${app_port}; it serves from the previous slot, which" \
    "takes no work. Reload Caddy once fixed." >&2
  exit 74
fi
echo "release ${release_sha} serves from app slot ${app_port} after $((SECONDS - start_began))s"
systemctl enable "${app_unit}" 2>/dev/null || true
for port in "${old_apps[@]}"; do
  if [[ "${port}" != "${app_port}" ]]; then
    systemctl disable "tin-lite-app@${port}.service" 2>/dev/null || true
    systemctl stop --no-block "tin-lite-app@${port}.service"
  fi
done
if [[ -f /etc/systemd/system/tin-lite-switchboard.service ]]; then
  rm -f /etc/systemd/system/tin-lite-switchboard.service
  systemctl daemon-reload
  systemctl reset-failed tin-lite-switchboard.service 2>/dev/null || true
fi

# The intake (webhooks, and the relays running sandboxes call for every model request) moves to
# the release without a gap. A new slot starts on a free port while the old one keeps serving;
# once it answers, Caddy is pointed at it (a reload keeps proxied requests running) and the old
# slot is stopped without waiting. It stops listening at once and finishes the requests it
# holds within its drain (tin-lite-intake@.service). Any failure here is reported, not fatal:
# the old slot, or the app behind it, keeps answering.
intake_upstream=/etc/caddy/tin-lite-intake.caddy
if systemctl cat tin-lite-intake@.service >/dev/null 2>&1 && [[ -f "${intake_upstream}" ]]; then
  mapfile -t old_slots < <(serving_slots tin-lite-intake)
  if ! slot="$(free_slot tin-lite-intake 8001 8002 8003 8004 8005 8006)"; then
    slot=""
    echo "every intake slot is still finishing requests; the intake stays on its release" >&2
  else
    systemctl reset-failed "tin-lite-intake@${slot}.service" 2>/dev/null || true
    systemctl start "tin-lite-intake@${slot}.service" || true
    intake_deadline=$((SECONDS + 180))
    until curl -fsS -o /dev/null --max-time 5 "http://127.0.0.1:${slot}/healthz" 2>/dev/null; do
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
reverse_proxy 127.0.0.1:${slot} 127.0.0.1:${app_port} {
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
      fi
      systemctl reset-failed tin-lite-intake.service 2>/dev/null || true
    else
      echo "Caddy did not take the new intake slot; it stays on the previous one" >&2
      mv "${intake_upstream}.previous" "${intake_upstream}"
      systemctl reload caddy || true
      systemctl stop --no-block "tin-lite-intake@${slot}.service"
    fi
  else
    # The intake stays, but its fallback follows the app to its new slot.
    sed -i -E "s#^reverse_proxy (127\.0\.0\.1:[0-9]+) 127\.0\.0\.1:[0-9]+ #reverse_proxy \1 127.0.0.1:${app_port} #" \
      "${intake_upstream}"
    systemctl reload caddy || true
  fi
fi

# Slots that ended badly before (a release that never started) keep their journal; only their
# failed state is cleared, so the host's unit list shows what is serving.
systemctl reset-failed 'tin-lite-app@*.service' 'tin-lite-intake@*.service' 2>/dev/null || true

# Keep the newest 20 releases, plus whatever current and the previous release point at.
keep_current="$(readlink -f /opt/tin-lite/current)"
keep_previous="$(readlink -f "${previous:-/nonexistent}" 2>/dev/null || true)"
ls -1dt /opt/tin-lite/releases/*/ 2>/dev/null | tail -n +21 | while read -r old; do
  old="${old%/}"
  if [[ "${old}" != "${keep_current}" && "${old}" != "${keep_previous}" ]]; then
    rm -rf --one-file-system "${old}"
  fi
done
