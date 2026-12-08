# Procedures across restarts

A deploy restarts the switchboard, and with it the Temporal worker. Agentic procedures
(`codex.procedure`: blog posts, intel judges, audits) run for up to an hour in an E2B sandbox,
and until December 2026 a restart ended them. The worker drained for up to 300 seconds, then
cancelled the activity. The activity's cleanup deleted the healthy sandbox, and the retry
refused to buy the attempt again. Between 2026-12-03 and 12-08 five deploys ended seven paid
attempts this way, and three daily briefs with them.

A restart now ends nothing that is still running in a sandbox.

## How a procedure outlives its worker

1. **Custody when it starts.** Once the procedure command is running, the runtime reports the
   procedure's pid, the digest of its proxy grant, and the secrets the sandbox holds. The
   secrets are sealed with Tin's credential key and bound to the run
   (`codex_api.custody_cipher`). All three are saved on the attempt's receipt as `custody`.
   The secrets are never stored in clear, and they are dropped when the attempt ends.
2. **Letting go.** The worker signals when it is stopping
   (`activity.wait_for_worker_shutdown`). The runtime then disconnects from the command
   without killing it and raises `ProcedureDetached`, recording how many stdout lines it
   handled (`lines_seen`). Nothing is killed or failed, no rollouts are captured, and the proxy
   grant file stays. The activity fails with a retryable `ProcedureDetached` error, so the
   drain ends at once instead of after 300 seconds.
3. **Following.** Temporal retries the activity on the next worker. The procedure can be
   followed if its attempt is still `running`, holds `custody`, matches the run's generation,
   fencing token, lease, definition and sandbox, has at least a minute left, and its sandbox is
   running (`codex_api.follow_plan`). In that case the activity prepares the same inputs again.
   Those steps are idempotent: the sandbox is found by its execution key, the GitHub snapshot
   is pinned by its receipt, and new tool grants are additive. The activity then follows the
   procedure through its stdout and exit files, from `lines_seen` onward
   (`E2BRuntime._follow_procedure_and_kill`).
4. **Ending as usual.** The result is redacted with the unsealed secrets. Rollouts are
   captured, the sandbox is deleted and the proxy grant is revoked. The attempt completes
   with the same `grant_sha256`, so it is one paid attempt, with no second purchase.

Anything that cannot be followed keeps the established rule. If the sandbox is gone, the
attempt has expired, custody is missing or the seal does not open, the paid attempt is not
repeated and the run says why. A deployment without `TIN_LITE_INTEGRATION_CREDENTIAL_KEY`
cannot seal custody, so its procedures still end on restart.

While no worker follows a procedure, it keeps working. Its model requests go to the relay,
which admits them as long as the attempt is `running`. Its stdout lines are read later.
Usage is settled from the relay's own receipts, never from the controller's stdout.

## The relay never goes away

A sandbox never retries a model request (`request_max_retries = 0` in
`sandbox/codex_api_config.py`, so a request is paid for once). One refused or cut request ends
the procedure. On staging, the first test of this change showed exactly that: the worker let
go and the next worker followed, but Codex's first request arrived while the main process was
restarting and got a 502, and the procedure exited.

So the relays (`/internal/codex-api/*`, `/internal/agent-api/*`) and webhooks are not served
by the main process. Caddy sends them to the intake, a web-only process run as slots
(`tin-lite-intake@<port>.service`), and to the main process only when no slot answers. Each
release activation (`infra/activate_release.sh`):

1. starts a slot of the new release on a free port (8001 to 8006) and waits for its
   `/healthz`;
2. writes that port into `/etc/caddy/tin-lite-intake.caddy` and reloads Caddy, which keeps
   proxied requests running;
3. stops the old slot without waiting. It stops listening at once and has
   `TIN_LITE_HTTP_DRAIN_SECONDS` (26 minutes, above an agent's 25-minute relay request) to
   finish what it holds.

A deploy therefore waits for nothing that is running. A failed slot start, or six slots all
still draining, leaves the intake on its previous release and says so; it never stops the
deploy. Host setup reloads Caddy rather than restarting it, for the same reason.

## Limits

- Procedure activities allow ten attempts (`codex_execution.py`). Every restart a run lives
  through uses one, so a run can survive several deploys in an hour.
- The main process still serves the relay when no intake slot answers (a host whose slot
  failed to start). A restart then refuses a sandbox's requests for about a minute, which
  ends its procedure.
- Host setup still restarts the forward proxy when its scripts change, which cuts the
  sandboxes' open outside connections.
- Task turns (`project.task`) and design runs still end on restart. Task steering is sent on
  the command's stdin, which only the starting worker holds.
- The switchboard unit no longer wipes every proxy grant before it starts. It deletes only
  grants older than any grant can live (125 minutes, see
  [forward proxy security](forward-proxy-security.md)).
