"""Ref table, BiDi value unwrapping and read_page rendering."""

import re

from zenpilot import tree
from zenpilot.tree import Item, Ref, Refs, mark_unique, render, text_matches, unwrap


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
    items = [Item(0, f'"{i}' + "x" * 50 + '"', "c") for i in range(5)] + [Item(0, 'button "B"', "c", "n1")]
    out = render(items, Refs(), "t1")
    # From the end, only as many as it takes: the text at the top says what the page is about.
    assert out.splitlines() == [
        *(f'"{i}' + "x" * 50 + '"' for i in range(2)),
        'r1 button "B"',
        "[later plain text omitted to fit; use get_text to read it]",
    ]
    items.insert(0, Item(0, 'button "A"', "c", "n0", size=0))
    items[1:1] = [Item(0, 'button "' + "y" * 60 + '"', "c", f"y{i}") for i in range(2)]
    out = render(items, Refs(), "t1")
    assert "xxxx" not in out and 'button "B"' in out
    assert out.endswith("\n[plain text omitted to fit; use get_text to read it]")  # all of it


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
    assert src.endswith("}") and "(maxItems, root, countTo, budget, floor, search) =>" in src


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


def test_text_matches_say_the_heading_and_section_they_are_in():
    items = [
        Item(0, 'h1 "Zen"', "c"),
        Item(0, '"Zen is a browser."', "c"),  # in no section
        section(0, "main", 6, "m"),
        Item(1, 'h2 "History of the browser, from its first release to the version shipped today"', "c"),
        section(1, 'region "Forks"', 2, "f"),
        Item(2, '"A browser fork."', "c"),
        Item(2, 'link "[1]" -> #cite_note-1', "c", "n1", 'link "[1]"', note=True),  # a note isn't text
        Item(1, '"Most  BROWSER users"', "c"),  # past the region: in main again
        Item(1, 'button "Browser settings"', "c", "b"),  # a control isn't text
        Item(0, '"Footer"', "c"),
    ]
    found, count = text_matches(items, "  browser ")
    assert count == 4
    lines = [(it.line, it.under, it.within and it.within.line) for it in found]
    under = "History of the browser, from its first release to the versi…"  # capped
    assert lines == [
        ('text "Zen is a browser."', "Zen", None),
        ('h2 "History of the browser, from its first release to the version shipped today"', "", "main"),
        ('text "A browser fork."', under, 'region "Forks"'),
        ('text "Most  BROWSER users"', under, "main"),
    ]
    assert text_matches(items, "") == ([], 0)


def test_a_long_text_match_shows_the_part_around_the_query():
    long = "word " * 60 + "needle " + "word " * 60
    found, _ = text_matches([Item(0, '"' + long[:99] + '…"', "c", text=long.strip())], "NEEDLE")
    snippet = found[0].line.removeprefix('text "').removesuffix('"')
    assert snippet.startswith("…") and snippet.endswith("word…") and 25 < snippet.index("needle") < 40
    assert len(snippet) <= tree.SNIPPET_CHARS + 2


def test_render_gives_a_text_matchs_section_one_ref():
    refs = Refs()
    main = section(0, "main", 3, "m")
    items = [
        Item(0, 'button "Go"', "c", "g"),
        Item(0, 'text "one"', "c", under="Intro", within=main),
        Item(0, 'text "two"', "c", within=main),
        Item(0, 'text "three"', "c", under='Say "hi"'),
    ]
    out = render(items, refs, "t1", matches=True)
    assert out.splitlines() == [
        'r1 button "Go"',
        'text "one" — under "Intro", in r2 main',
        'text "two" — in r2 main',
        'text "three" — under "Say \\"hi\\""',
    ]
    assert refs.get("r2").shared_id == "m"
