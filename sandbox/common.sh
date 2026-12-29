# Shared by run_procedure.sh and run_task.sh, which source it.

# Credentials that must never reach a sandbox. A run that arrives with one is refused before
# anything is cloned or started, so no later step has to strip them again.
forbidden_credentials=(
  OPENAI_API_KEY CODEX_API_KEY TIN_LITE_LUNA_API_KEY ANTHROPIC_API_KEY GEMINI_API_KEY
  OPENROUTER_API_KEY FAL_KEY
  TIN_LITE_INTEGRATION_CREDENTIAL_KEY TIN_LITE_GOOGLE_OAUTH_CLIENT_SECRET
  TIN_LITE_GITHUB_APP_PRIVATE_KEY_PATH TIN_LITE_GITHUB_WEBHOOK_SECRET
)

# Stop the run and leave its cause where Tin reads it (codex_api.FAILURE_CAUSES).
# Usage: fail <cause> <exit status> <message>
fail() {
  printf 'TIN_RUN_FAILURE={"code":"%s"}\n' "$1"
  echo "$3" >&2
  exit "$2"
}

# The run's storage grants, its model route, and nothing that belongs to Tin itself.
require_run_settings() {
  local name
  for name in "${forbidden_credentials[@]}"; do
    if [[ -n "${!name:-}" ]]; then
      echo "API-key authentication is forbidden in a sandbox" >&2
      exit 70
    fi
  done
  if [[ "${TIN_PROCEDURE_ISOLATED:-}" != "1" || -n "${TIN_BROKER_GRANT:-}" ||
        -z "${TIN_CODEX_API_URL:-}" || -z "${TIN_CODEX_API_GRANT:-}" ]]; then
    echo "agent runs require protected API execution" >&2
    exit 64
  fi
  for name in TIN_EXECUTION_KEY TIN_SANDBOX_ID \
      TIN_CANONICAL_URL TIN_CANONICAL_AUTH_HEADER TIN_CANONICAL_BRANCH \
      TIN_EPHEMERAL_URL TIN_EPHEMERAL_AUTH_HEADER TIN_EPHEMERAL_BRANCH "$@"; do
    if [[ -z "${!name:-}" ]]; then
      echo "missing required run setting: ${name}" >&2
      exit 64
    fi
  done
}

# Git with one storage grant, for this command only: never in a remote's URL or configuration.
git_with() {
  local header="$1"
  shift
  GIT_TERMINAL_PROMPT=0 \
  GIT_CONFIG_COUNT=1 \
  GIT_CONFIG_KEY_0=http.extraHeader \
  GIT_CONFIG_VALUE_0="${header}" \
    git "$@"
}
canonical_git() { git_with "${TIN_CANONICAL_AUTH_HEADER}" "$@"; }
ephemeral_git() { git_with "${TIN_EPHEMERAL_AUTH_HEADER}" "$@"; }

# Clone the project's canonical branch into $1, committing as "$2" <$3>.
clone_project() {
  canonical_git clone --filter=blob:none --single-branch --branch "${TIN_CANONICAL_BRANCH}" \
    "${TIN_CANONICAL_URL}" "$1" >/dev/null
  git -C "$1" remote add ephemeral "${TIN_EPHEMERAL_URL}"
  git -C "$1" config user.name "$2"
  git -C "$1" config user.email "$3"
}

# The commit an earlier attempt pushed to the run's own branch, or nothing when there is none.
checkpoint_commit() {
  local line status=0
  line="$(ephemeral_git -C "$1" ls-remote --exit-code \
    ephemeral "refs/heads/${TIN_EPHEMERAL_BRANCH}" 2>/dev/null)" || status=$?
  if [[ "${status}" -eq 0 ]]; then
    printf '%s' "${line%%[[:space:]]*}"
  elif [[ "${status}" -ne 2 ]]; then
    echo "could not inspect the run's checkpoint branch" >&2
    return 68
  fi
}
