# CRM lists into People, by universe

Date: 2026-12-07. Status: draft for approval. First client: Cruvo.

## Intent

Clients keep their outreach lists in their own CRM (Cruvo: Attio; others: HubSpot, Salesforce,
Pipedrive, a sheet). Tin already sees what those people do: reactions to the team's posts,
profile views, site visits, connection requests and acceptances. Linking the two lets a client
see their whole outreach system in Tin, split into **universes**: the groups they sell to
differently. Cruvo's universes are Exec search, In-house TA / Frac-TA, Agency and VCs. Another
client defines its own.

## Goals

- People from mapped CRM lists appear in the project's People, each in one universe.
- People shows a tab per universe with its count; connection results compare universes.
- Works for any CRM: nothing in Tin is specific to one CRM.
- Re-running keeps Tin in step with the CRM: new people come in, people who moved segment move
  universe, people who left a list leave that universe.

## Non-goals (v1)

- Writing anything back to the CRM. The CRM stays in charge; Tin mirrors it.
- A CRM connection inside Tin (Tin holding the CRM key, a scheduled Tin job). That is option A,
  on hold until B is proven.
- Custom fields, reply/email events and a first-class "list membership" record in Tin. Tags
  stand in for v1 (see Later).
- Companies as records. Target accounts become a tag on the people who work there.

## Anti-goals

- Contacting or buying anything for imported people. Adding someone never does.
- Importing people who are not marketing contacts: a client's job candidates (Cruvo's
  "Hummingbird – Founding AI Engineer Longlist") must never be imported. Only lists the mapping
  names are read; a new list stays out until someone maps it.
- Duplicates. Tin matches on LinkedIn profile, then email.
- A CRM key in Tin, a project file, a log or the conversation.

## Approaches considered

- **A. Tin reads the CRM itself** (built-in connection, scheduled job, an adapter per CRM).
  Hands-off once built, but weeks of work and a reviewed adapter per CRM. On hold.
- **B. The client's coding agent pushes into Tin over MCP** (chosen). The agent reads the CRM
  with the client's key and calls `add_people` / `tag_people`. Works with any CRM on day one;
  stays current only when someone re-runs it. The Tin changes it needs are reused by A later.
- **C. Custom API connection plus a per-client workflow package.** Rejected: hand-written
  mapping per client, and workflow packages cannot write People today.

## Decisions made with the founder

1. The CRM is the source of truth; Tin mirrors it, never writes back.
2. Option B first.
3. Universe comes from the list's own segment field. The "(to confirm)" marker on Cruvo's tiers
   is ignored for now.
4. First list: Attio "HR complaint signal: wave 1" (`hr_complaint_signal_wave_1`), plus
   "Kaan/Alp's Target Accounts" (`kaan_alp_s_target_accounts`) for company tagging.
5. v1 imports **1,481 people**: the list's top tiers. The rest (about 4,100 more with a
   universe) come later by widening the mapping.
6. Invites to these people go through Tin from **Kaan's LinkedIn** (his Tin login, his
   LinkedIn connected), matching Cruvo's note "I'm Kaan from Cruvo". The Tin team runs the
   import for v1.
7. Universe tabs show **the count only** in v1. Acceptance per universe comes from
   `connection_request_results` over MCP.
8. Each person shows name (opening their LinkedIn profile), headline, company, position and
   tags, as People already does.

## Cruvo v1 mapping

Segment → universe (entry field `segment`):

| Segment | Universe |
|---|---|
| In-house TA, Fractional / independent | In-house TA/Frac-TA |
| Executive search | Exec search |
| Agency, Agency or independent | Agency |
| VC talent | VCs |
| Role unclear, Between roles, Not in TA/HR, Works at a vendor, Profile removed | not imported |

Tier filter (entry field `tier`, leading two digits): import 01, 02, 03, 04, 05, 06, 08. Leave
out 07, 09, 10, 11. Measured 2026-12-07:

| Universe | People |
|---|---|
| In-house TA/Frac-TA | 793 |
| Agency | 559 |
| Exec search | 54 |
| VCs | 75 |
| **Total** | **1,481** |

### Widened the same day (v2)

