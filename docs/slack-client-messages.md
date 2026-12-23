# Client messages in Slack

What a managed client hears from Tin in Slack, where each message lands, and how often. This
page holds the plan agreed on Dec 22, 2026, what this change builds from it (the daily post),
and what is left to build. The examples use made-up people.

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
| The page visit alert and the already-connected post (`rb2b_alerts.post`) | Posting them also claims the person, queues the request and stores state for later edits |
| Follow-ups on earlier posts (`follow_posts`) | They edit posts that exist |
| "Blog ready for review" | It asks for a merge; it moves to the main channel later (below) |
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

## Still to build

These need a main-channel setting, which doesn't exist yet (today there are summary
destinations, the notifications channel and the daily brief channel), and a settled meaning of
"lead" (#753 and #755 define it differently).

| Message | Trigger | Channel | Text | Button |
|---|---|---|---|---|
| New lead | A reply, or a second signal. Every lead gets one, also someone the founder already answered | Main, tags the founder | Name with title and company; fit with one reason; what they did and when | The person in Leads |
| Booked call or website question | As it happens; tests and spam dropped | Main, tags the founder | Who, when, what they asked | The person in Leads |
| Post needs a merge | A post waits unmerged; all waiting posts share one message, at most once a week | Main | The posts and how long each has waited | Blog posts |
| Weekly update | Their meeting day | Main; leads and work done in the thread | Three charts in this order: website visits, prospects, leads, each with past weeks the way the visits chart shows them. Then "Went well" and "Didn't work", at most three each | Leads for that week |
| AI answers measured | Each time the questions are asked again | Main | Bar charts for mentioned, then recommended. No "biggest gap", no next line | AI Visibility |
| Welcome | Once, pinned | Both | What lands where | The page for each number |

Not templated: asking for an OK, asking for one step, and the note after a monthly review. A
teammate writes those by hand.

## One word per number

| Word | Meaning | Page |
|---|---|---|
| Prospect | A named person who fits and did one thing: accepted, visited or looked at a profile | Leads, Prospects tab |
| Lead | Replied, asked or booked, or fits and gave two signals | Leads, Leads tab |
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

1. **Lead and prospect.** #753 and #755 each define "lead"; the main-channel messages and the
   weekly update's prospects and leads charts wait for one definition.
2. **A main-channel setting** per project, with who to tag.
3. **Which time zone.** The post uses `projects.timezone`; say so if the founder's own zone
   should win.
4. **Merge order.** This change touches the same lines of `campaigns.py` and
   `linkedin_accepts.py` as #755 and #753 (`_PEOPLE`, `post_accepted`, `FIT_WORDS`), and takes
   migration 130 after their 127 to 129. It should land after them.
5. **Turning it on** per client, and stopping the daily news by configuration.
