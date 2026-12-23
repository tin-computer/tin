# Client messages in Slack

What a managed client hears from Tin in Slack, where each message lands, and how often. This
page holds the plan agreed on Dec 22, 2026 and how each message is turned on. Every message is
off by default. The examples use made-up people.

## Why

A client's notifications channel got a separate post for every accepted request, every visitor
alert and every blog post, so a lead sat between dozens of routine posts a week. Short asks from
a named teammate got answers; the stream of automatic posts mostly did not. The same person
could carry several descriptions and the same number could differ by place.

## What lands where

- **The main channel** is for what needs the founder and how it's going: a new lead, a booked
  call or website question, a post that needs a merge, the weekly update, AI answers measured.
- **The notifications channel** is the record: one daily post.
- Every number has one name and one page in Tin that shows the same figure.

Every message has the same shape: the person or the number first (tagging whoever has to act),
why it matters in one line, what happened with its date, and one button to the Tin page that
shows the same thing. There is no "Next" line. A date the client can act on stays as a fact,
such as when Tin's message goes out.

## The daily post (built)

One post each weekday at 9:00 in the project's time zone lists what the notifications channel
used to get as separate posts: requests sent, who accepted and what follows for them, who came
by the site, and blog posts that went live. Monday's post covers Friday 9:00 to Monday 9:00.

```
Fri Dec 18 to Sun Dec 20: 27 requests sent, 3 accepted
Accepted
• Jake: Jane Doe (Acme), Ali Kaya (Bolt)
• Maya: Sam Lee (Initech)
• 2 of them: ✉️ Tin sends the campaign's message Tue Dec 22. To write it yourself, hand them over in Tin first
• Sam: ✍️ No message in this campaign: Maya writes to them
On the site
• Dana Fox (Globex)
• Someone at Umbrella
Live on the blog
• Hiring in 2027, by the numbers
[Open in Tin]
```

It is off by default and turned on per project:

```
tin-lite notifications-channel <project> <channel> --daily-post on
```

Code: `notifications_daily.py` (the post), `daily_clock.py` (the window and the hold, pure
functions), migration `130_notification_daily_post.sql` (the switch on `notification_channels`
and `daily_post_items`). It runs in the existing loop, `rb2b_slack.digest_loop`, and records
itself in `rb2b_slack_posts` as `daily:<local date>`.

### While it is on

| Stops | Why |
|---|---|
| A post per accepted request (`linkedin_accepts.post_accepted`) | The daily post lists them, grouped by sender |
| The evening visitors digest (`rb2b_slack.post_digests`) | The daily post lists them under "On the site" |
| "Blog published" in the daily brief channel (`_announce_blog_post`) | A merged post is kept in `daily_post_items` and listed under "Live on the blog" |

| Stays | Why |
|---|---|
| The page visit alert and the already-connected post (`rb2b_alerts.post`) | They stay on their own until `new_lead` is on too (see What stops); the claim and the request happen either way |
| Follow-ups on earlier posts (`follow_posts`) | They edit posts that exist |
| "Blog ready for review" | It asks for a merge; with `blog_waiting` on it moves to the main channel (below) |
| Daily news | It stops by configuration, per project, not here |

The what-follows lines are the accepted post's own lines (`linkedin_accepts.facts`), so the
words match wherever the client reads them.

### Tin's first message waits one working day

The post that names an accept is the founder's chance to write first. So where the daily post
is on, the first message after an accepted request waits until 9:00 on the first weekday after
that post (`campaigns.next_step`, through `daily_zone` in the people read). An accept on Friday
afternoon is named on Monday at 9:00, and Tin's message goes on Tuesday at the earliest. A
longer delay of the step's own still wins. Later messages in the sequence are unchanged.

### Rules worth knowing

- The post and the hold both read `projects.timezone` (default UTC). The accepted post's day
  words read the founder's own zone (`linkedin_requests.founder_timezone`), which can differ.
- A window with nothing in it posts nothing and records nothing.
- A weekday the loop missed entirely is not posted later; a failed post is retried for six hours.
- Turned on mid-window: an accept that already got a post of its own is left out of the daily
  post. Turned off: an accept a daily post already listed gets no post of its own. One small
  gap: an accept settled between 9:00 and the moment that day's post was created gets no post
  if the switch is turned off within a day.
- A blog post reaches the daily post only for a project with a daily brief channel, since the
  hold sits where "Blog published" was sent.

## The main channel (built)

A project gets a main channel with one command. It names the channel, who to tag, and which
messages post there. Every message is off until it is named in `--posts`.

```
tin-lite main-channel <project> <channel> --name tin-acme --tag U0AAAAAAAAA \
    --posts new_lead,asked,blog_waiting,ai_answers
```

`--tag none` and `--posts none` clear them, and `tin-lite main-channel <project> none` removes
the channel. Turning a message on never posts what happened before: each one only picks up what
came after the main channel was last changed.

| Message | Switch | Trigger | Text | Buttons |
|---|---|---|---|---|
| New lead | `new_lead` | Someone replied or asked for something on the site, or a strong or good fit gave a second, different signal. One post per person, within about five minutes of Tin recording it | Tags the sender the person came through, else the `--tag`. Name with title and company, the fit, one line on why they fit, what they did and when | Open LinkedIn, Open in Tin |
| Booked call or website question | `asked` | One of the project's conversion events, within about five minutes of PostHog having it | Tags the `--tag`. Who, the fit, where they came from, and the question itself when the site sends it | Open in Tin |
| Post needs a merge | `blog_waiting` | A blog run ends as an open pull request. At most once per ISO week, on a weekday from 9:00 project time | Tags the founder. One waiting post shows its title and one-line summary; several show as linked titles, newest first, up to five | Read the preview, Approve on GitHub |
| AI answers measured | `ai_answers` | An AI Visibility run finishes; posted within about five minutes | The share of answers that mention the client against the measurement before it, a chart of Mentioned then Recommended for the last six measurements, and a "What's new" line when the question set grew | Open in Tin |

