---
name: intel-sources
description: Choose and check a client's daily-intelligence sources (rss.json, hn-reddit.json, X accounts) with Tin's check_sources, search_x and read_client_slack tools, and write the proposal and its summary.
---

# Choosing a client's sources

Reference for the job in your brief. The examples beside this file are a trimmed copy of the
config Tin uses for itself: `example-rss.json` and `example-hn-reddit.json`. Copy their shape,
not their sources.

## 1. Your tools (on `tin-run`)

### check_sources(file, config, live=false, only=null)

Checks a config exactly as the daily run will read it.

- `file`: `"rss"` or `"hn-reddit"`. `config`: that file's whole JSON object.
- Without `live`, it returns `ready` (sources that will run) and `problems` (each source that
  won't, and why). Use it on the whole file as often as you like.
- With `live: true`, Tin also reads each ready source from its own servers with its own fetchers,
  at most 20 a call. Name the ones you want with `only: ["id", ...]` and send the whole config
  each time. For each source it returns:
  - `status`: `ok`, `empty`, `failed` or `blocked`;
  - `items`, read over `days_read` (30 for feeds, 7 for Hacker News and Reddit), and `items_7d`;
  - up to five newest titles with their dates;
  - `http` and `error` when something went wrong.
- `blocked` means the site refused Tin's servers (403, 429, a challenge page), not that the
  source is wrong. Daily intelligence reads from the same servers, so a blocked source gives the
  client nothing today. Record each one (section 5).
- A call can take up to four minutes. Reddit is the slowest; check subreddits a few at a time.
- The run has a limit on live reads (about 400). Read each candidate once, then again only
  after you change it.

### search_x(query, max_results)

Public X posts from about the last seven days, newest first, with their authors (`id`,
`username`, `name`) and engagement counts. It is X search syntax: words, `"exact phrases"`,
`from:handle`, `-is:retweet`, `lang:en`, `min_faves:20`.

- `list:` and the account-dependent `filter:`s are refused.
- Use `max_results: 20`, one page. Every page comes out of the one X session that reads every
  client's daily List, so spend searches the way you'd spend money.
- There is a limit of about 120 searches a run.
- If search_x is missing or says X is unavailable, find accounts on the web and mark them
  `"checked": false`.

### seed_x_list(list_name, user_ids)

Creates the client's private X List on Tin's own X account and adds the accounts, in your
order. Call it once, with the final list:

- `list_name`: at most 25 characters, like "Acme market";
- `user_ids`: at most 119 numeric ids from search_x's author `id`.

It returns at once. Tin creates the List, pins it for the client's daily brief, and adds the
accounts slowly over the next half hour or so, after your run if need be.

It refuses, with a reason, in these cases:
- an operator hasn't set this client up;
- the client already has a List;
- another client's List was seeded today: Tin seeds one a day to keep its X account safe.

Put the reason in the summary. The accounts stay in x-candidates.json for an operator.

### read_client_slack(cursor="")

The client's channel with Tin over the last 90 days, a page at a time, newest first. Pass
`next_cursor` to go further back. It exists only when the run has the client's channel. Messages are
private: they help you choose and never appear in anything you write.

## 2. rss.json

```json
{
  "exclude_outlets": ["MarketBeat", "Simply Wall St", "openPR.com"],
  "exclude_domains": ["marketbeat.com", "einpresswire.com"],
  "sources": [ { "id": "...", "name": "...", "method": "...", "why": "...", ... } ]
}
```

Every source has:
- `id`: a short slug, unique in the file;
- `name`: what a reader sees;
- `method`: one of the methods below;
- `category`: one of your summary's categories;
- `why`: one line on what content it can feed;
- the fields its method needs.

A source you tried and rejected stays in the file with `"enabled": false` and
`"disabled_reason": "2026-12-03: <why>"`, so nobody tries it again blind.

| method | fields | use it for |
|---|---|---|
| `rss` | `url` (RSS, Atom or RDF; GitHub `releases.atom` works) | anything with a feed: blogs, newsrooms, changelogs, newsletters, regulators |
| `google_news` | `query` (≤500 chars, Google News syntax) | what has no feed or blocks scripts (as `site:` headlines), and named-company news |
| `html_links` | `url` (a listing page), `link_paths` (path globs), optional `max_links` (20) | blogs and newsrooms without a feed |
| `sitemap` | `url` (sitemap or index), `url_paths` (path globs), optional `max_pages` (25), `lastmod_slack_days` (1) | competitor blogs, case studies and docs without a feed |
| `crossref` | `issn` (like `1527-974X`) | academic journals, by created date |

- **Path globs.** A glob is a host and path segments, like `vendor.example/blog/*`. `*` is
  exactly one segment. `**`, last only, is one or more. `www.` and a trailing slash are
  optional. Regex fields (`link_pattern`, `url_pattern`) are refused.
- **Google News queries.**
  - Quote every multi-word phrase.
  - Scope with `site:` when you want one outlet.
  - Exclude collisions with `-term` (a product named after a common word, a town, a game, a
    person).
  - Group alternatives with `OR` inside parentheses.
  - Most noise in every client's config so far came from loose Google News queries: read the
    titles a live check returns before keeping one.
- **Excludes.** `exclude_outlets` (publisher names, case-insensitive) and `exclude_domains` (part
  of the publisher's site) drop stock-ticker pages, press-release wires and coupon or deals
  sites from every Google News source. Start from the example's lists.

## 3. hn-reddit.json

```json
{
  "hn": {
    "extra_params": {"typoTolerance": "false", "queryType": "prefixNone"},
    "quote_multiword": true,
    "queries": [{"q": "SOC 2", "tags": ["story", "comment"], "group": "...", "why": "..."}]
  },
  "reddit": {
    "subreddits": [
      {"name": "soc2", "all_posts": true, "comment_queries": ["Vanta", "Drata"], "group": "...", "why": "..."},
      {"name": "sysadmin", "post_queries": ["SOC 2", "audit"], "comment_queries": [], "group": "...", "why": "..."}
    ]
  }
}
```

- **Hacker News.**
  - Keep `typoTolerance: false` and `queryType: prefixNone`. With Algolia's defaults, "HRIS"
    matched "his" and one client's queries returned 40% of everything posted on HN.
  - Use `["story"]` alone for terms people mention in passing (a big company's name). Use both
    tags for terms people discuss.
  - A query that returns many items a week, most of them collisions, is noise. Narrow it or
    drop it.
- **Reddit.** Tin reads it through Arctic Shift, a subreddit at a time; reddit.com itself
  refuses Tin.
  - `all_posts: true` pulls every post: use it for small subreddits where the buyers are.
  - `post_queries` matches titles and bodies locally: use it for big or general subreddits.
  - `comment_queries` searches comments for each phrase.
  - Anything in a subreddit you didn't list is invisible, so finding the right subreddits
    matters more than the queries.
  - Posts that moderators hold arrive with a title only. Say so for subreddits where that's
    common.
  - Names are 2 to 21 letters, digits or underscores, without `r/`.

## 4. x-candidates.json

```json
{
  "list_name": "<Client> market",
  "accounts": [
    {"handle": "jdoe", "user_id": "1234567890", "name": "Jane Doe", "category": "Builders",
     "why": "Ships the platform the client builds on; posts changes the day they land",
     "last_post": "2026-12-01", "checked": true}
  ]
}
```

- At most 119 accounts, strongest first: the same list, in the same order, you send to
  seed_x_list. Add `"seeding": "started"` or the reason it refused next to `list_name`.
- `user_id` comes from search_x's author `id`. Tin can't add an account without it.
- `checked: true` means search_x showed the account posting on the client's topics within the
  last 30 days.
- No protected accounts, no accounts that only repost, no personal-only accounts. Prefer
  people and companies that break news or say something original in the niche: builders,
  analysts, competitors and their founders, platform staff, journalists on the beat,
  regulators' official accounts.

## 5. The summary document

Write it at the output path in your brief, and the three files in its assets folder. Link each
file from the document, as `[rss.json](./<run>.assets/rss.json)`: Tin keeps only the files the
document links.

```markdown
# <Client> sources (<date>)
<2 lines: what this client's content needs from sources, from company.md and the direction>

## Counts
<n> feeds · <n> Google News queries · <n> page/sitemap sources · <n> HN queries · <n> subreddits · <n> X accounts · expected items/day ~<n>

## The 10 highest-signal sources
| Source | Method | Items/7d | Why it feeds content | Example title |

## By category
### <category>
- <source>: <why> · <items/7d> · <high|medium|low>

## X accounts
<count by category; the 10 strongest with one line each>

## Proposed new kinds of source
<anything worth building beyond these methods; one line each, with why>

## Gaps and noise risks
<thin niches, collision-prone terms, title-only subreddits, headline-only publishers>

## Content this would have fed in the last 7 days
<3 to 5 concrete post or video ideas from items your checks actually returned, each linked>

---

## For Tin's team

### Blocked from Tin's servers
| Source | URL | What came back | Reads from elsewhere | How much it matters |
<every source a live check called blocked: the http status or challenge, whether you could read the same URL with your own web tools, and what the client loses without it. "None" when none was.>

### The direction
<what it asked for, and anything the sources can't serve>

### For company.md
<competitors, platforms or facts you found that company.md lacks, each with its link>

### Registry
| id | file | method | why | items (days read) | items/7d | signal | example title | status |
<one row per source in both configs, disabled ones too, with the dated reason as status>

### Files
- [rss.json](./<run>.assets/rss.json) · [hn-reddit.json](./<run>.assets/hn-reddit.json) · [x-candidates.json](./<run>.assets/x-candidates.json)
```

Everything above the rule may be shown to the client's founders, so it holds no Slack, meeting
or Tin internals. Everything below it is for Tin's team only.
