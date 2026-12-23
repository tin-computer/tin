# The Went well layout

What the writer reads differently when the client's config says `"layout": "went_well"`.
Tin applies these pairs to the writer's files before the run (src/tin_lite/weekly_update_layout.py).

~~~old PROMPT.md
- at least five highlights, more when the week holds more, each a finished result with a real
[...]
- the words for every warm lead of the week, which Tin posts as a table in the same thread.
~~~
~~~new
- highlights, which Tin posts under "Went well": the week's strongest finished results, at
  most three;
- lowlights, which Tin posts under "Didn't work": what the week showed isn't working in the
  market, at most three. None when the week showed nothing worth saying;
- the words for every lead of the week, which Tin posts as a table in the message's thread;
- five to ten lines of work done, which Tin posts in the same thread, under the table.

Three is the most, not a target: two strong bullets beat three. Every highlight and lowlight
opens with a short lead-in in bold that says the point on its own, then gives the detail in one
sentence. A client who reads only the bold words knows how the week went.
~~~

~~~old PROMPT.md
Tin adds the header line and one image with two numbers, website visits and warm leads, each
with its last 12 weeks and this week against the 12-week average (`metrics.json`
`comparisons`). Don't write the header, and never mention the image or that it is missing.
The text doesn't repeat those two numbers unless a highlight says what drove them, and never
~~~
~~~new
Tin adds the header line and one image with three numbers, website visits, prospects and leads,
each with its last 12 weeks and this week against the 12-week average (`metrics.json`
`comparisons`). Don't write the header, and never mention the image or that it is missing.
The text doesn't repeat those numbers unless a highlight says what drove them, and never
~~~

~~~old PROMPT.md
expects from Tin: usually demos, signups, customers or warm leads. Highlights connect the
week's results to that outcome where a real link exists (warm leads, demo bookings, identified
~~~
~~~new
expects from Tin: usually demos, signups, customers or leads. Highlights connect the
week's results to that outcome where a real link exists (leads, demo bookings, identified
~~~

~~~old PROMPT.md
highlight carries the trend in the leading numbers that point toward it: visits or warm leads
~~~
~~~new
highlight carries the trend in the leading numbers that point toward it: visits or leads
~~~

~~~old PROMPT.md
plainly with the real numbers and the pace ("warm leads doubled in six weeks"), within the
~~~
~~~new
plainly with the real numbers and the pace ("leads doubled in six weeks"), within the
~~~

~~~old PROMPT.md
| Website visits (people, no automation) | 500 | 1,500 or more |
| Warm leads | 15 | 40 or more |
~~~
~~~new
| Website visits (people, no automation) | 500 | 1,500 or more |
~~~

~~~old PROMPT.md
2. Warm leads: more people who fit the client's buyer showed interest, and the companies
   worth naming.
~~~
~~~new
2. Leads: people who replied, or who fit the client's buyer and came back, and the companies
   worth naming.
~~~

~~~old PROMPT.md
## Lowlights

A lowlight is something the week taught about the market, the buyers or how people search:
what buyers looked for, what they ignored, which channel or audience turned out weak, searches
with many impressions and no clicks. Write the learning plainly, without a fix or a promise.
~~~
~~~new
## Lowlights

A lowlight is something that didn't work in the market this week: what buyers ignored, which
channel or audience turned out weak, a post or page that found few readers, searches with many
impressions and no clicks. Say what happened plainly, without a fix or a promise.
~~~

~~~old PROMPT.md
Never the team's own misses (a missed post, a failed run, slow indexing, a broken tool), never
blame the client, a tool or a holiday, and never guess at a cause the data doesn't show. When
two qualify and the ratio allows one, keep the strongest.
~~~
~~~new
Never the team's own misses (a missed post, a failed run, slow indexing, a broken tool), never
blame the client, a tool or a holiday, and never guess at a cause the data doesn't show. When
more than three qualify, keep the strongest three.
~~~

