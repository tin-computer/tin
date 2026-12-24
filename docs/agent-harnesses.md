# Agent harnesses

A `codex.procedure` runs on Codex unless its definition names another harness. Tin
picks the harness and model for each procedure, in its definition:

```json
"procedure": {
  "agent": {"harness": "antigravity", "model": "gemini-4-neon", "effort": "high"}
}
```

`effort` is `low`, `medium`, `high` (default) or `xhigh`. Without `agent`, nothing
changes: Codex, its contracts, relay, rate cards and controller run as before. A run pins
the harness, its version, the model and effort it was admitted with. Changing a
procedure's agent is a definition change, so it affects future runs only.

The harnesses share everything around the agent: admission, the session budget and
per-workflow ceilings, receipts, the isolated sandbox and its egress fence, the
project-state checkout, connected repositories, `tin-run` tools, output checks, delivery,
review and recovery. The package itself (`PROMPT.md` and `skills/<name>/SKILL.md`) is the
same for every harness.

## One runner, two drivers

`sandbox/procedure.py` runs every procedure, whichever harness it names. The image installs these
files in `/opt/tin-lite` under their own names, owned by root:

| File | What it owns |
|---|---|
| `run_procedure.sh`, `run_task.sh` (`run-procedure`, `run-task`) | Clones, checkpoints and pushes; `common.sh` holds what both need |
| `procedure.py` | The run: the brief, the turns that send the agent back, verification, clean-up and freeze |
| `procedure_brief.py`, `procedure_result.py`, `pull_request.py` | What the agent is asked, what it must return, and the pull request's manifest |
| `harness_codex.py`, `harness_antigravity.py` | One harness's protocol: start, send, wait, resume, close (`harness.py`) |
| `task.py` | An interactive project task, on the same Codex client as procedures |
| `boundary.py` | The controller's side of the workspace: prepare, check, freeze, progress and failure lines |
| `sandbox_guard.py` | The root helper. Everything the agent runs starts here, as `tin-work` |

Behaviour that isn't about one harness's protocol belongs in `procedure.py`, so a fix reaches
both. Until December 2026 each harness had its own copy of the loop: the ignored-file clean-up went
into Antigravity's, and Codex runs kept losing finished pages to `node_modules` links.

- **Sending the agent back.** When the deliverable is missing or over its size, or the final reply
  is incomplete, the agent gets what to fix, up to three times, instead of failing the run.
- **Changes outside the declared outputs** are discarded rather than failing the run.
- **Clean-up.** A pull-request run's ignored files are removed (`git clean -fdX`) whether or not
  the run succeeded. The freeze then drops any link or special file the agent left.
- **A failed run's error.** When the freeze fails after a failed run, its error is printed beside
  the run's own instead of replacing it.
- **Why a run failed.** The controller prints one cause code (`TIN_RUN_FAILURE`). Tin stores the
  codes it knows on the attempt's receipt and shows their sentence (`codex_api.FAILURE_CAUSES`).
  No text from the run leaves with it.

