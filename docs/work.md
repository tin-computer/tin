# Work

Work is the Tin team's client work: each client's streams (Onboarding, AEO/SEO, Podcast, ...)
with their steps, and the tasks around them. People use the `/work` pages; the team's coding
agents use MCP. It is internal for now:

- `TIN_LITE_WORK_TEAM_PROJECT_ID` names the team project (Tin Computer). Only its members use
  Work at all; everyone else, including a client's own members of their project, is refused by
  the API and the MCP tools. Unset, Work is off.
- The Work tab shows only while the team project is open.
- Within the team, project membership still applies: a teammate sees and changes only the
  clients whose projects they belong to. Owners are picked from Tin team members who are in that
  project, never a client's own people.

## Pages

Three levels (`static/work.js`, data from `GET /api/work/hub`, writes to `POST /api/work/hub`):

- `/work`: the team overview. A bar with the client picker, the owner filter
  (`?owner=<initials>`) and the Growth stack page; a menu with System, the clients (each with
  the rollup of its streams and tasks) and Templates. System holds the team project's own tasks;
  each client then shows its streams and its Other tasks. Done and closed streams and tasks hide
  behind the eye; the plus adds a task, or a stream from the templates.
- `/work/<client>`: the client's overview. Its logo, a stream picker, and one table per stream
  with a row per step of the stream's tracker.
- `/work/<client>/<stream>`: the stream's tracker, every block of its file (tables, status
  tables, process tables, lists with cross-out, trees, charts, heatmaps), its circles settable.
  `/work/<client>/weekly` shows the client's weekly posts and audits. `/work/templates` lists
  the starter trackers.

Tables with more than 20 rows page; every table exports CSV, and a ranked list too big for its
tracker exports its full file from `exports/`. On a narrower column the menu becomes a tab strip,
and on a phone a dropdown.

## Where things live

Tracker files are the team project's files under `client-work/` (structure and content):

| Path | What |
|---|---|
| `client-work/<client>/<stream>.json` | a client's tracker; without one, the template is used |
| `client-work/templates/<stream>.json` | the starter trackers, which are also the stream catalog |
| `client-work/streams.json` | optional: stream id to display name, in catalog order |
| `client-work/<client>/weekly.json` | the client's weekly page |
| `client-work/<client>/exports/<name>.csv` | the full file behind a block's `exportFile` |
| `client-work/logos/<file>` | client logos, named in `work_clients.logo` |

What people and agents set on the pages is stored in Postgres and wins over the files
(`migrations/106_work_hub.sql`):

- `work_clients`: which Tin project shows as which client (slug, name, logo, order).
- `work_streams`: each client's streams and their owners.
- `work_marks`: every circle click, kept as history; the newest per key wins. Keys follow the
  tracker: `<page>`, `<page>:<section>`, `r:<page>:<row>`, `s:<page>:<row>:<stage>`,
  `i:<page>:<item>`, `x:<row>` (crossed out) and `_state` (the stream's own circle). A page's
  circle shows what its rows add up to when a row or section on it was set after the page's own
  circle (`work_tracker.py`).
- `work_items`: the tasks.

## Tasks

A task (work item) has a title, optional detail, an assignee, a meeting date (`meeting_on`, or
the day it was added) and a state. On the page its circle maps to the state:

| Circle | State | From an agent, needs |
|---|---|---|
| empty | `open` | |
| yellow | `doing` | becomes the writer's unless the write names someone |
| red | `waiting` | `waiting_on`: who or what, and why |
| green | `done` | `result`, one line; `result_url` when there is a link |
| ink | `dropped` | a note saying why |

People set a task's circle on the page without those; agents give them. An item someone has been
doing for 48 hours without a change is `stale`. Every change is a row in `work_events`, naming who
made it and whether through the page (`web`), an agent (`mcp`) or Tin itself (`tin`: the tasks
it files from a call, shown as "Tin (meeting)"; the member whose access it used stays the
recorded actor). Each write may pass
`expected_version`; when the item changed since, Tin refuses with a conflict.

## Agents

`list_work`, `add_work` and `update_work` read and change tasks (`work_mcp.py`); `add_work` takes
`meeting_on` for a task from a meeting and an `idempotency_key` so a retry returns the first item.
`list_work_streams` lists a client project's streams and steps with their keys, and
`set_work_status` sets one step's or stream's circle (only keys its tracker has). Each step also
lists its items, the circles on its page (sections, rows, stages, tree items) with their keys, the
status after marks and `changed_at` from the newest mark. `set_stream_owner` changes a stream's
owner, like the owner picker on the page: it takes a Tin team member's name, first name, initials,
"me" or "none", and refuses anyone outside the team.

## log.md

Marking a task done with a result appends one line to the project's root `log.md`, when it has
one, under today's `## YYYY-MM-DD` heading in the project's timezone:
`- (Ege's agent) <title>: <result>. <link>`. The task stays done if the line can't be written; the
response's `log` says what happened.
