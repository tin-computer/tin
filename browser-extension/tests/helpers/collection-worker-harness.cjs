"use strict";

// A small Chrome for src/collection/worker.js: tabs, cookies, storage and alarms in memory, and a
// clock the test moves, so the waits of a setup run in milliseconds. `restart()` starts a second
// worker on the same browser, as Chrome does after it stops an idle one.
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { webcrypto } = require("node:crypto");

const SRC = path.resolve(__dirname, "../../src");
const NS = "tin.linkedin.collection.v3";
const TIN = "https://app.tin.computer";
const SECRET = "li-at-value-that-must-never-leave";
const clone = value => (value === undefined ? undefined : JSON.parse(JSON.stringify(value)));
const turns = async (count = 30) => {
  for (let turn = 0; turn < count; turn += 1) await new Promise(resolve => setImmediate(resolve));
};

function createWorkerHarness({ cookies = { li_at: SECRET, JSESSIONID: '"ajax:fixture"' }, tabs = [], manifest = "manifest.json" } = {}) {
  const h = {
    now: Date.parse("2026-01-05T10:00:00Z"), cookies, tabs: tabs.map(tab => ({ windowId: 1, status: "complete", active: false, ...tab })),
    local: new Map(), session: new Map(), alarms: new Map(), created: [], closed: [], injected: [], focused: [], reads: 0,
    loadsAfter: 1000, refuses: new Set(), saved: [], logs: [], responses: [],
    connection: { permission: { version: 1, mode: "local_only" }, cloud_available: true, session_available: false },
    // What LinkedIn answers for the signed-in member, or a finite code.
    me: { ok: true, value: { public_identifier: "test-owner", first_name: "Test", last_name: "Owner", pictures: [] } },
  };
  let nextTab = 500, worker;
  const tabById = id => h.tabs.find(tab => tab.id === id);
  // As Chrome does without the "tabs" permission: only addresses on permitted hosts are visible.
  const visible = tab => clone({ ...tab, url: /^https:\/\/([a-z.]+\.)?(linkedin\.com|tin\.computer)\//.test(tab.url || "") ? tab.url : undefined });
  const matches = (url, patterns) => [patterns].flat().some(pattern => String(url || "").startsWith(pattern.slice(0, -1)));
  const area = map => ({
    async get(keys) {
      return Object.fromEntries((keys === null ? [...map.keys()] : [keys].flat()).filter(key => map.has(key)).map(key => [key, clone(map.get(key))]));
    },
    async set(values) { for (const [key, value] of Object.entries(values)) map.set(key, clone(value)); },
    async remove(keys) { for (const key of [keys].flat()) map.delete(key); },
    async setAccessLevel() {},
  });

  function start() {
    const timers = new Map(), events = {};
    let nextTimer = 1;
    const event = name => ({ addListener(listener) { (events[name] ||= []).push(listener); } });
    const log = (...parts) => h.logs.push(parts.map(String).join(" "));
    const context = vm.createContext({
      URL, TextEncoder, Uint8Array, AbortSignal, crypto: webcrypto, navigator: { userAgent: "fixture" },
      console: { log, info: log, warn: log, error: log, debug: log },
      Date: class extends Date { static now() { return h.now; } },
      setTimeout(callback, ms = 0) { timers.set(nextTimer, { at: h.now + ms, callback }); return nextTimer++; },
      clearTimeout(id) { timers.delete(id); },
      async fetch(url, request = {}) {
        const route = new URL(url).pathname;
        if (route.endsWith("/session")) {
          h.saved.push(JSON.parse(request.body));
          Object.assign(h.connection, { session_available: true, session_expires_at: new Date(h.now + 3 * 86400000).toISOString() });
        }
        const body = route.endsWith("/pair") ? { project_id: "project-one" } : /\/(status|session)$/.test(route) ? clone(h.connection) : null;
        return { ok: true, status: 200, json: async () => body };
      },
    });
    context.TinLinkedInBrowserContext = { normalize: () => null };
    context.TinLinkedInRetireLegacy = async () => {};
    context.chrome = {
      runtime: { id: "tin-extension-test", getManifest: () => JSON.parse(fs.readFileSync(path.join(SRC, "..", manifest), "utf8")), getURL: file => `chrome-extension://tin-extension-test/${file}`,
        onMessage: event("message"), onStartup: event("startup"), onInstalled: event("installed") },
      storage: { local: area(h.local), session: area(h.session) },
      alarms: { onAlarm: event("alarm"), async create(name, alarm) { h.alarms.set(name, { ...alarm }); }, async clear(name) { return h.alarms.delete(name); } },
      cookies: {
        async get({ name }) { return h.cookies[name] ? { name, value: h.cookies[name] } : null; },
        async getAll() { return Object.entries(h.cookies).map(([name, value]) => ({ name, value, domain: ".linkedin.com", path: "/" })); },
      },
      tabs: {
        onRemoved: event("removed"), onActivated: event("activated"),
        async query({ url }) { return h.tabs.filter(tab => matches(tab.url, url)).map(visible); },
        async get(id) { const tab = tabById(id); if (!tab) throw Error(`No tab with id: ${id}.`); return visible(tab); },
        async create({ url, active }) {
          const tab = { id: nextTab++, windowId: 1, url, status: "complete", active };
          h.tabs.push(tab); h.created.push(clone(tab)); return visible(tab);
        },
        async update(id, { url, ...change }) {
          const tab = tabById(id);
          if (!tab) throw Error(`No tab with id: ${id}.`);
          if (url) Object.assign(tab, { pendingUrl: url, status: "loading", loaded_at: h.now + h.loadsAfter });
          else h.focused.push({ tab: id, ...change });
          return visible(Object.assign(tab, change));
        },
        async remove(id) { h.closed.push(id); h.tabs = h.tabs.filter(tab => tab.id !== id); },
        async reload() {},
      },
      windows: { async update(id, change) { h.focused.push({ window: id, ...change }); } },
      scripting: {
        async executeScript({ target, files }) {
          if (!tabById(target.tabId) || h.refuses.has(target.tabId)) throw Error("Cannot access contents of the page.");
          if (files) { h.injected.push({ tab: target.tabId, files: [...files] }); return [{ result: null }]; }
          h.reads += 1;
          return [{ result: clone(h.me) }];
        },
      },
      webRequest: { onBeforeSendHeaders: event("headers") },
    };
    context.importScripts = file => vm.runInContext(fs.readFileSync(path.join(SRC, file), "utf8"), context, { filename: file });
    context.importScripts("collection/worker.js");
    return { context, timers, events };
  }

  h.emit = async (name, ...values) => { for (const listener of worker.events[name] || []) listener(...values); await turns(); };
  h.restart = async () => { worker = start(); await turns(); };
  h.advance = async ms => {
    const end = h.now + ms;
    for (;;) {
      await turns();
      const due = [...worker.timers.values()].map(timer => timer.at);
      const next = Math.min(end, ...due, ...[...h.alarms.values()].map(alarm => alarm.when ?? Infinity), ...h.tabs.map(tab => tab.loaded_at ?? Infinity));
      h.now = Math.max(h.now, next);
      for (const tab of h.tabs) if (tab.loaded_at <= h.now) { Object.assign(tab, { url: tab.pendingUrl, status: "complete" }); delete tab.pendingUrl; delete tab.loaded_at; }
      for (const [id, timer] of [...worker.timers]) if (timer.at <= h.now) { worker.timers.delete(id); timer.callback(); }
      for (const [name, alarm] of [...h.alarms]) if (alarm.when <= h.now) { h.alarms.delete(name); await h.emit("alarm", { name }); }
      await turns();
      if (h.now >= end) return;
    }
  };
  // A message from an open Tin tab. Resolves when the worker answers; move the clock meanwhile.
  h.send = (type, payload = {}, sender = {}) => new Promise(resolve => {
    const origin = sender.origin || TIN;
    worker.events.message[0]({ namespace: NS, type, base: origin, ...payload },
      { url: `${origin}/integrations`, tab: { id: sender.tab ?? 1, windowId: 1 } }, value => { h.responses.push(clone(value)); resolve(clone(value)); });
  });
  h.ask = async (type, payload, ms = 15000) => {
    let answer;
    const pending = h.send(type, payload).then(value => { answer = value; });
    for (let waited = 0; !answer && waited < ms; waited += 100) { await turns(); if (!answer) await h.advance(100); }
    await pending;
    return answer;
  };
  h.activate = async id => { for (const tab of h.tabs) tab.active = tab.id === id; await h.emit("activated", { tabId: id }); };
  // Everything that left the worker, for checking that no sign-in value did.
  h.outside = () => JSON.stringify([h.responses, h.logs, [...h.local], [...h.session]]);
  return h.restart().then(() => h);
}

module.exports = { createWorkerHarness, SECRET, TIN };
