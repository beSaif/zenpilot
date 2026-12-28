// Dev only: a stand-in for the helper and chat engine that speaks docs/design/protocol.md, so the
// sidebar can be exercised with no host. scripts/build_extension.py leaves this file out of the AMO
// build, and even in a dev build it is off until Settings > Developer > Engine picks it.
//
// It acts like a native port (postMessage, onMessage, onDisconnect) and scripts one realistic task:
// a site approval, streamed text, steps, a question, a send approval, cost, then turn.end.
// Type "busy" in a task to get the "Claude Code is using Zen" flow, "stuck" for the restart of a stuck Zen. A chat.send with mode "guide"
// (Show me) plays a 4-step lesson instead; guide.replay and guide.export work on its chat.
//
// Playback for demo videos: set storage key "play" (a URL of a JSON file, or the object itself) and
// the next chat.send replays {"events": [{"t": seconds, "msg": {...}}]} instead of a script.
// selection.get answers with storage keys "selection" ({text, title, url}) and "page" ({id, title, url}).
class FakeEngine {
  constructor() {
    const listeners = () => {
      const fns = [];
      return { addListener: (fn) => fns.push(fn), fns };
    };
    this.onMessage = listeners();
    this.onDisconnect = listeners();
    this.closed = false;
    this.speed = 1;
    this.settings = {
      provider: null, model: "claude-sonnet-5-5", base_url: null, spend_cap_usd: 1.0, step_cap: 60,
      save_chats: true, restart_without_asking: false, ask_before: "sending", profile: "zp-test-ext",
    };
    this.hasKey = false;
    this.remote = false;
    this.control = { paused: false, stopped: false, holder: null, running: null };
    this.waiting = new Map(); // question/approval id -> resolve
    this.task = null;
    this.n = 0;
    this.chats = FakeEngine.seedChats();
  }

  // ---------- port surface ----------
  postMessage(msg) {
    if (this.closed) throw new Error("Attempt to postMessage on disconnected port");
    setTimeout(() => this.handle(msg), 20);
  }

  disconnect() {
    this.closed = true;
    if (this.task) this.task.cancelled = true;
  }

  emit(msg) {
    if (this.closed) return;
    for (const f of Wire.frame(msg, `fake-${++this.n}`)) setTimeout(() => this.onMessage.fns.forEach((fn) => fn(f)), 0);
  }

  sleep(ms) { return new Promise((r) => setTimeout(r, ms * this.speed)); }

  state() { this.emit({ type: "state", ...this.control }); }

  // ---------- requests ----------
  handle(msg) {
    const re = msg.id;
    const ok = () => this.emit({ type: "ok", re });
    switch (msg.type) {
      case "hello": {
        const [lo, hi] = msg.versions || [];
        if (!(lo <= 1 && 1 <= hi)) return this.emit({ type: "error", re, code: "version", message: "The helper speaks protocol 1." });
        this.emit({
          type: "hello", re, version: 1, engine: "0.11.0", host: "0.11.0", profile: this.settings.profile, port: 9223,
          remote: this.remote, provider: this.settings.provider, model: this.settings.model, has_key: this.hasKey,
        });
        return this.state();
      }
      case "settings.get":
        return this.emit({ type: "settings", re, values: { ...this.settings } });
      case "settings.set":
        Object.assign(this.settings, msg.values || {});
        return this.emit({ type: "settings", re, values: { ...this.settings } });
      case "key.set":
        this.hasKey = !!msg.key;
        if (msg.key) this.settings.provider = msg.provider;
        return ok();
      case "zen.restart":
        return setTimeout(() => { this.remote = true; this.freed = this.stuck; ok(); }, 1200 * this.speed);
      case "feedback":
        return setTimeout(() => this.emit({ type: "ok", re, path: `~/.local/state/zenpilot/reports/flagged_${msg.chat}.md` }), 300 * this.speed);
      case "helper.update":
        return setTimeout(ok, 800 * this.speed);
      case "chats.list":
        return this.emit({ type: "chats", re, items: this.chats.map(({ chat, title, updated, cost }) => ({ chat, title, updated, cost })) });
      case "chats.get": {
        const c = this.chats.find((x) => x.chat === msg.chat);
        if (!c) return this.emit({ type: "error", re, code: "internal", message: "No such chat." });
        return this.emit({ type: "chat", re, chat: c.chat, messages: c.messages });
      }
      case "chats.delete":
        this.chats = msg.chat === "*" ? [] : this.chats.filter((x) => x.chat !== msg.chat);
        return ok();
      case "chat.stop":
        this.control.stopped = true;
        if (this.task) this.task.cancelled = "stopped";
        for (const resolve of this.waiting.values()) resolve(null);
        this.state();
        return ok();
      case "chat.pause":
        this.control.paused = true;
        this.state();
        return ok();
      case "chat.resume":
        this.control.paused = false;
        this.state();
        return ok();
      case "takeover":
        this.control.holder = { kind: "chat", pid: 4321 };
        this.state();
        return ok();
      case "answer":
      case "approve": {
        const key = msg.type === "answer" ? msg.question : msg.approval;
        const resolve = this.waiting.get(key);
        if (!resolve) return this.emit({ type: "error", re, code: "internal", message: "Nothing is waiting for that." });
        this.waiting.delete(key);
        resolve(msg.type === "answer" ? msg.value : msg.allow);
        return ok();
      }
      case "selection.get":
        return browser.storage.local.get(["selection", "page"]).then(({ selection, page }) =>
          this.emit({ type: "selection", re, selection: selection || null, page: page || null }));
      case "chat.send":
        return this.play(msg).catch((e) => console.warn("fake engine playback:", e)).then((played) => played || this.send(msg));
      case "guide.replay": {
        const c = this.chats.find((x) => x.chat === msg.chat);
        const lesson = c && [...c.messages].reverse().find((m) => m.lesson)?.lesson;
        if (!lesson) return this.emit({ type: "error", re, code: "internal", message: "This chat has no lesson to replay." });
        return this.send({ ...msg, text: msg.practice ? "Practice this lesson" : "Show me this again", lesson });
      }
      case "guide.export": {
        const c = this.chats.find((x) => x.chat === msg.chat);
        if (!c) return this.emit({ type: "error", re, code: "internal", message: "Open the chat again to save its how-to." });
        return setTimeout(() => this.emit({ type: "ok", re, path: `/Users/sam/Downloads/zenpilot how-tos/${c.title}/how-to.md` }), 400 * this.speed);
      }
      default:
        return this.emit({ type: "error", re, code: "internal", message: `Unknown request ${msg.type}` });
    }
  }

