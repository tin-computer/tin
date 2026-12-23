"use strict";

// Campaigns (Paper "Leads + Campaigns · round 2", boards 3 to 8): each campaign with its
// sender, how many of its people it sent to and how many accepted and replied; and one
// campaign at /campaigns/<id> with its people, its sequence and its replies. A lead opens the
// same panel as in Leads. A campaign that runs from a People tag (outreach.linkedin_campaign)
// is listed too: its tag picks its people and its run holds its note, so here it is read-only.
window.TinCampaigns = (() => {
  const STATUS = { active: "Active", paused: "Paused", finished: "Finished" };
  const ORDINAL = { 1: "1st", 2: "2nd", 3: "3rd" };
  const STATE = { queued: ["Queued", 1], sent: ["Sent", 2], followed_up: ["Followed up", 3], replied: ["Replied", 4] };
  const STEP = { connection_request: "Connection request", message_after_accept: "Message after accept", follow_up: "Follow-up" };
  const VARIABLE = { first_name: "First name", company: "Their company", title: "Their title", mutual_name: "A mutual connection" };
  const WAITS = { message_after_accept: [0, 1, 2, 3, 5, 7], follow_up: [2, 3, 5, 7, 10, 14] };
  const SEARCH = '<svg aria-hidden="true" viewBox="0 0 13 13"><circle cx="5.5" cy="5.5" r="4" /><path d="M8.5 8.5L12 12" /></svg>';
  const CHEVRON = '<svg class="leads-chevron" aria-hidden="true" viewBox="0 0 10 6"><path d="M1 1l4 4 4-4" /></svg>';
  const BACK = '<svg aria-hidden="true" viewBox="0 0 6 10"><path d="M5 1 1 5l4 4" /></svg>';
  const OUT = '<svg aria-hidden="true" viewBox="0 0 10 10"><path d="M3 2h5v5M8 2 2.5 7.5" /></svg>';
  const SORT = '<svg class="leads-sort" aria-hidden="true" viewBox="0 0 8 12"><path class="is-up" d="M1 4.5 4 1.5l3 3" /><path class="is-down" d="M1 7.5l3 3 3-3" /></svg>';
  const TRASH = '<svg aria-hidden="true" viewBox="0 0 14 14"><path d="M2.5 4h9M5.5 4V2.5h3V4M3.5 4l.6 7.5h5.8L10.5 4M6 6.2v3.4M8 6.2v3.4" /></svg>';
  // A sequence's first step on the list: a connection request, one with a note, or a message.
  const CONNECT = '<svg aria-hidden="true" viewBox="0 0 16 14"><circle cx="6" cy="4.5" r="2.6" /><path d="M1.5 12.5c0-2.6 2-4.4 4.5-4.4s4.5 1.8 4.5 4.4M13 3.5v4M11 5.5h4" /></svg>';
  const CONNECT_NOTE = '<svg aria-hidden="true" viewBox="0 0 18 14"><circle cx="6" cy="4.5" r="2.6" /><path d="M1.5 12.5c0-2.6 2-4.4 4.5-4.4s4.5 1.8 4.5 4.4M13 1.5v3M11.5 3h3" /><path class="is-fill" d="M11.5 7.5h5.5v3.6h-2.6l-1.6 1.4v-1.4h-1.3z" /></svg>';
  const MESSAGE = '<svg aria-hidden="true" viewBox="0 0 14 14"><path d="M2 2.5h10v7H6.5L3.5 12V9.5H2z" /></svg>';
  const DOTS = '<svg aria-hidden="true" viewBox="0 0 14 4"><circle cx="2" cy="2" r="1.2" /><circle cx="7" cy="2" r="1.2" /><circle cx="12" cy="2" r="1.2" /></svg>';

  let view = null;

  const escape = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const base = () => `/api/projects/${encodeURIComponent(view.projectId)}/campaigns`;
  // The acceptance rate with the counts it was worked out from, which leave out requests too
  // new to have an answer; "too early" while all of them are (outreach_numbers.acceptance).
  function rateHtml(campaign) {
    if (campaign.accepted == null) return "<code>–</code>";
    const found = campaign.acceptance;
    if (!found) return '<span class="leads-quiet-cell" title="Counted once a request is 7 days old">too early</span>';
    return `<code title="Of the requests sent at least 7 days ago">${Math.round(found.rate * 100)}% (${found.count} of ${found.of})</code>`;
  }
  const leads = () => window.TinLeads;

  function route() {
    const match = window.location.pathname.match(/^\/campaigns\/([0-9a-f-]{36})$/);
    const tab = new URLSearchParams(window.location.search).get("tab");
    return { id: match ? match[1] : null, tab: ["sequence", "replies"].includes(tab) ? tab : "people" };
  }

  function mount(main, options) {
    const fresh = !view || view.projectId !== options.projectId;
    if (fresh) {
      close();
      view = {
        ...options, list: null, senders: [], error: null, query: "", sender: "", sort: null, creating: null,
        id: null, campaign: null, detailError: null, tab: "people", draft: null, dirty: false, saving: false,
        preview: null, previewFor: "", previewNobody: false, previewTried: false, menu: null, renaming: null, confirming: null, request: 0,
        peopleSort: null, repliesSort: null, describing: null,
      };
    } else {
      Object.assign(view, options);
    }
    view.main = main;
    view.active = true;
    const at = route();
    const moved = view.id !== at.id;
    view.tab = at.tab;
    if (moved) {
      leads().closeLead("campaigns");
      Object.assign(view, { id: at.id, campaign: null, detailError: null, draft: null, dirty: false, preview: null, previewFor: "", previewNobody: false, previewTried: false, menu: null, renaming: null, confirming: null, peopleSort: null, repliesSort: null, describing: null });
    }
    // The app mounts the view again whenever its own state moves: what is on screen stays
    // (a step being written, an open menu) unless the page changed.
    if (fresh || moved || !main.querySelector(".campaigns-view") || main.dataset.campaignsAt !== at.id + at.tab) render();
    main.dataset.campaignsAt = at.id + at.tab;
    if (view.id) loadCampaign();
    else loadList();
  }

  function close() {
    if (view) view.active = false;
    window.TinLeads?.closeLead("campaigns");
    document.removeEventListener("pointerdown", outside, true);
  }

  function outside(event) {
    if (!view?.active || !view.menu || event.target.closest(".leads-menu-anchor")) return;
    view.menu = null;
    render();
  }

  async function loadList() {
    const current = view;
    try {
      const listed = await current.api(base());
      if (view !== current) return;
      const same = current.list && JSON.stringify(current.list) === JSON.stringify(listed.campaigns);
      current.senders = listed.senders;
      current.error = null;
      if (same) return;
      current.list = listed.campaigns;
    } catch (error) {
      if (view !== current) return;
      current.error = error.message;
    }
    if (current.active && !current.id) render();
  }

  async function loadCampaign() {
    const current = view;
    const id = current.id;
    const request = ++current.request;
    try {
      const campaign = await current.api(`${base()}/${encodeURIComponent(id)}`);
      if (view !== current || current.id !== id || request !== current.request) return;
      if (current.campaign && !current.detailError && JSON.stringify(current.campaign) === JSON.stringify(campaign)) return;
      take(campaign);
    } catch (error) {
      if (view !== current || current.id !== id || request !== current.request) return;
      current.detailError = error.message;
    }
    if (current.active) render();
  }

  // The campaign as the server has it. Steps being edited stay as written.
  function take(campaign) {
    view.campaign = campaign;
    view.detailError = null;
    if (!view.dirty) view.draft = campaign.steps.map((step) => ({ kind: step.kind, delay_days: step.delay_days, body: step.body || "" }));
  }

  function dot(status) {
    return `<span class="campaign-dot is-${escape(status)}" title="${escape(STATUS[status] || "")}" aria-hidden="true"></span>`;
  }

  function render() {
    document.removeEventListener("pointerdown", outside, true);
    document.addEventListener("pointerdown", outside, true);
    if (view.id) renderCampaign();
    else renderList();
  }

  // The list.

  // The sequence as icons: its first step, then "+2" for the steps after it.
  function sequenceCell(shape) {
    if (!shape || (!shape.request && !shape.messages)) return "";
    const after = shape.request ? shape.messages : shape.messages - 1;
    const first = shape.request ? (shape.note ? "Connect with a note" : "Connect, no note") : "A message";
    const words = after ? `${first}, then ${after} message${after === 1 ? "" : "s"}` : first;
    const icon = shape.request ? (shape.note ? CONNECT_NOTE : CONNECT) : MESSAGE;
    return `<span class="campaign-sequence-icons" role="img" aria-label="${escape(words)}" title="${escape(words)}">${icon}${after ? `<b>+${after}</b>` : ""}</span>`;
  }

  const SORTS = {
    name: (a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base", numeric: true }),
    sender: (a, b) => a.sender.localeCompare(b.sender),
    sent: (a, b) => a.sent - b.sent,
    accepted: (a, b) => (a.accepted ?? -1) - (b.accepted ?? -1),
    rate: (a, b) => (a.acceptance?.rate ?? -1) - (b.acceptance?.rate ?? -1),
    replied: (a, b) => a.replied - b.replied,
  };

  // A column heading that sorts: `table` names whose rows (the list, a campaign's people or
  // its replies).
  function heading(key, label, table = "sort") {
    const sort = view[table];
    const active = sort?.key === key;
    const direction = active ? (sort.descending ? "descending" : "ascending") : "none";
    return `<th class="is-${key}" scope="col" aria-sort="${direction}"><button type="button" data-sort="${key}" data-sort-table="${table}" class="${active ? `is-${direction}` : ""}">${leads().headIcon(key)}${label}${SORT}</button></th>`;
  }

  // First press sorts the way the column reads best, the second turns it, the third lets go.
  function bindSorts(root, wordy) {
    root.querySelectorAll("[data-sort]").forEach((button) => button.addEventListener("click", () => {
      const key = button.dataset.sort;
      const table = button.dataset.sortTable;
      const first = !wordy.includes(key);
      const sort = view[table];
      if (sort?.key !== key) view[table] = { key, descending: first };
      else if (sort.descending === first) view[table] = { key, descending: !first };
      else view[table] = null;
      render();
    }));
  }

  function sorted(rows, sorts, sort) {
    if (!sort) return rows;
    const ordered = [...rows].sort(sorts[sort.key]);
    return sort.descending ? ordered.reverse() : ordered;
  }

  // What a campaign's menu does, on its page and on its row of the list alike: rename it,
  // pause or resume it, delete it (asked first). A tag campaign can only be renamed.

  function campaignOf(id) {
    if (view.campaign?.id === id) return view.campaign;
    return (view.list || []).find((item) => item.id === id) || null;
  }

  function menuHtml(campaign) {
    if (view.menu !== `campaign:${campaign.id}`) return "";
    const id = escape(campaign.id);
    const item = (text, attribute, danger = false) => `<button class="leads-menu-item ${danger ? "is-danger" : ""}" type="button" role="menuitem" ${attribute}>${text}</button>`;
    // A paused campaign resumes, and so does one that finished.
    const next = campaign.status === "active" ? "paused" : "active";
    return `<div class="leads-menu is-right" role="menu" aria-label="${escape(campaign.name)}">
      ${item("Rename", `data-rename="${id}"`)}
      ${item(next === "paused" ? "Pause" : "Resume", `data-status="${next}" data-id="${id}"`)}
      ${item("Delete", `data-delete="${id}"`, true)}
    </div>`;
  }

  function renameHtml() {
    return `<form class="campaign-rename" data-rename-form data-stop><input type="text" maxlength="80" required aria-label="Campaign name" value="${escape(view.renaming.name)}" /><button class="campaign-primary" type="submit">Save</button><button class="leads-text-button" type="button" data-rename-cancel>Cancel</button></form>`;
  }

  function confirmHtml() {
    const campaign = view.confirming && campaignOf(view.confirming);
    if (!campaign) return "";
    return `<div class="campaign-confirm" role="alertdialog" aria-label="Delete this campaign"><p>Delete ${escape(campaign.name)}? Its ${campaign.people} ${campaign.people === 1 ? "person leaves" : "people leave"} it. What it already sent stays on their timelines.</p><button class="leads-text-button" type="button" data-delete-cancel>Keep it</button><button class="campaign-danger" type="button" data-delete-confirm>Delete campaign</button></div>`;
  }

  function bindActions(main) {
    const on = (selector, type, handler) => main.querySelectorAll(selector).forEach((node) => node.addEventListener(type, (event) => handler(node, event)));
    on("[data-menu]", "click", (button) => {
      view.menu = view.menu === button.dataset.menu ? null : button.dataset.menu;
      render();
      view.main.querySelector(".leads-menu .leads-menu-item")?.focus();
    });
    on(".leads-menu", "keydown", (menu, event) => {
      if (event.key !== "Escape") return;
      const opener = view.menu;
      view.menu = null;
      render();
      view.main.querySelector(`[data-menu="${opener}"]`)?.focus();
    });
    on("[data-rename]", "click", (button) => {
      const campaign = campaignOf(button.dataset.rename);
      Object.assign(view, { menu: null, renaming: campaign ? { id: campaign.id, name: campaign.name } : null });
      render();
      view.main.querySelector("[data-rename-form] input")?.select();
    });
    on("[data-rename-cancel]", "click", () => {
      view.renaming = null;
      render();
    });
    on("[data-rename-form] input", "input", (input) => {
      view.renaming.name = input.value;
    });
    on("[data-rename-form] input", "keydown", (input, event) => {
      if (event.key !== "Escape") return;
      view.renaming = null;
      render();
    });
    on("[data-rename-form]", "submit", (form, event) => {
      event.preventDefault();
      update(view.renaming.id, { name: form.querySelector("input").value }, "Renamed.");
    });
    on("[data-status]", "click", (button) => {
      view.menu = null;
      // Resuming says so when nothing will go out anyway, and why.
      update(button.dataset.id, { status: button.dataset.status }, button.dataset.status === "active" ? (campaign) => ["Campaign resumed.", heldText(campaign) && `${heldText(campaign).text}.`].filter(Boolean).join(" ") : "Campaign paused.");
    });
    on("[data-delete]", "click", (button) => {
      Object.assign(view, { menu: null, confirming: button.dataset.delete });
      render();
      view.main.querySelector("[data-delete-cancel]")?.focus();
    });
    on("[data-delete-cancel]", "click", () => {
      view.confirming = null;
      render();
    });
    on("[data-delete-confirm]", "click", () => remove(view.confirming));
  }

  // A sender by first name; with the LinkedIn account they connected when a teammate who can
  // send has the same first name, so two of them never read alike.
  function senderName(id, name) {
    const mine = view.senders.find((sender) => sender.id === id);
    const alike = view.senders.filter((sender) => sender.name === name).length > 1;
    return mine?.linkedin && alike && mine.linkedin !== name ? `${name} · ${mine.linkedin}` : name;
  }

  function createHtml() {
    const creating = view.creating;
    if (!creating) return "";
    return `<form class="campaign-create" data-create>
      <label><span>Name</span><input name="name" type="text" maxlength="80" required value="${escape(creating.name)}" placeholder="Post engager follow-up" /></label>
      <label><span>Sends from</span><span class="leads-select"><select name="sender">${view.senders.map((sender) => `<option value="${escape(sender.id)}" ${sender.id === creating.sender ? "selected" : ""}>${escape(senderName(sender.id, sender.name))}${sender.you ? " (you)" : ""}</option>`).join("")}</select>${CHEVRON}</span></label>
      <span class="header-spacer"></span>
      ${creating.error || !view.senders.length ? `<p class="leads-quiet">${escape(creating.error || "Nobody has connected their LinkedIn to this project yet. Connect it in Integrations first.")}</p>` : ""}
      <button class="leads-text-button" type="button" data-create-cancel>Cancel</button>
      <button class="campaign-primary" type="submit" ${creating.saving || !view.senders.length ? "disabled" : ""}>${creating.saving ? "Creating…" : "Create"}</button>
    </form>`;
  }

  // Requests a day: the sender's cap, or for an active campaign that nothing goes out and why.
  function dailyCell(item) {
    const held = item.status === "active" ? heldText(item) : null;
    if (held) return `<span class="leads-quiet-cell" title="${escape(`${held.text}. ${held.how}`)}">Nothing goes out</span>`;
    return item.sequence?.request && item.daily_cap ? `<code title="${escape(`${item.sender}’s daily cap on connection requests, shared by all their campaigns`)}">${item.daily_cap}</code>` : "";
  }

  function renderList() {
    const list = view.list;
    const words = view.query.trim().toLowerCase();
    let rows = (list || []).filter((item) => (!view.sender || item.sender_id === view.sender) && (!words || item.name.toLowerCase().includes(words)));
    rows = sorted(rows, SORTS, view.sort);
    let body;
    if (!list) body = `<p class="leads-quiet">${escape(view.error || "Loading…")}</p>`;
    else if (!list.length && !view.creating) {
      body = `<div class="leads-empty"><h2>No campaigns yet</h2><p>A campaign sends a few steps from one teammate’s LinkedIn to the leads you put in it: a connection request, a message once they accept, a follow-up if they stay quiet.</p><button class="campaign-primary" type="button" data-new>New campaign</button></div>`;
    } else if (!rows.length) body = list.length ? '<p class="leads-quiet">No campaign matches.</p>' : "";
    else {
      body = `${confirmHtml()}<div class="leads-grid ${view.menu ? "has-menu" : ""}"><table class="leads-table campaigns-table">
        <thead><tr>${heading("name", "Campaign")}<th class="is-sequence" scope="col"><span class="leads-head">${leads().headIcon("sequence")}Sequence</span></th>${heading("sender", "Sender")}<th class="is-daily" scope="col"><span class="leads-head">${leads().headIcon("daily")}Requests a day</span></th>${heading("sent", "Sent")}${heading("accepted", "Accepted")}${heading("rate", "Acceptance rate")}${heading("replied", "Replied")}<th class="is-more" scope="col" aria-label="Rename, pause or delete"></th></tr></thead>
        <tbody>${rows.map((item) => `<tr data-campaign="${escape(item.id)}" tabindex="0">
          <td class="is-name">${view.renaming?.id === item.id ? renameHtml() : `<span class="lead-name">${dot(item.status)}<span class="lead-clip" title="${escape(STATUS[item.status] || "")}">${escape(item.name)}</span></span>`}</td>
          <td class="is-sequence">${sequenceCell(item.sequence)}</td>
          <td class="is-sender">${leads().senderChip(item.sender)}</td>
          <td class="is-daily">${dailyCell(item)}</td>
          <td class="is-sent">${item.people ? `<span class="campaign-reach"><span class="campaign-bar"><span style="width:${Math.min(100, Math.round((item.sent / item.people) * 100))}%"></span></span><code>${item.sent} of ${item.people}</code></span>` : '<span class="leads-quiet-cell">No people yet</span>'}</td>
          <td class="is-accepted"><code>${item.accepted ?? "–"}</code></td>
          <td class="is-rate">${rateHtml(item)}</td>
          <td class="is-replied"><code>${item.reply ? `${item.reply.count} of ${item.reply.of}` : "–"}</code></td>
          <td class="is-more"><span class="leads-menu-anchor" data-stop><button class="campaign-icon is-dots" type="button" data-menu="campaign:${escape(item.id)}" aria-haspopup="menu" aria-expanded="${view.menu === `campaign:${item.id}`}" aria-label="More for ${escape(item.name)}">${DOTS}</button>${menuHtml(item)}</span></td>
        </tr>`).join("")}</tbody>
      </table></div>`;
    }
    const senders = [...new Map((list || []).map((item) => [item.sender_id, item.sender])).entries()];
    view.main.innerHTML = `<section class="product-view workspace-view leads-view campaigns-view">
      <header class="workspace-header system-header"><h1>Campaigns</h1></header>
      ${list?.length || view.creating ? `<div class="leads-bar">
        <label class="leads-search">${SEARCH}<input id="campaigns-search" type="search" aria-label="Search campaigns" placeholder="Search campaigns" value="${escape(view.query)}" /></label>
        <span class="leads-select is-pill"><select data-sender aria-label="Sender"><option value="">Sender: all</option>${senders.map(([id, name]) => `<option value="${escape(id)}" ${id === view.sender ? "selected" : ""}>Sender: ${escape(senderName(id, name))}</option>`).join("")}</select>${CHEVRON}</span>
        <span class="header-spacer"></span>
        ${view.creating ? "" : '<button class="campaign-primary" type="button" data-new>New campaign</button>'}
      </div>` : ""}
      ${createHtml()}
      <div class="leads-body">${body}</div>
    </section>`;
    bindList();
  }

  function bindList() {
    const main = view.main;
    const search = main.querySelector("#campaigns-search");
    search?.addEventListener("input", () => {
      view.query = search.value;
      const at = search.selectionStart;
      renderList();
      const again = view.main.querySelector("#campaigns-search");
      again?.focus();
      again?.setSelectionRange(at, at);
    });
    main.querySelector("[data-sender]")?.addEventListener("change", (event) => {
      view.sender = event.target.value;
      renderList();
    });
    main.querySelectorAll("[data-new]").forEach((button) => button.addEventListener("click", () => {
      const me = view.senders.find((sender) => sender.you) || view.senders[0];
      view.creating = { name: "", sender: me?.id || "", error: null, saving: false };
      renderList();
      view.main.querySelector("[data-create] input")?.focus();
    }));
    main.querySelector("[data-create-cancel]")?.addEventListener("click", () => {
      view.creating = null;
      renderList();
    });
    main.querySelector("[data-create]")?.addEventListener("submit", create);
    main.querySelector("[data-create] input")?.addEventListener("input", (event) => {
      view.creating.name = event.target.value;
    });
    bindSorts(main, ["name", "sender"]);
    bindActions(main);
    main.querySelectorAll("tr[data-campaign]").forEach((tr) => {
      tr.addEventListener("click", (event) => {
        if (event.target.closest("[data-stop]")) return;
        view.go(`campaigns/${tr.dataset.campaign}`);
      });
      tr.addEventListener("keydown", (event) => event.key === "Enter" && event.target === tr && view.go(`campaigns/${tr.dataset.campaign}`));
    });
  }

  async function create(event) {
    event.preventDefault();
    const current = view;
    const form = new FormData(event.target);
    const creating = current.creating;
    Object.assign(creating, { name: String(form.get("name") || ""), sender: String(form.get("sender") || ""), saving: true, error: null });
    renderList();
    try {
      const made = await current.api(base(), { method: "POST", body: JSON.stringify({ name: creating.name, sender: creating.sender }) });
      if (view !== current) return;
      current.creating = null;
      current.list = null;
      // A new campaign opens on its sequence: that comes first.
      current.go(`campaigns/${made.id}?tab=sequence`);
    } catch (error) {
      if (view !== current) return;
      Object.assign(creating, { saving: false, error: error.message });
      renderList();
    }
  }

  // One campaign.

  // The campaign's line: how many it sent, accepted and replied, then the one fact about
  // sending that changes: the pace and the day the last request goes, or why nothing goes out.
  function numbersHtml(campaign) {
    const parts = [`<code>${campaign.sent} of ${campaign.people}</code> sent`];
    if (campaign.accepted != null) parts.push(`<code>${campaign.accepted}</code> accepted`, `acceptance rate ${rateHtml(campaign)}`);
    if (campaign.reply) parts.push(`<code title="Of the people who could write back: they accepted, or were connected already">${campaign.reply.count} of ${campaign.reply.of}</code> replied`);
    const sending = sendingText(campaign);
    if (sending) parts.push(sending);
    if (campaign.tag) parts.push(`takes everyone tagged “${escape(campaign.tag)}”`);
    if (campaign.rule_words) parts.push(escape(campaign.rule_words.charAt(0).toLowerCase() + campaign.rule_words.slice(1)));
    return `<p class="campaign-numbers">${parts.map((part) => `<span>${part}</span>`).join("")}</p>`;
  }

  // Why nothing goes out from the campaign whatever its own status, and how to change that;
  // null while its sender's daily run and LinkedIn sending are on. Plain text: the caller escapes it.
  function heldText(campaign) {
    const run = campaign.daily_run;
    const sender = campaign.sender;
    // The viewer with no first name on their account reads "You": "your daily run", not "You’s".
    const you = sender === "You";
    const whose = you ? "your" : `${sender}’s`;
    // An answer that doesn't say (an older server's list) isn't a campaign with no run.
    if (run === undefined) return null;
    if (!run) return { text: `Nothing goes out: ${you ? "you have" : `${sender} has`} no daily campaigns run`, how: `In System, add “Run your LinkedIn campaigns” with ${you ? "you" : sender} as the account and a daily schedule.` };
    if (run.status !== "active" || !run.scheduled) return { text: `Nothing goes out: ${whose} daily run ${run.status === "paused" ? "is paused" : run.scheduled ? "isn’t running" : "has no schedule"}`, how: `In System, open ${whose} “Run your LinkedIn campaigns” and ${run.status === "paused" ? "resume it" : "give it a daily schedule"}.` };
    if (campaign.sending_off) return { text: `Nothing goes out: ${whose} LinkedIn sending is off`, how: `${you ? "Turn it on" : `${sender} turns it on`} in Integrations, on the LinkedIn card: “Send connection requests”.` };
    return null;
  }

  function sendingText(campaign) {
    const run = campaign.daily_run;
    const sender = escape(campaign.sender);
    const held = heldText(campaign);
    if (held) return `<span title="${escape(held.how)}">${escape(held.text)}</span>`;
    if (campaign.status !== "active") return "";
    const pace = campaign.pace;
    if (!pace) return run.next_run_at ? `next run ${escape(leads().day(run.next_run_at))}` : "";
    if (!pace.waiting) return `next run ${escape(leads().day(pace.from))}`;
    const title = `At ${sender}’s daily cap. The run can send fewer when the week’s target or ${sender}’s other campaigns take the room.`;
    return `<span title="${escape(title)}">${pace.daily} a day from ${escape(leads().day(pace.from))}</span>${pace.ends ? ` · ends ${escape(leads().day(pace.ends))}` : ""}`;
  }

  // Whoever made the campaign writes its context here: only the words, saved on leaving the box.
  // The description box is as tall as its text, so the whole of it reads without a scrollbar
  // (Paper frame 2). Wrapped lines count, not only line breaks.
  function fitHeight(box) {
    box.style.height = "auto";
    box.style.height = `${box.scrollHeight + box.offsetHeight - box.clientHeight}px`;
  }

  function descriptionHtml(campaign) {
    const value = view.describing ?? campaign.description ?? "";
    return `<textarea class="campaign-description" data-description rows="1" maxlength="2000" aria-label="Description" placeholder="Add a description">${escape(value)}</textarea>`;
  }

  const text = (a, b) => (a || "").localeCompare(b || "", undefined, { sensitivity: "base", numeric: true });
  const time = (value) => (value ? new Date(value).getTime() || 0 : 0);
  // A campaign's people and replies sort in the browser: the page holds them all.
  const PEOPLE_SORTS = {
    order: (a, b) => (a.order ?? Infinity) - (b.order ?? Infinity),
    lead: (a, b) => text(a.name, b.name),
    company: (a, b) => text(a.company, b.company),
    fit: (a, b) => (a.fit ?? -1) - (b.fit ?? -1),
    state: (a, b) => (STATE[a.state] || STATE.queued)[1] - (STATE[b.state] || STATE.queued)[1] || time(a.state_at) - time(b.state_at),
    date: (a, b) => time(a.state_at) - time(b.state_at),
  };
  const REPLY_SORTS = {
    lead: (a, b) => text(a.name, b.name),
    reply: (a, b) => text(a.reply, b.reply),
    date: (a, b) => time(a.replied_at) - time(b.replied_at),
    status: (a, b) => text(leads().statusText(a.status, a.close_reason), leads().statusText(b.status, b.close_reason)),
  };

  // The lead's degree with the campaign's sender, and who they know in common on hover; a
  // teammate's degree where Tin never read the sender's.
  function degreeHtml(lead, campaign) {
    if (!lead.degree) return "";
    const whose = lead.degree_of || campaign.sender;
    return `<span class="lead-degree" title="${escape(`${whose}: ${lead.via || ORDINAL[lead.degree]}`)}">${ORDINAL[lead.degree] || ""}</span>`;
  }


  function peopleHtml(campaign) {
    if (!campaign.leads.length) {
      return `<div class="leads-empty"><h2>Nobody in this campaign yet</h2><p>${campaign.rule_words ? "Nobody has matched its rule yet. You can add leads from the Leads list too." : campaign.tag ? "Its tag has nobody Tin has asked yet. You can add leads from the Leads list too." : "Add leads from the Leads list: pick this campaign in a lead’s row, or tick several and set their campaign."}</p>${campaign.tag ? "" : '<button class="leads-pill" type="button" data-open-leads>Open Leads</button>'}</div>`;
    }
    const opened = window.TinPeople.openId();
    const h = (key, label) => heading(key, label, "peopleSort");
    return `<div class="leads-grid"><table class="leads-table campaign-people">
      <thead><tr>${h("order", "#")}${h("lead", "Lead")}${h("company", "Company, title")}${h("fit", "Fit")}${h("state", "Status")}</tr></thead>
      <tbody>${sorted(campaign.leads, PEOPLE_SORTS, view.peopleSort).map((lead) => {
        const [word, filled] = STATE[lead.state] || STATE.queued;
        const ended = !lead.in_it;
        const label = ended && lead.state !== "replied" ? lead.left || leads().statusText(lead.status, lead.close_reason) : word;
        return `<tr data-person="${escape(lead.id)}" tabindex="0" class="${opened === lead.id ? "is-selected" : ""}">
          <td class="is-order">${lead.order ? `<span class="lead-mono" title="${escape(`Number ${lead.order} in the order ${campaign.sender}’s daily run takes them`)}">${lead.order}</span>` : ""}</td>
          <td class="is-lead"><span class="lead-name"><span class="lead-clip">${escape(lead.name || "Unnamed")}</span>${leads().linkedIn(lead.profile_url, lead.name)}${degreeHtml(lead, campaign)}</span></td>
          <td class="is-company">${leads().companyTitle(lead)}</td>
          <td class="is-fit">${leads().fitBar(lead.fit)}</td>
          <td class="is-state"><span class="campaign-state ${lead.state === "replied" ? "is-replied" : ""}" title="${escape(`${label} · ${leads().day(lead.state_at)}`)}"><span class="campaign-segments" aria-hidden="true">${[1, 2, 3, 4].map((n) => `<i class="${n <= filled ? "is-on" : ""}"></i>`).join("")}</span>${escape(label)}</span></td>
        </tr>`;
      }).join("")}</tbody>
    </table></div>`;
  }

  function waitSelect(step, index, locked) {
    const options = [...new Set([...WAITS[step.kind], step.delay_days].filter((days) => Number.isInteger(days)))].sort((a, b) => a - b);
    const text = (days) => (step.kind === "follow_up" ? `${days} days after, if no reply` : days === 0 ? "Right after accept" : `${days} day${days === 1 ? "" : "s"} after accept`);
    return `<span class="leads-select"><select data-wait="${index}" aria-label="When step ${index + 1} goes out" ${locked ? "disabled" : ""}>${options.map((days) => `<option value="${days}" ${days === step.delay_days ? "selected" : ""}>${text(days)}</option>`).join("")}</select>${CHEVRON}</span>`;
  }

  function stepHtml(step, index, campaign) {
    const locked = false;
    const request = step.kind === "connection_request";
    const filled = view.preview?.steps?.[index];
    const variables = view.menu === `variable:${index}`
      ? `<div class="leads-menu" role="menu" aria-label="Insert variable">${campaign.variables.map((name) => `<button class="leads-menu-item" type="button" role="menuitem" data-variable="${name}" data-step="${index}">${VARIABLE[name] || name}<code>{${name}}</code></button>`).join("")}</div>`
      : "";
    return `<li class="campaign-step">
      <span class="campaign-step-number">${index + 1}</span>
      <div class="campaign-step-body">
        <div class="campaign-step-head">
          <h3>${STEP[step.kind]}</h3>
          ${index ? waitSelect(step, index, locked) : ""}
          <span class="header-spacer"></span>
          ${locked ? "" : `<button class="campaign-icon" type="button" data-drop-step="${index}" aria-label="Remove step ${index + 1}" title="Remove this step">${TRASH}</button>`}
        </div>
        <textarea data-step-body="${index}" rows="${request ? 1 : 3}" maxlength="${request ? 300 : 2000}" aria-label="${STEP[step.kind]} words" placeholder="${request ? "Note (optional)" : "Write the message"}" ${locked ? "readonly" : ""}>${escape(step.body)}</textarea>
        ${locked ? "" : `<span class="leads-menu-anchor"><button class="leads-pill is-small" type="button" data-menu="variable:${index}" aria-haspopup="menu" aria-expanded="${view.menu === `variable:${index}`}"><code>{ }</code>Insert variable${CHEVRON}</button>${variables}</span>`}
        ${filled && filled.body ? `<div class="campaign-preview"><p>${escape(filled.body)}</p>${filled.missing.length ? `<p class="campaign-missing">Tin has no ${filled.missing.map((name) => (VARIABLE[name] || name).toLowerCase()).join(" or ")} for ${escape(view.preview.person?.name || "this lead")}.</p>` : ""}</div>` : ""}
      </div>
    </li>`;
  }

  function sequenceHtml(campaign) {
    const steps = view.draft || [];
    const locked = false;
    const people = view.preview?.people || campaign.leads.filter((lead) => lead.in_it).slice(0, 50);
    const can = [];
    if (!steps.length) can.push(["connection_request", "Connection request"]);
    can.push(["message_after_accept", steps.length ? "Message after accept" : "Message (for people already connected)"]);
    if (steps.length) can.push(["follow_up", "Follow-up"]);
    const add = view.menu === "add"
      ? `<div class="leads-menu is-up" role="menu" aria-label="Add step">${can.map(([kind, label]) => `<button class="leads-menu-item" type="button" role="menuitem" data-add-step="${kind}">${label}</button>`).join("")}</div>`
      : "";
    // Preview as sits beside Save, so the steps start where Replies' table does.
    const previewAs = people.length && steps.length ? `<div class="campaign-preview-as"><span>Preview as</span><span class="leads-select is-pill"><select data-preview-as aria-label="Preview as"><option value="" ${view.previewFor ? "" : "selected"}>Nobody</option>${people.map((lead) => `<option value="${escape(lead.id)}" ${lead.id === view.previewFor ? "selected" : ""}>${escape(lead.name || "Unnamed")}</option>`).join("")}</select>${CHEVRON}</span></div>` : "";
    return `<div class="campaign-sequence">
      ${steps.length ? `<ol class="campaign-steps">${steps.map((step, index) => stepHtml(step, index, campaign)).join("")}</ol>` : '<div class="leads-empty"><h2>No steps yet</h2><p>Start with a connection request, or with a message for people the sender is already connected to.</p></div>'}
      ${view.stepError ? `<p class="campaign-missing">${escape(view.stepError)}</p>` : ""}
      ${locked ? "" : `<div class="campaign-sequence-foot">
        <span class="leads-menu-anchor"><button class="leads-pill" type="button" data-menu="add" aria-haspopup="menu" aria-expanded="${view.menu === "add"}" ${steps.length >= 10 ? "disabled" : ""}>Add step</button>${add}</span>
        <label class="campaign-adapt"><input type="checkbox" data-personalize ${campaign.personalize ? "checked" : ""} />Let Tin adapt each message to the person</label>
        <span class="header-spacer"></span>
        ${previewAs}
        <button class="campaign-primary" type="button" data-save ${view.saving || !view.dirty ? "disabled" : ""}>${view.saving ? "Saving…" : view.dirty ? "Save" : "Saved"}</button>
      </div>`}
    </div>`;
  }

  function repliesHtml(campaign) {
    if (!campaign.replies.length) return '<div class="leads-empty"><h2>No replies yet</h2><p>When someone in this campaign writes back, their reply shows here. Tin reads the sender’s inbox once a day.</p></div>';
    return `<div class="leads-grid"><table class="leads-table campaign-replies">
      <thead><tr>${heading("lead", "Lead", "repliesSort")}${heading("reply", "Reply", "repliesSort")}${heading("date", "Date", "repliesSort")}${heading("status", "Status", "repliesSort")}<th scope="col" class="is-link" aria-label="The thread on LinkedIn"></th></tr></thead>
      <tbody>${sorted(campaign.replies, REPLY_SORTS, view.repliesSort).map((lead) => `<tr data-person="${escape(lead.id)}" tabindex="0">
        <td class="is-lead"><span class="lead-name"><span class="lead-clip">${escape(lead.name || "Unnamed")}</span>${leads().linkedIn(lead.profile_url, lead.name)}${degreeHtml(lead, campaign)}</span></td>
        <td class="is-reply"><span class="lead-clip" title="${escape(lead.reply)}">${escape(lead.reply)}</span></td>
        <td class="is-date"><span class="lead-mono">${escape(leads().day(lead.replied_at))}</span></td>
        <td class="is-status"><span class="lead-name">${leads().statusDot(lead.status)}${escape(leads().statusText(lead.status, lead.close_reason))}</span></td>
        <td class="is-link">${lead.thread_url ? `<a href="${escape(lead.thread_url)}" target="_blank" rel="noopener noreferrer" data-stop>Open in LinkedIn${OUT}</a>` : ""}</td>
      </tr>`).join("")}</tbody>
    </table></div>`;
  }

  function renderCampaign() {
    const campaign = view.campaign;
    const back = `<button class="campaign-back" type="button" data-back>${BACK}Campaigns</button>`;
    if (!campaign) {
      view.main.innerHTML = `<section class="product-view workspace-view leads-view campaigns-view">
        <header class="workspace-header system-header"><h1>Campaigns</h1></header>${back}
        <p class="leads-quiet">${escape(view.detailError || "Loading…")}</p></section>`;
      view.main.querySelector("[data-back]").addEventListener("click", () => view.go("campaigns"));
      return;
    }
    const kept = view.main.querySelector(".campaign-sequence textarea:focus, [data-description]:focus");
    const focus = kept ? { selector: kept.matches("[data-description]") ? "[data-description]" : `[data-step-body="${kept.dataset.stepBody}"]`, start: kept.selectionStart, end: kept.selectionEnd } : null;
    const tab = (key, label, count = "") => `<button class="campaign-tab ${view.tab === key ? "is-active" : ""}" type="button" role="tab" aria-selected="${view.tab === key}" data-tab="${key}">${label}${count ? `<span>${count}</span>` : ""}</button>`;
    const title = view.renaming?.id === campaign.id
      ? renameHtml()
      : `<h2>${dot(campaign.status)}<span title="${escape(STATUS[campaign.status] || "")}">${escape(campaign.name)}</span></h2>${leads().senderChip(campaign.sender)}`;
    const confirm = confirmHtml();
    view.main.innerHTML = `<section class="product-view workspace-view leads-view campaigns-view">
      <header class="workspace-header system-header"><h1>Campaigns</h1></header>
      ${back}
      <div class="campaign-title">${title}<span class="header-spacer"></span>${numbersHtml(campaign)}
        <span class="leads-menu-anchor"><button class="campaign-more" type="button" data-menu="campaign:${escape(campaign.id)}" aria-haspopup="menu" aria-expanded="${view.menu === `campaign:${campaign.id}`}" aria-label="More for this campaign">${DOTS}</button>${menuHtml(campaign)}</span>
      </div>
      ${confirm}
      ${view.detailError ? `<p class="campaign-missing">${escape(view.detailError)}</p>` : ""}
      ${descriptionHtml(campaign)}
      <div class="campaign-tabs" role="tablist">${tab("people", "People")}${tab("sequence", "Sequence")}${tab("replies", "Replies", campaign.replies.length || "")}</div>
      <div class="leads-body">${view.tab === "sequence" ? sequenceHtml(campaign) : view.tab === "replies" ? repliesHtml(campaign) : peopleHtml(campaign)}</div>
    </section>`;
    bindCampaign(campaign);
    const description = view.main.querySelector("[data-description]");
    if (description) fitHeight(description);
    if (focus) {
      const again = view.main.querySelector(focus.selector);
      again?.focus();
      again?.setSelectionRange(focus.start, focus.end);
    }
    previewNext();
  }

  function bindCampaign(campaign) {
    const main = view.main;
    const on = (selector, type, handler) => main.querySelectorAll(selector).forEach((node) => node.addEventListener(type, (event) => handler(node, event)));
    on("[data-back]", "click", () => view.go("campaigns"));
    on("[data-open-leads]", "click", () => view.go("leads"));
    on("[data-tab]", "click", (button) => view.go(`campaigns/${campaign.id}${button.dataset.tab === "people" ? "" : `?tab=${button.dataset.tab}`}`));
    bindActions(main);
    bindSorts(main, ["order", "lead", "company", "reply", "status"]);
    on("tr[data-person]", "click", (tr, event) => {
      if (event.target.closest("[data-stop]")) return;
      openLead(tr.dataset.person);
    });
    on("tr[data-person]", "keydown", (tr, event) => event.key === "Enter" && event.target === tr && openLead(tr.dataset.person));

    // The sequence.
    on("[data-step-body]", "input", (area) => {
      view.draft[Number(area.dataset.stepBody)].body = area.value;
      edited(false);
    });
    on("[data-wait]", "change", (select) => {
      view.draft[Number(select.dataset.wait)].delay_days = Number(select.value);
      edited();
    });
    on("[data-drop-step]", "click", (button) => {
      view.draft.splice(Number(button.dataset.dropStep), 1);
      // Whatever now comes first goes out when the lead joins.
      if (view.draft[0]) {
        if (view.draft[0].kind === "follow_up") view.draft[0].kind = "message_after_accept";
        view.draft[0].delay_days = null;
      }
      edited();
    });
    on("[data-add-step]", "click", (button) => {
      const kind = button.dataset.addStep;
      view.draft.push({ kind, delay_days: view.draft.length ? (kind === "follow_up" ? 5 : 1) : null, body: "" });
      view.menu = null;
      edited();
      const areas = view.main.querySelectorAll("[data-step-body]");
      areas[areas.length - 1]?.focus();
    });
    on("[data-variable]", "click", (button) => {
      const index = Number(button.dataset.step);
      const area = main.querySelector(`[data-step-body="${index}"]`);
      const at = area.selectionStart ?? area.value.length;
      const text = `{${button.dataset.variable}}`;
      view.draft[index].body = `${area.value.slice(0, at)}${text}${area.value.slice(area.selectionEnd ?? at)}`;
      view.menu = null;
      edited();
      const again = view.main.querySelector(`[data-step-body="${index}"]`);
      again?.focus();
      again?.setSelectionRange(at + text.length, at + text.length);
    });
    on("[data-preview-as]", "change", (select) => {
      view.previewFor = select.value;
      // Nobody, once chosen, stays chosen.
      view.previewNobody = !select.value;
      if (!select.value) {
        view.preview = null;
        render();
      } else previewNow();
    });
    on("[data-save]", "click", save);
    on("[data-description]", "input", (box) => {
      view.describing = box.value;
      fitHeight(box);
    });
    on("[data-description]", "blur", (box) => {
      const value = box.value.trim();
      view.describing = null;
      if (value !== (campaign.description || "").trim()) update(campaign.id, { description: value }, "Description saved.");
    });
    on("[data-personalize]", "change", (box) => update(campaign.id, { personalize: box.checked }));
  }

  let previewTimer = null;

  // The sequence changed: it needs saving, and its preview is of older words.
  function edited(redraw = true) {
    view.dirty = true;
    view.stepError = null;
    if (redraw) render();
    else {
      const button = view.main.querySelector("[data-save]");
      if (button) {
        button.disabled = false;
        button.textContent = "Save";
      }
    }
    if (view.previewFor) {
      window.clearTimeout(previewTimer);
      previewTimer = window.setTimeout(previewNow, 500);
    }
  }

  // The sequence opens filled for the next lead due, as the server picks them. Asked once a
  // campaign; a campaign with nobody in it, or steps that can't be filled yet, stays on Nobody.
  function previewNext() {
    if (view.tab !== "sequence" || view.previewTried || view.previewFor || view.previewNobody) return;
    if (!view.draft?.length || !view.campaign?.leads.some((lead) => lead.in_it)) return;
    view.previewTried = true;
    previewNow(true);
  }

  async function previewNow(next = false) {
    const current = view;
    const id = current.id;
    if ((!next && !current.previewFor) || !current.draft?.length) return;
    try {
      const preview = await current.api(`${base()}/${encodeURIComponent(id)}/sequence/preview`, { method: "POST", body: JSON.stringify({ steps: current.draft, ...(next ? {} : { person: current.previewFor }) }) });
      if (view !== current || current.id !== id) return;
      // Whoever was picked while the answer was on its way keeps their preview.
      if (next && (current.previewFor || current.previewNobody)) return;
      current.preview = preview.person ? preview : null;
      if (next) current.previewFor = preview.person?.id || "";
      current.stepError = null;
    } catch (error) {
      if (view !== current || current.id !== id) return;
      if (next) return;
      current.preview = null;
      current.stepError = error.message;
    }
    if (current.active && current.tab === "sequence") render();
  }

  async function save() {
    const current = view;
    const id = current.id;
    if (current.saving) return;
    current.saving = true;
    current.stepError = null;
    render();
    try {
      const campaign = await current.api(`${base()}/${encodeURIComponent(id)}/sequence`, { method: "PUT", body: JSON.stringify({ steps: current.draft }) });
      if (view !== current || current.id !== id) return;
      current.dirty = false;
      take(campaign);
      current.toast?.("Sequence saved.");
    } catch (error) {
      if (view !== current || current.id !== id) return;
      current.stepError = error.message;
    }
    current.saving = false;
    if (current.active) render();
  }

  // Change a campaign from its page or from its row of the list.
  async function update(id, change, done) {
    const current = view;
    const page = current.id;
    try {
      const campaign = await current.api(`${base()}/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(change) });
      if (view !== current || current.id !== page) return;
      current.renaming = null;
      if (page) {
        current.list = null;
        take(campaign);
      } else {
        // The row takes what the answer says of it: its name, status and numbers.
        const row = (current.list || []).find((item) => item.id === id);
        if (row) Object.keys(row).forEach((key) => key in campaign && (row[key] = campaign[key]));
      }
      if (done) current.toast?.(typeof done === "function" ? done(campaign) : done);
    } catch (error) {
      if (view !== current || current.id !== page) return;
      if (page) current.detailError = error.message;
      else current.toast?.(error.message);
    }
    if (current.active) render();
  }

  async function remove(id) {
    const current = view;
    const page = current.id;
    try {
      await current.api(`${base()}/${encodeURIComponent(id)}`, { method: "DELETE" });
    } catch (error) {
      if (view !== current || current.id !== page) return;
      current.confirming = null;
      if (page) current.detailError = error.message;
      else current.toast?.(error.message);
      render();
      return;
    }
    if (view !== current) return;
    current.confirming = null;
    current.toast?.("Campaign deleted.");
    if (page) {
      current.list = null;
      current.go("campaigns");
    } else {
      current.list = (current.list || []).filter((item) => item.id !== id);
      render();
    }
  }

  function openLead(id) {
    leads().openLead({
      owner: "campaigns",
      api: view.api, projectId: view.projectId, projectName: view.projectName, main: view.main, toast: view.toast,
      requests: view.requests, refreshRequests: view.refreshRequests,
      changed: () => view.active && view.id && loadCampaign(),
      selected: () => view.active && view.id && view.tab !== "sequence" && render(),
    }, id);
  }

  return { mount, close };
})();
