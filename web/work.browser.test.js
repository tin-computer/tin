// Packaged dashboard with synthetic APIs. No live credentials or projects.
// Work: every project's open work, grouped by stream, with the state circle and owner, filters
// for one person and recent changes, and state changes that ask for what they need.
import assert from "node:assert/strict";
import test from "node:test";
import { chromium } from "playwright";
import { openApp, serveApp } from "./app-fixture.js";

async function withWork(run, options = {}) {
  const workWrites = [];
  const {server, base} = await serveApp({workWrites, ...options});
  const browser = await chromium.launch({headless: true});
  try {
    const opened = await openApp(browser, base, {url: "/work"});
    await opened.page.locator(".work-project").first().waitFor();
    await run({...opened, workWrites});
    assert.deepEqual(opened.errors, []);
    await opened.context.close();
  } finally {
    await browser.close();
    server.close();
  }
}

test("Work lists each project's open work by stream, done work behind the toggle", {timeout: 120000}, async () => {
  await withWork(async ({page}) => {
    assert.equal(new URL(page.url()).pathname, "/work");
    assert.equal(await page.locator("#main h1").textContent(), "Work");
    assert.equal(await page.locator('.nav-item[data-view="work"]').getAttribute("class"), "nav-item is-active");
    // Projects without work stay out.
    assert.deepEqual(await page.locator(".work-project h2").allTextContents(), ["Example Co", "Paloma"]);
    assert.deepEqual(await page.locator("#work-project .work-table-head span").allTextContents(), ["AEO/SEO", "Podcast"]);
    const stale = page.locator(".work-row", {hasText: "Draft podcast pitches"});
    assert.match(await stale.textContent(), /No change since Dec 4/);
    assert.equal(await stale.locator(".work-owner").textContent(), "ES");
    assert.match(await page.locator(".work-row", {hasText: "Logo files"}).textContent(), /Waiting on Paloma design.*Client/);
    assert.equal(await page.locator(".work-row", {hasText: "FAQ page"}).count(), 0);
    await page.getByRole("button", {name: "Show done"}).click();
    assert.equal(await page.locator(".work-row", {hasText: "FAQ page"}).locator("a.work-result").getAttribute("href"), "https://paloma.test/faq");
  });
});

test("Work narrows to one person", {timeout: 120000}, async () => {
  await withWork(async ({page}) => {
    await page.getByRole("button", {name: "Everyone"}).click();
    await page.getByRole("menuitem", {name: "Emre Sarbak"}).click();
    assert.deepEqual(await page.locator(".work-row .work-title span:last-child").allTextContents(), ["Draft podcast pitches"]);
  });
});

test("Done asks for the result before it saves", {timeout: 120000}, async () => {
  await withWork(async ({page, workWrites}) => {
    const row = page.locator(".work-row", {hasText: "Send the AEO report"});
    await row.getByRole("button", {name: "State: Open"}).click();
    await page.getByRole("menuitem", {name: "Done…"}).click();
    await row.getByRole("textbox", {name: "Result"}).fill("Sent to Selin");
    await row.getByRole("textbox", {name: "Link"}).fill("https://docs.test/aeo");
    await row.getByRole("button", {name: "Done"}).click();
    await page.locator(".work-row.is-done", {hasText: "Send the AEO report"}).waitFor({state: "detached"});
    assert.deepEqual(workWrites, [{method: "PATCH", id: "w-1", body: {expected_version: 1, state: "done", result: "Sent to Selin", result_url: "https://docs.test/aeo"}}]);
  });
});

test("A new item goes to the stream it was added in, for the person picked", {timeout: 120000}, async () => {
  await withWork(async ({page, workWrites}) => {
    await page.getByRole("button", {name: "Add to Podcast"}).click();
    await page.getByRole("textbox", {name: "Title"}).fill("Book the Founders pod");
    await page.locator(".work-edit").getByRole("button", {name: "Owner"}).click();
    await page.getByRole("menuitem", {name: "Emre Sarbak"}).click();
    await page.getByRole("button", {name: "Add", exact: true}).click();
    await page.locator(".work-row", {hasText: "Book the Founders pod"}).locator(".work-owner", {hasText: "ES"}).waitFor();
    assert.deepEqual(workWrites[0], {method: "POST", project: "project", body: {title: "Book the Founders pod", detail: "", stream: "Podcast", due_on: null, side: "us", assignee: "user_emre"}});
  });
});

test("Work shows only in the Tin team's project", {timeout: 120000}, async () => {
  const {server, base} = await serveApp({workProject: "tin-computer"});
  const browser = await chromium.launch({headless: true});
  try {
    const {page, context, errors} = await openApp(browser, base, {url: "/work"});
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
