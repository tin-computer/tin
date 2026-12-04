# Choosing a client's intel sources (`intel.sources_seed`)

`intel.sources_seed` chooses a client's sources for [daily intelligence](daily-intelligence.md).
One agent (Antigravity on Gemini 4 Neon, high effort, in an isolated sandbox for up to an hour)
reads who the client is, maps what its content could be about, and finds candidate sources. It
checks every source live from Tin's own servers and proposes the two configs `intel.daily`
reads. It also finds the client's X accounts and seeds its X List.

A run may spend up to $50 (`PROCEDURE_KEY_MAXIMUMS` in `codex_api_pricing.py`). The first
complete run cost over $10. A project whose limits or wallet hold less gets what they cover.

The brief is `codex_procedures/intel.sources_seed/PROMPT.md`. Its skill (`skills/intel-sources/`)
covers the tools, the config formats and the summary. It ships a trimmed copy of Tin's own
config as an example.

## Inputs

| Input | |
|---|---|
| `direction` | Required. The operator's direction: what the client's content should be known for, what to stress and what to avoid. It wins over everything else. |
| `website` | Optional when company.md names the site. |
| `slack_channel` | Optional. The ID of the client's channel with Tin. It is read through **this project's own** Slack connection over the last 90 days, never through Tin's workspace, and only when it is the channel an operator set for the client with `tin-lite intel-channel --client-slack`. Any other channel is not read, so a project member can't point the run at another channel the connection can see. It needs the history scopes. |
| `meeting_notes` | Optional. Project file paths or folders. |
| `competitor_research` | Optional. Project file paths or folders. Without it, the agent has a subagent research 8–15 competitors first. |

`company.md` at the project root is a required prerequisite. Without it the run is refused before
anything is spent.

## Run tools

The run gets one grant (`tin.intel_sources`) on the `tin-run` MCP server, declared in the
definition as `"intel_sources": {"max_probes": 400}` and `"x_search": {"max_searches": 120}`.

- **`check_sources(file, config, live, only)`** reads a config the way `intel.daily` reads it
  (`intel_daily.combine`, `source_config.select`).
  - Without `live`, it names each source that won't run and why.
  - With `live`, it runs Tin's own fetchers on the switchboard, at most 20 sources a call. Feeds
    are read over 30 days, and Hacker News and Reddit over 7.
  - For each source it returns a status, item counts and a few titles, within about 8.5 KB.
  - The 400 live reads a run are counted in `effect_receipts`.
- **`search_x`** is the X web session's search, shared with `content.blog_post`
  (`x_search_tools.py`).
- **`seed_x_list(list_name, user_ids)`** is granted only when Tin's X session is configured and
  the client can seed (see below).
- **`read_client_slack(cursor)`** is granted only when the run names the client's operator-set channel (`intel_sources_tools.readable_channel`).

## Blocked sources

A live check calls a source `blocked` when the site refused Tin's servers rather than being
wrong: a 401, 403, 407, 429 or 451, or a challenge page (Cloudflare, captcha). Daily intelligence
reads from the same address, so a blocked source gives the client nothing.

The agent tries each blocked URL with its own web tools. When the publisher matters, it adds a
Google News `site:` query for the publisher's headlines. Each blocked source is listed under
"Blocked from Tin's servers" in the summary.

To watch for degradation in clients' daily runs:

```sh
tin-lite intel-blocked --days 7
```

This lists every source in `intel_fetches.source_status` that came back blocked, with its count
of runs, last day, status and error. Use it when deciding on a residential proxy.

## Output

The run writes these, for review:

- the summary at `reports/intel-sources/<run>.md`;
- `rss.json`, `hn-reddit.json` and `x-candidates.json` in `<run>.assets/`.

The part of the summary above its rule may be shown to founders. Below the rule is for Tin's
team: blocked sources, the direction, facts for company.md, and a registry of every source.

Nothing in `intel/sources/` changes. Tin's team reads the summary and applies the configs, for
example with `commit_project_changes`.

## The X List

The agent finds accounts with `search_x` and keeps each account's numeric ID from the post
author. It calls `seed_x_list` once, with at most 119 accounts, strongest first. Tin then does
the rest (`intel_x_seed.py`, `intel_x_seed_flow.py`, `x_web_lists.py`):

1. **It records the seeding in `intel_x_seeds` before anything reaches X.** The seeding is
   refused when:
   - the client has no operator setup (an `intel_projects` row, from `tin-lite intel-channel`);
   - the client already has a List pinned;
   - the client already has a seeding;
   - another client was seeded the same UTC day. The table's unique `day` enforces one seeding
     a day across Tin. Each seeding is a burst of writes on the one @tincomputer session that
     reads every client's List.
2. **`intel.x_list_seed` (Temporal) creates the private List** with one attempt.
   - CreateList isn't idempotent. The row is marked `unknown` before X is asked, so a retry or a
     second start never creates a second List.
   - On success the List is pinned for the client, as `tin-lite intel-x-list` would pin it.
3. **It adds the accounts one at a time, 15–35 seconds apart.** It takes about half an hour,
   often after the run has ended.
   - An account X won't add (gone, protected) is skipped and recorded in `refused`.
   - Anything else (a rate limit, a session problem, X's client changed, no answer) stops the
     seeding with its reason.

List writes use their own client (`XListWriter`), separate from the read path. Their GraphQL
query IDs rotate like the reads'; override them with `TIN_LITE_X_WEB_QUERY_IDS`
(`CreateList`, `ListAddMember`).

To continue a stopped seeding on a later day:

```sh
tin-lite intel-x-seed <project_id>
```

If the List was already created, it resumes adding from the account it stopped at. If not, it
creates the List first. A seeding left `unknown` needs an operator: check @tincomputer's Lists,
then pin the List with `tin-lite intel-x-list` or delete the row.

## Running it for a new client

1. Set the client up with `tin-lite intel-channel <project_id> <channel_id> "<name>"`. Without
   this, the run still proposes sources, but the X List isn't seeded.
2. Commit `company.md` to the client's project.
3. If the run should read the client's Slack channel, connect the client's Slack on the project
   with the history scopes, and set that channel with `tin-lite intel-channel <project_id>
   <channel_id> "<name>" --client-slack` before the run.
4. Start `intel.sources_seed` with the direction and the optional inputs.
5. Read the summary. Apply the configs to `intel/sources/`, then save `intel.daily` on the
   project.
