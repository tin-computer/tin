# Attio connection and CRM sync Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Projects connect Attio through OAuth in Integrations, and a native `people.crm_sync` run keeps People in step with the lists `crm/universes.yaml` maps.

**Architecture:** `attio_connection.py` follows `slack_connection.py` (client secret, non-expiring token, `complete` from the browser callback). `crm_sync.py` holds option B's CRM-neutral mapping, selection and tag logic, ported from `tin-clients/scripts/crm_universes/`, plus the People writes and re-sync removals. `crm_sync_activities.py` and a workflow in `workflows.py` run it, registered like `people.rate`.

**Tech Stack:** Python 3.12, FastAPI, Temporal, asyncpg, httpx, PyYAML (already present); vanilla JS.

**Spec:** `docs/superpowers/specs/2026-12-08-crm-attio-connection-design.md`

## Global Constraints

- Read-only in Attio: only GET `/v2/self`, POST `.../records/query` and `.../entries/query` (queries are reads), POST `/oauth/token`, POST `/oauth/revoke`.
- A list `crm/universes.yaml` does not name is never read.
- Managed tag prefixes, exactly: `universe: `, `tier `, `signal: `, `from: attio/`, `account: `. Tags at most 60 characters.
- Never delete or forget a person; leaving a list removes only managed tags carrying that list's provenance.
- Temporal history carries the run ID and counts only.
- The token never leaves Tin's credential store; logs and errors carry no token or provider body.
- Settings: `TIN_LITE_ATTIO_OAUTH_ENABLED`, `TIN_LITE_ATTIO_CLIENT_ID`, `TIN_LITE_ATTIO_CLIENT_SECRET`.
- Callback path `/integrations/callback/attio`; provider key `crm.attio`.

## Review Focus

1. An entry with neither a usable LinkedIn profile nor an email: skipped with a counted reason, the run continues. → Task 2 `test_select_skips_without_identifier`.
2. A person whose segment moved in Attio: old `universe:` tag removed, new added, person kept. → Task 3 `test_sync_moves_universe`.
3. A person who left the list: managed tags removed, a member's own tags stay. → Task 3 `test_sync_left_list_keeps_other_tags`.
4. Attio says the token is inactive (`/v2/self` → `active: false`) or answers 401: connection marked needs attention, run fails with a reconnect reason. → Task 1 `test_inactive_token_needs_attention`.
5. Mapping file missing or malformed: the run ends with a named input reason, no Attio call. → Task 3 `test_sync_without_mapping`.

---

### Task 1: Attio OAuth connection

**Files:** Create `src/tin_lite/attio_connection.py`, `tests/test_attio_connection.py`, `migrations/<next>_attio.sql`. Modify `settings.py` (three settings, validation like Slack), `integrations.py` (provider key, definition, configured check, authorization URL, disconnect revoke), `api.py` (callback route and `POST /api/integrations/attio/complete`), `static/app.js` (callback list and label).

**Interfaces — Produces:** `ATTIO_PROVIDER = "crm.attio"`; `AttioConnection(integrations)` with `complete(state, code, clerk_user_id)`, `token(project_id) -> str`, `revoke(connection)`; `AttioClient(http, token)` with `query(path) -> list[dict]` (paged, 500 a page).

- [ ] Tests: authorization URL carries client ID, redirect, `response_type=code`, `token_level=workspace`, S256 challenge; `complete` exchanges the code with the secret, reads `/v2/self`, stores the token sealed and the workspace name as label; inactive token marks attention; revoke tolerant of errors.
- [ ] Implement, run `uv run pytest tests/test_attio_connection.py`, commit.

### Task 2: Mapping and selection (pure)

**Files:** Create `src/tin_lite/crm_sync.py` (port of `universes.py` and Attio row reading), `tests/test_crm_sync.py`.

**Interfaces — Produces:** `load_mapping(text) -> Mapping`; `person_rows(entries, people, segment_field, companies) -> list[PersonRow]`; `account_index(...)`; `select(rule, rows, accounts) -> (list[Planned], Counter)`; `MANAGED`.

- [ ] Port the B tests (segment mapping, tier filter, company from fit, 60-character tags, no identifier skipped); commit.

### Task 3: Sync into People

**Files:** Modify `crm_sync.py` (`async def sync(conn, project_id, member, mapping, read) -> dict`), `tests/test_crm_sync.py` (DB tests).

- [ ] `sync` adds or matches each planned person with `records.add_person` and their tags, then for each mapped list removes managed tags (prefixes above, from this list) from people carrying `from: attio/<list>` who are not in the plan, and swaps a moved person's old managed tags. Returns counts: added, matched, moved, removed, skipped by reason.
- [ ] DB tests named in Review Focus 2, 3, 5; commit.

### Task 4: Native run and the card's Sync now

**Files:** Create `src/tin_lite/crm_sync_activities.py`. Modify `domain.py`, `catalog.py` (BuiltinWorkflow, on demand and daily, `integration_requirements` on `crm.attio`), `workflows.py` (workflow + registry), `runtime.py`, `activity_lanes.py`, `db.py` (ready line), `billing.py` (included, Tin-funded: no model, no provider cost), then `scripts/dump_catalog.py`.

- [ ] Activities `crm_sync_run` (read mapping from project files, read Attio, `sync`, progress, summary) and `crm_sync_failure`; workflow runs them; replay-safe (new workflow, no patches needed).
- [ ] Focused tests: catalog validation and the workflow registry tests pass; commit.

### Task 5: Local OAuth and count check, then staging

- [ ] `scripts/attio_local_check.py`: serves `http://localhost:8765/integrations/callback/attio`, opens the authorize URL, exchanges the code with the app secret from `env`, runs `crm_sync` reading and selection with a mapping file, prints counts only. Run with Alp.
- [ ] Push the branch to staging, set settings, connect on a staging project, sync, check the universe tab.
