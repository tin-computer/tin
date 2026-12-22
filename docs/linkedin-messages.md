# LinkedIn messages to people you name

`social.linkedin_messages` sends one message from a member's LinkedIn to each of their
connections that the run names. It sends one at a time from the account's saved session, the
same session its reads and [connection requests](linkedin-requests.md) use. It finishes once
nobody is left and writes what happened to each person to `people/linkedin-messages/<run>.md`.

It is agent only: the dashboard's catalog does not list it, and an agent starts it over MCP
(`start_workflow`). Opening it to founders in the catalog is a separate product decision.

This is the message step from the
[LinkedIn campaign design](superpowers/specs/2026-12-11-linkedin-campaign-design.md), built as
its own on-demand workflow first. The first use is a list a member already wrote: for example,
a coffee invite to a founder's recent Bay Area connections.

## Inputs

- `people` (required, 1–200): each person's profile link (`linkedin.com/in/…`, any LinkedIn
  host, with or without `https://` or a query) or profile ID (`ACo…`). The same person named
  twice is messaged once. Anything else stops the run before anything is sent, and the error
  names the entry.
- `message` (required, up to 2,000 characters): the words to send. `{first_name}` becomes each
  person's first name as their LinkedIn top card shows it.
- `timezone` (optional, IANA name such as `America/Los_Angeles`): the zone of the sending
  hours. San Francisco is `America/Los_Angeles`. Empty uses the project's zone, read the way
  connection requests read it: Start here's answer, then the newest saved schedule's zone, then
  the project's own. Name the zone explicitly when the account's owner lives somewhere else.
- `account` (optional): a teammate's Tin user ID, to send from their connected LinkedIn in the
  cloud (`ACCOUNT_EXECUTORS`, `account_of`).

## Who gets it

Only the account's connections get a message. Before each message, the sandbox reads the
person's top card: their profile ID (from the slug when the run names a link), their first name
and the relationship. Nothing is sent and the person is recorded when:

- `not_connected`: not a first-degree connection, or the account itself;
- `unknown_person`: LinkedIn showed nobody at that link;
- `no_name`: the message says `{first_name}` and the card shows no first name;
- `repeat`: the same account already sent, or may have sent, the same words to this person on
  this project, in an earlier run. This is matched by the run's profile link or the profile ID
  found when it was sent.

## When it goes

`linkedin_messages_store` decides every wait from Postgres:

- on weekdays, inside the account's sending hours (`start_minute`–`end_minute` on its LinkedIn
  card, 09:00–17:00 by default), in the run's `timezone`;
- at least 4 minutes after the account's last message from any project, plus a wait of up to
  8 more minutes that each message draws once (`next_slot` with `gap`, `spread`);
- at most 20 a day and 100 a week per account, across projects, with no halved first week
  (`ramp=False`). Messages count against these caps, not against the connection request caps.
- LinkedIn's weekly limit on connection requests holds requests until next week, not messages:
  a message to a connection still goes. A limit on messages holds messages for 12 hours.

The account's owner keeps the last word. If they turned sending off on their LinkedIn card, a
run refuses to start. An owner who never set it is on by default once their LinkedIn reads in
the cloud. The first run records that setting, so LinkedIn's first warning has a setting to
pause.

## Sending one message

The sandbox kind `linkedin_message` (`linkedin_messages.send_message`) makes these calls:

1. `/me`, checking it is still the connected account.
2. The person's top card.
3. For a campaign's message (`guard` in the packet), the thread with the person, read again
   right before sending. The inbox list (`messengerConversations`) is read newest first down
   to when the run began, two minutes earlier for clock skew. That's where the read ends, not
   a page count. When the person's 1:1 thread is in it, its messages (`messengerMessages`) are
   read back to the same time. A message there that isn't one of Tin's own words to the person
   (`guard.known`) means someone wrote after the run's inbox read: the person replied, or the
   sender wrote them by hand. Nothing is sent (`moved`, recorded as `not_sent`), and the next
   run's inbox read settles the lead as a reply or a message by hand. A thread that can't be
   read that far, because LinkedIn errs or the read would leave the POST under 30 seconds of
   the sandbox's time, sends nothing (`unchecked`). The message goes back in the queue and
   is tried again 30 minutes later. After a third failed try it is left to the next day's
   run. A signed-out session or a checkpoint stops sending as below. The read is capped at 25
   pages of each list, a runaway guard: 500 conversations active in one run is not real use.
   Reaching the cap also leaves the message unchecked, never sent.
4. One POST to `/voyager/api/voyagerMessagingDashMessengerMessages?action=createMessage`, with:
   - `hostRecipientUrns` set to the person;
   - `mailboxUrn` set to the account;
   - a 16-character `trackingId`;
   - `originToken`, the message's own ID, derived from its row so a retry carries the same one;
   - the body as `text/plain;charset=UTF-8`, as LinkedIn's web client sends it.

LinkedIn puts the message in the existing thread with that person, or opens one. The answer's
`backendConversationUrn` (`2-…`) is kept as the row's thread and linked in the report.

What LinkedIn's answer means:

| Answer | Outcome |
|---|---|
| 200 or 201 | `sent` |
| 429, or a 4xx naming a limit | `limit`. The account's messages wait 12 hours. |
| Any other 4xx | `refused`, for this person only. The rest still go. |
| A redirect to a checkpoint, 401, 403 or 999 | Nothing is sent. The account's sending pauses (requests too) until its owner resumes it, and the message waits. |
| Anything else, including no answer | `uncertain`. It is never sent again. |

Each send is receipted (`linkedin_message_v1`, key `<run>:messages:<message>`) before the
session reaches a sandbox. If a send was interrupted after its sandbox started, it is recorded
as uncertain. If it was interrupted before any sandbox started, it waits its turn again.
Temporal's history holds message IDs, waits and outcomes. Names and the message's words stay in
Postgres and Files.

## Stopping a run

`stop_procedure` (MCP, and the same service over HTTP) stops a run for any member of the
project. It marks the run stopped, lapses every message still queued, and cancels the Temporal
workflow; the send step takes only a queued message, so none goes after the stop. A message
already handed to LinkedIn can't be recalled: the answer says how many went out and how many
may have reached LinkedIn. Stopping again changes nothing.

## Deploying

The LinkedIn sandbox image gains `linkedin_messages.py` and the `linkedin_message` runner kind.
The thread read before a campaign's message (the `guard` packet field, a 270-second sandbox)
needs an image with it, so the image is rebuilt before the release that sends it deploys: an
older runner refuses the longer sandbox, and the send is recorded as uncertain. To deploy, an
operator:

1. builds a new image alias (`sandbox/linkedin/template.py --alias tin-linkedin-…`);
2. points `TIN_LITE_LINKEDIN_TEMPLATE` at it.

Until then, a run's first send fails in the sandbox as unsupported. No message goes out.

## Not yet

- A run summary posted to the project's Slack destination.
- People timeline events (`messaged`, `replied`).
- Reply counts.
- A message after a campaign's request is accepted. The campaign design describes all of these.

## Campaign messages

A sender's `outreach.linkedin_campaign` run sends through the same store and pacing
(`LinkedInMessagesActivities.send_row`). Its rows carry their own words (`body`) and name the
enrollment and the nth message of the sequence (`enrollment_id`, `step`); one enrollment holds
one live row per step. Before such a row goes, `reserve` checks the enrollment is open, the
campaign active and the lead open. See [Leads and Campaigns](leads-campaigns.md#how-a-campaign-sends).
