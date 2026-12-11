# Bing Webmaster and Business Hub

Tin can read a project's Bing Webmaster Tools site and its ChatGPT Business Hub listing, and
submit URLs and sitemaps to Bing. The reports Tin wants have no public API: AI Performance
(which pages Copilot and Bing's AI answers cite, and for which grounding queries) and everything
in Business Hub (how often ChatGPT shows the business and what people asked). So an
operator-run worker reads them from a Chrome that a person signed in to once, the same way the
[Search Console worker](search-indexing.md) requests indexing. Tin holds the queue and the
answers; the worker holds the sessions.

## How it runs

1. A member asks over MCP (`read_console` for a report, `console_action` for a Bing
   submission), or an operator asks with `tin-lite console ask`. Tin checks the site was opened
   to the project and the URLs fall inside it, then writes a waiting job: the receipt.
2. The worker (`infra/console-worker/worker.py`) asks for the next job of each console every
   ten seconds (`POST /api/console/worker/{bing|chatgpt}/claim`, bearer
   `TIN_LITE_CONSOLE_WORKER_TOKEN`) and holds it for six minutes.
3. It calls the endpoints the console's own page calls, from inside that page, and reports a
   summary and rows (`POST /api/console/worker/{source}/jobs/{id}`).
4. The member reads the answer with `get_console_job`, one page of rows at a time. Usually it
   arrives within a minute.

| Console | Report or action | What comes back |
| --- | --- | --- |
| `bing` | `site_summary` (7, 30, 90 or 180 days) | Clicks, impressions, pages known, indexed, excluded and with errors, backlinks, sitemaps, today's URL submissions left; daily clicks and impressions. |
| `bing` | `search_performance` (7–180 days) | Up to 2,000 queries with clicks, impressions, CTR and position. |
| `bing` | `ai_performance` (7, 30 or 90 days) | Citations in Bing's AI answers: cited pages, grounding queries with intent and topics, and citations per day. |
| `bing` | `url_inspection` (up to 20 URLs) | Index status, last crawl, discovery date, crawl and index permission, canonical, and the SEO issues Bing found. |
| `bing` | `crawl_issues` | Bing's SEO rules the site breaks, with pages per rule, plus indexed, excluded and error counts. |
| `bing` | `indexnow` (7 or 30 days) | URLs Bing received over IndexNow, and how many it crawled and indexed each day. |
| `bing` | `sitemaps` | Each sitemap's status, URL count, submission date and last read. |
| `bing` | `submit_urls` (action, up to 100 URLs) | Each URL `submitted`, `refused` or `over_quota`. |
| `bing` | `submit_sitemap` (action) | Bing's status for the sitemap. |
| `chatgpt` | `business_hub` (7 or 28 days) | Mentions (times ChatGPT showed the business), website clicks, both against the previous period; verification; mentions per day and per topic. |

| Outcome | Meaning |
| --- | --- |
| `done` | The answer is on the job. |
| `no_access` | The signed-in account doesn't have the site, or doesn't manage a listing for the domain. |
| `quota_exceeded` | Bing's daily URL submission quota (100 a site) is used up. The site's waiting submissions wait until after midnight UTC. |
| `failed` | Anything else, with a reason. A job the worker drops three times, or one still waiting after three days, ends here. |

A read asked again within six hours returns the earlier answer unless `fresh` is set. An action
asked again within a day returns its earlier receipt. A console whose sign-in has gone takes no
jobs, so they wait rather than fail, and MCP says so.

## Operator setup

Open a site to a project. Bing sites are URL prefixes as Bing lists them (a domain site
`https://example.com/` also takes `www.` URLs); Business Hub sites are bare domains:

```bash
tin-lite console site bing <project-id> https://example.com/
tin-lite console site chatgpt <project-id> example.com
tin-lite console site bing <project-id>                          # list
tin-lite console site bing <project-id> https://example.com/ --remove
tin-lite console ask bing <project-id> ai_performance --days 30
tin-lite console ask bing <project-id> url_inspection https://www.example.com/pricing
tin-lite console status bing <project-id>                        # the workers and the latest jobs
```

The worker's own setup, the sign-in and its secret are in
[infra/console-worker/README.md](../infra/console-worker/README.md).

## Boundaries

- The worker calls the consoles' internal endpoints. They can change without notice; a changed
  one fails its jobs with the endpoint and status code, and the fix goes in `worker.py`.
- The risk sits with the signed-in accounts (a challenge or a lock), so the worker keeps a
  person's pace: one job at a time across both consoles, and a pause between jobs.
- Business Hub is read-only. Tin doesn't edit listings.
- The site list is the authorization boundary: project membership plus an operator's explicit
  opening of the site. A project can't read or submit for a site it wasn't given, even when
  the signed-in account has it.
