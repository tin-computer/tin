// Packaged dashboard with synthetic APIs. No live credentials or projects.
// Leads and Campaigns (Paper "Leads + Campaigns · round 2", boards 1 to 7): a row's detail icons
// and its "Remove from campaign", closing with a reason, a lead's pane in its order, a
// campaign's row menu, sorted people and replies, and the sequence previewed for the next lead.
import assert from "node:assert/strict";
import test from "node:test";
import { chromium } from "playwright";
import { fitDetail, intentScore, openApp, serveApp, syntheticPeople, visitorPerson } from "./app-fixture.js";

const C1 = "11111111-1111-1111-1111-111111111111";
const C2 = "22222222-2222-2222-2222-222222222222";
const C3 = "33333333-3333-3333-3333-333333333333";
const C4 = "44444444-4444-4444-4444-444444444444";

const lead = (id, name, more = {}) => ({
  id, name, title: "Founder", company: "Paywise", location: "", company_size: "", industry: "", profile_url: `https://www.linkedin.com/in/${id}`,
  has_email: false, status: "open", close_reason: null, status_note: "", fit: 87, fit_reason: "Runs the function that buys.", fit_by_member: false,
  intent: 0, intent_reason: "", stage: "prospect", added_at: "2026-10-15T09:00:00Z", source: "Post engagers", engaged_at: null, engaged: "",
  visits: 0, last_visit: null, degree: null, via: "", degree_of: null, connected_to: [], campaign_id: null, campaign: null, campaign_tag: false, sender: null,
  ...more,
});

const campaigns = () => [
  {id: C1, name: "Mutual Intros", sender: "Jake", status: "active", tag: null},
  {id: C3, name: "Tagged founders", sender: "Jake", status: "active", tag: "founders"},
];

const json = (route, body, status = 200) => route.fulfill({status, contentType: "application/json", body: JSON.stringify(body)});

async function open(view) {
  const {server, base} = await serveApp({engagers: true, people: [...syntheticPeople(), visitorPerson()]});
  const browser = await chromium.launch({headless: true});
  const {page, context, errors} = await openApp(browser, base, {url: "/system"});
  await page.locator(".system-header h1").waitFor();
  return {
    page, errors,
    go: () => page.locator(`.nav-item[data-view="${view}"]`).click(),
    done: async () => {
      await context.close();
      await browser.close();
      server.close();
    },
  };
}

