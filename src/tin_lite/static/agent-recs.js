"use strict";

// Agent Recs: where Claude Code and Codex recommend the project, and what would move them. The
// Tin team's research, read from the project's own files (agent_recs.py, docs/agent-recs.md):
// agent-recs/recs.json lists the pages and their words, agent-recs/data.json holds the numbers
// and agent-recs/mentions-to-win/*.json the pages worth a mention. Work's left menu, one page at
// a time at /agent-recs/<page>; Analytics' cards and type. Every page reads the files as they
// are, so a commit shows on the next load. A missing part is said on the page, never an error.
window.TinAgentRecs = (() => {
  const ROOT = "agent-recs";
  const STATE_DOT = { done: "green", doing: "yellow", waiting: "red", todo: "none" };
  const STATE_WORD = { done: "Done", doing: "In progress", waiting: "Waiting", todo: "Not started" };
  const RESULT_WORD = { pass: "Pass", partial: "Partial", fail: "Fail" };
  const PAGE_SIZE = 25;
  // Simulated interventions: one column per change tested, unless the file names its own.
  const ARMS = [["own2-plain", "Own pages"], ["guide", "Guide"], ["listing", "Listing"], ["github-awesome", "GitHub and awesome list"], ["free", "Free tier"], ["review", "Review"], ["roundup-entry", "Roundup line"], ["reddit", "Reddit"], ["youtube", "YouTube"]];
  const ARM_NAMES = { "stack-drawn": "all changes, each shown at its own chance", "stack-all": "all changes shown together" };
  const AREAS = { own_site: "Own site", others_pages: "Others' pages", listings: "Listings", code: "Code", first_call: "First call", stays_installed: "Stays installed", all: "All areas" };

  let view = null;

  // ---- numbers and text ---------------------------------------------------------------------
  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const tipAttr = (text) => (text ? ` data-tip="${esc(text)}"` : "");
  const num = (value) => (typeof value === "number" && Number.isFinite(value) ? value : 0);
  const ix = (value) => Math.round(num(value)).toLocaleString("en-US");
  const pc = (value) => (value == null ? "" : `${Math.round(num(value) * 100)}%`);
  const pc1 = (value) => {
    const v = num(value) * 100;
    return `${v < 0.1 && v > 0 ? v.toFixed(2) : v.toFixed(1)}%`;
  };
  const signed = (value) => `${value > 0 ? "+" : ""}${Math.round(num(value) * 100)}`;
  const heat = (value, thresholds) => {
    let level = 1;
    for (const t of thresholds) if (value >= t) level += 1;
    return `h${Math.min(5, level)}`;
  };
  const placeholder = (why) => `<span class="ar-ph"${tipAttr(why)}>…</span>`;
  const muted = (text) => `<span class="ar-muted">${esc(text)}</span>`;

  // ---- the files ----------------------------------------------------------------------------
  const fileUrl = (path) => `/api/projects/${encodeURIComponent(view.projectId)}/files/raw?${new URLSearchParams({ path, revision: view.recs.revision })}`;

  async function readJson(path) {
    try {
      return await view.api(fileUrl(path));
    } catch (error) {
      throw new Error(error instanceof SyntaxError ? `${path} isn't valid JSON.` : `${path} couldn't be read: ${error.message}`);
    }
  }

  // data.json, once per revision; Mentions to win's rows only when that page opens.
  function needData(current) {
    if (!current.dataLoad) {
      current.dataLoad = readJson(`${ROOT}/data.json`)
        .then((data) => { current.data = data && typeof data === "object" ? data : {}; })
        .catch((error) => { current.dataError = error.message; });
    }
    return current.dataLoad;
  }

  function needMentions(current) {
    if (!current.mentionsLoad) {
      const parts = (current.recs.files || []).filter((path) => path.startsWith(`${ROOT}/mentions-to-win/`));
      current.mentionsLoad = Promise.all(parts.map(readJson)).then((files) => {
        const rows = {};
        files.forEach((file, index) => {
          const agent = file?.agent || parts[index].split("/").pop().replace(/(-\d+)?\.json$/, "");
          (rows[agent] = rows[agent] || []).push(...(Array.isArray(file?.rows) ? file.rows : []));
        });
        current.mentions = rows;
      }).catch((error) => { current.mentionsError = error.message; });
    }
    return current.mentionsLoad;
  }

  // ---- mounting -----------------------------------------------------------------------------
  function pageFromLocation() {
    const match = window.location.pathname.match(/^\/agent-recs\/([a-z0-9-]{1,60})$/);
    return match ? match[1] : "";
  }

  function mount(main, options) {
    const fresh = !view || view.projectId !== options.projectId;
    if (fresh) view = { ...options, recs: null, error: null, agent: 0, tables: {} };
    else Object.assign(view, options);
    view.main = main;
    view.page = pageFromLocation();
    render();
    if (fresh) load(view);
  }

  // Leaving the tab drops what it read, so coming back shows the files' newest revision.
  function close() {
    view = null;
    hideTip();
  }

  async function load(current) {
    try {
      const recs = await current.api(`/api/projects/${encodeURIComponent(current.projectId)}/agent-recs`);
      if (view !== current) return;
      current.recs = recs;
    } catch (error) {
      if (view !== current) return;
      current.error = error.message || "Agent Recs couldn't load.";
    }
    if (view === current) render();
  }

  // ---- layout: Work's menu on the left, the page on the right --------------------------------
  function render() {
    const current = view;
    const main = current.main;
    if (!main.querySelector(".agent-recs-view")) {
      main.innerHTML = `<section class="agent-recs-view">
        <header class="workspace-header"><h1>Agent Recs</h1></header>
        <div class="ar-body"></div>
      </section>`;
      bind(main.querySelector(".agent-recs-view"));
    }
    const body = main.querySelector(".ar-body");
    const recs = current.recs;
    if (current.error && !recs) { body.innerHTML = `<p class="ar-empty">${esc(current.error)}</p>`; return; }
    if (!recs) { body.innerHTML = '<p class="ar-empty">Reading agent recs…</p>'; return; }
    if (!recs.recs) {
      body.innerHTML = `<p class="ar-empty">${esc(recs.problem || "This project has no agent recs yet. They show here once agent-recs/recs.json is in its files.")}</p>`;
      return;
    }
    const manifest = recs.recs;
    const pages = manifest.pages;
    const page = pages.find((item) => item.id === current.page) || pages[0];
    current.pageId = page.id;
    const link = (item) => `<a class="ar-it${item.id === page.id ? " on" : ""}" href="${esc(pathFor(item.id))}" data-ar-page="${esc(item.id)}"${tipAttr(item.tip || STATE_WORD[item.state])}>${item.state ? `<span class="dot ${STATE_DOT[item.state] || "none"}"></span>` : ""}<span>${esc(item.name)}</span></a>`;
    body.innerHTML = `
      <div class="ar-pick-wrap"><select class="ar-pick" aria-label="Page" data-ar-pick>${pages.map((item) => `<option value="${esc(item.id)}"${item.id === page.id ? " selected" : ""}>${esc(item.name)}</option>`).join("")}</select></div>
      <div class="ar-layout">
        <nav class="ar-side" aria-label="Agent Recs pages">${pages.map(link).join("")}</nav>
        <div class="ar-main"><h2 class="ar-title">${esc(page.name)}</h2><div class="ar-page"></div></div>
      </div>`;
    renderPage(current, page);
  }

  function pathFor(id) {
    const project = new URLSearchParams(window.location.search).get("project");
    return `/agent-recs/${id}${project ? `?project=${encodeURIComponent(project)}` : ""}`;
  }

  async function renderPage(current, page) {
    const host = () => current.main.querySelector(".ar-page");
    const renderer = PAGES[page.id];
    if (!renderer) {
      host().innerHTML = `<p class="ar-empty">Tin doesn't show "${esc(page.id)}" pages yet. ${esc(PAGE_LIST)}</p>`;
      return;
    }
    if (renderer.needs !== "copy" && !current.data) {
      host().innerHTML = '<p class="ar-empty">Reading the numbers…</p>';
      await needData(current);
      if (page.id === "mentions-to-win") await needMentions(current);
      if (view !== current || current.pageId !== page.id || !host()) return;
    } else if (page.id === "mentions-to-win" && !current.mentions) {
      await needMentions(current);
      if (view !== current || current.pageId !== page.id || !host()) return;
    }
    if (renderer.needs !== "copy" && current.dataError) { host().innerHTML = `<p class="ar-empty">${esc(current.dataError)}</p>`; return; }
    const ctx = context(current);
    const missing = (renderer.keys || []).filter((key) => ctx.D[key] == null);
    if (missing.length) {
      host().innerHTML = `<p class="ar-empty">This page reads ${missing.map((key) => `"${key}"`).join(" and ")} from ${ROOT}/data.json, which ${missing.length > 1 ? "aren't" : "isn't"} there yet.</p>`;
      return;
    }
    try {
      host().innerHTML = renderer.html(ctx);
      renderer.after?.(ctx, host());
    } catch (error) {
      host().innerHTML = `<p class="ar-empty">This page couldn't be drawn from the files: ${esc(error.message)}</p>`;
    }
  }
  const PAGE_LIST = "Pages it shows: MCP test, Search demand, Open groups, Volume and ease, Simulated interventions, Interventions, Mentions to win and Process setup.";

  // Everything a page reads: the numbers (D), the words (C), its headings (HD) and the column
  // tips (HT), the agents and the toggle's choice.
  function context(current) {
    const manifest = current.recs.recs;
    const C = manifest.copy && typeof manifest.copy === "object" ? manifest.copy : {};
    const agents = Array.isArray(manifest.agents) && manifest.agents.length ? manifest.agents : [{ key: "claude", name: "Claude Code" }, { key: "codex", name: "Codex" }];
    const D = { ...(current.data || {}) };
    if (current.mentions) D.MW = { ...(D.MW || {}), ...current.mentions };
    const agent = Math.min(current.agent, agents.length - 1);
    return {
      current, D, C, HD: C.heads || {}, HT: C.ht || {}, brand: manifest.brand || "",
      agents, AN: agents.map((a) => a.name), AK: agents.map((a) => a.key), AG: agent, a: agents[agent].key, nm: agents[agent].name,
    };
  }

  // ---- pieces every page uses --------------------------------------------------------------
  const sec = (title, body) => `<section class="ar-sec">${title ? `<h3>${esc(title)}</h3>` : ""}${body}</section>`;
  const statusDot = (state, tip) => (state ? `<span class="ar-st"${tipAttr(tip || STATE_WORD[state])}><span class="dot ${STATE_DOT[state] || "none"}"></span></span>` : "");
  const agentClass = (ctx, label) => { const i = ctx.AN.indexOf(label); return i >= 0 ? `ar-ag${i}` : ""; };
  const headLabel = (ctx, label) => { const cls = agentClass(ctx, label); return cls ? `<span class="${cls}">${esc(label)}</span>` : esc(label); };
  const heatCell = (value, thresholds, text, tip) => (value == null ? "" : `<span class="ar-hx ${heat(value, thresholds)}"${tipAttr(tip)}>${text}</span>`);
  const effortBars = (row) => `<span class="ar-effort"${tipAttr(row.who)}>${[1, 2, 3].map((j) => `<i class="${j <= row.effort ? "on" : ""}"></i>`).join("")}</span>`;

  function agentToggle(ctx) {
    if (ctx.agents.length < 2) return "";
    return `<div class="tin-segmented ar-agents" role="group" aria-label="Agent">${ctx.agents.map((item, i) => `<button class="tin-segment ar-ag${i}${i === ctx.AG ? " is-active" : ""}" type="button" data-ar-agent="${i}" aria-pressed="${i === ctx.AG}">${esc(item.name)}</button>`).join("")}</div>`;
  }

  // A plain table: heads are labels, or [label] for a right-aligned number column.
  function simpleTable(ctx, heads, rows) {
    const th = (h) => (Array.isArray(h) ? `<th class="r"${tipAttr(ctx.HT[h[0]])}>${headLabel(ctx, h[0])}</th>` : `<th${tipAttr(ctx.HT[h])}>${headLabel(ctx, h)}</th>`);
    return `<div class="ar-scroll"><table class="ar-table is-compact"><thead><tr>${heads.map(th).join("")}</tr></thead><tbody>${rows.map((row) => `<tr>${row.map((cell, i) => `<td${Array.isArray(heads[i]) ? ' class="r"' : ""}>${cell}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  }

  // A paged, sortable table. cols: {h, r (number), w (wraps), v(row) sort value, f(row) cell}.
  // o: {sort, tot (a totals row), grp (a row of column groups above the heads), cls}.
  function pagedTable(ctx, id, cols, rows, o = {}) {
    const tables = ctx.current.tables;
    const kept = tables[id];
    tables[id] = kept && kept.n === rows.length ? Object.assign(kept, { cols, rows, o, ctx }) : { cols, rows, o, ctx, n: rows.length, sort: o.sort ?? -1, dir: -1, page: 0 };
    return `<div class="ar-ptable" data-ar-table="${esc(id)}">${tableInner(tables[id], id)}</div>`;
  }

  function tableInner(t, id) {
    const { cols, rows, o, sort, dir, ctx } = t;
    const sorted = sort < 0 ? rows : [...rows].sort((x, y) => {
      const a = cols[sort].v(x), b = cols[sort].v(y);
      return (a > b ? 1 : a < b ? -1 : 0) * dir;
    });
    const pages = Math.max(1, Math.ceil(sorted.length / PAGE_SIZE));
    const page = Math.min(t.page, pages - 1);
    t.page = page;
    const part = sorted.slice(page * PAGE_SIZE, page * PAGE_SIZE + PAGE_SIZE);
    const th = (c, i) => `<th class="${c.r ? "r" : ""}"${tipAttr(ctx.HT[c.h])}${c.v ? ` aria-sort="${i === sort ? (dir < 0 ? "descending" : "ascending") : "none"}"` : ""}>${c.v ? `<button type="button" data-ar-sort="${esc(id)}:${i}">${headLabel(ctx, c.h)}</button>` : headLabel(ctx, c.h)}</th>`;
    const td = (c, row) => `<td class="${[c.r ? "r" : "", c.w ? "w" : ""].join(" ").trim()}">${c.f(row)}</td>`;
    const total = o.tot ? `<tr class="tot">${cols.map((c, i) => `<td class="${c.r ? "r" : ""}">${o.tot[i] ?? ""}</td>`).join("")}</tr>` : "";
    const pager = pages > 1 ? `<div class="ar-pager"><button type="button" data-ar-pg="${esc(id)}:-1"${page ? "" : " disabled"} aria-label="Previous rows">‹</button><span>${page + 1} / ${pages}</span><button type="button" data-ar-pg="${esc(id)}:1"${page < pages - 1 ? "" : " disabled"} aria-label="Next rows">›</button><small>${sorted.length.toLocaleString("en-US")} rows</small></div>` : "";
    return `<div class="ar-scroll"><table class="ar-table ${o.cls || ""}"><thead>${o.grp || ""}<tr>${cols.map(th).join("")}</tr>${total}</thead><tbody>${part.map((row) => `<tr>${cols.map((c) => td(c, row)).join("")}</tr>`).join("")}</tbody></table></div>${pager}`;
  }

  // ---- charts (the artifact's tin-charts, drawn with the dashboard's colors) -----------------
  const SVG = "http://www.w3.org/2000/svg";
  function svgEl(tag, attrs, parent) {
    const node = document.createElementNS(SVG, tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null) continue;
      if (k === "text") node.textContent = v;
      else node.setAttribute(k, v);
    }
    parent?.appendChild(node);
    return node;
  }
  function chartSvg(host, w, h) {
    host.replaceChildren();
    const svg = svgEl("svg", { viewBox: `0 0 ${w} ${h}`, width: "100%", role: "img" });
    svg.style.maxWidth = `${w}px`;
    svg.style.height = "auto";
    host.appendChild(svg);
    return svg;
  }
  // Charts draw at their column's width, never scaled up, and again when it changes.
  function responsive(host, want, draw) {
    host.__arObserver?.disconnect();
    let last = 0;
    const redraw = () => {
      const width = host.clientWidth;
      if (Math.abs(width - last) <= 8) return;
      last = width;
      draw(Math.max(240, Math.min(want, width || want)));
    };
    const observer = new ResizeObserver(redraw);
    host.__arObserver = observer;
    observer.observe(host);
    redraw();
  }
  const linear = (d0, d1, r0, r1) => (v) => r0 + ((v - d0) / (d1 - d0 || 1)) * (r1 - r0);
  const logScale = (d0, d1, r0, r1) => {
    const l0 = Math.log10(Math.max(d0, 1e-9)), l1 = Math.log10(d1);
    return (v) => r0 + ((Math.log10(Math.max(v, d0)) - l0) / (l1 - l0 || 1)) * (r1 - r0);
  };

  // Vertical bars with their value on top and their label under them.
  function columns(host, data, { w = 1000, h = 300, format = String } = {}) {
    responsive(host, w, (W) => {
      const m = { l: 8, r: 8, t: 24, b: 36 };
      const svg = chartSvg(host, W, h);
      const iw = W - m.l - m.r, ih = h - m.t - m.b;
      const max = Math.max(...data.map((d) => d.value)) || 1;
      const step = iw / data.length, bw = step * 0.72;
      const y = linear(0, max, m.t + ih, m.t);
      data.forEach((d, i) => {
        const x = m.l + i * step + (step - bw) / 2;
        svgEl("rect", { x, y: y(d.value), width: bw, height: m.t + ih - y(d.value), rx: 2, class: "ar-bar" }, svg);
        svgEl("text", { x: x + bw / 2, y: y(d.value) - 6, "text-anchor": "middle", text: format(d.value) }, svg);
        svgEl("text", { x: x + bw / 2, y: m.t + ih + 20, "text-anchor": "middle", class: "ar-label", text: d.label }, svg);
      });
      svgEl("line", { x1: m.l, x2: m.l + iw, y1: m.t + ih, y2: m.t + ih, class: "ar-axis" }, svg);
    });
  }

  // Points on a log or linear x and a linear y, with grid lines at the ticks and a tip per point.
  function scatter(host, points, { w = 1000, h = 420, x = {}, y = {} } = {}) {
    const yLabel = document.createElement("div");
    yLabel.className = "ar-axis-label";
    yLabel.textContent = y.label || "";
    const plot = document.createElement("div");
    const xLabel = document.createElement("div");
    xLabel.className = "ar-axis-label is-x";
    xLabel.textContent = x.label || "";
    host.replaceChildren(yLabel, plot, xLabel);
    responsive(plot, w, (W) => {
      const m = { l: 56, r: 12, t: 14, b: 40 };
      const svg = chartSvg(plot, W, h);
      const iw = W - m.l - m.r, ih = h - m.t - m.b;
      const X = (x.type === "log" ? logScale : linear)(x.domain[0], x.domain[1], m.l, m.l + iw);
      const Y = linear(y.domain[0], y.domain[1], m.t + ih, m.t);
      for (const v of y.ticks) {
        svgEl("line", { x1: m.l, x2: m.l + iw, y1: Y(v), y2: Y(v), class: "ar-grid" }, svg);
        svgEl("text", { x: m.l - 8, y: Y(v) + 4, "text-anchor": "end", text: y.format(v) }, svg);
      }
      for (const v of x.ticks) {
        svgEl("line", { x1: X(v), x2: X(v), y1: m.t, y2: m.t + ih, class: "ar-grid" }, svg);
        svgEl("text", { x: X(v), y: m.t + ih + 18, "text-anchor": "middle", text: x.format(v) }, svg);
      }
      svgEl("line", { x1: m.l, x2: m.l + iw, y1: m.t + ih, y2: m.t + ih, class: "ar-axis" }, svg);
      for (const p of points) {
        svgEl("circle", { cx: X(p.x), cy: Y(p.y), r: 3.5, class: "ar-point", tabindex: "0", "data-tip": p.tip }, svg);
      }
    });
  }

  // ---- pages --------------------------------------------------------------------------------
  const PAGES = {};

  // MCP test: one block per step, colour only on each block's dot.
  PAGES["mcp-test"] = {
    keys: ["MCPV2"],
    html(ctx) {
      const M = ctx.D.MCPV2;
      const row = (label, text) => (text ? `<div class="ar-mrow"><div class="ar-mlabel">${label}</div><div class="ar-mtext">${esc(text)}</div></div>` : "");
      const steps = (M.steps || []).map((s, i) => `<div class="ar-step">
        <div class="ar-step-head"><div class="ar-step-no">${String(i + 1).padStart(2, "0")}</div><h3><span class="dot ${STATE_DOT[{ pass: "done", partial: "doing", fail: "waiting" }[s.result]] || "none"}"${tipAttr(RESULT_WORD[s.result])}></span>${esc(s.step)}</h3></div>
        <div class="ar-mrows">${row("Tried", s.tried)}${row("Saw", s.saw)}${row("Costs", s.cost)}${row("Fix", s.fix)}${s.sample ? `<div class="ar-mrow"><div class="ar-mlabel">After the fix</div><div class="ar-sample">${s.sample_title ? `<div class="ar-cap">${esc(s.sample_title)}</div>` : ""}<pre>${esc(s.sample)}</pre></div></div>` : ""}</div>
      </div>`).join("");
      const numbers = (M.numbers || []).map((n) => `<div class="ar-tile"><strong>${esc(n.value)}</strong><span>${esc(n.label)}</span></div>`).join("");
      return `${M.lead ? `<p class="ar-lead">${esc(M.lead)}</p>` : ""}${numbers ? `<div class="ar-tiles">${numbers}</div>` : ""}<div class="ar-steps">${steps}</div>`;
    },
  };

  // Search demand: the headline number, what supports it and what doesn't, then one table.
  PAGES["search-demand"] = {
    keys: ["G"],
    html(ctx) {
      const { D, C, HD } = ctx;
      const api = (g) => { const a = g.api; if (!a) return null; const v = a.apify_users_30d ?? ((a.apify_users || 0) + (a.rapidapi || 0) + (a.npm || 0) + (a.mcp_dirs || 0)); return v || null; };
      const apiTip = (g) => { const a = g.api; return a ? [["Apify users, 30 days", a.apify_users_30d ?? a.apify_users], ["Listings", a.listings], ["Listings in use", a.in_use], ["ClawHub skills", a.clawhub_skills], ["ClawHub downloads", a.clawhub_downloads], ["Apify runs, 30 days", a.apify_runs], ["RapidAPI", a.rapidapi], ["npm downloads", a.npm], ["MCP directories", a.mcp_dirs]].filter((x) => x[1] != null).map((x) => `${x[0]}: ${ix(x[1])}`).join("\n") : ""; };
      const todayTip = (d) => [d.mentioned_n ? `Mentioned: ${d.mentioned_n[0]} of ${d.mentioned_n[1]} answers` : "", d.today_n ? `Recommended: ${d.today_n[0]} of ${d.today_n[1]} answers (${pc1(d.today)})` : ""].filter(Boolean).join("\n");
      const cols = [
        { h: "Group", v: (g) => g.head, f: (g) => esc(g.head) },
        { h: "Google searches", r: 1, v: (g) => num(g.google), f: (g) => ix(g.google) },
        { h: "AI-assistant prompts", r: 1, v: (g) => num(g.ai), f: (g) => ix(g.ai) },
        { h: "API marketplaces", r: 1, v: (g) => api(g) ?? -1, f: (g) => (api(g) == null ? muted("-") : `<span${tipAttr(apiTip(g))}>${ix(api(g))}</span>`) },
        { h: "Agent tasks a month", r: 1, v: (g) => g.tasks ?? g.agent_volume, f: (g) => ix(g.tasks ?? g.agent_volume) },
        { h: "Discovery", r: 1, v: (g) => g.discovery ?? 0, f: (g) => (g.discovery == null ? "" : `<span${tipAttr(`${ix(g.discovery_low)} to ${ix(g.discovery_high)}`)}>${ix(g.discovery)}</span>`) },
        { h: "Reuse", r: 1, v: (g) => g.reuse ?? 0, f: (g) => (g.reuse == null ? "" : ix(g.reuse)) },
        ...ctx.AK.map((key, i) => ({ h: `Mentioned today: ${ctx.AN[i]}`, r: 1, v: (g) => (g[key] || {}).mentioned ?? -1, f: (g) => { const d = g[key] || {}; return d.mentioned == null ? "" : heatCell(d.mentioned, [0.001, 0.05, 0.1, 0.2], pc1(d.mentioned), todayTip(d)); } })),
      ];
      const tasks = D.G.reduce((t, g) => t + num(g.tasks ?? g.agent_volume), 0);
      const discovery = D.G.reduce((t, g) => t + num(g.discovery), 0);
      const said = (title, lines) => (lines && lines.length ? `<div><p><b>${esc(title)}</b></p>${lines.map((line) => `<p>${esc(line)}</p>`).join("")}</div>` : "");
      const lede = said(HD.supports || "Supports it", C.supports) + said(HD.against || "Does not support it", C.against);
      return `<div class="ar-tiles is-one"><div class="ar-tile"${tipAttr(`Discovery ${ix(discovery)}, reuse ${ix(tasks - discovery)}`)}><strong class="is-accent">${ix(tasks)}</strong><span>${esc(C.stat_label || "agent answers a month to the target questions")}</span></div></div>
        ${lede ? `<div class="ar-notes is-two">${lede}</div>` : ""}
        ${sec("", pagedTable(ctx, "demand", cols, D.G, { sort: 5 }))}`;
    },
  };

  // Ease of entry for the agent the toggle picks: its three parts weighed 40/40/20.
  const ease = (ctx, g) => g[ctx.a] || {};
  const easeTip = (d) => `Search decided the answer: 40% × ${pc(d.search_decided)}\nNew products got recommended: 40% × ${pc(d.new_products)}\nCurrent pages are weak: 20% × ${pc(d.pages_weak)}\nEase of entry: ${pc(d.ease)}`;

  PAGES["open-groups"] = {
    keys: ["G"],
    html(ctx) {
      const { D, C, HD } = ctx;
      const E = (g) => ease(ctx, g);
      const cols = [
        { h: "Group", v: (g) => g.head, f: (g) => esc(g.head) },
        { h: "Discovery", r: 1, v: (g) => num(g.agent_volume), f: (g) => ix(g.agent_volume) },
        { h: "Search decided the answer", r: 1, v: (g) => num(E(g).search_decided), f: (g) => { const d = E(g); return d.searched_runs ? `<span${tipAttr(`${d.searched_runs[0]} of ${d.searched_runs[1]} answers`)}>${pc(d.search_decided)}</span>` : pc(d.search_decided); } },
        { h: "New products got recommended", r: 1, v: (g) => num(E(g).new_products), f: (g) => { const d = E(g); return d.new_n ? `<span${tipAttr(`${d.new_n[0]} of ${d.new_n[1]} recommendations`)}>${pc(d.new_products)}</span>` : pc(d.new_products); } },
        { h: "Current pages are weak", r: 1, v: (g) => num(E(g).pages_weak), f: (g) => (E(g).weak_stand_in ? `<span class="ar-muted"${tipAttr("No page check yet: 50% stands in")}>${pc(E(g).pages_weak)}</span>` : pc(E(g).pages_weak)) },
        { h: "Ease of entry", r: 1, v: (g) => num(E(g).ease), f: (g) => heatCell(num(E(g).ease), [0.35, 0.45, 0.55, 0.65], pc(E(g).ease), easeTip(E(g))) },
      ];
      const lede = (C.ease_lede || []).map((line) => `<p>${esc(line)}</p>`).join("");
      return sec(HD.hist || "Groups by ease of entry", `${agentToggle(ctx)}<div class="ar-chart" data-ar-chart="hist"></div>`)
        + sec("", pagedTable(ctx, `open-${ctx.a}`, cols, D.G, { sort: 1 }))
        + (lede ? `<div class="ar-notes">${lede}</div>` : "");
    },
    after(ctx, host) {
      const bins = Array.from({ length: 20 }, (_, i) => ({ label: `${i * 5}%`, value: 0 }));
      ctx.D.G.forEach((g) => { bins[Math.max(0, Math.min(19, Math.floor(num(ease(ctx, g).ease) * 20)))].value += 1; });
      columns(host.querySelector('[data-ar-chart="hist"]'), bins, { w: 1000, h: 300 });
    },
  };

  PAGES["volume-and-ease"] = {
    keys: ["G"],
    html: (ctx) => sec(ctx.HD.scatter || "Agent volume and ease of entry", `${agentToggle(ctx)}<div class="ar-chart" data-ar-chart="scatter"></div>`),
    after(ctx, host) {
      const max = Math.max(10, ...ctx.D.G.map((g) => num(g.agent_volume)));
      const top = 10 ** Math.ceil(Math.log10(max));
      const ticks = [];
      for (let t = 10; t <= top; t *= 10) ticks.push(t);
      const points = ctx.D.G.map((g) => {
        const y = Math.round(num(ease(ctx, g).ease) * 100);
        return { x: Math.max(10, num(g.agent_volume)), y, tip: `${g.head}  ${y}%` };
      });
      scatter(host.querySelector('[data-ar-chart="scatter"]'), points, {
        w: 1000, h: 420,
        x: { type: "log", domain: [10, top], ticks, label: "Discovery a month", format: (v) => v.toLocaleString("en-US") },
        y: { domain: [0, 100], ticks: [0, 50, 100], label: "Ease of entry", format: (v) => `${v}%` },
      });
    },
  };

  // Simulated interventions: today's share of agent answers beside the share the changes would
  // reach, as two fields of 1,000 squares, then every group with its lift per change.
  PAGES["simulated-interventions"] = {
    keys: ["G", "TOTAL_AV"],
    html(ctx) {
      const { D, C, HD, a, nm, brand } = ctx;
      const S2 = D.SIM2 || {}, H2 = (S2.head || {})[a] || {}, A2 = (S2.arms || {})[a] || {};
      const total = num(D.TOTAL_AV) || 1;
      const g_ = (g) => g[a] || {};
      const influenced = (g) => (g.sim ? Math.round(num(g.agent_volume) * num(g_(g).impact_mentioned)) : 0);
      const influencedRec = (g) => (g.sim ? Math.round(num(g.agent_volume) * num(g_(g).impact)) : 0);
      const pending = (D.PENDING || []).includes(a);
      const pendingWhy = `${nm} runs still in progress`;
      const T = D.G.reduce((t, g) => t + num(g.agent_volume) * num(g_(g).mentioned), 0) / total;
      const TR = D.G.reduce((t, g) => t + num(g.agent_volume) * num(g_(g).today), 0) / total;
      const IM = D.G.reduce((t, g) => t + influenced(g), 0), IR = D.G.reduce((t, g) => t + influencedRec(g), 0);
      const RE = IM / total, RR = IR / total;
      const rest = (k) => D.G.reduce((t, g) => t + (g_(g).basis === "sim2" ? 0 : num(g.agent_volume) * num(g_(g)[k])), 0);
      const interval = (h, k) => (h ? ` (90% interval ${pc1((h.lo + rest(k)) / total)} to ${pc1((h.hi + rest(k)) / total)})` : "");
      const dark = T > 0 ? Math.max(1, Math.round(T * 1000)) : 0, mid = Math.round(RE * 1000);
      const field = (title, withChanges, blank) => `<div class="ar-field"><b>${esc(title)}</b><div class="ar-squares">${Array.from({ length: 1000 }, (_, j) => `<i class="ar-sq ${blank ? "l" : j < dark ? "d" : withChanges && j < dark + mid ? "m" : "l"}"></i>`).join("")}</div></div>`;
      const per = (v) => `${ix(v * total)} of ${ix(total)} ${nm} answers a month`;
      const squares = C.squares || {};
      const words = [squares.dark || "Mentioned today", squares.mid || "Reachable with the interventions", squares.light || "Out of reach"];
      const reTip = `${per(RE)}${interval(H2.m, "impact_mentioned")}\nRecommended: ${pc1(RR)}${interval(H2.r, "impact")}`;
      const legend = pending
        ? `<ul class="ar-legend">${["d", "m", "l"].map((k, i) => `<li${tipAttr(pendingWhy)}><i class="ar-sq ${k}"></i>${esc(words[i])}<b>${placeholder(pendingWhy)}</b></li>`).join("")}</ul>`
        : `<ul class="ar-legend"><li${tipAttr(`${per(T)}\nRecommended: ${pc1(TR)}`)}><i class="ar-sq d"></i>${esc(words[0])}<b>${pc1(T)}</b></li><li${tipAttr(reTip)}><i class="ar-sq m"></i>${esc(words[1])}<b>${pc1(RE)}</b></li><li${tipAttr(`${per(1 - T - RE)}\nRecommended: ${pc1(1 - TR - RR)}`)}><i class="ar-sq l"></i>${esc(words[2])}<b>${pc1(1 - T - RE)}</b></li></ul>`;
      const impactTip = (g) => {
        const d = g_(g);
        if (d.basis === "sim2") return `${nm}, ${ARM_NAMES[d.arm] || d.arm}: mentioned rate minus control on buyer questions = ${pc1(d.impact_mentioned)}\nRecommended: ${pc1(d.impact)}`;
        const own = d.own_mentioned, aside = d.controls_mentioned && d.controls_mentioned[0];
        return `${nm}: search decided ${pc(d.search_decided)} × shows up ${pc(d.show ?? D.SHOW)} × mentioned ${own ? `${own[0]} of ${own[1]} runs` : pc(d.works_mentioned)}${aside ? ` (controls named ${brand || "the product"}: set aside)` : ""} = ${pc1(d.impact_mentioned ?? 0)}\nRecommended: ${d.own ? `${d.own[0]} of ${d.own[1]} runs` : pc(d.works)} = ${pc1(d.impact)}`;
      };
      const arms = Array.isArray(C.arms) && C.arms.length ? C.arms : ARMS;
      const armValue = (g, k) => ((g_(g).arms2 || {})[k] || [])[0];
      const armCell = (g, k) => { const x = (g_(g).arms2 || {})[k]; return x ? heatCell(x[0], [0.001, 0.05, 0.15, 0.3], pc1(x[0]), `Recommended: ${pc1(x[1])}`) : ""; };
      const armTotal = (k) => {
        const x = A2[k];
        if (!x || !x.m) return "";
        return `<span${tipAttr(`${ix(x.m.moments)} of ${ix(total)} answers a month, ${x.m.groups} groups${interval({ lo: x.m.lo - rest("impact_mentioned"), hi: x.m.hi - rest("impact_mentioned") }, "impact_mentioned")}\nRecommended: ${pc1(x.r.moments / total)}`)}>${pc1(x.m.moments / total)}</span>`;
      };
      const notSimulated = placeholder("Not simulated yet");
      const cols = [
        { h: "Group", v: (g) => g.head, f: (g) => esc(g.head) },
        { h: "Discovery", r: 1, v: (g) => num(g.agent_volume), f: (g) => ix(g.agent_volume) },
        { h: "Ease of entry", r: 1, v: (g) => num(g_(g).ease), f: (g) => pc(g_(g).ease) },
        ...arms.map(([k, n]) => ({ h: n, r: 1, v: (g) => armValue(g, k) ?? -1, f: (g) => armCell(g, k) })),
        { h: "Expected impact", r: 1, v: (g) => num(g_(g).impact_mentioned), f: (g) => (pending ? placeholder(pendingWhy) : g.sim ? heatCell(num(g_(g).impact_mentioned), [0.001, 0.02, 0.05, 0.1], pc1(g_(g).impact_mentioned ?? 0), impactTip(g)) : notSimulated) },
        { h: "Agent volume influenced", r: 1, v: influenced, f: (g) => (pending ? placeholder(pendingWhy) : g.sim ? heatCell(influenced(g), [1, 30, 100, 400], ix(influenced(g)), `${ix(g.agent_volume)} × ${pc1(g_(g).impact_mentioned ?? 0)}\nRecommended: ${ix(influencedRec(g))}`) : notSimulated) },
      ];
      const tot = ["All groups", ix(total), "", ...arms.map(([k]) => armTotal(k)), pending ? placeholder(pendingWhy) : `<span${tipAttr(reTip)}>${pc1(RE)}</span>`, pending ? placeholder(pendingWhy) : `<span${tipAttr(`Recommended: ${ix(IR)}`)}>${ix(IM)}</span>`];
      const grp = `<tr class="grp"><th colspan="3"></th><th colspan="${arms.length}">${esc(HD.lift || "Mentioned lift by change")}</th><th colspan="2">${headLabel(ctx, nm)}</th></tr>`;
      const tools = (S2.tools || {})[a] || {};
      const toolKinds = [["today", "MCP as installed today"], ["fixed", "Fixed instructions"], ["open", "Open first call"]];
      const toolCell = (k, m) => { const x = tools[k]; return x ? heatCell(x[m] / x.n, [0.001, 0.2, 0.4, 0.6], pc(x[m] / x.n), `${x[m]} of ${x.n} task questions`) : placeholder("Not run"); };
      const installed = tools.today ? sec(HD.installed || "Installed MCP", simpleTable(ctx, ["", ...toolKinds.map((x) => [x[1]])], [["Mentioned", ...toolKinds.map(([k]) => toolCell(k, "mentioned"))], ["Recommended", ...toolKinds.map(([k]) => toolCell(k, "recommended"))]])) : "";
      return sec(HD.squares || "Share of agent answers", `${agentToggle(ctx)}<div class="ar-fields">${field(HD.today || "Today", false, pending)}${field(HD.with || "With the interventions", true, pending)}${legend}</div>`)
        + sec(HD.sim_table || "Changes and impact by group", pagedTable(ctx, `sim-${a}`, cols, D.G, { sort: 1, tot, grp, cls: "is-wide" }))
        + installed;
    },
  };

  // Interventions: every change, its expected lift for the agent the toggle picks and its effort.
  PAGES.interventions = {
    keys: ["IVT", "TOTAL_AV"],
    html(ctx) {
      const { D, C, HD, a } = ctx;
      const rows = D.IVT || [];
      const total = num(D.TOTAL_AV) || 1;
      const areas = { ...AREAS, ...(C.areas || {}) };
      const X = (r) => r[a];
      const max = Math.max(1e-9, ...rows.map((r) => (X(r) ? num(X(r).m) : 0)));
      const notSimulated = placeholder("Not simulated yet");
      const tip = (x, k) => (x.kind === "installed"
        ? `Installed users only, task questions; not part of the discovery headline\n${x.k[k]} of ${x.n} runs against ${x.base[k]} of ${x.base[2]} with the MCP as installed today`
        : `Sum over ${x.groups} groups of discovery × (rate minus control) ÷ ${ix(total)}\n90% interval ${pc1(k ? x.rlo : x.lo)} to ${pc1(k ? x.rhi : x.hi)}\n${x.k[k]} of ${x.n} buyer-question runs`);
      const bar = (x) => `<span class="ar-hbar${x.m > 0 ? "" : " is-zero"}"${tipAttr(tip(x, 0))}><i style="width:${Math.max(2, Math.round((140 * Math.max(0, x.m)) / max))}px"></i><b>${pc1(x.m)}</b></span>`;
      const latest = (r) => (r.latest || {})[a];
      const when = HD.latest_when ? ` (${HD.latest_when})` : "";
      const latestTip = (x) => `Against a control on the same ${x.groups} ${x.tools ? "tasks" : "question groups"}${when}\nMentioned ${signed(x.m)} points, 90% range ${signed(x.lo)} to ${signed(x.hi)}: ${x.k[0]} of ${x.n} runs vs ${x.ck[0]} of ${x.cn}\nRecommended ${signed(x.r)} points, range ${signed(x.rlo)} to ${signed(x.rhi)}: ${x.k[1]} of ${x.n} vs ${x.ck[1]} of ${x.cn}${x.tools ? "\nInstalled users, task questions; control is the MCP as installed today" : ""}`;
      const cols = [
        { h: "Intervention", w: 1, v: (r) => r.name, f: (r) => esc(r.name) },
        { h: "Area", v: (r) => areas[r.area] || r.area, f: (r) => esc(areas[r.area] || r.area) },
        { h: "Groups it applies to", r: 1, v: (r) => r.groups ?? -1, f: (r) => (r.groups == null ? "" : ix(r.groups)) },
        { h: "Expected increase mentioned", v: (r) => (X(r) ? num(X(r).m) : -1), f: (r) => (X(r) ? bar(X(r)) : notSimulated) },
        { h: "Recommended", r: 1, v: (r) => (X(r) ? num(X(r).r) : -1), f: (r) => (X(r) ? `<span${tipAttr(tip(X(r), 1))}>${pc1(X(r).r)}</span>` : notSimulated) },
        { h: "Runs behind it", r: 1, v: (r) => (X(r) ? num(X(r).n) : -1), f: (r) => (X(r) ? ix(X(r).n) : "") },
        { h: "Against control", r: 1, v: (r) => (latest(r) ? num(latest(r).m) : -9), f: (r) => (latest(r) ? `<span${tipAttr(latestTip(latest(r)))}>${signed(latest(r).m)}</span>` : "") },
        { h: "Effort", v: (r) => num(r.effort), f: effortBars },
      ];
      return sec("", agentToggle(ctx) + pagedTable(ctx, `ivt-${a}`, cols, rows, { sort: 3 }));
    },
  };

  // Mentions to win: every page an agent reads that could name the product, by expected increase.
  PAGES["mentions-to-win"] = {
    keys: ["MW"],
    html(ctx) {
      const { D, a, current } = ctx;
      if (current.mentionsError) return `<p class="ar-empty">${esc(current.mentionsError)}</p>`;
      const rows = D.MW[a] || [];
      const sources = D.MW.src || [];
      const brand = D.MW_BRAND || ctx.brand || "The product";
      const max = Math.max(1e-9, ...rows.filter((r) => r.ok !== false).map((r) => num(r.inc)));
      const f2 = (v) => `${num(v).toFixed(v > 0 && v < 0.01 ? 3 : 2)}%`;
      const incTip = (r) => (r.on ? `${brand} on the page today` : `${ix(r.reach)} reach × ${(num(r.p) * 100).toFixed(1)}% mentioned = ${num(r.tasks).toLocaleString("en-US")} tasks a month\n${sources[r.src] || ""}`.trim());
      const cols = [
        { h: "Target page", w: 1, v: (r) => r.url, f: (r) => `<div class="ar-site"${tipAttr(r.url)}>${esc(r.site)}</div><div class="ar-site-title">${esc(r.title)}</div>` },
        { h: "Type", v: (r) => r.type, f: (r) => esc(r.type) },
        { h: "Groups", r: 1, v: (r) => num(r.groups), f: (r) => ix(r.groups) },
        { h: "Reach a month", r: 1, v: (r) => num(r.reach), f: (r) => `<span${tipAttr(r.gtip)}>${ix(r.reach)}</span>` },
        { h: "Expected increase", v: (r) => (r.ok === false ? -1 : num(r.inc)), f: (r) => (r.ok === false ? placeholder(`Not enough test runs yet\n${sources[r.src] || ""}`.trim()) : `<span class="ar-hbar${r.inc ? "" : " is-zero"}"${tipAttr(incTip(r))}><i style="width:${Math.max(2, Math.round((140 * num(r.inc)) / max))}px"></i><b>${f2(r.inc)}</b></span>`) },
        { h: "Effort", v: (r) => num(r.effort), f: effortBars },
      ];
      if (!rows.length) return sec("", `${agentToggle(ctx)}<p class="ar-empty">No pages for ${esc(ctx.nm)} yet in ${ROOT}/mentions-to-win/.</p>`);
      return sec("", agentToggle(ctx) + pagedTable(ctx, `mw-${a}`, cols, rows, { sort: 4 }));
    },
  };

  // Process setup: the research runs and where each stands.
  PAGES["process-setup"] = {
    needs: "copy",
    html(ctx) {
      const runs = ctx.C.runs || [];
      if (!runs.length) return '<p class="ar-empty">No runs listed yet in copy.runs of agent-recs/recs.json.</p>';
      return sec(ctx.HD.runs || "Runs", simpleTable(ctx, ["Run", "State"], runs.map((x) => [`<span${tipAttr(x[2])}>${esc(x[0])}</span>`, statusDot(x[1], x[2])])));
    },
  };

  // ---- events -------------------------------------------------------------------------------
  function bind(root) {
    root.addEventListener("click", (event) => {
      const agent = event.target.closest("[data-ar-agent]");
      if (agent) {
        view.agent = Number(agent.dataset.arAgent);
        const y = window.scrollY;
        render();
        window.scrollTo(0, y);
        return;
      }
      const sort = event.target.closest("[data-ar-sort]");
      if (sort) {
        const [id, index] = sort.dataset.arSort.split(":");
        const t = view.tables[id];
        if (t.sort === Number(index)) t.dir = -t.dir;
        else { t.sort = Number(index); t.dir = -1; }
        t.page = 0;
        root.querySelector(`[data-ar-table="${CSS.escape(id)}"]`).innerHTML = tableInner(t, id);
        return;
      }
      const pager = event.target.closest("[data-ar-pg]");
      if (pager) {
        const [id, step] = pager.dataset.arPg.split(":");
        const t = view.tables[id];
        t.page += Number(step);
        root.querySelector(`[data-ar-table="${CSS.escape(id)}"]`).innerHTML = tableInner(t, id);
        return;
      }
      const link = event.target.closest("[data-ar-page]");
      if (link && event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey) {
        event.preventDefault();
        hideTip();
        view.go(`agent-recs/${link.dataset.arPage}`);
        window.scrollTo(0, 0);
      }
    });
    root.addEventListener("change", (event) => {
      const pick = event.target.closest("[data-ar-pick]");
      if (pick) view.go(`agent-recs/${pick.value}`);
    });
    root.addEventListener("mouseover", (event) => { const t = event.target.closest?.("[data-tip]"); if (t) showTip(t); });
    root.addEventListener("mouseout", (event) => { const t = event.target.closest?.("[data-tip]"); if (t && !t.contains(event.relatedTarget)) hideTip(); });
    root.addEventListener("focusin", (event) => { const t = event.target.closest?.("[data-tip]"); if (t) showTip(t); });
    root.addEventListener("focusout", hideTip);
  }

  // One tooltip for the page, Work's: under the thing it explains, above when there's no room.
  let tipEl = null;
  function showTip(target) {
    const text = target.getAttribute("data-tip");
    if (!text) return;
    if (!tipEl) { tipEl = document.createElement("div"); tipEl.className = "ar-tip"; document.body.append(tipEl); }
    tipEl.textContent = text;
    tipEl.style.display = "block";
    const r = target.getBoundingClientRect();
    const w = tipEl.offsetWidth, h = tipEl.offsetHeight;
    let top = r.bottom + 6;
    if (top + h > window.innerHeight - 8) top = r.top - h - 6;
    tipEl.style.left = `${Math.max(8, Math.min(r.left, window.innerWidth - w - 12))}px`;
    tipEl.style.top = `${top}px`;
  }
  function hideTip() { if (tipEl) tipEl.style.display = "none"; }
  document.addEventListener("scroll", hideTip, true);

  return { mount, close };
})();
