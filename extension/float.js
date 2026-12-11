// zenpilot's floating panel, drawn into the page. A closed shadow root on <html> holds the glass,
// the drag bar, the resize grip and the collapsed bubble. The chat itself is sidebar.html?float in an
// iframe, which connects to the background as one more "sidebar". The blur has to live out here: a
// backdrop-filter inside the iframe would only see the iframe's own document.
// background.js registers this on every page once the user grants all-sites access (Settings >
// Appearance). shoot.py --float draws it into dev/float-fixture.html instead, setting __zpBase/__zpToken.
(() => {
  if (globalThis.__zpFloat || window.top !== window) return;
  const url = (p) => (globalThis.browser?.runtime?.getURL ? browser.runtime.getURL(p) : globalThis.__zpBase + p);
  const store = globalThis.browser?.storage?.local;

  const host = document.createElement("zenpilot-float");
  host.dataset.zenpilotUi = ""; // the engine hides marked hosts before it reads, clicks or shoots
  host.style.cssText = "all: initial; position: fixed; top: 0; left: 0; width: 0; height: 0; z-index: 2147483647;";
  const root = host.attachShadow({ mode: "closed" });
  root.innerHTML = `
<style>
  :host { all: initial; }
  /* Promoted to the top layer as a manual popover; reset the UA popover box. */
  .layer { all: unset; display: block; position: fixed; inset: 0; pointer-events: none; overflow: visible; }
  .layer::backdrop { display: none; }
  .glass {
    position: fixed; isolation: isolate; overflow: clip; pointer-events: auto; color-scheme: light dark;
    background: light-dark(rgb(253 252 250 / .6), rgb(23 20 18 / .56));
    /* Never put url() in here: Gecko drops the whole backdrop-filter for it (bug 1961378). */
    backdrop-filter: blur(20px) saturate(180%) brightness(1.04);
    border: 1px solid light-dark(rgb(255 255 255 / .62), rgb(255 255 255 / .13));
    box-shadow:
      inset 0 1px 0 light-dark(rgb(255 255 255 / .9), rgb(255 255 255 / .2)),
      inset 0 -1px 0 light-dark(rgb(255 255 255 / .3), rgb(255 255 255 / .04)),
      0 24px 60px -16px rgb(0 0 0 / .38), 0 2px 10px rgb(0 0 0 / .08);
  }
  /* The sheen: brighter top-left, a faint return bottom-right, under everything inside. */
  .glass::before {
    content: ""; position: absolute; inset: 0; border-radius: inherit; z-index: -1; pointer-events: none;
    background: linear-gradient(135deg, light-dark(rgb(255 255 255 / .42), rgb(255 255 255 / .08)),
      transparent 38%, transparent 72%, light-dark(rgb(255 255 255 / .16), rgb(255 255 255 / .04)));
  }
  .panel { display: flex; flex-direction: column; border-radius: 22px; min-width: 300px; min-height: 360px; }
  .panel[hidden], .bubble[hidden] { display: none; }
  .bar { flex: 0 0 22px; position: relative; display: grid; place-items: center; cursor: grab; touch-action: none; }
  .bar:active { cursor: grabbing; }
  .pill { width: 38px; height: 5px; border-radius: 3px; background: light-dark(rgb(28 27 25 / .22), rgb(243 236 226 / .26)); }
  .min {
    all: unset; position: absolute; right: 8px; top: 3px; width: 22px; height: 18px; border-radius: 6px;
    display: grid; place-items: center; cursor: pointer; color: light-dark(rgb(28 27 25 / .55), rgb(243 236 226 / .6));
  }
  .min:hover { background: light-dark(rgb(28 27 25 / .08), rgb(243 236 226 / .1)); }
  .min:focus-visible, .bubble:focus-visible { outline: 2px solid #e8603c; outline-offset: 2px; }
  .min svg { width: 12px; height: 12px; fill: currentColor; }
  iframe { flex: 1; width: 100%; border: 0; background: transparent; color-scheme: light dark; }
  .grip { position: absolute; right: 0; bottom: 0; width: 20px; height: 20px; cursor: nwse-resize; touch-action: none; }
  .bubble {
    all: unset; position: fixed; width: 52px; height: 52px; border-radius: 50%; box-sizing: border-box;
    display: grid; place-items: center; cursor: pointer; pointer-events: auto; touch-action: none;
    transition: scale .15s ease;
  }
  /* Small, so it needs more body than the panel to read over a white page. */
  .bubble.glass {
    background: light-dark(rgb(253 252 250 / .78), rgb(23 20 18 / .72));
    box-shadow: inset 0 1px 0 light-dark(rgb(255 255 255 / .9), rgb(255 255 255 / .2)),
      0 0 0 1px light-dark(rgb(28 27 25 / .08), rgb(0 0 0 / .3)), 0 8px 24px -4px rgb(0 0 0 / .3);
  }
  .bubble:hover { scale: 1.05; }
  .bubble img { width: 24px; height: 24px; image-rendering: pixelated; }
  /* No glass where the user asked for plain, high-contrast colours. */
  @media (prefers-contrast: more), (forced-colors: active) {
    .glass { backdrop-filter: none; background: Canvas; border-color: CanvasText; }
    .glass::before { display: none; }
  }
  @media (prefers-reduced-motion: reduce) { .bubble { transition: none; } }
</style>
<div class="layer" popover="manual">
  <div class="panel glass" role="dialog" aria-label="zenpilot" hidden>
    <div class="bar"><span class="pill"></span>
      <button class="min" title="Minimize" aria-label="Minimize"><svg viewBox="0 0 12 12"><path d="M2 5.25h8v1.5H2Z"/></svg></button>
    </div>
    <iframe title="zenpilot chat"></iframe>
    <div class="grip"></div>
  </div>
  <button class="bubble glass" title="zenpilot" aria-label="Open zenpilot"><img alt="" src="${url("logo.svg")}"></button>
</div>`;
  const $ = (s) => root.querySelector(s);
  const layer = $(".layer"), panel = $(".panel"), bar = $(".bar"), frame = $("iframe"), bubble = $(".bubble");

  const M = 12; // margin from the viewport edge
  const vw = () => document.documentElement.clientWidth, vh = () => document.documentElement.clientHeight;
  const geo = { open: false, x: 0, y: 0, w: 380, h: 640, bx: 0, by: 0 };
  geo.h = Math.min(geo.h, vh() - 2 * M);
  geo.x = vw() - geo.w - M - 12;
  geo.y = M + 12;
  geo.bx = vw() - 52 - M - 12;
  geo.by = vh() - 52 - M - 12;

  const clamp = (v, lo, hi) => Math.max(lo, Math.min(v, Math.max(lo, hi)));
  function place() {
    geo.w = clamp(geo.w, 300, vw() - 2 * M);
    geo.h = clamp(geo.h, 360, vh() - 2 * M);
    geo.x = clamp(geo.x, M, vw() - geo.w - M);
    geo.y = clamp(geo.y, M, vh() - geo.h - M);
    geo.bx = clamp(geo.bx, M, vw() - 52 - M);
    geo.by = clamp(geo.by, M, vh() - 52 - M);
    // left/top, not transform: Gecko 160-162 drops the blur under some transforms (bug 2092494).
    Object.assign(panel.style, { left: `${geo.x}px`, top: `${geo.y}px`, width: `${geo.w}px`, height: `${geo.h}px` });
    Object.assign(bubble.style, { left: `${geo.bx}px`, top: `${geo.by}px` });
    panel.hidden = !geo.open;
    bubble.hidden = geo.open;
  }
  let saving = null; // what we last wrote, so our own storage change isn't applied twice
  const save = () => { saving = JSON.stringify(geo); store?.set({ float: { ...geo } }).catch(() => {}); };

  // The chat frame shows a one-time token the background minted for this tab: without it the
  // background refuses a framed sidebar, so a page can't frame the chat itself. Background tabs wait.
  let framing = false;
  async function ensureFrame() {
    if (frame.src || framing || !geo.open || document.visibilityState !== "visible") return;
    framing = true;
    const token = globalThis.browser?.runtime?.sendMessage
      ? await browser.runtime.sendMessage({ type: "float.token" }).catch(() => null)
      : globalThis.__zpToken;
    frame.src = url(`sidebar.html?float=${encodeURIComponent(token || "")}`);
  }
  document.addEventListener("visibilitychange", ensureFrame);

  function open() {
    geo.open = true;
    place();
    save();
    ensureFrame();
  }
  function close() {
    geo.open = false;
    place();
    save();
  }

  // Drag with pointer capture; the iframe would swallow the moves, so it ignores the pointer meanwhile.
  function drag(el, onMove, onEnd) {
    el.addEventListener("pointerdown", (e) => {
      if (e.button !== 0 || (el !== bubble && e.target.closest("button"))) return;
      e.preventDefault();
      el.setPointerCapture(e.pointerId);
      const sx = e.clientX, sy = e.clientY, start = { ...geo };
      let moved = false;
      frame.style.pointerEvents = "none";
      const move = (ev) => {
        const dx = ev.clientX - sx, dy = ev.clientY - sy;
        if (Math.abs(dx) + Math.abs(dy) > 3) moved = true;
        onMove(start, dx, dy);
        place();
      };
      const up = () => {
        el.removeEventListener("pointermove", move);
        el.removeEventListener("pointerup", up);
        el.removeEventListener("pointercancel", up);
        frame.style.pointerEvents = "";
        onEnd?.(moved);
        save();
      };
      el.addEventListener("pointermove", move);
      el.addEventListener("pointerup", up);
      el.addEventListener("pointercancel", up);
    });
  }
  drag(bar, (s, dx, dy) => { geo.x = s.x + dx; geo.y = s.y + dy; });
  drag($(".grip"), (s, dx, dy) => { geo.w = s.w + dx; geo.h = s.h + dy; });
  drag(bubble, (s, dx, dy) => { geo.bx = s.bx + dx; geo.by = s.by + dy; }, (moved) => { if (!moved) open(); });
  $(".min").addEventListener("click", close);
  window.addEventListener("resize", place);

  // Fullscreen hides popovers; put the layer back afterwards.
  const show = () => { try { if (!layer.matches(":popover-open")) layer.showPopover(); } catch { /* not in the top layer: z-index still holds */ } };
  document.addEventListener("fullscreenchange", () => { if (!document.fullscreenElement) show(); });

  // Re-attach if a page wipes <html>'s children.
  new MutationObserver(() => { if (!host.isConnected) { document.documentElement.append(host); show(); } })
    .observe(document.documentElement, { childList: true });

  document.documentElement.append(host);
  show();
  place();
  (async () => {
    const saved = store && (await store.get("float").catch(() => ({}))).float;
    if (saved) Object.assign(geo, saved);
    place();
    ensureFrame();
  })();
  // Moved, resized, opened or closed in another tab: follow it.
  globalThis.browser?.storage?.onChanged.addListener((ch, area) => {
    const v = area === "local" && ch.float && ch.float.newValue;
    if (!v || JSON.stringify(v) === saving) return;
    Object.assign(geo, v);
    place();
    ensureFrame();
  });

  globalThis.__zpFloat = { open, close, move: (x, y) => { geo.x = x; geo.y = y; place(); }, geo };
})();
