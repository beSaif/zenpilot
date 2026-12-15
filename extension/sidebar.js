// zenpilot sidebar: onboarding, chat, steps, cards, history and settings. Talks only to the
// background script, which owns the native port (docs/design/protocol.md).
const $ = (id) => document.getElementById(id);
const main = $("main"), footer = $("footer");

// Placeholders until the signed .pkg and the site pages exist.
const DOWNLOAD_URL = "https://zenpilot.codesaif.dev/download";
const DEMO_URL = "https://zenpilot.codesaif.dev/#demo";
const LINUX_CMD = "curl -fsSL zenpilot.codesaif.dev/install | sh";
const OPENROUTER = "https://openrouter.ai/api/v1";
const MODELS = {
  anthropic: [["claude-sonnet-5-5", "Claude Sonnet 5.5"], ["claude-opus-5-5", "Claude Opus 5.5"]],
  "claude-code": [["claude-sonnet-5-5", "Claude Sonnet 5.5"], ["claude-opus-5-5", "Claude Opus 5.5"]],
  openrouter: [["anthropic/claude-sonnet-5.5", "Claude Sonnet 5.5"], ["anthropic/claude-opus-5.5", "Claude Opus 5.5"]],
};
const SUGGESTIONS = [
  "Apply for this job using my CV, stop before sending",
  "Fill my IKEA cart for a standing-desk setup",
  "Read my open tabs, note one line each, close them",
];
const LESSONS = [
  "How do I add a measure in Power BI?",
  "Show me how to filter emails into a label in Gmail",
  "Where do I change my email on GitHub?",
];

// Appearance: Quiet (light) or Dusk (dark); "auto" follows the system. Kept per browser, before first paint.
const THEME_KEY = "theme";
function setTheme(t) {
  if (t === "light" || t === "dark") document.documentElement.dataset.theme = t;
  else delete document.documentElement.dataset.theme;
  try { localStorage.setItem(THEME_KEY, t); } catch { /* a convenience only */ }
}
try { setTheme(localStorage.getItem(THEME_KEY) || "auto"); } catch { /* auto */ }
// In the floating panel (float.js) the page draws the glass behind this page, so it stays see-through.
if (new URLSearchParams(location.search).has("float")) document.documentElement.dataset.surface = "float";

function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "on") for (const [ev, fn] of Object.entries(v)) el.addEventListener(ev, fn);
    else if (k === "class") el.className = v;
    else if (v === true) el.setAttribute(k, "");
    else if (v !== false && v != null) el.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid.nodeType ? kid : String(kid));
  return el;
}
const clear = (el) => { while (el.firstChild) el.firstChild.remove(); };

// The model's replies are Markdown, parsed by markdown-it (vendor/) into tokens. The DOM is built from
// the tokens, never innerHTML: the text can quote web pages. HTML in the text stays text.
const md = markdownit({ breaks: true, linkify: true });
const SAFE_LINK = /^(https?:|mailto:)/i;

function opener(t) {
  if (t.type === "heading_open") return h("p", { class: "md-h" });
  if (t.type === "link_open") {
    const href = t.attrGet("href") || "";
    return SAFE_LINK.test(href) ? h("a", { href, target: "_blank", rel: "noopener" }) : h("span");
  }
  const el = h(t.tag, { start: t.attrGet("start") });
  const align = /text-align:(\w+)/.exec(t.attrGet("style") || "");
  if (align) el.style.textAlign = align[1];
  return el;
}

function leaf(t) {
  switch (t.type) {
    case "inline": return build(t.children);
    case "code_inline": return h("code", {}, t.content);
    case "fence": case "code_block": return h("pre", {}, h("code", {}, t.content.replace(/\n$/, "")));
    case "softbreak": case "hardbreak": return h("br");
    case "hr": return h("hr");
    default: return t.content; // text, and an image's alt text: replies don't load images
  }
}

function build(tokens) {
  const stack = [document.createDocumentFragment()];
  for (const t of tokens) {
    const top = stack[stack.length - 1];
    if (t.nesting === -1) stack.pop();
    else if (t.nesting === 0) top.append(leaf(t));
    else if (t.hidden) stack.push(top); // a tight list's paragraph: its text goes straight in the li
    else {
      const el = opener(t);
      top.append(t.tag === "table" ? h("div", { class: "md-table" }, el) : el); // a wide table scrolls
      stack.push(el);
    }
  }
  return stack[0];
}
const markdown = (text) => build(md.parse(text, {}));
const setMarkdown = (el, text) => { clear(el); el.append(markdown(text)); };
const svg = (d, box = "0 0 16 16") => {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", box);
  const p = document.createElementNS("http://www.w3.org/2000/svg", "path");
  p.setAttribute("d", d);
  s.append(p);
  return s;
};
const SEND_ICON = () => svg("M8 2.5 3 7.5l1.1 1.1L7.2 5.5V14h1.6V5.5l3.1 3.1L13 7.5Z");
const usd = (n) => `$${(n || 0).toFixed(2)}`;
const host = (origin) => { try { return new URL(origin).host; } catch { return origin || ""; } };
const store = {
  async get(key) { try { return (await browser.storage.local.get(key))[key]; } catch { return undefined; } },
  async set(values) { try { await browser.storage.local.set(values); } catch { /* storage is a convenience */ } },
};

// ---------- talking to the background script ----------
// In the floating panel, the token float.js got from the background for this frame.
const FLOAT_TOKEN = new URLSearchParams(location.search).get("float");
const bg = browser.runtime.connect({ name: FLOAT_TOKEN ? `sidebar:${FLOAT_TOKEN}` : "sidebar" });
const pending = new Map();
const prefix = `sb-${Math.random().toString(36).slice(2, 8)}-`;
let reqN = 0;

function request(msg, timeout = 90000) {
  const id = prefix + ++reqN;
  return new Promise((resolve) => {
    const timer = setTimeout(() => {
      pending.delete(id);
      resolve({ type: "error", re: id, code: "internal", message: "The helper didn't answer." });
    }, timeout);
    pending.set(id, (m) => { clearTimeout(timer); resolve(m); });
    bg.postMessage({ type: "ui.send", msg: { ...msg, id } });
  });
}

const focusMe = () => bg.postMessage({ type: "ui.focus" });
window.addEventListener("focus", focusMe);
window.addEventListener("focus", () => peekSelection()); // back from the page, maybe with text selected there
document.addEventListener("pointerdown", focusMe);

// ---------- state ----------
function newChat() {
  return { id: null, title: "", items: [], running: false, startedAt: 0, steps: 0, taskUsd: 0, prevUsd: 0, cap: null };
}
const ui = {
  conn: { status: "idle" }, hello: null, state: null, engine: "native", fake: false, settings: null,
  view: "loading", onbStep: "welcome", chat: newChat(), past: null, lastEnd: null, now: "", started: false,
  mode: "do", turn: null, speak: false, // turn: the Show me step the user is doing now
};

bg.onMessage.addListener((m) => {
  if (m.re && pending.has(m.re)) {
    pending.get(m.re)(m);
    pending.delete(m.re);
  }
  switch (m.type) {
    case "ui.snapshot":
      Object.assign(ui, { conn: m.conn, hello: m.hello, state: m.state, engine: m.engine, fake: m.fake });
      ui.chat = newChat();
      for (const ev of m.transcript) apply(ev);
      if (!ui.started) start();
      return;
    case "ui.conn": {
      const was = ui.conn.status;
      Object.assign(ui, { conn: m.conn, hello: m.hello, engine: m.engine });
      return onConn(was);
    }
    case "state":
      ui.state = m;
      recover();
      return refreshChrome();
    case "chat.started":
      return apply(m);
    default:
      if (m.re) return; // a reply to another sidebar's request
      apply(m);
  }
});

function onConn(was) {
  refreshChrome();
  const now = ui.conn.status;
  if (now === "connected" && was !== "connected") {
    loadSettings();
    recover();
    if (ui.started) resumeAfterRestart();
  }
  if (ui.view === "onb" && ui.onbStep === "helper") screens.helper();
  else if (ui.view === "onb" && (ui.onbStep === "profile" || ui.onbStep === "provider") && now === "connected") screens[ui.onbStep]();
  else if (ui.view === "chat" && (now === "connected") !== (was === "connected") && !ui.chat.items.length) renderChat();
  else if (ui.view === "settings" && now === "connected" && was !== "connected") renderSettings();
}

async function loadSettings() {
  const r = await request({ type: "settings.get" });
  if (r.type === "settings") ui.settings = r.values;
  refreshChrome();
}

async function saveSettings(values) {
  const r = await request({ type: "settings.set", values });
  if (r.type === "settings") ui.settings = r.values;
  refreshChrome();
  return r;
}