test("Leads: detail icons, removing from a campaign, closing with a reason, and the lead's pane", {timeout: 120000}, async () => {
  const app = await open("leads");
  const {page} = app;
  const writes = [];
  const rows = [
    lead("p-maya", "Maya Lindqvist", {campaign_id: C1, campaign: "Mutual Intros", sender: "Jake", visits: 3, last_visit: "2026-12-14T10:00:00Z", has_email: true, degree: 2, via: "2nd · via Mark Metzgar and 11 others", degree_of: "Jake", status_note: ""}),
    lead("p-ana", "Ana Souza", {profile_url: "", visits: 1, last_visit: "2026-10-15T13:20:00Z"}),
    lead("p-sofia", "Sofia Marchetti", {campaign_id: C3, campaign: "Tagged founders", campaign_tag: true, sender: "Jake"}),
  ];
  const card = {
    id: "p-ana", status: "open", close_reason: null, status_note: "", status_by: null, status_at: null, source: "Website visitors",
    visit_sources: [{at: "2026-10-15T13:20:00Z", source: "Google search"}],
    engagement: {visits: 1, active_seconds: 192, open_seconds: 700, buying_pages: ["/pricing"], pages_read_to_end: 2, pages_read: 3},
    degrees: [{member: "Jake", degree: 2, via: "2nd · via Mark Metzgar", mutuals: []}],
    campaigns: campaigns(),
    campaign: {
      id: C1, name: "Mutual Intros", sender: "Jake", in_it: true, ended: null, why: "", state: "sent", tag: false, thread_url: null,
      steps: [
        {key: "queued", label: "Queued", at: "2026-12-08T09:00:00Z", done: true, planned: false},
        {key: "sent", label: "Sent", at: "2026-12-09T09:00:00Z", done: true, planned: false},
        {key: "followed_up", label: "Followed up", at: "2026-12-17T09:00:00Z", done: false, planned: true},
        {key: "replied", label: "Replied", at: null, done: false, planned: false},
      ],
      messages: [{by: "Jake", at: "2026-12-17T09:00:00Z", body: "Thanks for connecting, Ana.", ours: true, planned: true, what: "planned"}],
    },
  };
  await page.route(url => /\/api\/projects\/[^/]+\/leads(\/|$)/.test(url.pathname), async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (request.method() === "PATCH") {
      const body = request.postDataJSON();
      writes.push(body);
      return json(route, {results: Object.fromEntries(body.people.map(id => [id, body.campaign ? "no campaign" : body.status === "closed" ? "closed" : "open"]))});
    }
    if (url.pathname.endsWith("/leads")) return json(route, {leads: rows, total: rows.length, everyone: rows.length, limit: 50, offset: 0, next: null, campaigns: campaigns(), sources: ["Post engagers"]});
    return json(route, card);
  });
  // Ana has shown none: the panel leaves an intent of 0 out, as it does an unset one.
  await page.route(url => /\/people\/p-ana$/.test(url.pathname), async route => {
    const response = await route.fetch();
    const body = await response.json();
    body.fields = {...body.fields, intent_score: intentScore(0, "", "2026-10-16T14:00:00Z")};
    return route.fulfill({response, json: body});
  });
  try {
    await page.setViewportSize({width: 1280, height: 900});
    await app.go();
    await page.locator(".leads-table tbody tr").first().waitFor();
    // The toolbar: + Filter first, then the filters it set, Group by, Columns, and search last.
    const bar = await page.locator(".leads-bar").evaluate(node => [...node.querySelectorAll(".leads-add-filter, .leads-chip, [data-menu=group], [data-menu=columns], #leads-search")].map(item => item.matches("#leads-search") ? "search" : item.innerText.replace(/\s+/g, " ").trim()));
    assert.deepEqual(bar.map(text => text.replace(" ✕", "✕")), ["+ Filter", "Status: open✕", "Group by: none", "Columns", "search"]);
    // Compact rows with 13px text, and an icon beside each column's name.
    const row = await page.locator(".leads-table tbody tr").first().locator("td").nth(1).evaluate(node => [Math.round(node.getBoundingClientRect().height), getComputedStyle(node).fontSize]);
    assert.deepEqual(row, [32, "13px"]);
    // Company and title share one column, the company first and the title in grey.
    assert.equal(await page.locator(".leads-table th.is-title").count(), 0);
    assert.match(await page.locator(".leads-table th.is-company").textContent(), /^Company, title/);
    const ana = await page.locator('tr[data-person="p-ana"] td.is-company').evaluate(node => [node.textContent, getComputedStyle(node.querySelector(".lead-company-part") || node).color, getComputedStyle(node.querySelector(".lead-title-part") || node).color]);
    assert.ok(ana[0].includes(", "), ana[0]);
    assert.notEqual(ana[1], ana[2], "the title is greyer than the company");
    // Fit is a bar filled by the score, with the number beside it.
    const fits = await page.locator(".leads-table td.is-fit .lead-fit").evaluateAll(nodes => nodes.map(node => [node.textContent.trim(), node.querySelector(".lead-fit-bar i")?.style.width]));
    assert.ok(fits.length > 0 && fits.every(([number, width]) => width === `${Math.round(Number(number))}%`), JSON.stringify(fits));
    for (const key of ["lead", "company", "fit", "added"]) assert.equal(await page.locator(`.leads-table th.is-${key} .leads-head-icon`).count(), 1, key);
    const maya = page.locator('tr[data-person="p-maya"]');
    const titles = await maya.locator(".lead-icon").evaluateAll(nodes => nodes.map(node => node.getAttribute("title")));
    assert.equal(titles.length, 2);
    assert.match(titles[0], /^3 website visits · last Dec 14/);
    assert.equal(titles[1], "Has a verified email");
    assert.equal(await page.locator('tr[data-person="p-ana"] .lead-icon').count(), 1);
    // No "remove from campaign" button on any row, hovered or not: a lead leaves a campaign
    // through the Campaign column's "No campaign".
    await maya.hover();
    assert.equal(await page.locator(".leads-table [data-row-remove], .leads-table .lead-remove").count(), 0);
    const reread = page.waitForResponse(response => response.request().method() === "GET" && response.url().includes("/leads?"));
    await maya.locator("[data-row-campaign]").selectOption("none");
    await reread;
    assert.deepEqual(writes.pop(), {people: ["p-maya"], campaign: "none"});
    assert.equal(await page.locator("#person-panel").count(), 0);

    await page.locator('[data-menu="columns"]').click();
    const columns = await page.locator(".leads-menu.is-columns .leads-check span").allTextContents();
    assert.ok(["Degree", "Company size", "Industry"].every(name => columns.includes(name)), columns.join(", "));
    assert.ok(!columns.includes("Connection"));
    await page.locator('[data-column="company_size"]').check();
    await page.locator('.leads-table th.is-company_size [data-sort="company_size"]').waitFor();
    await page.locator("h1").click();

    // Closing several asks why, once, and sends the line as the status note.
    await page.locator('[data-pick-lead="p-maya"]').check();
    assert.ok((await page.locator("[data-bulk-status] option").allTextContents()).includes("Closed: excluded company"));
    await page.locator("[data-bulk-status]").selectOption("closed:excluded_company");
    await page.locator(".leads-bulk [data-close-note]").fill("  A competitor of ours ");
    await page.locator(".leads-bulk [data-close-form] button[type=submit]").click();
    await page.waitForFunction(() => !document.querySelector(".leads-bulk"));
    assert.deepEqual(writes.pop(), {people: ["p-maya"], status: "closed", close_reason: "excluded_company", note: "A competitor of ours"});

    // Opening a lead narrows the list, and the toolbar stays on one row: nothing below it moves.
    const before = await page.locator(".leads-bar").boundingBox();
    const tableBefore = await page.locator(".leads-table").boundingBox();
    await page.locator('tr[data-person="p-ana"] .lead-clip').first().click();
    await page.locator("#person-panel .lead-campaign-pill").waitFor();
    const after = await page.locator(".leads-bar").boundingBox();
    assert.ok(after.width < before.width - 100, "the list is narrower beside the panel");
    // The row with the panel open is grey, never a colour.
    assert.equal(await page.locator('tr[data-person="p-ana"]').evaluate(node => node.classList.contains("is-selected")), true);
    assert.match(await page.locator('tr[data-person="p-ana"] td.is-company').evaluate(node => getComputedStyle(node).backgroundColor), /^rgba\(\d+, \d+, \d+, 0\.06\)$/);
    assert.equal(after.height, before.height);
    assert.equal((await page.locator(".leads-table").boundingBox()).y, tableBefore.y);
    const tops = await page.locator(".leads-bar").evaluate(node => [...new Set([...node.querySelectorAll(".leads-add-filter, .leads-chip, [data-menu=group], [data-menu=columns], .leads-search")].map(item => Math.round(item.getBoundingClientRect().top + item.getBoundingClientRect().height / 2)))]);
    assert.equal(tops.length, 1, `one row of controls, not ${tops.join(", ")}`);
    const searchBox = await page.locator(".leads-search").boundingBox();
    assert.ok(searchBox.x + searchBox.width <= after.x + after.width + 1, "search stays inside the list");

    // The pane is Paper frame 5: a header card with the status circle, the name and its degree,
    // the role, fit and the campaign pill; then Notes and one Timeline with the visit in it.
    // No Fit, Campaign, Messages, Engagement, Visits or Fields sections, and no lead line.
    await page.locator("#person-panel .lead-tl-item.is-visit").waitFor();
    assert.equal(await page.locator("#person-panel.is-lead").count(), 1);
    assert.equal(await page.locator("#person-panel > header [data-lead-status]").count(), 1);
    const nameRow = await page.locator("#person-panel .person-panel-name").evaluate(node => [...node.querySelectorAll(".lead-name-status, h2, .lead-in-link, .lead-degree")].map(item => [item.className.split(" ")[0] || item.tagName, Math.round(item.getBoundingClientRect().left)]));
    assert.deepEqual(nameRow.map(([name]) => name), ["lead-name-status", "H2", "lead-degree"]);
    assert.ok(nameRow.every(([, left], index) => index === 0 || left > nameRow[index - 1][1]), JSON.stringify(nameRow));
    assert.equal(await page.locator("#person-panel").getByRole("link", {name: "Open on LinkedIn"}).count(), 0);
    assert.equal(await page.locator("#person-panel .lead-meta").count(), 0);
    assert.doesNotMatch(await page.locator("#person-panel > header").textContent(), /Source:/);
    assert.equal(await page.locator("#person-panel > header .lead-degree").textContent(), "2nd");
    assert.equal(await page.locator("#person-panel > header .lead-head-fit [data-pick=fit]").count(), 1);
    assert.equal(await page.locator("#person-panel .person-panel-body .person-section").count(), 0);
    assert.deepEqual(await page.locator("#person-panel .person-panel-body .lead-label").allTextContents(), ["Notes", "Timeline"]);
    assert.equal(await page.locator("#person-panel > footer").count(), 0);
    assert.equal(await page.locator("#person-panel .person-panel-body [data-person-forget]").count(), 1);
    // The visit sits in the timeline: its source, the pages with the buying page standing out,
    // and the recording. The day they were added closes it.
    const visit = page.locator("#person-panel .lead-tl-item.is-visit");
    assert.match(await visit.locator(".lead-tl-title").textContent(), /^Visited the site · Google search$/);
    assert.deepEqual(await visit.locator(".lead-tl-pages li.is-buying a").allTextContents(), ["/pricing"]);
    assert.equal(await visit.getByRole("link", {name: "Watch the recording"}).count(), 1);
    assert.equal(await page.locator("#person-panel .lead-tl-item").last().evaluate(node => node.classList.contains("is-added")), true);
    // The campaign's planned message leads the timeline, grey and hollow, above what happened.
    const first = page.locator("#person-panel .lead-tl-item").first();
    assert.equal(await first.evaluate(node => node.classList.contains("is-planned")), true);
    assert.equal(await first.locator(".lead-tl-title").textContent(), "Planned · Message after accept");
    assert.equal(await first.locator("code").textContent(), "Dec 17");
    assert.equal(await first.locator(".lead-tl-title").evaluate(node => getComputedStyle(node).fontWeight), "400");
    assert.equal(await page.locator("#person-panel .lead-tl-item").nth(1).evaluate(node => node.classList.contains("is-visit")), true);
    // No email in the header, no intent of 0, and no customer or tag chips for Ana.
    assert.doesNotMatch(await page.locator("#person-panel > header").textContent(), /ana@fieldnotes\.dev/);
    assert.equal(await page.locator("#person-panel .lead-fit-intent").count(), 0);
    assert.equal(await page.locator("#person-panel .lead-chip").count(), 0);
    assert.match(await page.locator("#person-panel .lead-tl-item.is-added").textContent(), /Added from website visitors/);
    // The campaign pill names their campaign; its select takes them out.
    assert.match(await page.locator("#person-panel .lead-campaign-pill").textContent(), /Mutual Intros/);
    const leaving = page.waitForResponse(response => response.request().method() === "PATCH" && response.url().endsWith("/leads"));
    await page.locator("#person-panel [data-lead-campaign]").selectOption("none");
    await leaving;
    assert.deepEqual(writes.pop(), {people: ["p-ana"], campaign: "none"});

    await page.locator("#person-panel [data-lead-status]").selectOption("closed:lost");
    await page.locator("#person-panel > header [data-close-note]").fill("Went with someone else");
    const closed = page.waitForResponse(response => response.request().method() === "PATCH" && response.url().endsWith("/leads"));
    await page.locator("#person-panel > header [data-close-form] button[type=submit]").click();
    await closed;
    await page.waitForFunction(() => !document.querySelector("#person-panel [data-close-form]"));
    assert.deepEqual(writes.pop(), {people: ["p-ana"], status: "closed", close_reason: "lost", note: "Went with someone else"});
    assert.deepEqual(app.errors, []);
  } finally {
    await app.done();
  }
});

