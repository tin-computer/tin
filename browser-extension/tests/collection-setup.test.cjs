"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { createWorkerHarness, SECRET } = require("./helpers/collection-worker-harness.cjs");

const TIN_TAB = { id: 1, url: "https://app.tin.computer/integrations", active: true };
const LINKEDIN_TAB = { id: 7, url: "https://www.linkedin.com/in/test-owner/" };
const setup = options => createWorkerHarness({ tabs: [TIN_TAB], ...options });
const OPEN = { open: true };
const GRANT = { grant: "synthetic-grant" };

test("installing or updating connects the Tin tabs that are already open", async () => {
  const h = await createWorkerHarness({ tabs: [TIN_TAB, { id: 2, url: "https://tin.computer/home" }, { id: 3, url: "https://example.com/" },
    { id: 4, url: "https://www.tin.computer/" }, { id: 5, url: "https://app.tin.computer/files", discarded: true }, LINKEDIN_TAB], manifest: "manifest.store.json" });
  h.refuses.add(2);
  await h.emit("installed", { reason: "chrome_update" });
  assert.deepEqual(h.injected, []);
  await h.emit("installed", { reason: "install" });
  assert.deepEqual(h.injected.map(item => item.tab), [1, 4], "a refused, sleeping or foreign tab is left alone");
  assert.deepEqual(h.injected[0].files, ["src/collection/bridge.js"]);
  await h.emit("installed", { reason: "update" });
  assert.equal(h.injected.length, 4);
  assert.deepEqual(h.logs, []);
});

test("DISCOVER without open never opens a tab", async () => {
  const h = await setup();
  for (const payload of [{}, { open: "true" }, { open: 1 }]) {
    const answer = await h.ask("DISCOVER", payload);
    assert.equal(answer.payload.reason, "open_linkedin_tab");
    assert.equal(answer.payload.account, null);
  }
  assert.deepEqual(h.created, []);
});

test("DISCOVER with open reads a LinkedIn tab the person already has", async () => {
  const h = await setup({ tabs: [TIN_TAB, LINKEDIN_TAB] });
  const answer = await h.ask("DISCOVER", OPEN);
  assert.equal(answer.payload.account.name, "Test Owner");
  await h.advance(600000);
  assert.deepEqual([h.created, h.closed], [[], []]);
});

test("a signed-out browser opens nothing until the person signs in", async () => {
  const h = await setup({ cookies: {} });
  for (let poll = 0; poll < 3; poll += 1) {
    assert.equal((await h.ask("DISCOVER", OPEN)).payload.reason, "open_linkedin_tab");
    await h.advance(2000);
  }
  assert.deepEqual(h.created, []);
  h.cookies = { li_at: SECRET, JSESSIONID: '"ajax:fixture"' };
  assert.equal((await h.ask("DISCOVER", OPEN)).payload.account.name, "Test Owner");
  assert.equal(h.created.length, 1);
});

test("a signed-in browser opens one inactive LinkedIn tab and reads the account from it", async () => {
  const h = await setup();
  const answer = await h.ask("DISCOVER", OPEN);
  assert.equal(answer.ok, true);
  assert.deepEqual(Object.keys(answer.payload).sort(), ["account", "cloud_available", "project_id", "protocol", "reason", "session_available", "version"]);
  assert.deepEqual([answer.payload.protocol, answer.payload.version, answer.payload.reason], [4, "0.4.6", ""]);
  assert.equal(answer.payload.account.name, "Test Owner");
  assert.deepEqual(h.created.map(tab => tab.active), [false]);
  assert.deepEqual(h.tabs.map(tab => tab.url), [TIN_TAB.url, "https://www.linkedin.com/feed/"]);
  assert.equal(h.outside().includes(SECRET), false, "the sign-in value stays inside Chrome");
});

