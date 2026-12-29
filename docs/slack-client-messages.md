# Client messages in Slack

What a managed client gets from Tin in Slack, where each message lands and when. Every message
here is off until an operator turns it on for that project. The examples use made-up people.

- **The notifications channel** is the record: one daily post.
- **The main channel** is for what needs the founder: a new lead, a lead's reply, a booked call or
  a question asked on the site. It is the only one that tags anyone.

"Lead" is the one definition Tin has (`people_intent`): an open person whose fit is 70 or more and
whose intent is 20 or more. Fit shows as the 0 to 100 score with its band.

## The daily post

Every day at 9:00 in the project's time zone (`projects.timezone`, weekends too), one post covers
9:00 the day before to 9:00 that day. A day on which nothing happened posts nothing.

```
Mon Dec 21: 27 requests sent (2 outside a campaign), 3 accepted, 1 replied, 4 messaged by Tin
Replied
• Ray Moss, COO (Initech) · fit 41 · to Maya · Operations: “Not now, try me in March.” · Closed. Asked to wait until March. · Thread
Accepted
Jake
• Jane Doe (Acme, fit 81, automated message scheduled)
• Ali Kaya (Bolt, fit 64, automated message sent)
Maya
• Sam Lee (Hooli, not scored, no automated message, Maya writes)
Scheduled message, going out tomorrow from 9:00 AM:
> Thanks for connecting, Jane. How do you plan your hiring?
Want to write to someone yourself? Do it before then and Tin won't send them the automated message.
On the site
• Dana Reyes, Head of Analytics (Northwind Health) · fit 78 · read /pricing
• Someone at Umbrella · company fit 4 of 4 · read /demo
    To contact: Kim Park, CFO (fit 84), Lee Chan, VP Data (fit 76)
• 3 other companies visited (not worth chasing)
• 14 others visited (fit under 50 or not scored)
Live on the blog
• Hiring in 2027, by the numbers
Campaigns
  So far   Sent  Accepted  Acceptance rate   Replied
  Jake      120        40  33% (40 of 120)  12 of 40
  Maya       60        15   25% (15 of 60)   4 of 15
  Total     180        55  31% (55 of 180)  16 of 55
Sending
• Fewer requests this week: LinkedIn limited the account.
[Open in Tin]
```

A person's name opens them in Tin, where their LinkedIn profile is linked too.

- **Replied:** everyone who wrote back for the first time, whatever their fit, with what became of
  it. Only a run's note is said; a teammate's own note stays in Tin.
- **Accepted:** under each sender, a line per person with their company, fit and what comes next
  (`linkedin_accepts.facts`). Then each message Tin is still to send: one person's is filled in;
  for several, `[first name]` marks what each gets their own of. With more than one message, each
  says whom it goes to. It says when the messages start to go, in each reader's own time zone, and
  that they go one by one: they are minutes apart, so no person has a time of their own. The start
  is worked out from the campaign's coming runs, the sending hours and the account's caps
  (`campaign_run.message_starts`), so whoever a day has no room for is listed with their own day.
  When Tin can't tell, it gives no time. The note about writing by hand is there whenever a message
  is scheduled: someone the sender writes to first gets none from Tin, which looks again as the
  message goes.
