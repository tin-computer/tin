# Procedures across restarts

A deploy restarts the switchboard, and with it the Temporal worker. Agentic procedures
(`codex.procedure`: blog posts, intel judges, audits) run for up to an hour in an E2B sandbox,
and until December 2026 a restart ended them. The worker drained for up to 300 seconds, then
cancelled the activity. The activity's cleanup deleted the healthy sandbox, and the retry
refused to buy the attempt again. Between 2026-12-03 and 12-08 five deploys ended seven paid
attempts this way, and three daily briefs with them.

A deploy now ends nothing that is still running in a sandbox, and waits for nothing that is
running anywhere. Three parts make that work: a procedure outlives its worker, the relays never
lose their listener, and the app moves to a new release in a new slot while the old one
finishes its work. A replay check before each switch keeps open workflows from meeting code
they cannot replay.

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
the agent's turn; the controller resumes a lost one after a pause
([when a provider fails](agent-harnesses.md#when-a-provider-fails)), but each costs the run
time and one of the few it may lose. Before it could resume, the first staging test of this
change showed exactly that: the worker let go and the next worker followed, but Codex's first
request arrived while the main process was restarting and got a 502, and the procedure exited.

So the relays (`/internal/codex-api/*`, `/internal/agent-api/*`) and webhooks are not served
by the app. Caddy sends them to the intake, a web-only process run as slots
(`tin-lite-intake@<port>.service`), and to the app only when no slot answers. Each
release activation (`infra/activate_release.sh`):

1. starts a slot of the new release on a free port (8001 to 8006) and waits for its
   `/healthz`;
2. writes that port into `/etc/caddy/tin-lite-intake.caddy` and reloads Caddy, which keeps
   proxied requests running;
3. stops the old slot without waiting. It stops listening at once and has
   `TIN_LITE_HTTP_DRAIN_SECONDS` (26 minutes, above an agent's 25-minute relay request) to
   finish what it holds.

A failed slot start, or six slots all still draining, leaves the intake on its previous
release and says so; it never stops the deploy. Host setup reloads Caddy rather than
restarting it, for the same reason.

## The app moves without waiting

The app (HTTP, the Temporal worker and the background loops) runs as slots too
(`tin-lite-app@<port>.service`, ports 8010 to 8015). Caddy sends everything but the intake's
paths to the port in `/etc/caddy/tin-lite-app.caddy`. Each activation:

1. **Hands over.** It sends the serving slot SIGUSR1 (`serving.DrainingServer`). The slot's
   worker stops taking work and finishes what it holds; a running procedure lets go at once.
   Its background loops stop, so two releases never run the same loop. Its HTTP keeps serving.
2. **Starts the release** in a free slot. Its worker takes new work, and retried activities
   (procedures among them) land there.
3. **Moves Caddy** to it once its `/healthz` answers, with a reload.
4. **Stops the old slot without waiting.** It finishes its activities within
   `TIN_LITE_WORKER_GRACEFUL_SHUTDOWN_SECONDS` (90 minutes for a slot, above the longest
   native activity), then stops HTTP and exits.

So a long native step, such as writing a Start here plan or measuring AI answers, finishes
on the release it started on. Nothing is cut or done twice, and the deploy only waits for the new
release to start. The worker polls nowhere for the minute the new release takes to start; work
queues in Temporal meanwhile. The two releases never poll at the same time, so a workflow
never moves back to older code.

A failed start stops the activation and says so. The old slot has handed over by then: its
HTTP keeps serving, but no worker takes work until a release starts. That is no worse than a
crashed restart was, and nothing is rolled back automatically, because a release may have
changed the catalog for good. Six slots all still finishing work stop the deploy before
anything switches.

The single `tin-lite-switchboard.service` from before the slots was replaced by the first
activation (production on 2026-12-09, release bdb49b5a). It could not hand over, so it was
stopped before the first slot started, and the app answered 502 for 20 seconds. Its journal
keeps that name; the slots log under `tin-lite-app@<port>` and `tin-lite-intake@<port>`.

### Operating the slots

- Read the logs with `journalctl -u 'tin-lite-app@*'` (or `-u 'tin-lite-intake@*'`). The
  serving slot is the port in `/etc/caddy/tin-lite-app.caddy`.
- To pick up a runtime env change, run **deploy** by hand for main's commit. It moves to a fresh
  slot like any deploy. `systemctl restart` on the serving slot instead waits for its worker
  to finish (up to 90 minutes), and the app is down while the slot starts again.

## Open workflows replay before the switch

A deploy no longer waits for running work, so an open workflow (a blog post waiting days for
review, a weekly organic loop) continues on the new code. If that code schedules a different
command than the history holds, for example a step added without `workflow.patched`, the new
worker fails the workflow's task on every retry and the run hangs.

Before anything changes, activation runs `tin-lite replay-check` from the new release
(`replay_check.py`). It lists the open workflows on the deployment's task queue, fetches
their histories and replays them with the release's workflows, sandbox and interceptors.

- If any would not replay, the deploy stops with nothing switched and names each workflow
  (type, ID, run and the first line of the error). Keep the history with `workflow.patched`,
  or deploy anyway with `TIN_LITE_SKIP_REPLAY_CHECK=1`.
- An open workflow whose type the release no longer registers fails the check too, even when
  the serving release cannot run it either. Remove a type only after its open runs end. On
  2026-12-09 three runs of long-retired types, parked since September, stopped the production
  deploy until an operator terminated them.
- If the check cannot finish (Temporal unreachable, or past its 300-second budget), it says
  so and the deploy goes on, since the new worker meets the same Temporal.

## Limits

- Procedure activities allow ten attempts (`codex_execution.py`). Every restart a run lives
  through uses one, so a run can survive several deploys in an hour.
- The app still serves the relay when no intake slot answers (a host whose slot failed to
  start).
- Host setup still restarts the forward proxy when its scripts change, which cuts the
  sandboxes' open outside connections.
- A task turn (`project.task`) or design run is not handed to the next worker. It runs on in
  the old slot, so it finishes unless it outlasts the slot's 90-minute drain. A message sent
  to a running task after Caddy moves reaches the new release, which does not hold the turn's
  stdin, so the task reads it at its next turn instead.
- Overlapping slots cost memory and Postgres connections. Production's Postgres allows 25,
  3 of them reserved. An app slot's pool holds up to 10 and an intake slot's 3, so a
  retiring slot moves to a pool of 3 (`Database.retire_to`) when its hand-over or stop
  begins, and closes the large one once its connections come back. Until that existed, the
  old pool's idle connections and the new release's together hit the limit: on 2026-12-09
  two deploys answered 500 for 20 and 90 seconds, and the new intake slot failed to start
  until the old app slot exited. The staging VM (2 GB) has the least memory to spare.
- An app slot no longer wipes every proxy grant before it starts. It deletes only
  grants older than any grant can live (125 minutes, see
  [forward proxy security](forward-proxy-security.md)).

## Logs

Caddy's access log and its default log (where the proxy's error lines carry the request) go
through `/etc/caddy/tin-lite-redact.caddy`. It drops the run grants sandboxes send to the
relays (`X-Tin-Codex-Grant`, `X-Goog-Api-Key`) and the extension identity header, and masks
the RB2B webhook token in its path and OAuth `code` and `state` in callback query strings.
Caddy hides `Authorization` and cookies itself.