test("DISCOVERs in flight and repeated ones share one tab", async () => {
  const h = await setup();
  const both = Promise.all([h.send("DISCOVER", OPEN), h.send("DISCOVER", OPEN)]);
  await h.advance(3000);
  assert.deepEqual((await both).map(answer => answer.payload.account.name), ["Test Owner", "Test Owner"]);
  for (let poll = 0; poll < 5; poll += 1) await h.ask("DISCOVER", OPEN);
  assert.equal(h.created.length, 1);
});

test("a slow LinkedIn page answers within the bound and is read by a later request", async () => {
  const h = await setup();
  h.loadsAfter = 20000;
  const started = h.now;
  const answer = await h.ask("DISCOVER", OPEN);
  assert.equal(answer.payload.reason, "linkedin_loading");
  assert.ok(h.now - started <= 13000);
  assert.equal((await h.ask("DISCOVER", OPEN)).payload.account.name, "Test Owner");
  assert.equal(h.created.length, 1);
});

test("a sign-in LinkedIn refuses is read once per request, without another tab", async () => {
  const h = await setup();
  h.me = { ok: false, code: "account_unavailable" };
  assert.equal((await h.ask("DISCOVER", OPEN)).payload.reason, "account_unavailable");
  assert.equal(h.reads, 1);
  await h.ask("DISCOVER", OPEN);
  assert.deepEqual([h.reads, h.created.length], [2, 1]);
});

test("closing the tab mid-way ends the wait and doesn't bring it back while the page keeps asking", async () => {
  const h = await setup();
  h.loadsAfter = 8000;
  const pending = h.send("DISCOVER", OPEN);
  await h.advance(2000);
  h.tabs = h.tabs.filter(tab => tab.id !== h.created[0].id);
  await h.advance(1000);
  assert.equal((await pending).payload.reason, "open_linkedin_tab");
  for (let poll = 0; poll < 200; poll += 1) { await h.ask("DISCOVER", OPEN); await h.advance(2000); }
  assert.equal(h.created.length, 1);
  await h.advance(130000);
  await h.ask("DISCOVER", OPEN);
  assert.equal(h.created.length, 2, "a new setup later may open one again");
});

test("a restarted worker keeps using the tab and still closes it", async () => {
  const h = await setup();
  h.loadsAfter = 8000;
  void h.send("DISCOVER", OPEN);
  await h.advance(2000);
  await h.restart();
  assert.equal((await h.ask("DISCOVER", OPEN)).payload.account.name, "Test Owner");
  assert.equal(h.created.length, 1);
  await h.restart();
  await h.advance(301000);
  assert.deepEqual(h.closed, [h.created[0].id]);
});

test("a worker stopped while opening the tab doesn't open another", async () => {
  const h = await setup();
  h.session.set("tin.linkedin.collection.setup_tab", { asked_at: h.now, close_at: h.now + 300000 });
  await h.restart();
  assert.equal((await h.ask("DISCOVER", OPEN)).payload.reason, "open_linkedin_tab");
  assert.deepEqual(h.created, []);
});

test("an unfinished setup closes its tab after about five minutes and doesn't reopen it for a page still asking", async () => {
  const h = await setup();
  await h.ask("DISCOVER", OPEN);
  await h.advance(280000);
  assert.deepEqual(h.closed, []);
  await h.ask("DISCOVER", OPEN);
  await h.advance(25000);
  assert.deepEqual(h.closed, [h.created[0].id]);
  assert.equal((await h.ask("DISCOVER", OPEN)).payload.reason, "open_linkedin_tab");
  assert.equal(h.created.length, 1);
});

test("browser-only setup pairs through the opened tab, then closes it", async () => {
  const h = await setup();
  await h.ask("DISCOVER", OPEN);
  const paired = await h.ask("PAIR", GRANT);
  assert.equal(paired.payload.project_id, "project-one");
  assert.equal((await h.ask("WAKE")).ok, true);
  assert.deepEqual(h.closed, []);
  await h.advance(20000);
  assert.deepEqual(h.closed, [h.created[0].id]);
  assert.equal(h.session.has("tin.linkedin.collection.setup_tab"), false);
});

