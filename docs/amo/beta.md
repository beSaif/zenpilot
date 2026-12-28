# Sidebar beta, then launch

Plan Phase 5. The goal of the beta is one number: where people get stuck in the 9 first-run
steps (design §9), so the biggest drop-off is fixed before the public AMO listing.

## Who

10 to 20 people on macOS or Linux who already use Zen. Ask, in this order, until there are 20:

1. People who filed issues, started Discussions or starred the repo and left a comment.
2. Commenters on the October posts (r/zen_browser, the Zen Discord showcase thread, the
   zen-browser/desktop Discussion), by reply in those threads, not cold DMs.
3. At least 3 people who have never used Claude Code or an MCP server. They are the audience
   the sidebar is for, and the ones most likely to get stuck.

Aim for a few on Linux and a few with each provider (Anthropic, OpenAI, OpenRouter, local).

## What they get

- A **signed, unlisted .xpi**: uploaded to AMO's unlisted channel (`web-ext sign
  --channel=unlisted`), so it installs in Zen like any add-on and updates through
  `update_url`, without a public listing. Needs the AMO account.
- The **.pkg**: signed and notarized once the Apple Developer ID exists. Until then it is
  unsigned, and macOS needs System Settings → Privacy & Security → Open Anyway; say so in the
  invite, and count it as a step people might quit on, not a zenpilot bug.
- Linux: the install script.
- A short invite (below) and a feedback form or a GitHub Discussion category, `Sidebar beta`.

There is no telemetry (it would need its own declaration and consent), so everything comes from
asking.

## The 9 first-run steps question list

Send after their first session. Each step: "Did you get past it? (yes / with help / no)" and
"What, if anything, confused you?"

1. Adding zenpilot from AMO (the permission and data prompt).
2. The sidebar's download link for the helper.
3. Running the .pkg (or the Linux script).
4. The sidebar finding the helper.
5. The first-run screen: was it clear that zenpilot works in this window, signed in as you?
6. Restarting Zen through "Zen with zenpilot", and the sidebar coming back.
7. Choosing a provider and adding a key (or OpenRouter sign-in).
8. The first task, including the "allow this site?" question.
9. The first approval card. Was it clear what would be sent?

Then four more:

- How long did setup take, roughly?
- Did a task cost more than you expected? (They can see the live cost.)
- What was the first task you tried, and did it work?
- Would you keep it installed? Why or why not?

## Exit

- At least 10 people answered.
- The step with the most "no" answers has been fixed and re-tested with two new people.
- No open bug that loses data, sends something without the approval card, or leaves Zen
  locked.

Then list publicly on AMO and run the posts below.

## Invite (draft)

> I'm testing a sidebar for zenpilot: you chat with an AI in Zen's sidebar and it does the task
> in your tabs, no Claude app or terminal. Works with Claude, OpenAI, OpenRouter or a local model
> (you pay your provider; tasks have a spend cap). macOS or Linux.
>
> Setup is an add-on plus a small helper app, about 9 steps, and that's what I most want to
> learn about: where it gets confusing. Takes 10 minutes, then 5 questions. Interested?

---

## Launch posts (drafts)

Launch tracking stays in the owner's own tracker, outside the repo.

All posts below use the tagline "Your AI copilot for Zen" and need the sidebar GIF. Check them
against the released version before posting, as with the October posts.

### r/zen_browser (Discussion flair, attach the sidebar GIF)

Title: zenpilot now has a sidebar: ask an AI to do things in your Zen tabs

> Back in October I posted zenpilot, which let Claude Desktop and Claude Code use Zen. Lots of you
> said you don't use either. Fair. So now it's a sidebar in Zen: type "fill this application from
> my CV" and watch it happen in your tabs.
>
> - Works with Claude, OpenAI, OpenRouter or a local model (LM Studio, Ollama). You pay your
>   provider; each task has a spend cap and the cost shows live.
> - Only acts on sites you allow, and shows you what a form will send before it sends it.
> - Pause, Stop or take over at any time.
> - No accounts, no server of mine, no telemetry.
>
> It needs a small helper app next to the add-on (that's what actually drives Zen). macOS and
> Linux. Free, MIT.
>
> Add-on: <AMO link> · Site: https://zenpilot.codesaif.dev
>
> What would you try first?

### Zen Discord, #showcase (reply in the October thread, attach the GIF)

> zenpilot has a sidebar now, so you don't need Claude Desktop or Claude Code anymore. Chat in
> Zen, it does the task in your tabs. Claude, OpenAI, OpenRouter or local models. Runs the
> whole task on its own, or asks before sending if you want. macOS + Linux.
> <AMO link>

### X (manual post, attach the GIF)

> zenpilot now lives in Zen's sidebar. Type a task, watch it happen in your tabs. Claude, OpenAI,
> OpenRouter or a local model; hands-off, or it asks before sending. Free, open source. @zen_browser
> <AMO link>

### r/firefox (only if its rules allow AI projects; check first)

Title: An open source sidebar agent for Firefox-based browsers (built for Zen), with a request gate

> Lead with the effect gate: why held requests are failed and replayed instead of held (a held
> request is sent when the BiDi session ends) and what the approval card shows. Say plainly
> that it is built and tested for Zen. Link the design notes once public.