- **A lost model connection.** The agent continues in the same conversation after a pause
  (`harness.RESUME_DELAYS`), as described in [when a provider fails](#when-a-provider-fails).

One behaviour stays with one driver: Antigravity needs a stop for commands that never return.
Codex's commands hand control back while they run.

These files are part of the sandbox image, so a change to them takes effect when the isolated,
browser API and Studio API images are rebuilt and their templates are switched, not at deploy.
The server accepts images from before and after the December 2026 rename of the root helper
(`isolated-procedure`), and new images keep that name as a link.

## Antigravity on Gemini 4 Neon

[Antigravity](https://antigravity.google/docs/cli/headless/) is Google's agent harness
for Gemini. Neon scores far higher inside it than in a minimal harness, so Tin runs
Google's harness rather than its own loop.

- **Image.** The isolated image carries `agy` 1.5.16, installed from Google's release
  archive and checked against its SHA-512. Auto-update is off and the update host is
  fenced. Before any spending, `sandbox_guard.py check-agent` must report the version
  the run pinned; an older image fails closed.
- **Model access.** The sandbox gets the run's grant as its Gemini key and
  `/internal/agent-api/{run_id}/gemini` as its Gemini base URL. The relay
  (`agent_api_relay.py`) holds Tin's key. It admits each request against the run's
  contract and budget through the same admission as the Codex relay, then prices the
  usage Google reports on the run's pinned card (`GEMINI_AGENT_CARD`) before the stream's
  last event reaches the harness. Antigravity also calls Flash-Lite for web search
  and as the first pass of its tool-call safety rater, and the card prices it. The rater
  escalates to Gemini 3.8 Flash with the whole trajectory, which cost about a fifth of a
  run; the relay refuses that model before admission (nothing is bought or recorded), and
  agy carries on. The sandbox, fence and run grants are Tin's boundary, not the rater. Google Search grounding is priced per query. See
  [When a provider fails](#when-a-provider-fails) for what the relay does when Google refuses
  or doesn't answer.
- **Process.** Codex keeps its model grant in a controller process and runs commands
  through its exec-server as `tin-work`. Antigravity has no such split, so the root helper
  starts the whole harness as `tin-work` (`sandbox_guard.py agent`). The agent's commands
  can therefore read the run's model grant and its `tin-run` grant. Both expire with the
  run, the model grant buys only the pinned models up to the run's ceiling, and the
  provider keys stay on the switchboard. The trusted controller (`procedure.py`)
  still owns Git, the result, verification and the freeze, and the worker cannot read it.
- **Freedom.** The brief gives the job, the inputs, where things are and the deliverable,
  not a method. The agent may search, read pages through the run's proxy, run commands,
  use subagents and work in `/home/tin-work/scratch`. It gets at least an hour. The limits are
  runaway guards: the ceiling at the relay, the sandbox timeout and a 65-minute idle stop,
  above the longest a model call can wait at the relay.
  The agent never publishes, sends or merges; Tin delivers after review.
- **Commands that never return.** A shell command blocks the agent until it exits, so a dev
  server started in the foreground used to leave the run silent until the idle stop failed it.
  The brief says to start servers and watchers with `run_command`'s `IsDaemon` or in the
  background. When a `run_command` is still running after 10 minutes anyway, the controller
  asks the root helper (`sandbox_guard.py stop-command`) to stop only that command: the one
  process tree under the harness that started closest to the step's start (within five
  seconds), never the harness, its shells, the servers it started before, or commands that
  started later, such as a subagent's. The helper first writes a note into the command's
  own output saying why and how to run it instead, so the tool call returns with that note
  and the agent carries on. The controller sees only the lead agent's steps, so a subagent's
  command is never stopped; the brief and the workflow's prompt bound subagents instead.
- **The sandbox's hour.** E2B ends a sandbox an hour after it starts and Tin can't extend it.
  The runtime passes E2B's own end time (`TIN_SANDBOX_ENDS_AT`) and the brief tells the agent
  when that is, so it can finish and hand back before it, and give subagents a time to report
  by.
- **Rollouts.** The controller writes the harness's event stream (the lead agent's steps, with
  tool output as the harness reports it) to a rollout file. Tin reads it every five minutes
  while the procedure runs and once more at the end, and a copy holding more replaces the
  stored one (never one cut to metadata by the size caps), so a sandbox that ends early still
  leaves the transcript up to the last snapshot. The stream carries the lead conversation only,
  so every four minutes and once after the freeze the root helper's `collect-transcripts` also
  copies each Antigravity conversation's own `transcript_full.jsonl` (falling back to
  `transcript.jsonl` when absent, subagents' included, from
  `~/.gemini/antigravity-cli/brain/<conversation>/.system_generated/logs/`) into
  `sessions/agy/`, one file per conversation, cut at a line end past 16 MB.
- **Finishing.** The harness returns `summary` and `message` (and `title` and `body`
  for a pull request) through a JSON schema.

## When a provider fails

Agent runs used to end at the first provider failure. In the 30 days to 2026-12-03, 13 of 72
Antigravity attempts failed. Eight of those were the relay's own 200-second wait for Google's
first answer, and three were E2B's stream to a healthy sandbox dropping. A run now carries on
through each of these.

**Google refuses or can't be reached.** A 429 or 5xx bills nothing, and neither does a request
that never connected. The relay sends it again itself, with backoff and Google's
`Retry-After`, for up to `UPSTREAM_RETRY_SECONDS` (3 minutes). The harness sees nothing in
that time. After it, the harness gets a retryable 503, and its own retries go through the relay
again. A request Google rejects as invalid (another 4xx) is not retried.

**Google doesn't answer.** Neon's slowest request in those 30 days took 328 seconds, and its
p99 was 146. On 2026-12-03 Neon queued even a one-word request for over a minute and left one
run's requests unanswered past 7 minutes four times while other runs got answers, and sending a
request again only put it back at the end of the queue. So the relay waits `HEADERS_SECONDS`
(15 minutes) for the first answer; waiting bills nothing. The relay's guard on one request
(`REQUEST_SECONDS`, 25 minutes) sits above that wait and the retries before it. The run's own
time limit still applies: a request can't wait past the end of its sandbox. A request
that gets no answer in that time, or whose stream breaks, may have been billed:

