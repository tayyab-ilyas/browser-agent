// browser-agent bridge: connects to the browser-agent CLI on 127.0.0.1 and runs its
// commands in tabs the agent opened itself (the "browser-agent" tab group) — never in
// the user's other tabs. Protocol: docs/extension-mode.md.

const VERSION = chrome.runtime.getManifest().version;
const DEFAULT_PORT = 47661;
const GROUP_TITLE = "browser-agent";
const RECONNECT_ALARM = "reconnect";

// CDP methods the CLI may send. Everything else (Network.getAllCookies, Storage.*,
// Target.*, Browser.* ...) is refused. File upload and download control are refused
// too: the Playwright driver can't do those either.
const CDP_ALLOW = [/^Page\./, /^Runtime\.(evaluate|callFunctionOn)$/, /^Input\./, /^DOM\./,
  /^Fetch\.(continueRequest|failRequest)$/, /^Emulation\.setFocusEmulationEnabled$/];
const CDP_DENY = new Set(["DOM.setFileInputFiles", "Page.setDownloadBehavior"]);
const FORWARD_EVENTS = new Set(["Page.javascriptDialogOpening", "Page.loadEventFired",
  "Page.frameNavigated", "Fetch.requestPaused"]);

let ws = null;
let status = "disconnected"; // disconnected | connecting | connected | rejected | not paired
let lastError = "";
const agentTabs = new Set(); // tab ids the agent opened (or popups from them)
const attached = new Set();  // agent tabs the debugger is attached to now
let groupId = null;

// ------------------------------------------------------------------ state

async function saveState() {
  await chrome.storage.session.set({ agentTabs: [...agentTabs], groupId });
}

async function loadState() {
  const s = await chrome.storage.session.get(["agentTabs", "groupId"]);
  for (const id of s.agentTabs || []) {
    try { await chrome.tabs.get(id); agentTabs.add(id); } catch (e) { /* closed */ }
  }
  groupId = s.groupId ?? null;
}
const ready = loadState();

function setStatus(s, err = "") {
  status = s;
  lastError = err;
  chrome.runtime.sendMessage({ type: "status", status, lastError }).catch(() => {});
  chrome.action.setBadgeText({ text: s === "connected" ? "on" : "" });
  chrome.action.setBadgeBackgroundColor({ color: "#2d7d6b" });
}

// ------------------------------------------------------------------ socket

async function connect() {
  await ready;
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
  const { token, port } = await chrome.storage.local.get(["token", "port"]);
  if (!token) { setStatus("not paired"); return; }
  setStatus("connecting");
  let sock;
  try {
    sock = new WebSocket(`ws://127.0.0.1:${Number(port) || DEFAULT_PORT}/`);
  } catch (e) {
    setStatus("disconnected", String(e));
    return;
  }
  ws = sock;
  sock.onopen = () => {
    const chromeVersion = (navigator.userAgent.match(/Chrome\/(\S+)/) || [])[1] || "";
    sock.send(JSON.stringify({ op: "hello", token, version: VERSION, chrome: chromeVersion }));
  };
  sock.onmessage = (ev) => onMessage(sock, ev.data);
  sock.onclose = (ev) => {
    if (ws === sock) ws = null;
    if (ev.code === 4001) setStatus("rejected", "The CLI rejected the token. Paste the current one from `browser-agent extension`.");
    else setStatus("disconnected", status === "connecting" ? "No browser-agent CLI is running." : "");
    detachAll(); // the run is over (or the CLI died): let go of every agent tab
    clearRules(); // and stop applying its URL policy to new tabs
  };
  sock.onerror = () => {}; // onclose follows
}

function send(obj) {
  if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(obj));
}

function emit(event, fields) { send({ event, ...fields }); }

