# People records

A project's people records hold one lasting record per person the project knows. This is the
first slice of the records design (#435): Tin's own workflows write them, and members read them
in [Leads](leads-campaigns.md), which shows every person as a lead and opens
[the People panel](#the-people-view) for one. Custom fields, saved segments, a commit log and agent
copies (`pull_records`, `commit_record_changes`) come later.
`src/tin_lite/people_records.py` is the only writer.

Every person is also a lead with a status, and can be in a campaign: see
[Leads and Campaigns](leads-campaigns.md).

## Tables

| Table | Holds |
|---|---|
| `records` | One row per person, with a `type` (only `person` today) and where it first came from |
| `record_identifiers` | How a record is recognized: a LinkedIn member ID or profile slug, or an email, unique per project |
| `record_fields` | Field definitions: built-in today, custom later without a migration |
| `record_values` | One current value per record and field, with its lineage |
| `record_events` | The timeline: `reacted`, `commented`, `viewed`, `invited`, `accepted`, `withdrawn`, `visited`, and a lead's `status_changed` |
| `record_suppressions` | A hash of each identifier of a person the founder asked Tin to forget |
| `record_posthog` | The PostHog person and distinct ids of a person RB2B named, and when Tin last read all their visits |

## Recognizing a person

`email` is an address the person gave the project's product, read by
[visitor journeys](visitor-journeys.md) from their PostHog person. It is compared without case
and checked for shape. Anonymous visitors never get a record.

`linkedin_identifiers` reads a profile URL or URN:
- `/in/ACo…` and `urn:li:fsd_profile:ACo…` are LinkedIn's own profile ID (`linkedin_member`);
- any other `/in/<slug>` is the public slug (`linkedin_slug`), compared without case.

`upsert_person` returns the record that any of the given identifiers already names, or makes
one. It takes a per-project lock, so two reads of the same person never create two records.

When one read names two records (a slug on one, a member ID on the other), they merge:
- the older record survives, and the newer points at it with `merged_into`;
- identifiers move to the survivor;
- the survivor keeps its own values, and a field only the newer record had moves over;
- events stay where they were written, and reads count them under the survivor.

## Values

Each value records:
- who set it: a run's ID or a member's user ID (`set_by_kind` is `run` or `member`);
- when, and a one-line reason;
- the definition it was computed under, such as the ICP file's revision, so a changed
  definition can show old values as stale.

An empty value can still carry a reason, such as an ICP score the model couldn't support.
A run never replaces a value a member set. A write that changes nothing keeps the earlier
value and its time, unless the writer asks for a new time: the engagers run does when it scores
someone again after a note, so the score counts as newer than the note even when unchanged.

A member's value keeps the run's value it replaced in `previous`. `restore_run_values` puts
that value back ("Use Tin's score"); a member's value with no run value behind it is removed, so
the next run fills the field.

The built-in fields are:
- `name`, `headline` (text);
- `icp` (which named profile in the ICP file, or `none`);
- `icp_fit` (1 not a fit, 2 weak fit, 3 good fit, 4 strong fit; migration 086 turned the earlier
  0 to 1 scores into these by their bands) and `intent` (`hot`, `warm` or `cold`: how much
  interest they show now), both from the shared ICP rating (`people_rating`), each with its
  reason. Intent cools when read (`cooled_intent`): with nothing new from the person (a visit,
  reaction, comment or profile view), hot reads as warm after 7 days and anything as cold after
  30. The stored rating is unchanged; the panel says what Tin rated and since when it's quiet,
  and their next activity gets them rated again;
- `customer` (`yes` or `no`), which only members set;
- `web_tier` (`lead`, `new_user` or `user`: what they were on the site when visitor journeys last
  read them, with where they stopped as the reason) and `web_summary` (that run's one-line
  summary). A visitor journeys run sets `name` only when no other source has.
- `web_source` (`ad`, `organic`, `ai`, `social`, `referral` or `direct`): how their last visit
  arrived, from its UTM tags, ad click IDs and referrer, with the source as the reason
  ("Google Ads, keyword “epic data warehouse”").
- `phone`: the numbers ContactOut has on file for a good or strong lead, comma-separated, with
  their count as the reason (`lead_phones`, see [RB2B webhook](rb2b-webhook.md#phone-numbers-for-leads)).
  People's panel shows each as a call link.
- `engagement` (0 to 100): how much attention they are paying now, worked out in code from
  their visits and what they did on LinkedIn, with its parts as the reason ("active 20 ·
  visits 25 · buying 0 · depth 0 · recent 5"). See [Engagement](#engagement). No model sets
  it, and the rater doesn't read it.
- `company_staff` and `company_revenue` (numbers), `industry` and `company_owner` (text):
  their company as a source names it. RB2B's "Employee Count" fills `company_staff` (a
  range such as "11-50" is kept as its lower end, with RB2B's words as the reason) and its
  "Industry" fills `industry`, both with the visitor run's lineage and only where nothing
  is set yet. Nothing writes `company_revenue` or `company_owner` yet. The rater reads none
  of the four. `get_person` and `get_lead` return them under `fields`.

A person no source gave a company gets one from what Tin has (`records.fill_company`): their
headline's "Title at Company" or "Title @ Company" (the part before a `|`, `·` or `•`; not a
lowercase phrase, a long sentence or a placeholder like "Retired"), else a work email's domain.
It runs on any run's write of someone without a company, set by `people.company` with the
reason "From their headline" or "From their email address", and follows a changed headline. A
source that names the company replaces it, a member's is never replaced, and the LinkedIn
connections export still reads the profile of anyone whose position came only from a headline.
Name, headline, company, position and location are kept unescaped ("R&amp;D" reads "R&D").

## LinkedIn relationships

Whether someone is connected is each member's own: a person can be one teammate's connection
and a stranger to another. `record_relationships` holds one row per person and member
(`connected`, `pending` or `none`), with the run that read or changed it. An engagers run
writes its starter's, from each reaction's degree; a connection request writes its sender's.
A merge keeps the survivor's row for each member, else the newest. The `linkedin_relationship`
field from before is no longer written or read; migration 071 moved each run's value to the
member who started the run.

## Degree and who they know in common

`record_degrees` holds how far each member is from a person on LinkedIn: one row per person and
member with the degree (1, 2 or 3), the count of mutual connections and up to ten of them by
name (with their profile link when the read gave one and their record when they are in People).
`record_degrees.set_degree` is the only writer, and nothing reads LinkedIn for it: each row
comes from a read that already saw the degree.

| Source | Written by | What it says |
| --- | --- | --- |
| `connections_collect` | `connections.collect`, when it publishes | 2nd degree: the friend whose connections listed the person, then the names on their card |
| `rb2b_warm` | an RB2B run's warm-path search | 2nd degree: the found card's count and names |
| `linkedin_connections` | the connections export, and a person added from a connections list | 1st degree |
| `request_accepted` | an accepted connection request | 1st degree |
| `profile_read` | a reaction's or profile view's badge, a profile lookup, a request LinkedIn answered "already connected" | the degree it showed |
| `tag` | migration 120 and `record_degrees.from_tags`, once | the degree a hand-written tag named |

- A 1st degree mirrors `record_relationships`: `people_records.set_relationship` writes it with
  every `connected`, and removes it when a later read says the member is no longer connected.
- The newest read wins and an older one changes nothing. A read of the same degree that brings
  no count or no names keeps what an earlier read found; a changed degree drops them.
- A merge keeps, per member, the closer degree and then the newer read. Forgetting a person
  drops their rows and their name from other people's mutual connections.
- `connections.collect` writes each person it found to People with a name, headline and
  location, up to `RECORDED_PEOPLE` (1,000) a run, those with the most mutual connections
  first. They have no events, so nothing rates them. A collection that fails to reach People
  still delivers its files.
- Reads: `for_records` gives a page of people their degree and "via" (the campaign sender's
  row when one is given, else the closest across members), `for_record` every member's,
  `mutual_name` the first mutual connection of a sender and a lead, and `closest_sql` the SQL
  to filter or sort by. A teammate is named first, then a customer: "2nd · via Mark Metzgar
  and 11 others".

## Notes

`record_notes` holds what members write about a person: up to 2,000 characters each, with the
author and when. Only the author edits or deletes a note. A merge moves notes to the survivor.

The ICP rating sends a person's five newest notes with their fields and what they did, and the
instructions weigh a note above everything else. A note newer than a rating, or something new
the person did, makes the rating stale: the view marks it, and `unscored` picks the person up
again. A fit a member set is never sent to the model. Editing the ICP file doesn't: only a new
scorer version or another ICP file marks ratings old (`people_records.rubric`), so routine
edits never rate everyone again.

Fit weighs the person's role as much as their company: 4 is a named segment in a role that buys
or decides, 3 a role that buys, decides or shapes the decision at a company near the ICP, and the
right company in a role that does neither is 2. Judging an organisation with no person
(`rb2b_company`) keeps the earlier, company-only wording (`people_icp.ACCOUNT_MEANS`).

## Adding people and tags

A member brings people in over MCP with `add_people` (up to 1,000 a call), each by a LinkedIn
profile link (with or without https://, on a country subdomain, with a query; or an ACo… ID),
an email, or both, with name, headline, company, position, location and tags
(`people_records.add_person`). Someone already in People is matched on their link or email and
keeps what Tin has: only empty fields are filled, written as `people.import` ("import"), never
as the member's own. New people have the source `people.added` and are listed in All people;
nothing is rated or bought for them until they do something Tin sees. With `connections`, the
list is the member's own LinkedIn connections: the source is `people.import` (a bulk source, so
they go under Connections) and the member's relationship is `connected`.

`record_tags` holds the team's labels on people, such as the outreach group someone was added
in: up to 60 characters each, 20 per person, with who added each. `add_people` tags everyone in
the call; `tag_people` adds and removes tags. A merge joins both records' tags, forgetting
removes them, and `list_people` filters by one (`tag`) and searches them. People's panel shows
them as Tags, and its search matches them.

## Events

Events are only added. Each has an `event_key` that is unique per project: an engagement
keys on the post, the person and the kind, so reading the same post again adds nothing. A
profile view keys on the member, the person and the day, and a view seen again within the span
LinkedIn's "… ago" leaves open adds nothing either. A `visited` event keys on the person and the
run's window end date, so a retried or overlapping run adds one a day; it holds the summary,
where they stopped, the suggested action and a PostHog replay link. An event written to a record
that later merged counts under the survivor.

## The People view

The People list is off the dashboard's menu: [Leads](leads-campaigns.md) replaced it. The server
sends `/people` to `/leads` with its query, so `/people?project=…&person=…` links already sent
(RB2B digests, weekly updates, `list_people`'s link) open that person in Leads, and new links
point at `/leads`. The list's code stays in `people.js` for Tin's feature films, which open
`/people` on a demo world (`web/app-fixture.js`); its person panel is the one Leads and
Campaigns open for a lead. What follows describes the list as the films show it.

`/people` lists a project's people for its members (`src/tin_lite/static/people.js`, Paper
boards PEOPLE-A1, C1, C1b, E1–E3, N1 and N1b). It reads `GET /api/projects/{project_id}/people`
(`people_records.directory`), every person up to a 30,000 runaway guard, with the ICP file's
profiles; the page sorts, searches, segments and pages them, fifty at a time. Past the guard,
people with a score, a visit, a note or an event besides `connected` come first, so a member's
imported connections never push visitors out. `people_records.people` reads each part once for
the whole list (no per-person scans), so ten thousand connections list in about two seconds. The HTTP routes (`people_api.py`) and the MCP
tools share `people_service.People`.

A universe is a tag that starts `universe: `, such as `universe: Agency`: the group a CRM list
put the person in. One Universe tab, last in the row and shown only while someone has a universe,
lists everyone with one, imported connections included, with the universe in a Category column. It
opens sorted by universe. `list_people(tag=...)` and `connection_request_results(tag=...)` read
the same tag.

- **Grid:** name, company, headline, ICP, Fit, intent ("🔥 hot", "🌤 warm", "🧊 cold";
  sorted hot first, then people without one), came from and last touch. Notes live in the
  panel and in search. A visit's last touch is its day alone; the segment and Came from say what it was.
  - The name opens the person's LinkedIn profile in a new tab, when Tin knows it; the rest of
    the row opens them in the panel. The row is one keyboard stop (Enter or Space opens the
    person) and the name link the next. Beside the name: "customer", or the viewer's request on
    its way: "queued", then "invited oct 16".
  - The full grid names an ICP by its short label ("ICP 1"), with the heading on hover; beside
    the panel it reads in full.
  - Last touch is the latest event and who was behind it (Paper TEAM-A): "reacted to you",
    "reacted to Mira", "viewed you", "invited by Mira", "connected with you", "connected to
    Emre" (a teammate's own connection; "a teammate" without a name), "new connection of you"
    and "starred on GitHub";
    a visit is its day alone. LinkedIn gives no time for a reaction, so Last touch shows it on
    the post's date; intent cooling counts it from when Tin saw it. A profile view counts on
    the day LinkedIn's "3d ago" gives.
  - The segments are Visitors (anyone with a `visited` event or an "On the site" value, which
    includes people found for a visit only their company made), Hot (intent hot), Social
    (reacted, commented, viewed a member's profile, became a member's new connection or
    starred the project's repository), all
    people, Connections, ICP fit (3 or more) and not connected yet, plus Invited once a
    [connection request](linkedin-requests.md) went out and From ads. Visitors, Hot, Social and
    Connections show only when someone is in them.
  - Connections holds a member's LinkedIn connections brought in by a bulk import (the
    connections export workflow or a CSV, `records.BULK_SOURCES`) who haven't done anything Tin
    saw (a visit, a reaction, a comment, a profile view, a new connection, a star): `imported`
    on the directory. A new connection is someone who connected with the member after the
    connections export first read their list (a `new_connection` event, see
    [connections](linkedin-connections.md#new-connections)); everyone connected before then
    stays here.
    Every other segment, All people included, leaves them out, and Tin buys nothing for them
    (no phone lookup). Once one does something, they move out of Connections. The page opens on Visitors when anyone has visited, else on
    all people.
  - With the viewer's own LinkedIn reading on the project, a tick lane before the name lets
    them choose people to ask to connect (Paper REQ-A). Only people they can ask get a box:
    someone with a LinkedIn profile ID, not a customer, not their connection or invitee, and
    not asked by them before. Ticking lays a bar over the grid's pinned header row (PJ-A) with
    the schedule and "Send N requests", which queues them at once (see
    [connection requests](linkedin-requests.md)). When nobody on the list has a box, a line in
    the footer beside the count says why (REQ-A4): "Everyone on this list is already connected
    to you or invited". Neither moves the grid.
- **Score hover:** the reason, the rating ("4 · Strong fit"), the ICP and when it was set.
  - A score computed by an earlier version of the scoring, or under another ICP file path,
    reads "old": the view compares each value's rubric (`people_records.rubric`: the path and
    scorer version, not the file's words) with the current one, and the next run that rates
    people rates it again. Editing `strategy/ICP.md` marks nothing old. So does a score older
    than the person's newest note.
  - A member's fit reads "you" (or "team") beside the number, and the hover gives Tin's rating
    it replaced.
- **Person panel:** `GET …/people/{person_id}` adds the timeline, `position`, `location` and
  `way_in`. The address keeps the person (`?person=`), so a reload opens them again.
  - Under the headline: position, company and location, leaving out what the headline already
    says, and "Found for a company visit, not the actual visitor", in orange, for someone found
    at a company whose visit RB2B matched only to the company (`visited` events with `source: rb2b_company` and
    no visit of their own). The grid and the panel put a ? beside their name whose tip says the
    visit was the company's, not theirs.
  - **Way in:** the same 🤝 line the [RB2B Slack message](rb2b-webhook.md) uses, computed
    server-side with `warm_paths.known` and `line`: who on the team is connected to them, or
    knows someone at their company, by first name, "You" for the viewer, "Your team" without a
    name. A second-degree path kept on the person (`record_degrees`, else a past RB2B
    run's `{run_id}:rb2b:warm` receipt) shows when there's no direct connection. It reads People and receipts only, never
    LinkedIn, and only this project's members and runs. No path, no row.
  - From 1240px wide the grid narrows beside the panel; below that the panel floats over the grid,
    so opening someone moves nothing, and on a phone it fills the screen.
  - Each field says who set it: the workflow's short name ("engagers"), or "you" and
    "a teammate" for a member's value.
  - A reaction says whose post it was: the run read the LinkedIn of the member who started it.
  - The timeline and notes name teammates too (Paper TEAM-C): "Reacted to Mira's post",
    "Viewed Mira's profile", "Mira sent a connection request". Names are each teammate's first name from their Tin account
    (Clerk), read when the view is built; without one, "a teammate". The service turns member
    IDs into `who` ("you", a first name or "a teammate") before anything leaves Tin.
- **Correcting a person:** `PATCH …/people/{person_id}`.
  - `{"fit": {"rating": 3}}` sets the fit (1 to 4); Tin's profile and intent stay.
    `{"fit": null}` uses Tin's rating again.
  - `{"customer": true}` marks a customer. The panel says Tin leaves customers out of
    invitations and reach lists, which the sending phase must honour.
  - In the panel, the ICP fit and Customer values open a menu.
- **Notes:** `POST …/people/{person_id}/notes`, `PATCH` and `DELETE …/notes/{note_id}` for the
  author. The panel lists them between Fields and Timeline under a box to add one; ⌘/Ctrl+Enter
  saves.
- **Forget:** `DELETE …/people/{person_id}` runs `forget` after a confirmation in the panel's
  footer. The engagers list in Files drops the person at its next run. A person forgotten while
  a run scores them is skipped, not an error.

The menu shows People where the project is offered a workflow that finds people
(`social.linkedin_engagers` or `social.linkedin_profile_viewers`, both gated per project, or
`product.visitor_journeys`), and on `/people` itself. People a visitor journeys run named have an
"On the site" field (and are in Visitors); once any visit's source is known the grid adds a sortable
"Came from" column (descending reads ads first) and a "From ads" segment, and MCP's
`list_people` returns `came_from` and takes the `from_ads` segment. The grid's Headline shows their last visit's summary, the panel
shows their email, and a visit in the timeline lists the pages it read, each linking to the page
on the site with the time spent on it, then a link to its PostHog recording and the suggested next
step. RB2B visits kept before 2026-12-16 list their pages without times; a company visit from
then links its one page on the project's own site (the Start here plan's product address). MCP's `get_person` gives
the pages (path and seconds) of a person's three newest visits only. Any project
member can read, correct, annotate and forget the project's people; other users get 404.

MCP gives a member's coding agent the same: `list_people` (segments including `visitors` and
`hot`, a search over notes and companies, each row's `company`, `visited`, `company_visit` and
`way_in` from People),
`get_person`, `update_person` (a fit of 1 to 4, Tin's rating again, customer),
`add_person_note`, `delete_person_note` (the caller's own) and `forget_person`, which needs the
person's exact name.

## Engagement

`visit_engagement.engagement(events, now=, buying=)` is a pure function over a person's events
(`posthog_visits.events_of`). It answers the `score`, its `parts`, the `reason`, whether the
score was capped as a bot's, and the `numbers` a pane shows. The same events always give the
same number:

| Part | Points |
|---|---|
| Active time, up to 40 | 10 s 0, 30 s 12, 1 min 22, 2 min 30, 5 min 40, on a log scale between. In a visit whose recording shows more than 10 s of activity, a third of the time its pages were open (at most ten minutes of it) counts where that is more |
| Separate visits, up to 25 | 2 visits 12, 3 or 4 visits 20, 5 or more 25 |
| Buying pages, up to 20 | One 12; two or more, or a contact page, 20 |
| Depth, up to 10 | 75% scroll on any page 5; three pages in one visit 5 |
| Seen in the last 14 days | 5 |
| LinkedIn, last 30 days, each kind once | Replied 30, commented 15, viewed a member's profile 10, reacted 5 |

Visits count for 90 days. The total stops at 100, and at 5 when the recordings show no mouse or
key activity and under 10 s of activity in all. A visit that was only their company's counts
for nothing. Without session recordings a project's visits add no active time.

A visit's active time is one number, `active_seconds` on its `visited` event, from PostHog's
recording. The visit's summary words never carry a time (migration 122 moved the times that
visits kept before 2026-12-18 had only in their words into that number), so the timeline, the
Visits section and Engagement show the same seconds.

The pane's numbers: `active_seconds` and `open_seconds` (sums over the visits),
`pages_read` and `pages_read_to_end` (scrolled 90% or more), `buying_pages`, `visits` and
`last_visit`.

Buying pages are `/pricing`, `/demo`, `/contact`, `/book` and `/signup`: the path, anything
under it, or the same word with more after a hyphen (`/book-a-demo`). A project names its own
in `strategy/buying-pages.md`, one path a line; `posthog_visits.buying_pages` reads it.

### Where the numbers come from

Each `visited` event of a session PostHog has keeps `session_id`, `open_seconds`,
`active_seconds`, `clicks`, `keys`, `mouse` (the recording's activity, null with no recording),
`city`, `region`, `country`, `device` and `browser`, and each of its `stops` a `scroll`
percentage where PostHog measured one. People's panel shows a visit's place, device and times
under its pages.

`posthog_visits.read_person` reads every visit of a person: the session RB2B matched carries
their PostHog ids, kept in `record_posthog` (off the timeline: a distinct id can be an
address), and with them Tin lists their sessions of the last 90 days and reads each one's page
views and recording. One session is one event. A session already kept is found by its
`session_id`, by its recording's link, or, for an RB2B visit kept before sessions were, by
RB2B's time falling inside the session, and its numbers are updated in place; any other is
added under `posthog:<session id>` with `source: posthog`. When RB2B later names a session
the refresh already kept, RB2B's event replaces that one. A visit PostHog has no session for
stays as RB2B left it.

The RB2B run does this in its enrich step and then writes `engagement`
(`posthog_visits.score`, written as `people.engagement`). `posthog_visits.refresh_project`
does the same for a project's open leads that have PostHog ids, the longest unread first, up
to 200 people or eight minutes a run, so the number moves when they come back and RB2B
doesn't fire, and falls as visits age. It is registered as the `people_engagement_refresh`
activity (`{project_id, run_id?}` in, counts out) and no workflow calls it yet. A refresh
reads a session again only when it has no numbers yet or ended within an hour of the last
read; a person with nothing new costs one query.

Every read is bounded HogQL through the project's connection. A query PostHog refuses leaves
what Tin has: the recording query has its own try, so a visit keeps its pages without it.

## Forgetting and deletion

`forget` deletes the person and every record merged into them, with their values, events,
notes, identifiers and PostHog ids. It keeps a SHA-256 of each identifier, salted with the project ID, so the next
read refuses them; `upsert_person` returns `None` for that person. Forgetting is per project.

Deleting a project purges all eight tables (`purge_project_data`).
`tests/test_project_purge.py` fails if a new table that holds project data is missing from
the purge.