test("cloud setup captures the session from the opened tab, lets the page see it, then closes the tab", async () => {
  const h = await setup();
  h.connection = { permission: { version: 1, mode: "cloud_preferred" }, cloud_available: true, session_available: false };
  await h.ask("DISCOVER", OPEN);
  const opened = h.created[0].id;
  await h.ask("PAIR", GRANT);
  await h.advance(1000);
  // What the request observer keeps once LinkedIn's own page has loaded in that tab.
  const context = { at: h.now, tab_id: opened, context: { accept_language: "en-US", li_lang: "en_US", li_track: { clientVersion: "fixture-v1" } } };
  h.local.set("tin.linkedin.collection.context.v3", context);
  h.local.set(`tin.linkedin.collection.context.${opened}`, context);
  h.local.set("tin.linkedin.collection.search", { id: "synthetic-query", at: h.now, tab_id: opened, client_version: "fixture-v1" });
  await h.ask("WAKE");
  assert.deepEqual([h.saved.length, h.closed], [0, []]);
  await h.advance(4000);
  assert.equal(h.saved.length, 1);
  assert.equal(h.created.length, 1, "no other LinkedIn tab was needed");
  const seen = await h.ask("DISCOVER");
  assert.equal(seen.payload.session_available, true);
  assert.equal(seen.payload.account.name, "Test Owner", "the page's last check still reads the account");
  assert.deepEqual(h.closed, []);
  await h.advance(15000);
  assert.deepEqual(h.closed, [opened]);
  assert.equal(h.outside().includes(SECRET), false);
});

test("a cloud session that isn't saved yet keeps the tab", async () => {
  const h = await setup();
  h.connection = { permission: { version: 1, mode: "cloud_preferred" }, cloud_available: true, session_available: false };
  await h.ask("DISCOVER", OPEN);
  await h.ask("PAIR", GRANT);
  await h.ask("WAKE");
  await h.advance(90000);
  assert.equal(h.saved.length, 0, "no LinkedIn request context reached this fixture");
  assert.equal(h.closed.includes(h.created[0].id), false);
});

test("a refused pairing keeps the tab for another try", async () => {
  const h = await setup();
  h.local.set("tin.linkedin.collection.v3", { base: "https://app.tin.computer", bearer: "synthetic-device", project_id: "project-one", status: "collecting", job: {},
    connection: { permission: { version: 1, mode: "local_only" } } });
  await h.ask("DISCOVER", OPEN);
  assert.equal((await h.ask("PAIR", GRANT)).error, "collection_active");
  await h.advance(30000);
  assert.deepEqual(h.closed, []);
});

for (const [name, change] of [
  ["looking at", async (h, tab) => { await h.activate(tab.id); }],
  ["looking at it and going back to Tin", async (h, tab) => { await h.activate(tab.id); await h.activate(1); }],
  ["taking it to another site", async (h, tab) => { tab.url = "https://example.com/"; }],
]) test(`setup leaves its tab open after the person has used it: ${name}`, async () => {
  const h = await setup();
  await h.ask("DISCOVER", OPEN);
  await change(h, h.tabs.find(tab => tab.id === h.created[0].id));
  await h.advance(310000);
  assert.deepEqual(h.closed, []);
});

test("FOCUS brings only the sender's own Tin tab forward, even while LinkedIn loads", async () => {
  const h = await setup();
  h.loadsAfter = 8000;
  void h.send("DISCOVER", OPEN);
  await h.advance(1000);
  assert.deepEqual(await h.send("FOCUS", { tab: 7, tab_id: 7 }), { ok: true });
  assert.deepEqual(h.focused, [{ tab: 1, active: true }, { window: 1, focused: true }]);
  assert.deepEqual(await h.send("FOCUS", {}, { origin: "https://example.com" }), { ok: false, error: "untrusted_origin" });
  assert.equal(h.focused.length, 2);
});