// A task is running but this sidebar never saw it start (opened later, or the background restarted).
let recovering = false;
async function recover() {
  const running = ui.state && ui.state.running;
  if (!running || recovering || ui.chat.id === running || ui.conn.status !== "connected") return;
  if (ui.chat.running && !ui.chat.id) return; // our own task; its chat.started is on the way
  recovering = true;
  const r = await request({ type: "chats.get", chat: running });
  recovering = false;
  if (r.type !== "chat" || ui.chat.id === running) return;
  ui.chat = chatFrom(r.chat, r.messages);
  ui.chat.running = true;
  ui.chat.startedAt = Date.now();
  if (ui.view === "chat") renderChat();
}

function chatFrom(id, messages) {
  const c = newChat();
  c.id = id;
  let bar = null;
  for (const m of messages) {
    if (m.role === "user") c.items.push({ kind: "user", text: m.text, selection: m.selection, page: m.page });
    else {
      const steps = (m.steps || []).filter((s) => s.tool !== "guide");
      if (steps.length) c.items.push({ kind: "steps", list: steps.map(stepFrom), open: false });
      // A Show me task's steps: its lesson, or for a replay, its guide steps.
      const taught = m.lesson || (m.steps || []).filter((s) => s.tool === "guide").map((s) => ({ say: s.label, status: s.status }));
      if (taught.length) c.items.push({ kind: "lesson", list: taught.map((s, i) => ({ n: i + 1, total: taught.length, say: s.say, why: s.why, status: s.status || "done" })) });
      if (m.text) c.items.push({ kind: "bot", text: m.text });
      if (m.lesson && m.lesson.length) bar = c.items.push({ kind: "lessonbar", chat: id }) - 1;
      c.items.push({ kind: "flag", chat: id });
    }
  }
  c.items = c.items.filter((i, n) => i.kind !== "lessonbar" || n === bar); // only the latest lesson's actions
  return c;
}
const stepFrom = (s) => ({ id: s.step, label: s.label || s.tool || "Step", status: s.status || "done", detail: s.detail });

// ---------- applying engine events to the chat ----------
const mine = (ev) => ev.chat && ev.chat === ui.chat.id;

function apply(ev) {
  const c = ui.chat;
  switch (ev.type) {
    case "_user": {
      // A new chat replaces the view, unless the view is a chat that never started (a failed first send).
      const fresh = !c.id && !c.running;
      if (ev.chat ? ev.chat !== c.id : !fresh) { ui.chat = newChat(); ui.chat.id = ev.chat || null; }
      const n = ui.chat;
      n.running = true;
      n.startedAt = Date.now();
      n.steps = 0;
      n.guide = ui.sendMode === "guide"; // a Show me turn; known for sure once a guide step arrives
      ui.sendMode = null;
      ui.lastEnd = null;
      ui.now = "";
      ui.turn = null;
      if (ui.resending === ev.text) ui.resending = null; // already on screen
      else add({ kind: "user", text: ev.text, selection: ev.selection, page: ev.page });
      if (ui.view === "chat") renderChat();
      return refreshChrome();
    }
    case "chat.started":
      if (!c.id || c.id === ev.chat) { c.id = ev.chat; c.title = ev.title; }
      return;
    case "text.delta": {
      if (!mine(ev)) return;
      let last = c.items[c.items.length - 1];
      // In Show me, what the model says between steps is its working, not the lesson: held until the turn ends.
      if (!last || last.kind !== "bot") last = add({ kind: "bot", text: "", hold: !!(c.guide && c.running) });
      last.text = (last.text + ev.text).replace(/^\s+/, "");
      if (last.el) { setMarkdown(last.el, last.text); scrollDown(); }
      return;
    }
    case "step": {
      if (!mine(ev)) return;
      if (ev.guide) c.guide = true;
      if (c.guide) return lessonStep(ev);
      let g = c.items[c.items.length - 1];
      if (!g || g.kind !== "steps") g = add({ kind: "steps", list: [], open: true });
      let s = g.list.find((x) => x.id === ev.step);
      if (!s) { s = { id: ev.step, fresh: true }; g.list.push(s); c.steps++; }
      Object.assign(s, { label: ev.label, status: ev.status, detail: ev.detail });
      ui.now = ev.status === "running" ? ev.label : ui.now;
      refresh(g);
      return refreshChrome();
    }
    case "question":
    case "approval":
      if (!mine(ev)) return;
      add({ kind: ev.type, ev, here: ev._here !== false, answer: undefined });
      ui.now = ev.type === "question" ? "Waiting for your answer" : "Waiting for you to check";
      return refreshChrome();
    case "_answered": {
      const card = c.items.find((i) => (i.kind === "question" && i.ev.question === ev.question && ev.question)
        || (i.kind === "approval" && i.ev.approval === ev.approval && ev.approval));
      if (card) { card.answer = ev.value; refresh(card); }
      ui.now = "Thinking…";
      return refreshChrome();
    }
    case "cost":
      if (!mine(ev)) return;
      c.taskUsd = ev.usd;
      c.cap = ev.cap_usd;
      return refreshChrome();
    case "turn.end":
      if (!mine(ev)) return;
      return endTurn(ev);
    case "error":
      return add({ kind: "error", code: ev.code, text: ev.message });
  }
}

// A Show me turn: guide steps are the lesson's rows; other steps only show as "Looking at the page…".
function lessonStep(ev) {
  const c = ui.chat;
  // Text before a step was the model working it out ("The panel closed, so…"): drop it.
  for (const i of c.items) if (i.kind === "bot" && i.hold) i.el?.remove();
  c.items = c.items.filter((i) => !(i.kind === "bot" && i.hold));
  // One lesson per turn, even with a card or a note between its steps.
  const lastUser = c.items.map((i) => i.kind).lastIndexOf("user");
  let g = c.items.slice(lastUser + 1).reverse().find((i) => i.kind === "lesson");
  if (!g) g = add({ kind: "lesson", list: [], busy: false });
  if (ev.status === "running") c.steps++;
  if (ev.guide) {
    // A step shown again (it failed, or the page changed) takes its own row back rather than adding one.
    let s = g.list.find((x) => x.id === ev.step) || (ev.guide.n && g.list.find((x) => x.n === ev.guide.n && x.status !== "done"));
    if (!s) { s = { id: ev.step, fresh: true }; g.list.push(s); }
    s.id = ev.step;
    if (ev.status === "running" && s.status !== "running" && ui.started) speak(ev.guide.say);
    Object.assign(s, ev.guide, { status: ev.status });
  }
  g.busy = !ev.guide && ev.status === "running";
  ui.turn = ev.guide && ev.status === "running" ? ev.guide.say : null;
  refresh(g);
  refreshChrome();
}

