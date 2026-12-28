# CRM lists in Leads (Attio)

A project connects Attio in Integrations, and `people.crm_sync` brings the people on the
Attio lists the project maps into People, each tagged with their universe. The sync runs on
demand and daily (07:00 by default). Attio stays the source of truth. Tin reads the mapped lists and, when the mapping names a handover list, adds its leads to that one list; it changes nothing else.

Code: `attio_connection.py` (OAuth and the client), `crm_handover.py` (leads into the handover list), `crm_sync.py` (mapping,
selection, People writes), `crm_sync_activities.py` and `CrmSyncWorkflow` in `workflows.py`.

## Connecting

Attio is an OAuth connection (provider `crm.attio`), like Slack's: client secret, PKCE, a
workspace-level token that does not expire. The operator sets, in the host's runtime
environment:

- `TIN_LITE_ATTIO_OAUTH_ENABLED=true`
- `TIN_LITE_ATTIO_CLIENT_ID` and `TIN_LITE_ATTIO_CLIENT_SECRET`, from Tin's app at
  build.attio.com
- `TIN_LITE_INTEGRATION_CREDENTIAL_KEY`, which seals the token

The app asks for four read scopes: `record_permission:read`, `object_configuration:read`,
`list_entry:read` and `list_configuration:read`. Its redirect URIs are
`<origin>/integrations/callback/attio` for staging and production, plus
`http://localhost:8765/integrations/callback/attio` for `scripts/attio_local_check.py`.
The app stays unpublished: an unpublished Attio app works in up to 25 workspaces, and a
published one may not keep the localhost redirect.

On completion Tin reads `GET /v2/self`, refuses an inactive token or a missing scope, and
labels the connection with the workspace's name. Attio connects the workspace the browser
is signed into; check the card's label before the first sync. Disconnecting revokes the
token. A 401 or 403 later marks the connection as needing attention and the run asks for a
reconnect.

## The mapping: `crm/universes.yaml`

A project file, written with the founder (or by their coding agent). Lists it does not
name are never read.

```yaml
crm: attio
lists:
  - list: hr_complaint_signal_wave_1   # Attio list slug
    segment_field: segment             # entry attribute holding the segment
    universes:                         # universe in Tin: [segments in Attio]
      In-house TA/Frac-TA: [In-house TA, Fractional / independent]
      Agency: [Agency, Agency or independent]
    include:
      tier_prefix: ["01", "02", "08"]  # optional: keep only these tiers
accounts:                              # optional company lists; adds `account: <segment>`
  - list: kaan_alp_s_target_accounts
    segment_field: segment
```

A segment may map to one universe only. A person on two lists keeps the first list's
universe. A missing or malformed file, or a slug the workspace does not have, ends the run
with a named input reason and no People writes.

## What a sync does

1. Reads the people and companies records, the account lists, then each mapped list.
2. Selects entries: a LinkedIn profile or an email is required; unmapped segments and
   excluded tiers are left out and counted by reason.
3. In one transaction, adds or matches each person through the People records layer and
   gives them the managed tags: `universe: `, `tier `, `signal: `, `from: attio/<list>`,
   `account: ` (each at most 60 characters).
4. For everyone carrying a `from: attio/` tag, removes managed tags the plan no longer
   wants: a moved segment swaps its universe, a person who left the list loses the managed
   tags. Tags a member added stay. Nobody is deleted or forgotten.
5. Writes `crm/sync.md` with counts only (added, matched, moved, left, skipped by reason).

Running it again with nothing changed adds no one. Temporal history carries the run ID and
counts, never rows or the token.

## A new client

1. Install Tin's Attio app in their workspace by connecting from their project's
   Integrations, signed into their Attio.
2. Commit `crm/universes.yaml` naming their lists and segments.
3. Run the sync once from My system and read `crm/sync.md`; then save it daily.

## Handing leads over

Add the list Tin writes its leads to, by slug. Create the list in Attio first (on People); Tin
never creates or changes a list.

```yaml
handover:
  list: tin_leads
```

Each run, every open lead (a good fit who showed interest) goes onto that list: matched to the
Attio person by LinkedIn profile, or added as a new person, with one note saying why they fit,
what they did and what was written on LinkedIn. The lead is then marked handed over in Tin, so
it leaves its campaign and the leads Tin reports equal the people it added. A person already on
the list gets nothing more.

Adding needs three more permissions on Tin's Attio app (`record_permission:read-write`,
`list_entry:read-write`, `note:read-write`) and the workspace to connect Attio again. Until
then the sync still reads, and crm/sync.md says no leads were handed over and why.
