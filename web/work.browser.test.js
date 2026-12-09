// Packaged dashboard with synthetic APIs. No live credentials or projects.
// Work: the team overview (System, then each client's streams and Other tasks), a client's
// overview, a stream's tracker, and the circles, owners and tasks set from the pages.
import assert from "node:assert/strict";
import test from "node:test";
import { chromium } from "playwright";
import { openApp, serveApp } from "./app-fixture.js";

async function withWork(run, {url = "/work", ...options} = {}) {
  const workWrites = [];
  const {server, base} = await serveApp({workWrites, ...options});
  const browser = await chromium.launch({headless: true});
  try {
    const opened = await openApp(browser, base, {url});
    await opened.page.locator(".cw .tbody").waitFor();
    await run({...opened, workWrites});
    assert.deepEqual(opened.errors, []);
    await opened.context.close();
  } finally {
    await browser.close();
    server.close();
  }
}

test("The overview shows System, then each client's streams and tasks", {timeout: 120000}, async () => {
  await withWork(async ({page}) => {
    assert.equal(new URL(page.url()).pathname, "/work");
    assert.equal(await page.locator('.nav-item[data-view="work"]').getAttribute("class"), "nav-item is-active");
    assert.deepEqual(await page.locator(".cw .tside .it").allTextContents(), ["System", "Acme", "Tin", "Templates"]);
    assert.deepEqual(await page.locator(".cw .page .h1").allTextContents(), ["System", "Acme", "Tin"]);
    const acme = page.locator("#acme");
    // Done streams and tasks hide behind the eye.
    assert.deepEqual(await acme.locator(".lrow:visible .nm").allTextContents(), ["AEO/SEO"]);
    assert.deepEqual(await acme.locator(".crow:visible .t").allTextContents(), ["Send the AEO report", "Book the podcast"]);
    await acme.getByRole("button", {name: "Show done and closed tasks"}).click();
    assert.deepEqual(await acme.locator(".crow:visible .t").allTextContents(), ["Send the AEO report", "Book the podcast", "FAQ page"]);
    // The team's own project keeps its tasks under System.
    assert.equal(await page.locator("#tin .tasks").count(), 0);
    assert.equal(await page.locator("#system .crow .t").textContent(), "Ship the Work pages");
  });
});

test("The owner filter keeps one person's streams and tasks", {timeout: 120000}, async () => {
  await withWork(async ({page}) => {
    await page.getByRole("button", {name: "Everyone"}).click();
    await page.locator(".cw-menu a", {hasText: "Emre Sarbak"}).click();
    await page.waitForURL(/owner=es/);
    await page.locator(".cw .picker", {hasText: "Emre Sarbak"}).waitFor();
    assert.equal(new URL(page.url()).searchParams.get("project"), "project");
    assert.deepEqual(await page.locator(".cw .tside .it").allTextContents(), ["System", "Acme"]);
    assert.deepEqual(await page.locator("#acme .crow:visible .t").allTextContents(), ["Book the podcast"]);
  });
});

test("Circles, owners and new tasks save from the overview", {timeout: 120000}, async () => {
  await withWork(async ({page, workWrites}) => {
    const row = page.locator("#acme .crow", {hasText: "Send the AEO report"});
    await row.getByRole("button", {name: "Status"}).click();
    assert.deepEqual(await page.locator(".cw-menu button").allTextContents(),
      ["Done", "In progress", "Waiting", "Not started", "Closed"]);
    await page.locator(".cw-menu button", {hasText: "In progress"}).click();
    await row.getByRole("button", {name: "Owner"}).click();
    await page.locator(".cw-menu button", {hasText: "Emre Sarbak"}).click();
    await page.locator("#acme").getByRole("button", {name: "Add a task"}).click();
    await page.locator("#acme .et").fill("Ask for the logo files");
    await page.locator("#acme .et").press("Enter");
    await page.locator("#acme .crow .t", {hasText: "Ask for the logo files"}).waitFor();
    await page.locator("#acme").getByRole("button", {name: "Add a stream"}).click();
    // Only the templates the client doesn't have yet.
    assert.deepEqual(await page.locator(".cw-menu button").allTextContents(), ["Paid ads"]);
    await page.keyboard.press("Escape");
    assert.deepEqual(workWrites.slice(0, 3), [
      {op: "status", client: "acme", stream: "_commitments", key: "t-1", status: "yellow"},
      {op: "task", client: "acme", key: "t-1", owner: "user_emre"},
      {op: "task", client: "acme", text: "Ask for the logo files", tip: "", owner: "user_ege", day: workWrites[2].day},
    ]);
  });
});