- The relay records it as `abandoned`. Its cost stays unknown, so its billing operation is
  absorbed at settlement, by Tin and never the founder.
- It no longer holds one of the run's request slots.
- The harness may send the same bytes again, which buys them again, up to `MAX_ABANDONED` (3)
  times a run.
- Past that, the request is refused as `model_unanswered`, and the run fails with that cause.
  The controller stops at once on that refusal, or on any other 409 from the relay, since a
  resumed conversation would send the same refused request again.

**The harness gives up.** agy 1.5.16 retries a failed model call 4 times over about
47 seconds and then exits, even with its input open. The controller then resumes the same
conversation (`sandbox_guard.py agent --conversation <id>`):

- It waits 30 s, 1, 2, 4 and 5 minutes before the five resumes.
- It tells the agent its session was restarted.
- The root helper copies Tin's skills in afresh for each resume, since the worker owns the
  folder they sit in.

The resumes are separate from the three turns that send the agent back to fix its deliverable.

**Codex.** Codex sends each model request once (`request_max_retries = 0`), so one lost request
ends its turn. The app-server and its thread stay up, and the controller starts a new turn on the
thread after the same pauses. What the relay does with the lost request (`codex_api_relay`):

- **No answer in 200 seconds, a 5xx or a broken stream** may have been billed. The receipt closes
  as `abandoned` with an unknown cost. A Codex session's request holds all the session has left,
  so its billing operation is `absorbed` at once instead of at settlement, and that amount funds
  the next request. The session's maximum doesn't grow and the founder never pays for the loss.
- **No connection at all** bought nothing: `not_sent`, at zero cost.
- **After `MAX_ABANDONED` (3) lost requests** in a run (or in one turn of a project task), the
  next is refused as `model_unanswered` and the run fails with that cause.
- **A 4xx, a rate limit or Tin's own refusal** is not resumed: the next request would meet it
  again.

The same bytes are never sent twice. A resumed turn carries the resume note, so it is a new
request. Project tasks don't resume by themselves; a lost request only stops blocking their next
turn.

**E2B's stream drops.** The procedure's stdout also goes to
`/home/user/.tin-lite/procedure-stdout`, and its exit status to `procedure-exit`. When the
stream ends for any reason other than the process exiting or Tin refusing a line, and the
sandbox has time left, Tin follows the process through those files instead of killing it. The
error the SDK raised doesn't matter: on 2026-12-09 a connection reset surfaced as connectrpc's
`ConnectError` caused by pyqwest's `ReadError`, matched no listed type, and Tin killed a healthy
sandbox. While following:

- It passes each line it hadn't yet seen to progress and accounting.
- It returns the result when the process exits.
- It fails plainly when the process is gone with no exit status, or E2B no longer has the
  sandbox.
- A read that fails is tried again: a transient failure until the sandbox's time is up, any
  other for 15 minutes in a row.

`is_transient` decides what counts as transient by walking the cause chain: E2B timeouts,
httpx, socket and TLS errors, anything from the transport libraries under the SDK (pyqwest,
httpcore, h2), Connect RPC codes such as `unavailable`, and gateway statuses (429, 5xx).

Steps before the procedure starts (checks, file writes, unpacking references) are safe to
repeat, and are retried for up to 2 minutes while E2B can't reach the sandbox. If E2B fails the
start itself, Tin checks whether the stdout file exists before starting again, so a procedure
is never started twice.

A worker restart (a deploy) lets go of a running procedure, and the next worker follows it to
its result: see [procedure restarts](procedure-restarts.md).

Daily intelligence's judges (`intel.world_judge`, `intel.client_judge`) run on Antigravity
only. They read the day through the image's `intel` command over a read-only file the root
helper installs after `check-intel`, and write their stories and brief through the run's own
`tin.intel` grant rather than a `tin-run` MCP server. See
[daily intelligence](daily-intelligence.md).

Codex only, for now: browser and Studio profiles, test identities, and diagram and video
procedures. Host-side output validators (for example `content-draft.v3`) still run after
the sandbox, as for Codex; they are not yet available to the agent inside the run.

## Operating it

- The switchboard needs `GEMINI_API_KEY`. Without it, a procedure that names Antigravity
  is refused at admission and no Gemini route is mounted.
- Rebuild the isolated image (`sandbox/template.py --only tin-lite-codex-isolated`) and
  set `TIN_LITE_E2B_ISOLATED_TEMPLATE` to it. The image keeps Codex unchanged.
- The Gemini project behind the key should have logging off in AI Studio: projects
  created on or after 2026-10-26 log Generate Content calls by default.
- Gemini 3.8 Flash's list price doubles on 2027-01-01. Add a new card before then. A
  pinned card is never changed.
