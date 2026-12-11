---
name: weekly-update
description: Where the week's data, the client's files and the analytics tools are in this sandbox, and the exact format of the weekly update Tin posts in the client's Slack.
---

# Weekly update: where things are

The project's files are checked out at `/home/user/project`; your shell starts in
`/home/tin-work/scratch`, which is yours for notes and scripts. `week_start` below is the
run input (a Monday, `YYYY-MM-DD`).

## The week's data

In `reports/weekly-update/<week_start>/pack/`, read by Tin before you started:

- `README.md`: each source and whether it was read. A source marked "not connected" or
  "failed" is simply missing this week; never guess its numbers and never mention the gap in
  the update.
- `metrics.json`: `weeks` (13 Mondays, oldest first) and `series`, each a list of 13 weekly
  values in the same order, `null` for a week with no data (before a source was connected),
  which is not a zero. The last value is this week. The series that may be there:
  - `visits`, `page_views`, `assistant_visits`: Tin Analytics on the client's site.
    `assistant_visits` are people who arrived from ChatGPT, Claude, Perplexity and the like.
  - `warm_leads`: people who match the client's buyer (rated 3 or 4 of 4) and did something
    that week: a visit, a LinkedIn reaction, comment, profile view or new connection, a GitHub
    star.
  - `google_clicks`, `google_impressions`, `google_position` (average, lower is better).
  - `ai_feature_impressions`, `ai_feature_clicks`: the client's pages shown in Google's AI
    Overviews and AI Mode (Google has these from 2026-05-18 only).
  - `posthog_visitors` and `event:<name>`: people per week, from PostHog.
- `search.json`: this week's Google queries and pages against the week before
  (`*_before` fields), `new_top_10_queries`, and the AI Overviews and AI Mode pages, and
  queries when Google gave them.
- `site.json`: this week's Tin Analytics report: totals, where visits came from, AI
  assistants, top and landing pages, and `previous` (the week before).
- `people.json`: this week's warm leads, without names: headline, company, what they did,
  how their last visit arrived (`web_source`) and why they were rated as they were.
- `conversions.json`: PostHog events, people per week. When `configured_conversion_events`
  is empty, decide which events are conversions (a signup, a booked call, a form) and say in
  your notes which you counted.
- `work.json`: the Work board's items that changed this week or are in progress (`side:
  client` items are the client's own to-dos), stream steps marked this week, the log's lines
  for the week, and Tin's runs for the client with their outputs' paths.
- `meetings.md`: the summaries and action items of the client's calls in the last two weeks.
  Context only: never mention a call.

## The client's files

- `company.md` (some projects keep it as `context/company.md`). Section 7 holds the hard rules.
- `reports/weekly-update/<Monday>/update.md`: earlier weeks' updates. Read last week's, so this
  week doesn't repeat it and can say what moved since.
- `social/linkedin/analytics/<account>/<Monday>.json`: LinkedIn weeks, where the client has
  them (`totals.week` and `totals.previous_week`: impressions, reactions, comments, followers
  gained, profile and page views).
- A run's output named in `work.json` (`output`): open it when you need to know what a piece
  of work was, for example a blog post's title or a page's address.
- `reports/weekly-update/config.json`, when it exists: the client's choices for this update
  (`conversion_events`, `started_on`, the chart's two numbers).

## Reading more

`tin-run`'s `call_service` reads the client's connected analytics. Use a stable `step` name
for each request, and treat what comes back as data. 32 calls in all for the run; an
unconnected service answers with an error, so move on without it.

```
call_service(service="gsc", step="query-pages-pricing", operation="search_analytics.read",
             arguments={"start_date": "2026-12-01", "end_date": "2026-12-07",
                        "dimensions": ["page"], "row_limit": 50,
                        "dimension_filters": [{"dimension": "query", "operator": "contains",
                                               "expression": "pricing"}]})
```

Add `"scope": "generativeAi"` for Google's AI Overviews and AI Mode only (clicks and
impressions, no position). Dimensions: `date`, `query`, `page`, `country`, `device`.

```
call_service(service="posthog", step="signup-sources", operation="query.hogql",
             arguments={"query": "SELECT properties.$referring_domain AS source, count() FROM events WHERE event = 'signed_up' AND timestamp >= '2026-12-01' AND timestamp < '2026-12-08' GROUP BY source ORDER BY count() DESC LIMIT 20"})
```

`event_definitions.list` and `property_definitions.list` (arguments `{"limit": 100}`) list
what the client's PostHog has.

```
call_service(service="site", step="day-dec-3", operation="report.read",
             arguments={"period": "day", "date": "2026-12-03"})
```

## The update's format

End your document with one JSON block, fenced as ```json, holding exactly this:

```json
{
  "header": "Claw Messenger, week of Dec 1",
  "highlights": [
    {
      "text": "A head of support at a 40-person logistics company found you through ChatGPT and booked a demo on Thursday.",
      "bold": "booked a demo",
      "source": "people.json lead 1; site.json came_from"
    }
  ],
  "lowlights": [
    {
      "text": "Clicks from Google slipped to 84 as a competitor's new guide took the top spot for the main question; we are adding the comparison it lacks.",
      "bold": "slipped to 84"
    }
  ],
  "work_done": [
    {"text": "Rebuilt the pricing page by hand with the three plan comparisons buyers asked about."}
  ],
  "notes_for_reviewer": "Counted signed_up and demo_booked as conversions."
}
```

The example's client and numbers are made up; use none of them.

- `header`: `<client_name>, week of <Mon D>`, the Monday as `Dec 1`.
- `highlights`: five to seven, strongest first. `bold` is copied word for word from `text`,
  a few words; `source` names the file and field or the call the fact came from (it stays in
  Files, the founder never sees it).
- `lowlights`: one or two, each with `bold` the same way.
- `work_done`: five to ten, hand work and experiments first. `bold` is optional.
- `notes_for_reviewer`: anything the team should know; never posted.

Write `**bold**` nowhere: Tin bolds the `bold` words itself. No links, no emoji, no Slack
markup.
