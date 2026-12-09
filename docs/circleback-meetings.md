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

Code: `circleback.py`, the `circleback` CLI command, migration 107.
