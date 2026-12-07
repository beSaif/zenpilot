// Dev only: a stand-in for the helper and chat engine that speaks docs/design/protocol.md, so the
// sidebar can be exercised with no host. scripts/build_extension.py leaves this file out of the AMO
// build, and even in a dev build it is off until Settings > Developer > Engine picks it.
//
// It acts like a native port (postMessage, onMessage, onDisconnect) and scripts one realistic task:
// a site approval, streamed text, steps, a question, a send approval, cost, then turn.end.
// Type "busy" in a task to get the "Claude Code is using Zen" flow.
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
        return setTimeout(() => { this.remote = true; ok(); }, 1200 * this.speed);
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
      case "chat.send":
        return this.send(msg);
      default:
        return this.emit({ type: "error", re, code: "internal", message: `Unknown request ${msg.type}` });
    }
  }

  send(msg) {
    const re = msg.id;
    if (!this.hasKey) return this.emit({ type: "error", re, code: "no_key", message: "Add an API key first." });
    if (this.task) return this.emit({ type: "error", re, code: "busy", message: "A task is already running." });
    if (/\bbusy\b/i.test(msg.text) && (!this.control.holder || this.control.holder.kind !== "chat")) {
      this.control.holder = { kind: "Claude Code", pid: 4242 };
      this.state();
      return this.emit({ type: "error", re, code: "held", message: "Claude Code is using Zen right now." });
    }
    const chat = msg.chat || `c${Date.now().toString(36)}`;
    const title = msg.text.length > 48 ? msg.text.slice(0, 47) + "…" : msg.text;
    this.emit({ type: "chat.started", re, chat, title });
    this.control = { ...this.control, stopped: false, paused: false, running: chat };
    this.state();
    const task = (this.task = { chat, title, cancelled: false, usd: 0, tin: 0, tout: 0, steps: 0, text: "" });
    this.run(task, msg.text).catch((e) => console.warn("fake engine:", e));
  }

  // ---------- the scripted task ----------
  async run(t, text) {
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
      await say("\n\n**Done.** Your application to Mozilla is in:\n- Role: *Senior Engineer*, ref `MZ-4821`\n- Lever will email sam.rivera@example.com\n\nA note you could send the recruiter:\n> Hi, I just applied for the Senior Engineer role. Happy to talk any time. Sam");
      return end("done", "Application sent to Mozilla on jobs.lever.co.");
    }
    await say("\n\nNot sent. The form is still filled in on the tab if you want to edit anything first.");
    end("done", "Filled in, not sent.");
  }

  save(t, text, reason) {
    const steps = Array.from({ length: t.steps }, (_, i) => ({ step: `s${i + 1}`, status: "done" }));
    const messages = [{ role: "user", text }, { role: "assistant", text: t.text || (reason === "stopped" ? "Stopped." : ""), steps }];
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