- **On the site:** who the evening digest would list, with the page that says most: a buying page
  when they read one. Best fit first, then companies: a visit RB2B matched only to a company
  names it when Tin found it [worth chasing](rb2b-webhook.md#a-company-only-visit), linked to its
  LinkedIn page or site, with its level and the open leads Tin found there who fit 50 or more.
  One Tin didn't rate is named too; the others are counted. Only people with a fit of 50 or more
  are named; the rest, unscored ones too, are counted with a link to Leads.
- **Live on the blog:** each merged post, linked to its live page (the address the merge recorded,
  else no link).
- **Campaigns and Sending:** the table has a row per teammate, over everything their LinkedIn sent,
  in a campaign or not, and a total. It is a Slack table so it doesn't wrap on a phone, and its
  heading links to the Campaigns page, which has each campaign's own numbers.
  Sending is read from the summary each run kept; a slow week is said once, then again only when
  its words change. Neither is a reason to post on its own, since they say how things stand, not
  what happened.

Replies and accepts are listed by when Tin read them, so one Tin read late is in the next post
rather than in none. A reply read now but written more than seven days ago is history and isn't
listed. All counts come from [outreach numbers](outreach-numbers.md).

Turn it on with:

```
tin-lite notifications-channel <project> <channel> --daily-post on
```

### What stops while it is on

| Stops | Now |
|---|---|
| A post per accepted request (`linkedin_accepts.post_accepted`) | Accepted |
| The evening visitors digest (`rb2b_slack.post_digests`) | On the site |
| The LinkedIn campaigns run's summary in the saved workflow's channels (`db.enqueue_summary_posts`) | The counts, Replied, Campaigns and Sending. The report in Files and the summary on the run stay, and the channels stay saved for when the daily post is turned off |
| "Blog published" (`_announce_blog_post`) | Live on the blog |

A strong or good fit's visit still gets its own post at once until `new_lead` is on too; then it
is listed here, and the connection request goes out as before. "Blog ready for review" stays,
since it asks for a merge. Edits to earlier posts go on.

### Tin's first message waits for the post

The post that names an accept is the sender's chance to write first. So where the daily post is
on, the first message after an accepted request waits until the first weekday after that post
(`daily_clock.hold_until`, read by `campaigns.next_step`). It may go from the start of that day, so
a campaign that runs before 9:00 doesn't lose another one. Someone who accepts on Friday
afternoon is named on Saturday, and Tin's message goes on Monday at the earliest. A longer delay
of the step's own still wins, and later messages are unchanged.

### Once only

The post is recorded in `rb2b_slack_posts` as `daily:<local date>` before Slack is called; one that
failed is retried for six hours. The first one lists its whole day, with the accepts that already
had a post of their own; turned off, an accept it listed gets none.

Turn it on between midnight and 9:00 in the project's time zone. Turned on later in the day, it
posts at once for the day before.

## The main channel

```
tin-lite main-channel <project> <channel> --name tin-acme --tag U0AAAAAAAAA --posts new_lead,asked
```

`--tag none` and `--posts none` clear them; the channel `none` removes it. A message never posts
what happened before it was turned on.

| Message | Switch | When |
|---|---|---|
| New lead | `new_lead` | Someone became a lead. One post per person, ever |
| A company's visit | `new_lead` | People became leads only for what others at their company did. One post for all of them |
| A lead's reply | `new_lead` | A reply made someone a lead, or someone who was one already replied. It reads the same either way |
| Booked call or question | `asked` | One of the project's conversion events, whatever the person's fit |

The first line always says what happened:

```
@Jake Dana Reyes, Head of Analytics at Northwind Health accepted your request · New lead, good fit (78)
Why they fit: Runs analytics at a hospital group.
Also: viewed a profile on Dec 18
Also happening at Northwind Health: Hiring a Director of Data (Dec 14)
[Open LinkedIn] [Open in Tin]

@Jake Ray Moss, COO at Initech replied to you on LinkedIn · Strong fit (85)
> Tell me more.
[Open LinkedIn] [Open in Tin]

@Jake Someone at Hooli visited your site · 2 strong fits to contact there
Kim Park (96), Lee Chan (91)
Also happening at Hooli: Opened an office in Austin (Dec 9)
[Open in Tin]
```

- In a company's post each name opens that person in Tin.
- When someone did several things, the first line has the most telling: a reply, a visit to the
  site, an accepted request, then a reaction or a profile view. "Also" has the rest. A day is left
  out of the first line when it is today.
- "Also happening at" is what their company added to their intent: a colleague's visit or reply,
  or news such as a job opening. It can be the second sign that made them a lead. News about
  another company they run or work for is said under that company's name.
- It tags the teammate whose LinkedIn the person came through: whose request or campaign reached
  them last, else whose profile they viewed, else whose connection they are. Set each
  teammate's Slack user once, for every project: `tin-lite slack-user <clerk user> U0AAAAAAAAA`.
  Someone who came through nobody's LinkedIn, or through a teammate with no Slack user, tags
  `--tag`.
- A reply from someone who isn't a lead posts nothing here and tags nobody. The daily post lists it.
- All of it is the same evidence the Leads page shows for their intent.
- Customers, existing users, closed people, the client's own domain and the weekly update's
  `not_leads` are left out.
- Posts go out within about five minutes of Tin recording the sign. A reply is only recorded once
  Tin reads the sender's inbox, and one in a running campaign waits up to an hour more for the
  run to read what it says, so someone who asked not to be contacted isn't announced as a lead.
- Booked calls and questions are read from the project's PostHog: the `conversion_events` in
  `reports/weekly-update/config.json` whose names say a booking or a question. Tests, spam and the
  client's own people are dropped. Without PostHog and those events, nothing posts.

## Code

`notifications_daily.py` (the daily post), `daily_clock.py` (its clock), `main_channel.py` (the
channel and its switches), `main_channel_leads.py` (its messages), migrations `134`,
`135` and `137`. All
of it runs in the five-minute loop `rb2b_slack.digest_loop` and sends through `rb2b_slack.send`.
