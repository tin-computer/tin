# CRM lists into People by universe: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Bring 1,481 people from Cruvo's Attio list "HR complaint signal: wave 1" into Cruvo's Tin People, each tagged with a universe, and show a tab per universe in People.

**Architecture:** Two repositories. In `tin` (this repo), People's page derives one tab per `universe: <name>` tag (Task 1); nothing server-side changes. In `tin-clients`, a Python package `scripts/crm_universes/` turns a CRM list plus a mapping into `add_people` batches and `tag_people` removals, and an agent skill drives it: the script never talks to Tin, the agent calls Tin's MCP tools with the files the script writes (Tasks 2–5). Task 6 is Cruvo's first run.

**Tech Stack:** Vanilla JS + Playwright `node --test` (tin); Python 3 stdlib + PyYAML, pytest via `uv run --with` (tin-clients).

**Spec:** `docs/superpowers/specs/2026-12-07-crm-universes-design.md`

## Global Constraints

- The CRM stays in charge: nothing writes to Attio.
- A list the mapping does not name is never read (Cruvo's "Hummingbird – Founding AI Engineer Longlist" must never be imported).
- The Attio key comes from the environment or the gitignored `.env` of Cruvo's checkout; it never enters Tin, a project file, a log, a committed file or the conversation.
- Never print people's details in bulk; reports are counts and reasons.
- Tags: at most 60 characters each, 20 per person (`people_records.py:66-67`). Managed tag prefixes, exactly: `universe: `, `tier `, `signal: `, `from: attio/`, `account: `.
- The skill never forgets or deletes a person in Tin; leaving a list only removes managed tags.
- Tin UI: no eyebrows (AGENTS.md "No eyebrows").
- Tin: work on a branch; run the People change on staging before merging; merging to main deploys to production and needs the founder's go-ahead (AGENTS.md, `docs/staging.md`).
- tin-clients: branch first; it holds no credentials.
- `company` is sent only when parsed from `company_fit`; otherwise left out, so Tin fills it from a "Title at Company" headline itself (`people_records.fill_company`).
- Imported people get no ICP or fit until they react, view a profile or visit (`people_icp.unscored`); the universe tab is what groups them. Nothing in this plan starts a rating run.
- Cruvo v1 mapping and tier filter exactly as the spec's "Cruvo v1 mapping"; expected v1 total **1,481** (In-house TA/Frac-TA 793, Agency 559, Exec search 54, VCs 75).

## Review Focus

1. **A re-run after Cruvo moved someone's segment in Attio**: the old `universe:` tag is removed and the new one added, the person stays. → Task 4 `test_moved_segment_removes_old_universe`.
2. **A person dropped from the Attio list**: all their managed tags go, their other tags (a teammate's) stay, the person is not deleted. → Task 4 `test_left_list_removes_only_managed_tags`.
3. **An entry with no usable LinkedIn profile and no email** (none, a `/sales/lead/` link, a company page): skipped with a named reason, the run continues. → Task 2 `test_normalise_skips_without_identifier`.
4. **A long signal value** pushing a tag past 60 characters: the tag is shortened, never rejected by Tin mid-batch. → Task 2 `test_tags_never_exceed_60`.
5. **A universe tab when some of its people are a member's imported LinkedIn connections**: they count in the universe tab (and still stay out of All people). → Task 1 `universe tabs count imported connections`.

---

### Task 1: Universe tabs in People (repo `tin`)

**Files:**
- Modify: `src/tin_lite/static/people.js` (`SEGMENTS` ~17, `segmentPeople` ~229, tab render ~366)
- Modify: `docs/people-records.md` (section "The People view": one paragraph on universe tabs)
- Test: `web/people.browser.test.js`

**Interfaces:**
- Consumes: `person.tags: string[]` already in the People payload (`people_records.py:876`); `person.imported: boolean`.
- Produces: tab key `universe:<name>` where `<name>` is the tag with the `universe: ` prefix removed; tab label `<name> <count>`.

Rules: one tab per distinct universe tag present on any person, after the built-in tabs, ordered by name (locale compare). A universe tab lists everyone carrying the tag, **including** `imported` people. Prefix match is exact `universe: `, case as written. No universe tags → the tab row is unchanged.

- [ ] **Step 1: Write the failing test** in `web/people.browser.test.js`:

```js
test("universe tabs count imported connections", {timeout: 120000}, async () => {
  const people = [...syntheticPeople(), ...visitorPeople()];
  // Two ordinary people in Agency, one imported connection in VCs, one plain tag that is not a universe.
  people[0].tags = ["universe: Agency", "tier 08"];
  people[1].tags = ["universe: Agency"];
  const imported = people.find(p => p.imported);
  imported.tags = ["universe: VCs"];
  people[2].tags = ["batch 1"];
  const {server, base} = await serveApp({engagers: true, people});
  const browser = await chromium.launch({headless: true});
  try {
    const {page, context, errors} = await openApp(browser, base, {url: "/people"});
    await page.locator(".people-table").waitFor();
    const tabs = await page.locator(".people-sections .workflow-section").allTextContents();
    assert.deepEqual(tabs.slice(-2), ["Agency 2", "VCs 1"]);
    assert.ok(!tabs.some(t => t.startsWith("batch 1")));
    await page.getByRole("tab", {name: "VCs 1"}).click();
    assert.deepEqual(await page.locator(".people-table tbody td.is-name").allInnerTexts(), [imported.name]);
    // All people still leaves imported connections out.
    const all = tabs.find(t => t.startsWith("All people"));
    assert.equal(all, `All people ${people.filter(p => !p.imported).length}`);
    assert.deepEqual(errors, []);
    await context.close();
  } finally {
    await browser.close();
    server.close();
  }
});
```

If `syntheticPeople()`/`visitorPeople()` contain no `imported` person, add one to the test's own array (copy a person, set `imported: true`, new `id`) rather than changing the shared fixture.

- [ ] **Step 2: Run it and see it fail**

Run: `node --test --test-name-pattern="universe tabs" web/people.browser.test.js`
Expected: FAIL on the `tabs.slice(-2)` assertion.

- [ ] **Step 3: Implement in `people.js`**: a helper `universesOf(people) -> string[]` (sorted names), tabs appended after `SEGMENTS` in the tab render, and in `segmentPeople(key)` a branch for keys starting `universe:` that filters `everyone` (not the non-imported subset) by tag. Keep the existing tests' expected tab lists passing (they have no universe tags).

- [ ] **Step 4: Run the People tests**

Run: `node --test web/people.browser.test.js`
Expected: all pass.

- [ ] **Step 5: Document** in `docs/people-records.md`, under "The People view": a universe is a tag starting `universe: `; each gets a tab after the built-in ones with its count, imported connections included; `list_people(tag=...)` and `connection_request_results(tag=...)` read the same tag.

- [ ] **Step 6: Commit** on a branch off main (not `design/crm-universes` if that has merged):

```bash
git add src/tin_lite/static/people.js web/people.browser.test.js docs/people-records.md
git commit -m "People: a tab per universe tag"
```

- [ ] **Step 7: Staging check, then stop.** Follow `docs/staging.md` to run the branch on staging; open People on a staging project with two tagged people and confirm the tabs. Open a PR; do **not** merge without the founder's go-ahead (merging deploys).

---

### Task 2: Mapping, normalising and tags (repo `tin-clients`)

**Files:**
- Create: `scripts/crm_universes/__init__.py` (empty)
- Create: `scripts/crm_universes/universes.py`
- Create: `scripts/crm_universes/tests/test_universes.py`
- Modify: `.gitignore` (add `scripts/crm_universes/.state/`)

**Interfaces:**
- Produces (all in `universes.py`):
  - `@dataclass(frozen=True) class ListRule: list: str; segment_field: str; universes: dict[str, str]` (segment → universe) `; tier_prefixes: tuple[str, ...] | None`
  - `@dataclass(frozen=True) class AccountRule: list: str; segment_field: str`
  - `@dataclass(frozen=True) class Mapping: crm: str; lists: tuple[ListRule, ...]; accounts: tuple[AccountRule, ...]`
  - `load_mapping(text: str) -> Mapping`: parses the YAML in the spec ("Mapping file"); raises `ValueError` naming the problem for a missing `crm`, a list without `segment_field`, or a segment mapped to two universes.
  - `@dataclass(frozen=True) class PersonRow: crm_id: str; linkedin_url: str | None; email: str | None; name: str | None; headline: str | None; company: str | None; company_id: str | None; segment: str | None; tier: str | None; signal: str | None`
  - `company_from_fit(text: str | None) -> str | None`
  - `profile_url(url: str | None) -> str | None`: `https://www.linkedin.com/in/<slug>` for any `/in/<slug>` link (any subdomain, with or without scheme, query dropped); `None` otherwise.
  - `@dataclass(frozen=True) class Planned: row: PersonRow; universe: str; tags: tuple[str, ...]`
  - `select(rule: ListRule, rows: list[PersonRow], accounts: dict[str, str]) -> tuple[list[Planned], Counter[str]]`: kept people and skip counts by reason. `accounts` maps an Attio company record id **or** a lowercased company name to the account's segment.
  - `MANAGED = ("universe: ", "tier ", "signal: ", "from: attio/", "account: ")`
  - `to_batches(planned: list[Planned], size: int = 1000) -> list[list[dict]]`: each dict has `linkedin_url` and/or `email`, `name`, `headline`, `company`, `tags` (only non-empty keys).

Skip reasons, exact strings: `"segment not mapped"`, `"tier not included"`, `"no LinkedIn profile or email"`.

Tags for a kept person, in this order: `universe: <universe>`, `tier <NN>` (first two characters of tier), `signal: <signal>` (when present), `from: attio/<list>`, `account: <segment>` (when their `company_id` or lowercased `company` is in `accounts`). Any tag over 60 characters is cut to 60 with trailing whitespace stripped.

- [ ] **Step 1: Write the failing tests** in `tests/test_universes.py`:

```python
CRUVO = """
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
"""


def row(**kw):
    base = dict(
        crm_id="r1",
        linkedin_url="https://uk.linkedin.com/in/jane-roe?trk=x",
        email=None,
        name="Jane Roe",
        headline="Head of Talent",
        company=None,
        company_id=None,
        segment="In-house TA",
        tier="03 Buyer: company fits and is hiring (to confirm)",
        signal="Complained",
    )
    return PersonRow(**{**base, **kw})


def test_load_mapping_reads_cruvo():
    m = load_mapping(CRUVO)
    assert m.lists[0].universes["Fractional / independent"] == "In-house TA/Frac-TA"
    assert m.lists[0].tier_prefixes == ("01", "02", "03", "04", "05", "06", "08")
    assert m.accounts[0].list == "kaan_alp_s_target_accounts"


def test_load_mapping_rejects_segment_in_two_universes():
    with pytest.raises(ValueError, match="Agency"):
        load_mapping(CRUVO.replace("VCs: [VC talent]", "VCs: [VC talent, Agency]"))


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Too large at Anthropic", "Anthropic"),
        ("at Talentful", "Talentful"),
        ("employer unknown", None),
        ("no current employer", None),
        ("Borderline at unknown", None),
        (None, None),
    ],
)
def test_company_from_fit(text, expected):
    assert company_from_fit(text) == expected


def test_profile_url_normalises_and_refuses_non_profiles():
    assert (
        profile_url("uk.linkedin.com/in/Jane-Roe/?trk=1") == "https://www.linkedin.com/in/Jane-Roe"
    )
    assert profile_url("https://www.linkedin.com/sales/lead/ACwAA,NAME") is None
    assert profile_url("https://www.linkedin.com/company/acme") is None


def test_select_maps_filters_and_tags():
    rule = load_mapping(CRUVO).lists[0]
    kept, skipped = select(
        rule,
        [
            row(),
            row(crm_id="r2", segment="Role unclear"),
            row(crm_id="r3", tier="09 In-house: company too large (to confirm)"),
        ],
        accounts={"talentful": "In-house TA"},
    )
    assert [p.row.crm_id for p in kept] == ["r1"]
    assert kept[0].tags == (
        "universe: In-house TA/Frac-TA",
        "tier 03",
        "signal: Complained",
        "from: attio/hr_complaint_signal_wave_1",
    )
    assert skipped == Counter({"segment not mapped": 1, "tier not included": 1})


def test_select_adds_account_tag_by_company_name():
    rule = load_mapping(CRUVO).lists[0]
    kept, _ = select(rule, [row(company="Talentful")], accounts={"talentful": "In-house TA"})
    assert kept[0].tags[-1] == "account: In-house TA"


def test_normalise_skips_without_identifier():
    rule = load_mapping(CRUVO).lists[0]
    kept, skipped = select(
        rule,
        [
            row(linkedin_url="https://www.linkedin.com/sales/lead/x"),
            row(crm_id="r2", linkedin_url=None),
        ],
        accounts={},
    )
    assert kept == [] and skipped == Counter({"no LinkedIn profile or email": 2})


def test_tags_never_exceed_60():
    rule = load_mapping(CRUVO).lists[0]
    kept, _ = select(rule, [row(signal="x" * 80)], accounts={})
    assert all(len(t) <= 60 for t in kept[0].tags)


def test_to_batches_chunks_and_omits_empty():
    rule = load_mapping(CRUVO).lists[0]
    kept, _ = select(
        rule,
        [
            row(crm_id=f"r{i}", linkedin_url=f"https://www.linkedin.com/in/p{i}")
            for i in range(1001)
        ],
        accounts={},
    )
    batches = to_batches(kept)
    assert [len(b) for b in batches] == [1000, 1]
    assert "email" not in batches[0][0] and batches[0][0]["headline"] == "Head of Talent"
```

- [ ] **Step 2: Run and see them fail**

Run: `cd scripts && uv run --with pyyaml --with pytest pytest crm_universes/tests/test_universes.py -q`
Expected: FAIL, `ModuleNotFoundError: crm_universes.universes`.

- [ ] **Step 3: Implement `universes.py`** with the interfaces above. `company_from_fit`: take the text after the last `" at "` (or a leading `"at "`); `None` when it is empty or `"unknown"`, and for `"employer unknown"` / `"no current employer"`.

- [ ] **Step 4: Run and see them pass** (same command). Expected: all pass.

- [ ] **Step 5: Commit** on a new branch:

```bash
git switch -c crm-universes
git add .gitignore scripts/crm_universes
git commit -m "crm_universes: mapping, normalising and tags"
```

---

### Task 3: Reading Attio (repo `tin-clients`)

**Files:**
- Create: `scripts/crm_universes/attio.py`
- Test: `scripts/crm_universes/tests/test_attio.py`

**Interfaces:**
- Consumes: `PersonRow`, `Mapping` from Task 2.
- Produces:
  - `api_key(env_file: Path | None) -> str`: `ATTIO_API_KEY` from the environment, else from `env_file`; `SystemExit` naming which was tried (never the value).
  - `class Attio: __init__(self, key: str, fetch=None)`; `fetch(method, path, body) -> dict` defaults to `urllib` against `https://api.attio.com/v2`, injectable for tests.
  - `Attio.entries(list_slug: str) -> list[dict]`: pages `POST /lists/{slug}/entries/query` 500 at a time until a short page.
  - `Attio.records(object_slug: str) -> dict[str, dict]`: pages `POST /objects/{slug}/records/query`, keyed by record id (Attio has no filter by record id; measured 2026-12-07).
  - `person_rows(entries: list[dict], people: dict[str, dict], segment_field: str) -> list[PersonRow]`: entry values `segment_field`, `tier`, `intent` (→ `signal`), `company_fit` (→ `company_from_fit` when the person has no company link); person values `linkedin`, `email_addresses[0]`, `name.full_name`, `job_title` (→ `headline`), `company.target_record_id`.
  - `account_index(entries: list[dict], companies: dict[str, dict], segment_field: str) -> dict[str, str]`: company record id and lowercased company `name` → entry segment option title.
  - `read(mapping: Mapping, attio: Attio) -> tuple[dict[str, list[PersonRow]], dict[str, str]]`: rows per mapped list, and the account index. Calls `entries` **only** for slugs named in the mapping.

- [ ] **Step 1: Write the failing tests** with a fake `fetch` that records paths and serves canned pages:
  - `test_entries_pages_until_short_page`: 500 + 3 entries → 503, two calls with offsets 0 and 500.
  - `test_read_only_touches_mapped_lists`: after `read(...)`, no recorded path contains a slug outside the mapping (use `hummingbird_founding_ai_engineer_longlist` in the fake's catalogue).
  - `test_person_rows_maps_fields`: one entry + person with `job_title`, `linkedin`, no company, `company_fit="Too large at Etsy"` → `PersonRow(headline=..., company="Etsy", signal=<intent>, tier=<tier>)`.
  - `test_api_key_never_echoes_value`: env missing and file without the name → `SystemExit` whose message contains the file path and not any value from the file.

- [ ] **Step 2: Run and see them fail**

Run: `cd scripts && uv run --with pyyaml --with pytest pytest crm_universes/tests/test_attio.py -q`
Expected: FAIL, module missing.

- [ ] **Step 3: Implement `attio.py`.** Select and status values are read from `option.title`; text, number and date from `value`.

- [ ] **Step 4: Run and see them pass.** Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add scripts/crm_universes/attio.py scripts/crm_universes/tests/test_attio.py
git commit -m "crm_universes: read mapped Attio lists"
```

---

### Task 4: Run state and tag changes (repo `tin-clients`)

**Files:**
- Create: `scripts/crm_universes/state.py`
- Test: `scripts/crm_universes/tests/test_state.py`

**Interfaces:**
- Consumes: `Planned`, `MANAGED` from Task 2.
- Produces:
  - State file `scripts/crm_universes/.state/<project_slug>.json` (gitignored): `{"<list slug>": {"<crm_id>": {"person_id": "<uuid>", "tags": [...]}}}`. Only CRM record ids, Tin person ids and tags; no names, links or emails.
  - `load_state(path: Path) -> dict` (empty dict when missing) and `save_state(path: Path, state: dict) -> None` (write to a temp file, then rename).
  - `record(state: dict, list_slug: str, planned: list[Planned], person_ids: list[str | None]) -> tuple[dict, list[dict]]`: `person_ids` has one entry per planned person, in plan order, `None` where Tin kept nobody; Task 5's `align` builds it from the raw `add_people` responses. Returns the new state and the removals: `[{"person_ids": [...], "remove": [...]}]`, people grouped by identical remove sets, each group at most 1,000 ids (for `tag_people`).

Rules: for a person still on the list, remove = their previous managed tags not in their new tags. For a person in the previous state but absent from `planned`, remove = all their previous managed tags, and they leave the state. Tags not starting with a `MANAGED` prefix are never removed. A `None` person id keeps nothing in state.

- [ ] **Step 1: Write the failing tests**:
  - `test_first_run_records_and_removes_nothing`
  - `test_moved_segment_removes_old_universe`: previous tags `["universe: Agency", "tier 08", "from: attio/hr"]`, new `["universe: In-house TA/Frac-TA", "tier 03", "from: attio/hr"]` → one group removing `["universe: Agency", "tier 08"]`.
  - `test_left_list_removes_only_managed_tags`: previous tags include `"batch 1"`; person absent now → remove lists only the managed ones; the person is gone from the new state.
  - `test_groups_by_remove_set_and_caps_1000`: 1,001 people with the same removal → groups of 1,000 and 1.
  - `test_state_holds_no_personal_details`: serialised state contains no name, link or email from the planned rows.

- [ ] **Step 2: Run and see them fail**

Run: `cd scripts && uv run --with pyyaml --with pytest pytest crm_universes/tests/test_state.py -q`
Expected: FAIL, module missing.

- [ ] **Step 3: Implement `state.py`.**

- [ ] **Step 4: Run and see them pass.**

- [ ] **Step 5: Commit**

```bash
git add scripts/crm_universes/state.py scripts/crm_universes/tests/test_state.py
git commit -m "crm_universes: remember each run and work out tag removals"
```

---

### Task 5: Command line and agent skill (repo `tin-clients`)

**Files:**
- Create: `scripts/crm_universes/__main__.py`
- Create: `scripts/crm_universes/SKILL.md`
- Test: `scripts/crm_universes/tests/test_cli.py`

**Interfaces:**
- Consumes: Tasks 2–4.
- Produces `align(batch: list[dict], response: dict) -> list[str | None]` in `__main__.py`: one entry per person in the batch. `add_people` returns `person_ids` only for people it added or matched, in order; people it skipped come back in `skipped` with their `index`; people a member asked Tin to forget are counted in `forgotten` and come back **with no index** (`people_service.py:380-403`). So: positions in `skipped` get `None`, the remaining positions take `person_ids` in order. If `forgotten > 0`, or the count of remaining positions differs from `len(person_ids)`, raise `ValueError` naming the batch file and the counts: the IDs can't be placed safely.
- Produces two commands (`cd scripts && uv run --with pyyaml python -m crm_universes ...`):
  - `plan --mapping FILE --project SLUG --out DIR [--env-file PATH]`: reads the CRM, writes `DIR/plan.json` (list slug → planned people, kept for `record`) and `DIR/add-<list>-<NN>.json` (each one `add_people` `people` array), prints per list: kept per universe, skipped per reason, LinkedIn coverage (share of kept with a profile link). One universe per person: a person (same CRM record id, or same profile link) kept by an earlier list in the mapping is skipped in later lists with the reason `"in an earlier list"`, and the report names how many. Exit 0.
  - `record --project SLUG --plan DIR --results FILE [FILE ...]`: each results file is one `add_people` response saved by the agent, in batch order; updates the state file and writes `DIR/tag-removals.json` (Task 4's groups). Prints added / matched / moved / left counts. Uses `align` per batch; exit 1 with its message if any batch can't be aligned, without touching state (the founder decides: a forgotten person stays forgotten; drop them from the CRM list or the mapping and run again).
- `SKILL.md` steps for the agent: (1) read the project's `crm/universes.yaml` with `read_project_file` and save it to a scratch path; (2) `plan`; show the founder the printed counts and wait for a go-ahead; (3) for each `add-*.json`, call `add_people(project_id, people)` and save each response to scratch; (4) `record`; (5) for each group in `tag-removals.json`, call `tag_people(project_id, person_ids, remove=...)`; (6) report counts only. Never paste batches or responses into the conversation; never call `forget_person`.

- [ ] **Step 1: Write the failing tests** using a fake `Attio` (patch `attio.Attio`) and `tmp_path`:
  - `test_plan_writes_batches_and_counts`: two mapped entries, one unmapped → one `add-*.json` with one person; stdout names `"segment not mapped": 1`.
  - `test_record_rejects_mismatched_results_without_touching_state`.
  - `test_align_puts_none_at_skipped_positions`: batch of 3, response `{"added": 1, "matched": 1, "forgotten": 0, "skipped": [{"index": 1, "reason": "..."}], "person_ids": ["a", "c"]}` → `["a", None, "c"]`.
  - `test_align_refuses_when_someone_was_forgotten`: batch of 2, response `{"added": 1, "matched": 0, "forgotten": 1, "skipped": [], "person_ids": ["a"]}` → `ValueError` mentioning `forgotten`.
  - `test_first_list_wins`: the same record in two mapped lists → planned once, under the first list; the second list's report shows `"in an earlier list": 1`.
  - `test_record_then_rerun_writes_removals`: run `plan`/`record` twice with the second fake moving a segment → `tag-removals.json` holds that person's old universe.

- [ ] **Step 2: Run and see them fail**

Run: `cd scripts && uv run --with pyyaml --with pytest pytest crm_universes/tests/test_cli.py -q`
Expected: FAIL, `No module named crm_universes.__main__`.

- [ ] **Step 3: Implement `__main__.py` (argparse) and write `SKILL.md`.**

- [ ] **Step 4: Run the whole package's tests**

Run: `cd scripts && uv run --with pyyaml --with pytest pytest crm_universes -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add scripts/crm_universes
git commit -m "crm_universes: plan and record commands, and the agent skill"
```

---

### Task 6: Cruvo's first run

No code. Every step that writes to Cruvo's Tin project waits for the founder.

- [ ] **Step 1: Dry plan.** Write the spec's mapping to a scratch `universes.yaml`; run `plan --project cruvo --env-file <Cruvo checkout>/.env --out <scratch>`. Expected: In-house TA/Frac-TA 793, Agency 559, Exec search 54, VCs 75; total 1,481 (± people Cruvo added or changed in Attio since 2026-12-07; explain any difference).
- [ ] **Step 2: Founder go-ahead** on the numbers and on writing to Cruvo's Tin project (`clients.yaml`: `tin_project_slug: u-i7dkoesq-getcruvo-com`).
- [ ] **Step 3: Commit the mapping** to Cruvo's project as `crm/universes.yaml` with `commit_project_changes` (list files first for the revision).
- [ ] **Step 4: Import** with the skill's steps 3–5. Expected `record` output: added + matched = 1,481 minus Tin's skips, each skip named.
- [ ] **Step 5: Check** `list_people(tag="universe: VCs")` returns 75 (MCP caps a page at 500, so check the larger universes with `connection_request_results(tag=...)` totals or the People tabs once Task 1 is deployed).
- [ ] **Step 6: Invites are Kaan's.** Sending connection requests to these people is done later from Kaan's own Tin login with his LinkedIn connected (spec decision 6); this plan sends nothing. Before Kaan starts, tell him what `docs/linkedin-requests.md` sets: Tin's request carries **no note**; pace defaults to 15 a day and 60 a week (halved in the first week, at most 25 and 100), across all his projects, so 1,481 people take about 15–25 weeks; acceptances are read only while his profile viewers or engagers reading runs on Cruvo's project, and for 3 weeks after each request. Settle with Kaan before the first invite (from Cruvo's own files in Tin, read 2026-12-07):
  - **Agency invites are held.** Cruvo's ICP files disqualify contingent and rec-to-rec agencies (`company.md` §3, `context/icp-and-positioning.md` §1.3); 559 of the 1,481 are in `universe: Agency`. They are imported and tracked; nobody in that universe is invited until Kaan says agencies are a target.
  - **Which tool sends from his LinkedIn.** Tin's earlier run on his account was paused on 30 Oct so Tin and his own sends stay under LinkedIn's limit, and Alp runs outbound through Unipile (`company.md` §8). One sender at a time.
  - **No note.** Cruvo's drafts carry a connection note (`context/strategy-and-sequences.md` §2A); Tin sends none.
  - **First invites:** In-house TA/Frac-TA, VCs, Exec search. Skip the one person at a current customer (Hummingbird) and anyone else Kaan names.
- [ ] **Step 7: Clean up** the scratch Attio pull from brainstorming: `/private/tmp/claude-502/s/534994888172/scratchpad/attio/data`.
