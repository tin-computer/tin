# Alerts in Slack for failures only an operator can fix

Founders see their own failures in the product: a run that needs them says so in Activity and
in My system. Some failures are Tin's alone. Until this check existed, they showed only in the
journal. The X reader's session ended on 2026-12-09, and every client's daily brief read no X
for two days before anyone noticed.

`ops_watch.py` runs in the main process with the other background loops. Every five minutes it
looks for these problems and posts each new one to one channel in Tin's Slack
(`linkedin_dropped` can have its own):

| Check | What it sees | What to do |
|---|---|---|
| `x_reader` | X holds Tin's X account until it passes X's check (`verify`), the reader's session ends (`session`), or X answers in a shape Tin doesn't know (`changed`). Probed afresh every ten minutes. Also cookies that are unset while client Lists are pinned. | `verify`: open X signed in as Tin's X account and pass the check; nothing else. Otherwise new cookies, a deploy run by hand, `tin-lite x-web-check`; see [daily intelligence](daily-intelligence.md#operating-it). |
| `run_internal` | Runs that failed for a reason of Tin's own (`error_kind` internal) in the last 24 hours, grouped by workflow. | Read the run's `error_detail` and the journal. |
| `slack_refused` | Tin's own Slack posts that Slack refused in the last 24 hours (client briefs, the world summary), by channel. | Add Tin's app to the channel, or set the right one with `tin-lite intel-channel`. |
| `withdrawals_stuck` | A member's old unanswered LinkedIn requests that Tin tried to withdraw in the last 24 hours, three or more, with none withdrawn. | Read the receipts whose key holds `:withdraw:`; see [connection requests](linkedin-requests.md#withdrawn-after-three-weeks). |
| `sending_slowed` | In the last 24 hours, for one member's LinkedIn: its weekly limit on connection requests, its limit on messages, a warning (verify, slow down, a refusal), or campaigns whose weekly target Tin set to a smaller share of the member's cap. Each is posted once. | Usually nothing: a limit ends on its own. After a warning the member resumes sending; see [LinkedIn's own weekly limit](linkedin-requests.md#linkedins-own-weekly-limit). |
| `linkedin_dropped` | A member whose saved LinkedIn session Tin lost in the last 24 hours (it expired, or LinkedIn signed it out or asked for a check) and hasn't got back after ten minutes. Posted once per saved session, so a drop after they reconnect is a new post. Also a member who connected but whose first session hasn't arrived after ten minutes: once a day per connection. Members who left the project, disconnected, or read only in their own Chrome aren't posted. | Ask the member to press Reconnect (or Finish setup) on the LinkedIn card in Integrations, and Resume if the post says so. |
| `numbers` | A project whose [outreach numbers](outreach-numbers.md) don't add up: a request that went out and isn't counted, or a campaign that lists another number of people than its line says. Looked at every six hours. | Find the row `outreach_numbers.py` leaves out or counts twice, before the next daily post or weekly update. |
| `weekly_held` | A [weekly client update](weekly-client-update.md) set to post on its own that waits in Decisions or failed in the last 24 hours. | Read why. Fix `update.md` and approve it, or fix the cause and start the week again. |
| `x_seed` | X List seedings that stopped or ended `unknown` in the last 48 hours. | `tin-lite intel-x-seed`, or pin the List by hand. |

Failures that pass on their own aren't posted: X rate limits, timeouts and 5xx answers. Neither
are founder-fixable failures. LinkedIn is the exception: its limits and warnings
(`sending_slowed`) and a lost session (`linkedin_dropped`) slow or stop a client's outreach, so
the team hears.

## How a post is kept to once a day

Each problem has a key, `ops:<check>:<subject>:<UTC day>`, recorded in `intel_slack_posts`
before Slack is called, through `intel_slack.send`. A problem that lasts several days is
posted once a day; something that happened once (`Problem.day`) is posted once. A restart or a second app slot never posts it twice. A post Slack refused is
tried again for a few hours. A check that breaks is logged and never hides the others, and
nothing here touches a run.

## The X reader's alerts

The probe reads the reader account's settings page each time, without the account the
process read at start: X can stop serving a session that worked an hour ago. A break is posted
once, again each UTC day it lasts, and an "X reader is back" post follows once the probe
passes. A break after that, the same day, is a new alert (keys `ops:x_reader:<kind>:<day>.2`,
`.3` and so on; the all-clear is `ops:x_reader_ok:<kind>:<day>`). The keys come from the posts
already recorded, so every app slot picks the same one.

## Settings

- `TIN_LITE_OPS_SLACK_CHANNEL`: the channel ID in Tin's Slack. Unset, nothing is posted.
- `TIN_LITE_LINKEDIN_DROPS_SLACK_CHANNEL` (optional): another channel ID in the same Slack for
  `linkedin_dropped`. Unset, those go to the ops channel. It only moves them:
  `TIN_LITE_OPS_SLACK_CHANNEL` turns alerts on, and without it nothing is posted here either.
- `TIN_LITE_INTEL_HOST_PROJECT_ID`: the project whose Slack connection is Tin's own app; the
  alerts post through it. Add the app to each channel that is private.

To add a check, write an async function `(db, settings) -> list[Problem]` and add it to
`CHECKS`. Keep each problem's `subject` stable within a day, and say in `fix` what the operator
does.