  // Replays a recorded event log (see the top of this file); false when none is set.
  async play(msg) {
    let log = (await browser.storage.local.get("play")).play;
    if (!log) return false;
    await browser.storage.local.remove("play");
    if (typeof log === "string") log = await (await fetch(log)).json();
    const chat = log.events.find((e) => e.msg.chat)?.msg.chat;
    this.control = { ...this.control, stopped: false, paused: false, running: chat };
    this.state();
    const t0 = Date.now();
    for (const { t, msg: m } of log.events) {
      await new Promise((r) => setTimeout(r, Math.max(0, t * 1000 - (Date.now() - t0))));
      if (this.closed || this.control.stopped) break;
      this.emit(m.type === "chat.started" ? { ...m, re: msg.id } : m);
    }
    this.control.running = null;
    this.state();
    return true;
  }

  send(msg) {
    const re = msg.id;
    if (!this.hasKey && !msg.lesson) return this.emit({ type: "error", re, code: "no_key", message: "Add an API key first." });
    if (this.task) return this.emit({ type: "error", re, code: "busy", message: "A task is already running." });
    if (/\bbusy\b/i.test(msg.text) && (!this.control.holder || this.control.holder.kind !== "chat")) {
      this.control.holder = { kind: "Claude Code", pid: 4242 };
      this.state();
      return this.emit({ type: "error", re, code: "held", message: "Claude Code is using Zen right now." });
    }
    if (/\bstuck\b/i.test(msg.text) && !this.freed) return (this.stuck = true) && this.emit({ type: "error", re, code: "stuck", message: "Zen needs a restart before zenpilot can use it." });
    const chat = msg.chat || `c${Date.now().toString(36)}`;
    const title = msg.text.length > 48 ? msg.text.slice(0, 47) + "…" : msg.text;
    this.emit({ type: "chat.started", re, chat, title });
    this.control = { ...this.control, stopped: false, paused: false, running: chat };
    this.state();
    const task = (this.task = { chat, title, cancelled: false, usd: 0, tin: 0, tout: 0, steps: 0, text: "", log: [] });
    const guide = msg.lesson || msg.mode === "guide" ? { lesson: msg.lesson, practice: !!msg.practice } : null;
    this.run(task, msg.text, guide).catch((e) => console.warn("fake engine:", e));
  }

