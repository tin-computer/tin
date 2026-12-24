# website.change: approved changes to a founder's site

## In plain English

`website.change` is meant to become the one workflow in the organic traffic system that writes
to the founder's website: content drafts, page decisions (URL changes) and technical fixes
all reach the site through it, after the founder approves them. Today it makes four kinds of
change: approved pages, the technical fixes the latest audit found, the URL changes page
decisions made, the copy fixes Product QA planned from what people said about the product and
Tin Analytics' line and reporter. organic.site_architecture and content.blog_index are retired for new work
(see [Retired](#retired-the-page-tree-and-the-blog-index)). Every approval that adapts a page
starts website.change ([Approved pages](#approved-pages-reach-the-site-through-websitechange)).

A change the founder approved publishes: Tin opens the pull request and merges it once the
repository's required checks pass. For a page, approved means approved with commit to main as
its delivery; for every other change, a recorded approval of its change row, given in
Decisions or over MCP. Anything else opens
a pull request that the founder merges. A change to a protected page, such as the sign-in page
another app shares or a page the founder listed in the project's settings, always waits for
the founder, approved or not.

- Phase 1 (1.0.0) puts an approved page on the site.
- 1.1.0 adds the decisions below and phase 2: the audit finds; website.change plans, fixes and
  publishes ([Technical changes](#phase-2-technical-changes-from-the-latest-audit)).
- 1.2.0 adds phase 3: planned URL changes and the blog index
  ([Phase 3](#phase-3-planned-url-changes-and-the-blog-index)), and change rows get cards in
  Decisions ([Decisions](#decisions-cards)).
- 1.9.0 adds copy fixes from public feedback
  ([Copy fixes](#copy-fixes-from-public-feedback-source-feedback)).
- 1.13.0 adds Tin Analytics' line and request reporter
  ([Tin Analytics](#tin-analytics-source-analytics)).
- 1.14.0 adds a canonical tag to indexable pages that have none, from the audit's
  `indexation.canonical_missing` (kind `html_add_canonical`): one link in `<head>` naming the
  page's own address, with nothing else on the page changed.

## Decided (Emre, 10/1)

1. **Protected pages are a project setting.** The founder's extra protected pages live in
   Postgres (`project_protected_paths`), with who changed them and when. website.change
   protects the defaults, the project's pages and the run's `protected_paths` input together.
   The defaults cannot be removed. See [Protected paths](#protected-paths).
2. **Tin merges once the required checks pass.** A failing optional check no longer holds a
   pre-approved change. See [Merging](#merging-once-the-required-checks-pass).
3. **Answer pages ask where they live.** Without a saved route, website.change asks the
   founder rather than guessing. See
   [Pages land at the founder's route](#pages-land-at-the-founders-route).

## Two modes

For a page (`source: content_draft`):

| The change is | Tin |
| --- | --- |
| pre-approved with commit to main, touches no protected path | opens the PR and merges it once the required checks pass |
| not pre-approved, or approved without commit to main | opens an unmerged PR; the founder merges |
| pre-approved, but touches a protected path | opens an unmerged PR; the founder merges |

Tin decides the mode at admission and pins it in the run's source receipt (`publish.mode` is
`direct` or `pull_request`, with the reason in the founder's words). After the pull request
opens, `hold_reason` checks again, from Postgres and the saved patch, before any merge:

- the approval as it stands now still equals the pinned one;
- no file in the patch serves a protected path, and the page's `Public URL:` is not under one.
  The protected paths are the pinned ones plus the project's setting as it stands now, so a
  page the founder protects after the run started still holds the merge;
- the page sits at its approved address, when it has one;
- then the page merge rules apply: `page_only` (the page as one Markdown file) or
  `chosen_route` (the page at its address plus site code inside that address's folder), the pinned branch
  and head, and GitHub's verdict that the required checks passed, within about three and a
  half minutes.

Every outcome is recorded once under `content-delivery:{run}:merge`: `merged`, or
`left_open` with the reason. Activity says `website_change_merged` or
`website_change_left_open` on both the change run and the page run.

"Publish directly" is implemented as "open the PR and merge it once the required checks
pass", not as a commit straight to the default branch, so the repository's checks still run.
Technical changes follow the same two modes per change row; see
[Technical changes](#phase-2-technical-changes-from-the-latest-audit).

### Merging once the required checks pass

Tin reads GitHub's `mergeable_state` for the pull request (`github_pull_request_merge_state`)
and merges only while `mergeable` is true and the state is one of these:

| `mergeable_state` | GitHub means | website.change |
| --- | --- | --- |
| `clean` | every check passed | merges |
| `has_hooks` | every check passed; the repository has pre-receive hooks | merges |
| `unstable` | mergeable, but a check the repository does not require failed or is still running | merges when the branch requires checks; otherwise waits, then leaves the PR open |
| `blocked` | a required check has not passed, or a required review is missing | waits, then leaves the PR open |
| `unknown` | GitHub is still computing it | waits, then leaves the PR open |
| `dirty`, `behind`, `draft` | conflicts, out of date, or a draft | leaves the PR open at once |

A failing required check reports `blocked`, not `unstable`, so `clean`, `has_hooks` and
`unstable` all mean the required checks passed. GitHub's merge call also enforces branch
protection itself, so a merge it forbids is refused and the PR stays open.

**No required checks means every check.** On a branch that requires no status checks, every
check counts as optional, so `unstable` would arrive as soon as any check started. Before the
merge loop, Tin reads the base branch's required checks (`github_required_status_checks`: the
classic protection summary of `GET /repos/{repo}/branches/{branch}` and the rulesets of
`GET /repos/{repo}/rules/branches/{branch}`). With none, or none it can read, Tin waits for
`clean` (every check finished and passing) within the same three and a half minutes, then
leaves the PR open with the reason.

The merge receipt records the state that allowed the merge (`mergeable_state`) and the rule
that applied: `checks_rule` is `required_checks` (with the `required_checks` names) or
`all_checks`.

### The site's own build must pass (10/8)

GitHub calls a pull request with no checks at all `clean` at once, and Tin can't build the
site itself: a sandbox build lacks the founder's secrets, services and runtime, and an
experiment on prod project repositories built 2 of 7 even with per-site fixes. So before a
merge, website.change also reads every check on the pull request's head
(`github_commit_checks`: the commit's statuses and check runs; only names and states) and
treats the site's own build as the deciding check:

| The pull request's head has | website.change |
| --- | --- |
| a deploy preview (Vercel, Netlify, Cloudflare Pages, Render, Railway, Amplify) that passed | merges, under the rules above |
| a deploy preview still building | waits, up to ten minutes, then leaves the PR open |
| a deploy preview that failed | leaves the PR open at once |
| checks but no preview: every one passed, required or not | merges |
| checks but no preview: one failed | leaves the PR open at once |
| no checks at all, after 90 seconds | leaves the PR open: nothing builds the change |
| checks Tin can't read | leaves the PR open and asks for the GitHub App's read-only permissions |

Reading checks needs the GitHub App's read-only **Checks** and **Commit statuses**
permissions. Until an installation accepts them, its approved changes open a PR for the
founder rather than merge. The merge receipt records `build_check` (the preview's name, or
none, and how many checks reported). The wait is `BUILD_WAIT_SECONDS` (600); the delivery
activity allows fifteen minutes.

## Approvals

Pre-approved means a recorded approve action in Postgres, with who approved, when and the
exact content. It is never a status field in a project file, and no file is read as approval.
Editing a file cannot publish anything.

- **A page** (`content_draft`) is approved by its own review. `review_approval` accepts a run
  that `succeeded` with `review_decision = 'approved'`, `reviewed_by_clerk_user_id` and
  `reviewed_at` set, at the run's `canonical_commit_sha`. Both approval paths record the
  approver: `workflow_review_store.accept_approval` sets it with the decision, and a review
  approved by Temporal signal sets it through `set_review_actor` before the signal. An approval without an approver (older rows) is not a pre-approval, so that page
  opens a PR.
- **Only commit to main lets Tin merge a page.** website.change reads the page's delivery
  (`chosen_mode`): the pick recorded with the approval, else the
  delivery the draft pinned when it was selected. Both are receipts in Postgres, never the
  program's settings file. A `github_commit` delivery keeps the approval a pre-approval. A
  pull request, "keep in Tin" or no delivery at all opens a PR for the founder, as AGENTS.md
  requires: approval is not website publication.
- **Every other source** is approved by a row in `website_changes` (migration 053). A source
  proposes rows; the founder approves or declines each row once. The row records the
  decision, `decided_by_clerk_user_id`, `decided_at`, the `decision_request_id` and the
  `content_sha256` (and `content_revision`) it covers. An approval covers only that content:
  different content under the same ID is not approved.

### One decision per stable change ID

`website_changes` is unique on `(project_id, change_id)`. `propose` leaves a decided row
exactly as the founder left it, so next week's run that proposes the same stable ID does not
ask again; `decided()` lets a source drop those IDs before it proposes. A pending row takes
newer content, and `decide` refuses a decision on content the founder did not read (the
caller passes the `content_sha256` it showed, the way a review token binds a version). A
replay of the same request returns the recorded decision; another decision on a decided row
is refused. A trigger in Postgres refuses any update to a decided row.

### Actions

| | HTTP | MCP |
| --- | --- | --- |
| list rows | `GET /api/projects/{id}/website-changes?status=` | `list_website_changes` |
| read one | `GET /api/projects/{id}/website-changes/{change_id}` | |
| approve | `POST …/{change_id}/approve` `{request_id, content_sha256}` | `approve_website_change` |
| decline | `POST …/{change_id}/decline` `{request_id, content_sha256}` | `decline_website_change` |
| preview a source's changes (`source`: `audit`, `planned`) | `POST /api/projects/{id}/website-changes/preflight` | `preflight_website_change` |
| open judgment calls | `GET /api/projects/{id}/website-changes/questions` | (in `preflight_website_change` and `list_open_decisions`) |
| everything waiting in Decisions | | `list_open_decisions` |
| read protected pages | `GET /api/projects/{id}/protected-paths` | `get_protected_paths` |
| set protected pages | `PUT /api/projects/{id}/protected-paths` `{request_id, expected_revision, paths}` | `set_protected_paths` |
| read official profiles | `GET /api/projects/{id}/official-profiles` | `get_official_profiles` |
| set official profiles | `PUT /api/projects/{id}/official-profiles` `{request_id, expected_revision, profiles, parent_organization}` | `set_official_profiles` |

Project membership is the boundary on both transports. A page is still approved with
`approve_workflow_run`; the new actions decide rows of the other sources.

## Protected paths

These always open a pull request, even when approved, because on a site repository a merge is
a deploy:

- `/sign-in`, `/sign-up` and `/auth-complete`, and any path under them: the auth pages a site
  shares with another app. They are always protected and cannot be removed;
- the project's protected pages, a setting the founder keeps (up to 20 site paths);
- the run's `protected_paths` input (up to 20 site paths). It adds pages for one run and stays
  for compatibility.

A path is protected when it is, or sits under, one of these. A repository file serves one when
its folders or name spell it (`src/app/(auth)/sign-in/[[...sign-in]]/page.tsx`,
`pages/sign-up.tsx`; route groups in parentheses are skipped).

### The project setting

The setting lives in `project_protected_paths` (migration 055), not in a project file. Each
save appends one revision: the paths, `changed_by_clerk_user_id`, `changed_at` and the
`request_id`. The newest revision is the setting; the older ones are its history, which
`get_protected_paths` returns newest first. A trigger refuses any update to a saved revision.

- **Validation.** Site paths only. A full URL keeps its path; a query, a fragment, a trailing
  slash and repeated slashes are dropped. Repeats and pages the defaults already cover are
  dropped too. `/` (the whole site), route patterns such as `/blog/{slug}`, `..` and anything
  else that is not a site path are refused, as is a list of more than 20 pages.
- **Saving** names the revision the caller read (0 before the first save); a stale revision is
  refused, so two people never overwrite each other unseen. A retried request ID returns what
  it saved. `[]` keeps only the defaults.
- **Admission** pins the effective list and the setting's revision
  (`protected_paths_revision`) in the run's source receipt. Before any merge, Tin reads the
  setting again and adds it to the pinned list.

## Official profiles

The audit's entity findings (`schema.entity_profiles_missing`, `schema.entity_parent_unclear`)
list candidates: profile pages the site links to or that link to it, and a site that links to it
from its footer by name, possibly the company behind it. A candidate is never written. Someone
on the project confirms the real ones with `set_official_profiles`: up to 20 https profile URLs
and an optional `parent_organization` (`{name, url}`). The setting lives in
`project_official_profiles` (migration 072), revisioned like protected pages: who saved it,
when, a stale revision refused, a retried request ID returning what it saved, and a trigger
refusing updates to a saved revision.

Each entity finding is a judgment call that reads the setting. With nothing confirmed, its only
answer is `keep`, and the question names the audit's candidates and says to confirm them first.
Once confirmed, the answer `confirmed_r<revision>` writes exactly that revision: the profiles as
`sameAs` on the homepage's Organization, or the company as `publisher` or `parentOrganization`.
The change row carries the URLs, so an approval covers them. A newer confirmation asks the
question again instead of reusing an approval for the old list.

## Pages land at the address their plan gave them

website.change adapts the page into the site's own format: in the site's page registry or
content folder, with the copy kept byte for byte.

- Every `content.generate` page carries the address its plan gave it (`page_url`, see
  [repository-aware delivery](repository-aware-content-delivery.md#where-adapted-pages-live)),
  which its review showed. Admission pins it as the change row's path and the source's `route`,
  and the adaptation publishes the page at exactly that path. Nobody is asked where a kind of
  page lives.
- A patch that puts the page under `content/answers/` fails: that is Tin's draft folder, not a
  page on the site.
- A page whose `Public URL:` is not its approved address is never merged.

The page guards: the exact-copy proof, five files and 400 KB, and no dependency files
(`content_repository_delivery.DEPENDENCY_FILES`: package manifests, lockfiles and
package-manager settings such as `bun.lock` and `.npmrc`). The route-folder check treats them
as site-wide wherever they sit.

## The change-row contract

`website_change.ChangeRow` is defined once for every source:

| Field | Meaning |
| --- | --- |
| `change_id` | Stable across runs: two letters, `_`, 20 hex digits. `pg_` for a page (a digest of its run ID); the audit's `oa_` finding IDs for repairs; `planned_url_changes.finding_id`'s `oa_` IDs for planned URL changes; `bi_` for a blog index plan; `fb_` for a copy fix; `an_` for Tin Analytics (a digest of the kind and the site ID). |
| `source` | `content_draft`, `audit`, `planned`, `blog_index`, `feedback` or `analytics` (migration 056 renamed the unused `technical_fix` placeholder to `audit`, migration 057 `planned_url_change` to `planned`, migration 061 added `feedback`, migration 076 `analytics`). |
| `kind` | Per source: `page`; the site-fix-v5 repair (`html_noindex`, `sitemap_add_urls`, `merge_redirect`, …); `redirect` or `noindex`; `index`; `copy`; `install`, `replace` or `remove`. |
| `title` | What the founder reads. |
| `paths` | Site paths or route patterns it touches (`/blog/{slug}`). |
| `content_sha256`, `content_revision` | The exact content an approval covers. |
| `detail` | Source facts under 16 KB, such as `source_run_id` or redirect ends. |

A page run pins its row with its approval (`change.approval`: decision, by, at, revision,
`content_sha256`, `via: review | decision`) in its source receipt, beside `publish`, `route`
and `protected_paths`. A technical run pins a list of rows (`changes`), each with its approval
and the protected page it touches, if any.

## Phase 2: technical changes from the latest audit

The audit finds; website.change plans, fixes and publishes. A run with `source: audit` repairs
what the project's latest successful organic audit found, under site-fix-v5's rules (see
[Technical repair](technical-fix.md)): `TechnicalFixSources.inspect` reads the audit,
`technical_repair_plan.build_plan` sorts its findings, `TechnicalFixExecution
.prepare_selection` re-reads the live site and names the files the diff can prove,
`technical_batch` checks the patch, and `technical_fix_live` checks the live site after the
merge. `website_change_audit.py` holds what is new.

### One change row per fixable finding

`preflight_website_change` (or `POST …/website-changes/preflight`) and a start both read the
latest audit and record one `website_changes` row per finding the plan repairs:

- `change_id` is the audit's stable finding ID, `source` is `audit`, `kind` is the repair,
  `paths` are the pages, both ends of a redirect, `/robots.txt` or `/sitemap.xml`.
- `content_sha256` covers the repair itself (`intent`): the finding, its check, the kind of
  change and the judgment-call answer. It leaves out the pages, because a finding ID is
  stable per check and site while the pages an audit lists move week to week; each run
  re-reads them and checks them against the protected paths.
- New IDs are added; a pending row takes the newer plan; a row the founder approved or
  declined stays as it is. A declined finding is left out of every later plan (listed under
  `left_out.declined`), even when a newer audit finds it on more pages.
- The repository is bound before anything is recorded, and only after the member confirms it
  serves the audited site (`repository_serves_site`).

### Judgment calls

They stay MCP → coding agent → founder, as in site-fix-v5. The preview returns
`decisions_needed` and site-fix-v5's `ask`: the coding agent answers from the codebase, asks
the founder only when unsure, and passes the answers as `decisions` (`finding_id=choice`). A
finding whose call is unanswered gets no row. An answer recorded in an approved row is reused
by later runs; an explicit answer in a run wins over it, and a different answer is not what the
founder approved, so it does not publish.

### Which rows a run makes, and how

One run makes one pull request:

| The rows | Tin |
| --- | --- |
| approved, touching no protected page | the run takes these first; Tin merges the PR once the required checks pass |
| waiting for approval | the next run takes them into a PR the founder merges |
| approved, but touching a protected page | a PR the founder merges |
| already in an open or merged website.change PR | skipped, and the preview names the PR |
| declined | never made, never proposed again |

`next_run` in the preview says which rows the next start takes and why. A start with nothing
left to make is refused with the reason: every row already sits in an open PR (named, merge or
close it first), the rest wait for judgment calls, or nothing is left. A row whose earlier PR
was closed without merging can go in a new one. Only one technical run per project works at a
time.

Before any merge, `website_change_audit.hold_reason` checks again: the pinned mode, every
row's approval as it stands now, and the protected paths (pinned, plus the project's setting
as it stands now) against the rows' paths, the planned repairs and every changed file. Then
the merge follows [the required-checks rule](#merging-once-the-required-checks-pass), with
`merge_rule: approved_changes` in the receipt.

### Caps and checks

site-fix-v5's bounds: at most 30 findings per run (the rest are left for a later run), 20
files and 800 changed lines, no dependencies, CI, deploy settings or secrets, files the site
serves byte for byte checked from the diff, and a re-read of those files before the PR opens.
website.change pins these rules in its definition (`site_repair_policy: site-fix-v5`); a
technical patch may change 20 files, a page five files and 400 KB
(`website_change.check_patch`). The `site-repair` skill carries the repair rules and says who
merges.

### The live check after merge

Right after Tin merges, the run records the merge and reads the live site once
(`technical_fix_live.LiveRecheck`): per finding, fixed, still showing, or left to the next
audit. It reads again, at most every ten minutes, while someone reads the run (MCP `get_run`),
and stops a fortnight after the merge.

## Retired: the page tree and the blog index

`organic.site_architecture` and `content.blog_index` refuse new starts, and website.change
refuses a new run with `source: blog_index` (`run_service.RETIRED`); the preflight tools offer
only `audit` and `planned`. Retries, saved schedules and organic system runs that pinned them
keep running. Both are hidden from discovery and new setups.

- The page tree's triggers repeated the audit's orphan, depth and competing-page checks, and
  no workflow read its page tree, URL rules or navigation. Its redirects needed the founder to
  type every move. Page decisions plan the redirects and noindex changes `planned` makes.
- The blog index planner ran a Codex session to plan an index most sites already have;
  website.change adds each new article to the site's own index, and the audit reports posts
  nothing links to.

The sections below describe what pinned runs still do.

## Phase 3: planned URL changes and the blog index

### Planned URL changes (`source: planned`)

`planned_url_changes.py` (moved here from #239, which drops its copy) reads two planner files
from the project at its current revision. Either may not exist yet; a project that never ran
the planner contributes nothing, and the preview says so.

| File | Block | Fresh for | Changes |
| --- | --- | --- | --- |
| `content/efficacy.md` (page decisions, `organic.content_efficacy`) | `## Decisions block` with a fenced `content.efficacy/1` JSON object; `url_changes[]` of `{from, to, kind: 301 or noindex, reason, confirmed}` | 14 days | redirect, noindex |
| `reports/organic/site-architecture/SITE_ARCHITECTURE.md` (`organic.site_architecture`) | fenced `site_architecture.redirects/1` JSON between `<!-- redirects.json:start -->` and `<!-- redirects.json:end -->`; `redirects[]` of `{old, new, status: 301 or 308, reason}` | 60 days | redirect |

Each change gets a stable `oa_` ID (`finding_id`: source, kind, from, to) and Tin's suggestion:
`ask` when either end is a protected page (defaults, the project setting and the run's input),
else `apply`. A plan redirect wins over the same weekly proposal; a 302 is not a permanent
move and is left out.

- Each change is one `planned` row: kind `redirect` or `noindex`, both ends as paths. An
  approval covers the change itself, both ends included.
- It is planned as a site-fix-v5 repair (`website_change_planned.entry_for`): a redirect as a
  merge redirect in the site's own redirect config (`vercel.json` or `netlify.toml` redirects,
  a `_redirects` file, or the framework's redirect config), a noindex in the page's own
  metadata. From there the audit source's machinery runs unchanged: caps, patch checks, the
  mode rules, the merge rule and the live check after merge (a redirect is fixed when the old
  URL redirects to the new one).
- Deleting a page stays with the founder: the reader never plans one, and the preview lists
  the plan's deletions under `left_out.manual`.
- Decided rows stay decided; rows in an open or merged website.change PR are skipped; pending
  rows the plan no longer proposes are retired.

### The blog index (`source: blog_index`)

`content.blog_index` (#239) is a planner that opens no pull request. Its run writes
`reports/blog-index/{run_id}/PLAN.md` with one fenced JSON block between
`<!-- blog-index-patch.json:start -->` and `<!-- blog-index-patch.json:end -->`:

```json
{"schema": "blog-index-patch/1", "repository": "owner/repo", "base_ref": "<branch>",
 "base_sha": "<sha the plan read>", "route": "/blog", "summary": "…",
 "files": [{"path": "…", "action": "create|update", "content": "<full file text>"}],
 "caps": {"max_files": 5}}
```

- website.change reads the newest succeeded content.blog_index run's PLAN.md server-side
  (`website_change_blog_index`). Without one, the source finds no runs and says so.
- It records one row: change ID `bi_` plus the first 20 hex digits of the SHA-256 of the
  canonical JSON of `files` (the 20 fit the change-ID shape), kind `index`, the route as its
  path, and the full SHA-256 as the content an approval covers.
- Nothing needs judgment, so no Codex session runs: the run opens the pull request with
  exactly the plan's files and, under the same mode rules, merges it once the required checks
  pass when the row was approved and touches no protected page (the route, or a file that
  serves one). The files are re-read from the pinned plan and checked against the approved
  SHA-256 first.
- When `base_sha` is not the branch head, Tin asks GitHub what changed since (compare). If any
  of the plan's files changed upstream, or Tin can't tell, the row stays pending and the start
  says which file moved. A plan for another branch is refused the same way.
- Never more than five files, never `package.json`, lockfiles, package-manager settings, CI,
  deploy settings or secrets, and at most 400 KB.

## Copy fixes from public feedback (`source: feedback`)

`qa.feedback_to_fix` (Product QA) reads public threads where people react to the product and
counts, in code, the different people behind each point. When at least two misread the same
existing passage, it plans the wording change in `reports/feedback-to-fix/{run_id}/PLAN.md`
and opens nothing. Its patch block, `feedback-fix-patch/1` (`feedback_fix_plan`), has the blog
index's keys plus `kind`, `people`, `quotes` (the quote links) and `edits` (each passage's exact
before and after wording, which the founder reads in Decisions), and only `update`s of at most
three existing files. The plan's validator refuses a patch whose new wording is not in its
file, one person, a product change or a new file.

- When the run publishes its plan, Tin records it as one row (`website_change_feedback.record`):
  `fb_` plus the first 20 hex digits of the SHA-256 of the quote links and file paths, kind
  `copy`, the changed page's route as its path, the files' SHA-256 as the content an approval
  covers. The ID follows the people, not the wording: a reworded plan from the same quotes
  updates the pending row, a declined fix is not proposed again until new voices join it, and
  a newer run that plans nothing withdraws a pending one. Recording never fails the paid run;
  the next preview records what it missed.
- Approving the row (Decisions or `approve_website_change`) starts website.change with
  `source: feedback`, since nothing else applies a copy fix. The approval stands when the start
  is refused (credits, a disconnected repository); the response says why.
- From there it is the blog index's machinery (`website_change_patch`): no Codex session, the
  plan's files as they are, the same staleness check, protected pages and merge rule.

## Tin Analytics (`source: analytics`)

Set up of Tin Analytics proposes one `analytics` row when the website repository takes pull
requests; Stop measuring proposes taking it out again (`website_change_analytics`; the whole flow
is in [the connection's guide](agent-traffic-connection.md#putting-the-line-on-the-site)).

- The row's kind is `install`, `replace` (a new site's line in place of the old one) or `remove`.
  Its path is `/`. Its `content_sha256` covers the pieces: the script line, the CSP entries, the
  reporter variant by SHA-256, the folder the site is built from (`web/` in a repository that
  holds more than the site) and, for a replace or remove, the line already on the site. A new
  middleware file counts as wiring only inside that folder.
- Approving it starts website.change with `source: analytics` and the row's `change_id`. One
  analytics run works at a time, and a change Tin already made isn't made again.
- A Codex session writes the patch with the `site-analytics` skill (the `site-repair` skill
  forbids analytics edits). Tin downloads the reporter file first and checks its SHA-256, writes
  its published bytes into the patch itself, and `check_patch` holds the rest to the pieces.
- Tin merges it under the same rules as the other sources: a recorded approval that still stands,
  no protected page, the patch holding only the pieces, the site still measured, then the
  required-checks rule and the site's own build. Anything else opens a pull request for the
  founder, with the reason.

### Decisions cards

Pending rows and open judgment calls wait in Decisions beside run reviews, in the same list
and detail card:

- A change card shows its source (Audit fix, Planned URL change, Blog index, Copy fix,
  Analytics) and kind, what it does in one line, its pages, a copy fix's before and after
  wording with links to the threads behind it, the planned files, an analytics change's pieces
  (the line, the CSP entries, the reporter with its SHA-256; Paper INST-2), and "Protected: …
  opens a pull request for you to merge" when a protected page touches it. The list endpoint reports that page
  (`protected`).
- Its button row is Decline and Approve, nothing else. Either posts to the existing
  approve/decline route with a new request ID and the `content_sha256` the card showed, so
  the decision records who, when and the exact content.
- A judgment call from the latest preview (`GET …/website-changes/questions`) shows its
  question and options, with Tin's suggestion marked. It has no buttons: the coding agent
  answers it with the next run and asks the founder when unsure.

## Approved pages reach the site through website.change

- The approval of a `content.generate` answer page or article (`approval-delivery:{run}`)
  starts website.change (`source: content_draft`), which publishes the page at the address its
  plan gave it.
- A draft selected for a repository program pins website.change (`adapter`,
  `via: website.change`, no Markdown path), and an approval that picks a pull request or
  commit to main adapts it. A page refresh still changes exactly its approved lines itself (`deliver_refresh`),
  not through website.change.
- The content program card's **Prepare PR** and **Retry** start website.change, and the card
  shows the latest adaptation (`delivery_history`).

The page machinery lives in `content_repository_delivery`: page pinning (`page_source`), approval
rechecks (`guard_page`), the exact-copy proof, the saved patch, recovery, the merge loop and the
status projection. A page has at most one adaptation per repository (`guard_attempts`), so Tin
never opens two pull requests for the same page.

## What comes next

- **The recipe rewrite**, after #239 and #267 merge: the set-up step (style, brand, code map
  and the founder's approval), a prerequisite-chained weekly loop that runs website.change
  for each source (`audit`, `planned`, `blog_index` and the approved pages) with the
  system's `expected_repository` and `repository_serves_site`, the traffic snapshot, page
  decisions, the page tree, and typed content.generate items. Judgment calls go through
  `preflight_website_change`; approvals come from Decisions or MCP.

## Verification limits

Fixture tests only: synthetic GitHub, storage, live site and Postgres. No live repository,
merge, deploy or charge was run. The copy proof shows the approved copy is stored in the patch;
it does not prove the site renders or builds it. A technical patch that touches files Tin
can't prove from the diff carries Tin's sentence that it couldn't build the site; the
repository's required checks and the live check after merge are what verify it.
