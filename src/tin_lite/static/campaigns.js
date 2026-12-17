"use strict";

// Campaigns (Paper "Leads + Campaigns · round 2", boards 3 to 8): each campaign with its
// sender, how many of its people it reached and how many accepted and replied; and one
// campaign at /campaigns/<id> with its people, its sequence and its replies. A lead opens the
// same panel as in Leads. A campaign that runs from a People tag (outreach.linkedin_campaign)
// is listed too: its tag picks its people and its run holds its note, so here it is read-only.
window.TinCampaigns = (() => {
  const STATUS = { active: "Running", paused: "Paused", finished: "Finished" };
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
  const REMOVE = '<svg aria-hidden="true" viewBox="0 0 14 14"><circle cx="7" cy="7" r="5.5" /><path d="M4.5 7h5" /></svg>';
  const DOTS = '<svg aria-hidden="true" viewBox="0 0 14 4"><circle cx="2" cy="2" r="1.2" /><circle cx="7" cy="2" r="1.2" /><circle cx="12" cy="2" r="1.2" /></svg>';

  let view = null;

  const escape = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const base = () => `/api/projects/${encodeURIComponent(view.projectId)}/campaigns`;
  const percent = (rate) => (typeof rate === "number" ? `${Math.round(rate * 100)}%` : "");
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
        preview: null, previewFor: "", menu: null, renaming: null, confirming: false, request: 0,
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
      Object.assign(view, { id: at.id, campaign: null, detailError: null, draft: null, dirty: false, preview: null, previewFor: "", menu: null, renaming: null, confirming: false });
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

  const SORTS = {
    name: (a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base", numeric: true }),
    sender: (a, b) => a.sender.localeCompare(b.sender),
    reached: (a, b) => a.reached - b.reached,
    accepted: (a, b) => (a.accepted_rate ?? -1) - (b.accepted_rate ?? -1),
    replied: (a, b) => (a.replied_rate ?? -1) - (b.replied_rate ?? -1),
  };

  function heading(key, label) {
    const active = view.sort?.key === key;
    const direction = active ? (view.sort.descending ? "descending" : "ascending") : "none";
    return `<th class="is-${key}" scope="col" aria-sort="${direction}"><button type="button" data-sort="${key}" class="${active ? `is-${direction}` : ""}">${label}${SORT}</button></th>`;
  }

  function createHtml() {
    const creating = view.creating;
    if (!creating) return "";
    return `<form class="campaign-create" data-create>
      <label><span>Name</span><input name="name" type="text" maxlength="80" required value="${escape(creating.name)}" placeholder="Post engager follow-up" /></label>
      <label><span>Sends from</span><span class="leads-select"><select name="sender">${view.senders.map((sender) => `<option value="${escape(sender.id)}" ${sender.id === creating.sender ? "selected" : ""}>${escape(sender.name)}${sender.you ? " (you)" : ""}</option>`).join("")}</select>${CHEVRON}</span></label>
      <span class="header-spacer"></span>
      ${creating.error ? `<p class="leads-quiet">${escape(creating.error)}</p>` : ""}
      <button class="leads-text-button" type="button" data-create-cancel>Cancel</button>
      <button class="campaign-primary" type="submit" ${creating.saving ? "disabled" : ""}>${creating.saving ? "Creating…" : "Create"}</button>
    </form>`;
  }

  function renderList() {
    const list = view.list;
    const words = view.query.trim().toLowerCase();
    let rows = (list || []).filter((item) => (!view.sender || item.sender_id === view.sender) && (!words || item.name.toLowerCase().includes(words)));
    if (view.sort) {
      rows = [...rows].sort(SORTS[view.sort.key]);
      if (view.sort.descending) rows.reverse();
    }
    let body;
    if (!list) body = `<p class="leads-quiet">${escape(view.error || "Loading…")}</p>`;
    else if (!list.length && !view.creating) {
      body = `<div class="leads-empty"><h2>No campaigns yet</h2><p>A campaign sends a few steps from one teammate’s LinkedIn to the leads you put in it: a connection request, a message once they accept, a follow-up if they stay quiet.</p><button class="campaign-primary" type="button" data-new>New campaign</button></div>`;
    } else if (!rows.length) body = list.length ? '<p class="leads-quiet">No campaign matches.</p>' : "";
    else {
      body = `<div class="leads-grid"><table class="leads-table campaigns-table">
        <thead><tr>${heading("name", "Campaign")}${heading("sender", "Sender")}${heading("reached", "Reached")}${heading("accepted", "Accepted")}${heading("replied", "Replied")}</tr></thead>
        <tbody>${rows.map((item) => `<tr data-campaign="${escape(item.id)}" tabindex="0">
          <td class="is-name"><span class="lead-name">${dot(item.status)}<span class="lead-clip">${escape(item.name)}</span></span></td>
          <td class="is-sender">${leads().senderChip(item.sender)}</td>
          <td class="is-reached"><span class="campaign-reach"><span class="campaign-bar"><span style="width:${item.people ? Math.round((item.reached / item.people) * 100) : 0}%"></span></span><code>${item.reached} of ${item.people}</code></span></td>
          <td class="is-accepted"><code>${percent(item.accepted_rate)}</code></td>
          <td class="is-replied"><code>${percent(item.replied_rate)}</code></td>
        </tr>`).join("")}</tbody>
      </table></div>`;
    }
    const senders = [...new Map((list || []).map((item) => [item.sender_id, item.sender])).entries()];
    view.main.innerHTML = `<section class="product-view workspace-view leads-view campaigns-view">
      <header class="workspace-header system-header"><h1>Campaigns</h1></header>
      ${list?.length || view.creating ? `<div class="leads-bar">
        <label class="leads-search">${SEARCH}<input id="campaigns-search" type="search" aria-label="Search campaigns" placeholder="Search campaigns" value="${escape(view.query)}" /></label>
        <span class="leads-select is-pill"><select data-sender aria-label="Sender"><option value="">Sender: all</option>${senders.map(([id, name]) => `<option value="${escape(id)}" ${id === view.sender ? "selected" : ""}>Sender: ${escape(name)}</option>`).join("")}</select>${CHEVRON}</span>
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
    main.querySelectorAll("[data-sort]").forEach((button) => button.addEventListener("click", () => {
      const key = button.dataset.sort;
      const first = !["name", "sender"].includes(key);
      if (view.sort?.key !== key) view.sort = { key, descending: first };
      else if (view.sort.descending === first) view.sort = { key, descending: !first };
      else view.sort = null;
      renderList();
    }));
    main.querySelectorAll("tr[data-campaign]").forEach((tr) => {
      tr.addEventListener("click", () => view.go(`campaigns/${tr.dataset.campaign}`));
      tr.addEventListener("keydown", (event) => event.key === "Enter" && view.go(`campaigns/${tr.dataset.campaign}`));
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

  function numbersHtml(campaign) {
    const parts = [`<code>${campaign.reached} of ${campaign.people}</code> reached`];
    if (campaign.accepted_rate != null) parts.push(`<code>${percent(campaign.accepted_rate)}</code> accepted`);
    if (campaign.replied_rate != null) parts.push(`<code>${percent(campaign.replied_rate)}</code> replied`);
    return `<p class="campaign-numbers">${parts.map((part) => `<span>${part}</span>`).join("")}</p>`;
  }

  function menuHtml(campaign) {
    if (view.menu !== "campaign") return "";
    const item = (text, attribute, danger = false) => `<button class="leads-menu-item ${danger ? "is-danger" : ""}" type="button" role="menuitem" ${attribute}>${text}</button>`;
    return `<div class="leads-menu is-right" role="menu" aria-label="Campaign">
      ${item("Rename", "data-rename")}
      ${campaign.tag ? "" : item(campaign.status === "active" ? "Pause" : "Resume", `data-status="${campaign.status === "active" ? "paused" : "active"}"`)}
      ${campaign.tag ? "" : item("Delete", "data-delete", true)}
    </div>`;
  }

  function noticeHtml(campaign) {
    if (campaign.tag) {
      return `<p class="campaign-notice">This campaign asks everyone tagged “${escape(campaign.tag)}” in People to connect, a day’s worth at a time. Its tag picks its people and its saved workflow in System holds its note and its schedule.</p>`;
    }
    const run = campaign.daily_run;
    if (!run) {
      return `<p class="campaign-notice">Nothing goes out yet. ${escape(campaign.sender)}’s campaigns are sent by a daily run on their LinkedIn: in System, add “Run your LinkedIn campaigns” with ${escape(campaign.sender)} as the account and a daily schedule.</p>`;
    }
    if (run.status !== "active" || !run.scheduled) {
      return `<p class="campaign-notice">Nothing goes out for now: ${escape(campaign.sender)}’s “Run your LinkedIn campaigns” workflow in System ${run.status === "paused" ? "is paused" : run.scheduled ? "isn’t running" : "has no schedule"}.</p>`;
    }
    if (campaign.status !== "active") return "";
    return `<p class="campaign-notice">Sent by ${escape(campaign.sender)}’s daily campaigns run${run.next_run_at ? `, next on ${escape(leads().day(run.next_run_at))}` : ""}: Tin adds the leads that fit, sends each step when it is due and takes anyone who replies out.</p>`;
  }

  function peopleHtml(campaign) {
    if (!campaign.leads.length) {
      return `<div class="leads-empty"><h2>Nobody in this campaign yet</h2><p>${campaign.tag ? "Its tag has nobody Tin has asked yet." : "Add leads from the Leads list: pick this campaign in a lead’s row, or tick several and set their campaign."}</p>${campaign.tag ? "" : '<button class="leads-pill" type="button" data-open-leads>Open Leads</button>'}</div>`;
    }
    const opened = window.TinPeople.openId();
    return `<div class="leads-grid"><table class="leads-table campaign-people">
      <thead><tr><th scope="col" class="is-lead">Lead</th><th scope="col" class="is-company">Company</th><th scope="col" class="is-fit">Fit</th><th scope="col" class="is-state">Status</th><th scope="col" class="is-date"></th><th scope="col" class="is-remove"></th></tr></thead>
      <tbody>${campaign.leads.map((lead) => {
        const [word, filled] = STATE[lead.state] || STATE.queued;
        const ended = !lead.in_it;
        const label = ended && lead.state !== "replied" ? leads().statusText(lead.status, lead.close_reason) : word;
        return `<tr data-person="${escape(lead.id)}" tabindex="0" class="${opened === lead.id ? "is-selected" : ""}">
          <td class="is-lead"><span class="lead-name"><span class="lead-clip">${escape(lead.name || "Unnamed")}</span>${leads().linkedIn(lead.profile_url, lead.name)}${lead.degree ? '<span class="lead-degree">1st</span>' : ""}</span></td>
          <td class="is-company"><span class="lead-clip">${escape(lead.company)}</span></td>
          <td class="is-fit">${lead.fit == null ? "" : `<span class="lead-fit">${lead.fit}</span>`}</td>
          <td class="is-state"><span class="campaign-state ${lead.state === "replied" ? "is-replied" : ""}"><span class="campaign-segments" aria-hidden="true">${[1, 2, 3, 4].map((n) => `<i class="${n <= filled ? "is-on" : ""}"></i>`).join("")}</span>${escape(label)}</span></td>
          <td class="is-date"><span class="lead-mono">${escape(leads().day(lead.state_at))}</span></td>
          <td class="is-remove">${ended ? "" : `<button class="campaign-icon" type="button" data-remove="${escape(lead.id)}" data-stop aria-label="Take ${escape(lead.name || "this lead")} out of the campaign" title="Take out of the campaign">${REMOVE}</button>`}</td>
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
    const locked = Boolean(campaign.tag);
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
    const locked = Boolean(campaign.tag);
    const people = view.preview?.people || campaign.leads.filter((lead) => lead.in_it).slice(0, 50);
    const can = [];
    if (!steps.length) can.push(["connection_request", "Connection request"]);
    can.push(["message_after_accept", steps.length ? "Message after accept" : "Message (for people already connected)"]);
    if (steps.length) can.push(["follow_up", "Follow-up"]);
    const add = view.menu === "add"
      ? `<div class="leads-menu is-up" role="menu" aria-label="Add step">${can.map(([kind, label]) => `<button class="leads-menu-item" type="button" role="menuitem" data-add-step="${kind}">${label}</button>`).join("")}</div>`
      : "";
    return `<div class="campaign-sequence">
      ${people.length && steps.length ? `<div class="campaign-preview-as"><span>Preview as</span><span class="leads-select is-pill"><select data-preview-as aria-label="Preview as"><option value="">Nobody</option>${people.map((lead) => `<option value="${escape(lead.id)}" ${lead.id === view.previewFor ? "selected" : ""}>${escape(lead.name || "Unnamed")}</option>`).join("")}</select>${CHEVRON}</span></div>` : ""}
      ${steps.length ? `<ol class="campaign-steps">${steps.map((step, index) => stepHtml(step, index, campaign)).join("")}</ol>` : '<div class="leads-empty"><h2>No steps yet</h2><p>Start with a connection request, or with a message for people the sender is already connected to.</p></div>'}
      ${view.stepError ? `<p class="campaign-missing">${escape(view.stepError)}</p>` : ""}
      ${locked ? "" : `<div class="campaign-sequence-foot">
        <span class="leads-menu-anchor"><button class="leads-pill" type="button" data-menu="add" aria-haspopup="menu" aria-expanded="${view.menu === "add"}" ${steps.length >= 10 ? "disabled" : ""}>Add step</button>${add}</span>
        <label class="campaign-adapt"><input type="checkbox" data-personalize ${campaign.personalize ? "checked" : ""} />Let Tin adapt each message to the person</label>
        <span class="header-spacer"></span>
        <button class="campaign-primary" type="button" data-save ${view.saving || !view.dirty ? "disabled" : ""}>${view.saving ? "Saving…" : view.dirty ? "Save" : "Saved"}</button>
      </div>`}
    </div>`;
  }

  function repliesHtml(campaign) {
    if (!campaign.replies.length) return '<div class="leads-empty"><h2>No replies yet</h2><p>When someone in this campaign writes back, their reply shows here. Tin reads the sender’s inbox once a day.</p></div>';
    return `<div class="leads-grid"><table class="leads-table campaign-replies">
      <thead><tr><th scope="col" class="is-lead">Lead</th><th scope="col" class="is-reply">Reply</th><th scope="col" class="is-date"></th><th scope="col" class="is-status">Status</th><th scope="col" class="is-link"></th></tr></thead>
      <tbody>${campaign.replies.map((lead) => `<tr data-person="${escape(lead.id)}" tabindex="0">
        <td class="is-lead"><span class="lead-name"><span class="lead-clip">${escape(lead.name || "Unnamed")}</span></span></td>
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
    const kept = view.main.querySelector(".campaign-sequence textarea:focus");
    const focus = kept ? { index: kept.dataset.stepBody, start: kept.selectionStart, end: kept.selectionEnd } : null;
    const tab = (key, label, count = "") => `<button class="campaign-tab ${view.tab === key ? "is-active" : ""}" type="button" role="tab" aria-selected="${view.tab === key}" data-tab="${key}">${label}${count ? `<span>${count}</span>` : ""}</button>`;
    const title = view.renaming != null
      ? `<form class="campaign-rename" data-rename-form><input type="text" maxlength="80" required aria-label="Campaign name" value="${escape(view.renaming)}" /><button class="campaign-primary" type="submit">Save</button><button class="leads-text-button" type="button" data-rename-cancel>Cancel</button></form>`
      : `<h2>${dot(campaign.status)}${escape(campaign.name)}</h2>${leads().senderChip(campaign.sender)}`;
    const confirm = view.confirming
      ? `<div class="campaign-confirm" role="alertdialog" aria-label="Delete this campaign"><p>Delete ${escape(campaign.name)}? Its ${campaign.people} ${campaign.people === 1 ? "person leaves" : "people leave"} it. What it already sent stays on their timelines.</p><button class="leads-text-button" type="button" data-delete-cancel>Keep it</button><button class="campaign-danger" type="button" data-delete-confirm>Delete campaign</button></div>`
      : "";
    view.main.innerHTML = `<section class="product-view workspace-view leads-view campaigns-view">
      <header class="workspace-header system-header"><h1>Campaigns</h1></header>
      ${back}
      <div class="campaign-title">${title}<span class="header-spacer"></span>${numbersHtml(campaign)}
        <span class="leads-menu-anchor"><button class="campaign-more" type="button" data-menu="campaign" aria-haspopup="menu" aria-expanded="${view.menu === "campaign"}" aria-label="More for this campaign">${DOTS}</button>${menuHtml(campaign)}</span>
      </div>
      ${confirm}
      ${view.detailError ? `<p class="campaign-missing">${escape(view.detailError)}</p>` : ""}
      ${noticeHtml(campaign)}
      <div class="campaign-tabs" role="tablist">${tab("people", "People")}${tab("sequence", "Sequence")}${tab("replies", "Replies", campaign.replies.length || "")}</div>
      <div class="leads-body">${view.tab === "sequence" ? sequenceHtml(campaign) : view.tab === "replies" ? repliesHtml(campaign) : peopleHtml(campaign)}</div>
    </section>`;
    bindCampaign(campaign);
    if (focus) {
      const again = view.main.querySelector(`[data-step-body="${focus.index}"]`);
      again?.focus();
      again?.setSelectionRange(focus.start, focus.end);
    }
  }

  function bindCampaign(campaign) {
    const main = view.main;
    const on = (selector, type, handler) => main.querySelectorAll(selector).forEach((node) => node.addEventListener(type, (event) => handler(node, event)));
    on("[data-back]", "click", () => view.go("campaigns"));
    on("[data-open-leads]", "click", () => view.go("leads"));
    on("[data-tab]", "click", (button) => view.go(`campaigns/${campaign.id}${button.dataset.tab === "people" ? "" : `?tab=${button.dataset.tab}`}`));
    on("[data-menu]", "click", (button) => {
      view.menu = view.menu === button.dataset.menu ? null : button.dataset.menu;
      render();
    });
    on("[data-rename]", "click", () => {
      Object.assign(view, { menu: null, renaming: campaign.name });
      render();
      view.main.querySelector("[data-rename-form] input")?.select();
    });
    on("[data-rename-cancel]", "click", () => {
      view.renaming = null;
      render();
    });
    on("[data-rename-form]", "submit", (form, event) => {
      event.preventDefault();
      update({ name: form.querySelector("input").value }, "Renamed.");
    });
    on("[data-status]", "click", (button) => {
      view.menu = null;
      update({ status: button.dataset.status }, button.dataset.status === "active" ? "Campaign resumed." : "Campaign paused.");
    });
    on("[data-delete]", "click", () => {
      Object.assign(view, { menu: null, confirming: true });
      render();
      view.main.querySelector("[data-delete-cancel]")?.focus();
    });
    on("[data-delete-cancel]", "click", () => {
      view.confirming = false;
      render();
    });
    on("[data-delete-confirm]", "click", remove);
    on("[data-remove]", "click", (button) => takeOut(button.dataset.remove));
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
      if (!select.value) {
        view.preview = null;
        render();
      } else previewNow();
    });
    on("[data-save]", "click", save);
    on("[data-personalize]", "change", (event) => update({ personalize: event.target.checked }));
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

  async function previewNow() {
    const current = view;
    const id = current.id;
    if (!current.previewFor || !current.draft?.length) return;
    try {
      const preview = await current.api(`${base()}/${encodeURIComponent(id)}/sequence/preview`, { method: "POST", body: JSON.stringify({ steps: current.draft, person: current.previewFor }) });
      if (view !== current || current.id !== id) return;
      current.preview = preview;
      current.stepError = null;
    } catch (error) {
      if (view !== current || current.id !== id) return;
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

  async function update(change, done) {
    const current = view;
    const id = current.id;
    try {
      const campaign = await current.api(`${base()}/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(change) });
      if (view !== current || current.id !== id) return;
      current.renaming = null;
      current.list = null;
      take(campaign);
      current.toast?.(done);
    } catch (error) {
      if (view !== current || current.id !== id) return;
      current.detailError = error.message;
    }
    if (current.active) render();
  }

  async function remove() {
    const current = view;
    const id = current.id;
    try {
      await current.api(`${base()}/${encodeURIComponent(id)}`, { method: "DELETE" });
    } catch (error) {
      if (view !== current || current.id !== id) return;
      Object.assign(current, { confirming: false, detailError: error.message });
      render();
      return;
    }
    if (view !== current) return;
    current.list = null;
    current.toast?.("Campaign deleted.");
    current.go("campaigns");
  }

  async function takeOut(person) {
    const current = view;
    const id = current.id;
    try {
      await current.api(`/api/projects/${encodeURIComponent(current.projectId)}/leads`, { method: "PATCH", body: JSON.stringify({ people: [person], campaign: "none" }) });
      current.toast?.("Taken out of the campaign.");
    } catch (error) {
      current.toast?.(error.message);
    }
    if (view === current && current.id === id) loadCampaign();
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
