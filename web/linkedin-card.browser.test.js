// Packaged dashboard with synthetic APIs. No live credentials or projects.
// LinkedIn is two cards in Integrations: the member's own account, read and sent from through Tin
// for Chrome, and posting (a LinkedIn sign-in). What is connected shares one card on top.
import assert from "node:assert/strict";
import test from "node:test";
import { chromium } from "playwright";
import { openApp, serveApp } from "./app-fixture.js";

const soon = () => new Date(Date.now() + 86400000).toISOString();
const posting = (connected = true, status = "connected") => ({
  key: "social.linkedin", name: "LinkedIn posting", badge: "in", description: "Post approved drafts.", unlocks: ["LinkedIn posts"],
  configured: true, connection_id: connected ? "posting-1" : null, status: connected ? status : "available",
  configuration: connected ? {accounts: [
    {name: "Avery Example", kind: "person", active: true},
    {name: "Example Co", kind: "organization", active: true},
  ]} : {},
  connected_at: "2026-10-14T09:00:00Z",
});
const reading = (connected = true) => ({
  key: "network.linkedin", name: "LinkedIn", badge: "in", description: "Read posts and who engaged.", unlocks: ["People who engaged"],
  configured: true, connection_id: connected ? "reading-1" : null, status: connected ? "connected" : "available",
  configuration: connected ? {actor: {name: "Avery Example"}, collection_permission: {version: 1, mode: "cloud_preferred"},
    session_state: "available", session_expires_at: soon(), session_verified_at: new Date(Date.now() - 3600000).toISOString()} : {},
  connected_at: "2026-10-14T09:00:00Z",
});
const github = {key: "infra.github", name: "GitHub", badge: "GH", description: "Repositories", unlocks: ["Reviewable pull requests"], configured: true, connection_id: null, status: "available"};

async function open(integrations, run) {
  const served = await serveApp({decisionCount: 0, integrations});
  const browser = await chromium.launch({headless: true});
  try {
    const {page, context, errors} = await openApp(browser, served.base, {url: "/integrations", theme: "dark"});
    await page.locator(".integration-list").waitFor();
    await run(page, served);
    assert.deepEqual(errors, []);
    await context.close();
  } finally {
    await browser.close();
    served.server.close();
  }
}

const account = page => page.locator('[data-linkedin-card="network.linkedin"]');
const posts = page => page.locator('[data-linkedin-card="social.linkedin"]');
const counts = page => page.locator("[data-integration-filter]").allInnerTexts();
const names = (page, within) => page.locator(`${within} .integration-name`).allInnerTexts();

test("nothing connected: two cards, each saying what it does and each with its own Connect", {timeout: 120000}, async () => {
  await open([posting(false), github, reading(false)], async page => {
    assert.deepEqual((await names(page, ".integration-list")).slice(0, 3), ["LinkedIn", "LinkedIn posting", "GitHub"]);
    assert.match(await account(page).innerText(), /your account · reading · sending\s*reads your posts and who engaged, sends requests\s*Connect/);
    assert.match(await posts(page).innerText(), /your profile or company page\s*publishes the posts you approve\s*Connect/);
    assert.deepEqual(await counts(page), ["All 4", "Connected 0", "Needs you 0", "Available 4"]);
    assert.equal(await page.locator(".integration-group, .integration-divider").count(), 0);
    assert.equal(await posts(page).getByRole("button", {name: "Connect", exact: true}).getAttribute("data-integration-connect"), "social.linkedin");
  });
});

test("what is connected is one card on top, a divider, then the rest", {timeout: 120000}, async () => {
  await open([github, posting(), reading(false)], async page => {
    assert.deepEqual(await counts(page), ["All 4", "Connected 1", "Needs you 0", "Available 3"]);
    assert.deepEqual(await names(page, ".integration-group"), ["LinkedIn posting"]);
    assert.equal(await page.locator(".integration-group + .integration-divider").count(), 1);
    assert.equal(await posts(page).locator(".integration-primary").innerText(), "Avery Example, Example Co");
    // Configure, then the status at the far right.
    assert.deepEqual(await posts(page).locator(".integration-card-row > *").evaluateAll(all => all.slice(-2).map(item => `${item.tagName} ${item.textContent}`)), ["BUTTON Configure", "SPAN Connected"]);
    await posts(page).getByRole("button", {name: "Configure", exact: true}).click();
    assert.match(await posts(page).locator(".linkedin-part").innerText(), /Posting\s*Avery Example, Example Co · approved posts only\s*LinkedIn sign-in · pages for everyone, your profile only for you\s*Manage/);
    await posts(page).getByRole("button", {name: "Manage"}).click();
    const manage = posts(page).locator(".linkedin-part-manage");
    assert.match(await manage.innerText(), /page Example Co/);
    assert.equal(await manage.getByRole("button", {name: "Add accounts"}).count(), 1);
    // The main lines are words in the sans, the line under them a literal in mono.
    const fonts = await posts(page).locator(".linkedin-part").evaluate(row => [getComputedStyle(row.querySelector(".linkedin-part-main")).fontFamily, getComputedStyle(row.querySelector(".linkedin-part-meta")).fontFamily]);
    assert.doesNotMatch(fonts[0], /Mono/i);
    assert.match(fonts[1], /Mono/i);
  });
});

