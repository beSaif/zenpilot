(cmd, send, el, step) => {
  // Show me: a ghost cursor, a spotlight and a bubble that tell the user what to do on the page,
  // then wait for them to do it. Runs in the "zenpilot" sandbox like the badge, so the page can't
  // reach it or fake its buttons. Messages go out as ["guide", {id, event, ...}].
  let g = globalThis.zenpilotGuide;
  const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const end = () => {
    if (!g) return;
    g.drop(g.s);
    g.s = null;
    cancelAnimationFrame(g.raf);
    g.host.remove();
    globalThis.zenpilotGuide = null;
  };
  // Taken out of the page, say by document.open(): start over.
  if (g && !g.host.isConnected) end(), (g = null);
  if (cmd === "off") return end(), null;
  if (cmd === "hide") { if (g) g.host.hidden = true; return null; }

  // The clipping boxes around a node: the viewport and every scroller it sits in.
  const clipsOf = (n) => {
    const out = [];
    for (let a = n.parentElement; a && a !== document.body && a !== document.documentElement; a = a.parentElement) {
      const st = getComputedStyle(a);
      if (/hidden|auto|scroll|clip/.test(st.overflowX + st.overflowY)) out.push(a);
    }
    return out;
  };
  // Where a node is: its box, the part of it one can see, the click point, and which way it lies when hidden.
  const measure = (n, clips) => {
    if (!n || !n.isConnected || !n.getClientRects().length) return null;
    const r = n.getBoundingClientRect();
    if (!r.width && !r.height) return null;
    const c = {l: 0, t: 0, r: innerWidth, b: innerHeight};
    for (const a of clips) {
      const k = a.getBoundingClientRect();
      c.l = Math.max(c.l, k.left); c.t = Math.max(c.t, k.top); c.r = Math.min(c.r, k.right); c.b = Math.min(c.b, k.bottom);
    }
    const v = {l: Math.max(r.left, c.l), t: Math.max(r.top, c.t), r: Math.min(r.right, c.r), b: Math.min(r.bottom, c.b)};
    const seen = v.r - v.l > 2 && v.b - v.t > 2;
    const dir = seen ? "" : r.bottom <= c.t ? "up" : r.top >= c.b ? "down" : r.right <= c.l ? "left" : "right";
    return {r, c, v, seen, dir, x: (v.l + v.r) / 2, y: (v.t + v.b) / 2};
  };

  // Out of reach: too small to see, invisible, or left of or above the page's start, where no scrolling goes.
  // Sites keep the real checkbox there and draw a look-alike (Gmail's filter options).
  const away = (n) => {
    const r = n.getBoundingClientRect();
    if (r.width <= 2 || r.height <= 2) return true;
    if (n.checkVisibility && !n.checkVisibility({opacityProperty: true, visibilityProperty: true})) return true;
    return r.right + scrollX <= 0 || r.bottom + scrollY <= 0;
  };
  const flat = (v) => (v || "").replace(/\s+/g, " ").trim().toLowerCase();
  const nameOf = (n) => flat(n.getAttribute("aria-label") ||
    (n.getAttribute("aria-labelledby") || "").split(/\s+/).map((id) => document.getElementById(id)?.textContent || "").join(" ") ||
    [...(n.labels || [])].map((l) => l.textContent).join(" ") || n.textContent || n.title);
  // What the user sees of a control that is out of reach: its label, a visible copy, or the look-alike box beside
  // the text with its name. [node, sure]: sure when clicking it is the same as clicking the control; else only
  // the control changing counts.
  const standIn = (n) => {
    if (!n || !n.isConnected || !n.getClientRects().length || !away(n)) return [n, true];
    const ok = (c) => c && c !== n && c.isConnected && c.getClientRects().length && !away(c);
    const name = nameOf(n);
    const ids = (n.getAttribute("aria-labelledby") || "").split(/\s+/).filter(Boolean).map((id) => document.getElementById(id));
    let hit = [...(n.labels || []), ...ids].find(ok);
    if (!hit && name) {
      const sel = n.getAttribute("role") ? `[role="${n.getAttribute("role")}"]` : n.tagName.toLowerCase() + (n.type ? `[type="${n.type}"]` : "");
      hit = [...document.querySelectorAll(sel)].find((c) => ok(c) && nameOf(c) === name);
    }
    if (hit) return [hit, true];
    let text = null;
    for (let a = n.parentElement, i = 0; !text && name && a && i < 6; a = a.parentElement, i++) {
      text = [...a.querySelectorAll("*")].find((c) => ok(c) && !c.children.length && flat(c.textContent) === name);
    }
    if (!text) return [n, true];
    // The row that holds the control and its text; in it, a small empty box is the one drawn as the control.
    let row = text.parentElement;
    while (row && !row.contains(n)) row = row.parentElement;
    const small = (c) => { const r = c.getBoundingClientRect(); return r.width >= 8 && r.width <= 48 && r.height >= 8 && r.height <= 48; };
    const box = row && [...row.querySelectorAll("*")].find((c) => ok(c) && !flat(c.textContent) && small(c) && !c.contains(text));
    return [box || text, false];
  };

  if (cmd === "where") {
    const n = el ? standIn(el)[0] : g?.s?.el;
    const m = n && measure(n, clipsOf(n));
    return m && m.seen ? [Math.round(m.x), Math.round(m.y)] : null;
  }
  if (cmd !== "show") return null;
  if (el && !measure(el, [])) return "gone";
  // real: the control the step is about; el: what the user sees of it, which the spotlight and cursor follow.
  const real = el;
  const [shown, sure] = standIn(real);
  el = shown;
  if (el !== real && el && !measure(el, clipsOf(el))?.seen) el.scrollIntoView({block: "center", behavior: "instant"});

  if (!g) {
    for (const old of document.querySelectorAll("zenpilot-guide")) old.remove();
    const host = document.createElement("zenpilot-guide");
    const root = host.attachShadow({mode: "closed"});
    const sheet = new CSSStyleSheet();
    sheet.replaceSync(`
      :host { all: initial !important; display: block !important; position: fixed !important;
        z-index: 2147483647 !important; width: 0; height: 0; --accent: 232, 96, 60; --ok: 34, 197, 94; }
      :host([hidden]) { display: none !important; }
      * { box-sizing: border-box; }
      [hidden] { display: none !important; }
      .spot { position: fixed; left: 0; top: 0; border-radius: 10px; pointer-events: none;
        box-shadow: 0 0 0 3px rgb(var(--accent)), 0 0 24px 6px rgba(var(--accent), .4), 0 0 0 200vmax rgba(10, 10, 15, .28);
        transition: opacity .25s, box-shadow .25s; animation: glow 2.4s ease-in-out infinite; }
      .spot.ok { --accent: var(--ok); animation: none; }
      .cur { position: fixed; left: 0; top: 0; width: 0; height: 0; pointer-events: none; transition: opacity .25s; }
      .cur svg { position: absolute; left: -4px; top: -2px; width: 24px; height: 28px; overflow: visible;
        filter: drop-shadow(0 2px 3px rgba(0, 0, 0, .35)); transform-origin: 4px 2px; }
      .tap { position: absolute; left: -17px; top: -17px; width: 34px; height: 34px; border-radius: 50%;
        border: 2.5px solid rgb(var(--accent)); opacity: 0; }
      .cur.tapping .tap { animation: tap 1.6s ease-out infinite; }
      .cur.tapping svg { animation: press 1.6s ease-out infinite; }
      .caret { position: fixed; left: 0; top: 0; width: 2px; border-radius: 1px; pointer-events: none;
        background: rgb(var(--accent)); animation: blink 1.06s steps(1) infinite; }
      .edge { position: fixed; left: 0; top: 0; pointer-events: auto; cursor: pointer; white-space: nowrap;
        padding: 7px 13px; border-radius: 16px; background: rgb(var(--accent)); color: #fff;
        font: 600 13px/18px -apple-system, BlinkMacSystemFont, system-ui, sans-serif;
        box-shadow: 0 0 0 1px rgba(255, 255, 255, .25), 0 4px 14px rgba(0, 0, 0, .3); }
      .edge.up { animation: nudge-up 1.4s ease-in-out infinite; }
      .edge.down { animation: nudge-down 1.4s ease-in-out infinite; }
      .bubble { position: fixed; left: 0; top: 0; pointer-events: auto; width: max-content;
        min-width: 240px; max-width: min(300px, calc(100vw - 16px)); padding: 12px 14px 12px;
        border-radius: 12px; background: rgba(24, 24, 27, .96); color: #fff; text-align: left;
        box-shadow: 0 0 0 1px rgba(255, 255, 255, .14), 0 8px 28px rgba(0, 0, 0, .38);
        font: 400 13px/18px -apple-system, BlinkMacSystemFont, system-ui, sans-serif;
        transition: opacity .25s; }
      .bubble.shake { animation: shake .4s ease-in-out; }
      .out { opacity: 0 !important; }
      .notch { position: absolute; width: 12px; height: 12px; background: rgb(24, 24, 27);
        transform: rotate(45deg); border-radius: 2px; }
      .head { display: flex; align-items: center; gap: 8px; margin: -2px -6px 6px 0; }
      .count { flex: 1; color: #ffa585; font-size: 11px; font-weight: 600; letter-spacing: .04em; text-transform: uppercase; }
      .say { font-size: 14px; line-height: 20px; font-weight: 600; }
      .say b { font-weight: 700; color: #ffd2c2; }
      .why { margin-top: 4px; font-size: 12px; line-height: 17px; color: rgba(255, 255, 255, .68); }
      .typed { display: flex; align-items: flex-start; gap: 6px; margin-top: 10px; padding: 6px 6px 6px 9px;
        border-radius: 8px; background: rgba(255, 255, 255, .08); box-shadow: inset 0 0 0 1px rgba(255, 255, 255, .1); }
      code { flex: 1; min-width: 0; padding-top: 4px; font: 500 12px/17px ui-monospace, SFMono-Regular, Menlo, monospace;
        color: #fff; overflow-wrap: anywhere; user-select: all; -webkit-user-select: all; }
      .keys { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; margin-top: 10px; color: rgba(255, 255, 255, .5); font-size: 12px; }
      kbd { display: inline-block; min-width: 26px; padding: 3px 7px; border-radius: 6px; text-align: center;
        font: 600 12px/16px -apple-system, BlinkMacSystemFont, system-ui, sans-serif; color: #fff;
        background: rgba(255, 255, 255, .12); box-shadow: inset 0 -2px 0 rgba(0, 0, 0, .35), inset 0 0 0 1px rgba(255, 255, 255, .16); }
      .going { display: flex; align-items: center; gap: 8px; margin-top: 8px; font-size: 12px; color: rgba(255, 255, 255, .7); }
      .bar { flex: 1; height: 3px; border-radius: 2px; background: rgba(255, 255, 255, .14); overflow: hidden; }
      .bar i { display: block; height: 100%; width: 0; background: rgb(var(--accent)); transition: width .15s; }
      .nudge { margin-top: 8px; padding: 6px 9px; border-radius: 8px; font-size: 12px; line-height: 17px;
        background: rgba(245, 165, 36, .16); color: #fcd34d; }
      .tip { margin-top: 8px; font-size: 12px; line-height: 17px; color: rgba(255, 255, 255, .6); }
      .tip b { color: rgba(255, 255, 255, .85); font-weight: 600; }
      .row { display: flex; align-items: center; gap: 6px; margin-top: 12px; }
      .grow { flex: 1; }
      .busy { margin-top: 12px; font-size: 12px; color: rgba(255, 255, 255, .7); }
      .nice { display: none; align-items: center; gap: 8px; font-size: 14px; font-weight: 600; }
      .nice svg { width: 20px; height: 20px; flex: none; }
      .bubble.ok > :not(.nice, .notch) { display: none !important; }
      .bubble.ok > .nice { display: flex; }
      .bubble.ok { min-width: 0; }
      .bubble.dock { min-width: 280px; max-width: min(380px, calc(100vw - 16px)); }
      button { all: unset; box-sizing: border-box; flex: none; height: 28px; padding: 0 11px; border-radius: 14px;
        cursor: pointer; font: 600 12px/28px -apple-system, BlinkMacSystemFont, system-ui, sans-serif;
        background: rgba(255, 255, 255, .14); color: #fff; }
      button:hover { background: rgba(255, 255, 255, .24); }
      button:focus-visible { outline: 2px solid #fff; outline-offset: 2px; }
      button.ghost { background: none; color: rgba(255, 255, 255, .72); }
      button.ghost:hover { background: rgba(255, 255, 255, .1); color: #fff; }
      button.primary { background: rgb(var(--accent)); }
      button.primary:hover { background: #c8461f; }
      button.copy { height: 24px; padding: 0 9px; font-size: 11px; line-height: 24px; border-radius: 6px; }
      button.x { width: 24px; height: 24px; padding: 0; text-align: center; font-size: 17px; line-height: 23px;
        font-weight: 400; background: none; color: rgba(255, 255, 255, .55); }
      button.x:hover { background: rgba(255, 255, 255, .1); color: #fff; }
      .live { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
      @keyframes glow { 50% { box-shadow: 0 0 0 3px rgb(var(--accent)), 0 0 30px 9px rgba(var(--accent), .5),
        0 0 0 200vmax rgba(10, 10, 15, .28); } }
      @keyframes tap { 0% { transform: scale(.3); opacity: .95; } 50% { transform: scale(1.35); opacity: 0; } 100% { opacity: 0; } }
      @keyframes press { 0%, 22%, 100% { transform: none; } 8% { transform: scale(.86); } }
      @keyframes blink { 50% { opacity: 0; } }
      @keyframes shake { 20%, 60% { transform: translateX(-6px); } 40%, 80% { transform: translateX(6px); } }
      @keyframes nudge-up { 50% { transform: translateY(-3px); } }
      @keyframes nudge-down { 50% { transform: translateY(3px); } }
      @media (prefers-reduced-motion: reduce) {
        .spot, .cur.tapping .tap, .cur.tapping svg, .caret, .edge.up, .edge.down, .bubble.shake { animation: none; }
      }
    `);
    root.adoptedStyleSheets = [sheet];
    // Built node by node: pages that require Trusted Types (Google's consent page) block innerHTML.
    const h = (tag, attrs, ...kids) => {
      const n = ["svg", "path", "circle"].includes(tag)
        ? document.createElementNS("http://www.w3.org/2000/svg", tag) : document.createElement(tag);
      for (const [k, v] of Object.entries(attrs || {})) n.setAttribute(k, v);
      n.append(...kids);
      return n;
    };
    const button = (send, cls, text, label) =>
      h("button", {type: "button", class: cls, "data-send": send, ...(label && {"aria-label": label, title: label})}, text);
    root.append(
      h("div", {class: "spot", hidden: ""}), h("div", {class: "caret", hidden: ""}),
      h("div", {class: "cur", hidden: ""}, h("span", {class: "tap"}),
        h("svg", {viewBox: "0 0 24 28", "aria-hidden": "true"}, h("path", {d: "M4 2.5v19.2l4.9-4.6 3.2 7.6 3.6-1.5-3.2-7.5h6.9z",
          fill: "rgb(232, 96, 60)", stroke: "#fff", "stroke-width": "1.8", "stroke-linejoin": "round"}))),
      h("div", {class: "edge", hidden: ""}),
      h("div", {class: "bubble", role: "region", "aria-label": "zenpilot guide", hidden: ""}, h("div", {class: "notch"}),
        h("div", {class: "head"}, h("span", {class: "count"}), button("stop", "x", "\u00d7", "End the guide")),
        h("div", {class: "say"}), h("div", {class: "why"}),
        h("div", {class: "typed"}, h("code"), h("button", {type: "button", class: "copy"}, "Copy")),
        h("div", {class: "keys"}),
        h("div", {class: "going", hidden: ""}, h("span", {class: "bar"}, h("i")), h("span", null, "Keep going\u2026")),
        h("div", {class: "nudge", role: "status", hidden: ""}),
        h("div", {class: "tip"}),
        h("div", {class: "row"}, button("hint", "soft", "Hint"), button("do", "soft", "Do it for me"), h("span", {class: "grow"}),
          button("skip", "ghost", "Skip"), button("ok", "primary", "Got it")),
        h("div", {class: "busy", hidden: ""}, "Doing it for you\u2026"),
        h("div", {class: "nice"}, h("svg", {viewBox: "0 0 20 20", "aria-hidden": "true"},
          h("circle", {cx: "10", cy: "10", r: "10", fill: "rgb(34, 197, 94)"}),
          h("path", {d: "M5.6 10.4l2.9 2.9 5.9-6.2", fill: "none", stroke: "#fff", "stroke-width": "2.2",
            "stroke-linecap": "round", "stroke-linejoin": "round"})), "Nice!"),
        h("span", {class: "live", "aria-live": "polite"})));
    const $ = (sel) => root.querySelector(sel);
    g = globalThis.zenpilotGuide = {
      host, root, spot: $(".spot"), cur: $(".cur"), caret: $(".caret"), edge: $(".edge"), bubble: $(".bubble"),
      notch: $(".notch"), count: $(".count"), say: $(".say"), why: $(".why"), typed: $(".typed"), code: $("code"),
      copy: $(".copy"), keys: $(".keys"), going: $(".going"), bar: $(".bar i"), nudge: $(".nudge"), tip: $(".tip"),
      row: $(".row"), busy: $(".busy"), live: $(".live"), s: null, el: null, step: null, last: null, done: new Set(),
    };
    g.btn = (name) => root.querySelector(`[data-send=${name}]`);
    // Where a bubble button is, for test harnesses: [x, y] or null.
    g.at = (name) => {
      const b = name === "copy" ? g.copy : name === "edge" ? g.edge : g.btn(name);
      if (!b || !b.getClientRects().length) return null;
      const r = b.getBoundingClientRect();
      return [Math.round(r.left + r.width / 2), Math.round(r.top + r.height / 2)];
    };
    // A mouse press doesn't take focus from the page field the user is typing in; the text to type stays selectable.
    root.addEventListener("mousedown", (e) => { if (e.target !== g.code) e.preventDefault(); });
    root.addEventListener("click", (e) => {
      if (!e.isTrusted || !g.s) return;
      const s = g.s;
      if (e.target.closest?.(".edge")) return s.el?.scrollIntoView({block: "center", behavior: still ? "auto" : "smooth"});
      const b = e.target.closest?.("button");
      if (!b) return;
      if (b === g.copy) return g.fn.copy(s);
      const name = b.dataset.send;
      if (name === "ok") return g.fn.finish(s, "ok");
      if (name === "hint") return g.fn.reveal(s);
      if (s.done) return;
      s.done = true;
      g.drop(s);
      g.say_(s, name);
      if (name === "do") { g.row.hidden = true; g.busy.hidden = false; s.key = ""; g.fn.place(s); }
      else g.fn.leave(s, name === "stop");
    });
    g.say_ = (s, event, extra) => g.send(["guide", {id: s.step.id, event, ...extra}]);
    g.drop = (s) => {
      if (!s) return;
      for (const [type, fn] of s.on) window.removeEventListener(type, fn, true);
      s.on = [];
      for (const t of s.timers) clearTimeout(t);
      s.timers = [];
    };
    const tick = () => {
      g.raf = requestAnimationFrame(tick);
      if (g.s) g.fn.frame(g.s);
    };
    g.raf = requestAnimationFrame(tick);
  }
  g.send = send;
  if (!g.host.isConnected) document.documentElement.append(g.host);
  g.host.hidden = false;

  // The same step again (say after a "hide"): just show it.
  if (g.s && g.s.step.id === step.id && g.s.el === el && !g.s.left) return true;

  const old = g.s;
  g.drop(old);
  const s = (g.s = {step, el, real, sure, on: [], timers: [], clips: el ? clipsOf(el) : [], done: g.done.has(step.id), key: ""});
  g.el = el;
  g.step = step;
  const act = step.action;
  // The field to type in, when el is a wrapper around it.
  s.field = real && act === "type" && !real.matches("input, textarea, select, [contenteditable]")
    ? real.querySelector("input, textarea, [contenteditable]:not([contenteditable=false])") || real : real;
  const view = () => ({x: innerWidth, y: innerHeight});
  if (!g.last) g.last = [view().x - 90, view().y - 70];
  // Practice ("now you try"): only a docked card until the user asks for a hint or misses twice.
  s.practice = !!step.practice;
  s.hinted = false;
  s.wrongs = 0;
  s.glide = el && !s.practice ? {from: g.last.slice(), t0: performance.now()} : null;
  for (const n of [g.spot, g.bubble, g.cur]) n.classList.remove("out", "ok");
  g.spot.classList.remove("ok");
  g.cur.classList.remove("tapping");
  g.bubble.classList.remove("ok", "shake");
  g.cur.hidden = !el || s.practice;
  g.spot.hidden = g.caret.hidden = g.edge.hidden = true;
  g.bubble.hidden = false;

  // Fill the bubble.
  const rich = (node, text) => {
    node.replaceChildren();
    (text || "").split(/("[^"\n]+"|“[^”\n]+”|`[^`\n]+`)/).forEach((part, i) => {
      if (i % 2) node.append(Object.assign(document.createElement("b"), {textContent: part.slice(1, -1)}));
      else if (part) node.append(part);
    });
  };
  g.count.textContent = step.total ? `Step ${step.n} of ${step.total}` : `Step ${step.n}`;
  rich(g.say, step.say);
  g.why.textContent = step.why || "";
  g.why.hidden = !step.why;
  g.typed.hidden = !(act === "type" && step.text);
  g.code.textContent = act === "type" ? step.text || "" : "";
  g.copy.textContent = "Copy";
  const mac = /Mac|iPhone|iPad/.test(navigator.platform);
  const names = mac
    ? {ctrl: "⌘", control: "⌘", meta: "⌘", cmd: "⌘", command: "⌘", alt: "⌥", option: "⌥", shift: "⇧"}
    : {ctrl: "Ctrl", control: "Ctrl", meta: "Ctrl", cmd: "Ctrl", command: "Ctrl", alt: "Alt", option: "Alt", shift: "Shift"};
  const keyName = (k) => names[k.toLowerCase()] || ({escape: "Esc", esc: "Esc", arrowup: "↑", arrowdown: "↓",
    arrowleft: "←", arrowright: "→", " ": "Space", space: "Space"}[k.toLowerCase()]) || (k.length === 1 ? k.toUpperCase() : k);
  g.keys.replaceChildren();
  g.keys.hidden = !(act === "press" && step.text);
  if (act === "press" && step.text) {
    step.text.split(/\+(?!$)/).forEach((k, i) => {
      if (i && !mac) g.keys.append("+");
      g.keys.append(Object.assign(document.createElement("kbd"), {textContent: keyName(k.trim())}));
    });
  }
  g.going.hidden = true;
  g.bar.style.width = "0";
  g.nudge.hidden = true;
  g.tip.replaceChildren();
  if (step.tip) { g.tip.append(Object.assign(document.createElement("b"), {textContent: "Tip: "})); g.tip.append(step.tip); }
  g.tip.hidden = !step.tip;
  g.btn("do").hidden = !step.can_do;
  g.btn("ok").hidden = act !== "look";
  g.row.hidden = false;
  g.busy.hidden = true;
  mode(s);
  g.live.textContent = `${g.count.textContent}. ${g.say.textContent}`;

  // Practice without a hint shows only the step and the instruction; a hint brings back the rest.
  function mode(s) {
    const quiet = s.practice && !s.hinted, step = s.step, act = step.action;
    const count = step.total ? `Step ${step.n} of ${step.total}` : `Step ${step.n}`;
    g.count.textContent = quiet ? `${count} \u2014 your turn` : count;
    g.why.hidden = quiet || !step.why;
    g.typed.hidden = quiet || !(act === "type" && step.text);
    g.keys.hidden = quiet || !(act === "press" && step.text);
    g.tip.hidden = quiet || !step.tip;
    g.btn("do").hidden = quiet || !step.can_do;
    g.btn("hint").hidden = !quiet;
    g.bubble.classList.toggle("dock", quiet);
    s.key = "";
  }
  function reveal(s) {
    if (s !== g.s || !s.practice || s.hinted || s.done) return;
    s.hinted = true;
    mode(s);
    g.say_(s, "hint");
    if (s.el) {
      g.cur.hidden = false;
      s.glide = {from: g.last.slice(), t0: performance.now()};
      s.arrived = false;
      s.seen = undefined;
    }
    g.live.textContent = `${g.count.textContent}. ${g.say.textContent}`;
  }

  // Draw one frame: follow the element, glide the cursor, place the bubble.
  function frame(s) {
    if (s.left) return;
    const act = s.step.action;
    const vw = innerWidth, vh = innerHeight;
    let point = null, m = null;
    if (s.el) {
      m = measure(s.el, s.clips);
      if (!m) {
        if (s.done || s.hit) return;  // the click closed it, say a menu item: the success shows where it was
        if (!s.el.isConnected && !s.gone && !s.done) { s.gone = true; g.say_(s, "gone"); }
        g.spot.hidden = g.caret.hidden = g.edge.hidden = true;
        place(s, s.practice && !s.hinted ? "dock" : null);
        return;
      }
      if (m.seen) point = [m.x, m.y];
    }
    if (s.practice && !s.hinted) {
      g.spot.hidden = g.caret.hidden = g.edge.hidden = g.cur.hidden = true;
      place(s, "dock");
      return;
    }
    // Off screen: a chip at the edge pointing toward it, and the cursor parked beside the chip.
    let anchor = null;
    if (m && !m.seen) {
      const words = {up: "↑ Scroll up to continue", down: "↓ Scroll down to continue",
        left: "← Scroll left to continue", right: "→ Scroll right to continue"}[m.dir];
      if (g.edge.textContent !== words) g.edge.textContent = words;
      g.edge.className = "edge " + m.dir;
      g.edge.hidden = false;
      const c = {l: Math.max(m.c.l, 0), t: Math.max(m.c.t, 0), r: Math.min(m.c.r, vw), b: Math.min(m.c.b, vh)};
      const w = g.edge.offsetWidth, h = g.edge.offsetHeight;
      const cx = Math.min(Math.max((m.r.left + m.r.right) / 2, c.l + w / 2 + 8), c.r - w / 2 - 8);
      const cy = m.dir === "up" ? c.t + 12 + h / 2 : m.dir === "down" ? c.b - 12 - h / 2 : (c.t + c.b) / 2;
      const ex = m.dir === "left" ? c.l + 12 + w / 2 : m.dir === "right" ? c.r - 12 - w / 2 : cx;
      Object.assign(g.edge.style, {left: `${ex - w / 2}px`, top: `${cy - h / 2}px`});
      anchor = {l: ex - w / 2, t: cy - h / 2, r: ex + w / 2, b: cy + h / 2};
      point = [anchor.r + 6, m.dir === "down" ? anchor.t + 4 : anchor.b - 6];
      g.spot.hidden = g.caret.hidden = true;
    } else g.edge.hidden = true;

    // The cursor: glide from where it was, then rest on the point; again when it comes on or off screen.
    if (m && s.seen !== undefined && s.seen !== m.seen) { s.glide = {from: g.last.slice(), t0: performance.now()}; s.arrived = false; }
    if (m) s.seen = m.seen;
    let pos = point;
    if (point && s.glide) {
      const [fx, fy] = s.glide.from;
      const dist = Math.hypot(point[0] - fx, point[1] - fy);
      const dur = still || dist < 4 ? 0 : 700 + Math.min(200, dist / 5);
      const t = dur ? Math.min(1, (performance.now() - s.glide.t0) / dur) : 1;
      const e = t < .5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
      pos = [fx + (point[0] - fx) * e, fy + (point[1] - fy) * e];
      if (t >= 1) { s.glide = null; s.arrived = true; }
    } else if (point && !s.arrived) s.arrived = true;
    if (pos) {
      g.last = pos;
      g.cur.style.transform = `translate(${pos[0]}px, ${pos[1]}px)`;
    }
    const resting = s.arrived && m && m.seen && !s.done;
    g.cur.classList.toggle("tapping", !!resting && !s.opened && ["click", "select"].includes(act));

    // The spotlight, 6px outside the visible part.
    if (m && m.seen) {
      const v = m.v;
      Object.assign(g.spot.style, {transform: `translate(${v.l - 6}px, ${v.t - 6}px)`,
        width: `${v.r - v.l + 12}px`, height: `${v.b - v.t + 12}px`});
      g.spot.hidden = false;
      anchor = {l: v.l - 6, t: v.t - 6, r: v.r + 6, b: v.b + 6};
      // A caret where the text goes, until the user is in the field.
      const f = s.field;
      const showCaret = act === "type" && s.arrived && !s.done && !s.typing && f && document.activeElement !== f
        && !(f.value || (f.isContentEditable && f.textContent.trim()));
      g.caret.hidden = !showCaret;
      if (showCaret) {
        const fr = f.getBoundingClientRect(), st = getComputedStyle(f);
        const h = Math.min(Math.max(parseFloat(st.fontSize) * 1.25, 12), fr.height - 6);
        const x = fr.left + parseFloat(st.borderLeftWidth) + parseFloat(st.paddingLeft) + 1;
        Object.assign(g.caret.style, {transform: `translate(${x}px, ${fr.top + (fr.height - h) / 2}px)`, height: `${h}px`});
      }
    }
    place(s, anchor, pos);
  }

  // Put the bubble next to the anchor: below if there's room, else above, else beside; or top centre.
  function place(s, anchor = s.anchor, pos = g.last) {
    s.anchor = anchor;
    const b = g.bubble, vw = innerWidth, vh = innerHeight, w = b.offsetWidth, h = b.offsetHeight, gap = 14;
    const box = anchor === "dock" ? "dock" : anchor && [anchor.l, anchor.t, anchor.r, anchor.b].map(Math.round);
    const key = [box, w, h, vw, vh].join();
    if (key === s.key) return;
    s.key = key;
    const clamp = (x, lo, hi) => Math.max(lo, Math.min(x, hi));
    let x, y, side = "";
    if (!anchor || anchor === "dock") { x = (vw - w) / 2; y = anchor ? vh - h - 24 : Math.min(72, vh / 6); }
    else {
      const cx = (anchor.l + anchor.r) / 2, cy = (anchor.t + anchor.b) / 2;
      // Below, clear of the cursor that rests on the element.
      const below = Math.max(anchor.b + gap, s.el && pos && s.glide == null ? pos[1] + 30 : 0);
      // Named by where the notch goes: "top" is a bubble below the element.
      const fits = {
        top: below + h <= vh - 8 && [clamp(cx - w / 2, 8, vw - w - 8), below],
        bottom: anchor.t - gap - h >= 8 && [clamp(cx - w / 2, 8, vw - w - 8), anchor.t - gap - h],
        left: anchor.r + gap + w <= vw - 8 && [anchor.r + gap, clamp(cy - h / 2, 8, vh - h - 8)],
        right: anchor.l - gap - w >= 8 && [anchor.l - gap - w, clamp(cy - h / 2, 8, vh - h - 8)],
      };
      // An open dropdown's menu drops below it: keep out of its way.
      side = (s.opened ? ["bottom", "right", "left", "top"] : ["top", "bottom", "left", "right"]).find((k) => fits[k]) || "";
      if (side) [x, y] = fits[side];
      else { x = clamp(cx - w / 2, 8, vw - w - 8); y = vh - h - 16; }
      if (side) {
        const n = g.notch.style;
        n.left = n.top = n.right = n.bottom = "";
        if (side === "top" || side === "bottom") {
          n.left = `${clamp(cx - x - 6, 14, w - 26)}px`;
          n[side] = "-5px";
          // Far below the element (the cursor was in the way): no notch reaching into nothing.
          if (side === "top" && y - anchor.b > gap + 4) side = "";
        } else { n.top = `${clamp(cy - y - 6, 14, h - 26)}px`; n[side] = "-5px"; }
      }
    }
    g.notch.hidden = !side;
    Object.assign(b.style, {left: `${Math.round(x)}px`, top: `${Math.round(y)}px`});
  }

  function copy(s) {
    const text = s.step.text || "";
    const selectIt = () => {
      const r = document.createRange();
      r.selectNodeContents(g.code);
      getSelection().removeAllRanges();
      getSelection().addRange(r);
      g.copy.textContent = mac ? "Press ⌘C" : "Press Ctrl+C";
    };
    try {
      navigator.clipboard.writeText(text).then(() => { g.copy.textContent = "Copied"; }, selectIt);
    } catch { selectIt(); }
  }

  // Success, then fade the spotlight and bubble; the cursor stays for the next step to glide from.
  function finish(s, how, extra) {
    if (s !== g.s || s.done) return;
    s.done = true;
    g.done.add(s.step.id);
    g.drop(s);
    g.say_(s, "done", {how, ...extra, ...(s.practice ? {hinted: s.hinted} : {})});
    g.spot.classList.add("ok");
    g.bubble.classList.add("ok");
    g.cur.classList.remove("tapping");
    g.caret.hidden = true;
    g.live.textContent = "Nice!";
    s.key = "";
    place(s);
    s.timers.push(setTimeout(() => leave(s), 600));
  }
  function leave(s, all) {
    if (s !== g.s) return;
    g.spot.classList.add("out");
    g.bubble.classList.add("out");
    g.edge.hidden = g.caret.hidden = true;
    if (all) g.cur.classList.add("out");
    s.timers.push(setTimeout(() => {
      if (s !== g.s) return;
      s.left = true;
      g.spot.hidden = g.bubble.hidden = true;
      if (all) g.cur.hidden = true;
    }, 260));
  }

  // What the user did instead, for the nudge and for zenpilot.
  // A click on no control finds a dialog or form around it (one with controls inside): name what was under the
  // pointer, or nothing.
  const BOX = /^(dialog|alertdialog|main|region|document|application|form|group|list|grid|table|tabpanel|navigation|banner|complementary|contentinfo|menu|menubar|toolbar|tree|presentation|none)$/;
  const describe = (t) => {
    let n = t.closest?.("button, a, input, select, textarea, label, summary, [role], [aria-label], [title]") || t;
    const r = n.getBoundingClientRect?.();
    const box = (BOX.test(n.getAttribute?.("role") || "") || /^(DIALOG|FORM|MAIN|NAV|SECTION|BODY|HTML)$/.test(n.tagName) ||
      (r && r.width * r.height > (innerWidth * innerHeight) / 5) ||
      !!n.querySelector?.("button, a[href], input, select, textarea, [role=button], [role=checkbox], [role=link], [role=tab]"));
    if (box) {
      const own = (t.innerText || "").replace(/\s+/g, " ").trim();
      return {tag: (t.tagName || "").toLowerCase(), text: own.length <= 40 ? own : ""};
    }
    const tag = (n.tagName || "").toLowerCase();
    const field = /^(input|textarea|select)$/.test(tag) && !/^(button|submit|reset|checkbox|radio)$/.test(n.type);
    let text = n.getAttribute?.("aria-label") || (field ? n.labels?.[0]?.innerText || n.placeholder || n.name
      : n.innerText || (/^(button|submit|reset)$/.test(n.type) ? n.value : "") || n.title) || "";
    text = text.replace(/\s+/g, " ").trim().slice(0, 40);
    return {tag, text};
  };
  const kind = () => {
    const role = real?.getAttribute("role"), tag = real?.tagName.toLowerCase(), type = real?.type;
    if (["tab", "link", "checkbox", "switch", "radio", "option"].includes(role)) return role === "option" ? "item" : role;
    if (role === "menuitem" || role === "menuitemcheckbox") return "menu item";
    if (tag === "a") return "link";
    if (tag === "select" || role === "combobox") return "dropdown";
    if (tag === "input" && ["checkbox", "radio"].includes(type)) return type;
    if (tag === "input" || tag === "textarea") return "field";
    return tag === "button" || role === "button" ? "button" : "item";
  };
  const ours = (e) => e.composedPath().includes(g.host);
  // A page that re-renders a control (Tableau after a filter) puts a copy where the user clicks: same tag, role and name.
  const name = (n) => (n.getAttribute("aria-label") || n.textContent || "").replace(/\s+/g, " ").trim();
  const twin = (t) => {
    const c = t.closest?.("button, a, input, select, [role]");
    return !!c && c !== real && c.tagName === real.tagName && c.getAttribute("role") === real.getAttribute("role") &&
      name(c) !== "" && name(c) === name(real);
  };
  const inside = (t) => !!t && (sure && (t === el || el.contains(t)) || t === real || real.contains(t) || t.control === real ||
    t.closest?.("label")?.control === real || twin(t));
  // A click elsewhere that ticks, opens or selects the control counts: a site's look-alike box drives the real one.
  const stateOf = (n) => [n.checked, n.open, n.value, ...["checked", "pressed", "selected", "expanded"].map((a) =>
    n.getAttribute(`aria-${a}`))].join("|");
  const on = (type, fn) => {
    const h = (e) => { if (e.isTrusted && g.s === s && !s.done && !ours(e)) fn(e); };
    window.addEventListener(type, h, true);
    s.on.push([type, h]);
  };
  const later = (fn, ms = 0) => s.timers.push(setTimeout(() => { if (g.s === s && !s.done) fn(); }, ms));
  const norm = (v) => (v || "").replace(/\s+/g, " ").trim().toLowerCase();
  const wrong = (e) => {
    const {tag, text} = describe(e.target);
    g.say_(s, "wrong", {what: text ? `${tag} "${text}"` : tag});
    const verb = act === "type" ? "Type in" : act === "select" ? "Use" : "Click";
    // In practice the second miss shows the hint.
    if (s.practice && !s.hinted && ++s.wrongs >= 2) reveal(s);
    const then = s.practice && !s.hinted ? "Try again, or ask for a hint." : `${verb} the highlighted ${kind()}.`;
    g.nudge.textContent = `Not quite${text ? ` — that was “${text}”` : ""}. ${then}`;
    g.nudge.hidden = false;
    s.key = "";
    g.bubble.classList.remove("shake");
    if (!still) { void g.bubble.offsetWidth; g.bubble.classList.add("shake"); }
    g.live.textContent = g.nudge.textContent;
  };
  const native = real && real.tagName === "SELECT";
  if (s.done || !el && act !== "press") {
    // Nothing to watch: a step without a target only has its buttons.
  } else if (act === "select" && !native) {
    // A custom dropdown: opening it is fine; clicking the item with the step's text completes the step.
    const items = "[role=option], [role=menuitem], [role=menuitemradio], [role=menuitemcheckbox], [role=listitem], li";
    const label = (n) => (n.innerText || n.textContent || "").replace(/\s+/g, " ").trim();
    // Not el itself or its own label, say a "2023" it already shows, until it's open.
    const ok = (n) => n && n !== el && !n.contains(el) && (s.opened || !el.contains(n));
    on("click", (e) => {
      const t = e.target, item = t.closest?.(items);
      const hit = step.text ? [item, t].find((n) => ok(n) && norm(label(n)) === norm(step.text)) : null;
      const picked = hit || (s.opened && ok(item) ? item : null);
      if (picked) {
        const value = label(picked);
        s.hit = true;
        return later(() => finish(s, "selected", step.text ? {value, matches: !!hit} : {value}));
      }
      if (inside(t)) {
        if (s.opened) return;
        s.opened = true;
        rich(g.say, step.text ? `Now choose \u201c${step.text}\u201d` : "Now choose an option");
        g.nudge.hidden = true;
        s.key = "";
        g.live.textContent = g.say.textContent;
        return;
      }
      if (!t.closest?.("[role=listbox], [role=menu]")) wrong(e);
    });
  } else if (act === "click") {
    // On the click, not the press, and a tick later, so the page has handled it first.
    let pre = null;
    on("pointerdown", () => { pre = stateOf(real); });
    on("click", (e) => {
      if (inside(e.target)) return (s.hit = true), later(() => finish(s, "clicked"));
      const was = pre ?? stateOf(real);
      pre = null;
      later(() => (real.isConnected && stateOf(real) !== was ? finish(s, "clicked") : wrong(e)), 60);
    });
  } else if (act === "select") {
    on("change", (e) => {
      if (e.target !== real) return;
      const value = real.selectedOptions[0]?.text.trim() ?? "";
      later(() => finish(s, "selected", step.text ? {value, matches: norm(value) === norm(step.text)} : {value}));
    });
    on("click", (e) => { if (!inside(e.target) && e.target.tagName !== "OPTION") wrong(e); });
  } else if (act === "type") {
    const mine = (t) => t && (t === real || real.contains(t) || (t.isContentEditable && t.contains(real)));
    const valueOf = (t) => (t.isContentEditable ? t.innerText : t.value) || "";
    const want = norm(step.text);
    on("input", (e) => {
      if (!mine(e.target)) return;
      s.typing = true;
      const v = norm(valueOf(e.target));
      if (want && v === want) return finish(s, "typed", {matches: true});
      const partial = want && v && want.startsWith(v);
      g.going.hidden = !partial;
      if (partial) g.bar.style.width = `${Math.round((100 * v.length) / want.length)}%`;
      s.key = "";
    });
    const settle = (e) => {
      const v = norm(valueOf(e.target));
      if (v) finish(s, "typed", {matches: want ? v === want : null});
    };
    on("keydown", (e) => { if (e.key === "Enter" && mine(e.target)) settle(e); });
    on("change", (e) => { if (mine(e.target)) settle(e); });
    on("click", (e) => { if (!inside(e.target)) wrong(e); });
  } else if (act === "hover") {
    let timer = 0;
    on("mouseover", (e) => {
      if (!inside(e.target) || timer) return;
      timer = setTimeout(() => { if (g.s === s && !s.done) finish(s, "hovered"); }, 400);
      s.timers.push(timer);
    });
    on("mouseout", (e) => {
      if (inside(e.relatedTarget)) return;
      clearTimeout(timer);
      timer = 0;
    });
  } else if (act === "press" && step.text) {
    const parts = step.text.toLowerCase().split(/\+(?!$)/).map((p) => p.trim());
    let key = parts.pop();
    key = {esc: "escape", space: " ", return: "enter", del: "delete", up: "arrowup", down: "arrowdown",
      left: "arrowleft", right: "arrowright", plus: "+"}[key] || key;
    const has = (...ks) => parts.some((p) => ks.includes(p));
    const cmdKey = has("ctrl", "control", "meta", "cmd", "command");
    on("keydown", (e) => {
      const k = e.key.toLowerCase();
      // With Alt (Option on macOS) the key's character changes, so compare the physical key too.
      const code = e.code.toLowerCase().replace(/^key|^digit/, "");
      if (k !== key && !(key.length === 1 && code === key)) return;
      if (cmdKey !== (e.ctrlKey || e.metaKey) || has("alt", "option") !== e.altKey) return;
      if (has("shift") && !e.shiftKey) return;
      if (!has("shift") && e.shiftKey && key.length > 1) return;
      finish(s, "pressed");
    });
  }
  g.fn = {frame, place, copy, finish, leave, reveal};
  frame(s);
  return true;
}
