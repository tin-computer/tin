# Read your LinkedIn inbox

`social.linkedin_inbox` reads a member's LinkedIn inbox conversations and messages from the last
14 days (configurable up to 90 days) using their saved LinkedIn session, keeps them in Postgres,
writes the window's conversations and messages to project Files (`social/linkedin/inbox/`), and
exposes them directly over MCP via `read_linkedin_inbox`.

## Inputs

- `days` (integer, 1–90, default `14`): how many recent days of active conversations and messages
  to read.
- `account` (optional string): another project member's Tin user ID (from `list_integrations`'s
  `network.linkedin.accounts`) to read their connected LinkedIn inbox in the cloud instead of
  the starter's.

## How it runs

1. **Prepare (`linkedin_inbox_prepare`):** verifies the saved LinkedIn session and pins the run's
   window start (`since = run.created_at - days`).
2. **List conversations (`linkedin_inbox_conversations`):** pages through
   LinkedIn's messenger GraphQL query `messengerConversations` (category `INBOX`, newest first,
   paged by `lastUpdatedBefore`, paused between requests) until conversations fall older than
   `since`, upserting conversation metadata into `linkedin_inbox_conversations`.
3. **Read messages (`linkedin_inbox_messages`):** picks conversations in the window that are new,
   have activity since their last sync, or were synced with a narrower window, and fetches
   them with the `messengerMessages` query (paged back by `deliveredAt`) inside bounded sandbox batches
   (chronological messages stored in `linkedin_inbox_messages`). Auth, challenge, rate-limit or
   access-denied errors stop the run; an error on one conversation marks only that thread unread
   and continues.
   Both queries go to `/voyager/api/voyagerMessagingGraphQL/graphql`; the older REST messaging
   endpoints now answer 403. The query IDs are pinned in `linkedin_inbox.py` and change when
   LinkedIn ships a new messaging client; the module docstring says how to find the current ones.
4. **Publish (`linkedin_inbox_publish`):** renders the window's conversations and messages as
   `social/linkedin/inbox/<date>-<run>.json` (`tin.social.linkedin_inbox.v1`) and
   `social/linkedin/inbox/<date>-<run>.md` in project Files.

## MCP access

Agents can both run the workflow (`create_project_workflow` / `start_project_workflow` for
`social.linkedin_inbox`, with optional `days` and `account`) and read the synced inbox directly
with the read-only MCP tool `read_linkedin_inbox(project_id, days=14, account=None, query=None,
unread_only=False, limit=50)`.

## Billing

Included, with no charge to the founder, under `tin-funded-linkedin-inbox-v1`. Tin pays the
dedicated LinkedIn sandbox compute.