async function onMessage(sock, data) {
  let msg;
  try { msg = JSON.parse(data); } catch (e) { return; }
  if (msg.op === "welcome") { setStatus("connected"); return; }
  if (status !== "connected" || sock !== ws) return; // nothing runs before a welcome
  if (msg.op === "ping" && msg.id === undefined) return; // server keepalive
  if (typeof msg.id !== "number") return;
  try {
    const result = await handle(msg);
    send({ id: msg.id, ok: true, result: result ?? {} });
  } catch (e) {
    send({ id: msg.id, ok: false, error: e?.message || String(e) });
  }
}

// ------------------------------------------------------------------ ops

function agentTab(tabId) {
  if (typeof tabId !== "number" || !agentTabs.has(tabId)) {
    throw new Error(`Tab ${tabId} is not a browser-agent tab.`);
  }
  return tabId;
}

async function handle(msg) {
  switch (msg.op) {
    case "ping": return {};
    case "tabs.create": return await createTab(String(msg.url || "about:blank"), msg.active !== false);
    case "tabs.list": return { tabs: await listTabs() };
    case "tabs.activate": {
      const tab = await chrome.tabs.update(agentTab(msg.tabId), { active: true });
      await chrome.windows.update(tab.windowId, { focused: true });
      return {};
    }
    case "tabs.close":
      await chrome.tabs.remove(agentTab(msg.tabId));
      return {};
    case "cdp": {
      const tabId = agentTab(msg.tabId);
      const method = String(msg.method || "");
      if (CDP_DENY.has(method) || !CDP_ALLOW.some((re) => re.test(method))) {
        throw new Error(`CDP method ${method} is not allowed in extension mode.`);
      }
      if (!attached.has(tabId)) throw new Error(`The debugger is not attached to tab ${tabId}.`);
      return await chrome.debugger.sendCommand({ tabId }, method, msg.params || {});
    }
    case "rules.set": return await setRules(msg.conditions);
    case "end":
      await detachAll();
      return {};
    default:
      throw new Error(`Unknown op ${msg.op}`);
  }
}

async function listTabs() {
  const tabs = [];
  for (const id of agentTabs) {
    try {
      const t = await chrome.tabs.get(id);
      tabs.push({ tabId: t.id, url: t.url || t.pendingUrl || "", title: t.title || "", active: t.active });
    } catch (e) { agentTabs.delete(id); }
  }
  return tabs;
}

async function ensureGroup(tabId, windowId) {
  if (groupId !== null) {
    try {
      const g = await chrome.tabGroups.get(groupId);
      if (g.windowId === windowId) {
        await chrome.tabs.group({ groupId, tabIds: [tabId] });
        return;
      }
    } catch (e) { groupId = null; }
  }
  groupId = await chrome.tabs.group({ tabIds: [tabId], createProperties: { windowId } });
  await chrome.tabGroups.update(groupId, { title: GROUP_TITLE, color: "cyan" });
}

async function attach(tabId) {
  await chrome.debugger.attach({ tabId }, "1.3");
  attached.add(tabId);
  await chrome.debugger.sendCommand({ tabId }, "Page.enable");
  await chrome.debugger.sendCommand({ tabId }, "Runtime.enable");
  // Pause document requests so the CLI's URL policy decides: at the Request stage, and
  // at the Response stage too, so a redirect from an allowed page to a blocked one is caught.
  await chrome.debugger.sendCommand({ tabId }, "Fetch.enable", {
    patterns: [
      { resourceType: "Document", requestStage: "Request" },
      { resourceType: "Document", requestStage: "Response" },
    ],
  });
}

async function createTab(url, active) {
  // Open blank first and navigate only after Fetch is enabled, so the very first
  // navigation goes through the URL policy too.
  const tab = await chrome.tabs.create({ url: "about:blank", active });
  agentTabs.add(tab.id);
  await saveState();
  await ensureGroup(tab.id, tab.windowId);
  await attach(tab.id);
  if (url && url !== "about:blank") {
    // Don't await: the navigation pauses in Fetch until the CLI answers
    // Fetch.requestPaused, and the CLI may be waiting for this reply first.
    chrome.debugger.sendCommand({ tabId: tab.id }, "Page.navigate", { url }).catch(() => {});
  }
  return { tabId: tab.id };
}

