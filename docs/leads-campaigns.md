# Leads and Campaigns

Leads and Campaigns are two views over [People records](people-records.md): every person in
People is a lead, and a campaign is a few LinkedIn steps one teammate's account sends to the
leads put in it. This is the first slice: the lists, a lead's status, campaigns with their
sequence, people and replies, and the same over MCP. Tin does not send a campaign made here
yet; see [What comes next](#what-comes-next).

`src/tin_lite/leads.py` is the service the dashboard and MCP share, `campaigns.py` the campaign
store, `leads_api.py` the HTTP routes. The views are `static/leads.js` and `static/campaigns.js`.

## A lead's status

A lead is `open` until someone hands them over or closes them:

| Status | Means |
|---|---|
| `open` | Nobody on the team has taken the conversation; campaigns may write to them |
| `handed_over` | A person took the conversation; nothing more goes out |
| `closed` | With a `close_reason`: `not_a_fit`, `dont_contact`, `lost` or `excluded_company` |

The status is kept on `records` (`lead_status`, `close_reason`, `status_note` and who set it),
not as a People field: a field a member set is never replaced by a run, and a status must be
changeable by both, so here the last write wins. `people_records.set_lead_status` is the only
writer and adds a `status_changed` entry to the person's timeline each time.

Handing over or closing a lead ends their campaign enrollment and takes any request of theirs
that hasn't gone out yet off the sender's line. A tag campaign never asks a lead who isn't
open.

## The Leads list

`GET /api/projects/{id}/leads` filters, sorts and pages in SQL (`leads.page`), so a project
with tens of thousands of imported connections lists like a small one. People's own list
still loads everyone; Leads does not.

- Filters: `status` (open by default, or `all`), `query` over name, title and company,
  `campaign` (an id, `none` or `any`), `fit_min`, `source`, `tag`, `engaged`, `visited`.
- Order: best ICP fit first, then whoever engaged last; or `sort` with one of the list's
  columns. `group=company` keeps a company's people together.
- Pages by `limit` and `offset`; every order ends on the record's id, so pages don't overlap.

When a lead last engaged is stored on the record (`last_engaged_at`, `last_engaged_kind`),
kept by `add_event` for the kinds in `ENGAGED`: reactions, comments, profile views, their own
site visits, an accepted request, a new connection, a star and a reply. A visit by someone
else at their company doesn't count. The list reads what they did and their visits only for
the rows of the page it returns.

`PATCH …/leads` changes many leads at once (their status or their campaign) and answers what
happened to each. `GET …/leads/{person_id}` is the lead's card for the panel.

A lead opens People's own panel, with the status, the campaign and the messages on top;
nothing of the People panel is left out.

## Campaigns

| Table | Holds |
|---|---|
| `campaigns` | Name, the member whose LinkedIn sends it, status (`paused`, `active`, `finished`, `archived`), and `tag` for a tag campaign |
| `campaign_steps` | The sequence, one row per step and saved version |
| `campaign_enrollments` | Who is or was in a campaign, who put them there and why, and why they left |

A lead is in one campaign at a time (a unique open enrollment per record). Putting them in
another moves them. A lead who is closed, handed over, a customer or has no LinkedIn profile
isn't enrolled, and the answer says which.

A sequence has up to 10 steps: an optional `connection_request` first (a note of up to 300
characters), then `message_after_accept` and `follow_up` steps, each with the days it waits
after the step before. A follow-up is only for someone who hasn't replied. Words may use
`{first_name}`, `{company}`, `{title}` and `{mutual_name}`; the preview fills them for one
lead and names what Tin has nothing for. Saving writes a new version; nothing is edited in
place.

Where a lead stands (`queued`, `sent`, `replied`) is read, not stored: from the campaign's
connection request to them and the first message they wrote the sender afterwards in the
sender's stored inbox. A campaign's numbers count the people in it and those who left it by
replying, being handed over or being closed.

### Tag campaigns

A saved `outreach.linkedin_campaign` workflow is listed as a campaign too, under the same id
as its request batches, named after its tag. Its tag picks its people and its saved workflow
holds its note and schedule, so here it can be renamed and read but not paused, deleted,
given people or a sequence. Each daily run keeps its row and enrollments in step
(`campaigns.adopt`). Taking someone out of it in Leads declines their waiting request.

## Over MCP

`list_leads`, `update_leads`, `list_campaigns`, `get_campaign`, `create_campaign`,
`update_campaign` and `update_sequence` call the same service. `update_leads` is how an agent
puts leads in a campaign (`campaign` with a `reason`) or takes them out (`"none"`).

## What comes next

- Sending a campaign made here: one daily run per sender that walks that sender's campaigns
  and shares the day's room between them, sends each lead's next step, and reads the thread
  right before a follow-up so a reply stops it the same day.
- An engagement column and the pane's visit numbers. The numbers are kept and the score is
  written to People's `engagement` field ([People records](people-records.md#engagement));
  the list and the pane don't show them yet, and no workflow calls the daily refresh.
- Degree and mutual connections for people the team isn't connected to.
- A daily agent that enrolls leads and reads replies.
