---
name: pr
description: "Use when writing or opening a PR: a short body with Summary, Evidence (screenshots for UI changes) and Merge Danger."
---

Write the PR body a reviewer can take in at a glance: a few plain sentences, then proof. Talk like a teammate in chat ("The delay was a bit much, so I added…"); jargon only where the reviewer uses it.

## Template

```markdown
## Summary

<1–3 sentences: what changed and why, in user-facing terms>

<the one visual that makes it clear: screenshot, before/after table, tree or diff>

## Evidence

<before → after: screenshot, timing, test run, or command output>

## Merge Danger

**Door:** <one-way or two-way>

<optional: one line on why>

**Blast Radius:** <one word: none / menu / every install / …>

<optional: bullets on what a user might notice>
```

Add `## What changed in the code` (a short annotated `diff` file tree plus 2–3 bullets) only when the PR spans several files a reviewer needs a map for. The whole body fits on one screen for a small PR and two for a large one.

## Summary visuals

Pick the smallest view that makes the point:

- **UI change**: a screenshot. Several states → a two-column table, one row per screen:

  ```markdown
  | Default | Key in use |
  |---|---|
  | ![Settings, default](URL) | ![Settings, key in use](URL) |
  ```
- **Docs or file layout**: a `text` tree with `# comments`.
- **Change to an existing shape**: a `diff` block of the tree, call tree or pseudocode, with `+`/`-` on the changed lines only.
- **Data or control flow**: a Mermaid `sequenceDiagram`.

## Evidence

Show it working, before and after. Screenshots and GIFs are the best evidence for anything visible; for the rest use numbers or output in a `text` block:

```text
upload after letting go:   1.7s
streaming while talking:   0.5–0.8s   (6 runs)
```

Name what you did not test ("I didn't time Codex on the same clip"). An honest gap beats implied coverage.

## Screenshots

Every PR that changes something visible carries at least one image.

1. **Capture** the real app in the state that shows the change: on macOS `screencapture -l <windowID> out.png` for one window (find the ID with a short Swift/`osascript` snippet or `GetWindowID`), `screencapture -R x,y,w,h` for a region; for web apps use Playwright/the browser's screenshot. Capture each state worth comparing (default, error, empty, dark mode).
2. **Host** them on an orphan `pr-assets` branch so they stay out of the code history:
   ```bash
   git switch --orphan pr-assets   # first time only; later: git switch pr-assets
   cp /path/*.png . && git add *.png && git commit -m "Screenshots for <branch>" && git push -u origin pr-assets
   git switch -
   ```
   Then link `https://raw.githubusercontent.com/<owner>/<repo>/pr-assets/<file>.png`. Pin to the commit SHA instead of `pr-assets` when the files may be overwritten later.
   Private repo: raw links do not render for reviewers. Tell the user to drag the images into the PR on github.com instead.
3. **Size** with HTML when a full-width image is too big: `<img src="URL" width="420" alt="Settings with the new Updates card" />`. Write alt text that says what the image proves.

## Merge Danger

- **Door**: two-way when reverting the merge fully undoes it; one-way when it ships something users keep (auto-updates, migrations, deleted data, a public API).
- **Blast Radius**: who or what can be hurt if it is wrong. Follow with bullets for anything a user will notice (a moved menu, a new permission prompt, a cost).

## Credits

Template and Summary visuals adapted from Matt Pocock's `pr` skill (github.com/mattpocock/skills), which builds on Dex Horthy's `show-me` (github.com/humanlayer/skills).
