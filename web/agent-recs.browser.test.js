// Packaged dashboard with synthetic APIs. No live credentials or projects.
// Agent Recs: the tab shows once agent-recs/recs.json is in the project's files; its menu opens
// each page, the agent toggle and table controls redraw it, and no file text becomes markup.
import assert from "node:assert/strict";
import test from "node:test";
import { chromium } from "playwright";
import { openApp, serveApp } from "./app-fixture.js";

const json = (value) => JSON.stringify(value);
const recs = {
  version: 1,
  brand: "Example Co",
  agents: [{key: "claude", name: "Claude Code"}, {key: "codex", name: "Codex"}],
  pages: [
    {id: "interventions", name: "Interventions", state: "doing"},
    {id: "mentions-to-win", name: "Mentions to win", state: "done", tip: "Ranked for both agents"},
    {id: "search-demand", name: "Search demand"},
    {id: "process-setup", name: "Process setup", state: "waiting"},
  ],
  copy: {runs: [["First run", "done", "Finished Dec 1"], ["Rebuild data", "doing"]], heads: {latest_when: "Dec 10-11"}},
};
const sim = (m) => ({m, r: m / 2, n: 24, lo: m / 2, hi: m * 2, rlo: 0, rhi: m, k: [3, 2], groups: 4});
const ivt = [
  {name: "Guide page <img src=x onerror=\"window.injected=1\">", area: "own_site", groups: 12, effort: 1, claude: sim(0.162), codex: sim(0.02)},
  {name: "Comparison pages", area: "own_site", groups: 24, effort: 2, claude: sim(0.393), codex: sim(0.05), latest: {claude: {m: 0.65, lo: 0.5, hi: 0.8, r: 0.1, rlo: 0.01, rhi: 0.2, k: [9, 4], n: 12, ck: [1, 1], cn: 12, groups: 4}}},
];
const row = (site, inc) => ({site, title: "Our own listing", url: `https://${site}/`, type: "Review site", groups: 3, reach: 40, inc, p: 0.1, tasks: 4, src: 0, effort: 1});
const files = {
  "agent-recs/recs.json": json(recs),
  "agent-recs/data.json": json({IVT: ivt, TOTAL_AV: 1000, MW: {src: ["Test runs"]}}),
  // One agent's rows in two parts: the page reads every file in the folder.
  "agent-recs/mentions-to-win/claude-1.json": json({agent: "claude", rows: Array.from({length: 20}, (_, i) => row(`site${i}.com`, i / 100))}),
  "agent-recs/mentions-to-win/claude-2.json": json({agent: "claude", rows: Array.from({length: 10}, (_, i) => row(`more${i}.com`, 0.5 + i / 100))}),
  "agent-recs/mentions-to-win/codex.json": json({agent: "codex", rows: [row("codex-only.com", 0.2)]}),
};

async function open(options, url, run) {
  const served = await serveApp({decisionCount: 0, ...options});
  const browser = await chromium.launch({headless: true});
  try {
    const {page: tab, context, errors} = await openApp(browser, served.base, {url});
    await run(tab);
    assert.deepEqual(errors, []);
    await context.close();
  } finally {
    await browser.close();
    served.server.close();
  }
}

test("the tab stays hidden until the project has agent-recs/recs.json", {timeout: 120000}, async () => {
  await open({agentRecs: {files: {"agent-recs/data.json": "{}"}}}, "/system", async tab => {
    await tab.locator(".system-view").waitFor();
    assert.equal(await tab.locator('.nav-item[data-view="agent-recs"]').isHidden(), true);
  });
});

test("a broken manifest says what's wrong instead of a page", {timeout: 120000}, async () => {
  await open({agentRecs: {files: {"agent-recs/recs.json": "{"}}}, "/agent-recs", async tab => {
    await tab.locator(".agent-recs-view .ar-empty").waitFor();
    assert.match(await tab.locator(".agent-recs-view .ar-empty").innerText(), /isn't valid JSON/);
  });
});

test("the menu opens each page from the files; toggle, sort and rows redraw it", {timeout: 120000}, async () => {
  await open({agentRecs: {files}}, "/system", async tab => {
    const item = tab.locator('.nav-item[data-view="agent-recs"]');
    await item.waitFor();
    await item.click();
    await tab.locator(".ar-page .ar-table").waitFor();
    assert.equal(new URL(tab.url()).pathname, "/agent-recs");
    assert.deepEqual(await tab.locator(".ar-side .ar-it").allInnerTexts(), ["Interventions", "Mentions to win", "Search demand", "Process setup"]);
    assert.deepEqual(await tab.locator(".ar-side .ar-it .dot").evaluateAll(dots => dots.map(dot => dot.className)), ["dot yellow", "dot green", "dot red"]);
    assert.equal(await tab.locator(".ar-title").innerText(), "Interventions");

    // Interventions: sorted by expected increase, the file's text shown as text.
    const names = () => tab.locator(".ar-page tbody tr td:first-child").allInnerTexts();
    assert.deepEqual(await names(), ["Comparison pages", "Guide page <img src=x onerror=\"window.injected=1\">"]);
    assert.equal(await tab.locator(".ar-page tbody img").count(), 0);
    assert.equal(await tab.evaluate(() => window.injected), undefined);
    await tab.locator("[data-ar-agent=\"1\"]").click();
    assert.match(await tab.locator(".ar-page tbody tr").first().innerText(), /5\.0%/);
    await tab.locator('[data-ar-sort="ivt-codex:4"]').click();
    await tab.locator('[data-ar-sort="ivt-codex:4"]').click();
    assert.equal(await tab.locator('th:has([data-ar-sort="ivt-codex:4"])').getAttribute("aria-sort"), "ascending");
    await tab.locator("[data-ar-agent=\"0\"]").click();

    // Mentions to win: both of Claude Code's files, 25 rows a page.
    await tab.locator('.ar-side [data-ar-page="mentions-to-win"]').click();
    await tab.locator(".ar-page .ar-pager").waitFor();
    assert.equal(new URL(tab.url()).pathname, "/agent-recs/mentions-to-win");
    assert.equal(await tab.locator(".ar-pager small").innerText(), "30 rows");
    assert.equal(await tab.locator(".ar-page tbody tr").count(), 25);
    assert.equal(await tab.locator(".ar-page tbody .ar-site").first().innerText(), "more9.com");
    await tab.getByRole("button", {name: "Next rows"}).click();
    assert.equal(await tab.locator(".ar-pager span").innerText(), "2 / 2");
    assert.equal(await tab.locator(".ar-page tbody tr").count(), 5);
    await tab.locator("[data-ar-agent=\"1\"]").click();
    assert.deepEqual(await tab.locator(".ar-page tbody .ar-site").allInnerTexts(), ["codex-only.com"]);

    // A page whose numbers aren't in data.json yet says which key it reads.
    await tab.locator('.ar-side [data-ar-page="search-demand"]').click();
    await tab.getByText('This page reads "G" from agent-recs/data.json').waitFor();

    // Process setup reads only recs.json.
    await tab.locator('.ar-side [data-ar-page="process-setup"]').click();
    await tab.locator(".ar-page .ar-table").waitFor();
    assert.deepEqual(await tab.locator(".ar-page tbody td:first-child").allInnerTexts(), ["First run", "Rebuild data"]);

    // A reload on a page's address opens that page.
    await tab.reload();
    await tab.locator(".ar-page .ar-table").waitFor();
    assert.equal(await tab.locator(".ar-title").innerText(), "Process setup");
  });
});