test("Campaigns: a row's menu, sorted people and replies, real degrees and the sequence's preview", {timeout: 120000}, async () => {
  const app = await open("campaigns");
  const {page} = app;
  const writes = [];
  const row = (id, name, status, tag = null, sequence = {request: true, note: false, messages: 0}) => ({id, name, status, sender: "Jake", sender_id: "member", tag, sequence, daily_cap: 10, created_at: "2026-12-01T09:00:00Z", people: 3, sent: 2, accepted: 2, acceptance: {rate: 0.5, count: 1, of: 2}, replied: 1, reply: {rate: 0.5, count: 1, of: 2}});
  const running = {status: "active", scheduled: true, next_run_at: "2026-12-19T14:00:00Z"};
  let list = [{...row(C1, "Mutual Intros", "active", null, {request: true, note: true, messages: 2}), daily_run: running}, {...row(C2, "Carlyle outreach", "finished", null, {request: false, note: false, messages: 1}), daily_run: null}, {...row(C3, "Tagged founders", "active", "founders"), acceptance: null, daily_run: running, sending_off: true}, {daily_run: null, ...row(C4, "Ege's 2nd degree", "paused"), people: 0, sent: 0, accepted: null, acceptance: null, replied: 0, reply: null}];
  const person = (id, name, more = {}) => ({id, name, company: "Paywise", title: "Founder", profile_url: `https://www.linkedin.com/in/${id}`, degree: null, via: "", degree_of: null, fit: 74, state: "queued", state_at: "2026-12-10T09:00:00Z", in_it: true, status: "open", close_reason: null, reply: null, replied_at: null, thread_url: null, ...more});
  const people = [
    person("p-sofia", "Sofia Marchetti", {degree: 2, via: "2nd · via Mark Metzgar and 2 others", state: "sent", state_at: "2026-12-12T09:00:00Z"}),
    person("p-daniel", "Daniel Okafor", {degree: 1, via: "1st", fit: 88, state: "replied", state_at: "2026-12-14T09:00:00Z", reply: "Happy to talk.", replied_at: "2026-12-14T09:00:00Z"}),
    person("p-maya", "Maya Lindqvist", {degree: 3, via: "3rd", degree_of: "Mira", state: "replied", state_at: "2026-12-11T09:00:00Z", reply: "Not now.", replied_at: "2026-12-11T09:00:00Z"}),
  ];
  const steps = [{position: 1, kind: "connection_request", delay_days: null, only_if_no_reply: false, body: "Hi {first_name}"}];
  const detail = id => ({description: "", ...list.find(item => item.id === id), steps, personalize: false, daily_run: id === C1 ? {status: "active", scheduled: true, next_run_at: "2026-12-19T14:00:00Z"} : null, pace: id === C1 ? {waiting: 25, daily: 10, from: "2026-12-19T14:00:00Z", ends: "2026-12-21T14:00:00Z"} : null, variables: ["first_name", "company", "title", "mutual_name"], leads: people, replies: people.filter(item => item.replied_at)});
  await page.route(url => /\/api\/projects\/[^/]+\/campaigns(\/|$)/.test(url.pathname), async route => {
    const request = route.request();
    const url = new URL(request.url());
    const id = url.pathname.split("/campaigns/")[1]?.split("/")[0];
    if (url.pathname.endsWith("/sequence/preview")) {
      const body = request.postDataJSON();
      writes.push({preview: body.person || null});
      return json(route, {steps: body.steps.map(step => ({...step, body: "Hi Sofia", missing: []})), person: {id: "p-sofia", name: "Sofia Marchetti"}, people: [...people.map(item => ({id: item.id, name: item.name})), {id: "p-long", name: "Randy Tseng, CAIC, Founder and Chief Executive Officer of a Very Long Company Name Holdings"}]});
    }
    if (request.method() === "PATCH") {
      const body = request.postDataJSON();
      writes.push({id, ...body});
      list = list.map(item => item.id === id ? {...item, ...body} : item);
      return json(route, detail(id));
    }
    if (request.method() === "DELETE") {
      writes.push({id, deleted: true});
      list = list.filter(item => item.id !== id);
      return json(route, null);
    }
    if (id) return json(route, detail(id));
    return json(route, {campaigns: list, senders: [{id: "member", name: "Jake", you: true}]});
  });
  try {
    await app.go();
    await page.locator(".campaigns-table tbody tr").first().waitFor();
    const dots = await page.locator(".campaigns-table .campaign-dot").evaluateAll(nodes => nodes.map(node => [node.className, node.getAttribute("title")]));
    assert.deepEqual(dots, [["campaign-dot is-active", "Active"], ["campaign-dot is-finished", "Finished"], ["campaign-dot is-active", "Active"], ["campaign-dot is-paused", "Paused"]]);
    // A campaign made before it has people reads "No people yet", not "0 of 0".
    assert.equal(await page.locator(`tr[data-campaign="${C4}"] td.is-sent`).textContent(), "No people yet");
    // How many accepted in all, and the rate with the counts it was worked out from.
    const cells = async (id) => (await page.locator(`tr[data-campaign="${id}"]`).locator("td.is-sent, td.is-accepted, td.is-rate, td.is-replied").allTextContents()).map(text => text.trim());
    assert.deepEqual(await cells(C1), ["2 of 3", "2", "50% (1 of 2)", "1 of 2"]);
    assert.deepEqual(await cells(C3), ["2 of 3", "2", "too early", "1 of 2"]);
    assert.deepEqual((await cells(C4)).slice(1), ["–", "–", "–"]);
    // Every heading fits its column: fixed widths once left none for Sent.
    const cut = await page.locator(".campaigns-table th:not(.is-more)").evaluateAll(cells => cells.filter(cell => cell.scrollWidth > cell.clientWidth).map(cell => cell.textContent.trim()));
    assert.deepEqual(cut, []);
    assert.ok((await page.locator(".campaigns-table th.is-sent").boundingBox()).width > 90);
    // The sequence as icons: the first step, then "+2" for the messages after it.
    const sequences = await page.locator(".campaigns-table td.is-sequence").evaluateAll(cells => cells.map(cell => [cell.querySelector("[role=img]")?.getAttribute("aria-label") || "", cell.textContent.trim()]));
    assert.deepEqual(sequences, [["Connect with a note, then 2 messages", "+2"], ["A message", ""], ["Connect, no note", ""], ["Connect, no note", ""]]);
    // Requests a day: the sender's cap, for a sequence that sends requests.
    // An active campaign whose sender's sending is off says nothing goes out, and why on hover;
    // a paused one with no daily run keeps the cap.
    assert.deepEqual(await page.locator(".campaigns-table td.is-daily").allTextContents(), ["10", "", "Nothing goes out", "10"]);
    assert.match(await page.locator(`tr[data-campaign="${C3}"] td.is-daily span`).getAttribute("title"), /^Nothing goes out: Jake’s LinkedIn sending is off\. Jake turns it on in Integrations/);

    // A campaign that takes a tag has the same menu; a finished one resumes.
    await page.locator(`[data-menu="campaign:${C3}"]`).click();
    assert.deepEqual((await page.locator(".campaigns-table .leads-menu-item").allTextContents()).map(text => text.trim()), ["Rename", "Pause", "Delete"]);
    await page.locator(`[data-menu="campaign:${C2}"]`).click();
    assert.deepEqual((await page.locator(".campaigns-table .leads-menu-item").allTextContents()).map(text => text.trim()), ["Rename", "Resume", "Delete"]);
    const menu = await page.locator(".campaigns-table .leads-menu").boundingBox();
    assert.ok(menu.height > 60 && menu.width > 100, "the row's menu is not clipped by its cell");
    await page.locator(".campaigns-table .leads-menu-item", {hasText: "Resume"}).click();
    await page.locator(`tr[data-campaign="${C2}"] .campaign-dot.is-active`).waitFor();
    assert.deepEqual(writes.pop(), {id: C2, status: "active"});
    assert.equal(new URL(page.url()).pathname, "/campaigns");

    await page.locator(`[data-menu="campaign:${C2}"]`).click();
    await page.locator(".campaigns-table .leads-menu-item", {hasText: "Rename"}).click();
    await page.locator("[data-rename-form] input").fill("Carlyle CFOs");
    await page.locator("[data-rename-form] button[type=submit]").click();
    await page.locator(`tr[data-campaign="${C2}"] .lead-clip`, {hasText: "Carlyle CFOs"}).waitFor();
    assert.deepEqual(writes.pop(), {id: C2, name: "Carlyle CFOs"});

    // Delete asks first.
    await page.locator(`[data-menu="campaign:${C2}"]`).click();
    await page.locator(".campaigns-table .leads-menu-item", {hasText: "Delete"}).click();
    assert.match(await page.locator(".campaign-confirm").textContent(), /Delete Carlyle CFOs\?/);
    assert.equal(writes.length, 0);
    await page.locator("[data-delete-confirm]").click();
    await page.waitForFunction(id => !document.querySelector(`tr[data-campaign="${id}"]`), C2);
    assert.deepEqual(writes.pop(), {id: C2, deleted: true});

    // One campaign: its people sort by a column, with each one's degree with the sender.
    await page.locator(`tr[data-campaign="${C1}"] .lead-clip`).click();
    await page.locator(".campaign-people tbody tr").first().waitFor();
    const names = () => page.locator(".campaign-people tbody .is-lead .lead-clip").allTextContents();
    assert.deepEqual(await page.locator(".campaign-people thead button").allTextContents(), ["#", "Lead", "Company, title", "Fit", "Status"]);
    // The same fit bar as Leads.
    assert.deepEqual(await page.locator(".campaign-people td.is-fit .lead-fit-bar i").evaluateAll(nodes => nodes.map(node => node.style.width)), ["74%", "88%", "74%"]);
    assert.equal(await page.locator(".campaign-people th.is-lead .leads-head-icon").count(), 1);
    assert.equal(await page.locator(".campaign-people th.is-order .leads-head-icon").count(), 0);
    // Company and title in one cell, and the Lead column no longer covers it.
    const sofia = page.locator('.campaign-people tr[data-person="p-sofia"]');
    assert.equal(await sofia.locator("td.is-company").textContent(), "Paywise, Founder");
    const [leadBox, companyBox] = await Promise.all([sofia.locator("td.is-lead").boundingBox(), sofia.locator("td.is-company").boundingBox()]);
    assert.ok(leadBox.x + leadBox.width <= companyBox.x + 1, "the Lead column ends where Company, title starts");
    const [tabsBox, orderBox] = await Promise.all([page.locator(".campaign-tabs").boundingBox(), sofia.locator("td.is-order").boundingBox()]);
    assert.ok(Math.abs(orderBox.x - tabsBox.x) <= 1, "the table starts where the tabs start");
    assert.ok(orderBox.x + orderBox.width <= leadBox.x + 1, "the Lead column starts after the order number");
    assert.deepEqual(await names(), ["Sofia Marchetti", "Daniel Okafor", "Maya Lindqvist"]);
    await page.locator('.campaign-people [data-sort="lead"]').click();
    assert.deepEqual(await names(), ["Daniel Okafor", "Maya Lindqvist", "Sofia Marchetti"]);
    await page.locator('.campaign-people [data-sort="state"]').click();
    assert.deepEqual(await names(), ["Daniel Okafor", "Maya Lindqvist", "Sofia Marchetti"]);
    // The day a lead reached their status is on its hover now that Date is gone.
    assert.equal(await page.locator('.campaign-people tr[data-person="p-sofia"] .campaign-state').getAttribute("title"), "Sent · Dec 12");
    const badges = await page.locator(".campaign-people .lead-degree").evaluateAll(nodes => nodes.map(node => [node.textContent, node.getAttribute("title")]));
    assert.deepEqual(badges, [["1st", "Jake: 1st"], ["3rd", "Mira: 3rd"], ["2nd", "Jake: 2nd · via Mark Metzgar and 2 others"]]);
    // A campaign's rows have no "remove from campaign" button; the Leads list keeps its own.
    assert.equal(await page.locator(".campaign-people [data-remove], .campaign-people .is-remove").count(), 0);
    await page.locator(".campaign-title [data-menu]").click();
    assert.deepEqual((await page.locator(".campaign-title .leads-menu-item").allTextContents()).map(text => text.trim()), ["Rename", "Pause", "Delete"]);
    await page.locator("h1").click();

    // No grey box: the line beside the name carries the pace and the day the last request goes.
    assert.equal(await page.locator(".campaign-notice").count(), 0);
    assert.match(await page.locator(".campaign-numbers").textContent(), /2 of 3 sent.*2 accepted.*acceptance rate 50% \(1 of 2\).*1 of 2 replied.*10 a day from Dec 19 · ends Dec 21/);

    // The description box holds only the words, and saves them when the box is left.
    const box = page.locator("[data-description]");
    assert.equal(await box.inputValue(), "");
    await box.fill("Founders in Jake's 2nd degree, best fit first.");
    const described = page.waitForResponse(response => response.request().method() === "PATCH");
    await page.locator("h1").click();
    await described;
    assert.deepEqual(writes.pop(), {id: C1, description: "Founders in Jake's 2nd degree, best fit first."});
    await page.waitForFunction(() => document.querySelector("[data-description]")?.value.startsWith("Founders"));
    // A long description shows whole: the box grows with wrapped lines, with no scrollbar.
    const long = Array.from({length: 6}, (_, index) => `Line ${index + 1}: founders and CEOs in Jake's 2nd degree who fit the ICP, best fit first, ten requests a day without a note.`).join(" ");
    await box.fill(long);
    const sizes = await box.evaluate(node => ({scroll: node.scrollHeight, client: node.clientHeight}));
    assert.ok(sizes.scroll <= sizes.client + 1 && sizes.client > 80, `the box fits its text (${JSON.stringify(sizes)})`);
    const longSaved = page.waitForResponse(response => response.request().method() === "PATCH");
    // Saving draws the page again. Wait for the new box before measuring it: the answer comes
    // back before the render, and a box read across it is the old one, off the page (0 by 0).
    await box.evaluate(node => { node.dataset.before = "1"; });
    await page.locator("h1").click();
    await longSaved;
    writes.pop();
    await page.waitForFunction(() => { const node = document.querySelector("[data-description]"); return node && !node.dataset.before; });
    const after = await page.evaluate(() => { const node = document.querySelector("[data-description]"); return {scroll: node.scrollHeight, client: node.clientHeight}; });
    assert.ok(after.scroll <= after.client + 1 && after.client > 80, `the box fits its text after a render (${JSON.stringify(after)})`);

    await page.locator('[data-tab="replies"]').click();
    await page.locator(".campaign-replies tbody tr").first().waitFor();
    assert.deepEqual(await page.locator(".campaign-replies thead button").allTextContents(), ["Lead", "Reply", "Date", "Status"]);
    await page.locator('.campaign-replies [data-sort="date"]').click();
    assert.deepEqual(await page.locator(".campaign-replies tbody .is-lead .lead-clip").allTextContents(), ["Daniel Okafor", "Maya Lindqvist"]);

    // The sequence opens filled for the next lead due; Nobody, once chosen, stays.
    await page.locator('[data-tab="sequence"]').click();
    await page.locator(".campaign-preview").waitFor();
    assert.equal(await page.locator("[data-preview-as]").inputValue(), "p-sofia");
    // Preview as sits in the foot, left of Save; the steps start right under the tabs.
    assert.equal(await page.locator(".campaign-sequence-foot [data-preview-as]").count(), 1);
    const [preview, saveButton] = await Promise.all([page.locator(".campaign-preview-as").boundingBox(), page.locator("[data-save]").boundingBox()]);
    assert.ok(preview.x + preview.width <= saveButton.x && Math.abs(preview.y + preview.height / 2 - (saveButton.y + saveButton.height / 2)) < 4, "Preview as is beside Save");
    // A long name in the list doesn't widen the select and push Save to a row of its own.
    const adapt = await page.locator(".campaign-adapt").boundingBox();
    assert.ok(Math.abs(adapt.y + adapt.height / 2 - (saveButton.y + saveButton.height / 2)) < 4, "the foot is one row");
    assert.ok(preview.width < 320, `Preview as keeps its width (${preview.width}px)`);
    const [tabs, firstStep] = await Promise.all([page.locator(".campaign-tabs").boundingBox(), page.locator(".campaign-step").first().boundingBox()]);
    assert.ok(firstStep.y - (tabs.y + tabs.height) < 40, "the first step starts right under the tabs");
    assert.match(await page.locator(".campaign-preview").textContent(), /Hi Sofia/);
    assert.deepEqual(writes.filter(write => "preview" in write), [{preview: null}]);
    await page.locator("[data-preview-as]").selectOption("");
    await page.waitForFunction(() => !document.querySelector(".campaign-preview"));
    assert.equal(await page.locator("[data-preview-as]").inputValue(), "");
    // The viewer whose account has no first name reads "You": the reason says "your", not "You’s".
    list = list.map(item => ({...item, sender: "You"}));
    await app.go();
    await page.locator(`tr[data-campaign="${C3}"] td.is-daily span`).waitFor();
    assert.match(await page.locator(`tr[data-campaign="${C3}"] td.is-daily span`).getAttribute("title"), /^Nothing goes out: your LinkedIn sending is off\. Turn it on in Integrations/);
    assert.deepEqual(app.errors, []);
  } finally {
    await app.done();
  }
});