test("each card disconnects only itself, asked first", {timeout: 120000}, async () => {
  await open([posting(), reading()], async (page, served) => {
    assert.match(await account(page).locator(".integration-health").innerText(), /^reading · checked /);
    await account(page).getByRole("button", {name: "Configure", exact: true}).click();
    assert.match(await account(page).locator(".linkedin-part").innerText(), /Reading\s*Your posts and who engaged · cloud with browser backup\s*Tin for Chrome · your own session · checked/);
    assert.match(await account(page).locator(".integration-control-footer").innerText(), /Each teammate connects their own LinkedIn\.\s*Disconnect\s*Done/);

    const asked = [];
    page.on("dialog", dialog => {asked.push(dialog.message()); dialog.accept();});
    await account(page).getByRole("button", {name: "Disconnect"}).click();
    await page.locator(".toast", {hasText: "LinkedIn disconnected."}).waitFor();
    assert.deepEqual(served.removed, ["network.linkedin"]);
    assert.match(asked[0], /^Disconnect your LinkedIn from Example Co\? Tin stops reading and sending, and deletes your saved LinkedIn session here\. Posting stays connected\.$/);
    assert.equal(await account(page).getByRole("button", {name: "Connect", exact: true}).count(), 1);

    await posts(page).getByRole("button", {name: "Configure", exact: true}).click();
    await posts(page).getByRole("button", {name: "Disconnect"}).click();
    await page.locator(".toast", {hasText: "LinkedIn posting disconnected."}).waitFor();
    assert.deepEqual(served.removed, ["network.linkedin", "social.linkedin"]);
    assert.match(asked[1], /^Disconnect LinkedIn posting from Example Co\? Tin stops posting as Avery Example, Example Co for everyone in this project\.$/);
  });
});

test("a teammate sees the pages they can post as, not another member's profile", {timeout: 120000}, async () => {
  const theirs = posting();
  theirs.configuration.accounts = [
    {name: "Avery Example", kind: "person", active: true, can_post: false},
    {name: "Example Co", kind: "organization", active: true, can_post: true},
  ];
  await open([theirs, reading()], async (page, served) => {
    await posts(page).getByRole("button", {name: "Configure", exact: true}).click();
    assert.match(await posts(page).locator(".linkedin-part").innerText(), /Posting\s*Example Co · approved posts only/);
    // Manage still lists the profile, as only its owner can post as it.
    await posts(page).getByRole("button", {name: "Manage"}).click();
    assert.match(await posts(page).locator(".linkedin-part-manage").innerText(), /profile Avery Example · only Avery posts as it\s*page Example Co/);
    // Disconnecting stops posting for everyone, so it names every account; declined, it removes nothing.
    const asked = [];
    page.on("dialog", dialog => {asked.push(dialog.message()); dialog.dismiss();});
    await posts(page).getByRole("button", {name: "Disconnect"}).click();
    assert.match(asked[0], /Tin stops posting as Avery Example, Example Co for everyone in this project\./);
    assert.deepEqual(served.removed, []);
  });
});

test("posting that needs you comes first, with Reconnect", {timeout: 120000}, async () => {
  await open([reading(), posting(true, "needs_attention")], async page => {
    assert.deepEqual(await names(page, ".integration-group"), ["LinkedIn posting", "LinkedIn"]);
    assert.deepEqual(await counts(page), ["All 3", "Connected 1", "Needs you 1", "Available 1"]);
    assert.equal(await posts(page).locator(".integration-health").innerText(), "reconnect required");
    assert.equal(await posts(page).locator(".integration-card-row").getByRole("button", {name: "Reconnect"}).getAttribute("data-integration-connect"), "social.linkedin");
    await posts(page).getByRole("button", {name: "Configure", exact: true}).click();
    assert.match(await posts(page).locator(".linkedin-part").innerText(), /LinkedIn needs reconnecting\. No connected account can post\./);
  });
});
