# Weekly client update

Every Monday, `client.weekly_update` writes a client's week for their main Slack channel with
Tin and posts it, on its own or after one teammate's approval in Decisions (the `posting`
input):

- the header, `<Client>, week of <Mon D>`;
- one image with one tile per number, Google clicks and leads unless the client's config
  picks others: this week's number, its change against last week and 13 bars. A
  client with only one of the numbers gets one tile; with neither, no image;
- at least five highlights when the week holds them, each a finished result with one key fact
  in bold, and lowlights at about one to three highlights (one, or two with six or more
  highlights, or none), each a lesson about the market. When the client's `company.md` has
  section 13 (below), the highlights lead with progress on its bets, as the week's results
  fall rather than one per bet; a quiet bet is left out, and a channel the list limits gets
  one line at most;
- in the message's thread, five to ten lines about the work the team did: hand work first,
  then experiments, then systems. Outbound and other hand work counts once done in the week,
  research, lists built and emails written included; what gets published counts only once it
  is live. No line repeats a highlight, and none says something waits for the client's review
  unless the week's Slack shows the team asked. A report about the week (the visitor report,
  the traffic snapshot, LinkedIn results) is never work done, and its runs are left out of the
  pack;
- a second reply in the thread: a table of every lead of the week, strongest first. Name (linked to the person in Leads), company, who they are, what they did
  and how well they fit. Code picks and orders them; the writer gives each its words.

The update names a lead's company, never the person; names appear only in the table.

A line links to what it is about, at most two links a line: a page or post to its address, work
with a public result to that result, and a company named for what someone there did to that
person in Leads. The writer picks from the pack's [`links.json`](#what-a-line-may-link-to) and
can't add an address of its own. Numbers aren't linked, nor companies in the leads table, where
the name beside them is.

It replaces the weekly `product.visitor_journeys` reports and ZeroTB's weekly
`organic.traffic_snapshot`. The content rules come from Emre's 9 December handoff.

## How a week runs

A native parent with one agent child, like [daily intelligence](daily-intelligence.md):

