"use strict";

// Work: every project's open work in one page, the same items members' agents read and change
// over MCP (list_work, add_work, update_work). One section per project, items grouped by stream;
// a circle for the state, the owner's initials next to the title. Click the circle to change the
// state (done asks for the result, waiting for what it waits on, dropped for why), the initials
// to hand it to someone, the title to edit it and see its history. The page refreshes itself
// every minute, so a meeting can keep it open.
window.TinWork = (() => {
  const REFRESH_MS = 60000;
  // Circles, as on client-work: done green, doing yellow, waiting red, open empty, dropped ink.
  const DOT = { open: "none", doing: "yellow", waiting: "red", done: "green", dropped: "closed" };
  const STATE_LABEL = { open: "Open", doing: "Doing", waiting: "Waiting", done: "Done", dropped: "Dropped" };
  const PICKS = ["doing", "open", "waiting", "done", "dropped"];
  // What a state needs before it's saved, and the field it goes in.
  const ASKS = {
    done: { field: "result", label: "Result", placeholder: "What was delivered", link: true },
    waiting: { field: "waiting_on", label: "Waiting on", placeholder: "Who or what, and why" },
    dropped: { field: "note", label: "Why", placeholder: "Why it's dropped" },
  };
  const SINCE = [
    ["", "Any time"],
    ["today", "Today"],
    ["1", "Since yesterday"],
    ["7", "Last 7 days"],
    ["14", "Last 14 days"],
  ];
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const OTHER = "\u0000other";

  let view = null;

  function el(tag, attrs = {}, ...kids) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (value === null || value === undefined || value === false) continue;
      if (key === "class") node.className = value;
      else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else if (key === "text") node.textContent = value;
      else node.setAttribute(key, value === true ? "" : value);
    }
    for (const kid of kids.flat()) if (kid !== null && kid !== undefined && kid !== false) node.append(kid);
    return node;
  }

  function day(iso) {
    if (!iso) return "";
    const date = new Date(iso.length === 10 ? `${iso}T00:00:00` : iso);
    return `${MONTHS[date.getMonth()]} ${date.getDate()}`;
  }

  function sinceCutoff(value) {
    if (!value) return null;
    const now = new Date();
    if (value === "today") return new Date(now.getFullYear(), now.getMonth(), now.getDate());
    return new Date(now.getTime() - Number(value) * 86400000);
  }

  // ---- menus -----------------------------------------------------------------------------------

  let menu = null;
  function closeMenu() {
    menu?.remove();
    menu = null;
  }
  function popMenu(anchor, items) {
    closeMenu();
    menu = el("div", { class: "work-menu", role: "menu" }, items);
    document.body.append(menu);
    const box = anchor.getBoundingClientRect();
    menu.style.left = `${Math.max(8, Math.min(box.left + scrollX - 4, scrollX + innerWidth - menu.offsetWidth - 12))}px`;
    menu.style.top = `${box.bottom + scrollY + 6}px`;
    menu.querySelector("button")?.focus();
  }
  document.addEventListener("click", (event) => {
    if (menu && !menu.contains(event.target)) closeMenu();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closeMenu();
  });

  function dot(state, label) {
    return el("span", { class: `work-dot is-${DOT[state] || "none"}`, "aria-hidden": label ? null : "true" });
  }

  function chip(person) {
    if (!person) return el("span", { class: "work-owner is-empty", title: "Nobody yet" });
    return el("span", { class: "work-owner", title: person.name, text: person.initials });
  }

  // ---- loading ---------------------------------------------------------------------------------

  async function load({ quiet = false } = {}) {
    const current = view;
    if (!current) return;
    try {
      const board = await current.api("/api/work");
      if (view !== current || !current.active) return;
      current.board = board;
      current.error = null;
    } catch (error) {
      if (view !== current || !current.active) return;
      if (!quiet || !current.board) current.error = error.message;
    }
    // A refresh never repaints under someone typing or a menu they have open.
    if (quiet && (current.main.querySelector(".work-row.is-editing") || menu)) return;
    render();
  }

  function mount(main, options) {
    if (!view || view.main !== main) close();
    view ??= { board: null, error: null, owner: "", since: "", showClosed: false, open: new Set(), history: {} };
    Object.assign(view, options, { main, active: true });
    render();
    load();
    clearInterval(view.timer);
    view.timer = setInterval(() => {
      if (document.visibilityState === "visible") load({ quiet: true });
    }, REFRESH_MS);
  }

  function close() {
    if (!view) return;
    view.active = false;
    clearInterval(view.timer);
    closeMenu();
    view = null;
  }

  // ---- saving ----------------------------------------------------------------------------------

  async function save(item, body) {
    try {
      const changed = await view.api(`/api/projects/${item.project_id}/work/${item.id}`, {
        method: "PATCH",
        body: JSON.stringify({ expected_version: item.version, ...body }),
      });
      Object.assign(item, changed.item);
      delete view.history[item.id];
      if (changed.log && changed.log !== "written" && changed.log !== "no log.md") view.toast(`Done. The log line wasn't written: ${changed.log}`);
    } catch (error) {
      view.toast(error.status === 409 ? "Someone changed this item. Showing the latest." : error.message);
      await load();
      return false;
    }
    render();
    return true;
  }

  async function add(projectId, body) {
    try {
      const added = await view.api(`/api/projects/${projectId}/work`, { method: "POST", body: JSON.stringify(body) });
      view.board.items.push(added.item);
    } catch (error) {
      view.toast(error.message);
      return false;
    }
    render();
    return true;
  }

  // ---- rendering -------------------------------------------------------------------------------

  function shown(items) {
    const cutoff = sinceCutoff(view.since);
    return items.filter((item) =>
      (view.showClosed || !["done", "dropped"].includes(item.state)) &&
      (!view.owner || (view.owner === "none" ? !item.assignee : item.assignee?.id === view.owner)) &&
      (!cutoff || new Date(item.updated_at) >= cutoff));
  }

  function rollup(items) {
    const states = items.map((item) => item.state).filter((state) => state !== "dropped");
    if (!states.length) return "open";
    if (states.includes("waiting")) return "waiting";
    if (states.every((state) => state === "done")) return "done";
    if (states.every((state) => state === "open")) return "open";
    return "doing";
  }

  function people() {
    const seen = new Map();
    for (const project of view.board?.projects || []) for (const person of project.members) seen.set(person.id, person);
    for (const item of view.board?.items || []) if (item.assignee) seen.set(item.assignee.id, item.assignee);
    const me = view.board?.me;
    return [...seen.values()].sort((a, b) => (a.id === me?.id ? -1 : b.id === me?.id ? 1 : a.name.localeCompare(b.name)));
  }

  function picker(label, entries, current) {
    const button = el("button", { type: "button", class: "work-picker", "aria-haspopup": "menu" }, label, el("span", { class: "work-caret", "aria-hidden": "true" }));
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      popMenu(button, entries.map(([value, text, extra]) => el("button", {
        type: "button", role: "menuitem", class: value === current ? "is-on" : null,
        onclick: (pick) => { pick.stopPropagation(); closeMenu(); extra(value); },
      }, text)));
    });
    return button;
  }

  function render() {
    if (!view?.active) return;
    const main = view.main;
    if (!view.board) {
      main.replaceChildren(el("section", { class: "product-view workspace-view work-view" },
        el("header", { class: "workspace-header system-header" }, el("h1", { text: "Work" })),
        el("p", { class: "work-empty", text: view.error || "Loading work…" })));
      return;
    }
    const everyone = people();
    const ownerName = view.owner === "none" ? "Nobody" : everyone.find((p) => p.id === view.owner)?.name;
    const setOwner = (value) => { view.owner = value; render(); };
    const ownerPick = picker(ownerName || "Everyone",
      [["", "Everyone", setOwner], ...everyone.map((p) => [p.id, p.id === view.board.me?.id ? `${p.name} (me)` : p.name, setOwner]), ["none", "Nobody", setOwner]],
      view.owner);
    const setSince = (value) => { view.since = value; render(); };
    const sincePick = picker(SINCE.find(([value]) => value === view.since)?.[1] || "Any time", SINCE.map(([value, text]) => [value, text, setSince]), view.since);
    const eye = el("button", {
      type: "button", class: `work-toggle${view.showClosed ? " is-on" : ""}`, "aria-pressed": String(view.showClosed),
      onclick: () => { view.showClosed = !view.showClosed; render(); },
    }, view.showClosed ? "Hide done" : "Show done");

    const items = view.board.items;
    const byProject = new Map(view.board.projects.map((project) => [project.id, []]));
    for (const item of items) byProject.get(item.project_id)?.push(item);
    // Projects with work, and the open project so there's always somewhere to add.
    const projects = view.board.projects.filter((project) => byProject.get(project.id).length || project.id === view.projectId);
    const sections = [];
    const side = el("nav", { class: "work-side", "aria-label": "Projects" });
    for (const project of projects) {
      const all = byProject.get(project.id);
      const visible = shown(all);
      if (!visible.length && project.id !== view.projectId && (view.owner || view.since)) continue;
      side.append(el("a", { href: `#work-${project.id}`, class: "work-side-link" }, dot(rollup(all)), el("span", { text: project.name })));
      sections.push(projectSection(project, visible));
    }
    if (!sections.length) sections.push(el("p", { class: "work-empty", text: "Nothing matches. Try Everyone or Any time." }));

    main.replaceChildren(el("section", { class: "product-view workspace-view work-view" },
      el("header", { class: "workspace-header system-header" },
        el("h1", { text: "Work" }), el("span", { class: "header-spacer" }),
        el("div", { class: "work-filters" }, ownerPick, sincePick, eye)),
      view.board.truncated ? el("p", { class: "work-note", text: "Showing the first 300 items." }) : null,
      el("div", { class: "work-body" }, side, el("div", { class: "work-main" }, sections))));
  }

  function projectSection(project, items) {
    const streams = new Map();
    for (const item of items) {
      const key = item.stream ? item.stream.toLowerCase() : OTHER;
      if (!streams.has(key)) streams.set(key, { name: item.stream || "Other", items: [] });
      streams.get(key).items.push(item);
    }
    const ordered = [...streams.entries()].sort(([a], [b]) => (a === OTHER) - (b === OTHER) || a.localeCompare(b));
    const tables = ordered.map(([key, stream]) => streamTable(project, key === OTHER ? null : stream.name, stream.items));
    const plus = el("button", {
      type: "button", class: "work-add", "aria-label": `Add work to ${project.name}`, title: "Add work",
      onclick: () => startNew(project, null, section.querySelector('.work-table[data-other] .work-rows'), section),
    }, "+");
    const section = el("section", { class: "work-project", id: `work-${project.id}` },
      el("div", { class: "work-project-head" }, el("h2", { text: project.name }), plus),
      tables.length ? tables : el("p", { class: "work-empty", text: "No open work." }));
    return section;
  }

  function streamTable(project, stream, items) {
    const rows = el("div", { class: "work-rows" }, items.map((item) => row(project, item)));
    const plus = el("button", {
      type: "button", class: "work-add", "aria-label": `Add to ${stream || "Other"}`, title: "Add work",
      onclick: () => startNew(project, stream, rows),
    }, "+");
    return el("div", { class: "work-table", "data-other": stream ? null : true },
      el("div", { class: "work-table-head" }, el("span", { text: stream || "Other" }), plus),
      rows);
  }

  function startNew(project, stream, rows, section) {
    const draft = { id: null, project_id: project.id, title: "", detail: "", stream, state: "open", assignee: view.board.me, version: 0 };
    const node = row(project, draft);
    if (rows) rows.append(node);
    else {
      section.querySelector(".work-empty")?.remove();
      section.append(el("div", { class: "work-table", "data-other": true },
        el("div", { class: "work-table-head" }, el("span", { text: "Other" })), el("div", { class: "work-rows" }, node)));
    }
    node.edit();
  }

  function rowTip(item) {
    const parts = [];
    if (item.created_by) parts.push(`Added by ${item.created_by.name}${item.created_via === "mcp" ? "'s agent" : ""}, ${day(item.created_at)}`);
    if (item.state !== "open") parts.push(`${STATE_LABEL[item.state]} since ${day(item.since)}`);
    if (item.source_ref) parts.push(`From ${item.source_ref}`);
    return parts.join(" · ");
  }

  function row(project, item) {
    const node = el("div", { class: "work-row" });
    const members = project.members.length ? project.members : [view.board.me].filter(Boolean);

    function paint() {
      node.className = `work-row is-${item.state}`;
      node.title = item.id ? rowTip(item) : "";
      const circle = el("button", { type: "button", class: "work-state", "aria-label": `State: ${STATE_LABEL[item.state]}` }, dot(item.state));
      circle.addEventListener("click", (event) => { event.stopPropagation(); pickState(circle); });
      const owner = el("button", { type: "button", class: "work-owner-pick", "aria-label": `Owner: ${item.assignee?.name || "nobody"}` }, chip(item.assignee));
      owner.addEventListener("click", (event) => { event.stopPropagation(); pickOwner(owner); });
      const meta = [];
      if (item.stale) meta.push(el("span", { class: "work-flag is-stale", text: `No change since ${day(item.updated_at)}` }));
      if (item.state === "waiting" && item.waiting_on) meta.push(el("span", { class: "work-flag", text: `Waiting on ${item.waiting_on}` }));
      if (item.side === "client") meta.push(el("span", { class: "work-flag", text: "Client" }));
      if (item.due_on) meta.push(el("span", { class: "work-flag", text: `Due ${day(item.due_on)}` }));
      if (item.state === "done" && item.result) {
        meta.push(item.result_url
          ? el("a", { class: "work-result", href: item.result_url, target: "_blank", rel: "noopener noreferrer", text: item.result })
          : el("span", { class: "work-result", text: item.result }));
      }
      const title = el("button", { type: "button", class: "work-title" }, el("span", { class: "work-number", text: `#${item.number}` }), el("span", { text: item.title }));
      title.addEventListener("click", () => edit());
      node.replaceChildren(circle, el("div", { class: "work-line" }, title, owner, meta.length ? el("div", { class: "work-meta" }, meta) : null));
      if (view.open.has(item.id)) node.append(historyBox());
    }

    function pickState(anchor) {
      popMenu(anchor, PICKS.filter((state) => state !== item.state).map((state) => el("button", {
        type: "button", role: "menuitem",
        onclick: (event) => { event.stopPropagation(); closeMenu(); setState(state); },
      }, dot(state), `${STATE_LABEL[state]}${ASKS[state] ? "…" : ""}`)));
    }

    function setState(state) {
      const ask = ASKS[state];
      if (!ask) {
        save(item, { state });
        return;
      }
      // Ask for what the state needs in the row itself.
      node.classList.add("is-editing");
      const input = el("input", { class: "work-input", placeholder: ask.placeholder, maxlength: "2000", "aria-label": ask.label });
      const link = ask.link ? el("input", { class: "work-input", type: "url", placeholder: "Link (optional)", "aria-label": "Link" }) : null;
      if (ask.field === "result") input.value = item.result || "";
      if (ask.field === "waiting_on") input.value = item.waiting_on || "";
      if (link) link.value = item.result_url || "";
      const confirm = el("button", { type: "submit", class: "button" }, STATE_LABEL[state]);
      const cancel = el("button", { type: "button", class: "button-secondary", onclick: () => paint() }, "Cancel");
      const form = el("form", { class: "work-ask" }, el("span", { class: "work-ask-label", text: ask.label }), input, link, confirm, cancel);
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const value = input.value.trim();
        if (!value) { input.focus(); return; }
        const body = { state, [ask.field]: value };
        if (link) body.result_url = link.value.trim() || null;
        confirm.disabled = true;
        if (!(await save(item, body))) confirm.disabled = false;
      });
      form.addEventListener("keydown", (event) => { if (event.key === "Escape") { event.preventDefault(); paint(); } });
      node.replaceChildren(el("span", { class: "work-state" }, dot(state)),
        el("div", { class: "work-line" }, el("span", { class: "work-title" }, el("span", { class: "work-number", text: `#${item.number}` }), el("span", { text: item.title })), form));
      input.focus();
    }

    function pickOwner(anchor) {
      popMenu(anchor, [...members, null].map((person) => el("button", {
        type: "button", role: "menuitem", class: (person?.id || null) === (item.assignee?.id || null) ? "is-on" : null,
        onclick: (event) => {
          event.stopPropagation();
          closeMenu();
          if ((person?.id || null) === (item.assignee?.id || null)) return;
          if (!item.id) { item.assignee = person; paint(); return; }
          save(item, { assignee: person?.id || null });
        },
      }, chip(person), person ? person.name : "Nobody")));
    }

    function edit() {
      closeMenu();
      node.classList.add("is-editing");
      const title = el("input", { class: "work-input work-input-title", placeholder: "What gets done", maxlength: "200", "aria-label": "Title" });
      title.value = item.title;
      const detail = el("textarea", { class: "work-input", rows: "2", placeholder: "Context for whoever picks it up", maxlength: "4000", "aria-label": "Detail" });
      detail.value = item.detail || "";
      const stream = el("input", { class: "work-input", placeholder: "Stream", maxlength: "60", "aria-label": "Stream" });
      stream.value = item.stream || "";
      const due = el("input", { class: "work-input", type: "date", "aria-label": "Due" });
      due.value = item.due_on || "";
      const side = el("select", { class: "work-input", "aria-label": "Whose work" },
        el("option", { value: "us", text: "Ours" }), el("option", { value: "client", text: "Client's" }));
      side.value = item.side || "us";
      let owner = item.assignee;
      const ownerButton = el("button", { type: "button", class: "work-owner-pick", "aria-label": "Owner" }, chip(owner));
      ownerButton.addEventListener("click", (event) => {
        event.stopPropagation();
        popMenu(ownerButton, [...members, null].map((person) => el("button", {
          type: "button", role: "menuitem",
          onclick: (pick) => { pick.stopPropagation(); closeMenu(); owner = person; ownerButton.replaceChildren(chip(owner)); },
        }, chip(person), person ? person.name : "Nobody")));
      });
      const saveButton = el("button", { type: "submit", class: "button" }, item.id ? "Save" : "Add");
      const cancel = el("button", { type: "button", class: "button-secondary", onclick: () => (item.id ? paint() : node.remove()) }, "Cancel");
      const history = item.id ? el("button", {
        type: "button", class: "button-secondary",
        onclick: () => { view.open.has(item.id) ? view.open.delete(item.id) : view.open.add(item.id); paint(); },
      }, "History") : null;
      const form = el("form", { class: "work-edit" },
        el("div", { class: "work-edit-top" }, title, ownerButton),
        detail,
        el("div", { class: "work-edit-row" }, stream, due, side),
        el("div", { class: "work-edit-row" }, saveButton, cancel, history));
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const text = title.value.trim();
        if (!text) { title.focus(); return; }
        const body = { title: text, detail: detail.value.trim(), stream: stream.value.trim() || null, due_on: due.value || null, side: side.value };
        saveButton.disabled = true;
        let ok;
        if (!item.id) ok = await add(item.project_id, { ...body, assignee: owner?.id || null });
        else {
          if ((owner?.id || null) !== (item.assignee?.id || null)) body.assignee = owner?.id || null;
          ok = await save(item, body);
        }
        if (!ok) saveButton.disabled = false;
      });
      form.addEventListener("keydown", (event) => {
        if (event.key === "Escape") { event.preventDefault(); item.id ? paint() : node.remove(); }
        if (event.key === "Enter" && event.target === title) { event.preventDefault(); form.requestSubmit(); }
      });
      node.replaceChildren(el("span", { class: "work-state" }, dot(item.state)), form);
      title.focus();
    }

    function historyBox() {
      const box = el("ol", { class: "work-history" });
      const events = view.history[item.id];
      if (!events) {
        box.append(el("li", { text: "Loading history…" }));
        view.api(`/api/projects/${item.project_id}/work/${item.id}/history`).then((loaded) => {
          if (!view) return;
          view.history[item.id] = loaded;
          paint();
        }).catch((error) => { box.replaceChildren(el("li", { text: error.message })); });
        return box;
      }
      for (const event of events) box.append(el("li", { text: describe(event) }));
      return box;
    }

    paint();
    node.edit = edit;
    return node;
  }

  function describe(event) {
    const who = `${event.by?.name || "A teammate"}${event.via === "mcp" ? "'s agent" : ""}`;
    const when = `${day(event.at)} ${new Date(event.at).toTimeString().slice(0, 5)}`;
    const parts = [];
    if (event.kind === "created") parts.push("added it");
    for (const [field, [before, after]] of Object.entries(event.kind === "created" ? {} : event.changes)) {
      if (field === "state") parts.push(`${STATE_LABEL[before] || before} → ${STATE_LABEL[after] || after}`);
      else if (field === "assignee") parts.push(`gave it to ${after || "nobody"}`);
      else if (field === "result") parts.push(after ? `result: ${after}` : "cleared the result");
      else if (field === "waiting_on") { if (after) parts.push(`waiting on ${after}`); }
      else parts.push(`changed the ${field.replace("_", " ")}`);
    }
    if (event.note) parts.push(`“${event.note}”`);
    return `${when} · ${who} ${parts.join(", ")}`;
  }

  return { mount, close };
})();