function speak(text) {
  if (!ui.speak || !window.speechSynthesis) return;
  speechSynthesis.cancel();
  speechSynthesis.speak(new SpeechSynthesisUtterance(String(text || "").replace(/[“”"]/g, "")));
}

function endTurn(ev) {
  const c = ui.chat;
  c.running = false;
  ui.now = "";
  ui.turn = null;
  ui.lastEnd = ev.reason;
  for (const item of c.items) {
    if (item.kind === "bot" && item.hold) { item.hold = false; refresh(item); }
    if (item.kind === "lesson" && (item.busy || item.list.some((s) => s.status === "running"))) {
      item.busy = false;
      item.list.forEach((s) => { if (s.status === "running") s.status = "stopped"; });
      refresh(item);
    }
    if (item.kind === "steps" && (item.open || item.list.some((s) => s.status === "running"))) {
      item.list.forEach((s) => { if (s.status === "running") s.status = ev.reason === "done" ? "done" : "stopped"; });
      if (ev.reason === "done") item.open = false; // finished: the steps fold away so the result shows
      refresh(item);
    }
    if ((item.kind === "question" || item.kind === "approval") && item.answer === undefined) {
      item.answer = "expired";
      refresh(item);
    }
  }
  if (ev.reason === "stopped") add({ kind: "note", text: "Stopped. Tell zenpilot how to go on, or start something new." });
  else if (ev.reason === "cap") add({ kind: "note", text: "Stopped at your limit. Raise it in Settings to let tasks go further." });
  else if (ev.reason === "error") add({ kind: "error", text: ev.summary || "Something went wrong." });
  const lastUser = c.items.map((i) => i.kind).lastIndexOf("user");
  if (ev.reason === "done" && ev.summary && !c.items.slice(lastUser).some((i) => i.kind === "bot")) add({ kind: "bot", text: ev.summary });
  if (c.id && c.items.slice(lastUser).some((i) => i.kind === "lesson" && i.list.some((s) => s.status === "done"))) {
    c.items.forEach((i) => { if (i.kind === "lessonbar") i.el?.remove(); }); // only the latest lesson's actions
    c.items = c.items.filter((i) => i.kind !== "lessonbar");
    add({ kind: "lessonbar", chat: c.id });
  }
  const secs = Math.round((Date.now() - c.startedAt) / 1000);
  add({ kind: "flag", chat: c.id, summary: ev.reason === "done"
    ? `${c.steps} step${c.steps === 1 ? "" : "s"} · ${secs >= 60 ? `${Math.floor(secs / 60)}m ${secs % 60}s` : `${secs}s`}${c.taskUsd ? ` · ${usd(c.taskUsd)}` : ""}`
    : "" });
  c.prevUsd += c.taskUsd;
  c.taskUsd = 0;
  refreshChrome();
}

function add(item) {
  ui.chat.items.push(item);
  if (ui.view === "chat") {
    main.querySelector(".empty")?.remove();
    main.append(renderItem(item));
    scrollDown(true);
  }
  return item;
}

function refresh(item) {
  if (item.el && item.el.isConnected) item.el.replaceWith(renderItem(item));
}

function scrollDown(force) {
  if (force || main.scrollHeight - main.scrollTop - main.clientHeight < 80) main.scrollTop = main.scrollHeight;
}

// ---------- header status ----------
function waitingCard() {
  return ui.chat.items.some((i) => (i.kind === "question" || i.kind === "approval") && i.answer === undefined);
}

function renderStatus() {
  const st = ui.conn.status, s = ui.state || {};
  let kind = "", text = "Ready";
  if (st === "idle" || st === "connecting") text = "Connecting";
  else if (st !== "connected") { kind = "off"; text = st === "no_helper" ? "No helper" : "Offline"; }
  else if (ui.view === "onb") text = "Setup";
  else if (ui.chat.running && waitingCard()) { kind = "paused"; text = "Needs you"; }
  else if (ui.chat.running && s.paused) { kind = "paused"; text = "Paused"; }
  else if (ui.chat.running && ui.turn) { kind = "working"; text = "Your turn"; }
  else if (ui.chat.running) { kind = "working"; text = "Working"; }
  else if (ui.lastEnd === "done") { kind = "done"; text = "Done"; }
  else if (ui.lastEnd === "stopped" || ui.lastEnd === "cap") text = "Stopped";
  $("status").className = "status " + kind;
  $("status").querySelector("b").textContent = text;
}

function refreshChrome() {
  renderStatus();
  if (ui.view === "chat") renderFooter();
}

// ---------- onboarding ----------
const ONB = ["welcome", "helper", "profile", "restart", "provider"];
function onb(step, ...kids) {
  ui.view = "onb";
  ui.onbStep = step;
  store.set({ onbStep: step });
  clear(main); clear(footer); renderStatus();
  const i = ONB.indexOf(step);
  main.append(h("div", { class: "onb" }, h("div", { class: "dots" }, ONB.map((_, j) => h("i", { class: j <= i ? "on" : "" }))), ...kids));
}

function choice(key, pick, title, body, tag, onPick) {
  return h("button", {
    class: "choice" + (pick === key ? " sel" : ""), "data-key": key,
    on: { click: (e) => { main.querySelectorAll(".choice").forEach((c) => c.classList.remove("sel")); e.currentTarget.classList.add("sel"); onPick(key); } },
  }, tag && h("span", { class: "tag" }, tag), h("b", {}, title), h("span", { class: "muted small" }, body));
}

async function finishOnboarding() {
  await store.set({ onboarded: true });
  go("chat");
}

const screens = {
  welcome() {
    onb("welcome",
      h("h1", {}, "zenpilot does things in Zen for you"),
      h("ul", { class: "list" },
        h("li", {}, "Fill in forms, shop, sort your tabs. Just say what you want."),
        h("li", {}, "You watch every step and can stop it any time."),
        h("li", {}, "It does the whole task on its own. Settings can make it ask first.")),
      h("button", { class: "btn primary block", on: { click: () => screens.helper() } }, "Get started"),
      h("p", { class: "muted small" }, "Takes about two minutes. ",
        h("a", { href: DEMO_URL, target: "_blank", rel: "noopener" }, "Watch a 30-second demo")));
  },

  helper() {
    const st = ui.conn.status;
    const found = st === "connected";
    const status = h("div", { class: "check" });
    if (found) status.append(h("span", { class: "tick" }, "✓"), h("span", {}, `Helper found, version ${ui.hello.host || ui.hello.engine}`));
    else if (st === "connecting" || st === "idle") status.append(h("span", { class: "spin" }), h("span", {}, "Looking for the helper app…"));
    else if (st === "version") status.append(h("span", {}, "This helper is a different version. Download the latest one, then check again."));
    else if (st === "no_helper") status.append(h("span", {}, "Not found yet. Open the downloaded file, then come back."));
    else status.append(h("span", {}, `The helper didn't start: ${ui.conn.message || "unknown error"}`));
    onb("helper",
      h("h1", {}, found ? "Helper app found" : "zenpilot needs its helper app"),
      h("p", { class: "muted" }, "It's what does the clicking and typing in Zen. Free, about 47 MB, no admin password."),
      !found && h("a", { class: "btn block", href: DOWNLOAD_URL, target: "_blank", rel: "noopener" }, "Download for Mac"),
      status,
      found
        ? h("button", { class: "btn primary block", on: { click: () => screens.profile() } }, "Continue")
        : h("button", { class: "btn primary block", on: { click: () => bg.postMessage({ type: "ui.reconnect" }) } }, "Check again"),
      !found && h("p", { class: "muted small" }, "Linux: ", h("span", { class: "dest" }, LINUX_CMD)),
      !found && h("button", { class: "link small", on: { click: () => finishOnboarding() } }, "Skip for now"));
  },

  profile() {
    const name = (ui.hello && ui.hello.profile) || null;
    onb("profile",
      h("h1", {}, "zenpilot works right here"),
      h("ul", { class: "list" },
        h("li", {}, "What you ask for happens in this window, in new tabs you can watch."),
        h("li", {}, `It uses the sites you're signed in to${name ? ` (profile “${name}”)` : ""}.`),
        h("li", {}, "It works without stopping to ask. Settings can make it ask before sending.")),
      h("p", { class: "note" }, "Zen restarts once to turn on remote control, then reopens your tabs. Some sites, like banks, may notice."),
      h("div", { class: "tip" }, h("b", {}, "Tip: "), "put zenpilot on the right. Click ", h("b", {}, "⌄"),
        " next to “zenpilot” at the top of this panel, then ", h("b", {}, "Move Sidebar to Right"), "."),
      h("button", {
        class: "btn primary block",
        on: {
          click: async () => {
            if (ui.conn.status === "connected") {
              await saveSettings({ profile: name });
            }
            screens.restart();
          },
        },
      }, "Continue"));
  },

  restart() {
    if (!ui.hello || ui.hello.remote !== false) return screens.provider();
    const always = h("input", { type: "checkbox", id: "always" });
    const status = h("div", { class: "check", hidden: true });
    const btn = h("button", {
      class: "btn primary block",
      on: {
        click: async () => {
          btn.disabled = true;
          status.hidden = false;
          clear(status);
          status.append(h("span", { class: "spin" }), h("span", {}, "Restarting Zen…"));
          if (always.checked) await saveSettings({ restart_without_asking: true });
          const r = await request({ type: "zen.restart" });
          if (r.type === "error") {
            clear(status); status.append(h("span", {}, r.message));
            btn.disabled = false;
            return;
          }
          ui.hello.remote = true;
          screens.provider();
        },
      },
    }, "Restart Zen now");
    onb("restart",
      h("h1", {}, "Zen needs one restart"),
      h("p", { class: "muted" }, "zenpilot works through Zen's remote control, which Zen only turns on when it starts. Your tabs come back afterwards."),
      h("label", { class: "toggle check-row", for: "always" }, always, h("span", {}, "Restart without asking next time")),
      status, btn,
      h("button", { class: "link small", on: { click: () => screens.provider() } }, "Later, before my first task"));
  },

  provider() {
    const connected = ui.conn.status === "connected";
    let pick = providerKind(ui.settings) || "openrouter";
    const keyBox = h("input", { class: "field", type: "password", autocomplete: "off", placeholder: "sk-ant-…" });
    const baseBox = h("input", { class: "field", placeholder: "http://localhost:11434/v1", value: (ui.settings && ui.settings.base_url) || "" });
    const modelBox = h("input", { class: "field", placeholder: "Model, e.g. gpt-5.5 or qwen3" });
    const keyRow = h("div", { class: "stack" }, keyBox, h("p", { class: "muted small" }, "Stored in your Mac's keychain by the helper, never in the browser."));
    const baseRow = h("div", { class: "stack" }, baseBox, modelBox);
    const err = h("p", { class: "err small", hidden: true });
    const btn = h("button", { class: "btn primary block", on: { click: () => submit() } });
    const show = () => {
      keyRow.hidden = pick === "openrouter" || pick === "claude-code";
      baseRow.hidden = pick !== "openai";
      keyBox.placeholder = pick === "anthropic" ? "sk-ant-…" : "API key (blank for local servers)";
      btn.textContent = pick === "openrouter" ? "Sign in and start" : "Start";
    };
    const fail = (m) => { err.textContent = m; err.hidden = false; btn.disabled = false; };
    async function submit() {
      err.hidden = true;
      if (!connected) return fail("Set up the helper first. Keys live in its keychain, never in the browser.");
      btn.disabled = true;
      try {
        if (pick === "openrouter") await openRouterSignIn();
        else if (pick === "claude-code") await saveSettings({ provider: "claude-code", base_url: null, model: "claude-sonnet-5-5" });
        else {
          const key = keyBox.value.trim();
          if (!key && pick === "anthropic") return fail("Paste your Anthropic API key.");
          if (pick === "openai" && !baseBox.value.trim()) return fail("Enter the server's address.");
          const values = pick === "anthropic"
            ? { provider: "anthropic", base_url: null, model: "claude-sonnet-5-5" }
            : { provider: "openai", base_url: baseBox.value.trim(), model: modelBox.value.trim() || null };
          const r = await request({ type: "key.set", provider: values.provider, key: key || null });
          keyBox.value = "";
          if (r.type === "error") return fail(r.message);
          await saveSettings(values);
          if (ui.hello) ui.hello.has_key = true;
        }
      } catch (e) {
        return fail(e.message);
      }
      finishOnboarding();
    }
    onb("provider",
      h("h1", {}, "Pick the AI that does the work"),
      choice("openrouter", pick, "Sign in with OpenRouter", "No key to copy. Pay as you go, set a monthly limit.", "Easiest", (k) => { pick = k; show(); }),
      choice("claude-code", pick, "Claude, with your Claude plan", "Uses Claude Code on this Mac, signed in to your Pro or Max plan. No key.", null, (k) => { pick = k; show(); }),
      choice("anthropic", pick, "Claude, with an Anthropic key", "Paste an API key from the Anthropic Console.", null, (k) => { pick = k; show(); }),
      choice("openai", pick, "Another OpenAI-compatible service", "OpenAI, LM Studio or Ollama. Small local models often get stuck.", "Advanced", (k) => { pick = k; show(); }),
      keyRow, baseRow, err,
      h("p", { class: "muted small" }, "A typical task costs $0.03–0.30. You can cap it per task."),
      btn,
      ui.hello && ui.hello.has_key && h("button", { class: "link small", on: { click: () => finishOnboarding() } }, "Keep the key I already saved"));
    show();
  },
};

function providerKind(s) {
  if (!s || !s.provider) return null;
  if (s.provider === "anthropic" || s.provider === "claude-code") return s.provider;
  return s.base_url && s.base_url.startsWith(OPENROUTER) ? "openrouter" : "openai";
}

// OpenRouter OAuth with PKCE (spike 0f). UNTESTED live: whether OpenRouter accepts the extension's
// identity redirect URL, and CORS on the key exchange. The key goes straight to the helper (key.set).
async function openRouterSignIn() {
  // "identity" is a required permission: Firefox doesn't allow it as an optional one, and shows no prompt for it.
  const b64url = (bytes) => btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  const verifier = b64url(crypto.getRandomValues(new Uint8Array(32)));
  const challenge = b64url(new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier))));
  const auth = new URL("https://openrouter.ai/auth");
  auth.searchParams.set("callback_url", browser.identity.getRedirectURL());
  auth.searchParams.set("code_challenge", challenge);
  auth.searchParams.set("code_challenge_method", "S256");
  const back = await browser.identity.launchWebAuthFlow({ url: auth.href, interactive: true });
  const code = new URL(back).searchParams.get("code");
  if (!code) throw new Error("OpenRouter didn't send a sign-in code back.");
  const res = await fetch(`${OPENROUTER}/auth/keys`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ code, code_verifier: verifier, code_challenge_method: "S256" }),
  });
  if (!res.ok) throw new Error(`OpenRouter refused the sign-in (${res.status}).`);
  const { key } = await res.json();
  const r = await request({ type: "key.set", provider: "openai", key });
  if (r.type === "error") throw new Error(r.message);
  await saveSettings({ provider: "openai", base_url: OPENROUTER, model: MODELS.openrouter[0][0] });
  if (ui.hello) ui.hello.has_key = true;
}

