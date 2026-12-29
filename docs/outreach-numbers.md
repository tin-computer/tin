# Outreach numbers

Four places tell a client how their outreach is going: the Campaigns page, the MCP tools an
agent reads, the daily campaigns post and the weekly update. They used to count for themselves
and disagree. Now `outreach_numbers.py` counts for all of them, and the same question has the
same answer everywhere.

Nothing is stored twice. The numbers are counts over three kinds of row, read live from the
tables that already record them:

| Row | What it is | From |
|---|---|---|
| Contact | each time Tin first reached someone: a connection request, or a campaign's first message to someone already connected. With when they accepted and first wrote back | `linkedin_requests`, `linkedin_messages`, `linkedin_inbox_messages` |
| Message | what Tin, or the sender by hand, wrote to someone in the contacts | `linkedin_messages`, `linkedin_inbox_messages` |
| Lead | each person once, on the day they became one | `people_intent.became`, from `record_events` and members' inboxes |

A row never leaves once it happened. Taking someone out of a campaign, moving them to another or
closing them changes who is in the campaign now, never what was sent. So a number can always be
opened to the names behind it, and what was sent never goes down. Only forgetting a person takes
their rows with them.

## Two kinds of number

- **What happened** in a day or a week (`period`): 10 requests sent, 3 accepted, 1 wrote back.
  Whoever accepted today was mostly asked last week, so these never make a rate.
- **How it stands so far** (`standing`): of everyone reached, how many have answered. The only
  kind with a rate.

## What each word means

| Word | Means |
|---|---|
| Sent | Every connection request that went out, in a campaign or outside one. On a campaign's line, also people it wrote to directly because they were connected already. A request [withdrawn](linkedin-requests.md#withdrawn-after-three-weeks) after three weeks stays sent and not accepted; asking that person again later is another request |
| Accepted | They accepted our request, counted on the day LinkedIn gives (`accepted_at`), not the day Tin read it (`settled_at`). LinkedIn's date comes from the member's connections list; until Tin has it, the day it noticed stands in |
| Acceptance rate | Of the requests sent at least 7 days ago, how many were accepted. Newer ones haven't had time to be answered, so they don't count yet, and a campaign with none that old says "too early". Always with its counts: "17% (3 of 18)" |
| Messaged | People written to, by Tin and by hand apart. By hand counts people a campaign reached, and people asked outside a campaign in the last 30 days, which is whose threads Tin reads: the rest is the sender's own business |
| Replied | They wrote the sender after we reached them, counted at their first message, for the campaign that reached them last before it. The request's own note, which LinkedIn shows in the thread, isn't one. Out of those who could: they accepted, or were connected already |
| Lead | A good fit (70 or more) with an [intent](people-records.md#intent) of 20 or more, as on the Leads page. Once ever, on the day their intent first reached 20. Whoever was handed over, won or lost since still counts for that day; someone closed as not a fit or do not contact doesn't. Accepting a request alone makes nobody a lead: accepted requests are their own number |
| Companies seen, new connections, profile viewers | Each its own number, never added to leads |
| Not measured | Tin couldn't read it. Never written as 0, and never compared with a week it could |

A campaign's People are everyone in it now, everyone it sent something to wherever they are
since, and whoever a member closed or handed over from it. The page says beside a name why they
are no longer in it (Removed, In another campaign, Not accepted).

Posts say "sent", "accepted" and "replied". They don't say "warm lead", "reached", "queued", or
"connected" for an acceptance.

## Who reads it

| Surface | Reads |
|---|---|
| Campaigns page, `list_campaigns`, `get_campaign` | `of_campaigns` |
| `connection_request_results` (by People tag) | `contacts`, `acceptance` |
| Daily campaigns post ([campaigns](leads-campaigns.md)) | `period` for the whole days since the last run, `standing` for each campaign, `reads` for what wasn't measured |
| Daily post ([client messages](slack-client-messages.md)) | `period` for what went out since 9:00 the day before, `standing` for each campaign, `contacts` for who accepted and replied, by when Tin read it |
| Weekly update ([weekly client update](weekly-client-update.md)) | `leads`, `period`, `standing`, `reads` |

## What keeps it one count

- `tests/test_outreach_numbers.py` builds one project with every case that once gave two answers
  and holds all four surfaces to the same numbers. It also fails when another module counts
  requests, messages or replies for itself. Pacing (how many more LinkedIn allows) counts its
  own rows on purpose and is listed there by name.
- `outreach_numbers.disagreements` says what doesn't add up on a project: a request that went out
  and isn't counted, or a campaign that lists another number of people than its line says. The
  [ops alerts](ops-alerts.md) ask it for every project every six hours.

To share a new outreach number, add it to `outreach_numbers.py` and have each surface read it
from there.
