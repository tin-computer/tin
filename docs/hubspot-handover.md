# Leads in HubSpot

A project connects HubSpot in Integrations, and `people.hubspot_handover` adds Tin's open leads
(a good fit who showed interest) to that account. Each lead becomes a contact with an owner, one
note (why they fit, what they did, what was written on LinkedIn) and one task with the next step.
The lead is then marked handed over in Tin and leaves its campaign.

Code: `hubspot_connection.py` (OAuth and the client), `hubspot_handover.py` (rules, matching and
what is written), `hubspot_handover_activities.py` and `HubSpotHandoverWorkflow` in
`workflows.py`. What a note says and which leads are open is shared with the
[Attio handover](crm-sync.md#handing-leads-over) in `crm_handover.py`.

## Connecting

HubSpot is an OAuth connection (provider `crm.hubspot`). The operator sets, in the host's runtime
environment:

- `TIN_LITE_HUBSPOT_OAUTH_ENABLED=true`
- `TIN_LITE_HUBSPOT_CLIENT_ID` and `TIN_LITE_HUBSPOT_CLIENT_SECRET`, from Tin's app in Tin's
  HubSpot developer account
- `TIN_LITE_INTEGRATION_CREDENTIAL_KEY`, which seals the tokens

The app's definition is `infra/hubspot-app`: four scopes (`oauth`, `crm.objects.contacts.read`,
`crm.objects.contacts.write`, `crm.objects.owners.read`) and the redirect URLs of production,
staging and `scripts/hubspot_local_check.py`. HubSpot takes it through its CLI, from that folder:
`hs account auth` once, then `hs project upload`. The client ID and secret are on the app's Auth
page in HubSpot.

In the client's account, the person who connects must be a Super Admin or have HubSpot
Marketplace Access. The app is privately distributed: the
client's account has to be on its allowlist, which holds up to 10 accounts besides test accounts.

Access tokens last 30 minutes; Tin renews them under the connection's refresh lock. A refused
renewal marks the connection as needing attention and the run asks for a reconnect.
Disconnecting deletes Tin's stored tokens. It does not revoke them in HubSpot, because another
Tin project connected to the same account may share them; an admin can uninstall the app there.

## The rules: `crm/handover.yaml`

```yaml
crm: hubspot
owners:
  default: sam@client.com             # website visitors and everyone else
  linkedin:                            # the LinkedIn account's name in Integrations, or its id
    Alex Doe: alex@client.com
linkedin_property: hs_linkedin_url     # optional; the contact property holding the profile
different_people: []                   # optional; ids of leads checked not to be a namesake
```

Every email must be a user in that HubSpot account, and every LinkedIn name one connected in
the project; otherwise the run stops before writing. Integrations doesn't always know what a LinkedIn
account is called; then use its `account` id from `list_integrations` (network.linkedin). The
LinkedIn account a lead came through decides the owner: the campaign's sender, else the teammate
whose post or profile they last engaged with, else the one teammate connected to them.

## What a run does

A run previews unless its `mode` is `send`. Both match every open lead and write
`crm/handover.md`, one row a lead with links, the owner and the next step, and no names.

1. A contact with the lead's LinkedIn profile or email is the lead. It gets the note and the
   task; the contact itself is never changed, its owner included.
2. A contact with the same first and last name and no LinkedIn profile may be the lead. Nothing
   is written, and the row says to check. If it is the same person, add their LinkedIn profile to
   the contact; if not, add the lead's id to `different_people`. Two contacts for one profile, or
   more namesakes than one search returns, are left the same way.
3. Anyone else becomes a new contact.

The client can create contacts, notes and tasks, and nothing else: no update, merge or delete.
Notes and tasks carry the lead's Tin link, and each lead is marked in Tin as soon as it is in
HubSpot, so a run that stopped halfway adds only what is missing. HubSpot's search can take a few
moments to show a new contact; the retry waits 30 seconds first. A lead HubSpot refuses stays open
and is tried again next run.

## A new client

1. Add their HubSpot account to the app's allowlist, and have their admin connect HubSpot from
   the project's Integrations.
2. Commit `crm/handover.yaml` and run a preview. Settle the leads to check.
3. Run it with `mode: send`, look at the contacts in HubSpot, then save it daily.
