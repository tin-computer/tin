/* Project-bound collection transport. Raw sessions never enter a content script. */
"use strict";
importScripts("collection/core.js");
(function () {
  const C = globalThis.TinCollectorCore;
  const KEY = "tin.linkedin.collection.v3", ALARM = "tin.linkedin.collection.v3";
  const NS = "tin.linkedin.collection.v3";
  const origins = new Set(["https://tin.computer", "https://www.tin.computer", "https://app.tin.computer", "https://staging.tin.computer", "https://app.staging.tin.computer", "http://localhost:8000", "http://127.0.0.1:8000", "http://localhost:18080", "http://127.0.0.1:18080", "http://localhost:3000"]);
  // The LinkedIn tab setup opened itself. Tab IDs last only as long as the browser session, and
  // so does storage.session: a restarted worker finds the tab, a restarted Chrome never mistakes
  // one of the person's tabs for it.
  const SETUP = "tin.linkedin.collection.setup_tab", SETUP_KEPT = `${SETUP}.kept`;
  const FEED = "https://www.linkedin.com/feed/";
  const SETUP_READ = 12000, SETUP_OPEN = 300000, SETUP_CONFIRMED = 120000, SETUP_GRACE = 10000, SETUP_QUIET = 120000;
  let running = false, timer, setupTimer, operations = Promise.resolve();
  const serialize = fn => { const result = operations.then(fn); operations = result.catch(() => {}); return result; };
  const ready = chrome.storage.local.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" });
  const load = async () => (await chrome.storage.local.get(KEY))[KEY] || {};
  const save = state => chrome.storage.local.set({ [KEY]: state });
  const actor = value => ({ key: value.key, name: value.name || "", profile_url: value.profile_url || null });
  const publicState = state => ({ connected: Boolean(state.bearer), project_id: state.project_id,
    status: state.status || "not_connected", reason: state.reason || "", run_id: state.job?.run_id,
    friend_index: state.job?.friend_index, page: state.job?.next_page, actor: state.actor?.name || "",
    permission: state.connection?.permission || null, session_available: state.connection?.session_available === true });
  async function api(state, path, payload) {
    if (!origins.has(state.base)) throw Error("untrusted_origin");
    const response = await fetch(state.base + path, {
      method: payload === undefined ? "GET" : "POST", credentials: "omit", redirect: "error",
      headers: { "Content-Type": "application/json", "X-Tin-Extension-Id": chrome.runtime.id,
        ...(state.bearer ? { Authorization: `Bearer ${state.bearer}` } : {}) },
      ...(payload === undefined ? {} : { body: JSON.stringify(payload) }), signal: AbortSignal.timeout(20_000),
    });
    const data = await response.json();
    if (!response.ok) {
      // Only finite backend errors are displayed; arbitrary upstream bodies stay private.
      const code = typeof data.detail === "string" && /^[a-z_]{1,60}$/.test(data.detail) ? data.detail : "backend_unavailable";
      throw Error(code);
    }
    return data;
  }
  const route = state => `/api/projects/${state.project_id}/connection-extension`;
  const command = (state, op, payload) => api(state, `${route(state)}/${state.job.run_id}/${op}`, payload);
  const fence = state => ({ generation: state.job.generation, lease: state.lease });
  const cycle = async () => { await tick(); await settleSetup(true); };
  function schedule() { clearTimeout(timer); timer = setTimeout(() => void serialize(cycle), 3000); }
  async function navigate(state, url, phase) {
    // Persist navigation intent before changing the tab. A worker restart can replay
    // this URL without interpreting the previous page as a changed collection view.
    state.navigation = { url, phase };
    await save(state);
    await chrome.tabs.update(state.tab_id, { url });
    state.phase = phase;
    delete state.navigation;
    await save(state);
  }
  // Who is signed in, as LinkedIn answers from the member's own tab: the same /me read Tin's
  // server makes. Only the public profile ID, name and photo addresses leave the tab.
  async function signedIn(tabId) {
    const cookie = await chrome.cookies.get({ url: "https://www.linkedin.com/", name: "JSESSIONID" });
    const csrf = String(cookie?.value || "").replace(/^"|"$/g, "");
    if (!/^[\x21-\x7e]{1,200}$/.test(csrf) || csrf.includes('"')) throw Error("account_unavailable");
    const [result] = await chrome.scripting.executeScript({ target: { tabId }, func: async csrf => {
      try {
        const response = await fetch("/voyager/api/me", { credentials: "same-origin", redirect: "error", headers: { "csrf-token": csrf } });
        if ([401, 403].includes(response.status)) return { ok: false, code: "account_unavailable" };
        if (!response.ok) return { ok: false, code: "browser_unavailable" };
        const profile = (await response.json())?.miniProfile || {};
        const image = profile.picture?.["com.linkedin.common.VectorImage"] || {};
        const artifacts = Array.isArray(image.artifacts) ? image.artifacts.slice(0, 10) : [];
        return { ok: true, value: { public_identifier: profile.publicIdentifier, first_name: profile.firstName, last_name: profile.lastName,
          pictures: artifacts.map(item => String(image.rootUrl || "") + String(item?.fileIdentifyingUrlPathSegment || "")) } };
      } catch { return { ok: false, code: "browser_unavailable" }; }
    }, args: [csrf] });
    if (!result?.result?.ok) throw Error(result?.result?.code || "browser_unavailable");
    return C.signedInMember(result.result.value);
  }
  // `recorded` is the account this device paired with: a different signed-in member stops the
  // call, and the page then compares against the recorded account so its key never changes.
  async function pageCall(tabId, method, input, recorded) {
    let member = null;
    try { member = await signedIn(tabId); }
    catch (error) { if (method !== "diagnostics") throw error; }
    if (member && recorded) {
      if (!C.sameMember(member, recorded)) throw Error("account_changed");
      member = { ...recorded, source: member.source };
    }
    if (method === "account") return member;
    await chrome.scripting.executeScript({ target: { tabId }, files: ["src/collection/core.js", "src/collection/page-evidence.js", "src/collection/linkedin.js"] });
    const [result] = await chrome.scripting.executeScript({ target: { tabId }, func: async (method, input, member) => {
      globalThis.TinSignedInMember = member;
      try {
        if (!["profile", "snapshot", "searchContract", "diagnostics"].includes(method)) throw Error("invalid_operation");
        return { ok: true, value: await globalThis.TinLinkedIn[method](input) };
      } catch (error) { return { ok: false, code: error.message }; }
    }, args: [method, input || null, member] });
    if (!result?.result?.ok) throw Error(result?.result?.code || "browser_unavailable");
    return result.result.value;
  }
  async function linkedInTab() {
    const tabs = await chrome.tabs.query({ url: "https://www.linkedin.com/*" });
    const tab = tabs.find(t => t.active) || tabs[0];
    if (!tab) throw Error("open_linkedin_tab");
    return tab;
  }
  const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
  const onLinkedIn = url => String(url || "").startsWith("https://www.linkedin.com/");
  const loadSetup = async () => (await chrome.storage.session.get(SETUP))[SETUP] || null;
  const saveSetup = setup => chrome.storage.session.set({ [SETUP]: setup });
  const findTab = id => id ? chrome.tabs.get(id).catch(() => null) : null;
  // The person's own LinkedIn tab, or the one setup opened. Setup opens at most one: while a page
  // keeps asking, a tab the person closed or that timed out isn't replaced. Two quiet minutes
  // mean a new setup, which may open one again.
  async function setupTab() {
    const own = await linkedInTab().catch(() => null);
    let setup = await loadSetup();
    const opened = await findTab(setup?.tab_id);
    const usable = opened && (onLinkedIn(opened.url) || onLinkedIn(opened.pendingUrl) || opened.status === "loading");
    if (setup && !usable && Date.now() - setup.asked_at > SETUP_QUIET) setup = null;
    if (setup) { setup.asked_at = Date.now(); await saveSetup(setup); }
    if (own && own.id !== setup?.tab_id) return { tab: own, opened: false };
    if (usable && setup) return { tab: opened, opened: true };
    if (setup) throw Error("open_linkedin_tab");
    // Only whether a sign-in exists matters here; its value goes nowhere.
    const signedInHere = Boolean((await chrome.cookies.get({ url: FEED, name: "li_at" }))?.value);
    if (!signedInHere) throw Error("open_linkedin_tab");
    // Record the intent first: a worker stopped while opening never opens another.
    setup = { asked_at: Date.now(), close_at: Date.now() + SETUP_OPEN };
    await chrome.storage.session.remove(SETUP_KEPT);
    await saveSetup(setup);
    let tab;
    try { tab = await chrome.tabs.create({ url: "about:blank", active: false }); }
    catch { await chrome.storage.session.remove(SETUP); throw Error("browser_unavailable"); }
    setup.tab_id = tab.id;
    await saveSetup(setup);
    await chrome.alarms.create(SETUP, { when: setup.close_at });
    await chrome.tabs.update(tab.id, { url: FEED }).catch(() => {});
    return { tab, opened: true };
  }
  // Reads the account as soon as LinkedIn's document is ready, and once more when the page has
  // finished loading if that was too early. Never more than two reads for one request.
  async function readOpenedTab(tabId) {
    const deadline = Date.now() + SETUP_READ;
    let early = false;
    do {
      const tab = await findTab(tabId);
      if (!tab) throw Error("open_linkedin_tab");
      const complete = tab.status === "complete" && !onLinkedIn(tab.pendingUrl);
      if (complete && !onLinkedIn(tab.url)) throw Error("open_linkedin_tab");
      if (onLinkedIn(tab.url) && (complete || !early)) {
        const late = pause(Math.max(0, deadline - Date.now())).then(() => { throw Error("linkedin_loading"); });
        try { return await Promise.race([pageCall(tabId, "account"), late]); }
        catch (error) {
          if (!await findTab(tabId)) throw Error("open_linkedin_tab");
          if (complete || error.message === "linkedin_loading") throw error;
          early = true;
        }
      }
      await pause(300);
    } while (Date.now() < deadline);
    throw Error("linkedin_loading");
  }
  // The person confirmed the account: keep the tab long enough for the session capture that
  // follows. Only a saved choice counts as confirmed; a refused pairing can be tried again.
  async function extendSetup(confirmed) {
    const setup = await loadSetup();
    if (!setup?.tab_id) return;
    setup.confirmed = confirmed;
    setup.finished = false;
    setup.close_at = Math.max(setup.close_at, Date.now() + SETUP_CONFIRMED);
    await saveSetup(setup);
    await chrome.alarms.create(SETUP, { when: setup.close_at });
  }
  // Setup is finished only once a tick has acted on the confirmed choice (`ticked`).
  async function settleSetup(ticked = false) {
    const setup = await loadSetup();
    if (!setup?.tab_id) return;
    const state = await load(), connection = state.connection;
    if (ticked && setup.confirmed && !setup.finished && connection?.permission?.version &&
        (connection.permission.mode === "local_only" || !connection.cloud_available || connection.session_available)) {
      // The page still reads the account once more to see that setup worked, so wait a moment.
      setup.finished = true;
      setup.close_at = Date.now() + SETUP_GRACE;
      await saveSetup(setup);
      // The timer is prompt; the alarm covers a worker that stops before it.
      await chrome.alarms.create(SETUP, { when: Date.now() + 30000 });
    }
    const left = setup.close_at - Date.now();
    clearTimeout(setupTimer);
    if (left > 0) {
      if (setup.finished) setupTimer = setTimeout(() => void serialize(() => settleSetup()), left);
      return;
    }
    const tab = await findTab(setup.tab_id);
    const kept = (await chrome.storage.session.get(SETUP_KEPT))[SETUP_KEPT] === setup.tab_id;
    if (tab && !tab.active && !kept && onLinkedIn(tab.pendingUrl || tab.url)) await chrome.tabs.remove(tab.id).catch(() => {});
    await chrome.alarms.clear(SETUP);
    if (setup.finished) await chrome.storage.session.remove(SETUP);
    else await saveSetup({ asked_at: setup.asked_at });
  }
  // Tabs that were open before the extension was installed or updated have no live bridge.
  async function connectOpenTabs() {
    const file = "src/collection/bridge.js";
    const matches = (chrome.runtime.getManifest().content_scripts || []).filter(entry => entry.js.includes(file)).flatMap(entry => entry.matches);
    const tabs = matches.length ? await chrome.tabs.query({ url: matches }) : [];
    // A sleeping tab loads the bridge itself when it wakes. One Chrome refuses is left alone.
    await Promise.all(tabs.filter(tab => !tab.discarded).map(tab =>
      chrome.scripting.executeScript({ target: { tabId: tab.id }, files: [file], injectImmediately: true }).catch(() => {})));
  }
  async function pair(base, grant) {
    if (!origins.has(base)) throw Error("untrusted_origin");
    const old = await load();
    if (["collecting","cloud_running"].includes(old.status)) throw Error("collection_active");
    if (old.status === "migration_pending") {
      try { await globalThis.TinLinkedInRetireLegacy(); } catch { throw Error("legacy_retirement_pending"); }
      old.status="ready";delete old.pairing;await save(old);return publicState(old);
    }
    const tab = await linkedInTab(), identity = actor(await pageCall(tab.id, "account"));
    // Persist the same generated bearer before upload so an uncertain response is retryable.
    const pending = old.pairing?.grant === grant ? old.pairing : { grant, bearer: crypto.randomUUID() + crypto.randomUUID(), actor: identity };
    await save({ ...old, pairing: pending });
    const hash = [...new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(pending.bearer)))].map(b => b.toString(16).padStart(2,"0")).join("");
    const result = await api({ base }, "/api/connection-extension/pair", { grant, token_hash: hash, actor: pending.actor });
    const state = { base, bearer: pending.bearer, actor: pending.actor, project_id: result.project_id, pairing: pending, status: "migration_pending" };
    await save(state);
    try { await globalThis.TinLinkedInRetireLegacy(); } catch { throw Error("legacy_retirement_pending"); }
    state.status="ready";delete state.pairing;await save(state);
    await chrome.alarms.create(ALARM, { periodInMinutes: 0.5 });
    schedule();
    return publicState(state);
  }
  async function discover(open) {
    let account = null, reason = "";
    try {
      const found = open ? await setupTab() : { tab: await linkedInTab(), opened: false };
      account = actor(await (found.opened ? readOpenedTab(found.tab.id) : pageCall(found.tab.id, "account")));
    }
    catch (error) { reason = error.message; }
    const state = await load();
    let projectId = null;
    if (state.bearer) {
      try { await connection(state); projectId = state.project_id; } catch { /* Re-pair an expired device. */ }
    }
    const setupReason = reason || (!state.connection?.session_available ? state.reason : "") || "";
    return { version: chrome.runtime.getManifest().version, protocol: 4, account, reason:!setupReason || /^[a-z_]{1,60}$/.test(setupReason) ? setupReason : "browser_unavailable", project_id:projectId,
      cloud_available: state.connection?.cloud_available === true, session_available:state.connection?.session_available === true };
  }
  async function connection(state) {
    state.connection = await api(state, `${route(state)}/status`);
    await save(state);
    return state.connection;
  }
  async function capture(state, accountTab) {
    const contextKey = `tin.linkedin.collection.context.${accountTab.id}`;
    const readContext = async () => {
      const stored = await chrome.storage.local.get([contextKey,"tin.linkedin.collection.context.v3"]);
      return stored[contextKey] || stored["tin.linkedin.collection.context.v3"];
    };
    let observed = await readContext();
    if (!observed || observed.tab_id !== accountTab.id || Date.now() - observed.at > 120000) {
      const after = Date.now();
      await chrome.tabs.reload(accountTab.id);
      const until = Date.now() + 12000;
      do {
        await new Promise(resolve => setTimeout(resolve, 300));
        observed = await readContext();
        if (observed?.tab_id === accountTab.id && observed.at >= after) break;
      } while (Date.now() < until);
      if (!observed || observed.tab_id !== accountTab.id || observed.at < after) throw Error("refresh_linkedin_context");
    }
    const allow = new Set(["li_at", "JSESSIONID", "bcookie", "bscookie", "lidc", "lang"]);
    const cookies = async () => (await chrome.cookies.getAll({domain:"linkedin.com"}))
      .filter(c => allow.has(c.name)).map(c => ({name:c.name,value:c.value,domain:c.domain,path:c.path,
        secure:c.secure,http_only:c.httpOnly,same_site:c.sameSite,...(c.expirationDate?{expiration_date:c.expirationDate}:{})}))
      .sort((a,b) => `${a.name}:${a.domain}:${a.path}`.localeCompare(`${b.name}:${b.domain}:${b.path}`));
    const first = await cookies();
    await pageCall(accountTab.id, "account", null, state.actor);
    if (JSON.stringify(first) !== JSON.stringify(await cookies())) throw Error("session_changed_during_capture");
    return {cookies:first,user_agent:navigator.userAgent,browser_context:observed.context};
  }
  async function refreshSession(state) {
    const current = state.connection || await connection(state);
    if (!current.permission?.version || current.permission.mode === "local_only" || !current.cloud_available) return;
    if (state.refresh_blocked) return;
    if (state.refresh_after && Date.now() < state.refresh_after) return;
    let query = (await chrome.storage.local.get("tin.linkedin.collection.search"))["tin.linkedin.collection.search"];
    const untilExpiry = Date.parse(current.session_expires_at || "") - Date.now();
    if (current.session_available && untilExpiry > 86400000 && (!query || state.session_query_id === query.id)) return;
    const accountTab = await linkedInTab();
    await pageCall(accountTab.id, "account", null, state.actor);
    const context = (await chrome.storage.local.get("tin.linkedin.collection.context.v3"))["tin.linkedin.collection.context.v3"];
    let preparedTab;
    try {
      // Setup prepares the supported search contract once, with no friend hardcoded.
      // LinkedIn's search page may expose no contract at all, so the setup tab opens at most
      // once a day; otherwise a refresh that finds none would reopen it on every poll.
      const stale = !query?.client_version || query.client_version !== context?.context?.li_track?.clientVersion || Date.now() - query.at > 86400000;
      if (stale && state.search_setup_at && Date.now() - state.search_setup_at < 86400000) query = null;
      else if (stale) {
        state.search_setup_at = Date.now();
        await save(state);
        preparedTab = await chrome.tabs.create({url:"about:blank",active:false});
        await chrome.tabs.update(preparedTab.id,{url:'https://www.linkedin.com/search/results/people/?network=%5B%22S%22%5D'});
        const deadline = Date.now() + 15000;
        do {
          await new Promise(resolve => setTimeout(resolve, 300));
          query = (await chrome.storage.local.get("tin.linkedin.collection.search"))["tin.linkedin.collection.search"];
          if (query?.tab_id === preparedTab.id) break;
          if ((await chrome.tabs.get(preparedTab.id)).status !== "complete") continue;
          // A server-rendered or cached first page need not issue a GraphQL request.
          // Keep the query and browser context bound to this same setup tab.
          let evidence;
          try { evidence = await pageCall(preparedTab.id, "searchContract", null, state.actor); }
          catch (error) {
            if (["wrong_page","account_unavailable"].includes(error.message)) continue;
            throw error;
          }
          if (evidence.actor.key !== state.actor.key) throw Error("account_changed");
          const contextKey = `tin.linkedin.collection.context.${preparedTab.id}`;
          const observed = (await chrome.storage.local.get(contextKey))[contextKey];
          state.setup_diagnostics = {...evidence.diagnostics,context_present:Boolean(observed?.context)};
          if (evidence.query_id && observed?.context && Date.now() - observed.at < 120000) {
            query = {id:evidence.query_id,at:Date.now(),tab_id:preparedTab.id,client_version:observed.context.li_track.clientVersion};
            await chrome.storage.local.set({"tin.linkedin.collection.search":query,[`tin.linkedin.collection.query.${preparedTab.id}`]:query.id});
            break;
          }
        } while (Date.now() < deadline);
        // Login verification does not require search results. If this initial view
        // exposes no search contract, a run prepares its selected friend in Chrome.
        // The backend already pauses cloud execution until a valid source is ready.
        if (query?.tab_id !== preparedTab.id) query = null;
      }
      // A contract LinkedIn no longer confirms is dropped, so the next poll matches this session.
      if (stale && !query) await chrome.storage.local.remove("tin.linkedin.collection.search");
      const session = await capture(state, query && preparedTab ? preparedTab : accountTab);
      if (query && query.client_version !== session.browser_context.li_track.clientVersion) throw Error("refresh_linkedin_context");
      state.connection = await api(state, `${route(state)}/session`, {actor_key:state.actor.key,
        session, query_id:query?.id || null, expected_generation:current.session_generation || null});
      state.session_query_id = query?.id || null;
      state.reason = "";
      delete state.refresh_after;
      delete state.setup_diagnostics;
      await save(state);
    } finally {
      if (preparedTab) await chrome.tabs.remove(preparedTab.id).catch(() => {});
    }
  }
  async function begin(consent = false) {
    let state = await load();
    if (state.status === "migration_pending") throw Error("legacy_retirement_pending");
    const pending = await api(state, `${route(state)}/pending`);
    if (!pending) { state.status = "ready"; state.reason = "no_pending_collection"; await save(state); return publicState(state); }

    if (pending.state === "cloud_ready" || (pending.execution_mode === "cloud" && pending.state === "collecting")) {
      state.job = pending; state.status = "cloud_running"; await save(state); return publicState(state);
    }
    const accountTab = await linkedInTab();
    const identity = actor(await pageCall(accountTab.id, "account", null, state.actor));
    if (identity.key !== pending.actor.key) throw Error("account_changed");
    state.job = pending;
    if (pending.state === "paused") { await command(state, "resume", { actor_key: identity.key }); return begin(consent); }
    if (["http_v1","http_v2"].includes(pending.cloud_transport) && pending.execution_mode !== "cloud" && pending.state !== "handoff_pending" && !consent && !state.connection?.permission?.version) throw Error("cloud_transfer_consent_required");
    const claim = await command(state, "claim", { actor_key: identity.key });
    const tab = await chrome.tabs.create({ url: "about:blank", active: false });
    state = { ...state, job: claim, lease: claim.lease, tab_id: tab.id, status: "collecting", phase: "opening_profile", reason: "" };
    delete state.job.lease;
    await save(state);
    if (claim.cloud_transport === "http_v1") {
      const session = await capture(state, accountTab);
      await command(state,"session",{ ...fence(state),session });
    }
    schedule(); return publicState(state);
  }
  function source(selection, url) {
    return { friend_url: selection.friend.profile_url, friend_name: selection.friend.name,
      actor: actor(selection.actor), first_degree: true, collection_url: url, query_id: null };
  }
  const stopReason = code => ({ login_or_checkpoint: "challenge", platform_limit: "rate_limited",
    page_changed_during_read: "page_changed", missing_friend_filter: "filters_changed",
    ambiguous_friend_filter: "filters_changed", account_unavailable: "browser_unavailable",
    account_evidence_unavailable: "browser_unavailable" })[code]
    || (new Set(["account_changed","filters_changed","page_changed","repeated_page","people_limit","friend_time_limit"]).has(code) ? code : "unsupported_layout");
  async function tick() {
    if (running) return;
    running = true;
    let state;
    try {
      await ready; state = await load();
      if (state.status === "cloud_running") {
        const pending = await api(state, `${route(state)}/pending`);
        if (pending?.state === "handoff_pending") { await begin(); return; }
        if (pending?.state === "waiting_browser") {
          state.status = "ready";state.job = pending;await save(state);schedule();return;
        }
        if (!pending) state.status = "finished";
        else {
          state.job = pending;
          if (pending.state === "paused") { state.status = "paused"; state.reason = pending.reason; }
        }
        await save(state);
        return;
      }
      if (state.status !== "collecting") {
        if (!state.bearer || state.status === "migration_pending") return;
        await connection(state);
        if (!state.connection.permission?.version) return;
        const pending = await api(state, `${route(state)}/pending`);
        if (pending?.state === "paused") {
          state.job = pending; state.status = "paused"; state.reason = pending.reason;
          if (state.tab_id && !state.page_diagnostics) {
            try { state.page_diagnostics = await pageCall(state.tab_id, "diagnostics"); }
            catch { /* A closed or unavailable tab cannot supply structural evidence. */ }
          }
          if (state.refresh_requested) {
            delete state.refresh_requested; await save(state);
            await refreshSession(state);
            if (["session_expired","cloud_permission_required"].includes(pending.reason) && state.connection.session_available) {
              await command(state,"resume",{actor_key:state.actor.key});state.status="ready";schedule();
            }
          }
          await save(state); return;
        }
        if (pending?.state === "cloud_ready" || (pending?.execution_mode === "cloud" && pending.state === "collecting")) {
          state.job = pending; state.status = "cloud_running"; await save(state); return;
        }
        delete state.refresh_requested;
        // Never refresh a session while this worker owns a collection attempt.
        try { await refreshSession(state); }
        catch (error) {
          if (["account_changed","session_expired","challenge","rate_limited","access_denied","unsupported_identity"].includes(error.message)) {
            throw error;
          }
          state.reason = error.message; state.refresh_after = Date.now() + 300000; await save(state);
        }
        if (pending && pending.run_id !== state.stopped_run_id) {
          if (pending.cloud_transport === "http_v2" && state.connection.session_available && pending.reason !== "browser_preparation_required" && pending.state === "waiting_browser") { schedule(); return; }
          await begin();
        }
        return;
      }
      if (state.pendingSource) {
        state.job = await command(state,"source",state.pendingSource);
        delete state.pendingSource;
        state.phase="acknowledged";
        if (state.job.state === "cloud_ready" || state.job.execution_mode === "cloud" || Object.keys(state.job.sources || {}).length === state.job.inputs.friends.length) state.status="cloud_running";
        await save(state); schedule(); return;
      }
      if (state.pending) {
        // Replay the exact body, including observation time, until acknowledged.
        state.job = await command(state, "page", state.pending);
        delete state.pending;
        state.phase = "acknowledged";
        await save(state);
      } else {
        await command(state, "heartbeat", fence(state));
      }
      if (["completed", "partial", "failed", "stopped"].includes(state.job.state)) {
        state.status = state.job.state; await save(state); return;
      }
      const tab = await chrome.tabs.get(state.tab_id);
      if (tab.status === "loading") { schedule(); return; }
      if (state.navigation) {
        await navigate(state,state.navigation.url,state.navigation.phase);
        schedule(); return;
      }
      if (state.phase === "opening_profile") {
        await navigate(state,state.job.inputs.friends[state.job.friend_index],"profile");
        schedule(); return;
      }
      if (state.phase === "acknowledged") {
        // Advance from the server's checkpoint, never by a blind second Next click.
        if (state.selection?.friend.profile_url !== state.job.inputs.friends[state.job.friend_index]) {
          delete state.selection;
          await navigate(state,state.job.inputs.friends[state.job.friend_index],"profile");
        } else {
          const url = new URL(state.selection.collection_url);
          url.searchParams.set("page", String(state.job.next_page));
          await navigate(state,url.href,"read");
        }
        schedule(); return;
      }
      if (state.phase === "profile") {
        const selection = C.prepareSelection(await pageCall(state.tab_id, "profile", null, state.actor), state.job.inputs.keywords);
        if (selection.actor.key !== state.actor.key) throw Error("account_changed");
        if (selection.friend.profile_url !== state.job.inputs.friends[state.job.friend_index]) throw Error("friend_changed");
        state.selection = selection;
        const url = new URL(selection.collection_url);
        url.searchParams.set("page", String(state.job.next_page));
        await navigate(state,url.href,"read"); schedule(); return;
      }
      const run = C.createRun(state.selection);
      const snapshot = await pageCall(state.tab_id, "snapshot", run, state.actor);
      C.checkSnapshot(run, snapshot);
      if (snapshot.page !== state.job.next_page) throw Error("page_changed");
      if (!["next", "end"].includes(snapshot.next)) throw Error("unsupported_pagination");
      if (snapshot.records.some(p => p.degree !== "2nd")) throw Error("filters_changed");
      if (["http_v1", "http_v2"].includes(state.job.cloud_transport)) {
        // Only the observed query identifier is retained, never the request headers/URL.
        const queryKey = `tin.linkedin.collection.query.${state.tab_id}`;
        let queryId = (await chrome.storage.local.get(queryKey))[queryKey];
        if (!queryId) {
          const evidence = await pageCall(state.tab_id, "searchContract", null, state.actor);
          if (evidence.actor.key !== state.actor.key) throw Error("account_changed");
          queryId = evidence.query_id;
        }
        if (!queryId) throw Error("unsupported_search_contract");
        const prepared = source(state.selection,snapshot.url); prepared.query_id = queryId;
        state.pendingSource={ ...fence(state),source:prepared };
        await save(state); schedule(); return;
      }
      const people = snapshot.records.map(p => ({ profile_url: p.profile_url, name: p.name,
        headline: p.headline || "", location: p.location || "", visible_text: p.visible_text || "", degree: "2nd" }));
      state.pending = { ...fence(state), friend_index: state.job.friend_index, page: snapshot.page,
        actor_key: state.actor.key, source: source(state.selection, snapshot.url), people,
        next_page: snapshot.next === "next", observed_at: snapshot.observed_at };
      await save(state); schedule();
    } catch (error) {
      if (!state) return;
      if (["account_changed","session_expired","challenge","rate_limited","access_denied","unsupported_identity"].includes(error.message)) state.refresh_blocked = true;
      const transient = ["Failed to fetch", "fetch failed", "backend_unavailable", "The operation was aborted due to timeout"].some(c => error.message.includes(c));
      if (transient) { schedule(); return; }
      const reason = stopReason(error.message);
      if (state.tab_id && !state.page_diagnostics) {
        try { state.page_diagnostics = await pageCall(state.tab_id, "diagnostics"); }
        catch { /* Never replace the original failure with a diagnostic failure. */ }
      }
      try { if (state.lease) await command(state, "pause", { ...fence(state), reason }); } catch { /* Fenced or disconnected: no new browser actions. */ }
      state.status = "paused"; state.reason = error.message;
      await save(state);
    } finally { running = false; }
  }
  async function handle(message, sender) {
    await ready;
    if (["PAIR", "DISCOVER", "WAKE", "FOCUS"].includes(message.type)) {
      const origin = sender.url ? new URL(sender.url).origin : "";
      if (!sender.tab || !origins.has(origin) || message.base !== origin) throw Error("untrusted_origin");
      if (message.type === "FOCUS") {
        const tab = await chrome.tabs.update(sender.tab.id, { active: true });
        await chrome.windows.update(tab.windowId, { focused: true });
        return;
      }
      if (message.type === "DISCOVER") return discover(message.open === true);
      await extendSetup(message.type === "WAKE");
      if (message.type === "WAKE") { const state = await load();delete state.refresh_after;delete state.refresh_blocked;delete state.search_setup_at;state.reason="";state.refresh_requested=true;await save(state);schedule();return publicState(state); }
      const paired = await pair(origin, message.grant);
      await extendSetup(true);
      return paired;
    }
    if (sender.url !== chrome.runtime.getURL("popup/collection.html")) throw Error("untrusted_sender");
    if (message.type === "STATUS") return publicState(await load());
    if (message.type === "BEGIN") return begin(message.cloud_consent === true);
    if (message.type === "RESUME") { const state = await load(); if (state.status !== "collecting") return begin(message.cloud_consent === true); schedule(); return publicState(state); }
    if (message.type === "STOP") {
      const state = await load();
      if (state.job) await command(state, "stop", {});
      state.status = "stopped"; state.stopped_run_id = state.job?.run_id; await save(state); return publicState(state);
    }
    throw Error("invalid_operation");
  }
  chrome.runtime.onMessage.addListener((message, sender, respond) => {
    if (message?.namespace !== NS) return false;
    // Neither touches collection state, so neither waits behind a page that is still loading.
    (["STATUS", "FOCUS"].includes(message.type) ? handle(message,sender) : serialize(() => handle(message, sender))).then(payload => respond({ ok: true, payload }), error => respond({ ok: false, error: /^[a-z_]{1,60}$/.test(error.message) ? error.message : "extension_unavailable" }));
    return true;
  });
  chrome.webRequest.onBeforeSendHeaders.addListener(details => {
    const fields={};
    for(const header of details.requestHeaders || []) {
      const key={"accept-language":"accept_language","x-li-lang":"li_lang","x-li-track":"li_track"}[header.name.toLowerCase()];
      if(key) fields[key]=header.value;
    }
    const context=TinLinkedInBrowserContext.normalize(fields);
    if(context && details.tabId >= 0) {
      const observed = {at:Date.now(),tab_id:details.tabId,context};
      void chrome.storage.local.set({"tin.linkedin.collection.context.v3":observed,[`tin.linkedin.collection.context.${details.tabId}`]:observed});
    }
    if (!details.url) return;
    let query;
    try { const url = new URL(details.url); query = url.searchParams.get("queryId"); } catch { return; }
    if (!/^voyagerSearchDashClusters\.[a-f0-9]{20,64}$/.test(query || "")) return;
    void chrome.storage.local.set({ [`tin.linkedin.collection.query.${details.tabId}`]: query,
      ...(context ? {"tin.linkedin.collection.search": {id:query,at:Date.now(),tab_id:details.tabId,client_version:context.li_track.clientVersion}} : {}) });
  }, { urls:["https://www.linkedin.com/voyager/api/*"] }, ["requestHeaders","extraHeaders"]);
  chrome.tabs.onRemoved.addListener(tabId => void chrome.storage.local.remove([`tin.linkedin.collection.context.${tabId}`,`tin.linkedin.collection.query.${tabId}`]));
  // A tab the person has looked at is theirs from then on, even after they switch away.
  chrome.tabs.onActivated.addListener(({ tabId }) => void loadSetup().then(setup => setup?.tab_id === tabId ? chrome.storage.session.set({ [SETUP_KEPT]: tabId }) : undefined));
  chrome.alarms.onAlarm.addListener(alarm => {
    if (alarm.name === ALARM) void serialize(cycle);
    if (alarm.name === SETUP) void serialize(() => settleSetup());
  });
  chrome.runtime.onStartup.addListener(() => void serialize(cycle));
  chrome.runtime.onInstalled.addListener(({ reason }) => { if (["install", "update"].includes(reason)) void connectOpenTabs().catch(() => {}); });
  // Chrome may clear alarms on extension updates. Re-establish wakeups from durable state.
  void ready.then(async () => { const state = await load(); if (state.bearer) { await chrome.alarms.create(ALARM,{periodInMinutes:0.5}); schedule(); } });
  void serialize(() => settleSetup());
})();
