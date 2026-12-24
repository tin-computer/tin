#!/usr/bin/env bash
set -euo pipefail

umask 077

if [[ "${1:-}" == "--check-api" ]]; then
  printf 'TIN_TASK_API_READY_V1\n'
  exit 0
fi

source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
require_run_settings TIN_TASK_CONTEXT_B64

workspace=/home/user/project
# Codex writes rollouts under /home/user/.codex/sessions; the switchboard captures them
# before the sandbox is killed. Cleanup must never remove that directory.
result_file=/home/user/.tin-lite/task-result.json

cleanup() {
  exit_code=$?
  trap - EXIT
  rm -f "${result_file}"
  exit "${exit_code}"
}
trap cleanup EXIT

mkdir -p /home/user/.codex /home/user/.tin-lite
python3 /opt/tin-lite/codex_api_config.py

rm -rf "${workspace}"
clone_project "${workspace}" "Tin Task Agent" "task-agent@tin.local"
commit_sha="$(checkpoint_commit "${workspace}")"
if [[ -n "${commit_sha}" ]]; then
  ephemeral_git -C "${workspace}" fetch --quiet ephemeral "${commit_sha}"
  git -C "${workspace}" checkout --detach FETCH_HEAD >/dev/null
fi

TIN_TASK_RESULT_PATH="${result_file}" python3 /opt/tin-lite/task.py

if [[ -n "$(git -C "${workspace}" status --porcelain)" ]]; then
  git -C "${workspace}" add -A
  git -C "${workspace}" commit -m "Save project.task checkpoint" >/dev/null
fi

if ! git -C "${workspace}" diff --quiet "origin/${TIN_CANONICAL_BRANCH}" HEAD; then
  ephemeral_git -C "${workspace}" push ephemeral "HEAD:${TIN_EPHEMERAL_BRANCH}" >/dev/null
  printf 'TIN_TASK_HAS_CHANGES=1\n'
else
  printf 'TIN_TASK_HAS_CHANGES=0\n'
fi

base64 -w 0 "${result_file}" | sed 's/^/TIN_TASK_RESULT=/'
printf '\n'