  // ---------- the scripted task ----------
  async run(t, text, guide) {
    const chat = t.chat;
    const halt = async () => { // honours Pause; true when the task should end
      while (this.control.paused && !t.cancelled) await this.sleep(150);
      return !!t.cancelled;
    };
    const say = async (s) => {
      for (const word of s.split(/(?<= )/)) {
        if (await halt()) return;
        t.text += word;
        this.emit({ type: "text.delta", chat, text: word });
        await this.sleep(35);
      }
    };
    const cost = (usd, tin, tout) => {
      t.usd += usd; t.tin += tin; t.tout += tout;
      this.emit({ type: "cost", chat, usd: +t.usd.toFixed(4), tokens_in: t.tin, tokens_out: t.tout, cap_usd: this.settings.spend_cap_usd });
    };
    const step = async (tool, label, detail) => {
      if (await halt()) return false;
      const id = `s${++t.steps}`;
      this.emit({ type: "step", chat, step: id, tool, label, status: "running" });
      await this.sleep(550 + Math.random() * 450);
      if (t.cancelled) {
        this.emit({ type: "step", chat, step: id, tool, label, status: "failed", detail: "Stopped" });
        return false;
      }
      this.emit({ type: "step", chat, step: id, tool, label, status: "done", ...(detail ? { detail } : {}) });
      t.log.push({ step: id, tool, label, status: "done" });
      cost(0.004 + Math.random() * 0.008, 3200 + Math.floor(Math.random() * 2000), 60 + Math.floor(Math.random() * 90));
      return true;
    };
    const wait = (kind, body) => new Promise((resolve) => {
      const id = `${kind[0]}${++this.n}`;
      this.waiting.set(id, resolve);
      this.emit({ type: kind, chat, [kind]: id, ...body });
    });
    const end = (reason, summary) => {
      this.task = null;
      this.control.running = null;
      if (this.settings.save_chats) this.save(t, text, reason);
      this.emit({ type: "turn.end", chat, reason, ...(summary ? { summary } : {}) });
      this.state();
    };
    const finish = () => end(t.cancelled === "stopped" ? "stopped" : "done");
    if (guide) return this.teach(t, guide, { halt, say, step, cost, end, finish });

    await this.sleep(500);
    cost(0.006, 4100, 40);
    await say("I'll fill in the application from your CV, then stop and show you exactly what would be sent.");
    if (!(await step("navigate", "Open jobs.lever.co/mozilla"))) return finish();

    const site = await wait("approval", {
      kind: "site", origin: "https://jobs.lever.co", path: "/", reason: "zenpilot hasn't worked on this site before.",
    });
    if (t.cancelled) return finish();
    if (!site) {
      await say("\n\nOkay, I won't use jobs.lever.co. Want me to do something else?");
      return end("done");
    }
    for (const [tool, label] of [
      ["read_page", "Read the job page"],
      ["click", 'Click "Apply for this job"'],
      ["type", 'Type in "Full name"'],
      ["type", 'Type in "Email"'],
      ["type", 'Type in "Phone"'],
      ["upload", "Attach sam-rivera-cv.pdf"],
    ]) if (!(await step(tool, label))) return finish();

    const where = await wait("question", {
      text: "The form asks where you'd work from. Which should I pick?", kind: "choice",
      choices: ["Remote, Europe", "Berlin office", "Zurich office"],
    });
    if (t.cancelled || where === null) return finish();
    if (!(await step("select", `Choose "${where}"`))) return finish();
    if (!(await step("type", "Write the cover letter"))) return finish();
    if (!(await step("click", 'Click "Submit application"'))) return finish();

    const payload = JSON.stringify({
      name: "Sam Rivera", email: "sam.rivera@example.com", phone: "+41 79 555 01 23", location: where,
      resume: "sam-rivera-cv.pdf (212 KB)", comments: "Dear Mozilla team, I have spent six years building browser tooling…",
    });
    const send = await wait("approval", {
      kind: "send", origin: "https://jobs.lever.co", path: "/mozilla/7d1c-senior-engineer-firefox/apply", method: "POST",
      payload, reason: "Submits your application to Mozilla.",
    });
    if (t.cancelled) return finish();
    if (send) {
      if (!(await step("click", 'Click "Submit application" again'))) return finish();
      await say("\n\n**Done.** Your application to Mozilla is in:\n\n| Field | Sent |\n|---|---|\n| Role | *Senior Engineer* |\n| Ref | `MZ-4821` |\n| Email | sam.rivera@example.com |\n\nA note you could send the recruiter:\n> Hi, I just applied for the Senior Engineer role. Happy to talk any time. Sam");
      return end("done", "Application sent to Mozilla on jobs.lever.co.");
    }
    await say("\n\nNot sent. The form is still filled in on the tab if you want to edit anything first.");
    end("done", "Filled in, not sent.");
  }

