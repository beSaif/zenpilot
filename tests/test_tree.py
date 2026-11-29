"""Ref table, BiDi value unwrapping and read_page rendering."""

import re

from zenpilot import tree
from zenpilot.tree import Item, Ref, Refs, mark_unique, render, unwrap


def test_unwrap_values():
    v = {
        "type": "array",
        "value": [
            {"type": "number", "value": 2},
            {"type": "string", "value": "x"},
            {"type": "null"},
            {"type": "node", "sharedId": "abc", "value": {"nodeType": 1}},
            {"type": "window", "value": {"context": "ctx-1"}},
            {"type": "object", "value": [["k", {"type": "boolean", "value": True}]]},
            {"type": "number", "value": "NaN"},
        ],
    }
    assert unwrap(v) == [2, "x", None, {"sharedId": "abc"}, {"context": "ctx-1"}, {"k": True}, None]


def test_refs_never_reuse_numbers():
    refs = Refs()
    a = refs.add(Ref("t1", "c", "n1"))
    refs.drop_tab("t1")
    b = refs.add(Ref("t1", "c", "n2"))
    assert (a, b) == ("r1", "r2")
    assert refs.get("r1") is None
    assert refs.get(" R2 ") == Ref("t1", "c", "n2")


def test_drop_tab_keeps_other_tabs():
    refs = Refs()
    refs.add(Ref("t1", "c1", "n1"))
    keep = refs.add(Ref("t2", "c2", "n2"))
    refs.drop_tab("t1")
    assert refs.get("r1") is None and refs.get(keep)


def test_render_indents_and_assigns_refs():
    refs = Refs()
    items = [
        Item(0, "nav", "top"),
        Item(1, 'link "Home" -> /', "top", "n1"),
        Item(0, 'frame "Login"', "top"),
        Item(1, 'button "Go"', "frame-ctx", "n2"),
    ]
    out = render(items, refs, "t1")
    assert out == 'nav\n  r1 link "Home" -> /\nframe "Login"\n  r2 button "Go"'
    assert refs.get("r2") == Ref("t1", "frame-ctx", "n2")


def test_render_empty():
    assert render([], Refs(), "t1") == "[no visible content]"


def test_render_drops_text_before_refs_when_over_budget(monkeypatch):
    monkeypatch.setattr(tree, "MAX_CHARS", 200)
    items = [Item(0, '"' + "x" * 50 + '"', "c") for _ in range(5)] + [Item(0, 'button "B"', "c", "n1")]
    out = render(items, Refs(), "t1")
    assert "r1 button" in out
    assert "xxxx" not in out
    assert "use get_text" in out


def test_render_truncates_tail(monkeypatch):
    monkeypatch.setattr(tree, "MAX_CHARS", 100)
    refs = Refs()
    items = [Item(0, f'button "{i}"', "c", f"n{i}") for i in range(50)]
    out = render(items, refs, "t1")
    assert len(out) < 220
    shown = out.count(" button ")
    assert out.endswith(
        f'[cut after {shown} of 50 lines. To see more, use find("…") for a control, or get_text for the text]'
    )
    assert "plain text omitted" not in out  # there was none
    # Refs are only assigned to lines that were actually shown.
    assert refs.get(f"r{shown}") and refs.get(f"r{shown + 1}") is None


def test_render_passes_through_page_truncation():
    out = render([Item(0, 'button "a"', "c", "n")], Refs(), "t1", truncated=True)
    assert out.endswith('[cut after 1 of 1+ lines. To see more, use find("…") for a control, or get_text for the text]')
    out = render([Item(0, 'button "a"', "c", "n")], Refs(), "t1", truncated=True, total=980)
    assert "[cut after 1 of 980 lines." in out
    # The walker stopped counting there, at COUNT_TO lines or when its time ran out.
    out = render([Item(0, 'button "a"', "c", "n")], Refs(), "t1", truncated=True, total=3250, stopped=True)
    assert "[cut after 1 of 3250+ lines." in out


def section(depth, line, size, node):
    return Item(depth, line, "c", node, line, size=size)


def shop(products=40):
    """header > nav, main > (products list, region "Reviews"), aside "Filters", footer."""
    items = [section(0, "header", 2, "h"), section(1, 'nav "Main"', 1, "nav"), Item(2, 'link "Home"', "c", "l")]
    items += [section(0, "main", products + 4, "m"), Item(1, 'h1 "Mugs"', "c")]
    items += [Item(1, f'button "Add to cart {i}"', "c", f"p{i}") for i in range(products)]
    items += [section(1, 'region "Reviews"', 2, "rv"), Item(2, 'button "Helpful"', "c", "hp")]
    items += [Item(2, '"Great mug"', "c")]
    items += [section(0, 'aside "Filters"', 3, "f")] + [Item(1, f'checkbox "{c}"', "c", f"c{c}") for c in "RGB"]
    items += [section(0, "footer", 1, "ft"), Item(1, '"Footer text"', "c")]
    return items


