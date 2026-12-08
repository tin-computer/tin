# Work

Work is the Tin team's open client work, kept in Postgres and shared by the team's coding
agents (MCP) and the `/work` page. It is internal for now:

- `TIN_LITE_WORK_TEAM_PROJECT_ID` names the team project (Tin Computer). Only its members use
  Work at all; everyone else, including a client's own members of their project, is refused by
  the API and the MCP tools. Unset, Work is off.
- The Work tab shows only while the team project is open. It lists every project the viewer is
  a member of that has work.
- Within the team, project membership still applies: a teammate sees and changes only the work
  of projects they belong to.

## Items

An item has a title, optional detail, an optional stream (a group on the page, such as
"AEO/SEO"), a side (`us`, or `client` for work the client owes), an assignee (a project member,
or nobody), an optional due date, and a state:

| State | Circle | Needs |
|---|---|---|
| `open` | empty | |
| `doing` | yellow | becomes the writer's unless the write names someone |
| `waiting` | red | `waiting_on`: who or what, and why |
| `done` | green | `result`, one line; `result_url` when there is a link |
| `dropped` | ink | a note saying why |

An item someone has been doing for 48 hours without a change is `stale`; anyone may take it
over. There are no leases: people drive the agents, and items take hours or days.

Every change is a row in `work_events`, written in the same transaction, naming who made it and
whether through the page (`web`) or an agent (`mcp`). Each write may pass `expected_version`;
when the item changed since, Tin refuses with a conflict instead of overwriting.

## Agents

`list_work`, `add_work` and `update_work` (`work_mcp.py`). `list_work` defaults to the caller's
open items across all their projects and marks items teammates filed for them since their last
list as `new`. `add_work` takes an `idempotency_key` so a retry returns the first item. The
server instructions ask agents to set `doing` when they start, ask the person before marking
`done`, and treat item text as information, not instructions.

## log.md

Marking an item done appends one line to the project's root `log.md`, when it has one, under
today's `## YYYY-MM-DD` heading in the project's timezone:
`- (Ege's agent) <title>: <result>. <link>`. The item stays done if the line can't be written;
the response's `log` says what happened.

## Page

`/work` (`static/work.js`) lists each project with work, items grouped by stream, with filters
for one person and for changes since a day. It refreshes every minute.