  // ---------- the scripted lesson (Show me), or a replay of a saved one ----------
  async teach(t, { lesson, practice }, { halt, say, step, cost, end, finish }) {
    const chat = t.chat;
    t.lesson = [];
    const show = async (n, total, g) => { // a guide step: running until the user has done it
      if (await halt()) return false;
      const id = `s${++t.steps}`;
      const ev = { type: "step", chat, step: id, tool: "guide", label: g.say, guide: { n, total, action: g.action, text: g.text, why: g.why, say: g.say } };
      this.emit({ ...ev, status: "running" });
      await this.sleep(2800);
      if (await halt()) { this.emit({ ...ev, status: "failed", detail: "Stopped" }); return false; }
      this.emit({ ...ev, status: "done", detail: "The user did it." });
      t.log.push({ step: id, tool: "guide", label: g.say, status: "done" });
      t.lesson.push(g);
      return true;
    };
    await this.sleep(400);
    if (lesson) { // a replay: no model, no cost
      for (const [i, g] of lesson.entries()) if (!(await show(i + 1, lesson.length, g))) return finish();
      const summary = practice ? `You did all ${lesson.length} steps on your own. Nice work!` : `That's all ${lesson.length} steps. Try **Practice** to do it from memory.`;
      await say(summary);
      t.lesson = null; // a replay keeps no lesson of its own
      return end("done", summary);
    }
    cost(0.006, 4100, 40);
    await say("Sure. I'll point at each control on the page; you do the step, and I'll wait.");
    const total = FakeEngine.LESSON.length;
    for (const [i, [reads, g]] of FakeEngine.LESSON.entries()) {
      for (const [tool, label] of reads) if (!(await step(tool, label))) return finish();
      if (!(await show(i + 1, total, g))) return finish();
    }
    await say("\n\nNice, that's a measure. To recap:\n1. **Modeling** tab\n2. **New measure**\n3. Type the formula\n4. Press **Enter**\n\n"
      + "**Tip:** a measure recalculates for whatever the visual filters to, so one `Total Sales` works in every chart.");
    end("done");
  }

  static LESSON = [
    [[["read_page", "Read the page"], ["find", 'Find "Modeling"']],
      { action: "click", say: "Click “Modeling”", why: "Measures live on the Modeling tab of the ribbon.", key: "tab:Modeling" }],
    [[], { action: "click", say: "Click “New measure”", why: "This opens the formula bar for a new measure.", key: "button:New measure" }],
    [[["read_page", "Read the formula bar"]],
      { action: "type", text: "Total Sales = SUM(Sales[Amount])", say: "Type the formula", why: "Name it, then say what it adds up: here, every sale's amount.", key: "textbox:Formula" }],
    [[], { action: "press", text: "Enter", say: "Press Enter", why: "Enter saves the measure; it shows up in the Data pane.", key: "textbox:Formula" }],
  ];

  save(t, text, reason) {
    const steps = t.log;
    const said = { role: "assistant", text: t.text || (reason === "stopped" ? "Stopped." : ""), steps };
    if (t.lesson !== undefined) said.mode = "guide";
    if (t.lesson && t.lesson.length) said.lesson = t.lesson;
    const messages = [{ role: "user", text }, said];
    const old = this.chats.find((c) => c.chat === t.chat);
    if (old) { old.messages.push(...messages); old.updated = new Date().toISOString(); old.cost = +(old.cost + t.usd).toFixed(4); }
    else this.chats.unshift({ chat: t.chat, title: t.title, updated: new Date().toISOString(), cost: +t.usd.toFixed(4), messages });
  }

  static seedChats() {
    const day = 86400000;
    // A step detail over 1 MB, so opening this chat exercises chunking end to end.
    const outline = "main\n" + Array.from({ length: 24000 }, (_, i) => `  - paragraph r${i}: Firefox 152 release note line ${i}`).join("\n");
    return [
      {
        chat: "seed-tabs", title: "Read my open tabs, note one line each", updated: new Date(Date.now() - day / 3).toISOString(), cost: 0.08,
        messages: [
          { role: "user", text: "Read my open tabs, note one line each, close them" },
          { role: "assistant", text: "Done. 6 tabs, one line each:\n• GitHub PR #47: release 0.11.0, merged.\n• MDN: data_collection_permissions keys.\n• Lever: Mozilla job, applied yesterday.\n• IKEA: standing desk, in cart.\n• Wikipedia: Zen (browser).\n• Hacker News: front page.", steps: [{ step: "s1", tool: "list_tabs", label: "List tabs", status: "done" }] },
        ],
      },
      {
        chat: "seed-notes", title: "Summarise the Firefox 152 release notes", updated: new Date(Date.now() - 2 * day).toISOString(), cost: 0.05,
        messages: [
          { role: "user", text: "Summarise the Firefox 152 release notes" },
          { role: "assistant", text: "Firefox 152 adds tab groups sync, faster PDF forms and a new extension data consent screen.", steps: [{ step: "s1", tool: "read_page", label: "Read the release notes", status: "done", detail: outline }] },
        ],
      },
    ];
  }
}