async function detachAll() {
  for (const tabId of [...attached]) {
    try { await chrome.debugger.detach({ tabId }); } catch (e) { /* already gone */ }
    attached.delete(tabId);
  }
}

// ------------------------------------------------------------------ URL rules
// A popup's first request starts before the debugger can attach to it (the CDP auto-attach
// doesn't reach popups from chrome.debugger), so Fetch can't guard it. Instead, while a run is
// connected, Chrome itself blocks top-level loads the CLI's URL policy refuses
// (declarativeNetRequest session rules; the CLI sends the conditions with rules.set).
// They apply to every tab except the user's: the tabs that existed when the run started and
// new tabs that turn out not to be popups from agent tabs. A new tab counts as a possible popup
// until that's known, so a popup is never left unguarded; if one of the user's new tabs was
// blocked in that moment, it is loaded again once it is known to be theirs.

const RULE_KEYS = new Set(["regexFilter", "requestDomains", "excludedRequestDomains"]);
const MAX_RULES = 50;
const SETTLE_MS = 3000;            // a new tab with no navigation target by then isn't a popup
let blockConditions = [];          // the CLI's policy, as declarativeNetRequest conditions
const userTabs = new Set();        // tabs the rules leave alone
const blockedEarly = new Map();    // tabId -> URL the rules blocked before the tab was known
let rulesChain = Promise.resolve();

function applyRules() {
  const run = rulesChain.then(async () => {
    const removeRuleIds = (await chrome.declarativeNetRequest.getSessionRules()).map((r) => r.id);
    const exclude = blockConditions.length && userTabs.size ? { excludedTabIds: [...userTabs] } : {};
    const addRules = blockConditions.map((c, i) => ({
      id: i + 1, priority: 1, action: { type: "block" },
      condition: { ...c, resourceTypes: ["main_frame"], ...exclude },
    }));
    await chrome.declarativeNetRequest.updateSessionRules({ removeRuleIds, addRules });
  });
  rulesChain = run.catch(() => {});
  return run;
}

async function setRules(conditions) {
  if (!Array.isArray(conditions) || conditions.length > MAX_RULES) throw new Error("rules.set: bad conditions");
  for (const c of conditions) {
    const keys = c && typeof c === "object" ? Object.keys(c) : [];
    if (!keys.length || !keys.every((k) => RULE_KEYS.has(k))) throw new Error("rules.set: bad condition");
  }
  await ready;
  blockConditions = conditions;
  userTabs.clear();
  blockedEarly.clear();
  for (const t of await chrome.tabs.query({})) if (!agentTabs.has(t.id)) userTabs.add(t.id);
  await applyRules();
  return { rules: conditions.length };
}

function clearRules() {
  blockConditions = [];
  userTabs.clear();
  blockedEarly.clear();
  applyRules().catch(() => {});
}

function markUserTab(tabId) {
  if (!blockConditions.length || agentTabs.has(tabId) || userTabs.has(tabId)) return;
  userTabs.add(tabId);
  applyRules().then(() => {
    const url = blockedEarly.get(tabId);
    blockedEarly.delete(tabId);
    // Loaded again only once Chrome no longer applies the rules to this tab.
    if (url && userTabs.has(tabId) && !agentTabs.has(tabId)) chrome.tabs.update(tabId, { url }).catch(() => {});
  }).catch(() => {});
}

chrome.tabs.onCreated.addListener((tab) => {
  if (!blockConditions.length || agentTabs.has(tab.id)) return;
  const url = tab.pendingUrl || tab.url || "";
  // A new-tab page or other browser page: the user opened it (Ctrl+T, a bookmark...).
  if (/^(chrome|chrome-untrusted|edge|brave|devtools):/i.test(url)) { markUserTab(tab.id); return; }
  // Otherwise it may be a popup: webNavigation.onCreatedNavigationTarget says whose it is.
  setTimeout(() => markUserTab(tab.id), SETTLE_MS);
});

