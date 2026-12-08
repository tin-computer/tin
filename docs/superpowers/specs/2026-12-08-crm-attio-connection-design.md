# CRM connection in Tin, Attio first

Date: 2026-12-08. Status: draft for approval. Follows
[CRM lists into People, by universe](2026-12-07-crm-universes-design.md) (option B, shipped for
Cruvo: 3,603 people imported by a coding agent over MCP).

## Intent

Option A from that design. Clients should keep People in step with their CRM without anyone
running a script: connect the CRM once in Integrations, say which lists Tin may read, and Tin
syncs. For every client, not only Cruvo. Attio first; HubSpot and Pipedrive later, each as a
small reader on a shared sync.

## Goals

- An Attio card in Integrations: the founder connects through Attio OAuth with read-only scopes.
- A sync run that reads the mapped lists and writes People with the same tags and matching as
  option B (`universe: …`, `tier NN`, `signal: …`, `from: attio/<list>`, `account: …`).
- Re-syncs move people between universes and remove managed tags from people who left a list.
- Started by hand ("Sync now" on the card, or MCP), then daily on Tin's existing schedules.
- Cruvo moves over by connecting Attio: their 3,603 people match existing records, no duplicates.

## Non-goals (v1)

- Writing to the CRM. The CRM is the source of truth.
- A mapping screen in Tin (option 2, later). Mapping stays the project file the client's agent
  writes, `crm/universes.yaml`, exactly as in option B.
- Attio webhooks, custom fields in People, other CRMs.

## Anti-goals

- Reading a list the mapping does not name (Cruvo's candidate longlist must never come in).
- The key anywhere but Tin's encrypted credential store: not a project file, log, run history,
  the conversation or a sandbox.
- Deleting or forgetting a person because they left a list.
- Contacting anyone because they were imported.

## Approaches

Picked with the founder (2026-12-08): **1, Tin connects to each CRM itself; the client's coding
agent sets up the mapping**. Rejected for now: 2, a setup screen in Tin (largest piece, can sit on
top of 1 later); 3, an aggregator such as Merge.dev (third party in the data path and a paid
provider, worth it only for a long tail of CRMs).

## Design

**Connection, `crm.attio`, through OAuth** (the founder's choice, 2026-12-08). Tin's Attio app
is created at build.attio.com: OAuth on, read scopes only (`record_permission:read`,
`object_configuration:read`, `list_entry:read`, `list_configuration:read`), redirect URIs
`{TIN_LITE_PUBLIC_URL}/integrations/callback/attio` for staging and production. An unpublished
app works at once for up to 25 workspaces (installers see "not yet approved"); App Store review
(up to a week) comes before wider use. The card sends the founder to
`https://app.attio.com/authorize` (`response_type=code`, `state`, workspace-level token, PKCE
S256); the callback exchanges the code at `https://app.attio.com/oauth/token` with the client
secret. Attio access tokens do not expire and have no refresh token, so there is no refresh lock.
Tin checks the token with `GET /v2/self` (workspace name and granted scopes; `active: false`
means *needs attention*), stores it encrypted with the integration credential key, and on
Disconnect revokes it at `https://app.attio.com/oauth/revoke` and deletes it. Settings:
`TIN_LITE_ATTIO_OAUTH_ENABLED`, `TIN_LITE_ATTIO_CLIENT_ID`, `TIN_LITE_ATTIO_CLIENT_SECRET`
(secret), validated like PostHog's (https public URL, credential key). Migration adds
`crm.attio` to the provider constraints (as 045 did). Same state/PKCE handling as PostHog's
`posthog_connection.py`.

**Mapping.** `crm/universes.yaml` in the project's files, the format option B already uses. The
card shows the mapped lists and the last sync's counts, or says the mapping is missing.
*(Call: reuse the file; no new table or MCP tool in v1.)*

**Sync, `people.crm_sync`.** A native Temporal workflow registered explicitly in `catalog.py`,
`workflows.py` and the worker. Activities read Attio (identifiers only in history), compute the
rows with option B's CRM-neutral code ported into Tin (`crm_sync.py`; Attio reading in
`attio_connection.py`), and write through `people_records` (`upsert_person`, tags). Re-sync
state needs no file: Tin finds people carrying `from: attio/<list>` and removes managed tags from
those not in the list now. Included in billing: no model calls, no provider cost to Tin.
Partial data (an entry without LinkedIn or email) is skipped with a counted reason, never a
failed run.

## Testing

- **Local:** fixture tests for the reader, the mapping and the re-sync, including a plausible but
  unusable list (missing segment, malformed LinkedIn URL, an unmapped list). Then a read-only dry
  run of the sync core against Cruvo's real Attio, key from Cruvo's gitignored `.env`, printing
  counts only. They must equal the 3,603 already imported. The full app does not run locally
  (no Postgres, Temporal or Clerk on this machine; docs/staging.md).
- **With Kaan:** deploy the branch to staging, connect Attio on a staging test project with
  Kaan, sync, and read the universe tab and counts together.
- Production only after that, by merge with the founder's go-ahead.

## Left to the builder

Card wording within the no-eyebrows rule; schedule wiring; activity split and batch sizes.
