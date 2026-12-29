# Connection requests

`social.linkedin_requests` (#450) sends a member's LinkedIn connection requests, one at a time,
from their own saved session, and finishes once the last one is sent. The member's LinkedIn
reads and campaign runs then read who accepted. Requests come from a member's choice in People,
a visitor alert (RB2B) or a [campaign](leads-campaigns.md). Nothing waits in
Decisions: while sending is on, Tin asks. Boards: Paper "Warm reach · connection requests",
INVITE-A to INVITE-C and REQ-A.

## A read asks nobody

[People who engaged with your LinkedIn posts](linkedin-engagers.md) and
[People who viewed your LinkedIn profile](linkedin-profile-viewers.md) find people, rate them
and read who accepted; they queue no requests. Until December 2026 each of those reads queued a
request to everyone it found who fit (`linkedin_requests.queue`), in the member's one line, so a
long list a member had chosen held them back for weeks and nothing showed them as a campaign.
Asking the people who engaged or viewed is a campaign's job now: tag them and put the tag in
a campaign. Requests those reads queued before stay in the line and go out as before; their
batch keeps the read as `source_run_id`. The profile viewers' `connection_requests` input is
still accepted, so saved workflows that set it run, and changes nothing.

## Chosen in People

The People list is off the dashboard's menu (Leads replaced it), so members choose people over MCP
(`send_connection_requests`) or through a campaign; the route and the bar below remain. A member
can tick people in People and press "Send N requests" in the bar that lies over the
grid's header row while anyone is ticked (Paper "People · asking without the jump", PJ-A: same
height, pinned with the header, so nothing under the cursor moves)
(`POST /api/projects/{project_id}/linkedin-requests/send`, or `send_connection_requests`).
`linkedin_requests.pick` queues them, in the order sent, in a batch of their own that is
approved at once, and hands it to the member's sending run. Anyone chosen must be someone the
member can ask (`pickable`): with a LinkedIn profile ID or a profile link, not a customer, not the member's
connection or invitee as far as Tin knows, and with no request from anyone on the project that
went out or waits. A request that lapsed, was declined or never went out doesn't stop them. The
fit doesn't matter: the member chose them. Up to 1,000 at a time; the same `request_id` repeats
the same choice. If a new run can't start, the batch is removed and the member reads why.

### Someone known only by their profile link

