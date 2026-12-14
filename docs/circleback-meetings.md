# Circleback meetings

Circleback records a member's calls (Google Meet, Zoom, Teams, Slack huddles) and writes notes,
action items and a transcript. An automation in Circleback with a "Send webhook request" step
posts each meeting to a project's own address. Tin files it as one Markdown file under
`meetings/<folder>/` in the project's files, and adds a line to the project's log when it has one
(see [Work](work.md#the-log)); the same commit brings log.md up to date.

Today this is operator set-up for the team's own projects; there is no Integrations card yet.

## The address

- `tin-lite circleback set-up <project> --member <clerk user>` prints
  `https://<TIN_LITE_PUBLIC_URL>/webhooks/circleback/<token>` once. Tin keeps only the token's
  SHA-256. Running it again replaces the address. Files are committed as that member; if they
  leave the project, meetings wait with a named reason until someone sets it up again.
- Circleback signs each request: `X-Signature` is the HMAC-SHA256 hex digest of the raw body
  under the secret shown on the webhook step. `tin-lite circleback secret <project>` reads it
  from stdin (or `--secret-file`) and seals it with the integration credential key (context
  `circleback:<project>`). Once stored, a request without a valid signature gets 401. An empty
  secret removes it.
- `tin-lite circleback status <project>` shows filed, duplicate and waiting meetings and the
  last error.
- Answers: 404 for an unknown address, 413 for a body over `MAX_BODY` (checked while
  reading), 401 for a bad signature, 400 for a body that isn't a meeting, 503 when Tin
  couldn't keep it (Circleback retries on anything but 2xx), else 200.

## Where a meeting goes

`meetings/routing.json` in the project maps client folders to their people's email domains or
whole addresses:

```json
{"default": "tin", "clients": {"cruvo": ["getcruvo.com"], "databasin": ["databasin.ai"]}}
```

A domain also matches its subdomains. `team` lists our own people's addresses that never count
for a client, such as a teammate who came from a client and is still invited at the client's
address (`"team": ["alp@cruvo.app"]` while Cruvo lists `cruvo.app`). The folder with the most invited attendees wins; ties go to
the folder listed first. A meeting with nobody from a client (the team's own calls, huddles,
which have no invite list, prospects) goes to `default`. Without the file everything goes to
`tin`. The file is read at filing time, so a change applies to the next meeting.

The log line is fixed-form (folder and path); the meeting's title comes from whoever sent the
invite, so it stays in the meeting's own file. Meeting files are third-party words like any
call notes.

The file is `meetings/<folder>/<date>-<slug>-<id>.md`, dated in the project's timezone, with a
summary (Circleback's notes), action items as checkboxes and the transcript.

## Several recorders, retries and restarts

- Circleback retries a delivery up to nine times. The meeting ID is unique per project, so a
  retry is answered and not kept again.
- When several members record one call, each recording arrives on its own. The first is filed;
  later ones are kept as `duplicate_of` it and never filed: the same iCal UID within 12 hours
  (a weekly call shares its UID across weeks), or, with no invite, a start within 10 minutes and
  a length within 5 minutes or a quarter of the longer one. A per-project advisory lock keeps
  two recordings arriving together from both being filed.
- The endpoint keeps the payload and answers within `RECEIVE_SECONDS`; filing happens after, in
  the background. A meeting that couldn't be filed (the webhook intake answered while the main
  process restarted, files kept changing, the member left) is filed by the main process's sweep
  (`waiting_meetings_loop`, every minute, up to `MAX_ATTEMPTS`).
- The payload stays in Postgres only until the meeting is filed, then it is cleared; a
  duplicate's is never kept.

## Tasks from a call

Once a call is filed, the main process's sweep starts `meetings.tasks` for it (`start_tasks`,
as the member who set up the address, within two days of filing). It runs only when the call's
folder is a client on the [Work board](work.md) (`work_clients.slug`); a team call files nothing.

- One Gemini 4 Neon call (route `meetings.tasks`, high reasoning) reads the call next to the
  client's `company.md`, its log from the week before the call up to the call's day, its board
  (open items and those closed in the last 30 days), its streams with their steps and circles,
  the stream brief (`client-work/compendium/INDEX.md`) and the team members on the client's
  project. It starts from Circleback's action items, which are usually right about what was
  agreed, and checks each against the transcript and the board. It answers in a fixed schema:
  tasks, changes to open items, circles, changes to `company.md` section 13 (what the team told
  the client looks promising), and what it left out and why.
- Code checks every answer before it reaches the board: each one quotes the call (most of its
  word triples are in the call's file: notes, action items or transcript), a task that matches
  an open item's title is dropped as already there, owners and streams must be the ones it was
  given, a waiting task must say on whom. An answer that can't be used files nothing; it never
  fails the run.
- Tin files new tasks (`source: meeting`, `meeting_on` the call's day, the quote and the call's
  path in the detail) and adds notes or waiting/open changes to open items, `via: tin`,
  `client_id: tin:meeting-tasks`. The board shows them as from "Tin (meeting)"; the member who
  set up the address is the recorded actor, since Work needs a team member. It never marks
  anything done or changes a circle: those go in "For a person to confirm" in
  `<call>.tasks.md`, written next to the call with what was filed, changed and left out.
- When a team member tells the client on the call that a bet looks promising, changes one or
  drops one, the run suggests the section 13 line to add, change or remove, with the quote,
  under "Suggested for company.md section 13" in `<call>.tasks.md`. Tin never edits
  `company.md`: a person makes the change with Emre's OK, and the
  [weekly update](weekly-client-update.md) frames its highlights around the list.
- Each write has its receipt and each task an idempotency key from the meeting, so retries
  file nothing twice; the model is bought once per run.
- `tin-lite circleback tasks <project> on|off` switches it per address (on by default). Calls
  filed before migration 110 are marked as such and never get a run. A start that keeps
  failing gives up after `TASKS_ATTEMPTS` with its reason on the meeting row
  (`circleback status` shows it).

Code: `circleback.py`, `meeting_tasks.py`, `meeting_tasks_activities.py`, the `circleback` CLI
command, migrations 107 and 110.
