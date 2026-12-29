"use strict";

// Leads (Paper "Leads + Campaigns · round 2", boards 1, 2 and 9): everyone in People as a lead,
// open until someone hands them over or closes them. The list is filtered, sorted and paged by
// the server, so tens of thousands of imported connections list as fast as a few. A lead opens
// People's own panel with the lead's status, campaign and messages on top (`openLead`, which
// Campaigns uses too).
window.TinLeads = (() => {
  const PAGE = 50;
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const STATUS = { open: "Open", handed_over: "Handed over", closed: "Closed" };
  const CLOSED_FOR = { customer: "customer", not_a_fit: "not a fit", dont_contact: "do not contact", lost: "lost", excluded_company: "excluded company" };
  // The status menu's choices: a status, and for closed its reason.
  const STATUS_CHOICES = [
    ["open", "Open"],
    ["handed_over", "Handed over"],
    ["closed:customer", "Closed: customer"],
    ["closed:not_a_fit", "Closed: not a fit"],
    ["closed:dont_contact", "Closed: do not contact"],
    ["closed:lost", "Closed: lost"],
    ["closed:excluded_company", "Closed: excluded company"],
  ];
  // Fit goes from 0 to 100 and intent to 99 (people_icp.py, people_intent.py). An open one with a
  // good fit and at least this much intent is a lead; every other open one is a prospect.
  const STRONG_FIT = 80;
  const GOOD_FIT = 70;
  const LEAD_INTENT = 20;
  const FIT_LINES = { [STRONG_FIT]: `Strong fit (${STRONG_FIT} and up)`, [GOOD_FIT]: `Good fit (${GOOD_FIT} and up)` };
  const STAGES = { lead: "Leads: good fit, showing interest", prospect: "Prospects: everyone else open" };
  // A closing note is one line.
  const NOTE_LENGTH = 200;
  // Columns in the order they show. Lead always shows; the rest are the Columns menu.
  const COLUMNS = [
    // Where they work and what they do there, in one column (Paper frame 4).
    { key: "company", label: "Company, title", sort: "company", on: true },
    { key: "fit", label: "Fit", sort: "fit", on: true },
    { key: "intent", label: "Intent", sort: "intent", on: true },
    { key: "icp", label: "ICP", sort: "icp", on: true },
    { key: "added", label: "Added", sort: "added", on: true },
    { key: "engaged", label: "Last engaged", sort: "engaged", on: true },
    { key: "source", label: "Source", sort: "source", on: true },
    { key: "campaign", label: "Campaign", sort: "campaign", on: true },
    { key: "location", label: "Location", sort: "location", on: false },
    { key: "via", label: "Degree", sort: "degree", on: false },
    { key: "company_size", label: "Company size", sort: "company_size", on: false },
    { key: "industry", label: "Industry", sort: "industry", on: false },
    { key: "visit", label: "Last visit", on: false },
  ];
  // Beside an open lead the list keeps these (board 2).
  const ORDINAL = { 1: "1st", 2: "2nd", 3: "3rd" };
  // The least each column needs to be read. When the shown columns need more than the page
  // has, the table grows to their sum and scrolls sideways rather than squeezing one to 0.
  const LEAST = {
    pick: 38, lead: 220, company: 240, fit: 72, intent: 84, icp: 88, added: 76, engaged: 112, source: 120,
    campaign: 176, location: 120, via: 180, company_size: 112, industry: 130, visit: 84, detail: 74,
  };
  const MEGAPHONE = '<svg class="lead-campaign-icon" aria-hidden="true" viewBox="0 0 14 14"><path d="M2 5.5 V8.5 H4 L9 11.5 V2.5 L4 5.5 Z M11.2 5 Q12.6 7 11.2 9 M4.5 8.5 L5.5 12" /></svg>';
  const SEARCH = '<svg aria-hidden="true" viewBox="0 0 13 13"><circle cx="5.5" cy="5.5" r="4" /><path d="M8.5 8.5L12 12" /></svg>';
  const CHEVRON = '<svg class="leads-chevron" aria-hidden="true" viewBox="0 0 10 6"><path d="M1 1l4 4 4-4" /></svg>';
  const OUT = '<svg aria-hidden="true" viewBox="0 0 10 10"><path d="M3 2h5v5M8 2 2.5 7.5" /></svg>';
  const GLOBE = '<svg aria-hidden="true" viewBox="0 0 14 14"><circle cx="7" cy="7" r="5.5" /><path d="M1.5 7h11M7 1.5c-2 1.6-2 9.4 0 11M7 1.5c2 1.6 2 9.4 0 11" /></svg>';
  const MAIL = '<svg aria-hidden="true" viewBox="0 0 14 14"><rect x="1.5" y="3" width="11" height="8" rx="1" /><path d="M1.8 3.6 7 7.6l5.2-4" /></svg>';
  const SORT = '<svg class="leads-sort" aria-hidden="true" viewBox="0 0 8 12"><path class="is-up" d="M1 4.5 4 1.5l3 3" /><path class="is-down" d="M1 7.5l3 3 3-3" /></svg>';

  // A small icon beside each column's name (Paper "Campaigns UX fixes", frames 1, 2 and 4), so
  // a wide table reads at a glance. Keys are the columns of Leads and of Campaigns' tables.
  const HEAD_PATHS = {
    person: '<circle cx="7" cy="4.6" r="2.4" /><path d="M2.6 12.4c0-2.5 2-4.2 4.4-4.2s4.4 1.7 4.4 4.2" />',
    briefcase: '<rect x="1.8" y="4.2" width="10.4" height="7.6" rx="1.2" /><path d="M5 4.2V2.6h4v1.6M1.8 7.6h10.4" />',
    building: '<rect x="2.6" y="1.8" width="8.8" height="10.4" rx="0.8" /><path d="M5 4.6h1.2M7.8 4.6H9M5 7h1.2M7.8 7H9M6 12.2V9.8h2v2.4" />',
    target: '<circle cx="7" cy="7" r="5.2" /><circle cx="7" cy="7" r="2.2" />',
    calendar: '<rect x="1.8" y="2.8" width="10.4" height="9.4" rx="1.2" /><path d="M1.8 5.8h10.4M4.6 1.6v2.4M9.4 1.6v2.4" />',
    pulse: '<path d="M1.4 7.4h2.6l1.6-4 2.6 7.6 1.6-3.6h2.8" />',
    source: '<path d="M2 7h7.4M6.6 4.2 9.4 7l-2.8 2.8M11.8 2.4v9.2" />',
    megaphone: '<path d="M2 5.6v2.8h2.2l5 2.8V2.8l-5 2.8zM4.4 8.4l.8 3.2M11.4 5.6v2.8" />',
    meter: '<path d="M2 12h10M3.4 12V8.4M6.2 12V5.6M9 12V7.2M11.6 12V3" />',
    pin: '<path d="M7 12.4s4-3.6 4-6.8a4 4 0 0 0-8 0c0 3.2 4 6.8 4 6.8z" /><circle cx="7" cy="5.6" r="1.4" />',
    link: '<circle cx="4" cy="7" r="2.2" /><circle cx="10" cy="7" r="2.2" /><path d="M6.2 7h1.6" />',
    people: '<circle cx="5" cy="5" r="2" /><circle cx="10" cy="5.6" r="1.6" /><path d="M1.6 12c0-2.2 1.5-3.8 3.4-3.8S8.4 9.8 8.4 12M8.8 8.6c1.9-.4 3.6.9 3.6 3.4" />',
    factory: '<path d="M1.8 12.2V6.4l3.2 2V6.4l3.2 2V3.2h2.6v9z" />',
    globe: '<circle cx="7" cy="7" r="5.2" /><path d="M1.8 7h10.4M7 1.8c-1.8 1.6-1.8 8.8 0 10.4M7 1.8c1.8 1.6 1.8 8.8 0 10.4" />',
    lines: '<path d="M2 3.6h10M2 7h7M2 10.4h4.4" />',
    send: '<path d="M1.8 6.6 12.2 2 8.2 12.2 6.6 7.6z" />',
    check: '<path d="M2.4 7.4 5.6 10.4 11.6 3.6" />',
    bubble: '<path d="M2 2.8h10v6.8H6.4l-3 2.4V9.6H2z" />',
    half: '<circle cx="7" cy="7" r="5.2" /><path class="is-fill" d="M7 1.8a5.2 5.2 0 0 1 0 10.4z" />',
  };
  const HEAD_ICON = {
    lead: "person", title: "briefcase", company: "building", fit: "target", icp: "target", added: "calendar",
    engaged: "pulse", source: "source", campaign: "megaphone", intent: "meter", location: "pin", via: "link",
    company_size: "people", industry: "factory", visit: "globe", name: "megaphone", sequence: "lines",
    sender: "person", daily: "calendar", sent: "send", accepted: "check", rate: "half", replied: "bubble",
    state: "half", reply: "bubble", date: "calendar", status: "half",
  };

  function headIcon(key) {
    const path = HEAD_PATHS[HEAD_ICON[key]];
    return path ? `<svg class="leads-head-icon" aria-hidden="true" viewBox="0 0 14 14">${path}</svg>` : "";
  }

  let view = null;
  // The lead whose panel is open, from Leads or Campaigns: its host and its card.
  let pane = null;

  const escape = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const base = (projectId) => `/api/projects/${encodeURIComponent(projectId)}`;

  function day(value) {
    const date = new Date(value);
    if (!value || Number.isNaN(date.getTime())) return "";
    const label = `${MONTHS[date.getMonth()]} ${date.getDate()}`;
    return date.getFullYear() === new Date().getFullYear() ? label : `${label}, ${date.getFullYear()}`;
  }

  // "2 days ago" for a fortnight, then the date.
  function ago(value) {
    const date = new Date(value);
    if (!value || Number.isNaN(date.getTime())) return "";
    const days = Math.floor((Date.now() - date.getTime()) / 86400000);
    if (days <= 0) return "today";
    if (days === 1) return "yesterday";
    return days <= 14 ? `${days} days ago` : day(value);
  }

  function statusText(status, reason) {
    return status === "closed" && CLOSED_FOR[reason] ? `Closed: ${CLOSED_FOR[reason]}` : STATUS[status] || "Open";
  }

  // The status with its closing note, for a hover.
  function statusTitle(lead) {
    return [statusText(lead.status, lead.close_reason), lead.status_note].filter(Boolean).join(" · ");
  }

  // Closing asks why, in one optional line: the form a "Closed: …" choice opens.
  function closeFormHtml(closing, action, saving) {
    return `<form class="lead-close-form" data-close-form>
      <input type="text" data-close-note maxlength="${NOTE_LENGTH}" aria-label="Why, in a line (optional)" placeholder="Why, in a line (optional)" value="${escape(closing.note)}" />
      <button class="leads-pill" type="submit" ${saving ? "disabled" : ""}>${escape(action)}</button>
      <button class="leads-text-button" type="button" data-close-cancel>Cancel</button>
    </form>`;
  }

  // Wires a close form: `done(note)` on submit, `cancel()` on Cancel or Escape.
  function bindCloseForm(root, closing, done, cancel) {
    const form = root.querySelector("[data-close-form]");
    if (!form) return;
    const input = form.querySelector("[data-close-note]");
    input.addEventListener("input", () => {
      closing.note = input.value;
    });
    input.addEventListener("keydown", (event) => {
      if (event.key !== "Escape") return;
      event.stopPropagation();
      cancel();
    });
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      done(input.value.replace(/\s+/g, " ").trim());
    });
    form.querySelector("[data-close-cancel]").addEventListener("click", cancel);
  }

  function statusDot(status) {
    return `<span class="lead-dot is-${escape(status || "open")}" aria-hidden="true"></span>`;
  }

  function linkedIn(url, name) {
    if (!url) return "";
    return `<a class="lead-in" href="${escape(url)}" target="_blank" rel="noopener noreferrer" aria-label="${escape(name || "This lead")} on LinkedIn" data-stop>in</a>`;
  }

  // A sender's chip keeps one colour per name.
  function senderChip(name) {
    if (!name) return "";
    let sum = 0;
    for (const letter of name) sum += letter.charCodeAt(0);
    return `<span class="sender-chip is-${sum % 4}">${escape(name)}</span>`;
  }

  function campaignSelect(campaigns, current, attribute, label) {
    const mine = campaigns.find((item) => item.id === current);
    // A tag campaign takes its tag's people: a lead can stay in one or leave it, not join it.
    const options = campaigns
      .filter((item) => item.id === current || item.status !== "finished")
      .map((item) => `<option value="${escape(item.id)}" ${item.id === current ? "selected" : ""}>${escape(item.name)}</option>`)
      .join("");
    return `<span class="leads-select ${mine ? "" : "is-empty"}"><select ${attribute} aria-label="${escape(label)}">
      <option value="none" ${mine ? "" : "selected"}>No campaign</option>${options}</select>${CHEVRON}</span>`;
  }

  // What happened to the leads a change named, as one toast line.
  function outcomeText({ results, covered }, done) {
    // Marking a customer covers everyone else at their company.
    const also = covered ? ` ${covered} more at the same ${covered === 1 ? "company is a customer" : "companies are customers"} too.` : "";
    const values = Object.values(results || {});
    const refused = values.filter((value) => !["enrolled", "already", "no campaign", "unchanged", "open", "handed over", "closed", "a customer now"].includes(value));
    if (!refused.length) return `${done}${also}`;
    const why = [...new Set(refused)].join(", ");
    return values.length === 1 ? `Not added: ${why}.` : `${values.length - refused.length} changed. ${refused.length} left as they were: ${why}.`;
  }

  // The list.

  function columnsKey() {
    return `tin.leads.columns.2.${view.projectId}`;
  }

  function loadColumns() {
    const shown = new Set(COLUMNS.filter((column) => column.on).map((column) => column.key));
    try {
      let saved = JSON.parse(window.localStorage.getItem(columnsKey()) || "null");
      if (!saved) {
        // Columns chosen before there was Intent: the same ones, and Intent.
        const before = JSON.parse(window.localStorage.getItem(`tin.leads.columns.${view.projectId}`) || "null");
        if (Array.isArray(before)) saved = [...before, "intent"];
      }
      if (Array.isArray(saved)) return new Set(saved.filter((key) => COLUMNS.some((column) => column.key === key)));
    } catch {
      // A browser without storage shows the usual columns.
    }
    return shown;
  }

  function mount(main, options) {
    const fresh = !view || view.projectId !== options.projectId;
    if (fresh) {
      close();
      view = {
        ...options, rows: null, total: 0, everyone: 0, campaigns: [], sources: [], error: null, loading: false,
        filters: { status: "open", query: "", campaign: null, stage: null, fit_min: null, source: null, degree: null, engaged: false, visited: false },
        sort: null, group: "none", limit: PAGE, picked: new Set(), menu: null, saving: false, request: 0, closing: null,
      };
      view.columns = loadColumns();
      const params = new URLSearchParams(window.location.search);
      if (params.get("campaign")) view.filters.campaign = params.get("campaign");
    } else {
      Object.assign(view, options);
    }
    view.main = main;
    view.active = true;
    renderShell();
    load();
    // A link to one lead (?person=) opens them once.
    const linked = fresh && new URLSearchParams(window.location.search).get("person");
    if (linked) open(linked, { focus: false });
  }

  function close() {
    if (view) view.active = false;
    closeLead("leads");
    document.removeEventListener("pointerdown", outside, true);
  }

  function query() {
    const params = new URLSearchParams({ limit: String(view.limit) });
    const filters = view.filters;
    params.set("status", filters.status);
    if (filters.query.trim()) params.set("query", filters.query.trim());
    if (filters.campaign) params.set("campaign", filters.campaign);
    if (filters.stage) params.set("stage", filters.stage);
    if (filters.fit_min) params.set("fit_min", String(filters.fit_min));
    if (filters.source) params.set("source", filters.source);
    if (filters.degree) params.set("degree", String(filters.degree));
    if (filters.engaged) params.set("engaged", "true");
    if (filters.visited) params.set("visited", "true");
    if (view.sort) {
      params.set("sort", view.sort.key);
      params.set("descending", String(view.sort.descending));
    }
    if (view.group !== "none") params.set("group", view.group);
    return params;
  }

  async function load() {
    const current = view;
    const request = ++current.request;
    current.loading = true;
    try {
      const listed = await current.api(`${base(current.projectId)}/leads?${query()}`);
      if (view !== current || request !== current.request) return;
      Object.assign(current, {
        rows: listed.leads, total: listed.total, everyone: listed.everyone, campaigns: listed.campaigns,
        sources: listed.sources, error: null,
      });
      const shown = new Set(listed.leads.map((lead) => lead.id));
      current.picked = new Set([...current.picked].filter((id) => shown.has(id)));
    } catch (error) {
      if (view !== current || request !== current.request) return;
      current.error = error.message;
    }
    current.loading = false;
    if (current.active) renderBody();
  }

  function renderShell() {
    const main = view.main;
    if (!main.querySelector("#leads-search")) {
      main.innerHTML = `<section class="product-view workspace-view leads-view">
        <header class="workspace-header system-header"><h1>Leads</h1></header>
        <div class="leads-bar">
          <div class="leads-chips"></div>
          <span class="header-spacer"></span>
          <div class="leads-tools"></div>
          <label class="leads-search">${SEARCH}<input id="leads-search" type="search" aria-label="Search leads" placeholder="Search leads" /></label>
          <button class="leads-strong" type="button"></button>
        </div>
        <div class="leads-body"></div>
      </section>`;
      const search = main.querySelector("#leads-search");
      search.value = view.filters.query;
      let timer = null;
      search.addEventListener("input", () => {
        view.filters.query = search.value;
        view.limit = PAGE;
        window.clearTimeout(timer);
        timer = window.setTimeout(load, 220);
      });
      main.querySelector(".leads-strong").addEventListener("click", () => {
        const on = strongLeads();
        Object.assign(view.filters, on ? { stage: null, fit_min: null } : { status: "open", stage: "lead", fit_min: STRONG_FIT });
        view.menu = null;
        refilter();
      });
      document.addEventListener("pointerdown", outside, true);
    }
    renderBar();
    renderBody();
  }

  // A press outside an open menu closes it.
  function outside(event) {
    if (!view?.active || !view.menu || event.target.closest(".leads-menu-anchor")) return;
    view.menu = null;
    renderBar();
  }

  function chip(text, key) {
    return `<span class="leads-chip">${escape(text)}<button type="button" data-drop-filter="${key}" aria-label="Remove the filter ${escape(text)}">✕</button></span>`;
  }

  function menuItem(text, attributes, selected = false) {
    return `<button class="leads-menu-item ${selected ? "is-selected" : ""}" type="button" role="menuitem" ${attributes}>${escape(text)}</button>`;
  }

  function filterMenu() {
    const filters = view.filters;
    const fits = Object.keys(FIT_LINES).map(Number).sort((a, b) => b - a);
    const statuses = [["open", "Open"], ["handed_over", "Handed over"], ["closed", "Closed"], ["all", "Any status"]];
    const group = (title, items) => (items ? `<div class="leads-menu-group"><p>${title}</p>${items}</div>` : "");
    return `<div class="leads-menu is-filters" role="menu" aria-label="Filters">
      ${group("Status", statuses.map(([key, label]) => menuItem(label, `data-filter="status" data-value="${key}"`, filters.status === key)).join(""))}
      ${group("Stage", Object.entries(STAGES).map(([key, label]) => menuItem(label, `data-filter="stage" data-value="${key}"`, filters.stage === key)).join(""))}
      ${group("Fit", fits.map((rating) => menuItem(FIT_LINES[rating], `data-filter="fit_min" data-value="${rating}"`, filters.fit_min === rating)).join(""))}
      ${group("Campaign", [["none", "No campaign"], ["any", "In a campaign"], ...view.campaigns.map((item) => [item.id, item.name])]
        .map(([key, label]) => menuItem(label, `data-filter="campaign" data-value="${escape(key)}"`, filters.campaign === key)).join(""))}
      ${group("Source", view.sources.map((source) => menuItem(source, `data-filter="source" data-value="${escape(source)}"`, filters.source === source)).join(""))}
      ${group("Degree", [1, 2, 3].map((degree) => menuItem(`${ORDINAL[degree]} degree`, `data-filter="degree" data-value="${degree}"`, filters.degree === degree)).join(""))}
      ${group("Activity", menuItem("Has engaged", 'data-filter="engaged" data-value="true"', filters.engaged) + menuItem("Visited the site", 'data-filter="visited" data-value="true"', filters.visited))}
    </div>`;
  }

  // Leads with a strong fit: what the toolbar's green button shows, and takes off again.
  function strongLeads() {
    const { status, stage, fit_min: fit } = view.filters;
    return status === "open" && stage === "lead" && fit === STRONG_FIT;
  }

  function renderBar() {
    const filters = view.filters;
    // On, the button is the filter: it says so and its ✕ takes it off, so no chip repeats it.
    const on = strongLeads();
    const strong = view.main.querySelector(".leads-strong");
    strong.innerHTML = on ? '<span>Strong leads</span><i aria-hidden="true">✕</i>' : '<span><span class="leads-long">Show </span>strong leads</span>';
    strong.setAttribute("aria-label", "Show strong leads");
    strong.title = `Leads with a fit of ${STRONG_FIT} or more`;
    strong.setAttribute("aria-pressed", String(on));
    const chips = [];
    if (filters.status !== "all") chips.push(chip(`Status: ${STATUS[filters.status].toLowerCase()}`, "status"));
    if (filters.stage && !on) chips.push(chip(filters.stage === "lead" ? "Leads" : "Prospects", "stage"));
    if (filters.fit_min && !on) chips.push(chip(FIT_LINES[filters.fit_min] || `Fit ${filters.fit_min} and up`, "fit_min"));
    if (filters.campaign) {
      const named = view.campaigns.find((item) => item.id === filters.campaign)?.name;
      chips.push(chip(filters.campaign === "none" ? "No campaign" : filters.campaign === "any" ? "In a campaign" : `Campaign: ${named || "…"}`, "campaign"));
    }
    if (filters.source) chips.push(chip(`Source: ${filters.source}`, "source"));
    if (filters.degree) chips.push(chip(`${ORDINAL[filters.degree]} degree`, "degree"));
    if (filters.engaged) chips.push(chip("Has engaged", "engaged"));
    if (filters.visited) chips.push(chip("Visited the site", "visited"));
    // Filter comes first and stands out; the filters it set follow it as chips.
    view.main.querySelector(".leads-chips").innerHTML = `<span class="leads-menu-anchor"><button class="leads-add-filter" type="button" data-menu="filters" aria-haspopup="menu" aria-expanded="${view.menu === "filters"}">+ Filter</button>${view.menu === "filters" ? filterMenu() : ""}</span>
      ${chips.length ? `<span class="leads-chip-list">${chips.join("")}</span>` : ""}`;
    const grouped = { company: "company", source: "source", icp: "ICP", added: "added date" }[view.group];
    view.main.querySelector(".leads-tools").innerHTML = `
      <span class="leads-menu-anchor"><button class="leads-pill" type="button" data-menu="group" aria-haspopup="menu" aria-expanded="${view.menu === "group"}"><span class="leads-long">Group by: ${grouped || "none"}</span><span class="leads-short">${grouped ? `By ${grouped}` : "Group"}</span>${CHEVRON}</button>
        ${view.menu === "group" ? `<div class="leads-menu is-right" role="menu" aria-label="Group by">${menuItem("None", 'data-group="none"', view.group === "none")}${menuItem("Company", 'data-group="company"', view.group === "company")}${menuItem("Source", 'data-group="source"', view.group === "source")}${menuItem("ICP", 'data-group="icp"', view.group === "icp")}${menuItem("Added date", 'data-group="added"', view.group === "added")}</div>` : ""}</span>
      <span class="leads-menu-anchor"><button class="leads-pill" type="button" data-menu="columns" aria-haspopup="menu" aria-expanded="${view.menu === "columns"}">Columns${CHEVRON}</button>
        ${view.menu === "columns" ? `<div class="leads-menu is-right is-columns" role="menu" aria-label="Columns">${COLUMNS.map((column) => `<label class="leads-check"><input type="checkbox" data-column="${column.key}" ${view.columns.has(column.key) ? "checked" : ""} /><span>${column.label}</span></label>`).join("")}</div>` : ""}</span>`;
    bindBar();
  }

  function bindBar() {
    const bar = view.main.querySelector(".leads-bar");
    bar.querySelectorAll("[data-menu]").forEach((button) => button.addEventListener("click", () => {
      view.menu = view.menu === button.dataset.menu ? null : button.dataset.menu;
      renderBar();
    }));
    bar.querySelectorAll("[data-drop-filter]").forEach((button) => button.addEventListener("click", () => {
      const key = button.dataset.dropFilter;
      view.filters[key] = key === "status" ? "all" : key === "engaged" || key === "visited" ? false : null;
      refilter();
    }));
    bar.querySelectorAll("[data-filter]").forEach((button) => button.addEventListener("click", () => {
      const key = button.dataset.filter;
      const raw = button.dataset.value;
      const value = key === "fit_min" || key === "degree" ? Number(raw) : key === "engaged" || key === "visited" ? true : raw;
      // Choosing the chosen one again takes it off.
      const same = view.filters[key] === value;
      view.filters[key] = !same ? value : key === "status" ? "all" : key === "engaged" || key === "visited" ? false : null;
      // Leads and prospects are open; another status has neither.
      if (key === "stage" && view.filters.stage) view.filters.status = "open";
      if (key === "status" && view.filters.status !== "open") view.filters.stage = null;
      view.menu = null;
      refilter();
    }));
    bar.querySelectorAll("[data-group]").forEach((button) => button.addEventListener("click", () => {
      view.group = button.dataset.group;
      view.menu = null;
      refilter();
    }));
    bar.querySelectorAll("[data-column]").forEach((box) => box.addEventListener("change", () => {
      if (box.checked) view.columns.add(box.dataset.column);
      else view.columns.delete(box.dataset.column);
      try {
        window.localStorage.setItem(columnsKey(), JSON.stringify([...view.columns]));
      } catch {
        // The choice lasts for this visit.
      }
      renderBody();
    }));
  }

  function refilter() {
    view.limit = PAGE;
    renderBar();
    load();
  }

  function shownColumns() {
    return COLUMNS.filter((column) => view.columns.has(column.key));
  }

  function heading(column) {
    if (!column.sort) return `<th class="is-${column.key}" scope="col"><span class="leads-head">${headIcon(column.key)}${column.label}</span></th>`;
    const active = view.sort?.key === column.sort;
    const direction = active ? (view.sort.descending ? "descending" : "ascending") : "none";
    return `<th class="is-${column.key}" scope="col" aria-sort="${direction}"><button type="button" data-sort="${column.sort}" class="${active ? `is-${direction}` : ""}">${headIcon(column.key)}${column.label}${SORT}</button></th>`;
  }

  // The UTC day a lead was added, as the server groups them: "2026-12-18".
  const addedDay = (lead) => String(lead.added_at || "").slice(0, 10);

  function groupTitle(lead) {
    if (view.group === "added") {
      const at = addedDay(lead);
      return at ? `Added ${day(`${at}T12:00:00Z`)}` : "No date";
    }
    if (view.group === "company") return lead.company || "No company";
    if (view.group === "source") return lead.source || "No source";
    if (lead.icp === "none") return "No ICP";
    return lead.icp || "Not rated";
  }

  // As People's ICP column: "ICP 1: founders who need growth done" reads "ICP 1", the whole
  // profile on hover; "none" (outside every ICP) reads None.
  function icpCell(value) {
    if (!value) return "";
    if (value === "none") return `<span class="lead-clip is-muted">None</span>`;
    const numbered = value.match(/^(ICP\s*\d+)\s*[:–—-]/i);
    return `<span class="lead-clip" title="${escape(value)}">${escape(numbered ? numbered[1] : value)}</span>`;
  }

  // Where they work and what they do there, in one cell: "Spike Technologies, Co-founder & CEO",
  // the title in grey. Leads and a campaign's People read it the same way.
  function companyTitle(lead) {
    if (!lead.company && !lead.title) return "";
    const company = lead.company ? `<span class="lead-company-part">${escape(lead.company)}</span>` : "";
    const title = lead.title ? `<span class="lead-title-part">${lead.company ? ", " : ""}${escape(lead.title)}</span>` : "";
    return `<span class="lead-clip" title="${escape([lead.company, lead.title].filter(Boolean).join(", "))}">${company}${title}</span>`;
  }

  // Fit as a short bar and its number (Paper frames 2, 4 and 5): the bar fills with the score
  // and darkens at a good and a strong fit, so those stand out down a long list. Leads, a
  // campaign's People and a lead's panel draw the same one.
  const SCORE_MOST = 100;
  const FIT_WORDS = { strong: "Strong fit", good: "Good fit", weak: "Weak fit", out: "Not a fit" };
  const fitBand = (fit) => (fit >= STRONG_FIT ? "strong" : fit >= GOOD_FIT ? "good" : fit > 0 ? "weak" : "out");
  function fitBar(rating, title = "") {
    if (typeof rating !== "number") return "";
    const width = Math.round((Math.max(0, Math.min(SCORE_MOST, rating)) / SCORE_MOST) * 100);
    return `<span class="lead-fit is-${fitBand(rating)}" ${title ? `title="${escape(title)}"` : ""}><span class="lead-fit-bar" aria-hidden="true"><i style="width:${width}%"></i></span><span class="lead-fit-number">${escape(rating)}</span></span>`;
  }

  function fitCell(lead) {
    if (lead.fit == null) return "";
    return fitBar(lead.fit, [FIT_WORDS[fitBand(lead.fit)], lead.fit_reason].filter(Boolean).join(": "));
  }

  // Whose degree it is and who they know in common, for a hover.
  function degreeTitle(lead) {
    if (!lead.degree) return "";
    if (lead.degree_of) return `${lead.degree_of}: ${lead.via}`;
    return lead.connected_to.length ? `Connected to ${lead.connected_to.join(", ")}` : "";
  }

  function cell(column, lead) {
    if (column.key === "company") return companyTitle(lead);
    if (column.key === "fit") return fitCell(lead);
    if (column.key === "icp") return icpCell(lead.icp);
    if (column.key === "added") return `<span class="lead-mono">${escape(day(lead.added_at))}</span>`;
    if (column.key === "engaged") {
      if (!lead.engaged_at) return "";
      return `<span class="lead-mono" title="${escape([lead.engaged, day(lead.engaged_at)].filter(Boolean).join(" · "))}">${escape(ago(lead.engaged_at))}</span>`;
    }
    if (column.key === "source") return `<span class="lead-clip">${escape(lead.source)}</span>`;
    if (column.key === "intent") {
      // What they and their company did lately, in words on hover; nobody's nothing shows.
      if (!lead.intent) return "";
      const width = Math.round((Math.min(SCORE_MOST, lead.intent) / SCORE_MOST) * 100);
      return `<span class="lead-intent ${lead.intent >= LEAD_INTENT ? "is-lead" : ""}" title="${escape(lead.intent_reason || "")}"><span class="lead-meter" aria-hidden="true"><i style="width:${width}%"></i></span><span class="lead-mono">${escape(lead.intent)}</span></span>`;
    }
    if (column.key === "via") return `<span class="lead-clip" title="${escape(degreeTitle(lead))}">${escape(lead.via || "")}</span>`;
    if (column.key === "location") return `<span class="lead-clip">${escape(lead.location)}</span>`;
    if (column.key === "company_size") return `<span class="lead-mono">${escape(lead.company_size || "")}</span>`;
    if (column.key === "industry") return `<span class="lead-clip" title="${escape(lead.industry || "")}">${escape(lead.industry || "")}</span>`;
    if (column.key === "visit") return lead.last_visit ? `<span class="lead-mono" title="${lead.visits} visit${lead.visits === 1 ? "" : "s"}">${escape(day(lead.last_visit))}</span>` : "";
    if (column.key === "campaign") return campaignSelect(view.campaigns, lead.campaign_id, `data-row-campaign="${escape(lead.id)}" data-stop`, `Campaign for ${lead.name || "this lead"}`);
    return "";
  }

  // The row's last cell: what Tin knows beyond the columns (their visits, an email). A lead
  // leaves a campaign from the Campaign column's "No campaign", not from a button here.
  function detailCell(lead) {
    const empty = "<span></span>";
    const visits = lead.visits ? `${lead.visits} website visit${lead.visits === 1 ? "" : "s"}${lead.last_visit ? ` · last ${day(lead.last_visit)}` : ""}` : "";
    const globe = visits ? `<span class="lead-icon" role="img" aria-label="${escape(visits)}" title="${escape(visits)}">${GLOBE}</span>` : empty;
    const mail = lead.has_email ? `<span class="lead-icon" role="img" aria-label="Has a verified email" title="Has a verified email">${MAIL}</span>` : empty;
    return `<span class="lead-detail">${globe}${mail}</span>`;
  }

  function row(lead) {
    const opened = window.TinPeople.openId() === lead.id;
    const picked = view.picked.has(lead.id);
    return `<tr data-person="${escape(lead.id)}" tabindex="0" class="${opened ? "is-selected" : ""} ${picked ? "is-picked" : ""}">
      <td class="is-pick"><input type="checkbox" data-pick-lead="${escape(lead.id)}" data-stop aria-label="Select ${escape(lead.name || "this lead")}" ${picked ? "checked" : ""} /></td>
      <td class="is-lead"><span class="lead-name">${statusDot(lead.status)}<span class="lead-clip" title="${escape(statusTitle(lead))}">${escape(lead.name || "Unnamed")}</span>${linkedIn(lead.profile_url, lead.name)}${lead.degree ? `<span class="lead-degree" title="${escape(degreeTitle(lead))}">${ORDINAL[lead.degree] || ""}</span>` : ""}</span></td>
      ${shownColumns().map((column) => `<td class="is-${column.key}">${cell(column, lead)}</td>`).join("")}
      <td class="is-detail">${detailCell(lead)}</td>
    </tr>`;
  }

  function bulkBar() {
    const count = view.picked.size;
    if (!count) return "";
    const closing = view.closing;
    return `<div class="leads-bulk" role="region" aria-label="Selected leads">
      <strong>${count} selected</strong>
      <span class="leads-select"><select data-bulk-status aria-label="Set status" ${view.saving ? "disabled" : ""}><option value="">Set status…</option>${STATUS_CHOICES.map(([key, label]) => `<option value="${key}" ${closing && key === `closed:${closing.reason}` ? "selected" : ""}>${label}</option>`).join("")}</select>${CHEVRON}</span>
      ${closing ? closeFormHtml(closing, `Close ${count} lead${count === 1 ? "" : "s"}`, view.saving) : ""}
      <span class="leads-select"><select data-bulk-campaign aria-label="Set campaign" ${view.saving ? "disabled" : ""}><option value="">Set campaign…</option><option value="none">No campaign</option>${view.campaigns.filter((item) => item.status !== "finished").map((item) => `<option value="${escape(item.id)}">${escape(item.name)}</option>`).join("")}</select>${CHEVRON}</span>
      <button class="leads-text-button" type="button" data-bulk-clear>Clear</button>
    </div>`;
  }

  function emptyHtml() {
    const filters = view.filters;
    const narrowed = filters.query.trim() || filters.campaign || filters.stage || filters.fit_min || filters.source || filters.degree || filters.engaged || filters.visited || filters.status !== "open";
    if (!view.everyone) {
      return `<div class="leads-empty"><h2>No leads yet</h2><p>People Tin finds come here: who engages with your LinkedIn posts, views your profile, visits your site, and the connections you import.</p></div>`;
    }
    if (!narrowed) return `<div class="leads-empty"><h2>No open leads</h2><p>Every lead is handed over or closed.</p><button class="leads-pill" type="button" data-show-all>Show every status</button></div>`;
    return `<div class="leads-empty"><h2>No leads match</h2><p>Nobody fits these filters.</p><button class="leads-pill" type="button" data-clear-filters>Clear filters</button></div>`;
  }

  function renderBody() {
    const body = view.main.querySelector(".leads-body");
    if (!body) return;
    if (view.error && !view.rows) {
      body.innerHTML = `<p class="leads-quiet">${escape(view.error)}</p>`;
      return;
    }
    if (!view.rows) {
      body.innerHTML = '<p class="leads-quiet">Loading…</p>';
      return;
    }
    if (!view.rows.length) {
      body.innerHTML = emptyHtml();
      body.querySelector("[data-show-all]")?.addEventListener("click", () => {
        view.filters.status = "all";
        refilter();
      });
      body.querySelector("[data-clear-filters]")?.addEventListener("click", () => {
        Object.assign(view.filters, { status: "open", query: "", campaign: null, stage: null, fit_min: null, source: null, degree: null, engaged: false, visited: false });
        view.main.querySelector("#leads-search").value = "";
        refilter();
      });
      return;
    }
    const columns = shownColumns();
    const all = view.rows.every((lead) => view.picked.has(lead.id));
    let rows = "";
    let shownGroup = null;
    for (const lead of view.rows) {
      const key = view.group === "company" ? lead.company : view.group === "source" ? lead.source : view.group === "icp" ? (lead.icp || "").toLowerCase() : view.group === "added" ? addedDay(lead) : null;
      if (view.group !== "none" && key !== shownGroup) {
        shownGroup = key;
        rows += `<tr class="leads-group"><th colspan="${columns.length + 3}" scope="colgroup">${escape(groupTitle(lead))}</th></tr>`;
      }
      rows += row(lead);
    }
    const more = view.total - view.rows.length;
    body.innerHTML = `${bulkBar()}
      <div class="leads-grid"><table class="leads-table" style="min-width:${["pick", "lead", ...columns.map((column) => column.key), "detail"].reduce((sum, key) => sum + (LEAST[key] || 100), 0)}px">
        <thead><tr>
          <th class="is-pick" scope="col"><input type="checkbox" data-pick-all aria-label="Select every lead shown" ${all ? "checked" : ""} /></th>
          ${heading({ key: "lead", label: "Lead", sort: "name" })}
          ${columns.map(heading).join("")}
          <th class="is-detail" scope="col" aria-label="Visits and email"></th>
        </tr></thead>
        <tbody>${rows}</tbody>
      </table></div>
      <p class="leads-count">${view.rows.length.toLocaleString()} of ${view.total.toLocaleString()} lead${view.total === 1 ? "" : "s"}${more > 0 ? ` <button class="leads-text-button" type="button" data-more>Show ${Math.min(more, PAGE)} more</button>` : ""}${view.error ? ` · ${escape(view.error)}` : ""}</p>`;
    bindBody(body);
  }

  function bindBody(body) {
    body.querySelectorAll("[data-sort]").forEach((button) => button.addEventListener("click", () => {
      const key = button.dataset.sort;
      // First press sorts the way the column reads best, the second turns it, the third lets go.
      const first = !["name", "title", "company", "source", "campaign", "location", "industry"].includes(key);
      if (view.sort?.key !== key) view.sort = { key, descending: first };
      else if (view.sort.descending === first) view.sort = { key, descending: !first };
      else view.sort = null;
      view.limit = PAGE;
      load();
    }));
    body.querySelector("[data-more]")?.addEventListener("click", () => {
      view.limit += PAGE;
      load();
    });
    body.querySelector("[data-pick-all]")?.addEventListener("change", (event) => {
      view.picked = new Set(event.target.checked ? view.rows.map((lead) => lead.id) : []);
      if (!view.picked.size) view.closing = null;
      renderBody();
    });
    body.querySelectorAll("[data-pick-lead]").forEach((box) => box.addEventListener("change", () => {
      if (box.checked) view.picked.add(box.dataset.pickLead);
      else view.picked.delete(box.dataset.pickLead);
      if (!view.picked.size) view.closing = null;
      renderBody();
    }));
    body.querySelectorAll("[data-row-campaign]").forEach((select) => select.addEventListener("change", () => {
      change([select.dataset.rowCampaign], { campaign: select.value }, select.value === "none" ? "Taken out of the campaign." : "Added to the campaign.");
    }));
    body.querySelector("[data-bulk-status]")?.addEventListener("change", (event) => {
      const [status, reason] = event.target.value.split(":");
      // Closing asks why first; the other statuses change at once.
      view.closing = status === "closed" ? { reason, note: "" } : null;
      if (view.closing || !status) {
        renderBody();
        view.main.querySelector(".leads-bulk [data-close-note]")?.focus();
        return;
      }
      change([...view.picked], { status }, `${view.picked.size} lead${view.picked.size === 1 ? "" : "s"} set to ${statusText(status).toLowerCase()}.`);
    });
    if (view.closing) {
      const closing = view.closing;
      bindCloseForm(body, closing, (note) => {
        const count = view.picked.size;
        view.closing = null;
        change([...view.picked], { status: "closed", close_reason: closing.reason, ...(note ? { note } : {}) }, `${count} lead${count === 1 ? "" : "s"} set to ${statusText("closed", closing.reason).toLowerCase()}.`);
      }, () => {
        view.closing = null;
        renderBody();
      });
    }
    body.querySelector("[data-bulk-campaign]")?.addEventListener("change", (event) => {
      if (!event.target.value) return;
      change([...view.picked], { campaign: event.target.value }, event.target.value === "none" ? "Taken out of their campaigns." : "Added to the campaign.");
    });
    body.querySelector("[data-bulk-clear]")?.addEventListener("click", () => {
      view.picked.clear();
      view.closing = null;
      renderBody();
    });
    body.querySelectorAll("tbody tr[data-person]").forEach((tr) => {
      tr.addEventListener("click", (event) => {
        if (event.target.closest("[data-stop], .leads-select, .is-pick")) return;
        open(tr.dataset.person);
      });
      tr.addEventListener("keydown", (event) => {
        if (event.key !== "Enter" || event.target !== tr) return;
        open(tr.dataset.person);
      });
    });
  }

  // Change leads from the list, then read the list again: a closed lead leaves the open list.
  async function change(people, body, done) {
    const current = view;
    if (current.saving || !people.length) return;
    current.saving = true;
    try {
      const answer = await current.api(`${base(current.projectId)}/leads`, { method: "PATCH", body: JSON.stringify({ people, ...body }) });
      current.toast?.(outcomeText(answer, done));
      current.picked.clear();
    } catch (error) {
      current.toast?.(error.message);
    }
    current.saving = false;
    if (view !== current) return;
    await load();
    if (pane && people.includes(pane.id)) loadCard();
  }

  function open(id, options) {
    openLead({
      owner: "leads",
      api: view.api, projectId: view.projectId, projectName: view.projectName, main: view.main, toast: view.toast,
      requests: view.requests, refreshRequests: view.refreshRequests,
      changed: () => view.active && load(),
      selected: () => view.active && renderBody(),
    }, id, options);
  }

  // A lead's panel, from Leads or Campaigns: People's panel with the lead's card on top.

  function openLead(host, id, options) {
    pane = { host, id, card: null, error: null, saving: false, closing: null };
    const opened = pane;
    window.TinPeople.openPanel({
      api: host.api, projectId: host.projectId, projectName: host.projectName, main: host.main, toast: host.toast,
      requests: host.requests || (() => null), refreshRequests: host.refreshRequests,
      leadLayout: true,
      nameBefore: () => (pane === opened ? statusHtml() : ""),
      titleExtra: (person) => (pane === opened ? titleHtml(person) : ""),
      headExtra: () => (pane === opened ? headHtml() : ""),
      campaignPill: () => (pane === opened && pane.card ? campaignPillHtml() : ""),
      planned: () => (pane === opened ? plannedMessage() : null),
      visitSource: (event) => (pane === opened ? visitSource(event) : ""),
      buyingPages: () => (pane === opened ? pane.card?.engagement?.buying_pages || [] : []),
      messageFor: (event) => (pane === opened ? messageFor(event) : ""),
      addedText: (added) => (pane === opened ? addedText(added) : ""),
      bindExtra: (panel) => pane === opened && bindPane(panel),
      onSelect: () => host.selected?.(),
      onClose: () => {
        if (pane === opened) pane = null;
        host.selected?.();
      },
      onChange: () => host.changed?.(),
      onForget: () => host.changed?.(),
    }, id, options);
    loadCard();
  }

  // The view that opened a lead's panel is leaving.
  function closeLead(owner) {
    if (pane?.host.owner !== owner) return;
    pane = null;
    window.TinPeople?.close();
  }

  async function loadCard() {
    const opened = pane;
    if (!opened) return;
    try {
      const card = await opened.host.api(`${base(opened.host.projectId)}/leads/${encodeURIComponent(opened.id)}`);
      if (pane !== opened) return;
      opened.card = card;
      opened.error = null;
    } catch (error) {
      if (pane !== opened) return;
      opened.error = error.message;
    }
    window.TinPeople.refreshPanel();
  }

  // Beside the name: "LinkedIn ↗", and how close the team is to them (the campaign sender's
  // degree first when they are in one). Who on the team it is, and through whom, reads on hover.
  function titleHtml(person) {
    const degrees = pane.card?.degrees || [];
    const closest = degrees[0];
    const badge = closest
      ? `<span class="lead-degree" title="${escape(degrees.map((degree) => `${degree.member === "you" ? "You" : degree.member}: ${degree.via}`).join("\n"))}">${ORDINAL[closest.degree] || ""}</span>`
      : "";
    const url = /^https:\/\/www\.linkedin\.com\//.test(person.profile_url || "") ? person.profile_url : "";
    const link = url ? `<a class="lead-in-link" href="${escape(url)}" target="_blank" rel="noopener noreferrer" aria-label="${escape(person.name || "This lead")} on LinkedIn">LinkedIn ↗</a>` : "";
    return `<span class="lead-title-marks">${link}${badge}</span>`;
  }

  // Their status as the circle the Leads table uses, left of the name. The circle is the
  // control: a select sits over it, so a click opens the statuses.
  function statusHtml() {
    const card = pane.card;
    if (!card) return "";
    const closing = pane.closing;
    const chosen = closing ? `closed:${closing.reason}` : card.status === "closed" ? `closed:${card.close_reason}` : card.status;
    const choices = STATUS_CHOICES.some(([key]) => key === chosen) ? STATUS_CHOICES : [...STATUS_CHOICES, [chosen, statusText(card.status, card.close_reason)]];
    const label = statusText(closing ? "closed" : card.status, closing ? closing.reason : card.close_reason);
    const by = card.status_by && !closing ? ` · ${card.status_by}, ${day(card.status_at)}` : "";
    return `<span class="lead-name-status" title="${escape(`${label}${by}`)}">${statusDot(closing ? "closed" : card.status)}<select data-lead-status aria-label="Status: ${escape(label)}" ${pane.saving ? "disabled" : ""}>${choices.map(([key, text]) => `<option value="${key}" ${key === chosen ? "selected" : ""}>${text}</option>`).join("")}</select></span>`;
  }

  // The header's close: the reason a lead was closed, or the form that asks it. Their campaign
  // is a pill on the chips row below (Paper frame 5). Who knows them is the degree's hover, and where they
  // came from the timeline's last line, so neither repeats here.
  function headHtml() {
    const card = pane.card;
    if (!card) return `<p class="leads-quiet">${escape(pane.error || "Loading…")}</p>`;
    const closing = pane.closing;
    return `${closing ? closeFormHtml(closing, "Close lead", pane.saving) : ""}
      ${card.status_note && !closing ? `<p class="lead-status-note">${escape(card.status_note)}</p>` : ""}`;
  }

  // "Add to campaign", dashed, for an open lead in none; the campaign's name once they are in
  // one. The campaign select sits over the pill, so a click opens the campaigns and "No
  // campaign" takes them out.
  function campaignPillHtml() {
    const card = pane.card;
    const campaign = card.campaign;
    const inOne = campaign?.in_it ? campaign.id : null;
    const name = inOne ? campaign.name : "Add to campaign";
    const title = inOne ? `In ${campaign.name}${campaign.sender ? `, sent from ${campaign.sender}’s LinkedIn` : ""}` : "";
    if (card.status !== "open") {
      return inOne ? `<p class="lead-campaign-pill is-in" title="${escape(title)}">${MEGAPHONE}<span>${escape(name)}</span></p>` : "";
    }
    return `<p class="lead-campaign-pill ${inOne ? "is-in" : ""}" ${title ? `title="${escape(title)}"` : ""}>${MEGAPHONE}<span>${escape(name)}</span>${campaignSelect(card.campaigns, inOne, `data-lead-campaign ${pane.saving ? "disabled" : ""}`, inOne ? `Campaign: ${campaign.name}` : "Add to campaign")}</p>`;
  }

  // The words of a message they were sent or wrote back, for its line in the timeline: the
  // campaign's message nearest that moment, from the same side.
  function messageFor(event) {
    if (event.kind !== "messaged" && event.kind !== "replied") return "";
    const at = new Date(event.at).getTime();
    const ours = event.kind === "messaged";
    let best = null;
    for (const message of pane.card?.campaign?.messages || []) {
      if (message.planned || Boolean(message.ours) !== ours || !message.at) continue;
      const gap = Math.abs(new Date(message.at).getTime() - at);
      if (gap <= 36 * 3600 * 1000 && (!best || gap < best.gap)) best = { gap, body: message.body };
    }
    return best?.body || "";
  }

  // The campaign's next message, while one is planned: the first after the request is accepted,
  // or a follow-up, with the day it is due when Tin knows it.
  function plannedMessage() {
    const campaign = pane.card?.campaign;
    if (!campaign?.in_it) return null;
    const next = (campaign.messages || []).find((message) => message.planned);
    if (!next) return null;
    const sent = campaign.messages.filter((message) => message.ours && !message.planned).length;
    const step = (campaign.steps || []).find((item) => item.planned && item.at);
    return { what: sent ? "Follow-up message" : "Message after accept", at: next.at || step?.at || null, body: next.body || "" };
  }

  // The timeline's last line: how they came into Tin ("Added by import").
  function addedText(added) {
    const source = (pane.card?.source || "").trim();
    if (!source) return added?.by ? `Added by ${added.by}` : "Added";
    if (source.toLowerCase() === "added") return "Added by a teammate";
    if (source.toLowerCase() === "import") return "Added by import";
    return `Added from ${source.toLowerCase()}`;
  }

  // How one of their visits arrived, from the card: the visit at the same moment.
  function visitSource(event) {
    const at = new Date(event.at).getTime();
    return (pane.card?.visit_sources || []).find((visit) => new Date(visit.at).getTime() === at)?.source || "";
  }

  function bindPane(panel) {
    panel.querySelector("[data-lead-status]")?.addEventListener("change", (event) => {
      const [status, reason] = event.target.value.split(":");
      // Closing asks why first; the other statuses change at once.
      if (status === "closed") {
        pane.closing = { reason, note: "" };
        window.TinPeople.refreshPanel();
        document.querySelector("#person-panel [data-close-note]")?.focus();
        return;
      }
      pane.closing = null;
      changeOpen({ status }, `Set to ${statusText(status).toLowerCase()}.`);
    });
    if (pane.closing) {
      const closing = pane.closing;
      bindCloseForm(panel, closing, (note) => {
        pane.closing = null;
        changeOpen({ status: "closed", close_reason: closing.reason, ...(note ? { note } : {}) }, `Set to ${statusText("closed", closing.reason).toLowerCase()}.`);
      }, () => {
        pane.closing = null;
        window.TinPeople.refreshPanel();
      });
    }
    panel.querySelector("[data-lead-campaign]")?.addEventListener("change", (event) => {
      changeOpen({ campaign: event.target.value }, event.target.value === "none" ? "Taken out of the campaign." : "Added to the campaign.");
    });
  }

  async function changeOpen(body, done) {
    const opened = pane;
    if (!opened || opened.saving) return;
    opened.saving = true;
    window.TinPeople.refreshPanel();
    try {
      const answer = await opened.host.api(`${base(opened.host.projectId)}/leads`, { method: "PATCH", body: JSON.stringify({ people: [opened.id], ...body }) });
      opened.host.toast?.(outcomeText(answer, done));
    } catch (error) {
      opened.host.toast?.(error.message);
    }
    opened.saving = false;
    if (pane !== opened) return;
    await loadCard();
    opened.host.changed?.();
  }

  return { mount, close, openLead, closeLead, senderChip, statusDot, statusText, linkedIn, day, ago, headIcon, companyTitle, fitBar };
})();
