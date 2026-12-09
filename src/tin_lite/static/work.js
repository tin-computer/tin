// Work: the Tin team's client-work pages, inside Tin Computer's project.
//   /work                    the team overview: System, then each client's streams and Other tasks
//   /work/<client>           a client's overview: each stream with a row per step
//   /work/<client>/<stream>  a stream's tracker; /work/<client>/weekly the client's weeks
//   /work/templates[/<s>]    the starter trackers; /work/growth-stack how the streams build on each other
// Data comes from /api/work/hub (work_hub.py). No build step, no dependencies.
(function () {
  "use strict";

  let opts = null; // { api, fetch, go, toast } from the dashboard
  let host = null; // the dashboard's <main>
  let shown = null; // { key, root } of the page on screen
  let pendingHash = "";
  let cleanups = [];

  // ---- routes -----------------------------------------------------------------------------------
  function route() {
    const p = location.pathname.replace(/\/+$/, "").split("/").filter(Boolean);
    return { client: p[1] || "", stream: p[2] || "" };
  }
  const OWN_PAGES = new Set(["templates", "growth-stack"]);
  // A path inside Work, with the page's query (the project, and the owner filter where asked).
  function href(path, query) {
    const q = new URLSearchParams();
    const project = new URLSearchParams(location.search).get("project");
    if (project) q.set("project", project);
    for (const [k, v] of Object.entries(query || {})) if (v) q.set(k, v);
    const s = q.toString();
    return `/${path}${s ? "?" + s : ""}`;
  }
  const hubPath = (client, query) => href(client ? `work/${client}` : "work", query);
  const trackerPath = (client, stream) => href(`work/${client}/${stream}`);

  async function load(params) {
    const q = new URLSearchParams();
    for (const [k, v] of Object.entries(params || {})) if (v) q.set(k, v);
    return opts.api(`/api/work/hub${q.toString() ? "?" + q : ""}`);
  }
  async function post(body) {
    try {
      return await opts.api("/api/work/hub", { method: "POST", body: JSON.stringify(body) });
    } catch (error) {
      opts.toast?.(error.message || "Tin couldn't save that.");
      throw error;
    }
  }
  const saveStatus = (client, stream, key, status) => post({ op: "status", client, stream, key, status });

  // Client logos come through the API (they need the session), once per page load.
  const logos = new Map();
  function logoImg(client, name) {
    const img = el("img", { alt: name });
    if (!logos.has(client)) {
      logos.set(client, opts.fetch(`/api/work/logos/${encodeURIComponent(client)}`, { headers: { Accept: "image/*" } })
        .then((res) => res.blob()).then((blob) => URL.createObjectURL(blob)).catch(() => null));
    }
    logos.get(client).then((url) => { if (url) img.src = url; else img.replaceWith(el("span", { class: "bold" }, name)); });
    return img;
  }

  // ---- elements ---------------------------------------------------------------------------------
  function el(tag, attrs, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v == null || v === false) continue;
      if (k === "class") n.className = v;
      else if (k === "style" && typeof v === "object") Object.assign(n.style, v);
      else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v === true ? "" : v);
    }
    for (const kid of kids.flat()) if (kid != null && kid !== false) n.append(kid.nodeType ? kid : String(kid));
    return n;
  }
  const svg = (html) => { const t = document.createElement("template"); t.innerHTML = html.trim(); return t.content.firstChild; };
  const CHEV_R = '<svg width="6" height="10" viewBox="0 0 6 10"><path d="M1 1l4 4-4 4" fill="none" stroke="currentColor" stroke-width="1.5"/></svg>';
  const CHEV_L = '<svg width="6" height="10" viewBox="0 0 6 10"><path d="M5 1L1 5l4 4" fill="none" stroke="currentColor" stroke-width="1.5"/></svg>';
  const CARET = '<svg width="10" height="6" viewBox="0 0 10 6"><path d="M1 1l4 4 4-4" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/></svg>';
  const LINKEDIN = '<svg width="12" height="12" viewBox="0 0 24 24"><path fill="currentColor" d="M20.45 20.45h-3.56v-5.57c0-1.33-.03-3.04-1.85-3.04-1.85 0-2.14 1.45-2.14 2.94v5.67H9.35V9h3.41v1.56h.05c.48-.9 1.64-1.85 3.37-1.85 3.6 0 4.27 2.37 4.27 5.46v6.28zM5.34 7.43a2.06 2.06 0 1 1 0-4.13 2.06 2.06 0 0 1 0 4.13zM7.12 20.45H3.56V9h3.56v11.45zM22.22 0H1.77C.79 0 0 .77 0 1.72v20.56C0 23.23.79 24 1.77 24h20.45c.98 0 1.78-.77 1.78-1.72V1.72C24 .77 23.2 0 22.22 0z"/></svg>';
  const EYE = '<svg width="16" height="16" viewBox="0 0 16 16"><path d="M1.5 8s2.4-4.5 6.5-4.5S14.5 8 14.5 8s-2.4 4.5-6.5 4.5S1.5 8 1.5 8z" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/><circle cx="8" cy="8" r="2" fill="none" stroke="currentColor" stroke-width="1.5"/></svg>';
  const EYE_OFF = '<svg width="16" height="16" viewBox="0 0 16 16"><path d="M1.5 8s2.4-4.5 6.5-4.5S14.5 8 14.5 8s-2.4 4.5-6.5 4.5S1.5 8 1.5 8z" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/><circle cx="8" cy="8" r="2" fill="none" stroke="currentColor" stroke-width="1.5"/><path d="M2.5 13.5l11-11" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>';
  const PLUS = '<svg width="16" height="16" viewBox="0 0 16 16"><path d="M8 3v10M3 8h10" fill="none" stroke="currentColor" stroke-width="1.5"/></svg>';
  const XMARK = '<svg width="10" height="10" viewBox="0 0 10 10"><path d="M1.5 1.5l7 7M8.5 1.5l-7 7" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>';
  const RESTORE = '<svg width="14" height="14" viewBox="0 0 16 16"><path d="M3 8a5 5 0 1 0 1.6-3.7" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/><path d="M4.4 1.8v2.8h2.8" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  const DOWNLOAD = '<svg width="16" height="16" viewBox="0 0 16 16"><path d="M8 2.5v7.5M4.8 7l3.2 3.2L11.2 7" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/><path d="M2.5 11v2.5h11V11" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>';

  const MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const parseDay = (d) => { const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(d || ""); return m ? new Date(+m[1], +m[2] - 1, +m[3]) : null; };
  const dayMon = (d) => { const x = parseDay(d); return x ? `${x.getDate()} ${MON[x.getMonth()]}` : d || ""; };
  const today = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; };
  const grow = (ta) => { ta.style.height = "auto"; ta.style.height = ta.scrollHeight + "px"; };

  // ---- tooltip ----------------------------------------------------------------------------------
  let tipEl = null;
  const hideTip = () => { if (tipEl) tipEl.style.display = "none"; };
  function showTip(target) {
    const text = target.getAttribute("data-tip");
    if (!text) return;
    if (!tipEl) { tipEl = el("div", { class: "cw-tip" }); document.body.append(tipEl); }
    tipEl.textContent = text;
    tipEl.style.display = "block";
    const r = target.getBoundingClientRect();
    const w = tipEl.offsetWidth, h = tipEl.offsetHeight;
    let top = r.bottom + 6;
    if (top + h > innerHeight - 8) top = r.top - h - 6;
    tipEl.style.left = Math.max(8, Math.min(r.left, innerWidth - w - 12)) + "px";
    tipEl.style.top = top + "px";
  }
  const inWork = (n) => n && n.closest && n.closest(".cw, .cw-menu");
  document.addEventListener("mouseover", (e) => { const t = e.target.closest?.("[data-tip]"); if (t && inWork(t)) showTip(t); });
  document.addEventListener("mouseout", (e) => { const t = e.target.closest?.("[data-tip]"); if (t && tipEl && inWork(t) && !t.contains(e.relatedTarget)) hideTip(); });
  document.addEventListener("scroll", hideTip, true);

  // ---- menus ------------------------------------------------------------------------------------
  let openMenu = null;
  function closeMenu() { if (openMenu) { openMenu.remove(); openMenu = null; } }
  document.addEventListener("click", (e) => { if (openMenu && !openMenu.contains(e.target)) closeMenu(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeMenu(); });
  function popMenu(anchor, items) {
    closeMenu();
    const m = el("div", { class: "cw-menu" }, items);
    document.body.append(m);
    const r = anchor.getBoundingClientRect();
    m.style.left = Math.max(8, Math.min(r.left + scrollX - 4, scrollX + innerWidth - m.offsetWidth - 12)) + "px";
    m.style.top = r.bottom + scrollY + 6 + "px";
    openMenu = m;
    return m;
  }

  // Done / In progress / Waiting / Not started, plus Closed for tasks and streams: a closed one
  // hides, and the eye shows it again. Waiting (red) rolls up: one waiting item turns its parent red.
  const CHOICES = [["green", "Done"], ["yellow", "In progress"], ["red", "Waiting"], ["none", "Not started"]];
  function statusDot(status, tip, onPick, o = {}) {
    if (!onPick) return el("span", { class: `dot ${status || "none"}`, "data-tip": tip || null });
    const b = el("button", { type: "button", class: `dot ${status || "none"}`, "data-tip": tip || null, "aria-label": "Status" });
    b.addEventListener("click", (e) => {
      e.stopPropagation(); e.preventDefault(); hideTip();
      const choices = o.remove ? CHOICES.concat([["closed", "Closed"]]) : CHOICES;
      popMenu(b, choices.map(([v, label]) => el("button", {
        type: "button",
        onclick: async (ev) => {
          ev.stopPropagation(); closeMenu();
          const before = b.className;
          b.className = `dot ${v}`;
          try { await onPick(v); } catch { b.className = before; }
        },
      }, el("span", { class: `dot ${v}` }), label)));
    });
    return b;
  }
  const ownerChip = (o) => (o ? el("span", { class: "owner", "data-tip": o.name }, o.initials) : null);

  // An owner chip that opens the people who can own work; a dashed circle when nobody owns it.
  function ownerSlot(o, people, onPick) {
    if (!onPick || !people || !people.length) return ownerChip(o);
    const b = el("button", { type: "button", "aria-label": "Owner" });
    const paint = () => { b.className = o ? "owner" : "owner empty"; b.textContent = o ? o.initials : ""; b.setAttribute("data-tip", o ? o.name : ""); };
    paint();
    b.addEventListener("click", (e) => {
      e.stopPropagation(); e.preventDefault(); hideTip();
      popMenu(b, people.map((p) => el("button", {
        type: "button",
        class: o && o.id === p.id ? "on" : null,
        onclick: async (ev) => {
          ev.stopPropagation(); closeMenu();
          if (o && o.id === p.id) return;
          const prev = o; o = p; paint();
          try { await onPick(p); } catch { o = prev; paint(); }
        },
      }, ownerChip(p), p.name)));
    });
    return b;
  }

  // One task: click the text to edit the title and description in place (Enter saves, Esc
  // cancels, a click elsewhere saves), the owner to change it, the circle for the status.
  function taskRow(c, x, ctx) {
    const row = el("div", { class: "tr crow" });
    const people = c.assignable || ctx.assignable;
    function paint() {
      row.classList.remove("editing");
      row.dataset.s = x.status || "none";
      row.setAttribute("data-tip", `${x.added ? "Added" : "Meeting"}, ${dayMon(x.meeting)}${x.tip ? " · " + x.tip : ""}`);
      row.replaceChildren(
        el("span", { class: "cdot" }, statusDot(x.status, null, x.key ? async (v) => {
          x.status = v; row.dataset.s = v; row.dispatchEvent(new CustomEvent("taskstatus", { bubbles: true }));
          await ctx.onStatus(c.id, "_commitments", x.key, v);
        } : null, { remove: true })),
        el("span", { class: "t editable", onclick: (e) => { e.stopPropagation(); edit(false); } }, x.text),
        el("span", { class: "oslot" }, ownerSlot(x.owner, people, x.key ? async (p) => { await ctx.saveTask(c.id, { key: x.key, owner: p.id }); x.owner = p; } : null)));
    }
    function edit(isNew) {
      hideTip(); closeMenu();
      row.removeAttribute("data-tip"); row.classList.add("editing");
      const title = el("input", { class: "et", placeholder: "New task", maxlength: "200" });
      title.value = x.text || "";
      const desc = el("textarea", { class: "ed", rows: "1", placeholder: "Description", maxlength: "4000" });
      desc.value = x.tip || "";
      let owner = x.owner;
      const slot = ownerSlot(owner, people, async (p) => { owner = p; });
      row.replaceChildren(el("span", { class: "cdot" }, statusDot(x.status || "none", null, null)), el("div", { class: "ebox" }, title, desc), el("span", { class: "oslot" }, slot));
      grow(desc);
      desc.addEventListener("input", () => grow(desc));
      title.focus(); title.setSelectionRange(title.value.length, title.value.length);
      let done = false;
      const outside = (e) => { if (!row.contains(e.target) && !(openMenu && openMenu.contains(e.target))) finish(true); };
      async function finish(save) {
        if (done) return;
        done = true;
        document.removeEventListener("mousedown", outside, true);
        const text = title.value.trim(), tip = desc.value.trim();
        if (!save || !text) { if (isNew) row.remove(); else paint(); return; }
        const id = owner ? owner.id : "";
        if (!isNew && text === x.text && tip === (x.tip || "") && id === (x.owner ? x.owner.id : "")) { paint(); return; }
        const prev = { ...x };
        Object.assign(x, { text, tip, owner });
        paint();
        try {
          const res = await ctx.saveTask(c.id, isNew ? { text, tip, owner: id, day: x.meeting } : { key: x.key, text, tip, owner: id });
          if (isNew) { x.key = res.key; paint(); }
        } catch {
          if (isNew) row.remove(); else { Object.assign(x, prev); paint(); }
        }
      }
      const onKey = (e) => {
        if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); finish(true); }
        else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); finish(false); }
      };
      title.addEventListener("keydown", onKey);
      desc.addEventListener("keydown", onKey);
      setTimeout(() => document.addEventListener("mousedown", outside, true));
    }
    paint();
    row.edit = edit;
    return row;
  }

  // ---- levels 1 and 2 ---------------------------------------------------------------------------
  // Every level shares one layout: a header, a left menu and the main column, so the narrow rules
  // (a tab strip, then a dropdown) are the same everywhere.
  function spyOn(order, mark) {
    const spy = () => {
      let cur = order[0];
      for (const id of order) { const s = document.getElementById(id); if (s && s.getBoundingClientRect().top < 160) cur = id; }
      mark(cur);
    };
    addEventListener("scroll", spy, { passive: true });
    cleanups.push(() => removeEventListener("scroll", spy));
    return spy;
  }
  function jumpTo(id) {
    const s = id && document.getElementById(id);
    if (s) s.scrollIntoView();
  }
  function frame(root, heads, entries, sections) {
    const side = el("nav", { class: "tside" });
    const links = {};
    entries.forEach((x) => { if (x.hr) { side.append(el("hr")); return; } links[x.id] = x.node; side.append(x.node); });
    const order = entries.filter((x) => !x.hr && !x.away).map((x) => x.id);
    const main = el("div", { class: "tmain" }, sections);
    const pick = el("select", { class: "tsel", "aria-label": "Section" }, entries.filter((x) => !x.hr).map((x) => el("option", { value: x.id }, x.label)));
    pick.addEventListener("change", () => {
      const x = entries.find((y) => y.id === pick.value);
      if (x && x.away) { x.node.click(); return; }
      jumpTo(pick.value);
    });
    root.replaceChildren(...heads, el("div", { class: "tsel-wrap" }, pick), el("div", { class: "tbody" }, side, main));
    const mark = (id) => {
      Object.entries(links).forEach(([k, a]) => {
        a.classList.toggle("on", k === id);
        if (k === id && a.parentNode.scrollWidth > a.parentNode.clientWidth) a.parentNode.scrollLeft = a.offsetLeft - 16;
      });
      if (id) pick.value = id;
    };
    const spy = spyOn(order, mark);
    return { mark, spy };
  }
  // A link to another Work page (handled in place) or to a section on this one.
  const goLink = (path, attrs, ...kids) => el("a", { ...attrs, href: path, "data-go": "" }, ...kids);
  const menuLink = (id, label, status, path) => ({
    id, label,
    node: path ? goLink(path, { class: "it" }, status !== undefined ? statusDot(status, null, null) : null, el("span", {}, label))
      : el("a", { class: "it", href: "#" + id }, status !== undefined ? statusDot(status, null, null) : null, el("span", {}, label)),
  });
  const chevLink = (path, label) => goLink(path, { class: "go", "aria-label": label }, svg(CHEV_R));
  const head = (label, tools) => el("div", { class: "tr th" }, el("div", { class: "td first" }, el("span", { class: "slot" }), label), tools || null);

  // One stream on the team overview: circle (the stream's state), name, owner chip, chevron to
  // the stream's tracker.
  function streamRow(c, it, ctx) {
    const path = it.ready ? trackerPath(c.id, it.stream) : null;
    const row = el("div", { class: "tr lrow" });
    const paint = (state) => {
      row.dataset.s = state;
      row.replaceChildren(el("div", { class: "td first" },
        el("span", { class: "slot" }, statusDot(state, null, async (v) => {
          await ctx.onStatus(c.id, it.stream, "_state", v); it.state = v; paint(v);
          row.dispatchEvent(new CustomEvent("streamstatus", { bubbles: true }));
          ctx.changed && ctx.changed();
        }, { remove: true })),
        path ? goLink(path, { class: "nm" }, it.name) : el("span", { class: "nm" }, it.name),
        ownerSlot(it.owner, c.assignable, async (p) => { await ctx.saveOwner(c.id, it.stream, p.id); it.owner = p; }),
        path ? chevLink(path, it.name) : null));
    };
    paint(it.state || "none");
    return row;
  }

  // A client's streams, the same rules as its tasks: done and closed ones hide and the eye shows
  // them; the plus adds a stream from the templates.
  function streamTable(c, ctx, all) {
    const list = el("div", {}, (c.items || []).map((it) => streamRow(c, it, ctx)));
    let showAll = false;
    const hides = (row) => !showAll && ["green", "closed"].includes(row.dataset.s);
    const apply = () => { for (const row of list.children) row.style.display = hides(row) ? "none" : ""; };
    list.addEventListener("streamstatus", (e) => { const row = e.target; setTimeout(() => { row.style.display = hides(row) ? "none" : ""; }, 700); });
    const eye = el("button", { type: "button", class: "add", "aria-label": "Show done and closed streams" }, svg(EYE_OFF));
    eye.addEventListener("click", (e) => {
      e.stopPropagation(); hideTip();
      showAll = !showAll;
      eye.replaceChildren(svg(showAll ? EYE : EYE_OFF));
      eye.setAttribute("aria-label", showAll ? "Hide done and closed streams" : "Show done and closed streams");
      apply();
    });
    apply();
    const tools = el("span", { class: "tools" }, eye);
    if (all && all.length) {
      const plus = el("button", { type: "button", class: "add", "aria-label": "Add a stream" }, svg(PLUS));
      plus.addEventListener("click", (e) => {
        e.stopPropagation(); hideTip();
        const live = new Set((c.items || []).filter((it) => it.state !== "closed").map((it) => it.stream));
        const open = all.filter((t) => !live.has(t.id));
        if (!open.length) return;
        popMenu(plus, open.map((t) => el("button", {
          type: "button",
          onclick: async (ev) => { ev.stopPropagation(); closeMenu(); try { await ctx.addStream(c.id, t.id); } catch {} },
        }, t.name)));
      });
      tools.append(plus);
    }
    return el("div", { class: "tbl" }, head("Stream", tools), list);
  }

  // One stream on a client's overview: a row per step of its tracker, with the stream's owner.
  function sectionTable(c, it, ctx) {
    if (!it.ready) return el("div", { class: "tbl" }, el("div", { class: "tr empty-row" }, el("span", { class: "empty-note" }, "Not ready yet")));
    const chips = [];
    const groups = it.groups || [];
    const rows = [];
    groups.forEach((g) => {
      if (groups.length > 1 && !/^setup$/i.test(g.name || "")) rows.push(el("div", { class: "tr tg" }, g.name));
      g.rows.forEach((row) => {
        const path = trackerPath(c.id, it.stream) + "#" + row.page;
        const slot = el("span", { class: "oslot" });
        chips.push(slot);
        rows.push(el("div", { class: "tr lrow", "data-tip": row.tip || null }, el("div", { class: "td first" },
          el("span", { class: "slot" }, statusDot(row.status, null, (v) => ctx.onStatus(c.id, it.stream, row.key, v))),
          goLink(path, { class: "nm" }, row.title), slot, chevLink(path, row.title))));
      });
    });
    const paintChips = () => chips.forEach((s) => s.replaceChildren(ownerSlot(it.owner, c.assignable, async (p) => {
      await ctx.saveOwner(c.id, it.stream, p.id); it.owner = p; paintChips();
    })));
    paintChips();
    return el("div", { class: "tbl" }, head("Section"), rows);
  }

  // Tasks: circle, task text, owner chip next to it. The eye shows done and closed tasks; the
  // plus adds one.
  function taskTable(c, ctx, label) {
    const list = el("div", {}, (c.commitments || []).map((x) => taskRow(c, x, ctx)));
    let showAll = false;
    const hides = (row) => !showAll && (row.dataset.s === "green" || row.dataset.s === "closed");
    const apply = () => { for (const row of list.children) row.style.display = hides(row) ? "none" : ""; };
    list.addEventListener("taskstatus", (e) => { const row = e.target; setTimeout(() => { row.style.display = hides(row) ? "none" : ""; }, 700); });
    const all = el("button", { type: "button", class: "add", "aria-label": "Show done and closed tasks" }, svg(EYE_OFF));
    all.addEventListener("click", (e) => {
      e.stopPropagation(); hideTip();
      showAll = !showAll;
      all.replaceChildren(svg(showAll ? EYE : EYE_OFF));
      all.setAttribute("aria-label", showAll ? "Hide done and closed tasks" : "Show done and closed tasks");
      apply();
    });
    apply();
    const tools = el("span", { class: "tools" }, all, el("button", {
      type: "button", class: "add", "aria-label": "Add a task",
      onclick: (e) => {
        e.stopPropagation();
        const me = (c.assignable || ctx.assignable || []).find((p) => p.id === ctx.me) || null;
        const row = taskRow(c, { key: "", text: "", tip: "", owner: me, status: "none", added: true, meeting: today() }, ctx);
        list.append(row);
        row.edit(true);
      },
    }, svg(PLUS)));
    return el("div", { class: "tbl tasks" }, head(label || "Other tasks", tools), list);
  }

  // The header of a client's pages: logo (back to its overview) | stream picker, Overview first.
  function clientHead(c, title, streams, cur) {
    const overview = hubPath(c.id);
    const logo = goLink(overview, { class: "logo", "aria-label": c.name }, c.logo ? logoImg(c.id, c.name) : el("span", { class: "bold" }, c.name));
    const name = el("button", { type: "button", class: "stream-pick" }, title, svg(CARET));
    name.addEventListener("click", (e) => {
      e.stopPropagation();
      popMenu(name, [goLink(overview, { class: cur ? null : "on" }, "Overview")].concat(streams.map((s) =>
        goLink(trackerPath(c.id, s.id), { class: s.id === cur ? "on" : null }, s.name))));
    });
    return el("div", { class: "thead" }, el("div", { class: "who" }, logo, el("span", { class: "sep" }), name));
  }

  const taskState = (s) => (s === "closed" ? "green" : s);
  function rollupStates(list) {
    const s = list.filter(Boolean);
    if (!s.length) return "none";
    if (s.includes("red")) return "red";
    if (s.every((x) => x === "green")) return "green";
    if (s.every((x) => x === "none")) return "none";
    return "yellow";
  }

  async function renderHub(root, r) {
    const own = OWN_PAGES.has(r.client);
    const data = await load({ client: own ? "" : r.client });
    const ctx = {
      me: data.me,
      assignable: data.assignable || [],
      onStatus: (client, stream, key, v) => saveStatus(client, stream, key, v),
      saveTask: (client, body) => post({ op: "task", client, ...body }),
      saveOwner: (client, stream, owner) => post({ op: "owner", client, stream, owner }),
      addStream: async (client, stream) => {
        await post({ op: "stream", client, stream });
        const y = scrollY; await redraw(); scrollTo(0, y);
      },
    };
    if (!r.client || own) return renderAdmin(root, r, data, ctx);

    // Level 2: one client's streams, each with a row per step. No tasks here.
    const c = data.clients[0];
    const items = (c.items || []).filter((it) => it.state !== "closed");
    frame(root, [clientHead(c, "Overview", data.streams || [], "")],
      items.map((it) => menuLink(it.stream, it.name, it.state || "none")),
      items.map((it) => el("section", { class: "page", id: it.stream }, el("h1", { class: "h1" }, it.name),
        el("div", { class: "secs" }, sectionTable(c, it, ctx)))));
  }

  // Growth stack: the streams in groups, earlier ones feed later ones. A row names what it needs
  // only when that sits outside its own group; Onboarding feeds every stream, so it is never named.
  const GROWTH_STACK = [
    ["Foundation", [["Onboarding", "green"], ["Website and branding", "yellow"]]],
    ["Outreach", [["Warm outreach", "green"], ["Cold outreach", "green"]]],
    ["Proof", [["Changelog posting", "none"], ["Case study generation", "none"]]],
    ["LinkedIn", [["LinkedIn branding", "green", "Changelog posting, Case study generation"], ["Trendposting", "green"],
      ["Infographic posts", "none"], ["Podcast", "green"]]],
    ["Search", [["AEO/SEO", "green"]]],
    ["Conversion", [["Paid ads", "yellow", "Website and branding, Case study generation"],
      ["Website conversion optimization", "none", "Website and branding, Case study generation"],
      ["Sales demo development", "none", "Website and branding, Case study generation"],
      ["Email newsletter", "none", "Changelog posting, LinkedIn branding, AEO/SEO"]]],
    ["Product", [["Coding agent recommendations", "green"]]],
  ];
  function growthStack() {
    const key = el("div", { class: "gs-key" }, [["green", "Built"], ["yellow", "In design"], ["none", "Planned"]]
      .map(([s, t]) => el("span", {}, el("span", { class: `dot ${s}` }), t)));
    return el("section", { class: "page", id: "growth-stack" },
      el("div", { class: "gs-head" }, el("h1", { class: "h1" }, "Growth stack"), key),
      el("div", { class: "secs" }, GROWTH_STACK.map(([group, rows]) => el("div", { class: "tbl stack" }, head(group),
        rows.map(([name, state, needs]) => el("div", { class: "tr" },
          el("div", { class: "td first" }, el("span", { class: "slot" }, el("span", { class: `dot ${state}` })), name),
          el("div", { class: "td" }, needs ? el("span", { class: "mono muted" }, "needs: " + needs) : null)))))));
  }

  // Level 1, the team's view: Tin logo, the client picker and the owner filter in the bar; every
  // client in the menu with one rollup circle; System's tasks, then one section per client with its
  // streams and its Other tasks. ?owner=<initials> keeps only that person's streams and tasks.
  function renderAdmin(root, r, data, ctx) {
    const owner = (new URLSearchParams(location.search).get("owner") || "").toUpperCase();
    const owners = data.assignable || [];
    const who = owners.find((p) => p.initials === owner);
    const ownerQ = who ? { owner: who.initials.toLowerCase() } : {};
    const templates = r.client === "templates" && !who;
    const growth = r.client === "growth-stack";
    const away = templates || growth;
    let clients = data.clients || [];
    if (who) {
      const mine = (x) => x.owner && x.owner.id === who.id;
      clients = clients.map((c) => ({ ...c, items: (c.items || []).filter(mine), commitments: (c.commitments || []).filter(mine) }))
        .filter((c) => c.items.length || c.commitments.length);
    }
    const stateOf = (c) => rollupStates((c.items || []).map((it) => taskState(it.state || "none")).concat((c.commitments || []).map((x) => taskState(x.status || "none"))));

    function picker(label, entries) {
      const btn = el("button", { type: "button" }, el("span", {}, label), svg(CARET));
      btn.addEventListener("click", (e) => { e.stopPropagation(); popMenu(btn, entries()); });
      return el("div", { class: "picker" }, btn);
    }
    const goClient = (id) => {
      closeMenu();
      if (away) { opts.go(hubPath("", ownerQ).slice(1)); pendingHash = id; return; }
      if (!id) { scrollTo(0, 0); return; }
      jumpTo(id);
    };
    const clientPick = picker("All clients", () => [el("button", { type: "button", onclick: () => goClient("") }, "All clients")]
      .concat(clients.map((c) => el("button", { type: "button", onclick: () => goClient(c.id) }, c.name))));
    const here = (q) => href(location.pathname.slice(1), q);
    const ownerPick = picker(who ? who.name : "Everyone", () => [goLink(here({}), { class: who ? null : "on" }, "Everyone")]
      .concat(owners.map((p) => goLink(here({ owner: p.initials.toLowerCase() }), { class: who && who.id === p.id ? "on" : null },
        el("span", { style: { flex: 1, textAlign: "left" } }, p.name), ownerChip(p)))));
    const bar = el("div", { class: "bar admin" }, goLink(hubPath(""), { class: "tin", "aria-label": "Tin" }, el("img", { src: "/assets/tin-logotype-ink.png", alt: "Tin" })),
      el("span", { class: "sep" }), clientPick, ownerPick,
      goLink(hubPath("growth-stack"), { class: "bar-link" + (growth ? " on" : "") }, "Growth stack"));

    // System: the team's own tasks, above the clients.
    let system = data.system || null;
    if (system && who) system = { ...system, commitments: (system.commitments || []).filter((x) => x.owner && x.owner.id === who.id) };
    if (system && who && !system.commitments.length) system = null;
    const dots = {};
    const entries = [];
    const back = (id) => hubPath("", ownerQ) + "#" + id;
    if (system) {
      const x = away ? { id: "system", label: "System", away: true, node: goLink(back("system"), { class: "it" }, el("span", {}, "System")) }
        : { id: "system", label: "System", node: el("a", { class: "it", href: "#system" }, el("span", {}, "System")) };
      entries.push(x, { hr: true });
    }
    entries.push(...clients.map((c) => {
      const x = menuLink(c.id, c.name, stateOf(c), away ? back(c.id) : null);
      dots[c.id] = x.node.querySelector(".dot");
      if (away) x.away = true;
      return x;
    }));
    if (data.templates && !who) {
      entries.push({ hr: true });
      const t = { id: "templates", label: "Templates", node: goLink(hubPath("templates"), { class: "it" + (templates ? " on" : "") }, el("span", {}, "Templates")) };
      if (!templates) t.away = true;
      entries.push(t);
    }
    // A status click on a stream or task repaints its client's menu circle.
    const repaint = (c) => { if (dots[c.id]) dots[c.id].className = `dot ${stateOf(c)}`; };

    let sections;
    if (growth) sections = [growthStack()];
    else if (templates) {
      sections = [el("section", { class: "page", id: "templates" }, el("h1", { class: "h1" }, "Templates"),
        el("div", { class: "secs" }, el("div", { class: "tbl" }, head("Stream"), data.templates.map((t) =>
          el("div", { class: "tr lrow" }, el("div", { class: "td first" }, el("span", { class: "slot" }),
            goLink(trackerPath("templates", t.id), { class: "nm" }, t.name), chevLink(trackerPath("templates", t.id), t.name)))))))];
    } else {
      sections = system ? [el("section", { class: "page", id: "system" }, el("h1", { class: "h1" }, "System"),
        el("div", { class: "secs" }, taskTable(system, ctx, "Tasks")))] : [];
      sections.push(...clients.map((c) => {
        const cctx = { ...ctx, changed: () => repaint(c) };
        const tctx = { ...cctx, onStatus: async (...a) => { await ctx.onStatus(...a); const [, , key, v] = a; const t = (c.commitments || []).find((x) => x.key === key); if (t) t.status = v; repaint(c); } };
        const blocks = [];
        if ((c.items || []).length || !who) blocks.push(streamTable(c, cctx, who ? null : data.templates));
        if (!c.own && (!who || (c.commitments || []).length)) blocks.push(taskTable(c, tctx));
        return el("section", { class: "page", id: c.id },
          el("h1", { class: "h1" }, goLink(hubPath(c.id), { class: "client-link" }, c.name, el("span", { class: "chev" }, svg(CHEV_R)))),
          el("div", { class: "secs" }, blocks));
      }));
    }
    const frm = frame(root, [bar], entries, sections);
    if (templates) frm.mark("templates");
    else if (growth) frm.mark(null);
  }

  // ---- tracker blocks ---------------------------------------------------------------------------
  // A person's LinkedIn: a small glyph glued to the cell's last word, so it never wraps alone.
  const LI_HREF = /^https:\/\/([a-z]{2,3}\.)?linkedin\.com\//i;
  const SAFE_HREF = /^(https?:|mailto:|\/|#)/i;
  function withTail(base, tail) {
    const hostNode = typeof base === "string" ? null : base;
    const text = hostNode ? (hostNode.childNodes.length === 1 && hostNode.firstChild.nodeType === 3 ? hostNode.textContent : null) : base;
    if (text == null) return el("span", { class: "with-li" }, base, tail);
    const m = /^([\s\S]*?)(\S*)\s*$/.exec(text);
    const kids = [m[1], el("span", { class: "li-tail" }, m[2], tail)];
    if (!hostNode) return el("span", { class: "with-li" }, ...kids);
    hostNode.replaceChildren(...kids);
    hostNode.classList.add("with-li");
    return hostNode;
  }
  function cellNode(cell, col) {
    if (cell == null) return "";
    if (typeof cell === "object" && cell.linkedin) {
      const { linkedin, ...rest } = cell;
      const base = cellNode(Object.keys(rest).length === 1 && "text" in rest ? rest.text : rest, col);
      if (!LI_HREF.test(linkedin)) return base;
      return withTail(base, el("a", { class: "li-link", href: linkedin, target: "_blank", rel: "noopener", "aria-label": "LinkedIn" }, svg(LINKEDIN)));
    }
    if (typeof cell === "string" || typeof cell === "number") {
      return col && col.kind === "mono" ? el("span", { class: "mono" }, String(cell)) : String(cell);
    }
    if (cell.status) return statusDot(cell.status, cell.tip, null);
    if (cell.bar != null) {
      return el("span", { class: "bar-cell", "data-tip": cell.tip || null },
        el("span", { class: "track" }, el("span", { class: "fill", style: { width: Math.max(0, Math.min(1, +cell.bar || 0)) * 100 + "%" } })),
        el("span", { class: "mono" }, cell.text || ""));
    }
    if (cell.link) {
      const to = String(cell.link.href || "");
      return el("span", { class: "with-link", "data-tip": cell.tip || null }, cell.text == null ? "" : String(cell.text),
        el("a", { class: "cell-link", href: SAFE_HREF.test(to) ? to : null, target: /^https?:/.test(to) ? "_blank" : null, rel: "noopener" },
          cell.link.text || "", svg(CHEV_R)));
    }
    const mono = cell.mono || (col && col.kind === "mono");
    return el("span", { class: [mono ? "mono" : "", cell.muted ? "muted" : "", cell.bold ? "bold" : ""].join(" ").trim() || null, "data-tip": cell.tip || null }, cell.text == null ? "" : String(cell.text));
  }
  function tdAttrs(col, first) {
    const cls = ["td"];
    if (first) cls.push("first");
    if (col.width) cls.push("fixed");
    if (col.align === "right") cls.push("right");
    else if (col.align === "center") cls.push("center");
    return { class: cls.join(" "), style: col.width ? { flex: `0 1 ${+col.width}px`, minWidth: "0" } : null };
  }

  // ---- export -----------------------------------------------------------------------------------
  // Every table, list and process table saves its whole data as CSV from the export button in its
  // header: the block's "export" rows when it has them, else every row of the visible columns. A
  // block with "exportFile" downloads that file (a ranked list too big for the tracker) instead.
  const STATUS_WORD = { green: "Done", yellow: "In progress", red: "Waiting", none: "Not started", closed: "Closed" };
  function cellText(cell) {
    if (cell == null) return "";
    if (typeof cell !== "object") return String(cell);
    if (cell.status && cell.text == null) return STATUS_WORD[cell.status] || cell.status;
    return cell.text == null ? "" : String(cell.text);
  }
  function exportRows(b) {
    if (Array.isArray(b.export) && b.export.length) {
      const keys = [];
      b.export.forEach((o) => Object.keys(o || {}).forEach((k) => { if (!keys.includes(k)) keys.push(k); }));
      return [keys, ...b.export.map((o) => keys.map((k) => (o[k] == null ? "" : String(o[k]))))];
    }
    const cols = b.columns || [], stages = b.stages || [];
    const rows = (b.rows || []).filter((r) => !r.group);
    const li = rows.some((r) => (r.cells || []).some((x) => x && x.linkedin));
    const top = [...cols.map((c) => c.label || (c.kind === "status" ? "Status" : "")), ...stages, ...(li ? ["LinkedIn"] : [])];
    const body = rows.map((r) => {
      const cells = r.cells || [];
      return [...cols.map((c, i) => cellText(cells[i])),
        ...stages.map((s, i) => STATUS_WORD[((r.stages || [])[i] || {}).status || "none"]),
        ...(li ? [(cells.find((x) => x && x.linkedin) || {}).linkedin || ""] : [])];
    });
    return [top, ...body];
  }
  // A leading =, +, - or @ would run as a formula in a spreadsheet.
  const csvCell = (v) => { v = /^[=+\-@\t\r]/.test(v) ? "'" + v : v; return /[",\n\r]/.test(v) ? `"${v.replace(/"/g, '""')}"` : v; };
  function save(blob, name) {
    const url = URL.createObjectURL(blob);
    const a = el("a", { href: url, download: name });
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  function exportButton(b, ctx) {
    const btn = el("button", { type: "button", class: "add exp", "aria-label": "Export" }, svg(DOWNLOAD));
    const file = fileOf(ctx);
    btn.addEventListener("click", async (e) => {
      e.stopPropagation(); hideTip();
      if (b.exportFile && ctx && ctx.exportFile) {
        try { save(await ctx.exportFile(b.exportFile), `${b.exportFile}.csv`); }
        catch (error) { opts.toast?.(error.message || "Tin couldn't export that."); }
        return;
      }
      const csv = "﻿" + exportRows(b).map((l) => l.map(csvCell).join(",")).join("\r\n") + "\r\n";
      save(new Blob([csv], { type: "text/csv;charset=utf-8" }), `${file}.csv`);
    });
    return btn;
  }
  // File names: client, stream and page, plus a number for the page's second and later tables.
  const fileOf = (ctx) => {
    if (!ctx || !ctx.fileBase) return "table";
    ctx.fileCount = ctx.fileCount || { n: 0 };
    const n = ++ctx.fileCount.n;
    return n > 1 ? `${ctx.fileBase}-${n}` : ctx.fileBase;
  };
  const hasStatusCol = (b) => !!b && b.type === "table" && (b.columns || []).some((c) => c.kind === "status");
  // Several status columns on one row (Prepared, Deployed) become one circle.
  function merged(cells) {
    const s = cells.map((x) => (x && x.status) || "none");
    if (s.length === 1) return s[0];
    return rollupStates(s);
  }
  // Tables, status tables and checklists share one form. A table with status columns shows one
  // circle in the first cell and no status column; with ctx.onStatus that circle sets every status
  // cell of the row (key row.sk, from the API).
  function table(b, o = {}) {
    const ctx = o.ctx || {};
    const cols = b.columns || [];
    const sIdx = cols.map((c, i) => (c.kind === "status" ? i : -1)).filter((i) => i >= 0);
    const status = sIdx.length > 0 && sIdx.length < cols.length;
    const keep = cols.map((c, i) => i).filter((i) => !status || !sIdx.includes(i));
    const slot = (kid) => (status ? el("span", { class: "slot" }, kid || "") : null);
    const top = el("div", { class: "tr th" }, keep.map((i, k) => el("div", tdAttrs(cols[i], k === 0),
      k === 0 ? slot() : null, k === 0 && o.label ? o.label : cols[i].label || "")),
      el("div", { class: "xslot" }, exportButton(b, ctx)));
    const rows = (b.rows || []).map((row) => {
      if (row.group) return el("div", { class: "tr tg" }, row.group);
      const cells = row.cells || [];
      let dot = null;
      if (status) {
        const sc = sIdx.map((i) => cells[i]);
        const tips = [...new Set(sc.map((x) => x && x.tip).filter((t) => t && t !== row.tip))];
        const v = merged(sc);
        const done = sIdx.filter((i) => cells[i] && cells[i].status === "green").map((i) => cols[i].label).filter(Boolean);
        const tip = tips.length ? tips.join(" · ") : sIdx.length > 1 && v === "yellow" && done.length ? done.join(", ") : null;
        dot = statusDot(v, tip, ctx.onStatus && row.sk ? async (nv) => {
          const before = sIdx.map((i) => cells[i]);
          sIdx.forEach((i) => { cells[i] = cells[i] && typeof cells[i] === "object" ? { ...cells[i], status: nv } : { status: nv }; });
          row.cells = cells;
          ctx.changed && ctx.changed();
          try { await ctx.onStatus(row.sk, nv); }
          catch (e) { sIdx.forEach((i, k) => { cells[i] = before[k]; }); ctx.changed && ctx.changed(); throw e; }
        } : null);
      }
      return el("div", { class: "tr", "data-tip": row.tip || null }, keep.map((i, k) => el("div", tdAttrs(cols[i], k === 0),
        k === 0 ? slot(dot) : null, cellNode(cells[i], cols[i]))), el("div", { class: "xslot" }));
    });
    return el("div", { class: "tbl" + (keep.length > 2 ? " stack" : "") }, top, rows.length ? rows : emptyRow());
  }
  const emptyRow = () => el("div", { class: "tr empty-row" }, statusDot("none", null, null), el("span", { class: "empty-note" }, "Not ready yet"));
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
  const num = (v, d = 0) => (Number.isFinite(+v) ? +v : d);
  function trend(b) {
    const W = 300, H = 96, all = [];
    const series = b.series || [];
    series.forEach((s) => (s.values || []).forEach((v) => v != null && all.push(num(v))));
    const max = Math.max(1, ...all), min = Math.min(0, ...all);
    const n = Math.max(...series.map((s) => (s.values || []).length), 2);
    const x = (i) => (i / (n - 1)) * W, y = (v) => H - 8 - ((v - min) / (max - min || 1)) * (H - 16);
    const colorOf = (s) => (s.color === "grey" ? "var(--ink-muted)" : "var(--accent-deep)");
    const paths = series.map((s) => {
      const color = colorOf(s);
      let d = "", pen = false;
      (s.values || []).forEach((v, i) => { if (v == null) { pen = false; return; } d += `${pen ? "L" : "M"}${x(i).toFixed(1)},${y(num(v)).toFixed(1)}`; pen = true; });
      const pts = (s.values || []).map((v, i) => [v, i]).filter(([v]) => v != null);
      const last = pts[pts.length - 1];
      const marks = (pts.length < 3 ? pts : last ? [last] : []).map(([v, i]) => `<circle cx="${x(i)}" cy="${y(num(v))}" r="3" style="fill:${color}"/>`).join("");
      return `<path d="${d}" fill="none" style="stroke:${color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>` + marks;
    }).join("");
    const many = series.length > 1;
    const ends = series.filter((s) => s.end != null || many).map((s) => el("span", { class: "mono", style: { display: "flex", gap: "6px", color: s.color === "grey" ? "var(--ink-muted)" : "var(--ink)" } },
      many ? el("span", { style: { width: "8px", height: "2px", background: colorOf(s), alignSelf: "center" } }) : null,
      `${many ? (s.name || "") + " " : ""}${s.end != null ? s.end : ""}`));
    const top = many
      ? [el("span", { class: "bold" }, b.label || ""), el("div", { style: { display: "flex", flexDirection: "column", gap: "2px" } }, ends)]
      : [el("div", { style: { display: "flex", justifyContent: "space-between", gap: "8px" } }, el("span", { class: "bold" }, b.label || ""), ends)];
    return el("div", { class: "trend", "data-tip": b.tip || null },
      ...top,
      svg(`<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none"><line x1="0" y1="${H - 0.5}" x2="${W}" y2="${H - 0.5}" style="stroke:var(--cw-l10)"/>${paths}</svg>`),
      el("div", { class: "ax mono muted" }, (b.x || []).map((t) => el("span", {}, t))));
  }
  // Squarified treemap, laid out once at a fixed width (820 x 440 unless the block says).
  function treemap(b) {
    const W = num(b.width, 820) || 820, H = num(b.height, 440) || 440;
    const items = (b.items || []).filter((i) => num(i.value) > 0).sort((a, c) => num(c.value) - num(a.value));
    const total = items.reduce((s, i) => s + num(i.value), 0) || 1;
    const out = [];
    let rect = { x: 0, y: 0, w: W, h: H }, rest = items.map((i) => ({ ...i, area: (num(i.value) / total) * W * H }));
    const worst = (row, side) => { const s = row.reduce((a, r) => a + r.area, 0); return Math.max(...row.map((r) => Math.max((side * side * r.area) / (s * s), (s * s) / (side * side * r.area)))); };
    while (rest.length) {
      const side = Math.min(rect.w, rect.h);
      let row = [rest[0]], k = 1;
      while (k < rest.length && worst(row.concat(rest[k]), side) <= worst(row, side)) { row.push(rest[k]); k++; }
      rest = rest.slice(k);
      const s = row.reduce((a, r) => a + r.area, 0);
      if (rect.w >= rect.h) {
        const w = s / rect.h; let yy = rect.y;
        row.forEach((r) => { const h = r.area / w; out.push({ ...r, x: rect.x, y: yy, w, h }); yy += h; });
        rect = { x: rect.x + w, y: rect.y, w: rect.w - w, h: rect.h };
      } else {
        const h = s / rect.w; let xx = rect.x;
        row.forEach((r) => { const w = r.area / h; out.push({ ...r, x: xx, y: rect.y, w, h }); xx += w; });
        rect = { x: rect.x, y: rect.y + h, w: rect.w, h: rect.h - h };
      }
    }
    const map = el("div", { class: "treemap", style: { width: W + "px", height: H + "px" } }, out.map((c) => el("div", {
      class: "cell", "data-tip": c.tip || null, style: { left: c.x + "px", top: c.y + "px", width: c.w + "px", height: c.h + "px" },
    }, c.w > 70 && c.h > 34 ? [el("div", {}, c.label), el("div", { class: "mono muted" }, Number(c.value).toLocaleString("en-US"))] : null)));
    return el("div", { class: "grp" }, b.title ? el("div", { class: "gt" }, b.title) : null, W > 820 ? wide(map) : map);
  }
  function tree(b, ctx = {}) {
    return el("div", { class: "grp" }, b.title ? el("div", { class: "gt" }, b.title) : null,
      el("div", { class: "tree" }, el("div", { class: "root" }, b.root || "Home"),
        el("div", { class: "branches" }, (b.branches || []).map((br) => el("div", { class: "br" },
          el("div", { class: "br-h" }, el("span", {}, br.title), br.count != null ? el("span", { class: "mono muted" }, String(br.count)) : null),
          el("ul", {}, (br.items || []).map((i) => el("li", { "data-tip": i.tip || null }, i.status ? statusDot(i.status, null, ctx.onStatus && i.sk ? async (v) => {
            const was = i.status; i.status = v;
            try { await ctx.onStatus(i.sk, v); } catch (e) { i.status = was; throw e; }
          } : null) : null, el("span", {}, i.text)))))))));
  }
  function gallery(b) {
    return el("div", { class: "gallery" }, (b.items || []).map((i) => {
      const url = /^https?:/i.test(i.url || "") ? i.url : null;
      return el(url ? "a" : "div", { class: "card", href: url, target: url ? "_blank" : null, rel: url ? "noopener" : null, "data-tip": i.tip || null },
        el("div", { class: "shot" }, i.headline || ""), el("div", { class: "bold" }, i.title || ""), i.caption ? el("div", { class: "meta muted" }, i.caption) : null);
    }));
  }
  function columns(b) {
    const items = b.items || [], max = Math.max(1, ...items.map((i) => num(i.value)));
    return el("div", { class: "cols", "data-tip": b.tip || null },
      el("div", { class: "cols-bars" }, items.map((i) => el("div", { class: "col", "data-tip": `${i.label}: ${i.value}` },
        el("div", { class: "col-fill", style: { height: (num(i.value) / max) * 100 + "%" } })))),
      el("div", { class: "cols-ax mono muted" }, items.map((i, k) => el("span", {}, k % Math.ceil(items.length / 6) === 0 ? i.label : ""))));
  }
  function scatter(b) {
    const W = 820, H = 360, P = 40, X = b.x || {}, Y = b.y || {};
    const xmin = num(X.min, 0), xmax = num(X.max, 1), ymin = num(Y.min, 0), ymax = num(Y.max, 100);
    const lx = (v) => Math.log10(Math.max(v, num(X.min, 1) || 1));
    const sx = X.scale === "log"
      ? (v) => P + ((lx(v) - lx(num(X.min, 1) || 1)) / ((lx(num(X.max, 10) || 10) - lx(num(X.min, 1) || 1)) || 1)) * (W - P - 10)
      : (v) => P + ((v - xmin) / ((xmax - xmin) || 1)) * (W - P - 10);
    const sy = (v) => H - P - ((v - ymin) / ((ymax - ymin) || 1)) * (H - P - 10);
    const fmt = (v) => (v >= 1000 ? (v / 1000).toLocaleString("en-US") + "k" : String(v));
    const unit = esc(Y.unit || "");
    const ticks = (X.ticks || []).map(num).map((t) => `<line x1="${sx(t)}" y1="10" x2="${sx(t)}" y2="${H - P}" style="stroke:var(--cw-l7)"/><text x="${sx(t)}" y="${H - P + 18}" text-anchor="middle" class="mono" style="fill:var(--ink-muted)" font-size="13">${esc(fmt(t))}</text>`).join("");
    const yt = [ymin, (ymin + ymax) / 2, ymax].map((t) => `<text x="${P - 8}" y="${sy(t) + 4}" text-anchor="end" style="fill:var(--ink-muted)" font-size="13">${t}${unit}</text>`).join("");
    const s = svg(`<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}">${ticks}${yt}<line x1="${P}" y1="${H - P}" x2="${W - 10}" y2="${H - P}" style="stroke:var(--cw-rule)"/><text x="${W - 10}" y="${H - 6}" text-anchor="end" style="fill:var(--ink-secondary)" font-size="13">${esc(X.label)}</text><text x="${P}" y="8" style="fill:var(--ink-secondary)" font-size="13">${esc(Y.label)}</text></svg>`);
    (b.points || []).forEach((pt) => {
      const c = document.createElementNS("http://www.w3.org/2000/svg", "circle");
      c.setAttribute("cx", sx(num(pt.x))); c.setAttribute("cy", sy(num(pt.y))); c.setAttribute("r", 4);
      c.setAttribute("style", `fill:${pt.color === "grey" ? "var(--ink-muted)" : "var(--accent-deep)"};fill-opacity:.8`);
      c.setAttribute("data-tip", pt.tip || `${pt.label}: ${Number(pt.x).toLocaleString("en-US")}, ${pt.y}${Y.unit || ""}`);
      s.append(c);
    });
    return el("div", { class: "scatter" }, s);
  }
  // Techniques as rows, companies as columns (the client first). Each cell is one of four levels;
  // its tooltip says what the company did.
  const LEVELS = new Set(["none", "light", "active", "main"]);
  function heatmap(b) {
    const cols = b.columns || [];
    const top = el("div", { class: "tr th" }, el("div", { class: "td hlab" }, b.label || ""),
      cols.map((c, i) => el("div", { class: "td hcol" + (i === 0 ? " client" : "") }, c)));
    const rows = (b.rows || []).map((row) => el("div", { class: "tr", "data-tip": row.tip || null },
      el("div", { class: "td hlab" }, row.label || ""),
      cols.map((c, i) => {
        const x = (row.cells || [])[i] || {};
        const lv = LEVELS.has(x.level) ? x.level : "none";
        return el("div", { class: "td hcell" }, el("span", { class: `hb ${lv}`, "data-tip": x.tip ? `${c}: ${x.tip}` : null }));
      })));
    return wide(el("div", { class: "tbl heat" }, top, rows));
  }

  // A wide block scrolls sideways to the right edge of the window, so its fixed columns never
  // squeeze. fit: it keeps the text column's width and only scrolls below minWidth.
  const wide = (node, minWidth, fit) => {
    if (minWidth) node.style.minWidth = minWidth + "px";
    return el("div", { class: "hscroll" + (fit ? " fit" : "") }, node);
  };
  function fitScrollers() {
    if (!shown) return;
    for (const s of shown.root.querySelectorAll(".hscroll")) {
      s.style.width = "";
      const left = s.getBoundingClientRect().left;
      s.style.width = Math.max(200, document.documentElement.clientWidth - left) + "px";
      if (s.classList.contains("fit") && s.firstChild) s.firstChild.style.maxWidth = s.parentElement.clientWidth + "px";
    }
  }
  addEventListener("resize", fitScrollers);

  // A table, list or process table with more than 20 rows shows 20 per page, with page numbers
  // under it. Only rows still shown count; a group header shows on every page that holds one of its
  // rows. Export still saves every row.
  const PAGE_ROWS = 20;
  function pageList(cur, n) {
    if (n <= 7) return [...Array(n).keys()];
    const lo = cur >= n - 2 ? n - 3 : Math.max(1, cur - 1), hi = cur <= 1 ? 2 : Math.min(n - 2, cur + 1);
    const out = [0];
    if (lo > 1) out.push(lo === 2 ? 1 : null);
    for (let i = lo; i <= hi; i++) out.push(i);
    if (hi < n - 2) out.push(hi === n - 3 ? n - 2 : null);
    out.push(n - 1);
    return out;
  }
  function paged(node) {
    const tbl = node.classList.contains("tbl") ? node : node.querySelector(".tbl");
    if (!tbl) return node;
    const all = [...tbl.children].filter((n) => n.classList.contains("tr") && !n.classList.contains("th") && !n.classList.contains("empty-row"));
    if (all.filter((n) => !n.classList.contains("tg")).length <= PAGE_ROWS) return node;
    const pager = el("div", { class: "pager" });
    let cur = 0;
    const go = (p) => {
      cur = p; draw();
      const top = tbl.getBoundingClientRect().top;
      if (top < 0) window.scrollBy(0, top - 80);
    };
    const draw = () => {
      let group = null;
      const rows = [];
      all.forEach((n) => {
        n.classList.remove("pg-off");
        if (n.classList.contains("tg")) group = n;
        else if (n.style.display !== "none") rows.push([n, group]);
      });
      const pages = Math.max(1, Math.ceil(rows.length / PAGE_ROWS));
      cur = Math.min(cur, pages - 1);
      if (pages > 1) {
        const keep = new Set();
        rows.slice(cur * PAGE_ROWS, (cur + 1) * PAGE_ROWS).forEach(([n, g]) => { keep.add(n); if (g) keep.add(g); });
        all.forEach((n) => { if (!keep.has(n)) n.classList.add("pg-off"); });
      }
      const btn = (kid, p, label) => el("button", { type: "button", "aria-label": label, onclick: (e) => { e.stopPropagation(); go(p); } }, kid);
      pager.style.display = pages > 1 ? "" : "none";
      pager.replaceChildren(...(pages > 1 ? [
        cur > 0 ? btn(svg(CHEV_L), cur - 1, "Previous page") : null,
        ...pageList(cur, pages).map((p) => p == null ? el("span", {}, "…")
          : p === cur ? el("span", { class: "on", "aria-current": "page" }, String(p + 1)) : btn(String(p + 1), p, null)),
        cur < pages - 1 ? btn(svg(CHEV_R), cur + 1, "Next page") : null,
      ].filter(Boolean) : []));
    };
    tbl._repage = draw;
    draw();
    return el("div", { class: "paged" }, node, pager);
  }

  const crossKey = (row) => `x:${row.key}`;
  // Rows that move through stages in order: text columns, then one 72px column per stage with one
  // circle each. A person crossed out in a list leaves the table.
  function processTable(b, ctx) {
    const cols = b.columns || [], stages = b.stages || [];
    const top = el("div", { class: "tr th" }, cols.map((c, i) => el("div", tdAttrs(c, i === 0), c.label || "")),
      stages.map((s) => el("div", { class: "td stage" }, s)), el("div", { class: "xslot" }, exportButton(b, ctx)));
    const rows = [];
    (b.rows || []).forEach((row) => {
      if (row.group) { rows.push(el("div", { class: "tr tg" }, row.group)); return; }
      const n = el("div", { class: "tr", "data-tip": row.tip || null, "data-key": row.key || null },
        cols.map((c, i) => el("div", tdAttrs(c, i === 0), cellNode((row.cells || [])[i], c))),
        stages.map((s, i) => {
          const x = (row.stages || [])[i] || {};
          return el("div", { class: "td stage" }, statusDot(x.status || "none", x.tip || null, ctx.onStatus && x.sk ? async (v) => {
            const was = x.status; x.status = v;
            try { await ctx.onStatus(x.sk, v); } catch (e) { x.status = was; throw e; }
          } : null));
        }), el("div", { class: "xslot" }));
      if (row.key && ctx.crossed && ctx.crossed.has(row.key)) n.style.display = "none";
      rows.push(n);
    });
    const tbl = el("div", { class: "tbl process" }, top, rows.length ? rows : emptyRow());
    if (ctx.processes) ctx.processes.push(tbl);
    return stages.length > 3 ? wide(tbl, 360 + stages.length * 72) : wide(tbl, 280 + stages.length * 72, true);
  }

  // A ranked list people work through: an x on every row crosses a person out (hidden, keeps its
  // place); the eye shows crossed-out rows struck through, each with a restore button.
  function crossList(b, ctx) {
    const cols = b.columns || [];
    let show = false, tbl = null;
    const repage = () => tbl && tbl._repage && tbl._repage();
    const rows = [];
    const bar = el("div", { class: "xbar" });
    const eye = el("button", { type: "button", class: "eye", "aria-label": "Show crossed-out people" }, svg(EYE_OFF));
    bar.append(eye);
    const paintBar = () => {
      const n = rows.filter((r) => r.crossed).length;
      bar.style.display = n ? "" : "none";
      eye.replaceChildren(svg(show ? EYE : EYE_OFF));
      eye.setAttribute("aria-label", show ? "Hide crossed-out people" : "Show crossed-out people");
    };
    const syncProcess = (key, crossed) => (ctx.processes || []).forEach((t) => {
      t.querySelectorAll(`[data-key="${CSS.escape(key)}"]`).forEach((n) => { n.style.display = crossed ? "none" : ""; });
      if (t._repage) t._repage();
    });
    function rowNode(row) {
      const n = el("div", { class: "tr", "data-tip": row.tip || null });
      const paint = () => {
        n.classList.toggle("crossed", !!row.crossed);
        n.style.display = row.crossed && !show ? "none" : "";
        const btn = el("button", { type: "button", class: "xbtn", "aria-label": row.crossed ? "Restore" : "Cross out" }, svg(row.crossed ? RESTORE : XMARK));
        btn.addEventListener("click", async (e) => {
          e.stopPropagation(); hideTip();
          const was = !!row.crossed;
          row.crossed = !was; paint(); paintBar(); syncProcess(row.key, row.crossed); repage();
          if (ctx.crossed) { if (row.crossed) ctx.crossed.add(row.key); else ctx.crossed.delete(row.key); }
          try { await ctx.onStatus(crossKey(row), row.crossed ? "closed" : "none"); }
          catch { row.crossed = was; paint(); paintBar(); syncProcess(row.key, was); repage(); }
        });
        n.replaceChildren(...cols.map((c, i) => el("div", tdAttrs(c, i === 0), cellNode((row.cells || [])[i], c))),
          el("div", { class: "xslot" }, ctx.onStatus && row.key ? btn : null));
      };
      paint();
      return n;
    }
    const top = el("div", { class: "tr th" }, cols.map((c, i) => el("div", tdAttrs(c, i === 0), c.label || "")),
      el("div", { class: "xslot" }, exportButton(b, ctx)));
    const list = (b.rows || []).filter((r) => !r.group).map((r) => ({ ...r }));
    const nodes = list.map((r) => { rows.push(r); return rowNode(r); });
    eye.addEventListener("click", (e) => {
      e.stopPropagation(); show = !show;
      nodes.forEach((n, i) => { n.style.display = list[i].crossed && !show ? "none" : ""; });
      paintBar(); repage();
    });
    paintBar();
    tbl = el("div", { class: "tbl xlist" + (cols.length > 2 ? " stack" : "") }, bar, top, nodes.length ? nodes : emptyRow());
    return tbl;
  }

  // A button that copies a prompt the client pastes into their own agent; the prompt isn't shown.
  function copyButton(b) {
    const label = b.label || "Copy prompt";
    const btn = el("button", { type: "button", class: "copy-btn", "data-tip": b.tip || null }, label);
    btn.addEventListener("click", async () => {
      try { await navigator.clipboard.writeText(b.text || ""); btn.textContent = "Copied"; }
      catch { btn.textContent = "Copy failed"; }
      setTimeout(() => { btn.textContent = label; }, 1500);
    });
    return el("div", {}, btn);
  }

  // A calendar by week: one column per week, its posts listed under it.
  function weeks(b) {
    const items = b.items || [];
    if (!items.length) return el("div", { class: "tbl" }, emptyRow());
    const cal = el("div", { class: "weeks", style: { gridTemplateColumns: `repeat(${items.length}, 160px)` } }, items.map((w) =>
      el("div", { class: "wk", "data-tip": w.tip || null }, el("div", { class: "mono muted" }, w.title || ""),
        (w.rows || []).map((x) => el("div", { class: "wk-row", "data-tip": x.tip || null }, x.text || "")))));
    return wide(cal, items.length * 168);
  }

  // A section title's circle rolls up the circles under it. Null when nothing under it has one.
  function rollupOf(blocks) {
    const out = [];
    let any = false;
    const walk = (bs) => {
      for (const x of bs || []) {
        if (x.type === "group" && x.status) { any = true; out.push(x.status); continue; }
        if (hasStatusCol(x)) {
          any = true;
          const cols = x.columns || [];
          const sIdx = cols.map((c, i) => (c.kind === "status" ? i : -1)).filter((i) => i >= 0);
          (x.rows || []).forEach((r) => { if (!r.group) out.push(merged(sIdx.map((i) => (r.cells || [])[i]))); });
        }
        if (x.items && (x.type === "group" || x.type === "row")) walk(x.items);
      }
    };
    walk(blocks);
    if (!any) return null;
    return rollupStates(out);
  }

  function block(b, ctx) {
    if (!b || typeof b !== "object") return null;
    switch (b.type) {
      case "group": {
        // A titled group holding only a status table with no head of its own: the table's header
        // names the group. Otherwise the title is a section title with a rollup circle.
        const only = (b.items || []).length === 1 ? b.items[0] : null;
        if (b.title && !b.status && !b.note && hasStatusCol(only) && !only.label) {
          return el("div", { class: "grp", "data-tip": b.tip || null }, paged(table(only, { label: b.title, ctx })));
        }
        const roll = b.title && !b.status ? rollupOf(b.items) : null;
        const sub = !b.status && !roll && (ctx.depth || 0) > 0;
        const rollDot = roll ? statusDot(roll, null, null) : null;
        if (rollDot && ctx.rolls) ctx.rolls.push({ node: rollDot, items: b.items });
        const title = el("div", { class: "gt" },
          b.status ? statusDot(b.status, b.tip, b.key && ctx.onStatus ? async (v) => {
            const was = b.status; b.status = v; ctx.changed && ctx.changed();
            try { await ctx.onStatus(b.key, v); } catch (e) { b.status = was; ctx.changed && ctx.changed(); throw e; }
          } : null) : rollDot,
          b.title ? el("span", { "data-tip": !b.status && b.tip ? b.tip : null }, b.title) : null,
          b.note ? el("span", { class: "note mono muted", "data-tip": b.noteTip || null }, b.note) : null);
        return el("div", { class: `grp${sub ? " sub" : ""}` }, b.title || b.note ? title : null,
          el("div", { class: "grp-items" }, (b.items || []).map((x) => block(x, { ...ctx, depth: (ctx.depth || 0) + 1 }))));
      }
      case "row": return el("div", { class: "row" }, (b.items || []).map((x, i) => {
        const n = block(x, ctx);
        if (n && b.widths && b.widths[i]) n.style.flex = `0 1 ${num(b.widths[i])}px`;
        return n;
      }));
      case "table": {
        const t = table(b, { label: b.label, ctx });
        // A table with many columns keeps its widths and scrolls sideways instead of squeezing.
        if ((b.columns || []).length < 5) return paged(t);
        t.classList.remove("stack");
        return paged(wide(t, Math.max(720, (b.columns || []).length * 120)));
      }
      case "process": return paged(processTable(b, ctx));
      case "heatmap": return heatmap(b);
      case "list": return paged(crossList(b, ctx));
      case "copy": return copyButton(b);
      case "weeks": return weeks(b);
      case "text": return el("div", { class: "text", "data-tip": b.tip || null }, b.text || "");
      case "stat": return el("div", { class: "stat", "data-tip": b.tip || null }, el("span", { class: "bold" }, b.value || ""), el("span", { class: "meta" }, b.label || ""));
      case "trend": return trend(b);
      case "treemap": return wide(treemap(b), 820);
      case "tree": return wide(tree(b, ctx), (b.branches || []).length * 264);
      case "gallery": return gallery(b);
      case "columns": return columns(b);
      case "scatter": return wide(scatter(b), 820);
      default: return null;
    }
  }

  // The header of a stream page: the client logo goes back to the client's overview; the stream
  // name opens a menu of the client's streams (and Weekly).
  function pageHead(data, title) {
    const c = data.client;
    if (c.id !== "templates") return clientHead(c, title, data.streams || [], data.stream);
    const logo = goLink(hubPath("templates"), { class: "logo", "aria-label": c.name }, el("span", { class: "bold" }, c.name));
    return el("div", { class: "thead" }, el("div", { class: "who" }, logo, el("span", { class: "sep" }), el("span", { class: "bold" }, title)));
  }

  // ---- weekly page ------------------------------------------------------------------------------
  // Weeks in the menu, newest first; each week has two tabs. Update: the weekly Slack post as
  // posted, with its chart (this week against last week). Audit: one table per stream.
  // #<week id> opens a week, #<week id>/audit its Audit tab.
  function weeklyPost(w) {
    const u = w.update || {};
    const chart = u.chart || [];
    const bars = chart.length ? el("div", { class: "wchart" }, chart.map((row, i) => {
      const now = num(row.now), before = num(row.before), max = Math.max(now, before, 1);
      const bar = (v, cls, text) => el("div", { class: "wbar" },
        el("span", { class: cls, style: { width: Math.round((v / max) * 240) + "px" } }), el("span", { class: "mono" + (cls === "b" ? " muted" : "") }, text));
      return el("div", { class: "wrow" }, el("div", { class: "wlab" }, row.label || ""),
        el("div", { class: "wbars" }, bar(now, "n", i === 0 ? `${row.now} this week` : String(row.now)),
          bar(before, "b", i === 0 ? `${row.before} last week` : String(row.before))));
    })) : null;
    const line = (label, text) => el("div", { class: "wline" }, el("span", { class: "bold" }, label), " ", text || "");
    return el("div", { class: "wpost" },
      el("div", { class: "wch bold" }, `# ${u.channel || ""}`),
      el("div", { class: "wmsg" },
        el("div", { class: "wav" }, el("img", { src: "/assets/tin-favicon.svg", alt: "Tin" })),
        el("div", { class: "wbody" },
          el("div", { class: "wwho" }, el("span", { class: "bold" }, "Tin"), u.posted ? el("span", { class: "meta muted" }, u.posted) : null),
          el("div", { class: "wlines" }, el("div", { class: "wline bold" }, w.title),
            (u.lines || []).map((l) => line(l.label, l.text)), u.next ? line("Next week", u.next) : null),
          bars)));
  }
  function weeklyAudit(w) {
    const quiet = (t) => /^(none|keep)$/i.test(String(t || "").trim());
    const cell = (cls, t) => el("div", { class: `td ${cls}${quiet(t) ? " quiet" : ""}` }, t || "");
    return (w.audit || []).map((s) => el("div", { class: "asec" },
      el("div", { class: "grp" }, el("div", { class: "gt" }, statusDot(s.state, null, null), el("span", {}, s.stream))),
      el("div", { class: "tbl" },
        el("div", { class: "tr th" }, el("div", { class: "td first c1" }, el("span", { class: "slot" }, ""), "Check"),
          ["What happened", "What's off", "What we'll change"].map((h, i) => el("div", { class: `td ${["c2", "c3", "c3"][i]}` }, h))),
        (s.rows || []).map((x) => el("div", { class: "tr" },
          el("div", { class: "td first c1" }, el("span", { class: "slot" }, statusDot(x.state, null, null)), x.check || ""),
          cell("c2", x.happened), cell("c3", x.off), cell("c3", x.change))))));
  }
  function renderWeekly(root, data) {
    const weeksList = (data.weekly && data.weekly.weeks) || [];
    const side = el("nav", { class: "tside" });
    const main = el("div", { class: "tmain" });
    function draw() {
      const [wid, tab] = decodeURIComponent(location.hash.slice(1)).split("/");
      const w = weeksList.find((x) => x.id === wid) || weeksList[0];
      const audit = tab === "audit";
      side.replaceChildren(...weeksList.map((x) => el("a", { class: "it" + (w && x.id === w.id ? " on" : ""), href: "#" + x.id },
        statusDot(x.state, null, null), el("span", {}, x.title))));
      if (!w) { main.replaceChildren(); return; }
      const tabs = el("div", { class: "tabs" },
        el("a", { class: audit ? null : "on", href: "#" + w.id }, "Update"),
        el("a", { class: audit ? "on" : null, href: "#" + w.id + "/audit" }, "Audit"));
      const empty = audit ? !(w.audit || []).length : !(w.update && ((w.update.lines || []).length || w.update.next));
      const content = empty ? el("div", { class: "empty" }) : audit ? el("div", { class: "audit" }, weeklyAudit(w)) : weeklyPost(w);
      main.replaceChildren(el("section", { class: "wpage" }, el("h1", { class: "h1" }, w.title), tabs, content));
    }
    root.replaceChildren(pageHead(data, "Weekly"), el("div", { class: "tbody" }, side, main));
    const onHash = () => { draw(); scrollTo(0, 0); };
    addEventListener("hashchange", onHash);
    cleanups.push(() => removeEventListener("hashchange", onHash));
    draw();
  }

  async function renderTracker(root, r) {
    const data = await load({ client: r.client, stream: r.stream });
    if (data.weekly) return renderWeekly(root, data);
    const t = data.tracker, c = data.client;
    const readOnly = c.id === "templates";
    const onStatus = readOnly ? null : (key, v) => saveStatus(c.id, data.stream, key, v);
    const top = pageHead(data, t.title || data.stream);

    const byId = Object.fromEntries((t.pages || []).map((p) => [p.id, p]));
    const side = el("nav", { class: "tside" });
    const links = {};
    const pageDots = {};
    const order = [];
    // Weeks aren't shown in a stream: they're on the weekly page, common to all streams.
    (t.groups || [{ name: "", pages: (t.pages || []).map((p) => p.id) }]).filter((g) => !/^weeks?$/i.test(g.name || "")).forEach((g) => {
      if (g.name && !/^setup$/i.test(g.name)) side.append(el("div", { class: "gh" }, el("span", {}, g.name)));
      (g.pages || []).forEach((id) => {
        const p = byId[id]; if (!p || order.includes(id)) return;
        const pdot = statusDot(p.status, null, onStatus ? (v) => onStatus(p.id, v) : null);
        pageDots[p.id] = pdot;
        const a = el("a", { class: "it", href: "#" + p.id, "data-tip": p.tip || null }, pdot, el("span", {}, p.title));
        links[p.id] = a; order.push(p.id); side.append(a);
      });
    });
    // People crossed out anywhere in the stream also leave its process tables.
    const crossed = new Set();
    const collect = (bs) => (bs || []).forEach((x) => {
      if (!x) return;
      if (x.type === "list") (x.rows || []).forEach((row) => { if (row.crossed && row.key) crossed.add(row.key); });
      if (x.items && (x.type === "group" || x.type === "row")) collect(x.items);
    });
    (t.pages || []).forEach((p) => collect(p.blocks));
    const exportFile = async (name) => {
      const q = new URLSearchParams({ client: c.id, stream: data.stream, export: name });
      const res = await opts.fetch(`/api/work/hub?${q}`, { headers: { Accept: "text/csv" } });
      return res.blob();
    };
    const bctx = { onStatus, crossed, processes: [], exportFile: readOnly ? null : exportFile };
    const main = el("div", { class: "tmain" }, order.map((id) => {
      const p = byId[id];
      // A click on a row or a section repaints the section rollups on its page and the page's
      // circle in the menu, which then shows what the page's rows add up to (as the API does).
      const rolls = [];
      const changed = () => {
        rolls.forEach((x) => { const v = rollupOf(x.items); if (v) x.node.className = `dot ${v}`; });
        const v = rollupOf(p.blocks);
        if (v && pageDots[p.id]) { p.status = v; pageDots[p.id].className = `dot ${v}`; }
      };
      const fileBase = `${c.id}-${data.stream}-${p.id}`.toLowerCase().replace(/[^a-z0-9-]+/g, "-");
      const blocks = (p.blocks || []).map((b) => block(b, { ...bctx, rolls, changed, fileBase, fileCount: { n: 0 } }));
      return el("section", { class: "page", id: p.id }, el("h1", { class: "h1" }, p.title),
        el("div", { class: "secs" }, blocks));
    }));
    // On a phone a sticky section dropdown replaces the menu.
    const pick = el("select", { class: "tsel", "aria-label": "Section" }, order.map((id) => el("option", { value: id }, byId[id].title)));
    pick.addEventListener("change", () => jumpTo(pick.value));
    root.replaceChildren(top, el("div", { class: "tsel-wrap" }, pick), el("div", { class: "tbody" }, side, main));
    const mark = (id) => {
      Object.entries(links).forEach(([k, a]) => {
        a.classList.toggle("on", k === id);
        if (k === id && a.parentNode.scrollWidth > a.parentNode.clientWidth) a.parentNode.scrollLeft = a.offsetLeft - 16;
      });
      if (id) pick.value = id;
    };
    return { spy: spyOn(order, mark) };
  }

  // ---- mounting ---------------------------------------------------------------------------------
  function teardown() {
    cleanups.forEach((fn) => fn());
    cleanups = [];
    closeMenu(); hideTip();
  }
  let drawing = 0;
  async function redraw() {
    if (!host || !opts) return;
    const r = route();
    const key = `${location.pathname}${location.search}`;
    const n = ++drawing;
    teardown();
    const root = el("div", { class: "cw" }, el("div", { class: "loading" }, "Loading…"));
    shown = { key, root };
    host.replaceChildren(root);
    // A link that carried a section (#id) lands on it.
    const hash = pendingHash || decodeURIComponent(location.hash.slice(1));
    pendingHash = "";
    try {
      const out = r.stream ? await renderTracker(root, r) : await renderHub(root, r);
      if (n !== drawing) return;
      fitScrollers();
      if (hash && !(r.stream === "weekly")) jumpTo(hash.split("/")[0]);
      else if (!hash) scrollTo(0, 0);
      out?.spy?.();
      dispatchEvent(new Event("scroll"));
    } catch (error) {
      if (n !== drawing) return;
      root.replaceChildren(el("div", { class: "loading" }, error.status === 404 ? "This page doesn't exist." : error.message || "This page couldn't load."));
    }
  }

  // Links inside Work move in place: the dashboard's router keeps the project.
  function onClick(e) {
    const a = e.target.closest && e.target.closest("a[data-go]");
    if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    closeMenu(); hideTip();
    const url = new URL(a.getAttribute("href"), location.href);
    if (url.pathname === location.pathname && url.search === location.search && url.hash) {
      jumpTo(decodeURIComponent(url.hash.slice(1)));
      return;
    }
    pendingHash = decodeURIComponent(url.hash.slice(1));
    opts.go(`${url.pathname.slice(1)}${url.search}`);
  }
  document.addEventListener("click", (e) => { if (inWork(e.target)) onClick(e); });

  function mount(main, options) {
    opts = options;
    host = main;
    const key = `${location.pathname}${location.search}`;
    if (shown && shown.key === key && shown.root.isConnected) return;
    redraw();
  }
  function close() {
    teardown();
    drawing++;
    shown = null;
    host = null;
  }

  window.TinWork = { mount, close };
})();