test("A client's overview leads to its tracker, whose circles save by key", {timeout: 120000}, async () => {
  await withWork(async ({page, workWrites}) => {
    await page.locator("#acme .client-link").click();
    await page.waitForURL(/\/work\/acme\?/);
    await page.locator(".cw .thead .stream-pick", {hasText: "Overview"}).waitFor();
    assert.deepEqual(await page.locator(".cw .page .h1").allTextContents(), ["AEO/SEO", "Podcast"]);
    assert.deepEqual(await page.locator("#aeo-seo .lrow .nm").allTextContents(), ["Audit", "Outreach"]);
    await page.locator("#aeo-seo .lrow .nm", {hasText: "Outreach"}).click();
    await page.waitForURL(/\/work\/acme\/aeo-seo\?/);
    await page.locator(".cw .tside .it", {hasText: "Audit"}).waitFor();
    assert.deepEqual(await page.locator(".cw .tside .gh").allTextContents(), ["Run"]);
    const schema = page.locator("#audit .tr", {hasText: "Schema"});
    await schema.getByRole("button", {name: "Status"}).click();
    await page.locator(".cw-menu button", {hasText: "Done"}).click();
    // Every row on the page done: the page's circle in the menu follows.
    await page.locator(".cw .tside .it", {hasText: "Audit"}).locator(".dot.green").waitFor();
    const ada = page.locator("#outreach .tr", {hasText: "Ada"});
    await ada.hover();
    await ada.getByRole("button", {name: "Cross out"}).click();
    assert.equal(await ada.isVisible(), false);
    assert.deepEqual(workWrites, [
      {op: "status", client: "acme", stream: "aeo-seo", key: "r:audit:schema", status: "green"},
      {op: "status", client: "acme", stream: "aeo-seo", key: "x:ada", status: "closed"},
    ]);
    await page.goBack();
    await page.waitForURL(/\/work\/acme\?/);
    await page.locator(".cw .thead .stream-pick", {hasText: "Overview"}).waitFor();
  });
});

test("On a phone a dropdown replaces the menu", {timeout: 120000}, async () => {
  const {server, base} = await serveApp();
  const browser = await chromium.launch({headless: true});
  try {
    const {page, context, errors} = await openApp(browser, base, {url: "/work", viewport: {width: 390, height: 800}});
    await page.locator(".cw .tbody").waitFor();
    assert.equal(await page.locator(".cw .tside").isVisible(), false);
    assert.equal(await page.locator(".cw .tsel").isVisible(), true);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    assert.ok(overflow <= 1, `page scrolls sideways by ${overflow}px`);
    assert.deepEqual(errors, []);
    await context.close();
  } finally {
    await browser.close();
    server.close();
  }
});

test("Work shows only in the Tin team's project", {timeout: 120000}, async () => {
  const {server, base} = await serveApp({workProject: "tin-computer"});
  const browser = await chromium.launch({headless: true});
  try {
    const {page, context, errors} = await openApp(browser, base, {url: "/work/acme"});
    await page.locator(".system-header h1").waitFor();
    assert.equal(new URL(page.url()).pathname, "/system");
    assert.equal(await page.locator('.nav-item[data-view="work"]').isVisible(), false);
    assert.deepEqual(errors, []);
    await context.close();
  } finally {
    await browser.close();
    server.close();
  }
});