After v1 went in, the founder widened the tier filter to 01–08 and 10: tier 07 (fractional and
exec-search partners without a signal yet) and tier 10 (agency recruiters without a signal).
Measured 2026-12-07: 3,603 people (In-house TA/Frac-TA 1,159, Agency 2,060, Exec search 309,
VCs 75), plus one without a LinkedIn profile or email. Still left out: tier 09 (1,996 in-house
people whose company was judged too large, too early or unknown; Attio holds no employee counts,
so that judgement was checked by hand: of 50 randomly chosen "too large" companies, 42 are over
200 employees, 4 are 20–200 and 4 couldn't be identified) and tier 11 (142, role unclear).
Agency invites stay held. Imported into Cruvo's live project the same day: 3,603 people, every
universe and tier count in Tin matching the plan.

## What the list holds (measured 2026-12-07)

- 5,742 entries, one per person, no repeats. 99.9% have a LinkedIn URL; 6 have an email;
  14 are linked to an Attio company. Employer is otherwise only text in `company_fit`
  ("Too large at Anthropic", "at Talentful", "employer unknown").
- Entry fields: tier, segment, intent, competitor, bottleneck, pain_point, post_link,
  signal_date, what_they_said, company_fit, hiring_need, follows_competitor, open_to_work,
  customer_signal. No outreach-status fields.
- Duplicates: 1 pair of Attio records shares a LinkedIn profile; 4 people are also in
  Startup-Operator Recruiters, 6 in Cruvo Outreach Contacts. Tin's matching absorbs all of them.
- Target Accounts: 229 companies, entry `segment` Exec Search (117) / In-house TA (112).

## The design

### In Tin: universe tabs (the one Tin change in v1)

A universe is a tag with the reserved prefix `universe: ` (for example
`universe: In-house TA/Frac-TA`). People shows one tab per universe tag present in the project,
after the built-in tabs, with its count; the tab lists people carrying that tag, **including
people who are a member's imported LinkedIn connections** (unlike All people), so the count
matches what the client imported. *(Builder-check call.)*
`connection_request_results` already groups by tag, so per-universe acceptance needs no change.
`list_people` already filters by tag. No new table. A project with no universe tags looks as it
does today. Follows Tin's UI rules (no eyebrows). Needs a staging run before merging; merging
deploys.

### The skill (agent side)

v1 lives in `tin-clients` and the Tin team runs it for Cruvo, with Cruvo's Attio key from the
gitignored `.env` in Cruvo's checkout. The key never enters Tin or a project file. Imports run
as a Tin team member's MCP login; invites are sent later from Kaan's own login.
*(My call, from decision 6.)*

Steps, the same for every CRM:

1. Read the project's mapping file from Tin project files (`crm/universes.yaml`).
2. Read each mapped list from the CRM (the only CRM-specific step; Attio over its REST API with
   the key from the client's gitignored `.env`).
3. Keep entries that pass the mapping's segment and filter rules.
4. Normalise each person: LinkedIn URL, email, name, headline (Attio `job_title`), company
   (from the CRM's company link, else parsed from `company_fit`: text after "at ", none for
   "employer unknown" / "no current employer").
5. Push with `add_people` in calls of up to 1,000, with tags:
   - `universe: <name>`
   - `tier <NN>` (two digits)
   - `signal: <intent>` (named "signal" because Tin's own `intent` field means hot/warm/cold)
   - `from: attio/<list slug>`
   - `account: <segment>` when their company is in Target Accounts
6. On a re-run, compare with the previous run and use `tag_people` to move or remove
   universe and tier tags. `list_people` returns at most 500 people and leaves out imported
   connections, so the skill keeps its own record of the last run: Tin person IDs and the tags
   it set, no names or other details, in a gitignored state file beside the skill. Never forget
   or delete a person. *(Builder-check call.)*
   One universe per person is the skill's rule, not Tin's: if a person matches two, the first
   mapped list wins and the report names the conflict. *(Builder-check call.)*
7. Print a short report: added, matched, moved, removed, skipped (with why), LinkedIn coverage.
   Never print people's details in bulk.

Mapping file, written once per project and committed with `commit_project_changes`:

```yaml
crm: attio
lists:
  - list: hr_complaint_signal_wave_1
    segment_field: segment
    universes:
      In-house TA/Frac-TA: [In-house TA, Fractional / independent]
      Exec search: [Executive search]
      Agency: [Agency, Agency or independent]
      VCs: [VC talent]
    include:
      tier_prefix: ["01", "02", "03", "04", "05", "06", "08"]
accounts:
  - list: kaan_alp_s_target_accounts
    segment_field: segment
```

A list not named here is never read.

## Outreach Tin can see

The HR list has no status fields in Attio. Tin counts invites it sent and acceptances it
reads. For per-universe tracking to show anything, this list's LinkedIn invites go through Tin
(`send_connection_requests`), not through Cruvo's own scripts. This is Cruvo's call; v1 assumes
it.

## Before Kaan sends invites

From Cruvo's own files in Tin (read 2026-12-07). The import doesn't wait on these; invites do.

- **Agency invites are held.** Cruvo's ICP disqualifies contingent and rec-to-rec agencies and
  search firms over about 5 people (`company.md` §3, `context/icp-and-positioning.md` §1.3).
  `universe: Agency` (559 people, mostly Attio tier 08 "Agency recruiter") is imported and
  tracked, and not invited until Kaan says agencies are a target.
- **One sender on his LinkedIn.** Tin's earlier run on Kaan's account was paused on 30 Oct so
  Tin and his own sends stay under LinkedIn's limit; Alp runs outbound through Unipile.
- **No note.** Cruvo's drafts carry a connection note; Tin's request has none.
- **First invites:** In-house TA/Frac-TA, VCs, Exec search; skip the person at a current
  customer (Hummingbird) and anyone Kaan names. Exec search targets boutiques of 1 to 5,
  which the list doesn't record; Frac-TA needs its own wording.

## Later

- Widen Cruvo's mapping to the remaining tiers, then other lists (Cruvo Outreach Contacts as
  Exec search, Startup-Operator Recruiters).
- Custom fields in People (pain point, competitor, stage) for per-universe insight.
- Reply / email events mapped from CRM statuses, for lists worked outside Tin.
- List membership recorded in Tin instead of `from:` tags.
- Option A when several clients use this and re-running becomes the pain.
- Where the skill ships for other clients (Tin's public plugin, run by each client's agent).
- Invited / accepted counts on each universe tab.

## Left to the builder

- Tab order and labels within the People UI rules; how the reserved prefix is shown in the tab
  (the prefix need not show).
- The skill's file layout and the company-name parser's details.
- Test fixtures: a plausible but unusable list (missing segment, malformed LinkedIn URL,
  unmapped list) alongside a good one.
