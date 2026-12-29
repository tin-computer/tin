# Campaigns UX, December 2026

Mocks: [Paper, "Campaigns UX fixes · Dec 18"](https://app.paper.design/file/01M51DS1DKSE5ZJYMD8ZP91BWW/Pa1I)
(file "Tin clientwork"). Frames: "1 · Campaigns list", "2 · Campaign page · People",
"3 · Campaign page · Sequence", "4 · Leads · compact table, panel open", "5 · Person panel".
Other versions Emre looked at sit on the page "Campaigns UX · alternatives".

Emre wrote these notes on Dec 18 while using Campaigns and Leads. This branch has one
commit per note, in the order below. Each section says where the change is, what Emre said,
what the commit does, the files it touches, its Paper frame, and how to check it.

The pictures are in `docs/campaigns-ux/`. `paper-*.png` are the Paper frames. `before-*.png`
(main) and `after-*.png` (this branch) come from the Playwright fixture in
`web/leads.browser.test.js` and `web/app-fixture.js`. All the people in them are synthetic.

| Screen | Paper | Before | After |
|---|---|---|---|
| Campaigns list | `paper-1-campaigns-list.png` | `before-campaigns-list.png` | `after-campaigns-list.png` |
| Campaign page, People | `paper-2-campaign-people.png` | `before-campaign-people.png` | `after-campaign-people.png` |
| Campaign page, Sequence | `paper-3-campaign-sequence.png` | `before-campaign-sequence.png` | `after-campaign-sequence.png` |
| Leads, panel open | `paper-4-leads-panel-open.png` | `before-leads-panel.png` | `after-leads-panel.png` |
| Leads list | `paper-4-leads-panel-open.png` | `before-leads-list.png` | `after-leads-list.png` |
| Person panel | `paper-5-person-panel.png` | `before-leads-panel.png` | `after-leads-panel.png` |

## 15. Cruvo's Campaigns list takes about 25 seconds

- Where: the Campaigns list, `GET /api/projects/{id}/campaigns`.
- Emre: "when i try to open cruvo campaigns, it gets stuck", then "it opened, but it is so slow".
- What changes: the list ran the campaign page's people query once per campaign. Each run
  matched every enrollment's reply thread with `lower()` on both sides of the slug, over the
  whole inbox. `campaigns.people_of` now reads the people of every listed campaign in one
  query: it finds each sender's threads once, then matches by member id or by slug. Migration
  125 adds an index on `record_identifiers (project_id, kind, lower(value))`.
  `Leads.replies()` uses the same query. The send path and the campaign page keep the old
  query.
- Numbers stay the same: `test_the_campaigns_list_counts_as_each_campaign_s_page_does`
  checks that every list row equals its campaign page. `tests/bench_campaigns_list.py`
  seeds a Cruvo-sized project. On it the old path took 40.6s without the index and 21.3s with
  it. The new query took 0.64s, with identical numbers.
- Files: `src/tin_lite/campaigns.py`, `src/tin_lite/leads.py`,
  `migrations/125_record_identifiers_lower.sql`, `tests/test_leads.py`,
  `tests/bench_campaigns_list.py`.
- Paper: none.
- Check: open Campaigns on Cruvo once this is on staging, or run
  `uv run pytest tests/bench_campaigns_list.py -s` against a test database.

## 1. Show the sequence as icons

- Where: Campaigns list.
- Emre: "maybe we can just have an iconography that shows the connect, no note, or connect +
  2 notes", and in Paper: "make the sequence connect icon + 2 (with number). that's pretty
  clear." Only on the list: "no need to show the sequence iconography here" (campaign page).
- What changes: a Sequence column. A person-plus icon for a request, the same icon with a
  speech mark for a request with a note, a speech bubble for a campaign that opens with a
  message, and "+2" for two more messages. The hover and the screen reader say it in words
  ("Connect with a note, then 2 messages"). The API adds `sequence` to each list row. The
  naming rule in this note goes to Alp as a setup rule, so this branch leaves it out.
- Files: `src/tin_lite/campaigns.py` (`shape`, `shapes`), `src/tin_lite/leads.py`,
  `src/tin_lite/static/campaigns.js`, `src/tin_lite/static/leads.css`.
- Paper: "1 · Campaigns list".
- Check: the Sequence column on the list; `after-campaigns-list.png`.

## 8. Show how many requests a campaign may send

- Where: Campaigns list.
- Emre: "we also need a number on the campaigns tab that shows how many connection requests
  that campaign is allowed to send."
- What changes: a "Requests a day" column with the sender's `daily_cap` from
  `linkedin_sending`. It shows only for a campaign whose first step is a connection request.
  The API adds `daily_cap` to each row.
- Files: `src/tin_lite/leads.py`, `src/tin_lite/static/campaigns.js`,
  `src/tin_lite/static/leads.css`, `tests/test_leads.py`.
- Paper: "1 · Campaigns list".
- Check: the column on the list; a message-only campaign leaves it empty.

## 7. A campaign with nobody in it

- Where: Campaigns list.
- Emre: "we need campaigns to be created, even without people, so we can discuss whether
  that's the right plan", and on the mock: "no need to say \"draft\" here".
- What changes: a campaign could already be made with nobody in it, from the screen, the API
  and MCP. Its row read "0 of 0" with an empty bar. It now reads "No people yet".
- Files: `src/tin_lite/static/campaigns.js`, `src/tin_lite/static/leads.css`.
- Paper: "1 · Campaigns list" (Ege's campaign).
- Check: "Ege's 2nd degree" in `after-campaigns-list.png`.

## 2. A description for each campaign

- Where: a campaign's page, under the title.
- Emre: "each campaign should have a description section in its detail page where the one
  who created the campaign can enter more context."
- What changes: migration 126 adds `campaigns.description` (up to 2,000 characters). The
  page shows a box with "Add a description" and saves it when the box loses focus.
  `PATCH …/campaigns/{id}` and the MCP tool `update_campaign` take `description`;
  `get_campaign` returns it. This is the one new field in the branch.
- Files: `migrations/126_campaign_description.sql`, `src/tin_lite/campaigns.py`,
  `src/tin_lite/leads.py`, `src/tin_lite/leads_api.py`, `src/tin_lite/mcp_server.py`,
  `src/tin_lite/static/campaigns.js`, `src/tin_lite/static/leads.css`, `tests/test_leads.py`.
- Paper: "2 · Campaign page · People".
- Check: type in the box, click elsewhere, reload.

## 6 and 13. The sending facts on the numbers line, with the end date

- Where: a campaign's page, the grey box under the title.
- Emre: "whats this explanation supposed to be?", and on the fix: "those things should be
  generative ux. if there is important data, lets add it somewhere where it makes sense."
  On size: "most campaigns should be things that will take max 1 month."
- What changes: the grey box is gone. The numbers line beside the name ends with the pace:
  "10 a day from Dec 19 · ends Apr 13". The end date is the first run day plus the queued
  people divided by the sender's daily cap. It shows only while the campaign and its daily
  run are on and the first step is a connection request. When nothing goes out, the line
  says why in a few words: the sender has no daily campaigns run, or the run is paused,
  isn't running or has no schedule. A hover says how to fix it. A tag campaign adds "takes
  everyone tagged …". From note 13 only the end date is in: no warning and no limit. The
  campaign size rule goes to Alp as a setup rule.
- Files: `src/tin_lite/leads.py` (`_pace`), `src/tin_lite/static/campaigns.js`,
  `src/tin_lite/static/leads.css`, `tests/test_leads.py`.
- Paper: "2 · Campaign page · People".
- Check: `test_a_campaign_s_header_says_its_pace_and_when_the_last_request_goes` (1,151
  people at 10 a day from Dec 19 end on Apr 13); the line in `after-campaign-people.png`.

## 3. Line up the People table, with company and title

- Where: a campaign's page, People tab.
- Emre: "columns start off misaligned on the left. the name column blocks the company name",
  and "we need to see both company and the role."
- What changes: the Lead column was sticky 38px from the left, room meant for the Leads
  page's checkbox column. The campaign table has no checkbox, so Lead covered Company. It now
  sticks at 0. Company and title share one cell, "Paywise, Founder", with the title in grey.
  The Date column moved into the status hover ("Sent · Dec 12") to make room.
- Files: `src/tin_lite/static/campaigns.js`, `src/tin_lite/static/leads.css`,
  `web/leads.browser.test.js`.
- Paper: "2 · Campaign page · People".
- Check: `after-campaign-people.png` against `before-campaign-people.png`.

## 4. Number who gets a request first

- Where: a campaign's page, People tab.
- Emre: "we also need to see the order they will be sent a request in."
- What changes: a "#" column numbers the queued people in send order: best fit first, then
  who joined first. People already sent or done have no number. The column sorts.
- Files: `src/tin_lite/leads.py` (`_send_order`), `src/tin_lite/static/campaigns.js`,
  `src/tin_lite/static/leads.css`, `tests/test_leads.py`, `web/leads.browser.test.js`.
- Paper: "2 · Campaign page · People".
- Check: `test_the_send_order_is_best_fit_first_then_who_joined_first`.

## 16. No "remove from campaign" button on People rows

- Where: a campaign's page, People tab.
- Emre: "lets remove the \"remove from campaign\" hover icon button."
- What changes: the button and its handler are gone. A lead still leaves a campaign from the
  Leads row, from the lead's panel ("No campaign"), and over MCP (`remove_from_campaign`).
- Files: `src/tin_lite/static/campaigns.js`, `src/tin_lite/static/leads.css`,
  `web/leads.browser.test.js`.
- Paper: "2 · Campaign page · People".
- Check: hover a row on People.

## 5. "Preview as" beside Save

- Where: a campaign's page, Sequence tab.
- Emre: "this should be to the left of the Save button", "so that the sequence and replies
  tabs are parallel".
- What changes: "Preview as" moved from above the steps to the row under them, left of Save.
  The steps now start at the same height as the Replies table.
- Files: `src/tin_lite/static/campaigns.js`, `src/tin_lite/static/leads.css`,
  `web/leads.browser.test.js`.
- Paper: "3 · Campaign page · Sequence".
- Check: `after-campaign-sequence.png`.

## 12. Filter first, search at the far right

- Where: Leads toolbar.
- Emre: "on leads, make filter the first button and more apparent. move search to right most."
- What changes: a dark "+ Filter" button comes first, then the filters it set, Group by and
  Columns, with search at the far right.
- Files: `src/tin_lite/static/leads.js`, `src/tin_lite/static/leads.css`,
  `web/leads.browser.test.js`.
- Paper: "4 · Leads · compact table, panel open".
- Check: `after-leads-list.png`.

## 10. The Leads toolbar stays on one row when a panel opens

- Where: Leads, with a lead's panel open.
- Emre: "when the side panel opens, group by and columns should try to squeeze in the same
  row so that the elements below them dont jump because a new ui row is created above."
- What changes: the toolbar doesn't wrap. The search box gets narrower first, down to 64px.
  Below 520px of list width the toolbar wraps again, so nothing gets cut off.
- Files: `src/tin_lite/static/leads.css`, `web/leads.browser.test.js` (a 1280px window
  with the panel open; the test failed before the CSS change).
- Paper: "4 · Leads · compact table, panel open".
- Check: open a lead at 1280px wide; `after-leads-panel.png`.

## 14. Group by added date

- Where: Leads, Group by menu.
- Emre: "lets also allow group by: added date."
- What changes: "Added date" in the menu and `group=added` in the API. Leads group by the
  UTC day they were added, newest day first, under "Added Oct 15".
- Files: `src/tin_lite/leads.py`, `src/tin_lite/static/leads.js`, `tests/test_leads.py`,
  `web/leads.browser.test.js`.
- Paper: none.
- Check: pick Group by, then Added date.

## 17. Icons in table headers, compact Leads rows

- Where: Leads and Campaigns tables.
- Emre: "in general it is hard to read these pages, they are too flat", "can i see some mocks
  where we use more icons in table header and/or other areas", "maybe the leads should be a
  more compactly-designed table".
- What changes: each column name in Leads, the Campaigns list and a campaign's People and
  Replies has a small icon beside it ("#" has none). Leads rows are 32px with 13px text
  instead of 44px and 14px. The row with the panel open was already grey; a test now checks
  it. The Leads page keeps Company and Title as two columns. The mock merges them, but the
  brief says to keep every column the live page has.
- Files: `src/tin_lite/static/leads.js` (`headIcon`), `src/tin_lite/static/campaigns.js`,
  `src/tin_lite/static/leads.css`, `web/leads.browser.test.js`.
- Paper: "1 · Campaigns list", "2 · Campaign page · People", "4 · Leads · compact table,
  panel open".
- Check: `after-leads-list.png`, `after-campaigns-list.png`.

## 11. The person panel: who they are first

- Where: the panel that opens on a lead, from Leads or a campaign.
- Emre: "the whole person detail side panel seems sooo messy", "and there is no good
  hierarchy", "i first want to learn more about the person. i want to understand who they
  are", "and then, i want to understand their history", "the openness should be a status
  circle to the left of their name", "keep the linkedin link to the right of this name", and
  "dont introduce new fields while designing the person detail page."
- What changes, with today's fields only:
  - The status is the Leads table's circle, left of the name. Clicking it opens the
    statuses; closing still asks for a reason.
  - LinkedIn and the degree stay right of the name, so the "Open on LinkedIn" link under it
    goes.
  - Under the name: title at company (company in bold), the headline in two grey lines,
    then the location.
  - The connection and the source share one small line ("Jake 2nd · via Mark Metzgar ·
    Source: Website visitors"). Before, they took three lines.
  - The body reads Fit, Campaign, Messages, Notes, Timeline, then Engagement score, Visits
    and Fields.
  - People's own panel doesn't change.
- Left for later: the frame shows fit as a bar in the header and the visits inside the
  timeline. Both change how the sections work, not only their order, so they wait for a
  separate change. The Fields section still repeats the LinkedIn relationship and Way in,
  because the brief says to cut nothing.
- Files: `src/tin_lite/static/people.js`, `src/tin_lite/static/people.css`,
  `src/tin_lite/static/leads.js`, `src/tin_lite/static/leads.css`,
  `web/leads.browser.test.js`.
- Paper: "5 · Person panel".
- Check: `after-leads-panel.png` against `paper-5-person-panel.png`.

## How the screens compare with Paper

| Screen | Paper asks | On screen | Gap |
|---|---|---|---|
| Campaigns list | Sequence icons, sender chip, requests a day, "No people yet", icons in headers | All of these | Paper shows "–" for no Accepted or Replied numbers; the list leaves them empty |
| Campaign People | "#", Lead, "Company, title", Fit, Status; description box; pace with end date | All of these | Fit is a plain 1 to 4 number, not the "8/10" bar (see below). Paper puts the end date in red; the branch keeps it grey, since there is no limit |
| Campaign Sequence | "Preview as" left of Save | Yes | None |
| Leads, panel open | Filter first, search last, one row, compact rows, grey selected row | Yes | Paper merges Company and Title; the branch keeps both columns. Paper drops the checkbox column; the branch keeps it |
| Person panel | Status circle, LinkedIn right of the name, role, headline, fit, campaign, notes, timeline | Yes, with Fit, Campaign and Messages as sections above Notes | Fit bar in the header and visits inside the timeline are left for later |

## Not built: fit out of 10

Notes 9 and 19 are spec only. Fit is `record_values.icp_fit`, a number from 1 to 4
(`people_icp.RATINGS`), and the tables show it as a plain number. A project's ICP file can
hold up to 12 profiles, and each person gets one. The mocks draw fit as a bar out of 10.
This branch leaves fit as it is. (Later in December fit moved to 0 to 100 and intent to a number
of its own; see [People records](people-records.md#fit). The rest of this page describes the
screens as they were then.)

## Open for Ege

The branch `feat/linkedin-campaign-daily-limit` isn't merged. It gives each campaign its own
share of the sender's daily requests. Until it lands, "Requests a day" and the end date use
the sender's daily cap.

## Follow-up (Dec 21): what #744 left short of the frames

Emre compared the live screens with the frames after #744 shipped. Five things didn't match,
and one button he asked to remove was still on Leads rows. Each is one commit on
`feat/campaigns-ux-followup`. The end date in red (note 13) stays out at Emre's call, and fit
stays on its 1 to 4 scale.

| Note | What was live | What the commit does | Paper |
|---|---|---|---|
| 5 | On a real campaign, "Preview as" took a full-width row and Save went below it: a select is as wide as its longest name | The select keeps a set width; the foot stays one row with Save at the right. The browser test now lists a long name | 3 |
| 2 | The description box counted line breaks only, so a long text hid behind a scrollbar | The box grows with its text, wrapped lines included | 2 |
| 17 | Leads had Title and Company as two columns | One "Company, title" column, the title in grey, from the same helper as a campaign's People | 4 |
| 17 | Fit was a bare number | A 40px bar filled by the rating out of 4, darker the stronger the fit, with the number; the same in Leads, a campaign's People and the lead panel | 2, 4, 5 |
| 16 | Leads rows still had the hover "remove from campaign" button | Gone, with its handler and styles. A lead leaves a campaign through the Campaign column's "No campaign" | — |
| 11 | #744 only reordered the lead panel | The whole frame: header card (status circle, large name, "LinkedIn ↗" and degree, title at company, headline, fit bar with ICP, campaign pill), Notes as yellow cards, one Timeline with visits, pages and recording inside. The Fit, Campaign, Messages, Engagement score, Visits and Fields sections, the "You 1st · Source" line and the "added … by …" footer are gone. People's own panel is unchanged | 5 |

Pictures: `followup-person-panel.png`, `followup-leads-list.png`, `followup-campaign-people.png`
and `followup-campaign-sequence.png` in `docs/campaigns-ux/`, from the same fixture.

Facts frame 5 has no place for, as Emre decided after seeing the panel (one more commit):

- The next planned message is the Timeline's first row, grey with a hollow dot: "Planned ·
  Message after accept" (or "Follow-up message") with its day. Only while one is planned; its
  words show on hover.
- Intent follows the ICP in the fit row, "· 🔥 hot" or "· 🌤 warm". Cold or unset shows nothing.
- "Customer" is a light green chip on the campaign pill's row, only for a customer.
- Tags are small grey chips on that row after the pill and Customer, wrapping when many.
- The email line is gone from the header.

Still only elsewhere: phone numbers (People's own panel), campaign step days (the Sequence tab)
and the engagement score's breakdown (the Leads "Engagement score" column and its hover). Sent
and received messages show their words in the timeline.

The panel shot gives Ana a headline, fit, an ICP, hot intent, the customer flag, two tags, a
note and a planned message, so every part shows.
