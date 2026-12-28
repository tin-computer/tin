"use strict";

const main = document.querySelector("#main");
const toast = document.querySelector("#toast");
const authRoot = document.querySelector("#auth-root");
const authView = document.querySelector("#auth-view");
const appShell = document.querySelector("#app-shell");
const projectName = document.querySelector("#project-name");
const projectSummary = document.querySelector("#project-summary");
const workflowCount = document.querySelector("#workflow-count");
const decisionCount = document.querySelector("#decision-count");
const agentRail = document.querySelector("#agent-rail");
const agentRailToggle = document.querySelector("#agent-rail-toggle");
const agentRailBody = document.querySelector("#agent-rail-body");
const agentCommand = document.querySelector("#agent-command");
const agentLastUsed = document.querySelector("#agent-last-used");
const agentRailStatus = document.querySelector(".agent-rail-status");
const copyAgentCommand = document.querySelector("#copy-agent-command");
const userAvatar = document.querySelector("#user-avatar");
const userName = document.querySelector("#user-name");
document.querySelector("#sign-out")?.addEventListener("click", () => signOutTin());
const projectSwitcher = document.querySelector("#project-switcher");
const projectMenu = document.querySelector("#project-menu");
const integrationProjectDialog = document.querySelector("#integration-project-dialog");
const integrationProjectForm = document.querySelector("#integration-project-form");
const integrationProjectTitle = document.querySelector("#integration-project-title");
const integrationProjectError = document.querySelector("#integration-project-error");
const integrationProjectCopy = document.querySelector("#integration-project-copy");
const integrationProjectOptions = document.querySelector("#integration-project-options");
const projectCreateDialog = document.querySelector("#project-create-dialog");
const projectCreateForm = document.querySelector("#project-create-form");
const projectCreateCopy = document.querySelector("#project-create-copy");
const projectCreateName = document.querySelector("#project-create-name");
const projectDeleteDialog = document.querySelector("#project-delete-dialog");
const projectDeleteForm = document.querySelector("#project-delete-form");
const projectDeleteCopy = document.querySelector("#project-delete-copy");
const projectDeleteName = document.querySelector("#project-delete-name");
const projectDeletePrompt = document.querySelector("#project-delete-prompt");
const projectInviteDialog = document.querySelector("#project-invite-dialog");
const projectInviteForm = document.querySelector("#project-invite-form");
const projectInviteCopy = document.querySelector("#project-invite-copy");
const projectInviteEmail = document.querySelector("#project-invite-email");
const projectInviteResult = document.querySelector("#project-invite-result");
const projectInviteUrl = document.querySelector("#project-invite-url");
const copyProjectInvite = document.querySelector("#copy-project-invite");

const RUNNING_STATES = new Set(["pending", "running"]);
// A teammate's personal run or saved workflow (one that uses their own LinkedIn) stays out of
// your My system and counts (Paper PW-A); Activity keeps it and says whose it was.
const yoursOrShared = (item) => !(item.personal && !item.mine);
const ACTIVE_TASK_STATES = new Set(["pending", "running", "needs_input", "paused"]);
const BILLING_ENABLED = document.documentElement.dataset.billingEnabled === "true";
// Work is internal to the Tin team: its tab shows only in the team's own project (Tin
// Computer), whose members are the team. The server refuses everyone else.
const WORK_PROJECT = (({ workProject }) => (workProject && !workProject.startsWith("{{") ? workProject : null))(document.documentElement.dataset);
const workShown = () => Boolean(WORK_PROJECT) && state.project?.id === WORK_PROJECT;
// Browser sign-ups see a locked dashboard until their coding agent sets up the first
// workflow or starts the first run. Server setting TIN_LITE_BROWSER_LOCK_ENABLED;
// unlocks on the next reload.
const BROWSER_LOCK_ENABLED = document.documentElement.dataset.browserLockEnabled === "true";
// Server-owned addresses: changing the dashboard must not move MCP's OAuth resource.
const APP_URL = configuredOrigin(document.documentElement.dataset.appUrl);
const MCP_URL = document.documentElement.dataset.mcpUrl?.startsWith("http")
  ? document.documentElement.dataset.mcpUrl : `${window.location.origin}/mcp`;

function configuredOrigin(value) {
  return value && !value.startsWith("{{") ? new URL(value).origin : window.location.origin;
}
// The saved workflow that holds a page's posting times (linkedin_slots.py).
const LINKEDIN_SLOTS_KEY = "social.linkedin_post_slots";
const ALLOWED_VIEWS = new Set(["workflows", "activity", "decisions", "work", "people", "leads", "campaigns", "analytics", "ai-visibility", "agent-recs", "files", "integrations"]);
if (BILLING_ENABLED) ALLOWED_VIEWS.add("billing");
// One small History API router. Legacy bookmarks are input-only compatibility;
// new links use paths. Document heading fragments are not application routes.
const DASHBOARD_ROUTE = /^(?:system|workflows|chat|activity|decisions|work(?:\/[a-z0-9-]{1,60}){0,2}|people|leads|campaigns(?:\/[0-9a-f-]{36})?|analytics|ai-visibility|agent-recs(?:\/[a-z0-9-]{1,60})?|files|integrations|connect|billing|file|(?:document|task|compare)\/[^/?]+)(?:\?|$)/;
// `carry` names the only current query parameters that survive; null keeps the rest.
function routeUrl(route, base = window.location.href, carry = null) {
  const url = new URL(base);
  const [path, query = ""] = route.replace(/^#?\/?/, "").split("?", 2);
  // Chat left the dashboard; old /chat links land on System.
  url.pathname = `/${["workflows", "chat"].includes(path) ? "system" : path}`;
  if (carry) for (const key of [...url.searchParams.keys()]) if (!carry.includes(key)) url.searchParams.delete(key);
  for (const key of ["return", "taskPath", "source", "path", "revision", "reviewRun", "compareRun", "back", "x_draft", "x_run", "x_back", "person"]) url.searchParams.delete(key);
  for (const [key, value] of new URLSearchParams(query)) url.searchParams.set(key, value);
  url.hash = "";
  return `${url.pathname}${url.search}`;
}
function normalizeDashboardUrl() {
  const url = new URL(window.location.href);
  const legacy = url.hash.replace(/^#\/?/, "");
  if (url.pathname === "/" && DASHBOARD_ROUTE.test(legacy)) {
    window.history.replaceState(null, "", routeUrl(legacy));
  } else if (["/", "/workflows", "/chat"].includes(url.pathname)) {
    url.pathname = "/system";
    window.history.replaceState(null, "", `${url.pathname}${url.search}${url.hash}`);
  }
}
function currentRoute() {
  return `${window.location.pathname.replace(/^\//, "")}${window.location.search}`;
}
function goToRoute(route) {
  // Moving inside the dashboard keeps only the project; sign-in and callback leftovers stay behind.
  const target = routeUrl(route, window.location.href, ["project"]);
  if (`${window.location.pathname}${window.location.search}${window.location.hash}` !== target) window.history.pushState(null, "", target);
  routeChanged();
}
normalizeDashboardUrl();
const RESOURCE_SCOPED_INTEGRATIONS = new Set(["analytics.gsc", "infra.github", "analytics.posthog"]);

// The one resource a scoped connection uses in this project, or null while unchosen.
function integrationSelection(integration) {
  const config = integration?.configuration || {};
  return config.selected_site_url || config.selected_repository || config.selected_project_id || null;
}

// Repositories Tin reads beside the website repository (the app, docs, an SDK); never written.
function codeRepositories(integration) {
  const names = integration?.configuration?.code_repositories;
  return Array.isArray(names) ? names.filter((name) => typeof name === "string") : [];
}

function integrationResourceNoun(providerKey) {
  if (providerKey === "infra.github") return "repository";
  if (providerKey === "analytics.posthog") return "PostHog project";
  return "Search Console property";
}
// Rendered as the last available row; saving creates a real custom.api.<name> connection.
const CUSTOM_API_TEMPLATE = Object.freeze({
  key: "custom.api",
  name: "Custom API",
  badge: "API",
  description: "Project API connection. Credentials stay in Tin.",
  unlocks: ["private code workflows"],
  connection_id: null,
  status: "available",
});
const CONNECT_REQUEST_KEY = "tin-lite:connect-providers";
const CONNECT_PROVIDERS = new Set(["infra.github", "infra.github_user", "analytics.gsc", "workspace.google", "ads.google", "payments.stripe", "analytics.posthog", "social.x", "social.linkedin", "network.linkedin"]);
let pendingConnectRequest = null;

function rememberConnectRequest(projectId, providers) {
  if (!projectId) return;
  pendingConnectRequest = { projectId, providers: [...new Set(providers.filter((key) => CONNECT_PROVIDERS.has(key)))] };
  try {
    window.sessionStorage.setItem(CONNECT_REQUEST_KEY, JSON.stringify(pendingConnectRequest));
  } catch (_error) {}
}

// A connect request from the founder's agent: /connect?project=…&providers=a,b opens the
// Integrations view filtered to those providers and keeps that filter across the OAuth round
// trips until the person leaves the view.
function adoptConnectRequest() {
  const url = new URL(window.location.href);
  if (url.pathname.replace(/\/$/, "") !== "/connect") return;
  const providers = (url.searchParams.get("providers") || "").split(",").map((s) => s.trim()).filter(Boolean);
  clearConnectRequest();
  rememberConnectRequest(url.searchParams.get("project"), providers);
  url.pathname = "/integrations";
  url.searchParams.delete("providers");
  url.hash = "";
  window.history.replaceState(null, "", `${url.pathname}${url.search}${url.hash}`);
  state.view = "integrations";
}

function connectRequest(projectId = state.project?.id) {
  let request = pendingConnectRequest;
  try {
    const stored = window.sessionStorage.getItem(CONNECT_REQUEST_KEY);
    if (stored) request = JSON.parse(stored);
  } catch (_error) {}
  if (!projectId || request?.projectId !== projectId || !Array.isArray(request.providers)) return [];
  return request.providers.filter((key) => CONNECT_PROVIDERS.has(key));
}

function clearConnectRequest() {
  pendingConnectRequest = null;
  try {
    window.sessionStorage.removeItem(CONNECT_REQUEST_KEY);
  } catch (_error) {}
}

const TIN_FOLDER_SHAPE = '<path d="M1.75 5.25A1.25 1.25 0 0 1 3 4h3l1.5 1.5H13a1.25 1.25 0 0 1 1.25 1.25v5.5A1.25 1.25 0 0 1 13 13.5H3a1.25 1.25 0 0 1-1.25-1.25z" fill="var(--file-icon-folder)" stroke="var(--file-icon-stroke)" stroke-width=".95" stroke-linejoin="round"/>';
const TIN_FOLDER_OPEN_SHAPE = '<path d="M1.75 8V5.25A1.25 1.25 0 0 1 3 4h3l1.5 1.5H13a1.25 1.25 0 0 1 1.25 1.25V8" fill="none" stroke="var(--file-icon-stroke)" stroke-width=".95" stroke-linejoin="round"/><path d="M3.4 8.25H14l-1.4 4.6a.9.9 0 0 1-.86.65H2.75a.85.85 0 0 1-.82-1.08z" fill="var(--file-icon-folder)" stroke="var(--file-icon-stroke)" stroke-width=".95" stroke-linejoin="round"/>';

// The tree draws this in place of a folder's chevron: a disclosure mark and a folder, closed or
// open. The row's --tin-tree-open (projectFileTreeUnsafeCss) picks one, so no code edits the rows.
const TIN_TREE_FOLDER_SYMBOL = `<symbol id="tin-tree-folder" viewBox="0 0 38 16">
  <g style="opacity: calc(1 - var(--tin-tree-open, 0))"><path d="M5.5 5 8.5 8l-3 3" fill="none" stroke="currentColor" stroke-width="1.1" stroke-linecap="round" stroke-linejoin="round"/><g transform="translate(22 0)">${TIN_FOLDER_SHAPE}</g></g>
  <g style="opacity: var(--tin-tree-open, 0)"><path d="M4 6.5 7 9.5l3-3" fill="none" stroke="currentColor" stroke-width="1.1" stroke-linecap="round" stroke-linejoin="round"/><g transform="translate(22 0)">${TIN_FOLDER_OPEN_SHAPE}</g></g>
</symbol>`;

const TIN_FILE_ICON_SPRITE = `<svg aria-hidden="true" width="0" height="0" style="position:absolute;overflow:hidden">
  <symbol id="file-tree-icon-chevron" viewBox="0 0 16 16"><path d="M5.5 3.5 10 8l-4.5 4.5" fill="none" stroke="currentColor" stroke-width=".95" stroke-linecap="round" stroke-linejoin="round"/></symbol>
  <symbol id="file-tree-icon-file" viewBox="0 0 16 16"><path d="M4 1.75h5.25l3 3v9.5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V2.75a1 1 0 0 1 1-1z" fill="var(--file-icon-surface)" stroke="var(--file-icon-stroke)" stroke-width=".95" stroke-linejoin="round"/><path d="M9.25 1.75v3h3" fill="none" stroke="var(--file-icon-stroke)" stroke-width=".95" stroke-linejoin="round"/></symbol>
  <symbol id="file-tree-icon-dot" viewBox="0 0 16 16"><circle cx="8" cy="8" r="1" fill="currentColor"/></symbol>
  <symbol id="file-tree-icon-lock" viewBox="0 0 16 16"><path d="M5 7V5.5a3 3 0 0 1 6 0V7m-7 0h8v6H4z" fill="none" stroke="currentColor" stroke-width=".95"/></symbol>
  <symbol id="tin-folder" viewBox="0 0 16 16">${TIN_FOLDER_SHAPE}</symbol>
  <symbol id="tin-folder-open" viewBox="0 0 16 16">${TIN_FOLDER_OPEN_SHAPE}</symbol>
  ${TIN_TREE_FOLDER_SYMBOL}
  <symbol id="tin-file" viewBox="0 0 16 16"><path d="M4 1.75h5.25l3 3v9.5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V2.75a1 1 0 0 1 1-1z" fill="var(--file-icon-surface)" stroke="var(--file-icon-stroke)" stroke-width=".95" stroke-linejoin="round"/><path d="M9.25 1.75v3h3" fill="none" stroke="var(--file-icon-stroke)" stroke-width=".95" stroke-linejoin="round"/></symbol>
  <symbol id="tin-markdown" viewBox="0 0 16 16"><path d="M4 1.75h5.25l3 3v9.5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V2.75a1 1 0 0 1 1-1z" fill="var(--file-icon-surface)" stroke="var(--file-icon-stroke)" stroke-width=".95" stroke-linejoin="round"/><path d="M9.25 1.75v3h3M5.5 8.5h5M5.5 11h3.25" fill="none" stroke="var(--file-icon-stroke)" stroke-width=".95" stroke-linecap="round" stroke-linejoin="round"/></symbol>
  <symbol id="tin-json" viewBox="0 0 16 16"><path d="M4 1.75h5.25l3 3v9.5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V2.75a1 1 0 0 1 1-1z" fill="var(--file-icon-surface)" stroke="var(--file-icon-stroke)" stroke-width=".95" stroke-linejoin="round"/><path d="M9.25 1.75v3h3" fill="none" stroke="var(--file-icon-stroke)" stroke-width=".95" stroke-linejoin="round"/><path d="M6.7 7.6c-.6 0-.9.3-.9.8v.7c0 .4-.25.6-.6.65.35.05.6.25.6.65v.7c0 .5.3.8.9.8M9.3 7.6c.6 0 .9.3.9.8v.7c0 .4.25.6.6.65-.35.05-.6.25-.6.65v.7c0 .5-.3.8-.9.8" fill="none" stroke="var(--file-icon-stroke)" stroke-width=".8" stroke-linecap="round" stroke-linejoin="round"/></symbol>
  <symbol id="tin-skill" viewBox="0 0 16 16"><path d="M4 1.75h5.25l3 3v9.5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V2.75a1 1 0 0 1 1-1z" fill="var(--file-icon-surface)" stroke="var(--file-icon-stroke)" stroke-width=".95" stroke-linejoin="round"/><path d="M9.25 1.75v3h3" fill="none" stroke="var(--file-icon-stroke)" stroke-width=".95" stroke-linejoin="round"/><path d="m8 7.5.65 1.35L10 9.5l-1.35.65L8 11.5l-.65-1.35L6 9.5l1.35-.65z" fill="var(--file-icon-stroke)"/></symbol>
</svg>`;

function tinFilesTheme() {
  const dark = document.documentElement.dataset.theme === "dark";
  return {
    name: dark ? "tin-coal" : "tin-paper",
    type: dark ? "dark" : "light",
    colors: {
      "focusBorder": "var(--tree-focus)",
      "foreground": "var(--ink)",
      "input.background": "var(--input-bg)",
      "input.foreground": "var(--ink)",
      "list.activeSelectionBackground": "var(--tree-active)",
      "list.activeSelectionForeground": "var(--ink)",
      "list.focusBackground": "var(--tree-active)",
      "list.hoverBackground": "var(--tree-hover)",
      "sideBar.background": "var(--paper-bg)",
      "sideBar.border": "var(--tree-border)",
      "sideBar.foreground": "var(--ink)",
      "sideBarSectionHeader.foreground": "var(--ink-muted)",
    },
    tokenColors: [],
  };
}

const TIN_AUTH_APPEARANCE = window.TinAuth.appearance;
const TIN_AUTH_LOCALIZATION = window.TinAuth.localization;

const state = {
  projects: [],
  project: null,
  projectAccess: "loading",
  projectDeleteProjectId: null,
  projectDeleteRequestId: null,
  projectDeleteName: null,
  signedInName: null,
  signedInUserId: null,
  workflows: [],
  runWorkflows: new Map(),
  projectWorkflows: [],
  systemSummary: null,
  runs: [],
  activity: [],
  integrations: [],
  decisions: [],
  // Proposed website changes and open judgment calls wait in Decisions beside run reviews.
  websiteChanges: [],
  judgmentCalls: [],
  // Film versions a coding agent uploaded, waiting for the founder (films.py).
  films: [],
  // The posting slots' queue, in order, and the slots.
  linkedInSlots: null,
  // The member's connection requests: sending on the LinkedIn card, and what People says.
  linkedInRequests: null,
  view: viewFromLocation(),
  documentRoute: documentRouteFromLocation(),
  taskRoute: taskRouteFromLocation(),
  fileRoute: fileRouteFromLocation(),
  compareRoute: compareRouteFromLocation(),
  comparePage: null,
  compareSessions: new Map(),
  compareReturnFocus: null,
  taskDetail: null,
  taskLoadingRunId: null,
  documentCache: new Map(),
  documentLoadingRunId: null,
  documentCleanup: null,
  filesSnapshot: null,
  filesLoading: false,
  filesError: null,
  filesSearch: "",
  filesDirectory: "",
  filesTree: null,
  filesByPath: new Map(),
  filesTreeSubscription: null,
  filesUpdated: false,
  fileCache: new Map(),
  fileLoadingKey: null,
  fileError: null,
  workflowFilter: "all",
  workflowSection: "yours",
  templateView: "all",
  workflowSearch: "",
  workflowEditor: null,
  // My system's folded groups this viewer opened, remembered in the browser (Paper SYS-C).
  systemGroupsOpen: null,
  expandedRun: null,
  diagramPanel: null,
  runDetails: new Map(),
  activityFilter: "all",
  activityHasMore: false,
  activityLoading: false,
  decisionId: null,
  agentTab: "claude",
  // The lock page starts on Codex like the website hero; a click moves both surfaces.
  lockTab: null,
  // The agent's progress the lock page follows, its poll, and the switch to the plan's project.
  lockSetup: null,
  lockPollTimer: null,
  lockOpenTimer: null,
  lockOpenAt: null,
  integrationFilter: "all",
  integrationSearch: "",
  expandedIntegration: null,
  linkedInManaging: false,
  // Tin Analytics' card: a request in flight, its last refusal, the typed address, the script
  // line shown, and the Stop measuring confirmation.
  analyticsBusy: false,
  analyticsError: null,
  analyticsAddress: "",
  analyticsLine: false,
  analyticsConfirm: false,
  // The reporter's step (Paper INST-4): hidden by the founder, its value shown, and the value
  // itself once a member asked for it. The value lives only in this tab's memory.
  analyticsStepHidden: false,
  analyticsStepOpen: false,
  analyticsValueShown: false,
  analyticsReporter: null,
  githubInstallationChoice: null,
  resourceChoice: null,
  stripeKeyChoice: null,
  projectCreateWorkspaceId: null,
  projectCreateRequestId: null,
  projectCreatePersonal: false,
  pendingReviewRunIds: new Set(),
  // The System calendar: the week on screen and the weeks already read (see ensureWeek).
  week: null,
  deferredReviewRunIds: [],
  pollTimer: null,
  pollInFlight: false,
  projectGeneration: 0,
};

function viewFromLocation() {
  if (xDraftPathFromLocation()) return "x-draft";
  if (compareRouteFromLocation()) return "compare";
  if (documentRouteFromLocation()) return "document";
  if (taskRouteFromLocation()) return "task";
  if (fileRouteFromLocation()) return "file";
  const path = window.location.pathname.slice(1);
  // Work's pages: /work, /work/<client>, /work/<client>/<stream>.
  if (/^work\/[a-z0-9-]{1,60}(?:\/[a-z0-9-]{1,60})?$/.test(path)) return "work";
  // One campaign: /campaigns/<id>.
  if (/^campaigns\/[0-9a-f-]{36}$/.test(path)) return "campaigns";
  // Agent Recs' pages: /agent-recs/<page>.
  if (/^agent-recs\/[a-z0-9-]{1,60}$/.test(path)) return "agent-recs";
  const view = path === "system" ? "workflows" : path;
  return ALLOWED_VIEWS.has(view) ? view : "workflows";
}

function xDraftPathFromLocation() {
  const path = new URLSearchParams(window.location.search).get("x_draft");
  return path && path.length <= 512 ? path : null;
}

function fileRouteFromLocation() {
  const raw = currentRoute();
  const [path, query = ""] = raw.split("?", 2);
  if (path !== "file") return null;
  const values = new URLSearchParams(query);
  const filePath = values.get("path");
  const revision = values.get("revision");
  const reviewRunId = values.get("reviewRun");
  if (!filePath || !/^[0-9a-f]{40}$/.test(revision || "")) return null;
  const compareRun = values.get("compareRun");
  return { path: filePath, revision, reviewRunId: reviewRunId || null,
    compareRun: /^[0-9a-f-]{36}$/i.test(compareRun || "") ? compareRun : null,
    compareReturn: ["decisions", "activity", "workflows"].includes(values.get("return")) ? values.get("return") : "decisions",
    backTo: ALLOWED_VIEWS.has(values.get("back") || "") ? values.get("back") : null,
    backToDecision: values.get("back") === "decisions",
    source: values.get("source") === "retained" && compareRun ? "retained" : "canonical",
  };
}

function compareRouteFromLocation() {
  const [path, query = ""] = currentRoute().split("?", 2);
  const match = path.match(/^compare\/([0-9a-f-]{36})$/i);
  if (!match) return null;
  const returnView = new URLSearchParams(query).get("return");
  return { runId: match[1], returnView: ["decisions", "activity", "workflows"].includes(returnView) ? returnView : "decisions" };
}

function taskRouteFromLocation() {
  const raw = window.location.pathname.slice(1);
  const match = raw.match(/^task\/([^/]+)$/);
  if (!match) return null;
  try {
    return { runId: decodeURIComponent(match[1]) };
  } catch (_error) {
    return null;
  }
}

function documentRouteFromLocation() {
  const raw = currentRoute();
  const [path, query = ""] = raw.split("?", 2);
  const match = path.match(/^document\/([^/]+)$/);
  if (!match) return null;
  const returnView = new URLSearchParams(query).get("return");
  const taskPath = new URLSearchParams(query).get("taskPath");
  let runId;
  try {
    runId = decodeURIComponent(match[1]);
  } catch (_error) {
    return null;
  }
  return {
    runId,
    returnView: taskPath ? "task" : ALLOWED_VIEWS.has(returnView) ? returnView : "workflows",
    taskPath: taskPath || null,
    source: new URLSearchParams(query).get("source") === "retained" ? "retained" : "canonical",
  };
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function formatWorkflowKey(key) {
  return String(key || "workflow").replaceAll("_", "-");
}

function shortRunId(id) {
  return `run_${String(id || "").slice(0, 4)}`;
}

function humanize(value) {
  const words = String(value || "").replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function timeLabel(value) {
  if (!value) return "now";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "now";
  const seconds = Math.max(0, Math.floor((Date.now() - date.getTime()) / 1000));
  if (seconds < 60) return "now";
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
  return date.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

// Dates in documents and files are written in full, as the documents write them: 16 Oct 2026.
const DOCUMENT_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
function documentDate(date, withTime = false) {
  const day = `${date.getDate()} ${DOCUMENT_MONTHS[date.getMonth()]} ${date.getFullYear()}`;
  return withTime ? `${day}, ${ledgerTime(date)}` : day;
}

function clockTime(date = new Date()) {
  const value = date instanceof Date ? date : new Date(date);
  if (Number.isNaN(value.getTime())) return "";
  return value.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function ledgerTime(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "--:--";
  return date.toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

function dayKey(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "unknown";
  return `${date.getFullYear()}-${date.getMonth()}-${date.getDate()}`;
}

function dayLabel(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "date unknown";
  const today = new Date();
  const yesterday = new Date(today);
  yesterday.setDate(today.getDate() - 1);
  const calendar = date.toLocaleDateString(undefined, { month: "short", day: "numeric" }).toLowerCase();
  if (dayKey(date) === dayKey(today)) return `today · ${calendar}`;
  if (dayKey(date) === dayKey(yesterday)) return `yesterday · ${calendar}`;
  return calendar;
}

// A file upload whose progress can be shown; fetch reports none while a body is sent.
async function uploadWithProgress(path, file, { onProgress, attach } = {}) {
  const token = await window.Clerk?.session?.getToken();
  if (!token) throw new Error("Your Tin session has ended. Sign in again.");
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("POST", path);
    request.setRequestHeader("Authorization", `Bearer ${token}`);
    request.setRequestHeader("Accept", "application/json");
    request.setRequestHeader("Content-Type", file.type);
    request.upload.onprogress = (event) => onProgress?.(event.loaded);
    request.onload = () => {
      let payload = null;
      try {
        payload = JSON.parse(request.responseText);
      } catch (_error) {}
      if (request.status >= 200 && request.status < 300 && payload) return resolve(payload);
      const detail = payload?.detail;
      reject(new Error(typeof detail === "string" ? detail : detail?.message || `${request.status} ${request.statusText}`));
    };
    request.onerror = () => reject(new Error("The upload didn't reach Tin."));
    request.onabort = () => reject(new Error("Upload cancelled."));
    attach?.(request);
    request.send(file);
  });
}

async function authorizedFetch(path, options = {}) {
  const token = await window.Clerk?.session?.getToken();
  if (!token) throw new Error("Your Tin session has ended. Sign in again.");
  const response = await fetch(path, {
    ...options,
    headers: {
      Accept: "application/json",
      Authorization: `Bearer ${token}`,
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      ...(options.headers || {}),
    },
  });
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    let code = null;
    let detail = null;
    try {
      const payload = await response.json();
      if (typeof payload.detail === "string") message = payload.detail;
      if (payload.detail?.message) message = payload.detail.message;
      code = payload.detail?.code || null;
      detail = payload.detail ?? null;
    } catch (_error) {
      // Keep the HTTP status when the server did not return JSON.
    }
    const error = new Error(message);
    error.status = response.status;
    error.code = code;
    error.detail = detail;
    throw error;
  }
  return response;
}

async function api(path, options = {}) {
  if (window.TinRunPaymentCard) {
    const cardContext = currentProjectContext();
    options = await window.TinRunPaymentCard.prepare(path, options, {
      workflows: state.workflows, projectWorkflows: state.projectWorkflows,
      assertContext() { if (!isCurrentProjectContext(cardContext)) throw new Error("Project changed. Run not started."); },
    });
  }
  if (state.billing?.enabled && options.method === "POST") {
    const context = currentProjectContext();
    const response = await window.TinBilling.paidStart({
      path, options, projectId: context.projectId, actor: state.signedInUserId,
      fetch: authorizedFetch,
      assertContext() { if (!isCurrentProjectContext(context)) throw new Error("Project changed. Run not started."); },
    });
    return response.status === 204 ? null : response.json();
  }
  const response = await authorizedFetch(path, options);
  return response.status === 204 ? null : response.json();
}

function showToast(message) {
  // A modal dialog sits in the top layer above everything else, so the toast joins it there.
  const host = document.querySelector("dialog:modal") || document.body;
  if (toast.parentElement !== host) host.append(toast);
  toast.textContent = message;
  toast.classList.add("is-visible");
  window.clearTimeout(showToast.timer);
  showToast.timer = window.setTimeout(() => toast.classList.remove("is-visible"), 3200);
}

function showIntegrationDialogError(message) {
  // Failures inside the connection dialog stay in it until the founder retries or closes it.
  integrationProjectError.textContent = message || "";
  integrationProjectError.hidden = !message;
}

async function signOutTin() {
  await window.Clerk.signOut();
  window.location.assign("/");
}

function currentProjectContext() {
  return { projectId: state.project?.id || null, generation: state.projectGeneration };
}

function isCurrentProjectContext(context) {
  return context.projectId === state.project?.id && context.generation === state.projectGeneration;
}

function projectStorageKey() {
  return state.signedInUserId ? `tin-lite:project:${state.signedInUserId}` : null;
}

function storedProjectId() {
  const key = projectStorageKey();
  if (!key) return null;
  try {
    return window.localStorage.getItem(key);
  } catch (_error) {
    return null;
  }
}

function persistProjectSelection(projectId) {
  const key = projectStorageKey();
  if (key) {
    try {
      window.localStorage.setItem(key, projectId);
    } catch (_error) {
      // The URL remains the durable browser fallback when storage is unavailable.
    }
  }
  const url = new URL(window.location.href);
  url.searchParams.set("project", projectId);
  window.history.replaceState(null, "", `${url.pathname}${url.search}${url.hash}`);
}

function selectedProject(projects, invitedProjectId = null) {
  const byId = new Map(projects.map((project) => [project.id, project]));
  const urlProjectId = new URL(window.location.href).searchParams.get("project");
  return byId.get(invitedProjectId) || byId.get(urlProjectId) || byId.get(storedProjectId()) || projects[0];
}

function renderProjectMenu() {
  projectMenu.replaceChildren();
  const groups = new Map();
  for (const project of state.projects) {
    const key = project.workspace_id || `project:${project.id}`;
    if (!groups.has(key)) {
      groups.set(key, {
        id: project.workspace_id,
        name: project.workspace_name || "Workspace",
        canCreate: false,
        projects: [],
      });
    }
    const group = groups.get(key);
    group.canCreate ||= Boolean(project.can_create_project_in_workspace);
    group.projects.push(project);
  }
  const list = document.createElement("div");
  list.className = "project-menu-list";
  const showWorkspaceNames = groups.size > 1;
  for (const group of groups.values()) {
    const section = document.createElement("div");
    section.className = "project-menu-group";
    if (showWorkspaceNames) {
      const heading = document.createElement("div");
      heading.className = "project-menu-heading";
      heading.innerHTML = `<span>Workspace · ${escapeHtml(group.name)}</span>`;
      if (group.canCreate && group.id) {
        const create = document.createElement("button");
        create.type = "button";
        create.className = "project-menu-create";
        create.textContent = "New project";
        create.addEventListener("click", () => openProjectCreate(group.id, group.name));
        heading.append(create);
      }
      section.append(heading);
    }
    for (const project of group.projects) {
      const item = document.createElement("button");
      const current = project.id === state.project?.id;
      item.type = "button";
      item.className = `project-menu-item${current ? " is-current" : ""}`;
      item.dataset.projectId = project.id;
      item.title = project.name;
      if (current) item.setAttribute("aria-current", "true");
      const memberCount = Math.max(1, Number(project.member_count) || 1);
      item.innerHTML = `<span>${escapeHtml(project.name)}</span><small>${memberCount} ${memberCount === 1 ? "member" : "members"}</small>`;
      item.addEventListener("click", () => switchProject(project.id));
      section.append(item);
    }
    list.append(section);
  }
  const actions = document.createElement("div");
  actions.className = "project-menu-actions";
  const invite = document.createElement("button");
  invite.type = "button";
  invite.textContent = "Invite someone →";
  invite.addEventListener("click", openProjectInvite);
  actions.append(invite);
  if (state.billing?.enabled) {
    const billing = document.createElement("button");
    billing.type = "button";
    billing.textContent = state.billing.is_admin ? "Billing →" : "Spending →";
    billing.addEventListener("click", () => { closeProjectMenu(); navigate("billing"); });
    actions.append(billing);
  }
  const currentGroup = [...groups.values()].find((group) =>
    group.projects.some((project) => project.id === state.project?.id));
  if (!showWorkspaceNames && currentGroup?.canCreate && currentGroup.id) {
    const create = document.createElement("button");
    create.type = "button";
    create.textContent = "New project →";
    create.addEventListener("click", () => openProjectCreate(currentGroup.id, currentGroup.name));
    actions.append(create);
  } else if (state.projects.length && !state.projects.some((project) => project.can_create_project_in_workspace)) {
    const createPersonal = document.createElement("button");
    createPersonal.type = "button";
    createPersonal.textContent = "Create my workspace →";
    createPersonal.addEventListener("click", openPersonalWorkspaceCreate);
    actions.append(createPersonal);
  }
  if (state.project?.can_delete) {
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "project-menu-danger";
    remove.textContent = "Delete project →";
    remove.addEventListener("click", openProjectDelete);
    actions.append(remove);
  }
  list.append(actions);
  projectMenu.append(list);
}

function openProjectCreate(workspaceId, workspaceName) {
  closeProjectMenu();
  state.projectCreateWorkspaceId = workspaceId;
  state.projectCreateRequestId = window.crypto.randomUUID();
  state.projectCreatePersonal = false;
  projectCreateCopy.textContent = `Create it in ${workspaceName}. Its files and access stay project-scoped.`;
  projectCreateName.value = "";
  projectCreateDialog.showModal();
  window.requestAnimationFrame(() => projectCreateName.focus());
}

function openPersonalWorkspaceCreate() {
  closeProjectMenu();
  state.projectCreateWorkspaceId = null;
  state.projectCreateRequestId = null;
  state.projectCreatePersonal = true;
  projectCreateCopy.textContent = "Create your personal workspace and its first project.";
  projectCreateName.value = personalProjectName();
  projectCreateDialog.showModal();
  window.requestAnimationFrame(() => projectCreateName.select());
}

function openProjectInvite() {
  if (!state.project) return;
  closeProjectMenu();
  projectInviteForm.reset();
  projectInviteCopy.textContent = `Invite a verified email address to ${state.project.name}. Every member has the same project access.`;
  projectInviteResult.hidden = true;
  projectInviteUrl.textContent = "";
  projectInviteDialog.showModal();
  window.requestAnimationFrame(() => projectInviteEmail.focus());
}

function openProjectDelete() {
  if (!state.project?.can_delete) return;
  closeProjectMenu();
  state.projectDeleteProjectId = state.project.id;
  state.projectDeleteRequestId = window.crypto.randomUUID();
  state.projectDeleteName = state.project.name;
  projectDeleteCopy.textContent = `Deleting ${state.project.name} stops its running work, removes its schedules, disconnects its integrations and removes its files for every member. Billing history stays. This cannot be undone.`;
  projectDeletePrompt.replaceChildren("Type ", Object.assign(document.createElement("strong"), { textContent: state.project.name }), " to confirm");
  projectDeleteName.placeholder = state.project.name;
  projectDeleteName.value = "";
  updateProjectDeleteConfirm();
  projectDeleteDialog.showModal();
  window.requestAnimationFrame(() => projectDeleteName.focus());
}

function updateProjectDeleteConfirm() {
  const confirm = projectDeleteForm.querySelector("[data-confirm-project-delete]");
  confirm.disabled = projectDeleteName.value.trim() !== state.projectDeleteName;
}

function forgetProjectSelection(projectId) {
  const key = projectStorageKey();
  try {
    if (key && window.localStorage.getItem(key) === projectId) window.localStorage.removeItem(key);
  } catch (_error) {
    // Storage may be unavailable; the URL is cleared below either way.
  }
  const url = new URL(window.location.href);
  if (url.searchParams.get("project") === projectId) {
    url.searchParams.delete("project");
    window.history.replaceState(null, "", `${url.pathname}${url.search}${url.hash}`);
  }
}

function projectDeletedMessage(deleted) {
  const stopped = Number(deleted?.stopped_runs) || 0;
  const base = `${deleted.name} deleted.`;
  return stopped ? `${base} ${stopped} running ${stopped === 1 ? "run" : "runs"} stopped.` : base;
}

async function deleteProject() {
  const projectId = state.projectDeleteProjectId;
  const requestId = state.projectDeleteRequestId;
  const name = state.projectDeleteName;
  if (!projectId || !requestId || projectDeleteName.value.trim() !== name) return;
  const confirm = projectDeleteForm.querySelector("[data-confirm-project-delete]");
  confirm.disabled = true;
  confirm.textContent = "Deleting…";
  try {
    const params = new URLSearchParams({ request_id: requestId, confirm_name: name });
    const deleted = await api(`/api/projects/${encodeURIComponent(projectId)}?${params}`, { method: "DELETE" });
    await afterProjectDeleted(deleted);
  } catch (error) {
    showToast(`Could not delete ${name}: ${error.message}`);
    confirm.disabled = false;
  } finally {
    confirm.textContent = "Delete project";
  }
}

async function afterProjectDeleted(deleted) {
  projectDeleteDialog.close();
  forgetProjectSelection(deleted.project_id);
  state.projects = await api("/api/projects");
  if (state.projects.length) {
    await loadProject(selectedProject(state.projects));
  } else {
    state.project = null;
    await bootstrap();
  }
  showToast(projectDeletedMessage(deleted));
}

function closeProjectMenu({ restoreFocus = false } = {}) {
  projectMenu.hidden = true;
  projectSwitcher.setAttribute("aria-expanded", "false");
  projectSwitcher.classList.remove("is-open");
  if (restoreFocus) projectSwitcher.focus();
}

function openProjectMenu({ focus = "current" } = {}) {
  if (projectSwitcher.disabled || !state.projects.length) return;
  renderProjectMenu();
  projectMenu.hidden = false;
  projectSwitcher.setAttribute("aria-expanded", "true");
  projectSwitcher.classList.add("is-open");
  const items = [...projectMenu.querySelectorAll("[data-project-id]")];
  const target = focus === "last"
    ? items.at(-1)
    : focus === "first"
      ? items[0]
      : items.find((item) => item.getAttribute("aria-current") === "true") || items[0];
  target?.focus();
}

function handleProjectMenuKeydown(event) {
  const items = [...projectMenu.querySelectorAll("[data-project-id]")];
  const index = items.indexOf(document.activeElement);
  let next = null;
  if (event.key === "ArrowDown") next = items[(index + 1 + items.length) % items.length];
  if (event.key === "ArrowUp") next = items[(index - 1 + items.length) % items.length];
  if (event.key === "Home") next = items[0];
  if (event.key === "End") next = items.at(-1);
  if (event.key === "Escape") {
    event.preventDefault();
    closeProjectMenu({ restoreFocus: true });
    return;
  }
  if ((event.key === "Enter" || event.key === " ") && index >= 0) {
    event.preventDefault();
    items[index].click();
    return;
  }
  if (next) {
    event.preventDefault();
    next.focus();
  }
}

function activeUnsavedWorkflowRuns() {
  return state.runs.filter(
    (run) =>
      !run.project_workflow_id &&
      run.workflow_name !== "project.task" &&
      RUNNING_STATES.has(run.status),
  );
}

function registryWorkflows() {
  return state.workflows.filter((workflow) => workflow.definition?.kind !== "task");
}

const UNASSIGNED_WORKFLOW_SYSTEM = "__unassigned__";

function registrySystemKey(workflow) {
  return workflow.system_id && workflow.system_name
    ? `system:${workflow.system_id}`
    : UNASSIGNED_WORKFLOW_SYSTEM;
}

function registrySystemGroups(workflows) {
  const groups = new Map();
  for (const workflow of workflows) {
    const key = registrySystemKey(workflow);
    if (!groups.has(key)) {
      const unassigned = key === UNASSIGNED_WORKFLOW_SYSTEM;
      groups.set(key, {
        key,
        name: unassigned ? "Not in a system" : workflow.system_name,
        order: unassigned ? Number.MAX_SAFE_INTEGER : workflow.system_order,
        unassigned,
        workflows: [],
      });
    }
    groups.get(key).workflows.push(workflow);
  }
  return [...groups.values()].sort((left, right) => {
    if (left.unassigned !== right.unassigned) return left.unassigned ? 1 : -1;
    const order = Number(left.order ?? Number.MAX_SAFE_INTEGER) - Number(right.order ?? Number.MAX_SAFE_INTEGER);
    return order || left.name.localeCompare(right.name);
  });
}

function workflowHasRegistryState(workflow, status) {
  if (status === "paused") {
    return state.projectWorkflows.some(
      (configured) => configured.workflow_id === workflow.id && configured.status === "paused" && yoursOrShared(configured),
    ) || state.runs.some(
      (run) => run.workflow_id === workflow.id && run.status === "paused" && yoursOrShared(run),
    );
  }
  if (status === "running") {
    return state.runs.some(
      (run) => run.workflow_id === workflow.id && RUNNING_STATES.has(run.status) && yoursOrShared(run),
    );
  }
  return state.runs.some(
    (run) => run.workflow_id === workflow.id && run.status === "needs_input",
  );
}

function workflowCountLabel(count) {
  return `${count} ${count === 1 ? "workflow" : "workflows"}`;
}

function registrySystemFact(group, total, searching) {
  if (searching) return `${group.workflows.length} of ${total}`;
  const states = [
    ["needs_input", "needs you"],
    ["running", "running"],
    ["paused", "paused"],
  ];
  const live = states
    .map(([status, label]) => [
      group.workflows.filter((workflow) => workflowHasRegistryState(workflow, status)).length,
      label,
    ])
    .find(([count]) => count > 0);
  return live
    ? `${workflowCountLabel(group.workflows.length)} · ${live[0]} ${live[1]}`
    : workflowCountLabel(group.workflows.length);
}

function workflowSearchMatch(value, query, className) {
  if (!query) return escapeHtml(value);
  const lower = value.toLowerCase();
  let cursor = 0;
  let html = "";
  while (cursor < value.length) {
    const match = lower.indexOf(query, cursor);
    if (match < 0) {
      html += escapeHtml(value.slice(cursor));
      break;
    }
    html += escapeHtml(value.slice(cursor, match));
    html += `<span class="${className}">${escapeHtml(value.slice(match, match + query.length))}</span>`;
    cursor = match + query.length;
  }
  return html;
}

function renderRegistryWorkflows(registry, visibleRegistry, query, rawQuery) {
  if (!visibleRegistry.length) {
    const displayQuery = rawQuery.trim();
    return `<div class="registry-search-empty">
      <strong>No workflows match “${escapeHtml(displayQuery)}”.</strong>
      <span>Search looks at workflow names and ids across all ${registry.length} in the registry.</span>
      <div><button type="button" data-clear-workflow-search>Clear search</button></div>
    </div>`;
  }
  const totals = new Map(
    registrySystemGroups(registry).map((group) => [group.key, group.workflows.length]),
  );
  const groups = registrySystemGroups(visibleRegistry);
  const searching = Boolean(query);
  const resultCount = searching
    ? `<div class="registry-search-count">${visibleRegistry.length} ${visibleRegistry.length === 1 ? "match" : "matches"} in ${groups.length} ${groups.length === 1 ? "group" : "groups"}</div>`
    : "";
  return `${resultCount}${groups.map((group) => `<section class="registry-system-group">
    <header class="registry-system-header ${group.unassigned ? "is-unassigned" : ""}">
      <strong>${escapeHtml(group.name)}</strong>
      <code>${escapeHtml(registrySystemFact(group, totals.get(group.key), searching))}</code>
    </header>
    <div class="registry-system-workflows">
      ${group.workflows.map((workflow) => workflowEditor(workflow) || registryWorkflowCard(workflow, query)).join("")}
    </div>
  </section>`).join("")}`;
}

function workflowRequirementState(workflow) {
  const requirements = workflow.definition?.integration_requirements || [];
  return requirements.map((requirement) => {
    const integration = state.integrations.find((item) => item.key === requirement.provider_key);
    const granted = new Set(
      integration?.configuration?.granted_capabilities || integration?.capabilities || [],
    );
    const configured = Boolean(integration?.connection_id) && integration.status === "connected";
    const capable = (requirement.capabilities || []).every((capability) => granted.has(capability));
    const selected = integrationSelection(integration);
    const resourceReady = !RESOURCE_SCOPED_INTEGRATIONS.has(requirement.provider_key) || Boolean(selected);
    return { requirement, integration, ready: configured && capable && resourceReady };
  });
}

// A workflow's description opens with what it does; the list shows that sentence and the
// setup card the rest. "website.change" has no space after its dot, so it never splits.
function workflowSummary(description) {
  const text = String(description || "").trim();
  return text.match(/^.*?[.!?](?=\s+[A-Z])/s)?.[0] || text;
}

// Paper WF-A ("System · workflows list"): the first sentence on a readable measure, and the
// last run beside the key instead of under the actions.
function systemTemplateCard(workflow, query) {
  if (state.workflowEditor?.workflowId === workflow.id && !state.workflowEditor.projectWorkflowId) {
    return systemTemplateSetupCard(workflow);
  }
  const saved = Boolean(workflow.saved);
  const count = Number(workflow.project_workflow_count || 0);
  const contextLabel = count
    ? `${count} ${count === 1 ? "workflow" : "workflows"} in My system`
    : saved ? "not set up yet" : "";
  const summary = workflowSummary(workflow.description);
  // A search that matched only the rest of the description shows all of it, so the match shows.
  const description = query && !`${workflow.title} ${workflow.key} ${summary}`.toLowerCase().includes(query)
    ? workflow.description
    : summary;
  const lastRun = workflow.last_run_id && workflow.last_run_at
    ? ` · <button class="system-last-run" type="button" data-template-last-run="${escapeHtml(workflow.last_run_id)}">last run ${escapeHtml(dayLabel(workflow.last_run_at))}, ${escapeHtml(ledgerTime(workflow.last_run_at))}</button>`
    : "";
  return `<article class="system-template-card">
    <span class="system-template-identity">
      <strong>${workflowSearchMatch(workflow.title, query, "workflow-search-title-match")}</strong>
      <span class="system-template-description">${escapeHtml(description)}</span>
      <code>${workflowSearchMatch(workflow.key, query, "workflow-search-id-match")}${contextLabel ? ` · ${escapeHtml(contextLabel)}` : ""}${lastRun}</code>
    </span>
    <span class="system-template-side">
      <span class="system-template-actions ${state.templateView === "saved" ? "is-saved-view" : ""}">
        ${saved
          ? `<span class="system-saved-mark"><i aria-hidden="true"></i>Saved</span>${state.templateView === "saved" ? `<button class="system-quiet-action" type="button" data-remove-saved-template="${escapeHtml(workflow.id)}">Remove from saved</button>` : ""}`
          : `<button class="system-quiet-action" type="button" data-save-template="${escapeHtml(workflow.id)}">Save</button>`}
        ${systemDiagramSlot(workflow)}
        <button class="button-secondary" type="button" data-configure-workflow="${escapeHtml(workflow.id)}">Set up</button>
      </span>
    </span>
  </article>`;
}

const isXAuthoring = workflow => ["social.x_style", "social.x_compose", "social.x_draft"].includes(workflow?.key);

function xWorkflowFields(workflow, inputs = {}) {
  const schema = workflow.definition?.input_schema || {};
  const field = name => {
    const definition = schema.properties?.[name];
    if (!definition) return "";
    const label = definition.title || humanize(name);
    return `<label class="system-setting"><strong>${escapeHtml(label)}</strong>${workflowInputControl(`input:${name}`, definition, inputs[name] ?? definition.default ?? "", label, `x-input-${name}`, (schema.required || []).includes(name))}</label>`;
  };
  // Account IDs remain in saved/MCP inputs, but are not a user-facing form field.
  const account = inputs.account_id ? `<input type="hidden" name="input:account_id" value="${escapeHtml(inputs.account_id)}">` : "";
  if (["social.x_compose", "social.x_draft"].includes(workflow.key)) return `<div class="x-workflow-fields">${account}${field("direction")}${field("post_count")}${field("notes")}
    <details class="x-workflow-details" ${inputs.evidence_paths?.length || inputs.plan_path || inputs.asset_paths?.length ? "open" : ""}><summary>Relevant files, a social plan or existing media</summary><div>${field("evidence_paths")}${field("plan_path")}${field("asset_paths")}</div></details>
    ${workflow.key === "social.x_draft" ? `<details class="x-workflow-details" ${inputs.supplied_samples || inputs.source_path || inputs.preferences ? "open" : ""}><summary>Writing samples for first-time voice setup (optional)</summary><div>${field("supplied_samples")}${field("source_path")}${field("preferences")}</div></details><p class="system-config-note">Reuses your X guide. If needed, learns from supplied samples or your connected public X account, then continues after you approve the guide. Without samples, drafts from project context.</p>` : '<p class="system-config-note">Reads current project context and your approved X guide automatically.</p>'}</div>`;
  const connection = state.integrations.find(item => item.key === "social.x" && item.status === "connected");
  const source = ["connected", "supplied"].includes(inputs.sample_source) ? inputs.sample_source
    : inputs.supplied_samples || inputs.source_path || inputs.preferences ? "supplied" : "connected";
  return `<div class="x-workflow-fields" data-x-voice-fields>${account}
    <div class="system-setting"><strong>Learn from</strong>${tinSegmentedControl("input:sample_source", source, [["connected", "Connected X account"], ["supplied", "My samples"]], "Learn from")}</div>
    <div data-x-connected-source><p class="system-config-note">${connection ? `${escapeHtml(connection.external_account_label || "X account")} · Connected` : 'Connect your public X account in Integrations. <button class="button-quiet" type="button" data-open-integrations>Connect X →</button>'}</p><p class="system-config-note">Up to 50 of your own posts, with more weight on recent writing.</p></div>
    <div class="x-workflow-fields" data-x-supplied-source>${field("supplied_samples")}
      <div class="system-setting"><strong>Samples in project Files (optional)</strong><div data-x-sample-picker>${tinSelectControl("input:source_path", inputs.source_path || "", [["", "Choose a Markdown file…"], ...(inputs.source_path ? [[inputs.source_path, inputs.source_path]] : [])], "Samples in project Files")}</div></div>
      <p class="system-config-note">Use pasted samples, a project file or your preferences. An X connection is optional.</p>
    </div>${field("preferences")}${field("direction")}</div>`;
}

function xWorkflowRunControls(workflow) {
  return `<input type="hidden" name="schedule_mode" value="manual"><strong class="system-config-note">Run</strong><p class="system-config-note">Manually, when you ${workflow.key === "social.x_style" ? "want to capture or refresh your X voice" : "have something to share"}.</p><p class="system-config-note">${workflow.key === "social.x_style" ? "The proposed guide waits in Decisions. Approving it makes it available to future X drafts." : "Drafts are saved in Files. Open a post, edit it, then preview and confirm before publishing."}</p>`;
}

function bindXWorkflowFields(root) {
  const context = currentProjectContext();
  root.querySelectorAll("[data-x-voice-fields]").forEach(fields => {
    const source = fields.querySelector('[name="input:sample_source"]');
    const supplied = fields.querySelector("[data-x-supplied-source]");
    const connected = fields.querySelector("[data-x-connected-source]");
    const update = () => {
      supplied.hidden = source.value !== "supplied";
      connected.hidden = !supplied.hidden;
      supplied.querySelectorAll("input, textarea, select").forEach(input => { input.disabled = supplied.hidden; });
    };
    source.addEventListener("change", update);
    update();
    const picker = fields.querySelector("[data-x-sample-picker]");
    api(`/api/projects/${encodeURIComponent(state.project.id)}/files`).then(inventory => {
      if (!isCurrentProjectContext(context) || !picker.isConnected) return;
      const value = picker.querySelector("input").value;
      const choices = [["", "Choose a Markdown file…"], ...(value ? [[value, value]] : [])];
      for (const file of inventory.files || []) {
        if (!file.path.endsWith(".md") || file.path === ".agents/skills/x-writing-style/SKILL.md" || choices.some(option => option[0] === file.path)) continue;
        choices.push([file.path, file.path]);
      }
      picker.innerHTML = tinSelectControl("input:source_path", value, choices, "Samples in project Files");
      bindTinControls(picker);
      update();
    }).catch(() => {});
  });
}

function workflowFieldPresentation(workflow, name, definition) {
  if (workflow.key !== "connections.collect") return definition;
  const current = workflow.definition?.input_schema?.properties?.[name] || {};
  const mode = state.integrations.find(item => item.key === "network.linkedin")?.configuration?.collection_permission?.mode;
  // Add missing explanations to older saved configurations without changing their
  // defaults, constraints or selected execution policy.
  return {...definition,
    ...(name === "execution" && mode ? {default:mode} : {}),
    title: definition.title || current.title,
    description: name === "execution" && workflow.collection_availability?.cloud_ready === false
      ? "Cloud collection is not available here yet. Browser collection needs Chrome open and awake."
      : definition.description || current.description,
  };
}

function systemTemplateSetupCard(workflow) {
  const schema = workflow.definition?.input_schema || {};
  const required = new Set(schema.required || []);
  const fields = isXAuthoring(workflow) ? xWorkflowFields(workflow) : workflow.key === "content.generate" ? window.TinContentDraft.fields({}, schema) : workflow.key === "style.capture" ? window.TinStyleCapture.fields({authors: Boolean(schema.properties?.author_id)}) : workflow.key === "content.plan" ? window.TinContentPlan.fields() : groupWorkflowFields(schema, ([name, definition]) => {
    definition = workflowFieldPresentation(workflow, name, definition);
    const label = definition.title || humanize(name);
    const fieldId = `template-input-${String(name).replace(/[^a-z0-9_-]/gi, "-")}`;
    return `<div class="system-setting"><label for="${fieldId}"><strong>${escapeHtml(label)}</strong></label>${workflowInputControl(`input:${name}`, definition, definition.default ?? "", label, fieldId, required.has(name))}${workflowFieldHelp(definition, fieldId)}</div>`;
  });
  const requirements = workflowRequirementState(workflow);
  const requirementRows = requirements.map(({ requirement, integration, ready }) => `<div class="system-requirement ${ready ? "is-ready" : "is-missing"}">
    <span class="system-card-dot ${ready ? "is-running" : "is-pending"}" aria-hidden="true"></span>
    <span><strong>${escapeHtml(integration?.name || humanize(requirement.provider_key))}</strong><small>${ready ? "Connected and ready" : "Connection required"}</small></span>
    ${ready ? "" : '<button type="button" data-open-integrations>Connect →</button>'}
  </div>`).join("");
  const blocked = requirements.some((item) => !item.ready);
  return `<form class="system-template-card is-open workflow-config-form ${workflow.key === "content.plan" ? "is-weekly" : "is-manual"}" data-workflow-id="${escapeHtml(workflow.id)}">
    <header class="system-template-open-header">
      <span class="system-template-identity"><strong>${escapeHtml(workflow.title)}</strong><span class="system-template-description">${escapeHtml(workflow.description)}</span><code>${escapeHtml(workflow.key)} · v${escapeHtml(workflow.version_label)}</code></span>
      <span class="system-template-actions">${workflow.saved ? '<span class="system-saved-mark"><i aria-hidden="true"></i>Saved</span>' : ""}${systemDiagramButton(workflow)}<button class="system-quiet-action" type="button" data-cancel-workflow-editor>Cancel</button></span>
    </header>
    <div class="system-template-setup-body">
      <section>
        ${isXAuthoring(workflow) ? "" : `<h3 class="system-config-kicker">What it works on</h3><label class="system-setting"><strong>Name</strong><input class="workflow-inline-input" name="workflow_name" required maxlength="120" value="${escapeHtml(workflow.title)}" /></label>`}
        ${fields || '<span class="system-config-note">No additional choices.</span>'}
        ${isXAuthoring(workflow) ? `<label class="system-setting"><strong>Name</strong><input class="workflow-inline-input" name="workflow_name" required maxlength="120" value="${escapeHtml(workflow.title)}" /></label>` : ""}
        ${requirementRows ? `<div class="system-requirements"><h3 class="system-config-kicker">Connections</h3>${requirementRows}</div>` : ""}
      </section>
      <section class="system-config-when">
        ${isXAuthoring(workflow) ? "" : '<h3 class="system-config-kicker">When</h3>'}
        ${isXAuthoring(workflow) ? xWorkflowRunControls(workflow) : `${workflowScheduleControls(workflow.id, workflow.key === "content.plan" ? {cadence: "weekly", weekdays: ["monday"], local_time: "09:00", timezone: state.project?.timezone || "UTC"} : workflowDefaultSchedule(workflow), false, workflow.definition?.schedule_modes, workflow.key === LINKEDIN_SLOTS_KEY)}<p>Saving pins v${escapeHtml(workflow.version_label)}. You can change the schedule later.</p>`}
      </section>
    </div>
    <footer class="system-config-footer">
      <span class="system-config-note">Goes to My system when you finish.</span>
      ${workflow.key === LINKEDIN_SLOTS_KEY
        // Slots post only at their times, so there is nothing to run now.
        ? `<button class="button" type="submit" data-save-workflow ${blocked ? "disabled" : ""}>Set up</button>`
        : `<button class="button-secondary" type="submit" data-save-workflow ${blocked ? "disabled" : ""}>Set up</button>
      <button class="button" type="submit" data-save-and-run ${blocked ? "disabled" : ""}>Set up and run now</button>`}
    </footer>
  </form>`;
}

function systemAddWorkflowsHtml(registry, query) {
  const selected = state.templateView === "saved"
    ? registry.filter((workflow) => workflow.saved)
    : registry;
  const visible = selected.filter((workflow) =>
    `${workflow.title} ${workflow.key} ${workflow.description}`.toLowerCase().includes(query),
  );
  const switcher = `<div class="system-template-switch" role="group" aria-label="Workflow templates">
    <button type="button" data-template-view="saved" class="${state.templateView === "saved" ? "is-active" : ""}">Saved ${registry.filter((item) => item.saved).length}</button>
    <button type="button" data-template-view="all" class="${state.templateView === "all" ? "is-active" : ""}">All ${registry.length}</button>
  </div>`;
  if (!visible.length) {
    const empty = query
      ? `<strong>No workflows match “${escapeHtml(state.workflowSearch.trim())}”.</strong><span>Try another name or workflow id.</span><button class="button-quiet" type="button" data-clear-workflow-search>Clear search</button>`
      : '<strong>No saved templates yet.</strong><span>Save useful templates here without adding them to My system.</span><button class="button-secondary" type="button" data-template-view="all">Browse all</button>';
    return `${switcher}<div class="system-template-empty">${empty}</div>`;
  }
  return `${switcher}${registrySystemGroups(visible).map((group) => `<section class="system-template-group">
    <header><strong>${escapeHtml(group.name)}</strong><code>${group.workflows.length}</code></header>
    <div>${group.workflows.map((workflow) => systemTemplateCard(workflow, query)).join("")}</div>
  </section>`).join("")}`;
}

function workflowSearchProjection(registry = registryWorkflows()) {
  const rawQuery = state.workflowSearch;
  const query = rawQuery.trim().toLowerCase();
  const activeUnsavedRuns = activeUnsavedWorkflowRuns();
  const visibleLiveRuns = activeUnsavedRuns.filter((run) => {
    const workflow = workflowForRun(run);
    return `${workflow?.title || ""} ${workflow?.key || run.workflow_name} ${shortRunId(run.id)}`
      .toLowerCase()
      .includes(query);
  });
  const visibleRegistry = registry.filter((workflow) =>
    `${workflow.title} ${workflow.key}`.toLowerCase().includes(query),
  );
  const visibleConfigured = state.projectWorkflows.filter((configured) => {
    if (!yoursOrShared(configured)) return false;
    const run = state.runs.find((item) => item.id === configured.last_run_id);
    const runStatus = run?.status || configured.last_run_status;
    const matchesSearch = `${configured.name} ${configured.workflow_key} ${configured.workflow_description}`
      .toLowerCase()
      .includes(query);
    const matchesFilter =
      state.workflowFilter === "all" ||
      (state.workflowFilter === "scheduled" && configured.schedule && configured.status === "active") ||
      (state.workflowFilter === "paused" && configured.status === "paused") ||
      (state.workflowFilter === "running" && RUNNING_STATES.has(runStatus)) ||
      (state.workflowFilter === "needs_you" && runStatus === "needs_input");
    return matchesSearch && matchesFilter;
  });
  return {
    rawQuery,
    query,
    activeUnsavedRuns,
    visibleLiveRuns,
    visibleRegistry,
    visibleConfigured,
  };
}

function reviewPolicyFor(workflow) {
  const policy = workflow?.definition?.human_review;
  return policy && policy.eligible === true ? policy : {};
}

function isCampaignRevisionReview(run) {
  return run?.workflow_name === "outreach.email_campaign" &&
    run?.status === "needs_input" &&
    run?.review_decision === "approved";
}

function pendingReviewQueue() {
  // Runs with something to approve, as Decisions lists them: a task asking a question waits
  // on an answer, and a reviewed task that changed nothing has nothing to approve.
  const waiting = state.runs.filter((run) => {
    const isTaskGate = run.workflow_name === "project.task" && run.task_phase === "review" && run.task_has_changes !== false;
    return run.status === "needs_input" && (run.review_required || isTaskGate);
  });

  const deferred = new Map(
    state.deferredReviewRunIds.map((runId, index) => [runId, index]),
  );
  return waiting.sort((left, right) => {
    const leftDeferred = deferred.has(left.id);
    const rightDeferred = deferred.has(right.id);
    if (leftDeferred !== rightDeferred) return leftDeferred ? 1 : -1;
    if (leftDeferred && rightDeferred) return deferred.get(left.id) - deferred.get(right.id);
    const leftAt = Date.parse(left.review_requested_at || 0) || 0;
    const rightAt = Date.parse(right.review_requested_at || 0) || 0;
    return leftAt - rightAt;
  });
}

function waitingLabel(value) {
  const requestedAt = new Date(value);
  if (Number.isNaN(requestedAt.getTime())) return "now";
  const seconds = Math.max(0, Math.floor((Date.now() - requestedAt.getTime()) / 1000));
  if (seconds < 60) return "now";
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h`;
  return `${Math.floor(seconds / 86400)}d`;
}

function workflowForRun(run) {
  if (!run) return null;
  return state.workflows.find((workflow) => workflow.id === run.workflow_id)
    || state.runWorkflows.get(run.workflow_id) || null;
}

async function includeDecisionRuns(runs, decisions, projectId) {
  // Recent history is capped; an older run can still need a decision.
  const known = new Set(runs.map(run => run.id));
  const missing = [...new Set(decisions.map(decision => decision.run_id))].filter(id => !known.has(id));
  const older = await Promise.all(missing.map(async id => {
    try {
      const run = await api(`/api/workflows/runs/${encodeURIComponent(id)}`);
      return run?.id === id && run.project_id === projectId ? run : null;
    } catch { return null; }
  }));
  return [...runs, ...older.filter(Boolean)];
}

async function loadRunWorkflows(runs) {
  // Discovery can hide a template without removing existing runs' identity or controls.
  const context = currentProjectContext();
  const ids = [...new Set(runs.filter(run => !workflowForRun(run)).map(run => run.workflow_id))];
  const workflows = await Promise.all(ids.map(id =>
    api(`/api/workflows/${encodeURIComponent(id)}`).catch(() => null)
  ));
  if (!isCurrentProjectContext(context)) return false;
  for (const workflow of workflows) {
    if (workflow) state.runWorkflows.set(workflow.id, workflow);
  }
  return workflows.some(Boolean);
}

function isMarkdownPath(path) {
  const lower = String(path || "").toLowerCase();
  return lower.endsWith(".md") || lower.endsWith(".markdown");
}

function isMarkdownArtifact(run) {
  return isMarkdownPath(run?.artifact_path);
}

function updateRail() {
  if (!state.project) return;
  projectName.textContent = state.project.name;
  projectSwitcher.setAttribute("aria-label", `Current project: ${state.project.name}`);
  const active = state.runs.filter((run) => RUNNING_STATES.has(run.status) && yoursOrShared(run)).length;
  // What waits for you is counted once, on the Decisions badge.
  projectSummary.textContent = [state.project.workspace_name, `${active} running`].filter(Boolean).join(" · ");
  const runningCount = state.systemSummary?.running_count ?? state.runs.filter(
    (run) => run.workflow_name !== "project.task" && RUNNING_STATES.has(run.status) && yoursOrShared(run),
  ).length;
  workflowCount.textContent = runningCount ? String(runningCount) : "";
  const waiting = decisionItems().length;
  decisionCount.textContent = waiting ? String(waiting) : "";
  // Leads and Campaigns show where a workflow that finds people is offered: LinkedIn engagers and
  // profile viewers (gated per project) or visitor journeys.
  const hasPeople = state.workflows.some((workflow) => PEOPLE_WORKFLOWS.has(workflow.key));
  document.querySelector('.nav-item[data-view="leads"]').hidden = state.view !== "leads" && !hasPeople;
  document.querySelector('.nav-item[data-view="campaigns"]').hidden = state.view !== "campaigns" && !hasPeople;
  // Analytics shows once the project has set it up; before that its card in Integrations leads.
  document.querySelector('.nav-item[data-view="analytics"]').hidden =
    state.view !== "analytics" && !state.integrations.some((item) => item.key === ANALYTICS_KEY && item.connection_id);
  // AI Visibility shows once the project has a stored week; it is read from Postgres, not set up.
  document.querySelector('.nav-item[data-view="ai-visibility"]').hidden =
    state.view !== "ai-visibility" && !state.systemSummary?.ai_visibility_weeks;
  // Agent Recs shows once agent-recs/recs.json is in the project's files.
  document.querySelector('.nav-item[data-view="agent-recs"]').hidden =
    state.view !== "agent-recs" && !state.agentRecs;
  updateAgentRail();
}

const PEOPLE_WORKFLOWS = new Set([
  "social.linkedin_engagers",
  "social.linkedin_profile_viewers",
  "social.linkedin_connections",
  "product.visitor_journeys",
]);
const AGENT_PROMPT = "Use Tin to grow my project like a pro!";

function agentCommandFor(tab) {
  const mcpUrl = MCP_URL;
  if (tab === "codex") return [
    `codex mcp add tin --url ${mcpUrl}`,
    "",
    "# A browser tab opens once to sign in. Then start Codex in",
    `# your project and say: ${AGENT_PROMPT}`,
  ].join("\n");
  if (tab === "api") return `POST ${mcpUrl}\nAuthorization: Bearer <token>`;
  return [
    `claude mcp add -t http tin ${mcpUrl}`,
    "",
    "# Run /mcp once to sign in. Then, in your project, say:",
    `# ${AGENT_PROMPT}`,
  ].join("\n");
}

function updateAgentRail() {
  if (agentRail) agentRail.hidden = state.projectAccess === "locked";
  if (!agentCommand || !agentLastUsed) return;
  agentCommand.textContent = agentCommandFor(state.agentTab);
  const usedAt = state.systemSummary?.last_mcp_used_at;
  const tool = state.systemSummary?.last_mcp_tool_name;
  agentLastUsed.textContent = usedAt && tool
    ? `last used ${timeLabel(usedAt)} · ${humanize(tool)}`
    : "not connected yet";
  agentRailStatus?.classList.toggle("is-connected", Boolean(usedAt && tool));
  agentRail?.querySelectorAll("[data-agent-tab]").forEach((button) => {
    button.setAttribute("aria-selected", String(button.dataset.agentTab === state.agentTab));
  });
}

// The locked dashboard: a browser sign-up whose project has no workflow or run yet.
// Three steps follow the coding agent as Tin sees it: the install line, the agent's
// sign-in and setup. Paper boards "LOCK-N · A" and "LOCK-N · B and C".
const LOCK_PAGE_TABS = [
  { tab: "codex", label: "Codex" },
  { tab: "claude", label: "Claude Code" },
  { tab: "api", label: "API" },
];
// The first message rides on the install line, so the agent starts fresh in the project
// folder and asks for the sign-in itself. Change the lines here and nowhere else.
const LOCK_PAGE_FIRST_ASK = "Set up Tin";
const LOCK_PAGE_COMMANDS = {
  codex: (mcpUrl) => `codex mcp add tin --url ${mcpUrl} && codex "${LOCK_PAGE_FIRST_ASK}"`,
  claude: (mcpUrl) => `claude mcp add -s user -t http tin ${mcpUrl} && claude "${LOCK_PAGE_FIRST_ASK}"`,
};
const LOCK_PAGE_AGENT_NAMES = { codex: "Codex", claude: "Claude Code", claude_code: "Claude Code" };
const LOCK_PAGE_POLL_MS = 5000;
const LOCK_PAGE_OPEN_SECONDS = 3;

function lockPageLine(tab) {
  if (tab === "api") return { prompt: "GET", command: `${new URL(MCP_URL).origin}/api/workflows?project_id={project_id}` };
  return { prompt: "$", command: LOCK_PAGE_COMMANDS[tab](MCP_URL) };
}

function currentLockTab() {
  return LOCK_PAGE_TABS.some((item) => item.tab === state.lockTab) ? state.lockTab : "codex";
}

// What the agent has done so far, from /agent-setup. The agent may set up a new project
// for the business, so the setup project is often not the one this tab has open.
function lockProgress(setup, tab = currentLockTab()) {
  const agent = setup?.agent || {};
  const run = setup?.setup || {};
  const started = Boolean(run.started_at && run.project_id);
  return {
    connected: Boolean(agent.connected_at) || started,
    connectedAt: agent.connected_at || run.started_at || null,
    agentName: LOCK_PAGE_AGENT_NAMES[agent.client] || LOCK_PAGE_AGENT_NAMES[tab] || "your agent",
    started,
    startedAt: run.started_at || null,
    stopped: started && ["failed", "stopped"].includes(run.status),
    ready: started && Boolean(run.plan_ready),
    projectId: run.project_id || null,
    projectName: run.project_name || "your project",
  };
}

function lockFingerprint(setup) {
  const progress = lockProgress(setup);
  return [progress.connected, progress.agentName, progress.started, progress.stopped, progress.ready, progress.projectId].join(":");
}

function lockStep({ state: stepState, number, title, detail = "", time = "", body = "" }) {
  const mark = stepState === "done"
    ? '<svg viewBox="0 0 12 12"><path d="M2.5 6.2L5 8.7L9.5 3.5" /></svg>'
    : stepState === "working" ? "" : String(number);
  const spoken = { done: "Done", working: "In progress", active: "Next", pending: "Later" }[stepState];
  return `
    <li class="lock-step is-${stepState}">
      <span class="lock-step-mark" aria-hidden="true">${mark}</span>
      <div class="lock-step-body">
        <div class="lock-step-title"><span><span class="lock-step-state">${spoken}: </span>${escapeHtml(title)}</span>${time ? `<time>${escapeHtml(time)}</time>` : ""}</div>
        ${detail ? `<p>${escapeHtml(detail)}</p>` : ""}
        ${body}
      </div>
    </li>`;
}

function lockInstall(tab) {
  const line = lockPageLine(tab);
  return `
    <div class="lock-page-install">
      <div class="lock-page-tabs" role="tablist" aria-label="Coding agent">
        ${LOCK_PAGE_TABS.map((item) => `<button type="button" role="tab" data-lock-tab="${item.tab}" aria-selected="${String(item.tab === tab)}">${item.label}</button>`).join("")}
      </div>
      <div class="lock-page-line">
        <span aria-hidden="true">${escapeHtml(line.prompt)}</span>
        <code id="lock-page-command" title="${escapeHtml(line.command)}">${escapeHtml(line.command)}</code>
        <button type="button" id="copy-lock-command" aria-label="Copy">
          <svg aria-hidden="true" viewBox="0 0 16 16"><rect x="5" y="5" width="9" height="9" rx="1.5" /><path d="M11 5V3.5A1.5 1.5 0 0 0 9.5 2h-6A1.5 1.5 0 0 0 2 3.5v6A1.5 1.5 0 0 0 3.5 11H5" /></svg>
        </button>
      </div>
    </div>`;
}

function renderLockPage() {
  main.innerHTML = `
    <section class="lock-page" aria-labelledby="lock-page-title">
      <div class="lock-page-column">
        <header class="lock-page-head">
          <h1 id="lock-page-title">Set up Tin from your coding agent</h1>
          <p>Your agent reads your repo, picks the workflows that fit and starts the first ones. This page follows along.</p>
        </header>
        <div class="lock-page-progress" id="lock-page-progress"></div>
      </div>
    </section>`;
  renderLockSteps();
  if (!lockProgress(state.lockSetup).ready) scheduleLockPolling({ immediate: !state.lockSetup });
}

// Codex opens the sign-in tab itself. Claude Code only prints the link, and goes on once
// the person writes back.
function lockSignIn(tab, agentName) {
  if (tab === "claude") return {
    title: "Open the link Claude Code shows and click Allow",
    detail: "Then tell Claude Code you're done and it carries on.",
  };
  return {
    title: `Click Allow in the tab ${agentName} opens`,
    detail: "That lets your agent use your Tin account. It's Tin's page; nothing to fill in.",
  };
}

function renderLockSteps() {
  const container = main.querySelector("#lock-page-progress");
  if (!container) return;
  const tab = currentLockTab();
  const progress = lockProgress(state.lockSetup, tab);
  const steps = [
    progress.connected
      ? lockStep({ state: "done", title: `Tin added to ${progress.agentName}` })
      : lockStep({ state: "active", number: 1, title: "Run this in a terminal, inside your project", body: lockInstall(tab) }),
    progress.connected
      ? lockStep({ state: "done", title: `${progress.agentName} connected`, time: clockTime(progress.connectedAt) })
      : lockStep({ state: "pending", number: 2, ...lockSignIn(tab, progress.agentName) }),
  ];
  let after = '<p class="lock-page-status" role="status">waiting for your agent · this page updates by itself</p>';
  if (progress.ready) {
    steps.push(lockStep({
      state: "done", title: `${progress.projectName}'s plan is ready`,
      detail: "Pick what runs here or in your agent. Nothing starts until you approve it.",
    }));
    after = `
      <div class="lock-page-open">
        <button type="button" data-lock-open>Open ${escapeHtml(progress.projectName)} →</button>
        <span id="lock-page-countdown" role="status">opening in ${lockOpenSecondsLeft()} s</span>
      </div>`;
  } else if (progress.stopped) {
    steps.push(lockStep({
      state: "active", number: 3, title: `Setup stopped in ${progress.projectName}`,
      detail: "Ask your agent to start it again; it can read why it stopped.",
    }));
    after = '<p class="lock-page-status" role="status">this page updates by itself</p>';
  } else if (progress.started) {
    steps.push(lockStep({
      state: "working", title: "Tin is reading your project",
      detail: "Your agent may ask a few things in the terminal meanwhile. About five minutes.",
    }));
    after = `<p class="lock-page-status" role="status">started ${escapeHtml(clockTime(progress.startedAt))} · this page opens the project when the plan is ready</p>`;
  } else {
    steps.push(lockStep({
      state: progress.connected ? "active" : "pending", number: 3, title: "Tin reads your project and drafts a plan",
      detail: "About five minutes. Your new project opens here when it's ready.",
    }));
  }
  container.innerHTML = `<ol class="lock-steps">${steps.join("")}</ol>${after}`;
  container.querySelectorAll("[data-lock-tab]").forEach((button) => {
    button.addEventListener("click", () => {
      state.lockTab = button.dataset.lockTab;
      state.agentTab = button.dataset.lockTab;
      renderLockSteps();
      updateAgentRail();
    });
  });
  container.querySelector("#copy-lock-command")?.addEventListener("click", async () => {
    const command = lockPageLine(tab).command;
    try {
      await navigator.clipboard.writeText(command);
    } catch (_error) {
      showToast("Copy did not work. Select the command and copy it from here.");
      return;
    }
    showToast(tab === "api" ? "Copied." : "Copied. Paste it in a terminal inside your project.");
    recordLockPageEvent("install_copied", tab);
  });
  container.querySelector("[data-lock-open]")?.addEventListener("click", () => openLockProject());
  if (progress.ready) startLockOpenCountdown();
}

function scheduleLockPolling({ immediate = false } = {}) {
  window.clearTimeout(state.lockPollTimer);
  state.lockPollTimer = null;
  if (document.hidden || state.projectAccess !== "locked" || !state.project) return;
  state.lockPollTimer = window.setTimeout(pollLockSetup, immediate ? 0 : LOCK_PAGE_POLL_MS);
}

function stopLockPolling() {
  window.clearTimeout(state.lockPollTimer);
  state.lockPollTimer = null;
}

async function pollLockSetup() {
  state.lockPollTimer = null;
  if (document.hidden || state.projectAccess !== "locked" || !state.project || !main.querySelector(".lock-page")) return;
  const generation = state.projectGeneration;
  let setup = null;
  try {
    setup = await api(`/api/projects/${encodeURIComponent(state.project.id)}/agent-setup`);
  } catch (_error) {
    // Keep the last known steps; the next poll tries again.
  }
  if (generation !== state.projectGeneration || state.projectAccess !== "locked") return;
  if (setup && typeof setup === "object" && !Array.isArray(setup)) {
    const before = state.lockSetup;
    state.lockSetup = setup;
    recordLockSteps(before, setup);
    if (!before || lockFingerprint(before) !== lockFingerprint(setup)) renderLockSteps();
  }
  if (!lockProgress(state.lockSetup).ready) scheduleLockPolling();
}

// A step counts once per page view, and only when this page watched it happen.
function recordLockSteps(before, after) {
  if (!before) return;
  const was = lockProgress(before);
  const now = lockProgress(after);
  const tab = currentLockTab();
  if (!was.connected && now.connected) recordLockPageEvent("agent_connected", tab);
  if (!was.started && now.started) recordLockPageEvent("setup_started", tab);
  if (!was.ready && now.ready) recordLockPageEvent("plan_ready", tab);
}

function lockOpenSecondsLeft() {
  if (!state.lockOpenAt) return LOCK_PAGE_OPEN_SECONDS;
  return Math.max(1, Math.ceil((state.lockOpenAt - Date.now()) / 1000));
}

function startLockOpenCountdown() {
  if (state.lockOpenTimer) return;
  state.lockOpenAt = Date.now() + LOCK_PAGE_OPEN_SECONDS * 1000;
  state.lockOpenTimer = window.setInterval(() => {
    const countdown = main.querySelector("#lock-page-countdown");
    if (!countdown) {
      clearLockOpenCountdown();
      return;
    }
    if (Date.now() >= state.lockOpenAt) {
      openLockProject();
      return;
    }
    countdown.textContent = `opening in ${lockOpenSecondsLeft()} s`;
  }, 250);
}

function clearLockOpenCountdown() {
  window.clearInterval(state.lockOpenTimer);
  state.lockOpenTimer = null;
  state.lockOpenAt = null;
}

// The plan's project is usually new to this tab: fetch the list before switching to it.
async function openLockProject() {
  clearLockOpenCountdown();
  stopLockPolling();
  const { projectId, projectName } = lockProgress(state.lockSetup);
  if (!projectId) return;
  try {
    let project = state.projects.find((item) => item.id === projectId);
    if (!project) {
      state.projects = await api("/api/projects");
      project = state.projects.find((item) => item.id === projectId);
    }
    if (!project) throw new Error("project not listed");
    await loadProject(project, { announce: project.id !== state.project?.id });
  } catch (_error) {
    showToast(`Could not open ${projectName}. Refresh to try again.`);
  }
}

function recordLockPageEvent(action, agent = null) {
  if (!state.project) return;
  api("/api/events/lock-page", {
    method: "POST",
    body: JSON.stringify({ action, agent, project_id: state.project.id }),
  }).catch(() => {});
}

function navigate(view) {
  if (!ALLOWED_VIEWS.has(view)) return;
  if (view !== "integrations") clearConnectRequest();
  goToRoute(view);
  main.focus({ preventScroll: true });
}

function openDocument(runId, returnView = state.view, source = "canonical") {
  window.TinWorkflowReview?.close(state.project?.id, runId);
  const safeReturn = ALLOWED_VIEWS.has(returnView) ? returnView : "workflows";
  goToRoute(`document/${encodeURIComponent(runId)}?return=${encodeURIComponent(safeReturn)}${source === "retained" ? "&source=retained" : ""}`);
}

function openTaskDocument(runId, path) {
  const query = new URLSearchParams({ return: "task", taskPath: path });
  goToRoute(`document/${encodeURIComponent(runId)}?${query.toString()}`);
}

function openTask(runId) {
  goToRoute(`task/${encodeURIComponent(runId)}`);
}

function openProjectFile(path, revision, reviewRunId = null) {
  const query = new URLSearchParams({ path, revision });
  if (reviewRunId) query.set("reviewRun", reviewRunId);
  goToRoute(`file?${query.toString()}`);
}

function availableRunOutput(run) {
  if (run?.artifact_path && run?.canonical_commit_sha) {
    return { path: run.artifact_path, revision: run.canonical_commit_sha, source: "canonical" };
  }
  if (run?.retained_output) {
    return { path: run.retained_output.artifact_path, revision: run.retained_output.revision, source: "retained" };
  }
  return null;
}

function outputReadUrl(runId, source = "canonical") {
  return `/api/workflows/runs/${encodeURIComponent(runId)}/artifact${source === "retained" ? "?source=retained" : ""}`;
}

function retainedOutputLabel(run) {
  return hasOutputConflict(run) ? "Compare" : run?.retained_output?.reason === "execution_interrupted" ? "Partial result" : "Saved result";
}

function retainedOutputMessage(run) {
  if (!run?.retained_output) return "";
  if (run.retained_output.reason === "execution_interrupted") {
    return "This workflow stopped before finishing. Its partial result is saved for reading and has not been applied to Files.";
  }
  if (run.retained_output.reason === "not_published") {
    return "This result is saved for reading and was not added to Files.";
  }
  return run.retained_output.reason === "output_conflict"
    ? "The result was saved because this file changed while the workflow ran. The current file was left alone."
    : "The result is saved. Tin has not yet confirmed whether it reached Files.";
}

// Any output that is not Markdown (diagrams, images, video, audio, PDF, data, plain text)
// opens in the project file viewer, which reads the raw bytes and picks a renderer by type.
function openRunOutputFile(run, output, returnView = state.view) {
  const query = new URLSearchParams({ path: output.path, revision: output.revision });
  if (output.source === "retained") {
    query.set("compareRun", run.id);
    query.set("source", "retained");
  } else if (run.status === "needs_input") {
    query.set("reviewRun", run.id);
  }
  if (ALLOWED_VIEWS.has(returnView)) query.set("back", returnView);
  goToRoute(`file?${query.toString()}`);
}

function openRunArtifact(runId, returnView = state.view) {
  const run = state.runs.find((item) => item.id === runId);
  if (hasOutputConflict(run)) { openOutputComparison(runId, returnView); return; }
  const output = availableRunOutput(run);
  if (output?.source === "canonical" && draftPlatform(output.path) && draftReader(output.path)) {
    openXComposer(output.path, runId);
    return;
  }
  if (!output || isMarkdownPath(output.path)) {
    openDocument(runId, returnView, output?.source || "canonical");
    return;
  }
  openRunOutputFile(run, output, returnView);
}

// Exact-post drafts open in the post reader, which X and LinkedIn share; the path names which.
function draftPlatform(path) {
  if (/^social\/x-drafts\/[^/]+\.json$/.test(path || "")) return "X";
  if (/^social\/linkedin\/drafts\/[^/]+\.json$/.test(path || "")) return "LinkedIn";
  return null;
}

// A draft link from an agent may name any JSON path; only LinkedIn's folder opens LinkedIn's.
function draftReader(path) {
  return /^social\/linkedin\//.test(path || "") ? window.TinLinkedInPosts : window.TinXPosts;
}

function openXComposer(path, runId = "manual") {
  if (!draftReader(path) || !state.project || state.projectAccess !== "ready") return;
  goToRoute(`files?${new URLSearchParams({x_draft: path, x_run: runId, x_back: currentRoute()})}`);
}

function renderXComposer() {
  const path = xDraftPathFromLocation();
  const reader = draftReader(path);
  if (!path || !reader) return;
  const query = new URLSearchParams(window.location.search);
  const runId = query.get("x_run") || "manual";
  const candidate = query.get("x_back") || "files";
  const back = DASHBOARD_ROUTE.test(candidate) && !new URLSearchParams(candidate.split("?")[1]).has("x_draft") ? candidate : "files";
  const backView = back.split("?")[0];
  const context = currentProjectContext();
  reader.open({
    host: main,
    actorId: state.signedInUserId,
    returnLabel: backView === "file" ? "files" : backView === "system" ? "my system" : backView,
    onClose: () => goToRoute(back),
    projectId: context.projectId,
    path,
    runId,
    // LinkedIn takes alt text on every image; X only where the connected app allows it.
    supportsAltText: reader === window.TinLinkedInPosts || state.integrations.find(item => item.key === "social.x")?.configuration?.supports_alt_text !== false,
    api: async (apiPath, options) => {
      if (!isCurrentProjectContext(context)) throw new Error("Project changed. Reopen the draft in the current project.");
      const result = await api(apiPath, options);
      if (!isCurrentProjectContext(context)) throw new Error("Project changed. Reopen the draft in the current project.");
      return result;
    },
    rawFetch: async (apiPath, options) => {
      if (!isCurrentProjectContext(context)) throw new Error("Project changed. Reopen the draft in the current project.");
      const result = await authorizedFetch(apiPath, options);
      if (!isCurrentProjectContext(context)) throw new Error("Project changed. Reopen the draft in the current project.");
      return result;
    },
    onPublished: async () => {
      if (!isCurrentProjectContext(context)) return;
      await pollRuns();
    },
    // LinkedIn's reader shows an image's upload as it goes, opens its sources and connects.
    upload: (apiPath, file, options) => {
      if (!isCurrentProjectContext(context)) throw new Error("Project changed. Reopen the draft in the current project.");
      return uploadWithProgress(apiPath, file, options);
    },
    openFile: (filePath, revision) => openProjectFile(filePath, revision),
    // A revision writes a new batch; the reader moves to it, keeping where "back" leads.
    openDraft: (draftPath, draftRunId) => {
      if (!isCurrentProjectContext(context)) return;
      goToRoute(`files?${new URLSearchParams({ x_draft: draftPath, x_run: draftRunId, x_back: back })}`);
    },
    connect: () => {
      rememberConnectRequest(context.projectId, ["social.linkedin"]);
      goToRoute("integrations");
    },
    // Change times opens the posting slots' settings on My system; without slots, their setup.
    openSlots: (projectWorkflowId) => {
      if (!isCurrentProjectContext(context)) return;
      const configured = state.projectWorkflows.find((item) => item.id === projectWorkflowId);
      navigate("workflows");
      if (configured) openSavedWorkflowSettings(configured);
    },
    // Its setup form sits far down the catalog, so it is opened and brought into view.
    setUpSlots: () => {
      if (!isCurrentProjectContext(context)) return;
      const slots = state.workflows.find((item) => item.key === LINKEDIN_SLOTS_KEY);
      state.workflowSection = "registry";
      state.workflowEditor = slots ? { workflowId: slots.id, projectWorkflowId: null, runId: null, field: null } : null;
      navigate("workflows");
      if (!slots) return;
      renderWorkflows();
      main.querySelector(`.workflow-config-form[data-workflow-id="${CSS.escape(slots.id)}"]`)
        ?.scrollIntoView({ block: "start" });
    },
    onQueue: async () => {
      if (!isCurrentProjectContext(context)) return;
      await refreshLinkedInSlots();
    },
  });
}

function hasOutputConflict(run) {
  return run?.retained_output?.reason === "output_conflict" && !run.canonical_commit_sha
    && ["failed", "stopped"].includes(run.status);
}

function openOutputComparison(runId, returnView = state.view) {
  const opener = document.activeElement;
  if (!state.compareReturnFocus?.includes(runId)) state.compareReturnFocus = `[data-decision-id="${runId}"]`;
  for (const attribute of ["data-output-compare", "data-activity-artifact", "data-run-detail-artifact", "data-artifact-run"]) {
    if (opener?.getAttribute(attribute) === runId) state.compareReturnFocus = `[${attribute}="${runId}"]`;
  }
  goToRoute(`compare/${encodeURIComponent(runId)}?return=${encodeURIComponent(returnView)}`);
}

let comparisonRendererPromise;
function loadComparisonRenderer() {
  if (window.TinOutputComparison) return Promise.resolve(window.TinOutputComparison);
  if (!comparisonRendererPromise) comparisonRendererPromise = new Promise((resolve, reject) => {
    const script = document.createElement("script");
    const version = new URL(document.querySelector('script[src*="/assets/app.js"]').src).search;
    script.src = `/assets/output-comparison.js${version}`;
    script.onload = () => resolve(window.TinOutputComparison);
    script.onerror = () => { comparisonRendererPromise = null; script.remove(); reject(new Error("Diff renderer unavailable")); };
    document.head.appendChild(script);
  });
  return comparisonRendererPromise;
}

function renderOutputComparison() {
  const route = state.compareRoute;
  if (!route || !state.project) return;
  const context = currentProjectContext();
  const run = state.runs.find((item) => item.id === route.runId);
  const sessionKey = `${state.signedInUserId}:${context.projectId}:${route.runId}`;
  if (!state.compareSessions.has(sessionKey)) state.compareSessions.set(sessionKey, {});
  state.comparePage = window.TinOutputComparisonPage.mount(main, {
    ...route, projectId: context.projectId, actorId: state.signedInUserId,
    workflowTitle: run?.workflow_title, path: run?.retained_output?.artifact_path,
    returnLabel: route.returnView === "workflows" ? "system" : route.returnView,
    session: state.compareSessions.get(sessionKey), api, loadRenderer: loadComparisonRenderer,
    onReturn: (view = route.returnView) => {
      if (!isCurrentProjectContext(context)) return;
      state.decisionId = route.runId;
      navigate(view);
      window.setTimeout(() => main.querySelector(state.compareReturnFocus || "[data-decision-id]")?.focus(), 0);
    },
    onRead: async (side, comparison) => {
      try {
        if (side === "saved") {
          const output = availableRunOutput(run || await api(`/api/workflows/runs/${route.runId}`));
          if (!isCurrentProjectContext(context)) return;
          if (output?.source !== "retained") throw new Error("The saved result is unavailable.");
          const query = new URLSearchParams({ path: output.path, revision: output.revision,
            compareRun: route.runId, return: route.returnView, source: "retained" });
          goToRoute(`file?${query}`);
          return;
        }
        if (!comparison) comparison = await api(`/api/workflows/runs/${route.runId}/output-comparison`);
        if (!isCurrentProjectContext(context)) return;
        const snapshot = side === "current" ? comparison.current : comparison.saved;
        const query = new URLSearchParams({ path: comparison.path, revision: snapshot.revision,
          compareRun: route.runId, return: route.returnView, source: side === "saved" ? "retained" : "canonical" });
        goToRoute(`file?${query}`);
      } catch (error) { showToast(`Could not open this version: ${error.message}`); }
    },
    onOutcome: async () => {
      if (!isCurrentProjectContext(context)) return;
      // Do not wait for the capped run list or a status transition: a resolution is separate.
      try {
        const [decisions, summary, activity, updated] = await Promise.all([
          api(`/api/projects/${context.projectId}/decisions`), api(`/api/projects/${context.projectId}/system`),
          api(`/api/projects/${context.projectId}/activity?limit=100`), api(`/api/workflows/runs/${route.runId}`),
        ]);
        if (!isCurrentProjectContext(context)) return;
        state.decisions = decisions; state.systemSummary = summary; state.activity = activity;
        upsertRun(updated); updateRail();
      } catch { schedulePolling({ immediate: true }); }
    },
    onFiles: (path) => openCurrentComparisonFile(path, context),
    onActivity: () => { if (isCurrentProjectContext(context)) navigate("activity"); },
  });
}

async function openCurrentComparisonFile(path, context = currentProjectContext()) {
  try {
    const snapshot = await api(`/api/projects/${context.projectId}/files`);
    if (!isCurrentProjectContext(context)) return;
    if (path) openProjectFile(path, snapshot.revision);
    else navigate("files");
  } catch (error) { showToast(`Could not open Files: ${error.message}`); }
}

function returnFromComparisonFile(route) {
  if (route.compareRun && route.backToDecision) { state.decisionId = route.compareRun; navigate("decisions"); }
  else if (route.backTo) navigate(route.backTo);
  else if (route.compareRun) openOutputComparison(route.compareRun, route.compareReturn);
  else navigate("files");
}

function comparisonFileReturnLabel(route, reviewRun = null) {
  if (route.backTo) return route.backTo;
  if (route.compareRun) return "comparison";
  return reviewRun ? "workflows" : "files";
}

function comparisonFileLabel(route) {
  return route.compareRun ? route.source === "retained" ? "saved result" : "current file at comparison" : "canonical";
}

function render() {
  if (state.view !== "x-draft" || state.projectAccess !== "ready") {
    window.TinXPosts?.close();
    window.TinLinkedInPosts?.close();
  }
  // Leads and Campaigns open People's panel for a lead, so it stays open on those views.
  if (!["people", "leads", "campaigns"].includes(state.view) || state.projectAccess !== "ready") window.TinPeople?.close();
  else if (state.view !== "people") window.TinPeople?.leaveList();
  if (state.view !== "leads" || state.projectAccess !== "ready") window.TinLeads?.close();
  if (state.view !== "campaigns" || state.projectAccess !== "ready") window.TinCampaigns?.close();
  if (state.view !== "work" || state.projectAccess !== "ready" || !workShown()) window.TinWork?.close();
  document.querySelector('.nav-item[data-view="work"]').hidden = !workShown();
  if (state.view !== "analytics" || state.projectAccess !== "ready") window.TinAnalytics?.close();
  if (state.view !== "ai-visibility" || state.projectAccess !== "ready") window.TinAIVisibility?.close();
  if (state.view !== "agent-recs" || state.projectAccess !== "ready") window.TinAgentRecs?.close();
  state.comparePage?.destroy();
  state.comparePage = null;
  disposeDocument();
  disposeFilesTree();
  const hasProject = state.projectAccess === "ready";
  projectSwitcher.disabled = !state.projects.length || state.projectAccess === "loading";
  document.querySelectorAll(".nav-item").forEach((item) => {
    item.disabled = !hasProject;
    const active = item.classList.toggle(
      "is-active",
      item.dataset.view === state.view ||
        (state.view === "task" && item.dataset.view === "workflows") ||
        (state.view === "document" && state.documentRoute?.returnView === item.dataset.view) ||
        (["file", "x-draft"].includes(state.view) && item.dataset.view === "files"),
    );
    // On the mobile strip a deep link can land on a tab that sits past the edge; bring it into view.
    if (active && item.parentElement.scrollWidth > item.parentElement.clientWidth) item.scrollIntoView({ block: "nearest", inline: "nearest" });
  });
  updateRail();
  if (state.diagramPanel && (state.view !== "workflows" || !hasProject)) closeWorkflowDiagram({ restoreFocus: false });
  if (state.projectAccess === "locked") {
    if (state.view === "integrations" && connectRequest().length) renderIntegrations();
    else renderLockPage();
    return;
  }
  if (!hasProject) return;
  if (state.view === "workflows" && !document.querySelector(".system-config-form")) renderWorkflows();
  if (state.view === "activity") renderActivity();
  if (state.view === "decisions") renderDecisions();
  if (state.view === "people") renderPeople();
  if (state.view === "leads") window.TinLeads.mount(main, leadsOptions());
  if (state.view === "campaigns") window.TinCampaigns.mount(main, leadsOptions());
  if (state.view === "work") {
    if (workShown()) window.TinWork.mount(main, { api, fetch: authorizedFetch, go: goToRoute, toast: showToast });
    else navigate("workflows");
  }
  if (state.view === "analytics") renderAnalytics();
  if (state.view === "ai-visibility") renderAIVisibility();
  if (state.view === "agent-recs") window.TinAgentRecs.mount(main, { api, projectId: state.project.id, go: goToRoute });
  if (state.view === "files") renderFiles();
  if (state.view === "integrations") renderIntegrations();
  if (state.view === "billing") window.TinBilling.mount(main, {
    api, projectId: state.project.id, projectName: state.project.name,
    workspaceName: state.project.workspace_name || "Workspace",
    onChange: (value) => { state.billing = value; renderProjectMenu(); },
  });
  if (state.view === "x-draft") renderXComposer();
  if (state.view === "document") renderDocument();
  if (state.view === "task") renderTask();
  if (state.view === "file") renderFile();
  if (state.view === "compare") {
    document.querySelector('[data-view="decisions"]').classList.add("is-active");
    renderOutputComparison();
  }
}

function renderPeople() {
  const requests = requestsContext();
  window.TinPeople.mount(main, {
    api,
    projectId: state.project.id,
    projectName: state.project.name,
    toast: showToast,
    openSystem: () => navigate("workflows"),
    requests: () => state.linkedInRequests,
    openLinkedInCard: requests.openLinkedInCard,
    refreshRequests: requests.refresh,
  });
}

// What Leads and Campaigns need: the API, and what People's panel uses for a lead.
function leadsOptions() {
  const requests = requestsContext();
  return {
    api,
    projectId: state.project.id,
    projectName: state.project.name,
    toast: showToast,
    go: goToRoute,
    requests: () => state.linkedInRequests,
    openLinkedInCard: requests.openLinkedInCard,
    refreshRequests: requests.refresh,
  };
}

function renderAIVisibility() {
  window.TinAIVisibility.mount(main, {
    api,
    projectId: state.project.id,
    brand: state.project.name,
  });
}

function renderAnalytics() {
  window.TinAnalytics.mount(main, {
    api,
    projectId: state.project.id,
    toast: showToast,
    openIntegrations: () => {
      state.expandedIntegration = ANALYTICS_KEY;
      navigate("integrations");
    },
    // Counting the host the script moved to, or setting up again, is the card's own request.
    countHost: async (host) => {
      await analyticsRequest("address", { host });
      return state.analyticsError ? null : state.integrations.find((item) => item.key === ANALYTICS_KEY)?.analytics;
    },
    // Where the founder pastes the line: another site builder than setup named (INST-3).
    chooseBuilder: async (builder) => {
      try {
        const updated = await api(analyticsPath("builder"), { method: "POST", body: JSON.stringify({ builder }) });
        replaceIntegration(updated);
        return updated.analytics;
      } catch (error) {
        showToast(`Could not change the site builder: ${error.message}`);
        return null;
      }
    },
  });
}

function personalProjectName() {
  const name = String(state.signedInName || "").trim().slice(0, 60);
  return name ? `${name}’s project` : "My project";
}

function clearWorkflowSearch() {
  state.workflowSearch = "";
  const search = document.querySelector("#workflow-search");
  if (search) search.value = "";
  updateWorkflowSearchResults();
  search?.focus();
}

function bindWorkflowResultControls(root) {
  if (state.project) window.TinContentDraft?.mount(root, {api, projectId: state.project.id});
  root.querySelectorAll("[data-stop-content-run]").forEach(button => button.onclick = async () => {
    button.disabled = true;
    try {
      await api(`/api/projects/${state.project.id}/content-programs/${button.dataset.programId}/runs/${button.dataset.stopContentRun}/stop`, {method: "POST"});
      schedulePolling({immediate: true}); showToast("Planning stopped. Pending revision holds can be discarded.");
    } catch (error) {button.disabled = false; showToast(error.message);}
  });
  if (state.project && window.TinContentPlan) window.TinContentPlan.mount(root, {
    api, projectId: state.project.id, toast: showToast,
    openFile: (path) => openCurrentComparisonFile(path), poll: () => schedulePolling({immediate: true}),
    openRun: (runId) => openRunArtifact(runId),
  });
  root.querySelectorAll("[data-template-view]").forEach((button) => {
    button.addEventListener("click", () => {
      state.templateView = button.dataset.templateView;
      state.workflowEditor = null;
      renderWorkflows();
    });
  });
  root.querySelectorAll("[data-save-template]").forEach((button) => {
    button.addEventListener("click", () => setTemplateSaved(button.dataset.saveTemplate, true, button));
  });
  root.querySelectorAll("[data-template-last-run]").forEach((button) => {
    button.addEventListener("click", () => openTemplateLastRun(button.dataset.templateLastRun));
  });
  root.querySelectorAll("[data-remove-saved-template]").forEach((button) => {
    button.addEventListener("click", () => setTemplateSaved(button.dataset.removeSavedTemplate, false, button));
  });
  root.querySelectorAll("[data-open-integrations]").forEach((button) => {
    button.addEventListener("click", () => navigate("integrations"));
  });
  root.querySelectorAll("[data-browse-registry]").forEach((button) => {
    button.addEventListener("click", () => {
      state.workflowSection = "registry";
      state.workflowFilter = "all";
      renderWorkflows();
    });
  });
  root.querySelectorAll("[data-clear-workflow-search]").forEach((button) => {
    button.addEventListener("click", clearWorkflowSearch);
  });
  root.querySelectorAll("[data-toggle-system-group]").forEach((button) => {
    button.addEventListener("click", () => toggleSystemGroup(button));
  });
  root.querySelectorAll("[data-start-workflow]").forEach((button) => {
    button.addEventListener("click", () => startWorkflow(button.dataset.startWorkflow, button));
  });
  const openSystemWorkflowEditor = (target) => {
    state.expandedRun = null;
    state.workflowEditor = {
      workflowId: target.dataset.configureWorkflow,
      projectWorkflowId: target.dataset.projectWorkflowId || null,
      runId: target.dataset.editorRunId || null,
      field: null,
    };
    renderWorkflows();
    if (target.hasAttribute("data-run-intent")) {
      window.requestAnimationFrame(() => {
        document.querySelector(".workflow-config-form [required]")?.focus();
      });
    }
  };
  root.querySelectorAll("[data-configure-workflow]").forEach((button) => {
    button.addEventListener("click", () => {
      openSystemWorkflowEditor(button);
    });
  });
  root.querySelectorAll("[data-open-system-workflow]").forEach((row) => {
    row.addEventListener("click", (event) => {
      if (event.target.closest("button, a, input, select, textarea")) return;
      openSystemWorkflowEditor(row);
    });
  });
  root.querySelectorAll("[data-cancel-workflow-editor]").forEach((button) => {
    button.addEventListener("click", () => {
      state.workflowEditor = null;
      renderWorkflows();
    });
  });
  root.querySelectorAll("[data-close-system-workflow]").forEach((row) => {
    row.addEventListener("click", (event) => {
      if (event.target.closest("button, a, input, select, textarea")) return;
      state.workflowEditor = null;
      renderWorkflows();
    });
  });
  root.querySelectorAll("[data-edit-workflow-field]").forEach((button) => {
    button.addEventListener("click", () => {
      if (!state.workflowEditor) return;
      state.workflowEditor.field = button.dataset.editWorkflowField;
      renderWorkflows();
    });
  });
  root.querySelectorAll("[data-cancel-workflow-field]").forEach((button) => {
    button.addEventListener("click", () => {
      if (!state.workflowEditor) return;
      state.workflowEditor.field = null;
      renderWorkflows();
    });
  });
  root.querySelectorAll(".workflow-config-form:not(.workflow-config-ledger)").forEach((form) => {
    form.addEventListener("submit", saveProjectWorkflow);
    window.TinStyleCapture.bind(form, styleCaptureServices());
    bindTinControls(form);
    bindWorkflowFieldValidation(form);
    form.querySelector("[name=schedule_mode]")?.addEventListener("change", () => syncScheduleMode(form));
    // A workflow with one schedule mode carries it in a hidden field; show its rows at once.
    if (form.querySelector("input[type=hidden][name=schedule_mode]")) syncScheduleMode(form);
  });
  root.querySelectorAll("[data-slot-pick]").forEach((button) => {
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      openXComposer(button.dataset.slotPick, "manual");
    });
  });
  root.querySelectorAll("[data-slot-remove]").forEach((button) => {
    button.addEventListener("click", async (event) => {
      event.stopPropagation();
      const context = currentProjectContext();
      button.disabled = true;
      try {
        const query = new URLSearchParams({ path: button.dataset.slotRemove, post_id: button.dataset.postId });
        await api(`/api/projects/${encodeURIComponent(context.projectId)}/linkedin/queue?${query}`, { method: "DELETE" });
        await refreshLinkedInSlots();
        if (!isCurrentProjectContext(context)) return;
        showToast("Taken out of the queue. It stays in its batch.");
        renderWorkflows();
      } catch (error) {
        button.disabled = false;
        showToast(error.message);
      }
    });
  });
  root.querySelectorAll(".system-config-form").forEach((form) => {
    // Polling may refresh the saved configuration while this editor stays open.
    // Save against the revision and schema whose values the user actually edited.
    form.tinConfiguredWorkflow = state.projectWorkflows.find(
      (item) => item.id === form.dataset.projectWorkflowId,
    );
    form.addEventListener("submit", saveSystemWorkflowSettings);
    bindTinControls(form);
    bindWorkflowFieldValidation(form);
    form.querySelector("[name=schedule_mode]")?.addEventListener("change", () => syncScheduleMode(form));
    form.querySelectorAll("[data-slack-channels]").forEach((holder) => loadSlackChannels(holder));
  });
  bindXWorkflowFields(root);
  root.querySelectorAll(".workflow-ledger-form").forEach((form) => {
    form.addEventListener("submit", saveProjectWorkflowField);
    bindTinControls(form);
    form.querySelector("[name=schedule_mode]")?.addEventListener("change", () => syncScheduleMode(form));
    bindWorkflowFieldValidation(form);
  });
  root.querySelectorAll(".workflow-config-form, .system-config-form").forEach((form) => {
    const workflow = state.workflows.find((item) => item.id === form.dataset.workflowId);
    if (workflow?.definition?.executor !== "workflow.code") return;
    const configured = state.projectWorkflows.find((item) => item.id === form.dataset.projectWorkflowId);
    const context = currentProjectContext();
    window.TinCodeSetup.bind(form, {
      workflow, configured, projectId: context.projectId, fetch: authorizedFetch,
      isCurrent: () => isCurrentProjectContext(context),
      readInputs: () => readWorkflowInputs(form, configured?.input_schema || workflow.definition.input_schema),
    });
  });
  if (state.billing?.enabled && state.billing.run_billing_enabled !== false) {
    const context = currentProjectContext();
    root.querySelectorAll(".workflow-config-form, .system-config-form").forEach((form) => {
      const workflow = state.workflows.find((item) => item.id === form.dataset.workflowId);
      if (!workflow || workflow.definition?.executor === "workflow.code") return;
      window.TinBilling.bindEstimate(form, {
        projectId: context.projectId, fetch: authorizedFetch,
        isCurrent: () => isCurrentProjectContext(context),
        request() {
          // Saved cards preview their pinned saved configuration, matching Manual
          // run. Saving changed inputs updates the preview on the next render.
          if (form.dataset.projectWorkflowId) return {project_workflow_id: form.dataset.projectWorkflowId};
          return {workflow_id: workflow.id, inputs: readWorkflowInputs(form, workflow.definition?.input_schema || {})};
        },
      });
    });
  }
  root.querySelectorAll("[data-run-project-workflow]").forEach((button) => {
    button.addEventListener("click", () => runProjectWorkflow(button.dataset.runProjectWorkflow, button));
  });
  root.querySelectorAll("[data-retry-project-workflow]").forEach((button) => {
    button.addEventListener("click", () => retryProjectWorkflow(button.dataset.retryProjectWorkflow, button));
  });
  root.querySelectorAll("[data-toggle-project-workflow]").forEach((button) => {
    button.addEventListener("click", () => toggleProjectWorkflow(button.dataset.toggleProjectWorkflow, button.dataset.action, button));
  });
  root.querySelectorAll("[data-skip-project-workflow]").forEach((button) => {
    button.addEventListener("click", () => skipProjectWorkflow(button.dataset.skipProjectWorkflow, button));
  });
  root.querySelectorAll("[data-show-workflow-diagram]").forEach((button) => {
    button.addEventListener("click", (event) => {
      // The row opens its settings on click; the diagram is a separate thing.
      event.stopPropagation();
      toggleWorkflowDiagram(button);
    });
  });
  root.querySelectorAll("[data-remove-project-workflow]").forEach((button) => {
    button.addEventListener("click", () => removeProjectWorkflow(button.dataset.removeProjectWorkflow, button));
  });
  root.querySelectorAll("[data-artifact-run]").forEach((button) => {
    button.addEventListener("click", () => {
      openRunArtifact(button.dataset.artifactRun, "workflows");
    });
  });
}

function updateWorkflowSearchResults() {
  const search = document.querySelector("#workflow-search");
  const workflowResults = document.querySelector("#workflow-results");
  if (!search || !workflowResults) return;

  const registry = registryWorkflows();
  const projection = workflowSearchProjection(registry);
  const searchField = search.closest(".search-field");
  searchField?.classList.toggle(
    "is-active",
    state.workflowSection === "registry" && Boolean(projection.query),
  );
  const headerClear = searchField?.querySelector("[data-clear-workflow-search]");
  if (headerClear) headerClear.hidden = !projection.query;

  if (state.workflowSection === "yours") {
    workflowResults.innerHTML = systemMySystemHtml();
    bindWorkflowResultControls(workflowResults);
    bindWorkflowRunControls(workflowResults);
    return;
  }
  if (state.workflowSection === "registry") {
    workflowResults.innerHTML = systemAddWorkflowsHtml(registry, projection.query);
    bindWorkflowResultControls(workflowResults);
    return;
  }
  updateWorkflowRunRegions();
  workflowResults.innerHTML = systemActivityHtml();
  bindWorkflowResultControls(workflowResults);
  bindActivityControls(workflowResults, "workflows");
}

function renderWorkflows({ preserveEditor = false } = {}) {
  // Background status updates must not recreate inputs or restart their setup checks.
  const editor = preserveEditor ? main.querySelector(".system-config-form, .workflow-config-form") : null;
  const focused = editor?.contains(document.activeElement) ? document.activeElement : null;
  const selection = focused && typeof focused.selectionStart === "number"
    ? [focused.selectionStart, focused.selectionEnd] : null;
  if (editor?.dataset.projectWorkflowId && state.workflowEditor) {
    const active = state.runs.filter((run) => run.project_workflow_id === editor.dataset.projectWorkflowId && RUNNING_STATES.has(run.status));
    if (!active.some((run) => run.id === state.workflowEditor.runId)) {
      state.workflowEditor.runId = active[0]?.id || null;
    }
  }
  const registry = registryWorkflows();
  const projection = workflowSearchProjection(registry);
  const query = projection.query;
  const runningCount = state.systemSummary?.running_count ?? state.runs.filter(
    (run) => run.workflow_name !== "project.task" && RUNNING_STATES.has(run.status) && yoursOrShared(run),
  ).length;
  const sectionContent = state.workflowSection === "yours"
    ? `<div id="workflow-results" class="system-workflow-list">${systemMySystemHtml()}</div>`
    : state.workflowSection === "registry"
      ? `<div id="workflow-results" class="system-template-list">${systemAddWorkflowsHtml(registry, query)}</div>`
      : `<div id="workflow-results" class="system-activity">${systemActivityHtml()}</div>`;
  main.innerHTML = `<section class="product-view workspace-view system-view">
    <header class="workspace-header system-header">
      <h1>System</h1>
      <span class="header-spacer"></span>
      <div class="search-field is-registry ${query ? "is-active" : ""}" ${state.workflowSection === "activity" ? "hidden" : ""}>
        <svg aria-hidden="true" viewBox="0 0 13 13"><circle cx="5.5" cy="5.5" r="4" /><path d="M8.5 8.5L12 12" /></svg>
        <input id="workflow-search" type="search" aria-label="Search workflows" placeholder="Search…" value="${escapeHtml(state.workflowSearch)}" />
        <button class="search-clear" type="button" data-clear-workflow-search aria-label="Clear workflow search" ${query ? "" : "hidden"}>✕</button>
      </div>
    </header>
    <div class="workflow-sections system-sections" aria-label="System sections">
      <button class="workflow-section ${state.workflowSection === "yours" ? "is-active" : ""}" type="button" data-workflow-section="yours">My system ${runningCount ? `<i aria-hidden="true"></i><span>${runningCount}</span>` : ""}</button>
      <button class="workflow-section ${state.workflowSection === "registry" ? "is-active" : ""}" type="button" data-workflow-section="registry">Workflows</button>
      <button class="workflow-section ${state.workflowSection === "activity" ? "is-active" : ""}" type="button" data-workflow-section="activity">Activity</button>
      ${state.workflowSection === "activity" ? `<span class="system-pace">${escapeHtml(systemActivityPace())}</span>` : state.workflowSection === "yours" ? systemWeekNavHtml() : ""}
    </div>
    ${sectionContent}
  </section>`;
  document.querySelectorAll("[data-workflow-section]").forEach((button) => {
    button.addEventListener("click", () => {
      state.workflowSection = button.dataset.workflowSection;
      state.workflowFilter = "all";
      state.workflowEditor = null;
      state.expandedRun = null;
      renderWorkflows();
    });
  });
  document.querySelector("#workflow-search")?.addEventListener("input", (event) => {
    state.workflowSearch = event.target.value;
    updateWorkflowSearchResults();
  });
  const replacement = editor && [...main.querySelectorAll(".system-config-form, .workflow-config-form")].find((form) =>
    form.dataset.workflowId === editor.dataset.workflowId &&
    form.dataset.projectWorkflowId === editor.dataset.projectWorkflowId);
  const statusSelector = ".system-card-row, .system-running-detail, .system-run-detail, .system-progress";
  const freshStatus = replacement?.matches(".system-workflow-card")
    ? [...replacement.children].filter((node) => node.matches(statusSelector)) : [];
  const placeholder = replacement ? document.createElement("div") : null;
  if (placeholder) {
    // Bind new status controls without rebinding the preserved form or its inputs.
    placeholder.append(...freshStatus);
    replacement.replaceWith(placeholder);
  }
  bindWorkflowResultControls(document);
  bindWorkflowRunControls(main);
  if (state.diagramPanel) renderDiagramPanel();
  if (state.workflowSection === "activity") bindActivityControls(main, "workflows");
  if (placeholder) {
    if (freshStatus.length) {
      [...editor.children].filter((node) => node.matches(statusSelector)).forEach((node) => node.remove());
      editor.prepend(...freshStatus.filter((node) => !node.matches(".system-progress")));
      editor.append(...freshStatus.filter((node) => node.matches(".system-progress")));
      editor.classList.toggle("is-running", replacement.classList.contains("is-running"));
    }
    placeholder.replaceWith(editor);
    focused?.focus({ preventScroll: true });
    if (selection) focused.setSelectionRange(...selection);
  }
}

function systemActivityPace() {
  const count = state.systemSummary?.activity_count_30_days ?? state.activity.length;
  return `live · ${count} ${count === 1 ? "event" : "events"} · 30 days kept`;
}

function systemActivityHtml() {
  const groups = groupActivityByDay(state.activity);
  if (!groups.length) {
    return '<div class="system-activity-empty"><strong>Nothing has happened yet.</strong><span>Runs, reviews, changes, and connections will appear here.</span></div>';
  }
  return `<div class="activity-ledger">${groups.map(activityGroup).join("")}</div>
    <p class="activity-boundary">${state.activityLoading ? "loading earlier activity…" : state.activityHasMore ? "scroll for earlier activity" : "30-day activity boundary"}</p>`;
}

// The System page shows times in the viewer's own time zone, as its calendar does. A
// project's stored zone defaults to UTC, which put 10:00 schedules at 17:00.
function viewerTimeZone() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

function systemDateTime(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "later";
  const timeZone = viewerTimeZone();
  try {
    const weekday = date.toLocaleDateString(undefined, { weekday: "short", timeZone }).toLowerCase();
    const time = date.toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
      timeZone,
    });
    return `${weekday} ${time}`;
  } catch {
    return `${date.toLocaleDateString(undefined, { weekday: "short" }).toLowerCase()} ${ledgerTime(date)}`;
  }
}

function systemShortDate(value) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  try {
    return date.toLocaleDateString(undefined, {
      month: "short",
      day: "numeric",
      timeZone: viewerTimeZone(),
    }).toLowerCase();
  } catch {
    return date.toLocaleDateString(undefined, { month: "short", day: "numeric" }).toLowerCase();
  }
}

function syncScheduleMode(form) {
  const mode = form.elements.schedule_mode.value;
  form.classList.toggle("is-weekly", mode === "weekly");
  form.classList.toggle("is-monthly", mode === "monthly");
  form.classList.toggle("is-manual", mode === "manual");
}

const MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

function ordinalDay(day) {
  const value = Number(day) || 1;
  const suffix = value % 100 >= 10 && value % 100 <= 20 ? "th" : ({1: "st", 2: "nd", 3: "rd"}[value % 10] || "th");
  return `${value}${suffix}`;
}

// "the 1st of every month" or "the 15th of Jan, Apr, Jul, Oct"; `short` abbreviates months.
function monthlyWords(schedule, short = false) {
  const months = (schedule.months || []).map((month) => MONTH_NAMES[month - 1]).filter(Boolean);
  if (!months.length) return `the ${ordinalDay(schedule.day_of_month)} of every month`;
  return `the ${ordinalDay(schedule.day_of_month)} of ${months.map((name) => (short ? name.slice(0, 3) : name)).join(", ")}`;
}

function systemScheduleLabel(configured) {
  const schedule = configured?.schedule;
  if (!schedule) return "manual";
  if (schedule.cadence === "daily") return `day · ${schedule.local_time}`;
  if (schedule.cadence === "monthly") return `${monthlyWords(schedule, true)} · ${schedule.local_time}`;
  const days = (schedule.weekdays || []).map((day) => day.slice(0, 3));
  // Several days fit the column without the separator: "mon wed fri 09:00".
  return days.length > 1 ? `${days.join(" ")} ${schedule.local_time}` : `${days[0] || ""} · ${schedule.local_time}`;
}

function systemNextLabel(configured) {
  if (configured.content_revision) return configured.content_revision.preview_revision ? "review revision" : "revision held";
  if (configured.schedule?.end_at && new Date(configured.schedule.end_at) <= new Date()) return "program ended";
  if (configured.status === "paused") return "paused";
  if (!configured.schedule) return "—";
  return configured.next_run_at ? systemDateTime(configured.next_run_at) : "scheduling";
}

function systemLastLabel(configured) {
  if (!configured) return "No earlier run";
  // Posting slots show the post they post next, where other workflows show their last run.
  if (configured.workflow_key === LINKEDIN_SLOTS_KEY) {
    const queue = state.linkedInSlots?.queue || [];
    return queue.length ? `Next: ${queue[0].title}${queue.length > 1 ? ` (${queue.length} queued)` : ""}` : "Nothing queued, so slots pass";
  }
  const date = configured.last_finished_at ? systemShortDate(configured.last_finished_at) : "";
  if (configured.last_run_status === "failed") {
    const duration = systemRunDuration(configured.last_started_at, configured.last_finished_at);
    return `Failed${duration ? ` after ${duration}` : ""}${date ? `, ${date}` : ""}`;
  }
  const summary = configured.workflow_key === "content.plan"
    ? window.TinContentPlan.resultLabel(configured.last_result_summary)
    : configured.last_result_summary;
  if (summary) return `${summary}${date ? `, ${date}` : ""}`;
  const path = configured.last_artifact_path;
  if (path) return `${configured.last_artifact_title || path.split("/").at(-1)}${date ? `, ${date}` : ""}`;
  return "No earlier run";
}

function systemRunDuration(startedAt, finishedAt) {
  const started = Date.parse(startedAt || "");
  const finished = Date.parse(finishedAt || "");
  if (!Number.isFinite(started) || !Number.isFinite(finished) || finished < started) return "";
  const seconds = Math.round((finished - started) / 1000);
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  const remaining = seconds % 60;
  if (minutes < 60) return `${minutes}m ${String(remaining).padStart(2, "0")}s`;
  const hours = Math.floor(minutes / 60);
  return `${hours}h ${String(minutes % 60).padStart(2, "0")}m`;
}

function systemRunProgressLabel(run) {
  if (run.status === "pending") return "preparing";
  if (run.status === "needs_input") return "needs you";
  if (run.status === "succeeded") return "done";
  if (run.status === "failed") return "failed";
  if (run.status === "paused") return "paused";
  if (run.status === "stopped") return "stopped";
  const phase = {
    waiting: "waiting",
    sending: "sending",
    finishing: "finishing",
    review: "preparing",
  }[run.progress_step] || "running";
  if (Number.isInteger(run.progress_current) && Number.isInteger(run.progress_total)) {
    return `${phase} · ${run.progress_current} of ${run.progress_total}`;
  }
  if (Number.isInteger(run.progress_percent)) return `${phase} · ${run.progress_percent}%`;
  return phase;
}

function systemStartedBy(run) {
  if (run.trigger_source === "schedule") return "scheduled";
  if (run.trigger_source === "chat") return "from chat";
  if (run.trigger_client === "claude_code") return "from Claude Code";
  if (run.trigger_client === "codex") return "from Codex";
  if (["mcp", "api"].includes(run.trigger_source)) return "from the API";
  return "manual";
}

function systemRunningSentence(run, title) {
  const clause = run.progress_summary || `Working on ${title}.`;
  const startedAt = new Date(run.started_at || run.created_at);
  let started = ledgerTime(startedAt);
  try {
    started = startedAt.toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
      timeZone: viewerTimeZone(),
    });
  } catch {
    // The Postgres projection is authoritative; local time is a safe display fallback.
  }
  const source = systemStartedBy(run);
  const startPhrase = source === "manual" ? `Started ${started}`
    : source === "scheduled" ? `Started ${started} on schedule`
      : `Started ${source} at ${started}`;
  return `${clause.replace(/[.\s]+$/, "")}. ${startPhrase}.`;
}

// A running card's Open sits in the row's actions, where Skip once and Pause sit on others
// (Paper OPEN-A1); the line below the row is the sentence alone.
function systemOpenRunAction(run) {
  const expanded = state.expandedRun?.runId === run.id && state.expandedRun?.eventId === null;
  return `<span class="system-card-actions"><button class="system-action is-strong" type="button" data-observe-run="${escapeHtml(run.id)}">${expanded ? "Close" : "Open"}</button></span>`;
}

function systemRunningDetail(run, title) {
  return `<div class="system-running-detail"><span>${escapeHtml(systemRunningSentence(run, title))}</span></div>`;
}

function systemProgressBar(run) {
  const reportedPercent = Number.isInteger(run.progress_percent)
    ? run.progress_percent
    : Number.isInteger(run.progress_current) && Number.isInteger(run.progress_total)
      ? Math.round((run.progress_current / run.progress_total) * 100)
      : null;
  const determinate = reportedPercent !== null;
  const percent = determinate ? Math.max(0, Math.min(100, reportedPercent)) : null;
  return `<div class="system-progress ${determinate ? "is-determinate" : "is-indeterminate"}" aria-label="${determinate ? `${percent}% complete` : "In progress"}">
    <span ${determinate ? `style="width:${percent}%"` : ""}></span>
  </div>`;
}

function systemRunDetailTime(value, timeZone = null) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  try {
    const day = date.toLocaleDateString(undefined, {
      month: "short",
      day: "numeric",
      timeZone: timeZone || viewerTimeZone(),
    }).toLowerCase();
    const time = date.toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
      timeZone: timeZone || viewerTimeZone(),
    });
    return `${day} ${time}`;
  } catch {
    return `${date.toLocaleDateString(undefined, { month: "short", day: "numeric" }).toLowerCase()} ${ledgerTime(date)}`;
  }
}

function campaignDeliveryState(delivery, campaign) {
  if (delivery.status === "sent") return `sent ${systemRunDetailTime(delivery.sent_at, campaign.send_timezone)}`;
  if (delivery.status === "started") return "sending";
  if (delivery.status === "skipped") return delivery.replied_at ? "skipped after reply" : "skipped";
  if (delivery.status === "unknown") return "needs checking";
  if (delivery.status === "failed") return "failed";
  if (delivery.scheduled_for) return `scheduled ${systemRunDetailTime(delivery.scheduled_for, campaign.send_timezone)}`;
  return "waiting";
}

function emailCampaignRunDetail(run, detail) {
  if (!detail || detail.loading) {
    return '<p class="system-run-loading">Loading campaign…</p>';
  }
  if (detail.error) {
    return `<p class="system-run-loading">Campaign details could not load. <button type="button" data-retry-run-detail="${escapeHtml(run.id)}">Retry</button></p>`;
  }
  const campaign = detail.campaign;
  const deliveries = detail.deliveries || [];
  if (!campaign) return '<p class="system-run-loading">Preparing campaign…</p>';
  const total = deliveries.length;
  const delivered = Number(campaign.delivered_count || 0);
  const unresolved = deliveries.filter((item) => ["pending", "started"].includes(item.status)).length;
  const problems = Number(campaign.unknown_delivery_count || 0) + Number(campaign.failed_delivery_count || 0);
  const next = campaign.next_delivery_at
    ? systemRunDetailTime(campaign.next_delivery_at, campaign.send_timezone)
    : unresolved ? "waiting" : "—";
  const start = String(campaign.send_window_start || "").slice(0, 5);
  const end = String(campaign.send_window_end || "").slice(0, 5);
  const deliveryRows = deliveries.map((delivery) => {
    const person = delivery.recipient_name || delivery.recipient_address;
    const address = delivery.recipient_name ? `<code>${escapeHtml(delivery.recipient_address)}</code>` : "";
    const touch = delivery.step === "follow_up" ? "Follow-up" : "Initial email";
    return `<div class="campaign-delivery-row is-${escapeHtml(delivery.status)}">
      <span><strong>${escapeHtml(person)}</strong>${address}</span>
      <span>${escapeHtml(touch)}</span>
      <code>${escapeHtml(campaignDeliveryState(delivery, campaign))}</code>
    </div>`;
  }).join("");
  return `<section class="campaign-run-detail">
    <div class="system-run-facts campaign-run-facts">
      <span><code>recipients</code><strong>${escapeHtml(campaign.recipient_count)} approved</strong></span>
      <span><code>delivery</code><strong>${escapeHtml(delivered)} sent of ${escapeHtml(total)} planned</strong></span>
      <span><code>next</code><strong>${escapeHtml(next)}</strong></span>
      <span><code>replies</code><strong>${escapeHtml(campaign.replied_count || 0)}</strong></span>
    </div>
    <p class="campaign-pace">${escapeHtml(`${start}–${end} ${campaign.send_timezone} · ${campaign.send_interval_seconds}s apart · up to ${campaign.daily_send_cap} a day${problems ? ` · ${problems} need checking` : ""}`)}</p>
    <div class="campaign-deliveries">
      <header><strong>Deliveries</strong><code>${escapeHtml(unresolved)} remaining</code></header>
      <div>${deliveryRows || '<p class="system-run-loading">No deliveries yet.</p>'}</div>
    </div>
    <footer class="system-run-detail-footer">
      <button type="button" data-campaign-plan="${escapeHtml(run.id)}">Review campaign →</button>
    </footer>
  </section>`;
}

// A failure the founder can fix links to where it is fixed (failures.py error_action).
const RUN_FAILURE_FIX_VIEWS = { integrations: ["integrations", "Open Integrations"], billing: ["billing", "Open Billing"] };

function runFailureFixLink(run) {
  if (run.error_kind !== "needs_you") return "";
  const fix = RUN_FAILURE_FIX_VIEWS[run.error_action];
  return fix && ALLOWED_VIEWS.has(fix[0])
    ? ` <a href="/${fix[0]}" data-run-failure-fix="${fix[0]}">${fix[1]} →</a>`
    : "";
}

function systemRunDetailHtml(run, includeClose = true) {
  const workflow = workflowForRun(run);
  const available = availableRunOutput(run);
  const output = available
    ? `<button type="button" data-run-detail-artifact="${escapeHtml(run.id)}">${available.source === "retained" ? retainedOutputLabel(run) : escapeHtml((available.source === "canonical" && run.artifact_title) || String(available.path).split("/").at(-1) || "Open result")} →</button>`
    : run.review_source_run_id
      ? `<button type="button" data-run-detail-artifact="${escapeHtml(run.id)}">${run.status === "failed" ? "Retry revision" : "Previous copy"} →</button>`
      : "—";
  const detail = state.runDetails.get(run.id);
  const selectedSources = Object.entries(run.selected_sources || {}).map(([slot, source]) => `<span>
    <code>${escapeHtml(humanize(slot))} · approved copy</code>
    ${source.present
      ? `<strong>${escapeHtml(source.title || source.workflow_key || "Reviewed result")}</strong><a href="${escapeHtml(source.read_url)}">Read reviewed copy →</a>`
      : "<strong>No source selected</strong>"}
  </span>`).join("");
  return `<div class="system-run-detail">
    <div class="system-run-facts">
      <span><code>started</code><strong>${escapeHtml(systemRunDetailTime(run.started_at || run.created_at))}</strong></span>
      <span><code>from</code><strong>${escapeHtml(humanize(systemStartedBy(run)))}</strong></span>
      <span><code>status</code><strong>${escapeHtml(systemRunProgressLabel(run))}</strong></span>
      <span><code>result</code><strong>${output}</strong></span>
    </div>
    ${selectedSources ? `<div class="system-run-facts is-sources">${selectedSources}</div>` : ""}
    ${run.error_message ? `<p class="system-run-error">${escapeHtml(run.error_message)}${runFailureFixLink(run)}</p>` : ""}
    ${run.status === "failed" && run.progress_summary ? `<p class="system-run-error">Last update before it stopped: ${escapeHtml(run.progress_summary)}</p>` : ""}
    ${run.retained_output && (!run.error_message || run.retained_output.reason === "execution_interrupted") ? `<p class="system-run-error">${escapeHtml(retainedOutputMessage(run))}</p>` : ""}
    ${run.workflow_name === "outreach.email_campaign" ? emailCampaignRunDetail(run, detail) : ""}
    ${includeClose ? `<button class="system-run-close" type="button" data-observe-run="${escapeHtml(run.id)}" aria-label="Close ${escapeHtml(workflow?.title || "run")} details">Close</button>` : ""}
  </div>`;
}

function systemCardIndicator(kind) {
  if (kind === "running") return '<span class="system-card-dot is-running" aria-hidden="true"></span>';
  if (kind === "pending") return '<span class="system-card-dot is-pending" aria-hidden="true"></span>';
  if (kind === "failed") return '<span class="system-card-failed" aria-hidden="true">×</span>';
  if (kind === "open") return '<svg aria-hidden="true" viewBox="0 0 10 10"><path d="M2 6.5 5 3.5 8 6.5" /></svg>';
  return '<svg aria-hidden="true" viewBox="0 0 10 10"><path d="M2 3.5 5 6.5 8 3.5" /></svg>';
}

// What the founder calls a run: their saved workflow's name, else the catalog title.
function runName(run, configured = null) {
  return configured?.name || workflowForRun(run)?.title || formatWorkflowKey(run.workflow_name);
}

function systemRunCard(run, configured = null) {
  const workflow = workflowForRun(run);
  const title = runName(run, configured);
  const key = configured?.workflow_key || workflow?.key || run.workflow_name;
  const schedule = configured ? systemScheduleLabel(configured) : "manual";
  const last = systemLastLabel(configured);
  if (
    configured
    && state.workflowEditor?.projectWorkflowId === configured.id
    && state.workflowEditor?.runId === run.id
  ) {
    return systemProjectWorkflowEditor(workflow, configured, run);
  }
  const configureAttributes = configured
    ? `data-configure-workflow="${escapeHtml(configured.workflow_id)}" data-project-workflow-id="${escapeHtml(configured.id)}" data-editor-run-id="${escapeHtml(run.id)}"`
    : "";
  const expanded = state.expandedRun?.runId === run.id && state.expandedRun?.eventId === null;
  const diagramShown = workflow ? diagramPanelShows(workflow.id, configured?.id) : false;
  return `<article class="system-workflow-card is-running ${expanded ? "is-open" : ""} ${diagramShown ? "is-diagram-open" : ""}">
    <div class="system-card-row ${configured ? "is-configurable" : ""}" ${configured ? `data-open-system-workflow ${configureAttributes}` : ""}>
      ${configured
        ? `<button class="system-card-mark is-toggle" type="button" ${configureAttributes} aria-label="Open ${escapeHtml(title)} settings">${systemCardIndicator(run.status)}</button>
           <button class="system-card-identity is-toggle" type="button" ${configureAttributes}><strong>${escapeHtml(title)}</strong><code>${escapeHtml(key)}</code></button>`
        : `<span class="system-card-mark">${systemCardIndicator(run.status)}</span>
           <span class="system-card-identity"><strong>${escapeHtml(title)}</strong><code>${escapeHtml(key)}</code></span>`}
      ${systemDiagramSlot(workflow || (configured && workflowForProjectWorkflow(configured)), configured)}
      <code class="system-card-every">${escapeHtml(schedule)}</code>
      <code class="system-card-state">${escapeHtml(systemRunProgressLabel(run))}</code>
      <span class="system-card-last">${escapeHtml(last)}</span>
      ${systemOpenRunAction(run)}
    </div>
    ${systemRunningDetail(run, title)}
    ${expanded ? systemRunDetailHtml(run, false) : ""}
    ${systemProgressBar(run)}
  </article>`;
}

function systemConfiguredCard(configured) {
  const workflow = workflowForProjectWorkflow(configured);
  if (state.workflowEditor?.projectWorkflowId === configured.id) {
    return systemProjectWorkflowEditor(workflow, configured);
  }
  const failed = configured.last_run_status === "failed";
  const scheduled = Boolean(configured.schedule);
  const slots = configured.workflow_key === LINKEDIN_SLOTS_KEY;
  const actions = slots ? systemSlotsActions(configured) : failed
    ? `<button class="system-action is-retry" type="button" data-retry-project-workflow="${escapeHtml(configured.id)}">Retry</button>
       <button class="system-action is-strong" type="button" data-run-project-workflow="${escapeHtml(configured.id)}">Manual run</button>`
    : scheduled && configured.status === "paused"
      ? `<button class="system-action is-strong" type="button" data-toggle-project-workflow="${escapeHtml(configured.id)}" data-action="resume">Resume</button>
         <button class="system-action" type="button" data-run-project-workflow="${escapeHtml(configured.id)}">Manual run</button>`
      : scheduled
        ? `<button class="system-action is-strong" type="button" data-skip-project-workflow="${escapeHtml(configured.id)}">Skip once</button>
           <button class="system-action" type="button" data-toggle-project-workflow="${escapeHtml(configured.id)}" data-action="pause">Pause</button>`
        : `<button class="system-action is-strong" type="button" data-run-project-workflow="${escapeHtml(configured.id)}">Manual run</button>`;
  const diagramShown = diagramPanelShows(configured.workflow_id, configured.id);
  return `<article class="system-workflow-card ${failed ? "is-failed" : ""} ${diagramShown ? "is-diagram-open" : ""}">
    <div class="system-card-row is-configurable" data-open-system-workflow data-configure-workflow="${escapeHtml(configured.workflow_id)}" data-project-workflow-id="${escapeHtml(configured.id)}">
      <button class="system-card-mark is-toggle" type="button" data-configure-workflow="${escapeHtml(configured.workflow_id)}" data-project-workflow-id="${escapeHtml(configured.id)}" aria-label="Open ${escapeHtml(configured.name)} settings">${systemCardIndicator(failed ? "failed" : "idle")}</button>
      <button class="system-card-identity is-toggle" type="button" data-configure-workflow="${escapeHtml(configured.workflow_id)}" data-project-workflow-id="${escapeHtml(configured.id)}"><strong>${escapeHtml(configured.name)}</strong><code>${escapeHtml(configured.workflow_key)}</code></button>
      ${systemDiagramSlot(workflow, configured)}
      <code class="system-card-every">${escapeHtml(systemScheduleLabel(configured))}</code>
      <code class="system-card-state">${escapeHtml(systemNextLabel(configured))}</code>
      <span class="system-card-last">${escapeHtml(systemLastLabel(configured))}</span>
      <span class="system-card-actions">${actions}</span>
    </div>
  </article>`;
}

// Posting slots never run by hand (to post now, publish the post): with nothing queued the
// row offers to queue posts instead of skipping a slot that passes anyway.
function systemSlotsActions(configured) {
  const id = escapeHtml(configured.id);
  if (configured.status === "paused") return `<button class="system-action is-strong" type="button" data-toggle-project-workflow="${id}" data-action="resume">Resume</button>`;
  const batch = state.linkedInSlots?.batch;
  const first = state.linkedInSlots?.queue?.length
    ? `<button class="system-action is-strong" type="button" data-skip-project-workflow="${id}">Skip once</button>`
    : batch ? `<button class="system-action is-strong" type="button" data-slot-pick="${escapeHtml(batch)}">Queue posts</button>` : "";
  return `${first}<button class="system-action" type="button" data-toggle-project-workflow="${id}" data-action="pause">Pause</button>`;
}

// The settings' queue: each post in order, when it goes out, and a way to open or remove it.
function systemSlotsQueue() {
  const queue = state.linkedInSlots?.queue || [];
  const batch = state.linkedInSlots?.batch;
  if (!queue.length) {
    return `<div class="system-setting"><strong>Queue</strong><span class="system-config-note">Nothing is queued, so each slot passes. Open a batch of LinkedIn posts and queue the ones you approved; each slot posts the next one.</span>${batch ? `<span class="system-slot-links"><button class="system-action is-strong" type="button" data-slot-pick="${escapeHtml(batch)}">Queue posts</button></span>` : ""}</div>`;
  }
  const rows = queue.map((item) => `<li><span class="system-config-note">${escapeHtml(item.at ? systemDateTime(item.at) : "Later")} · ${escapeHtml(item.title)}</span>
    <span class="system-slot-links"><button class="system-action" type="button" data-slot-pick="${escapeHtml(item.path)}">Open</button><button class="system-action" type="button" data-slot-remove="${escapeHtml(item.path)}" data-post-id="${escapeHtml(item.post_id)}">Remove</button></span></li>`).join("");
  return `<div class="system-setting"><strong>Queue</strong><ol class="system-slot-queue">${rows}</ol></div>`;
}

function systemWorkflowMatches(configured, activeRuns, query) {
  if (!query) return true;
  const workflowText = `${configured.name} ${configured.workflow_key} ${configured.workflow_description}`.toLowerCase();
  if (workflowText.includes(query)) return true;
  return activeRuns.some((run) => run.project_workflow_id === configured.id && systemRunMatches(run, query));
}

function systemRunMatches(run, query) {
  if (!query) return true;
  const workflow = workflowForRun(run);
  return `${workflow?.title || ""} ${workflow?.key || run.workflow_name} ${shortRunId(run.id)} ${run.progress_summary || ""}`
    .toLowerCase()
    .includes(query);
}

// A group of one stays a card, and a search lists its matches as before. An editor opened inside
// a folded group (from the calendar, say) opens the group with it.
function systemFoldedGroup(key, title, items, query) {
  const cards = items.map(systemConfiguredCard);
  if (items.length < 2 || query) return systemWorkflowGroup(title, cards);
  const editing = items.some((item) => state.workflowEditor?.projectWorkflowId === item.id);
  const open = editing || systemGroupOpen(key);
  const row = systemGroupRow(key, title, items, open);
  return `<section class="system-workflow-group">
    ${open ? `<div class="system-group-well">${row}${cards.join("")}</div>` : row}
  </section>`;
}

function systemGroupRow(key, title, items, open) {
  const scheduled = items.filter((item) => item.schedule);
  const waiting = scheduled.filter((item) => item.status !== "paused" && item.next_run_at);
  const next = waiting.sort((a, b) => new Date(a.next_run_at) - new Date(b.next_run_at))[0];
  const paused = scheduled.filter((item) => item.status === "paused").length;
  const cadences = [...new Set(items.map((item) => {
    const cadence = item.schedule?.cadence;
    return !item.schedule ? "manual" : cadence === "daily" || cadence === "monthly" ? cadence : "weekly";
  }))];
  const summary = !scheduled.length
    ? items.map((item) => item.name).join(", ")
    : [next ? `Next is ${next.name}` : "", paused ? `${paused} paused` : ""].filter(Boolean).join(" · ");
  const chevron = open ? "M2 3.5 5 6.5 8 3.5" : "M3.5 2 6.5 5 3.5 8";
  return `<article class="system-workflow-card system-group-fold ${open ? "is-open" : ""}">
    <button class="system-card-row system-group-toggle" type="button" data-toggle-system-group="${escapeHtml(key)}" aria-expanded="${open}">
      <span class="system-card-mark"><svg aria-hidden="true" viewBox="0 0 10 10"><path d="${chevron}" /></svg></span>
      <span class="system-card-identity"><strong>${escapeHtml(title)}</strong><code>${items.length} workflows</code></span>
      <span class="system-card-diagram is-empty" aria-hidden="true"></span>
      <code class="system-card-every">${escapeHtml(cadences.join(", "))}</code>
      <code class="system-card-state">${next ? `next ${escapeHtml(systemDateTime(next.next_run_at))}` : "—"}</code>
      <span class="system-card-last">${escapeHtml(summary)}</span>
      <span class="system-card-actions"><span class="system-action">${open ? "Hide" : "Show all"}</span></span>
    </button>
  </article>`;
}

function systemGroupOpen(key) {
  if (!state.systemGroupsOpen) {
    try {
      const stored = JSON.parse(window.localStorage.getItem("tin-lite:system-groups") || "{}");
      state.systemGroupsOpen = stored && typeof stored === "object" ? stored : {};
    } catch (_error) {
      state.systemGroupsOpen = {};
    }
  }
  return state.systemGroupsOpen[key] === true;
}

function toggleSystemGroup(button) {
  const open = button.getAttribute("aria-expanded") !== "true";
  systemGroupOpen(button.dataset.toggleSystemGroup);
  state.systemGroupsOpen[button.dataset.toggleSystemGroup] = open;
  try {
    window.localStorage.setItem("tin-lite:system-groups", JSON.stringify(state.systemGroupsOpen));
  } catch (_error) {
    // The group still opens for this visit; storage only remembers it.
  }
  // Hiding a group hides an editor open inside it too.
  if (!open && button.closest(".system-group-well")?.querySelector(".system-config-form")) state.workflowEditor = null;
  renderWorkflows();
}

function systemWorkflowGroup(title, cards) {
  if (!cards.length) return "";
  return `<section class="system-workflow-group">
    <header><strong>${escapeHtml(title)}</strong><code>${cards.length}</code></header>
    <div>${cards.join("")}</div>
  </section>`;
}

// My system under the calendar (Paper SYS-C): every live run, saved or not, stays open in
// Running, and a saved workflow whose last run failed stays open in Needs a look. The healthy
// rest fold into one row per group.
function systemMySystemHtml() {
  const activeRuns = state.runs.filter(
    (run) => RUNNING_STATES.has(run.status) && run.workflow_name !== "project.task" && yoursOrShared(run),
  );
  const query = state.workflowSearch.trim().toLowerCase();
  const configured = state.projectWorkflows.filter(yoursOrShared);
  const configuredById = new Map(configured.map((item) => [item.id, item]));
  const matching = new Set(
    configured.filter((item) => systemWorkflowMatches(item, activeRuns, query)),
  );
  const runningCards = activeRuns
    .filter((run) => {
      const configured = configuredById.get(run.project_workflow_id);
      return configured ? matching.has(configured) : systemRunMatches(run, query);
    })
    .map((run) => systemRunCard(run, configuredById.get(run.project_workflow_id) || null));
  const live = new Set(activeRuns.map((run) => run.project_workflow_id));
  const resting = [...matching].filter((item) => !live.has(item.id));
  const failed = resting.filter((item) => item.last_run_status === "failed");
  const healthy = resting.filter((item) => item.last_run_status !== "failed");
  const content = [
    systemWorkflowGroup("Running", runningCards),
    systemWorkflowGroup("Needs a look", failed.map(systemConfiguredCard)),
    systemFoldedGroup("scheduled", "Scheduled", healthy.filter((item) => item.schedule), query),
    systemFoldedGroup("available", "Available", healthy.filter((item) => !item.schedule), query),
  ].join("");
  const week = query ? "" : systemWeekHtml();
  if (!content) {
    return query
      ? '<div class="empty-list workflow-empty"><strong>No workflows match this search.</strong><button class="button-quiet" type="button" data-clear-workflow-search>Clear search</button></div>'
      : '<div class="empty-list workflow-empty"><strong>Your system is ready for its first workflow.</strong><button class="button-secondary" type="button" data-browse-registry>Add a workflow</button></div>';
  }
  return `${week}${content}<button class="system-add-workflow" type="button" data-browse-registry>Add workflows →</button>`;
}

// The System calendar (Paper WK-N6 and WK-N5b): a week of runs and of what is still to come,
// in the viewer's time zone. Weeks load on demand; polling refreshes the week on screen.
function currentWeekStart() {
  return window.TinSystemWeek.weekStart(new Date(), viewerTimeZone());
}

function ensureWeek() {
  if (!state.project || !window.TinSystemWeek) return null;
  if (state.week?.projectId !== state.project.id) {
    state.week = { projectId: state.project.id, start: currentWeekStart(), views: new Map(), openDay: null, loading: null, failed: null };
  }
  const week = state.week;
  if (!week.views.has(week.start) && week.loading !== week.start && week.failed !== week.start) {
    window.setTimeout(loadWeek, 0);
  }
  return week;
}

async function loadWeek() {
  const week = state.week;
  if (!week || !state.project || week.loading === week.start) return;
  const start = week.start;
  const context = currentProjectContext();
  week.loading = start;
  try {
    const query = new URLSearchParams({ start, timezone: viewerTimeZone() });
    const view = await api(`/api/projects/${encodeURIComponent(context.projectId)}/week?${query}`);
    if (!isCurrentProjectContext(context) || state.week !== week) return;
    week.views.set(start, { start, runs: view?.runs || [], occurrences: view?.occurrences || [] });
    week.failed = null;
    if (week.start === start) renderWeek();
  } catch (error) {
    if (!isCurrentProjectContext(context) || state.week !== week) return;
    // A refresh that fails keeps the week already on screen; a first read says so once.
    if (week.views.has(start)) return;
    week.failed = start;
    if (week.start === start) renderWeek();
    showToast(`Could not load this week: ${error.message}`);
  } finally {
    if (state.week === week && week.loading === start) week.loading = null;
  }
}

function systemWeekHtml() {
  const week = ensureWeek();
  if (!week) return "";
  const timeZone = viewerTimeZone();
  const view = week.views.get(week.start);
  return window.TinSystemWeek.render(view || { start: week.start, runs: [], occurrences: [] }, {
    today: window.TinSystemWeek.localDay(new Date(), timeZone),
    timeZone,
    needsYou: new Set(state.decisions.map((decision) => decision.run_id)),
    names: new Map(state.projectWorkflows.map((item) => [item.id, item.name])),
    openDay: week.openDay,
    loading: !view && week.failed !== week.start,
  });
}

function systemWeekNavHtml() {
  const away = Boolean(state.week && window.TinSystemWeek && state.week.start !== currentWeekStart());
  return `<span id="system-week-nav" class="system-week-nav">
    ${away ? '<button class="system-week-today" type="button" data-week-nav="today">Today</button>' : ""}
    <button type="button" data-week-nav="-7" aria-label="Previous week"><svg aria-hidden="true" viewBox="0 0 12 12"><path d="M7.5 2.5 4 6l3.5 3.5" /></svg></button>
    <button type="button" data-week-nav="7" aria-label="Next week"><svg aria-hidden="true" viewBox="0 0 12 12"><path d="M4.5 2.5 8 6l-3.5 3.5" /></svg></button>
  </span>`;
}

// Redraw the calendar and its arrows in place, leaving the cards below and any open editor.
function renderWeek() {
  const calendar = document.getElementById("system-week");
  if (calendar) calendar.outerHTML = systemWeekHtml();
  const nav = document.getElementById("system-week-nav");
  if (nav) nav.outerHTML = systemWeekNavHtml();
}

function moveWeek(step) {
  const week = state.week;
  if (!week) return;
  week.start = step === "today" ? currentWeekStart() : window.TinSystemWeek.addDays(week.start, Number(step));
  week.openDay = null;
  week.failed = null;
  renderWeek();
}

function openWeekDay(day) {
  const week = state.week;
  if (!week) return;
  week.openDay = week.openDay === day ? null : day;
  renderWeek();
  document.querySelector(".system-week-sheet")?.focus({ preventScroll: true });
}

function closeWeekSheet({ focus = true } = {}) {
  const day = state.week?.openDay;
  if (!day) return;
  state.week.openDay = null;
  renderWeek();
  if (focus) document.querySelector(`[data-week-more="${CSS.escape(day)}"]`)?.focus({ preventScroll: true });
}

// A review opens its decision; a finished run opens its output. Work still running, failed
// or stopped, or a run without output, is told in Activity.
async function openWeekRun(runId) {
  closeWeekSheet({ focus: false });
  const decision = state.decisions.find((item) => item.run_id === runId);
  if (decision) {
    openDecisionReview(decision);
    return;
  }
  let run = state.runs.find((item) => item.id === runId);
  if (!run) {
    const context = currentProjectContext();
    try {
      run = await api(`/api/workflows/runs/${encodeURIComponent(runId)}`);
    } catch (error) {
      showToast(`Could not open this run: ${error.message}`);
      return;
    }
    if (!isCurrentProjectContext(context)) return;
    upsertRun(run);
  }
  if (run.status === "succeeded" && availableRunOutput(run)) {
    openRunArtifact(run.id, "workflows");
    return;
  }
  const event = state.activity.find((item) => item.run_id === run.id);
  state.activityFilter = "all";
  state.expandedRun = event ? { runId: run.id, eventId: event.id } : null;
  navigate("activity");
}

// A slot still to come opens its saved workflow's settings.
function openWeekSlot(projectWorkflowId) {
  const configured = state.projectWorkflows.find((item) => item.id === projectWorkflowId);
  if (!configured) return;
  closeWeekSheet({ focus: false });
  openSavedWorkflowSettings(configured);
}

// A saved workflow's settings, opened on My system and brought into view.
function openSavedWorkflowSettings(configured) {
  state.workflowSection = "yours";
  state.expandedRun = null;
  state.workflowEditor = { workflowId: configured.workflow_id, projectWorkflowId: configured.id, runId: null, field: null };
  renderWorkflows();
  main.querySelector(`.system-config-form[data-project-workflow-id="${CSS.escape(configured.id)}"], .workflow-config-ledger[data-project-workflow-id="${CSS.escape(configured.id)}"]`)
    ?.scrollIntoView({ block: "nearest" });
}

function systemProjectWorkflowEditor(workflow, configured, run = null) {
  if (workflow.key === "content.plan") return systemContentProgramEditor(workflow, configured, run);
  const schema = configured.input_schema || workflow.definition?.input_schema || {};
  const required = new Set(schema.required || []);
  const fields = isXAuthoring(workflow) ? xWorkflowFields(workflow, configured.inputs) : workflow.key === "content.generate" ? window.TinContentDraft.fields(configured.inputs, schema) : groupWorkflowFields(schema, ([name, definition]) => {
    definition = workflowFieldPresentation(workflow, name, definition);
    const label = definition.title || humanize(name);
    const fieldId = `system-input-${String(name).replace(/[^a-z0-9_-]/gi, "-")}`;
    const value = configured.inputs[name] ?? definition.default ?? "";
    return `<div class="system-setting"><label for="${fieldId}"><strong>${escapeHtml(label)}</strong></label>${workflowInputControl(`input:${name}`, definition, value, label, fieldId, required.has(name))}${definition.description ? workflowFieldHelp(definition, fieldId) : ""}</div>`;
  });
  const mode = configured.schedule?.cadence || "manual";
  const isRunning = Boolean(run && RUNNING_STATES.has(run.status));
  const slots = workflow.key === LINKEDIN_SLOTS_KEY;
  const rowActions = slots && !isRunning ? `<span class="system-card-actions">${systemSlotsActions(configured)}</span>` : isRunning
    ? systemOpenRunAction(run)
    : configured.schedule
    ? `<span class="system-card-actions">
        ${configured.status === "paused"
          ? `<button class="system-action is-strong" type="button" data-toggle-project-workflow="${escapeHtml(configured.id)}" data-action="resume">Resume</button>`
          : `<button class="system-action is-strong" type="button" data-skip-project-workflow="${escapeHtml(configured.id)}">Skip once</button>
             <button class="system-action" type="button" data-toggle-project-workflow="${escapeHtml(configured.id)}" data-action="pause">Pause</button>`}
       </span>`
    : "";
  const runningDetail = isRunning ? systemRunningDetail(run, configured.name) : "";
  const runDetail = isRunning && state.expandedRun?.runId === run.id && state.expandedRun?.eventId === null
    ? systemRunDetailHtml(run, false)
    : "";
  return `<form class="system-workflow-card system-config-form ${isRunning ? "is-running" : ""} ${mode === "weekly" ? "is-weekly" : ""} ${mode === "monthly" ? "is-monthly" : ""} ${mode === "manual" ? "is-manual" : ""}" data-workflow-id="${escapeHtml(workflow.id)}" data-project-workflow-id="${escapeHtml(configured.id)}">
    <div class="system-card-row is-configurable" data-close-system-workflow>
      <button class="system-card-mark is-toggle" type="button" data-cancel-workflow-editor aria-label="Close ${escapeHtml(configured.name)} settings">${systemCardIndicator("open")}</button>
      <button class="system-card-identity is-toggle" type="button" data-cancel-workflow-editor><strong>${escapeHtml(configured.name)}</strong><code>${escapeHtml(configured.workflow_key)}</code></button>
      ${systemDiagramSlot(workflow, configured)}
      <code class="system-card-every">${escapeHtml(systemScheduleLabel(configured))}</code>
      <code class="system-card-state">${escapeHtml(isRunning ? systemRunProgressLabel(run) : systemNextLabel(configured))}</code>
      <span class="system-card-last">${escapeHtml(systemLastLabel(configured))}</span>
      ${rowActions}
    </div>
    ${runningDetail}
    ${runDetail}
    <div class="system-config-body">
      <section>
        ${slots ? systemSlotsQueue() : fields || '<span class="system-config-note">No additional choices.</span>'}
        <label class="system-setting"><strong>Name</strong><input class="workflow-inline-input" name="workflow_name" required maxlength="120" value="${escapeHtml(configured.name)}" /></label>
      </section>
      <section class="system-config-when">
        ${isXAuthoring(workflow) ? xWorkflowRunControls(workflow) : `${workflowScheduleControls(configured.id, configured.schedule, false, workflow.definition?.executor === "workflow.code" ? ["on_demand", "daily", "weekly", "monthly"] : workflow.definition?.schedule_modes, slots)}<p>${escapeHtml(slots ? "At each time, Tin posts the next queued post, one per time, in order. When the queue is empty, the time passes." : systemConfigurationFact(configured))}</p>`}
      </section>
      ${summaryDestinationSection(configured)}
    </div>
    <footer class="system-config-footer">
      <button class="button" type="submit">Save changes</button>
      ${slots ? "" : `<button class="button-secondary" type="button" data-run-project-workflow="${escapeHtml(configured.id)}">Manual run</button>`}
      <span></span>
      ${configured.schedule ? `<button class="button-quiet" type="button" data-toggle-project-workflow="${escapeHtml(configured.id)}" data-action="${configured.status === "paused" ? "resume" : "pause"}">${configured.status === "paused" ? "Resume" : "Pause"}</button>` : ""}
      <button class="button-quiet is-muted" type="button" data-remove-project-workflow="${escapeHtml(configured.id)}">Remove</button>
    </footer>
    ${isRunning ? systemProgressBar(run) : ""}
  </form>`;
}

// Where a saved workflow posts each run's summary (run_summaries.py). One Slack channel here;
// the API and MCP take up to three.
function summaryDestinationSection(configured) {
  if (!configured.summary_supported) return "";
  const slack = state.integrations.find((item) => item.key === "messaging.slack");
  if (!slack?.configured) return "";
  const saved = (configured.summary_destinations || [])[0];
  if (slack.status !== "connected") {
    return `<section class="system-config-summary"><p class="system-config-note">${saved ? `Posts each run's summary to #${escapeHtml(saved.channel_name || saved.channel_id)}, but Slack needs reconnecting.` : "Post each run's summary to a Slack channel."} <button class="button-quiet" type="button" data-open-integrations>Connect Slack →</button></p></section>`;
  }
  const options = [["", "Don't post"], ...(saved ? [[saved.channel_id, `#${saved.channel_name || saved.channel_id}`]] : [])];
  return `<section class="system-config-summary">
    <div class="system-setting"><strong>Post the summary to Slack</strong>
      <div data-slack-channels data-saved="${escapeHtml(saved?.channel_id || "")}">${tinSelectControl("summary_slack_channel", saved?.channel_id || "", options, "Slack channel for the summary")}</div>
    </div>
    <p class="system-config-note">When a run finishes, its summary goes to this channel in ${escapeHtml(slack.external_account_label || "your Slack workspace")}. Later runs only. For a private channel, add Tin's app to it in Slack first.</p>
  </section>`;
}

async function loadSlackChannels(holder) {
  const context = currentProjectContext();
  if (!state.slackChannels || state.slackChannels.projectId !== context.projectId) {
    try {
      const channels = await api(`/api/projects/${encodeURIComponent(context.projectId)}/integrations/messaging.slack/options`);
      state.slackChannels = { projectId: context.projectId, channels };
    } catch (error) {
      holder.insertAdjacentHTML("afterend", `<span class="system-config-note">Could not list Slack channels: ${escapeHtml(error.message)}</span>`);
      return;
    }
  }
  if (!isCurrentProjectContext(context) || !holder.isConnected) return;
  const saved = holder.dataset.saved;
  const chosen = holder.querySelector("[name=summary_slack_channel]")?.value || "";
  const options = [["", "Don't post"], ...state.slackChannels.channels.map((channel) => [channel.id, channel.label])];
  if (saved && !options.some(([id]) => id === saved)) options.push([saved, `#${saved} (no longer listed)`]);
  holder.innerHTML = tinSelectControl("summary_slack_channel", chosen, options, "Slack channel for the summary");
  bindTinControls(holder);
}

async function saveSummaryDestination(form, configured, projectId) {
  const holder = form.querySelector("[data-slack-channels]");
  const chosen = holder?.querySelector("[name=summary_slack_channel]")?.value || "";
  if (!holder || chosen === (holder.dataset.saved || "")) return null;
  return api(
    `/api/projects/${encodeURIComponent(projectId)}/workflows/${encodeURIComponent(configured.id)}/summary-destinations`,
    { method: "PUT", body: JSON.stringify({ slack_channel_ids: chosen ? [chosen] : [] }) },
  );
}

function systemContentProgramEditor(workflow, configured, run) {
  const isRunning = Boolean(run && RUNNING_STATES.has(run.status));
  const mode = configured.schedule?.cadence || "manual";
  return `<article class="system-workflow-card content-program-card ${isRunning ? "is-running" : ""}">
    <div class="system-card-row is-configurable" data-close-system-workflow>
      <button class="system-card-mark is-toggle" type="button" data-cancel-workflow-editor aria-label="Close ${escapeHtml(configured.name)} settings">${systemCardIndicator("open")}</button>
      <button class="system-card-identity is-toggle" type="button" data-cancel-workflow-editor><strong>${escapeHtml(configured.name)}</strong><code>${escapeHtml(configured.workflow_key)}</code></button>
      ${systemDiagramSlot(workflow, configured)}
      <code class="system-card-every">${escapeHtml(systemScheduleLabel(configured))}</code>
      <code class="system-card-state">${escapeHtml(isRunning ? systemRunProgressLabel(run) : systemNextLabel(configured))}</code>
      <span class="system-card-last">${escapeHtml(systemLastLabel(configured))}</span>
      ${isRunning ? systemOpenRunAction(run) : ""}
    </div>
    ${isRunning ? systemRunningDetail(run, configured.name) : ""}
    ${isRunning && state.expandedRun?.runId === run.id && state.expandedRun?.eventId === null ? systemRunDetailHtml(run, false) : ""}
    <div class="system-config-body">
      <section class="content-program-work" aria-label="Upcoming content">
        <div class="content-program-panel" data-content-program="${escapeHtml(configured.id)}" data-content-projection="${escapeHtml(JSON.stringify([configured.content_revision || null, configured.last_run_id, configured.last_run_status, configured.run_count, state.runs.filter(run => ["00000000-0000-4000-8000-000000000031", "00000000-0000-4000-8000-000000000036"].includes(run.workflow_id)).map(runFingerprint)]))}"></div>
      </section>
      <section class="system-config-when">
        <form class="system-config-form content-program-settings ${mode === "weekly" ? "is-weekly" : ""} ${mode === "monthly" ? "is-monthly" : ""} ${mode === "manual" ? "is-manual" : ""}" data-workflow-id="${escapeHtml(workflow.id)}" data-project-workflow-id="${escapeHtml(configured.id)}">
          ${workflowScheduleControls(configured.id, configured.schedule, false, workflow.definition?.schedule_modes)}
          <p class="system-config-note">${escapeHtml(systemConfigurationFact(configured))}</p>
          <label class="system-setting"><strong>Name</strong><input class="workflow-inline-input" name="workflow_name" required maxlength="120" value="${escapeHtml(configured.name)}"></label>
          ${window.TinContentPlan.fields(configured.inputs, Boolean(configured.run_count))}
          <footer class="system-config-footer content-settings-footer"><button class="button-secondary" type="submit">Save settings</button></footer>
          <p class="system-config-note">Saves configuration only, not edits to upcoming content.</p>
        </form>
      </section>
    </div>
    <footer class="system-config-footer">
      <button class="button-secondary" type="button" data-run-project-workflow="${escapeHtml(configured.id)}" ${isRunning ? "disabled" : ""}>Manual run</button>
      <span class="system-config-note">Runs saved settings, not unsaved edits. No publishing.</span>
      ${isRunning ? `<button class="button-quiet" type="button" data-stop-content-run="${escapeHtml(run.id)}" data-program-id="${escapeHtml(configured.id)}">Stop planning</button>` : ""}
      ${configured.schedule ? `<button class="button-quiet" type="button" data-toggle-project-workflow="${escapeHtml(configured.id)}" data-action="${configured.status === "paused" ? "resume" : "pause"}">${configured.status === "paused" ? "Resume" : "Pause"}</button>` : ""}
      <button class="button-quiet is-muted" type="button" data-remove-project-workflow="${escapeHtml(configured.id)}">Remove</button>
    </footer>
    ${isRunning ? systemProgressBar(run) : ""}
  </article>`;
}

function systemConfigurationFact(configured) {
  const facts = [`${configured.run_count || 0} runs so far`, `${configured.done_count || 0} done`];
  if (configured.failed_count) facts.push(`${configured.failed_count} failed`);
  if (configured.typical_duration_seconds) facts.push(`about ${durationLabel(configured.typical_duration_seconds)} each`);
  const next = configured.schedule?.end_at && new Date(configured.schedule.end_at) <= new Date()
    ? "Program ended. No further batches will be prepared."
    : configured.next_run_at ? `Next run ${systemDateTime(configured.next_run_at)}.`
    : configured.schedule ? `${systemNextLabel(configured)}.` : "Runs on demand.";
  return `${next} ${facts.join(", ")}.`;
}

function durationLabel(seconds) {
  const value = Math.max(0, Number(seconds) || 0);
  if (value < 60) return `${Math.round(value)} seconds`;
  if (value < 3600) return `${Math.round(value / 60)} minutes`;
  return `${Math.round(value / 3600)} hours`;
}

function workflowRunRegions({ reviewQueue, activeTask, visibleLiveRuns }) {
  const visible = state.workflowSection === "yours";
  const liveRuns = visible && ["all", "running"].includes(state.workflowFilter) && visibleLiveRuns.length
    ? `<section class="live-workflow-runs" aria-label="Live workflow runs">
        <header><strong>Live runs</strong><code>${visibleLiveRuns.length} active</code></header>
        <div>${visibleLiveRuns.map(liveWorkflowRunCard).join("")}</div>
      </section>`
    : "";
  return `<div id="workflow-run-regions">
    ${visible ? reviewQueueBanner(reviewQueue) : ""}
    ${visible && activeTask ? projectTaskCard(activeTask) : ""}
    ${liveRuns}
  </div>`;
}

function bindWorkflowRunControls(root) {
  bindRunDetailControls(root);
  root.querySelectorAll("[data-review-run]").forEach((button) => {
    button.addEventListener("click", () => openReview(button.dataset.reviewRun));
  });
  root.querySelectorAll("[data-defer-review]").forEach((button) => {
    button.addEventListener("click", () => deferReview(button.dataset.deferReview));
  });
  root.querySelectorAll("[data-needs-you-filter]").forEach((button) => {
    button.addEventListener("click", () => {
      state.workflowFilter = "needs_you";
      renderWorkflows();
    });
  });
  root.querySelectorAll("[data-open-task]").forEach((button) => {
    button.addEventListener("click", () => openTask(button.dataset.openTask));
  });
}

function renderRunDetailSurface() {
  if (state.view === "workflows") renderWorkflows();
  else if (state.view === "activity") renderActivity();
}

function bindRunDetailControls(root) {
  root.querySelectorAll("[data-observe-run]").forEach((button) => {
    button.addEventListener("click", () => {
      toggleRunDetails(
        button.dataset.observeRun,
        button.dataset.observeEvent || null,
      );
    });
  });
  root.querySelectorAll("[data-retry-run-detail]").forEach((button) => {
    button.addEventListener("click", () => loadRunDetails(button.dataset.retryRunDetail, true));
  });
  root.querySelectorAll("[data-run-detail-artifact]").forEach((button) => {
    button.addEventListener("click", () => openRunArtifact(button.dataset.runDetailArtifact, state.view));
  });
  root.querySelectorAll("[data-run-failure-fix]").forEach((link) => {
    link.addEventListener("click", (event) => {
      event.preventDefault();
      navigate(link.dataset.runFailureFix);
    });
  });
  root.querySelectorAll("[data-campaign-plan]").forEach((button) => {
    button.addEventListener("click", () => {
      const detail = state.runDetails.get(button.dataset.campaignPlan);
      const campaign = detail?.campaign;
      if (!campaign?.review_path || !campaign?.review_commit_sha) {
        showToast("The approved campaign is not ready to open.");
        return;
      }
      openProjectFile(campaign.review_path, campaign.review_commit_sha);
    });
  });
}

async function toggleRunDetails(runId, eventId = null) {
  const current = state.expandedRun;
  if (current?.runId === runId && current?.eventId === eventId) {
    state.expandedRun = null;
    renderRunDetailSurface();
    return;
  }
  state.workflowEditor = null;
  state.expandedRun = { runId, eventId };
  const run = state.runs.find((item) => item.id === runId);
  if (run?.workflow_name === "outreach.email_campaign" && !state.runDetails.has(runId)) {
    state.runDetails.set(runId, { loading: true, campaign: null, deliveries: [], error: null });
  }
  renderRunDetailSurface();
  if (run?.workflow_name === "outreach.email_campaign" && state.runDetails.get(runId)?.loading) {
    await loadRunDetails(runId);
  }
}

async function loadRunDetails(runId, force = false, renderWhenReady = true) {
  const run = state.runs.find((item) => item.id === runId);
  if (!run || run.workflow_name !== "outreach.email_campaign") return;
  const context = currentProjectContext();
  const existing = state.runDetails.get(runId);
  if (existing?.loading && !force && existing.campaign) return;
  state.runDetails.set(runId, {
    loading: true,
    campaign: existing?.campaign || null,
    deliveries: existing?.deliveries || [],
    error: null,
  });
  try {
    const [campaign, deliveries] = await Promise.all([
      api(`/api/outreach/campaigns/${encodeURIComponent(runId)}`),
      api(`/api/outreach/campaigns/${encodeURIComponent(runId)}/deliveries`),
    ]);
    if (!isCurrentProjectContext(context)) return;
    state.runDetails.set(runId, { loading: false, campaign, deliveries, error: null });
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    state.runDetails.set(runId, {
      loading: false,
      campaign: existing?.campaign || null,
      deliveries: existing?.deliveries || [],
      error: error.status === 404 && RUNNING_STATES.has(run.status) ? null : error.message,
    });
  }
  if (renderWhenReady && state.expandedRun?.runId === runId) renderRunDetailSurface();
}

function updateWorkflowRunRegions() {
  const container = document.querySelector("#workflow-run-regions");
  if (!container) return;
  const reviewQueue = pendingReviewQueue();
  const queuedRunIds = new Set(reviewQueue.map((run) => run.id));
  const activeTask = state.runs.find(
    (run) => run.workflow_name === "project.task" && ACTIVE_TASK_STATES.has(run.status) && !queuedRunIds.has(run.id),
  );
  const query = state.workflowSearch.trim().toLowerCase();
  const visibleLiveRuns = activeUnsavedWorkflowRuns().filter((run) => {
    const workflow = workflowForRun(run);
    return `${workflow?.title || ""} ${workflow?.key || run.workflow_name} ${shortRunId(run.id)}`
      .toLowerCase()
      .includes(query);
  });
  const markup = workflowRunRegions({ reviewQueue, activeTask, visibleLiveRuns });
  const wrapper = document.createElement("div");
  wrapper.innerHTML = markup;
  container.replaceWith(wrapper.firstElementChild);
  bindWorkflowRunControls(document.querySelector("#workflow-run-regions"));
}

function projectTaskCard(run) {
  const label = run.task_phase === "review"
    ? "Changes ready for review"
    : run.task_phase === "applying"
      ? "Applying the approved changes to the latest project state"
      : run.task_phase === "needs_input"
        ? "Waiting for your answer"
        : run.status === "paused"
          ? "Paused at a saved checkpoint"
          : "Codex is working in an isolated project workspace";
  return `<article class="project-task-card is-${escapeHtml(run.status)}">
    <div>
      <span class="task-eyebrow"><span class="status-dot is-${escapeHtml(run.status)}"></span>one-off Codex task</span>
      <h2>${escapeHtml(run.task_title || "Project task")}</h2>
      <p>${escapeHtml(run.task_summary || label)}</p>
    </div>
    <code>${escapeHtml(shortRunId(run.id))} · ${escapeHtml(run.task_phase || run.status)}</code>
    <button class="button" type="button" data-open-task="${escapeHtml(run.id)}">Open task</button>
  </article>`;
}

function reviewQueueBanner(queue) {
  if (!queue.length) return "";
  const head = queue[0];
  const workflow = workflowForRun(head);
  const policy = isCampaignRevisionReview(head)
    ? {
        review_label: "Review revision",
        defer_label: "Not now",
        summary: "Your revised follow-up is ready. Remaining deliveries are paused until you approve or discard it.",
        queue_clause: "Follow-up revision ready to review",
      }
    : reviewPolicyFor(workflow);
  const isTask = head.workflow_name === "project.task";
  const primaryAction = isTask
    ? `<button class="needs-you-primary" type="button" data-open-task="${escapeHtml(head.id)}">Open task</button>`
    : `<button class="needs-you-primary" type="button" data-review-run="${escapeHtml(head.id)}">${escapeHtml(policy.review_label || "Review")}</button>`;
  const position = queue.length > 1 ? `1 of ${queue.length} · ` : "";
  const compact = queue.slice(1, 4).map(reviewQueueRow).join("");
  const remaining = Math.max(0, queue.length - 4);
  return `<section class="needs-you-queue" aria-label="Workflows needing your review">
    <div class="needs-you-head">
      <p>${escapeHtml(isTask ? (head.task_question || head.task_summary || "Your one-off task is waiting for you.") : (policy.summary || `${workflow?.title || "This workflow"} is ready for your review and will stay on hold until you act.`))}</p>
      <div class="needs-you-kicker">
        <span class="needs-you-dot" aria-hidden="true"></span>
        <span class="needs-you-state"><strong>Needs you</strong> · ${escapeHtml(isTask ? head.task_title || "Project task" : workflow?.title || formatWorkflowKey(workflow?.key || head.workflow_name))}</span>
        <span class="needs-you-spacer"></span>
        <time datetime="${escapeHtml(head.review_requested_at || "")}">${escapeHtml(position)}waiting ${escapeHtml(waitingLabel(head.review_requested_at))}</time>
      </div>
      <div class="needs-you-actions">
        ${primaryAction}
        <button class="needs-you-secondary" type="button" data-defer-review="${escapeHtml(head.id)}">${escapeHtml(policy.defer_label || "Not now")}</button>
      </div>
    </div>
    ${compact ? `<div class="needs-you-rows">${compact}</div>` : ""}
    ${remaining ? `<button class="needs-you-overflow" type="button" data-needs-you-filter>${escapeHtml(remaining)} more in the queue</button>` : ""}
  </section>`;
}

function reviewQueueRow(run) {
  const workflow = workflowForRun(run);
  const policy = isCampaignRevisionReview(run)
    ? { queue_clause: "Follow-up revision ready to review" }
    : reviewPolicyFor(workflow);
  return `<button class="needs-you-row" type="button" data-review-run="${escapeHtml(run.id)}">
    <span class="needs-you-row-marker" aria-hidden="true"></span>
    <code title="${escapeHtml(workflow?.key || run.workflow_name)}">${escapeHtml(formatWorkflowKey(workflow?.key || run.workflow_name))}</code>
    <span>${escapeHtml(policy.queue_clause || `${workflow?.title || "Workflow"} ready for review`)}</span>
    <time datetime="${escapeHtml(run.review_requested_at || "")}">waiting ${escapeHtml(waitingLabel(run.review_requested_at))}</time>
  </button>`;
}

function openReview(runId) {
  const run = state.runs.find((item) => item.id === runId);
  if (run?.workflow_name === "project.task") {
    openTask(runId);
    return;
  }
  if (!run?.artifact_path) {
    showToast("This review artifact is not ready yet.");
    return;
  }
  openRunArtifact(runId, "workflows");
}

function deferReview(runId) {
  state.deferredReviewRunIds = state.deferredReviewRunIds.filter((id) => id !== runId);
  state.deferredReviewRunIds.push(runId);
  renderWorkflows();
}

function renderTask() {
  const route = state.taskRoute;
  if (!route) {
    navigate("workflows");
    return;
  }
  if (!state.taskDetail || state.taskDetail.run.id !== route.runId) {
    main.innerHTML = '<div class="view-loading">Opening task…</div>';
    loadTask(route.runId);
    return;
  }
  const run = state.taskDetail.run;
  const terminal = ["succeeded", "failed", "stopped"].includes(run.status);
  const waitingForAnswer = run.status === "needs_input" && run.task_phase === "needs_input";
  const reviewing = run.status === "needs_input" && run.task_phase === "review";
  const applying = run.status === "running" && run.task_phase === "applying";
  const hasReviewFiles = Boolean(run.task_diff?.files?.length);
  const latestTaskEvent = [...state.taskDetail.entries]
    .reverse()
    .find((entry) => entry.kind === "event");
  const composerPlaceholder = waitingForAnswer
    ? "Answer Codex…"
    : reviewing
      ? "Request a change…"
      : run.status === "paused"
        ? "Add direction and resume…"
        : "Steer this task…";
  main.innerHTML = `<section class="task-view">
    <header class="task-header">
      <button class="task-back" type="button" data-task-back>← Workflows</button>
      <span class="task-header-rule"></span>
      <code>${escapeHtml(shortRunId(run.id))}</code>
      <span class="task-status is-${escapeHtml(run.status)}"><span class="status-dot is-${escapeHtml(run.status)}"></span>${escapeHtml(taskStateLabel(run))}</span>
    </header>
    <div class="task-layout">
      <div class="task-primary">
        <div class="task-title-row">
          <div>
            <span class="task-eyebrow">one-off Codex task</span>
            <h1>${escapeHtml(run.task_title || "Project task")}</h1>
            <p>${escapeHtml(run.task_summary || latestTaskEvent?.content || "Codex is preparing the isolated project workspace.")}</p>
          </div>
          <div class="task-controls">${taskControls(run)}</div>
        </div>
        ${hasReviewFiles ? taskReviewView(run) : ""}
        <div class="task-transcript" aria-live="polite">
          ${state.taskDetail.entries.map(taskEntryView).join("")}
          ${run.status === "running" && !applying ? '<div class="task-working"><span></span><span></span><span></span><em>Codex is working</em></div>' : ""}
        </div>
        ${terminal || applying ? "" : `<form class="task-composer" id="task-form">
          <textarea class="composer-field" id="task-message" rows="1" maxlength="8000" placeholder="${escapeHtml(composerPlaceholder)}" aria-label="${escapeHtml(composerPlaceholder)}"></textarea>
          <button class="send-button" type="submit" aria-label="Send to Codex">
            <svg aria-hidden="true" viewBox="0 0 18 18"><path d="M9 15V4M4.5 8L9 3.5 13.5 8" /></svg>
          </button>
        </form>`}
      </div>
      <aside class="task-meta">
        <section>
          <h2>Task state</h2>
          <dl>
            <div><dt>Status</dt><dd>${escapeHtml(taskStateLabel(run))}</dd></div>
            <div><dt>Started</dt><dd>${escapeHtml(timeLabel(run.started_at || run.created_at))}</dd></div>
            <div><dt>Turns finished</dt><dd>${escapeHtml(run.task_turn_number)}</dd></div>
            <div><dt>Last activity</dt><dd>${escapeHtml(timeLabel(latestTaskEvent?.created_at || run.started_at || run.created_at))}</dd></div>
            <div><dt>Changes</dt><dd>${run.task_has_changes ? "isolated" : "none yet"}</dd></div>
          </dl>
        </section>
        <section>
          <h2>Isolation</h2>
          <p>Codex works in a temporary project workspace. File changes stay isolated until you approve the exact diff.</p>
        </section>
      </aside>
    </div>
  </section>`;

  document.querySelector("[data-task-back]").addEventListener("click", () => navigate("workflows"));
  document.querySelectorAll("[data-task-action]").forEach((button) => {
    button.addEventListener("click", () => controlTask(run.id, button.dataset.taskAction, button));
  });
  document.querySelectorAll("[data-task-document]").forEach((button) => {
    button.addEventListener("click", () => openTaskDocument(run.id, button.dataset.taskDocument));
  });
  const form = document.querySelector("#task-form");
  const field = document.querySelector("#task-message");
  if (form && field) {
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      sendTaskMessage(run.id, field.value);
    });
    field.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        form.requestSubmit();
      }
    });
    field.addEventListener("input", () => {
      field.style.height = "auto";
      field.style.height = `${Math.min(field.scrollHeight, 160)}px`;
    });
  }
}

function taskStateLabel(run) {
  if (run.status === "needs_input" && run.task_phase === "review") return "review changes";
  if (run.status === "running" && run.task_phase === "applying") return "applying changes";
  if (run.status === "needs_input") return "needs you";
  if (run.status === "succeeded") return "finished";
  return humanize(run.status);
}

function taskControls(run) {
  if (run.status === "running" && run.task_phase === "applying") {
    return '<span class="task-action-status">Applying approved changes…</span>';
  }
  if (run.status === "running" || run.status === "pending") {
    return `<button class="button-secondary" type="button" data-task-action="pause">Pause</button>
      <button class="button-quiet" type="button" data-task-action="stop">Stop</button>`;
  }
  if (run.status === "paused") {
    return `<button class="button" type="button" data-task-action="resume">Resume</button>
      <button class="button-quiet" type="button" data-task-action="stop">Stop</button>`;
  }
  if (run.status === "needs_input" && run.task_phase === "review") {
    return `<button class="button" type="button" data-task-action="approve">Approve changes</button>
      <button class="button-quiet" type="button" data-task-action="stop">Stop</button>`;
  }
  if (run.status === "needs_input") {
    return '<button class="button-quiet" type="button" data-task-action="stop">Stop</button>';
  }
  return "";
}

function taskEntryView(entry) {
  if (entry.kind === "event") {
    return `<div class="task-event"><span aria-hidden="true"></span><p>${escapeHtml(entry.content)}</p><time>${escapeHtml(clockTime(entry.created_at))}</time></div>`;
  }
  const founder = entry.source === "founder";
  const label = founder ? "You" : entry.source === "codex" ? "Codex" : "Tin";
  return `<article class="task-entry is-${escapeHtml(entry.source)}">
    <div class="task-entry-meta"><strong>${escapeHtml(label)}</strong><time>${escapeHtml(clockTime(entry.created_at))}</time></div>
    <p>${escapeHtml(entry.content)}</p>
  </article>`;
}

function taskReviewView(run) {
  const diff = run.task_diff;
  if (!diff?.files?.length) return "";
  const stats = diff.stats || {};
  const reviewState = run.status === "succeeded" && run.review_decision === "approved"
    ? { eyebrow: "changes applied", title: "Files added to the project" }
    : run.status === "running" && run.task_phase === "applying"
      ? { eyebrow: "approval accepted", title: "Applying the reviewed files" }
      : ["failed", "stopped"].includes(run.status)
        ? { eyebrow: "changes preserved", title: "Review the isolated files" }
        : { eyebrow: "changes ready", title: "Review the proposed files" };
  const reviewable = diff.files.filter((file) => {
    const path = String(file.path || "").toLowerCase();
    return file.state !== "deleted" && (path.endsWith(".md") || path.endsWith(".markdown"));
  });
  return `<section class="task-diff">
    <header><div><span class="task-eyebrow">${escapeHtml(reviewState.eyebrow)}</span><h2>${escapeHtml(reviewState.title)}</h2></div>
      <code>${escapeHtml(stats.files || diff.files.length)} files · +${escapeHtml(stats.additions || 0)} −${escapeHtml(stats.deletions || 0)}</code></header>
    ${reviewable.length ? `<div class="task-review-files">${reviewable.map((file) => `<div>
      <span><strong>${escapeHtml(file.path.split("/").at(-1) || file.path)}</strong><code>${escapeHtml(file.path)}</code></span>
      <button class="button-secondary" type="button" data-task-document="${escapeHtml(file.path)}">Open document</button>
    </div>`).join("")}</div>` : ""}
    <details class="task-exact-diff">
      <summary><span>View exact diff</span><code>${escapeHtml(diff.files.length)} file${diff.files.length === 1 ? "" : "s"}</code></summary>
      <div class="task-diff-files">${diff.files.map((file) => `<section>
        <header><span>${escapeHtml(file.path)}</span><code>${escapeHtml(file.state)}</code></header>
        <pre>${escapeHtml(file.patch || "Binary or empty change")}</pre>
      </section>`).join("")}</div>
    </details>
  </section>`;
}

async function loadTask(runId) {
  if (state.taskLoadingRunId === runId) return;
  const context = currentProjectContext();
  state.taskLoadingRunId = runId;
  try {
    const taskDetail = await api(`/api/tasks/${encodeURIComponent(runId)}`);
    if (!isCurrentProjectContext(context)) return;
    state.taskDetail = taskDetail;
    upsertRun(taskDetail.run);
    if (state.taskRoute?.runId === runId) render();
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    if (state.taskRoute?.runId === runId) {
      main.innerHTML = `<div class="view-error"><div><strong>Tin could not open this task.</strong>${escapeHtml(error.message)}</div></div>`;
    }
  } finally {
    if (isCurrentProjectContext(context) && state.taskLoadingRunId === runId) state.taskLoadingRunId = null;
  }
}

async function sendTaskMessage(runId, rawMessage) {
  const message = String(rawMessage || "").trim();
  if (!message) return;
  const context = currentProjectContext();
  try {
    const taskDetail = await api(`/api/tasks/${encodeURIComponent(runId)}/messages`, {
      method: "POST",
      body: JSON.stringify({ request_id: window.crypto.randomUUID(), message }),
    });
    if (!isCurrentProjectContext(context)) return;
    state.taskDetail = taskDetail;
    upsertRun(taskDetail.run);
    render();
    schedulePolling();
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    showToast(`Could not send task direction: ${error.message}`);
  }
}

async function controlTask(runId, action, button) {
  const context = currentProjectContext();
  button.disabled = true;
  if (action === "approve") button.textContent = "Applying";
  try {
    const run = await api(`/api/tasks/${encodeURIComponent(runId)}/${encodeURIComponent(action)}`, {
      method: "POST",
    });
    if (!isCurrentProjectContext(context)) return;
    upsertRun(run);
    if (state.taskDetail?.run.id === run.id) state.taskDetail.run = run;
    render();
    if (action === "approve") {
      showToast("Approval accepted. Applying the exact reviewed changes.");
    }
    schedulePolling();
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    button.disabled = false;
    showToast(`Task ${action} failed: ${error.message}`);
  }
}

function renderDocument() {
  const route = state.documentRoute;
  if (!route) {
    navigate("workflows");
    return;
  }
  const reviewedRun = state.runs.find(item => item.id === route.runId);
  const previousReviewCopy = reviewedRun?.review_source_run_id && !reviewedRun.artifact_path;
  const xGuide = reviewedRun?.workflow_name === "social.x_style";
  const cacheKey = route.taskPath ? `task:${route.runId}:${route.taskPath}` : `run:${route.runId}:${route.source || "canonical"}:${reviewedRun?.canonical_commit_sha || ""}${previousReviewCopy ? ":previous" : ""}`;
  const cached = state.documentCache.get(cacheKey);
  if (cached) {
    const run = state.runs.find((item) => item.id === route.runId);
    // A saved output shows its project path with each folder linked, as Files does. A retained
    // result or a task's proposed file may not exist in the project, so its name stays plain.
    const projectPath = !route.taskPath && route.source !== "retained" && !previousReviewCopy
      ? cached.path || run?.artifact_path : null;
    state.documentCleanup = window.TinMarkdownViewer.mount(main, cached, {
      mode: "in-app",
      loadAsset: route.source !== "retained" ? bundleAssetLoader(cached.revision) : undefined,
      contextLabel: route.source === "retained" && run?.retained_output?.reason === "execution_interrupted"
        ? `Partial result · ${cached.filename}` : undefined,
      pathElement: projectPath ? projectFilePathElement({ path: projectPath }, "markdown-filename") : undefined,
      returnTo: {
        label: route.returnView,
        onActivate: () => route.taskPath ? openTask(route.runId) : navigate(route.returnView),
      },
      secondaryAction: route.source !== "retained" && isCampaignRevisionReview(run)
        ? {
            label: "Discard",
            onActivate: (button) => discardCampaignRevision(run.id, button),
          }
        : route.source !== "retained" && run?.status === "needs_input" && repositoryDeliveryAvailable(run) && !supportsArticleFeedback(run) && !publishPreview(run)
        ? {
            // Answer pages have no feedback controls, so the reader bar carries the PR option itself.
            label: "Open a pull request",
            onActivate: (button) => approveRun(run.id, button, { delivery: "github_pr" }),
          }
        : null,
      primaryAction:
        route.taskPath && run?.status === "needs_input" && run?.task_phase === "review"
          ? {
              label: "Approve changes",
              onActivate: (button) => controlTask(run.id, "approve", button),
            }
          : route.source !== "retained" && run?.status === "needs_input"
          ? {
              label: publishPreview(run) ? "Publish" : repositoryDeliveryAvailable(run) ? "Publish now" : run?.content_delivery?.approval_label || (["style.capture", "brand.capture"].includes(workflowForRun(run)?.key || run?.workflow_name) ? "Approve" : workflowForRun(run)?.definition?.procedure?.output?.apply_on_approval ? "Use documents" : isCampaignRevisionReview(run) ? "Approve revision" : "Approve draft"),
              onActivate: async (button) => approveRun(run.id, button, await publishDelivery(run)),
            }
          : null,
    });
    const readerColumn = route.source !== "retained" && !route.taskPath ? main.querySelector?.(".markdown-document") : null;
    if (readerColumn) {
      readerColumn.insertAdjacentHTML("afterbegin", pageUrlLine(run, "document"));
      bindPageUrls();
    }
    if (route.source !== "retained" && supportsArticleFeedback(run)) {
      const cleanReader = state.documentCleanup;
      const cleanReview = mountArticleFeedback(main, run.id, true, {
        documentSha: cached.sha256,
        reloadDocument: () => {
          state.documentCache.delete(cacheKey);
          render();
        },
      });
      state.documentCleanup = () => {cleanReview(); cleanReader();};
    }
    return;
  }

  main.innerHTML = '<div class="viewer-loading">Loading document…</div>';
  if (state.documentLoadingRunId === cacheKey) return;
  state.documentLoadingRunId = cacheKey;
  const context = currentProjectContext();
  const endpoint = route.taskPath
    ? `/api/tasks/${encodeURIComponent(route.runId)}/review/document?path=${encodeURIComponent(route.taskPath)}`
    : previousReviewCopy || (xGuide && route.source !== "retained") ? `/api/workflows/runs/${encodeURIComponent(route.runId)}/review/document`
    : `/api/workflows/runs/${encodeURIComponent(route.runId)}/artifact/document` + (route.source === "retained" ? "?source=retained" : "");
  api(endpoint)
    .then((documentData) => {
      if (!isCurrentProjectContext(context)) return;
      state.documentCache.set(cacheKey, documentData);
      if (state.documentRoute?.runId === route.runId && state.documentRoute?.taskPath === route.taskPath && state.documentRoute?.source === route.source) render();
    })
    .catch((error) => {
      if (!isCurrentProjectContext(context)) return;
      if (state.documentRoute?.runId !== route.runId || state.documentRoute?.taskPath !== route.taskPath || state.documentRoute?.source !== route.source) return;
      main.innerHTML = `<div class="viewer-error"><strong>Tin could not open this document.</strong><span>${escapeHtml(error.message)}</span></div>`;
    })
    .finally(() => {
      if (isCurrentProjectContext(context) && state.documentLoadingRunId === cacheKey) state.documentLoadingRunId = null;
    });
}

function disposeDocument() {
  if (!state.documentCleanup) return;
  state.documentCleanup();
  state.documentCleanup = null;
}

function runTriggerLabel(run) {
  const labels = {
    mcp: "via MCP",
    schedule: "by schedule",
    manual: "via dashboard",
  };
  return labels[run?.trigger_source] || "via Tin";
}

function liveWorkflowRunCard(run) {
  const workflow = workflowForRun(run);
  const title = workflow?.title || formatWorkflowKey(workflow?.key || run.workflow_name);
  const key = workflow?.key || run.workflow_name;
  const started = run.started_at || run.created_at;
  const stateLabel = run.status === "pending" ? "preparing" : "running";
  return `<article class="workflow-card live-workflow-run">
    <span class="status-dot is-${escapeHtml(run.status)}"></span>
    <div class="workflow-identity">
      <strong>${escapeHtml(title)}</strong>
      <code>${escapeHtml(key)} · ${escapeHtml(shortRunId(run.id))}</code>
    </div>
    <span class="workflow-version">started ${escapeHtml(waitingLabel(started))}</span>
    <span class="workflow-state workflow-description-slot">${escapeHtml(stateLabel)} · ${escapeHtml(runTriggerLabel(run))}</span>
    <button class="open-button" type="button" data-observe-run="${escapeHtml(run.id)}">Open</button>
  </article>`;
}

function registryWorkflowCard(workflow, query = "") {
  const canRunWithDefaults = workflowCanRunWithDefaults(workflow);
  const configureLabel = canRunWithDefaults ? "Configure" : "Set up";
  const runAction = canRunWithDefaults
    ? `<button class="button" type="button" data-start-workflow="${escapeHtml(workflow.id)}">Run now</button>`
    : "";
  const action = `<div class="workflow-actions">
      <button class="button-secondary workflow-configure" type="button" data-configure-workflow="${escapeHtml(workflow.id)}" ${canRunWithDefaults ? "" : "data-run-intent"}>${configureLabel}</button>
      ${runAction}
    </div>`;
  return `<article class="workflow-card registry-workflow-card">
    <span class="status-dot is-active"></span>
    <div class="workflow-identity">
      <strong>${workflowSearchMatch(workflow.title, query, "workflow-search-title-match")}</strong>
      <code>${workflowSearchMatch(workflow.key, query, "workflow-search-id-match")} · v${escapeHtml(workflow.version_label)}</code>
    </div>
    <span class="workflow-state workflow-description-slot">${escapeHtml(workflow.description)}</span>
    ${action}
  </article>`;
}

function latestArtifactLabel(workflow) {
  if (workflow?.key === "content.diagram") return "Latest diagram";
  if (["research.deep_dive", "scan.report", "visibility.audit", "project.weekly_brief"].includes(workflow?.key)) {
    return "Latest report";
  }
  return "Latest output";
}

function workflowCanRunWithDefaults(workflow) {
  const schema = workflow.definition?.input_schema || {};
  const properties = schema.properties || {};
  return (schema.required || []).every(
    (name) => name === "project_id" || Object.hasOwn(properties[name] || {}, "default"),
  );
}

function workflowForProjectWorkflow(configured) {
  return state.workflows.find((workflow) => workflow.id === configured.workflow_id) || {
    id: configured.workflow_id,
    key: configured.workflow_key,
    title: configured.workflow_title,
    description: configured.workflow_description,
    version_label: configured.version_label,
    definition: { input_schema: configured.input_schema },
    drawn: Boolean(configured.workflow_drawn),
  };
}

function projectWorkflowCard(configured) {
  const run = state.runs.find((item) => item.id === configured.last_run_id);
  const runStatus = run?.status || configured.last_run_status || configured.status;
  const isRunning = RUNNING_STATES.has(runStatus);
  const schedule = configured.schedule ? scheduleLabel(configured.schedule, configured.next_run_at) : "manual";
  const open = configured.last_run_id && configured.last_artifact_path
    ? `<button class="button-quiet" type="button" data-artifact-run="${escapeHtml(configured.last_run_id)}">${escapeHtml(latestArtifactLabel({ key: configured.workflow_key }))}</button>`
    : "";
  const pause = configured.schedule && ["active", "paused"].includes(configured.status)
    ? `<button class="button-quiet" type="button" data-toggle-project-workflow="${escapeHtml(configured.id)}" data-action="${configured.status === "paused" ? "resume" : "pause"}">${configured.status === "paused" ? "Resume" : "Pause"}</button>`
    : "";
  const runState = configured.last_error || (
    runStatus === "needs_input"
      ? "needs you"
      : isRunning && run
        ? `${runStatus} · ${runTriggerLabel(run)}`
        : runStatus
  );
  return `<article class="workflow-card project-workflow-card">
    <span class="status-dot is-${escapeHtml(runStatus)}"></span>
    <div class="workflow-identity">
      <strong>${escapeHtml(configured.name)}</strong>
      <code>${escapeHtml(configured.workflow_key)} · v${escapeHtml(configured.version_label)}</code>
    </div>
    <span class="workflow-version">${escapeHtml(schedule)}</span>
    <span class="workflow-state workflow-description-slot">${escapeHtml(runState)}</span>
    <div class="workflow-actions">
      ${open}${pause}
      <button class="button-secondary workflow-configure" type="button" data-configure-workflow="${escapeHtml(configured.workflow_id)}" data-project-workflow-id="${escapeHtml(configured.id)}">Configure</button>
      <button class="button" type="button" data-run-project-workflow="${escapeHtml(configured.id)}" ${isRunning ? "disabled" : ""}>${isRunning ? "Running" : "Run now"}</button>
    </div>
  </article>`;
}

function scheduleLabel(schedule, nextRunAt) {
  if (!schedule) return "manual";
  const time = schedule.local_time || "";
  const base = schedule.cadence === "weekly"
    ? `${(schedule.weekdays || []).map((day) => day.slice(0, 3)).join(", ")} · ${time}`
    : schedule.cadence === "monthly" ? `${monthlyWords(schedule, true)} · ${time}` : `daily · ${time}`;
  if (!nextRunAt) return base;
  return `${base} · next ${timeLabel(nextRunAt)}`;
}

function workflowEditor(workflow, configured = null) {
  const editor = state.workflowEditor;
  if (!workflow || !editor || editor.workflowId !== workflow.id) return "";
  if ((editor.projectWorkflowId || null) !== (configured?.id || null)) return "";
  return configured
    ? projectWorkflowLedger(workflow, configured, editor.field)
    : workflowDraftForm(workflow);
}

function orderedWorkflowFields(schema) {
  return Object.entries(schema?.properties || {})
    .filter(([name]) => name !== "project_id")
    .sort(([leftName, left], [rightName, right]) => {
      const fallbackOrder = (field) => {
        if (Array.isArray(field.enum)) return 100;
        if (field.type === "boolean") return 200;
        if (["integer", "number"].includes(field.type)) return 300;
        if (field.type === "string") return 400;
        return 500;
      };
      const leftOrder = left["x-tin-ui"]?.order ?? fallbackOrder(left);
      const rightOrder = right["x-tin-ui"]?.order ?? fallbackOrder(right);
      return leftOrder - rightOrder || leftName.localeCompare(rightName);
    });
}

function groupWorkflowFields(schema, renderField) {
  const fields = orderedWorkflowFields(schema);
  const advanced = ([name, field]) => field["x-tin-ui"]?.advanced === true && !(schema.required || []).includes(name);
  const basic = fields.filter(field => !advanced(field)).map(renderField).join("");
  const extra = fields.filter(advanced).map(renderField).join("");
  return basic + (extra ? `<details class="x-workflow-details"><summary>More options</summary><div>${extra}</div></details>` : "");
}

function workflowDraftForm(workflow) {
  const schema = workflow.definition?.input_schema || {};
  const required = new Set(schema.required || []);
  const fields = isXAuthoring(workflow) ? xWorkflowFields(workflow) : workflow.key === "content.generate" ? window.TinContentDraft.fields({}, schema) : workflow.key === "style.capture" ? window.TinStyleCapture.fields({authors: Boolean(schema.properties?.author_id)}) : workflow.key === "content.plan" ? window.TinContentPlan.fields() : groupWorkflowFields(schema, ([name, definition]) => workflowInputField(
      name,
      definition,
      undefined,
      required.has(name),
    ));
  return `<form class="workflow-config-form is-manual" data-workflow-id="${escapeHtml(workflow.id)}">
    <div class="workflow-config-heading">
      <span class="status-dot is-ready"></span>
      <div><strong>${escapeHtml(workflow.title)}</strong><code>${escapeHtml(workflow.key)} · v${escapeHtml(workflow.version_label)}</code></div>
      <button class="workflow-collapse" type="button" data-cancel-workflow-editor>collapse ↑</button>
    </div>
    <div class="workflow-config-rows">
      <div class="workflow-config-row">
        <label for="workflow-name-${escapeHtml(workflow.id)}">Name</label>
        <div class="workflow-row-control"><input class="workflow-inline-input" id="workflow-name-${escapeHtml(workflow.id)}" name="workflow_name" required maxlength="120" value="${escapeHtml(workflow.title)}" /></div>
      </div>
      ${fields || '<p class="workflow-no-inputs">This workflow has no additional inputs.</p>'}
      <div class="workflow-config-divider"><span>Schedule</span></div>
      ${workflowScheduleControls(workflow.id, workflowDefaultSchedule(workflow), false, workflow.definition?.schedule_modes, workflow.key === LINKEDIN_SLOTS_KEY)}
    </div>
    <div class="workflow-config-actions">
      <code>Run now uses these inputs once · saving pins v${escapeHtml(workflow.version_label)}</code>
      <button class="button-quiet" type="button" data-cancel-workflow-editor>Cancel</button>
      <button class="button-secondary" type="submit" data-save-workflow>Save workflow</button>
      <button class="button" type="submit" ${workflow.key === "content.plan" ? "data-save-and-run" : "data-run-workflow-draft"}>${workflow.key === "content.plan" ? "Save and run" : "Run now"}</button>
    </div>
  </form>`;
}

function loadDiagramRenderer() {
  return window.TinDiagramLoader.load();
}

// The workflow diagram panel. A row's diagram button opens one workflow's
// presentation flow in a narrow sheet on the right, read top to bottom
// (workflow-spine.js); the page stays usable beside it.
const DIAGRAM_ICON = '<svg aria-hidden="true" viewBox="0 0 14 14"><rect x="3.5" y="0.75" width="7" height="3.5" rx="1" /><rect x="3.5" y="9.75" width="7" height="3.5" rx="1" /><path d="M7 4.25v5.5" /></svg>';
let diagramSpine = null;

function workflowFlow(workflow) {
  return workflow?.definition?.presentation?.flow || null;
}

// A saved workflow the catalog hides (content.refresh) is drawn all the same; its drawing
// comes from the saved workflow's diagram endpoint rather than the catalog.
function workflowDrawn(workflow) {
  return Boolean(workflowFlow(workflow) || workflow?.drawn);
}

function diagramPanelShows(workflowId, projectWorkflowId) {
  const open = state.diagramPanel;
  return Boolean(open && open.workflowId === workflowId && (open.projectWorkflowId || "") === (projectWorkflowId || ""));
}

function systemDiagramButton(workflow, configured = null) {
  if (!workflowDrawn(workflow)) return "";
  const shown = diagramPanelShows(workflow.id, configured?.id);
  const name = configured?.name || workflow.title || workflow.key;
  return `<button class="system-card-diagram" type="button" data-show-workflow-diagram="${escapeHtml(workflow.id)}" data-project-workflow-id="${escapeHtml(configured?.id || "")}" aria-pressed="${shown}" aria-label="Workflow diagram for ${escapeHtml(name)}" title="Show workflow diagram">${DIAGRAM_ICON}</button>`;
}

// In a list row the button keeps its slot when there is nothing to draw (a private package
// without a flow), so every row has the same height and its columns stay in their lanes.
function systemDiagramSlot(workflow, configured = null) {
  return systemDiagramButton(workflow, configured) || '<span class="system-card-diagram is-empty" aria-hidden="true"></span>';
}

function diagramTrigger(configured) {
  const schedule = configured?.schedule;
  if (!schedule) return "";
  const label = systemScheduleLabel(configured);
  const when = schedule.cadence === "monthly" ? label : `every ${label}`;
  return configured.status === "paused" ? `paused · ${when}` : when;
}

// A saved workflow is drawn from its pinned revision, or from today's definition when the
// pin has no drawing (the API says which); a template is drawn from today's definition.
const savedDiagrams = new Map();

function savedDiagramKey(configured) {
  return `${configured.id}:${configured.settings_revision ?? ""}:${configured.version_label ?? ""}`;
}

function loadSavedDiagram(configured) {
  const key = savedDiagramKey(configured);
  if (savedDiagrams.has(key)) return;
  savedDiagrams.set(key, null);
  const context = currentProjectContext();
  api(`/api/projects/${encodeURIComponent(context.projectId)}/workflows/${encodeURIComponent(configured.id)}/diagram`)
    .then((value) => savedDiagrams.set(key, value))
    .catch(() => savedDiagrams.set(key, { failed: true }))
    .finally(() => {
      if (isCurrentProjectContext(context)) renderDiagramPanel();
    });
}

function closeDiagramPanelElement(existing) {
  state.diagramPanel = null;
  diagramSpine?.dispose();
  diagramSpine = null;
  existing?.remove();
  document.body.classList.remove("has-diagram-panel");
}

function renderDiagramPanel() {
  const open = state.diagramPanel;
  const existing = document.getElementById("workflow-diagram-panel");
  const configured = open?.projectWorkflowId
    ? state.projectWorkflows.find((item) => item.id === open.projectWorkflowId) : null;
  const workflow = configured
    ? workflowForProjectWorkflow(configured)
    : open ? state.workflows.find((item) => item.id === open.workflowId) : null;
  if (!open || !workflowDrawn(workflow) || (open.projectWorkflowId && !configured)) {
    closeDiagramPanelElement(existing);
    return;
  }
  const saved = configured ? savedDiagrams.get(savedDiagramKey(configured)) : undefined;
  if (configured && saved === undefined) loadSavedDiagram(configured);
  const loading = Boolean(configured) && !saved;
  const resolved = saved && !saved.failed ? saved : null;
  const flow = resolved?.flow || workflowFlow(workflow);
  if (!flow && !loading) {
    closeDiagramPanelElement(existing);
    return;
  }
  // One line under the title: the key and version, and which version drew it when the
  // schedule is pinned to an older one.
  const runs = resolved?.pinned_version;
  const drawn = resolved?.version || configured?.version_label || workflow.version_label;
  const versionLine = runs && drawn && runs !== drawn
    ? `${workflow.key} · runs v${runs} · drawn from v${drawn}`
    : `${workflow.key}${drawn ? ` · v${drawn}` : ""}`;
  const trigger = diagramTrigger(configured);
  const title = configured?.name || workflow.title || workflow.key;
  const key = JSON.stringify([workflow.id, configured?.id || "", title, versionLine, trigger, loading, flow]);
  document.body.classList.add("has-diagram-panel");
  if (existing?.dataset.panelKey === key) return;
  const panel = existing || document.createElement("aside");
  panel.id = "workflow-diagram-panel";
  panel.className = "workflow-diagram-panel";
  panel.tabIndex = -1;
  panel.dataset.panelKey = key;
  panel.setAttribute("aria-labelledby", "workflow-diagram-title");
  panel.innerHTML = `<header>
      <h2 id="workflow-diagram-title">${escapeHtml(title)}</h2>
      <button class="diagram-panel-close" type="button" data-close-workflow-diagram aria-label="Close the workflow diagram"><svg aria-hidden="true" viewBox="0 0 14 14"><path d="M3 3l8 8M11 3l-8 8" /></svg></button>
      <code>${escapeHtml(versionLine)}</code>
    </header>
    <div class="diagram-panel-canvas ${loading ? "is-loading" : ""}" tabindex="0" aria-label="${escapeHtml(title)}, from start to finish" aria-busy="${loading}"></div>
    <footer>
      <code>${flow ? escapeHtml(window.TinWorkflowSpine.summary(flow)) : ""}</code>
      ${configured ? `<button type="button" data-diagram-workflow-settings>Workflow settings</button>` : ""}
    </footer>`;
  diagramSpine?.dispose();
  diagramSpine = flow ? window.TinWorkflowSpine.render(flow, { trigger }) : null;
  if (diagramSpine) panel.querySelector(".diagram-panel-canvas").append(diagramSpine.element);
  if (!existing) document.body.append(panel);
  window.requestAnimationFrame(() => diagramSpine?.redraw());
  panel.querySelector("[data-close-workflow-diagram]").addEventListener("click", () => closeWorkflowDiagram());
  panel.querySelector("[data-diagram-workflow-settings]")?.addEventListener("click", () => openSavedWorkflowSettings(configured));
}

function syncDiagramButtons() {
  document.querySelectorAll("[data-show-workflow-diagram]").forEach((button) => {
    const shown = diagramPanelShows(button.dataset.showWorkflowDiagram, button.dataset.projectWorkflowId);
    if (button.matches(".system-card-diagram")) button.setAttribute("aria-pressed", String(shown));
    button.closest(".system-workflow-card")?.classList.toggle("is-diagram-open", shown);
  });
}

function toggleWorkflowDiagram(button) {
  const workflowId = button.dataset.showWorkflowDiagram;
  const projectWorkflowId = button.dataset.projectWorkflowId || "";
  if (diagramPanelShows(workflowId, projectWorkflowId)) {
    closeWorkflowDiagram();
    return;
  }
  state.diagramPanel = { workflowId, projectWorkflowId };
  renderDiagramPanel();
  syncDiagramButtons();
  document.getElementById("workflow-diagram-panel")?.focus({ preventScroll: true });
}

function closeWorkflowDiagram({ restoreFocus = true } = {}) {
  const open = state.diagramPanel;
  state.diagramPanel = null;
  renderDiagramPanel();
  syncDiagramButtons();
  if (!restoreFocus || !open) return;
  document.querySelector(`[data-show-workflow-diagram="${CSS.escape(open.workflowId)}"][data-project-workflow-id="${CSS.escape(open.projectWorkflowId || "")}"]`)
    ?.focus({ preventScroll: true });
}

function projectWorkflowLedger(workflow, configured, editingField) {
  const schema = configured?.input_schema || workflow.definition?.input_schema || {};
  const fields = orderedWorkflowFields(schema)
    .map(([name, definition]) => workflowLedgerInputRow(
      configured,
      name,
      definition,
      editingField === `input:${name}`,
    ))
    .join("");
  return `<article class="workflow-config-form workflow-config-ledger" data-workflow-id="${escapeHtml(workflow.id)}" data-project-workflow-id="${escapeHtml(configured.id)}">
    <div class="workflow-config-heading">
      <span class="status-dot is-${escapeHtml(configured.status)}"></span>
      <div><strong>${escapeHtml(configured.name)}</strong><code>${escapeHtml(workflow.key)} · v${escapeHtml(configured.version_label)}</code></div>
      ${systemDiagramButton(workflow, configured)}
      <button class="workflow-collapse" type="button" data-cancel-workflow-editor>collapse ↑</button>
    </div>
    <div class="workflow-config-rows">
      ${workflowLedgerNameRow(configured, editingField === "name")}
      ${fields || '<p class="workflow-no-inputs">This workflow has no additional inputs.</p>'}
      <div class="workflow-config-divider"><span>Schedule</span></div>
      ${workflowLedgerSchedule(configured, editingField === "schedule")}
    </div>
    <div class="workflow-ledger-footer">
      <code>settings updated ${escapeHtml(timeLabel(configured.updated_at))} · edits logged</code>
      <span>${escapeHtml(workflowSettingsSummary(configured))}</span>
    </div>
  </article>`;
}

function workflowLedgerNameRow(configured, editing) {
  if (!editing) return workflowLedgerRestingRow("Name", configured.name, "name");
  return `<form class="workflow-ledger-form" data-project-workflow-id="${escapeHtml(configured.id)}" data-workflow-field="name">
    <div class="workflow-config-row workflow-ledger-row is-editing">
      <label for="workflow-ledger-name">Name</label>
      <div class="workflow-row-control"><input class="workflow-inline-input" id="workflow-ledger-name" name="value" required data-max-length="120" value="${escapeHtml(configured.name)}" /><small class="workflow-field-message" aria-live="polite">Shown in Your workflows.</small></div>
      ${workflowLedgerActions()}
    </div>
  </form>`;
}

function workflowLedgerInputRow(configured, name, definition, editing) {
  const label = definition.title || humanize(name);
  const value = configured.inputs[name] ?? definition.default ?? "";
  if (!editing) return workflowLedgerRestingRow(label, workflowDisplayValue(definition, value), `input:${name}`);
  const fieldId = `workflow-ledger-${String(name).replace(/[^a-z0-9_-]/gi, "-")}`;
  return `<form class="workflow-ledger-form" data-project-workflow-id="${escapeHtml(configured.id)}" data-workflow-field="input:${escapeHtml(name)}">
    <div class="workflow-config-row workflow-ledger-row is-editing">
      <span class="workflow-row-label">${escapeHtml(label)}</span>
      <div class="workflow-row-control">${workflowInputControl("value", definition, value, label, fieldId)}${workflowFieldHelp(definition, fieldId)}</div>
      ${workflowLedgerActions()}
    </div>
  </form>`;
}

function workflowLedgerRestingRow(label, value, field, nested = false) {
  return `<div class="workflow-config-row workflow-ledger-row ${nested ? "is-nested" : ""}">
    <span class="workflow-row-label">${escapeHtml(label)}</span>
    <code class="workflow-ledger-value">${escapeHtml(value)}</code>
    <button class="workflow-row-edit" type="button" data-edit-workflow-field="${escapeHtml(field)}">edit</button>
  </div>`;
}

function workflowLedgerActions() {
  return `<div class="workflow-ledger-actions"><button class="button-quiet" type="button" data-cancel-workflow-field>Cancel</button><button class="button" type="submit">Save</button></div>`;
}

function workflowLedgerSchedule(configured, editing) {
  const schedule = configured.schedule;
  const mode = schedule?.cadence || "manual";
  if (!editing) {
    const rows = [workflowLedgerRestingRow("Runs", humanize(mode === "manual" ? "on demand" : mode), "schedule")];
    if (mode === "weekly") {
      rows.push(workflowLedgerRestingRow("Day", (schedule.weekdays || []).map(humanize).join(", "), "schedule", true));
    }
    if (mode === "monthly") {
      rows.push(workflowLedgerRestingRow("Day", monthlyWords(schedule).replace(/^the /, ""), "schedule", true));
    }
    if (mode !== "manual") {
      rows.push(workflowLedgerRestingRow("Time", `${schedule.local_time} · ${schedule.timezone}`, "schedule", true));
    }
    return rows.join("");
  }
  const workflow = state.workflows.find((item) => item.id === configured.workflow_id);
  return `<form class="workflow-ledger-form workflow-ledger-schedule-form ${mode === "weekly" ? "is-weekly" : ""} ${mode === "monthly" ? "is-monthly" : ""} ${mode === "manual" ? "is-manual" : ""}" data-project-workflow-id="${escapeHtml(configured.id)}" data-workflow-field="schedule">
    ${workflowScheduleControls(configured.workflow_id, schedule, true, workflow?.definition?.schedule_modes)}
  </form>`;
}

// A workflow may declare the cadence a new setup starts with, in the project's timezone.
function workflowDefaultSchedule(workflow) {
  const schedule = workflow.definition?.default_schedule;
  return schedule ? {...schedule, timezone: state.project?.timezone || "UTC"} : null;
}

function workflowScheduleControls(id, schedule, ledger = false, scheduleModes = null, multiDay = false) {
  const mode = schedule?.cadence || "manual";
  const timezone = schedule?.timezone || Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  const weekday = schedule?.weekdays?.[0] || "tuesday";
  const dayOfMonth = String(schedule?.day_of_month || 1);
  const months = (schedule?.months || []).join(",");
  const monthOptions = [
    ["", "Every month"],
    ["1,4,7,10", "Jan, Apr, Jul, Oct"],
    ["2,5,8,11", "Feb, May, Aug, Nov"],
    ["3,6,9,12", "Mar, Jun, Sep, Dec"],
  ];
  // A saved set of months the presets don't cover stays selectable as it is.
  if (months && !monthOptions.some(([value]) => value === months)) {
    monthOptions.push([months, (schedule.months || []).map((month) => MONTH_NAMES[month - 1].slice(0, 3)).join(", ")]);
  }
  const localTime = schedule?.local_time || "09:00";
  const actions = ledger ? workflowLedgerActions() : "";
  const allowed = new Set(scheduleModes || ["on_demand", "daily", "weekly"]);
  const modeOptions = [
    ["manual", "On demand", "on_demand"],
    ["daily", "Daily", "daily"],
    ["weekly", "Weekly", "weekly"],
    ["monthly", "Monthly", "monthly"],
  ].filter((item) => allowed.has(item[2])).map((item) => item.slice(0, 2));
  const days = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];
  const chosen = new Set(schedule?.weekdays?.length ? schedule.weekdays : [weekday]);
  // Posting slots are only weekly: no choice to show, and the form still says which it is.
  const modeRow = multiDay && modeOptions.length === 1
    ? `<input type="hidden" name="schedule_mode" value="${escapeHtml(modeOptions[0][0])}" />`
    : `<div class="workflow-config-row schedule-mode ${ledger ? "workflow-ledger-row is-editing" : ""}">
      <span class="workflow-row-label">Runs</span>
      <div class="workflow-row-control">${tinSegmentedControl("schedule_mode", mode, modeOptions, "Runs")}</div>
      ${actions}
    </div>`;
  // Several days, as posting slots take them, are ticked rather than picked.
  const dayControl = multiDay
    ? `<div class="workflow-row-control" data-code-weekdays="true">${days.map((day) => `<label><input type="checkbox" name="schedule_days" value="${day}" ${chosen.has(day) ? "checked" : ""} />${humanize(day)}</label>`).join("")}</div>`
    : `<div class="workflow-row-control">${tinSelectControl("schedule_weekday", weekday, days.map((day) => [day, humanize(day)]), "Day")}</div>`;
  return `${modeRow}
    <div class="workflow-config-row schedule-weekday ${ledger ? "workflow-ledger-row is-nested" : ""}">
      <span class="workflow-row-label">${multiDay ? "Days" : "Day"}</span>
      ${dayControl}
    </div>
    <div class="workflow-config-row schedule-monthly ${ledger ? "workflow-ledger-row is-nested" : ""}">
      <span class="workflow-row-label">Day</span>
      <div class="workflow-row-control">${tinSelectControl("schedule_day_of_month", dayOfMonth, Array.from({ length: 28 }, (_, index) => [String(index + 1), ordinalDay(index + 1)]), "Day of the month")}</div>
    </div>
    <div class="workflow-config-row schedule-monthly ${ledger ? "workflow-ledger-row is-nested" : ""}">
      <span class="workflow-row-label">Months</span>
      <div class="workflow-row-control">${tinSelectControl("schedule_months", months, monthOptions, "Months")}</div>
    </div>
    <div class="workflow-config-row schedule-timed ${ledger ? "workflow-ledger-row is-nested" : ""}">
      <label for="schedule-time-${escapeHtml(id)}">Time</label>
      <div class="workflow-row-control"><input class="workflow-inline-input is-short is-literal" id="schedule-time-${escapeHtml(id)}" name="schedule_time" inputmode="numeric" pattern="(?:[01]\\d|2[0-3]):[0-5]\\d" value="${escapeHtml(localTime)}" aria-describedby="schedule-time-help-${escapeHtml(id)}" /><small id="schedule-time-help-${escapeHtml(id)}">24-hour local time</small></div>
    </div>
    <div class="workflow-config-row schedule-timed ${ledger ? "workflow-ledger-row is-nested" : ""}">
      <label for="schedule-timezone-${escapeHtml(id)}">Timezone</label>
      <div class="workflow-row-control"><input class="workflow-inline-input is-literal" id="schedule-timezone-${escapeHtml(id)}" name="schedule_timezone" value="${escapeHtml(timezone)}" /></div>
    </div>`;
}

function workflowSettingsSummary(configured) {
  const values = orderedWorkflowFields(configured.input_schema)
    .slice(0, 2)
    .map(([name, definition]) => workflowDisplayValue(definition, configured.inputs[name]))
    .filter((value) => value && value !== "not set");
  values.push(configured.schedule ? scheduleLabel(configured.schedule, null) : "on demand");
  return values.join(" · ");
}

function workflowDisplayValue(definition, value) {
  if (definition.type === "boolean") return value ? "yes" : "no";
  if (definition.type === "array") return Array.isArray(value) && value.length ? value.join(", ") : "not set";
  if (value === undefined || value === null || value === "") return "not set";
  return Array.isArray(definition.enum) ? humanize(value) : String(value);
}

function workflowInputField(name, definition, currentValue, required = false) {
  const label = definition.title || humanize(name);
  const fieldId = `workflow-input-${String(name).replace(/[^a-z0-9_-]/gi, "-")}`;
  const value = currentValue ?? definition.default ?? "";
  return `<div class="workflow-config-row"><span class="workflow-row-label">${escapeHtml(label)}</span><div class="workflow-row-control">${workflowInputControl(`input:${name}`, definition, value, label, fieldId, required)}${workflowFieldHelp(definition, fieldId)}</div></div>`;
}

function workflowFieldHelp(definition, fieldId) {
  const helpId = `${fieldId}-help`;
  const description = definition.description || "Applies from the next run.";
  return `<small class="workflow-field-message" id="${helpId}" aria-live="polite">${escapeHtml(description)}</small>`;
}

function workflowInputControl(name, definition, value, label, fieldId, required = false) {
  const requestedControl = definition["x-tin-ui"]?.control;
  const textConstraints = `${required ? " required" : ""}${definition.minLength !== undefined ? ` minlength="${escapeHtml(definition.minLength)}"` : ""}${definition.maxLength !== undefined ? ` maxlength="${escapeHtml(definition.maxLength)}"` : ""}`;
  if (requestedControl === "project_author") {
    return window.TinProjectAuthorInput.field(name, value, label, fieldId);
  }
  if (requestedControl === "project_file") {
    return window.TinProjectFileInput.field(name, value, label, fieldId, required);
  }
  if (Array.isArray(definition.enum)) {
    const options = definition.enum.map((option) => [option, humanize(option)]);
    return requestedControl === "segmented"
      ? tinSegmentedControl(name, value, options, label)
      : tinSelectControl(name, value, options, label);
  }
  if (definition.type === "boolean") {
    return tinSegmentedControl(name, String(value), [["true", "Yes"], ["false", "No"]], label);
  }
  if (["integer", "number"].includes(definition.type) && requestedControl === "counter") {
    return tinCounterControl(name, value, definition, label);
  }
  if (definition.type === "array") {
    const list = Array.isArray(value) ? value.join(", ") : "";
    // A list drawn from fixed keys (hacker_news, github_discussions) is typed exactly, so it reads as a literal.
    const variant = Array.isArray(definition.items?.enum) ? " is-literal" : "";
    return `<input class="workflow-inline-input${variant}" id="${fieldId}" name="${escapeHtml(name)}" data-input-type="array" value="${escapeHtml(list)}" aria-describedby="${fieldId}-help" />`;
  }
  if (definition.type === "string" && requestedControl === "textarea") {
    return `<textarea class="workflow-inline-input workflow-inline-textarea" id="${fieldId}" name="${escapeHtml(name)}" data-max-length="${escapeHtml(definition.maxLength || "")}" aria-describedby="${fieldId}-help"${textConstraints}>${escapeHtml(value)}</textarea>`;
  }
  const type = ["integer", "number"].includes(definition.type) ? "number" : "text";
  const step = definition.type === "integer" ? "1" : "any";
  const variant = type === "number" ? " is-short" : definition.format === "uri" ? " is-literal" : "";
  return `<input class="workflow-inline-input${variant}" id="${fieldId}" name="${escapeHtml(name)}" data-input-type="${escapeHtml(definition.type || "string")}" data-max-length="${escapeHtml(definition.maxLength || "")}" type="${type}" step="${step}" value="${escapeHtml(value)}" aria-describedby="${fieldId}-help"${definition.type === "string" ? textConstraints : ""} />`;
}

function tinCounterControl(name, value, definition, label) {
  const min = definition.minimum ?? "";
  const max = definition.maximum ?? "";
  const step = definition.type === "integer" ? 1 : (definition.multipleOf || 1);
  return `<div class="tin-counter" data-tin-counter>
    <button type="button" data-tin-counter-step="-${escapeHtml(step)}" aria-label="Decrease ${escapeHtml(label)}">−</button>
    <input name="${escapeHtml(name)}" type="number" value="${escapeHtml(value)}" step="${escapeHtml(step)}" ${min !== "" ? `min="${escapeHtml(min)}"` : ""} ${max !== "" ? `max="${escapeHtml(max)}"` : ""} aria-label="${escapeHtml(label)}" />
    <button type="button" data-tin-counter-step="${escapeHtml(step)}" aria-label="Increase ${escapeHtml(label)}">+</button>
  </div>`;
}

function tinSegmentedControl(name, value, options, label) {
  return `<div class="tin-segmented" role="group" aria-label="${escapeHtml(label)}">\
    <input type="hidden" name="${escapeHtml(name)}" value="${escapeHtml(value)}" />\
    ${options.map(([optionValue, label]) => `<button class="tin-segment ${String(value) === String(optionValue) ? "is-active" : ""}" type="button" data-tin-segment="${escapeHtml(optionValue)}" aria-pressed="${String(value) === String(optionValue)}">${escapeHtml(label)}</button>`).join("")}\
  </div>`;
}

function tinSelectControl(name, value, options, label, inputAttributes = {}) {
  const selected = options.find(([optionValue]) => String(optionValue) === String(value)) || options[0];
  const attributes = Object.entries(inputAttributes).map(([key, item]) => `${escapeHtml(key)}="${escapeHtml(item)}"`).join(" ");
  return `<div class="tin-select" data-tin-select>\
    <input type="hidden" name="${escapeHtml(name)}" value="${escapeHtml(selected?.[0] ?? "")}" ${attributes} />\
    <button class="tin-select-trigger" type="button" data-tin-select-trigger aria-label="${escapeHtml(label)}" aria-haspopup="listbox" aria-expanded="false">\
      <span data-tin-select-label>${escapeHtml(selected?.[1] ?? "Select")}</span>\
      <svg aria-hidden="true" viewBox="0 0 10 6"><path d="M1 1l4 4 4-4" /></svg>\
    </button>\
    <div class="tin-select-menu" role="listbox" aria-label="${escapeHtml(label)}" hidden>\
      ${options.map(([optionValue, label]) => `<button class="tin-select-option ${String(selected?.[0]) === String(optionValue) ? "is-selected" : ""}" type="button" role="option" aria-selected="${String(selected?.[0]) === String(optionValue)}" data-tin-select-value="${escapeHtml(optionValue)}"><span>${escapeHtml(label)}</span><span class="tin-select-marker" aria-hidden="true"></span></button>`).join("")}\
    </div>\
  </div>`;
}

function closeTinSelect(dropdown, returnFocus = false) {
  const trigger = dropdown.querySelector("[data-tin-select-trigger]");
  dropdown.classList.remove("is-open");
  trigger.setAttribute("aria-expanded", "false");
  dropdown.querySelector(".tin-select-menu").hidden = true;
  if (returnFocus) trigger.focus();
}

function openTinSelect(dropdown, focusOption = false) {
  document.querySelectorAll(".tin-select.is-open").forEach((other) => {
    if (other !== dropdown) closeTinSelect(other);
  });
  const trigger = dropdown.querySelector("[data-tin-select-trigger]");
  const menu = dropdown.querySelector(".tin-select-menu");
  dropdown.classList.add("is-open");
  trigger.setAttribute("aria-expanded", "true");
  menu.hidden = false;
  if (focusOption) (menu.querySelector(".is-selected") || menu.querySelector(".tin-select-option"))?.focus();
}

function bindTinControls(form) {
  if (form.querySelector("[data-project-file-input], [data-project-author-input]")) {
    const fileContext = currentProjectContext();
    const fileServices = {projectId: fileContext.projectId, api, isCurrent: () => isCurrentProjectContext(fileContext)};
    window.TinProjectFileInput?.bind(form, fileServices);
    window.TinProjectAuthorInput?.bind(form, fileServices);
  }
  form.querySelectorAll(".tin-segmented").forEach((control) => {
    if (control.dataset.tinBound) return;
    control.dataset.tinBound = "true";
    const input = control.querySelector("input[type=hidden]");
    control.querySelectorAll("[data-tin-segment]").forEach((button) => {
      button.addEventListener("click", () => {
        input.value = button.dataset.tinSegment;
        control.querySelectorAll("[data-tin-segment]").forEach((option) => {
          const active = option === button;
          option.classList.toggle("is-active", active);
          option.setAttribute("aria-pressed", String(active));
        });
        input.dispatchEvent(new Event("change", { bubbles: true }));
      });
    });
  });
  form.querySelectorAll("[data-tin-select]").forEach((dropdown) => {
    if (dropdown.dataset.tinBound) return;
    dropdown.dataset.tinBound = "true";
    const trigger = dropdown.querySelector("[data-tin-select-trigger]");
    const input = dropdown.querySelector("input[type=hidden]");
    const options = [...dropdown.querySelectorAll(".tin-select-option")];
    trigger.addEventListener("click", () => {
      if (dropdown.classList.contains("is-open")) closeTinSelect(dropdown);
      else openTinSelect(dropdown);
    });
    trigger.addEventListener("keydown", (event) => {
      if (["ArrowDown", "ArrowUp"].includes(event.key)) {
        event.preventDefault();
        openTinSelect(dropdown, true);
      }
    });
    options.forEach((option, index) => {
      option.addEventListener("click", () => {
        input.value = option.dataset.tinSelectValue;
        trigger.querySelector("[data-tin-select-label]").textContent = option.querySelector("span").textContent;
        options.forEach((candidate) => {
          const selected = candidate === option;
          candidate.classList.toggle("is-selected", selected);
          candidate.setAttribute("aria-selected", String(selected));
        });
        input.dispatchEvent(new Event("change", { bubbles: true }));
        closeTinSelect(dropdown, true);
      });
      option.addEventListener("keydown", (event) => {
        if (event.key === "Escape") {
          event.preventDefault();
          closeTinSelect(dropdown, true);
        } else if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
          event.preventDefault();
          const nextIndex = event.key === "Home"
            ? 0
            : event.key === "End"
              ? options.length - 1
              : (index + (event.key === "ArrowDown" ? 1 : -1) + options.length) % options.length;
          options[nextIndex].focus();
        }
      });
    });
    dropdown.addEventListener("focusout", () => {
      window.setTimeout(() => {
        if (!dropdown.contains(document.activeElement)) closeTinSelect(dropdown);
      }, 0);
    });
  });
  form.querySelectorAll("[data-tin-counter]").forEach((counter) => {
    if (counter.dataset.tinBound) return;
    counter.dataset.tinBound = "true";
    const input = counter.querySelector("input[type=number]");
    counter.querySelectorAll("[data-tin-counter-step]").forEach((button) => {
      button.addEventListener("click", () => {
        const next = Number(input.value || 0) + Number(button.dataset.tinCounterStep);
        const min = input.min === "" ? -Infinity : Number(input.min);
        const max = input.max === "" ? Infinity : Number(input.max);
        input.value = String(Math.min(max, Math.max(min, next)));
        input.dispatchEvent(new Event("input", { bubbles: true }));
      });
    });
  });
}

function bindWorkflowFieldValidation(form) {
  const inputs = [...form.querySelectorAll("[data-max-length]")]
    .filter((input) => input.dataset.maxLength);
  if (!inputs.length) return;
  const submits = [...form.querySelectorAll("[type=submit]")];
  const messages = new Map(inputs.map((input) => {
    const helpId = input.getAttribute("aria-describedby");
    const message = helpId ? form.querySelector(`#${CSS.escape(helpId)}`) : null;
    return [input, { message, defaultText: message?.textContent || "" }];
  }));
  const validate = () => {
    let hasInvalidField = false;
    inputs.forEach((input) => {
      const max = Number(input.dataset.maxLength);
      const invalid = input.value.length > max;
      const { message, defaultText } = messages.get(input);
      input.setAttribute("aria-invalid", String(invalid));
      hasInvalidField ||= invalid;
      if (message) {
        message.textContent = invalid
          ? `${input.value.length} / ${max} characters — shorten this value.`
          : defaultText;
      }
    });
    form.classList.toggle("is-invalid", hasInvalidField);
    submits.forEach((submit) => {
      submit.disabled = hasInvalidField;
    });
  };
  inputs.forEach((input) => input.addEventListener("input", validate));
  validate();
}

async function startWorkflow(workflowId, button) {
  if (!state.project) return;
  const context = currentProjectContext();
  const idleLabel = button.textContent;
  button.disabled = true;
  button.textContent = "Starting";
  try {
    const run = await api(`/api/workflows/${encodeURIComponent(workflowId)}/runs`, {
      method: "POST",
      body: JSON.stringify({ project_id: context.projectId }),
    });
    if (!isCurrentProjectContext(context)) return;
    upsertRun(run);
    render();
    showToast(`${runName(run)} started.`);
    schedulePolling();
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    button.disabled = false;
    button.textContent = idleLabel;
    showToast(`Could not start workflow: ${error.message}`);
  }
}

async function setTemplateSaved(workflowId, saved, button) {
  if (!state.project) return;
  const context = currentProjectContext();
  const workflow = state.workflows.find((item) => item.id === workflowId);
  if (!workflow) return;
  button.disabled = true;
  try {
    await api(
      `/api/projects/${encodeURIComponent(context.projectId)}/workflow-templates/${encodeURIComponent(workflowId)}/saved`,
      { method: saved ? "PUT" : "DELETE" },
    );
    if (!isCurrentProjectContext(context)) return;
    workflow.saved = saved;
    renderWorkflows();
    showToast(saved ? `${workflow.title} saved.` : `${workflow.title} removed from Saved.`);
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    button.disabled = false;
    showToast(`Could not update Saved: ${error.message}`);
  }
}

function upsertProjectWorkflow(configured) {
  const index = state.projectWorkflows.findIndex((item) => item.id === configured.id);
  if (index >= 0) state.projectWorkflows[index] = configured;
  else state.projectWorkflows.unshift(configured);
}

function styleCaptureServices() {
  const context = currentProjectContext();
  return {
    projectId: context.projectId, api, fetch: authorizedFetch,
    assertCurrent() { if (!isCurrentProjectContext(context)) throw new Error("Project changed. No samples were saved to the new project."); },
    openAgent() { if (agentRailBody.hidden) agentRailToggle.click(); },
  };
}

async function saveProjectWorkflow(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const submit = event.submitter || form.querySelector("[type=submit]");
  const workflow = state.workflows.find((item) => item.id === form.dataset.workflowId);
  if (!workflow || !state.project) return;
  const context = currentProjectContext();
  const idleSubmitLabel = submit.textContent;
  submit.disabled = true;
  const runNow = submit.hasAttribute("data-run-workflow-draft");
  const saveAndRun = submit.hasAttribute("data-save-and-run");
  submit.textContent = runNow || saveAndRun ? "Starting" : "Saving";
  const schema = workflow.definition?.input_schema || {};
  if (["style.capture", "content.generate"].includes(workflow.key)) {
    try {
      if (workflow.key === "style.capture") await window.TinStyleCapture.prepare(form, styleCaptureServices());
      else window.TinContentDraft.prepare(form, {forRun: runNow || saveAndRun});
    } catch (error) {
      if (!isCurrentProjectContext(context)) return;
      submit.disabled = false;
      submit.textContent = idleSubmitLabel;
      showToast(error.message);
      return;
    }
  }
  const inputs = readWorkflowInputs(form, schema);
  if (runNow) {
    try {
      const run = await api(`/api/workflows/${encodeURIComponent(workflow.id)}/runs`, {
        method: "POST",
        headers: { "Idempotency-Key": workflow.key === "content.generate" ? window.TinContentDraft.requestId(form, inputs) : `ui:${window.crypto.randomUUID()}` },
        body: JSON.stringify({ project_id: context.projectId, inputs }),
      });
      if (!isCurrentProjectContext(context)) return;
      upsertRun(run);
      state.workflowEditor = null;
      render();
      showToast(`${workflow.title} started.`);
      schedulePolling();
    } catch (error) {
      if (!isCurrentProjectContext(context)) return;
      submit.disabled = false;
      submit.textContent = idleSubmitLabel;
      showToast(`Could not start workflow: ${error.message}`);
    }
    return;
  }
  const schedule = workflowScheduleFromForm(form);
  const payload = {
    name: form.elements.workflow_name.value.trim(),
    inputs,
    schedule,
    workflow_id: workflow.id,
    request_id: window.crypto.randomUUID(),
  };
  let saved = null;
  try {
    const projectId = encodeURIComponent(context.projectId);
    saved = await api(
      `/api/projects/${projectId}/workflows`,
      { method: "POST", body: JSON.stringify(payload) },
    );
    if (!isCurrentProjectContext(context)) return;
    upsertProjectWorkflow(saved);
    workflow.project_workflow_count = Number(workflow.project_workflow_count || 0) + 1;
    if (saveAndRun) {
      const run = await api(
        `/api/projects/${projectId}/workflows/${encodeURIComponent(saved.id)}/runs`,
        {
          method: "POST",
          headers: { "Idempotency-Key": `ui:${window.crypto.randomUUID()}` },
        },
      );
      if (!isCurrentProjectContext(context)) return;
      upsertRun(run);
    }
    state.workflowEditor = null;
    state.workflowSection = "yours";
    state.workflowFilter = "all";
    renderWorkflows();
    showToast(saveAndRun
      ? "Workflow added and started."
      : schedule ? "Workflow saved and scheduled." : "Workflow saved.");
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    if (saved) {
      state.workflowEditor = {workflowId: workflow.id, projectWorkflowId: saved.id, runId: null, field: null};
      state.workflowSection = "yours";
      state.workflowFilter = "all";
      renderWorkflows();
      showToast(`Workflow saved, but it could not start: ${error.message}`);
      return;
    }
    submit.disabled = false;
    submit.textContent = idleSubmitLabel;
    showToast(`Could not save workflow: ${error.message}`);
  }
}

function readWorkflowInputs(form, schema) {
  const inputs = {};
  for (const [name, definition] of Object.entries(schema.properties || {})) {
    if (name === "project_id") continue;
    const field = form.elements[`input:${name}`];
    if (!field || field.disabled) continue;
    inputs[name] = readWorkflowInputValue(field, definition);
  }
  return inputs;
}

function readWorkflowInputValue(field, definition) {
  if (field.hasAttribute("data-content-files")) return JSON.parse(field.value || "[]");
  if (definition.type === "boolean") return field.value === "true";
  if (definition.type === "integer") return Number.parseInt(field.value, 10);
  if (definition.type === "number") return Number(field.value);
  if (definition.type === "array") {
    return field.value.split(",").map((item) => item.trim()).filter(Boolean);
  }
  return field.value;
}

function workflowScheduleFromForm(form) {
  const mode = form.elements.schedule_mode.value;
  if (mode === "manual") return null;
  const { day_of_month: _day, months: _months, ...saved } = form.tinCodeSchedule || {};
  const schedule = {
    ...saved,
    cadence: mode,
    weekdays: mode === "weekly" ? (form.querySelector("[data-code-weekdays]")
      ? [...form.querySelectorAll("[name=schedule_days]:checked")].map((field) => field.value)
      : [form.elements.schedule_weekday.value]) : [],
    local_time: form.elements.schedule_time.value,
    timezone: form.elements.schedule_timezone.value.trim(),
  };
  if (mode === "monthly") {
    schedule.day_of_month = Number.parseInt(form.elements.schedule_day_of_month.value, 10);
    schedule.months = String(form.elements.schedule_months.value || "").split(",").filter(Boolean).map(Number);
  }
  return schedule;
}

async function saveProjectWorkflowField(event) {
  event.preventDefault();
  if (!state.project) return;
  const context = currentProjectContext();
  const form = event.currentTarget;
  const configured = state.projectWorkflows.find(
    (item) => item.id === form.dataset.projectWorkflowId,
  );
  if (!configured) return;
  const fieldName = form.dataset.workflowField;
  const submit = form.querySelector("[type=submit]");
  const idleLabel = submit.textContent;
  submit.disabled = true;
  submit.textContent = "Saving";
  let name = configured.name;
  const inputs = { ...configured.inputs };
  let schedule = configured.schedule ? { ...configured.schedule } : null;
  if (fieldName === "name") {
    name = form.elements.value.value.trim();
  } else if (fieldName === "schedule") {
    schedule = workflowScheduleFromForm(form);
  } else if (fieldName.startsWith("input:")) {
    const inputName = fieldName.slice("input:".length);
    const definition = configured.input_schema.properties?.[inputName];
    if (!definition) return;
    inputs[inputName] = readWorkflowInputValue(form.elements.value, definition);
  }
  try {
    const saved = await api(
      `/api/projects/${encodeURIComponent(context.projectId)}/workflows/${encodeURIComponent(configured.id)}`,
      {
        method: "PUT",
        body: JSON.stringify({
          name,
          inputs,
          schedule,
          expected_settings_revision: configured.settings_revision,
        }),
      },
    );
    if (!isCurrentProjectContext(context)) return;
    upsertProjectWorkflow(saved);
    state.workflowEditor = {
      workflowId: saved.workflow_id,
      projectWorkflowId: saved.id,
      field: null,
    };
    renderWorkflows();
    showToast(`${humanize(fieldName.replace("input:", ""))} saved.`);
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    if (error.status === 409) {
      state.projectWorkflows = await api(
        `/api/projects/${encodeURIComponent(context.projectId)}/workflows`,
      );
      if (!isCurrentProjectContext(context)) return;
      state.workflowEditor = null;
      renderWorkflows();
      showToast("These settings changed elsewhere. The latest version is now shown.");
      return;
    }
    submit.disabled = false;
    submit.textContent = idleLabel;
    showToast(`Could not save ${humanize(fieldName)}: ${error.message}`);
  }
}

async function saveSystemWorkflowSettings(event) {
  event.preventDefault();
  if (!state.project) return;
  const form = event.currentTarget;
  const configured = form.tinConfiguredWorkflow;
  if (!configured) return;
  const submit = event.submitter || form.querySelector("[type=submit]");
  const idleLabel = submit.textContent;
  submit.disabled = true;
  submit.textContent = "Saving";
  const context = currentProjectContext();
  try {
    if (configured.workflow_key === "content.generate") window.TinContentDraft.prepare(form, {forRun: false});
    let saved = await api(
      `/api/projects/${encodeURIComponent(context.projectId)}/workflows/${encodeURIComponent(configured.id)}`,
      {
        method: "PUT",
        body: JSON.stringify({
          name: form.elements.workflow_name.value.trim(),
          inputs: readWorkflowInputs(form, configured.input_schema),
          schedule: workflowScheduleFromForm(form),
          expected_settings_revision: configured.settings_revision,
        }),
      },
    );
    saved = (await saveSummaryDestination(form, configured, context.projectId)) || saved;
    if (!isCurrentProjectContext(context)) return;
    upsertProjectWorkflow(saved);
    state.workflowEditor = null;
    state.systemSummary = await api(`/api/projects/${encodeURIComponent(context.projectId)}/system`);
    if (!isCurrentProjectContext(context)) return;
    renderWorkflows();
    showToast("Changes saved.");
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    if (error.status === 409) {
      state.projectWorkflows = await api(
        `/api/projects/${encodeURIComponent(context.projectId)}/workflows`,
      );
      if (!isCurrentProjectContext(context)) return;
      state.workflowEditor = null;
      renderWorkflows();
      showToast("These settings changed elsewhere. The latest version is now shown.");
      return;
    }
    submit.disabled = false;
    submit.textContent = idleLabel;
    showToast(`Could not save changes: ${error.message}`);
  }
}

async function runProjectWorkflow(projectWorkflowId, button) {
  if (!state.project) return;
  const context = currentProjectContext();
  const idleLabel = button.textContent;
  button.disabled = true;
  button.textContent = "Starting";
  try {
    const run = await api(
      `/api/projects/${encodeURIComponent(context.projectId)}/workflows/${encodeURIComponent(projectWorkflowId)}/runs`,
      {
        method: "POST",
        headers: { "Idempotency-Key": `ui:${window.crypto.randomUUID()}` },
      },
    );
    if (!isCurrentProjectContext(context)) return;
    upsertRun(run);
    const configured = state.projectWorkflows.find((item) => item.id === projectWorkflowId);
    if (configured) {
      configured.last_run_id = run.id;
      configured.last_run_status = run.status;
      configured.last_artifact_path = run.artifact_path;
      configured.last_artifact_title = run.artifact_title;
    }
    render();
    showToast(`${runName(run, configured)} started.`);
    schedulePolling();
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    button.disabled = false;
    button.textContent = idleLabel;
    showToast(`Could not start workflow: ${error.message}`);
  }
}

async function retryProjectWorkflow(projectWorkflowId, button) {
  if (!state.project) return;
  const context = currentProjectContext();
  const idleLabel = button.textContent;
  button.disabled = true;
  button.textContent = "Retrying";
  try {
    const configured = state.projectWorkflows.find(item => item.id === projectWorkflowId);
    if (configured?.last_run_id) {
      const last = await api(`/api/workflows/runs/${configured.last_run_id}`);
      if (!isCurrentProjectContext(context)) return;
      if (last.review_source_run_id) {
        upsertRun(last);
        openDocument(last.id, "workflows");
        return;
      }
    }
    const run = await api(
      `/api/projects/${encodeURIComponent(context.projectId)}/workflows/${encodeURIComponent(projectWorkflowId)}/retry`,
      {
        method: "POST",
        headers: { "Idempotency-Key": `ui:${window.crypto.randomUUID()}` },
      },
    );
    if (!isCurrentProjectContext(context)) return;
    upsertRun(run);
    renderWorkflows();
    showToast(`${runName(run, configured)} is retrying.`);
    schedulePolling();
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    button.disabled = false;
    button.textContent = idleLabel;
    showToast(`Could not retry this workflow: ${error.message}`);
  }
}

async function skipProjectWorkflow(projectWorkflowId, button) {
  if (!state.project) return;
  const context = currentProjectContext();
  button.disabled = true;
  button.textContent = "Skipping";
  try {
    const configured = await api(
      `/api/projects/${encodeURIComponent(context.projectId)}/workflows/${encodeURIComponent(projectWorkflowId)}/skip-once`,
      { method: "POST" },
    );
    if (!isCurrentProjectContext(context)) return;
    upsertProjectWorkflow(configured);
    state.systemSummary = await api(`/api/projects/${encodeURIComponent(context.projectId)}/system`);
    if (!isCurrentProjectContext(context)) return;
    renderWorkflows();
    showToast("The next run will be skipped.");
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    button.disabled = false;
    button.textContent = "Skip once";
    showToast(`Could not skip the next run: ${error.message}`);
  }
}

async function removeProjectWorkflow(projectWorkflowId, button) {
  if (!state.project) return;
  const configured = state.projectWorkflows.find((item) => item.id === projectWorkflowId);
  if (!configured || !window.confirm(`Remove ${configured.name} from My system? Earlier runs and outputs will remain.`)) return;
  const context = currentProjectContext();
  button.disabled = true;
  button.textContent = "Removing";
  try {
    await api(
      `/api/projects/${encodeURIComponent(context.projectId)}/workflows/${encodeURIComponent(projectWorkflowId)}?expected_settings_revision=${configured.settings_revision}`,
      { method: "DELETE" },
    );
    if (!isCurrentProjectContext(context)) return;
    state.projectWorkflows = state.projectWorkflows.filter((item) => item.id !== projectWorkflowId);
    const workflow = state.workflows.find((item) => item.id === configured.workflow_id);
    if (workflow) {
      workflow.project_workflow_count = Math.max(
        0,
        Number(workflow.project_workflow_count || 0) - 1,
      );
    }
    state.workflowEditor = null;
    state.systemSummary = await api(`/api/projects/${encodeURIComponent(context.projectId)}/system`);
    if (!isCurrentProjectContext(context)) return;
    renderWorkflows();
    showToast(`${configured.name} removed.`);
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    button.disabled = false;
    button.textContent = "Remove";
    showToast(`Could not remove this workflow: ${error.message}`);
  }
}

async function toggleProjectWorkflow(projectWorkflowId, action, button) {
  if (!state.project) return;
  const context = currentProjectContext();
  button.disabled = true;
  button.textContent = action === "pause" ? "Pausing" : "Resuming";
  try {
    const configured = await api(
      `/api/projects/${encodeURIComponent(context.projectId)}/workflows/${encodeURIComponent(projectWorkflowId)}/${action}`,
      { method: "POST" },
    );
    if (!isCurrentProjectContext(context)) return;
    upsertProjectWorkflow(configured);
    renderWorkflows();
    showToast(action === "pause" ? "Schedule paused." : "Schedule resumed.");
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    button.disabled = false;
    button.textContent = action === "pause" ? "Pause" : "Resume";
    showToast(`Could not ${action} schedule: ${error.message}`);
  }
}

async function approveRun(runId, button, { delivery = null, remember = false, adapted = false } = {}) {
  const context = currentProjectContext();
  const run = state.runs.find((item) => item.id === runId);
  const revisionReview = isCampaignRevisionReview(run);
  const diagramReview = run?.workflow_name === "content.diagram";
  const originalLabel = button.textContent;
  button.disabled = true;
  button.textContent = "Approving";
  try {
    await api(`/api/workflows/runs/${encodeURIComponent(runId)}/approve`, {
      method: "POST",
      body: JSON.stringify({
        review_token: window.TinWorkflowReview?.token(context.projectId, runId) || null,
        ...(delivery ? { delivery, remember } : {}),
      }),
    });
    if (!isCurrentProjectContext(context)) return;
    state.pendingReviewRunIds.add(runId);
    state.deferredReviewRunIds = state.deferredReviewRunIds.filter((id) => id !== runId);
    if (run) upsertRun({ ...run, status: "running" });
    render();
    showToast(revisionReview
      ? "Revision approved. Remaining deliveries resumed."
      : diagramReview ? "Diagram approved." : deliveryToast(delivery || (run?.content_delivery ? "github_pr" : null), "Draft approved.", adapted));
    schedulePolling();
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    button.disabled = false;
    button.textContent = originalLabel;
    showToast(`Could not approve ${revisionReview ? "revision" : diagramReview ? "diagram" : "draft"}: ${error.message}`);
  }
}

async function discardCampaignRevision(runId, button) {
  button.disabled = true;
  button.textContent = "Discarding";
  try {
    const campaign = await api(`/api/outreach/campaigns/${encodeURIComponent(runId)}`);
    if (!campaign.pending_revision_id) throw new Error("No revision is awaiting review");
    const run = await api(
      `/api/outreach/campaigns/${encodeURIComponent(runId)}/revisions/${encodeURIComponent(campaign.pending_revision_id)}/discard`,
      { method: "POST" },
    );
    upsertRun(run);
    state.deferredReviewRunIds = state.deferredReviewRunIds.filter((id) => id !== runId);
    navigate("workflows");
    showToast("Revision discarded. The approved campaign resumed unchanged.");
    schedulePolling();
  } catch (error) {
    button.disabled = false;
    button.textContent = "Discard";
    showToast(`Could not discard revision: ${error.message}`);
  }
}

function supportsArticleFeedback(run) {
  if (!run) return false;
  // A writing style proposal reads its review too: approval binds the exact version shown.
  return Boolean(workflowForRun(run)?.definition?.procedure?.output?.apply_on_approval) ||
    ["content.generate", "social.x_style", "style.capture"].includes(workflowForRun(run)?.key || run?.workflow_name) ||
    // A first content plan waits for approval and can be revised from feedback (1.1.0).
    ((workflowForRun(run)?.key || run?.workflow_name) === "content.plan" && Boolean(run.review_required));
}

function mountArticleFeedback(host, runId, reader = false, documentContext = {}) {
  const context = currentProjectContext();
  const run = state.runs.find(item => item.id === runId);
  const repositoryDelivery = repositoryDeliveryAvailable(run);
  const adapted = publishPreview(run);
  return window.TinWorkflowReview.mount(host, {
    approvalLabel: adapted ? "Publish" : repositoryDelivery ? "Publish now" : run?.content_delivery?.approval_label,
    deliveryOptions: reader && repositoryDelivery && !adapted ? [{ label: "Open a pull request", delivery: "github_pr" }] : [],
    onApprove: async (button, delivery = null) => approveRun(runId, button, delivery ? { delivery } : await publishDelivery(run, repositoryDelivery ? "github_commit" : null)),
    api, projectId: context.projectId, runId, reader, toast: showToast,
    ...documentContext,
    loadRenderer: loadComparisonRenderer,
    openRun: id => openDocument(id, "decisions"),
    onRevised: successor => {
      if (!isCurrentProjectContext(context)) return;
      const source = state.runs.find(r => r.id === runId);
      const xGuide = source?.workflow_name === "social.x_style";
      if (source && !xGuide) upsertRun({...source, status: "superseded"});
      upsertRun(successor);
      if (!xGuide) state.decisions = state.decisions.filter(d => d.run_id !== runId);
      state.workflowSection = "yours";
      navigate("workflows");
      showToast("Revising from your feedback. The previous copy remains readable.");
      schedulePolling({immediate: true});
    },
  });
}

// Everything that waits for the founder: run reviews and films, then proposed website changes,
// then the judgment calls a coding agent will answer with the next website change run.
function decisionItems() {
  const films = state.films.map((film) => ({
    id: `film:${film.slug}:${film.version}`, kind: "film", title: film.title, created_at: film.uploaded_at, film,
  }));
  const changes = state.websiteChanges.map((change) => ({
    id: `change:${change.change_id}`, kind: "website_change", title: change.title, created_at: change.proposed_at, change,
  }));
  const calls = state.judgmentCalls.map((call) => ({
    id: `question:${call.id}`, kind: "judgment_call", title: call.question, created_at: call.recorded_at, call,
  }));
  return [...state.decisions, ...films, ...changes, ...calls];
}

// The list shows each kind under its own heading, in decisionItems' order: what to approve
// first, then what changes the site, then what the coding agent will answer.
const DECISION_GROUPS = [
  { title: "Reviews", has: (item) => !["website_change", "judgment_call"].includes(item.kind) },
  { title: "Website changes", has: (item) => item.kind === "website_change" },
  { title: "Questions", has: (item) => item.kind === "judgment_call" },
];

function decisionGroups(items) {
  return DECISION_GROUPS
    .map(({ title, has }) => ({ title, items: items.filter(has) }))
    .filter((group) => group.items.length);
}

// What waits in Decisions besides run reviews: films, website changes, judgment calls, and the
// member's connection requests (which also carry their sending, for the LinkedIn card).
async function fetchWebsiteChanges(projectId) {
  const id = encodeURIComponent(projectId);
  const [changes, questions, requests, films, slots] = await Promise.all([
    api(`/api/projects/${id}/website-changes?status=pending`).catch(() => []),
    api(`/api/projects/${id}/website-changes/questions`).catch(() => ({ questions: [] })),
    api(`/api/projects/${id}/linkedin-requests`).catch(() => null),
    api(`/api/projects/${id}/films`).catch(() => ({ films: [] })),
    fetchLinkedInSlots(projectId),
  ]);
  return {
    changes: Array.isArray(changes) ? changes : [],
    questions: Array.isArray(questions?.questions) ? questions.questions : [],
    requests: requests && !Array.isArray(requests) && typeof requests === "object" ? requests : null,
    films: Array.isArray(films?.films) ? films.films : [],
    slots,
  };
}

// The posting queue changes at most when posts are queued or a slot posts: read it once a
// minute. A project without slots answers with an empty queue.
async function fetchLinkedInSlots(projectId, force = false) {
  const kept = state.linkedInSlots;
  if (!force && kept?.projectId === projectId && Date.now() - kept.readAt < 60_000) return kept;
  const result = await api(`/api/projects/${encodeURIComponent(projectId)}/linkedin/queue`).catch(() => null);
  return result ? { ...result, projectId, readAt: Date.now() } : kept?.projectId === projectId ? kept : null;
}

async function refreshLinkedInSlots() {
  const context = currentProjectContext();
  const slots = await fetchLinkedInSlots(context.projectId, true);
  if (!isCurrentProjectContext(context)) return;
  state.linkedInSlots = slots;
}

function requestsContext() {
  return {
    api,
    projectId: state.project.id,
    toast: showToast,
    render: () => render(),
    navigate,
    data: () => state.linkedInRequests,
    update: (data) => { state.linkedInRequests = data; },
    refresh: async () => {
      const context = currentProjectContext();
      const fresh = await fetchWebsiteChanges(context.projectId);
      if (!isCurrentProjectContext(context)) return;
      state.linkedInRequests = fresh.requests;
      state.decisionId = null;
      render();
    },
    openLinkedInCard: () => {
      state.expandedIntegration = LINKEDIN_READING;
      navigate("integrations");
    },
  };
}

function selectedDecision() {
  const items = decisionItems();
  if (!items.length) return null;
  return items.find((item) => item.id === state.decisionId) || items[0];
}

function sameText(left, right) {
  return String(left || "").trim().toLowerCase() === String(right || "").trim().toLowerCase();
}

// A page refresh delivers the same way: exact replacements in a pull request or a commit.
const REPOSITORY_DELIVERY_WORKFLOWS = new Set(["content.generate", "content.refresh"]);

function connectedRepository() {
  const github = state.integrations.find((item) => item.key === "infra.github");
  if (!github?.connection_id || github.status !== "connected") return null;
  return github.configuration?.selected_repository || null;
}

function isContentDraftReview(run) {
  if (!run) return false;
  return REPOSITORY_DELIVERY_WORKFLOWS.has(workflowForRun(run)?.key || run.workflow_name);
}

function repositoryDeliveryAvailable(run) {
  return !run?.content_delivery?.system_run_id && isContentDraftReview(run) && Boolean(connectedRepository());
}

// A proposed writing style or brand guide: approve it, leave it for later, or discard it.
const PROPOSAL_WORKFLOWS = new Set(["style.capture", "brand.capture"]);
function isProposal(decision) {
  return decision.kind === "review" && PROPOSAL_WORKFLOWS.has(decision.workflow_key);
}

// Pages that Tin adapts to the site (a metered website.change run) get one Publish button. The
// server says whether adaptation applies and, from the saved delivery setting and the cost
// preview, the footer line: what Publish does and about what it costs. Everything about that
// card lives here so its wording and layout stay easy to change.
const ADAPTED_PAGE_WORKFLOWS = new Set(["content.generate"]);
const publishPreviews = new Map();

function publishPreview(run) {
  if (!run || run.status !== "needs_input" || !ADAPTED_PAGE_WORKFLOWS.has(workflowForRun(run)?.key || run.workflow_name) || !repositoryDeliveryAvailable(run)) return null;
  const context = currentProjectContext();
  const key = `${context.projectId}:${run.id}`;
  if (!publishPreviews.has(key)) {
    const request = api(`/api/projects/${encodeURIComponent(context.projectId)}/content-drafts/${encodeURIComponent(run.id)}/publish-preview`)
      .catch(() => ({ adapt: false }))
      .then((preview) => {
        publishPreviews.set(key, preview);
        if (isCurrentProjectContext(context) && (state.view === "decisions" || state.documentRoute?.runId === run.id)) render();
        return preview;
      });
    publishPreviews.set(key, { loading: true, request });
  }
  const preview = publishPreviews.get(key);
  return preview.loading || preview.adapt ? preview : null;
}

// The approval body for a page's Publish: the saved setting when Tin adapts it, else today's pick.
async function publishDelivery(run, fallback = "github_commit") {
  const pending = publishPreview(run);
  const preview = pending?.loading ? await pending.request : pending;
  if (preview?.adapt) return { delivery: preview.mode, adapted: true };
  return repositoryDeliveryAvailable(run) && fallback ? { delivery: fallback } : {};
}

// Anything waiting for approval can be discarded; Discard sits just before the approval.
function discardButtonHtml(decision) {
  return decision.kind === "review" ? '<button class="decision-discard" type="button" data-decision-discard>Discard</button>' : "";
}

function publishButtonHtml(decision, preview, blocked) {
  const waiting = preview.loading ? " disabled" : blocked;
  return `${discardButtonHtml(decision)}
      <button class="decision-approval" type="button" data-apply-decision="${escapeHtml(decision.id)}" data-delivery="${escapeHtml(preview.mode || "")}" data-adapted="true"${waiting}>Publish</button>`;
}

function decisionApprovalHtml(decision, run) {
  const id = escapeHtml(decision.id);
  if (!run) return `<button class="decision-approval" type="button" data-apply-decision="${id}" disabled>Approve</button>`;
  const revision = decision.revision;
  // A waiting revision must be resolved first: every approval shows it is blocked. Once
  // applied, the older copy may stay in Tin but never be published; the server refuses both.
  const blocked = revision?.state === "waiting" ? ' disabled data-blocked="true"' : "";
  const discard = discardButtonHtml(decision);
  if (revision?.state === "applied" && isContentDraftReview(run)) {
    return `${discard}
      <button class="decision-approval" type="button" data-apply-decision="${id}" data-delivery="none">Keep in Tin</button>`;
  }
  const adapted = publishPreview(run);
  if (adapted) return publishButtonHtml(decision, adapted, blocked);
  if (repositoryDeliveryAvailable(run)) {
    return `${blocked ? "" : '<label class="decision-remember"><input type="checkbox" data-decision-remember> Do this for future drafts</label>'}
      ${discard}
      <button class="button-secondary" type="button" data-apply-decision="${id}" data-delivery="github_pr"${blocked}>Open a pull request</button>
      <button class="decision-approval" type="button" data-apply-decision="${id}" data-delivery="github_commit"${blocked}>Publish now</button>`;
  }
  // Emre, 10/1: a proposal is approved or discarded; the coding agent revises it, not a button.
  if (isProposal(decision)) {
    return `${discard}
      <button class="decision-approval" type="button" data-apply-decision="${id}"${blocked}>Approve</button>`;
  }
  const label = run?.content_delivery?.approval_label || (run?.workflow_name === "project.task" ? "Approve changes" : workflowForRun(run)?.definition?.procedure?.output?.apply_on_approval ? "Use documents" : "Approve");
  return `${discard}
    <button class="decision-approval" type="button" data-apply-decision="${id}"${blocked}>${escapeHtml(label)}</button>`;
}

// Only the newest version of a page is listed, so a card names an older copy just once a task
// has revised it: the revised copy is in Files, and this one can only stay in Tin.
function revisionNote(decision) {
  return decision.revision?.state === "applied"
    ? "A one-off task revised this after it was saved. The revised copy is in Files; this one can only stay in Tin."
    : "";
}

function pageUrlLine(run, mode = "card") {
  if (!run || !window.TinPageUrl) return "";
  const pending = isContentDraftReview(run) && (mode === "card" || run.review_decision === "approved");
  return window.TinPageUrl[mode](run.page_url, run.id, {pending});
}

function bindPageUrls() {
  window.TinPageUrl?.bind(main, {
    api,
    onUpdate: (id, page) => {
      const run = state.runs.find((item) => item.id === id);
      if (run) run.page_url = page;
    },
  });
}

// The card leads with what the run produced; the workflow and the wait follow in plain words.
function decisionHeading(decision, run) {
  const output = decision.output_title || (run?.workflow_name === "project.task" ? run.task_title : "") || "";
  const waited = waitingLabel(decision.created_at);
  // "Social post batch · Sep 29" already names its workflow.
  const namesWorkflow = sameText(output, decision.workflow_title) || String(output).startsWith(`${decision.workflow_title} · `);
  return {
    title: output || decision.workflow_title || "Decision",
    subtitle: [
      output && !namesWorkflow ? decision.workflow_title : null,
      waited === "now" ? "Just arrived" : `Waiting ${waited}`,
      decision.kind === "output_conflict" ? "result saved" : null,
    ].filter(Boolean).join(" · "),
  };
}

function taskChangeLine(run) {
  const files = run?.task_diff?.files || [];
  if (!files.length) return "";
  if (files.length === 1) return `Edits ${files[0].path}.`;
  let shared = String(files[0].path || "").split("/").slice(0, -1);
  for (const file of files.slice(1)) {
    const parts = String(file.path || "").split("/");
    let index = 0;
    while (index < shared.length && shared[index] === parts[index]) index += 1;
    shared = shared.slice(0, index);
  }
  return `Edits ${files.length} files${shared.length ? ` in ${shared.join("/")}` : ""}.`;
}

// Older reviews saved a sentence that only restates the workflow; it never reaches the card.
const GENERIC_REVIEW_LINE = /^(?:[^.]*\bis ready for your review|Review the complete output before this workflow continues|Review the proposed project changes before they are applied)\.\s*/;

// The card body is prose only: one sentence on what the output is, or a few on what a
// task changes. Files and diffs stay behind the Open link.
function decisionBodyLine(decision, run, heading) {
  const isTask = run?.workflow_name === "project.task";
  const text = isTask
    ? String(run.task_summary || run.task_result || "").trim() || taskChangeLine(run) || "Finished without changing any files."
    : String(decision.explanation || "").replace(GENERIC_REVIEW_LINE, "").trim();
  // A sentence ends at punctuation followed by a space or the end, so "update.md" stays whole.
  const line = text.split(/(?<=[.!?])\s+/).filter(Boolean).slice(0, isTask ? 3 : 1).join(" ").trim();
  return [heading.title, heading.subtitle].some((text) => sameText(text, line)) ? "" : line;
}

function decisionDetailHtml(decision) {
  if (!decision) return "";
  const run = state.runs.find((item) => item.id === decision.run_id);
  const deliveryNote = decision.kind !== "output_conflict" && isContentDraftReview(run) && !connectedRepository()
    ? 'Approved drafts stay in Tin until GitHub is connected. <a href="/integrations" data-decision-connect-github>Connect GitHub</a>'
    : "";
  const consequence = String(decision.consequence || "").trim();
  const heading = decisionHeading(decision, run);
  const bodyLine = decisionBodyLine(decision, run, heading);
  const conflict = decision.kind === "output_conflict";
  // The footer holds only controls; what a decision does reads in the body.
  const bodyNote = [escapeHtml(consequence), conflict ? "" : escapeHtml(revisionNote(decision)), conflict ? "" : deliveryNote]
    .filter(Boolean).join(" ");
  return `<article class="decision-detail-card">
    <header>
      <span class="decision-workflow-mark">${escapeHtml((decision.workflow_title || "W").slice(0, 1))}</span>
      <span><strong>${escapeHtml(heading.title)}</strong><code title="${escapeHtml(`${decision.workflow_key} · ${shortRunId(decision.run_id)}`)}">${escapeHtml(heading.subtitle)}</code></span>
      <button class="open-button" type="button" data-decision-read="${escapeHtml(decision.id)}">Open</button>
    </header>
    <div class="decision-detail-body">
      ${!run ? '<p role="status">This decision’s run could not load. Tin will retry.</p>' : ""}
      ${bodyLine ? `<p class="decision-summary">${escapeHtml(bodyLine)}</p>` : ""}
      ${decision.kind !== "output_conflict" ? pageUrlLine(run) : ""}
      ${bodyNote ? `<p class="decision-note">${bodyNote}</p>` : ""}
    </div>
    <footer>
      ${conflict ? `<button class="compare-confirm" type="button" data-output-compare="${escapeHtml(decision.run_id)}">${decision.output_resolution?.state === "applying" ? "Check outcome" : "Compare"}</button>` : decisionApprovalHtml(decision, run)}
    </footer>
  </article>`;
}

// The badge already counts what waits; the heading only adds a deadline when one exists.
function decisionsPace() {
  const nearestDeadline = state.decisions
    .map((item) => item.deadline_at)
    .filter(Boolean)
    .sort()[0];
  return nearestDeadline ? `nearest deadline ${systemDateTime(nearestDeadline)}` : "";
}

// Older decisions were saved as "Review: <name>"; the list is all reviews, so the word adds nothing.
function decisionListTitle(item) {
  return String(item.title || "").replace(/^Review:\s*/, "");
}

const CHANGE_SOURCES = { audit: "Audit fix", planned: "Planned URL change", blog_index: "Blog index", feedback: "Copy fix", analytics: "Analytics" };

// What the change does, in one line: the audit's repair, the planned move, or the plan's summary.
function websiteChangeSummary(change) {
  const detail = change.detail || {};
  const planned = detail.planned;
  if (planned) {
    return change.kind === "redirect"
      ? `Redirect ${planned.from} to ${planned.to}.`
      : `Keep ${planned.from} out of search (noindex).`;
  }
  if (change.source === "blog_index") return detail.summary || `A blog index at ${detail.route || change.paths?.[0] || ""}.`;
  if (change.source === "feedback") return `${detail.summary || change.title} ${detail.people || 2} different people said it in public threads.`;
  if (change.source === "analytics") {
    if (change.kind === "remove") return "Tin takes its analytics line off every page, with its CSP entries and the reporter's wiring. Nothing else on the site changes.";
    if (change.kind === "replace") return "Tin swaps the analytics line on every page for this site's new one. Nothing else on the site changes.";
    return detail.reporter
      ? "Tin adds its analytics line to every page, and the reporter that counts crawlers and AI assistants that don't run scripts. Nothing else on the site changes."
      : "Tin adds its analytics line to every page. Nothing else on the site changes.";
  }
  const decided = detail.decision ? ` Decision: ${detail.decision}.` : "";
  return detail.change ? `Tin ${detail.change}.${decided}` : change.title;
}

// A copy fix shows the exact wording it changes and the public quotes behind it.
function websiteChangeEditsHtml(detail) {
  const edits = detail?.edits || [];
  const quotes = (detail?.quotes || []).filter((url) => /^https:\/\//.test(String(url)));
  if (!edits.length) return "";
  return `<ul class="website-change-edits" aria-label="Wording">${edits.map((edit) => `<li><code>${escapeHtml(edit.path)}</code><del>${escapeHtml(edit.before)}</del><ins>${escapeHtml(edit.after)}</ins></li>`).join("")}</ul>
      ${quotes.length ? `<ul class="website-change-quotes" aria-label="What people said">${quotes.map((url, index) => `<li><a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">Thread ${index + 1}</a></li>`).join("")}</ul>` : ""}`;
}

// Tin Analytics' change (Paper INST-2): the exact pieces the approval covers, one row each.
function analyticsPiecesHtml(change) {
  const detail = change.detail || {};
  const previous = detail.previous || {};
  const line = change.kind === "remove" ? previous.script : detail.script;
  const csp = Object.keys(detail.csp || {});
  const reporter = detail.reporter;
  const file = reporter ? String(reporter.url || "").split("/").pop() : "";
  const sha = reporter ? `${reporter.sha256.slice(0, 8)}…${reporter.sha256.slice(-10)}` : "";
  const piece = (label, main, meta, { code = false } = {}) => `<div class="website-change-piece">
      <span class="website-change-piece-label">${escapeHtml(label)}</span>
      <span class="website-change-piece-body">
        ${code ? `<code class="website-change-piece-code">${escapeHtml(main)}</code>` : `<span>${escapeHtml(main)}</span>`}
        <code>${escapeHtml(meta)}</code>
      </span>
    </div>`;
  const added = previous.new_files || [];
  return `<div class="website-change-pieces">
      ${piece("The line", line || "", change.kind === "remove" ? "taken out of every page" : change.kind === "replace" ? "in place of the line already on every page" : "in the head of the layout file every page uses", { code: true })}
      ${csp.length ? piece("CSP", `Tin's address in ${csp.join(" and ")}`, change.kind === "remove" ? "taken out wherever Tin added it" : "only where the site already sets a Content-Security-Policy") : ""}
      ${reporter ? piece("Reporter", `The ${reporter.label} reporter, ${reporter.where}`, `${file} version ${reporter.version} · sha256 ${sha}`) : ""}
      ${change.kind === "remove" && (previous.reporter || added.length) ? piece("Reporter", "Its wiring comes out; Tin can't delete files", `delete ${(added.length ? added : [previous.reporter.path]).join(", ")} yourself`) : ""}
    </div>`;
}

function analyticsChangeNote(change) {
  return change.kind === "remove"
    ? "Approving lets Tin take exactly these out and merge the pull request once your site's build and your repository's required checks pass. Any other edit waits for your review. Declining leaves them on your site, where they do nothing now that you stopped measuring."
    : "Approving lets Tin add exactly these to your repository and merge the pull request once your site's build and your repository's required checks pass. Any other edit waits for your review. Declining keeps them off your site; you can still paste the line yourself.";
}

function websiteChangeDetailHtml(item) {
  const change = item.change;
  const analytics = change.source === "analytics";
  const files = change.detail?.files || [];
  const paths = analytics ? [] : change.paths || [];
  return `<article class="decision-detail-card website-change-card" data-change-id="${escapeHtml(change.change_id)}">
    <header>
      <span class="decision-workflow-mark">W</span>
      <span><strong>${escapeHtml(change.title)}</strong><code title="${escapeHtml(change.change_id)}">${escapeHtml(`${CHANGE_SOURCES[change.source] || change.source} · ${change.kind}`)}</code></span>
    </header>
    <div class="decision-detail-body">
      <p class="decision-summary">${escapeHtml(websiteChangeSummary(change))}</p>
      ${paths.length ? `<ul class="website-change-paths" aria-label="Pages">${paths.map((path) => `<li><code>${escapeHtml(path)}</code></li>`).join("")}</ul>` : ""}
      ${websiteChangeEditsHtml(change.detail)}
      ${files.length ? `<ul class="website-change-files" aria-label="Files">${files.map((file) => `<li><code>${escapeHtml(file.path)}</code><span>${escapeHtml(file.action)}</span></li>`).join("")}</ul>` : ""}
      ${analytics ? analyticsPiecesHtml(change) : ""}
      ${change.protected ? `<p class="decision-note website-change-protected">Protected: ${escapeHtml(change.protected)} opens a pull request for you to merge, even when approved.</p>` : ""}
      <p class="decision-note">${escapeHtml(analytics ? analyticsChangeNote(change) : "Approving lets Tin publish it: Tin merges the pull request once your site's build and your repository's required checks pass. Declining keeps it off your site, and Tin won't propose it again.")}</p>
    </div>
    <footer>
      <button class="decision-discard" type="button" data-change-action="decline">Decline</button>
      <button class="decision-approval" type="button" data-change-action="approve">Approve</button>
    </footer>
  </article>`;
}

function judgmentCallDetailHtml(item) {
  const call = item.call;
  return `<article class="decision-detail-card judgment-call-card">
    <header>
      <span class="decision-workflow-mark">?</span>
      <span><strong>${escapeHtml(call.question)}</strong><code title="${escapeHtml(call.id)}">${escapeHtml(`Judgment call · ${CHANGE_SOURCES[call.source] || call.source}`)}</code></span>
    </header>
    <div class="decision-detail-body">
      ${call.finding?.issue ? `<p class="decision-summary">${escapeHtml(call.finding.issue)}</p>` : ""}
      <ul class="judgment-options" aria-label="Options">${(call.options || []).map((option) => `<li${option.value === call.suggestion ? ' class="is-suggested"' : ""}><strong>${escapeHtml(option.label)}</strong>${option.value === call.suggestion ? '<span class="judgment-suggested">Tin suggests</span>' : ""}</li>`).join("")}</ul>
      ${call.why ? `<p class="decision-note">${escapeHtml(call.why)}</p>` : ""}
      <p class="decision-note">Your coding agent answers this with the next website change run, and asks you when it is unsure.</p>
    </div>
  </article>`;
}

async function decideWebsiteChange(item, button) {
  const context = currentProjectContext();
  const action = button.dataset.changeAction;
  const buttons = [...main.querySelectorAll("[data-change-action]")];
  buttons.forEach((each) => { each.disabled = true; });
  try {
    const decided = await api(`/api/projects/${encodeURIComponent(context.projectId)}/website-changes/${encodeURIComponent(item.change.change_id)}/${action}`, {
      method: "POST",
      body: JSON.stringify({ request_id: window.crypto.randomUUID(), content_sha256: item.change.content_sha256 }),
    });
    if (!isCurrentProjectContext(context)) return;
    state.websiteChanges = state.websiteChanges.filter((change) => change.change_id !== item.change.change_id);
    state.decisionId = null;
    render();
    const started = decided?.next;
    showToast(action === "decline"
      ? "Declined. Tin won't make this change or propose it again."
      : item.change.source === "analytics" && started
        ? started.run_id
          ? "Approved. Tin is making the change; its card in Integrations shows the pull request."
          : `Approved, but Tin couldn't start the change: ${started.reason} Start it again from Tin Analytics in Integrations.`
      : item.change.protected
        ? "Approved. It touches a protected page, so its pull request waits for your merge."
        : "Approved. Tin publishes it with the next website change run.");
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    buttons.forEach((each) => { each.disabled = false; });
    showToast(`Could not record your decision: ${error.message}`);
  }
}

function renderDecisions() {
  disposeDocument();
  const decision = selectedDecision();
  if (decision && state.decisionId !== decision.id) state.decisionId = decision.id;
  const items = decisionItems();
  const detail = decision?.kind === "website_change" ? websiteChangeDetailHtml(decision)
    : decision?.kind === "judgment_call" ? judgmentCallDetailHtml(decision)
    : decision?.kind === "film" ? filmHtml(decision) : decisionDetailHtml(decision);
  main.innerHTML = `<section class="product-view decisions-view">
    <header class="decisions-header"><h1>Decisions</h1>${decisionsPace() ? `<code>${escapeHtml(decisionsPace())}</code>` : ""}</header>
    ${items.length ? `<div class="decisions-layout">
      <div class="decision-list">${decisionGroups(items).map(({ title, items: grouped }) => `<section class="decision-group" aria-label="${escapeHtml(title)}">
        <h2 class="decision-group-title">${escapeHtml(title)}<code>${grouped.length}</code></h2>
        ${grouped.map((item) => `<button class="decision-list-item ${item.id === decision.id ? "is-active" : ""}" type="button" data-decision-id="${escapeHtml(item.id)}">
        <span class="activity-marker is-needs-you" aria-hidden="true"></span>
        <span><strong>${escapeHtml(decisionListTitle(item))}</strong></span>
        <code>${escapeHtml(waitingLabel(item.created_at))}</code>
      </button>`).join("")}
      </section>`).join("")}</div>
      ${detail}
    </div>` : '<div class="decisions-empty"><strong>Nothing needs you.</strong><span>When a workflow needs review or an answer, it will appear here.</span><button class="button-secondary" type="button" data-open-system>Open System</button></div>'}
  </section>`;
  main.querySelectorAll("[data-decision-id]").forEach((button) => {
    button.addEventListener("click", () => {
      state.decisionId = button.dataset.decisionId;
      renderDecisions();
    });
  });
  main.querySelector("[data-open-system]")?.addEventListener("click", () => navigate("workflows"));
  main.querySelectorAll("[data-decision-read]").forEach((button) => {
    button.addEventListener("click", () => openDecisionReview(decision));
  });
  main.querySelectorAll("[data-apply-decision]").forEach((button) => {
    button.addEventListener("click", (event) => applyDecision(decision, event.currentTarget));
  });
  main.querySelector("[data-decision-discard]")?.addEventListener("click", (event) => discardDecision(decision, event.currentTarget));
  main.querySelector("[data-decision-connect-github]")?.addEventListener("click", (event) => {
    event.preventDefault();
    navigate("integrations");
  });
  main.querySelector("[data-output-compare]")?.addEventListener("click", () => openOutputComparison(decision.run_id, "decisions"));
  main.querySelectorAll("[data-change-action]").forEach((button) => {
    button.addEventListener("click", (event) => decideWebsiteChange(decision, event.currentTarget));
  });
  bindPageUrls();
  if (decision?.kind === "film") {
    bindFilm(decision);
    return;
  }
  if (decision?.run_id && supportsArticleFeedback(state.runs.find(run => run.id === decision.run_id) || {workflow_name: decision.workflow_key, review_required: true})) {
    state.documentCleanup = mountArticleFeedback(main.querySelector(".decision-detail-card"), decision.run_id);
  }
}

// A film the project's coding agent uploaded (films.py) waits as its version: directions to pick
// from (Paper PD-B: the recommendation at the size it will play, with why, the others in a strip
// below, a click brings one up) or a cut to watch. The decision goes on the version; the agent
// reads it back and uploads the next one.
const filmCards = new Map();

function filmCard(decision) {
  if (!filmCards.has(decision.id)) filmCards.set(decision.id, { urls: new Map(), selected: null, note: "" });
  return filmCards.get(decision.id);
}

function filmHeaderHtml(decision, what) {
  const { film } = decision;
  const waited = waitingLabel(decision.created_at);
  const subtitle = ["Film", what, waited === "now" ? "Just arrived" : `Waiting ${waited}`].join(" · ");
  return `<header>
      <span class="decision-workflow-mark">F</span>
      <span><strong>${escapeHtml(film.title)}</strong><code title="${escapeHtml(`films/${film.slug}.md · version ${film.version}`)}">${escapeHtml(subtitle)}</code></span>
      <button class="open-button" type="button" data-film-open>Open</button>
    </header>`;
}

function filmHtml(decision) {
  const { film } = decision;
  const card = filmCard(decision);
  const note = `<input class="film-direction-note" type="text" maxlength="2000" placeholder="${film.directions ? "A note for the film, optional" : "What to change"}" aria-label="${film.directions ? "A note for the film, optional" : "What to change"}" value="${escapeHtml(card.note)}" data-film-note>`;
  if (!film.directions) {
    return `<article class="decision-detail-card film-directions film-cut">
    ${filmHeaderHtml(decision, "Watch the film")}
    <div class="decision-detail-body">
      <video class="film-direction-still" data-film-video controls playsinline preload="metadata" aria-label="${escapeHtml(film.title)}"></video>
    </div>
    <footer>
      ${note}
      <button class="decision-discard" type="button" data-film-decide="discard">Discard</button>
      <button class="film-direction-others" type="button" data-film-decide="changes">Ask for changes</button>
      <button class="decision-approval" type="button" data-film-decide="approve">Approve film</button>
    </footer>
  </article>`;
  }
  const { directions } = film;
  const sketch = (n) => directions.sketches.find((item) => item.n === n);
  const chosen = sketch(card.selected) || sketch(directions.recommended) || directions.sketches[0];
  const recommended = chosen.n === directions.recommended;
  const line = recommended ? directions.why || chosen.about : chosen.about;
  const strip = directions.sketches.filter((item) => item.n !== chosen.n);
  return `<article class="decision-detail-card film-directions">
    ${filmHeaderHtml(decision, "Pick a direction")}
    <div class="decision-detail-body">
      <img class="film-direction-still" data-film-still="${chosen.n}" alt="${escapeHtml(chosen.name)}">
      <div class="film-direction-reason">
        <p class="film-direction-name"><strong>${escapeHtml(chosen.name)}</strong>${recommended ? "<span>Recommended</span>" : ""}</p>
        ${line ? `<p>${escapeHtml(line)}</p>` : ""}
      </div>
      <div class="film-direction-strip">${strip.map((item) => `<button type="button" data-film-direction="${item.n}">
        <img data-film-still="${item.n}" alt="">
        <span>${escapeHtml(item.name)}</span>
      </button>`).join("")}</div>
    </div>
    <footer>
      ${note}
      <button class="decision-discard" type="button" data-film-decide="discard">Discard</button>
      <button class="film-direction-others" type="button" data-film-decide="others">Try other directions</button>
      <button class="decision-approval" type="button" data-film-decide="pick" data-film-pick="${chosen.n}">Build ${escapeHtml(chosen.name)}</button>
    </footer>
  </article>`;
}

function bindFilm(decision) {
  const element = main.querySelector(".film-directions");
  if (!element) return;
  const { film } = decision;
  const card = filmCard(decision);
  const load = bundleAssetLoader(film.revision);
  // Each file once, as a blob the card keeps until the decision is made.
  const show = (key, path, type, apply) => {
    if (card.urls.has(key)) return apply(card.urls.get(key));
    if (!load || !path) return;
    load(path)
      .then((bytes) => {
        const url = URL.createObjectURL(new Blob([bytes], { type }));
        card.urls.set(key, url);
        apply(url);
      })
      .catch(() => element.classList.add("is-missing"));
  };
  const imageType = (path) => (/\.png$/i.test(path) ? "image/png" : "image/jpeg");
  element.querySelectorAll("[data-film-still]").forEach((image) => {
    const sketch = film.directions?.sketches.find((item) => item.n === Number(image.dataset.filmStill));
    if (sketch) show(`still:${sketch.n}`, sketch.still, imageType(sketch.still), (url) => { image.src = url; });
  });
  const video = element.querySelector("[data-film-video]");
  if (video) {
    if (film.film.poster) show("poster", film.film.poster, imageType(film.film.poster), (url) => { video.poster = url; });
    show("video", film.film.video, "video/mp4", (url) => { video.src = url; });
  }
  element.querySelectorAll("[data-film-direction]").forEach((button) => {
    button.addEventListener("click", () => {
      card.selected = Number(button.dataset.filmDirection);
      renderDecisions();
    });
  });
  const note = element.querySelector("[data-film-note]");
  note?.addEventListener("input", () => { card.note = note.value; });
  element.querySelector("[data-film-open]")?.addEventListener("click", () => openProjectFile(`films/${film.slug}.md`, film.revision));
  element.querySelectorAll("[data-film-decide]").forEach((button) => {
    button.addEventListener("click", (event) => decideFilm(decision, event.currentTarget));
  });
}

async function decideFilm(decision, button) {
  const context = currentProjectContext();
  const { film } = decision;
  const card = filmCard(decision);
  const choice = button.dataset.filmDecide;
  const direction = choice === "pick" ? Number(button.dataset.filmPick) : null;
  if (choice === "changes" && !card.note.trim()) {
    showToast("Say what to change first.");
    main.querySelector("[data-film-note]")?.focus();
    return;
  }
  const actions = [...main.querySelectorAll(".film-directions footer button")];
  actions.forEach((item) => { item.disabled = true; });
  try {
    await api(`/api/projects/${encodeURIComponent(context.projectId)}/films/${encodeURIComponent(film.slug)}/versions/${film.version}/decision`, {
      method: "POST",
      body: JSON.stringify({ decision: choice, direction, note: card.note }),
    });
    if (!isCurrentProjectContext(context)) return;
    state.films = state.films.filter((item) => !(item.slug === film.slug && item.version === film.version));
    card.urls.forEach((url) => URL.revokeObjectURL(url));
    filmCards.delete(decision.id);
    state.decisionId = null;
    render();
    const name = direction ? film.directions.sketches.find((item) => item.n === direction)?.name : "";
    showToast({
      pick: `Picked ${name}. Your coding agent builds it next.`,
      others: "Your coding agent sketches other directions next.",
      changes: "Your coding agent makes the changes next.",
      approve: "Film approved. It's in Files.",
      discard: "Film dropped.",
    }[choice]);
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    actions.forEach((item) => { item.disabled = false; });
    showToast(`Could not save that: ${error.message}`);
    if (button?.isConnected) button.focus();
  }
}

function openDecisionReview(decision) {
  if (decision.kind === "output_conflict") {
    const event = state.activity.find((item) => item.run_id === decision.run_id);
    state.activityFilter = "all";
    if (event) state.expandedRun = { runId: decision.run_id, eventId: event.id };
    navigate("activity");
    return;
  }
  const run = state.runs.find((item) => item.id === decision.run_id);
  if (run?.workflow_name === "project.task") {
    openTask(run.id);
    return;
  }
  // The card opens its first output; the reader links any related documents.
  const item = decision.items?.[0];
  if (item?.file && item?.revision && item.file !== run?.artifact_path) {
    openProjectFile(item.file, item.revision, decision.run_id);
    return;
  }
  openRunArtifact(decision.run_id, "decisions");
}

async function applyDecision(decision, button) {
  const context = currentProjectContext();
  const originalLabel = button.textContent;
  const delivery = button.dataset.delivery || null;
  const remember = Boolean(delivery && main.querySelector("[data-decision-remember]")?.checked);
  const siblings = [...main.querySelectorAll("[data-apply-decision], [data-decision-discard]")].filter((item) => item !== button);
  siblings.forEach((item) => { item.disabled = true; });
  button.disabled = true;
  button.textContent = "Applying";
  try {
    const run = await api(`/api/decisions/${encodeURIComponent(decision.id)}/apply`, {
      method: "POST",
      body: JSON.stringify({
        action: "approve",
        review_token: window.TinWorkflowReview?.token(context.projectId, decision.run_id) || null,
        ...(delivery ? { delivery, remember } : {}),
      }),
    });
    if (!isCurrentProjectContext(context)) return;
    upsertRun(run);
    state.decisions = state.decisions.filter((item) => item.id !== decision.id);
    state.decisionId = state.decisions[0]?.id || null;
    render();
    showToast(deliveryToast(delivery, "Decision applied.", button.dataset.adapted === "true"));
    schedulePolling({ immediate: true });
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    siblings.forEach((item) => { item.disabled = false; });
    button.disabled = false;
    button.textContent = originalLabel;
    showToast(`Could not apply decision: ${error.message}`);
    // A proposal revised after the card opened asks again: reload it with its new version.
    if (isProposal(decision) && state.view === "decisions") {
      schedulePolling({ immediate: true });
      renderDecisions();
    }
  }
}

// Discarding ends what is waiting without using it: a draft or proposal ends as declined and stays
// in Files, and a task stops without applying its changes. Drafts ask once first.
function discardToast(decision) {
  if (isProposal(decision)) return "Proposal discarded. The current guide is unchanged.";
  if (decision.workflow_key === "project.task") return "Task stopped. Its changes were not applied.";
  return "Discarded. It stays in Files, and nothing was published.";
}

async function discardDecision(decision, button) {
  const run = state.runs.find((item) => item.id === decision.run_id);
  if (isContentDraftReview(run) && !window.confirm("Discard this draft? It stays in Files, and nothing is published.")) return;
  const context = currentProjectContext();
  const actions = [...main.querySelectorAll("[data-apply-decision], [data-decision-discard]")];
  const disabled = actions.map((item) => item.disabled);
  actions.forEach((item) => { item.disabled = true; });
  try {
    const result = await api(`/api/decisions/${encodeURIComponent(decision.id)}/apply`, {
      method: "POST",
      body: JSON.stringify({ action: "decline" }),
    });
    if (!isCurrentProjectContext(context)) return;
    upsertRun(result);
    state.decisions = state.decisions.filter((item) => item.id !== decision.id);
    state.decisionId = state.decisions[0]?.id || null;
    render();
    showToast(discardToast(decision));
    schedulePolling({ immediate: true });
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    actions.forEach((item, index) => { item.disabled = disabled[index]; });
    showToast(`Could not discard: ${error.message}`);
  }
}

function deliveryToast(delivery, fallback, adapted = false) {
  if (adapted) return "Approved. Tin is adapting the page to your site.";
  if (delivery === "github_commit") return "Draft approved. Publishing it to the repository now.";
  if (delivery === "github_pr") return "Draft approved. GitHub PR delivery will follow; nothing is merged.";
  if (delivery === "none") return "Draft kept in Tin. Nothing was published.";
  return fallback;
}

function renderActivity() {
  const events = state.activity.filter((event) => {
    const kind = activityKind(event);
    return state.activityFilter === "all" || state.activityFilter === kind;
  });
  const groups = groupActivityByDay(events);
  main.innerHTML = `<section class="activity-view">
    <header class="activity-header">
      <h1>Activity</h1>
      <div class="activity-filters" aria-label="Activity filters">
        ${activityFilterButton("all", "All")}
        ${activityFilterButton("runs", "Runs")}
        ${activityFilterButton("needs_you", "Needs you")}
        ${activityFilterButton("your_edits", "Your edits")}
      </div>
      <span class="activity-header-spacer"></span>
      <span class="activity-live"><span aria-hidden="true"></span>live · tailing runs</span>
    </header>
    ${groups.length ? `<div class="activity-ledger">${groups.map(activityGroup).join("")}</div>` : '<p class="activity-empty">Nothing recorded yet — the first runs will land here.</p>'}
    ${state.activity.length ? `<p class="activity-boundary">${state.activityLoading ? "loading earlier activity…" : state.activityHasMore ? "scroll for earlier activity" : "beginning of recorded activity"}</p>` : ""}
  </section>`;

  document.querySelectorAll("[data-activity-filter]").forEach((button) => {
    button.addEventListener("click", () => {
      state.activityFilter = button.dataset.activityFilter;
      renderActivity();
    });
  });
  bindRunDetailControls(main);
  bindActivityControls(main, "activity");
}

function bindActivityControls(root, returnView) {
  root.querySelectorAll("[data-current-output]").forEach((button) => {
    button.addEventListener("click", () => openCurrentComparisonFile(button.dataset.currentOutput));
  });
  root.querySelectorAll("[data-activity-artifact]").forEach((button) => {
    button.addEventListener("click", () => {
      openRunArtifact(button.dataset.activityArtifact, returnView);
    });
  });
  root.querySelectorAll("[data-activity-task]").forEach((button) => {
    button.addEventListener("click", () => openTask(button.dataset.activityTask));
  });
}

function activityFilterButton(filter, label) {
  const active = state.activityFilter === filter;
  return `<button class="activity-filter ${active ? "is-active" : ""}" type="button" data-activity-filter="${filter}" aria-pressed="${active}">${escapeHtml(label)}</button>`;
}

function groupActivityByDay(events) {
  const groups = [];
  for (const event of events) {
    const key = dayKey(event.created_at);
    let group = groups.at(-1);
    if (!group || group.key !== key) {
      group = { key, label: dayLabel(event.created_at), events: [] };
      groups.push(group);
    }
    group.events.push(event);
  }
  return groups;
}

function activityGroup(group) {
  return `<section class="activity-day">
    <h2>${escapeHtml(group.label)}</h2>
    <div class="activity-day-rows">${group.events.map(activityItem).join("")}</div>
  </section>`;
}

function activityKind(event) {
  const declared = String(event.details?.kind || "");
  if (["runs", "needs_you", "your_edits"].includes(declared)) return declared;
  const type = String(event.event_type || "").toLowerCase();
  if (/(needs_you|review|approval|decision)/.test(type)) return "needs_you";
  if (/(founder|user|manual|edited|config|chat_steer)/.test(type)) return "your_edits";
  return "runs";
}

// Events no workflow wrote are named by where they came from.
function activitySource(event) {
  const type = String(event.event_type || "");
  if (type.startsWith("integration_")) return "Integrations";
  if (type.startsWith("project_files_")) return "Files";
  return "Project";
}

function activityStatus(event) {
  const type = String(event.event_type || "").toLowerCase();
  const status = String(event.details?.status || "").toLowerCase();
  if (status === "failed" || /(failed|failure|error)/.test(type)) return "failed";
  if (activityKind(event) === "needs_you") return "needs-you";
  if (activityKind(event) === "your_edits") return "founder";
  return "completed";
}

function activityAction(event) {
  if (["procedure_output_applied", "procedure_output_kept"].includes(event.event_type) && event.details?.path) {
    return `<button class="open-button" type="button" data-current-output="${escapeHtml(event.details.path)}" title="${escapeHtml(event.details.path)}">Open</button>`;
  }
  const externalUrl = safeHttpsUrl(event.details?.external_url);
  if (externalUrl) {
    const label = String(event.details?.external_label || "Open");
    return `<a href="${escapeHtml(externalUrl)}" target="_blank" rel="noopener noreferrer">${escapeHtml(label)} →</a>`;
  }
  const run = state.runs.find((item) => item.id === event.run_id);
  if (!run) return "";
  const target = runOpenTarget(run);
  if (target === "task") {
    return `<button class="open-button" type="button" data-activity-task="${escapeHtml(run.id)}">Open</button>`;
  }
  if (target === "retained") {
    return `<button type="button" data-activity-artifact="${escapeHtml(run.id)}">${retainedOutputLabel(run)} →</button>`;
  }
  if (target === "details") {
    return `<button class="open-button" type="button" data-observe-run="${escapeHtml(run.id)}" data-observe-event="${escapeHtml(event.id)}">Open</button>`;
  }
  return `<button class="open-button" type="button" data-activity-artifact="${escapeHtml(run.id)}" title="${escapeHtml(run.artifact_path)}">Open</button>`;
}

// What Open does for a run, shared by Activity rows and the Workflows tab's last-run link.
function runOpenTarget(run) {
  if (run.workflow_name === "project.task" && run.task_diff?.files?.length) return "task";
  if (run.retained_output && !run.canonical_commit_sha) return "retained";
  if (!availableRunOutput(run)) return "details";
  return "artifact";
}

// The Workflows tab's "Last run" link opens the run as Activity's Open button would. The run
// may be older than the recent runs the dashboard holds, so it is fetched when missing. A run
// without output expands its details in Activity, where they render.
async function openTemplateLastRun(runId) {
  let run = state.runs.find((item) => item.id === runId);
  if (!run) {
    try {
      run = await api(`/api/workflows/runs/${encodeURIComponent(runId)}`);
    } catch (error) {
      showToast(error.message);
      return;
    }
    if (!state.runs.some((item) => item.id === runId)) state.runs.push(run);
  }
  const target = runOpenTarget(run);
  if (target === "task") { openTask(run.id); return; }
  if (target !== "details") { openRunArtifact(run.id, "workflows"); return; }
  const event = state.activity.find((item) => item.run_id === run.id);
  if (!event) { openRunArtifact(run.id, "workflows"); return; }
  state.workflowSection = "activity";
  state.workflowEditor = null;
  state.expandedRun = null;
  await toggleRunDetails(run.id, event.id);
}

function safeHttpsUrl(value) {
  if (typeof value !== "string" || !value) return "";
  try {
    const parsed = new URL(value);
    return parsed.protocol === "https:" ? parsed.href : "";
  } catch (_error) {
    return "";
  }
}

function activityItem(event) {
  const status = activityStatus(event);
  const workflow = event.workflow_title || event.workflow_key || activitySource(event);
  const workflowHint = event.workflow_key && event.workflow_key !== workflow
    ? `${workflow} (${event.workflow_key})`
    : workflow;
  const runRef = event.run_id ? shortRunId(event.run_id) : String(event.details?.ref || "record");
  const plainSummary = event.summary || humanize(event.event_type);
  const startedBy = event.run_id ? systemStartedBy({
    trigger_source: event.details?.trigger_source,
    trigger_client: event.details?.trigger_client,
  }) : null;
  // A teammate's personal run says whose LinkedIn it used, where the start's source sits.
  const from = event.teammate ? `From ${event.teammate}’s LinkedIn` : startedBy && humanize(startedBy);
  const summary = from
    ? `${plainSummary.replace(/[.\s]+$/, "")}. ${from}.`
    : plainSummary;
  const run = event.run_id ? state.runs.find((item) => item.id === event.run_id) : null;
  const expanded = run && state.expandedRun?.runId === run.id && state.expandedRun?.eventId === event.id;
  return `<div class="activity-ledger-entry ${expanded ? "is-open" : ""}">
    <article class="activity-ledger-row is-${status}">
      <time datetime="${escapeHtml(event.created_at)}">${escapeHtml(ledgerTime(event.created_at))}</time>
      <span class="activity-marker is-${status}" aria-label="${escapeHtml(status.replaceAll("-", " "))}">${status === "failed" ? "×" : ""}</span>
      <span class="activity-workflow" title="${escapeHtml(workflowHint)}">${escapeHtml(workflow)}</span>
      <p>${escapeHtml(summary)}</p>
      <span class="activity-action">${activityAction(event)}</span>
      ${run
        ? `<button class="activity-ref" type="button" data-observe-run="${escapeHtml(run.id)}" data-observe-event="${escapeHtml(event.id)}" aria-label="${expanded ? "Close" : "Open"} run details">${escapeHtml(runRef)}</button>`
        : `<code class="activity-ref">${escapeHtml(runRef)}</code>`}
    </article>
    ${expanded ? systemRunDetailHtml(run) : ""}
  </div>`;
}

function shortRevision(revision) {
  return String(revision || "").slice(0, 7);
}

function projectFileType(path) {
  const filename = String(path).split("/").at(-1) || path;
  if (filename === "SKILL.md") return "skill";
  const extension = filename.includes(".") ? filename.split(".").at(-1).toLowerCase() : "";
  const labels = {
    md: "markdown",
    markdown: "markdown",
    mmd: "mermaid",
    json: "json",
    js: "javascript",
    ts: "typescript",
    py: "python",
    css: "css",
    html: "html",
    txt: "text",
    yaml: "yaml",
    yml: "yaml",
    xml: "xml",
    toml: "toml",
    csv: "csv",
    tsv: "tsv",
    pdf: "pdf",
  };
  if (labels[extension]) return labels[extension];
  const mediaType = MEDIA_FILE_TYPES[extension];
  if (mediaType?.startsWith("image/")) return `${extension} image`;
  if (mediaType?.startsWith("video/")) return `${extension} video`;
  if (mediaType?.startsWith("audio/")) return `${extension} audio`;
  return extension || "file";
}

function projectFileIcon(path, folder = false, open = false) {
  let symbol = folder ? (open ? "tin-folder-open" : "tin-folder") : "tin-file";
  if (!folder && String(path).split("/").at(-1) === "SKILL.md") symbol = "tin-skill";
  else if (!folder && ["md", "markdown", "mmd"].includes(String(path).split(".").at(-1)?.toLowerCase())) symbol = "tin-markdown";
  else if (!folder && String(path).split(".").at(-1)?.toLowerCase() === "json") symbol = "tin-json";
  return `<svg class="project-file-icon" aria-hidden="true" viewBox="0 0 16 16"><use href="#${symbol}"></use></svg>`;
}

function projectDirectoryEntries(paths, directory = "") {
  const prefix = directory ? `${directory.replace(/\/$/, "")}/` : "";
  const folders = new Map();
  const files = [];
  for (const path of paths) {
    if (!path.startsWith(prefix)) continue;
    const remainder = path.slice(prefix.length);
    if (!remainder) continue;
    const slash = remainder.indexOf("/");
    if (slash < 0) {
      files.push({ kind: "file", name: remainder, path });
      continue;
    }
    const name = remainder.slice(0, slash);
    const folderPath = `${prefix}${name}`;
    if (!folders.has(folderPath)) folders.set(folderPath, { kind: "directory", name, path: folderPath });
  }
  return [
    ...[...folders.values()].sort((left, right) => left.name.localeCompare(right.name)),
    ...files.sort((left, right) => left.name.localeCompare(right.name)),
  ];
}

function projectDirectoryCount(path, paths = state.filesSnapshot?.files.map((item) => item.path) || []) {
  return projectDirectoryEntries(paths, String(path).replace(/\/$/, "")).length;
}

function projectDirectoryCountLabel(path, paths) {
  const count = projectDirectoryCount(path, paths);
  return `${count} item${count === 1 ? "" : "s"}`;
}

function projectFileModified(path) {
  const raw = state.filesByPath.get(path)?.modified_at;
  const date = raw ? new Date(raw) : null;
  if (!date || Number.isNaN(date.getTime())) return { text: "—", title: "Last modified date unavailable" };
  return {
    text: documentDate(date),
    title: `Last modified ${date.toLocaleString(undefined, { dateStyle: "full", timeStyle: "long" })}`,
  };
}

function projectFileMetadataHtml(path) {
  const modified = projectFileModified(path);
  return `<span class="file-modified" title="${escapeHtml(modified.title)}" aria-label="${escapeHtml(modified.title)}">${escapeHtml(modified.text)}</span><span class="file-type">${escapeHtml(projectFileType(path))}</span>`;
}

function projectFileTreeUnsafeCss() {
  const colorScheme = document.documentElement.dataset.theme === "dark" ? "dark" : "light";
  return `
    :host { color-scheme: ${colorScheme}; }
    [data-file-tree-virtualized-scroll="true"] { padding-inline: 0; }
    [data-type="item"] {
      box-sizing: border-box;
      margin: 0;
      padding-inline: 0 8px;
      border-radius: 0;
      border-top: 1px solid rgb(var(--ink-rgb) / 6%);
    }
    [data-type="item"][aria-level="1"] { border-top-color: rgb(var(--ink-rgb) / 8%); }
    [data-type="item"]:focus-visible:before,
    [data-type="item"][data-item-focused="true"]:before { display: none; }
    [data-item-section="spacing-item"] { opacity: 0 !important; }
    [data-item-section="icon"] { width: 38px; min-width: 38px; }
    [data-item-type="file"] > [data-item-section="icon"] { justify-content: flex-end; }
    [data-item-type="folder"] > [data-item-section="icon"] {
      justify-content: flex-start;
      gap: 8px;
    }
    [data-item-type="folder"] > [data-item-section="icon"] > svg { transform: none; }
    [data-item-type="folder"][aria-expanded="true"] { --tin-tree-open: 1; }
    [data-item-type="folder"] > [data-item-section="content"] {
      display: flex;
      align-items: center;
    }
    [data-item-type="folder"] > [data-item-section="content"]:after {
      content: "/";
      flex: 0 0 auto;
    }
    [data-item-section="decoration"] {
      flex: 0 0 204px;
      width: 204px;
      margin-left: auto;
      font-size: 11px;
    }
  `;
}

function mountProjectFileTree() {
  const mount = document.querySelector("#project-file-tree");
  if (!mount || !state.filesSnapshot) return;
  if (!window.TinFilesTree) {
    mount.innerHTML = '<p class="files-empty">Tin could not load the project tree.</p>';
    return;
  }
  const paths = state.filesSnapshot.files.map((item) => item.path);
  const preparedInput = window.TinFilesTree.prepareFileTreeInput(paths, {
    flattenEmptyDirectories: true,
  });
  const tree = new window.TinFilesTree.FileTree({
    preparedInput,
    flattenEmptyDirectories: true,
    initialExpansion: 1,
    itemHeight: 40,
    dragAndDrop: false,
    renaming: false,
    fileTreeSearchMode: "hide-non-matches",
    icons: {
      set: "none",
      colored: false,
      spriteSheet: TIN_FILE_ICON_SPRITE,
      remap: {
        "file-tree-icon-file": "tin-file",
        "file-tree-icon-chevron": { name: "tin-tree-folder", width: 38, height: 16, viewBox: "0 0 38 16" },
      },
      byFileExtension: { md: "tin-markdown", markdown: "tin-markdown", json: "tin-json" },
      byFileName: { "SKILL.md": "tin-skill" },
    },
    onSelectionChange: (selectedPaths) => {
      const path = selectedPaths.at(-1);
      if (!path || tree.getItem(path)?.isDirectory()) return;
      openProjectFile(path, state.filesSnapshot.revision);
    },
    renderRowDecoration: ({ item }) => {
      if (item.kind !== "directory") {
        const modified = projectFileModified(item.path);
        return { text: `${modified.text} · ${projectFileType(item.path)}`, title: modified.title };
      }
      return { text: projectDirectoryCountLabel(item.path, paths) };
    },
    unsafeCSS: projectFileTreeUnsafeCss(),
  });
  tree.render({ containerWrapper: mount });
  let resizeActive = true;
  const resize = () => {
    if (!resizeActive) return;
    mount.style.height = `${Math.min(640, Math.max(80, tree.getVisibleCount() * 40 + 2))}px`;
  };
  resize();
  const unsubscribeResize = tree.subscribe(() => window.requestAnimationFrame(resize));
  state.filesTreeSubscription = () => {
    resizeActive = false;
    unsubscribeResize();
  };
  const container = tree.getFileTreeContainer();
  if (container) {
    const styles = {
      ...window.TinFilesTree.themeToTreeStyles(tinFilesTheme()),
      width: "100%",
      height: "100%",
      background: "var(--paper-bg)",
      border: "0",
      fontFamily: '"Geist Mono", "SFMono-Regular", Consolas, monospace',
      "--trees-bg-override": "var(--paper-bg)",
      "--trees-bg-muted-override": "var(--tree-hover)",
      "--trees-selected-bg-override": "var(--tree-active)",
      "--trees-selected-fg-override": "var(--ink)",
      "--trees-fg-override": "var(--ink)",
      "--trees-fg-muted-override": "var(--ink-muted)",
      "--trees-border-color-override": "var(--tree-border)",
      "--trees-focus-ring-width-override": "0px",
      "--trees-font-family-override": '"Geist Mono", "SFMono-Regular", Consolas, monospace',
      "--trees-font-size-override": "13px",
      "--trees-item-height": "40px",
      "--trees-item-padding-x-override": "0px",
      "--trees-item-margin-x-override": "0px",
      "--trees-item-row-gap-override": "8px",
      "--trees-level-gap-override": "12px",
      "--trees-padding-inline-override": "0px",
    };
    Object.entries(styles).forEach(([name, value]) => container.style.setProperty(name, value));
  }
  state.filesTree = tree;
  revealFilesDirectory(tree, state.filesDirectory);
}

// Files opened from a folder in a file's path: expand that folder and its parents, select it
// and scroll to it. A folder that no longer exists leaves the tree as it is.
function revealFilesDirectory(tree, directory) {
  const segments = String(directory || "").split("/").filter(Boolean);
  if (!segments.length) return;
  segments.forEach((_segment, index) => {
    const item = tree.getItem(`${segments.slice(0, index + 1).join("/")}/`);
    if (item?.isDirectory() && !item.isExpanded()) item.expand();
  });
  const folder = tree.getItem(`${segments.join("/")}/`);
  if (!folder) return;
  folder.select();
  tree.scrollToPath(folder.getPath(), { focus: false, offset: "nearest" });
}

function disposeFilesTree() {
  state.filesTreeSubscription?.();
  state.filesTreeSubscription = null;
  state.filesTree?.cleanUp();
  state.filesTree = null;
}

function highlightFileMatch(filename, query) {
  const source = String(filename);
  const index = source.toLowerCase().indexOf(String(query).toLowerCase());
  if (index < 0) return escapeHtml(source);
  return `${escapeHtml(source.slice(0, index))}<mark>${escapeHtml(source.slice(index, index + query.length))}</mark>${escapeHtml(source.slice(index + query.length))}`;
}

function filesSearchResults(paths, query) {
  let matches = paths.filter((path) => path.toLowerCase().includes(query.toLowerCase()));
  if (state.filesTree) {
    state.filesTree.setSearch(query || null);
    const libraryMatches = new Set(state.filesTree.getSearchMatchingPaths());
    matches = matches.filter((path) => libraryMatches.has(path));
  }
  matches.sort((left, right) => left.localeCompare(right));
  if (!matches.length) return '<p class="files-empty">No project files match that search.</p>';
  return `<p class="files-match-count">${matches.length} match${matches.length === 1 ? "" : "es"} · paths only</p>
    <div class="files-search-ledger">${matches.map((path) => {
      const parts = path.split("/");
      const filename = parts.pop();
      return `<button type="button" data-project-file="${escapeHtml(path)}">
        <span>${projectFileIcon(path)}<strong>${highlightFileMatch(filename, query)}</strong></span>
        <code>${escapeHtml(parts.length ? `${parts.join("/")}/` : "Project /")}</code>
        <small class="file-metadata">${projectFileMetadataHtml(path)}</small>
      </button>`;
    }).join("")}</div>`;
}

function filesBreadcrumb(directory, { root = true } = {}) {
  const segments = directory ? directory.split("/").filter(Boolean) : [];
  const crumbs = root ? ['<button type="button" data-files-directory="">Project</button>'] : [];
  segments.forEach((segment, index) => {
    const path = segments.slice(0, index + 1).join("/");
    crumbs.push(`${crumbs.length ? "<span>/</span>" : ""}<button type="button" data-files-directory="${escapeHtml(path)}">${escapeHtml(segment)}</button>`);
  });
  return crumbs.join("");
}

// An open file's path: each folder opens that folder in Files, and the file name stays text.
// A file opened from a comparison may not exist in the project, so its path stays plain.
function projectFilePathHtml(route) {
  if (route.compareRun) return escapeHtml(route.path);
  const segments = String(route.path).split("/");
  const name = segments.pop();
  const folders = filesBreadcrumb(segments.join("/"), { root: false });
  return `${folders}${folders ? "<span>/</span>" : ""}<span aria-current="page">${escapeHtml(name)}</span>`;
}

function projectFilePathElement(route, className = "project-file-path") {
  const path = document.createElement("nav");
  path.className = className;
  path.setAttribute("aria-label", "File path");
  path.title = route.path;
  path.innerHTML = projectFilePathHtml(route);
  bindFilesDirectoryLinks(path);
  return path;
}

function bindFilesDirectoryLinks(root) {
  root?.querySelectorAll("[data-files-directory]").forEach((button) => {
    button.addEventListener("click", () => openFilesDirectory(button.dataset.filesDirectory));
  });
}

function openFilesDirectory(directory) {
  state.filesDirectory = directory;
  state.filesSearch = "";
  navigate("files");
}

function filesDrillName(entry) {
  const name = String(entry.name);
  if (entry.kind === "directory") {
    return `<span class="files-drill-name" title="${escapeHtml(name)}/"><span>${escapeHtml(name)}</span><b>/</b></span>`;
  }
  const dot = name.lastIndexOf(".");
  const hasExtension = dot > 0;
  const tailLength = hasExtension ? name.length - dot : Math.min(8, Math.floor(name.length / 2));
  const splitAt = Math.max(1, name.length - tailLength);
  return `<span class="files-drill-name" title="${escapeHtml(name)}"><span>${escapeHtml(name.slice(0, splitAt))}</span><b>${escapeHtml(name.slice(splitAt))}</b></span>`;
}

function renderFilesDrilldown() {
  const container = document.querySelector("#files-mobile-drill");
  if (!container || !state.filesSnapshot) return;
  const paths = state.filesSnapshot.files.map((item) => item.path);
  const entries = projectDirectoryEntries(paths, state.filesDirectory);
  container.innerHTML = `<nav class="files-breadcrumb" aria-label="Project path">${filesBreadcrumb(state.filesDirectory)}</nav>
    <div class="files-drill-rows">${entries.map((entry) => `<button type="button" ${entry.kind === "directory" ? `data-files-directory="${escapeHtml(entry.path)}"` : `data-project-file="${escapeHtml(entry.path)}"`}>
      ${projectFileIcon(entry.path, entry.kind === "directory")}
      ${filesDrillName(entry)}
      <small class="file-metadata">${entry.kind === "directory" ? projectDirectoryCountLabel(entry.path, paths) : projectFileMetadataHtml(entry.path)}</small>
    </button>`).join("")}</div>`;
  bindProjectFileLinks(container);
  container.querySelectorAll("[data-files-directory]").forEach((button) => {
    button.addEventListener("click", () => {
      state.filesDirectory = button.dataset.filesDirectory;
      renderFilesDrilldown();
    });
  });
}

function bindProjectFileLinks(root = document) {
  root.querySelectorAll("[data-project-file]").forEach((button) => {
    button.addEventListener("click", () => {
      if (!state.filesSnapshot) return;
      openProjectFile(button.dataset.projectFile, state.filesSnapshot.revision);
    });
  });
}

function updateFilesSearch() {
  if (!state.filesSnapshot) return;
  const query = state.filesSearch.trim();
  const treeRegion = document.querySelector("#files-tree-region");
  const drill = document.querySelector("#files-mobile-drill");
  const results = document.querySelector("#files-search-results");
  if (!treeRegion || !drill || !results) return;
  treeRegion.hidden = Boolean(query);
  drill.hidden = Boolean(query);
  results.hidden = !query;
  if (!query) {
    state.filesTree?.setSearch(null);
    renderFilesDrilldown();
    return;
  }
  results.innerHTML = filesSearchResults(
    state.filesSnapshot.files.map((item) => item.path),
    query,
  );
  bindProjectFileLinks(results);
}

function filesProposedTask() {
  return state.runs.find(
    (run) =>
      run.workflow_name === "project.task" &&
      run.status === "needs_input" &&
      run.task_phase === "review" &&
      run.task_has_changes === true,
  );
}

function renderFiles() {
  if (!state.filesSnapshot) {
    if (state.filesError) {
      main.innerHTML = `<div class="view-error"><div><strong>Tin could not load project files.</strong>${escapeHtml(state.filesError.message)}<button class="button-secondary" type="button" data-retry-files>Retry</button></div></div>`;
      document.querySelector("[data-retry-files]")?.addEventListener("click", () => loadProjectFiles());
      return;
    }
    main.innerHTML = '<div class="view-loading">Loading project files…</div>';
    if (!state.filesLoading) loadProjectFiles();
    return;
  }
  const paths = state.filesSnapshot.files.map((item) => item.path);
  const proposedTask = filesProposedTask();
  main.innerHTML = `<section class="product-view files-view">
    ${TIN_FILE_ICON_SPRITE}
    <div class="files-grid">
      <div class="files-primary">
        <header class="files-header">
          <h1>Files</h1>
          <label class="search-field files-search-field">
            <svg aria-hidden="true" viewBox="0 0 13 13"><circle cx="5.5" cy="5.5" r="4"/><path d="m8.5 8.5 3.5 3.5"/></svg>
            <input id="files-search" type="search" placeholder="Search project files…" value="${escapeHtml(state.filesSearch)}" />
          </label>
          <code>canonical · ${escapeHtml(shortRevision(state.filesSnapshot.revision))}</code>
        </header>
        ${state.filesUpdated ? '<p class="files-updated">Project files updated · <button type="button" data-files-activity>View in Activity</button></p>' : ""}
        ${paths.length ? `<div id="files-tree-region"><div id="project-file-tree" class="project-file-tree"></div></div>
          <div id="files-mobile-drill" class="files-mobile-drill"></div>
          <div id="files-search-results" class="files-search-results" hidden></div>` : '<p class="files-empty files-empty-project">No project files yet. Completed workflows and approved task changes will appear here.</p>'}
      </div>
      <aside class="files-state-panel">
        <h2>Project state</h2>
        <code>canonical · ${escapeHtml(shortRevision(state.filesSnapshot.revision))}</code>
        <code>${paths.length} file${paths.length === 1 ? "" : "s"}</code>
        <p>Workflows and Codex runs begin from this shared state.</p>
        <button type="button" data-files-activity>View changes in Activity →</button>
        ${proposedTask ? `<div class="files-proposed-task">
          <code>1 task has proposed changes</code>
          <button type="button" data-files-task="${escapeHtml(proposedTask.id)}">Review task →</button>
          <p>Proposed files stay on the task page until you approve them.</p>
        </div>` : ""}
      </aside>
    </div>
  </section>`;
  if (paths.length) {
    mountProjectFileTree();
    renderFilesDrilldown();
    updateFilesSearch();
    const search = document.querySelector("#files-search");
    search.addEventListener("input", () => {
      state.filesSearch = search.value;
      updateFilesSearch();
    });
  }
  document.querySelectorAll("[data-files-activity]").forEach((button) => {
    button.addEventListener("click", () => {
      state.filesUpdated = false;
      state.activityFilter = "all";
      navigate("activity");
    });
  });
  document.querySelector("[data-files-task]")?.addEventListener("click", (event) => {
    openTask(event.currentTarget.dataset.filesTask);
  });
}

async function loadProjectFiles({ silent = false, renderWhenReady = true } = {}) {
  if (!state.project || state.filesLoading) return;
  const context = currentProjectContext();
  state.filesLoading = true;
  if (!silent) state.filesError = null;
  const previousRevision = state.filesSnapshot?.revision || null;
  try {
    const snapshot = await api(`/api/projects/${encodeURIComponent(context.projectId)}/files?include_modified=true`);
    if (!isCurrentProjectContext(context)) return;
    state.filesSnapshot = snapshot;
    state.filesByPath = new Map(snapshot.files.map((file) => [file.path, file]));
    state.filesError = null;
    if (previousRevision && previousRevision !== snapshot.revision) state.filesUpdated = true;
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    if (!silent) state.filesError = error;
  } finally {
    if (!isCurrentProjectContext(context)) return;
    state.filesLoading = false;
    if (renderWhenReady && state.view === "files") render();
  }
}

function projectFileRawUrl(route, download = false, projectId = state.project.id) {
  if (route.source === "retained" && route.compareRun) return outputReadUrl(route.compareRun, "retained");
  const query = new URLSearchParams({ path: route.path, revision: route.revision });
  if (download) query.set("download", "true");
  return `/api/projects/${encodeURIComponent(projectId)}/files/raw?${query.toString()}`;
}

// A draft's figures and embeds, read at the document's revision with the member's session.
function bundleAssetLoader(revision, projectId = state.project?.id) {
  if (!revision || !projectId) return undefined;
  return (path) => authorizedFetch(projectFileRawUrl({ path, revision }, false, projectId), {
    headers: { Accept: "*/*" },
  }).then((response) => response.arrayBuffer());
}

function formatFileSize(bytes) {
  if (bytes < 1024) return `${bytes} b`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(bytes < 10 * 1024 ? 1 : 0)} kb`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} mb`;
}

async function downloadProjectFile(route, open = false) {
  try {
    const response = await authorizedFetch(projectFileRawUrl(route, !open), {
      headers: { Accept: "*/*" },
    });
    // HTTP sandbox/disposition headers do not survive a Blob URL. Raw views
    // must be plain text, and download URLs must never become active documents.
    const blob = new Blob([await response.arrayBuffer()], {
      type: open ? "text/plain;charset=utf-8" : "application/octet-stream",
    });
    const blobUrl = URL.createObjectURL(blob);
    if (open) {
      window.open(blobUrl, "_blank", "noopener,noreferrer");
      window.setTimeout(() => URL.revokeObjectURL(blobUrl), 60000);
      return;
    }
    const link = document.createElement("a");
    link.href = blobUrl;
    link.download = route.path.split("/").at(-1) || "project-file";
    link.click();
    URL.revokeObjectURL(blobUrl);
  } catch (error) {
    showToast(`Could not open raw file: ${error.message}`);
  }
}

function bindFileContextActions(route, returnView = "files") {
  bindFilesDirectoryLinks(document.querySelector(".project-file-context .project-file-path"));
  const back = document.querySelector("[data-back-files]");
  if (route.compareRun && back) back.textContent = `← ${comparisonFileReturnLabel(route)}`;
  back?.addEventListener("click", () => route.compareRun || route.backTo ? returnFromComparisonFile(route) : navigate(returnView));
  document.querySelector("[data-copy-file-path]")?.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(route.path);
      showToast("Path copied.");
    } catch (_error) {
      showToast("Tin could not copy that path.");
    }
  });
  document.querySelector("[data-download-file]")?.addEventListener("click", () => downloadProjectFile(route));
}

async function projectFileRawText(route) {
  const response = await authorizedFetch(projectFileRawUrl(route), {
    headers: { Accept: "*/*" },
  });
  const bytes = await response.arrayBuffer();
  return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
}

function renderDelimitedProjectFile(route, file) {
  const table = file.table;
  const extension = route.path.split(".").at(-1)?.toLowerCase();
  const type = table.delimiterLabel || (extension === "tsv" ? "tsv" : "csv");
  const facts = table.error
    ? `${type} · ${formatFileSize(file.bytes)} · ${comparisonFileLabel(route)} · ${shortRevision(route.revision)}`
    : `${type} · ${table.totalRows} rows · ${table.headers.length} columns · ${formatFileSize(file.bytes)} · ${comparisonFileLabel(route)} · ${shortRevision(route.revision)}`;
  state.documentCleanup = window.TinDelimitedViewer.mount(main, file, {
    contextLabel: route.path,
    pathElement: projectFilePathElement(route),
    factsText: facts,
    returnLabel: comparisonFileReturnLabel(route),
    onReturn: () => returnFromComparisonFile(route),
    onDownload: () => downloadProjectFile(route),
    onCopy: async (button) => {
      button.disabled = true;
      try {
        const text = file.rawText === null ? await projectFileRawText(route) : file.rawText;
        await navigator.clipboard.writeText(text);
        showToast("Raw file copied.");
      } catch (_error) {
        showToast("Tin could not copy this file.");
      } finally {
        button.disabled = false;
      }
    },
    onToggleMode: async (button) => {
      if (table.error) {
        showToast("Tin couldn't read this as a table.");
        return;
      }
      button.disabled = true;
      try {
        if (file.mode !== "raw" && file.rawText === null) {
          file.rawText = await projectFileRawText(route);
        }
        file.mode = file.mode === "raw" ? "table" : "raw";
        render();
      } catch (_error) {
        button.disabled = false;
        showToast("Tin could not open the raw file.");
      }
    },
  });
}

function renderJsonProjectFile(route, file) {
  // Keep controls on this opening of the file, outside the durable content cache.
  route.jsonView ??= window.TinJsonViewer.createViewState(file);
  state.documentCleanup = window.TinJsonViewer.mount(main, file, {
    view: route.jsonView,
    contextLabel: route.path,
    pathElement: projectFilePathElement(route),
    sizeLabel: `${file.tooLarge && !file.exactSize ? "over " : ""}${formatFileSize(file.bytes)}`,
    revisionLabel: route.compareRun
      ? `${comparisonFileLabel(route)} · ${shortRevision(route.revision)}`
      : shortRevision(route.revision),
    returnLabel: comparisonFileReturnLabel(route),
    onReturn: () => returnFromComparisonFile(route),
    onDownload: () => downloadProjectFile(route),
    onCopy: async (button) => {
      button.disabled = true;
      try {
        await navigator.clipboard.writeText(file.text);
        showToast("Raw file copied.");
      } catch (_error) {
        showToast("Tin could not copy this file.");
      } finally {
        button.disabled = false;
      }
    },
  });
  const drafts = route.source === "canonical" && !route.compareRun ? draftPlatform(route.path) : null;
  if (drafts) {
    const actions = main.querySelector(".project-json-actions");
    if (actions) {
      const edit = document.createElement("button");
      edit.type = "button";
      edit.className = "project-file-action";
      edit.textContent = `Edit ${drafts} drafts`;
      edit.title = `Open the latest saved ${drafts} draft`;
      edit.addEventListener("click", () => openXComposer(route.path));
      actions.prepend(edit);
    }
  }
}

function renderTextProjectFile(route, file) {
  const type = projectFileType(route.path);
  const facts = `${type} · ${formatFileSize(file.bytes)} · ${comparisonFileLabel(route)} · ${shortRevision(route.revision)}`;
  const returnLabel = comparisonFileReturnLabel(route);
  main.innerHTML = `<section class="project-file-view">
    ${TIN_FILE_ICON_SPRITE}
    <header class="project-file-context">
      <button type="button" data-back-files>← ${escapeHtml(returnLabel)}</button><span></span>
      <nav class="project-file-path" aria-label="File path" title="${escapeHtml(route.path)}">${projectFilePathHtml(route)}</nav>
      <code class="project-file-facts">${escapeHtml(facts)}</code>
      <button type="button" data-copy-file-path>Copy</button>
      <button type="button" data-download-file>Download raw</button>
    </header>
    <div class="project-file-body">
      ${file.text === null ? `<article class="project-file-information">
        ${projectFileIcon(route.path)}
        <div><strong>${escapeHtml(route.path.split("/").at(-1))}</strong><code>${escapeHtml(route.path)}</code><span>${escapeHtml(type)} · ${escapeHtml(formatFileSize(file.bytes))}</span></div>
      </article>` : `<article class="project-file-text"><pre>${escapeHtml(file.text)}</pre></article>`}
    </div>
  </section>`;
  bindFileContextActions(route, returnLabel);
}

const TEXT_FILE_EXTENSIONS = new Set([
  "json", "jsonl", "txt", "text", "log", "mmd", "md", "markdown", "rst", "tex", "xml", "svg",
  "js", "mjs", "cjs", "jsx", "ts", "tsx", "py", "rb", "go", "rs", "java", "kt", "swift", "c", "h",
  "cpp", "hpp", "cs", "php", "sh", "bash", "zsh", "ps1", "sql", "graphql", "proto",
  "css", "scss", "less", "html", "htm", "vue", "svelte", "yaml", "yml", "toml", "ini", "cfg",
  "conf", "env", "properties", "csv", "tsv", "diff", "patch",
]);

// Files the studio workflows produce: fetched with the session header before preview.
const MEDIA_FILE_TYPES = {
  svg: "image/svg+xml", png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", gif: "image/gif",
  webp: "image/webp", avif: "image/avif", bmp: "image/bmp", ico: "image/x-icon",
  mp4: "video/mp4", m4v: "video/mp4", webm: "video/webm", mov: "video/quicktime", ogv: "video/ogg",
  mp3: "audio/mpeg", wav: "audio/wav", ogg: "audio/ogg", oga: "audio/ogg", opus: "audio/ogg",
  m4a: "audio/mp4", aac: "audio/aac", flac: "audio/flac", weba: "audio/webm",
  pdf: "application/pdf",
};

async function projectMediaUrl(blob) {
  if (blob.type !== "image/svg+xml") return URL.createObjectURL(blob);
  // SVG is inert in <img>, but opening a same-origin SVG Blob as a document
  // enables its scripts. Data URLs preserve vector previews with an opaque
  // origin, including when the user opens the image outside the viewer.
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error("Tin could not load this image."));
    reader.readAsDataURL(blob);
  });
}

function mediaReviewLabel(reviewRun, mediaType) {
  if (reviewRun?.workflow_name === "creative.character") return "Approve character";
  if (mediaType.startsWith("video/")) return "Approve video";
  if (mediaType.startsWith("audio/")) return "Approve audio";
  if (mediaType === "application/pdf") return "Approve document";
  return "Approve image";
}

function renderMediaProjectFile(route, file) {
  const type = projectFileType(route.path);
  const facts = `${type} · ${formatFileSize(file.bytes)} · ${comparisonFileLabel(route)} · ${shortRevision(route.revision)}`;
  const reviewRun = route.reviewRunId
    ? state.runs.find((item) => item.id === route.reviewRunId && item.status === "needs_input")
    : null;
  const isVideo = file.mediaType.startsWith("video/");
  const isAudio = file.mediaType.startsWith("audio/");
  const isPdf = file.mediaType === "application/pdf";
  const reviewLabel = mediaReviewLabel(reviewRun, file.mediaType);
  const filename = route.path.split("/").at(-1);
  const element = isVideo
    ? `<video class="project-media-video" controls playsinline preload="metadata" src="${file.url}"></video>`
    : isAudio
      ? `<audio class="project-media-audio" controls src="${file.url}"></audio>`
      : isPdf
        ? `<iframe class="project-media-pdf" title="${escapeHtml(filename)}" src="${file.url}"></iframe>`
        : `<img class="project-media-image" alt="${escapeHtml(filename)}" src="${file.url}">`;
  const returnLabel = comparisonFileReturnLabel(route, reviewRun);
  main.innerHTML = `<section class="project-file-view">
    ${TIN_FILE_ICON_SPRITE}
    <header class="project-file-context">
      <button type="button" data-back-files>← ${escapeHtml(returnLabel)}</button><span></span>
      <nav class="project-file-path" aria-label="File path" title="${escapeHtml(route.path)}">${projectFilePathHtml(route)}</nav>
      <code class="project-file-facts">${escapeHtml(facts)}</code>
      <button type="button" data-copy-file-path>Copy path</button>
      <button type="button" data-download-file>Download</button>
      ${reviewRun ? `<button class="project-diagram-approve" type="button" data-approve-diagram-run="${escapeHtml(reviewRun.id)}">${reviewLabel}</button>` : ""}
    </header>
    <div class="project-file-body project-media-body">
      <article class="project-media-canvas ${isVideo ? "is-video" : ""} ${isPdf ? "is-document" : ""}">${element}</article>
    </div>
  </section>`;
  bindFileContextActions(route, returnLabel);
  document.querySelector("[data-approve-diagram-run]")?.addEventListener("click", (event) => {
    approveRun(event.currentTarget.dataset.approveDiagramRun, event.currentTarget);
  });
}

function renderDiagramProjectFile(route, file) {
  const facts = `mermaid · ${formatFileSize(file.bytes)} · ${comparisonFileLabel(route)} · ${shortRevision(route.revision)}`;
  const mode = route.diagramMode || "diagram";
  const reviewRun = route.reviewRunId
    ? state.runs.find((item) => item.id === route.reviewRunId && item.status === "needs_input")
    : null;
  const returnLabel = comparisonFileReturnLabel(route, reviewRun);
  main.innerHTML = `<section class="project-file-view project-diagram-view">
    ${TIN_FILE_ICON_SPRITE}
    <header class="project-file-context">
      <button type="button" data-back-files>← ${escapeHtml(returnLabel)}</button><span></span>
      <nav class="project-file-path" aria-label="File path" title="${escapeHtml(route.path)}">${projectFilePathHtml(route)}</nav>
      <code class="project-file-facts">${escapeHtml(facts)}</code>
      <button type="button" data-copy-file-path>Copy path</button>
      <button type="button" data-download-file>Download source</button>
      ${reviewRun ? `<button class="project-diagram-approve" type="button" data-approve-diagram-run="${escapeHtml(reviewRun.id)}">Approve diagram</button>` : ""}
    </header>
    <div class="project-file-body project-diagram-body">
      <div class="project-diagram-controls">
        <div class="project-diagram-toolbar" role="group" aria-label="Diagram view">
          ${["diagram", "source", "ascii"].map((value) => `<button class="${mode === value ? "is-active" : ""}" aria-pressed="${mode === value}" type="button" data-diagram-mode="${value}">${value === "ascii" ? "ASCII" : humanize(value)}</button>`).join("")}
        </div>
        <div class="project-diagram-zoom" role="group" aria-label="Diagram zoom" ${mode !== "diagram" ? "hidden" : ""}>
          <button type="button" data-diagram-zoom="out" aria-label="Zoom out" title="Zoom out (−)" disabled>−</button>
          <output aria-label="Zoom level">—</output>
          <button type="button" data-diagram-zoom="in" aria-label="Zoom in" title="Zoom in (+)" disabled>+</button>
          <button type="button" data-diagram-zoom="actual" aria-label="Actual size" title="Actual size (1)" disabled>100%</button>
          <button type="button" data-diagram-zoom="fit" aria-label="Fit diagram" title="Fit diagram (0)" aria-pressed="true" disabled>Fit</button>
        </div>
      </div>
      <article class="project-diagram-canvas tin-diagram" data-project-diagram><span>Drawing diagram…</span></article>
      <p class="project-diagram-help" id="diagram-navigation-help" ${mode !== "diagram" ? "hidden" : ""}>Drag to pan · Pinch or Ctrl/⌘ + scroll to zoom<span> · Arrow keys to pan, +/− to zoom, 0 to fit</span></p>
    </div>
  </section>`;
  bindFileContextActions(route, returnLabel);
  document.querySelector("[data-approve-diagram-run]")?.addEventListener("click", (event) => {
    approveRun(event.currentTarget.dataset.approveDiagramRun, event.currentTarget);
  });
  document.querySelectorAll("[data-diagram-mode]").forEach((button) => {
    button.addEventListener("click", () => {
      route.diagramMode = button.dataset.diagramMode;
      render();
    });
  });
  const canvas = document.querySelector("[data-project-diagram]");
  if (mode === "source") {
    canvas.classList.add("is-source");
    canvas.innerHTML = `<pre>${escapeHtml(file.source)}</pre>`;
    return;
  }
  loadDiagramRenderer()
    .then(async (renderer) => {
      if (!canvas.isConnected) return;
      if (mode === "ascii") {
        canvas.classList.add("is-ascii");
        canvas.innerHTML = `<pre>${escapeHtml(renderer.renderASCII(file.source))}</pre>`;
      } else {
        const svg = await renderer.renderSource(file.source);
        if (!canvas.isConnected) return;
        canvas.innerHTML = svg;
        route.diagramView ??= { mode: "fit" };
        state.documentCleanup = window.TinDiagramViewport.mount(canvas, {
          controls: document.querySelector(".project-diagram-zoom"), view: route.diagramView,
        });
      }
    })
    .catch((error) => {
      if (!canvas.isConnected) return;
      canvas.innerHTML = `<div class="project-diagram-error"><strong>Tin could not draw this diagram.</strong><span>${escapeHtml(error.message)}</span></div>`;
    });
}

function renderProjectFileFailure(route, error) {
  const changed = error?.status === 404;
  main.innerHTML = `<div class="viewer-error project-file-error">
    <strong>${changed ? "This file changed with the project. Open the latest version." : "Tin could not open this file."}</strong>
    <button class="button-secondary" type="button" data-file-retry>${changed ? "Open latest version" : "Retry"}</button>
  </div>`;
  document.querySelector("[data-file-retry]")?.addEventListener("click", async () => {
    if (!changed) {
      state.fileError = null;
      state.fileCache.delete(`${route.revision}:${route.path}`);
      renderFile();
      return;
    }
    await loadProjectFiles({ silent: true });
    const latest = state.filesSnapshot;
    if (latest?.files.some((item) => item.path === route.path)) openProjectFile(route.path, latest.revision);
    else {
      state.filesSearch = route.path.split("/").at(-1) || "";
      navigate("files");
    }
  });
}

function renderFile() {
  const route = state.fileRoute;
  if (!route || !state.project) {
    navigate("files");
    return;
  }
  const key = `${route.revision}:${route.path}`;
  const cached = state.fileCache.get(key);
  if (cached?.kind === "markdown") {
    state.documentCleanup = window.TinMarkdownViewer.mount(main, cached.document, {
      mode: "in-app",
      loadAsset: bundleAssetLoader(route.revision),
      contextLabel: route.path,
      pathElement: projectFilePathElement(route, "markdown-filename"),
      factsText: `markdown · ${comparisonFileLabel(route)} · ${shortRevision(route.revision)}`,
      returnTo: { label: comparisonFileReturnLabel(route), onActivate: () => returnFromComparisonFile(route) },
      rawAction: { label: "View raw", onActivate: () => downloadProjectFile(route, true) },
    });
    if (route.compareRun) main.querySelector(".markdown-viewer")?.classList.add("is-comparison-reader");
    return;
  }
  if (cached?.kind === "file") {
    renderTextProjectFile(route, cached);
    return;
  }
  if (cached?.kind === "delimited") {
    renderDelimitedProjectFile(route, cached);
    return;
  }
  if (cached?.kind === "json") {
    renderJsonProjectFile(route, cached);
    return;
  }
  if (cached?.kind === "diagram") {
    renderDiagramProjectFile(route, cached);
    return;
  }
  if (cached?.kind === "media") {
    renderMediaProjectFile(route, cached);
    return;
  }
  if (state.fileError?.key === key) {
    renderProjectFileFailure(route, state.fileError.error);
    return;
  }
  main.innerHTML = '<div class="viewer-loading">Loading project files…</div>';
  loadProjectFile(route);
}

// A file asked for while its project loads waits for loadProject's own render: rendering
// earlier would put the rail's empty counts over "Connecting to live state".
function fileStillShown(route) {
  return state.projectAccess === "ready" && state.fileRoute?.path === route.path && state.fileRoute?.revision === route.revision;
}

// A link to one file asks for it as the project starts loading, so the reader has it by the
// time the project is ready. renderFile calls this too and finds the request already running.
function loadProjectFile(route) {
  const key = `${route.revision}:${route.path}`;
  if (state.fileLoadingKey === key || state.fileCache.has(key) || state.fileError?.key === key) return;
  const context = currentProjectContext();
  state.fileLoadingKey = key;
  const extension = route.path.split(".").at(-1)?.toLowerCase();
  const endpointQuery = new URLSearchParams({ path: route.path, revision: route.revision });
  const load = ["md", "markdown"].includes(extension)
    ? api(route.source === "retained" && route.compareRun
        ? `/api/workflows/runs/${route.compareRun}/artifact/document?source=retained`
        : `/api/projects/${encodeURIComponent(context.projectId)}/files/document?${endpointQuery.toString()}`)
        .then((document) => ({ kind: "markdown", document }))
    : authorizedFetch(projectFileRawUrl(route, false, context.projectId), { headers: { Accept: "*/*" } }).then(async (response) => {
        if (["csv", "tsv"].includes(extension)) {
          return window.TinDelimitedViewer.readResponse(response);
        }
        if (extension === "json") {
          return window.TinJsonViewer.readResponse(response);
        }
        const bytes = await response.arrayBuffer();
        if (MEDIA_FILE_TYPES[extension]) {
          const blob = new Blob([bytes], { type: MEDIA_FILE_TYPES[extension] });
          return { kind: "media", url: await projectMediaUrl(blob), bytes: bytes.byteLength, mediaType: MEDIA_FILE_TYPES[extension] };
        }
        if (extension === "mmd") {
          return {
            kind: "diagram",
            source: new TextDecoder("utf-8", { fatal: true }).decode(bytes),
            bytes: bytes.byteLength,
            mode: "diagram",
          };
        }
        const contentType = response.headers.get("content-type") || "";
        let text = null;
        const textLike = contentType.startsWith("text/") || /(json|javascript|xml|yaml)/i.test(contentType) ||
          TEXT_FILE_EXTENSIONS.has(extension);
        if (textLike) {
          try {
            text = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
          } catch (_error) {
            text = null;
          }
        }
        return { kind: "file", text, bytes: bytes.byteLength, contentType };
      });
  load
    .then((file) => {
      if (!isCurrentProjectContext(context)) return;
      state.fileCache.set(key, file);
      state.fileError = null;
      if (fileStillShown(route)) render();
    })
    .catch((error) => {
      if (!isCurrentProjectContext(context)) return;
      state.fileError = { key, error };
      if (fileStillShown(route)) render();
    })
    .finally(() => {
      if (isCurrentProjectContext(context) && state.fileLoadingKey === key) state.fileLoadingKey = null;
    });
}

function renderConnectRequest(requested) {
  const items = requested
    .map((key) => state.integrations.find((integration) => integration.key === key))
    .filter(Boolean);
  const done = items.filter((integration) => integration.connection_id && integration.status === "connected" &&
    (!RESOURCE_SCOPED_INTEGRATIONS.has(integration.key) || integrationSelection(integration)));
  const cards = listedIntegrations(items);
  const projectName = escapeHtml(state.project?.name || "your project");
  main.innerHTML = `<section class="product-view integrations-view connect-view">
    <header class="workspace-header">
      <div>
        <h1>Connect for ${projectName}</h1>
        <p class="connect-intro">Your agent asked for ${items.length === 1 ? "this connection" : `these ${items.length} connections`}. Each takes about a minute in the browser${items.some((i) => i.key === "infra.github") ? "; GitHub also asks which repository" : ""}.</p>
      </div>
      <span class="header-spacer"></span>
      <button class="button-quiet" type="button" data-connect-show-all>${state.projectAccess === "locked" ? "Back to setup" : "All integrations"}</button>
    </header>
    <div class="integration-list">
      ${cards.length ? renderIntegrationList(cards) : `<div class="integration-no-results"><strong>Nothing to connect.</strong><span>The link named no integration Tin offers.</span></div>`}
    </div>
    <footer class="connect-footer">
      ${done.length === items.length && items.length
        ? `<strong>All connected.</strong> Go back to your agent and say: connected.`
        : `${done.length} of ${items.length} connected. When you are done, go back to your agent and say: connected.`}
    </footer>
  </section>`;
  document.querySelector("[data-connect-show-all]").addEventListener("click", () => {
    clearConnectRequest();
    render();
  });
  bindIntegrationCardControls();
}

function bindIntegrationCardControls() {
  if (state.project) window.TinRequests.bindSending(document, requestsContext());
  const rb2bProject = currentProjectContext().projectId;
  if (window.TinRB2B && rb2bProject) {
    window.TinRB2B.bind(document, { api, projectId: rb2bProject, rerender: renderIntegrations });
  }
  document.querySelectorAll("[data-integration-expand]").forEach((button) => {
    button.addEventListener("click", () => toggleIntegration(button.dataset.integrationExpand));
  });
  document.querySelectorAll("[data-integration-connect]").forEach((button) => {
    button.addEventListener("click", () => connectIntegration(button.dataset.integrationConnect));
  });
  document.querySelectorAll("[data-integration-choose]").forEach((button) => {
    button.addEventListener("click", () => configureIntegrationResource(button.dataset.integrationChoose));
  });
  document.querySelectorAll("[data-integration-upgrade]").forEach((button) => {
    button.addEventListener("click", () => connectIntegration(
      button.dataset.integrationUpgrade,
      button.dataset.integrationCapabilities?.split(",") || ["gmail.messages.send"],
    ));
  });
  document.querySelectorAll("[data-integration-disconnect]").forEach((button) => {
    button.addEventListener("click", () => disconnectIntegration(button.dataset.integrationDisconnect));
  });
  document.querySelectorAll("[data-integration-refresh]").forEach((button) => {
    button.addEventListener("click", () => refreshGoogleAds(button));
  });
  document.querySelectorAll("[data-stripe-refresh]").forEach((button) => {
    button.addEventListener("click", () => refreshStripe(button));
  });
  document.querySelectorAll("[data-linkedin-posting-refresh]").forEach((button) => {
    button.addEventListener("click", () => refreshLinkedInPosting(button));
  });
  document.querySelectorAll("[data-linkedin-manage]").forEach((button) => {
    button.addEventListener("click", () => {
      state.linkedInManaging = !state.linkedInManaging;
      renderIntegrations();
    });
  });
  document.querySelectorAll("[data-linkedin-disconnect]").forEach((button) => {
    button.addEventListener("click", () => disconnectLinkedIn(button.dataset.linkedinDisconnect));
  });
  bindAnalyticsCard();
  attendLinkedInSetup();
}

function renderIntegrations() {
  const requested = connectRequest();
  if (requested.length) return renderConnectRequest(requested);
  if (state.projectAccess === "locked") return renderLockPage();
  const search = state.integrationSearch.trim().toLowerCase();
  const rb2bProject = currentProjectContext().projectId;
  if (window.TinRB2B && rb2bProject) {
    window.TinRB2B.forProject(rb2bProject);
    window.TinRB2B.load(api, rb2bProject, () => {
      if (state.view === "integrations" && currentProjectContext().projectId === rb2bProject) renderIntegrations();
    });
  }
  const catalog = [
    ...listedIntegrations(state.integrations),
    ...[window.TinRB2B?.entry()].filter(Boolean),
    CUSTOM_API_TEMPLATE,
  ];
  const visible = catalog.filter((integration) => {
    const matchesSearch = !search || [
      integration.name,
      integration.key,
      integration.description,
      ...(integration.unlocks || []),
    ].join(" ").toLowerCase().includes(search);
    const connected = Boolean(integration.connection_id);
    const matchesFilter = state.integrationFilter === "all" ||
      (state.integrationFilter === "connected" && connected && integration.status === "connected") ||
      (state.integrationFilter === "needs_attention" && integration.status === "needs_attention") ||
      (state.integrationFilter === "available" && (!connected || integration.status === "finishing"));
    return matchesSearch && matchesFilter;
  });
  const counts = {
    all: catalog.length,
    connected: catalog.filter((item) => item.connection_id && item.status === "connected").length,
    needs_attention: catalog.filter((item) => item.status === "needs_attention").length,
    available: catalog.filter((item) => !item.connection_id || item.status === "finishing").length,
  };
  main.innerHTML = `<section class="product-view integrations-view">
    <header class="workspace-header">
      <h1>Integrations</h1>
      <span class="header-spacer"></span>
      <label class="search-field">
        <svg aria-hidden="true" viewBox="0 0 13 13"><circle cx="5.5" cy="5.5" r="4" /><path d="M8.5 8.5L12 12" /></svg>
        <input id="integration-search" type="search" placeholder="Search integrations…" value="${escapeHtml(state.integrationSearch)}" />
      </label>
    </header>
    <div class="filters integration-filters">
      ${[
        ["all", "All"],
        ["connected", "Connected"],
        ["needs_attention", "Needs you"],
        ["available", "Available"],
      ].map(([key, label]) => `<button class="filter ${state.integrationFilter === key ? "is-active" : ""}" type="button" data-integration-filter="${key}">${label} ${counts[key]}</button>`).join("")}
    </div>
    <div class="integration-list">
      ${visible.length ? renderIntegrationList(visible) : `<div class="integration-no-results"><strong>No integrations match.</strong><span>Try another search or filter.</span></div>`}
    </div>
  </section>`;

  document.querySelector("#integration-search").addEventListener("input", (event) => {
    state.integrationSearch = event.target.value;
    renderIntegrations();
    const field = document.querySelector("#integration-search");
    field.focus();
    field.setSelectionRange(field.value.length, field.value.length);
  });
  document.querySelectorAll("[data-integration-filter]").forEach((button) => {
    button.addEventListener("click", () => {
      state.integrationFilter = button.dataset.integrationFilter;
      renderIntegrations();
    });
  });
  bindIntegrationCardControls();
}

// Black marks that take the ink colour in the dark theme.
const MONOCHROME_LOGOS = new Set(["infra.github", "infra.github_user", "social.x"]);

const CONNECTED_CHECK = '<svg aria-hidden="true" viewBox="0 0 16 16"><circle cx="8" cy="8" r="8" /><path d="M4.6 8.3l2.3 2.3 4.5-4.9" /></svg>';

// The right end of a row: a status, not a button. Configure sits to its left.
function integrationTag(kind) {
  if (kind === "connected") return `<span class="integration-tag">${CONNECTED_CHECK}Connected</span>`;
  return `<span class="integration-tag is-${kind}">${{ finishing: "Finishing…", needs: "Needs you", waiting: "Waiting" }[kind]}</span>`;
}

function integrationConfigure(key, expanded, attribute = "expand") {
  const dialog = attribute === "choose";
  return `<button class="integration-configure" type="button" data-integration-${attribute}="${escapeHtml(key)}" ${dialog ? 'aria-haspopup="dialog"' : `aria-expanded="${expanded}"`}>Configure</button>`;
}

// What is connected shares one card on top, anything that needs the person first; what isn't
// connected yet stays a card each, under the divider.
function renderIntegrationList(items) {
  const inUse = (item) => item.status !== "finishing" && Boolean(item.connection_id || item.status === "needs_attention");
  const needs = (item) => item.status === "needs_attention" || (RESOURCE_SCOPED_INTEGRATIONS.has(item.key) && !integrationSelection(item));
  const using = items.filter(inUse);
  const top = [...using.filter(needs), ...using.filter((item) => !needs(item))];
  const rest = items.filter((item) => !inUse(item));
  return `${top.length ? `<div class="integration-group">${top.map(renderIntegrationCard).join("")}</div>` : ""}
    ${top.length && rest.length ? '<hr class="integration-divider" />' : ""}
    ${rest.map(renderIntegrationCard).join("")}`;
}

function renderIntegrationCard(integration) {
  if (integration.key === LINKEDIN_READING) return renderLinkedInCard(integration);
  if (integration.key === LINKEDIN_POSTING) return renderLinkedInPostingCard(integration);
  if (integration.key === ANALYTICS_KEY) return renderAnalyticsCard(integration);
  if (integration.key === window.TinRB2B?.KEY) return window.TinRB2B.card(state.expandedIntegration === integration.key, integrationTag);
  const expanded = state.expandedIntegration === integration.key;
  const connected = Boolean(integration.connection_id);
  const selected = integrationSelection(integration);
  const needsResource = connected && RESOURCE_SCOPED_INTEGRATIONS.has(integration.key) && !selected;
  const logoPaths = {
    "analytics.gsc": "/assets/integrations/google-search-console.svg",
    "infra.github": "/assets/integrations/github.svg",
    "infra.github_user": "/assets/integrations/github.svg",
    "workspace.google": "/assets/integrations/google-workspace.svg",
    "ads.google": "/assets/integrations/google-ads.svg",
    "payments.stripe": "/assets/integrations/stripe.svg",
    "analytics.posthog": "/assets/integrations/posthog.svg",
    "messaging.slack": "/assets/integrations/slack.svg",
    "social.x": "/assets/integrations/x.svg",
  };
  const logo = logoPaths[integration.key]
    ? `<img src="${logoPaths[integration.key]}" alt="" />`
    : escapeHtml(integration.badge);
  const primary = needsResource
    ? integration.key === "infra.github" ? "Choose a repository"
      : integration.key === "analytics.posthog" ? "Choose a PostHog project" : "Choose a Search property"
    : integration.key === "analytics.posthog"
      ? integration.external_account_label || "PostHog"
    : integration.key === "infra.github" && selected && codeRepositories(integration).length
      ? `${selected} + ${codeRepositories(integration).length} more`
      : selected || integration.external_account_label || "Choose an account";
  const health = integration.key.startsWith("custom.api.")
    ? integration.configuration?.access_verified ? "access verified" : "saved · not verified"
    : integration.key === "social.x" && connected
    ? integration.status === "needs_attention" ? "reconnect required"
      : (integration.configuration?.granted_capabilities || []).includes("x.posts.publish") ? "ready to publish approved posts" : "reading only"
    : integration.key === "ads.google" && connected
    ? googleAdsHealth(integration)
    : integration.key === "payments.stripe" && connected
    ? stripeHealth(integration)
    : needsResource
    ? "setup required"
    : integration.status === "needs_attention"
    ? "needs you"
    : integration.last_checked_at
      ? `checked ${timeLabel(integration.last_checked_at)}`
      : "ready for workflows";
  const unlocks = (integration.unlocks || []).join(" · ");
  return `<article class="integration-card ${connected ? "is-connected" : "is-available"} ${needsResource ? "is-needs-setup" : ""} ${expanded ? "is-expanded" : ""}">
    <div class="integration-card-row">
      <span class="integration-badge ${MONOCHROME_LOGOS.has(integration.key) ? "is-monochrome" : ""}" ${MONOCHROME_LOGOS.has(integration.key) ? `style="--logo-mask: url('${logoPaths[integration.key]}')"` : ""} aria-hidden="true">${logo}</span>
      <span class="integration-identity">
        <strong class="integration-name">${escapeHtml(integration.name)}</strong>
        <code class="integration-key">${escapeHtml(integration.key)}</code>
      </span>
      ${connected ? `<span class="integration-primary">${escapeHtml(primary)}</span>
        <span class="integration-health" title="${escapeHtml(health)}">${escapeHtml(health)}</span>
        ${needsResource
          ? `<button class="integration-fix" type="button" data-integration-choose="${escapeHtml(integration.key)}" aria-haspopup="dialog">Set up</button>`
          : `${integrationConfigure(integration.key, expanded, RESOURCE_SCOPED_INTEGRATIONS.has(integration.key) ? "choose" : "expand")}
        ${integrationTag(integration.status === "needs_attention" ? "needs" : "connected")}`}`
        : `<span class="integration-unlocks">would unlock ${escapeHtml(unlocks)}</span>
        <button class="integration-connect" type="button" data-integration-connect="${escapeHtml(integration.key)}">Connect</button>`}
    </div>
    ${expanded && connected ? renderIntegrationExpanded(integration) : ""}
  </article>`;
}

// Tin Analytics (Paper CARD-1 to CARD-4). Its state comes from integration.analytics, which the
// server reads from Agent Traffic when it is due: waiting, live or quiet once set up, needs
// attention when a read was refused. Set up sends Start here's address, or the one typed here.
const ANALYTICS_KEY = "analytics.agent_traffic";
const ANALYTICS_LOGO = '<svg class="analytics-logo" aria-hidden="true" viewBox="0 0 16 16"><path d="M2.5 13.5V8.5M6.2 13.5V4M9.8 13.5V6.5M13.5 13.5V2.5" /></svg>';
const ANALYTICS_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];
const ANALYTICS_SET_UP = new Set(["waiting", "live", "quiet", "needs_attention"]);

function analyticsDay(value, { time = false } = {}) {
  const date = new Date(value);
  if (!value || Number.isNaN(date.getTime())) return "";
  const day = `${ANALYTICS_MONTHS[date.getMonth()]} ${date.getDate()}`;
  return time ? `${day}, ${ledgerTime(date)}` : day;
}

function analyticsHost(address) {
  try {
    return new URL(address).hostname;
  } catch (_error) {
    return "";
  }
}

// What's counted, in words: the domain and every subdomain, or one exact host on shared hosting.
function analyticsCounted(view) {
  const host = analyticsHost(view.address);
  const domain = host.replace(/^www\./, "");
  return (view.counted_hosts || []).some((item) => item.startsWith("*.")) ? `${domain} and every subdomain` : host;
}

// Where Tin's change for the line stands while no visit has arrived (Paper INST-1): waiting in
// Decisions, being added in a pull request, added, or for the founder to paste.
function analyticsWaiting(view) {
  const install = view.install || {};
  const checked = `waiting for the first visit${view.checked_at ? ` · checked ${ledgerTime(view.checked_at)}` : ""}`;
  const number = install.pull_request?.number || install.added?.number;
  const pr = number ? ` · pull request #${number}` : "";
  const builder = view.builder?.key && view.builder.key !== "other" ? `in ${view.builder.label}` : "in your site's head";
  const paste = ["the line isn't on the site yet", `paste it ${builder} · Analytics shows where`];
  const name = String(install.change?.title || "Add Tin Analytics").replace(/ (to|on|from) \S+$/, "");
  const domain = analyticsHost(view.address).replace(/^www\./, "");
  if (!view.install) return [checked];
  switch (install.state) {
    case "decide": return ["the line isn't on the site yet", `approve “${name}” in Decisions`];
    case "adding": return [`adding the line${pr}`, `merges once ${domain}'s own build passes`];
    case "added": return [checked, `line added ${analyticsDay(install.added?.at)}${pr}`];
    case "left_open": return [`the line waits in pull request #${number}`, "review and merge it on GitHub"];
    case "approved": return ["approved · Tin couldn't start the change", "start it again in Configure"];
    case "failed": return ["Tin couldn't add the line", "start it again in Configure, or paste it yourself"];
    case "not_added": return ["Tin couldn't add the line", `start it again in Configure, or paste it ${builder}`];
    case "declined": return paste;
    default: return view.linked ? [checked] : paste;
  }
}

// The reporter's one paste left, as the card's second line (Paper INST-4).
function analyticsReporterLeft(view) {
  const step = view.reporter_step;
  if (!step || step.connected) return "";
  return `reporter: one paste left${step.host ? ` on ${step.host}` : ""}`;
}

// After Stop measuring: taking Tin's line back off the site (Paper INST-5).
function analyticsRemoveLine(view) {
  const install = view.install || {};
  if (install.change?.kind !== "remove") return "";
  const what = install.reporter_added ? "the line and the reporter" : "the line";
  const number = install.pull_request?.number;
  if (install.state === "decide") return `removing ${what}: approve it in Decisions`;
  if (install.state === "adding") return `removing the line${number ? ` · pull request #${number}` : ""}`;
  if (install.state === "removed") return `line removed${number ? ` · pull request #${number}` : ""}`;
  return "";
}

function analyticsHealth(view) {
  if (state.analyticsError) return [state.analyticsError.code === "staging_limit" ? "couldn't set up on staging" : "couldn't set up"];
  if (view.state === "unavailable") return ["Analytics isn't set up on this deployment"];
  if (view.state === "needs_attention") return ["Tin can no longer read this site's numbers"];
  if (view.state === "quiet") return ["No visits recorded in 7 days. Check that the script is still on the site."];
  if (view.state === "waiting") return analyticsWaiting(view);
  if (view.state === "live") {
    const moved = view.moved_to;
    return [
      `${view.pages_today ?? "–"} pages today`,
      moved ? `${moved} isn't counted`
        : view.reporter_connected ? `reporter on · last request ${ledgerTime(view.requests_last_at)}` : analyticsReporterLeft(view),
    ];
  }
  const removal = view.removal;
  if (removal?.state === "unlinked") return [`stopped ${analyticsDay(removal.requested_at)} · history kept`];
  if (removal?.state === "pending") return ["stopping · Tin keeps asking until the deletion is confirmed", analyticsRemoveLine(view)];
  if (removal?.state === "removing" && removal.deleted_by && Date.parse(removal.deleted_by) > Date.now()) {
    return [`stopped ${analyticsDay(removal.requested_at)} · numbers deleted by ${analyticsDay(removal.deleted_by, { time: true })}`, analyticsRemoveLine(view)];
  }
  const removing = analyticsRemoveLine(view);
  return removing ? [`stopped ${analyticsDay(removal?.requested_at)}`, removing] : null;
}

function renderAnalyticsCard(integration) {
  const view = integration.analytics || { state: "unavailable" };
  const expanded = state.expandedIntegration === ANALYTICS_KEY && view.state !== "needs_attention";
  const setUp = ANALYTICS_SET_UP.has(view.state);
  const host = analyticsHost(view.address);
  const health = analyticsHealth(view);
  const stopping = view.removal?.state === "pending";
  const typed = view.state === "not_set_up" && !view.address && !stopping;
  const busy = state.analyticsBusy ? " disabled" : "";
  const action = view.state === "needs_attention"
    ? `<button class="integration-fix" type="button" data-analytics-setup${busy}>Set up again</button>`
    : setUp
      ? `${integrationConfigure(ANALYTICS_KEY, expanded)}${integrationTag(view.state === "waiting" ? "waiting" : "connected")}`
      : view.state === "not_set_up" && view.address && !stopping
        ? `<button class="integration-connect" type="button" data-analytics-setup${busy}>${state.analyticsError ? "Try again" : "Set up"}</button>`
        : "";
  return `<article class="integration-card analytics-card ${setUp ? "is-connected" : "is-available"} ${view.state === "needs_attention" ? "is-needs" : ""} ${expanded ? "is-expanded" : ""}">
    <div class="integration-card-row">
      <span class="integration-badge" aria-hidden="true">${ANALYTICS_LOGO}</span>
      <span class="integration-identity">
        <strong class="integration-name">${escapeHtml(integration.name)}</strong>
        <code class="integration-key">${ANALYTICS_KEY}</code>
      </span>
      <span class="integration-primary ${host ? "" : "is-muted"}">${escapeHtml(host || "no address yet")}</span>
      ${health
        ? `<span class="analytics-health"><span>${escapeHtml(health[0])}</span>${health[1] ? `<small>${escapeHtml(health[1])}</small>` : ""}</span>`
        : `<span class="integration-unlocks">would unlock ${escapeHtml((integration.unlocks || []).join(" · "))}</span>`}
      ${action}
    </div>
    ${typed ? renderAnalyticsAddress() : ""}
    ${state.analyticsError ? `<div class="analytics-prompt" role="status">${escapeHtml(state.analyticsError.message)}</div>` : ""}
    ${expanded && setUp ? renderAnalyticsExpanded(integration, view) : ""}
  </article>`;
}

// A project without Start here's address types one; "no form" meant no sign-in or credential.
function renderAnalyticsAddress() {
  return `<form class="analytics-rows" data-analytics-address>
    <div class="linkedin-part">
      <label class="linkedin-part-label" for="analytics-website">Website</label>
      <div class="linkedin-part-body">
        <input class="analytics-input" id="analytics-website" name="url" type="text" inputmode="url" autocomplete="url" placeholder="https://example.com" value="${escapeHtml(state.analyticsAddress || "")}" required />
        <code class="linkedin-part-meta">Tin counts this address and every subdomain of it</code>
      </div>
      <button class="integration-connect" type="submit"${state.analyticsBusy ? " disabled" : ""}>Set up</button>
    </div>
  </form>`;
}

function renderAnalyticsExpanded(integration, view) {
  const moved = view.moved_to;
  const source = { setup: "from setup · a new address there is counted from then on", entered: "entered on this card", uncounted_host: "counted instead of the address from setup" }[view.address_source] || "";
  const seen = view.hosts_seen || [];
  const hosts = seen.map((item, index) => `${item.host} ${item.pages_7d ?? "–"}${index ? "" : " pages"}`).join(", ");
  const rows = [
    moved
      ? linkedInPart("Address", `Most of the script's loads in the last 3 days came from ${moved}, which isn't counted.`, {
        meta: `counting ${analyticsCounted(view)} now · the script line stays the same`,
        action: `<button class="analytics-count" type="button" data-analytics-count="${escapeHtml(moved)}"${state.analyticsBusy ? " disabled" : ""}>Count ${escapeHtml(moved)} instead</button>`,
      })
      : linkedInPart("Address", analyticsCounted(view), { meta: source }),
    linkedInPart("Script", view.first_page_at
      ? `On the site since ${analyticsDay(view.first_page_at)} · last page ${ledgerTime(view.last_page_at)}`
      : view.install?.state === "added"
        ? `Added ${analyticsDay(view.install.added?.at)} · no page has run it yet`
        : "Not on the site yet", {
      meta: `site ${view.site_id}${hosts ? ` · last 7 days: ${hosts}` : ""}`,
      extra: state.analyticsLine ? `<div class="analytics-line"><code>${escapeHtml(view.script || "")}</code><button type="button" data-analytics-copy>Copy</button></div>` : "",
      action: ["approved", "failed", "not_added"].includes(view.install?.state)
        ? `<button class="linkedin-part-action" type="button" data-analytics-install${state.analyticsBusy ? " disabled" : ""}>Start again</button>`
        : `<button class="linkedin-part-action" type="button" data-analytics-line aria-expanded="${Boolean(state.analyticsLine)}">${state.analyticsLine ? "Hide the line" : "See the line"}</button>`,
    }),
    analyticsReporterPart(view),
  ];
  const domain = analyticsHost(view.address).replace(/^www\./, "");
  // A linked site was measured before Tin: stopping only unlinks it, and its history stays.
  const confirm = view.linked
    ? {
      title: "Stop showing Tin Analytics for this project?",
      text: "Tin stops reading this site's numbers and deletes its own copies. The site's history stays, because the site was measured before Tin. If you set it up again, the numbers come back.",
      button: `<button class="analytics-stop is-outlined" type="button" data-analytics-stop-confirm${state.analyticsBusy ? " disabled" : ""}>Stop</button>`,
      footnote: "Visits are recorded on Tin's analytics service. This site was measured before Tin, so stopping keeps its history.",
    }
    : {
      title: `Stop measuring ${domain}?`,
      text: `The script turns itself off on the next page load, and the site's numbers are deleted within a day.${view.install?.added ? " Tin then prepares a change that removes the line from your site." : ""}`,
      button: `<button class="analytics-stop" type="button" data-analytics-stop-confirm${state.analyticsBusy ? " disabled" : ""}>Stop and delete</button>`,
      footnote: "Visits are recorded on Tin's analytics service. Stopping deletes this site's numbers within a day.",
    };
  const footer = state.analyticsConfirm
    ? `<div class="analytics-confirm">
      <div>
        <strong>${escapeHtml(confirm.title)}</strong>
        <p>${escapeHtml(confirm.text)}</p>
      </div>
      <button class="analytics-keep" type="button" data-analytics-keep>Keep measuring</button>
      ${confirm.button}
    </div>`
    : `<div class="integration-control-footer">
      <span class="linkedin-footnote">${escapeHtml(confirm.footnote)}</span>
      <button class="integration-reconnect" type="button" data-analytics-open>Open Analytics</button>
      <button class="integration-disconnect" type="button" data-analytics-stop>Stop measuring</button>
      <button class="integration-done" type="button" data-integration-expand="${ANALYTICS_KEY}">Done</button>
    </div>`;
  return `<div class="integration-expanded analytics-expanded">${rows.join("")}${footer}</div>`;
}

// The reporter's row in Configure (Paper INST-4): one value to paste on the host, shown to
// project members only; once a record arrives the row says so, and the step opens on request.
function analyticsReporterPart(view) {
  const step = view.reporter_step;
  if (!step) {
    return view.reporter_connected
      ? linkedInPart("Reporter", "Every page request, including crawlers that don't run scripts", { meta: `last request ${ledgerTime(view.requests_last_at)}` })
      : "";
  }
  const reporter = step.label ? `${step.label.toLowerCase()} reporter` : "reporter";
  const open = step.connected ? state.analyticsStepOpen : !state.analyticsStepHidden;
  const meta = step.connected
    ? `${reporter} · ${step.env_name}${step.host ? ` on ${step.host}` : ""} · last request ${ledgerTime(view.requests_last_at)}`
    : step.via === "tin" && !step.added_at
      ? `${reporter} in pull request #${step.number} · set the value whenever; it sends nothing until both are live`
      : step.via === "tin"
      ? `${reporter} added ${analyticsDay(step.added_at)}${step.number ? ` · pull request #${step.number}` : ""} · it sends nothing until the value is set`
      : "added by your coding agent · it sends nothing until the value is set";
  const value = state.analyticsReporter?.value;
  const hidden = "•".repeat(42);
  const block = open ? `<div class="analytics-step">
      <div class="analytics-step-row">
        <span class="analytics-step-label">Name</span>
        <code class="analytics-step-value">${escapeHtml(step.env_name)}</code>
        <button type="button" data-analytics-reporter-copy="name">Copy</button>
      </div>
      <div class="analytics-step-row">
        <span class="analytics-step-label">Value</span>
        <code class="analytics-step-value ${state.analyticsValueShown && value ? "" : "is-hidden"}">${escapeHtml(state.analyticsValueShown && value ? value : hidden)}</code>
        <button type="button" data-analytics-reporter-show${state.analyticsBusy ? " disabled" : ""}>${state.analyticsValueShown && value ? "Hide" : "Show"}</button>
        <button type="button" data-analytics-reporter-copy="value"${state.analyticsBusy ? " disabled" : ""}>Copy</button>
      </div>
      <div class="analytics-step-row is-where">
        <span class="analytics-step-label">Where</span>
        <span class="analytics-step-where">${escapeHtml(step.where)}</span>
      </div>
    </div>
    <span class="analytics-step-foot">${escapeHtml(step.connected ? "records arriving · a new value replaces this one, and the old one works for 24 hours" : "waiting for the first record · the step closes once one arrives")} · <button type="button" data-analytics-reporter-new${state.analyticsBusy ? " disabled" : ""}>New value</button></span>` : "";
  return linkedInPart("Reporter", step.connected
    ? "Every page request, including crawlers that don't run scripts"
    : `Paste one value${step.host ? ` on ${step.host}` : " on your host"}, and every page request is counted`, {
    meta,
    extra: block,
    action: `<button class="linkedin-part-action" type="button" data-analytics-step aria-expanded="${Boolean(open)}">${open ? "Hide the step" : "Show the step"}</button>`,
  });
}

// The reporter's value, asked for only when a member opens or copies it, and kept in memory.
async function analyticsReporterValue({ fresh = false } = {}) {
  const context = currentProjectContext();
  if (!fresh && state.analyticsReporter?.projectId === context.projectId) return state.analyticsReporter.value;
  state.analyticsBusy = true;
  try {
    const answer = await api(analyticsPath("reporter-token"), { method: "POST", body: JSON.stringify({ new: fresh }) });
    if (!isCurrentProjectContext(context)) return null;
    state.analyticsReporter = { projectId: context.projectId, value: answer.value, issuedAt: answer.issued_at };
    return answer.value;
  } catch (error) {
    if (isCurrentProjectContext(context)) showToast(`Could not get the reporter's value: ${error.message}`);
    return null;
  } finally {
    state.analyticsBusy = false;
  }
}

function analyticsPath(action) {
  return `/api/projects/${encodeURIComponent(state.project.id)}/integrations/${ANALYTICS_KEY}/${action}`;
}

function replaceIntegration(updated) {
  const index = state.integrations.findIndex((item) => item.key === updated.key);
  if (index >= 0) state.integrations[index] = updated;
}

async function analyticsRequest(action, body) {
  const context = currentProjectContext();
  if (!context.projectId || state.analyticsBusy) return;
  state.analyticsBusy = true;
  if (state.view === "integrations") renderIntegrations();
  try {
    const updated = await api(analyticsPath(action), { method: "POST", body: JSON.stringify(body || {}) });
    if (!isCurrentProjectContext(context)) return;
    replaceIntegration(updated);
    state.analyticsError = null;
    state.analyticsAddress = "";
    if (action === "address") showToast(`Now counting ${analyticsCounted(updated.analytics)}. The script line on your site stays the same.`);
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    if (action === "install") showToast(`Could not start the change: ${error.message}`);
    else state.analyticsError = { message: error.message, code: error.code };
  } finally {
    state.analyticsBusy = false;
  }
  if (isCurrentProjectContext(context) && state.view === "integrations") renderIntegrations();
  updateRail();
}

async function stopAnalytics() {
  const context = currentProjectContext();
  if (!context.projectId || state.analyticsBusy) return;
  state.analyticsBusy = true;
  if (state.view === "integrations") renderIntegrations();
  try {
    await api(`/api/projects/${encodeURIComponent(context.projectId)}/integrations/${ANALYTICS_KEY}`, { method: "DELETE" });
    if (!isCurrentProjectContext(context)) return;
    state.integrations = await api(`/api/projects/${encodeURIComponent(context.projectId)}/integrations`);
    if (!isCurrentProjectContext(context)) return;
    state.expandedIntegration = null;
    state.analyticsConfirm = false;
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    showToast(`Could not stop measuring: ${error.message}`);
  } finally {
    state.analyticsBusy = false;
  }
  if (isCurrentProjectContext(context) && state.view === "integrations") renderIntegrations();
  updateRail();
}

function bindAnalyticsCard() {
  document.querySelectorAll("[data-analytics-setup]").forEach((button) => {
    button.addEventListener("click", () => analyticsRequest("setup"));
  });
  document.querySelector("[data-analytics-address]")?.addEventListener("submit", (event) => {
    event.preventDefault();
    const url = new FormData(event.currentTarget).get("url");
    state.analyticsAddress = String(url || "");
    analyticsRequest("setup", { url: state.analyticsAddress.trim() });
  });
  document.querySelectorAll("[data-analytics-count]").forEach((button) => {
    button.addEventListener("click", () => analyticsRequest("address", { host: button.dataset.analyticsCount }));
  });
  document.querySelector("[data-analytics-line]")?.addEventListener("click", () => {
    state.analyticsLine = !state.analyticsLine;
    renderIntegrations();
  });
  document.querySelector("[data-analytics-copy]")?.addEventListener("click", async () => {
    const line = state.integrations.find((item) => item.key === ANALYTICS_KEY)?.analytics?.script || "";
    try {
      await navigator.clipboard.writeText(line);
      showToast("Copied the script line.");
    } catch (_error) {
      showToast("Could not copy. Select the line and copy it.");
    }
  });
  document.querySelector("[data-analytics-open]")?.addEventListener("click", () => navigate("analytics"));
  document.querySelector("[data-analytics-stop]")?.addEventListener("click", () => {
    state.analyticsConfirm = true;
    renderIntegrations();
  });
  document.querySelector("[data-analytics-keep]")?.addEventListener("click", () => {
    state.analyticsConfirm = false;
    renderIntegrations();
  });
  document.querySelector("[data-analytics-stop-confirm]")?.addEventListener("click", stopAnalytics);
  document.querySelector("[data-analytics-install]")?.addEventListener("click", () => analyticsRequest("install"));
  document.querySelector("[data-analytics-step]")?.addEventListener("click", () => {
    const step = state.integrations.find((item) => item.key === ANALYTICS_KEY)?.analytics?.reporter_step;
    if (step?.connected) state.analyticsStepOpen = !state.analyticsStepOpen;
    else state.analyticsStepHidden = !state.analyticsStepHidden;
    state.analyticsValueShown = false;
    renderIntegrations();
  });
  document.querySelector("[data-analytics-reporter-show]")?.addEventListener("click", async () => {
    if (state.analyticsValueShown) {
      state.analyticsValueShown = false;
    } else {
      renderIntegrations();
      state.analyticsValueShown = Boolean(await analyticsReporterValue());
    }
    if (state.view === "integrations") renderIntegrations();
  });
  document.querySelectorAll("[data-analytics-reporter-copy]").forEach((button) => {
    button.addEventListener("click", async () => {
      const step = state.integrations.find((item) => item.key === ANALYTICS_KEY)?.analytics?.reporter_step;
      const text = button.dataset.analyticsReporterCopy === "name" ? step?.env_name : await analyticsReporterValue();
      if (!text) return;
      try {
        await navigator.clipboard.writeText(text);
        showToast(button.dataset.analyticsReporterCopy === "name" ? "Copied the name." : "Copied the value.");
      } catch (_error) {
        showToast("Could not copy. Show the value, select it and copy it.");
      }
      if (state.view === "integrations") renderIntegrations();
    });
  });
  document.querySelector("[data-analytics-reporter-new]")?.addEventListener("click", async () => {
    renderIntegrations();
    if (await analyticsReporterValue({ fresh: true })) {
      state.analyticsValueShown = true;
      showToast("New value issued. Paste it on your host; the old one keeps working for 24 hours.");
    }
    if (state.view === "integrations") renderIntegrations();
  });
}

function googleAdsHealth(integration) {
  const link = integration.configuration?.link_status;
  const health = integration.configuration?.health || {};
  if (link === "pending") return "accept Tin's request in Google Ads";
  if (link && link !== "active") return "invitation " + link + " · send it again";
  if (!health.checked_at) return "linked · check the account";
  if (health.account_status && health.account_status !== "ENABLED") return "account not enabled";
  if (!health.billing_approved) return "billing missing in Google Ads";
  if (!health.conversion_actions_with_data) return "no conversions recorded yet";
  return "ready for workflows";
}

function stripeHealth(integration) {
  const config = integration.configuration || {};
  if (integration.status === "needs_attention") return "Stripe rejected the key · enter a new one";
  const mode = config.livemode ? "" : "test mode · ";
  if ((config.missing_permissions || []).length) return `${mode}some reads not allowed`;
  return `${mode}ready for workflows`;
}

const STRIPE_READS = {
  "subscriptions.read": "subscriptions",
  "customers.read": "customers",
  "invoices.read": "invoices",
  "prices.read": "prices",
  "charges.read": "charges",
};

function renderStripeExpanded(integration) {
  const config = integration.configuration || {};
  const granted = (config.granted_capabilities || []).map((item) => STRIPE_READS[item] || item);
  const missing = config.missing_permissions || [];
  const checkedLabel = integration.last_checked_at ? `checked ${timeLabel(integration.last_checked_at)}` : "not checked yet";
  const prompt = integration.status === "needs_attention"
    ? `<p class="integration-setup-prompt" role="status"><strong>Stripe rejected the stored key.</strong> It may have been deleted or expired. Enter a new restricted key.</p>`
    : missing.length
      ? `<p class="integration-setup-prompt" role="status">The key cannot read ${escapeHtml(missing.join(", "))}. Give it Read access to them in Stripe (Developers, API keys, edit the Tin key), then check again.</p>`
      : "";
  return `<div class="integration-expanded">
    ${prompt}
    <div class="integration-detail-row"><span class="integration-detail-label">Account</span><span class="integration-detail-value">${escapeHtml(integration.external_account_label || "Stripe")}</span></div>
    <div class="integration-detail-row"><span class="integration-detail-label">Mode</span><span class="integration-detail-value">${config.livemode ? "Live data" : "Test mode · sandbox data only"}</span></div>
    <div class="integration-detail-row">
      <span class="integration-detail-label">Access</span>
      <span class="integration-detail-value" title="Tin stores the restricted key encrypted and only ever reads with it. Workflows receive projected records, never the key. Full customer email addresses and names are included in customer records.">read only · ${escapeHtml(granted.join(", ") || "nothing yet")}</span>
    </div>
    <div class="integration-detail-row">
      <span class="integration-detail-label">Unlocks</span>
      <span class="integration-detail-value is-muted">${escapeHtml((integration.unlocks || []).join(" · "))}</span>
    </div>
    <div class="integration-control-footer">
      <span>connected ${escapeHtml(integration.connected_at ? timeLabel(integration.connected_at) : "recently")} · via restricted key · ${escapeHtml(checkedLabel)}</span>
      <button class="integration-reconnect" type="button" data-stripe-refresh>Check again</button>
      <button class="integration-reconnect" type="button" data-integration-connect="payments.stripe">Replace key</button>
      <button class="integration-disconnect" type="button" data-integration-disconnect="payments.stripe">Disconnect</button>
      <button class="integration-done" type="button" data-integration-expand="payments.stripe">Done</button>
    </div>
  </div>`;
}

function renderXIntegrationExpanded(integration) {
  const granted = new Set(integration.configuration?.granted_capabilities || []);
  const capabilityRows = [
    ["x.posts.read", "Read your own posts"],
    ["x.posts.publish", "Publish posts you approve"],
    ["x.media.upload", "Upload media for approved posts"],
    ["x.public.read", "Read public posts"],
    ["x.bookmarks.read", "Read bookmarks"],
    ["x.likes.read", "Read likes"],
    ["x.feed.read", "Read Following feed"],
    ["x.follows.write", "Follow and unfollow"],
    ["x.lists.manage", "Manage Lists"],
  ];
  // Connecting asks for everything; a connection made before that reconnects once.
  const missingAccess = capabilityRows.some(([key]) => !granted.has(key));
  return `<div class="integration-expanded">
    ${integration.status === "needs_attention" ? `<p class="integration-setup-prompt" role="status"><strong>X needs reconnecting.</strong> Tin cannot use this connection until access is restored.</p>` : ""}
    <div class="integration-detail-row"><span class="integration-detail-label">Account</span><span class="integration-detail-value">${escapeHtml(integration.external_account_label || "Connected X account")}</span></div>
    <div class="integration-detail-row"><span class="integration-detail-label">Access</span><span class="integration-detail-value">${capabilityRows.map(([key, label]) => `${granted.has(key) ? "✓" : "○"} ${escapeHtml(label)}`).join(" · ")}</span></div>
    <div class="integration-detail-row"><span class="integration-detail-label">Unlocks</span><span class="integration-detail-value is-muted">${escapeHtml((integration.unlocks || []).join(" · "))}</span></div>
    <p class="integration-setup-prompt">Drafting never posts to X. Tin publishes only the exact post you preview and confirm. Bookmarks, likes and the Following feed stay private: only the person who connected X can read them.</p>
    <div class="integration-control-footer">
      <span>connected ${escapeHtml(integration.connected_at ? timeLabel(integration.connected_at) : "recently")} · ${escapeHtml(integration.last_checked_at ? `checked ${timeLabel(integration.last_checked_at)}` : "not checked yet")}</span>
      ${integration.status === "needs_attention" || missingAccess ? `<button class="integration-reconnect" type="button" data-integration-connect="social.x">Reconnect</button>` : ""}
      <button class="integration-disconnect" type="button" data-integration-disconnect="social.x">Disconnect</button>
      <button class="integration-done" type="button" data-integration-expand="social.x">Done</button>
    </div>
  </div>`;
}

// The accounts this member can post as: the project's pages, and only their own profile. A
// teammate's profile shows only under Manage, and in what disconnecting would stop.
function linkedInPostingAccounts(integration, { everyone = false } = {}) {
  return (integration.configuration?.accounts || [])
    .filter((account) => account.active && (everyone || account.can_post !== false));
}

function linkedInPostingHealth(integration) {
  if (integration.status === "needs_attention") return "reconnect required";
  const count = linkedInPostingAccounts(integration).length;
  return `approved posts only · ${count} ${count === 1 ? "account" : "accounts"}`;
}

// LinkedIn is two connections and two cards. Reading and sending use the member's own session,
// through Tin for Chrome; posting is a LinkedIn sign-in (through Zernio) for the project's
// pages and profiles. People connected one when they were asked for the other.
const LINKEDIN_READING = "network.linkedin";
const LINKEDIN_POSTING = "social.linkedin";
const LINKEDIN_PARTS = [LINKEDIN_READING, LINKEDIN_POSTING];
// How long a setup may say Finishing; the team's alert (ops_watch) waits as long.
const LINKEDIN_FINISH_MS = 10 * 60 * 1000;

// available, connected, finishing (paired, cloud setup still running), unfinished (never chose
// where Tin works, or the cloud setup never got there) or dropped (it worked, and LinkedIn signed
// the saved session out).
function linkedInState(reading) {
  if (!reading?.connection_id) return "available";
  if (linkedInSetupReady(reading)) return "connected";
  const config = reading.configuration || {};
  if (!config.collection_permission) return "unfinished";
  if (["reconnect", "available"].includes(config.session_state)) return "dropped";
  // The extension stops trying after some answers, so an old setup needs the person again.
  return Date.now() - Date.parse(config.collection_permission.confirmed_at) < LINKEDIN_FINISH_MS ? "finishing" : "unfinished";
}

// The integrations as the page lists them: LinkedIn's own account first, then posting, where
// the first of them stood, with the status a person would give each.
function listedIntegrations(integrations) {
  const parts = LINKEDIN_PARTS.map((key) => integrations.find((item) => item.key === key)).filter(Boolean).map((item) => {
    if (item.key !== LINKEDIN_READING) return item;
    const setup = linkedInState(item);
    const needs = ["dropped", "unfinished"].includes(setup) || (setup === "connected" && window.TinRequests.needsYou(state.linkedInRequests));
    return { ...item, status: needs ? "needs_attention" : setup };
  });
  const first = integrations.findIndex((item) => LINKEDIN_PARTS.includes(item.key));
  return integrations.flatMap((item, index) => index === first ? parts : LINKEDIN_PARTS.includes(item.key) ? [] : [item]);
}

function linkedInCardShell({ key, name, kinds, unlocks, integration, primary, health, actions, details }) {
  const connected = Boolean(integration.connection_id);
  const expanded = connected && state.expandedIntegration === key;
  return `<article class="integration-card linkedin-card ${connected ? "is-connected" : "is-available"} ${integration.status === "needs_attention" ? "is-needs-setup" : ""} ${expanded ? "is-expanded" : ""}" data-linkedin-card="${key}">
    <div class="integration-card-row">
      <span class="integration-badge" aria-hidden="true"><img src="/assets/integrations/linkedin.svg" alt="" /></span>
      <span class="integration-identity">
        <strong class="integration-name">${name}</strong>
        <code class="integration-key">${kinds}</code>
      </span>
      ${connected
        ? `<span class="integration-primary">${escapeHtml(primary)}</span>
        <span class="integration-health" title="${escapeHtml(health)}">${escapeHtml(health)}</span>
        ${integrationConfigure(key, expanded)}${actions}`
        : `<span class="integration-unlocks">${unlocks}</span>
        <button class="integration-connect" type="button" data-integration-connect="${key}">Connect</button>`}
    </div>
    ${expanded ? `<div class="integration-expanded linkedin-expanded">${details()}</div>` : ""}
  </article>`;
}

function renderLinkedInCard(reading) {
  const setup = linkedInState(reading);
  const held = setup === "connected" && window.TinRequests.needsYou(state.linkedInRequests);
  const fix = { dropped: "Reconnect", unfinished: "Finish setup" }[setup];
  return linkedInCardShell({
    key: LINKEDIN_READING,
    name: "LinkedIn",
    kinds: "your account · reading · sending",
    unlocks: "reads your posts and who engaged, sends requests",
    integration: reading,
    primary: linkedInAccountLabel(reading),
    health: held ? "sending paused" : linkedInHealth(reading),
    actions: fix
      ? `<button class="integration-fix" type="button" data-integration-connect="${LINKEDIN_READING}" aria-haspopup="dialog">${fix}</button>`
      : integrationTag(held ? "needs" : setup),
    details: () => `${linkedInReadingPart(reading)}
      ${window.TinRequests.sendingRow(state.linkedInRequests)}
      ${linkedInFooter(LINKEDIN_READING, "Each teammate connects their own LinkedIn.")}`,
  });
}

function renderLinkedInPostingCard(posting) {
  const needs = posting.status === "needs_attention";
  return linkedInCardShell({
    key: LINKEDIN_POSTING,
    name: "LinkedIn posting",
    kinds: "your profile or company page",
    unlocks: "publishes the posts you approve",
    integration: posting,
    primary: linkedInPostingAccounts(posting).map((account) => account.name).filter(Boolean).join(", ") || "No account can post",
    health: linkedInPostingHealth(posting),
    actions: needs
      ? `<button class="integration-fix" type="button" data-integration-connect="${LINKEDIN_POSTING}">Reconnect</button>`
      : integrationTag("connected"),
    details: () => `${linkedInPostingPart(posting)}${linkedInFooter(LINKEDIN_POSTING, "")}`,
  });
}

function linkedInFooter(key, note) {
  return `<div class="integration-control-footer">
    <span class="linkedin-footnote">${note}</span>
    <button type="button" class="integration-disconnect" data-linkedin-disconnect="${key}">Disconnect</button>
    <button type="button" class="integration-done" data-integration-expand="${key}">Done</button>
  </div>`;
}

function linkedInPart(label, main, { meta = "", action = "", needs = "", extra = "" } = {}) {
  return `<div class="linkedin-part">
    <span class="linkedin-part-label">${escapeHtml(label)}</span>
    <div class="linkedin-part-body">
      <span class="linkedin-part-main">${escapeHtml(main)}</span>
      ${meta ? `<code class="linkedin-part-meta">${escapeHtml(meta)}</code>` : ""}
      ${needs ? `<p class="linkedin-part-needs" role="status">${escapeHtml(needs)}</p>` : ""}
      ${extra}
    </div>
    ${action}
  </div>`;
}

function linkedInPostingPart(posting) {
  const accounts = posting.configuration?.accounts || [];
  const yours = accounts.filter((account) => account.can_post !== false);
  const active = yours.filter((account) => account.active).map((account) => account.name);
  const lapsed = yours.filter((account) => !account.active).map((account) => account.name);
  const needs = posting.status === "needs_attention"
    ? "LinkedIn needs reconnecting. No connected account can post. Connect again and pick yourself or a page."
    : lapsed.length ? `${lapsed.join(", ")} ${lapsed.length === 1 ? "needs" : "need"} reconnecting.` : "";
  const managing = state.linkedInManaging;
  const manage = managing ? `<div class="linkedin-part-manage">
      ${accounts.map((account) => `<span><code>${account.kind === "organization" ? "page" : "profile"}</code> ${escapeHtml(account.name)}${account.can_post === false ? ` · only ${escapeHtml(String(account.name || "").trim().split(/\s+/)[0] || "its owner")} posts as it` : account.active ? "" : " · needs reconnecting"}</span>`).join("") || "<span>No account connected</span>"}
      <p>Drafting never posts to LinkedIn. Tin publishes only the exact post you preview and confirm, as the account you choose for it.</p>
      <div>
        <button class="integration-reconnect" type="button" data-linkedin-posting-refresh>Check again</button>
        <button class="integration-reconnect" type="button" data-integration-connect="social.linkedin">${posting.status === "needs_attention" ? "Reconnect" : "Add accounts"}</button>
      </div>
    </div>` : "";
  return linkedInPart("Posting", `${active.join(", ") || "No account can post"} · approved posts only`, {
    meta: "LinkedIn sign-in · pages for everyone, your profile only for you",
    needs,
    extra: manage,
    action: posting.status === "needs_attention"
      ? `<button class="linkedin-part-action is-needs" type="button" data-integration-connect="social.linkedin">Reconnect</button>`
      : `<button class="linkedin-part-action" type="button" data-linkedin-manage aria-expanded="${managing}">Manage</button>`,
  });
}

function linkedInReadingPart(reading) {
  const config = reading.configuration || {};
  const mode = { cloud_preferred: "cloud with browser backup", cloud_only: "cloud only", local_only: "this browser only" }[config.collection_permission?.mode];
  const checked = config.session_verified_at ? `checked ${timeLabel(config.session_verified_at)}`
    : reading.last_checked_at ? `checked ${timeLabel(reading.last_checked_at)}`
      : `connected ${reading.connected_at ? timeLabel(reading.connected_at) : "recently"}`;
  const ready = linkedInSetupReady(reading);
  const health = linkedInHealth(reading);
  return linkedInPart("Reading", `Your posts and who engaged · ${mode || "setup not finished"}`, {
    meta: `Tin for Chrome · your own session · ${checked}`,
    needs: ready ? "" : `${health.charAt(0).toUpperCase()}${health.slice(1)}.`,
    action: ready ? `<button class="linkedin-part-action" type="button" data-integration-connect="${LINKEDIN_READING}" aria-haspopup="dialog">Settings</button>`
      : linkedInState(reading) === "finishing" ? `<button class="linkedin-part-action" type="button" data-integration-connect="${LINKEDIN_READING}" aria-haspopup="dialog">Check setup</button>` : "",
  });
}

function renderIntegrationExpanded(integration) {
  if (integration.key === "payments.stripe") return renderStripeExpanded(integration);
  if (integration.key === "social.x") return renderXIntegrationExpanded(integration);
  const selected = integrationSelection(integration) || "";
  const isPostHog = integration.key === "analytics.posthog";
  const resourceLabel = integration.key === "infra.github" ? "Website repository" : isPostHog ? "PostHog project" : "Search property";
  const isWorkspace = integration.key === "workspace.google";
  const isAds = integration.key === "ads.google";
  const isGitHubAccount = integration.key === "infra.github_user";
  const setupPrompt = RESOURCE_SCOPED_INTEGRATIONS.has(integration.key) && !selected
    ? `<p class="integration-setup-prompt" role="status"><strong>Finish setup.</strong> OAuth is connected, but workflows cannot use ${escapeHtml(integration.name)} until you choose a ${escapeHtml(integrationResourceNoun(integration.key))} for ${escapeHtml(state.project.name)}.</p>`
    : integration.status === "needs_attention" && isPostHog
      ? `<p class="integration-setup-prompt" role="status"><strong>PostHog needs reconnecting.</strong> It no longer accepts Tin's access. Reconnect to keep reading ${escapeHtml(integration.external_account_label || "the project")}.</p>`
    : integration.status === "needs_attention" && isGitHubAccount
      ? `<p class="integration-setup-prompt" role="status"><strong>GitHub needs reconnecting.</strong> The authorization was revoked or expired. Reconnect before approving list submissions.</p>`
      : "";
  const workspaceCanSend = (integration.configuration?.granted_capabilities || []).includes("gmail.messages.send");
  const accessValue = integration.key === "infra.github"
    ? "selected repositories · Contents + Pull requests write"
    : isPostHog
      ? `read only · ${(integration.configuration?.granted_capabilities || []).map((item) => item.replace(".read", "")).join(", ") || "nothing yet"} · ${String(integration.configuration?.region || "").toUpperCase()} Cloud`
    : isGitHubAccount
      ? "public repositories · fork + pull request + issue, only for submissions you approve"
    : isAds
      ? "one linked account · campaign read + write via Tin's manager account"
    : isWorkspace
      ? workspaceCanSend
        ? "Gmail read + send · Calendar read"
        : "Gmail + Calendar read"
      : "read only · search performance + indexing signals";
  const accessCopy = integration.key === "infra.github"
    ? "By installing the Tin GitHub App, you opt in to Contents and Pull requests write access for only the repositories granted in GitHub. Tin uses short-lived installation tokens; it never stores a personal access token."
    : isPostHog
      ? "Tin stores encrypted PostHog OAuth tokens with read scopes only and reads the one project chosen here. Workflows receive small projected records and bounded query results, never the tokens. HogQL reads must be one SELECT with a LIMIT of at most 1000."
    : isGitHubAccount
      ? "GitHub grants this as access to your public repositories. Tin stores the token encrypted and uses it for one job: after you approve an exact awesome-list submission, it forks that list to your account and opens one pull request or issue as you. It never pushes to your own repositories. Disconnecting here also revokes the grant in GitHub."
    : isAds
      ? "Tin's manager account is linked to your Google Ads account by an invitation you accept inside Google Ads. Tin stores no Google credential of yours. Every campaign change waits for your approval; removing the manager in Google Ads ends Tin's access at once."
    : isWorkspace
      ? workspaceCanSend
        ? "Tin stores an encrypted Google refresh token. Workflow sandboxes receive only short-lived, run-bound Tin tools and never receive Google credentials. Campaigns still require explicit review before Tin sends anything."
        : "Tin stores an encrypted Google refresh token. Workflow sandboxes receive only short-lived, run-bound Tin tools and never receive Google credentials. Enable sending to run approved email campaigns."
      : "Tin requests Search Console read-only access. It cannot edit your site, indexing settings, or Google account.";
  let selectionControl;
  if (isWorkspace || isGitHubAccount) {
    selectionControl = `<div class="integration-detail-row"><span class="integration-detail-label">Account</span><span class="integration-detail-value">${escapeHtml(integration.external_account_label || integration.name)}</span></div>`;
  } else if (isAds) {
    const link = integration.configuration?.link_status || "pending";
    const linkCopy = link === "active"
      ? "Linked to Tin's manager account."
      : link === "pending"
        ? "Invitation sent. In Google Ads open Admin, then Access and security, then Managers, and accept the request from Tin Computer."
        : `The invitation is ${escapeHtml(link)}. Send it again to link the account.`;
    selectionControl = `<div class="integration-detail-row"><span class="integration-detail-label">Account</span><span class="integration-detail-value">${escapeHtml(integration.external_account_label || "Google Ads")}</span></div>
      <p class="integration-setup-prompt" role="status">${linkCopy} <button class="integration-row-action" type="button" data-integration-refresh="${escapeHtml(integration.key)}">Check again</button>${link !== "active" && link !== "pending" ? ` <button class="integration-row-action" type="button" data-integration-connect="${escapeHtml(integration.key)}">Send again</button>` : ""}</p>`;
  } else {
    selectionControl = selected
      ? `<div class="integration-detail-row"><span class="integration-detail-label">${escapeHtml(resourceLabel)}</span><span class="integration-detail-value">${escapeHtml(isPostHog ? integration.external_account_label || selected : selected)}</span></div>`
      : "";
    const others = selected && integration.key === "infra.github" ? codeRepositories(integration) : [];
    if (others.length) {
      selectionControl += `<div class="integration-detail-row"><span class="integration-detail-label">Also reads</span><span class="integration-detail-value">${escapeHtml(others.join(", "))}</span></div>`;
    }
  }
  const connectedLabel = integration.connected_at ? timeLabel(integration.connected_at) : "recently";
  const checkedLabel = integration.last_checked_at
    ? `checked ${timeLabel(integration.last_checked_at)}`
    : "not checked yet";
  return `<div class="integration-expanded">
    ${setupPrompt}
    ${selectionControl ? `<div class="integration-selection-row">${selectionControl}</div>` : ""}
    <div class="integration-detail-row">
      <span class="integration-detail-label">Access</span>
      <span class="integration-detail-value" title="${escapeHtml(accessCopy)}">${escapeHtml(accessValue)}</span>
    </div>
    <div class="integration-detail-row">
      <span class="integration-detail-label">Unlocks</span>
      <span class="integration-detail-value is-muted">${escapeHtml((integration.unlocks || []).join(" · "))}</span>
    </div>
    <div class="integration-control-footer">
      <span>connected ${escapeHtml(connectedLabel)} · via ${isAds ? "manager invitation" : "OAuth"} · ${escapeHtml(checkedLabel)}</span>
      ${isWorkspace && !workspaceCanSend ? `<button class="integration-reconnect" type="button" data-integration-upgrade="${escapeHtml(integration.key)}">Enable sending</button>` : ""}
      ${integration.status === "needs_attention" ? `<button class="integration-reconnect" type="button" data-integration-connect="${escapeHtml(integration.key)}">Reconnect</button>` : ""}
      <button class="integration-disconnect" type="button" data-integration-disconnect="${escapeHtml(integration.key)}">Disconnect</button>
      <button class="integration-done" type="button" data-integration-expand="${escapeHtml(integration.key)}">Done</button>
    </div>
  </div>`;
}

async function toggleIntegration(providerKey) {
  if (providerKey.startsWith("custom.api.")) {
    await openCustomApi(state.integrations.find(item => item.key === providerKey));
    return;
  }
  state.analyticsLine = false;
  state.analyticsConfirm = false;
  state.analyticsValueShown = false;
  if (state.expandedIntegration === providerKey) {
    state.expandedIntegration = null;
    renderIntegrations();
    return;
  }
  state.expandedIntegration = providerKey;
  renderIntegrations();
}

// "Set up" and "Configure" open the same question the connection asked, with the row's
// details (access, disconnect) left open underneath for when it closes.
function configureIntegrationResource(providerKey) {
  if (state.expandedIntegration !== providerKey) {
    state.expandedIntegration = providerKey;
    renderIntegrations();
  }
  chooseIntegrationResource(providerKey);
}

async function openCustomApi(connection = null) {
  const context = currentProjectContext();
  if (!context.projectId) return;
  try {
    await window.TinProjectConnections.open({ api, projectId: context.projectId, connection, done: async () => {
      const integrations = await api(`/api/projects/${encodeURIComponent(context.projectId)}/integrations`);
      if (!isCurrentProjectContext(context)) return;
      state.integrations = integrations;
      renderIntegrations();
      showToast("API connection saved. Access is verified by a successful workflow request.");
    } });
  } catch (error) { showToast(error.message); }
}

async function promptForIntegrationResource(providerKey) {
  if (!RESOURCE_SCOPED_INTEGRATIONS.has(providerKey)) return;
  const integration = state.integrations.find((item) => item.key === providerKey);
  const selected = integrationSelection(integration);
  if (!integration?.connection_id || selected) return;
  await chooseIntegrationResource(providerKey);
}

function linkedInAccountLabel(integration) {
  return integration.external_account_label || integration.configuration?.actor?.name || integration.configuration?.actor?.profile_url || "LinkedIn account connected";
}

function linkedInSetupReady(integration) {
  const config = integration.configuration || {};
  return config.collection_permission?.mode === "local_only" ||
    (config.collection_permission && config.session_state === "available" && Date.parse(config.session_expires_at) > Date.now());
}

function linkedInHealth(integration) {
  const config = integration.configuration || {}, permission = config.collection_permission;
  if (!permission) return "choose where Tin works";
  if (permission.mode === "local_only") return "reading · only while Chrome is open";
  const setup = linkedInState(integration);
  if (setup === "dropped") return "signed out of LinkedIn";
  if (setup === "finishing") return "finishing setup";
  if (setup === "unfinished") return "setup didn't finish";
  const does = state.linkedInRequests?.offered && state.linkedInRequests.sending?.on ? "reading and sending" : "reading";
  return `${does}${config.session_verified_at ? ` · checked ${timeLabel(config.session_verified_at)}` : ""}`;
}

function linkedInMessage(type, payload = {}, timeoutMs = 5000) {
  return new Promise((resolve, reject) => {
    const id = crypto.randomUUID();
    const timeout = setTimeout(() => {window.removeEventListener("message", listener);reject(new Error("extension_unavailable"));}, timeoutMs);
    function listener(event) {
      if (event.source !== window || event.origin !== location.origin || event.data?.source !== "tin.linkedin.collection.v3" || event.data.id !== id) return;
      clearTimeout(timeout);window.removeEventListener("message", listener);
      if (event.data.ok) resolve(event.data.payload);
      else reject(new Error(event.data.error || "extension_unavailable"));
    }
    window.addEventListener("message", listener);
    window.postMessage({source:"tin.dashboard.collection.v3",type,id,...payload},location.origin);
  });
}

function linkedInSetupError(code) {
  return {
    extension_unavailable:"Install or update the Tin extension, then refresh this Tin tab.",
    open_linkedin_tab:"Open LinkedIn and sign in, then check again.",
    account_unavailable:"Sign in to LinkedIn in this Chrome profile, then check again.",
    account_changed:"The LinkedIn account changed. Check again before connecting.",
    session_expired:"LinkedIn needs you to sign in again. Open LinkedIn, then try connecting again.",
    challenge:"LinkedIn needs your attention. Open LinkedIn and finish its sign-in check, then try again.",
    rate_limited:"LinkedIn asked us to wait. Try connecting again later.",
    access_denied:"LinkedIn did not allow this connection. Check your account on LinkedIn before trying again.",
    unsupported_identity:"Tin could not confirm the LinkedIn account. Refresh LinkedIn and try again.",
    account_owner_required:"Only the person who connected this LinkedIn account can change its settings.",
    collection_active:"A collection is running. Stop it or let it finish before reconnecting.",
    pairing_expired:"Setup timed out. Check again to continue.",
    legacy_retirement_pending:"The earlier Tin connection is still closing. Try connecting again shortly.",
    update_extension:"Update the Tin extension to version 0.4 or later, then refresh this Tin tab.",
    refresh_linkedin_context:"Tin could not finish reading LinkedIn. Keep LinkedIn open and try again.",
    search_setup_unavailable:"Tin could not prepare LinkedIn search. Keep LinkedIn open and try again.",
    ambiguous_search_contract:"Tin could not confirm LinkedIn search. Refresh LinkedIn and try again.",
    cloud_setup_pending:"Cloud setup did not finish. Keep LinkedIn open and try again.",
    invalid_session:"Tin couldn't use the LinkedIn sign-in in this Chrome profile. Sign out of LinkedIn and back in, then try again.",
    login_or_checkpoint:"LinkedIn needs your attention. Open LinkedIn and finish its sign-in check, then try again.",
    platform_limit:"LinkedIn asked us to wait. Try connecting again later.",
    // Chrome found a LinkedIn tab but wouldn't let Tin for Chrome read it.
    browser_unavailable:"Tin for Chrome couldn't read your LinkedIn tab. Reload LinkedIn in this Chrome profile, then check again.",
    untrusted_origin:"Open Tin at app.tin.computer in Chrome, then check again.",
  }[code] || `LinkedIn could not connect${/^[a-z_]{1,60}$/.test(code || "") ? ` (${code})` : ""}. Check that it is open in this Chrome profile, then try again.`;
}

// Connecting LinkedIn shows only the next missing step and moves on by itself: Tin asks the
// extension every few seconds while the dialog waits, and says when it is done.
const LINKEDIN_STORE_URL = "https://chromewebstore.google.com/detail/tin-computer-for-linkedin/eanmnipacaadfahphbcijncgpfkdcbec";
const LINKEDIN_CHECK_MS = 2500;
const LINKEDIN_RESUME_KEY = "tin-linkedin-setup";
const LINKEDIN_RESUME_MS = 15 * 60 * 1000;
const LINKEDIN_WAITING = new Set(["checking", "install", "update", "signin"]);
const LINKEDIN_SIGNED_OUT = new Set(["open_linkedin_tab", "account_unavailable", "account_logged_out", "session_expired", "login_or_checkpoint"]);
const LINKEDIN_STOPS = new Set(["account_changed", "session_expired", "challenge", "rate_limited", "access_denied", "unsupported_identity", "refresh_linkedin_context", "search_setup_unavailable", "ambiguous_search_contract", "login_or_checkpoint", "platform_limit", "invalid_session"]);
const LINKEDIN_MODES = {
  cloud_preferred: ["Cloud with browser backup", "Browser backup needs Chrome open and may open a LinkedIn tab."],
  cloud_only: ["Cloud only", ""],
  local_only: ["This browser only", ""],
};
// null until the page has asked; it only decides whether Connect can open the store at once.
let linkedInExtension = null;
let linkedInWatch = null;

// The store has the extension for desktop Chromium browsers only.
function linkedInBrowserSupported() {
  const agent = navigator.userAgent;
  return /Chrome|Chromium/.test(agent) && !/Mobile|Android/.test(agent);
}

function linkedInStoreUrl(choice) {
  return choice.existing?.setup_url || LINKEDIN_STORE_URL;
}

// A newly added extension reaches an open Tin tab only after a refresh, so a refresh reopens the setup.
function rememberLinkedInSetup(projectId) {
  try {
    if (projectId) window.sessionStorage.setItem(LINKEDIN_RESUME_KEY, JSON.stringify({ project: projectId, at: Date.now() }));
    else window.sessionStorage.removeItem(LINKEDIN_RESUME_KEY);
  } catch (_ignored) {
    // Without session storage a refresh just closes the dialog.
  }
}

function linkedInSetupToResume(projectId) {
  try {
    const saved = JSON.parse(window.sessionStorage.getItem(LINKEDIN_RESUME_KEY) || "null");
    return saved?.project === projectId && Date.now() - saved.at < LINKEDIN_RESUME_MS;
  } catch (_ignored) {
    return false;
  }
}

function linkedInScope(choice) {
  if (choice.mode === "local_only") return "Tin reads LinkedIn only while Chrome is open. It sends no connection requests.";
  return choice.sends
    ? "Tin reads LinkedIn and sends your connection requests, even while Chrome is closed."
    : "Tin reads LinkedIn, even while Chrome is closed.";
}

function linkedInAccountStep(choice) {
  const name = choice.account.name || choice.account.profile_url || "Your signed-in LinkedIn account";
  const [, note] = LINKEDIN_MODES[choice.mode];
  return `<div class="linkedin-account"><i aria-hidden="true">${escapeHtml(name.charAt(0).toUpperCase())}</i><span>${escapeHtml(name)}</span></div>
    <p class="linkedin-scope">${linkedInScope(choice)} ${choice.changing ? "" : `<button type="button" class="linkedin-change" data-linkedin-change>Change</button>`}</p>
    ${choice.changing ? `<fieldset class="linkedin-modes"><legend>Where should Tin work?</legend>
      ${Object.entries(LINKEDIN_MODES).map(([mode, [label]]) => `<label><input type="radio" name="linkedin_mode" value="${mode}" ${mode === choice.mode ? "checked" : ""}> ${label}</label>`).join("")}
      <p>${choice.mode === "local_only" ? "Your LinkedIn login stays in this browser." : `Tin securely stores your LinkedIn login and refreshes it while Chrome is open.${note ? ` ${note}` : ""}`} Disconnect here anytime.</p>
    </fieldset>` : ""}`;
}

function linkedInStepView(choice) {
  const store = `<p class="linkedin-scope"><button type="button" class="linkedin-change" data-linkedin-store>Open Chrome Web Store</button></p>`;
  return {
    checking: { title: "Connect your LinkedIn", copy: "Looking for Tin for Chrome and your LinkedIn.", action: "Checking…", busy: true },
    browser: { title: "Open Tin in Chrome", copy: "LinkedIn connects through Tin for Chrome, on a computer. Open this page there to continue.", action: "Done", only: true },
    install: { title: "Add Tin for Chrome", copy: "Once it's added, refresh this page.", action: choice.opened ? "Refresh this page" : "Open Chrome Web Store", body: choice.opened ? store : "" },
    update: { title: "Update Tin for Chrome", copy: "This version is too old to connect. Update it, then refresh this page.", action: choice.opened ? "Refresh this page" : "Open Chrome Web Store", body: choice.opened ? store : "" },
    signin: { title: "Open LinkedIn", copy: "Sign in if it asks, and keep the tab open. Setup continues here.", action: "Open LinkedIn" },
    account: { title: "Connect your LinkedIn", copy: "", action: choice.failed ? "Try again" : choice.settings ? "Save" : "Connect", body: choice.account ? linkedInAccountStep(choice) : "" },
    working: { title: "Connecting your LinkedIn", copy: "This can take up to a minute. Keep Chrome open.", action: "Connecting…", busy: true },
    stopped: { title: "Refresh to continue", copy: "Tin for Chrome stopped answering this page. Refresh it and setup carries on.", action: "Refresh this page" },
    almost: { title: "Almost connected", copy: "LinkedIn is slow to answer. Tin keeps trying, so you can close this. The LinkedIn card shows when it's ready.", action: "Done", only: true },
    done: {
      title: "LinkedIn is connected",
      copy: choice.cloudMissing ? "Cloud access isn't available here yet, so keep Chrome open while Tin reads LinkedIn."
        : choice.mode === "local_only" ? "Tin can now read your LinkedIn while Chrome is open."
          : choice.sends ? "Tin can now read your LinkedIn and send your connection requests." : "Tin can now read your LinkedIn.",
      action: "Done",
      only: true,
    },
  }[choice.step];
}

function showLinkedInStep(choice, step = choice.step) {
  if (state.linkedInChoice !== choice) return;
  const moved = choice.step !== step;
  choice.step = step;
  const view = linkedInStepView(choice);
  const confirm = integrationProjectForm.querySelector("[data-confirm-integration-project]");
  integrationProjectTitle.textContent = view.title;
  integrationProjectCopy.textContent = view.copy;
  integrationProjectCopy.hidden = !view.copy;
  integrationProjectOptions.innerHTML = view.body ? `<div class="linkedin-setup">${view.body}</div>` : "";
  confirm.textContent = view.action;
  confirm.disabled = Boolean(view.busy);
  integrationProjectForm.querySelector("[data-cancel-integration-project]").hidden = Boolean(view.only);
  integrationProjectOptions.querySelector("[data-linkedin-store]")?.addEventListener("click", () => openLinkedInStore(choice));
  integrationProjectOptions.querySelector("[data-linkedin-change]")?.addEventListener("click", () => {
    choice.changing = true;
    showLinkedInStep(choice);
    integrationProjectOptions.querySelector("input:checked").focus();
  });
  integrationProjectOptions.querySelectorAll('[name="linkedin_mode"]').forEach((input) => {
    input.addEventListener("change", () => {
      choice.mode = input.value;
      showLinkedInStep(choice);
      integrationProjectOptions.querySelector("input:checked").focus();
    });
  });
  if (moved) showIntegrationDialogError(null);
  if (moved && !view.busy) confirm.focus();
}

function openLinkedInStore(choice) {
  window.open(linkedInStoreUrl(choice), "_blank", "noopener");
  choice.opened = true;
  rememberLinkedInSetup(choice.context.projectId);
}

function refreshLinkedInSetup(choice) {
  rememberLinkedInSetup(choice.context.projectId);
  window.location.reload();
}

async function chooseLinkedInConnection(context) {
  const existing = state.integrations.find((item) => item.key === LINKEDIN_READING);
  const setup = linkedInState(existing);
  const choice = {
    context,
    existing,
    step: null,
    account: null,
    mode: existing?.configuration?.collection_permission?.mode || "cloud_preferred",
    sends: Boolean(state.linkedInRequests?.offered),
    settings: setup === "connected",
    changing: setup === "connected",
    // Whoever was connected already agreed to this; the same person signing in is enough.
    reconnect: setup !== "connected" && Boolean(existing?.configuration?.collection_permission),
    misses: 0,
  };
  state.linkedInChoice = choice;
  integrationProjectOptions.setAttribute("aria-label", "LinkedIn setup");
  integrationProjectOptions.removeAttribute("role");
  integrationProjectCopy.setAttribute("aria-live", "polite");
  const absent = linkedInExtension === false;
  if (absent && linkedInBrowserSupported()) {
    // Known to be missing: this click goes straight to the store, with the dialog waiting here.
    openLinkedInStore(choice);
  }
  integrationProjectDialog.showModal();
  showLinkedInStep(choice, !absent ? "checking" : linkedInBrowserSupported() ? "install" : "browser");
  await checkLinkedInSetup(choice);
}

// One look at what is still missing; books the next one while the dialog waits.
async function checkLinkedInSetup(choice) {
  window.clearTimeout(choice.timer);
  if (choice.looking || state.linkedInChoice !== choice || !LINKEDIN_WAITING.has(choice.step)) return;
  choice.looking = true;
  const step = await nextLinkedInStep(choice);
  choice.looking = false;
  if (state.linkedInChoice !== choice || !isCurrentProjectContext(choice.context)) return;
  if (step !== choice.step) showLinkedInStep(choice, step);
  if (step === "signin" && choice.note) showIntegrationDialogError(choice.note);
  if (step === "account" && choice.reconnect && choice.account.key === choice.existing?.configuration?.actor?.key) {
    await confirmLinkedInConnection();
    return;
  }
  if (LINKEDIN_WAITING.has(choice.step)) choice.timer = window.setTimeout(() => checkLinkedInSetup(choice), LINKEDIN_CHECK_MS);
}

async function nextLinkedInStep(choice) {
  let result;
  try {
    result = await linkedInMessage("DISCOVER", {}, choice.found ? 12000 : 5000);
  } catch (error) {
    if (state.linkedInChoice !== choice) return choice.step;
    if (error.message !== "extension_unavailable") {
      choice.note = linkedInSetupError(error.message);
      return "signin";
    }
    choice.misses += 1;
    // It answered before: one slow answer is not a missing extension.
    if (choice.found) return choice.misses > 2 ? "stopped" : choice.step;
    linkedInExtension = false;
    if (choice.step === "update") return "update";
    return linkedInBrowserSupported() ? "install" : "browser";
  }
  linkedInExtension = true;
  choice.found = true;
  choice.misses = 0;
  if (result?.protocol !== 4) return "update";
  if (!result.account) {
    const reason = result.reason || "open_linkedin_tab";
    choice.waits = (choice.waits || 0) + 1;
    // A LinkedIn tab that is still loading can't be read yet; give it a moment before saying so.
    if (!LINKEDIN_SIGNED_OUT.has(reason) && choice.waits < 3) return choice.step === "install" ? "checking" : choice.step;
    choice.note = LINKEDIN_SIGNED_OUT.has(reason) ? "" : linkedInSetupError(reason);
    return "signin";
  }
  choice.account = result.account;
  choice.deviceProject = result.project_id;
  return "account";
}

// The dialog's main button, whichever step is on screen.
async function confirmLinkedInStep() {
  const choice = state.linkedInChoice;
  if (choice.step === "stopped" || (choice.opened && ["install", "update"].includes(choice.step))) {
    refreshLinkedInSetup(choice);
  } else if (choice.step === "install" || choice.step === "update") {
    openLinkedInStore(choice);
    showLinkedInStep(choice);
  } else if (choice.step === "signin") {
    window.open("https://www.linkedin.com/feed/", "_blank", "noopener");
  } else if (choice.step === "account") {
    if (choice.recheck) {
      choice.recheck = choice.failed = false;
      showLinkedInStep(choice, "checking");
      await checkLinkedInSetup(choice);
      return;
    }
    await confirmLinkedInConnection();
  } else if (["browser", "almost", "done"].includes(choice.step)) {
    integrationProjectDialog.close();
  }
}

async function confirmLinkedInConnection() {
  const choice = state.linkedInChoice;
  if (!choice?.account || !isCurrentProjectContext(choice.context)) return;
  const current = () => state.linkedInChoice === choice && isCurrentProjectContext(choice.context);
  showLinkedInStep(choice, "working");
  try {
    const body = JSON.stringify({ actor: choice.account, mode: choice.mode, consent_version: 1 });
    const prefix = `/api/projects/${encodeURIComponent(choice.context.projectId)}/connection-collection`;
    // Existing pairing can update permission without replacing its device or active account.
    const sameAccount = choice.deviceProject === choice.context.projectId && choice.existing?.configuration?.actor?.key === choice.account.key;
    if (sameAccount) {
      await api(`${prefix}/preferences`, { method: "PUT", body });
    } else {
      const grant = await api(`${prefix}/pairing`, { method: "POST", body });
      const paired = await linkedInMessage("PAIR", { grant: grant.grant }, 30000);
      if (paired?.project_id !== choice.context.projectId) throw new Error("account_changed");
      choice.deviceProject = paired.project_id;
      choice.existing = { configuration: { actor: choice.account } };
    }
    choice.saved = true;
    await linkedInMessage("WAKE");
    const outcome = choice.mode === "local_only" ? "done" : await waitForLinkedInCloud(choice, current, 45000);
    if (!current()) return;
    rememberLinkedInSetup(null);
    showLinkedInStep(choice, outcome);
    if (outcome === "almost") await finishLinkedInCloud(choice, current);
  } catch (error) {
    if (!current()) return;
    if (error.message === "extension_unavailable") showLinkedInStep(choice, "stopped");
    else failLinkedInSetup(choice, error);
  }
}

function failLinkedInSetup(choice, error) {
  choice.failed = true;
  choice.recheck = ["account_changed", "pairing_expired", "session_expired", "challenge", "login_or_checkpoint", "open_linkedin_tab", "account_unavailable"].includes(error.message);
  showLinkedInStep(choice, "account");
  showIntegrationDialogError(linkedInSetupError(error.message));
}

// Whether Tin's own LinkedIn session works yet. Throws what LinkedIn or Tin refused.
async function linkedInCloudReady(choice) {
  const status = await linkedInMessage("DISCOVER", {}, 35000);
  if (LINKEDIN_STOPS.has(status.reason)) throw new Error(status.reason);
  if (status.project_id !== choice.context.projectId || (status.account && status.account.key !== choice.account.key)) throw new Error("account_changed");
  choice.cloudMissing = status.cloud_available !== true;
  return status.session_available === true || choice.cloudMissing;
}

// "done" once Tin's own LinkedIn session works, "almost" when LinkedIn is still slow to answer.
async function waitForLinkedInCloud(choice, current, forMs) {
  const deadline = Date.now() + forMs;
  while (Date.now() < deadline && current()) {
    if (await linkedInCloudReady(choice)) return "done";
    await new Promise((resolve) => setTimeout(resolve, 1000));
  }
  return "almost";
}

// The extension keeps retrying a slow LinkedIn by itself; the open dialog says so when it gets
// there. Some answers stop it until the person tries again: those are said too.
async function finishLinkedInCloud(choice, current) {
  while (current()) {
    await new Promise((resolve) => setTimeout(resolve, 5000));
    if (!current()) return;
    try {
      const ready = await linkedInCloudReady(choice);
      if (!current()) return;
      if (ready) {
        showLinkedInStep(choice, "done");
        return;
      }
    } catch (error) {
      if (!current()) return;
      // One missed answer is not a stopped setup.
      if (error.message === "extension_unavailable") continue;
      failLinkedInSetup(choice, error);
      return;
    }
  }
}

// After each draw of the cards: whether the extension is here (so Connect can go straight to
// the store), a setup the page was refreshed in, and a setup that finishes by itself.
function attendLinkedInSetup() {
  window.clearTimeout(linkedInWatch);
  const context = currentProjectContext();
  const reading = state.integrations.find((item) => item.key === LINKEDIN_READING);
  if (!context.projectId || !reading?.configured) return;
  const setup = linkedInState(reading);
  if (setup !== "connected" && !integrationProjectDialog.open && linkedInSetupToResume(context.projectId)) {
    rememberLinkedInSetup(null);
    chooseLinkedInConnection(context);
    return;
  }
  if (setup !== "connected" && linkedInExtension === null) {
    linkedInExtension = undefined;
    linkedInMessage("DISCOVER", {}, 3000).then(
      () => { linkedInExtension = true; },
      (error) => { if (linkedInExtension === undefined) linkedInExtension = error.message !== "extension_unavailable"; },
    );
  }
  if (setup === "finishing") linkedInWatch = window.setTimeout(() => watchLinkedInSetup(context), 10000);
}

async function watchLinkedInSetup(context) {
  if (!isCurrentProjectContext(context) || !main.querySelector(".integrations-view")) return;
  try {
    const integrations = await api(`/api/projects/${encodeURIComponent(context.projectId)}/integrations`);
    if (!isCurrentProjectContext(context) || !main.querySelector(".integrations-view")) return;
    const now = linkedInState(integrations.find((item) => item.key === LINKEDIN_READING));
    if (now !== "finishing") {
      state.integrations = integrations;
      renderIntegrations();
      return;
    }
  } catch (_ignored) {
    // The next look tries again.
  }
  linkedInWatch = window.setTimeout(() => watchLinkedInSetup(context), 10000);
}

async function connectIntegration(providerKey, capabilities = null) {
  if (providerKey === CUSTOM_API_TEMPLATE.key) {
    await openCustomApi();
    return;
  }
  const integration = state.integrations.find((item) => item.key === providerKey);
  if (!integration?.configured) {
    showToast(`${integration?.name || "This integration"} is not configured on this Tin deployment.`);
    return;
  }
  const context = currentProjectContext();
  if (providerKey === "network.linkedin") {
    await chooseLinkedInConnection(context);
    return;
  }
  if (providerKey === "ads.google") {
    chooseGoogleAdsAccount(context.projectId);
    return;
  }
  if (providerKey === "payments.stripe") {
    chooseStripeKey(context.projectId);
    return;
  }
  // Connect links the service to the project you are in. Its sign-in returns here, and a
  // resource-scoped service then asks which repository, property or project to link.
  try {
    const result = await api(`/api/projects/${encodeURIComponent(context.projectId)}/integrations/${encodeURIComponent(providerKey)}/connect`, {
      method: "POST",
      ...(capabilities ? { body: JSON.stringify({ capabilities }) } : {}),
    });
    if (!isCurrentProjectContext(context)) return;
    persistProjectSelection(context.projectId);
    if (state.projectAccess === "locked" || connectRequest().length) {
      rememberConnectRequest(context.projectId, [...connectRequest(context.projectId), providerKey]);
    }
    window.location.assign(result.authorization_url);
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    showToast(`Could not connect ${integration.name}: ${error.message}`);
  }
}

async function disconnectLinkedIn(key) {
  const posting = state.integrations.find((item) => item.key === LINKEDIN_POSTING);
  const project = state.project?.name || "this project";
  if (key === LINKEDIN_POSTING) {
    const accounts = linkedInPostingAccounts(posting, { everyone: true }).map((account) => account.name).filter(Boolean);
    await removeConnections([key], {
      question: `Disconnect LinkedIn posting from ${project}? Tin stops posting${accounts.length ? ` as ${accounts.join(", ")}` : ""} for everyone in this project.`,
      done: "LinkedIn posting disconnected.",
    });
    return;
  }
  await removeConnections([key], {
    question: `Disconnect your LinkedIn from ${project}? Tin stops reading and sending, and deletes your saved LinkedIn session here.${posting?.connection_id ? " Posting stays connected." : ""}`,
    done: "LinkedIn disconnected.",
  });
}

// Removes connections one by one after one confirmation; a refusal names the part it hit.
async function removeConnections(keys, { question, done }) {
  if (!keys.length || !window.confirm(question)) return;
  const context = currentProjectContext();
  try {
    for (const key of keys) {
      await api(`/api/projects/${encodeURIComponent(context.projectId)}/integrations/${encodeURIComponent(key)}`, { method: "DELETE" });
      if (!isCurrentProjectContext(context)) return;
    }
    state.expandedIntegration = null;
    state.linkedInManaging = false;
    state.integrations = await api(`/api/projects/${encodeURIComponent(context.projectId)}/integrations`);
    if (!isCurrentProjectContext(context)) return;
    showToast(done);
    renderIntegrations();
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    showToast(`Could not disconnect LinkedIn: ${error.message}`);
    try {
      state.integrations = await api(`/api/projects/${encodeURIComponent(context.projectId)}/integrations`);
      if (isCurrentProjectContext(context)) renderIntegrations();
    } catch (_ignored) {
      // The toast already says what failed; the list refreshes on the next load.
    }
  }
}

async function disconnectIntegration(providerKey) {
  const integration = state.integrations.find((item) => item.key === providerKey);
  if (!window.confirm(`Disconnect ${integration?.name || "this integration"} from this project?`)) return;
  const context = currentProjectContext();
  try {
    await api(`/api/projects/${encodeURIComponent(context.projectId)}/integrations/${encodeURIComponent(providerKey)}`, { method: "DELETE" });
    if (!isCurrentProjectContext(context)) return;
    state.expandedIntegration = LINKEDIN_PARTS.includes(providerKey) ? state.expandedIntegration : null;
    state.linkedInManaging = false;
    const integrations = await api(`/api/projects/${encodeURIComponent(context.projectId)}/integrations`);
    if (!isCurrentProjectContext(context)) return;
    state.integrations = integrations;
    showToast(providerKey === "payments.stripe"
      ? "Stripe disconnected. Also delete the Tin key in Stripe under Developers, API keys."
      : `${integration.name} disconnected.`);
    renderIntegrations();
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    showToast(`Could not disconnect ${integration.name}: ${error.message}`);
  }
}

function upsertRun(run) {
  const index = state.runs.findIndex((item) => item.id === run.id);
  if (index >= 0) state.runs[index] = run;
  else state.runs.unshift(run);
}

const IDLE_POLL_MS = 15000;

function schedulePolling({ immediate = false } = {}) {
  window.clearTimeout(state.pollTimer);
  state.pollTimer = null;
  if (document.hidden || state.projectAccess !== "ready" || state.pollInFlight) return;
  const active =
    state.runs.some((run) => RUNNING_STATES.has(run.status) || (run.status === "succeeded" && ["pending", "started"].includes(run.content_delivery?.status))) ||
    state.pendingReviewRunIds.size > 0;
  // Idle, nothing changes on its own faster than a schedule fires, and every poll is eight
  // requests; coming back to the tab polls at once (see visibilitychange).
  state.pollTimer = window.setTimeout(pollRuns, immediate ? 0 : active ? 1800 : IDLE_POLL_MS);
}

function runFingerprint(run) {
  return [
    run.id,
    run.status,
    run.task_phase,
    run.task_summary,
    run.review_requested_at,
    run.canonical_commit_sha,
    run.retained_output?.revision,
    run.retained_output?.reason,
    JSON.stringify(run.output_resolution),
    JSON.stringify(run.content_delivery),
    run.error_message,
    run.progress_step,
    run.progress_current,
    run.progress_total,
    run.progress_percent,
    run.progress_summary,
    run.heartbeat_at,
  ].join(":");
}

function runsHaveChanged(previous, next) {
  if (previous.length !== next.length) return true;
  const before = new Map(previous.map((run) => [run.id, runFingerprint(run)]));
  return next.some((run) => before.get(run.id) !== runFingerprint(run));
}

function renderPolledRuns({ collectionsChanged, summaryChanged }) {
  updateRail();
  if (state.view === "workflows" && (collectionsChanged || summaryChanged)) renderWorkflows({ preserveEditor: true });
  if (state.view === "activity" && collectionsChanged) renderActivity();
  if (state.view === "decisions" && collectionsChanged) renderDecisions();
  if (state.view === "task" && document.activeElement?.id !== "task-message") renderTask();
}

async function pollRuns() {
  if (state.pollInFlight || document.hidden || state.projectAccess !== "ready" || !state.project) return;
  const generation = state.projectGeneration;
  const projectId = state.project.id;
  state.pollInFlight = true;
  try {
    const [recentRuns, systemSummary, decisions, websiteChanges] = await Promise.all([
      api(`/api/projects/${encodeURIComponent(projectId)}/runs?limit=100`),
      api(`/api/projects/${encodeURIComponent(projectId)}/system`),
      api(`/api/projects/${encodeURIComponent(projectId)}/decisions`),
      fetchWebsiteChanges(projectId),
    ]);
    if (generation !== state.projectGeneration || state.project?.id !== projectId) return;
    const results = await includeDecisionRuns(recentRuns, decisions, projectId);
    if (generation !== state.projectGeneration || state.project?.id !== projectId) return;
    const workflowsChanged = await loadRunWorkflows(results);
    if (generation !== state.projectGeneration || state.project?.id !== projectId) return;
    const collectionsChanged = workflowsChanged || runsHaveChanged(state.runs, results)
      || JSON.stringify(state.decisions) !== JSON.stringify(decisions)
      || JSON.stringify([state.websiteChanges, state.judgmentCalls, state.linkedInRequests, state.films, state.linkedInSlots?.queue]) !== JSON.stringify([websiteChanges.changes, websiteChanges.questions, websiteChanges.requests, websiteChanges.films, websiteChanges.slots?.queue]);
    state.decisions = decisions;
    state.websiteChanges = websiteChanges.changes;
    state.films = websiteChanges.films;
    state.judgmentCalls = websiteChanges.questions;
    state.linkedInRequests = websiteChanges.requests;
    state.linkedInSlots = websiteChanges.slots;
    state.runs = results;
    const summaryChanged = JSON.stringify(state.systemSummary) !== JSON.stringify(systemSummary);
    state.systemSummary = systemSummary;
    for (const run of results) {
      if (["succeeded", "failed", "stopped"].includes(run.status)) state.pendingReviewRunIds.delete(run.id);
    }
    if (state.taskRoute?.runId) {
      const taskDetail = await api(`/api/tasks/${encodeURIComponent(state.taskRoute.runId)}`);
      if (generation !== state.projectGeneration || state.project?.id !== projectId) return;
      state.taskDetail = taskDetail;
      upsertRun(taskDetail.run);
    }
    const expandedRun = state.expandedRun
      ? results.find((run) => run.id === state.expandedRun.runId)
      : null;
    if (expandedRun?.workflow_name === "outreach.email_campaign") {
      await loadRunDetails(expandedRun.id, true, false);
      if (generation !== state.projectGeneration || state.project?.id !== projectId) return;
    }
    if (collectionsChanged) {
      const encodedProjectId = encodeURIComponent(projectId);
      const refreshes = [
        api(`/api/projects/${encodedProjectId}/activity?limit=100`),
        api(`/api/projects/${encodedProjectId}/workflows`),
      ];
      if (state.filesSnapshot) refreshes.push(loadProjectFiles({ silent: true, renderWhenReady: false }));
      const [activity, projectWorkflows] = await Promise.all(refreshes);
      if (generation !== state.projectGeneration || state.project?.id !== projectId) return;
      state.activity = activity;
      state.projectWorkflows = projectWorkflows;
      state.activityHasMore = state.activity.length === 100;
      if (state.week && state.view === "workflows" && state.workflowSection === "yours") loadWeek();
    }
    renderPolledRuns({ collectionsChanged, summaryChanged });
  } catch (error) {
    if (generation === state.projectGeneration && state.project?.id === projectId) {
      showToast(`Live status refresh failed: ${error.message}`);
    }
  } finally {
    if (generation === state.projectGeneration) {
      state.pollInFlight = false;
      schedulePolling();
    }
  }
}

async function loadMoreActivity() {
  const activityVisible = state.view === "activity" ||
    (state.view === "workflows" && state.workflowSection === "activity");
  if (
    !activityVisible ||
    state.activityLoading ||
    !state.activityHasMore ||
    !state.project
  ) {
    return;
  }
  const context = currentProjectContext();
  state.activityLoading = true;
  if (state.view === "workflows") renderWorkflows();
  else renderActivity();
  try {
    const page = await api(
      `/api/projects/${encodeURIComponent(context.projectId)}/activity?limit=100&offset=${state.activity.length}`,
    );
    if (!isCurrentProjectContext(context)) return;
    const known = new Set(state.activity.map((event) => event.id));
    state.activity.push(...page.filter((event) => !known.has(event.id)));
    state.activityHasMore = page.length === 100;
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    showToast(`Earlier activity could not load: ${error.message}`);
  } finally {
    if (!isCurrentProjectContext(context)) return;
    state.activityLoading = false;
    if (state.view === "workflows") renderWorkflows();
    else renderActivity();
  }
}

function routeAfterProjectSwitch() {
  if (state.view === "compare") return "decisions";
  if (state.view === "task" || state.view === "document") return "workflows";
  if (state.view === "file") return "files";
  return ALLOWED_VIEWS.has(state.view) ? state.view : "workflows";
}

function resetProjectState(project) {
  const initialProjectLoad = !state.project;
  state.comparePage?.destroy();
  state.comparePage = null;
  window.clearTimeout(state.pollTimer);
  state.pollTimer = null;
  stopLockPolling();
  clearLockOpenCountdown();
  state.lockSetup = null;
  disposeDocument();
  disposeFilesTree();
  state.projectGeneration += 1;
  state.project = project;
  state.projectAccess = "loading";
  state.workflows = [];
  state.runWorkflows = new Map();
  state.projectWorkflows = [];
  state.systemSummary = null;
  state.runs = [];
  state.activity = [];
  state.decisions = [];
  state.websiteChanges = [];
  state.judgmentCalls = [];
  state.films = [];
  state.integrations = [];
  state.agentRecs = false;
  Object.assign(state, {
    analyticsError: null,
    analyticsAddress: "",
    analyticsLine: false,
    analyticsConfirm: false,
    analyticsStepHidden: false,
    analyticsValueShown: false,
    analyticsReporter: null,
  });
  state.billing = null;
  state.taskDetail = null;
  state.taskLoadingRunId = null;
  state.documentCache = new Map();
  state.documentLoadingRunId = null;
  state.filesSnapshot = null;
  state.filesByPath.clear();
  state.filesLoading = false;
  state.filesError = null;
  state.filesSearch = "";
  state.filesDirectory = "";
  state.filesUpdated = false;
  state.fileCache = new Map();
  state.fileLoadingKey = null;
  state.fileError = null;
  state.workflowFilter = "all";
  state.workflowSection = "yours";
  state.templateView = "all";
  state.workflowSearch = "";
  state.workflowEditor = null;
  state.expandedRun = null;
  state.runDetails = new Map();
  state.activityFilter = "all";
  state.activityHasMore = false;
  state.activityLoading = false;
  state.decisionId = null;
  state.integrationFilter = "all";
  state.integrationSearch = "";
  state.expandedIntegration = null;
  if (integrationProjectDialog.open) integrationProjectDialog.close();
  if (projectCreateDialog.open) projectCreateDialog.close();
  if (projectInviteDialog.open) projectInviteDialog.close();
  state.pendingReviewRunIds = new Set();
  state.deferredReviewRunIds = [];
  state.pollInFlight = false;

  // Cold links and reloads keep their parsed route, including reader revisions,
  // retained output and unconfirmed comparisons. Initial load is not a switch.
  // An explicit project switch still leaves every project-bound detail route.
  if (initialProjectLoad) return;
  const nextView = routeAfterProjectSwitch();
  state.view = nextView;
  state.documentRoute = null;
  state.taskRoute = null;
  state.fileRoute = null;
  state.compareRoute = null;
  window.history.replaceState(null, "", routeUrl(nextView, window.location.href, ["project"]));
}

// Agent Recs lives in the project's files, so its tab waits for one listing after the project
// opens rather than holding up the load. A failure only leaves the tab hidden.
async function findAgentRecs(projectId, generation) {
  try {
    const found = await api(`/api/projects/${encodeURIComponent(projectId)}/agent-recs`);
    if (generation !== state.projectGeneration || state.project?.id !== projectId) return;
    state.agentRecs = Boolean(found?.recs);
    updateRail();
  } catch (_error) {
    // The tab stays hidden; /agent-recs still opens and says what went wrong.
  }
}

async function loadProject(project, { announce = false, integrationReturn = null } = {}) {
  closeProjectMenu();
  resetProjectState(project);
  const generation = state.projectGeneration;
  const projectId = encodeURIComponent(project.id);
  persistProjectSelection(project.id);
  renderProjectMenu();
  projectName.textContent = project.name;
  projectSwitcher.setAttribute("aria-label", `Current project: ${project.name}`);
  projectSummary.textContent = "Connecting to live state";
  projectSwitcher.disabled = true;
  document.querySelectorAll(".nav-item").forEach((item) => {
    item.disabled = true;
  });
  main.innerHTML = '<div class="view-loading">Connecting to Tin…</div>';
  let decisionLoadError = null;
  const decisionsRequest = api(`/api/projects/${projectId}/decisions`).catch((error) => {
    decisionLoadError = error;
    return [];
  });
  if (state.view === "file" && state.fileRoute) loadProjectFile(state.fileRoute);
  const billingRequest = BILLING_ENABLED ? api(`/api/projects/${projectId}/billing`).catch(() => null) : null;
  try {
    const [workflows, projectWorkflows, systemSummary, runs, activity, decisions, integrations, websiteChanges, billing] = await Promise.all([
      api(`/api/workflows?project_id=${projectId}`),
      api(`/api/projects/${projectId}/workflows`),
      api(`/api/projects/${projectId}/system`),
      api(`/api/projects/${projectId}/runs?limit=100`),
      api(`/api/projects/${projectId}/activity?limit=100`),
      decisionsRequest,
      api(`/api/projects/${projectId}/integrations`),
      fetchWebsiteChanges(projectId),
      billingRequest,
    ]);
    if (generation !== state.projectGeneration || state.project?.id !== project.id) return false;
    const allRuns = await includeDecisionRuns(runs, decisions, project.id);
    if (generation !== state.projectGeneration || state.project?.id !== project.id) return false;
    state.workflows = workflows;
    state.projectWorkflows = projectWorkflows;
    state.systemSummary = systemSummary;
    state.runs = allRuns;
    state.activity = activity;
    state.decisions = decisions;
    state.websiteChanges = websiteChanges.changes;
    state.judgmentCalls = websiteChanges.questions;
    state.linkedInRequests = websiteChanges.requests;
    state.films = websiteChanges.films;
    state.linkedInSlots = websiteChanges.slots;
    state.integrations = integrations;
    // The file reader shows no workflow names, so it opens without waiting for them. Every
    // other view gets them before it renders, and a view opened meanwhile is rendered again.
    const runWorkflows = loadRunWorkflows(allRuns);
    if (state.view === "file") {
      runWorkflows.then((found) => {
        if (found && state.view !== "file" && state.projectAccess === "ready") render();
      });
    } else {
      await runWorkflows;
    }
    if (generation !== state.projectGeneration || state.project?.id !== project.id) return false;
    state.activityHasMore = activity.length === 100;
    state.projectAccess = BROWSER_LOCK_ENABLED && !projectWorkflows.length && !allRuns.length ? "locked" : "ready";
    // A callback may arrive in a new tab or from the legacy origin. Let this project
    // finish that connection while keeping its dashboard locked.
    if (state.projectAccess === "locked" && integrationReturn?.projectId === project.id) {
      rememberConnectRequest(project.id, [...connectRequest(project.id), integrationReturn.provider]);
    }
    state.billing = billing;
    if (generation !== state.projectGeneration || state.project?.id !== project.id) return false;
    renderProjectMenu();
    render();
    if (state.projectAccess === "locked") {
      if (state.view !== "integrations" || !connectRequest().length) recordLockPageEvent("viewed");
      return true;
    }
    schedulePolling();
    findAgentRecs(project.id, generation);
    if (decisionLoadError) showToast("Decisions could not load. Refresh to try again.");
    if (announce) showToast(`Switched to ${project.name}.`);
    return true;
  } catch (error) {
    if (generation !== state.projectGeneration || state.project?.id !== project.id) return false;
    state.projectAccess = "error";
    projectSwitcher.disabled = !state.projects.length;
    main.innerHTML = '<div class="view-error"><div><strong>Tin could not load this project.</strong>Please refresh and try again.</div></div>';
    projectSummary.textContent = "Could not connect";
    return false;
  }
}

async function switchProject(projectId) {
  const project = state.projects.find((item) => item.id === projectId);
  if (!project) return;
  if (project.id === state.project?.id && state.projectAccess === "ready") {
    persistProjectSelection(project.id);
    closeProjectMenu({ restoreFocus: true });
    return;
  }
  await loadProject(project, { announce: true });
}

async function bootstrap(invitedProjectId = null, integrationReturn = null) {
  main.innerHTML = '<div class="view-loading">Connecting to Tin…</div>';
  const paymentId = BILLING_ENABLED ? new URL(window.location.href).searchParams.get("billing_payment") : null;
  try {
    let projects = await api("/api/projects");
    if (!projects.length) {
      projectName.textContent = "Preparing your project";
      projectSummary.textContent = "Creating durable state";
      main.innerHTML = '<div class="view-loading">Preparing your first project…</div>';
      const bootstrapResult = await api("/api/workspaces/bootstrap", {
        method: "POST",
        body: JSON.stringify({ name: personalProjectName() }),
      });
      projects = [bootstrapResult.project];
    }
    state.projects = projects;
    renderProjectMenu();
    await claimPendingPromo();
    let project = selectedProject(projects, invitedProjectId);
    if (paymentId !== null) {
      const payment = await api(`/api/billing/payments/${encodeURIComponent(paymentId)}/return`);
      const candidates = projects.filter((item) => item.workspace_id === payment.workspace_id);
      project = candidates.find((item) => item.id === project?.id) || candidates[0];
      if (!project) throw new Error("No accessible project in this payment’s workspace.");
      state.view = "billing";
    }
    const loaded = await loadProject(project, { integrationReturn });
    if (loaded && paymentId !== null) {
      // Persisted project + hash make reloads durable. Consume the return once so a
      // later explicit project switch is not redirected back to this payment.
      const url = new URL(window.location.href);
      url.searchParams.delete("billing_payment");
      url.pathname = "/billing";
      url.hash = "";
      window.history.replaceState(null, "", `${url.pathname}${url.search}${url.hash}`);
    }
  } catch (error) {
    if (paymentId !== null) {
      main.innerHTML = '<div class="view-error"><div><strong>Couldn’t open the payment’s workspace.</strong><p>This does not mean your payment failed. Retry, or open Tin and check Billing in the workspace you funded.</p><button data-payment-retry>Retry</button> <button data-payment-leave>Open Tin</button></div></div>';
      main.querySelector("[data-payment-retry]").addEventListener("click", () => bootstrap(invitedProjectId));
      main.querySelector("[data-payment-leave]").addEventListener("click", () => {
        const url = new URL(window.location.href);
        url.searchParams.delete("billing_payment");
        window.history.replaceState(null, "", `${url.pathname}${url.search}${url.hash}`);
        bootstrap(invitedProjectId);
      });
      projectSummary.textContent = "Payment workspace unavailable";
      return;
    }
    main.innerHTML = `<div class="view-error"><div><strong>Tin could not load.</strong>${escapeHtml(error.message)}</div></div>`;
    projectName.textContent = "Unavailable";
    projectSummary.textContent = "Live state could not be reached";
  }
}

async function completeIntegrationCallback() {
  const path = window.location.pathname.replace(/\/$/, "");
  if (!["/integrations/callback/google", "/integrations/callback/github", "/integrations/callback/posthog", "/integrations/callback/github-account", "/integrations/callback/x", "/integrations/callback/linkedin", "/integrations/callback/slack", "/integrations/callback/attio", "/integrations/callback/hubspot"].includes(path)) return null;
  const values = new URL(window.location.href).searchParams;
  const provider = path.split("/").pop();
  const stateToken = values.get("state");
  let connected;
  if (provider === "linkedin") {
    // Zernio returns without a code; Tin reads the accounts from the project's profile.
    if (!stateToken) throw new Error("The integration connection did not return a valid state.");
    if (values.get("error")) throw new Error("LinkedIn was not connected. Connect again and pick yourself or a page.");
    connected = await api("/api/integrations/linkedin/complete", {
      method: "POST",
      body: JSON.stringify({ state: stateToken }),
    });
    showToast(`${connected.name} connected.`);
  } else if (provider === "google" || provider === "posthog" || provider === "github-account" || provider === "x" || provider === "slack" || provider === "attio" || provider === "hubspot") {
    if (!stateToken) throw new Error("The integration connection did not return a valid state.");
    const code = values.get("code");
    const label = { google: "Google", posthog: "PostHog", "github-account": "GitHub account", x: "X", slack: "Slack", attio: "Attio", hubspot: "HubSpot" }[provider];
    if (!code) throw new Error(values.get("error_description") || `${label} connection was cancelled.`);
    connected = await api(`/api/integrations/${provider}/complete`, {
      method: "POST",
      body: JSON.stringify({ state: stateToken, code }),
    });
    showToast(`${connected.name} connected.`);
  } else {
    const code = values.get("code");
    const installationId = Number(values.get("installation_id"));
    const hasInstallation = Number.isInteger(installationId) && installationId > 0;
    if (!code) {
      if (!hasInstallation) throw new Error("GitHub authorization was not completed.");
      // The app was already installed, so GitHub returned without an OAuth code. Ask the
      // signed-in GitHub user to authorize; Tin remembers the installation on the attempt.
      const started = await api("/api/integrations/github/authorize", {
        method: "POST",
        body: JSON.stringify({
          installation_id: installationId,
          setup_action: values.get("setup_action"),
          state: stateToken || null,
          project_id: stateToken ? null : callbackProjectId(),
        }),
      });
      window.location.assign(started.authorization_url);
      return new Promise(() => {});
    }
    if (!stateToken) throw new Error("The integration connection did not return a valid state.");
    try {
      connected = await api("/api/integrations/github/complete", {
        method: "POST",
        body: JSON.stringify({
          state: stateToken,
          code,
          installation_id: hasInstallation ? installationId : null,
          setup_action: values.get("setup_action"),
        }),
      });
    } catch (error) {
      if (error.code === "github_install_required" && error.detail?.install_url) {
        // The app is not installed for this GitHub user yet; the install page returns
        // with a code and the new installation id.
        window.location.assign(error.detail.install_url);
        return new Promise(() => {});
      }
      if (error.code === "github_installation_choice" && error.detail?.choices?.length) {
        clearIntegrationCallbackUrl(error.detail.project_id);
        state.githubInstallationChoice = {
          projectId: error.detail.project_id,
          choices: error.detail.choices,
          installUrl: error.detail.install_url || null,
          selected: error.detail.choices[0].installation_id,
        };
        return null;
      }
      throw error;
    }
    showToast("GitHub connected with repository write access.");
  }
  clearIntegrationCallbackUrl(connected.project_id);
  if (APP_URL !== window.location.origin && connected.project_id) {
    // Exchange/check the callback on its registered origin first. Only public
    // project/provider identifiers cross back; never the OAuth code or state.
    const target = new URL("/", APP_URL);
    target.searchParams.set("project", connected.project_id);
    target.searchParams.set("connected_provider", connected.key);
    target.pathname = "/integrations";
    window.location.replace(target.href);
    return new Promise(() => {});
  }
  return { provider: connected.key, projectId: connected.project_id || null };
}

function callbackProjectId() {
  // GitHub returned without the connection state: the project in the URL is the one the
  // connect link was opened from. Never guess from a remembered project.
  const projectId = new URL(location.href).searchParams.get("project") || storedProjectId();
  if (!projectId) {
    throw new Error("GitHub returned without the connection state. Start the connection again from the project.");
  }
  return projectId;
}

function clearIntegrationCallbackUrl(projectId = null) {
  const callbackUrl = new URL(window.location.href);
  // Providers add their own parameters (GitHub sends `iss`); keep only the project.
  const project = projectId || callbackUrl.searchParams.get("project");
  callbackUrl.search = "";
  if (project) callbackUrl.searchParams.set("project", project);
  callbackUrl.pathname = "/integrations";
  callbackUrl.hash = "";
  window.history.replaceState(null, "", `${callbackUrl.pathname}${callbackUrl.search}${callbackUrl.hash}`);
  state.view = "integrations";
}

const GITHUB_INSTALLATIONS_URL = "https://github.com/settings/installations";

// Right after a service connects, and from "Set up" or "Configure": which one repository,
// Search Console property or PostHog project this project uses. "Later" keeps the connection.
const RESOURCE_CHOICES = {
  "infra.github": {
    noun: "website repository",
    loading: "Loading repositories…",
    copy: "The repository that serves your website. Tin opens pull requests and delivers approved pages here.",
    confirm: "Link",
  },
  "analytics.gsc": {
    noun: "Search Console property",
    loading: "Loading properties…",
    copy: "Tin reads real searches, clicks and positions from this property.",
    confirm: "Link",
    empty: "This Google account has no Search Console properties yet.",
  },
  "analytics.posthog": {
    noun: "PostHog project",
    loading: "Loading projects…",
    copy: "Tin reads events and funnels from this one project, read only.",
    confirm: "Link",
    empty: "This PostHog account has no projects Tin can read.",
  },
};

async function chooseIntegrationResource(providerKey) {
  const copy = RESOURCE_CHOICES[providerKey];
  const context = currentProjectContext();
  if (!copy || !context.projectId) return;
  const integration = state.integrations.find((item) => item.key === providerKey);
  state.resourceChoice = {
    providerKey,
    projectId: context.projectId,
    options: null,
    selected: null,
    others: new Set(codeRepositories(integration)),
  };
  integrationProjectTitle.textContent = `Choose the ${copy.noun} for ${state.project?.name || "this project"}`;
  integrationProjectCopy.textContent = copy.copy;
  integrationProjectForm.querySelector("[data-confirm-integration-project]").textContent = copy.confirm;
  integrationProjectForm.querySelector("[data-cancel-integration-project]").textContent = "Later";
  integrationProjectOptions.setAttribute("aria-label", copy.noun);
  renderIntegrationResourceOptions();
  if (!integrationProjectDialog.open) {
    showIntegrationDialogError(null);
    integrationProjectDialog.showModal();
  }
  const current = () => state.resourceChoice?.providerKey === providerKey && state.resourceChoice.projectId === context.projectId;
  try {
    const options = await api(`/api/projects/${encodeURIComponent(context.projectId)}/integrations/${encodeURIComponent(providerKey)}/options`);
    if (!isCurrentProjectContext(context) || !current()) return;
    const chosen = integrationSelection(integration);
    state.resourceChoice.options = options;
    state.resourceChoice.selected = options.find((item) => item.id === chosen)?.id || options[0]?.id || null;
  } catch (error) {
    if (!isCurrentProjectContext(context) || !current()) return;
    state.resourceChoice.options = [];
    showIntegrationDialogError(`Could not load the choices: ${error.message}`);
  }
  renderIntegrationResourceOptions();
  integrationProjectOptions.querySelector('[aria-checked="true"]')?.focus();
}

function renderIntegrationResourceOptions() {
  const choice = state.resourceChoice;
  if (!choice) return;
  const copy = RESOURCE_CHOICES[choice.providerKey];
  const confirm = integrationProjectForm.querySelector("[data-confirm-integration-project]");
  integrationProjectOptions.replaceChildren();
  if (choice.options === null) {
    const loading = document.createElement("p");
    loading.className = "integration-project-empty";
    loading.textContent = copy.loading;
    integrationProjectOptions.append(loading);
    confirm.disabled = true;
    return;
  }
  for (const item of choice.options) {
    const selected = item.id === choice.selected;
    const option = document.createElement("button");
    option.type = "button";
    option.className = `integration-project-option${selected ? " is-selected" : ""}`;
    option.setAttribute("role", "radio");
    option.setAttribute("aria-checked", String(selected));
    option.innerHTML = `<span><strong>${escapeHtml(item.label)}</strong>${item.detail ? `<small>${escapeHtml(item.detail)}</small>` : ""}</span><i aria-hidden="true"></i>`;
    option.addEventListener("click", () => {
      choice.selected = item.id;
      renderIntegrationResourceOptions();
      integrationProjectOptions.querySelector('[aria-checked="true"]')?.focus();
    });
    integrationProjectOptions.append(option);
  }
  if (choice.providerKey === "infra.github" && choice.options.length > 1) {
    // The app, docs or an SDK in their own repositories: every workflow reads them; a
    // workflow that changes the app may open a pull request there, never a merge.
    const heading = document.createElement("p");
    heading.className = "integration-project-subhead";
    heading.innerHTML = "<strong>Other repositories</strong><small>Optional. Your app, docs or SDK when they live apart from the website. Every workflow reads them; a workflow that changes your app, such as adding a signup question, may open a pull request there for you to review. Tin never merges or commits to them.</small>";
    const group = document.createElement("div");
    group.setAttribute("role", "group");
    group.setAttribute("aria-label", "Other repositories");
    integrationProjectOptions.append(heading, group);
    for (const item of choice.options) {
      if (item.id === choice.selected) continue;
      const checked = choice.others.has(item.id);
      const option = document.createElement("button");
      option.type = "button";
      option.className = `integration-project-option is-check${checked ? " is-selected" : ""}`;
      option.setAttribute("role", "checkbox");
      option.setAttribute("aria-checked", String(checked));
      option.innerHTML = `<span><strong>${escapeHtml(item.label)}</strong></span><i aria-hidden="true"></i>`;
      option.addEventListener("click", () => {
        if (choice.others.has(item.id)) choice.others.delete(item.id);
        else choice.others.add(item.id);
        renderIntegrationResourceOptions();
        integrationProjectOptions.querySelector(`[data-id="${CSS.escape(item.id)}"]`)?.focus();
      });
      option.dataset.id = item.id;
      group.append(option);
    }
  }
  if (choice.providerKey === "infra.github") {
    const note = document.createElement("p");
    note.className = "integration-project-empty";
    note.innerHTML = `Only repositories the Tin app is installed on appear here. Add the repository under <a href="${GITHUB_INSTALLATIONS_URL}" target="_blank" rel="noreferrer">the Tin app’s access on GitHub</a>, then reopen the connect link.`;
    integrationProjectOptions.append(note);
  } else if (!choice.options.length) {
    const empty = document.createElement("p");
    empty.className = "integration-project-empty";
    empty.textContent = copy.empty;
    integrationProjectOptions.append(empty);
  }
  confirm.disabled = !choice.selected;
}

async function confirmIntegrationResource() {
  const choice = state.resourceChoice;
  if (!choice?.selected) return;
  const copy = RESOURCE_CHOICES[choice.providerKey];
  const option = choice.options.find((item) => item.id === choice.selected);
  const confirm = integrationProjectForm.querySelector("[data-confirm-integration-project]");
  confirm.disabled = true;
  confirm.textContent = "Linking…";
  try {
    let updated = await api(`/api/projects/${encodeURIComponent(choice.projectId)}/integrations/${encodeURIComponent(choice.providerKey)}`, {
      method: "PUT",
      body: JSON.stringify({ option_id: choice.selected }),
    });
    if (choice.providerKey === "infra.github") {
      const others = choice.options.map((item) => item.id).filter((id) => id !== choice.selected && choice.others.has(id));
      if (others.join("\n") !== codeRepositories(updated).join("\n")) {
        updated = await api(`/api/projects/${encodeURIComponent(choice.projectId)}/integrations/infra.github/code-repositories`, {
          method: "PUT",
          body: JSON.stringify({ repositories: others }),
        });
      }
    }
    if (state.project?.id === choice.projectId) {
      const index = state.integrations.findIndex((item) => item.key === choice.providerKey);
      if (index >= 0) state.integrations[index] = updated;
      else state.integrations.push(updated);
    }
    if (integrationProjectDialog.open) integrationProjectDialog.close();
    showToast(`${updated.name} now uses ${option?.label || "your choice"}.`);
    if (state.view === "integrations") renderIntegrations();
  } catch (error) {
    showIntegrationDialogError(`Could not link the ${copy.noun}: ${error.message}`);
    confirm.disabled = false;
    confirm.textContent = copy.confirm;
  }
}

function chooseGoogleAdsAccount(projectId) {
  // Google Ads links by invitation, not OAuth: the founder types the customer id here, Tin's
  // manager account sends the request, and the founder accepts it inside Google Ads.
  if (!projectId) return;
  const existing = state.integrations.find((item) => item.key === "ads.google");
  state.googleAdsChoice = { projectId, customerId: existing?.configuration?.customer_id || "" };
  integrationProjectTitle.textContent = `Link Google Ads to ${state.project?.name || "this project"}`;
  integrationProjectCopy.textContent =
    "Enter the ten-digit customer id shown at the top right of Google Ads. Tin sends a manager request from Tin Computer; you accept it under Admin, Access and security, Managers. Tin never sees your Google password.";
  integrationProjectForm.querySelector("[data-confirm-integration-project]").textContent = "Send invitation";
  integrationProjectOptions.replaceChildren();
  const field = document.createElement("label");
  field.className = "project-create-field";
  field.innerHTML = `<span>Google Ads customer id</span><input type="text" name="customer_id" inputmode="numeric" autocomplete="off" placeholder="123-456-7890" maxlength="14" required />`;
  const input = field.querySelector("input");
  input.value = state.googleAdsChoice.customerId;
  input.addEventListener("input", () => { state.googleAdsChoice.customerId = input.value; });
  integrationProjectOptions.append(field);
  showIntegrationDialogError(null);
  integrationProjectDialog.showModal();
  input.focus();
}

async function confirmGoogleAdsAccount() {
  const choice = state.googleAdsChoice;
  if (!choice) return;
  const digits = (choice.customerId || "").replace(/[^0-9]/g, "");
  if (digits.length !== 10) {
    showIntegrationDialogError("A Google Ads customer id has ten digits, like 123-456-7890.");
    return;
  }
  const confirm = integrationProjectForm.querySelector("[data-confirm-integration-project]");
  confirm.disabled = true;
  confirm.textContent = "Sending…";
  try {
    const updated = await api(`/api/projects/${encodeURIComponent(choice.projectId)}/integrations/ads.google/link`, {
      method: "POST",
      body: JSON.stringify({ customer_id: digits }),
    });
    if (state.project?.id === choice.projectId) {
      const index = state.integrations.findIndex((item) => item.key === "ads.google");
      if (index >= 0) state.integrations[index] = updated;
      else state.integrations.push(updated);
    }
    if (integrationProjectDialog.open) integrationProjectDialog.close();
    showToast(updated.configuration?.link_status === "active"
      ? "Google Ads is linked to Tin's manager account."
      : "Invitation sent. Accept it in Google Ads, then press Check again.");
    if (state.view === "integrations") renderIntegrations();
  } catch (error) {
    showIntegrationDialogError(`Could not link Google Ads: ${error.message}`);
    confirm.disabled = false;
    confirm.textContent = "Send invitation";
  }
}

function chooseStripeKey(projectId) {
  // Stripe connects by a restricted key the founder creates from Tin's link and pastes here.
  // The value stays in this password field only; it is never kept in page state.
  if (!projectId) return;
  const existing = state.integrations.find((item) => item.key === "payments.stripe");
  state.stripeKeyChoice = { projectId, expectedRevision: existing?.configuration?.revision || null };
  integrationProjectTitle.textContent = `${existing?.connection_id ? "Replace the Stripe key for" : "Connect Stripe to"} ${state.project?.name || "this project"}`;
  integrationProjectCopy.textContent =
    "Create a restricted key in Stripe with read permissions only, then paste it here. Tin stores it encrypted and only reads with it; workflows never see it. Keys starting sk_ are refused.";
  integrationProjectForm.querySelector("[data-confirm-integration-project]").textContent = "Save key";
  integrationProjectOptions.replaceChildren();
  const link = document.createElement("p");
  link.className = "integration-setup-prompt";
  const anchor = document.createElement("a");
  anchor.href = existing?.setup_url || "https://dashboard.stripe.com/apikeys";
  anchor.target = "_blank";
  anchor.rel = "noopener noreferrer";
  anchor.textContent = "Create the key in Stripe";
  link.append(anchor, document.createTextNode(" with the read permissions already selected. Name it Tin, create it, and copy the rk_ value."));
  const field = document.createElement("label");
  field.className = "project-create-field";
  field.innerHTML = `<span>Stripe restricted key</span><input type="password" name="restricted_key" autocomplete="off" spellcheck="false" placeholder="rk_live_…" maxlength="300" required />`;
  integrationProjectOptions.append(link, field);
  showIntegrationDialogError(null);
  integrationProjectDialog.showModal();
  field.querySelector("input").focus();
}

async function confirmStripeKey() {
  const choice = state.stripeKeyChoice;
  if (!choice) return;
  const input = integrationProjectOptions.querySelector('input[name="restricted_key"]');
  const key = (input?.value || "").trim();
  if (!/^rk_(live|test)_/.test(key)) {
    showIntegrationDialogError(/^(sk|pk)_/.test(key)
      ? "That is a secret or publishable key. Paste a restricted key starting rk_live_ or rk_test_."
      : "Paste a Stripe restricted key; it starts with rk_live_ or rk_test_.");
    return;
  }
  const confirm = integrationProjectForm.querySelector("[data-confirm-integration-project]");
  confirm.disabled = true;
  confirm.textContent = "Checking…";
  try {
    const updated = await api(`/api/projects/${encodeURIComponent(choice.projectId)}/integrations/payments.stripe/key`, {
      method: "POST",
      body: JSON.stringify({ restricted_key: key, expected_revision: choice.expectedRevision }),
    });
    if (input) input.value = "";
    if (state.project?.id === choice.projectId) {
      const index = state.integrations.findIndex((item) => item.key === "payments.stripe");
      if (index >= 0) state.integrations[index] = updated;
      else state.integrations.push(updated);
    }
    if (integrationProjectDialog.open) integrationProjectDialog.close();
    showToast(`Stripe connected: ${stripeHealth(updated)}.`);
    if (state.view === "integrations") renderIntegrations();
  } catch (error) {
    showIntegrationDialogError(`Could not connect Stripe: ${error.message}`);
    confirm.disabled = false;
    confirm.textContent = "Save key";
  }
}

async function refreshStripe(button) {
  const context = currentProjectContext();
  if (!context.projectId) return;
  button.disabled = true;
  try {
    const updated = await api(`/api/projects/${encodeURIComponent(context.projectId)}/integrations/payments.stripe/refresh`, { method: "POST" });
    if (!isCurrentProjectContext(context)) return;
    const index = state.integrations.findIndex((item) => item.key === "payments.stripe");
    if (index >= 0) state.integrations[index] = updated;
    showToast(`Stripe: ${stripeHealth(updated)}.`);
    renderIntegrations();
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    button.disabled = false;
    showToast(`Could not check Stripe: ${error.message}`);
  }
}

async function refreshLinkedInPosting(button) {
  const context = currentProjectContext();
  if (!context.projectId) return;
  button.disabled = true;
  try {
    const updated = await api(`/api/projects/${encodeURIComponent(context.projectId)}/integrations/social.linkedin/refresh`, { method: "POST" });
    if (!isCurrentProjectContext(context)) return;
    const index = state.integrations.findIndex((item) => item.key === "social.linkedin");
    if (index >= 0) state.integrations[index] = updated;
    showToast(`LinkedIn posting: ${linkedInPostingHealth(updated)}.`);
    renderIntegrations();
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    button.disabled = false;
    showToast(`Could not check LinkedIn: ${error.message}`);
  }
}

async function refreshGoogleAds(button) {
  const context = currentProjectContext();
  if (!context.projectId) return;
  button.disabled = true;
  try {
    const updated = await api(`/api/projects/${encodeURIComponent(context.projectId)}/integrations/ads.google/refresh`, { method: "POST" });
    if (!isCurrentProjectContext(context)) return;
    const index = state.integrations.findIndex((item) => item.key === "ads.google");
    if (index >= 0) state.integrations[index] = updated;
    showToast(`Google Ads: ${googleAdsHealth(updated)}.`);
    renderIntegrations();
  } catch (error) {
    if (!isCurrentProjectContext(context)) return;
    button.disabled = false;
    showToast(`Could not check Google Ads: ${error.message}`);
  }
}

function chooseGitHubInstallation() {
  const choice = state.githubInstallationChoice;
  if (!choice) return;
  integrationProjectTitle.textContent = "Choose the GitHub account";
  integrationProjectCopy.textContent = choice.choices.length > 1
    ? "The Tin GitHub App is installed on more than one account you can access. Choose the one that owns this project’s repository."
    : `The Tin GitHub App is installed on ${choice.choices[0].account}. Continue with it if it owns this project’s repository.`;
  integrationProjectForm.querySelector("[data-confirm-integration-project]").textContent = "Continue to GitHub";
  renderGitHubInstallationOptions();
  showIntegrationDialogError(null);
  integrationProjectDialog.showModal();
  integrationProjectOptions.querySelector('[aria-checked="true"]')?.focus();
}

function renderGitHubInstallationOptions() {
  const choice = state.githubInstallationChoice;
  integrationProjectOptions.replaceChildren();
  for (const item of choice.choices) {
    const selected = item.installation_id === choice.selected;
    const option = document.createElement("button");
    option.type = "button";
    option.className = `integration-project-option${selected ? " is-selected" : ""}`;
    option.setAttribute("role", "radio");
    option.setAttribute("aria-checked", String(selected));
    option.innerHTML = `<span><strong>${escapeHtml(item.account)}</strong></span><i aria-hidden="true"></i>`;
    option.addEventListener("click", () => {
      choice.selected = item.installation_id;
      renderGitHubInstallationOptions();
      integrationProjectOptions.querySelector('[aria-checked="true"]')?.focus();
    });
    integrationProjectOptions.append(option);
  }
  if (choice.installUrl) {
    // The install page lists every account the user can install on and returns here with
    // a code and the new installation id, like a first install.
    const note = document.createElement("p");
    note.className = "integration-project-empty";
    note.innerHTML = `Repository on another account? <a href="${escapeHtml(choice.installUrl)}">Install the Tin app there</a>.`;
    integrationProjectOptions.append(note);
  }
}

async function confirmGitHubInstallation() {
  const choice = state.githubInstallationChoice;
  const confirm = integrationProjectForm.querySelector("[data-confirm-integration-project]");
  confirm.disabled = true;
  confirm.textContent = "Continuing…";
  try {
    const started = await api("/api/integrations/github/authorize", {
      method: "POST",
      body: JSON.stringify({ installation_id: choice.selected, project_id: choice.projectId }),
    });
    window.location.assign(started.authorization_url);
  } catch (error) {
    showToast(error.message);
    confirm.disabled = false;
    confirm.textContent = "Continue to GitHub";
  }
}

// A promotion's sign-up link (?promo=<slug>, such as a hackathon's credits) is kept through
// Clerk's sign-up and claimed once the person has a project, so the credits have a wallet.
const PROMO_KEY = "tin-lite:promo";
const PROMO_SLUG = /^[a-z0-9][a-z0-9-]{0,119}$/;

function rememberPromo() {
  const promo = new URL(window.location.href).searchParams.get("promo")?.trim().toLowerCase();
  if (!promo || !PROMO_SLUG.test(promo)) return;
  try {
    window.localStorage.setItem(PROMO_KEY, promo);
  } catch (_error) {
    // The query string still carries it through sign-up.
  }
}

async function claimPendingPromo() {
  if (!BILLING_ENABLED) return;
  const url = new URL(window.location.href);
  let stored = null;
  try {
    stored = window.localStorage.getItem(PROMO_KEY);
  } catch (_error) {
    stored = null;
  }
  const promo = (url.searchParams.get("promo") || stored || "").trim().toLowerCase();
  const forget = () => {
    try {
      window.localStorage.removeItem(PROMO_KEY);
    } catch (_error) {
      // Nothing stored.
    }
    if (url.searchParams.has("promo")) {
      url.searchParams.delete("promo");
      window.history.replaceState(null, "", `${url.pathname}${url.search}${url.hash}`);
    }
  };
  if (!PROMO_SLUG.test(promo)) {
    forget();
    return;
  }
  try {
    const response = await authorizedFetch("/api/promo-claims", {
      method: "POST",
      body: JSON.stringify({ campaign: promo }),
    });
    const claim = await response.json();
    forget();
    showToast(claim.message);
  } catch (error) {
    // A refusal is final; an outage keeps the claim for the next visit.
    if (error.status && error.status < 500) {
      forget();
      showToast(error.message);
    }
  }
}

async function acceptPendingInvitation() {
  const url = new URL(window.location.href);
  const token = url.searchParams.get("invite");
  if (!token) return null;
  const project = await api(`/api/invitations/${encodeURIComponent(token)}/accept`, {
    method: "POST",
  });
  url.searchParams.delete("invite");
  window.history.replaceState(null, "", `${url.pathname}${url.search}${url.hash}`);
  showToast(`You joined ${project.name}.`);
  return project;
}

function showAuthError(message) {
  authRoot.hidden = false;
  appShell.hidden = true;
  authView.innerHTML = `<section class="auth-card auth-card-error">
    <strong>Tin could not start sign-in.</strong>
    <span>${escapeHtml(message)}</span>
  </section>`;
}

function authMode() {
  return /^\/sign-up(?:\/|$)/.test(window.location.pathname)
    ? "sign-up"
    : "sign-in";
}

function navigateAuthStep(to, replace = false) {
  const target = new URL(to, window.location.href);
  const currentFlow = window.location.pathname.match(/^\/sign-(?:in|up)(?=\/|$)/)?.[0];
  if (target.origin === window.location.origin && currentFlow &&
      (target.pathname === currentFlow || target.pathname.startsWith(`${currentFlow}/`))) {
    // Keep Clerk mounted through verification. Reloading here can prepare a
    // second code and invalidate the one sent before navigation completes.
    window.history[replace ? "replaceState" : "pushState"](null, "", target.href);
    window.dispatchEvent(new PopStateEvent("popstate"));
    return;
  }
  // Switching account modes or completing sign-in needs a fresh app bootstrap.
  window.location[replace ? "replace" : "assign"](target.href);
}

function authUrl(mode) {
  const url = new URL(window.location.href);
  url.pathname = mode === "sign-up" ? "/sign-up" : "/sign-in";
  url.searchParams.delete("auth");
  const view = authViewFragment();
  if (view && !url.searchParams.has("redirect_url")) url.searchParams.set("redirect_url", new URL(postAuthUrl(), window.location.origin).href);
  url.searchParams.delete("auth_view");
  url.hash = "";
  return `${url.pathname}${url.search}`;
}

function authViewFragment() {
  const current = new URL(window.location.href);
  // Bounded local dashboard paths only. Accept old auth_view bookmarks as input.
  const candidate = current.searchParams.get("auth_view");
  if (candidate && candidate.length <= 16384 && DASHBOARD_ROUTE.test(candidate.replace(/^#?\/?/, ""))) return routeUrl(candidate, current);
  if (DASHBOARD_ROUTE.test(current.pathname.slice(1))) return `${current.pathname}${current.search}`;
  return "";
}

function postAuthUrl() {
  const continuation = authRoot.dataset.authReturn;
  if (continuation && !continuation.startsWith("{{")) return continuation;
  const url = new URL(window.location.href);
  url.searchParams.delete("auth");
  if (url.pathname.startsWith("/integrations/callback/")) {
    url.hash = "";
    return `${url.pathname}${url.search}`;
  }
  const view = authViewFragment();
  url.searchParams.delete("auth_view");
  url.hash = "";
  url.pathname = "/system";
  const target = new URL(view || `${url.pathname}${url.search}`, url);
  target.searchParams.delete("auth_view");
  const path = `${target.pathname}${target.search}`;
  return APP_URL === window.location.origin ? path : `${APP_URL}${path}`;
}

async function initializeAuth() {
  rememberPromo();
  if (!window.Clerk) {
    showAuthError("The identity service did not load.");
    return;
  }
  try {
    const localization = structuredClone(TIN_AUTH_LOCALIZATION);
    if (authRoot.dataset.authFlow === "mcp") {
      // An agent signing in to another app on Tin's accounts (Curator) is told which.
      const app = authRoot.dataset.authApp;
      const subtitle = app && !app.startsWith("{{")
        ? `Connect your coding agent to ${app}. Your Tin account signs you in.`
        : "Connect your coding agent to your Tin account.";
      for (const mode of ["signIn", "signUp"]) {
        localization[mode].start.subtitle = subtitle;
        localization[mode].start.subtitleCombined = subtitle;
      }
    }
    await window.Clerk.load({
      ui: { ClerkUI: window.__internal_ClerkUICtor },
      routerPush: to => navigateAuthStep(to),
      routerReplace: to => navigateAuthStep(to, true),
      appearance: TIN_AUTH_APPEARANCE,
      localization,
      // The server has validated the entire return URL, including its path.
      allowedRedirectOrigins: [...new Set([
        ...(authRoot.dataset.authReturn && !authRoot.dataset.authReturn.startsWith("{{")
          ? [new URL(authRoot.dataset.authReturn).origin] : []),
        ...(APP_URL !== window.location.origin ? [APP_URL] : []),
      ])],
    });
  } catch (error) {
    showAuthError(error.message || "The identity service is unavailable.");
    return;
  }
  if (!window.Clerk.isSignedIn) {
    // Clerk owns its nested verification routes. Enter its real path before
    // mounting, preserving validated MCP and integration continuations intact.
    if (!/^\/sign-(?:in|up)(?:\/|$)/.test(window.location.pathname)) {
      const target = new URL(authUrl("sign-in"), window.location.origin);
      target.searchParams.set("redirect_url", new URL(postAuthUrl(), window.location.origin).href);
      window.location.replace(`${target.pathname}${target.search}`);
      return;
    }
    authRoot.hidden = false;
    appShell.hidden = true;
    const mode = authMode();
    authRoot.dataset.mode = mode;
    authView.innerHTML = `<section class="auth-card">
      <div id="clerk-auth"></div>
    </section>`;
    const mount = document.querySelector("#clerk-auth");
    const shared = {
      appearance: TIN_AUTH_APPEARANCE,
      routing: "path",
      path: `/${mode}`,
      fallbackRedirectUrl: postAuthUrl(),
    };
    if ((authRoot.dataset.authReturn && !authRoot.dataset.authReturn.startsWith("{{")) || authViewFragment()) {
      shared.forceRedirectUrl = postAuthUrl();
    }
    if (mode === "sign-up") {
      window.Clerk.mountSignUp(mount, {
        ...shared,
        signInUrl: authUrl("sign-in"),
        signInFallbackRedirectUrl: postAuthUrl(),
      });
    } else {
      window.Clerk.mountSignIn(mount, {
        ...shared,
        signUpUrl: authUrl("sign-up"),
        signUpFallbackRedirectUrl: postAuthUrl(),
        withSignUp: false,
      });
    }
    return;
  }

  if (authRoot.dataset.authReturn && !authRoot.dataset.authReturn.startsWith("{{")) {
    window.location.replace(postAuthUrl());
    return;
  }

  if (/^\/sign-(?:in|up)(?:\/|$)/.test(window.location.pathname)) {
    window.location.replace(postAuthUrl());
    return;
  }

  authRoot.hidden = true;
  appShell.hidden = false;
  const user = window.Clerk.user;
  state.signedInUserId = user?.id || null;
  state.signedInName = user?.firstName || user?.fullName || null;
  userName.textContent = user?.firstName || user?.fullName || "Tin user";
  if (user?.imageUrl) userAvatar.src = user.imageUrl;
  adoptConnectRequest();
  const next = new URL(window.location.href).searchParams.get("next");
  if (next && /^\/documents\/runs\/[A-Za-z0-9-]+\/?$/.test(next)) {
    window.location.assign(next);
    return;
  }
  let invitedProject = null;
  try {
    invitedProject = await acceptPendingInvitation();
  } catch (error) {
    showToast(error.message);
  }
  const returnedUrl = new URL(window.location.href);
  const returnedProvider = returnedUrl.searchParams.get("connected_provider");
  let connection = CONNECT_PROVIDERS.has(returnedProvider)
    ? { provider: returnedProvider, projectId: returnedUrl.searchParams.get("project") } : null;
  if (returnedProvider) {
    returnedUrl.searchParams.delete("connected_provider");
    window.history.replaceState(null, "", `${returnedUrl.pathname}${returnedUrl.search}${returnedUrl.hash}`);
  }
  try {
    connection = await completeIntegrationCallback() || connection;
  } catch (error) {
    const callbackUrl = new URL(window.location.href);
    const rememberedProject = storedProjectId();
    callbackUrl.pathname = "/integrations";
    callbackUrl.search = "";
    if (rememberedProject) callbackUrl.searchParams.set("project", rememberedProject);
    callbackUrl.hash = "";
    window.history.replaceState(null, "", `${callbackUrl.pathname}${callbackUrl.search}${callbackUrl.hash}`);
    state.view = "integrations";
    showToast(error.message);
  }
  const integrationReturn = connection || (state.githubInstallationChoice
    ? { provider: "infra.github", projectId: state.githubInstallationChoice.projectId } : null);
  await bootstrap(invitedProject?.id || integrationReturn?.projectId || null, integrationReturn);
  if (connection && connection.projectId === state.project?.id) await promptForIntegrationResource(connection.provider);
  if (state.githubInstallationChoice) chooseGitHubInstallation();
}

document.querySelectorAll(".nav-item").forEach((item) => {
  item.addEventListener("click", () => navigate(item.dataset.view));
});

agentRailToggle?.addEventListener("click", () => {
  const open = agentRailBody.hidden;
  agentRailBody.hidden = !open;
  agentRailToggle.setAttribute("aria-expanded", String(open));
  agentRail.classList.toggle("is-open", open);
  updateAgentRail();
});

agentRail?.querySelectorAll("[data-agent-tab]").forEach((button) => {
  button.addEventListener("click", () => {
    state.agentTab = button.dataset.agentTab;
    updateAgentRail();
  });
});

const AGENT_TAB_LABELS = { codex: "Codex", claude: "Claude Code" };

copyAgentCommand?.addEventListener("click", async () => {
  try {
    // Copy the install command even if the next-step reminder is currently visible.
    await navigator.clipboard.writeText(agentCommandFor(state.agentTab));
  } catch (_error) {
    showToast("Copy did not work. Select the command and copy it from here.");
    return;
  }
  showToast("Command copied.");
  if (!AGENT_TAB_LABELS[state.agentTab] || !agentCommand) return;
  // Flip the command to the next step for a few seconds, then back (see Paper sketch G2).
  agentCommand.textContent = `Copied. Run it, then ask your coding agent: “${AGENT_PROMPT}”`;
  window.clearTimeout(copyAgentCommand.flipTimer);
  copyAgentCommand.flipTimer = window.setTimeout(() => updateAgentRail(), 4000);
});

projectSwitcher.addEventListener("click", () => {
  if (projectMenu.hidden) openProjectMenu();
  else closeProjectMenu();
});

// The calendar redraws itself, so one listener serves every render of it. A click anywhere
// outside an opened day closes it.
document.addEventListener("click", (event) => {
  if (!state.week) return;
  const target = event.target.closest?.("[data-week-nav], [data-week-more], [data-week-close], [data-week-run], [data-week-slot]");
  const ours = Boolean(target && main.contains(target));
  if (state.week.openDay && !event.target.closest?.(".system-week-sheet, [data-week-more]")) {
    closeWeekSheet({ focus: false });
  }
  if (!ours) return;
  if (target.dataset.weekNav) moveWeek(target.dataset.weekNav);
  else if (target.dataset.weekMore) openWeekDay(target.dataset.weekMore);
  else if (target.hasAttribute("data-week-close")) closeWeekSheet();
  else if (target.dataset.weekRun) openWeekRun(target.dataset.weekRun);
  else if (target.dataset.weekSlot) openWeekSlot(target.dataset.weekSlot);
});

document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || event.defaultPrevented || !state.week?.openDay) return;
  event.preventDefault();
  closeWeekSheet();
});

document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || event.defaultPrevented || !state.diagramPanel) return;
  if (event.target.closest?.("input, textarea, select, [contenteditable]")) return;
  closeWorkflowDiagram();
});

projectSwitcher.addEventListener("keydown", (event) => {
  if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    event.preventDefault();
    openProjectMenu({ focus: event.key === "ArrowUp" ? "last" : "first" });
  }
  if (event.key === "Escape") closeProjectMenu();
});

projectMenu.addEventListener("keydown", handleProjectMenuKeydown);

projectCreateForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const workspaceId = state.projectCreateWorkspaceId;
  const requestId = state.projectCreateRequestId;
  const name = projectCreateName.value.trim();
  if (!name || (!state.projectCreatePersonal && (!workspaceId || !requestId))) return;
  const confirm = projectCreateForm.querySelector("[data-confirm-project-create]");
  confirm.disabled = true;
  confirm.textContent = "Creating…";
  try {
    const created = state.projectCreatePersonal
      ? (await api("/api/workspaces/bootstrap", {
          method: "POST",
          body: JSON.stringify({ name }),
        })).project
      : await api(`/api/workspaces/${encodeURIComponent(workspaceId)}/projects`, {
          method: "POST",
          body: JSON.stringify({ name, request_id: requestId }),
        });
    state.projects = await api("/api/projects");
    projectCreateDialog.close();
    await loadProject(
      state.projects.find((project) => project.id === created.id) || created,
      { announce: true },
    );
  } catch (error) {
    showToast(error.message);
  } finally {
    confirm.disabled = false;
    confirm.textContent = "Create project";
  }
});

projectCreateForm.querySelector("[data-cancel-project-create]").addEventListener("click", () => {
  projectCreateDialog.close();
});

projectCreateDialog.addEventListener("close", () => {
  state.projectCreateWorkspaceId = null;
  state.projectCreateRequestId = null;
  state.projectCreatePersonal = false;
});

projectDeleteForm.addEventListener("submit", (event) => {
  event.preventDefault();
  deleteProject();
});

projectDeleteName.addEventListener("input", updateProjectDeleteConfirm);

projectDeleteForm.querySelector("[data-cancel-project-delete]").addEventListener("click", () => {
  projectDeleteDialog.close();
});

projectDeleteDialog.addEventListener("close", () => {
  state.projectDeleteProjectId = null;
  state.projectDeleteRequestId = null;
  state.projectDeleteName = null;
  projectDeleteName.value = "";
});

projectInviteForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!state.project || !projectInviteEmail.value.trim()) return;
  const confirm = projectInviteForm.querySelector("[data-create-project-invite]");
  confirm.disabled = true;
  confirm.textContent = "Creating…";
  try {
    const invitation = await api(
      `/api/projects/${encodeURIComponent(state.project.id)}/invitations`,
      {
        method: "POST",
        body: JSON.stringify({ email: projectInviteEmail.value.trim() }),
      },
    );
    projectInviteUrl.textContent = invitation.invitation_url;
    projectInviteResult.hidden = false;
    confirm.hidden = true;
    showToast(`Invite ready for ${invitation.email}.`);
  } catch (error) {
    showToast(error.message);
  } finally {
    confirm.disabled = false;
    confirm.textContent = "Create invite";
  }
});

projectInviteForm.querySelector("[data-cancel-project-invite]").addEventListener("click", () => {
  projectInviteDialog.close();
});

copyProjectInvite.addEventListener("click", async () => {
  if (!projectInviteUrl.textContent) return;
  await navigator.clipboard.writeText(projectInviteUrl.textContent);
  copyProjectInvite.textContent = "Copied";
  showToast("Invite link copied.");
});

projectInviteDialog.addEventListener("close", () => {
  const confirm = projectInviteForm.querySelector("[data-create-project-invite]");
  confirm.hidden = false;
  copyProjectInvite.textContent = "Copy link";
  projectInviteResult.hidden = true;
  projectInviteUrl.textContent = "";
});

integrationProjectForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  showIntegrationDialogError(null);
  if (state.linkedInChoice) { await confirmLinkedInStep(); return; }
  if (state.resourceChoice) {
    await confirmIntegrationResource();
    return;
  }
  if (state.githubInstallationChoice) {
    await confirmGitHubInstallation();
    return;
  }
  if (state.googleAdsChoice) {
    await confirmGoogleAdsAccount();
    return;
  }
  if (state.stripeKeyChoice) {
    await confirmStripeKey();
    return;
  }
});

integrationProjectForm.querySelector("[data-cancel-integration-project]").addEventListener("click", () => {
  integrationProjectDialog.close();
});

integrationProjectDialog.addEventListener("close", () => {
  showIntegrationDialogError(null);
  state.githubInstallationChoice = null;
  state.resourceChoice = null;
  integrationProjectForm.querySelector("[data-cancel-integration-project]").textContent = "Cancel";
  integrationProjectOptions.setAttribute("aria-label", "Tin project");
  state.googleAdsChoice = null;
  const linkedIn = state.linkedInChoice;
  state.linkedInChoice = null;
  integrationProjectCopy.hidden = false;
  integrationProjectCopy.removeAttribute("aria-live");
  integrationProjectForm.querySelector("[data-cancel-integration-project]").hidden = false;
  if (linkedIn) {
    window.clearTimeout(linkedIn.timer);
    rememberLinkedInSetup(null);
    if (linkedIn.saved && isCurrentProjectContext(linkedIn.context)) bootstrap();
  }
  integrationProjectOptions.setAttribute("role", "radiogroup");
  state.stripeKeyChoice = null;
  const stripeKey = integrationProjectOptions.querySelector('input[name="restricted_key"]');
  if (stripeKey) stripeKey.value = "";
  integrationProjectForm.querySelector("[data-confirm-integration-project]").disabled = false;
});

integrationProjectOptions.addEventListener("keydown", (event) => {
  if (!["ArrowDown", "ArrowRight", "ArrowUp", "ArrowLeft"].includes(event.key)) return;
  const options = [...integrationProjectOptions.querySelectorAll("[role=radio]")];
  const current = options.indexOf(document.activeElement);
  const direction = ["ArrowDown", "ArrowRight"].includes(event.key) ? 1 : -1;
  const next = options[(current + direction + options.length) % options.length];
  event.preventDefault();
  next?.click();
});

document.addEventListener("pointerdown", (event) => {
  document.querySelectorAll(".tin-select.is-open").forEach((dropdown) => {
    if (!dropdown.contains(event.target)) closeTinSelect(dropdown);
  });
  if (!projectMenu.hidden && !event.target.closest(".project-menu-shell")) closeProjectMenu();
});

function routeChanged() {
  // Clerk owns history changes within its mounted authentication flow.
  if (/^\/sign-(?:in|up)(?:\/|$)/.test(window.location.pathname)) return;
  state.view = viewFromLocation();
  state.documentRoute = documentRouteFromLocation();
  state.taskRoute = taskRouteFromLocation();
  state.fileRoute = fileRouteFromLocation();
  state.compareRoute = compareRouteFromLocation();
  if (state.view !== "task") state.taskDetail = null;
  render();
  schedulePolling({ immediate: state.view === "workflows" });
}
window.addEventListener("popstate", routeChanged);
window.addEventListener("hashchange", () => {
  if (window.location.pathname === "/" && DASHBOARD_ROUTE.test(window.location.hash.replace(/^#\/?/, ""))) {
    normalizeDashboardUrl();
    routeChanged();
  }
});

window.addEventListener("focus", () => {
  if (state.view === "workflows") schedulePolling({ immediate: true });
});

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    window.clearTimeout(state.pollTimer);
    state.pollTimer = null;
    stopLockPolling();
  } else {
    schedulePolling({ immediate: true });
    if (state.linkedInChoice) checkLinkedInSetup(state.linkedInChoice);
    // Back from the terminal: show what the agent did while this tab was hidden.
    if (main.querySelector(".lock-page") && !lockProgress(state.lockSetup).ready) scheduleLockPolling({ immediate: true });
  }
});

window.addEventListener("tin:themechange", (event) => {
  TIN_AUTH_APPEARANCE.variables.colorScheme = event.detail.theme;
  if (state.filesTree) {
    disposeFilesTree();
    renderFiles();
  }
});

window.addEventListener(
  "scroll",
  () => {
    if (window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 240) {
      loadMoreActivity();
    }
  },
  { passive: true },
);

initializeAuth();
