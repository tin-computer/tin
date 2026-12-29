# Leads and Campaigns

Leads and Campaigns are two views over [People records](people-records.md): every person in
People is a lead, and a campaign is a few LinkedIn steps one teammate's account sends to the
leads put in it. A sender's saved `outreach.linkedin_campaign` workflow sends their campaigns once a
day; see [How a campaign sends](#how-a-campaign-sends).

`src/tin_lite/leads.py` is the service the dashboard and MCP share, `campaigns.py` the campaign
store, `leads_api.py` the HTTP routes. The views are `static/leads.js` and `static/campaigns.js`.
The run is `campaign_run.py` (what is due, the model's questions and the checks on its
answers), `campaign_run_activities.py` and `CampaignsWorkflow`.

## A lead's status

A lead is `open` until someone hands them over or closes them:

| Status | Means |
|---|---|
| `open` | Nobody on the team has taken the conversation; campaigns may write to them |
| `handed_over` | A person took the conversation; nothing more goes out |
| `closed` | With a `close_reason`: `not_a_fit`, `dont_contact`, `lost`, `excluded_company` or `customer` |

The status is kept on `records` (`lead_status`, `close_reason`, `status_note` and who set it),
not as a People field: a field a member set is never replaced by a run, and a status must be
changeable by both, so here the last write wins. `people_records.set_lead_status` is the only
writer and adds a `status_changed` entry to the person's timeline each time.

Closing asks for an optional one-line reason wherever a lead is closed (the pane and the
list's bulk bar); it is kept as `status_note` and shows in the status hover and the pane.

Handing over or closing a lead ends their campaign enrollment and takes any request of theirs
that hasn't gone out yet off the sender's line. A tag campaign never asks a lead who isn't
open.

Marking someone a customer, in People, here or over MCP, closes them as `customer`; closing them
as `customer` sets the mark. Their fit stays. Reopening them takes the mark away. Someone who
asked not to be contacted stays closed for that. Everyone else at the company counts as a
customer too, now and later: see [Customers](people-records.md#customers).

An open lead has a stage, worked out when read (`leads.STAGES`): `lead` with a fit of 70 or more
and an [intent](people-records.md#intent) of 20 or more, else `prospect`.

## The Leads list

`GET /api/projects/{id}/leads` filters, sorts and pages in SQL (`leads.page`), so a project
with tens of thousands of imported connections lists like a small one. People's own list
still loads everyone; Leads does not.

- Filters: `status` (open by default, or `all`), `query` over name, title and company,
  `campaign` (an id, `none` or `any`), `fit_min`, `source`, `tag`, `engaged`, `visited`,
  `degree` (1, 2 or 3), `intent_min` (0 to 99), `stage` (`lead` or `prospect`), `company` (part of its name) and
  `visited_since` (a date: a visit by them or their company on or after it).
- Order: best ICP fit first, then whoever engaged last (with `stage=lead`, highest intent
  first); or `sort` with one of the list's
  columns. `group=company` keeps a company's people together, `group=source` each source's
  (by the name the list shows, so every kind of website visitor is one group), `group=icp` each ICP's
  (ICP 1, ICP 2, ..., then outside every ICP, then not yet rated), and `group=added` each day
  leads were added, newest day first ("Added Oct 15").
- The toolbar is one row: "+ Filter" first, then the filters it set, Group by, Columns, and
  search and the green "Show strong leads" at the far right. It stays one row when a lead's
  panel opens: search gets narrower, the labels shorten, the chips scroll in the room left, and last
  search is an icon until it's used. The button always shows whole.
- "Show strong leads" lists open leads with a fit of 80 or more. On, the button itself shows it,
  with a ✕ that takes it off, so no chip repeats it.
- Rows are 32px with 13px text, and each column's name has a small icon beside it. The row
  whose panel is open is grey.
- ICP shows which of the project's ICPs a lead matches, as People's ICP column did: People's
  `icp` field, "None" when the rating found them outside every one.
- Intent is a column of its own, on by default, with its parts on hover. Fit is a bar and the
  number out of 99, darker from 70 and darkest from 80.
- Optional columns: Location, Degree, Company size, Industry and Last visit.
  Company size and Industry read People's `company_staff` and `industry` fields; a project
  that keeps neither shows empty cells.
- Pages by `limit` and `offset`; every order ends on the record's id, so pages don't overlap.

When a lead last engaged is stored on the record (`last_engaged_at`, `last_engaged_kind`),
kept by `add_event` for the kinds in `ENGAGED`: reactions, comments, profile views, their own
site visits, an accepted request, a new connection, a star and a reply. A visit by someone
else at their company doesn't count. The list reads what they did and their visits only for
the rows of the page it returns.

Each lead carries its `degree` and `via` ("2nd · via Mark Metzgar and 11 others") from
[`record_degrees`](people-records.md): the campaign sender's when the lead is in a campaign and
Tin read it, else the closest anyone on the team is. The card lists every teammate's.

`fit` and `intent` are People's stored scores with their reasons
([People records](people-records.md#fit)); the card adds each one's parts, and under
`engagement` the numbers of their visits (active
time, page open, buying pages, pages read to the end), worked out from the kept visits when
the pane opens. A sender's daily campaigns run reads the project's open leads' visits in
PostHog again before it places anyone (`people_engagement_refresh`, one try, never holding
the run). A project with no campaigns run gets new visit numbers only when RB2B names a
visitor.

A row ends with what Tin knows beyond the columns: a globe for a lead with visits of their
own ("3 website visits · last Dec 14") and a mail icon for one with an email. On hover or
focus it offers "Remove from campaign" for a lead in a campaign made here; a tag campaign's
people leave it from the lead's pane.

`PATCH …/leads` changes many leads at once (their status or their campaign) and answers what
happened to each. `GET …/leads/{person_id}` is the lead's card for the panel.

A lead opens People's own panel, laid out as a lead (`TinPeople.openPanel` with
`leadLayout`); nothing of the People panel is left out. The header reads who they are: the
status as the Leads table's circle left of the name (a click opens the statuses), their
LinkedIn and degree right of it, title at company, the headline in two grey lines, the
location, then one small line with each teammate's "via" and where they came from. Then, in
order: Fit, the campaign with its steps, Messages, Notes, Timeline, "Why these scores"
(each part of fit and intent with its points and why), Visits (each visit with its
day, how it arrived, its pages with the time on each, where and on what, time open and
active, and its recording), and People's fields. A step that
hasn't happened shows the day it is planned for where Tin can tell (`leads._steps`, from
`campaigns.next_step` and the steps' delays); one waiting on something else, such as a
request nobody answered yet, shows none.

A step's wait counts calendar days in the project's time zone (`projects.timezone`): "1 day after
accept" goes with the first run of the next day, whatever hour Tin saw the accept.

## Campaigns

| Table | Holds |
|---|---|
| `campaigns` | Name, a description of up to 2,000 characters, the member whose LinkedIn sends it, status (`paused`, `active`, `finished`, `archived`), and `tag` for a tag campaign |
| `campaign_steps` | The sequence, one row per step and saved version |
| `campaign_enrollments` | Who is or was in a campaign, who put them there and why, and why they left |

A lead is in one campaign at a time (a unique open enrollment per record). Putting them in
another moves them. A lead who is closed, handed over, a customer or has no LinkedIn profile
isn't enrolled, and the answer says which. Nor is one the campaign's sender can't reach: not
their connection when the campaign opens with a message, and when it opens with a connection
request, someone the sender can't ask (`linkedin_requests.pickable`: already asked by anyone
on the project, or already invited by the sender). The campaign's own earlier request to a
lead doesn't count against them, and neither does a request still waiting in the line of the
campaign they are leaving, which the move takes back. `campaigns.enroll` holds the check, so
the dashboard, MCP and the daily run get the same answer.

A sequence has up to 10 steps: an optional `connection_request` first (a note of up to 300
characters), then `message_after_accept` and `follow_up` steps, each with the days it waits
after the step before. A follow-up is only for someone who hasn't replied. Words may use
`{first_name}`, `{company}`, `{title}` and `{mutual_name}`; the preview fills them for one
lead and names what Tin has nothing for. Saving writes a new version; nothing is edited in
place.

The list shows each campaign's sequence as icons (connect, connect with a note, message, "+2"
for more), its sender, requests a day (the sender's `daily_cap` from `linkedin_sending`, for
a campaign that opens with a connection request), and Sent, Accepted, Acceptance rate and
Replied, or "No people yet". The numbers are `outreach_numbers.of_campaigns`, the same on each
campaign's own page, in the daily post and in the weekly update
([outreach numbers](outreach-numbers.md)). An active campaign whose sender's daily
run isn't on shows "Nothing goes out" in place of the requests a day, with the reason on
hover, and resuming a campaign says the same in its confirmation. So does one whose sender
turned their LinkedIn sending off (`sending_off`): the run then queues and sends nothing.

"Sends from" and `list_campaigns`' `senders` offer the members who connected their LinkedIn
to the project (`linkedin_accounts`), the viewer first, each with the `linkedin` account they
connected. Two senders with one first name show that account beside the name ("Ege · Ege
Demir"). A member with no LinkedIn here isn't offered: a person with several Tin accounts on
a project would otherwise read as the same name several times.

A campaign's page has a description under its name, saved when the box loses focus
(`PATCH …/campaigns/{id}` with `description`). The numbers line beside the name says the
sending facts: "10 a day from Dec 19 · ends Apr 13" while the daily run is on (the end date
is the queued people divided by the sender's daily cap), or why nothing goes out (no daily
campaigns run, the run paused, not running or with no schedule, or the sender's LinkedIn
sending off). The People tab numbers the
queued people in the order they get a request (best fit first, then who joined first) and
shows Lead, "Company, title", Fit and Status; the day sits in the status hover. A person
leaves a campaign from their pane. "Preview as" sits beside Save under the sequence.

The list's rows and a campaign's page share one menu: Rename, Pause (Resume for a paused or
finished campaign) and Delete, which asks first. A campaign's People and Replies sort by
their columns in the browser, since the page holds all of them. Each person shows their
degree with the campaign's sender (`record_degrees.for_records`), or a teammate's where Tin
never read the sender's. The Sequence tab previews as the next lead due until someone else,
or nobody, is picked.

Where a lead stands (`queued`, `sent`, `replied`) is read, not stored: from the campaign's
connection request to them and the first message they wrote the sender afterwards in the
sender's stored inbox. A campaign lists everyone in it now, everyone it sent something to
wherever they are since, and whoever was closed or handed over from it. Someone who left says
why (Removed, In another campaign, Not accepted). Taking someone out never changes what was
sent.

### Campaigns that take a People tag

Before campaigns were rows, `outreach.linkedin_campaign` ran one People tag: a connection
request to everyone with the tag. Each of those is a campaign row under the same id as its
request batches (its saved workflow's id), named after its tag, with the tag kept on the row
and one connection request carrying the old note as its sequence (`campaigns.adopt`, on the
first run after 2.0.0). It is a campaign like the others: it can be renamed, paused, deleted,
given more steps and given leads by hand. The one difference is where its people come from:
code enrolls its tag's open people, best fit first then by tier tag, instead of the model
placing leads in it.

### Campaigns that take a rule

A campaign can carry a rule that says which leads its sender's daily run puts in it by itself
(`campaigns.checked_rule`, migrations 130 and 140):

| Part | Means | Default |
|---|---|---|
| `sources` | `profile_view`: viewed the sender's LinkedIn profile. `post_reaction`: reacted to or commented on one of the sender's LinkedIn posts, or one of the company page's whoever's LinkedIn read it, as [the engagers read](linkedin-engagers.md) found. `site_visit`: visited the site themselves (a colleague's company visit doesn't count). Any of them | none; required |
| `fit_min` | The lowest ICP fit | the fit Tin calls good (`people_icp.FIT_SHOWN`), read each run, so a rule that names none follows the scale fit is on |
| `daily` | How many people a run takes, 1 to 25 | 5 |

Each run takes the day's people first (`campaign_run.rule_people`): open leads on LinkedIn at
or over the fit who did what a source names, best fit first, then whoever did it last. The same
people are left out as for a tag: anyone in a campaign, anyone who was in this one, anyone a
member took out of a campaign, customers, and anyone the sender can't ask.

- **Not behind the other campaigns.** A rule's people don't wait for the room the sender's
  other campaigns left (`enroll_room`), which a long list keeps at none for weeks. The run takes
  `daily` less the people already in the campaign whose request is still to go
  (`rule_room`), so they don't pile up either.
- **Asked first.** The day's requests are queued with a rule's ahead of the rest
  (`rule_first`), so someone who looked yesterday is asked today. `daily` is therefore about how
  many requests the campaign sends a day, out of the sender's own daily limit, never on top of
  it: on a day the sender's line has no room (a limit, a pause, a slow week), nothing is queued
  and the campaign takes nobody more until its waiting people are asked.

With one connection request and no note as its sequence, this is the campaign that asks the
people who looked: "Takes profile viewers and site visitors with a fit of 70 or more, 5 a day",
as its page says. It is set with `rule` on `create_campaign` and `update_campaign` (`{}` takes it
away; the people in it stay), and there is no editor for it in the dashboard yet. A campaign
that takes a tag can't take a rule. Like a tag campaign it never finishes on its own, since
someone new can match any day. A visitor alert's own request
([RB2B](rb2b-webhook.md)) still goes at once; whoever was asked that way isn't asked again.

## Over MCP

Every tool calls the service the two screens use (`leads.Leads`), as the signed-in member, so
what an agent changes carries a member's lineage and no run undoes it.

| Tool | Does |
|---|---|
| `list_leads` | The Leads list with its filters, `sort`, and `columns` to pick what each row carries (id and name always; an unknown column is refused) |
| `get_lead` | The lead's pane: People's own person (fields with reasons, notes, timeline with visits) and under `lead` the status, stage, fit, intent, visit numbers, degrees and the campaign with its steps and messages, newest first |
| `update_leads` | Status with `close_reason` and `reason_text` (kept as the status's note), `campaign` (an id or `none`), `customer` |
| `add_to_campaign`, `remove_from_campaign` | Enroll leads in one campaign with a `reason`, or end their enrollments in that campaign only (`removed_by_member`) |
| `import_leads` | `add_people`'s matching for a list or a CSV in the project's Files, with `tags`, and optionally a `campaign` to enroll them in |
| `list_campaigns` | The Campaigns screen's rows, by `sender`, `status` or `query` |
| `get_campaign`, `create_campaign`, `update_campaign` | Read, make, rename, pause, resume, archive, change the `sender`, or set the `description` |
| `update_sequence` | Saves the whole sequence; with `preview_person_id` it fills the words for that person and saves nothing |
| `list_replies` | Who wrote back, across campaigns or in one, by `since` and the lead's `status` |

- **Bulk answers.** `update_leads`, `add_to_campaign` and `remove_from_campaign` take up to
  1,000 leads and answer `results` (each lead's line), `done`, `refused` and `counts`. Past
  the answer budget (about 250 leads) `results` lists only the leads a change was refused
  for; `counts` is always whole.
- **Customer.** `customer` writes People's own mark (`customer`, a member's value), closes the
  lead as `customer` and drops
  their waiting requests as People does. From here it also takes them out of their campaign
  (`removed_by_member`), since `enroll` refuses a customer.
- **Sender.** A campaign's sender changes only while it is paused and none of its requests or
  messages went out or waits under the sender it has (`leads.change_sender`). After that a
  reply lands in an inbox the new sender's run can't read, so the answer is a new campaign.
  Its people stay enrolled; the new sender's run leaves out anyone they can't reach.
- **Follow-ups.** `only_if_no_reply` is true on every follow-up, because a reply ends the
  enrollment, as does a message the sender writes the lead by hand. A follow-up sent with it false is refused, never saved as true; on the other
  kinds it means nothing.
- **CSV.** `import_leads(csv=...)` reads a file in Files of up to 1 MB and 1,000 rows. Its
  first row names the columns: `linkedin`, `linkedin_url`, `profile_url` or `url`; `email`;
  `name`; `company`; `title` or `position`; `headline`; `location`. Other columns are left
  out, and a row with no link and no email is skipped with its position.

## How a campaign sends

Campaigns are sent by `outreach.linkedin_campaign` ("Run your LinkedIn campaigns", 2.0.0):
one saved workflow per sender (`account`), daily by default, for all of that sender's active
campaign rows. A member saves it in My system or with `create_project_workflow`; the campaign
page says when its sender has none, or has it paused. A workflow saved before 2.0.0 for one
People tag keeps its schedule and is that sender's run too: its tag became a row, and it walks
every row of the account's. Nothing is sent for a paused campaign, and pausing one pulls its
requests and messages that haven't gone out.

The run is per sender, not per project, because it works in one member's LinkedIn session.

Each run, in order:

1. **Places leads.** A campaign that takes a People tag gets its tag's next people from code,
   an even share of the day's room each. The other open leads in no campaign, best fit
   first, are read by a model (`outreach.linkedin_campaign` route) with each campaign's name
   and words and each lead's fit, intent, degree with the sender and a mutual connection
   where Tin knows one; it puts each in one campaign or none, with a one-line reason. A
   campaign whose words use `{mutual_name}` takes only leads with a mutual to name. A lead
   the run placed who has had nothing yet is read again after the sender's campaigns change,
   and moves when another campaign fits clearly better (`moved`); a lead a member placed is
   never read again. Code refuses a customer, a lead who isn't open,
   one a member took out of a campaign, one the sender can neither ask nor is connected to,
   and a stranger in a campaign with no connection request. A lead left out is remembered
   (`campaign_passes`) and not asked about again until the sender's campaigns change or the
   lead does something. The model reads no IDs, links or emails. With no model configured
   nobody is placed; members and agents still enroll by hand.
2. **Queues connection requests** for leads whose next step is the request, each with the
   step's note filled for them by code, into the sender's own line. The sender's
   `social.linkedin_requests` run sends them in their hours under their caps
   ([connection requests](linkedin-requests.md)).
3. **Reads who accepted and who replied**: the sender's inbox, only threads with the
   campaigns' people.
4. **Settles replies.** A lead who wrote back leaves the campaign, and a model reads the
   thread: the lead is handed over, or closed (`dont_contact`, `lost`, `not_a_fit`) when the
   reply itself settles it. The enrollment ends as `handed_over` or `closed`. Anything code
   can't use hands the lead over. A lead the sender wrote to by hand since they joined (a
   message in their thread that isn't Tin's, by LinkedIn's message ID or by its words, and
   isn't the request's note) leaves the same way as `handed_over`, with no reading and the
   note "Messaged by hand on LinkedIn.", and nothing more of the sequence goes to them.
5. **Writes and sends the messages due**, one at a time under the account's message pacing
   ([LinkedIn messages](linkedin-messages.md)). A step's saved words are filled by code; when
   the campaign's "adapt each message" switch is on (`campaigns.personalize`), a model may
   rephrase them for the person from what Tin knows: name, title, company, location, why
   they fit, how they arrived, what they did lately, their degree and a mutual connection,
   and the thread (`campaign_run.lead_facts`). Its answer
   goes only if it is near the draft's length and adds no placeholder, link or web address;
   otherwise the saved words go. A message, the first one included, goes only when the inbox
   was read in the same run: until then Tin can't know they didn't reply or that the sender
   didn't write them. A lead Tin has no `{company}` (or other variable) for is skipped, with the reason in
   the report.
6. **Reports** to `people/linkedin-campaigns/` in Files, with the names behind each number, and
   posts the summary to the saved workflow's channels: one line for the whole days since the
   last finished run ("Fri Dec 11 to Sun Dec 13: 10 connection requests sent (2 outside a
   campaign), 3 accepted, ..."), a table of each campaign so far, and who wrote back with where
   each stands. A run counts up to yesterday, since today isn't over; replies run up to now, so
   a new one never waits a day. All counted by [outreach numbers](outreach-numbers.md); what
   the run itself did goes in the report only. With the project's
   [daily post](slack-client-messages.md) on, the summary isn't posted: the daily post carries it.

What a lead is due is derived each run (`campaigns.next_step`) from their request, the
messages they've had (`linkedin_messages.enrollment_id`) and the sender's stored inbox. It
counts messages, not step positions, so saving a sequence again never sends anyone a step
twice. A lead the sender is already connected to skips the request. A lead whose request LinkedIn refuses stays and is
[asked once more](linkedin-requests.md#when-linkedin-refuses-a-request) 22 days later. One it
refuses twice or doesn't show, or who declined, or whose request was withdrawn after three weeks,
leaves with `undeliverable`. Just before a message goes,
`linkedin_messages_store.reserve` checks the enrollment is still open, the campaign active and
the lead open. The send itself first reads the thread with the lead again, from when the run
began: anyone's message there since (a reply, or the sender's own) and nothing goes, so the
hours between the morning's inbox read and a message's turn leave no gap. A thread that can't
be read sends nothing and the message waits to be tried again
([LinkedIn messages](linkedin-messages.md#sending-one-message)).

**The week's target.** How many connection requests a sender's campaigns queue in a week is
the model's to set, once a week and again after LinkedIn limits or warns the account
(`campaign_run.target_of`). It reads the ceiling, last week's target, what went out, what is
unanswered, how many were accepted and the limits and warnings of the last four weeks. Code
holds the ceiling: the member's weekly cap, and half of it for a week after a warning. A limit
[holds sending](linkedin-requests.md#linkedins-own-weekly-limit) for seven days, so its half-pace
week starts when the hold ends, or when the member resumes sooner. With no model, or an answer code can't use, code's own rule stands in: half the cap
while too many requests sit unanswered (over 300, or over three weekly caps when that is more,
which is what stays open before Tin [withdraws](linkedin-requests.md#withdrawn-after-three-weeks)
them) or under 15% of last month's were accepted. Each day queues a seventh of the target,
weekends included. Limits, warnings, pauses, cap and target changes are
kept in `linkedin_sending_events`.

**Finished.** A campaign that had people, has nobody due or waiting for anything, saw nothing
go out or come in for 14 days and (when it takes a tag) has nobody left in its tag is marked
`finished` by the run. Resume starts it again.

**Visits between runs.** A sweep in the main process (`posthog_visits.refresh_loop`) reads
each project's open leads' PostHog visits about once a day, whether or not the project runs a
campaign; the campaigns run also reads them just before placing leads.

Temporal history holds counts, message IDs and waits; names, reasons and words stay in
Postgres and Files.