def test_sections_get_refs_and_fit_on_one_line():
    refs = Refs()
    out = render(shop(2), refs, "t1")
    assert out.startswith('r1 header\n  r2 nav "Main"\n    r3 link "Home"\nr4 main\n')
    assert '  r7 region "Reviews"\n' in out and 'r9 aside "Filters"' in out and "r13 footer" in out
    assert refs.get("r9").key == 'aside "Filters"'  # found again by role and name, like a control
    assert "cut after" not in out


def shown(out: str) -> tuple[int, int]:
    """How many outline lines out shows, and its last ref's number."""
    lines = [line for line in out.splitlines() if not line.startswith("[")]
    return len(lines), max(int(n) for n in re.findall(r"\br(\d+) ", "\n".join(lines)))


def test_a_cut_outline_names_the_sections_that_show_what_was_left_out(monkeypatch):
    monkeypatch.setattr(tree, "MAX_CHARS", 400)
    refs = Refs()
    items = shop()
    out = render(items, refs, "t1")
    n, last = shown(out)
    note = out.splitlines()[-1]
    # main started near the top, so reading it again would show little more; the rest would.
    assert note == (
        f"[cut after {n} of {len(items)} lines. To see more, read one section: "
        f'read_page(ref=r{last + 1}) region "Reviews", read_page(ref=r{last + 2}) aside "Filters", '
        f'read_page(ref=r{last + 3}) footer, or use find("…")]'
    )
    # Refs for sections that weren't shown work like any other.
    assert refs.get(f"r{last + 2}").shared_id == "f"


def test_a_partly_shown_section_is_named_when_reading_it_shows_much_more(monkeypatch):
    monkeypatch.setattr(tree, "MAX_CHARS", 400)
    items = [Item(0, f'button "Top {i}"', "c", f"t{i}") for i in range(10)] + shop()[3:]
    out = render(items, Refs(), "t1")
    note = out.splitlines()[-1]
    # main starts 10 lines down: reading it shows those 10 more of its lines.
    assert "read_page(ref=r11) main" in note  # its ref from the outline above
    assert 'region "Reviews"' not in note  # inside main, picked already


def test_sections_past_the_walkers_cut_are_named_too(monkeypatch):
    monkeypatch.setattr(tree, "MAX_CHARS", 400)
    refs = Refs()
    items = [section(0, "main", 900, "m")] + [Item(1, f'button "Add {i}"', "c", f"p{i}") for i in range(599)]
    later = [(950, section(0, "footer", 3, "ft")), (902, section(0, 'aside "Filters"', 40, "f"))]
    out = render(items, refs, "t1", truncated=True, total=954, later=later)
    n, last = shown(out)
    assert out.splitlines()[-1] == (
        f'[cut after {n} of 954 lines. To see more, read one section: read_page(ref=r{last + 1}) aside "Filters", '
        f'read_page(ref=r{last + 2}) footer, or use find("…")]'
    )
    assert refs.get(f"r{last + 2}").key == "footer"


def test_reading_one_section_doesnt_name_itself():
    items = [section(0, "main", 900, "m")] + [Item(1, f'button "Add {i}"', "c", f"p{i}") for i in range(599)]
    out = render(items, Refs(), "t1", truncated=True, total=900)
    assert "read_page(ref=" not in out and "[cut after" in out


def test_find_matches_get_a_note_of_their_own(monkeypatch):
    monkeypatch.setattr(tree, "MAX_CHARS", 100)
    items = [Item(0, f'button "Add {i}"', "c", f"p{i}") for i in range(20)]
    out = render(items, Refs(), "t1", matches=True)
    assert out.endswith(
        f"[cut after {shown(out)[0]} of 20 matches. To narrow, use more of the control's name, "
        "or read one section with read_page(ref=…)]"
    )
    out = render(items[:1], Refs(), "t1", truncated=True, total=4100, matches=True)
    assert out.endswith(
        "[only the first 4100 lines of the page were searched. To look further, read one section with read_page(ref=…)]"
    )


def test_walker_js_is_a_bare_function_expression():
    # Firefox wraps functionDeclaration in parentheses; a trailing ';' breaks it.
    src = tree.WALKER_JS.strip()
    assert src.endswith("}") and "(maxItems, root, countTo, budget, floor) =>" in src


def test_only_unique_top_frame_refs_can_be_found_again():
    refs = Refs()
    items = [
        Item(0, 'button "Apply"', "top", "n1", 'button "Apply"'),
        Item(0, 'button "Delete"', "top", "n2", 'button "Delete"'),
        Item(0, 'button "Delete"', "top", "n3", 'button "Delete"'),
        Item(1, 'button "Apply"', "frame", "n4", 'button "Apply"'),
    ]
    mark_unique(items, "top")
    render(items, refs, "t1", url="https://x.com/", session=3)
    assert refs.get("r1") == Ref("t1", "top", "n1", 'button "Apply"', "https://x.com/", 3)
    assert [refs.get(f"r{i}").url for i in (2, 3, 4)] == ["", "", ""]
    assert refs.get("r4").key == 'button "Apply"'  # still named, for the audit log