test("Leads: every column a member turns on has room, ICP reads short, and grouping by ICP", {timeout: 120000}, async () => {
  const app = await open("leads");
  const {page} = app;
  const groups = [];
  const rows = [
    lead("p-maya", "Maya Lindqvist", {icp: "ICP 1: founders who need growth done", degree: 2, via: "2nd · via Mark Metzgar and 11 others", degree_of: "Jake", intent: 39, intent_reason: "Replied with interest on Dec 14", stage: "lead"}),
    lead("p-ana", "Ana Souza", {icp: "none"}),
    lead("p-sofia", "Sofia Marchetti", {icp: ""}),
  ];
  await page.route(url => /\/api\/projects\/[^/]+\/leads(\/|$)/.test(url.pathname), async route => {
    const url = new URL(route.request().url());
    groups.push(url.searchParams.get("group"));
    return json(route, {leads: rows, total: rows.length, everyone: rows.length, limit: 50, offset: 0, next: null, campaigns: campaigns(), sources: ["Post engagers"]});
  });
  try {
    await page.setViewportSize({width: 1280, height: 900});
    await app.go();
    await page.locator(".leads-table tbody tr").first().waitFor();
    // ICP is on by default: "ICP 1" with the whole profile on hover, None for outside every ICP.
    const icp = page.locator('tr[data-person="p-maya"] td.is-icp span');
    assert.equal(await icp.textContent(), "ICP 1");
    assert.equal(await icp.getAttribute("title"), "ICP 1: founders who need growth done");
    assert.equal(await page.locator('tr[data-person="p-ana"] td.is-icp').textContent(), "None");
    // So is Intent: its number and bar, with why on hover, and nothing for nobody's.
    const intent = page.locator('tr[data-person="p-maya"] td.is-intent .lead-intent');
    assert.equal(await intent.textContent(), "39");
    assert.equal(await intent.getAttribute("title"), "Replied with interest on Dec 14");
    assert.equal(await page.locator('tr[data-person="p-ana"] td.is-intent').textContent(), "");
    // Leads and prospects are a filter, and only an open one is either.
    await page.locator('[data-menu="filters"]').click();
    const leadsOnly = page.waitForRequest(request => request.url().includes("stage=lead"));
    await page.locator('[data-filter="stage"][data-value="lead"]').click();
    assert.match((await leadsOnly).url(), /status=open/);
    await page.locator('[data-menu="filters"]').click();
    const closedOnly = page.waitForRequest(request => request.url().includes("status=closed"));
    await page.locator('[data-filter="status"][data-value="closed"]').click();
    assert.doesNotMatch((await closedOnly).url(), /stage=/);
    await page.locator('[data-menu="filters"]').click();
    const strong = page.waitForRequest(request => request.url().includes("fit_min=80"));
    await page.locator('[data-filter="fit_min"]', {hasText: "Strong fit (80 and up)"}).click();
    await strong;
    // The green button ends the toolbar's one row. On, it is the filter: no chip repeats it, and
    // it keeps its place and width.
    const button = page.locator(".leads-bar .leads-strong");
    assert.equal((await button.innerText()).trim(), "Show strong leads");
    const boxes = () => page.locator(".leads-bar").evaluate(bar => {
      const box = node => { const {left, right, top, bottom} = node.getBoundingClientRect(); return {left, right, middle: Math.round((top + bottom) / 2)}; };
      return {bar: box(bar), button: box(bar.querySelector(".leads-strong")), filter: box(bar.querySelector(".leads-add-filter")), search: box(bar.querySelector(".leads-search"))};
    });
    const off = await boxes();
    assert.ok(Math.abs(off.button.middle - off.filter.middle) <= 1 && Math.abs(off.button.right - off.bar.right) <= 1 && off.search.right < off.button.left, JSON.stringify(off));
    const strongLeads = page.waitForRequest(request => request.url().includes("stage=lead") && request.url().includes("fit_min=80"));
    await button.click();
    assert.match((await strongLeads).url(), /status=open/);
    assert.equal(await button.getAttribute("aria-pressed"), "true");
    assert.deepEqual(await page.locator(".leads-chip").allTextContents(), ["Status: open✕"]);
    assert.deepEqual((await boxes()).button, off.button);
    // With a lead's panel open the row is still one, and nothing in it is covered or cut.
    await page.locator('tr[data-person="p-maya"] td.is-company').click();
    await page.locator("#person-panel").waitFor();
    await page.waitForFunction(() => { const bar = document.querySelector(".leads-bar"); return bar.clientWidth < 600 && bar.scrollWidth <= bar.clientWidth; });
    const tight = await boxes();
    assert.ok(Math.abs(tight.button.middle - tight.filter.middle) <= 1 && Math.abs(tight.button.right - tight.bar.right) <= 1, JSON.stringify(tight));
    await page.keyboard.press("Escape");
    await page.waitForFunction(() => document.querySelector(".leads-bar").clientWidth > 900);
    // On a phone it stays beside + Filter, inside the page.
    await page.setViewportSize({width: 390, height: 700});
    await page.waitForFunction(() => document.querySelector(".leads-strong").getBoundingClientRect().right <= window.innerWidth);
    const phone = await boxes();
    assert.ok(Math.abs(phone.button.middle - phone.filter.middle) <= 2, JSON.stringify(phone));
    await page.setViewportSize({width: 1280, height: 900});
    const everyone = page.waitForRequest(request => request.url().includes("/leads?") && !/stage=|fit_min=/.test(request.url()));
    await button.click();
    await everyone;
    assert.equal(await button.getAttribute("aria-pressed"), "false");
    // Turn every column on: each one, Degree included, is wide enough to read.
    await page.locator('[data-menu="columns"]').click();
    for (const box of await page.locator("[data-column]").all()) if (!(await box.isChecked())) await box.check();
    const widths = await page.locator(".leads-table thead th").evaluateAll(cells => cells.map(cell => [cell.className, cell.getBoundingClientRect().width]));
    for (const [name, width] of widths) assert.ok(width >= 36, `${name} is ${width}px wide`);
    assert.equal(await page.locator('tr[data-person="p-maya"] td.is-via').textContent(), "2nd · via Mark Metzgar and 11 others");
    assert.ok(await page.locator('tr[data-person="p-maya"] td.is-via span').evaluate(node => node.getBoundingClientRect().width > 60));
    // Group by ICP: the list asks for it, and each ICP gets its heading.
    await page.keyboard.press("Escape");
    await page.locator('[data-menu="group"]').click();
    const reread = page.waitForResponse(response => response.url().includes("group=icp"));
    await page.locator('[data-group="icp"]').click();
    await reread;
    await page.locator(".leads-group").first().waitFor();
    assert.deepEqual(await page.locator(".leads-group th").allTextContents(), ["ICP 1: founders who need growth done", "No ICP", "Not rated"]);
    assert.match(await page.locator('[data-menu="group"]').textContent(), /Group by: ICP/);
    // Group by source: one heading per source the list names.
    await page.locator('[data-menu="group"]').click();
    const bySource = page.waitForResponse(response => response.url().includes("group=source"));
    await page.locator('[data-group="source"]').click();
    await bySource;
    await page.waitForFunction(() => document.querySelector('[data-menu="group"]')?.textContent.includes("source"));
    assert.deepEqual(await page.locator(".leads-group th").allTextContents(), ["Post engagers"]);
    // Group by added date: one band per day the leads were added.
    await page.locator('[data-menu="group"]').click();
    const byDay = page.waitForResponse(response => response.url().includes("group=added"));
    await page.locator('[data-group="added"]').click();
    await byDay;
    await page.waitForFunction(() => document.querySelector('[data-menu="group"]')?.textContent.includes("added date"));
    assert.deepEqual(await page.locator(".leads-group th").allTextContents(), ["Added Oct 15"]);
    assert.deepEqual(app.errors, []);
  } finally {
    await app.done();
  }
});

