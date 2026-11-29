"""Ref table and rendering for read_page."""

import itertools
from collections import Counter
from dataclasses import dataclass
from importlib.resources import files

WALKER_JS = (files("zenpilot") / "walker.js").read_text()
MAX_ITEMS = 600  # per frame, enforced in the page
COUNT_TO = MAX_ITEMS * 20  # lines counted past MAX_ITEMS, to say how much a cut outline left out
# How long the walker goes on past MAX_ITEMS lines: counting, for read_page's note on a cut
# outline, or searching, for find. Each line costs about as much as a shown one.
COUNT_MS = 300
FIND_MS = 2000
MAX_CHARS = 12_000  # whole output
MAX_SECTIONS = 4  # suggested in the note on a cut outline


def unwrap(v: dict):
    """Convert a BiDi RemoteValue into plain Python.

    Nodes become {"sharedId": ...} and windows become {"context": ...}.
    """
    t = v["type"]
    if t in ("string", "boolean"):
        return v["value"]
    if t == "number":
        return v["value"] if isinstance(v["value"], (int, float)) else None  # NaN, Infinity
    if t in ("null", "undefined"):
        return None
    if t == "array":
        return [unwrap(x) for x in v.get("value", [])]
    if t == "object":
        return {k if isinstance(k, str) else str(unwrap(k)): unwrap(x) for k, x in v.get("value", [])}
    if t == "node":
        return {"sharedId": v["sharedId"]}
    if t == "window":
        return {"context": v["value"]["context"]}
    return None


@dataclass(frozen=True)
class Ref:
    tab: str
    context: str
    shared_id: str
    key: str = ""  # role and name, e.g. 'button "Apply"'
    # The page it was read on, set when it's in the top frame and no other control there has
    # the same key: then it can be found again after a re-render or a reconnect.
    url: str = ""
    session: int = 0  # BiDi session whose node ids these are


class Refs:
    """Maps short refs (r1, r2, ...) to nodes.

    The counter never resets, so a ref from an old read_page can't silently
    point at a different element; it's simply unknown.
    """

    def __init__(self):
        self._counter = itertools.count(1)
        self._refs: dict[str, Ref] = {}

    def add(self, ref: Ref) -> str:
        key = f"r{next(self._counter)}"
        self._refs[key] = ref
        return key

    def get(self, key: str) -> Ref | None:
        return self._refs.get(key.strip().lower())

    def replace(self, key: str, ref: Ref) -> None:
        self._refs[key.strip().lower()] = ref

    def drop_tab(self, tab: str) -> None:
        self._refs = {k: r for k, r in self._refs.items() if r.tab != tab}

    def clear(self) -> None:
        self._refs.clear()


@dataclass
class Item:
    depth: int
    line: str
    context: str
    shared_id: str | None = None
    key: str | None = None
    unique: bool = False  # no other control in its frame has this key
    size: int = 0  # a section's (main, nav, a named region...) lines; 0 for other lines


def mark_unique(items: list[Item], context: str) -> None:
    keys = Counter(it.key for it in items if it.key and it.context == context)
    for it in items:
        it.unique = it.context == context and keys[it.key] == 1


