// zenpilot background script (design §5). Owns the native port to the helper, speaks
// docs/design/protocol.md, and fans engine messages out to every open sidebar.
const HOST = "zenpilot";
const VERSIONS = [1, 1];
const EXT_VERSION = browser.runtime.getManifest().version;
const FAKE = typeof FakeEngine === "function"; // dev/fake-engine.js is left out of the AMO build
const IDLE_CLOSE_MS = 5 * 60 * 1000; // close the port this long after the last sidebar closes, if idle
const ATTENTION = new Set(["question", "approval"]);

let port = null; // the native port, or a FakeEngine in dev builds
let engine = "native";
let conn = { status: "idle" }; // idle | connecting | connected | no_helper | no_engine | version | error
let hello = null;
let state = null;
let helloId = null;
let retries = 0;
let retryTimer = null;
let idleTimer = null;
let joiner = new Wire.Joiner();
let seq = 0;
const nextId = () => `bg-${Date.now().toString(36)}-${++seq}`;

// Sidebars: one runtime port per open sidebar (or sidebar page in a tab), with when it was last focused.
const sidebars = new Map(); // port -> {focusedAt}
// Events of the current chat, replayed to a sidebar that opens mid-task.
let transcript = [];
let transcriptChat = null;

function broadcast(msg) {
  for (const p of sidebars.keys()) p.postMessage(msg);
}

function focused() {
  let best = null;
  for (const [p, s] of sidebars) if (!best || s.focusedAt > sidebars.get(best).focusedAt) best = p;
  return best;
}

function setConn(next) {
  conn = next;
  broadcast({ type: "ui.conn", conn, hello, engine });
}

// ---------- native port ----------
async function connect() {
  clearTimeout(retryTimer);
  if (port) return;
  setConn({ status: "connecting" });
  let pick = "native";
  if (FAKE) pick = (await browser.storage.local.get("engine")).engine === "fake" ? "fake" : "native";
  if (port) return; // another connect() won the race while storage was read
  engine = pick;
  joiner = new Wire.Joiner();
  const p = engine === "fake" ? new FakeEngine() : browser.runtime.connectNative(HOST);
  port = p;
  p.onMessage.addListener((raw) => { if (port === p) receive(raw); });
  p.onDisconnect.addListener((dp) => {
    if (port !== p) return;
    port = null;
    hello = null;
    const why = (dp && dp.error && dp.error.message) || "";
    if (/no such native application/i.test(why)) setConn({ status: "no_helper", message: why });
    else if (conn.status !== "version" && conn.status !== "no_engine") setConn({ status: "error", message: why || "The helper stopped." });
    scheduleRetry();
  });
  helloId = nextId();
  post({ type: "hello", id: helloId, versions: VERSIONS, ext: EXT_VERSION });
}

function disconnect() {
  clearTimeout(retryTimer);
  if (!port) return;
  const p = port;
  port = null;
  hello = null;
  p.disconnect();
  setConn({ status: "idle" });
}

function scheduleRetry() {
  clearTimeout(retryTimer);
  if (!sidebars.size || conn.status === "version") return; // reconnect when a sidebar opens again
  const wait = Math.min(30000, 1000 * 2 ** retries++);
  retryTimer = setTimeout(connect, wait);
}

function post(msg) {
  for (const f of Wire.frame(msg, nextId())) port.postMessage(f);
}

function receive(raw) {
  let msg;
  try {
    msg = joiner.push(raw);
  } catch (e) {
    console.warn("zenpilot:", e.message);
    return;
  }
  if (!msg) return;
  if (msg.re && msg.re === helloId) {
    if (msg.type === "hello") {
      hello = msg;
      retries = 0;
      setConn({ status: "connected" });
    } else if (msg.type === "error") {
      setConn({ status: msg.code === "version" || msg.code === "no_engine" ? msg.code : "error", message: msg.message });
    }
    return;
  }
  if (msg.type === "state") {
    state = msg;
    if (!msg.running && !sidebars.size) armIdleClose();
  }
  record(msg);
  if (ATTENTION.has(msg.type)) {
    const target = focused();
    for (const p of sidebars.keys()) p.postMessage({ ...msg, _here: p === target });
    if (!target) attention(msg);
    return;
  }
  broadcast(msg);
}

// ---------- transcript ----------
function record(msg) {
  if (msg.type === "chat.started" && transcript.length && !transcriptChat) transcriptChat = msg.chat;
  if (!msg.chat || msg.chat !== transcriptChat) return;
  if (["chat.started", "text.delta", "step", "question", "approval", "cost", "turn.end", "error"].includes(msg.type)) {
    transcript.push(msg);
    if (transcript.length > 5000) transcript.splice(1, transcript.length - 5000); // keep the user's message
  }
}

function recordOutgoing(msg) {
  if (msg.type === "chat.send") {
    const ev = { type: "_user", chat: msg.chat, text: msg.text, ...(msg.selection ? { selection: msg.selection.text } : {}),
      ...(msg.page ? { page: msg.page.title || msg.page.url || "" } : {}) };
    if (!msg.chat || msg.chat !== transcriptChat) { transcript = []; transcriptChat = msg.chat || null; }
    transcript.push(ev);
    broadcast(ev);
  } else if (msg.type === "answer" || msg.type === "approve") {
    const ev = { type: "_answered", chat: transcriptChat, question: msg.question, approval: msg.approval,
      value: msg.type === "answer" ? msg.value : msg.allow };
    transcript.push(ev);
    broadcast(ev);
    clearAttention();
  }
}

