# LinkedIn campaign: requests by tag, a message after acceptance, results by tag

Status: draft for review (Ege). Board: Cruvo #17.

## Why

Cruvo sends LinkedIn connection requests and follow-up messages from Kaan's account through
Unipile sequences. Kaan wants one sender, so LinkedIn's limits can't be exceeded by two tools.
He also wants to see, per theme, how many requests went out each day, how many people accepted
and who replied. Tin can't count what Unipile sends, so the whole flow moves into Tin.

Decided with Ege (Slack, 11 Dec):
- The flow runs on Tin's own LinkedIn sending, not Unipile.
- It is a new workflow built like `social.linkedin_profile_viewers`.
- It works through People and reuses existing parts wherever it can.

## What already exists (verified on main)

- **Sending requests.** `social.linkedin_requests` sends from the member's saved session.
  - One line per member. Weekdays 09:00–17:00 in the founder's zone, at least 15 minutes apart
    plus jitter, 15 a day and 60 a week by default.
  - It pauses on LinkedIn's warnings, with effect receipts and `uncertain` never resent
    (`docs/linkedin-requests.md`).
  - Batches are queued by `linkedin_requests.queue` (reads), `pick` (People, MCP) and `ask`
    (rb2b). `pickable` keeps anyone asked by the project before out.
- **No note.** `linkedin_invitations._post_invite` sends `inviteeUnion` only.
- **Acceptance.**
  - `read_accepted` runs in the viewers and engagers runs: 20 people a day, for 3 weeks.
  - `connected_now` runs in the connections export: anyone, any age.
- **Results by tag.** `connection_request_results` covers request statuses only, by current tags.
- **Inbox.** `social.linkedin_inbox` reads conversations and messages into
  `linkedin_inbox_conversations` and `linkedin_inbox_messages`. Thread IDs are `2-…`.
- **No DM sending anywhere in Tin.** Zernio can't send either: its LinkedIn page says
  "Inbox (DMs): No", and Tin's Zernio scopes are `posting,analytics,comments`.
- **DM endpoint, verified 11 Dec** with one test message from Alp's LinkedIn to Ege:
  - Request: `POST /voyager/api/voyagerMessagingDashMessengerMessages?action=createMessage`,
    body `{message: {body: {text, attributes: []}, renderContentUnions: [], originToken},
    mailboxUrn: urn:li:fsd_profile:<self>, trackingId, dedupeByClientGeneratedToken: false,
    hostRecipientUrns: [urn:li:fsd_profile:<ACo…>]}`, `csrf-token` header,
    `text/plain;charset=UTF-8`.
  - Response: HTTP 200 and `{value: {entityUrn, backendUrn, conversationUrn,
    backendConversationUrn (urn:li:messagingThread:2-…), senderUrn, body, originToken,
    deliveredAt}}`. The message showed once in the thread.
  - The same endpoint and fields are in LinkedIn's web bundle and in mautrix/linkedin.

## Goals

- From People, a member runs a campaign for one tag, such as `universe: In-house TA/Frac-TA`.
  Requests to that tag's people go out through the existing line, with an optional note.
- People who accept get one message from the member, a set number of days later.
- Per tag and per day, the campaign shows: requests queued and sent, accepted, acceptance rate,
  messaged, replied and reply rate. The same numbers show in People, in a Files report and in a
  daily Slack summary.

## Non-goals

- Multi-step sequences: a second follow-up, branching on reply, InMail.
- Writing replies or managing the conversation. Tin stops at the first reply.
- Agency outreach for Cruvo. It stays held until Kaan agrees (2026-12-07 spec).

## Anti-goals

- A second sender or a second set of limits for requests. Requests only ever go through
  `linkedin_requests`.
- A message to someone who replied, someone who isn't connected, or a customer.
- Resending anything uncertain.

## Approaches considered

1. **New workflow on the shared line (chosen).** A campaign queues requests through
   `linkedin_requests`, owns the message step and writes the results. It matches how profile
   viewers feeds the line, and Ege agreed to it.
2. **Extend `social.linkedin_requests`.** Messages would ride the sending run. Rejected: that
   run finishes when its line is empty, while messages wait days after acceptance. It would also
   mix "who to ask" into a run that only sends.
3. **A code package (`workflow.code`).** Rejected: packages can't reach the LinkedIn sandbox or
   Postgres.

## Design

### The workflow: `outreach.linkedin_campaign` (native, scheduled daily)

Inputs:
- `tag`: required, a People tag.
- `note`: optional, up to 300 characters.
- `message`: required, the DM body. It is plain text with `{first_name}` as the only field.
- `message_after_days`: default 2.
- `account`: the member whose LinkedIn sends. Use `ACCOUNT_EXECUTORS` / `account_of`.

`check_account` refuses at start if the member has no session.

