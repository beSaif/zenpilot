// Runs in the page via script.callFunction. Walks the rendered tree (including
// open shadow roots) from root, or the body, and returns [items, total, later, stopped]:
// items is the first maxItems lines, each [depth, line, node|null, frameWindow|null, key|null, size, text, note];
// total counts all lines, up to countTo; later lists the sections that start past maxItems,
// each [depth, line, node, key, size, line number]. size is how many lines a section holds, 0 for
// other lines. stopped means the walk ended before the page did: at countTo lines, or budget ms
// after the first floor lines (default maxItems), so total and sizes are then only lower bounds.
// Nodes come back as BiDi sharedIds; key is a control's or section's role and name, which find it
// again after a re-render.
// Footnote markers ([1], [note 3], a reference list's ^) are left out, as on an encyclopedia page they
// outnumber the links people follow. search (for find) keeps them as lines of their own, marked note,
// and gives each text line its text up to SEARCH_CHARS as text, so a match past what's shown is found.
// Otherwise the lines are the same, so find's outline can stand in for read_page's.
(maxItems, root, countTo, budget, floor, search) => {
  const INTERACTIVE = [
    "a[href]", "button", "input:not([type=hidden])", "select", "textarea", "summary",
    "[contenteditable='']", "[contenteditable=true]", "[onclick]", "[tabindex]:not([tabindex='-1'])",
    ...["button", "link", "checkbox", "radio", "tab", "menuitem", "menuitemcheckbox", "menuitemradio",
        "option", "switch", "textbox", "combobox", "searchbox", "slider", "spinbutton", "treeitem"]
      .map((r) => `[role=${r}]`),
  ].join(",");
  const LANDMARKS = new Set(["HEADER", "NAV", "MAIN", "ASIDE", "FOOTER", "FORM", "DIALOG", "FIELDSET"]);
  const LANDMARK_ROLES = new Set(["banner", "navigation", "main", "complementary", "contentinfo",
    "form", "dialog", "alertdialog", "search"]);
  const MAX_LATER = 50;  // sections past maxItems to report
  const SKIP = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE", "HEAD", "svg", "math"]);
  const INPUT_ROLES = { checkbox: "checkbox", radio: "radio", button: "button", submit: "button",
    reset: "button", image: "button", range: "slider", search: "searchbox", file: "file" };
  const TOGGLE_ROLES = new Set(["checkbox", "radio", "switch", "menuitemcheckbox", "menuitemradio"]);
  // Open dropdowns can hold hundreds of options; show this many per list, plus the selected ones.
  const MAX_OPTIONS = 12;
  const LISTS = "[role=listbox],[role=tree],[role=menu],[role=grid]";
  const SEARCH_CHARS = 500;
  // Footnote markers and what wraps them: Wikipedia's <sup class="reference"> and its references'
  // back-links, and the DPUB-ARIA roles other sites use.
  const NOTE_WRAPS = "sup.reference, .mw-cite-backlink, [role=doc-noteref], [role=doc-biblioref], [role=doc-backlink]";
  const NOTE_ROLES = new Set(["link", "doc-noteref", "doc-biblioref", "doc-backlink"]);
  const BRACKETED = /^\[(?:[a-z]+ )?(?:\d{1,4}|[a-z]{1,2})\]$|^[\^↑]$/i;  // [12], [a], [note 3], ^
  const here = location.href.split("#")[0];

  const clip = (s, n) => {
    s = (s || "").replace(/\s+/g, " ").trim();
    return s.length > n ? s.slice(0, n - 1) + "…" : s;
  };
  const q = (s) => JSON.stringify(s);
  // Parent in the rendered (flat) tree: slotted elements render inside their slot.
  const parentOf = (el) => el.assignedSlot || el.parentElement || el.getRootNode().host || null;
  // A link to a note on this page: wrapped as one, or named like one. A bare number counts only in a
  // <sup>, and a page's own [2] that goes elsewhere (a page of results) is a link like any other.
  const isNote = (el) => {
    if (!(el.tagName === "A" || NOTE_ROLES.has(el.getAttribute("role")))) return false;
    if (el.closest(NOTE_WRAPS)) return true;
    if (!el.hash || el.href.split("#")[0] !== here) return false;
    const t = (el.getAttribute("aria-label") || el.innerText).replace(/\s+/g, " ").trim();
    return BRACKETED.test(t) || (/^(?:\d{1,4}|[a-z])$/i.test(t) && !!el.closest("sup"));
  };
  const inControl = (el) => {
    for (let a = el; a; a = parentOf(a)) if (a.matches(INTERACTIVE)) return true;
    return false;
  };

  const rendered = (el) =>
    el.checkVisibility({ checkVisibilityCSS: true }) || getComputedStyle(el).display === "contents";
  const hasBox = (el) => {
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const shown = (el) => rendered(el) && hasBox(el);

  // JS-only controls (a <div> with an addEventListener click handler) match nothing
  // in INTERACTIVE, but nearly always set cursor: pointer. Cursor is inherited, so
  // only the element where it starts counts, and only outside and around no other controls.
  const pointerRoot = (el) => {
    if (!(el instanceof HTMLElement) || el.tagName === "BODY" || (el.tagName === "LABEL" && el.control)) return false;
    if (getComputedStyle(el).cursor !== "pointer" || el.querySelector(INTERACTIVE)) return false;
    const p = parentOf(el);
    return !(p instanceof Element) || (getComputedStyle(p).cursor !== "pointer" && !inControl(p));
  };

  // A checkbox or radio hidden behind a styled switch: the ref goes to what the user
  // actually clicks, its visible label or else the nearest visible ancestor.
  const standInFor = (el) => {
    if (el.tagName !== "INPUT" || (el.type !== "checkbox" && el.type !== "radio") || shown(el)) return null;
    const label = [...el.labels].find(shown);
    if (label) return label;
    for (let p = parentOf(el); p && p !== document.body && rendered(p); p = parentOf(p)) if (hasBox(p)) return p;
    return null;
  };

  // Mark every ancestor of something interesting, so containers without
  // interactive content can be emitted as a single text line.
  const hasInner = new Set();
  const notes = new Set();
  const hasNote = new Set();  // ancestors of notes
  const pointy = new Set();
  const standIn = new Map();
  // A combobox's popup is often rendered at the end of <body>; it's shown under its combobox.
  const popupOwner = new Map();
  const popupsOf = new Map();
  const roots = [document];
  for (let i = 0; i < roots.length; i++) {
    for (const el of roots[i].querySelectorAll("*")) {
      if (el.shadowRoot) roots.push(el.shadowRoot);
      if (el.getAttribute("role") === "combobox") {
        const ids = `${el.getAttribute("aria-controls") || ""} ${el.getAttribute("aria-owns") || ""}`;
        for (const id of ids.split(/\s+/).filter(Boolean)) {
          const p = el.getRootNode().getElementById?.(id);
          if (!p || p.contains(el) || el.contains(p) || popupOwner.has(p)) continue;
          if (!p.matches(LISTS + ",[role=dialog]") && !p.querySelector("[role=option]")) continue;  // not a popup, e.g. a results region
          popupOwner.set(p, el);
          popupsOf.set(el, [...(popupsOf.get(el) || []), p]);
        }
      }
      let interesting = el.shadowRoot || el.tagName === "IFRAME" || el.tagName === "FRAME";
      if (el.matches(INTERACTIVE) && isNote(el)) {
        // Not a reason to split the text around it into lines: it's left out, or listed after that text.
        notes.add(el);
        for (let p = parentOf(el); p && !hasNote.has(p); p = parentOf(p)) hasNote.add(p);
        continue;
      }
      if (el.matches(INTERACTIVE)) {
        interesting = true;
        const s = standInFor(el);
        if (s) standIn.set(el, s);
      } else if (pointerRoot(el)) {
        interesting = true;
        pointy.add(el);
      }
      if (!interesting) continue;
      for (let p = parentOf(el); p && !hasInner.has(p); p = parentOf(p)) hasInner.add(p);
    }
  }
  // What holds a note and nothing else, like the <sup> around [1], goes with it. Wrapped in brackets
  // of its own text, [<a>1</a>], it's the same note.
  const bare = (el) => el.innerText.replace(/[\s[\]]/g, "");
  const wraps = new Set();
  for (const n of notes) {
    const t = bare(n);
    for (let p = parentOf(n); p instanceof HTMLElement && p !== document.body && !hasInner.has(p); p = parentOf(p)) {
      if (!(p.matches(NOTE_WRAPS) || (t && bare(p) === t))) break;
      wraps.add(p);
    }
  }
  const notesIn = (el) => notes.has(el) ? [el] : [...el.querySelectorAll("*")].filter((n) => notes.has(n));
  // A switch's styled wrapper is reported as the checkbox it stands in for.
  for (const s of standIn.values()) pointy.delete(s);
  const isControl = (el) => el.matches(INTERACTIVE) || pointy.has(el);

  const role = (el) => {
    const r = el.getAttribute("role");
    if (r) return r;
    switch (el.tagName) {
      case "A": return "link";
      case "BUTTON": case "SUMMARY": return "button";
      case "SELECT": return "select";
      case "TEXTAREA": return "textbox";
      case "INPUT": return INPUT_ROLES[el.type] || "textbox";
    }
    return el.isContentEditable ? "textbox" : "clickable";
  };

  const name = (el, standIn) => {
    let n = el.getAttribute("aria-label");
    const ids = !n && el.getAttribute("aria-labelledby");
    if (ids) n = ids.split(/\s+/).map((id) => el.getRootNode().getElementById?.(id)?.textContent || "").join(" ");
    if (!n && el.labels?.length) n = [...el.labels].map((l) => l.innerText.trim()).find(Boolean);
    if (!n && ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName)) {
      n = el.placeholder || el.title || (["submit", "button", "reset"].includes(el.type) ? el.value : "") || el.alt;
    }
    // An editable field's text is its value (maybe what was typed), and a list's is its options.
    if (!n && !el.isContentEditable && !el.matches(LISTS)) {
      n = el.innerText || el.title || el.querySelector?.("img[alt]")?.alt || standIn?.innerText || "";
    }
    return clip(n, 80);
  };
  const sectionName = (el) => {
    const ids = el.getAttribute("aria-labelledby");
    return el.getAttribute("aria-label") ||
      (ids ? ids.split(/\s+/).map((id) => el.getRootNode().getElementById?.(id)?.textContent || "").join(" ") : "");
  };
  const ident = (el, standIn) => {
    const n = name(el, standIn);
    return role(el) + (n ? " " + q(n) : "");
  };

  // What a combobox input shows beside it once chosen, while its own value is empty (react-select, as on
  // Greenhouse): the text of the field around it, up to 3 levels and while it holds no other control,
  // leaving out a placeholder. browser.py's BESIDE_JS is the same.
  const beside = (el) => {
    let field = null;
    for (let p = el.parentElement, i = 0; p && i < 3; p = p.parentElement, i++) {
      if (p.querySelectorAll("input:not([type=hidden]), select, textarea, button, [role=combobox]").length > 1) break;
      field = p;
    }
    const hint = el.getRootNode().getElementById?.(el.getAttribute("aria-describedby") || "");
    const parts = [], walker = field && document.createTreeWalker(field, NodeFilter.SHOW_TEXT);
    for (let t; walker && (t = walker.nextNode()); ) {
      const p = t.parentElement;
      if (!p.closest('[class*="placeholder" i]') && !hint?.contains(t) && p.checkVisibility()) parts.push(t.data);
    }
    const text = parts.join(" ").replace(/\s+/g, " ").trim();
    return text.length <= 100 ? text : "";
  };

  const describe = (el, standIn) => {
    const r = role(el);
    let line = r;
    const n = name(el, standIn);
    if (n) line += " " + q(n);
    if (r === "textbox" && el.tagName === "INPUT" && el.type !== "text") line += ` type=${el.type}`;
    if (el.tagName === "SELECT") {
      line += " value=" + q(clip(el.selectedOptions[0]?.text, 40));
    } else if ((r === "textbox" || r === "searchbox" || r === "combobox") && el.value) {
      line += " value=" + (el.type === "password" ? '"•••"' : q(clip(el.value, 60)));
    } else if ((el.isContentEditable || (r === "combobox" && !("value" in el))) && el.innerText.trim() &&
        n !== clip(el.innerText, 80)) {
      line += " value=" + q(clip(el.innerText, 60));
    } else if (r === "combobox" && el.tagName === "INPUT") {
      const shown = beside(el);
      if (shown && shown !== n) line += " value=" + q(clip(shown, 60));
    }
    const ariaChecked = el.getAttribute("aria-checked");
    if (el.indeterminate || ariaChecked === "mixed") line += " mixed";
    else if (el.checked || ariaChecked === "true") line += " checked";
    else if (TOGGLE_ROLES.has(r)) line += " unchecked";
    if (el.getAttribute("aria-selected") === "true") line += " selected";
    const exp = el.getAttribute("aria-expanded");
    if (exp) line += exp === "true" ? " expanded" : " collapsed";
    if (el.disabled || el.getAttribute("aria-disabled") === "true") line += " disabled";
    if (el.tagName === "A" && el.href && !el.href.startsWith("javascript:")) {
      try {
        const u = new URL(el.href);
        // A link within the page says where in it: every one would otherwise end in the page's own path.
        const short = u.hash && el.href.split("#")[0] === here ? u.hash
          : u.origin === location.origin ? u.pathname + u.search : u.host + u.pathname;
        line += " -> " + clip(short, 60);
      } catch {}
    }
    return line;
  };

  // Past maxItems, lines are only counted, so the note at the end can say how much is left
  // and which sections hold it. Counting stops at countTo lines, or budget ms after the first
  // floor lines: describing every line of a huge page takes seconds, and the first floor lines
  // are all a plain read_page needs.
  const out = [];
  const later = [];
  let total = 0;
  let truncated = false;  // stopped counting
  let deadline = Infinity;
  const emit = (depth, line, node = null, frame = null, key = null, size = 0, text = null, note = false) => {
    if (total >= Math.max(countTo || 0, maxItems) || performance.now() > deadline) { truncated = true; return false; }
    if (++total === (floor || maxItems)) deadline = performance.now() + (budget || 0);
    if (out.length < maxItems) out.push([depth, line, node, frame, key, size, text, note]);
    return true;
  };
  const emitText = (depth, t, full) => emit(depth, q(t), null, null, null, 0, search ? clip(full, SEARCH_CHARS) : null);
  // Notes are lines only in a search, after the text they're in.
  let noted = 0;
  const emitNotes = (els, depth) => {
    if (!search) return;
    for (const n of els) {
      if (rendered(n) && hasBox(n) && emit(depth, describe(n), n, null, ident(n), 0, null, true)) noted++;
    }
  };

  // list -> [options shown, options left out, depth]
  const lists = new Map();
  const leaveOut = (el, depth) => {
    const r = role(el);
    if (r !== "option" && r !== "treeitem") return false;
    const list = parentOf(el)?.closest?.(LISTS) || parentOf(el);
    const n = lists.get(list) || [0, 0, depth];
    lists.set(list, n);
    if (n[0] >= MAX_OPTIONS && el.getAttribute("aria-selected") !== "true") {
      n[1]++;
      return true;
    }
    n[0]++;
    return false;
  };
  const placed = new Set();  // combobox popups already shown
  let placing = null;  // the popup being walked under its combobox
  const place = (p, depth) => {
    if (placed.has(p)) return;
    placed.add(p);
    placing = p;
    walk(p, depth);
    placing = null;
  };

  const children = (el) => {
    if (el.shadowRoot) return [...el.shadowRoot.childNodes];
    if (el.tagName === "SLOT") {
      const assigned = el.assignedNodes({ flatten: true });
      return assigned.length ? assigned : [...el.childNodes];
    }
    return [...el.childNodes];
  };

  // named: the name of the control we're inside, whose text needn't be repeated.
  const walk = (node, depth, named = "") => {
    visit(node, depth, named);
    const n = lists.get(node);
    if (n?.[1]) {
      emit(n[2], `[${n[1]} more options; select picks one by name]`);
      n[1] = 0;
    }
  };
  const visit = (node, depth, named) => {
    if (truncated) return;
    if (node.nodeType === 3) {
      const t = clip(node.data, 100);
      const parent = node.parentElement;
      if (t.length > 1 && !named.includes(t) && !(parent && isControl(parent)) && !parent?.closest("label")?.control) {
        emitText(depth, t, node.data);
      }
      return;
    }
    if (node.nodeType !== 1) return;
    const el = node;
    if (SKIP.has(el.tagName) || el.getAttribute("aria-hidden") === "true") return;
    if (notes.has(el) || wraps.has(el)) {
      emitNotes(notesIn(el), depth);
      return;
    }
    if (popupOwner.has(el)) {
      if (el !== placing) return;  // shown under its combobox instead
      placing = null;
    }
    const s = standIn.get(el);
    if (s) {
      if (!s.matches(INTERACTIVE)) emit(depth, describe(el, s), s, null, ident(el, s));  // else it reports itself
      return;
    }
    if (!rendered(el)) return;

    if (el.tagName === "IFRAME" || el.tagName === "FRAME") {
      if (hasBox(el)) emit(depth, "frame " + q(clip(el.title || el.name || el.src, 60)), null, el.contentWindow);
      return;
    }
    if (isControl(el)) {
      if (leaveOut(el, depth)) return;
      if (hasBox(el)) emit(depth, describe(el), el, null, ident(el));
      // An option's inner controls (often a menuitem with the same text) are the option.
      if (hasInner.has(el) && role(el) !== "option") for (const c of children(el)) walk(c, depth + 1, name(el));
      for (const p of popupsOf.get(el) || []) place(p, depth + 1);
      return;
    }
    if (/^H[1-6]$/.test(el.tagName)) {
      const t = clip(el.innerText, 100);
      if (t) emit(depth, el.tagName.toLowerCase() + " " + q(t));
      if (hasInner.has(el)) for (const c of children(el)) walk(c, depth + 1, named);
      else if (hasNote.has(el)) emitNotes(notesIn(el), depth + 1);
      return;
    }
    if (el.tagName === "IMG") {
      const alt = clip(el.alt, 80);
      if (alt && el.width >= 24 && el.height >= 24) emit(depth, "img " + q(alt));
      return;
    }
    const roleAttr = el.getAttribute("role");
    const label = clip(sectionName(el), 40);
    // A named section or region is one too, unless it's short enough to be a single text line.
    const region = (el.tagName === "SECTION" || roleAttr === "region") && label &&
      (hasInner.has(el) || el.innerText.length > 200);
    if (LANDMARKS.has(el.tagName) || LANDMARK_ROLES.has(roleAttr) || region) {
      const line = (roleAttr || el.tagName.toLowerCase()) + (label ? " " + q(label) : "");
      const at = out.length, before = total, notesBefore = noted;
      if (!emit(depth, line, el, null, line)) return;
      for (const c of children(el)) walk(c, depth + 1, named);
      const size = total - before - 1 - (noted - notesBefore);  // as read_page would have it
      if (!size && !truncated) {  // drop empty landmarks
        if (at < out.length) out.splice(at, 1);  // a search's notes in it stay
        total--;
      } else if (at < out.length) out[at][5] = size;
      else if (size && later.length < MAX_LATER) later.push([depth, line, el, line, size, before]);
      return;
    }
    // Short containers without interactive content become one text line.
    if (el.tagName === "LABEL" && el.control) {
      // Its text is already the control's name; still walk it for nested controls.
      if (hasInner.has(el)) for (const c of children(el)) walk(c, depth, named);
      return;
    }
    // A slot's innerText is its fallback content, not what's slotted, so always walk it.
    // Notes inside stay in its text, e.g. "Zen is fast.[1]".
    const inner = el.tagName !== "SLOT" && !hasInner.has(el) && el.innerText;
    if (inner !== false && (el.children.length === 0 || inner.length <= 200)) {
      const t = clip(inner, 100);
      if (t.length > 1 && !named.includes(t)) emitText(depth, t, inner);
      if (hasNote.has(el)) emitNotes(notesIn(el), depth);
      return;
    }
    for (const c of children(el)) walk(c, depth, named);
  };

  walk(root || document.body || document.documentElement, 0);
  for (const p of popupOwner.keys()) if (!root || root.contains(p)) place(p, 0);  // popups whose combobox isn't shown
  return [out, total, later, truncated];
}
