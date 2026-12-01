// Packaged dashboard, synthetic HTTP only. No live credentials or projects.
// A decision card says in plain sentences what it asks you to approve, with no file rows or
// diffs. Its button row holds controls only: Discard, the approval, and for drafts the "future
// drafts" box. Anything waiting can be discarded, only the menu badge counts what waits, and the
// address bar keeps only the project once sign-in or a connection callback has finished.
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import http from "node:http";
import path from "node:path";
import test from "node:test";
import { chromium } from "playwright";

const assets = path.resolve("src/tin_lite/static");
// Taking a post out of the posting slots' line, or letting an approval go.
const slotWrites = [];
const minutesAgo = minutes => new Date(Date.now() - minutes * 60_000).toISOString();

async function serve({draft: revision, release, extra = [], waitingTasks = false, adapted, olderDraft = false, unavailableDraft = false, review = null, films = null, slots = null} = {}) {
  const project = {id: "project-1", name: "Example project", workspace_id: "ws", workspace_name: "Example", member_count: 1, hidden: false};
  const task = {
    id: "5a7e0000-0000-4000-8000-000000000001", project_id: project.id, workflow_id: "task", workflow_name: "project.task",
    status: "needs_input", task_phase: "review", task_title: "Update the FAQ", task_has_changes: true, review_required: false,
    task_summary: "Rewrites the pricing answer in the FAQ. Adds a diagram of the plans. Removes a claim the site no longer makes. Updates the date.",
    review_requested_at: minutesAgo(5), created_at: minutesAgo(9),
    task_diff: {stats: {files: 2, additions: 12, deletions: 3}, files: [
      {path: "docs/faq.md", state: "modified", patch: "@@ -1 +1 @@\n-Old answer\n+New answer"},
      {path: "assets/diagram.svg", state: "added", patch: "<svg/>"},
    ]},
  };
  const report = {id: "4e90000-0000-4000-8000-000000000002", project_id: project.id, workflow_id: "report", workflow_name: "codex.procedure",
    status: "needs_input", review_required: true, created_at: minutesAgo(0)};
  const decisions = [
    {id: "task-decision", run_id: task.id, project_id: project.id, workflow_key: "project.task", workflow_title: "One-off project task",
      kind: "review", title: "Review: Update the FAQ", explanation: "Review the proposed project changes before they are applied.",
      consequence: "", items: [], created_at: minutesAgo(5)},
    {id: "report-decision", run_id: report.id, project_id: project.id, workflow_key: "research.deep_dive", workflow_title: "Research a question deeply",
      kind: "review", title: "Review: Research a question deeply", explanation: "Research is ready for your review.",
      consequence: "", items: [], created_at: minutesAgo(0)},
  ];
  const integrations = [{key: "infra.github", name: "GitHub", badge: "GH", description: "Repositories", unlocks: [], configured: true, status: "available", connection_id: null}];
  const writes = [];
  const runReads = [];
  const runs = [task, report];
  if (release) {
    // A release announcement, as saved now (with its heading and first line) or by an older version.
    const announcement = {id: "7e1e0000-0000-4000-8000-000000000004", project_id: project.id, workflow_id: "release", workflow_name: "workflow.code",
      status: "needs_input", review_required: true, artifact_path: "reports/RELEASE_ANNOUNCE.md", canonical_commit_sha: "e".repeat(40), created_at: minutesAgo(60)};
    runs.push(announcement);
    decisions.splice(0, decisions.length, {id: "release-decision", run_id: announcement.id, project_id: project.id, workflow_key: "content.release_announce",
      workflow_title: "Announce a new release", kind: "review", consequence: "", created_at: announcement.created_at, version_saved_at: announcement.created_at,
      items: [{file: announcement.artifact_path, revision: announcement.canonical_commit_sha, title: "RELEASE_ANNOUNCE.md"}],
      ...(release === "saved"
        ? {title: "Review: Release announcements for Tin", output_title: "Release announcements for Tin", explanation: "What shipped: Public workflow packages anyone can contribute."}
        : {title: "Review: Tin release: brand guides, a public Registry", output_title: "Tin release: brand guides, a public Registry",
          explanation: "Announces six features and one improvement, with drafts for X, LinkedIn and your newsletter."})});
  }
  if (adapted !== undefined) {
    // A content.generate answer page Tin adapts to the site; the server's publish preview drives the card.
    const draft = {id: "d7af0000-0000-4000-8000-000000000005", project_id: project.id, workflow_id: "content-generate", workflow_name: "content.generate",
      status: "needs_input", review_required: true, artifact_path: "content/drafts/d7af0000-0000-4000-8000-000000000005.md", canonical_commit_sha: "b".repeat(40), created_at: minutesAgo(30),
      page_url: {url: "https://example.com/which-tools-work-with-coding-agents", state: "proposed", label: "Proposed URL", source: "title_slug", final: false, checkable: false,
        note: "After you approve, Tin adapts the page to your site and commits it to main."}};
    runs.push(draft);
    Object.assign(integrations[0], {connection_id: "github-1", status: "connected", project_id: project.id, configuration: {selected_repository: "example/site"}});
    decisions.splice(0, decisions.length, {id: "adapted-decision", run_id: draft.id, project_id: project.id, workflow_key: "content.generate",
      workflow_title: "Draft planned content", kind: "review", title: "Review: Which tools work with coding agents?", output_title: "Which tools work with coding agents?",
      explanation: "Most marketing tools reach coding agents through an MCP server or a command-line tool.",
      consequence: "", items: [{file: draft.artifact_path, revision: draft.canonical_commit_sha, title: "Which tools work with coding agents?"}],
      created_at: draft.created_at, version_saved_at: draft.created_at});
  }
  if (revision !== undefined) {
    // A content.generate answer page draft saved two days ago, with GitHub ready to publish it.
    const draft = {id: "d7af0000-0000-4000-8000-000000000003", project_id: project.id, workflow_id: "content-generate", workflow_name: "content.generate",
      status: "needs_input", review_required: true, artifact_path: "content/drafts/which-tools.md", canonical_commit_sha: "a".repeat(40), created_at: minutesAgo(2 * 24 * 60)};
    runs.push(draft);
    Object.assign(integrations[0], {connection_id: "github-1", status: "connected", project_id: project.id, configuration: {selected_repository: "example/site"}});
    decisions.splice(0, decisions.length, {id: "draft-decision", run_id: draft.id, project_id: project.id, workflow_key: "content.generate",
      workflow_title: "Draft planned content", kind: "review", title: "Review: Which tools work with coding agents?", output_title: "Which tools work with coding agents?",
      explanation: "Most marketing tools reach coding agents through an MCP server or a command-line tool.",
      consequence: "", items: [{file: draft.artifact_path, revision: draft.canonical_commit_sha, title: "which-tools.md"}], created_at: draft.created_at,
      version_saved_at: "2026-09-28T22:50:00Z",
      revision: revision && {run_id: task.id, title: "Revise answer page draft", state: revision, revision: revision === "applied" ? "c".repeat(40) : null, at: minutesAgo(1)}});
  }
  for (const item of extra) {
    runs.push(item.run);
    if (item.decision) decisions.push(item.decision);
  }
  if (waitingTasks) {
    // Neither is something to approve: a task asking a question, and a reviewed task that
    // changed nothing.
    runs.push(
      {id: "5a7e0000-0000-4000-8000-00000000000a", project_id: project.id, workflow_id: "task", workflow_name: "project.task", status: "needs_input",
        task_phase: "needs_input", task_title: "Pick a tone", task_question: "Which tone should the FAQ use?", review_required: false, created_at: minutesAgo(3)},
      {id: "5a7e0000-0000-4000-8000-00000000000b", project_id: project.id, workflow_id: "task", workflow_name: "project.task", status: "needs_input",
        task_phase: "review", task_title: "Check the links", task_has_changes: false, review_required: false, task_diff: {files: []}, created_at: minutesAgo(4)},
    );
  }
  const server = http.createServer(async (request, response) => {
    const url = new URL(request.url, "http://localhost");
    const send = value => {response.setHeader("Content-Type", "application/json"); response.end(JSON.stringify(value));};
    if (/^\/(?:system|activity|decisions|files|integrations|integrations\/callback\/github|document\/[^/]+|task\/[^/]+)?$/.test(url.pathname)) {
      const html = (await fs.readFile(path.join(assets, "index.html"), "utf8")).replaceAll("{{ASSET_VERSION}}", "test").replaceAll("{{CLERK_PUBLISHABLE_KEY}}", "");
      response.setHeader("Content-Type", "text/html"); return response.end(html);
    }
    if (url.pathname.startsWith("/assets/")) {
      const file = path.join(assets, url.pathname.slice(8));
      try {const body = await fs.readFile(file); response.setHeader("Content-Type", file.endsWith(".js") ? "text/javascript" : file.endsWith(".css") ? "text/css" : "application/octet-stream"); return response.end(body);} catch {response.writeHead(404); return response.end();}
    }
    if (slots && url.pathname.endsWith("/linkedin/up-next") && request.method === "DELETE") {
      slotWrites.push(url.pathname + url.search);
      slots.unqueued = [];
      return send(slots);
    }
    if (request.method !== "GET") {
      let raw = ""; for await (const chunk of request) raw += chunk;
      writes.push({path: url.pathname, body: JSON.parse(raw || "{}")});
      if (url.pathname.endsWith("/apply")) {
        const decision = decisions.find(item => url.pathname === `/api/decisions/${item.id}/apply`);
        const run = runs.find(item => item.id === decision?.run_id);
        if (!decision || !run) {response.statusCode = 404; return send({detail: "decision not found"});}
        // Approval binds the version the founder read; a newer revision asks again.
        const body = JSON.parse(raw || "{}");
        if (review && run.id === review.runId && body.action === "approve" && body.review_token !== review.current.review_token) {
          response.statusCode = 409; return send({detail: "This proposal changed after you opened it. Read it again, then approve."});
        }
        decisions.splice(decisions.indexOf(decision), 1);
        return send({...run, status: "stopped", review_decision: JSON.parse(raw || "{}").action === "decline" ? "declined" : "approved"});
      }
      if (url.pathname === "/api/integrations/github/complete") {
        Object.assign(integrations[0], {connection_id: "github-1", status: "connected", project_id: project.id, configuration: {}});
        return send(integrations[0]);
      }
      return send({});
    }
    if (url.pathname === "/api/projects") return send([project]);
    if (url.pathname.endsWith("/publish-preview")) return send(adapted ?? {adapt: false});
    if (/\/api\/projects\/[^/]+\/workflows$/.test(url.pathname)) return send([{id: "saved", workflow_key: "research.deep_dive", status: "active"}, ...(slots ? [{id: "slots-1", workflow_key: "social.linkedin_post_slots", status: "active"}] : [])]);
    // The posting slots, the approved posts, the day-before notice and approvals that never
    // got a slot (linkedin_slots.py).
    if (slots && url.pathname.endsWith("/linkedin/up-next")) return send(slots);
    if (/\/api\/projects\/[^/]+\/runs$/.test(url.pathname)) return send(olderDraft ? runs.filter(run => run.workflow_name !== "content.generate") : runs);
    const requestedRun = runs.find(run => url.pathname === `/api/workflows/runs/${run.id}`);
    if (requestedRun) {
      runReads.push(requestedRun.id);
      if (unavailableDraft) {response.statusCode = 503; return send({detail: "Temporarily unavailable"});}
      return send(requestedRun);
    }
    if (review && url.pathname === `/api/workflows/runs/${review.runId}/review`) return send(review.current);
    // Film versions a coding agent uploaded, and their files at the version's revision.
    if (films && /^\/api\/projects\/[^/]+\/films$/.test(url.pathname)) return send({films: films.versions});
    if (films && url.pathname.endsWith("/files/raw")) {
      const file = films.files[url.searchParams.get("path")];
      if (!file) {response.statusCode = 404; return send({detail: "not found"});}
      response.setHeader("Content-Type", file.endsWith(".mp4") ? "video/mp4" : "image/jpeg"); return response.end(await fs.readFile(file));
    }
    // A content.generate draft's current review: it may be approved, or revised from feedback.
    const drafted = runs.find(run => run.workflow_name === "content.generate" && url.pathname === `/api/workflows/runs/${run.id}/review`);
    if (drafted) return send({run_id: drafted.id, status: drafted.status, version: 1, is_current: true, can_approve: true, can_request_changes: true, review_token: `token-${drafted.id}`});
    if (url.pathname.endsWith("/decisions")) return send(decisions);
    if (url.pathname.endsWith("/integrations")) return send(integrations);
    if (url.pathname.endsWith("/infra.github/options")) return send([{id: "repo-1", label: "example/site"}]);
    if (url.pathname.endsWith("/system")) return send({workflow_count: 1, running_count: 0, waiting_count: decisions.length, runs_this_month: 2, timezone: "UTC"});
    const saved = runs.find(item => url.pathname === `/api/workflows/runs/${item.id}/artifact/document`);
    if (saved) {
      return send({markdown: "# Which tools work with coding agents?", html: "<h1 id=\"title\">Which tools work with coding agents?</h1><p>Most use MCP.</p>",
        filename: saved.artifact_path.split("/").at(-1), path: saved.artifact_path, revision: saved.canonical_commit_sha,
        source_url: `/api/workflows/runs/${saved.id}/artifact`, timestamp: saved.created_at, word_count: 8, reading_minutes: 1, headings: [], related_documents: []});
    }
    if (url.pathname.endsWith("/files")) return send({revision: "a".repeat(40), files: [{path: "content/drafts/which-tools.md"}, {path: "content/drafts/other.md"}]});
    if (url.pathname.startsWith("/api/")) return send([]);
    response.writeHead(404).end();
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  return {server, task, writes, runReads, base: `http://127.0.0.1:${server.address().port}`};
}

test("an older pending draft loads its run outside recent history on first load and polling", async () => {
  const {server, base, runReads, writes} = await serve({olderDraft: true, adapted: {adapt: true, mode: "github_pr"}});
  const browser = await chromium.launch({headless: true});
  try {
    const {page, context, errors} = await open(browser, base, "/decisions?project=project-1");
    const card = page.locator(".decision-detail-card");
    await card.waitFor({timeout: 5000});
    await page.waitForFunction(() => !document.querySelector('[data-apply-decision]')?.disabled);
    assert.equal(await card.getByRole("button", {name: "Publish", exact: true}).count(), 1);
    assert.equal(runReads.length, 1);
    await page.evaluate(async () => {clearTimeout(state.pollTimer); await pollRuns(); clearTimeout(state.pollTimer);});
    assert.equal(runReads.length, 2);
    assert.equal(await card.getByRole("button", {name: "Publish", exact: true}).count(), 1);
    assert.equal(await page.locator(".view-error").count(), 0);
    assert.deepEqual(writes, []);
    assert.deepEqual(errors, []);
    await context.close();
  } finally {await browser.close(); server.close();}
});

test("an unavailable older run leaves Decisions readable with approval disabled", async () => {
  const {server, base, writes} = await serve({olderDraft: true, unavailableDraft: true, adapted: {adapt: false}});
  const browser = await chromium.launch({headless: true});
  try {
    const {page, context, errors} = await open(browser, base, "/decisions?project=project-1");
    const card = page.locator(".decision-detail-card");
    await card.waitFor({timeout: 5000});
    assert.equal(await card.locator('[data-apply-decision]').isDisabled(), true);
    assert.match(await card.innerText(), /run could not load/);
    assert.equal(await page.locator(".view-error").count(), 0);
    assert.deepEqual(writes, []);
    assert.deepEqual(errors, []);
    await context.close();
  } finally {await browser.close(); server.close();}
});

async function open(browser, base, url) {
  const errors = [];
  const context = await browser.newContext({viewport: {width: 1440, height: 1000}});
  await context.route("**/*", route => route.request().url().startsWith(base) ? route.continue() : route.abort());
  await context.addInitScript(() => {
    window.Clerk = {load: async () => {}, isSignedIn: true, user: {id: "member", firstName: "QA"}, session: {getToken: async () => "synthetic-test-only"}, mountSignIn: () => {}};
    localStorage.setItem("tin-lite:theme", "light");
  });
  const page = await context.newPage();
  page.on("pageerror", error => errors.push(error.message));
  await page.goto(base + url);
  return {page, context, errors};
}

test("a task's decision describes the change in a few sentences, with no diff on the card", async () => {
  const {server, task, base} = await serve();
  const browser = await chromium.launch({headless: true});
  try {
    const {page, context, errors} = await open(browser, base, "/decisions?project=project-1");
    const card = page.locator(".decision-detail-card");
    await card.waitFor();
    // The list names each decision; the card subtitle reads as words, IDs only on hover.
    assert.deepEqual(await page.locator(".decision-list-item strong").allTextContents(), ["Update the FAQ", "Research a question deeply"]);
    const subtitle = card.locator(":scope > header code");
    assert.equal(await card.locator(":scope > header strong").textContent(), "Update the FAQ");
    assert.equal(await subtitle.textContent(), "One-off project task · Waiting 5m");
    assert.match(await subtitle.getAttribute("title"), /^project\.task · run_5a7e$/);
    // The body is the task's own summary, three sentences at most; the diff stays on the task page.
    assert.equal(await card.locator(".decision-detail-body").innerText(), "Rewrites the pricing answer in the FAQ. Adds a diagram of the plans. Removes a claim the site no longer makes.");
    assert.equal(await card.locator(".task-diff, .task-review-files, pre, table, ul, ol").count(), 0);
    // The button row is controls only; "Waiting 5m" under the title is the one time shown.
    assert.equal(await card.locator("footer > span").count(), 0);
    assert.deepEqual(await card.locator("footer button").allTextContents(), ["Discard", "Approve changes"]);
    assert.equal(await page.getByText("Observe", {exact: false}).count(), 0);
    await card.getByRole("button", {name: "Open", exact: true}).click();
    await page.waitForURL(`**/task/${task.id}**`);

    // A review with nothing attached offers its one link and no filler sentence.
    await page.goto(`${base}/decisions?project=project-1`);
    await page.locator('[data-decision-id="report-decision"]').click();
    assert.equal(await card.locator(":scope > header strong").textContent(), "Research a question deeply");
    assert.equal(await subtitle.textContent(), "Just arrived");
    // "<workflow> is ready for your review." only repeated the title, so it is left out.
    assert.equal(await card.locator(".decision-summary").count(), 0);
    assert.equal(await card.getByRole("button", {name: "Open", exact: true}).count(), 1);
    assert.equal(await card.locator(".decision-detail-body > *").count(), 0);
    assert.equal(await card.getByRole("button", {name: "Approve", exact: true}).count(), 1);
    assert.deepEqual(errors, []);
    await context.close();
  } finally { await browser.close(); server.close(); }
});

test("the address bar keeps only the project after a connection callback and while moving around", async () => {
  const {server, base} = await serve();
  const browser = await chromium.launch({headless: true});
  try {
    const callback = "/integrations/callback/github?code=synthetic&state=synthetic&installation_id=7&setup_action=install&iss=https%3A%2F%2Fgithub.com%2Flogin%2Foauth";
    const {page, context, errors} = await open(browser, base, callback);
    await page.getByText("example/site", {exact: true}).waitFor();
    let current = new URL(page.url());
    assert.equal(current.pathname, "/integrations");
    assert.deepEqual([...current.searchParams.keys()], ["project"]);
    await page.keyboard.press("Escape");
    await context.close();

    // A leftover from an earlier sign-in does not follow the person to the next page.
    const again = await open(browser, base, "/system?project=project-1&iss=https%3A%2F%2Fgithub.com%2Flogin%2Foauth");
    await again.page.locator('.nav-item[data-view="decisions"]').click();
    await again.page.locator(".decision-detail-card").waitFor();
    current = new URL(again.page.url());
    assert.equal(current.pathname, "/decisions");
    assert.deepEqual([...current.searchParams.entries()], [["project", "project-1"]]);
    assert.deepEqual([...errors, ...again.errors], []);
    await again.context.close();
  } finally { await browser.close(); server.close(); }
});

test("a draft with a waiting revision cannot be approved until the revision is resolved", async () => {
  const {server, writes, base} = await serve({draft: "waiting"});
  const browser = await chromium.launch({headless: true});
  try {
    const {page, context, errors} = await open(browser, base, "/decisions?project=project-1");
    const card = page.locator(".decision-detail-card");
    // Decisions lists only the newest version, so this older copy is a fallback: if it shows,
    // it still cannot be approved, and the button row says nothing about it.
    await card.getByRole("button", {name: "Publish now", exact: true}).waitFor();
    assert.equal(await card.locator("footer > span").count(), 0);
    assert.equal(await card.locator(".decision-detail-body").innerText(), "Most marketing tools reach coding agents through an MCP server or a command-line tool.");
    // Every approval looks blocked, not only the primary one, and nothing can be remembered.
    const looks = await card.locator("footer").evaluate(footer => [...footer.querySelectorAll("[data-apply-decision]")].map(button => {
      const style = getComputedStyle(button);
      return {name: button.textContent, disabled: button.disabled, color: style.color, background: style.backgroundColor, cursor: style.cursor};
    }));
    assert.deepEqual(looks, [
      {name: "Open a pull request", disabled: true, color: "rgba(38, 35, 26, 0.35)", background: "rgba(0, 0, 0, 0)", cursor: "not-allowed"},
      {name: "Publish now", disabled: true, color: "rgba(38, 35, 26, 0.35)", background: "rgba(38, 35, 26, 0.08)", cursor: "not-allowed"},
    ]);
    assert.equal(await card.getByText("Do this for future drafts").count(), 0);
    await card.getByRole("button", {name: "Publish now", exact: true}).click({force: true});
    assert.deepEqual(writes.filter(item => item.path.includes("/apply")), [], "a disabled approval must not reach the server");
    assert.deepEqual(errors, []);
    await context.close();
  } finally { await browser.close(); server.close(); }
});

test("after a revision is applied the older draft can only stay in Tin", async () => {
  const {server, writes, base} = await serve({draft: "applied"});
  const browser = await chromium.launch({headless: true});
  try {
    const {page, context, errors} = await open(browser, base, "/decisions?project=project-1");
    const card = page.locator(".decision-detail-card");
    await card.getByRole("button", {name: "Keep in Tin", exact: true}).waitFor();
    assert.equal(await card.locator(".decision-note").innerText(), "A one-off task revised this after it was saved. The revised copy is in Files; this one can only stay in Tin.");
    assert.equal(await card.locator("footer > span").count(), 0);
    assert.equal(await card.getByRole("button", {name: "Publish now", exact: true}).count(), 0);
    assert.equal(await card.getByRole("button", {name: "Open a pull request", exact: true}).count(), 0);
    await card.getByRole("button", {name: "Keep in Tin", exact: true}).click();
    await page.getByText("Draft kept in Tin. Nothing was published.", {exact: true}).waitFor();
    const [approval] = writes.filter(item => item.path.includes("/apply"));
    assert.equal(approval.body.delivery, "none");
    assert.deepEqual(errors, []);
    await context.close();
  } finally { await browser.close(); server.close(); }
});

test("a release announcement card says what the draft is in one sentence, without repeating itself", async () => {
  for (const release of ["saved", "older"]) {
    const {server, base} = await serve({release});
    const browser = await chromium.launch({headless: true});
    try {
      const {page, context, errors} = await open(browser, base, "/decisions?project=project-1");
      const card = page.locator(".decision-detail-card");
      await card.waitFor();
      const text = async selector => (await card.locator(selector).allTextContents()).map(item => item.trim());
      const [title] = await text(":scope > header strong");
      const [subtitle] = await text(":scope > header code");
      const summary = await text(".decision-summary");
      // Prose only: no file box, notice or list in the body, and one link to the draft.
      assert.equal(await card.locator(".decision-detail-body > *").count(), summary.length);
      assert.equal(await card.getByRole("button", {name: "Open", exact: true}).count(), 1);
      if (release === "saved") {
        assert.equal(title, "Release announcements for Tin");
        assert.equal(subtitle, "Announce a new release · Waiting 1h");
        assert.deepEqual(summary, ["What shipped: Public workflow packages anyone can contribute."]);
      } else {
        // Saved before outputs carried their heading, then named from its own file: the card
        // counts what it announces instead of standing empty under the workflow's name.
        assert.equal(title, "Tin release: brand guides, a public Registry");
        assert.equal(subtitle, "Announce a new release · Waiting 1h");
        assert.deepEqual(summary, ["Announces six features and one improvement, with drafts for X, LinkedIn and your newsletter."]);
      }
      const shown = [title, subtitle, ...summary];
      assert.equal(new Set(shown.map(item => item.toLowerCase())).size, shown.length, `repeated text: ${shown.join(" | ")}`);
      assert.deepEqual(errors, []);
      await context.close();
    } finally { await browser.close(); server.close(); }
  }
});

const projectId = "project-1";
function reviewRun(id, fields) {
  return {id, project_id: projectId, status: "needs_input", review_required: true, canonical_commit_sha: "b".repeat(40), created_at: minutesAgo(120), ...fields};
}

test("an output without a heading is named by its workflow and day, and a task that changed nothing says so", async () => {
  const batch = reviewRun("5b0c0000-0000-4000-8000-000000000005", {workflow_id: "batch", workflow_name: "workflow.code", artifact_path: "social/batches/2026-09-29.md"});
  const tidy = {id: "5a7e0000-0000-4000-8000-000000000006", project_id: projectId, workflow_id: "task", workflow_name: "project.task", status: "needs_input",
    task_phase: "review", task_title: "Tidy the FAQ", task_has_changes: null, review_required: false, task_diff: {files: []}, review_requested_at: minutesAgo(30), created_at: minutesAgo(40)};
  const {server, base} = await serve({extra: [
    {run: batch, decision: {id: "batch-decision", run_id: batch.id, project_id: projectId, workflow_key: "social.post_batch", workflow_title: "Social post batch",
      kind: "review", title: "Review: Social post batch · Sep 29", output_title: "Social post batch · Sep 29", explanation: "Review the complete output before this workflow continues.",
      consequence: "", items: [{file: batch.artifact_path, revision: batch.canonical_commit_sha, title: "2026-09-29.md"}], created_at: batch.created_at, version_saved_at: "2026-09-29T09:05:00Z"}},
    {run: tidy, decision: {id: "tidy-decision", run_id: tidy.id, project_id: projectId, workflow_key: "project.task", workflow_title: "One-off project task",
      kind: "review", title: "Review: Tidy the FAQ", output_title: "Tidy the FAQ", explanation: "Review the proposed project changes before they are applied.",
      consequence: "", items: [], created_at: tidy.review_requested_at, version_saved_at: tidy.review_requested_at}},
  ]});
  const browser = await chromium.launch({headless: true});
  try {
    const {page, context, errors} = await open(browser, base, "/decisions?project=project-1");
    const card = page.locator(".decision-detail-card");
    await card.waitFor();
    await page.locator('[data-decision-id="batch-decision"]').click();
    assert.equal(await page.locator('[data-decision-id="batch-decision"] strong').textContent(), "Social post batch · Sep 29");
    // The title already names the workflow, so the subtitle does not repeat it.
    assert.equal(await card.locator(":scope > header strong").textContent(), "Social post batch · Sep 29");
    assert.equal(await card.locator(":scope > header code").textContent(), "Waiting 2h");
    assert.equal(await card.locator("footer > span").count(), 0);

    await page.locator('[data-decision-id="tidy-decision"]').click();
    assert.equal(await card.locator(":scope > header strong").textContent(), "Tidy the FAQ");
    assert.equal(await card.locator(".decision-detail-body").innerText(), "Finished without changing any files.");
    assert.deepEqual(errors, []);
    await context.close();
  } finally { await browser.close(); server.close(); }
});

test("the button row holds only controls, and a draft opened from Decisions shows its folder path", async () => {
  const {server, base} = await serve({draft: null});
  const browser = await chromium.launch({headless: true});
  try {
    const {page, context, errors} = await open(browser, base, "/decisions?project=project-1");
    const card = page.locator(".decision-detail-card");
    await card.getByRole("button", {name: "Publish now", exact: true}).waitFor();
    assert.equal(await card.locator("footer > span").count(), 0);
    assert.deepEqual(await card.locator("footer button").allTextContents(), ["Discard", "Open a pull request", "Publish now"]);
    // The "future drafts" box sits on the left of the row, the buttons on the right, on one line.
    const row = await card.locator("footer").evaluate(footer => {
      const box = footer.querySelector(".decision-remember").getBoundingClientRect();
      const buttons = [...footer.querySelectorAll("button")].map(button => button.getBoundingClientRect());
      return {boxRight: box.right, firstButton: Math.min(...buttons.map(item => item.left)), rows: new Set([box, ...buttons].map(item => Math.round(item.top + item.height / 2))).size};
    });
    assert.ok(row.boxRight < row.firstButton, JSON.stringify(row));
    assert.equal(row.rows, 1);

    await card.getByRole("button", {name: "Open", exact: true}).click();
    const crumbs = page.locator("nav.markdown-filename");
    await crumbs.waitFor();
    // The same clickable path as the Files file view: folders open Files, the name is text.
    assert.deepEqual(await crumbs.locator("button").allTextContents(), ["content", "drafts"]);
    assert.equal(await crumbs.locator('[aria-current="page"]').textContent(), "which-tools.md");
    await crumbs.getByRole("button", {name: "drafts", exact: true}).click();
    await page.waitForURL(url => new URL(url).pathname === "/files");
    assert.equal(await page.evaluate(() => state.filesDirectory), "content/drafts");
    assert.deepEqual(errors, []);
    await context.close();
  } finally { await browser.close(); server.close(); }
});

test("a proposal can be discarded: it leaves Decisions and every count, the guide stays", async () => {
  const style = reviewRun("57e10000-0000-4000-8000-000000000007", {workflow_id: "style", workflow_name: "style.capture", artifact_path: "style/proposals/2026-09-29-writing-style.md", created_at: minutesAgo(5)});
  const {server, writes, base} = await serve({extra: [{run: style, decision: {id: "style-decision", run_id: style.id, project_id: projectId, workflow_key: "style.capture",
    workflow_title: "Capture writing style", kind: "review", title: "Review: Writing style guide for Example project", output_title: "Writing style guide for Example project",
    explanation: "Proposes short, direct sentences that name the file and the next step.", consequence: "",
    items: [{file: style.artifact_path, revision: style.canonical_commit_sha, title: "2026-09-29-writing-style.md"}], created_at: style.created_at, version_saved_at: "2026-09-29T12:10:00Z"}}]});
  const browser = await chromium.launch({headless: true});
  try {
    const {page, context, errors} = await open(browser, base, "/decisions?project=project-1");
    const card = page.locator(".decision-detail-card");
    await card.waitFor();
    assert.equal(await page.locator("#decision-count").textContent(), "3");
    await page.locator('[data-decision-id="style-decision"]').click();
    assert.equal(await card.locator("footer > span").count(), 0);
    assert.deepEqual(await card.locator("footer button").allTextContents(), ["Discard", "Approve"]);
    assert.equal(await card.getByRole("button", {name: "Discard", exact: true}).evaluate(button => getComputedStyle(button).color), "rgb(190, 58, 0)");

    await card.getByRole("button", {name: "Discard", exact: true}).click();
    await page.getByText("Proposal discarded. The current guide is unchanged.", {exact: true}).waitFor();
    assert.deepEqual(writes.filter(item => item.path.endsWith("/apply")).map(item => [item.path, item.body]), [["/api/decisions/style-decision/apply", {action: "decline"}]]);
    assert.equal(await page.locator('[data-decision-id="style-decision"]').count(), 0);
    assert.equal(await page.locator("#decision-count").textContent(), "2");
    assert.equal(await page.locator("#project-summary").textContent(), "Example · 0 running");
    assert.deepEqual(errors, []);
    await context.close();
  } finally { await browser.close(); server.close(); }
});

test("a proposal the coding agent revised says so, and approving an older version asks again", async () => {
  const style = reviewRun("57e10000-0000-4000-8000-000000000008", {workflow_id: "style", workflow_name: "style.capture", artifact_path: "style/proposals/2026-10-01-writing-style.md", created_at: minutesAgo(5)});
  const view = (count, token, by = "Claude Code") => ({run_id: style.id, project_id: projectId, status: "needs_input", review_token: token, can_approve: true, can_request_changes: false,
    is_current: true, version: 1, versions: [], conflict: null, artifact: {run_id: style.id, path: style.artifact_path, revision: "c".repeat(40), sha256: token},
    documents: [{path: style.artifact_path, destination: ".agents/skills/writing-style/SKILL.md", change: "updated"}],
    proposal_revisions: {count, latest_by: by, latest_by_you: true, latest_at: "2026-10-01T14:05:00Z", history: []}});
  const review = {runId: style.id, current: view(1, "1".repeat(64))};
  const {server, writes, base} = await serve({review, extra: [{run: style, decision: {id: "style-revised", run_id: style.id, project_id: projectId, workflow_key: "style.capture",
    workflow_title: "Capture writing style", kind: "review", title: "Review: Writing style guide", output_title: "Writing style guide",
    explanation: "Proposes short, direct sentences.", consequence: "", items: [{file: style.artifact_path, revision: style.canonical_commit_sha, title: "2026-10-01-writing-style.md"}],
    created_at: style.created_at, version_saved_at: "2026-10-01T12:10:00Z"}}]});
  const browser = await chromium.launch({headless: true});
  try {
    const {page, context, errors} = await open(browser, base, "/decisions?project=project-1");
    const card = page.locator(".decision-detail-card");
    await card.waitFor();
    await page.locator('[data-decision-id="style-revised"]').click();
    const line = card.locator(".review-proposal-revisions");
    await line.waitFor();
    assert.match(await line.textContent(), /^Revised once by Claude Code\. Latest /);
    assert.deepEqual(await card.locator("footer button").allTextContents(), ["Discard", "Approve"]);

    // The agent revises again while the card is open; the old version cannot be approved.
    review.current = view(2, "2".repeat(64), "Codex");
    await card.getByRole("button", {name: "Approve", exact: true}).click();
    await page.getByText("Could not apply decision: This proposal changed after you opened it. Read it again, then approve.", {exact: true}).waitFor();
    await page.waitForFunction(() => /^Revised twice by Codex\./.test(document.querySelector(".review-proposal-revisions")?.textContent || ""));
    await page.waitForFunction(() => !document.querySelector("[data-apply-decision]")?.disabled);
    await card.getByRole("button", {name: "Approve", exact: true}).click();
    await page.getByText("Decision applied.", {exact: true}).waitFor();
    assert.deepEqual(writes.filter(item => item.path.endsWith("/apply")).map(item => item.body.review_token), ["1".repeat(64), "2".repeat(64)]);
    assert.deepEqual(errors, []);
    await context.close();
  } finally { await browser.close(); server.close(); }
});

test("only the menu badge counts what waits, and it matches the Decisions list", async () => {
  const {server, base} = await serve({waitingTasks: true});
  const browser = await chromium.launch({headless: true});
  try {
    const {page, context, errors} = await open(browser, base, "/decisions?project=project-1");
    await page.locator(".decision-detail-card").waitFor();
    // A task asking a question and a reviewed task that changed nothing are in neither count.
    assert.equal(await page.locator(".decision-list-item").count(), 2);
    assert.equal(await page.locator("#decision-count").textContent(), "2");
    // Neither the project line nor the Decisions heading repeats the count.
    assert.equal(await page.locator("#project-summary").textContent(), "Example · 0 running");
    assert.equal(await page.locator(".decisions-header code").count(), 0);
    await page.locator('.nav-item[data-view="workflows"]').click();
    await page.locator(".system-view").waitFor();
    assert.equal(await page.locator("#project-summary").textContent(), "Example · 0 running");
    assert.deepEqual(errors, []);
    await context.close();
  } finally { await browser.close(); server.close(); }
});

test("a page Tin adapts to the site has one Publish button and no text beside it", async () => {
  const cases = [
    ["github_commit", "Tin adapts it to your site and commits it to main · up to $5"],
    ["github_pr", "Tin adapts it to your site and opens a pull request · up to $5"],
  ];
  for (const [mode, footer] of cases) {
    const sentence = footer.split(" · ")[0];
    const {server, writes, base} = await serve({adapted: {adapt: true, label: "Publish", mode, repository: "example/site", sentence,
      cost: {estimated_usd: "5.00", maximum_usd: "5.00"}, footer}});
    const browser = await chromium.launch({headless: true});
    try {
      const {page, context, errors} = await open(browser, base, "/decisions?project=project-1");
      const card = page.locator(".decision-detail-card");
      const publish = card.getByRole("button", {name: "Publish", exact: true});
      await page.waitForFunction(() => document.querySelector('[data-adapted="true"]')?.disabled === false);
      // One primary button and Discard; the generic Markdown choices and the remember box are gone.
      assert.deepEqual(await card.locator("footer button").allTextContents(), ["Discard", "Publish"]);
      assert.equal(await publish.isDisabled(), false);
      assert.equal(await card.locator("[data-decision-remember]").count(), 0);
      // The body stays one sentence and the single proposed-URL line.
      assert.equal(await card.locator(".decision-summary").innerText(), "Most marketing tools reach coding agents through an MCP server or a command-line tool.");
      assert.equal((await card.locator(".page-url-line").textContent()).replace(/\s+/g, " ").trim(), "Proposed URL https://example.com/which-tools-work-with-coding-agents");
      // What Publish does goes to coding agents over MCP; the card shows neither it nor the cost.
      assert.equal(await card.locator("footer > span").count(), 0);
      assert.equal(await card.getByText(sentence, {exact: false}).count(), 0);
      await card.getByRole("button", {name: "Publish", exact: true}).click();
      await page.getByText("Approved. Tin is adapting the page to your site.", {exact: true}).waitFor();
      const [approval] = writes.filter(item => item.path.includes("/apply"));
      assert.equal(approval.path, "/api/decisions/adapted-decision/apply");
      assert.deepEqual({action: approval.body.action, delivery: approval.body.delivery, remember: approval.body.remember}, {action: "approve", delivery: mode, remember: false});
      assert.deepEqual(errors, []);
      await context.close();
    } finally { await browser.close(); server.close(); }
  }
});

test("without adaptation the page keeps its Publish now and pull request choices", async () => {
  const {server, base} = await serve({adapted: {adapt: false}});
  const browser = await chromium.launch({headless: true});
  try {
    const {page, context, errors} = await open(browser, base, "/decisions?project=project-1");
    const card = page.locator(".decision-detail-card");
    await card.getByRole("button", {name: "Publish now", exact: true}).waitFor();
    assert.deepEqual(await card.locator("footer button").allTextContents(), ["Discard", "Open a pull request", "Publish now"]);
    assert.equal(await card.getByRole("button", {name: "Publish", exact: true}).count(), 0);
    assert.deepEqual(errors, []);
    await context.close();
  } finally { await browser.close(); server.close(); }
});

test("discarding a draft asks once, then leaves it in Files and publishes nothing", async () => {
  const {server, writes, base} = await serve({draft: null});
  const browser = await chromium.launch({headless: true});
  try {
    const {page, context, errors} = await open(browser, base, "/decisions?project=project-1");
    const card = page.locator(".decision-detail-card");
    await card.getByRole("button", {name: "Publish now", exact: true}).waitFor();
    const asked = [];
    page.once("dialog", dialog => {asked.push(dialog.message()); dialog.dismiss();});
    await card.getByRole("button", {name: "Discard", exact: true}).click();
    assert.deepEqual(asked, ["Discard this draft? It stays in Files, and nothing is published."]);
    assert.deepEqual(writes.filter(item => item.path.endsWith("/apply")), [], "a dismissed confirm sends nothing");

    page.once("dialog", dialog => dialog.accept());
    await card.getByRole("button", {name: "Discard", exact: true}).click();
    await page.getByText("Discarded. It stays in Files, and nothing was published.", {exact: true}).waitFor();
    assert.deepEqual(writes.filter(item => item.path.endsWith("/apply")).map(item => item.body), [{action: "decline"}]);
    assert.equal(await page.locator('[data-decision-id="draft-decision"]').count(), 0);
    assert.deepEqual(errors, []);
    await context.close();
  } finally { await browser.close(); server.close(); }
});

test("a film a coding agent uploaded: its directions to pick from, then the cut to approve or send back", async () => {
  const sheet = name => path.resolve(`web/film/examples/${name}/sheet.jpg`);
  const names = ["Iceberg", "Flow", "Zoom out", "Orbit", "One person"];
  const sketches = names.map((name, index) => ({n: index + 1, name, still: `films/funnel.assets/${index + 1}-${name.toLowerCase().replace(" ", "-")}.jpg`,
    page: `films/funnel.assets/${index + 1}-${name.toLowerCase().replace(" ", "-")}.html`, about: `What ${name} shows, in one sentence.`}));
  const files = Object.fromEntries(sketches.map((item, index) => [item.still, sheet(index % 2 ? "onboarding" : "people")]));
  const directions = {slug: "funnel", id: "v1", version: 1, kind: "directions", title: "Your funnel is larger than you think", status: "waiting", revision: "c".repeat(40),
    picked: null, note: "", uploaded_at: minutesAgo(2), decided_at: null,
    directions: {recommended: 2, runner_up: 1, why: "Its frame says the claim without the caption: a wide band of people who never visit, with the 96 who fit traced in green.", sketches}};
  const cut = {slug: "herding", id: "v2", version: 2, kind: "film", title: "Draw a circle, and the sheep follow", status: "waiting", revision: "d".repeat(40),
    picked: null, note: "", uploaded_at: minutesAgo(5), decided_at: null,
    film: {video: "films/herding.assets/film.mp4", poster: "films/herding.assets/poster.png", captions: null, width: 1920, height: 1080, seconds: 20}};
  files[cut.film.video] = sheet("people");
  files[cut.film.poster] = sheet("people");
  const {server, base, writes} = await serve({films: {versions: [directions, cut], files}});
  const browser = await chromium.launch({headless: true});
  try {
    const {page, context, errors} = await open(browser, base, "/decisions?project=project-1");
    await page.locator("[data-decision-id='film:funnel:1']").click();
    const card = page.locator(".film-directions");
    await card.waitFor({timeout: 5000});
    await page.waitForFunction(() => [...document.querySelectorAll(".film-directions img")].every(image => image.complete && image.naturalWidth > 0));
    assert.match(await card.locator("header code").innerText(), /^Film · Pick a direction · /);
    assert.equal(await card.locator("header strong").innerText(), "Your funnel is larger than you think");
    assert.equal(await card.locator(".film-direction-name strong").innerText(), "Flow");
    assert.equal(await card.locator(".film-direction-name span").innerText(), "Recommended");
    assert.match(await card.locator(".film-direction-reason").innerText(), /traced in green/);
    assert.deepEqual(await card.locator(".film-direction-strip span").allInnerTexts(), ["Iceberg", "Zoom out", "Orbit", "One person"]);
    if (process.env.FILM_CARD_SHOT) await card.screenshot({path: process.env.FILM_CARD_SHOT});
    // A click brings another up, with its own sentence, and the button follows it.
    await card.getByRole("button", {name: "Orbit"}).click();
    await page.locator(".film-directions .film-direction-name", {hasText: "Orbit"}).waitFor();
    assert.match(await page.locator(".film-direction-reason").innerText(), /What Orbit shows/);
    await page.locator("[data-film-note]").fill("End on the 96 who fit.");
    const waiting = Number(await page.locator("#decision-count").textContent());
    await page.getByRole("button", {name: "Build Orbit"}).click();
    await page.locator("[data-decision-id='film:funnel:1']").waitFor({state: "detached"});
    assert.equal(await page.locator("#decision-count").textContent(), String(waiting - 1));
    const pick = writes.find(item => item.path === "/api/projects/project-1/films/funnel/versions/1/decision");
    assert.deepEqual(pick.body, {decision: "pick", direction: 4, note: "End on the 96 who fit."});
    assert.match(await page.locator(".toast").innerText(), /Picked Orbit\. Your coding agent builds it next\./);
    // The cut plays where the still was; sending it back needs words.
    await page.locator("[data-decision-id='film:herding:2']").click();
    const watch = page.locator(".film-cut");
    await watch.waitFor();
    assert.match(await watch.locator("header code").innerText(), /^Film · Watch the film · /);
    await page.waitForFunction(() => document.querySelector(".film-cut video")?.src.startsWith("blob:"));
    await watch.getByRole("button", {name: "Ask for changes"}).click();
    assert.match(await page.locator(".toast").innerText(), /Say what to change first\./);
    assert.ok(!writes.some(item => item.path.includes("/films/herding/")));
    await page.locator("[data-film-note]").fill("Larger captions.");
    await watch.getByRole("button", {name: "Ask for changes"}).click();
    await page.locator("[data-decision-id='film:herding:2']").waitFor({state: "detached"});
    const changes = writes.find(item => item.path === "/api/projects/project-1/films/herding/versions/2/decision");
    assert.deepEqual(changes.body, {decision: "changes", direction: null, note: "Larger captions."});
    assert.deepEqual(errors, []);
    await context.close();
  } finally {await browser.close(); server.close();}
});

test("the day before a posting slot with nothing approved, Decisions asks for an approval", async () => {
  const schedule = {cadence: "weekly", weekdays: ["monday", "wednesday", "friday"], local_time: "09:00", timezone: "Europe/Istanbul"};
  const path = "social/linkedin/drafts/2026-11-11-company-posts.json";
  const notice = {id: "linkedin-slot:slots-1", slot_at: "2026-11-18T06:00:00+00:00", timezone: "Europe/Istanbul", schedule, ready: 4, waiting_for_cards: 0, path};
  const {server, base} = await serve({slots: {up_next: null, slots: {project_workflow_id: "slots-1", status: "active", schedule, next_at: notice.slot_at}, notice, batch: path}});
  const browser = await chromium.launch({headless: true});
  try {
    const {page} = await open(browser, base, "/decisions?project=project-1");
    const row = page.locator("[data-decision-id^='linkedin-slot:']");
    await row.waitFor({timeout: 5000});
    assert.equal(await row.locator("strong").innerText(), "Nothing is approved for Wed 9:00");
    assert.match(await page.locator(".decision-group-title").first().innerText(), /^LinkedIn posts\s*1$/);
    await row.click();
    const card = page.locator(".linkedin-slot-card");
    await card.waitFor();
    assert.equal(await card.locator("header strong").innerText(), "Nothing is approved for Wednesday 9:00");
    assert.equal(await card.locator("header code").innerText(), "LinkedIn posts · Example project");
    assert.equal(await card.locator(".decision-summary").innerText(), "Your LinkedIn page posts on Monday, Wednesday and Friday at 9:00. Four posts are ready. Approve one, or the slot passes and nothing goes out.");
    await card.getByRole("button", {name: "Pick a post"}).click();
    await page.waitForURL(url => new URL(url).searchParams.get("x_draft") === path);
  } finally {
    await browser.close();
    server.close();
  }
});

test("an approval that never got a posting slot asks to be approved again or let go", async () => {
  const schedule = {cadence: "weekly", weekdays: ["monday", "wednesday", "friday"], local_time: "09:00", timezone: "Europe/Istanbul"};
  const path = "social/linkedin/drafts/2026-11-11-company-posts.json";
  const unqueued = [{path, post_id: "p3", title: "We shipped the thing.", account: {name: "Example Co", kind: "organization"}, approved_at: "2026-11-10T09:00:00+00:00", approved_by_you: false, reason: "replaced"}];
  const {server, base} = await serve({slots: {up_next: null, queue: [], slots: {project_workflow_id: "slots-1", status: "active", schedule, next_at: "2026-11-18T06:00:00+00:00"}, notice: null, unqueued, batch: path}});
  const browser = await chromium.launch({headless: true});
  try {
    const {page} = await open(browser, base, "/decisions?project=project-1");
    const row = page.locator("[data-decision-id^='linkedin-unqueued:']");
    await row.waitFor({timeout: 5000});
    assert.equal(await row.locator("strong").innerText(), "Approved but never posted: We shipped the thing.");
    await row.click();
    const card = page.locator(".linkedin-slot-card");
    await card.waitFor();
    assert.match(await card.locator(".decision-summary").innerText(), /^A teammate approved this post .* to post as Example Co\. Another approval took its place before a slot came, so it never went out\./);
    await card.getByRole("button", {name: "Let it go"}).click();
    await row.waitFor({state: "detached"});
    assert.deepEqual(slotWrites, [`/api/projects/project-1/linkedin/up-next?path=${encodeURIComponent(path).replace(/%20/g, "+")}&post_id=p3`]);
  } finally {
    await browser.close();
    server.close();
  }
});
