# Alerts in Slack for what broke at Tin

Founders see their own failures in the product: a run that needs them says so in Activity and in
My system. Some failures are Tin's alone, and some don't look like failures at all. In December
2026 a week of blog posts sat in unmerged pull requests, and Reddit gave every client's brief
nothing for five days, while every run was green.

`ops_watch.py` runs in the main process with the other background loops. Every five minutes its
checks look for what clients should have got, and for what broke underneath. Each problem becomes
one issue with one message in Tin's Slack, and the morning digest sums up. Nobody is mentioned.

## One problem, one issue

`ops_issues` keeps a row per problem, under the key `<check>:<subject>`.

- The message is posted when the issue opens and edited when what it says changes, at most every
  half hour. It is never posted again because a day went by.
- An issue closes itself once its check ran twice without seeing the problem. The message then
  reads "Fixed after 3 h". Nobody closes one by hand.
- A cause that hits several clients is one issue that lists them.
- A problem back within a week keeps its number. Back within two hours, it keeps its message too.
- Something that happened once (`Problem.event`, such as LinkedIn's weekly limit) closes a day
  later without being called fixed.
- A check that crashed closes nothing: nobody looked.
- A failed run whose automatic retry went through makes no issue. The digest counts it.

| Level | What | Where |
|---|---|---|
| `post` | A managed client is affected, or the team has to fix something. Urgent ones say so. | Its own message, at most ten a pass, urgent first |
| `digest` | Projects Tin doesn't manage, and what another alert already says | The morning digest only |

A managed client is a row in `work_clients`, the [Work board's](work.md) list. A deployment
without any gets everything about its projects' runs in the digest.

## The checks

What clients should have got (`ops_checks.py`):

| Check | Opens when |
|---|---|
| `blog_not_live`, `blog_not_in_sitemap` | A post Tin publishes without a review (`delivery: main`) isn't on the site 3 hours after its slot, or its page answers and the sitemap leaves it out. A post someone merged by hand counts. A site that refuses robots proves nothing. |
| `brief_unposted` | A daily brief isn't in the client's channel 2 hours after its slot, though the run didn't fail. Runs with `post_brief` off don't count. |
| `weekly_unposted` | A [weekly update](weekly-client-update.md) isn't in the client's channel after 3 hours: it waits in Decisions, or finished without posting. One set to post on its own is told of as soon as it waits. |
| `requests_unsent` | A member's connection requests waited through a whole sending day and none went out, or under half of what the day allows on two days running. |
| `report_unsent` | A [Growth Channel Report](growth-channel-report.md) wasn't sent within the hour. One Tin skipped because the site didn't load is only in the digest. |

What explains a missing one:

| Check | Opens when |
|---|---|
| `run_failed` | A managed client's run failed, for any reason, and no retry or later run made up for it. One issue per workflow. A lost LinkedIn session is `linkedin_dropped`'s and a growth report `report_unsent`'s. `run_failed_self_serve` (digest): elsewhere, only failures on Tin's side. |
| `slot_missed` | An active schedule didn't start within 30 minutes of its time. |
| `schedule_held` | No new run starts because one waits for review, and at least one was skipped. |
| `schedule_paused` | A managed client's schedule paused itself (credits, a limit, a connection). |
| `failed_twice` | A schedule of a project Tin doesn't manage failed twice in a row (digest). |
| `worker_down` | The machine that asks Google to index pages, or reads Bing and ChatGPT, is signed out for an hour or silent for 15 minutes. Says how many pages wait and when the first is given up. |
| `indexing_waits` | A page has waited over a day to be indexed though the worker works. |
| `provider_refusing` | A kind of model call failed ten times in an hour. It ends after three calls that work: at a spending cap one still gets through now and then. The provider's status is kept with each call's log (`model_logs.error_kind`). |
| `source_quiet` | A kind of source (Reddit, Hacker News, Google News, X, feeds) gave a client's latest brief nothing though it usually gives ten items or more. For one client only: in the digest. Feeds that mostly load but have nothing new, as over a holiday, open it only after a week. |

The parts underneath (`ops_watch.py`):

| Check | Opens when | What to do |
|---|---|---|
| `x_reader` | X holds Tin's X account until it passes X's check, the reader's session ended, or X answers in a shape Tin doesn't know. Probed afresh every ten minutes; a rate limit or a timeout changes nothing. Also cookies that are unset while client Lists are pinned. | See [daily intelligence](daily-intelligence.md#operating-it). |
| `slack_refused`, `notify_refused` | The latest post to a channel was refused: a brief, the world summary or a weekly update, or a client's notifications. | Add Tin's app to the channel, or set the right one. |
| `accept_read`, `accept_daily` | A member's quick read of who accepted hasn't worked for a day, or the daily read fails (one issue per reason). | See [connection requests](linkedin-requests.md). |
| `withdrawals_stuck` | LinkedIn took none of the withdrawals Tin tried in the last day. | See [connection requests](linkedin-requests.md#withdrawn-after-three-weeks). |
| `sending_slowed` | LinkedIn's weekly limit, its limit on messages, a warning, or a week Tin slowed down. Each once. | Usually nothing; after a warning the member resumes sending. |
| `linkedin_dropped` | Tin lost a member's saved LinkedIn session, or their first one never arrived. Open until they reconnect. | Ask them to press Reconnect or Finish setup, and Resume if it says so. |
| `accepts_unposted` | A managed client's accepts had no notifications channel to go to. | `tin-lite notifications-channel`. |
| `numbers` | A project's [outreach numbers](outreach-numbers.md) don't add up. Looked at every six hours. | Find the row before the next post goes out. |
| `x_seed` | An X List seeding stopped or ended `unknown`. | `tin-lite intel-x-seed`. |

## The digest

Every morning at nine, on quiet days too: what each managed client got in the last day, what is
still open and for how long, what ended, how many failed runs went through on their retry, and
what is snoozed. A digest that isn't there is a sign in itself.

## Watching the watcher

- `check_broken`: a check crashed twice in a row, or hung for five minutes.
- `loop_stopped`: a background loop ended, or hasn't rested between passes for an hour.
- `GET /healthz/ops` is for an outside uptime check, which can reach the team when Slack or Tin
  can't. It answers 503 when no pass finished in 20 minutes (`late`), Slack has refused the alerts
  for 15 (`slack`), or the digest isn't out by 9:30 (`digest`). It reads one row, so any process
  answers. With alerts off it answers 200 and `off`.

## For agents

Two MCP tools, for the Tin team only (`ops_mcp.py`):

- `list_ops_issues`: what is open, or one issue by its number, with run IDs, reasons and what to
  do. "Fix issue 42" starts here.
- `snooze_ops_issue`: keep an issue out of Slack until a date, with a reason, when it is meant to
  be so. Without a date it wakes the issue.

## Settings

- `TIN_LITE_OPS_SLACK_CHANNEL`: the channel ID in Tin's Slack. Unset, nothing is looked for.
- `TIN_LITE_OPS_TIMEZONE` (default `Europe/Istanbul`): whose nine o'clock the digest is, and the
  clock the messages speak in.
- `TIN_LITE_LINKEDIN_DROPS_SLACK_CHANNEL` (optional): another channel in the same Slack for
  `linkedin_dropped`. It only moves them: the ops channel turns alerts on.
- `TIN_LITE_INTEL_HOST_PROJECT_ID`: the project whose Slack connection is Tin's own app; the
  alerts post through it. Add the app to each channel that is private.

## Adding a check

Write an async function `(db, settings) -> list[Problem]` and add it to `CHECKS`. Look for the
result, not the run's status. Then:

- keep dates and counts out of `subject`, or one problem becomes many issues;
- return the problem for as long as it is true. When it is too old to be news, set `opens=False`:
  it keeps an open issue open and opens none;
- never return nothing because you couldn't tell: that reads as fixed. Raise, or return the
  problem with an empty title and `opens=False`;
- set `hold` for what often passes on its own;
- say in `fix` what the person who reads it does.