People a member added by their link ([adding people](people-records.md#adding-people-and-tags))
have a slug and no profile ID (ACo…), which the request needs. `pick` queues them with the slug
(`linkedin_requests.slug`, `target` empty). When their turn comes, the sending run first looks
up the ID with one `linkedin_profile_ids` read as the member, under its own receipt
(`<run>:requests:<request>:id:<turn>`):
- found: the ID is kept on the person (merging with anyone Tin already knew by it) and on the
  request, and the request is sent as usual;
- the member is already connected or has invited them: settled as `connected` or `invited`;
- nobody at that link: `unknown_person`, nothing sent;
- a reason that stops sending (a challenge, an expired session): handled as for a request;
- a read that didn't finish: the request waits its turn again.

## One line per member

A member's requests on a project wait in one line, whichever way they were queued, and one
`social.linkedin_requests` run sends them in the order they were queued. Each member has their
own line, but nobody on a project hears from two of its members: once someone on the project
asked a person, or queued a request to them, nobody else on it can. Queueing and choosing take
the project's lock (`linkedin-asks:<project>`), so two members can't both take the same person.

`linkedin_requests.sending_run` decides which run sends a batch. A batch joins the
member's run on the project (`send_run_id`) while that run still has requests waiting, behind
them. A run with none left is finishing, so a new run starts, with the start key
`linkedin-requests:<batch>`. A member has at most one sending run on a project. Joining, starting and a run's
decision to finish all take the member's line lock, and a new run is recorded on its batch
before the lock is released, so two batches at once share one run and no batch joins a run
that is finishing. A run that reaches its step limit carries on as the same run (continue as
new) rather than finish with requests waiting.

Before it goes, the member can cancel a request of theirs from the person's panel ("Cancel
request", `POST …/linkedin-requests/people/{person_id}/cancel`, or
`cancel_connection_request`). It reads as declined: a read doesn't ask them again, though the
member can still choose them in People. One being sent right now can't be cancelled. Marking someone a customer declines every member's request
to them that still waits, and the sender checks again just before each send. The panel's
LinkedIn row says when a queued request would go (`linkedin_requests.queued`).

People and `list_people` say who the viewer can ask (`requestable`, `can_request`) and whose
request of theirs waits to go out (`request`, `request_queued`). The requests state carries
`next_open`, when one more request would go, for the bar above the grid.

## Sent, one at a time

Sending is per member and project. It is on by default for a member whose LinkedIn reading
runs in the cloud, whose saved session it sends with; reading in this browser only keeps it
off. Members agree to sending when they join Tin, so a member who never set it reads as on,
and their first requests (from a campaign, a visitor alert, or chosen in People or over MCP) record it with
`consent_version` 1, so a pause has a setting to hold. A member who turns it off on the LinkedIn
card stays off until they turn it on again there (`PUT …/linkedin-requests/sending` with
`consent_version` 1; the consent box starts ticked). MCP can't turn it back on. The consent
reads: "Send connection requests from my LinkedIn to people who fit my ICP and engaged with my
posts or viewed my profile, and to anyone I choose. A few each day, stopping at LinkedIn's
first warning. I can turn it off anytime."

The run asks `linkedin_requests_next` what to do and follows: send, wait, or finish once
nothing is left to send. It sends every batch it holds. Every decision about time is made from Postgres, so history holds only request IDs,
waits and outcomes. A request may go when, for the member across all their projects:

- it's inside the day's window (09:00–17:00 by default), weekends included, in the founder's
  time zone: the one Start here recorded, else the newest saved schedule's, as the organic
  system reads it;
- at least 15 minutes have passed since their last request, plus a wait of up to 25 minutes
  that each request draws once from its ID;
- they're under the daily and weekly caps (15 and 60 by default; the member can change them
  within 1–25 and 1–140, which is 20 every day);
- at least 2 minutes have passed since their last check of any kind;
- sending isn't paused.

Only requests Tin tried to send count toward the caps and the 15-minute gap
(`ATTEMPTED`). A check that finds the person already connected or invited, or not on LinkedIn,
sends nothing, so it takes no place under the caps; the profile was still opened, so the next
one waits 2 minutes (`CHECK_GAP`).

`linkedin_requests_send` reserves the turn under a per-member lock, then sends in the LinkedIn
sandbox under an effect receipt (`linkedin_request_v1`). The sandbox's `linkedin_invite` kind
checks `/me`, reads the person's top card, and posts the request only when the card shows
neither a connection nor an invitation. A request whose row has a `note` (up to 300 characters,
migration 111) sends it as LinkedIn's `customMessage`; one without sends no note. Outcomes:

| Outcome | Request | Sending |
|---|---|---|
| sent | `sent`; the person reads "Invited", with an `invited` event | goes on |
| already connected or invited | `connected` / `invited`, nothing sent | goes on |
| LinkedIn didn't show the relationship | `unknown_person`, nothing sent | goes on |
| refused by LinkedIn | `refused`, [asked once more](#when-linkedin-refuses-a-request) 22 days later | goes on; paused after three in a row |
| LinkedIn's weekly limit | queued again | held for seven days (`LIMIT_HOLD`) |
| a checkpoint, signed out, blocked, slow down | queued again | paused until the member resumes |
| may have gone out (no answer, a sandbox that started and stopped) | `uncertain`, never sent again | goes on |

A queued request waits in the member's line, however long, until it is sent, the member
cancels it, or the person can't be asked any more: connected or invited (the fresh read before
sending), marked a customer, or forgotten. The sending limits set the pace, so a long list is
queued once and worked through. While sending is off or paused, the run waits with it.