chrome.webNavigation.onErrorOccurred.addListener((d) => {
  if (d.frameId !== 0 || !blockConditions.length || agentTabs.has(d.tabId)) return;
  if (!/ERR_BLOCKED_BY_CLIENT/.test(d.error || "") || !/^https?:/i.test(d.url || "")) return;
  if (userTabs.has(d.tabId)) return; // blocked while already excluded: not by these rules
  blockedEarly.set(d.tabId, d.url);
});

// ------------------------------------------------------------------ events

chrome.debugger.onEvent.addListener((source, method, params) => {
  if (source.tabId === undefined || !agentTabs.has(source.tabId)) return;
  if (FORWARD_EVENTS.has(method)) emit("cdp.event", { tabId: source.tabId, method, params });
});

chrome.debugger.onDetach.addListener((source, reason) => {
  if (source.tabId === undefined || !agentTabs.has(source.tabId)) return;
  attached.delete(source.tabId);
  emit("debugger.detached", { tabId: source.tabId, reason });
});

// Popups (window.open, target=_blank) that an agent tab's page opens join the agent's
// group. Use webNavigation, not tabs.onCreated + openerTabId: Chrome also sets
// openerTabId when the USER opens a new tab while an agent tab is active, and the
// user's tabs must never be adopted.
chrome.webNavigation.onCreatedNavigationTarget.addListener(async (details) => {
  await ready;
  if (status !== "connected" || !agentTabs.has(details.sourceTabId)) {
    markUserTab(details.tabId); // opened from one of the user's tabs
    return;
  }
  const tabId = details.tabId;
  if (agentTabs.has(tabId)) return;
  agentTabs.add(tabId);
  await saveState();
  let currentUrl = "";
  try {
    const tab = await chrome.tabs.get(tabId);
    await ensureGroup(tabId, tab.windowId);
    await attach(tabId);
    const now = await chrome.tabs.get(tabId);  // after attach: later navigations are guarded
    currentUrl = now.url || now.pendingUrl || "";
  } catch (e) { /* the popup may already be closing */ }
  // The popup's first navigation (and any redirect) may have run before Fetch was enabled:
  // the CLI checks both URLs itself and closes the tab if the policy refuses either.
  emit("tab.created", { tabId, openerTabId: details.sourceTabId, url: details.url || "", currentUrl });
});

chrome.tabs.onRemoved.addListener(async (tabId) => {
  userTabs.delete(tabId);  // dropped from the rules at their next update
  blockedEarly.delete(tabId);
  if (!agentTabs.has(tabId)) return;
  agentTabs.delete(tabId);
  attached.delete(tabId);
  await saveState();
  emit("tab.removed", { tabId });
});

chrome.tabs.onUpdated.addListener((tabId, change, tab) => {
  if (!agentTabs.has(tabId)) return;
  if (change.url === undefined && change.title === undefined && change.status === undefined) return;
  emit("tab.updated", { tabId, url: tab.url || "", title: tab.title || "", status: tab.status || "" });
});

// ------------------------------------------------------------------ lifecycle

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (sender.id !== chrome.runtime.id) return;
  if (msg.type === "getStatus") { reply({ status, lastError }); return; }
  if (msg.type === "connect") { connect(); reply({}); return; }
  if (msg.type === "disconnect") { if (ws) ws.close(1000); reply({}); return; }
});

chrome.alarms.create(RECONNECT_ALARM, { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener((a) => { if (a.name === RECONNECT_ALARM) connect(); });
chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);
chrome.storage.onChanged.addListener((changes, area) => {
  if (area === "local" && (changes.token || changes.port)) {
    if (ws) ws.close(1000);
    connect();
  }
});
clearRules(); // rules left by a worker that stopped mid-run
connect();