// ---------- chat ----------

function renderChat() {
  ui.view = "chat";
  clear(main);
  if (ui.chat.items.length) {
    for (const item of ui.chat.items) main.append(renderItem(item));
    main.scrollTop = main.scrollHeight;
  } else {
    main.append(emptyChat());
  }
  renderFooter(true);
  renderStatus();
}

function emptyChat() {
  if (ui.conn.status !== "connected" && ui.conn.status !== "connecting") {
    return h("div", { class: "empty" },
      h("h2", {}, "zenpilot does things in Zen for you"),
      h("ul", { class: "list" },
        h("li", {}, "Say what you want: apply for a job, fill a cart, tidy your tabs."),
        h("li", {}, "Watch each step, stop it any time."),
        h("li", {}, "It does the whole task without you.")),
      h("div", { class: "card" },
        h("h3", {}, "The helper app isn't running"),
        h("p", { class: "muted small", style: "margin:0" }, "zenpilot needs its free helper app to click and type in Zen."),
        h("div", { class: "row" },
          h("button", { class: "btn primary small", on: { click: () => screens.helper() } }, "Set it up"),
          h("a", { class: "btn small", href: DEMO_URL, target: "_blank", rel: "noopener" }, "Watch demo"))));
  }
  const guide = ui.mode === "guide";
  return h("div", { class: "empty" },
    h("h2", {}, guide ? "What should zenpilot show you?" : "What should zenpilot do?"),
    h("p", { class: "lede" }, guide ? "It points at each control on the page and waits while you do the step yourself."
      : "It clicks and types in this window while you watch. You can stop it any time."),
    h("div", { class: "ideas" }, (guide ? LESSONS : SUGGESTIONS).map((text) => h("button", { class: "idea", on: { click: () => sendTask(text) } }, text))));
}

// The composer is built once so a half-typed message survives re-renders.
const composer = (() => {
  const ta = h("textarea", { rows: 2 });
  const sel = h("div", { class: "sel", hidden: true });
  const send = h("button", { class: "send", disabled: true, title: "Send", "aria-label": "Send" }, SEND_ICON());
  const submit = () => {
    const text = ta.value.trim();
    if (!text) return;
    const picked = ui.selection;
    if (picked) dropSelection();
    const page = ui.withPage ? ui.page : null;
    ui.withPage = false;
    showPage();
    ta.value = "";
    send.disabled = true;
    store.set({ draft: "" });
    sendTask(text, false, picked, page);
  };
  ta.addEventListener("focus", () => peekSelection());
  send.addEventListener("click", submit);
  ta.addEventListener("input", () => { send.disabled = !ta.value.trim(); store.set({ draft: ta.value }); });
  ta.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submit(); } });
  const modes = h("div", { class: "seg mini", role: "radiogroup", "aria-label": "Mode" }, [["do", "Do it"], ["guide", "Show me"]].map(([v, label]) =>
    h("button", { "data-mode": v, role: "radio", on: { click: () => setMode(v) } }, label)));
  const page = h("button", { class: "pg", hidden: true, "aria-pressed": "false", on: { click: () => { ui.withPage = !ui.withPage; showPage(); ta.focus(); } } });
  const el = h("div", { class: "composer" }, sel, ta, h("div", { class: "bar" }, modes, page, send));
  return { el, ta, send, modes, sel, page };
})();

// Text the user selected in Zen goes with their next message. The helper reads it when the sidebar
// gets focus; once sent or dismissed, the same text isn't offered again until something else is selected.
let peeking = false;
async function peekSelection() {
  if (peeking || ui.view !== "chat" || ui.chat.running || ui.conn.status !== "connected" || !ui.hello) return;
  if (ui.hello.remote === false) { // nothing to read until Zen restarts; the page sent then is the tab in view
    if (!ui.page || ui.page.id) { ui.withPage = false; ui.page = { id: null }; }
    showPage();
    return;
  }
  peeking = true;
  const r = await request({ type: "selection.get" }, 6000);
  peeking = false;
  if (r.type !== "selection") return; // an older helper, or no answer: leave the chip as it is
  if (!r.page || !ui.page || r.page.id !== ui.page.id) ui.withPage = false; // on for the page it was turned on for
  ui.page = r.page || null;
  showPage();
  const s = r.selection && r.selection.text ? r.selection : null;
  if (!s) ui.selectionSkip = null;
  ui.selection = s && s.text !== ui.selectionSkip ? s : null;
  showSelection();
}
function dropSelection() {
  ui.selectionSkip = ui.selection && ui.selection.text;
  ui.selection = null;
  showSelection();
}
function showSelection() {
  const s = ui.selection, el = composer.sel;
  clear(el);
  el.hidden = !s;
  if (!s) return;
  el.append(
    h("div", { class: "head" },
      h("span", {}, "Your selection" + (s.title ? ` on ${s.title}` : "")),
      h("button", { class: "x", title: "Don't send it", "aria-label": "Don't send the selection", on: { click: () => { dropSelection(); composer.ta.focus(); } } }, "×")),
    h("div", { class: "quote" }, s.text));
}