When nothing is queued, the run writes `people/connection-requests.md` (who, and what happened,
for every batch it held) and finishes with a one-line summary ("13 connection requests sent.").
A run that fails lapses what it had queued, from every batch it held; those people can be
chosen again.

## When LinkedIn refuses a request

A refusal is a 4xx that names no limit, checkpoint or block. It is nearly always about that one
person: the member withdrew a request to them lately, or they only take requests from people who
know their email. So the rest of the line goes on.

- **What is kept:** LinkedIn's status, error code and message, up to 300 characters with URNs,
  addresses and long IDs taken out, on the send's receipt (`answer.error`). The request keeps the
  status and code (`linkedin_requests.refusal`, "HTTP 400 CANT_RESEND_YET"). A request LinkedIn's
  limit stopped keeps its answer on the receipt too.
- **Asked again:** once, `REASK_DAYS` (22) later (`ask_again_at`), past the three weeks LinkedIn
  holds back a new request after a withdrawal. A lead in a campaign stays in it and their request
  goes again that day. Someone chosen by hand or by a visitor alert is asked again by the
  member's daily campaigns run (`requests.refused_due`); a member who runs no campaigns can choose
  them again in People. A second refusal is final: the lead leaves with `undeliverable`.
- **Three in a row** (`REFUSALS_IN_A_ROW`), with nothing sent between them since the member last
  resumed, is the account or the call. Sending pauses until the member resumes, it counts as a
  warning, and the ops channel hears it with LinkedIn's answer.

## Who accepted

Not the sending run: it would sit in Running for weeks only to wait. The member's own LinkedIn
reads read it instead, after their main reads and before they publish:
[profile viewers](linkedin-profile-viewers.md) (daily) and [engagers](linkedin-engagers.md).
The [connections export](linkedin-connections.md) settles it too: anyone with a request of the
member's that went out who now shows in the member's connections list accepted
(`linkedin_requests.connected_now`), however long ago it went.

`connection_request_results` (MCP) compares groups: per tag, how many wait, went out, were
accepted, are pending, weren't asked or are uncertain, and the acceptance rate, counted as
everywhere ([outreach numbers](outreach-numbers.md)).

- **When:** about once a day (`linkedin_requests.reading_due`): while a request of the member's
  on the project waits for an answer, and the last read was 20 hours ago or more, whichever of
  their runs comes first. Not after LinkedIn objected earlier in the run.
- **What:** one sandbox read (`linkedin_relationships`) of up to 20 waiting people, never read
  first, then the least recently read (`linkedin_requests.checked_at`), so every waiting request
  comes round even when more than 20 wait, under the run's effect receipt (`<run>:<engagers|viewers>:accepted`):
  - connected becomes `accepted`, with an `accepted` event. LinkedIn doesn't say here when, so
    `accepted_at` waits for the connections list, which does (`date_accepts`);
  - still invited stays;
  - neither becomes `not_pending` (declined or withdrawn) or, for an uncertain one, `not_sent`.
- **How it shows:** People and the LinkedIn card, and the run's line ("1 person accepted your
  connection request.").
- **Problems:** a read that can't run counts as done for the day. LinkedIn objecting pauses the
  member's sending, as a send would.
