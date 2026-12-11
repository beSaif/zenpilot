# AMO listing

Copy for the addons.mozilla.org listing of the zenpilot sidebar extension (design §10, plan
Phase 4). Paste field by field. Nothing here is submitted yet.

## Tagline

**Your AI copilot for Zen** (owner's pick, 2026-12-06: the "AI copilot for Zen" direction; the
sidebar runs on any provider, so "Claude for Zen" no longer fits).

## Name

zenpilot

## Summary (211 of 250 characters)

> Chat in Zen's sidebar and watch an AI do the task in your browser: fill a form, sort your tabs,
> build a cart. Use Claude, OpenAI, OpenRouter or a local model. macOS and Linux; needs the free
> zenpilot helper app.

## Description

AMO accepts a small subset of Markdown in this field.

```markdown
**Your AI copilot for Zen.**

Open the zenpilot sidebar, type what you want ("fill this application from my CV", "put a desk setup in my IKEA cart", "read my open tabs and close the ones I'm done with") and watch it happen in your tabs. Every step shows in the sidebar. Pause, Stop or take over at any time.

**Before you install**

- **macOS and Linux only.** Windows isn't supported yet.
- **Needs the free zenpilot helper app.** The sidebar walks you through installing it (a per-user installer on macOS, no admin password; an install script on Linux). The helper does the browsing; the extension is only the chat.
- **You bring an AI provider, and it charges you for use.** Claude (Anthropic), OpenAI, OpenRouter, or a model on your own computer (LM Studio, Ollama). Each task has a spend cap you set, and the sidebar shows the cost live.
- Zen restarts once with remote control on, which zenpilot needs to drive it.

**You stay in control**

- It only acts on sites you allow.
- Before it sends a form, posts data or carries what it read to another site, it shows you what will be sent and waits for your OK.
- An orange glow marks every page it's acting on.
- Chats are encrypted on your computer and deleted after 7 days, or not saved at all if you choose. Keys stay in your system keychain.
- No accounts, no zenpilot server, no telemetry. What the agent reads goes straight from your computer to the provider you picked.

Free and open source (MIT). Also works with Claude Desktop and Claude Code, no extension needed.

Privacy policy: https://zenpilot.codesaif.dev/privacy
Not affiliated with Anthropic, OpenAI, OpenRouter, Mozilla or Zen.
```

## Categories

AMO's current extension categories (from `https://addons.mozilla.org/api/v5/addons/categories/`,
checked 2026-12-06) have no "AI" or "productivity" entry. Pick:

1. **Other** (`other`): the honest fit for a general browser agent.
2. **Tabs** (`tabs`): "Tame my tabs" is one of the three headline demos.

Shopping and Web Development were considered: both describe one use, not the product.

## Tags

AMO tags come from a fixed list (`https://addons.mozilla.org/api/v5/addons/tags/`, checked
2026-12-06). The only ones that fit: **chat**, **shopping**.

## Support and links

| Field | Value |
|---|---|
| Homepage | https://zenpilot.codesaif.dev |
| Support site | https://github.com/beSaif/zenpilot/issues |
| Support email | leave empty (issues and Discussions instead; avoids putting a personal address on the listing) |
| Privacy policy | https://zenpilot.codesaif.dev/privacy (also paste the text into AMO's privacy policy field) |
| Source code | https://github.com/beSaif/zenpilot |
| License | MIT |

## Screenshots (to shoot from the real sidebar, 1280x800)

1. The sidebar mid-task on the Mozilla job form, steps streaming, glow on the page.
2. An approval card for a form submit, destination and payload shown.
3. First run: the helper install screen.
4. Settings: provider, model, spend cap, "don't save chats".

## Platform

Firefox desktop only (no `gecko_android` key). The listing's compatibility shows Firefox; Zen
users install it from the same page.