// "This page" sends the tab the user is on with their next message, read for the model. Off until
// they turn it on, and off again once sent, so a page goes to the model only when they ask.
const withPage = (name) => "With this page" + (name ? `: ${name}` : "");
function showPage() {
  const p = ui.page, b = composer.page;
  b.hidden = !p;
  if (!p) return;
  const on = !!ui.withPage, name = p.title || p.url || "The page you're on";
  b.setAttribute("aria-pressed", String(on));
  b.title = on ? `${name} goes with your message. Click to leave it out.` : `Send ${name.replace(/^The/, "the")} with your message`;
  b.textContent = (on ? "✓ " : "+ ") + "This page";
}

// Do it: zenpilot does the task. Show me: it points at each step and the user does it (a lesson).
const PLACEHOLDER = { do: "Ask zenpilot to do something", guide: "What do you want to learn? e.g. How do I add a measure?" };
function setMode(mode, save = true) {
  ui.mode = mode === "guide" ? "guide" : "do";
  composer.ta.placeholder = PLACEHOLDER[ui.mode];
  for (const b of composer.modes.children) {
    b.classList.toggle("on", b.dataset.mode === ui.mode);
    b.setAttribute("aria-checked", String(b.dataset.mode === ui.mode));
  }
  if (!save) return;
  store.set({ mode: ui.mode });
  if (ui.view === "chat" && !ui.chat.items.length) main.querySelector(".empty")?.replaceWith(emptyChat());
  composer.ta.focus();
}
setMode("do", false);

function renderFooter(focus) {
  if (ui.view !== "chat") return;
  const stick = main.scrollHeight - main.scrollTop - main.clientHeight < 80;
  clear(footer);
  const c = ui.chat;
  footer.append(ui.restart ? restartBar() : c.running ? workingBar() : composer.el);
  if (!c.running && focus) setTimeout(() => composer.ta.focus(), 0);
  const s = ui.settings;
  const where = !s ? "" : "Working in this window";
  const total = c.prevUsd + c.taskUsd;
  const cap = c.running && c.cap ? ` of ${usd(c.cap)}` : "";
  const spent = s && s.provider === "claude-code" ? "On your Claude plan" : `This chat: ${usd(total)}${cap}`;
  footer.append(h("div", { class: "foot" }, h("span", {}, where), h("span", { class: "cost" }, spent)));
  if (stick) main.scrollTop = main.scrollHeight;
}

function workingBar() {
  const paused = ui.state && ui.state.paused;
  const ctl = (type) => async (e) => {
    e.currentTarget.disabled = true;
    const r = await request({ type });
    if (r.type === "error") add({ kind: "error", code: r.code, text: r.message });
  };
  const waiting = waitingCard();
  return h("div", { class: "run" },
    h("span", { class: "live" + (paused || waiting ? " paused" : "") }),
    paused || waiting || !ui.turn ? h("span", { class: "now" }, paused ? "Paused" : waiting ? "Waiting for you" : "Working")
      : h("span", { class: "now two" }, h("span", { class: "now" }, "Your turn"), h("small", {}, ...quoted(ui.turn))),
    !waiting && h("button", { class: "btn small", on: { click: ctl(paused ? "chat.resume" : "chat.pause") } }, paused ? "Resume" : "Pause"),
    h("button", { class: "btn small stop", on: { click: ctl("chat.stop") } }, "Stop"));
}

async function sendTask(text, retried = false, selection = null, page = null) {
  if (ui.view !== "chat") renderChat();
  if (ui.conn.status !== "connected") {
    add({ kind: "note", text: "The helper app isn't running, so zenpilot can't start. Set it up first." });
    return;
  }
  if (ui.hello && ui.hello.remote === false) {
    startRestart(text, page);
    return;
  }
  ui.sendMode = ui.mode;
  const r = await request({ type: "chat.send", chat: ui.chat.id, text, ...(ui.mode === "guide" ? { mode: "guide" } : {}), ...(selection ? { selection } : {}), ...(page ? { page } : {}) });
  const again = ui.restarted;
  ui.restarted = false;
  if (r.type !== "error") return;
  ui.chat.running = false;
  if (r.code === "stuck" && !again) { // only a restart frees Zen; the message is already on screen
    startRestart(text, page, ui.chat.items.findLast((i) => i.kind === "user"));
    return;
  }
  if (r.code === "held" && !retried) add({ kind: "banner", holder: (ui.state && ui.state.holder && ui.state.holder.kind) || "Another app", text, selection, page, answer: undefined });
  else if (r.code === "no_key") add({ kind: "error", code: r.code, text: "Add an API key first, so zenpilot can reach the AI.", fix: ["Add a key", () => screens.provider()] });
  else add({ kind: "error", code: r.code, text: r.message });
  refreshChrome();
}

// A real restart reloads this page, so the message, its chat and the tab the user was on are kept
// in storage; resumeAfterRestart picks them up once the helper is back, and sends the message.
async function restartZen(text, page = null) {
  const tab = await activeTabIndex();
  await store.set({ resume: { text, chat: ui.chat.id, tab, page, at: Date.now() } });
  const r = await request({ type: "zen.restart" });
  await store.set({ resume: null }); // still here: Zen restarted without reloading the sidebar (or failed)
  if (r.type === "error") { add({ kind: "error", code: r.code, text: r.message }); return false; }
  if (ui.hello) ui.hello.remote = true;
  return true;
}

// Tabs are matched by position: without the "tabs" permission the sidebar sees no URLs, and tab ids
// change across a restart. Zen restores tabs in order, so the position finds the same tab.
async function activeTabIndex() {
  try { const [t] = await browser.tabs.query({ active: true, currentWindow: true }); return t ? t.index : null; } catch { return null; }
}
async function focusTab(index) {
  try {
    const t = (await browser.tabs.query({ currentWindow: true })).find((x) => x.index === index);
    if (t && !t.active) await browser.tabs.update(t.id, { active: true });
  } catch { /* the tab is gone; stay where Zen put us */ }
}

let resuming = false;
async function resumeAfterRestart() {
  if (resuming || ui.conn.status !== "connected") return;
  resuming = true;
  // Every open sidebar reloads; only one may send. Each stakes a claim and the last writer wins.
  const me = Math.random().toString(36).slice(2);
  const found = await store.get("resume");
  if (!found || !found.text) return;
  await store.set({ resume: { ...found, owner: me } });
  await new Promise((done) => setTimeout(done, 300));
  const r = await store.get("resume");
  if (!r || r.owner !== me) return;
  await store.set({ resume: null });
  if (r.tab != null) await focusTab(r.tab);
  if (r.chat) {
    const c = await request({ type: "chats.get", chat: r.chat });
    if (c.type === "chat") { ui.chat = chatFrom(c.chat, c.messages); ui.lastEnd = null; }
  }
  renderChat();
  if (Date.now() - r.at > 3 * 60000 || (ui.hello && ui.hello.remote === false)) {
    composer.ta.value = r.text; // too old, or Zen came back without remote control: let the user send it
    composer.send.disabled = false;
    return;
  }
  ui.restarted = true;
  sendTask(r.text, false, null, r.page);
}

function renderItem(item) {
  const el = buildItem(item);
  item.el = el;
  return el;
}

const STEP_GLYPH = { running: "●", done: "✓", failed: "✕", stopped: "–" };

