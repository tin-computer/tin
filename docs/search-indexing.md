# Request indexing

Tin can ask Google to index a page the way Search Console's **Request indexing** button does.
Use it when a page should be on Google today: a trend post, a new article, a page Google is
slow to pick up.

Search Console has no API for that button. The Indexing API covers only job postings and
livestreams, and the URL Inspection API only reads a page's status. So an operator-run worker
drives the real Search Console page in a Chrome that a person signed in to once. Tin holds the
queue and the receipts; the worker holds the Google session.

## How it runs

1. A member asks over MCP (`request_indexing`), an operator asks with
   `tin-lite search-indexing request`, or Tin asks itself for a daily blog post it merged
   (see below). Tin checks each URL falls inside a Search Console property an operator opened
   to the project, then writes a waiting row: the receipt. Its `asked_by` says which of the
   three (`mcp`, `cli`, `blog`).
2. The worker (`infra/gsc-indexer/indexer.py`) asks Tin for the next row every 20 seconds
   (`POST /api/search-indexing/worker/claim`, bearer `TIN_LITE_SEARCH_INDEXING_WORKER_TOKEN`).
   It holds the row for six minutes.
3. It opens the property in Search Console, inspects the URL, and:
   - skips it when Search Console says "URL is on Google" and no recrawl was asked for;
   - otherwise clicks Request indexing, waits out the live test (a minute or so) and reads
     the dialog.
4. It reports the outcome (`POST /api/search-indexing/worker/requests/{id}`). Members read it
   with `get_indexing_requests`.

| Outcome | Meaning |
| --- | --- |
| `requested` | Added to Google's priority crawl queue. |
| `already_indexed` | On Google already; nothing was sent. Ask with `recrawl` for a changed page. |
| `waiting_for_quota` | Google's daily limit for the property (about ten). The property's waiting rows go out after midnight Pacific. |
| `not_indexable` | Google's live test found an issue; `detail` has Search Console's words. |
| `no_access` | The signed-in account can't open the property. |
| `failed` | Anything else, with a reason, such as Search Console's own "Something went wrong" box. A row the worker drops three times, or one still waiting after a week, ends here. |

A page asked for again while it waits, or within a day of being requested, returns its earlier
receipt. A worker whose Google sign-in has gone takes no rows, so requests wait rather than
fail; MCP says the worker isn't asking Google right now.

## Daily blog posts

When `content.blog_post` runs with `delivery: main` and Tin merges the post
(`blog_indexing.py`), Tin queues the post's address on its own. The agent writes it on the
first line of the pull request's description (`Post: https://...`). Tin takes it only when it
falls inside a property opened to the project and its last path segment names a file the pull
request adds, so the agent's words can't spend the property's daily requests on another page.
The row waits ten minutes for the site to deploy. A post a person merges later isn't queued,
and nothing about indexing fails the run; the merge activity's result records what happened
(`queued`, `no_property`, `no_address` or `error`).

## Operator setup

Open a property to a project (only URLs inside it are accepted):

```bash
tin-lite search-indexing property <project-id> sc-domain:example.com
tin-lite search-indexing property <project-id>             # list
tin-lite search-indexing property <project-id> sc-domain:example.com --remove
tin-lite search-indexing status <project-id>               # the worker and the latest requests
```

The worker's own setup, the sign-in and its secret are in
[infra/gsc-indexer/README.md](../infra/gsc-indexer/README.md).

## Boundaries

- Asking puts the page in Google's crawl queue; it doesn't promise indexing.
- Driving Search Console's page is outside Google's published APIs. The risk sits with the
  signed-in Google account (a challenge or a lock), so the worker keeps a person's pace: one
  page at a time, a pause between pages, and no request for a page already on Google unless
  asked.
- The property list is the authorization boundary: project membership plus an operator's
  explicit opening of the property. A project can't spend the operator's account on a site it
  wasn't given.