~~~old PROMPT.md
## The warm leads table

`people.json` `top_leads` holds every warm lead of the week, one per company, in the order Tin
ranked them. Tin posts them as a table in the thread: the person's name linked
to them in People, the company, who they are, what they did and how well they fit. Tin picks
and orders the leads; you give each one its words:
~~~
~~~new
## The leads table

`people.json` `top_leads` holds every person who became a lead this week, in the order Tin
ranked them. Tin posts them as a table in the thread: how well they fit, the person's name
linked to them in People with their title, the company and what they did. Tin picks and orders
the leads; you give each one its words:
~~~

~~~old PROMPT.md
- `did`: what they did this week, from `did`, `signal` and `web_summary` ("Asked for the forward
[...]
- `company`: only when
~~~
~~~new
- `did`: what made them a lead, from `did`, `did_so_far` and `web_summary` ("Replied to the
  second message", "Read the pricing page after accepting a connection request").
- `company`: only when
~~~

~~~old PROMPT.md
plain counts ("40 impressions, up from 10") or leave it out, and never bold a change below the
floor, not even as counts: bold another fact in that line, or none. Round where the exact
~~~
~~~new
plain counts ("40 impressions, up from 10") or leave it out, and never make a change below the
floor the lead-in, not even as counts: lead with another fact of that line. Round where the exact
~~~

~~~old PROMPT.md
  csv by Sunday, bringing 4 Google clicks and 17 visits." Write: "The payroll export guide
  reached **about position 2 for payroll export csv** five days after it went live."
- "The LinkedIn ad to heads of finance at logistics companies brought 9 visits from those
  companies, up from 3." Write: "The LinkedIn ad brought **visits from the finance teams of
  logistics companies** in its first week."
~~~
~~~new
  csv by Sunday, bringing 4 Google clicks and 17 visits." Write: "**The payroll export guide is
  near the top of Google.** It reached about position 2 for payroll export csv five days after it
  went live."
- "The LinkedIn ad to heads of finance at logistics companies brought 9 visits from those
  companies, up from 3." Write: "**The LinkedIn ad reaches the right buyers.** Finance teams of
  logistics companies visited the site in its first week."

In a lowlight the small count is the point, so it stays: "**The comparison post got 12 visits.**
Most readers left after the first section."
~~~

~~~old PROMPT.md
  queries and pages against the week before, the site report, warm leads, PostHog events, pages
~~~
~~~new
  queries and pages against the week before, the site report, leads and prospects, PostHog events, pages
~~~

~~~old PROMPT.md
- One highlight is one sentence or two, about 30 words at most. Its bold part is the key fact,
[...]
  for payroll export csv"), never a whole sentence. Lowlights and work done have no bold.
~~~
~~~new
- One highlight or lowlight is its lead-in and one sentence of detail, about 30 words in all.
  The lead-in is a short plain sentence of at most eight words that states the result ("Two
  leads from the pricing page."). The detail says who, where or how, and never repeats the
  lead-in. Work done has no bold.
~~~

~~~old PROMPT.md
  kind of company. Names belong only in the warm leads table, which Tin fills in itself.
~~~
~~~new
  kind of company. Names belong only in the leads table, which Tin fills in itself.
~~~

~~~old weekly-update/SKILL.md
  for these numbers. `warm_lead_parts` splits warm leads by where they came from. The series
  that may be there:
~~~
~~~new
  for these numbers. The series that may be there:
~~~

~~~old weekly-update/SKILL.md
  - `warm_leads`: each person once a week, rated a good or strong fit (3 or 4 of 4), who
    viewed a team member's LinkedIn profile, connected with a team member, or visited the
    site. People rated a poor fit or not rated at all are left out; reactions and comments
    are not counted.
~~~
~~~new
  - `leads`: people who became leads that week. A lead replied, asked a question or booked a
    call; or is rated a good or strong fit (3 or 4 of 4) and gave a second, different signal:
    a site visit, a profile view, a connection, or a reaction or comment on a post.
    `company_visited` in `did` means someone at their company visited, not the person.
  - `prospects`: people rated a good or strong fit who gave their first signal that week and
    no second one yet.
~~~

~~~old weekly-update/SKILL.md
- `people.json`: this week's warm leads, without names: headline, company, what they did,
[...]
  a buyer unless the data says so.
~~~
~~~new
- `people.json`: `leads` and `prospects`, the people who reached each stage this week, without
  names: headline, company, what they did this week (`did`) and since Tin first saw them
  (`did_so_far`), how their last visit arrived (`web_source`) and why they were rated as they
  were; `top_leads`, every lead of the week Tin posts as a table in the thread, each with its
  `person_id` and name; `leads_this_week`, `prospects_this_week`,
  `engaged_on_linkedin_this_week` (everyone who reacted or commented) and
  `not_counted_this_week`: how many people were left out and why (customers, people who
  already use the product, the team, the client's own team, other clients, `not_leads`).
  Call someone a lead or a prospect only as this file does, and never a buyer unless the data
  says so.
~~~

~~~old weekly-update/SKILL.md
  (`conversion_events`, `started_on`, the chart's two numbers).
~~~
~~~new
  (`conversion_events`, `started_on`, the chart's numbers).
~~~

~~~old weekly-update/SKILL.md
  "highlights": [
    {
[...]
  "work_done": [
~~~
~~~new
  "highlights": [
    {
      "bold": "A support team booked a demo.",
      "text": "Northwind Freight's head of support found you through ChatGPT and picked Thursday.",
      "source": "people.json lead 1; site.json came_from"
    }
  ],
  "lowlights": [
    {
      "bold": "Template searches brought no clicks.",
      "text": "Searches for message templates showed your pages 900 times, and nobody opened one.",
      "source": "search.json query_this_week_vs_before"
    }
  ],
  "work_done": [
~~~

~~~old weekly-update/SKILL.md
- `highlights`: at least five when the week holds them. With `company.md` section 13, progress on
[...]
- `lowlights`: zero, one, or two only with six or more highlights. No `bold`; a `source`.
~~~
~~~new
- `highlights`: one to three, posted under "Went well". With `company.md` section 13, progress on
  its bets first, as the week's results fall; without it, closest to the client's outcome first.
  `bold` is the lead-in, a short sentence of its own; `text` is the detail that follows it, one
  sentence that never repeats the lead-in; `source` names the file and field or the call the
  fact came from (it stays in the notes, the client never sees it).
- `lowlights`: zero to three, posted under "Didn't work", each with the same three fields.
~~~

~~~old update-check/SKILL.md
  --people /home/user/project/reports/weekly-update/<week_start>/pack/people.json
~~~
~~~new
  --people /home/user/project/reports/weekly-update/<week_start>/pack/people.json \
  --layout went_well
~~~

~~~old update-check/SKILL.md
- **Fix**: a broken rule. The header, the counts (five to ten work lines; at most two
[...]
  a percentage on an earlier value below 20, a line that is too long, a sentence over 25
~~~
~~~new
- **Fix**: a broken rule. The header, the counts (five to ten work lines; at most three
  highlights and three lowlights), a highlight or lowlight with no lead-in in `bold`, a lead-in
  over eight words or repeated in the detail, bold in a work line, a lead-in on a change below
  the floor ("up from 18"),
  a percentage on an earlier value below 20, a line that is too long, a sentence over 25
~~~

~~~old update-check/SKILL.md
- **Check**: worth a look and fine when the sense is literal: fewer than five highlights (fine
  when the week holds no more), a percentage to compare with its floor, an unfinished word
~~~
~~~new
- **Check**: worth a look and fine when the sense is literal: no highlights at all (fine when the
  week holds none), a percentage to compare with its floor, an unfinished word
~~~