function buildItem(item) {
  switch (item.kind) {
    case "user": return h("div", { class: "msg user" },
      item.page != null && h("div", { class: "withpage" }, withPage(typeof item.page === "string" ? item.page : item.page.title || item.page.url)),
      item.selection && h("div", { class: "quote" }, item.selection), item.text);
    case "bot": return h("div", { class: "msg bot", hidden: !!item.hold }, markdown(item.text));
    case "note": return h("div", { class: "resolved" }, item.text);
    case "error":
      return h("div", { class: "banner err" }, h("span", {}, item.text),
        item.fix && h("button", { class: "btn small", on: { click: item.fix[1] } }, item.fix[0]));
    case "flag": return flagRow(item);
    case "lesson": return lessonView(item);
    case "lessonbar": return lessonBar(item);
    case "steps": {
      const done = item.list.filter((s) => s.status === "done").length;
      const running = item.list.some((s) => s.status === "running");
      const now = item.list.find((s) => s.status === "running");
      const shown = item.list.filter((s) => s !== now);
      const fold = h("details", { class: "steps", open: item.open },
        h("summary", {}, `${done} step${done === 1 ? "" : "s"} done`),
        h("ol", {}, shown.map((s) => h("li", { class: s.status + (s.fresh ? " new" : ""), title: s.detail ? String(s.detail).slice(0, 400) : null },
          h("span", { class: "d" }, STEP_GLYPH[s.status] || "·"), h("span", {}, s.label)))));
      item.list.forEach((s) => { s.fresh = false; }); // only a step's first render fades in
      fold.addEventListener("toggle", () => { item.open = fold.open; });
      return h("div", { class: "act" }, now && h("div", { class: "now" }, h("i"), now.label), shown.length > 0 && fold);
    }
    case "question": return questionCard(item);
    case "approval": return approvalCard(item);
    case "banner":
      if (item.answer) return h("div", { class: "resolved" }, `You took over. ${item.holder} was told to stop and ask you how to go on.`);
      return h("div", { class: "banner warn" },
        h("span", {}, h("b", {}, item.holder), " is using Zen right now."),
        h("button", {
          class: "btn small",
          on: {
            click: async () => {
              const r = await request({ type: "takeover" });
              if (r.type === "error") return add({ kind: "error", code: r.code, text: r.message });
              item.answer = true;
              refresh(item);
              ui.resending = item.text;
              sendTask(item.text, true, item.selection, item.page);
            },
          },
        }, "Take over"));
  }
  return h("div");
}

// Under each reply: the task's numbers and "Didn't work?", which saves a report on the chat (its
// steps and browser calls, and the user's note) to the helper's reports folder for the developers.
function flagRow(item) {
  const row = h("div", { class: "summary" }, item.summary && h("span", {}, item.summary));
  if (item.flag === "sent") row.append(h("span", {}, "✓ Saved for the developers"));
  else if (item.flag !== "open") {
    row.append(h("button", { class: "link", on: { click: () => { item.flag = "open"; refresh(item); item.el.querySelector("textarea")?.focus(); } } }, "Didn't work?"));
  }
  if (item.flag !== "open") return row;
  const note = h("textarea", { class: "field", rows: 2, placeholder: "What went wrong? (optional)" });
  const why = h("span", { class: "muted small" });
  const save = h("button", { class: "btn primary small", on: { click: async () => {
    save.disabled = true;
    const r = await request({ type: "feedback", chat: item.chat, note: note.value.trim() });
    if (r.type === "error") { save.disabled = false; why.textContent = r.message; return; }
    item.flag = "sent";
    refresh(item);
  } } }, "Save");
  const cancel = h("button", { class: "btn small", on: { click: () => { item.flag = undefined; refresh(item); } } }, "Cancel");
  return h("div", { class: "flag" }, row,
    h("p", { class: "muted small" }, "Saves this chat, its steps and the browser's log of them on your Mac, for fixing zenpilot. Nothing is sent."),
    note, h("div", { class: "row" }, save, cancel), why);
}

