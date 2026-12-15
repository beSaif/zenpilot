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
  // A constructed sheet, not a <style>: pages whose CSP allows no inline styles (claude.ai, Google's)
  // drop that, and the panel falls back to the browser's plain popover box.
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(`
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
`);
  root.adoptedStyleSheets = [sheet];
  root.innerHTML = `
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

  // Everything from here is in screen px (CSS px at 100%): the layer's CSS zoom cancels the page's zoom,
  // which Zen keeps per site, so the panel has one size everywhere. Positions are fractions of the room
  // left in the window (0 against the left or top margin, 1 against the right or bottom one), so the
  // bubble keeps its corner however wide the page.
  const M = 12, B = 52; // margin from the viewport edge, bubble size
  let Z = 1;
  const de = document.documentElement, std = document.compatMode === "CSS1Compat";
  // Quirks-mode pages report the document's height on <html>, not the viewport's.
  const vw = () => (std ? de.clientWidth : innerWidth) * Z, vh = () => (std ? de.clientHeight : innerHeight) * Z;
  const geo = { open: false, w: 380, h: 640, x: 1, y: 0, bx: 1, by: 1 };

  const clamp = (v, lo, hi) => Math.max(lo, Math.min(v, Math.max(lo, hi)));
  const room = (size, total) => Math.max(0, total - size - 2 * M);
  const pos = (f, size, total) => M + clamp(f, 0, 1) * room(size, total);
  const frac = (p, size, total) => (room(size, total) ? clamp((p - M) / room(size, total), 0, 1) : 0);
  const size = () => ({ w: clamp(geo.w, 300, vw() - 2 * M), h: clamp(geo.h, 360, vh() - 2 * M) });
  function place() {
    const { w, h } = size(), W = vw(), H = vh();
    layer.style.zoom = 1 / Z;
    // left/top, not transform: Gecko 160-162 drops the blur under some transforms (bug 2092494).
    Object.assign(panel.style, { left: `${pos(geo.x, w, W)}px`, top: `${pos(geo.y, h, H)}px`, width: `${w}px`, height: `${h}px` });
    Object.assign(bubble.style, { left: `${pos(geo.bx, B, W)}px`, top: `${pos(geo.by, B, H)}px` });
    panel.hidden = !geo.open;
    bubble.hidden = geo.open;
  }
  const setZoom = (z) => { if (z > 0 && z !== Z) { Z = z; place(); } };
  let saving = null; // what we last wrote, so our own storage change isn't applied twice
  const save = () => { saving = JSON.stringify(geo); store?.set({ floatPanel: { ...geo } }).catch(() => {}); };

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
      const sx = e.clientX, sy = e.clientY, start = { ...geo, ...size() };
      let moved = false;
      frame.style.pointerEvents = "none";
      const move = (ev) => {
        const dx = (ev.clientX - sx) * Z, dy = (ev.clientY - sy) * Z;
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
  drag(bar, (s, dx, dy) => {
    geo.x = frac(pos(s.x, s.w, vw()) + dx, s.w, vw());
    geo.y = frac(pos(s.y, s.h, vh()) + dy, s.h, vh());
  });
  drag($(".grip"), (s, dx, dy) => { // the top-left corner stays put
    geo.w = clamp(s.w + dx, 300, vw() - 2 * M);
    geo.h = clamp(s.h + dy, 360, vh() - 2 * M);
    geo.x = frac(pos(s.x, s.w, vw()), geo.w, vw());
    geo.y = frac(pos(s.y, s.h, vh()), geo.h, vh());
  });
  drag(bubble, (s, dx, dy) => {
    geo.bx = frac(pos(s.bx, B, vw()) + dx, B, vw());
    geo.by = frac(pos(s.by, B, vh()) + dy, B, vh());
  }, (moved) => { if (!moved) open(); });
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
    const saved = store && (await store.get("floatPanel").catch(() => ({}))).floatPanel;
    if (saved) Object.assign(geo, saved);
    const z = globalThis.browser?.runtime?.sendMessage && (await browser.runtime.sendMessage({ type: "float.zoom" }).catch(() => 1));
    Z = z > 0 ? z : 1;
    place();
    ensureFrame();
  })();
  // Moved, resized, opened or closed in another tab: follow it.
  globalThis.browser?.storage?.onChanged.addListener((ch, area) => {
    const v = area === "local" && ch.floatPanel && ch.floatPanel.newValue;
    if (!v || JSON.stringify(v) === saving) return;
    Object.assign(geo, v);
    place();
    ensureFrame();
  });

  globalThis.browser?.runtime?.onMessage.addListener((m) => { if (m?.type === "float.zoom") setZoom(m.zoom); });

  // For shoot.py: move() takes the panel's top-left in screen px; zoom() stands in for the background.
  const move = (x, y) => { const { w, h } = size(); geo.x = frac(x, w, vw()); geo.y = frac(y, h, vh()); place(); };
  globalThis.__zpFloat = { open, close, move, zoom: setZoom, geo };
})();