// ---------- attention (sidebar closed) ----------
async function attention(msg) {
  browser.action.setBadgeText({ text: "!" });
  browser.action.setBadgeBackgroundColor({ color: "#e8603c" });
  browser.action.setTitle({ title: "zenpilot needs you. Click to open the sidebar." });
  // sidebarAction.open() needs a user gesture, so a notification is the most we can do.
  if (!(await browser.permissions.contains({ permissions: ["notifications"] }))) return;
  const text = msg.type === "question" ? msg.text : `Check before zenpilot goes on: ${msg.origin || ""}${msg.path || ""}`;
  browser.notifications.create("zenpilot-attention", {
    type: "basic", iconUrl: browser.runtime.getURL("logo.svg"),
    title: "zenpilot needs you", message: `${text}\nClick the zenpilot button (Alt+Shift+Z) to answer.`,
  });
}

function clearAttention() {
  browser.action.setBadgeText({ text: "" });
  browser.action.setTitle({ title: "zenpilot" });
  if (browser.notifications) browser.notifications.clear("zenpilot-attention");
}

function armIdleClose() {
  clearTimeout(idleTimer);
  idleTimer = setTimeout(() => { if (!sidebars.size && !(state && state.running)) disconnect(); }, IDLE_CLOSE_MS);
}

// ---------- sidebars ----------
browser.runtime.onConnect.addListener((p) => {
  if (p.name !== "sidebar" && !p.name.startsWith("sidebar:")) return;
  const from = p.sender || {};
  if (from.tab && from.frameId !== 0) { // framed in a page: only float.js's own frame, with its token
    const token = p.name.slice("sidebar:".length);
    if (!token || floatTokens.get(token) !== from.tab.id) return p.disconnect();
    floatTokens.delete(token);
  }
  sidebars.set(p, { focusedAt: Date.now() });
  clearTimeout(idleTimer);
  clearAttention();
  p.onDisconnect.addListener(() => {
    sidebars.delete(p);
    if (!sidebars.size) armIdleClose();
  });
  p.onMessage.addListener((m) => fromSidebar(p, m));
  p.postMessage({ type: "ui.snapshot", conn, hello, state, engine, fake: FAKE, transcript, transcriptChat });
  if (!port) { retries = 0; connect(); }
});

async function fromSidebar(p, m) {
  switch (m.type) {
    case "ui.focus":
      if (sidebars.has(p)) sidebars.get(p).focusedAt = Date.now();
      return;
    case "ui.reconnect":
      retries = 0;
      disconnect();
      return connect();
    case "ui.engine":
      if (!FAKE) return;
      await browser.storage.local.set({ engine: m.engine === "fake" ? "fake" : "native" });
      disconnect();
      return connect();
    case "ui.send": {
      const msg = m.msg;
      if (!port || conn.status !== "connected") {
        p.postMessage({ type: "error", re: msg.id, code: "no_engine", message: "The zenpilot helper isn't connected." });
        return;
      }
      recordOutgoing(msg);
      post(msg);
      return;
    }
  }
}

// ---------- floating panel ----------
// float.js draws the panel into every page once the user grants all-sites access (Settings >
// Appearance), and loses it again when they take the access back.
const FLOAT_SCRIPT = { id: "zp-float", matches: ["<all_urls>"], js: ["float.js"], runAt: "document_idle" };
const ALL_SITES = { origins: ["<all_urls>"] };
const floatTokens = new Map(); // one-time token -> tab id, for the panel frame float.js is about to make

async function syncFloat(inject) {
  const on = await browser.permissions.contains(ALL_SITES);
  const have = (await browser.scripting.getRegisteredContentScripts({ ids: [FLOAT_SCRIPT.id] })).length > 0;
  if (on && !have) await browser.scripting.registerContentScripts([FLOAT_SCRIPT]);
  if (!on && have) await browser.scripting.unregisterContentScripts({ ids: [FLOAT_SCRIPT.id] });
  if (on && inject) { // pages already open get it now, not at their next load
    for (const t of await browser.tabs.query({})) {
      browser.scripting.executeScript({ target: { tabId: t.id }, files: ["float.js"] }).catch(() => {});
    }
  }
}
syncFloat(false).catch(() => {});
browser.permissions.onAdded.addListener(() => syncFloat(true).catch(() => {}));
browser.permissions.onRemoved.addListener(() => syncFloat(false).catch(() => {}));

// The panel cancels the page's zoom (Zen keeps one per site) so it keeps one size and place everywhere.
browser.tabs.onZoomChange.addListener(({ tabId, newZoomFactor }) => {
  browser.tabs.sendMessage(tabId, { type: "float.zoom", zoom: newZoomFactor }, { frameId: 0 }).catch(() => {});
});

browser.runtime.onMessage.addListener((m, sender) => {
  if (!m || !sender.tab || sender.frameId !== 0) return undefined;
  if (m.type === "float.zoom") return browser.tabs.getZoom(sender.tab.id);
  if (m.type !== "float.token") return undefined;
  const token = crypto.randomUUID();
  floatTokens.set(token, sender.tab.id);
  if (floatTokens.size > 100) floatTokens.delete(floatTokens.keys().next().value);
  return Promise.resolve(token);
});

// ---------- toolbar button ----------
// The keyboard shortcut is the manifest's _execute_sidebar_action command; Firefox handles it.
browser.action.onClicked.addListener(() => browser.sidebarAction.toggle());