// A lesson: one row per step, "Your turn" on the one the user is doing.
const quoted = (text) => String(text || "").split(/(“[^”]*”|"[^"]*")/).map((part, i) => (i % 2 ? h("b", {}, part) : part));

function lessonView(item) {
  const el = h("div", { class: "lesson", hidden: !item.list.length && !item.busy },
    item.list.map((s, i) => h("div", { class: "gstep " + s.status + (s.fresh ? " new" : "") },
      h("div", { class: "gh" }, h("span", {}, `Step ${s.n || i + 1}${s.total ? ` of ${s.total}` : ""}`),
        s.status === "running" ? h("span", { class: "chip" }, h("i"), "Your turn")
          : s.status === "done" ? h("span", { class: "tick" }, "✓")
            : s.status === "failed" ? h("span", { class: "gfail" }, "Couldn't show it") : null),
      h("div", { class: "say" }, ...quoted(s.say)),
      s.why && h("div", { class: "why" }, s.why))),
    item.busy && h("div", { class: "looking" }, h("i"), "Looking at the page…"));
  item.list.forEach((s) => { s.fresh = false; });
  return el;
}

// Under a Show me reply: the lesson again without the AI, from memory, or as a how-to file.
function lessonBar(item) {
  const save = async () => {
    const r = await request({ type: "guide.export", chat: item.chat });
    item.saved = r.type === "error" ? null : r.path;
    item.why = r.type === "error" ? r.message : "";
    refresh(item);
  };
  return h("div", { class: "lessonbar" },
    h("div", { class: "row" },
      h("button", { class: "btn small", on: { click: () => replay(item.chat, false) } }, "Show me again"),
      h("button", { class: "btn small", on: { click: () => replay(item.chat, true) } }, "Practice"),
      h("button", { class: "btn small", on: { click: save } }, "Save how-to")),
    item.saved && h("div", { class: "resolved", title: item.saved }, `✓ Saved to …/${item.saved.split("/").slice(-2).join("/")}`),
    item.why && h("div", { class: "err small" }, item.why));
}

// A replay runs like a turn: chat.started, guide steps, text and turn.end.
async function replay(chat, practice) {
  if (ui.chat.running) return;
  if (ui.view !== "chat") { if (ui.past && ui.past.id === chat) { ui.chat = ui.past; ui.lastEnd = null; } renderChat(); }
  apply({ type: "_user", chat, text: practice ? "Practice this lesson" : "Show me this again" });
  ui.chat.guide = true;
  const r = await request({ type: "guide.replay", chat, practice });
  if (r.type !== "error") return;
  ui.chat.running = false;
  add({ kind: "error", code: r.code, text: r.message });
  refreshChrome();
}

function answered(text) { return h("div", { class: "resolved" }, text); }

// Zen has no remote control yet, and only turns it on at launch; or it's stuck on a session nobody can
// end, which only a restart clears. The message shows as sent, and the
// composer becomes one row: a 5-second countdown with Cancel ("Restart Zen without asking" on), or
// Restart and Cancel. Only the number changes each second; nothing is rebuilt.
const RESTART_SECONDS = 5;
function startRestart(text, page = null, shown = null) {
  const item = shown || add({ kind: "user", text, page });
  const auto = !!(ui.settings && ui.settings.restart_without_asking);
  ui.restart = { text, page, item, left: auto ? RESTART_SECONDS : null, timer: null, going: false };
  if (auto) {
    ui.restart.timer = setInterval(() => {
      const r = ui.restart;
      if (!r || r.going) return;
      if (--r.left <= 0) restartNow();
      else if (r.label) r.label.textContent = `Restarting Zen in ${r.left}`;
    }, 1000);
  }
  refreshChrome();
}

async function restartNow() {
  const r = ui.restart;
  if (!r || r.going) return;
  clearInterval(r.timer);
  r.going = true;
  renderFooter();
  if (!(await restartZen(r.text, r.page))) { cancelRestart(); return; }
  ui.restart = null; // still here: Zen restarted without reloading this page
  ui.resending = r.text; // the message is already on screen
  ui.restarted = true; // one restart per message: a Zen still stuck after it gets an error, not another
  sendTask(r.text, false, null, r.page);
}

function cancelRestart() {
  const r = ui.restart;
  if (!r) return;
  clearInterval(r.timer);
  ui.restart = null;
  ui.chat.items = ui.chat.items.filter((i) => i !== r.item);
  r.item.el?.remove();
  composer.ta.value = r.text;
  composer.send.disabled = false;
  store.set({ draft: r.text });
  if (!ui.chat.items.length) renderChat();
  else renderFooter(true);
}

function restartBar() {
  const r = ui.restart;
  const label = h("span", { class: "now" },
    r.going ? "Restarting Zen…" : r.left != null ? `Restarting Zen in ${r.left}` : "Restart Zen to start?");
  r.label = label;
  return h("div", { class: "run" },
    h("span", { class: "live paused" }),
    h("span", { class: "now two" }, label,
      h("small", {}, "So zenpilot can work in Zen. Your tabs and this message come back.")),
    !r.going && r.left == null && h("button", { class: "btn small", on: { click: restartNow } }, "Restart"),
    !r.going && h("button", { class: "btn small", on: { click: cancelRestart } }, "Cancel"));
}

function questionCard(item) {
  const q = item.ev;
  if (item.answer === "expired") return answered(`Question no longer needed: ${q.text}`);
  if (item.answer !== undefined) {
    const v = item.answer === true ? "Yes" : item.answer === false ? "No" : item.answer;
    return answered(`✓ ${q.text} You answered: ${v}`);
  }
  const reply = async (value, btns) => {
    btns.forEach((b) => { b.disabled = true; });
    const r = await request({ type: "answer", question: q.question, value });
    if (r.type === "error") { btns.forEach((b) => { b.disabled = false; }); add({ kind: "error", code: r.code, text: r.message }); }
  };
  const body = [];
  if (q.kind === "text") {
    const input = h("input", { class: "field", placeholder: "Your answer" });
    const go = h("button", { class: "btn primary small", on: { click: () => input.value.trim() && reply(input.value.trim(), [go]) } }, "Send");
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") go.click(); });
    body.push(input, h("div", { class: "row" }, go));
  } else {
    const opts = q.kind === "yesno" ? [["Yes", true], ["No", false]] : (q.choices || []).map((c) => [c, c]);
    const btns = opts.map(([label, value], i) => h("button", { class: "btn small" + (i === 0 && q.kind === "yesno" ? " primary" : "") }, label));
    btns.forEach((b, i) => b.addEventListener("click", () => reply(opts[i][1], btns)));
    body.push(h("div", { class: q.kind === "choice" ? "col" : "row" }, btns));
  }
  return h("div", { class: "card" + (item.here ? " attn" : "") },
    h("h3", {}, "zenpilot has a question"),
    h("p", { style: "margin:0" }, q.text),
    !item.here && h("p", { class: "muted small", style: "margin:0" }, "Also shown in your other zenpilot window."),
    ...body);
}

function payloadView(payload) {
  if (!payload) return null;
  let fields = null;
  try {
    const v = JSON.parse(payload);
    if (v && typeof v === "object" && !Array.isArray(v)) fields = Object.entries(v).map(([k, x]) => [k, typeof x === "string" ? x : JSON.stringify(x)]);
  } catch {
    if (/^[^=&\s]+=[^&]*(&[^=&\s]+=[^&]*)*$/.test(payload)) fields = [...new URLSearchParams(payload)];
  }
  if (!fields) return h("pre", { class: "payload" }, payload);
  return h("dl", { class: "kv" }, fields.slice(0, 30).flatMap(([k, v]) => [h("dt", {}, k), h("dd", { title: v }, v)]));
}

function approvalCard(item) {
  const a = item.ev;
  const site = host(a.origin);
  if (item.answer === "expired") return answered(`No longer needed: ${site}${a.path || ""}`);
  if (item.answer !== undefined) {
    const yes = item.answer === true;
    if (a.kind === "site") return answered(yes ? `✓ You allowed ${site} for this chat.` : `✕ You said no to ${site}.`);
    if (a.kind === "navigate") return answered(yes ? `✓ You let zenpilot open ${site}.` : `✕ You chose not to open ${site}.`);
    return answered(yes ? `✓ You approved sending to ${site}.` : "✕ You chose not to send. Nothing left the browser.");
  }
  const decide = async (allow, btns) => {
    btns.forEach((b) => { b.disabled = true; });
    const r = await request({ type: "approve", approval: a.approval, allow });
    if (r.type === "error") { btns.forEach((b) => { b.disabled = false; }); add({ kind: "error", code: r.code, text: r.message }); }
  };
  const copy = {
    site: [`Use ${site}?`, "Allow for this chat", "No"],
    navigate: [`Open ${site}?`, "Open it", "Don't open"],
    send: ["Send this?", "Send it", "Don't send"],
  }[a.kind] || ["Allow this?", "Allow", "Don't"];
  const yes = h("button", { class: "btn primary small" }, copy[1]);
  const no = h("button", { class: "btn small" }, copy[2]);
  yes.addEventListener("click", () => decide(true, [yes, no]));
  no.addEventListener("click", () => decide(false, [yes, no]));
  return h("div", { class: "card" + (item.here ? " attn" : "") },
    h("h3", {}, copy[0]),
    a.reason && h("p", { class: "muted small", style: "margin:0" }, a.reason),
    a.kind !== "site" && h("div", { class: "dest" }, `${site}${a.path && a.path !== "/" ? a.path : ""}`),
    payloadView(a.payload),
    a.kind === "send" && h("p", { class: "muted small", style: "margin:0" }, "Nothing has been sent yet."),
    !item.here && h("p", { class: "muted small", style: "margin:0" }, "Also shown in your other zenpilot window."),
    h("div", { class: "row" }, yes, no));
}

// ---------- chat history ----------
function ago(iso) {
  const days = Math.floor((Date.now() - new Date(iso).getTime()) / 86400000);
  return days <= 0 ? "Today" : days === 1 ? "Yesterday" : `${days} days ago`;
}

function backHeader(title, onBack = () => renderChat()) {
  return h("h2", { class: "head" }, h("button", { class: "icon back", title: "Back", "aria-label": "Back", on: { click: onBack } }, "←"), title);
}

async function renderHistory() {
  ui.view = "history";
  clear(main); clear(footer); renderStatus();
  const box = h("div", { class: "set" }, backHeader("Chats"));
  main.append(box);
  if (ui.conn.status !== "connected") {
    box.append(h("p", { class: "muted" }, "Chats are kept by the helper app, which isn't running."));
    return;
  }
  const r = await request({ type: "chats.list" });
  if (ui.view !== "history") return;
  const items = r.type === "chats" ? r.items : [];
  if (ui.settings && !ui.settings.save_chats) box.append(h("p", { class: "note" }, "New chats aren't being saved. Turn it on in Settings."));
  if (!items.length) {
    box.append(h("p", { class: "muted" }, "No saved chats yet. Chats are kept for 7 days, encrypted."));
    return;
  }
  box.append(h("div", { class: "history" }, items.map((c) => h("div", { class: "hrow" },
    h("button", { class: "hopen", on: { click: () => openPast(c.chat) } },
      h("b", {}, c.title || "Untitled"), h("span", { class: "muted small" }, `${ago(c.updated)} · ${usd(c.cost)}`)),
    h("button", {
      class: "icon", title: "Delete", "aria-label": "Delete chat",
      on: { click: async () => { await request({ type: "chats.delete", chat: c.chat }); renderHistory(); } },
    }, "×")))));
  box.append(h("button", {
    class: "link small",
    on: { click: async () => { await request({ type: "chats.delete", chat: "*" }); renderHistory(); } },
  }, "Delete all chats"));
}

async function openPast(id) {
  const r = await request({ type: "chats.get", chat: id });
  if (r.type !== "chat") return;
  ui.view = "past";
  const past = (ui.past = chatFrom(r.chat, r.messages));
  clear(main); clear(footer);
  main.append(backHeader("Saved chat", () => renderHistory()));
  for (const item of past.items) main.append(renderItem(item));
  footer.append(h("button", {
    class: "btn primary block",
    disabled: ui.chat.running,
    on: { click: () => { ui.chat = past; ui.lastEnd = null; renderChat(); } },
  }, ui.chat.running ? "Finish the running task first" : "Continue this chat"));
}

// ---------- settings ----------
function sw(on, fn) {
  const b = h("button", { class: "sw" + (on ? " on" : ""), role: "switch", "aria-checked": String(!!on) });
  b.addEventListener("click", async () => {
    const next = !b.classList.contains("on");
    if ((await fn(next)) === false) return;
    b.classList.toggle("on", next);
    b.setAttribute("aria-checked", String(next));
  });
  return b;
}

function select(options, value, onChange) {
  const el = h("select", {}, options.map(([v, label]) => h("option", { value: String(v), selected: String(v) === String(value) }, label)));
  el.addEventListener("change", () => onChange(el.value));
  return el;
}

async function renderSettings() {
  ui.view = "settings";
  clear(main); clear(footer); renderStatus();
  const connected = ui.conn.status === "connected";
  if (connected && !ui.settings) await loadSettings();
  const s = ui.settings || {};
  const kind = providerKind(s) || "anthropic";
  const box = h("div", { class: "set" }, backHeader("Settings"));
  main.append(box);
  let theme = "auto";
  try { theme = localStorage.getItem(THEME_KEY) || "auto"; } catch { /* auto */ }
  const seg = h("div", { class: "seg", role: "radiogroup" }, [["auto", "Auto"], ["light", "Light"], ["dark", "Dark"]].map(([v, label]) =>
    h("button", {
      class: v === theme ? "on" : "", role: "radio", "aria-checked": String(v === theme),
      on: { click: (e) => { setTheme(v); seg.querySelectorAll("button").forEach((b) => { b.classList.toggle("on", b === e.currentTarget); b.setAttribute("aria-checked", String(b === e.currentTarget)); }); } },
    }, label)));
  box.append(h("section", {}, h("label", {}, "Appearance"), seg,
    h("span", { class: "muted small" }, "Auto matches your system's light or dark mode.")));
  // The floating panel needs all-sites access; turning it off gives that access back.
  const allSites = { origins: ["<all_urls>"] };
  const floatOn = await browser.permissions.contains(allSites).catch(() => false);
  box.append(h("section", {}, h("label", {}, "Floating panel"),
    h("div", { class: "toggle" }, h("span", {}, "Float zenpilot over every page"),
      sw(floatOn, (v) => (v ? browser.permissions.request(allSites) : browser.permissions.remove(allSites).then(() => true)))),
    h("span", { class: "muted small" }, "Zen asks to let zenpilot access all sites, to draw the panel. "
      + "Some pages, like Zen's own and addons.mozilla.org, don't allow it: the sidebar still works there.")));
  box.append(h("section", {}, h("label", {}, "Show me"),
    h("div", { class: "toggle" }, h("span", {}, "Read steps aloud"), sw(ui.speak, (v) => {
      ui.speak = v;
      store.set({ speak: v });
      if (!v && window.speechSynthesis) speechSynthesis.cancel();
    })),
    h("span", { class: "muted small" }, "Says each step out loud when it's your turn.")));
  if (!connected) box.append(h("p", { class: "note" }, "The helper app isn't running. The settings below are kept by the helper."));

  // AI
  const ai = h("section", {}, h("label", {}, "AI"));
  ai.append(h("span", { class: "muted small" }, "Provider"), select([
    ["claude-code", "Claude (your Claude plan)"], ["anthropic", "Claude (Anthropic key)"], ["openrouter", "OpenRouter"], ["openai", "OpenAI-compatible"],
  ], kind, async (v) => {
    const values = v === "anthropic" || v === "claude-code" ? { provider: v, base_url: null, model: MODELS[v][0][0] }
      : v === "openrouter" ? { provider: "openai", base_url: OPENROUTER, model: MODELS.openrouter[0][0] }
        : { provider: "openai", base_url: "", model: "" };
    await saveSettings(values);
    renderSettings();
  }));
  ai.append(h("span", { class: "muted small" }, "Model"));
  if (MODELS[kind]) {
    const opts = MODELS[kind].map(([id, label], i) => [id, i === 0 ? `${label} (recommended)` : `${label} (slower, about 2x cost)`]);
    if (s.model && !opts.some(([id]) => id === s.model)) opts.push([s.model, s.model]);
    ai.append(select(opts, s.model || MODELS[kind][0][0], (v) => saveSettings({ model: v })));
  } else {
    const model = h("input", { class: "field", value: s.model || "", placeholder: "Model name" });
    const base = h("input", { class: "field", value: s.base_url || "", placeholder: "https://api.openai.com/v1" });
    model.addEventListener("change", () => saveSettings({ model: model.value.trim() || null }));
    base.addEventListener("change", () => saveSettings({ base_url: base.value.trim() || null }));
    ai.append(model, h("span", { class: "muted small" }, "Server address (base_url)"), base,
      h("span", { class: "muted small" }, "Small local models often get stuck on long tasks."));
  }
  const keyState = h("span", { class: "small" }, ui.hello && ui.hello.has_key ? "✓ Key saved in the keychain" : "No key saved");
  const keyBox = h("input", { class: "field", type: "password", autocomplete: "off", placeholder: "Paste a new key", hidden: true });
  const keyMsg = h("span", { class: "muted small" });
  const keyProvider = kind === "anthropic" ? "anthropic" : "openai";
  keyBox.addEventListener("keydown", async (e) => {
    if (e.key !== "Enter" || !keyBox.value.trim()) return;
    const r = await request({ type: "key.set", provider: keyProvider, key: keyBox.value.trim() });
    keyBox.value = "";
    keyBox.hidden = true;
    keyMsg.textContent = r.type === "error" ? r.message : "Saved.";
    if (r.type !== "error" && ui.hello) { ui.hello.has_key = true; keyState.textContent = "✓ Key saved in the keychain"; }
  });
  const keyBtns = h("div", { class: "row" },
    kind === "openrouter"
      ? h("button", { class: "btn small", on: { click: () => openRouterSignIn().then(() => renderSettings(), (e) => { keyMsg.textContent = e.message; }) } }, "Sign in again")
      : h("button", { class: "btn small", on: { click: () => { keyBox.hidden = false; keyBox.focus(); } } }, "Change key"),
    h("button", {
      class: "btn small",
      on: {
        click: async () => {
          const r = await request({ type: "key.set", provider: keyProvider, key: null });
          if (r.type !== "error" && ui.hello) ui.hello.has_key = false;
          keyState.textContent = "No key saved";
        },
      },
    }, "Remove"));
  if (kind === "claude-code") ai.append(h("span", { class: "muted small" }, "Runs through Claude Code, signed in to your Claude plan. Tasks count toward your plan's usage limits."));
  else ai.append(h("div", { class: "toggle" }, keyState), keyBtns, keyBox, keyMsg);
  box.append(ai);

  // Limits
  box.append(h("section", {}, h("label", {}, "Limits"),
    h("div", { class: "toggle" }, h("span", {}, "Stop a task at"),
      select([0.25, 0.5, 1, 2, 5].map((v) => [v, usd(v)]), s.spend_cap_usd ?? 1, (v) => saveSettings({ spend_cap_usd: Number(v) }))),
    h("div", { class: "toggle" }, h("span", {}, "Most steps per task"),
      select([25, 60, 100, 200].map((v) => [v, String(v)]), s.step_cap ?? 60, (v) => saveSettings({ step_cap: Number(v) })))));

  // How much it asks
  box.append(h("section", {}, h("label", {}, "Ask me before"),
    select([["nothing", "Nothing: do it all on its own"], ["sending", "Sending anything"], ["sites", "New sites and sending"]],
      s.ask_before || "nothing", (v) => saveSettings({ ask_before: v })),
    h("span", { class: "muted small" }, "On its own, a page with hidden instructions could steer a task. "
      + "Asking before sending shows you each form or message before it goes.")));

  // Privacy and behaviour
  const notifyOn = await browser.permissions.contains({ permissions: ["notifications"] });
  box.append(h("section", {}, h("label", {}, "Privacy"),
    h("div", { class: "toggle" }, h("span", {}, "Keep chats for 7 days"), sw(s.save_chats ?? true, (v) => saveSettings({ save_chats: v }))),
    h("div", { class: "toggle" }, h("span", {}, "Restart Zen without asking, after a 5-second countdown"), sw(!!s.restart_without_asking, (v) => saveSettings({ restart_without_asking: v }))),
    h("div", { class: "toggle" }, h("span", {}, "Notify me when the sidebar is closed and zenpilot needs me"),
      sw(notifyOn, (v) => (v ? browser.permissions.request({ permissions: ["notifications"] })
        : browser.permissions.remove({ permissions: ["notifications"] }).then(() => true))))));

  // Where it works
  box.append(h("section", {}, h("label", {}, "Where it works"),
    h("span", {}, `This window${ui.hello && ui.hello.profile ? ` (${ui.hello.profile})` : ""}, signed in as you`),
    h("button", { class: "btn small", style: "align-self:flex-start", on: { click: () => screens.profile() } }, "Change")));

  // Helper
  const upd = h("button", {
    class: "btn small", style: "align-self:flex-start", disabled: !connected,
    on: {
      click: async () => {
        upd.disabled = true;
        upd.textContent = "Updating…";
        const r = await request({ type: "helper.update" });
        upd.textContent = r.type === "error" ? r.message : "Up to date";
      },
    },
  }, "Update helper");
  box.append(h("section", {}, h("label", {}, "Helper"),
    h("span", { class: "muted small" }, connected ? `Helper ${ui.hello.host || "?"} · engine ${ui.hello.engine || "?"}` : "Not connected"),
    upd));

  if (ui.fake) {
    box.append(h("section", {}, h("label", {}, "Developer"),
      h("div", { class: "toggle" }, h("span", {}, "Engine"),
        select([["native", "Helper app"], ["fake", "Fake engine"]], ui.engine, (v) => bg.postMessage({ type: "ui.engine", engine: v }))),
      h("span", { class: "muted small" }, "Dev build only. The fake engine scripts a task with no helper.")));
  }
  box.append(h("p", { class: "muted small" }, `zenpilot ${browser.runtime.getManifest().version}`));
}

// ---------- navigation ----------
function go(view) {
  if (view === "chat") renderChat();
  else if (view === "settings") renderSettings();
  else if (view === "history") renderHistory();
  else (screens[view] || screens.welcome)();
}

$("settingsBtn").addEventListener("click", () => (ui.view === "settings" ? renderChat() : renderSettings()));
$("historyBtn").addEventListener("click", () => (ui.view === "history" ? renderChat() : renderHistory()));
// New chat while a task runs stops it: a Show me step can wait on the user for minutes.
$("newBtn").addEventListener("click", () => {
  if (ui.chat.running) request({ type: "chat.stop" });
  ui.chat = newChat();
  ui.lastEnd = null;
  renderChat();
});

async function start() {
  ui.started = true;
  const [onboarded, step, draft, mode, speakOn] = await Promise.all(["onboarded", "onbStep", "draft", "mode", "speak"].map((k) => store.get(k)));
  if (draft) { composer.ta.value = draft; composer.send.disabled = false; }
  setMode(mode, false);
  ui.speak = !!speakOn;
  if (ui.conn.status === "connected") loadSettings();
  if (ui.chat.running || onboarded) go("chat");
  else go(step || "welcome");
  resumeAfterRestart();
}
