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
summary (Circleback's notes), action items as checkboxes and the transcript. A call recorded by
several members is filed from its longest recording, with each other recording's notes and
action items under "Other recordings of this call", before the transcript.

## Several recorders, retries and restarts

- Circleback retries a delivery up to nine times. The meeting ID is unique per project, so a
  retry is answered and not kept again.
- When several members record one call, each recording arrives on its own, within minutes of
  the first. The first is the call's row; later ones are kept as `duplicate_of` it: the same
  iCal UID within 12 hours (a weekly call shares its UID across weeks), or, with no invite, a
  start within 10 minutes and a length within 5 minutes or a quarter of the longer one. A
  per-project advisory lock keeps two recordings arriving together from both being the call.
- The endpoint keeps the payload and answers within `RECEIVE_SECONDS`. The main process's sweep
  (`waiting_meetings_loop`, every minute) files a call once `SETTLE` (10 minutes) has passed
  since its first recording arrived, so every recording is in: the longest is the file, a tie
  going to the first, and the folder counts the attendees any recorder saw. One recorder often
  joins late or leaves early, and each notetaker catches different action items. A call that
  couldn't be filed (files kept changing, the member left) is tried again, up to
  `MAX_ATTEMPTS`.
- Every recording's payload stays in Postgres only until its call is filed, then it is cleared.
- A recorder's notes can also arrive after the call was filed. The sweep looks at those once
  `SETTLE` has passed since the first late one (and the call's tasks run has ended). One that is
  much longer than what was filed (by over 5 minutes and a quarter of its own length) means the
  file holds only a piece of the call, so `refile` rewrites it at the same path from the longer
  recording, with the earlier notes and action items under "Other recordings of this call". It
  sets `refiled_at` and the call gets a second tasks run, which reads the board as the first run
  left it. Any other late recording keeps only its row. A file someone moved is rewritten where
  it is now; one someone deleted stays deleted.

## Tasks from a call

Once a call is filed, the main process's sweep starts `meetings.tasks` for it (`start_tasks`,
as the member who set up the address, within two days of filing). It runs only when the call's
folder is a client on the [Work board](work.md) (`work_clients.slug`). The team's own folder
(`tin`) is the team project's slug, so team calls file on the team's board.

- One Gemini 4 Neon call (route `meetings.tasks`, high reasoning) reads the call next to the
  client's `company.md`, its log from the week before the call up to the call's day, its board
  (open items and those closed in the last 30 days), its streams with their steps and circles,
  the stream brief (`client-work/compendium/INDEX.md`) and the team members on the client's
  project. It starts from Circleback's action items, which are usually right about what was
  agreed, and checks each against the transcript and the board. It answers in a fixed schema:
  tasks, changes to open items, circles, and what it left out and why.
- Open items are read whole, with their three newest notes. The "Done when" usually ends the
  detail, and it is the test for a note: work goes on an open item only when that item can't be
  finished without it. Otherwise it is a task of its own, so nothing someone owes is recorded
  only in a note.
- A team call (its folder is the team project's own) often settles client work. So the model
  also reads every other client's board the member can open (open items whole, titles of those
  closed in the last 30 days, the client's streams and team). Each task and change names its
  `board`. Work for one client goes on that client's board, checked against that board, its
  streams and its team; work for no client or several stays on the team's. Circles are only
  proposed for the call's own board.
- A client's call also reads the team's own board, if the member can open it, so the team's own
  work lands there, including when the invite list sent a team call to a client's folder. It
  reads that board without its notes, and never another client's board.
- Code checks every answer before it reaches the board: each one quotes the call (most of its
  word triples are in the call's file: notes, action items or transcript), a task that matches
  the title of an open item, or one closed in the last 30 days, on its board is dropped as
  already there, owners and streams must be the ones that board has, a waiting task must say on
  whom. An answer that can't be used files nothing; it never
  fails the run.
- Tin files new tasks (`source: meeting`, `meeting_on` the call's day, the quote and the call's
  path in the detail) and adds notes or waiting/open changes to open items, `via: tin`,
  `client_id: tin:meeting-tasks`. The board shows them as from "Tin (meeting)"; the member who
  set up the address is the recorded actor, since Work needs a team member. It never marks
  anything done or changes a circle: those go in "For a person to confirm" in
  `<call>.tasks.md`, written next to the call with what was filed (under each board's name),
  changed and left out.
- Each write has its receipt and each task an idempotency key from the meeting, so retries
  file nothing twice; the model is bought once per run. A refiled call has its own keys.
- `tin-lite circleback tasks <project> on|off` switches it per address (on by default). Calls
  filed before migration 110 are marked as such and never get a run. A start that keeps
  failing gives up after `TASKS_ATTEMPTS` with its reason on the meeting row
  (`circleback status` shows it).

Code: `circleback.py`, `meeting_tasks.py`, `meeting_tasks_activities.py`, the `circleback` CLI
command, migrations 107, 110 and 134.