test("Leads: a lead's pane opens with no People in the menu", {timeout: 120000}, async () => {
  const app = await open("leads");
  const {page} = app;
  const rows = [lead("p-ana", "Ana Souza")];
  await page.route(url => /\/api\/projects\/[^/]+\/leads(\/|$)/.test(url.pathname), async route => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/leads")) return json(route, {leads: rows, total: 1, everyone: 1, limit: 50, offset: 0, next: null, campaigns: campaigns(), sources: []});
    return json(route, {id: "p-ana", status: "open", close_reason: null, status_note: "", source: "Post engagers", visit_sources: [], engagement: null, degrees: [], campaigns: campaigns(), campaign: null});
  });
  // This Ana is a strong fit who wrote back, a customer and tagged twice.
  await page.route(url => /\/people\/p-ana$/.test(url.pathname), async route => {
    const response = await route.fetch();
    const body = await response.json();
    const by = {by: "member", at: "2026-12-18T09:00:00Z", reason: "", stale: false, stale_reason: null, definition: "", previous: null};
    // A visit from her company and its news are two lines, each with its points.
    const intent = intentScore(39, "Replied with interest on Dec 14", by.at);
    intent.value = 59;
    Object.assign(intent.detail.parts, {company: 1, news: 1});
    Object.assign(intent.detail.why, {company: "someone there visited on Dec 14", news: "Hiring a controller (Dec 1)"});
    intent.detail.news = [{said: "Hiring a controller (Dec 1)", elsewhere: ""}];
    body.fields = {...body.fields, fit_score: {value: 87, ...by, by: "engagers", reason: "Runs the function that buys.", detail: fitDetail(87)}, intent_score: intent, company_trigger: {value: "Hiring a controller", ...by, detail: {triggers: [{what: "Hiring a controller", on: "2026-12-01", url: "https://fieldnotes.dev/jobs"}]}}, customer: {value: "yes", ...by}};
    body.tags = ["Podcast guests", "SF dinner"];
    return route.fulfill({response, json: body});
  });
  try {
    assert.equal(await page.locator('.nav-item[data-view="people"]').count(), 0);
    await app.go();
    await page.locator('tr[data-person="p-ana"]').click();
    await page.locator("#person-panel").waitFor();
    // Their intent rides after fit, "Customer" and the tags sit on the chips row with the
    // campaign pill, and with no campaign nothing is planned.
    await page.locator("#person-panel .lead-head-chips .lead-campaign-pill").waitFor();
    assert.match(await page.locator("#person-panel .lead-head-fit .lead-fit-intent").textContent(), /· Intent 59/);
    assert.deepEqual(await page.locator("#person-panel .lead-head-chips > *").evaluateAll(nodes => nodes.map(node => (node.querySelector("span:not(.leads-select)") || node).textContent.trim())), ["Add to campaign", "Customer", "Podcast guests", "SF dinner"]);
    assert.equal(await page.locator("#person-panel .lead-tl-item.is-planned").count(), 0);
    // Why the scores are what they are opens on a click, and stays open as the panel redraws.
    const why = page.locator("#person-panel .lead-scores");
    assert.equal(await why.locator(".lead-score").first().isVisible(), false);
    await why.locator("summary").click();
    assert.deepEqual(await why.locator("h3").allTextContents(), ["Fit 87", "Intent 59", "At their company"]);
    assert.match(await why.innerText(), /Runs the function that buys\.[\s\S]*Role\s*50\/50[\s\S]*Company\s*30\/40[\s\S]*Answers\s*30\s*Replied with interest on Dec 14\s*Visit from their company\s*10\s*Someone there visited on Dec 14\s*News at their company\s*10\s*Hiring a controller \(Dec 1\)\s*How recent\s*9/);
    assert.equal(await why.getByRole("link", {name: "Hiring a controller"}).getAttribute("href"), "https://fieldnotes.dev/jobs");
    // The four fits a member picks from open under the bar, Tin's own marked.
    await page.locator("#person-panel [data-pick=fit]").click();
    assert.deepEqual(await page.locator("#person-panel [data-choose]").allInnerTexts(), ["85 · Strong fit\nTin", "75 · Good fit", "45 · Weak fit", "0 · Not a fit"]);
    assert.equal(await why.locator(".lead-score").first().isVisible(), true);
    if (process.env.TIN_PEOPLE_SCREENSHOTS) await page.screenshot({path: `${process.env.TIN_PEOPLE_SCREENSHOTS}/lead-scores.png`});
    await page.keyboard.press("Escape");
    assert.doesNotMatch(await page.locator("#person-panel > header").textContent(), /@/);
    // Campaigns keeps the lead's pane; Leads after it is still Leads alone.
    await page.locator('.nav-item[data-view="campaigns"]').click();
    await page.locator('.nav-item[data-view="leads"]').click();
    await page.locator(".leads-view").waitFor();
    assert.equal(await page.locator(".leads-view").count(), 1);
    assert.equal(await page.locator(".people-view").count(), 0);
    assert.deepEqual(app.errors, []);
  } finally {
    await app.done();
  }
});