| Step | What it does |
|---|---|
| Prepare | Pins the week (the last full Monday to Sunday in the project's time zone, or the week holding the `week_of` input), the client's name (from `work_clients`, else the project's), the config, the Slack channels and the [working files'](#where-the-files-live) folder. A week that hasn't ended is refused before any spend. |
| Gather | Code reads every source into the pack (below) and commits it to `pack/` in the working files' folder in one commit. A source that isn't connected or fails is a line in the pack's README; it never stops the week. |
| Write | Starts `client.weekly_update_writer`, Antigravity on Gemini 4 Neon in the isolated sandbox, as a billed child on the parent's registry revision (start key `weekly:<run>:writer`). Another writer starts after a temporary provider failure, up to three in all, by the same rules as the intel judges (`intel_judge.transient_cause`). It gets the pack as a read-only folder in its sandbox, and its document is committed to the working files' folder. |
| Check | Reads the writer's document (`writer-<child run>.md` with the working files) and the JSON block at its end. Tin sets the header, keeps bold only in highlights, keeps a line's link only when `links.json` holds its address (any other is dropped with a line in notes.md, and the words stay), replaces em and en dashes, and cuts runaway lists. The leads table takes people.json's `top_leads` in their order, with the writer's `who` and `did` for each (Tin's own words for one the writer skipped; a lead the writer added is left out). A failed writer fails the run with its own reason. An update Tin can't read still goes to review, with the header only in update.md and the writer's document in notes.md. |
| Publish | Commits `notes.md` and `update.json` to the working files' folder, then `update.md` and `chart.json` to the project's `reports/weekly-update/<Monday>/`, then `chart.png` (drawn with Pillow and Geist from the pack's numbers) in a commit of its own. |
| Post or wait | With `posting: automatic` the update goes straight to the posting steps below; no Decision is made. It still waits in Decisions when Tin couldn't read the writer's update, or when it posts in the Tin team's Slack and someone outside the team started it, saved the workflow, or changed its channel or `posting`. The ops channel hears of each one that waits or fails (`weekly_held`, [ops alerts](ops-alerts.md)). With `after_approval`, the default, every update waits. |
| Review | Waits in Decisions ("Approve & post"), showing update.md and chart.png as they are in Files now, as approval will post them (a changed chart.json is noted, since approval draws it again). Once decided, the view keeps the run's own copy. The card's line counts what the update holds (highlights, lowlights, work done, leads) and says where approving posts it; how to change the files follows in the explanation MCP reads. Unanswered for six days, the Decision closes and nothing is posted, so the next Monday's run can start. Discard ends the run, nothing posted. |
| Approve | Reads `update.md`, `chart.json` and `chart.png` as they are in Files at approval: what Tin posts. An update that posts on its own posts exactly what Tin saved, never a later edit; one changed while Tin was saving it fails and posts nothing. A changed `chart.json` is drawn again; otherwise `chart.png` is posted as it is, so an uploaded image replaces Tin's. The approved image is served from Tin for Slack (`procedure_screenshots`, 60 days). An update.md with nothing under its header, or a chart Tin can't use, fails the run with what to fix and posts nothing. |
| Post | Posts the top message to each channel, then the Work done section and the Leads table (a Slack table block) as replies in its thread, through the project's own Slack connection. Each post is recorded before Slack is called (`intel_slack_posts`), so a retry never posts twice. Slack never fails the run; its result line says which channels took the update. |

Temporal history holds the run ID, the week's Monday and the writer's identifiers. The pack,
the update and every message stay in Postgres and Files.

## Where the files live

A client's project is read by the client's own team, so it gets only the update. Everything Tin
and the writer worked from belongs to the team project (`TIN_LITE_WORK_TEAM_PROJECT_ID`):

| Project | Folder | Files |
|---|---|---|
| The client's | `reports/weekly-update/<Monday>/` | `update.md`, `chart.json`, `chart.png` |
| The client's | `reports/weekly-update/` | `config.json`, when there is one |
| The team's | `client-work/<client slug>/weekly-update/<Monday>/` | `pack/`, `writer-<child run>.md`, `notes.md`, `update.json` |

- The slug is the client's in `work_clients` (`tin` for the team project itself, and
  `project-<id>` for a project without one). `weekly_update_files.choose` settles the folder when
  the run pins its week.
- Code enforces this for every pinned version of the definition: `_commit` refuses to write any
  file but `update.md` and `chart.json` to a project other than the team's (`chart.png` has a
  commit of its own).
- **The writer** still runs in the client's project, on its checkout and connections. The pack
  reaches its sandbox as the read-only folder `/home/user/repos/_tin/weekly-update/`, unpacked
  beside the checkout the way a connected repository is. Its document is committed to the team
  project; its run names no output, keeps no narration and says only that the update is written.
  A draft from a writer that stopped halfway isn't kept.
- **Without a team project** the working files stay in the run's project, and what only the team
  has is never read: no `meetings.md`, `slack.md` or `work.json`.

`tests/test_weekly_update_files.py` plants a phrase in a call, a task, the log and Slack and fails
if any of them is committed to a client's project or shown on its runs.

## The files to review

| File | What it is |
|---|---|
| `update.md` | The message, in plain Markdown: `# ` the header line, `## ` a section, `- ` a bullet, `**…**` bold, `[words](https://…)` a link. `## Work done` and `## Leads` (a Markdown table, each name a link to People) go in the thread, each as its own reply; every other section in the top message. Posted as it is at approval. |
| `chart.png` | The image posted under the header. Replace it with an upload (`prepare_file_upload`) or delete it to post none. |
| `chart.json` | The chart's tiles: title, value, line and 13 bars each, at most two. Change it and Tin draws `chart.png` again at approval; an empty `panels` list posts no image. |

Two more are with the working files, for the team: `notes.md`, the writer's notes, where each claim
came from, Tin's changes and each source's status; and `update.json`, the writer's update as Tin
checked it.

So a teammate's coding agent edits a week that waits for approval like this: `read_project_file` on `update.md`,
`commit_project_changes` with an `edit`, optionally `chart.json` the same way or a new
`chart.png` through `prepare_file_upload`, then `approve_workflow_run` with the run's ID.

## The pack

| File | From | Holds |
|---|---|---|
| `metrics.json` | all below | 13 weeks of each weekly number, oldest first (`null` for a week with no data, which is not a zero); `comparisons` against last week, with a percentage only when last week's value reaches the number's floor, or `not_compared` and why; leads by what made each one a lead |
| `search.json` | Search Console | this week's queries and pages against the week before, queries new to the top 10, and pages (and queries, when Google gives them) in AI Overviews and AI Mode |
| `site.json` | Tin Analytics | this week's report without its request records |
| `people.json` | People | this week's leads without their names, by part; `top_leads`, the same leads with their names and People ids; earlier leads who came back; companies seen, profile viewers and new connections, each apart; the week's requests, acceptances, messages and replies with the acceptance rate; `not_measured_this_week`; reactions and comments counted apart; people added; people marked customers; `not_counted_this_week`, how many were left out and why |
| `conversions.json` | PostHog | people per week for each event, the configured ones first |
| `shipped.json` | Google indexing, GitHub | pages Google was asked to index this week (`requested` only) and the website repository's default-branch commits, with who made each |
| `work.json` | Work, the log, runs | items changed this week or in progress, each marked `finished_this_week` or not, stream steps marked, the log's lines, and the project's runs with their outputs |
| `meetings.md` | The team project's files | the client's calls in the week, whole with their transcripts (at most six, 40k characters each, 120k in all), and the summary of the last call before it, from every file in the team project's `meetings/<client slug>/` (`meetings/tin/` for the team project itself) whose name starts with its date, whoever filed it; any line about Tin's fees left out |
| `slack.md` | The team's Slack | the week's messages in the client's channels with the team, from Monday 00:00 to the run's start, oldest first, with thread replies; each marked `team (name)`, `client` or `a bot`, and those after Sunday marked as context. Read through the team project's Slack connection (it needs the history scopes and Tin's app in each channel); the channels and who is on the team come from the team project's `reports/weekly-update/slack.json`. Only a channel shared with another workspace (Slack Connect) is read, since the writer writes for the client: a team-only channel is named in the README and left out. In calls and Slack alike, lines about fees are dropped and anything shaped like a credential is masked |
| `links.json` | all of the above, LinkedIn posts, blog runs | the only pages and people a line may link to |

Definitions:

- **Traffic** is one number, Google clicks. Tin Analytics' visits and PostHog's visitors count
  the same people in other ways and are smaller or larger depending on consent banners and
  bots, so a tile shows them only when there is no Search Console.
- **Compared** with the week before and nothing else: an average over earlier weeks can say
  the opposite. Two weeks that weren't measured by the same sources aren't compared, nor is a
  week Google hasn't finished ("so far, to Thu Dec 10").
- **Leads**: each person once, ever, in the week they became one: a good fit (70 or more) whose
  [intent](people-records.md#intent) reached 20, the same lead the Leads page shows
  ([outreach numbers](outreach-numbers.md)). The table (`top_leads`) is every one of them, up to
  Slack's 99 rows, so the number and the names always match. The strongest thing each did this
  week decides the order: wrote back, asked for something on the site (`web_tier` lead), viewed a profile
  more than once, visited, accepted, viewed once; then intent, fit and the latest activity.
  Never counted: people marked customers, people who already use the product (`web_tier` user),
  the team (`team` in the team project's `meetings/routing.json`), the client's own team (its
  domains there, or the client's name as a company), other clients on the team's own project,
  and the config's `not_leads`.
- **Companies seen** (a visit Tin could match to a company but to nobody), **new connections**
  nobody asked for, and **reactions and comments** are each their own number, never leads.
- **Not measured**: a source with nobody this week that usually has five or more people a week
  has stopped. The number is left out or said to be not measured, never 0.
- **Floors**: a percentage change only when the earlier value is at least 100 for visits,
  page views and impressions, or 20 for clicks, people, leads and posts. Below it the chart
  shows last week's number alone and the text gives plain counts, never in bold.
- **Google AI features**: Search Console's generative AI report (`scope: generativeAi`),
  clicks and impressions in AI Overviews and AI Mode. Google keeps it from 2026-05-18 and
  gives no position.

### What a line may link to

`weekly_update_links.py` holds the rules, and `PackReader.links` gathers the addresses, surest
first:

- the week's LinkedIn posts, and blog posts Tin wrote whose pull request was merged, by Tin or by
  somebody in this week's commits;
- result links of tasks finished this week;
- pages of the client's site: those Google was asked to index, showed in search or AI answers,
  and those people visited. Never one with a query, or with an id or a key in its path;
- links sent in the client's shared Slack channels during the week, and links in the log;
- people who did something this week, by id, company and role, without names. More than the
  leads: someone who only accepted a request is there too.

The board and the log are the team's, so their links count only on the client's site or on a
public site the module lists (`PUBLIC`: G2, Trustpilot, LinkedIn posts and the like). To let the
update link to another review site or directory, add it there. A link the
team sent in Slack may be any page, except tools that need a sign-in and addresses that hold a
key or a query; one from anybody else, a bot included, counts only on the client's site. An editor
may add any `https` link to update.md; it posts as written.

The writer can read more through `call_service`: Search Console (14 calls), PostHog (12) and
Tin Analytics (6), each optional, so a client with only some connected still runs.

## The writer

`codex_procedures/client.weekly_update_writer/`:

- `PROMPT.md`: who reads it (the client's team, who were on the last two calls), the outcome
  the client expects, `company.md` section 13's bets as the highlights' frame (without it, the
  week's gain when the outcome hasn't arrived), a benchmark table it never shows, what counts
  as a highlight, lowlights as market lessons without a fix or a promise, work done ranked
  labor (outbound research and writing included), experiments, systems, finished work only,
  the floors, and how it reads. Calls and Slack pick and order the update and show what the
  team delivered; they are never a source of a number, and the update never contradicts a
  count the team gave the client there. Whose work it is: the client's commits and posts are theirs, one system is one
  line. `company.md` section 7 binds every line.
- `skills/weekly-update`: where the pack and the project's files are, `call_service` examples and the JSON
  format.
- `skills/ste-writing`: the same plain-writing skill as `content.blog_post`.
- `skills/update-check`: `check_update.py` checks the header, counts and the lowlight ratio,
  lengths, links against `links.json`, bold only in highlights, bold or percentages on a change below its floor,
  any number in bold in a line with a change below its floor, "queued" and unfinished words
  ("drafted" and "planned" only outside work done), a line that says something waits on the
  client, "by hand" and "manually", dashes, markup, mentions of calls and Tin's internals, ranks
  from an average position ("top 10"), "organic", "first" without since when, sign-offs, and the slop list `content.blog_post` uses. The writer runs it, fixes what it
  reports and runs it again.

## Setting it up for a client

On the client's project, as a team member:

1. Give the client's `company.md` a section 13 with Emre's OK, and keep it current after each
   call. Whoever files the call proposes the changes; Tin never edits it:

   ```markdown
   ## 13. What we told them looks promising
   Updated after each call, with Emre's OK. The weekly update leads with progress on these; a line marked "one line at most" gets no more.
   - Cold email to heads of operations at freight companies (12-08). Watch: replies, meetings booked.
   - Warm intros through the founders' networks (12-01). Watch: intros made, replies.
   - Organic search: runs on autopilot (12-08). One line at most, unless it brings a target buyer.
   ```

   A few lines, one per area the team told the client looks promising (bets in the same area
   share a line): the call's date and "Watch:", what shows it moving. Without the section the writer leads with the outcome and the trend
   in Google clicks and leads, as before.
2. Create the saved workflow (`create_project_workflow`, key `client.weekly_update`) with the
   default schedule, Mondays 08:00 in the project's time zone. Check the project's time zone
   first: the week runs Monday 00:00 to Sunday 23:59 there.
3. Point it at the client's main shared channel with Tin with `set_summary_destinations`:
   channels the project's own Slack connection can post to. Never a notifications channel,
   except on Tin's own project. Until the client's channel is ready, or when the project has no
   Slack, set the `team_channel` input to a channel ID in the Tin team's own Slack instead: the
   update posts there through the team project's Slack (`TIN_LITE_WORK_TEAM_PROJECT_ID`), and
   only when the person who approved it, or everyone who set up an automatic one, is a member of
   that project. Like the destinations, it pins when a run starts.

   Set `posting` to `automatic` once a week or two of approved updates went out unchanged. A
   workflow saved before version 1.2.0 doesn't have the input: save a new one and archive it.
   The same goes for links in the update, which need 1.4.0.
4. Optionally commit `reports/weekly-update/config.json`:

   ```json
   {
     "chart": ["google_clicks", "leads"],
     "conversion_events": ["signed_up", "demo_booked"],
     "started_on": "2026-09-01",
     "not_leads": ["partner.com", "Partner Inc"]
   }
   ```

   `not_leads` lists domains, addresses or company names never counted as leads (a
   partner, an investor).

   `chart` names one or two of `google_clicks`, `leads`, `companies_seen`, `new_connections`,
   `connection_requests_sent`, `connection_requests_accepted`, `google_impressions`,
   `ai_feature_impressions`, `assistant_visits`, `posthog_visitors`. Older configs' `visits` and
   `warm_leads` read as `google_clicks` and `leads`. A number with no data is left out, and so
   is `leads` in a week with none. Without Search Console, `google_clicks` shows Tin
   Analytics' visits, else PostHog's visitors; no other number stands in. A field Tin can't
   read is named in the pack's README and its default used.
5. For `slack.md`, list the client's channels in the team project's
   `reports/weekly-update/slack.json` under the client's slug, and invite Tin's app to them.
   Only Slack Connect channels the client is in; Tin skips any other:

   ```json
   {"team": {"U0...": "Ege Demir"}, "clients": {"cruvo": ["C0..."]}}
   ```

6. Once the first update has posted, archive the client's weekly visitor journeys or traffic
   snapshot workflow.

To run one week again, start it with `week_of` set to any day of that week. The new run
replaces that week's files; Files keep the history, so a file an older version left in a project
stays there, and in its history, until someone removes it.

## Costs

The parent buys nothing itself; its ceiling is $15 for its writers. The writer is
session-funded with a $10 ceiling (`codex_api_pricing.PROCEDURE_KEY_MAXIMUMS`), a runaway guard.
Projects need API-billed Codex execution enabled, as for daily intelligence.