def render(
    items: list[Item],
    refs: Refs,
    tab: str,
    truncated: bool = False,
    url: str = "",
    session: int = 0,
    total: int = 0,
    later: list[tuple[int, Item]] = (),
    matches: bool = False,
    stopped: bool = False,
) -> str:
    """Format items as an indented outline, assigning refs to interactive nodes and sections.

    Over budget, plain text lines go first (get_text covers prose), then the tail. truncated means
    the page had more lines than items: total of them, with later the sections that start past
    them, as (line number in their frame, section). stopped means the walker didn't reach the
    page's end, so total is only a lower bound. A cut outline ends with a note naming sections
    to read next; matches marks find's results, which get a note of their own.
    """
    # Line numbers in each frame, as the walker counts them, to tell which sections nest.
    starts, seen = {}, Counter()
    for it in items:
        starts[id(it)] = seen[it.context]
        seen[it.context] += 1
    notes = []
    known = len(items)
    if sum(len(it.line) + 2 * it.depth + 8 for it in items) > MAX_CHARS:
        items = [it for it in items if it.shared_id or not it.line.startswith('"')]
        if len(items) < known:
            notes.append("[plain text omitted to fit; use get_text to read it]")

    def add(it: Item) -> str:
        return refs.add(Ref(tab, it.context, it.shared_id, it.key or "", url if it.unique else "", session))

    lines, size, keys = [], 0, {}
    for i, it in enumerate(items):
        line = "  " * it.depth + it.line
        if size + len(line) + 8 > MAX_CHARS:
            break
        if it.shared_id:
            keys[i] = add(it)
            line = "  " * it.depth + keys[i] + " " + it.line
        lines.append(line)
        size += len(line) + 1
    if len(lines) < len(items) or truncated:
        if matches:
            notes.append(_find_note(len(lines), len(items), total))
        else:
            sections = _sections(items, len(lines), truncated, [starts[id(it)] for it in items], later)
            picked = [f"read_page(ref={keys[i] if i in keys else add(it)}) {it.line}" for i, it in sections]
            # Where the walker stopped counting, or without a count, all that's known is "more".
            more = stopped or (truncated and total <= known)
            notes.append(_cut_note(len(lines), f"{max(total, known)}{'+' if more else ''}", picked))
    return "\n".join(lines + notes) if lines else "[no visible content]"


def _sections(items: list[Item], shown: int, truncated: bool, starts: list[int], later) -> list[tuple[int, Item]]:
    """A few sections that would show the most of what a cut outline left out, as (index, section).

    Index is the section's place in items, or past them for one that starts past them.
    """
    room = max(shown, 1)  # about how many lines one read_page shows
    found = []  # (new lines it would show, lines not shown, index, section, start)
    for i, it in enumerate(items):
        if not (it.size and it.shared_id):
            continue
        end = next((j for j in range(i + 1, len(items)) if items[j].depth <= it.depth), len(items))
        if end <= shown and not (end == len(items) and truncated):
            continue  # shown in full
        done = max(0, shown - i - 1)  # of its lines, those shown already
        found.append((min(it.size, room - 1) - done, it.size - done, i, it, starts[i]))
    for start, it in sorted(later, key=lambda x: x[0]):
        found.append((min(it.size, room - 1), it.size, len(items) + len(found), it, start))
    picked = []
    # Most new lines first. Reading a section again that was mostly shown helps only once it
    # shows at least a quarter of a read's worth more, or all of the rest of it.
    for new, left, i, it, start in sorted(found, key=lambda x: -x[0]):
        if new <= 0 or new < min(left, room // 4) or len(picked) == MAX_SECTIONS:
            continue
        end = start + it.size + 1
        if any(p.context == it.context and s < end and start < s + p.size + 1 for _, p, s in picked):
            continue  # it holds, or is inside, one picked already
        picked.append((i, it, start))
    return [(i, it) for i, it, _ in sorted(picked, key=lambda x: x[0])]


def _cut_note(shown: int, total: str, sections: list[str]) -> str:
    if sections:
        more = f'read one section: {", ".join(sections)}, or use find("…")'
    else:
        more = 'use find("…") for a control, or get_text for the text'
    return f"[cut after {shown} of {total} lines. To see more, {more}]"


def _find_note(shown: int, matches: int, searched: int) -> str:
    # Where a match is isn't part of what's searched, so a longer query can't narrow by it.
    if shown < matches:
        more = "use more of the control's name, or read one section with read_page(ref=…)"
        return f"[cut after {shown} of {matches} matches. To narrow, {more}]"
    more = "read one section with read_page(ref=…)"
    return f"[only the first {searched} lines of the page were searched. To look further, {more}]"
