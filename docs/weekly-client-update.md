# Weekly client update

Every Monday, `client.weekly_update` posts a client's week in their Slack channel:

- the header, `<Client>, week of <Mon D>`;
- one image with two 13-week bar charts, website visits and warm leads unless the client's
  config picks others, each with this week's number and its change against the earlier
  weeks' average;
- five to seven highlights, each with one key fact in bold, and one or two lowlights that
  say what the week taught about the market;
- in the message's thread, five to ten lines about the work the team did, hand work and
  experiments first.

It replaces the weekly `product.visitor_journeys` reports and ZeroTB's weekly
`organic.traffic_snapshot`. Nobody reviews the update: it posts as soon as the writer
finishes and Tin's checks pass.

## How a week runs

A native parent with one agent child, like [daily intelligence](daily-intelligence.md):

| Step | What it does |
|---|---|
| Prepare | Pins the week (the last full Monday to Sunday in the project's time zone, or the week holding the `week_of` input), the client's name (from `work_clients`, else the project's), the config and the Slack channels. A week that hasn't ended is refused before any spend. |
| Gather | Code reads every source into the pack (below) and commits it to `reports/weekly-update/<Monday>/pack/` in one commit. A source that isn't connected or fails is a line in the pack's README; it never stops the week. |
| Write | Starts `client.weekly_update_writer`, Antigravity on Gemini 4 Neon in the isolated sandbox, as a billed child on the parent's registry revision (start key `weekly:<run>:writer`). Another writer starts after a temporary provider failure, up to three in all, by the same rules as the intel judges (`intel_judge.transient_cause`). |
| Check | Reads the writer's document (`reports/weekly-update/<child run>.md`) and the JSON block at its end. Tin sets the header, drops a bold that isn't in its sentence, replaces em and en dashes, and cuts long lists. With no usable highlights, the update is kept with the reason and not posted. A failed writer fails the run with its own reason. |
| Publish | Draws the chart from the pack's own numbers (Pillow, Geist), keeps the PNG for Slack (`procedure_screenshots`, 60 days), and commits `update.md` and `update.json` (the update, the chart's numbers, Tin's notes and each source's status) to `reports/weekly-update/<Monday>/`. |
| Post | Posts the top message to each channel, then the work done as a reply in its thread, through the project's own Slack connection. Each post is recorded before Slack is called (`intel_slack_posts`), so a retry never posts twice. Slack never fails the run. |

Temporal history holds the run ID, the week's Monday and the writer's identifiers. The pack,
the update and every message stay in Postgres and Files.

## The pack

| File | From | Holds |
|---|---|---|
| `metrics.json` | all below | 13 weeks of each weekly number, oldest first; `null` for a week with no data, which is not a zero |
| `search.json` | Search Console | this week's queries and pages against the week before, queries new to the top 10, and pages (and queries, when Google gives them) in AI Overviews and AI Mode |
| `site.json` | Tin Analytics | this week's report without its request records |
| `people.json` | People | this week's warm leads without their names, people added, people marked customers |
| `conversions.json` | PostHog | people per week for each event, the configured ones first |
| `work.json` | Work, the log, runs | items done or changed this week and those in progress, stream steps marked, the log's lines, and the project's runs with their outputs |
| `meetings.md` | Circleback | summaries and action items of the client's calls in the last 14 days, from the team project's `meetings/<client slug>/` (`meetings/tin/` for the team project itself) |

Definitions:

- **Website visits**: Tin Analytics' weekly visits. The week the site was connected in, and
  every week before it, has no data.
- **Warm leads**: people rated 3 or 4 for fit who did something Tin saw that week (a visit, a
  LinkedIn reaction, comment, profile view or new connection, a GitHub star), by today's
  rating.
- **Google AI features**: Search Console's generative AI report (`scope: generativeAi`),
  clicks and impressions in AI Overviews and AI Mode. Google keeps it from 2026-05-18 and
  gives no position.
- Search Console data lags two to three days; the writer is told to check a fall by day
  before calling it a lowlight.

The writer can read more through `call_service`: Search Console (14 calls), PostHog (12) and
Tin Analytics (6), each optional, so a client with only some connected still runs.

## The writer

`codex_procedures/client.weekly_update_writer/`:

- `PROMPT.md`: who reads it, what counts as a win (money, warm demand, being found, proof the
  work landed, in that order), crediting work only where dates and pages show it, the
  quiet-week ladder, lowlights as market lessons, and how it reads. It never mentions calls,
  Tin's workings, prices or a visitor's name, and `company.md` section 7 binds every line.
- `skills/weekly-update`: where the pack and files are, `call_service` examples and the JSON
  format.
- `skills/ste-writing`: the same plain-writing skill as `content.blog_post`.
- `skills/update-check`: `check_update.py` checks the header, counts, lengths, bold facts,
  dashes, markup, mentions of calls and Tin's internals, and the slop list `content.blog_post`
  uses. The writer runs it, fixes what it reports and runs it again.

## Setting it up for a client

On the client's project, as a team member:

1. Create the saved workflow (`create_project_workflow`, key `client.weekly_update`) with the
   default schedule, Mondays 08:00 in the project's time zone.
2. Point it at the client's channel with `set_summary_destinations`: channels the project's
   own Slack connection can post to. With none, the update is written to Files only.
3. Optionally commit `reports/weekly-update/config.json`:

   ```json
   {
     "chart": ["visits", "warm_leads"],
     "small_base": 20,
     "conversion_events": ["signed_up", "demo_booked"],
     "started_on": "2026-09-01"
   }
   ```

   `chart` names two of `visits`, `warm_leads`, `posthog_visitors`, `google_clicks`,
   `google_impressions`, `ai_feature_impressions`, `assistant_visits`. A panel with no data
   gives its place to the next one that has some. Below `small_base` (the earlier weeks'
   average) the chart shows the average without a percentage. A field Tin can't read is named
   in the pack's README and its default used.
4. Once the first update has posted, archive the client's weekly visitor journeys or traffic
   snapshot workflow.

To run one week again, start it with `week_of` set to any day of that week. The new run
replaces that week's files; Files keep the history.

## Costs

The parent buys nothing itself; its ceiling is $15 for its writers. The writer is
session-funded with a $10 ceiling (`codex_api_pricing.PROCEDURE_KEY_MAXIMUMS`), a runaway guard.
Projects need API-billed Codex execution enabled, as for daily intelligence.