A teammate may start the campaign on another member's account and it still queues requests
(decided with Ege, 11 Dec, so Kaan doesn't have to start it or turn anything on). This differs
from profile viewers, whose `asks()` only counts on a teammate's account, and applies to this
workflow only. The account owner keeps the last word: if they turned sending off on their
LinkedIn card, the campaign queues nothing, as `ConnectionRequests.ask` does today.

Each run does five steps, one activity each, with receipts as profile viewers uses them:
1. **Top up.** Queue requests for the tag's people who are `pickable` and not yet queued by this
   campaign, through a new `linkedin_requests.campaign_batch`. It works like `pick`, but leaves
   out anyone it can't ask instead of refusing. The run tops up only to the next weekday's
   capacity, so the shared line never holds a month of one campaign ahead of reads and People
   picks. The batch records the campaign (see Data).
2. **Accepted.** Call `read_accepted` for the member's waiting requests, the same helper the
   reads use, so acceptances don't wait for the viewers run.
3. **Message.** For each accepted request in this campaign that is `message_after_days` old and
   has no message, send one DM through the new sandbox kind (below). Use the same pacing as
   requests, with their own daily cap.
4. **Replies.** Read the inbox messages of this campaign's threads with the existing
   `linkedin_inbox_messages` kind, given conversation IDs. The first inbound message after the
   DM marks the person replied.
5. **Publish.** Write `people/linkedin-campaigns/<campaign>.md`: per day and in total, queued,
   sent, accepted, messaged, replied and the rates, with a line per person. Also write a short
   run summary that the project's Slack destination posts.

The run itself never sends a connection request. The member's `social.linkedin_requests` run
does that, as today.

### Data (migration 111)

- `linkedin_request_batches.campaign_id uuid NULL`: the saved workflow that queued the batch.
  `tag text NULL`: the tag as it was at queue time, so results don't shift when Attio retags.
- `linkedin_requests.note text NULL CHECK (length(note) <= 300)`.
- New `linkedin_messages`:
  - `id`, `project_id`, `member`, `record_id`, `request_id` (FK `linkedin_requests`),
    `campaign_id`, `tag`
  - `status`: queued, sending, sent, uncertain, refused, not_connected, replied, skipped
  - `origin_token uuid`
  - `conversation_id text` (the `2-…` thread), `message_urn text`
  - `queued_at`, `sent_at`, `replied_at`
  - unique (`request_id`), so a person gets at most one message per request
- `linkedin_sending` gains `message_daily_cap integer NOT NULL DEFAULT 25`, range 1–25.

### Sending a message

- New module `linkedin_messages.py`, copied into the sandbox like `linkedin_invitations.py`. It
  adds a new runner kind, `linkedin_message`. The steps:
  1. Run the `/me` check.
  2. Run a relationship read. Only `connected` goes on.
  3. POST `createMessage` with `hostRecipientUrns`.
- Outcomes mirror `_post_invite`:
  - 200 → `sent`, storing `backendConversationUrn` and `entityUrn`.
  - 3xx, 401, 403, 999 → stop and pause sending.
  - 429 → `limit`.
  - Other 4xx → `refused`.
  - Anything else → `uncertain`, never resent.
- The effect receipt is `linkedin_message_v1`. `originToken` is drawn once per message and kept
  on the row, so a retried activity repeats the same token.
- A message is skipped if the person replied, became a customer, or the member's sending is
  paused or off.

### People

- New `record_events`: `messaged` and `replied`.
- The timeline reads "Message sent" and "Replied to your message".
- The person's LinkedIn row shows "messaged dec 13" and then "replied".
- `connection_request_results` gains `messaged`, `replied` and `reply_rate`, plus an optional
  `campaign` filter that groups by the batch's stored tag instead of current tags.

### Consent

The sending consent ("Send connection requests from my LinkedIn …") doesn't cover messages. The
LinkedIn card gets a second switch, "Send one message to people who accept", with its own
`consent_version`. Messages stay off until the member turns it on. MCP can't turn it on.

### Registration

Follow the native checklist:
- `domain.py`, `catalog.py` (with `presentation.flow`), `workflows.py`
- `runtime.py`, `activity_lanes.py`
- `billing.py`: Tin-funded, like the other LinkedIn reads
- `ACCOUNT_EXECUTORS`
- the db projection lists
- `scripts/dump_catalog.py`

Rebuild the `tin-linkedin-*` sandbox image for the new kind, staging first.

## Order of work

1. **Note on requests.** Add the column, `customMessage` in `_post_invite`, and a test request
   with a note from Alp's LinkedIn, like the DM test, to verify the field.
2. **Campaign batches.** Add `campaign_id` and `tag` on batches, `campaign_batch`, and the
   workflow with steps 1, 2 and 5 only. This alone gives Kaan requests by theme with daily
   numbers.
3. **Messages.** Add the table, the sandbox kind, the consent switch and step 3.
4. **Replies.** Add step 4 and reply counts in results and People.
5. **Run on staging, then a first real Cruvo campaign.** Start with In-house TA/Frac-TA and a
   small `message_after_days` batch, read the output with Alp before widening.

## Notes

- In Cruvo, Kaan's LinkedIn is connected under Kaan's Tin account only (Alp's connection was
  removed on 11 Dec), so the campaign's `account` is Kaan.
- Native workflows don't post run summaries today (`run_summaries.supported()` covers procedure
  and code workflows). This workflow gets that support, so step 5's summary goes to the
  project's Slack destination (#cruvo-tin-notifications for Cruvo).

## Left to the builder

Activity names and the exact SQL, the report's layout, and the `presentation.flow` drawing.
Tests follow the profile viewers and requests suites, including a refused and an uncertain send.