- **Nobody answers:** a request stops being read three weeks after it was sent, and is
  [withdrawn](#withdrawn-after-three-weeks).

Between those reads, a quick read every four hours between 9:00 and 17:00 in the founder's time
zone, every day, catches accepts sooner, for every member with a request waiting
(`rb2b_alerts.read_recent`): one page of the newest connections, any number of requests. At a
campaign's pace (about 25 a day) the daily read asks about each waiting request every week or so;
the quick read is the one that catches accepts within hours. Each accept is posted to the
client's notifications channel ([accepted requests](linkedin-accepts.md)).

Neither read fails quietly: when a member with requests waiting hasn't had a quick read work for
a day, Tin's ops channel hears why (`ops_watch.accept_reads`).

The daily read needs one of the member's LinkedIn reads or a campaign to run: a member with
none running gets only the quick read, which sees accepts but not declines. Sending runs from before this change still
read who accepted themselves when they ask to (`linkedin_requests_check`), from the same
helper, `read_accepted`.

## Withdrawn after three weeks

LinkedIn limits how many requests an account keeps open, and past a point
(`campaign_run.pending_high`) an open pile slows the member's campaigns. So the member's daily
runs (their campaigns, and their own [profile viewers](linkedin-profile-viewers.md) read) withdraw
requests nobody answered in 21 days (`linkedin_withdrawals.py`), after reading who accepted.

- **Which:** requests Tin sent for the member on the project, still `sent`, oldest first, by the
  invitation ID LinkedIn answered with (`linkedin_requests.invitation`). Never one the member sent
  by hand.
- **How many:** up to 12 per sandbox read (`linkedin_withdraw`) and 30 a day per member, more than
  can age in at 20 a day, so an old pile shrinks.
- **How:** the sandbox reads the person's top card first. Only while it still says invited does it
  POST `voyagerRelationshipsDashInvitations/<invitation>?action=withdraw`, LinkedIn's own web call,
  and only a second read that no longer says invited counts as withdrawn (LinkedIn keeps a
  withdrawn invitation on the card, with `invitationState` `WITHDRAWN`). Someone who had accepted
  is recorded as accepted. A request LinkedIn didn't withdraw is tried again after three days;
  three refusals in a row end the read.
- **When not:** while the member's sending is off or paused. LinkedIn objecting pauses sending, as
  a send would. A member whose daily runs are off keeps their old requests.
- **What it becomes:** `not_pending` with `withdrawn_at`. It counts as asked and not accepted, as
  before. In a campaign, the lead leaves with `undeliverable`.
- **Asking again:** LinkedIn takes no new request to that person for up to three weeks after a
  withdrawal, so nobody on the project can ask them, from a campaign or by hand, for 22 days
  (`REASK_DAYS`). After that a member can choose them again, or put them in another campaign.
  Campaign runs don't take back on their own someone a campaign already asked.

When Tin tried at least three of a member's old requests in a day and none went, the ops channel
hears it (`ops_watch.withdrawals_stuck`): LinkedIn may have changed the call.

## LinkedIn's own weekly limit

LinkedIn publishes neither the number nor when it resets. Its help page says only that the
restriction "typically lasts one week" and that withdrawing requests doesn't lift it. Outreach
tools report that it resets seven days after the first request of the cycle, not on Monday. So
Tin holds sending for seven days after LinkedIn says "limit" (`LIMIT_HOLD`), then goes on in the
next sending window; a request that meets the limit again holds it for another seven. Campaigns
then ask at half pace for a week ([the week's target](leads-campaigns.md)), and the ops channel
hears it, as it hears a warning or a slower week (`ops_watch.sending_slowed`). LinkedIn also
limits how many requests a free account may send with a note (three to five a month, by its help
pages), and Tin reads that refusal as the same limit.

## Where it shows

- **LinkedIn card:** the Sending row (switch, consent, limits, the paused state with Resume) and
  This week (sent, accepted, queued, pending, next send). A held sending makes the card need
  you.
- **People:** the tick lane and its bar; "queued", then "invited oct 16", beside the person's
  name; in the panel, when a queued request goes and "Cancel request" (Paper REQ-C2); an Invited segment once someone is invited; and "Connection request sent" /
  "Accepted your connection request" on the timeline ("A teammate sent a connection request"
  for someone else's).

The sandbox image holds the runner, so a change to `linkedin_invitations.py` needs a new one: build a `tin-linkedin-*` alias from
`sandbox/linkedin/Dockerfile` and point `TIN_LITE_LINKEDIN_TEMPLATE` at it, staging first.
Deleting a project removes its sending settings, batches, requests and relationships.
