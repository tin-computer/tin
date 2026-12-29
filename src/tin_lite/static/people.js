"use strict";

// People (Paper PEOPLE-A1, C1, C1b, E1–E3, N1, N1b and REQ-A): everyone this project keeps a
// record of, as a grid with segments and the newest note, and one person in a side panel. A
// member picks their ICP (which no run replaces), marks a customer, writes notes, forgets them,
// and ticks people to ask to connect from their own LinkedIn. Tin's workflows write the rest,
// and read the notes the next time they score the person.
window.TinPeople = (() => {
  const PAGE = 50;
  const MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];
  // Why a lead was closed, as the timeline words it.
  const CLOSED_FOR = { customer: "customer", not_a_fit: "not a fit", dont_contact: "do not contact", lost: "lost", excluded_company: "excluded company" };
  const RELATIONSHIP = { connected: "Connected", pending: "Pending", none: "Not connected" };
  // LinkedIn's names for its reactions.
  const REACTIONS = {
    LIKE: "Like", PRAISE: "Celebrate", EMPATHY: "Love", INTEREST: "Insightful",
    APPRECIATION: "Support", ENTERTAINMENT: "Funny",
  };
  const SEGMENTS = [
    // Everyone RB2B or a visitor journeys run named, and people found for their company's visit.
    // The tab opens here when anyone has visited, so imported connections don't bury them.
    { key: "visitors", label: "Visitors" },
    // A good fit who shows interest now, nobody's customer and not closed.
    { key: "leads", label: "Leads" },
    // Whoever reacted, commented, viewed a member's profile, connected with a member since Tin
    // first read their connections, or starred the project's repository.
    { key: "social", label: "Social" },
    { key: "all", label: "All people" },
    // A member's LinkedIn connections, brought in by the export workflow or a CSV, who haven't
    // done anything Tin saw. They stay out of every other segment until they do.
    { key: "connections", label: "Connections" },
    { key: "fit", label: "Good fit" },
    { key: "new", label: "Not connected yet" },
    // Shown once someone has been sent a connection request (#450).
    { key: "invited", label: "Invited" },
    // Shown once someone's last visit came from an ad click.
    { key: "ads", label: "From ads" },
    // Everyone with a universe tag ("universe: Agency"), imported connections included, with
    // the universe in its own column. One tab for all of them, so the row reads the same everywhere.
    { key: "universe", label: "Universe" },
  ];
  // Segments that show only while someone is in them (or they're open).
  const WHEN_ANY = ["visitors", "leads", "social", "connections", "invited", "ads", "universe"];
  // Fit goes from 0 to 100 and intent to 99. Fit's bands (people_icp.py), and the intent an open
  // person with a good fit needs to be a lead (people_intent.py).
  const BANDS = [[80, "Strong fit"], [70, "Good fit"], [1, "Weak fit"], [0, "Not a fit"]];
  const LEAD_INTENT = 20;
  // What each score adds up from: its name, what a level is worth and the most it can give.
  const FIT_PARTS = [
    ["role", "Role", 10, 50], ["company", "Company", 10, 40], ["size", "Size", 1, 3],
    ["likeness", "Like your customers", 1, 3], ["signals", "Signs of a stronger fit", 1, 4],
  ];
  // What others at their company did, as it happened.
  const companyLabel = (detail) => {
    const why = detail.why?.company || "";
    const did = [/\bvisited\b/.test(why) && "visit", /\breplied\b/.test(why) && "reply"].filter(Boolean).join(" and ") || "activity";
    return `${did[0].toUpperCase()}${did.slice(1)} from their company`;
  };
  // News can be about another company they run or work for: then it says which.
  const newsLabel = (detail) => {
    const where = [...new Set((detail.news || []).map((item) => item.elsewhere))];
    return `News at ${where.length === 1 && where[0] ? where[0] : "their company"}`;
  };
  const INTENT_PARTS = [
    ["response", "Answers", 10, 30], ["website", "Website", 10, 30], ["linkedin", "LinkedIn", 10, 10],
    ["company", companyLabel, 10, 20], ["news", newsLabel, 10, 10], ["recency", "How recent", 1, 9],
  ];
  // What a person was on the site when a visitor journeys run last read them.
  // "lead" here is any named visitor, not a lead (a good fit who shows interest), so it says Visitor.
  const WEB_TIER = { lead: "Visitor", new_user: "New user", user: "User" };
  // How their last visit arrived; the value's reason names the source ("Google Ads, keyword …").
  const WEB_SOURCE = { ad: "Ad", organic: "Organic", ai: "AI", social: "Social", referral: "Referral", direct: "Direct" };
  const SOURCE_ORDER = ["ad", "organic", "ai", "social", "referral", "direct"];
  // One collator for every sort: ten thousand imported connections sort in a blink.
  const collate = new Intl.Collator(undefined, { sensitivity: "base", numeric: true }).compare;
  const SORTS = {
    name: (a, b) => collate(a.name, b.name),
    // People without a company go last, A to Z.
    company: (a, b) => (!a.company - !b.company) || collate(a.company || "", b.company || ""),
    fit: (a, b) => fitOf(a) - fitOf(b),
    intent: (a, b) => intentOf(a) - intentOf(b),
    touch: (a, b) => touchOf(a) - touchOf(b),
    // Descending reads ads first, then organic search, AI, social, referral, direct, unknown.
    source: (a, b) => sourceRank(b) - sourceRank(a),
    universe: (a, b) => collate(universeOf(a), universeOf(b)),
  };
  // Sorts that start A to Z; the rest start highest first.
  const ASCENDING = ["name", "company", "universe"];
  const NOT_A_FIT = "none";
  const bandOf = (fit) => (BANDS.find(([least]) => fit >= least) || BANDS[BANDS.length - 1])[1];
  // "87 · Strong fit"
  const ratingText = (fit) => `${fit} · ${bandOf(fit)}`;
  // The fits a member picks from, one a band (people_icp.BY_HAND). The one in the band they are
  // in now is the selected one, or Tin's.
  const BY_HAND = [85, 75, 45, 0];
  const fitOptions = (rating, byMember) => BY_HAND.map((value) => {
    const here = rating !== null && bandOf(rating) === bandOf(value);
    return { value: String(value), label: ratingText(value), tag: !byMember && here ? "Tin" : "", selected: byMember && here };
  });
  const ARROW = '<svg aria-hidden="true" viewBox="0 0 8 10"><path d="M4 1v8M1.2 6.2 4 9l2.8-2.8" /></svg>';
  const OUT = '<svg aria-hidden="true" viewBox="0 0 10 10"><path d="M3 2h5v5M8 2 2.5 7.5" /></svg>';
  const CLOSE = '<svg aria-hidden="true" viewBox="0 0 14 14"><path d="M3 3l8 8M11 3l-8 8" /></svg>';
  const CHEVRON = '<svg class="person-pick-chevron" aria-hidden="true" viewBox="0 0 10 6"><path d="M1 1l4 4 4-4" /></svg>';

  let view = null;
  let hover = null;

  const escape = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const field = (person, key) => person.fields?.[key] || null;
  const fitOf = (person) => {
    const value = field(person, "fit_score")?.value;
    return typeof value === "number" ? value : -1;
  };
  const touchOf = (person) => (person.last_touch ? Date.parse(person.last_touch.at) : 0);
  const intentOf = (person) => Number(field(person, "intent_score")?.value) || 0;
  const isLead = (person) => (person.lead?.status || "open") === "open" && fitOf(person) >= view.fitShown && intentOf(person) >= LEAD_INTENT;
  // Named for a visit: RB2B, a visitor journeys run, or their company's visit.
  const isVisitor = (person) => Boolean(person.visited || field(person, "web_tier"));
  // Only a LinkedIn profile address opens from the name; anything else stays plain text.
  const profileUrl = (person) => (/^https:\/\/www\.linkedin\.com\/in\/[^/?#\s]+\/?$/.test(person?.profile_url || "") ? person.profile_url : "");
  const sourceRank = (person) => {
    const index = SOURCE_ORDER.indexOf(field(person, "web_source")?.value);
    return index < 0 ? SOURCE_ORDER.length : index;
  };
  // "Ad · Google Ads, keyword “epic data warehouse”"
  const sourceText = (source) => (source ? [WEB_SOURCE[source.value] || source.value, source.reason].filter(Boolean).join(" · ") : "");
  // The grid names the place ("Google Ads"); the keyword or campaign after it reads on hover.
  const sourcePlace = (source) => (source?.reason || "").split(",")[0].trim();
  // The column shows only on a project where some visit's source is known.
  const hasSources = () => (view.people || []).some((person) => field(person, "web_source"));
  const peoplePath = (id = "") => `/api/projects/${encodeURIComponent(view.projectId)}/people${id ? `/${encodeURIComponent(id)}` : ""}`;

  function day(value) {
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "";
    const label = `${MONTHS[date.getMonth()]} ${date.getDate()}`;
    return date.getFullYear() === new Date().getFullYear() ? label : `${label}, ${date.getFullYear()}`;
  }

  // "ICP 1: founders who need growth done" reads as "ICP 1" beside a score.
  function icpShort(text) {
    if (!text) return "";
    if (text === NOT_A_FIT) return "no ICP";
    const numbered = text.match(/^(ICP\s*\d+)\s*[:–—-]/i);
    if (numbered) return numbered[1];
    return text.length > 22 ? `${text.slice(0, 21)}…` : text;
  }

  function icpText(value) {
    if (!value) return { text: "—", short: "—", muted: true };
    if (value === NOT_A_FIT) return { text: "None", short: "None", muted: true };
    const numbered = value.match(/^(ICP\s*\d+)\s*[:–—-]/i);
    return { text: value, short: numbered ? numbered[1] : value, muted: false };
  }

  // Each member sees their own LinkedIn: a request of theirs waiting to go out reads "Queued",
  // one Tin sent and not yet answered reads with its day, "Invited oct 16".
  function relationshipLabel(person, relationship) {
    if (person.request === "queued") return "Queued";
    if (relationship === "pending" && person.invited_at) return `Invited ${day(person.invited_at)}`;
    return RELATIONSHIP[relationship] || "—";
  }

  // A request of the viewer's on its way, beside the name: "queued", or "invited oct 16".
  function requestState(person, relationship) {
    if (person.request === "queued") return "queued";
    if (relationship === "pending") return person.invited_at ? `invited ${day(person.invited_at)}` : "invited";
    return "";
  }

  // Beside the name of someone Tin found for a company's visit: the visit was the company's.
  // Drawn, not typed, so the mark sits centred in its ring whatever the font.
  const QUESTION = '<svg viewBox="0 0 14 14" aria-hidden="true"><circle cx="7" cy="7" r="6.25" /><path d="M5.4 5.05a1.6 1.6 0 1 1 2.83 1.03c-.55.45-1.23.75-1.23 1.5v.35" /><circle class="people-company-dot" cx="7" cy="9.75" r=".8" /></svg>';
  const COMPANY_VISIT_TIP = "Company-level visit: Tin found this contact at the company. The visit isn’t theirs.";
  const companyMark = (person) => (person.company_visit
    ? `<span class="people-company-mark" tabindex="0" role="img" aria-label="${escape(COMPANY_VISIT_TIP)}" data-people-tip="${escape(COMPANY_VISIT_TIP)}">${QUESTION}</span>`
    : "");

  // A floating tip for marks inside the grid's cells, which clip anything drawn past them.
  let tip = null;
  function showTip(target) {
    if (!tip) {
      tip = document.createElement("div");
      tip.className = "people-tip";
      tip.id = "people-tip";
      tip.setAttribute("role", "tooltip");
    }
    tip.textContent = target.dataset.peopleTip;
    document.body.append(tip);
    const box = target.getBoundingClientRect();
    const left = box.left + box.width / 2 - tip.offsetWidth / 2;
    tip.style.left = `${Math.max(8, Math.min(innerWidth - tip.offsetWidth - 8, left))}px`;
    const below = box.bottom + 6;
    tip.style.top = `${below + tip.offsetHeight > innerHeight - 8 ? box.top - tip.offsetHeight - 6 : below}px`;
    target.setAttribute("aria-describedby", "people-tip");
  }
  function hideTip() {
    tip?.remove();
  }
  for (const [shown, hidden] of [["mouseover", "mouseout"], ["focusin", "focusout"]]) {
    document.addEventListener(shown, (event) => {
      const target = event.target.closest?.("[data-people-tip]");
      if (target) showTip(target);
    });
    document.addEventListener(hidden, (event) => {
      const target = event.target.closest?.("[data-people-tip]");
      if (target && !target.contains(event.relatedTarget)) hideTip();
    });
  }
  document.addEventListener("scroll", hideTip, true);

  // The name opens their LinkedIn profile in a new tab; the rest of the row opens them here.
  function nameCell(person, relationship) {
    const name = escape(person.name || person.email || "Unnamed");
    const url = profileUrl(person);
    const shown = url
      ? `<a class="people-name-link" href="${escape(url)}" target="_blank" rel="noopener noreferrer" aria-label="${name} on LinkedIn (opens in a new tab)" data-people-profile><span>${name}</span>${OUT}</a>`
      : `<span>${name}</span>`;
    const state = requestState(person, relationship);
    const customer = field(person, "customer")?.value === "yes";
    return `<span class="people-name">${shown}${companyMark(person)}${customer ? "<small>customer</small>" : ""}${state ? `<small class="people-state">${escape(state)}</small>` : ""}</span>`;
  }

  // A value a member set, rather than a run: no run replaces it.
  const memberValue = (value) => value.by === "you" || value.by === "a teammate";
  // Who set a value, as the grid marks it beside a score: "you", or a teammate.
  const setMark = (value) => (value.by === "you" ? "you" : "team");
  const firstName = (person) => (person.name || "").split(/\s+/)[0] || "this person";

  function staleNote(value, person) {
    if (value.stale_reason === "note") {
      const newest = person?.notes?.[0] || person?.note;
      const author = newest?.who || newest?.by;
      const whose = newest?.by === "a teammate" ? `${author[0].toUpperCase()}${author.slice(1)}’s note` : "Your note";
      return `${whose} came after this rating. The next run reads it and rates again.`;
    }
    return `Rated before ${value.definition || "the ICP file"} or Tin’s rating changed. The next run rates again.`;
  }

  // A member's pick, with the score of Tin's it replaced.
  function setNote(value) {
    const who = value.by === "you" ? "Set by you." : "Set by a teammate.";
    const previous = value.previous;
    if (!previous || typeof previous.value !== "number") return who;
    return `${who} Tin rated ${ratingText(previous.value)}${previous.reason ? `: ${previous.reason}` : "."}`;
  }

  function mount(main, options) {
    // A lead's panel (Leads, Campaigns) keeps no list, search or sort: People starts afresh.
    const fresh = !view || view.panelOnly || view.projectId !== options.projectId;
    if (fresh) {
      close();
      view = {
        // No segment until the first list: Visitors when anyone has visited, else All people.
        ...options, people: null, error: null, fitShown: 70, profiles: [], segment: null, query: "",
        sort: { key: "fit", descending: true }, page: 0, picked: new Set(), queueing: false,
        openId: new URLSearchParams(window.location.search).get("person"),
        person: null, personError: null, confirming: false, forgetting: false, forgetError: null,
        ...personState(),
      };
    } else {
      Object.assign(view, options);
    }
    view.main = main;
    view.active = true;
    renderShell();
    load();
    if (view.openId && !document.getElementById("person-panel")) openPerson(view.openId, { focus: false });
    else renderPanel();
  }

  // What belongs to one open person: an open menu, a save in flight, a note being written.
  function personState() {
    return { menu: null, saving: false, fieldError: null, draft: "", editing: null, editDraft: "", noteError: null };
  }

  async function load() {
    const current = view;
    try {
      const listed = await current.api(peoplePath());
      if (view !== current || !current.active) return;
      current.people = listed.people;
      // Only people the member can still ask stay ticked.
      const open = new Set(listed.people.filter((person) => person.requestable).map((person) => person.id));
      current.picked = new Set([...current.picked].filter((id) => open.has(id)));
      current.fitShown = listed.fit_shown;
      current.profiles = listed.profiles || [];
      current.segment ??= listed.people.some(isVisitor) ? "visitors" : "all";
      current.error = null;
    } catch (error) {
      if (view !== current || !current.active) return;
      current.error = error.message;
    }
    renderShell();
    if (current.openId) renderPanel();
  }

  // A universe is a tag written "universe: <name>": the group a CRM list put the person in.
  const UNIVERSE = "universe: ";
  function universeOf(person) {
    const names = (person.tags || []).filter((tag) => tag.startsWith(UNIVERSE) && tag.length > UNIVERSE.length).map((tag) => tag.slice(UNIVERSE.length));
    return names.sort(collate).join(", ");
  }

  function segmentPeople(key) {
    const everyone = view.people || [];
    if (key === "universe") return everyone.filter((person) => universeOf(person));
    if (key === "connections") return everyone.filter((person) => person.imported);
    const people = everyone.filter((person) => !person.imported);
    if (key === "visitors") return people.filter(isVisitor);
    if (key === "leads") return people.filter(isLead);
    if (key === "social") return people.filter((person) => person.social);
    if (key === "fit") return people.filter((person) => fitOf(person) >= view.fitShown);
    if (key === "new") return people.filter((person) => field(person, "linkedin_relationship")?.value === "none");
    if (key === "invited") return people.filter((person) => field(person, "linkedin_relationship")?.value === "pending");
    if (key === "ads") return people.filter((person) => field(person, "web_source")?.value === "ad");
    return people;
  }

  function shown() {
    const query = view.query.trim().toLowerCase();
    const people = segmentPeople(view.segment).filter((person) => !query ||
      [person.name, person.headline, person.company, person.email, field(person, "phone")?.value, field(person, "web_summary")?.value, sourceText(field(person, "web_source")), field(person, "icp")?.value, person.notes_text, ...(person.tags || [])].some((text) => (text || "").toLowerCase().includes(query)));
    const compare = SORTS[view.sort.key];
    return [...people].sort((a, b) => {
      const order = view.sort.descending ? compare(b, a) : compare(a, b);
      return order || collate(a.name, b.name);
    });
  }

  function renderShell() {
    const main = view.main;
    if (!main.querySelector(".people-view")) {
      main.innerHTML = `<section class="product-view workspace-view people-view">
        <header class="workspace-header system-header">
          <h1>People</h1>
          <span class="header-spacer"></span>
          <div class="search-field is-registry">
            <svg aria-hidden="true" viewBox="0 0 13 13"><circle cx="5.5" cy="5.5" r="4" /><path d="M8.5 8.5L12 12" /></svg>
            <input id="people-search" type="search" aria-label="Search people" placeholder="Search people…" />
            <button class="search-clear" type="button" data-clear-people-search aria-label="Clear search" hidden>✕</button>
          </div>
        </header>
        <div class="people-body"></div>
      </section>`;
      const search = main.querySelector("#people-search");
      search.value = view.query;
      search.addEventListener("input", () => {
        view.query = search.value;
        view.page = 0;
        syncSearch();
        renderBody();
      });
      main.querySelector("[data-clear-people-search]").addEventListener("click", () => {
        view.query = "";
        search.value = "";
        view.page = 0;
        syncSearch();
        renderBody();
        search.focus();
      });
    }
    syncSearch();
    renderBody();
  }

  function syncSearch() {
    const box = view.main.querySelector(".people-view .search-field");
    if (!box) return;
    box.hidden = !view.people?.length;
    box.classList.toggle("is-active", Boolean(view.query));
    box.querySelector("[data-clear-people-search]").hidden = !view.query;
  }

  // Ticking people to ask to connect needs the member's own LinkedIn reading on this project.
  function picking() {
    const data = view.requests?.();
    return Boolean(data?.offered && (data.reading || data.browser_only));
  }

  // While people are ticked, the bar lies over the grid's header row (REQ-A, REQ-A3, Paper PJ-A):
  // pinned with it at its height, so nothing under it moves, and the select-all box stays beside it.
  // `fresh` when the header row showed before: the bar fades in over it (people.css).
  function pickedBar(fresh = false) {
    const count = view.picked.size;
    if (!count || !picking()) return "";
    const { ready, line } = window.TinRequests.picked(view.requests());
    return `<div class="people-picked people-selection ${fresh ? "is-new" : ""}" role="region" aria-label="Ticked people">
      <strong>${count} selected</strong>
      <button class="people-picked-clear" type="button" data-people-clear-picked>Clear</button>
      <span class="people-picked-space"></span>
      <p>${escape(line)}</p>
      ${ready ? "" : '<button class="requests-settings-link" type="button" data-people-open-linkedin>Open the LinkedIn card</button>'}
      <button class="button people-picked-send" type="button" data-people-send ${ready && !view.queueing ? "" : "disabled"}>${view.queueing ? "Queueing…" : `Send ${count} ${count === 1 ? "request" : "requests"}`}</button>
    </div>`;
  }

  // When nobody on the list has a box, why (REQ-A4): in the footer beside the count, so it never
  // moves the grid as a tab or a send changes who can be asked.
  function nobodyLine(people) {
    if (!picking() || !people.length || people.some((person) => person.requestable)) return "";
    const why = new Set(people.map((person) => {
      const relationship = field(person, "linkedin_relationship")?.value;
      if (field(person, "customer")?.value === "yes") return "a customer";
      if (relationship === "connected") return "connected to you";
      if (relationship === "pending" || person.request === "queued") return "invited";
      return "";
    }));
    const reasons = ["connected to you", "invited", "a customer"].filter((reason) => why.has(reason));
    const listed = reasons.length > 1 ? `${reasons.slice(0, -1).join(", ")} or ${reasons.at(-1)}` : reasons[0];
    const line = why.has("") ? "No one on this list can be asked right now." : `No one here to ask. Everyone on this list is already ${listed}.`;
    return `<p class="people-nobody">${escape(line)}</p>`;
  }

  function renderBody() {
    // A panel opened from Leads or Campaigns has no People list behind it.
    if (view.panelOnly) return;
    const body = view.main.querySelector(".people-body");
    if (!body) return;
    hideHover();
    if (view.error && !view.people) {
      body.innerHTML = `<div class="decisions-empty"><strong>Tin couldn't load people.</strong><span>${escape(view.error)}</span></div>`;
      return;
    }
    if (!view.people) {
      body.innerHTML = '<div class="view-loading">Loading people…</div>';
      return;
    }
    if (!view.people.length) {
      body.innerHTML = `<div class="decisions-empty"><strong>No people yet.</strong><span>When someone reacts to your LinkedIn posts, Tin adds them here with how well they fit your ICP.</span><button class="button-secondary" type="button" data-people-open-system>Open System</button></div>`;
      body.querySelector("[data-people-open-system]").addEventListener("click", () => view.openSystem?.());
      return;
    }
    const people = shown();
    const pages = Math.max(1, Math.ceil(people.length / PAGE));
    view.page = Math.min(view.page, pages - 1);
    const start = view.page * PAGE;
    const visible = people.slice(start, start + PAGE);
    const pick = picking();
    const pickable = visible.filter((person) => person.requestable);
    const sources = hasSources();
    const universe = view.segment === "universe";
    const ticked = pickable.filter((person) => view.picked.has(person.id)).length;
    const barBefore = body.querySelector(".people-grid > .people-picked:not(.is-leaving)");
    body.innerHTML = `
      <div class="workflow-sections system-sections people-sections" role="tablist" aria-label="People segments">
        ${SEGMENTS.map((segment) => ({ ...segment, count: segmentPeople(segment.key).length })).filter((segment) => !WHEN_ANY.includes(segment.key) || view.segment === segment.key || segment.count).map((segment) => `<button class="workflow-section ${view.segment === segment.key ? "is-active" : ""}" type="button" role="tab" aria-selected="${view.segment === segment.key}" data-people-segment="${escape(segment.key)}">${segment.label} <span>${segment.count.toLocaleString("en-US")}</span></button>`).join("")}
      </div>
      <div class="people-grid">
        ${pickedBar(!barBefore)}
        <table class="tin-table people-table ${pick ? "has-pick" : ""} ${sources ? "has-sources" : ""}">
          <thead><tr>
            ${pick ? `<th class="is-pick" scope="col"><input type="checkbox" data-people-pick-all aria-label="Tick everyone on this page you can ask to connect" ${pickable.length ? "" : "disabled"} ${pickable.length && ticked === pickable.length ? "checked" : ""} /></th>` : ""}
            ${header("name", "Name")}
            ${universe ? header("universe", "Category") : ""}
            ${header("company", "Company")}
            <th class="is-headline" scope="col">Headline</th>
            <th class="is-icp" scope="col">ICP</th>
            ${header("fit", "Fit")}
            ${header("intent", "Intent")}
            ${sources ? header("source", "Came from") : ""}
            ${header("touch", "Last touch")}
          </tr></thead>
          <tbody>${visible.length ? visible.map((person) => row(person, pick, sources, universe)).join("") : `<tr class="is-none"><td colspan="${8 + (pick ? 1 : 0) + (sources ? 1 : 0) + (universe ? 1 : 0)}">${view.query.trim() ? `No one matches “${escape(view.query.trim())}”.` : "No one here yet."}</td></tr>`}</tbody>
        </table>
      </div>
      <footer class="people-pager">
        <code>${people.length ? `${(start + 1).toLocaleString("en-US")}–${(start + visible.length).toLocaleString("en-US")} of ${people.length.toLocaleString("en-US")}` : "0 of 0"}</code>
        ${nobodyLine(people)}
        <span></span>
        ${pages > 1 ? `<div>
          <button type="button" data-people-page="-1" aria-label="Previous page" ${view.page === 0 ? "disabled" : ""}><svg aria-hidden="true" viewBox="0 0 12 12"><path d="M7.5 2.5 4 6l3.5 3.5" /></svg></button>
          <button type="button" data-people-page="1" aria-label="Next page" ${view.page >= pages - 1 ? "disabled" : ""}><svg aria-hidden="true" viewBox="0 0 12 12"><path d="M4.5 2.5 8 6l-3.5 3.5" /></svg></button>
        </div>` : ""}
      </footer>`;
    const all = body.querySelector("[data-people-pick-all]");
    if (all) all.indeterminate = ticked > 0 && ticked < pickable.length;
    bindBody(body, pickable);
    keepLeavingBar(body, barBefore);
  }

  // A bar that went (sent or cleared) stays a moment over the header row, inert: its words fade
  // first, then the bar itself, uncovering the column names, so the two never overlap (Paper
  // PJ-A). The grid re-renders as the requests refresh, so it is put back each time and its fade
  // carries on where it was.
  const BAR_FADE = 220;
  function keepLeavingBar(body, barBefore) {
    const grid = body.querySelector(".people-grid");
    const barNow = grid?.querySelector(":scope > .people-picked:not(.is-leaving)");
    if (barBefore && grid && !barNow && !reducedMotion()) {
      barBefore.classList.remove("is-new");
      barBefore.classList.add("is-leaving");
      barBefore.removeAttribute("role");
      barBefore.inert = true;
      barBefore.setAttribute("aria-hidden", "true");
      view.leavingBar = { node: barBefore, at: performance.now() };
    }
    const leaving = view.leavingBar;
    if (!leaving) return;
    const elapsed = performance.now() - leaving.at;
    if (!grid || barNow || elapsed >= BAR_FADE) {
      leaving.node.remove();
      view.leavingBar = null;
      return;
    }
    grid.prepend(leaving.node);
    for (const part of leaving.node.children) part.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 100, delay: -elapsed, easing: "ease-in", fill: "forwards" });
    leaving.node.animate([{ opacity: 1 }, { opacity: 0 }], { duration: BAR_FADE - 100, delay: 100 - elapsed, easing: "ease-out", fill: "both" });
    clearTimeout(leaving.timer);
    leaving.timer = setTimeout(() => {
      leaving.node.remove();
      if (view.leavingBar === leaving) view.leavingBar = null;
    }, BAR_FADE - elapsed);
  }

  function reducedMotion() {
    return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  }

  // A closed panel leaves the way it came in (people.css), inert, then goes.
  function leave(panel) {
    if (!panel) return;
    panel.removeAttribute("id");
    if (reducedMotion()) return panel.remove();
    panel.inert = true;
    panel.setAttribute("aria-hidden", "true");
    panel.classList.add("is-leaving");
    setTimeout(() => panel.remove(), 240);
  }

  function header(key, label) {
    const active = view.sort.key === key;
    const sort = active ? (view.sort.descending ? "descending" : "ascending") : "none";
    return `<th class="is-${key} is-sortable" scope="col" aria-sort="${sort}">
      <button type="button" data-people-sort="${key}" class="${active ? "is-active" : ""} ${active && !view.sort.descending ? "is-ascending" : ""}">${label}${active ? ARROW : ""}</button>
    </th>`;
  }

  function row(person, pick = false, sources = false, universe = false) {
    const source = field(person, "web_source");
    const icp = field(person, "icp");
    const fit = field(person, "fit_score");
    const relationship = field(person, "linkedin_relationship")?.value;
    const icpLabel = icpText(icp?.value);
    const fitValue = typeof fit?.value === "number" ? fit.value : null;
    const intent = intentOf(person);
    const memberSet = fit && memberValue(fit);
    const fitClass = fitValue === null || fit.stale ? "is-muted" : fitValue >= view.fitShown ? "" : "is-secondary";
    const mark = fit?.stale && fitValue !== null ? "old" : memberSet ? setMark(fit) : "";
    const touch = person.last_touch;
    const picked = view.picked.has(person.id);
    const box = pick
      ? `<td class="is-pick">${person.requestable ? `<input type="checkbox" data-people-pick="${escape(person.id)}" aria-label="Ask ${escape(person.name || "this person")} to connect" ${picked ? "checked" : ""} />` : ""}</td>`
      : "";
    return `<tr tabindex="0" data-person="${escape(person.id)}" class="${person.id === view.openId ? "is-selected" : ""} ${picked ? "is-picked" : ""}" aria-label="${escape(person.name || person.email || "Unnamed")}">
      ${box}<td class="is-name">${nameCell(person, relationship)}</td>
      ${universe ? `<td class="is-universe" title="${escape(universeOf(person))}"><span>${escape(universeOf(person))}</span></td>` : ""}
      <td class="is-company ${person.company ? "" : "is-muted"}" title="${escape(person.company || "")}"><span>${escape(person.company || "—")}</span></td>
      <td class="is-headline"><span>${escape(person.headline || field(person, "web_summary")?.value || "")}</span></td>
      <td class="is-icp ${icpLabel.muted ? "is-muted" : ""}" title="${escape(icpLabel.muted ? "" : icpLabel.text)}"><span class="is-short">${escape(icpLabel.short)}</span><span class="is-full">${escape(icpLabel.text)}</span></td>
      <td class="is-fit ${fitClass}" ${fit ? `data-fit="${escape(person.id)}"` : ""}>${mark ? `<small>${mark}</small>` : ""}<span>${fitValue === null ? "—" : escape(fitValue)}</span></td>
      <td class="is-intent ${!intent ? "is-muted" : intent >= LEAD_INTENT ? "" : "is-secondary"}" title="${escape(field(person, "intent_score")?.reason || "")}"><span>${intent ? escape(intent) : "—"}</span></td>
      ${sources ? `<td class="is-source ${source ? "" : "is-muted"}" title="${escape(sourceText(source))}"><span>${source ? `<strong>${escape(WEB_SOURCE[source.value] || source.value)}</strong>${sourcePlace(source) ? ` · ${escape(sourcePlace(source))}` : ""}` : "—"}</span></td>` : ""}
      <td class="is-touch" title="${touch ? escape(touchLine(touch)) : ""}"><span>${touch ? escape(touchLine(touch)) : "—"}</span></td>
    </tr>`;
  }

  function bindBody(body, pickable = []) {
    body.querySelectorAll("[data-people-segment]").forEach((button) => button.addEventListener("click", () => {
      view.segment = button.dataset.peopleSegment;
      // The Universe tab opens grouped by universe; the other tabs have no such column.
      if (view.segment === "universe") view.sort = { key: "universe", descending: false };
      else if (view.sort.key === "universe") view.sort = { key: "fit", descending: true };
      view.page = 0;
      renderBody();
    }));
    body.querySelectorAll("[data-people-sort]").forEach((button) => button.addEventListener("click", () => {
      const key = button.dataset.peopleSort;
      view.sort = view.sort.key === key ? { key, descending: !view.sort.descending } : { key, descending: !ASCENDING.includes(key) };
      view.page = 0;
      renderBody();
    }));
    body.querySelectorAll("[data-people-page]").forEach((button) => button.addEventListener("click", () => {
      view.page += Number(button.dataset.peoplePage);
      renderBody();
      body.querySelector(".people-grid")?.scrollIntoView({ block: "nearest" });
    }));
    body.querySelectorAll("[data-people-pick]").forEach((box) => {
      // Ticking someone doesn't open them.
      box.closest("td").addEventListener("click", (event) => event.stopPropagation());
      box.addEventListener("keydown", (event) => event.stopPropagation());
      box.addEventListener("change", () => {
        if (box.checked) view.picked.add(box.dataset.peoplePick);
        else view.picked.delete(box.dataset.peoplePick);
        renderBody();
      });
    });
    body.querySelector("[data-people-pick-all]")?.addEventListener("change", (event) => {
      const every = pickable.every((person) => view.picked.has(person.id));
      pickable.forEach((person) => (every ? view.picked.delete(person.id) : view.picked.add(person.id)));
      event.target.checked = !every;
      renderBody();
    });
    body.querySelector("[data-people-clear-picked]")?.addEventListener("click", () => {
      view.picked.clear();
      renderBody();
    });
    body.querySelector("[data-people-open-linkedin]")?.addEventListener("click", () => view.openLinkedInCard?.());
    body.querySelector("[data-people-send]")?.addEventListener("click", () => sendRequests());
    // The name opens their LinkedIn in a new tab, and doesn't open the person here too: the rest
    // of the row does, and the row is its own stop for the keyboard.
    body.querySelectorAll("[data-people-profile]").forEach((link) => {
      link.addEventListener("click", (event) => event.stopPropagation());
      link.addEventListener("keydown", (event) => event.stopPropagation());
    });
    body.querySelectorAll("tbody tr[data-person]").forEach((tr) => {
      tr.addEventListener("click", () => openPerson(tr.dataset.person));
      tr.addEventListener("keydown", (event) => {
        if (event.key !== "Enter" && event.key !== " ") return;
        event.preventDefault();
        openPerson(tr.dataset.person);
      });
    });
    body.querySelectorAll("td[data-fit]").forEach((cell) => {
      cell.addEventListener("pointerenter", () => showHover(cell, fitHover(cell.dataset.fit)));
      cell.addEventListener("pointerleave", hideHover);
    });
  }

  // The reason behind a score, its lineage, and whether it's out of date (PEOPLE-A1 hover).
  function fitHover(id) {
    const person = view.people?.find((item) => item.id === id);
    const fit = person && field(person, "fit_score");
    if (!fit) return "";
    const icp = field(person, "icp");
    const line = [typeof fit.value === "number" ? ratingText(fit.value) : "", icpShort(icp?.value), day(fit.at)].filter(Boolean).join(" · ");
    const reason = memberValue(fit) ? setNote(fit) : fit.reason;
    return `${reason ? `<p>${escape(reason)}</p>` : ""}<code>${escape(line)}</code>${fit.stale ? `<small>${escape(staleNote(fit, person))}</small>` : ""}`;
  }

  function showHover(cell, html) {
    if (!html) return;
    hover ||= Object.assign(document.createElement("div"), { className: "people-hover", role: "tooltip" });
    if (!hover.isConnected) document.body.append(hover);
    hover.innerHTML = html;
    // Under the cell, its right edge on the cell's.
    const rect = cell.getBoundingClientRect();
    hover.style.left = `${Math.max(16, rect.right - 300)}px`;
    hover.style.top = `${rect.bottom - 4}px`;
    hover.classList.add("is-visible");
  }

  function hideHover() {
    hover?.classList.remove("is-visible");
  }

  function setPersonParam(id) {
    const url = new URL(window.location.href);
    if (id) url.searchParams.set("person", id);
    else url.searchParams.delete("person");
    window.history.replaceState(null, "", `${url.pathname}${url.search}`);
  }

  async function openPerson(id, { focus = true } = {}) {
    const current = view;
    const switching = current.openId !== id;
    current.openId = id;
    current.confirming = false;
    current.forgetError = null;
    if (switching || !current.person || current.person.id !== id) {
      current.person = current.people?.find((item) => item.id === id) || null;
      current.personError = null;
      Object.assign(current, personState());
    }
    setPersonParam(id);
    renderPanel();
    syncSelection();
    if (focus) document.getElementById("person-panel")?.focus({ preventScroll: true });
    try {
      const person = await current.api(peoplePath(id));
      if (view !== current || !current.active || current.openId !== id) return;
      current.person = person;
    } catch (error) {
      if (view !== current || !current.active || current.openId !== id) return;
      current.personError = error.message;
    }
    renderPanel();
  }

  function closePerson({ restoreFocus = true } = {}) {
    if (!view?.openId) return;
    const id = view.openId;
    view.openId = null;
    view.person = null;
    view.confirming = false;
    Object.assign(view, personState());
    setPersonParam(null);
    renderPanel();
    syncSelection();
    view.onClose?.(id);
    if (restoreFocus) view.main.querySelector(`tr[data-person="${CSS.escape(id)}"]`)?.focus({ preventScroll: true });
  }

  function syncSelection() {
    if (view.panelOnly) return view.onSelect?.(view.openId);
    view.main.querySelectorAll("tbody tr[data-person]").forEach((tr) => tr.classList.toggle("is-selected", tr.dataset.person === view.openId));
  }

  function fieldRow(label, value, lineage, extra = "", key = "") {
    return `<div class="person-field ${view.menu === key && key ? "is-open" : ""}" ${key ? `data-field="${key}"` : ""}>
      <div class="person-field-line"><span>${label}</span>${value}${lineage && view.menu !== key ? `<code>${escape(lineage)}</code>` : ""}</div>
      ${extra}
    </div>`;
  }

  function lineage(value) {
    return value ? [value.by, day(value.at)].filter(Boolean).join(" · ") : "";
  }

  // A value a member can change: it reads as text and opens a menu (PEOPLE-E1).
  function pick(key, label, muted) {
    const open = view.menu === key;
    return `<button class="person-pick ${muted ? "is-muted" : ""} ${open ? "is-open" : ""}" type="button" data-pick="${key}" aria-haspopup="listbox" aria-expanded="${open}" ${view.saving ? "disabled" : ""}><span>${escape(label)}</span>${CHEVRON}</button>`;
  }

  function menu(key, options, note = "") {
    if (view.menu !== key) return "";
    return `<div class="tin-select-menu person-menu" role="listbox" aria-label="${{icp: "ICP", fit: "Fit"}[key] || "Customer"}">
      ${options.map((option) => `<button class="tin-select-option ${option.selected ? "is-selected" : ""}" type="button" role="option" aria-selected="${Boolean(option.selected)}" data-choose="${escape(option.value)}"><span>${escape(option.label)}</span>${option.tag ? `<code>${escape(option.tag)}</code>` : '<span class="tin-select-marker" aria-hidden="true"></span>'}</button>`).join("")}
      ${note ? `<p>${escape(note)}</p>` : ""}
    </div>`;
  }

  // What a score adds up from, one line a part: its points and why. The points add up to the
  // score. A part of intent with nothing behind it is left out; a fit says where it fell short.
  // The company and its news give 20 together at most, so news can count for nothing: it is said
  // without points. That shared most is why intent's lines don't say how much each can give.
  function partsHtml(value, parts) {
    const levels = value?.detail?.parts;
    if (!levels || !value.value) return "";
    const isFit = parts === FIT_PARTS;
    const lines = parts.filter(([key]) => isFit || levels[key] || value.detail.why?.[key]).map(([key, label, worth, most]) => {
      const why = value.detail.why?.[key] || "";
      const points = isFit || levels[key] ? `<code>${(levels[key] || 0) * worth}${isFit ? `<small>/${most}</small>` : ""}</code>` : "";
      return `<li class="${levels[key] ? "" : "is-none"}"><span>${typeof label === "function" ? escape(label(value.detail)) : label}</span>${points}${why ? `<p>${escape(isFit ? why : why[0].toUpperCase() + why.slice(1))}</p>` : ""}</li>`;
    });
    return `<ul class="person-score-parts">${lines.join("")}</ul>`;
  }

  // What happened at their company that could start a purchase, each with the page that says so.
  function newsHtml(person) {
    const news = field(person, "company_trigger")?.detail?.triggers || [];
    const items = news.map((item) => {
      const on = item.on ? ` <small>${escape(day(`${item.on}T12:00:00`))}</small>` : "";
      const said = /^https?:\/\//.test(item.url || "") ? `<a href="${escape(item.url)}" target="_blank" rel="noopener noreferrer">${escape(item.what)}${OUT}</a>` : escape(item.what);
      const where = item.elsewhere && !item.what.toLowerCase().includes(item.elsewhere.toLowerCase()) ? ` at ${escape(item.elsewhere)}` : "";
      return `<li>${said}${where}${on}</li>`;
    });
    return items.length ? `<ul class="person-news">${items.join("")}</ul>` : "";
  }

  // People's fields, as ["", Fields]: People keeps the ICP and its fit in Fields. A lead's
  // pane draws fit in its header instead (`leadFitHtml`).
  function fieldSections(person) {
    const rows = [];
    const top = rows;
    const icp = field(person, "icp");
    const fit = field(person, "fit_score");
    const relationship = field(person, "linkedin_relationship");
    const customer = field(person, "customer");
    const memberFit = fit && memberValue(fit);
    if (icp) {
      const label = icpText(icp.value);
      top.push(fieldRow("ICP", `<strong class="${label.muted ? "is-muted" : ""}">${escape(label.text)}</strong>`, lineage(icp)));
    }
    {
      const rating = fit && typeof fit.value === "number" ? fit.value : null;
      const label = rating === null ? "—" : ratingText(rating);
      // Tin's own rating is tagged; a member's rating is the selected one.
      const options = fitOptions(rating, memberFit);
      const muted = !fit || fit.stale || rating === null;
      const value = pick("fit", `${fit?.stale && rating !== null ? "old · " : ""}${label}`, muted);
      const lines = [];
      if (memberFit) {
        lines.push(`<p>${escape(setNote(fit))}</p>`);
        lines.push(`<button class="person-field-action" type="button" data-use-tin-score ${view.saving ? "disabled" : ""}>Use Tin’s score</button>`);
      } else if (fit) {
        if (fit.reason) lines.push(`<p>${escape(fit.reason)}</p>`);
        if (fit.stale) lines.push(`<p class="is-quiet">${escape(staleNote(fit, person))}</p>`);
        lines.push(partsHtml(fit, FIT_PARTS));
      }
      top.push(fieldRow(
        "Fit",
        value,
        fit ? lineage(fit) : "",
        [menu("fit", options, "Your rating replaces Tin’s, and later runs keep it."), lines.length ? `<div class="person-field-notes">${lines.join("")}</div>` : ""].join(""),
        "fit",
      ));
      const intent = field(person, "intent_score");
      if (intent?.value) {
        rows.push(fieldRow("Intent", `<strong>${escape(intent.value)}</strong>`, lineage(intent), `<div class="person-field-notes">${partsHtml(intent, INTENT_PARTS) || `<p>${escape(intent.reason)}</p>`}</div>`));
      }
      const news = newsHtml(person);
      if (news) rows.push(fieldRow("At their company", "", "", `<div class="person-field-notes">${news}</div>`));
    }
    // A request of the viewer's waiting to go out says when, and can be cancelled (REQ-C2).
    const queued = person.request === "queued";
    if (relationship || queued) {
      const notes = queued
        ? `<div class="person-field-notes"><p>${escape(window.TinRequests.waitingText(person.queued, view.requests?.()))}</p>${person.queued?.sending ? "" : `<button class="person-field-action is-quiet" type="button" data-cancel-request ${view.saving ? "disabled" : ""}>Cancel request</button>`}</div>`
        : "";
      const since = queued && person.queued ? `you · ${day(person.queued.queued_at)}` : lineage(relationship);
      rows.push(fieldRow("LinkedIn", `<strong>${escape(relationshipLabel(person, relationship?.value))}</strong>`, since, notes));
    }
    // Who on the team can introduce them, as Slack says it: read from People, never LinkedIn.
    if (person.way_in) rows.push(fieldRow("Way in", `<strong class="person-way-in">${escape(person.way_in)}</strong>`, ""));
    // The team's labels, such as the outreach group they were added in (MCP's tag_people).
    if (person.tags?.length) rows.push(fieldRow("Tags", `<strong>${escape(person.tags.join(", "))}</strong>`, ""));
    // Numbers on file for a good or strong lead, each one a call away.
    const phone = field(person, "phone");
    if (phone?.value) {
      const numbers = phone.value.split(",").map((number) => number.trim()).filter(Boolean);
      rows.push(fieldRow(
        "Phone",
        `<span class="person-phones">${numbers.map((number) => `<a href="tel:${escape(number.replace(/[^+\d]/g, ""))}">${escape(number)}</a>`).join("")}</span>`,
        lineage(phone),
        phone.reason ? `<div class="person-field-notes"><p>${escape(phone.reason)}</p></div>` : "",
      ));
    }
    const web = field(person, "web_tier");
    if (web) {
      const summary = field(person, "web_summary");
      const lines = [summary?.value, web.reason ? `Stopped at ${web.reason}` : ""].filter(Boolean);
      rows.push(fieldRow(
        "On the site",
        `<strong>${escape(WEB_TIER[web.value] || web.value)}</strong>`,
        lineage(web),
        lines.length ? `<div class="person-field-notes">${lines.map((line) => `<p>${escape(line)}</p>`).join("")}</div>` : "",
      ));
    }
    const source = field(person, "web_source");
    if (source) {
      rows.push(fieldRow(
        "Came from",
        `<strong>${escape(WEB_SOURCE[source.value] || source.value)}</strong>`,
        lineage(source),
        source.reason ? `<div class="person-field-notes"><p>${escape(source.reason)}</p></div>` : "",
      ));
    }
    const isCustomer = customer?.value === "yes";
    rows.push(fieldRow(
      "Customer",
      pick("customer", isCustomer ? "Yes" : "No", !isCustomer),
      customer ? lineage(customer) : "",
      [
        menu("customer", [
          { value: "yes", label: "Yes", selected: isCustomer },
          { value: "no", label: "No", selected: Boolean(customer) && !isCustomer },
        ]),
        isCustomer ? `<div class="person-field-notes"><p>${customer.reason ? `${escape(customer.reason)}. ` : ""}Tin leaves customers, and everyone else at their company, out of invitations and reach lists.</p></div>` : "",
      ].join(""),
      "customer",
    ));
    const error = view.fieldError ? `<p class="person-error" role="alert">${escape(view.fieldError)}</p>` : "";
    return [
      top === rows ? "" : `<section class="person-section"><h3>Fit</h3>${top.join("")}</section>`,
      `<section class="person-section"><h3>Fields <span>${rows.length}</span></h3>${rows.join("")}${error}</section>`,
    ];
  }

  // Notes the team wrote about the person, newest first (PEOPLE-N1).
  function notesHtml(person) {
    if (!person.notes) return "";
    const writing = view.draft.trim().length > 0;
    const composer = `<div class="person-note-composer ${writing ? "is-writing" : ""}">
      <textarea data-note-draft rows="${writing ? 3 : 1}" aria-label="Add a note" placeholder="Add a note about ${escape(firstName(person))}…" maxlength="2000">${escape(view.draft)}</textarea>
      ${writing ? `<div class="person-note-actions">
        <button class="person-note-cancel" type="button" data-note-cancel>Cancel</button>
        <button class="button person-note-save" type="button" data-note-save ${view.saving ? "disabled" : ""}>${view.saving ? "Saving…" : "Save note"}</button>
      </div>` : ""}
    </div>`;
    const notes = person.notes.map((note) => {
      if (view.editing === note.id) {
        return `<div class="person-note is-editing" data-note-id="${escape(note.id)}">
          <textarea data-note-edit rows="3" aria-label="Edit note" maxlength="2000">${escape(view.editDraft)}</textarea>
          <div class="person-note-actions">
            <button class="person-note-cancel" type="button" data-note-edit-cancel>Cancel</button>
            <button class="button person-note-save" type="button" data-note-edit-save ${view.saving ? "disabled" : ""}>${view.saving ? "Saving…" : "Save"}</button>
          </div>
        </div>`;
      }
      const meta = [note.who || note.by, day(note.at), note.edited ? "edited" : ""].filter(Boolean).join(" · ");
      return `<div class="person-note" data-note-id="${escape(note.id)}">
        <p>${escape(note.body)}</p>
        <div class="person-note-meta"><code>${escape(meta)}</code>${note.mine ? `<span>
          <button type="button" data-note-edit-start ${view.saving ? "disabled" : ""}>Edit</button>
          <button type="button" data-note-delete ${view.saving ? "disabled" : ""}>Delete</button>
        </span>` : ""}</div>
      </div>`;
    }).join("");
    const error = view.noteError ? `<p class="person-error" role="alert">${escape(view.noteError)}</p>` : "";
    return `<section class="person-section person-notes"><h3>Notes ${person.notes.length ? `<span>${person.notes.length}</span>` : ""}</h3>${composer}${error}${notes}</section>`;
  }

  // Who was behind an event, for the viewer: "you", a teammate's first name, or "a teammate"
  // (TEAM-A, TEAM-C). Older answers only say whether it was yours.
  const whoOf = (item) => item.who || (item.yours === true ? "you" : item.yours === false ? "a teammate" : null);
  const possessive = (who) => (who === "you" ? "your" : `${who}’s`);

  // A visit reads as its day alone; the Visitors segment and Came from already say it was one.
  function touchLine(touch) {
    const text = touchText(touch);
    return text ? `${day(touch.at)} · ${text}` : day(touch.at);
  }

  // The grid's Last touch: "reacted to you", "invited by Mira".
  function touchText(touch) {
    if (touch.kind === "visited") return "";
    if (touch.kind === "starred") return "starred on GitHub";
    const who = whoOf(touch);
    if (!who) return touch.kind;
    if (touch.kind === "reacted") return `reacted to ${who}`;
    if (touch.kind === "commented") return `replied to ${who}`;
    if (touch.kind === "viewed") return `viewed ${who}`;
    if (touch.kind === "invited") return `invited by ${who}`;
    if (touch.kind === "accepted") return `connected with ${who}`;
    if (touch.kind === "connected") return `connected to ${who}`;
    if (touch.kind === "new_connection") return `new connection of ${who}`;
    return touch.kind;
  }

  function eventText(event) {
    const who = whoOf(event);
    const whose = event.company_page ? "a company page post" : who ? `${possessive(who)} post` : "a post";
    if (event.kind === "reacted") {
      const reaction = REACTIONS[event.reaction];
      return `Reacted to ${whose}${reaction ? ` with ${reaction}` : ""}`;
    }
    if (event.kind === "commented") return `Commented on ${whose}`;
    // A view is of the profile of the member whose LinkedIn the run read.
    if (event.kind === "viewed") return `Viewed ${who ? possessive(who) : "a"} profile`;
    // A request is the member's whose LinkedIn sent it.
    if (event.kind === "invited") return who && who !== "you" ? `${who[0].toUpperCase()}${who.slice(1)} sent a connection request` : "Connection request sent";
    if (event.kind === "accepted") return who && who !== "you" ? `Accepted ${possessive(who)} connection request` : "Accepted your connection request";
    if (event.kind === "withdrawn") return "Connection request withdrawn";
    // A connection read from the member's own LinkedIn list, dated when they connected.
    if (event.kind === "connected") return who && who !== "you" ? `Connected with ${who} on LinkedIn` : "Connected with you on LinkedIn";
    // A connection made after Tin first read the member's list.
    if (event.kind === "new_connection") return who && who !== "you" ? `Became ${possessive(who)} new connection on LinkedIn` : "Became your new connection on LinkedIn";
    if (event.kind === "starred") return event.repository ? `Starred ${event.repository} on GitHub` : "Starred on GitHub";
    // A visit's active time is its number from PostHog, the same one intent reads.
    if (event.kind === "visited") {
      const active = typeof event.active_seconds === "number" ? ` · active ${stay(event.active_seconds)}` : "";
      return `${event.summary ? `Visited: ${event.summary}` : "Visited the site"}${active}`;
    }
    if (event.kind === "status_changed") {
      const reason = CLOSED_FOR[event.close_reason];
      const status = event.status === "closed" ? `Closed${reason ? `: ${reason}` : ""}` : event.status === "handed_over" ? "Handed over" : "Reopened";
      return event.note ? `${status}. ${event.note}` : status;
    }
    if (event.kind === "messaged") return who && who !== "you" ? `${who[0].toUpperCase()}${who.slice(1)} sent a message` : "Message sent";
    if (event.kind === "replied") return who && who !== "you" ? `Replied to ${who}` : "Replied";
    return event.kind;
  }

  // Seconds on a page as the visit summary words them: "10s", "1m 05s".
  function stay(seconds) {
    if (typeof seconds !== "number") return "";
    return seconds >= 60 ? `${Math.floor(seconds / 60)}m ${String(seconds % 60).padStart(2, "0")}s` : `${seconds}s`;
  }

  // A visit's pages in the order they read them, each opening the page, with the time on it,
  // where they were, their device and the visit's time open and active, and the session's
  // PostHog recording when there is one.
  function visitHtml(event) {
    const pages = (event.pages || []).map((page) => {
      const path = escape(page.path);
      const opened = page.url
        ? `<a href="${escape(page.url)}" target="_blank" rel="noopener noreferrer">${path}${OUT}</a>`
        : `<span>${path}</span>`;
      return `<li>${opened}<code>${escape(stay(page.seconds))}</code></li>`;
    }).join("");
    const replay = event.replay_url
      ? `<a class="person-visit-replay" href="${escape(event.replay_url)}" target="_blank" rel="noopener noreferrer">Watch the recording in PostHog${OUT}</a>`
      : "";
    // Where they were and on what, and how long the pages were open and they were active, as
    // one plain line under the pages; each part only where PostHog measured it.
    const facts = [
      event.location,
      event.device,
      typeof event.open_seconds === "number" && event.open_seconds > 0 ? `open ${stay(event.open_seconds)}` : "",
      typeof event.active_seconds === "number" ? `active ${stay(event.active_seconds)}` : "",
    ].filter(Boolean).join(" · ");
    const measured = facts ? `<p class="person-visit-facts">${escape(facts)}</p>` : "";
    return `<div class="person-visit">${pages ? `<ol>${pages}</ol>` : ""}${measured}${replay}</div>`;
  }

  function timelineHtml(person) {
    if (!person.events) return view.personError ? "" : '<section class="person-section"><h3>Timeline</h3><p class="person-quiet">Loading…</p></section>';
    // A new connection says it once: its `connected` event at the same moment is the same fact.
    const events = person.events.filter((event) => !(event.kind === "connected" && person.events.some((other) => other.kind === "new_connection" && other.at === event.at)));
    if (!events.length) return "";
    const rows = events.map((event) => {
      const content = `<code>${escape(day(event.at))}</code><span>${escape(eventText(event))}</span>`;
      const visit = event.kind === "visited" && (event.pages?.length || event.replay_url);
      // A visit lists its pages and links its PostHog recording under it; a post opens itself.
      const link = visit ? "" : event.post_url || event.replay_url;
      const shown = link
        ? `<a class="person-event" href="${escape(link)}" target="_blank" rel="noopener noreferrer">${content}${OUT}</a>`
        : `<div class="person-event${visit ? " has-visit" : ""}">${content}</div>`;
      const pages = visit ? visitHtml(event) : "";
      return `${shown}${pages}${event.action ? `<p class="person-event-note">Suggested: ${escape(event.action)}</p>` : ""}`;
    }).join("");
    return `<section class="person-section"><h3>Timeline <span>${events.length}</span></h3>${rows}</section>`;
  }

  function footerHtml(person) {
    if (view.confirming) {
      const name = person.name || "this person";
      const files = ["engagers", "profile viewers"].includes(person.added?.by) ? " The list in Files drops them at the next run." : "";
      return `<footer class="person-forget">
        <div>
          <strong>Forget ${escape(name)}?</strong>
          <p>Tin deletes this person’s fields, notes and timeline in ${escape(view.projectName || "this project")} and won’t add them again, even when they ${person.added?.by === "visitors" ? "come back to the site" : "react to a later post or view a profile"}.${files}</p>
          ${view.forgetError ? `<p class="person-forget-error" role="alert">${escape(view.forgetError)}</p>` : ""}
        </div>
        <div class="person-forget-actions">
          <button type="button" data-person-cancel ${view.forgetting ? "disabled" : ""}>Cancel</button>
          <button class="person-forget-confirm" type="button" data-person-confirm ${view.forgetting ? "disabled" : ""}>${view.forgetting ? "Forgetting…" : "Forget"}</button>
        </div>
      </footer>`;
    }
    const added = person.added ? `added ${day(person.added.at)} by ${person.added.by}` : "";
    return `<footer><code>${escape(added)}</code><button class="person-forget-start" type="button" data-person-forget>Forget this person</button></footer>`;
  }

  // Where they work and live, beside the headline, leaving out what the headline already says.
  function workLine(person) {
    const headline = (person.headline || "").toLowerCase();
    return [person.position, person.company, person.location]
      .map((part) => (part || "").trim())
      .filter((part, index, parts) => part && !headline.includes(part.toLowerCase()) && parts.indexOf(part) === index)
      .join(" · ");
  }

  // "Founder at Paywise", with the company in bold, for a lead's pane.
  function roleLine(person) {
    const position = (person.position || "").trim();
    const company = (person.company || "").trim();
    if (position && company) return `${escape(position)} at <strong>${escape(company)}</strong>`;
    return company ? `<strong>${escape(company)}</strong>` : escape(position);
  }

  // A lead's panel (Leads, Campaigns) reads as Paper frame 5: who they are in a header card,
  // then Notes, then one Timeline with their visits in it. Its parts are below; People's own
  // panel keeps the sections above.

  // "Dec 18": a lead's panel writes days as the Leads table does.
  const Day = (value) => {
    const text = day(value);
    return text ? `${text[0].toUpperCase()}${text.slice(1)}` : "";
  };

  // Their fit as the Leads table's bar, with the ICP it is against. The row opens the ratings,
  // as Fit's row did, and a member's own rating can go back to Tin's from there.
  function leadFitHtml(person) {
    const icp = field(person, "icp");
    const fit = field(person, "fit_score");
    const rating = fit && typeof fit.value === "number" ? fit.value : null;
    const memberFit = fit && memberValue(fit);
    const open = view.menu === "fit";
    const options = fitOptions(rating, memberFit);
    const label = icp ? icpText(icp.value) : null;
    // Their intent rides after the ICP, when they have any.
    const intent = intentOf(person);
    const why = [memberFit ? setNote(fit) : fit?.reason, fit?.stale ? staleNote(fit, person) : ""].filter(Boolean).join("\n");
    const bar = rating === null ? '<span class="lead-fit-none">No fit yet</span>' : window.TinLeads?.fitBar?.(rating) || escape(rating);
    const notes = open && memberFit
      ? `<div class="person-field-notes"><p>${escape(setNote(fit))}</p><button class="person-field-action" type="button" data-use-tin-score ${view.saving ? "disabled" : ""}>Use Tin’s score</button></div>`
      : "";
    const error = view.fieldError ? `<p class="person-error" role="alert">${escape(view.fieldError)}</p>` : "";
    return `<div class="person-field lead-head-fit ${open ? "is-open" : ""}" data-field="fit">
        <button class="lead-fit-pick ${fit?.stale ? "is-stale" : ""}" type="button" data-pick="fit" aria-haspopup="listbox" aria-expanded="${open}" aria-label="Fit${rating === null ? "" : ` ${rating}`}${label ? `, ${escape(label.text)}` : ""}" ${why ? `title="${escape(why)}"` : ""} ${view.saving ? "disabled" : ""}>${bar}${label ? `<span class="lead-fit-icp ${label.muted ? "is-muted" : ""}">${escape(label.text)}</span>` : ""}${intent ? `<span class="lead-fit-intent" title="${escape(field(person, "intent_score").reason || "")}">· Intent ${escape(intent)}</span>` : ""}</button>
        ${menu("fit", options, "Your rating replaces Tin’s, and later runs keep it.")}${notes}${error}
      </div>`;
  }

  // Why they have the scores they have, closed until someone asks: the reason, what each score
  // adds up from, and the news at their company.
  function leadScoresHtml(person) {
    const fit = field(person, "fit_score");
    const intent = field(person, "intent_score");
    const block = (title, value, parts) => {
      const added = partsHtml(value, parts);
      return added || (parts === FIT_PARTS && value?.value && value.reason) ? `<div class="lead-score"><h3>${title} ${escape(value.value)}</h3>${parts === FIT_PARTS && value.reason ? `<p>${escape(value.reason)}</p>` : ""}${added}</div>` : "";
    };
    // A fit of 0, or one with no parts, still says why.
    const ruled = fit && !memberValue(fit) && !fit.value && fit.reason ? `<div class="lead-score"><h3>${fit.value === 0 ? "Fit 0" : "No fit yet"}</h3><p>${escape(fit.reason)}</p></div>` : "";
    const news = newsHtml(person);
    const inside = [ruled || (fit && !memberValue(fit) ? block("Fit", fit, FIT_PARTS) : ""), block("Intent", intent, INTENT_PARTS), news ? `<div class="lead-score"><h3>At their company</h3>${news}</div>` : ""].join("");
    return inside ? `<details class="lead-scores" data-scores ${view.scoresOpen ? "open" : ""}><summary>Why these scores</summary>${inside}</details>` : "";
  }

  // One row of pills under the header: their campaign, "Customer" when they are one, then the
  // team's tags, wrapping when there are many.
  function leadChipsHtml(person) {
    const mark = field(person, "customer");
    const customer = mark?.value === "yes" ? `<span class="lead-chip is-customer" title="${escape(mark.reason || "")}">Customer</span>` : "";
    const tags = (person.tags || []).map((tag) => `<span class="lead-chip is-tag">${escape(tag)}</span>`).join("");
    const chips = `${view.campaignPill?.(person) || ""}${customer}${tags}`;
    return chips.trim() ? `<div class="lead-head-chips">${chips}</div>` : "";
  }

  // A request of the viewer's waiting to go out says when, and can be cancelled (REQ-C2).
  function leadQueuedHtml(person) {
    if (person.request !== "queued") return "";
    const cancel = person.queued?.sending ? "" : `<button class="person-field-action is-quiet" type="button" data-cancel-request ${view.saving ? "disabled" : ""}>Cancel request</button>`;
    return `<p class="lead-head-queued">${escape(window.TinRequests.waitingText(person.queued, view.requests?.()))} ${cancel}</p>`;
  }

  // Notes as yellow cards under a small label, newest first, then "+ Add a note".
  function leadNotesHtml(person) {
    if (!person.notes) return "";
    const writing = view.draft.trim().length > 0;
    const composer = `<div class="person-note-composer lead-note-composer ${writing ? "is-writing" : ""}">
      <textarea data-note-draft rows="${writing ? 3 : 1}" aria-label="Add a note" placeholder="+ Add a note" maxlength="2000">${escape(view.draft)}</textarea>
      ${writing ? `<div class="person-note-actions">
        <button class="person-note-cancel" type="button" data-note-cancel>Cancel</button>
        <button class="button person-note-save" type="button" data-note-save ${view.saving ? "disabled" : ""}>${view.saving ? "Saving…" : "Save note"}</button>
      </div>` : ""}
    </div>`;
    const notes = person.notes.map((note) => {
      if (view.editing === note.id) {
        return `<div class="person-note lead-note is-editing" data-note-id="${escape(note.id)}">
          <textarea data-note-edit rows="3" aria-label="Edit note" maxlength="2000">${escape(view.editDraft)}</textarea>
          <div class="person-note-actions">
            <button class="person-note-cancel" type="button" data-note-edit-cancel>Cancel</button>
            <button class="button person-note-save" type="button" data-note-edit-save ${view.saving ? "disabled" : ""}>${view.saving ? "Saving…" : "Save"}</button>
          </div>
        </div>`;
      }
      const who = note.who || note.by || "";
      const meta = [who ? `${who[0].toUpperCase()}${who.slice(1)}` : "", Day(note.at), note.edited ? "edited" : ""].filter(Boolean).join(" · ");
      return `<div class="person-note lead-note" data-note-id="${escape(note.id)}">
        <p>${escape(note.body)}</p>
        <div class="person-note-meta"><span class="lead-note-by">${escape(meta)}</span>${note.mine ? `<span>
          <button type="button" data-note-edit-start ${view.saving ? "disabled" : ""}>Edit</button>
          <button type="button" data-note-delete ${view.saving ? "disabled" : ""}>Delete</button>
        </span>` : ""}</div>
      </div>`;
    }).join("");
    const error = view.noteError ? `<p class="person-error" role="alert">${escape(view.noteError)}</p>` : "";
    return `<section class="lead-section person-notes lead-notes"><h3 class="lead-label">Notes</h3>${notes}${error}${composer}</section>`;
  }

  // A visit inside the timeline: where they were and for how long, its pages with the time on
  // each (a buying page stands out), and the session's recording.
  function leadVisitHtml(event) {
    const buying = view.buyingPages?.() || [];
    const facts = [
      event.location,
      event.device,
      typeof event.open_seconds === "number" && event.open_seconds > 0 ? `${stay(event.open_seconds)} open` : "",
      typeof event.active_seconds === "number" ? `${stay(event.active_seconds)} active` : "",
    ].filter(Boolean).join(" · ");
    const pages = (event.pages || []).map((page) => {
      const path = escape(page.path);
      const opened = page.url ? `<a href="${escape(page.url)}" target="_blank" rel="noopener noreferrer">${path}</a>` : `<span>${path}</span>`;
      return `<li class="${buying.includes(page.path) ? "is-buying" : ""}">${opened}<code>${escape(stay(page.seconds))}</code></li>`;
    }).join("");
    const replay = event.replay_url
      ? `<a class="lead-tl-replay person-visit-replay" href="${escape(event.replay_url)}" target="_blank" rel="noopener noreferrer"><span class="lead-tl-play" aria-hidden="true"><svg viewBox="0 0 8 8"><path d="M1.5 0.5 L7 4 L1.5 7.5 Z" /></svg></span>Watch the recording</a>`
      : "";
    return `${facts ? `<p class="lead-tl-facts">${escape(facts)}</p>` : ""}${pages ? `<ol class="lead-tl-pages">${pages}</ol>` : ""}${replay}`;
  }

  // Everything that happened, newest first, as one line of dots: the newest in green, a visit
  // in yellow with its pages, a message with its words, and last the day they were added.
  function leadTimelineHtml(person) {
    if (!person.events) return view.personError ? "" : '<section class="lead-section lead-timeline"><h3 class="lead-label">Timeline</h3><p class="person-quiet">Loading…</p></section>';
    // A new connection says it once: its `connected` event at the same moment is the same fact.
    const events = person.events.filter((event) => !(event.kind === "connected" && person.events.some((other) => other.kind === "new_connection" && other.at === event.at)));
    const items = events.map((event, index) => {
      const visit = event.kind === "visited";
      const source = visit ? view.visitSource?.(event) || "" : "";
      const text = visit ? `Visited the site${source ? ` · ${source}` : ""}` : eventText(event);
      const title = event.post_url
        ? `<a href="${escape(event.post_url)}" target="_blank" rel="noopener noreferrer">${escape(text)}${OUT}</a>`
        : escape(text);
      const words = view.messageFor?.(event) || "";
      const kind = visit ? "is-visit" : index === 0 ? "is-latest" : "";
      return `<li class="lead-tl-item ${kind}">
          <span class="lead-tl-rail" aria-hidden="true"><span class="lead-tl-dot"></span></span>
          <div class="lead-tl-main">
            <p class="lead-tl-title">${title}</p>
            ${visit ? leadVisitHtml(event) : ""}
            ${words ? `<p class="lead-tl-words">${escape(words)}</p>` : ""}
            ${event.action ? `<p class="person-event-note">Suggested: ${escape(event.action)}</p>` : ""}
          </div>
          <code>${escape(Day(event.at))}</code>
        </li>`;
    }).join("");
    const added = person.added
      ? `<li class="lead-tl-item is-added">
          <span class="lead-tl-rail" aria-hidden="true"><span class="lead-tl-dot"></span></span>
          <div class="lead-tl-main"><p class="lead-tl-title">${escape(view.addedText?.(person.added) || `Added by ${person.added.by}`)}</p></div>
          <code>${escape(Day(person.added.at))}</code>
        </li>`
      : "";
    // The next message a campaign has planned leads, grey, until it goes.
    const next = view.planned?.();
    const planned = next
      ? `<li class="lead-tl-item is-planned" ${next.body ? `title="${escape(next.body)}"` : ""}>
          <span class="lead-tl-rail" aria-hidden="true"><span class="lead-tl-dot"></span></span>
          <div class="lead-tl-main"><p class="lead-tl-title">Planned · ${escape(next.what)}</p></div>
          <code>${escape(next.at ? Day(next.at) : "")}</code>
        </li>`
      : "";
    if (!items && !added && !planned) return "";
    return `<section class="lead-section lead-timeline"><h3 class="lead-label">Timeline</h3><ol class="lead-tl">${planned}${items}${added}</ol></section>`;
  }

  function renderPanel() {
    let panel = document.getElementById("person-panel");
    if (!view?.openId) {
      leave(panel);
      document.body.classList.remove("has-person-panel");
      return;
    }
    const person = view.person;
    if (!panel) {
      panel = document.createElement("aside");
      panel.id = "person-panel";
      panel.className = "person-panel";
      panel.tabIndex = -1;
      panel.setAttribute("aria-labelledby", "person-panel-name");
      panel.addEventListener("keydown", (event) => {
        if (event.key !== "Escape") return;
        // Escape closes what is open inside the panel first: a menu, then a note being edited.
        if (view.menu) {
          const key = view.menu;
          view.menu = null;
          renderPanel();
          document.querySelector(`#person-panel [data-pick="${key}"]`)?.focus();
        } else if (view.editing) {
          view.editing = null;
          renderPanel();
        } else if (event.target.matches("[data-note-draft]") && view.draft.trim()) {
          // A note being written stays; Escape only leaves the box.
          event.target.blur();
        } else {
          closePerson();
        }
      });
      panel.addEventListener("pointerdown", (event) => {
        if (view.menu && !event.target.closest(".person-field.is-open, [data-pick]")) {
          view.menu = null;
          renderPanel();
        }
      });
      document.body.append(panel);
    }
    document.body.classList.add("has-person-panel");
    const scroll = panel.querySelector(".person-panel-body")?.scrollTop || 0;
    if (!person) {
      panel.innerHTML = `<header><div class="person-panel-title"><h2 id="person-panel-name">${view.personError ? "Not found" : "Loading…"}</h2><button class="diagram-panel-close" type="button" data-close-person aria-label="Close this person">${CLOSE}</button></div>
        ${view.personError ? `<p>${escape(view.personError)}</p>` : ""}</header>`;
    } else {
      const name = `<h2 id="person-panel-name">${escape(person.name || person.email || "Unnamed")}${companyMark(person)}${view.titleExtra?.(person) || ""}</h2>`;
      if (view.leadLayout) {
        // Paper frame 5: the status circle, the name with LinkedIn and the degree beside it,
        // title at company, the headline, fit with its ICP, and Add to campaign; then Notes and
        // the Timeline. Forgetting them sits quietly at the end.
        panel.classList.add("is-lead");
        panel.innerHTML = `<header class="lead-head">
            <div class="person-panel-title">${view.nameBefore ? `<div class="person-panel-name">${view.nameBefore(person)}${name}</div>` : name}<button class="diagram-panel-close" type="button" data-close-person aria-label="Close this person">${CLOSE}</button></div>
            <div class="lead-head-who">
              ${roleLine(person) ? `<p class="person-panel-role">${roleLine(person)}</p>` : ""}
              ${person.headline ? `<p class="person-panel-headline" title="${escape(person.headline)}">${escape(person.headline)}</p>` : ""}
              ${person.company_visit ? '<p class="person-panel-found">Found for a company visit, not the actual visitor</p>' : ""}
              ${leadFitHtml(person)}
              ${leadQueuedHtml(person)}
              ${view.headExtra?.(person) || ""}
              ${leadChipsHtml(person)}
            </div>
          </header>
          <div class="person-panel-body">${leadScoresHtml(person)}${leadNotesHtml(person)}${leadTimelineHtml(person)}${view.personError ? `<p class="person-quiet">${escape(view.personError)}</p>` : ""}${view.confirming ? "" : '<button class="lead-forget person-forget-start" type="button" data-person-forget>Forget this person</button>'}</div>
          ${view.confirming ? footerHtml(person) : ""}`;
        const scroller = panel.querySelector(".person-panel-body");
        if (scroller) scroller.scrollTop = scroll;
        bindPanel(panel, person);
        view.bindExtra?.(panel, person);
        return;
      }
      panel.classList.remove("is-lead");
      // People shows its own sections alone.
      const [fit, fields] = fieldSections(person);
      const body = [view.extra?.(person) || "", fit, fields, notesHtml(person), timelineHtml(person)].join("");
      const who = `${person.headline ? `<p>${escape(person.headline)}</p>` : ""}
          ${workLine(person) ? `<p class="person-panel-work">${escape(workLine(person))}</p>` : ""}`;
      const linkedin = profileUrl(person) ? `<a class="person-panel-linkedin" href="${escape(profileUrl(person))}" target="_blank" rel="noopener noreferrer">Open on LinkedIn${OUT}</a>` : "";
      panel.innerHTML = `<header>
          <div class="person-panel-title">${view.nameBefore ? `<div class="person-panel-name">${view.nameBefore(person)}${name}</div>` : name}<button class="diagram-panel-close" type="button" data-close-person aria-label="Close this person">${CLOSE}</button></div>
          ${who}
          ${person.company_visit ? '<p class="person-panel-found">Found for a company visit, not the actual visitor</p>' : ""}
          ${person.email ? `<p class="person-panel-email">${escape(person.email)}</p>` : ""}
          ${linkedin}
          ${view.headExtra?.(person) || ""}
        </header>
        <div class="person-panel-body">${body}${view.personError ? `<p class="person-quiet">${escape(view.personError)}</p>` : ""}</div>
        ${footerHtml(person)}`;
      const scroller = panel.querySelector(".person-panel-body");
      if (scroller) scroller.scrollTop = scroll;
    }
    bindPanel(panel, person);
    if (person) view.bindExtra?.(panel, person);
  }

  function bindPanel(panel, person) {
    panel.querySelector("[data-close-person]").addEventListener("click", () => closePerson());
    panel.querySelector("[data-person-forget]")?.addEventListener("click", () => {
      view.confirming = true;
      view.forgetError = null;
      renderPanel();
      panel.querySelector("[data-person-cancel]")?.focus();
    });
    panel.querySelector("[data-person-cancel]")?.addEventListener("click", () => {
      view.confirming = false;
      view.forgetError = null;
      renderPanel();
      panel.querySelector("[data-person-forget]")?.focus();
    });
    panel.querySelector("[data-person-confirm]")?.addEventListener("click", () => forget(person));
    if (!person) return;

    panel.querySelectorAll("[data-pick]").forEach((button) => button.addEventListener("click", () => {
      const key = button.dataset.pick;
      view.menu = view.menu === key ? null : key;
      view.fieldError = null;
      renderPanel();
      document.querySelector(`#person-panel .person-field.is-open .tin-select-option`)?.focus();
    }));
    panel.querySelectorAll("[data-choose]").forEach((option) => option.addEventListener("click", () => {
      const key = view.menu;
      const value = option.dataset.choose;
      view.menu = null;
      if (key === "fit") change({ fit: { rating: Number(value) } });
      else if (key === "customer") change({ customer: value === "yes" });
    }));
    panel.querySelectorAll(".person-menu").forEach((list) => list.addEventListener("keydown", (event) => {
      if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
      event.preventDefault();
      const options = [...list.querySelectorAll(".tin-select-option")];
      const index = options.indexOf(document.activeElement);
      const next = (index + (event.key === "ArrowDown" ? 1 : -1) + options.length) % options.length;
      options[next]?.focus();
    }));
    panel.querySelector("[data-scores]")?.addEventListener("toggle", (event) => { view.scoresOpen = event.target.open; });
    panel.querySelector("[data-use-tin-score]")?.addEventListener("click", () => change({ fit: null }));
    panel.querySelector("[data-cancel-request]")?.addEventListener("click", cancelRequest);

    const draft = panel.querySelector("[data-note-draft]");
    draft?.addEventListener("input", () => {
      const was = view.draft.trim().length > 0;
      view.draft = draft.value;
      // The buttons appear with the first words, and go with the last.
      if (was !== view.draft.trim().length > 0) {
        renderPanel();
        const again = document.querySelector("#person-panel [data-note-draft]");
        again?.focus();
        again?.setSelectionRange(again.value.length, again.value.length);
      }
    });
    draft?.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
        event.preventDefault();
        saveNote();
      }
    });
    panel.querySelector("[data-note-save]")?.addEventListener("click", saveNote);
    panel.querySelector("[data-note-cancel]")?.addEventListener("click", () => {
      view.draft = "";
      view.noteError = null;
      renderPanel();
    });
    panel.querySelectorAll("[data-note-edit-start]").forEach((button) => button.addEventListener("click", () => {
      const id = button.closest("[data-note-id]").dataset.noteId;
      view.editing = id;
      view.editDraft = person.notes.find((note) => note.id === id)?.body || "";
      view.noteError = null;
      renderPanel();
      const box = document.querySelector("#person-panel [data-note-edit]");
      box?.focus();
      box?.setSelectionRange(box.value.length, box.value.length);
    }));
    const edit = panel.querySelector("[data-note-edit]");
    edit?.addEventListener("input", () => { view.editDraft = edit.value; });
    edit?.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
        event.preventDefault();
        saveEdit();
      }
    });
    panel.querySelector("[data-note-edit-save]")?.addEventListener("click", saveEdit);
    panel.querySelector("[data-note-edit-cancel]")?.addEventListener("click", () => {
      view.editing = null;
      renderPanel();
    });
    panel.querySelectorAll("[data-note-delete]").forEach((button) => button.addEventListener("click", () => {
      const id = button.closest("[data-note-id]").dataset.noteId;
      write(`${peoplePath(person.id)}/notes/${encodeURIComponent(id)}`, { method: "DELETE" }, "noteError", "Note deleted.");
    }));
  }

  function change(body) {
    write(peoplePath(view.person.id), { method: "PATCH", body: JSON.stringify(body) }, "fieldError");
  }

  function saveNote() {
    if (!view.draft.trim() || view.saving) return;
    write(`${peoplePath(view.person.id)}/notes`, { method: "POST", body: JSON.stringify({ body: view.draft }) }, "noteError")
      .then((saved) => { if (saved) view.draft = ""; renderPanel(); });
  }

  function saveEdit() {
    if (!view.editing || view.saving) return;
    write(`${peoplePath(view.person.id)}/notes/${encodeURIComponent(view.editing)}`, { method: "PATCH", body: JSON.stringify({ body: view.editDraft }) }, "noteError")
      .then((saved) => { if (saved) view.editing = null; renderPanel(); });
  }

  // One change to the open person. The answer is the person as they now are, which also
  // updates their row in the grid.
  async function write(path, options, errorKey, done = "") {
    const current = view;
    const id = current.openId;
    current.saving = true;
    current[errorKey] = null;
    renderPanel();
    let person;
    try {
      person = await current.api(path, options);
    } catch (error) {
      if (view !== current) return false;
      current.saving = false;
      current[errorKey] = error.message;
      if (current.active && current.openId === id) renderPanel();
      return false;
    }
    if (view !== current) return false;
    current.saving = false;
    if (current.openId === id) current.person = person;
    const notes = person.notes || [];
    current.people = (current.people || []).map((item) => (item.id !== person.id ? item : {
      ...item,
      fields: person.fields,
      company: person.company ?? item.company,
      requestable: person.requestable,
      request: person.request,
      note: notes[0] ? { body: notes[0].body, by: notes[0].by, at: notes[0].at, count: notes.length } : null,
      notes_text: notes.map((note) => note.body).join(" \n"),
    }));
    if (done) current.toast?.(done);
    if (!person.requestable) current.picked.delete(person.id);
    current.onChange?.(person);
    if (!current.active) return true;
    renderBody();
    syncSelection();
    renderPanel();
    return true;
  }

  // Before it goes, the viewer can take their request back; the person can be ticked again.
  async function cancelRequest() {
    const current = view;
    const id = current.openId;
    if (current.saving || !id) return;
    current.saving = true;
    current.fieldError = null;
    renderPanel();
    try {
      await current.api(`/api/projects/${encodeURIComponent(current.projectId)}/linkedin-requests/people/${encodeURIComponent(id)}/cancel`, { method: "POST" });
    } catch (error) {
      if (view !== current) return;
      current.saving = false;
      current.fieldError = error.message;
      if (current.active && current.openId === id) renderPanel();
      return;
    }
    if (view !== current) return;
    current.saving = false;
    await write(peoplePath(id), undefined, "fieldError", "Request cancelled. Tin won’t send it.");
    current.refreshRequests?.();
  }

  // Ticking is the approval: the people ticked are queued for Tin to send one at a time.
  async function sendRequests() {
    const current = view;
    if (current.queueing || !current.picked.size) return;
    // In the order they show, best fit first.
    const order = new Map(shown().map((person, index) => [person.id, index]));
    const people = [...current.picked].sort((a, b) => (order.get(a) ?? 1e9) - (order.get(b) ?? 1e9));
    current.queueing = true;
    renderBody();
    let answer;
    try {
      answer = await current.api(`/api/projects/${encodeURIComponent(current.projectId)}/linkedin-requests/send`, {
        method: "POST",
        body: JSON.stringify({ request_id: window.crypto.randomUUID(), people }),
      });
    } catch (error) {
      if (view !== current) return;
      current.queueing = false;
      current.toast?.(error.message);
      if (current.active) renderBody();
      return;
    }
    if (view !== current) return;
    current.queueing = false;
    current.picked.clear();
    const queued = new Set(people);
    current.people = (current.people || []).map((item) => (queued.has(item.id) ? { ...item, requestable: false, request: "queued" } : item));
    current.toast?.(window.TinRequests.queuedText(answer));
    if (current.active) renderBody();
    current.refreshRequests?.();
  }

  async function forget(person) {
    const current = view;
    current.forgetting = true;
    current.forgetError = null;
    renderPanel();
    try {
      await current.api(peoplePath(person.id), { method: "DELETE" });
    } catch (error) {
      if (view !== current) return;
      current.forgetting = false;
      current.forgetError = error.message;
      if (current.active) renderPanel();
      return;
    }
    if (view !== current) return;
    current.forgetting = false;
    current.people = (current.people || []).filter((item) => item.id !== person.id);
    current.picked.delete(person.id);
    current.toast?.(`Forgot ${person.name || "this person"}.`);
    current.onForget?.(person.id);
    if (!current.active) return;
    closePerson({ restoreFocus: false });
    renderBody();
  }

  // Leaving the view: the open person, the panel and the hover card go with it.
  function close() {
    hideHover();
    if (view) Object.assign(view, { active: false, openId: null, person: null, personError: null, confirming: false, ...personState() });
    document.getElementById("person-panel")?.remove();
    document.body.classList.remove("has-person-panel");
  }

  // One person's panel without the People list behind it, for Leads and Campaigns. `extra`
  // returns what the host shows above People's own sections and `bindExtra` wires it; the
  // host hears of changes through onChange, onForget, onSelect and onClose. With `leadLayout`
  // the panel reads as a lead (Paper frame 5): `nameBefore` left of the name, `titleExtra`
  // beside it, then the role, headline and fit, `headExtra` closing the header; then Notes and
  // a Timeline whose visits are named by `visitSource`, with `buyingPages` standing out,
  // messages carrying `messageFor`'s words, and `addedText` saying how they came in.
  function openPanel(options, id, { focus = true } = {}) {
    if (!view?.panelOnly || view.projectId !== options.projectId || view.main !== options.main) {
      close();
      view = {
        people: null, picked: new Set(), openId: null, person: null, personError: null,
        confirming: false, forgetting: false, forgetError: null, ...personState(),
      };
    }
    Object.assign(view, options, { panelOnly: true, active: true });
    return openPerson(id, { focus });
  }

  // The host's own part of the open panel changed.
  function refreshPanel() {
    if (view?.panelOnly && view.active && view.openId) renderPanel();
  }

  function openId() {
    return view?.panelOnly && view.active ? view.openId : null;
  }

  window.addEventListener("scroll", hideHover, { passive: true });

  // Leaving People's list for another view. A lead's panel, which Leads and Campaigns keep
  // open, stays; the list's load still on its way no longer draws over the new view.
  function leaveList() {
    if (view && !view.panelOnly) close();
  }

  return { mount, close, leaveList, openPanel, refreshPanel, closePanel: () => view?.panelOnly && closePerson(), openId };
})();
