# Daily intelligence

Tin writes a short intelligence brief for a project every morning: what its market said and
did in the last day. Two native workflows do the work, and each runs one agent as a child:

| Workflow | Runs on | Its judge | Output |
|---|---|---|---|
| `intel.world` | the operator's host project, daily 05:00 UTC | `intel.world_judge` | world stories every client reads; `intel/world/<day>/STORIES.md`; a Slack summary in Tin's workspace |
| `intel.daily` | a client project, daily in its time zone | `intel.client_judge` | the client's stories, `intel/reports/<day>/report.md`, and a Slack brief |

This page covers what both share and the world feed, then the client brief in
[A client's daily brief](#a-clients-daily-brief-inteldaily).

## How a day runs

Code pulls; an agent judges. Fetching is code on the switchboard: paced, bounded reads of
the sources in a config, with no judgment. The judge is an Antigravity procedure on Gemini 4
Neon in the isolated sandbox ([agent harnesses](agent-harnesses.md)). It decides what
happened, records it as stories, and writes a brief. Code renders and posts the brief.

`intel.world`, step by step:

1. **Prepare.** Refuse any project except `TIN_LITE_INTEL_HOST_PROJECT_ID` (a needs-you
   failure, before any spend). Pin the day (the UTC date the run was created), the window and
   the source config. The window starts where the last world day ended if that was within
   36 hours, and 24 hours back otherwise. The config is
   `src/tin_lite/intel_sources/world.json`, published beside the definition and read at the
   run's registry revision.
2. **Fetch.** Three groups (`gnews`, `feeds`, `special`), one activity each, run one at a
   time. Each source's items and status are recorded as it finishes, so a retried group only
   fetches what is missing. A source that fails, comes back empty or runs past its deadline
   is recorded with a reason. A group that fails as a whole, or whose activity never finishes,
   is recorded on each of its sources, as failed with a `group_failed` reason. The day goes on
   either way.
3. **Load.** Give items their final ids and build the day's snapshot. With no items at all
   the run fails here, before the judge: "No items were fetched".
4. **Judge.** Start `intel.world_judge` once, as a billed child on the parent's own registry
   revision (start key `intel:<run>:judge`). If that child dies on a temporary provider
   failure (the model relay's `stream_unconfirmed`, an upstream 5xx or 429, a dropped
   connection, a sandbox server error, or E2B dropping its stream to the sandbox within the
   attempt's first 30 minutes), or a Tin restart cuts it off, Tin starts another child
   (`intel:<run>:judge:2`, then `intel:<run>:judge:3`) and says so in the run's progress, up
   to three attempts in all. Earlier attempts keep their own receipts and charges, an
   uncertain one stays uncertain, and the stories and brief they wrote stay; the next attempt
   reads them as today's stories. Budget, limit and input refusals are never retried. The
   parent owns these retries: Tin's automatic retry of failed scheduled runs skips a judge,
   since a judge it started would finish after its parent had failed, and its brief would
   never be published or posted. Runs started before `intel-judge-retry-v2` keep their single
   retry. `intel.daily` does the same. A judge that finishes makes
   the day `ready`. A
   judge that stops with at least 10 stories makes it `partial`, and the run still posts. A
   judge that stops with fewer fails the run with the judge's reason. If no usable brief
   arrived, Tin builds one from the day's high and medium stories, and the summary says Tin
   wrote it.
5. **Unwrap.** Google News links stay Google News links while fetching. Only the links the
   Slack summary shows are unwrapped to the publisher, and the answers are cached for every
   run (`intel_link_cache`). A link that won't unwrap is kept as it is.
6. **Publish.** `intel/world/<day>/STORIES.md` in the host project's Files, rendered by code.
   Then record the world day clients read (`intel_world_days`), `ready` or `partial`. Nothing
   after this step can hide a usable day: a failure later in the run leaves it usable.
7. **Post.** The summary goes to `TIN_LITE_INTEL_WORLD_SLACK_CHANNEL` through the host
   project's `messaging.slack` connection, which is Tin's own Slack app. Its sections run Tech
   and AI, Business, Entertainment and culture, Science and health, then World, which holds at
   most two lines: Tin's clients are tech and consumer companies, so the judge weights the day
   toward tech and AI, what is big on Hacker News (a front-page story with a few hundred points
   that reports real news makes a story and usually the brief), business and entertainment. It
   keeps politics, macro, commodities and old-economy company news to what moves them or
   dominates the news. Each post is recorded
   as `sending` before Slack is called. A post left `sending` becomes `unknown` and is never
   sent again. A refused post is retried for a few hours. Slack never fails the run.
8. **Finish.** Prune, and give the run its result.

Temporal history holds the run ID, the group names, counts and the judge's identifiers.
Items, stories, briefs and messages stay in Postgres and code.storage.

## The judge's sandbox

The judge reads the day with the `intel` command (`sandbox/intel/intel.py`, installed as
`/usr/local/bin/intel`, standard library only):

- `status`, `fronts`, `search`, `count`, `similar`, `browse` and `read` work over a
  read-only SQLite file with full-text search.
- `stories` and `story show` show earlier days' stories and today's.
- `story put`, `story attach` and `brief put` write to Tin. Judges send stories as JSON
  (`story put --json <file>`, one story or a list of up to six): inside double quotes the shell
  erases `$` amounts, which cut dollar figures out of 26 stories on 2026-11-26. Tin warns when a
  summary still reads like one ("0 billion").
- `tags` and `brief schema` print the taxonomy and the brief's shape.
- Each call prints at most 9 KB and says what it left out. Antigravity cuts tool output past
  about 10 KB. Several ids in one `read` share that budget, and the call's first line says how
  many words each got.
- `status` names failed and skipped sources and counts the empty ones (`status --all` lists
  them): a client can have hundreds of quiet sources.
- Ids are five characters, from the item's canonical URL, and stay the same across days.
- A source is a configured one: its key and name come from the source config, and its ranks
  are its own order. An item's own `source` is what a reader sees, which for a Google News
  item is the outlet that published it.

Before any spend, the runtime asks the image's root helper for `check-intel`. It needs the
pinned CLI owned by root (version 2 since `story put --json`), SQLite with FTS5, and no `sqlite3`
shell, and an older image fails closed. A CLI change bumps the version on both sides
(`sandbox/intel/intel.py`, `sandbox/sandbox_guard.py`, `e2b_runtime.INTEL_CLI_VERSION`), so
the switchboard and the isolated image are switched together. The switchboard uploads the snapshot. The helper has the CLI load it as the worker,
with no network settings, and installs the result as `/opt/tin-intel/day.db`, `root:root
0444`. The worker can read the day and can't change it.

Writes go through the run's own grant (provider `tin.intel`, capability `intel.write`):

- `POST /internal/run-tools/intel/story`
- `GET /internal/run-tools/intel/stories`
- `GET /internal/run-tools/intel/story/<sid>`
- `PUT /internal/run-tools/intel/brief`
- `GET /internal/run-tools/intel/help`

The grant expires with the run and writes only this run's stories and brief. Scope, day and
project come from the grant's run, never from a request: only `intel.world_judge` on the
host project writes world stories.

Every write is checked, and a refusal comes back as a sentence the agent can act on:

- An item id the run never saw is listed as missing, not refused.
- A tag outside the taxonomy is dropped with a warning.
- Bodies over 64 KB are refused.
- A story that names itself in `continues` is updated, with a warning.
- Runaway guards: 3,000 writes, 400 stories per run, 400 items per write.

A brief is checked whole: every problem comes back in one answer, so the judge fixes them in one
more turn. Its character limits count what a reader sees, so a link's URL (a Google News link
runs to 300 characters) doesn't count against them.

A brief link must lead to an item of the day or of a recent story, or Tin removes it. Bare
URLs and domains are removed too. The Slack renderer breaks anything Slack could still
auto-link. Whether a story is sensitive, and its default link, always come from the story
rows, never from the brief.

## Stories and tags

A story is one real-world event or development with the items that cover it. Its key stays
the same when the story continues on another day. Stories are kept indefinitely; items and
snapshots for a year.

- World tags: ai, tech, devtools, enterprise-software, security, outages, business,
  markets, m-and-a, funding, earnings, labor, policy, regulation, legal, elections,
  geopolitics, conflict, disasters, health, healthcare-industry, science, space, climate,
  energy, crypto, consumer, gaming, entertainment, sports, culture, media.
- Client stories may also use: competitor, platform, buyer-voice, product-launch, pricing,
  partnership, hiring, event, research.

`read_intel_stories` (MCP) reads them. `scope` "world" returns the shared world stories, which
any project member can read. `scope` "project" returns the project's own. The result includes
the latest world day's status.

## Billing

- Both parents are spending parents with a $15 maximum. The world parent buys nothing
  itself, and neither does the client parent: its X List is read for nothing (below).
- Each judge is session-funded with a $15 ceiling. Observed days cost about $2 for the world
  and $2.30 to $3.80 for a client.
- The world run is billed to the host project's workspace (Tin Computer in production). It is
  admitted like any paid run: the workspace needs run billing on, and credits or invoiced
  funding for the estimate, and the host project's limits must cover $15 a run. A scheduled
  world run needs a standing schedule limit of at least $15.
- A client's X List is read through Tin's own X account's web session, which costs nothing
  per post, so nothing is reserved or charged for it. Until 2026-12 the pages were bought from
  X's paid API and charged to the client's run (`x_read_pricing` in the run's terms); runs
  pinned then keep those receipts and charges.
- Both parents refuse to start without API-billed Codex execution enabled.

## Operating it

Settings:

- `TIN_LITE_INTEL_HOST_PROJECT_ID`: the host project. Its Slack connection must be Tin's
  own workspace.
- `TIN_LITE_X_WEB_AUTH_TOKEN` and `TIN_LITE_X_WEB_CT0`: the X reader, the `auth_token` and
  `ct0` cookies of Tin's own X account (`@tincomputer`) signed in at x.com. They read every
  client's X List and the procedures' `search_x`. Unset, X is skipped with `x_no_reader` and
  `search_x` refuses. They are a session, not an API key: signing that account out everywhere,
  or changing its password, ends it, and X is skipped with `x_session` until new cookies are
  set. X can also hold the account until someone signed in as it passes X's check (prove
  you're human): the session then answers with a redirect, the cookies stay good, and it works
  again once the account is verified in X's app or at x.com. That happened on 2026-12-13 and
  went unseen for 17 hours. `tin-lite x-web-check` says whether the session works, reads every
  pinned List's ownership and newest page, and runs one search. When
  `TIN_LITE_OPS_SLACK_CHANNEL` is set, a dead or held session is posted to Tin's Slack within
  ten minutes, and the message says when it works again ([alerts in Slack](ops-alerts.md)).
- `TIN_LITE_X_WEB_QUERY_IDS` (optional): a JSON object of x.com GraphQL query IDs by operation
  (`ListLatestTweetsTimeline`, `ListByRestId`, `SearchTimeline`), tried before the ones Tin
  ships. X rotates them; Tin finds `SearchTimeline`'s new ID in x.com's scripts by itself, but
  not the List operations'. When the journal shows `X reader changed` for a List, take the new
  ID from x.com's network panel (or a current bird release) and set it here; no deploy needed.
- `TIN_LITE_INTEL_WORLD_SLACK_CHANNEL`: the world summary's channel ID. Unset, nothing
  posts.
- `GEMINI_API_KEY` on the switchboard, as for every Antigravity procedure.

The isolated image must carry the intel CLI. A staging image can be built without touching
the shared alias:

```bash
uv run python sandbox/template.py --only tin-lite-codex-isolated --alias tin-lite-codex-isolated-intel
```

Then point `TIN_LITE_E2B_ISOLATED_TEMPLATE` at it. The change is additive: only intel judges
call `check-intel`.

Operator commands:

```bash
tin-lite intel-world enable --created-by <host member's Clerk user id> [--paused]
tin-lite intel-channel <project-id> <channel-id> [<name>] [--client-slack]   # or `none`
```

`intel-world enable` saves `intel.world` on the host project with a daily 05:00 UTC schedule,
and does nothing if one is already saved. 05:00 keeps the world day ahead of the earliest client
briefs: 09:00 in Istanbul is 06:00 UTC, the old world time, and such a client read yesterday's
world stories. `intel-channel` sets the channel in Tin's Slack that
a managed client's daily brief posts to. With `--client-slack` the channel is in the client's
own workspace instead, and the brief posts through the client project's own Slack connection;
the command refuses a project without a connected Slack.

A failed world run shows in the host project's My system under Needs a look, and in Activity.
Its day is recorded as `failed`, and client reports say in Source notes that world stories were unavailable that
day.

## A client's daily brief (`intel.daily`)

`intel.daily` reads one client's market every morning, has an analyst agent judge it, and
publishes a detailed report and a short executive brief. It is a saved project workflow,
scheduled daily at 09:00 in the project's timezone and billed to the project like any other
workflow.

### What the project needs

- `company.md` at the root of the project files (`context/company.md` also works): who the
  client is, its buyers, competitors and team, and in section 7 the claims it may and may not
  make. The analyst follows section 7 in everything it writes. Without it the run is refused
  before anything is fetched or charged.
- At least one source config. Without either, the run is refused the same way.
  - `intel/sources/rss.json`: `{"sources": [...], "exclude_outlets": [...],
    "exclude_domains": [...], "enrich_text_below_chars": 280}`. Each source has an `id`, a
    `name` and a `method`:
    - `rss`: a feed `url`;
    - `google_news`: a search `query`;
    - `html_links`: a listing page `url`, and `link_paths` naming the article links;
    - `sitemap`: a sitemap `url`, and `url_paths` naming the pages to read;
    - `crossref`: a journal `issn`.
  - `intel/sources/hn-reddit.json`: `{"hn": {"queries": [{"q", "tags"}], "extra_params",
    "quote_multiword", "thread_comments"}, "reddit": {"subreddits": [{"name", "all_posts",
    "post_queries", "comment_queries"}], "thread_comments"}}`. Tin uses its own endpoints
    (Algolia for HN, ScrapeCreators for Reddit), whatever the file says. Reddit needs
    `TIN_LITE_SCRAPECREATORS_API_KEY`, a paid key: a listing page, a thread and a comment search
    each cost one credit. Without the key or with no credits left, each Reddit source fails with
    that reason and the rest of the brief goes on.
- Optional: an X List on Tin's own X account, pinned for the client by an operator
  (`tin-lite intel-x-list`). It is read through Tin's X reader (`TIN_LITE_X_WEB_*`), never
  through an X connection of the client's.

`link_paths` and `url_paths` are path globs, not regular expressions. Configs are project files
any member can edit, and Tin's worker never runs a pattern from one. A glob is a host (with or
without `www.`) and path segments:

- `*` stands for exactly one segment;
- `**` stands for one or more, and only as the last part;
- everything else is literal.

A trailing slash, the query and the fragment are ignored. For example,
`vendor.example/blog/*` and `vendor.example/news/**`. A source can have up to 20 globs of up to
200 characters. A source that still uses `link_pattern` or `url_pattern` is skipped with that
reason.

A source that fails its checks is skipped with a reason in the run's source status, and the rest
of the day goes on.

### Inputs

| Input | Default | Meaning |
|---|---|---|
| `post_brief` | `true` | Post the brief in Slack when a channel is set |
| `x_keep_retweets` | `true` | Keep reposts: how List members point at accounts outside the List. Each is dated by when it was reposted, with the original's date in its text |
| `lookback_hours` | 24 | 12 to 72; used when there is no recent run to continue from |

### The X List

Every client's List lives on Tin's own X account (`@tincomputer` in production) and is read
through that account's x.com web session, the X reader (`src/tin_lite/x_web.py`). The client's
project needs no X of its own, and one it has is ignored.

- **The List is the operator's pin, not an input.** `tin-lite intel-x-list <project> <list_id>`
  stores it on the client's `intel_projects` row; a List can be pinned for one client only.
  Members of a client project can't choose a List, so they can't point Tin's X account at
  another client's. Saved workflows from the first definition may still carry an `x_list_id`
  input: a run reads X only when it equals the pin.
- **Ownership is checked.** Before any page, the reader asks X who owns the List and reads it
  only when the reader account does. The read touches nothing on the account but that List.
- **Pages.** About a hundred posts a page, newest first, until the timeline reaches back past
  the window (by the timeline's own times: a repost keeps its original's date) or X has no
  more. Requests are paced a second apart and share one session per worker process; a rate
  window that ends within a minute is waited out.
- **No receipts.** The reads cost nothing, so nothing is reserved, receipted or charged. A
  retried fetch reads the List again; items are upserted by URL. Runs from before 2026-12
  (read through X's paid API) keep their page receipts and charges, and a run prepared before
  the switch reads through the reader too.
- **When X isn't read**, the reason is in `sources.json`, as a plain sentence beside its code
  (founders can open that file, so it never names Tin's plumbing). The brief never carries it:
  a gap goes only in the report's Source notes, in plain words. Each reader failure is also in
  the worker's journal as `intel X List … X reader <kind>`.

  | Reason | When |
  |---|---|
  | `x_no_reader` | The X reader's cookies aren't set on this deployment |
  | `x_not_enrolled` | The client has no operator setup (`intel_projects` row) |
  | `x_no_list` | No List is pinned for the client |
  | `x_list_not_enrolled` | The run's old `x_list_id` input names a different List |
  | `x_session` | X ended the reader's session (set new cookies), or holds the account until it passes X's check (verify it in X's app; the cookies stay good) |
  | `x_changed` | X's web client changed (a query ID retired, an answer in a new shape): see `TIN_LITE_X_WEB_QUERY_IDS` |
  | `x_list_unavailable` | X doesn't find the List, or won't serve it to the reader |
  | `x_list_not_owned` | The reader account doesn't own the List |
  | `x_list_no_members` | The List has no members; X is recorded as failed |
  | `x_list_no_posts` | X returned no posts at all for the List, not just none in the window; recorded as failed, never as a quiet day |
  | `x_rate_limited` | X's rate window for the reader was spent for longer than a minute; the pages read are kept |
  | `x_unavailable` | X didn't answer after retries; the pages read are kept |

  Runs from before 2026-12 can also carry `x_no_host`, `x_not_connected`, `x_reauthorize`,
  `x_member`, `x_uncertain`, `x_invalid` and `x_spending`, from the paid API and its host
  connection.

### How a run goes

1. **Prepare** pins these, so a later edit changes only future runs:
   - the client's day, which is the local date in the project's timezone;
   - the window, which ends at the run's start. It continues from the last successful run with
     an hour of overlap, or else looks back `lookback_hours`;
   - the project revision the configs were read at;
   - the Slack destination;
   - whether X is read: the reader and the List pinned for the client.
2. **Fetch** reads in groups, one after another: feeds, Google News, pages (html_links, sitemap,
   crossref), HN, Reddit and X.
   - Each source has a deadline, longer for a subreddit.
   - A retried group skips the sources it already recorded.
   - Google News gives a headline only. After its feeds are read, the Google News group
     unwraps the top three items of each source (`google_news_text_items` in `rss.json`, 0 to
     10; at most 90 a run, within six minutes) and reads the publisher's page for the item's
     text. Unwrapping goes through the shared link cache and Google's process-wide pacing; a
     link that won't unwrap or a page that won't read (a paywall, a 403) keeps the headline.
     Item links stay Google News links until after the judge.
3. **Load** builds the day the analyst reads:
   - it records any source a fetch group never finished as failed, with the group's reason;
   - it adds the stories of the newest usable world day (`ready` or `partial`), and pins that
     day on the run, so the snapshot, the brief and `sources.json` all name the same one;
   - a client's own item for the same URL as a world story keeps its row, with a line naming
     the world story;
   - it gives every item its id;
   - it stores one snapshot.

   If the client's own sources gave nothing, the run fails here, before the analyst is paid for.
4. **Judge**: `intel.client_judge` (Antigravity on Gemini 4 Neon, high effort, in the isolated
   sandbox) runs as the run's child. It reads the day with the `intel` command and does three
   things:
   - it records the day's stories;
   - it writes the eight-section `report.md`;
   - it sends the brief as `intel-brief/1` JSON, which Tin checks: one to five developments,
     fewer on a thin day. Links must lead to the day's items, and the brief carries no notes on
     its own evidence: a single-source item says who reported it, and what needs checking stays
     in the report's Source notes.

   The analyst picks only developments where today adds a fact, never stands a low-engagement
   post up as one, and lets company.md section 7's skip rules decide what it picks. It reads the
   last three days' `brief.md`, not the earlier reports, and marks a content idea it already
   made "Still open from <day>". It writes the report one section per turn (sections 2 and 5
   in halves) and puts at most three stories a turn: a turn that streams for more than about a
   minute usually loses the model's cache. It may use web search sparingly, to check a claim at
   its primary source or read a headline-only item. Founders read all of it, so it never names Tin's
   internals (host project, connections, setup) and never guesses why a day was thin; `brief
   put` warns on a brief line about Tin or the day's sources.
5. **Publish** unwraps the Google News links that the report and brief use. Then one commit
   adds `intel/reports/<day>/report.md`, `brief.md` and `sources.json` (the status of every
   source).
6. **Post** sends the brief through Tin's own Slack app (the host project's
   `messaging.slack` connection) to the channel an operator set for the client, or through
   the client project's own Slack connection when the operator set it with `--client-slack`.
   - The message opens on the day's headline in bold, then one to five developments, each a
     bold lead and two or three short sentences that link their sources inline, and buttons to
     the report and the source status. No header, no counts line, and an outlet line only
     under an item that links nothing (Tin's fallback brief). `brief.md` keeps the counts and
     each item's outlets.
   - Suggestions stay in the report.
   - The post is recorded before Slack is called and is never sent twice.

### When part of the day is missing

| Situation | What happens |
|---|---|
| A source fails, is empty or is skipped | Recorded in `sources.json`; the run goes on |
| A whole fetch group fails or never finishes | Each of its sources is recorded as failed; the run goes on |
| X ended the reader's session, X's web client changed, List not found, not readable or not Tin's | X skipped with the reason; the report's Source notes say X posts weren't available |
| No reader set, no operator setup, no pinned List, or an input naming another List | X skipped with the reason |
| X rate-limits or stops answering mid-read | X stops there with what it read, and the reason |
| No usable world day at load | The run goes on; the report's Source notes say so, the brief doesn't |
| The analyst sends no usable brief | Tin writes one from the day's high and medium stories, and the brief says so |
| The analyst fails | The run fails with the analyst's own reason; its stories stay |
| No Slack channel set, or Slack refuses | Nothing is posted; the run still succeeds |

### Billing

Billing is as described [above](#billing): $2.30 to $3.80 a day for the analyst. The X List
costs the client nothing: it is read through Tin's X reader, not bought from X's API.

### Operator setup

1. Set `TIN_LITE_INTEL_HOST_PROJECT_ID` to the project whose Slack connection is Tin's own app.
2. Set the X reader: sign in to x.com as Tin's own account (`@tincomputer` in production), copy
   its `auth_token` and `ct0` cookies into `TIN_LITE_X_WEB_AUTH_TOKEN` and `TIN_LITE_X_WEB_CT0`
   in the runtime env, run **deploy** by hand so a new app slot reads them, and run
   `tin-lite x-web-check`. Don't
   sign that browser session out: the cookies are the session. Staging and production may share
   it.
3. Set the client's channel with `tin-lite intel-channel <project_id> <channel_id> "<name>"`.
   Use `none` as the channel ID to stop posting. For a channel in the client's own Slack
   workspace, connect Slack on the client's project and add `--client-slack`: the brief then
   posts through that connection, never the host's. A public channel needs nothing more; add
   Tin's app to a private one.
4. Commit `company.md` to the client's project and run `intel.sources_seed`
   ([choosing a client's sources](intel-sources-seed.md)). It proposes the source configs and
   seeds the client's X List on Tin's X account, which pins it. To pin a List made by hand
   instead, use `tin-lite intel-x-list <project_id> <list_id>`. Use `none` to stop reading X.
5. Apply the configs to `intel/sources/` and save `intel.daily` on the project.
