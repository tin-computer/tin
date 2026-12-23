# Rule campaign Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A campaign can carry a rule (sources, lowest fit, people a day) and the sender's daily
run enrolls the open leads that match, so high-fit profile viewers and site visitors get a
connection request with no message.

**Architecture:** Three nullable columns on `campaigns` hold the rule. `campaign_run.rule_people`
picks who matches, as `tag_people` does for a tag; `campaigns_enroll` enrolls them before tag
campaigns share the room. The leads service, HTTP API and MCP take `rule` on create and update.

**Tech Stack:** Python, asyncpg, Postgres migrations, FastMCP, packaged JS.

**Spec:** `docs/superpowers/specs/2026-12-23-rule-campaign-design.md`

## Global Constraints

- Sources are exactly `profile_view` and `site_visit`.
- `rule_fit_min` default 3 (today's 1 to 4 scale; 70 once #753 lands), allowed 1 to 99.
- `rule_daily` default 5, allowed 1 to 25.
- A campaign has a tag, a rule, or neither, never both.
- Requests go only through the sender's line; no new sender, no new limits.
- No eyebrows in UI; no "we" in docs, commits or PR text.

## Review Focus

- A lead whose only `visited` event is a colleague's company visit (`detail.source =
  'rb2b_company'`) must not match `site_visit`.
- A profile view of another member's profile must not match for this sender.
- A lead with no fit, or a fit under the threshold, never matches.
- Room of 0: nobody is enrolled, and the quota never lifts the room.
- A lead a member took out of any campaign, or who was in this one before, is not taken again.

---

### Task 1: The rule on the row

**Files:**
- Create: `migrations/130_campaign_rule.sql`
- Modify: `src/tin_lite/campaigns.py`
- Test: `tests/test_campaign_rule.py`

**Interfaces:**
- Produces: `campaigns.RULE_SOURCES = ("profile_view", "site_visit")`,
  `campaigns.checked_rule(rule: Any) -> dict | None` (returns
  `{"sources": [...], "fit_min": float, "daily": int}`; `None` or `{}` in means no rule; raises
  `CampaignError("invalid", ...)`), `campaigns.set_rule(conn, project_id, campaign_id, rule) ->
  None` (refuses a tag campaign with `CampaignError("conflict", ...)`), `campaigns.rule_of(row)
  -> dict | None`, `campaigns.rule_words(rule) -> str`.

- [ ] Migration: `rule_sources text[]`, `rule_fit_min numeric`, `rule_daily integer` with a
  check that all three are null or all set, `rule_daily BETWEEN 1 AND 25`, and
  `tag IS NULL OR rule_sources IS NULL`.
- [ ] Tests: `checked_rule` defaults (`{"sources": ["profile_view"]}` → fit_min 3, daily 5),
  refuses an unknown source, an empty list, daily 0 and 26, fit 0 and 100; `set_rule` on a tag
  campaign is refused; `rule_words({"sources": ["profile_view", "site_visit"], "fit_min": 3,
  "daily": 5}) == "Takes profile viewers and site visitors with a fit of 3 or more, 5 a day"`.
- [ ] Implement, run `uv run pytest tests/test_campaign_rule.py -q`, commit.

### Task 2: Who matches, and enrolling them

**Files:**
- Modify: `src/tin_lite/campaign_run.py`, `src/tin_lite/campaign_run_activities.py`
- Test: `tests/test_campaign_rule.py`

**Interfaces:**
- Consumes: `campaigns.rule_of`.
- Produces: `campaign_run.rule_people(conn, project_id, sender, campaign, limit) -> list[UUID]`.

- [ ] Tests (real migrations, `collection_db`): a viewer of the sender with fit 3 is taken; fit
  2 and unrated are not; a viewer of another member is not; a lead with their own `visited`
  event is taken under `site_visit` and one with only a company visit is not; a customer, a
  closed lead, a lead in another campaign, and one a member removed are not; order is best fit
  first then latest view or visit; `limit` cuts.
- [ ] Tests for `campaigns_enroll`: with a rule campaign of daily 2 and four matches, the run
  enrolls two with reason "Viewed your profile or visited the site and fits"; with room 0,
  none; `finish_done` leaves a rule campaign unfinished.
- [ ] Implement `rule_people`: open person leads on LinkedIn with `icp_fit >= fit_min` and an
  event: `kind = 'viewed' AND event_key LIKE 'linkedin:viewed:' || sender || ':%'`, or
  `kind = 'visited' AND detail->>'source' IS DISTINCT FROM 'rb2b_company'`; then `pickable` and
  the same enrollment and customer exclusions as `tag_people`.
- [ ] In `campaigns_enroll`, enroll rule campaigns first with `min(rule daily, room)`; keep them
  out of `found` (the model's placement) and out of the tag share. In `finish_done`, treat a
  rule like a tag.
- [ ] Run `uv run pytest tests/test_campaign_rule.py tests/test_campaign_run.py -q`, commit.

### Task 3: Setting and showing it

**Files:**
- Modify: `src/tin_lite/leads.py`, `src/tin_lite/leads_api.py`, `src/tin_lite/mcp_server.py`,
  `src/tin_lite/static/campaigns.js`, `docs/leads-campaigns.md`
- Test: `tests/test_campaign_rule.py`, `tests/test_lead_tools.py`

**Interfaces:**
- Consumes: `campaigns.checked_rule`, `set_rule`, `rule_of`, `rule_words`.

- [ ] `Leads.create_campaign(..., rule=None)` and `update_campaign(..., rule=None)` (`{}` clears
  it); campaign rows and the campaign page answer carry `rule` and `rule_words`.
- [ ] HTTP create and PATCH bodies, and MCP `create_campaign` / `update_campaign`, take `rule`;
  the tool docstrings say the sources, the defaults and that the sequence should be one
  connection request.
- [ ] `campaigns.js`: the numbers line adds `rule_words` lowercased where the tag's words go;
  the empty state says its rule has matched nobody yet.
- [ ] Docs: a "Campaigns that take a rule" section in `docs/leads-campaigns.md`.
- [ ] Run the campaign, leads and MCP tests, ruff and import-linter; commit.