### New lead

- The signals are a visit, a profile view, a connection, a reaction or comment on a post, and a
  star. Two different ones make a strong or good fit a lead; the same one again does not. A visit
  by someone at their company counts as the visit once the person did something themselves.
- The rule is in `lead_stage.py`, and the weekly update counts with the same one.
- Everyone who qualifies gets a post, also someone the founder already answered. Customers,
  existing users, people marked closed, the client's own domain and the `not_leads` in
  `reports/weekly-update/config.json` are left out.
- Fit shows as the product names it today (Strong fit, Good fit, Weak fit, Not a fit, or "Fit not
  scored"). `main_channel_leads.fit_words` is the one place to change when the score changes.
- A reply posts once the campaigns run has read it. Replies outside a LinkedIn campaign and to
  email campaigns are not recorded as events yet, so they don't post.

### Booked call or website question

- Tin has no booking or form webhook. The events come from the project's PostHog: the ones listed
  as `conversion_events` in `reports/weekly-update/config.json` whose names say a booking or a
  question. Without PostHog connected and those events listed, nothing posts.
- `main_channel_leads.post_asked_event` is the entry point for a webhook later.
- Tests and spam are dropped: test words, example domains, the client's own domain, `not_leads`,
  and questions with no letters or with two or more links.

### Post needs a merge

- While `blog_waiting` is on, a post that ends unmerged gets no "Blog ready for review" note in
  the daily brief channel. The screenshot, the line about pitches and the LinkedIn draft that
  note carried are not sent either. A merged post is announced as before.
- Before posting, Tin reads each pull request on GitHub and drops the ones merged or closed.
  With none left it posts nothing. A post that still waits the next week is named again.
- Posts already waiting when the message is turned on are not picked up, only later runs.

### AI answers measured

- The shares come from the same weeks the AI Visibility page reads, rounded to whole percents.
  "Mentioned" counts answers that name the client or cite its site.
- A first measurement has no comparison. "What's new" names the topic when the added questions
  share one, and gives their count otherwise.
- Skipped runs, failed runs and weeks imported by hand never post. A run older than 48 hours
  does not post.
- The chart is stored the way blog screenshots are. If it can't be drawn, or Slack can't read
  it, the message posts without it.

## The weekly update (built)

`"layout": "went_well"` in the project's `reports/weekly-update/config.json` picks the new shape;
without it nothing changes. A change starts with the next run.

- One image with three charts in this order: website visits, prospects, leads. Each shows the
  past weeks, the current one last.
- "Went well" and "Didn't work", at most three bullets each.
- In the thread, first the week's leads (Fit, Who, Company, What they did; "Not scored" with no
  fit), then the work done.

Details are in [the weekly client update](weekly-client-update.md).

## What stops

| Message | What happens to it |
|---|---|
| Accepted cards, evening visitors, a note per live blog post | In the daily post while `--daily-post on` |
| Page visit alert for a strong or good fit | In the daily post, and in a new lead post when it is the second signal, while both `--daily-post on` and `new_lead` are on. The connection request still goes out |
| Weekly visitor journeys | Stopped by pausing that project's saved workflow; the weekly update's leads thread carries the people |
| Daily news | Stopped by pausing that project's saved workflow |

Not templated: asking for an OK, asking for one step, and the note after a monthly review. A
teammate writes those by hand.

## One word per number

| Word | Meaning | Page |
|---|---|---|
| Prospect | A named person who fits and did one thing: accepted, visited or looked at a profile | Leads, Prospects tab |
| Lead | Replied, asked or booked, or fits and gave two different signals | Leads, Leads tab |
| Fit | One scale with one reason, on every page and message (#753 sets it to 0 to 99); "Not scored" when there is none | Leads |
| Requests sent | Every request that went out that day, by Tin or by hand | Campaigns |
| Accepted | People who said yes, counted once, kept when someone leaves the campaign | Campaigns |
| Replied | People who wrote back, whoever wrote first | Campaigns |
| Website visits | Monday to Sunday in the client's time | Analytics |
| Mentioned | Share of AI answers that name the client or link to its site. Comes first | AI Visibility |
| Recommended | Share of AI answers that suggest the client | AI Visibility |

Counts come first; an acceptance rate only for requests at least seven days old. A total equals
the names under it. Something we couldn't read says "not measured", never 0.

## Open points

1. **Lead and fit.** `lead_stage.py` settles "lead" for Slack and the weekly update on today's
   1 to 4 fit. #753 and #755 define their own on the Leads page. Once one lands, the rule and the
   fit words change in `lead_stage.py` and `main_channel_leads.fit_words`.
2. **Booked calls and questions** aren't recorded on a person, so they post but don't count in
   the weekly leads chart.
3. **Which time zone.** The daily post uses `projects.timezone`; say so if the founder's own zone
   should win.
4. **Merge order.** This change touches the same lines of `campaigns.py` and
   `linkedin_accepts.py` as #755 and #753, and takes migrations 130, 131 and 133 after their 127
   to 129. It should land after them.
5. **Turning it on** is a separate decision for each client.
