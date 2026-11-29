"""Tab ids and refs across reconnects, with getTree and the page walker faked."""

import asyncio

import pytest

from zenpilot.bidi import BiDiError
from zenpilot.browser import DIALOG_CHARS, NETWORK_LIMIT, Browser, BrowserError, BrowserTimeout
from zenpilot.tree import Item, Ref


def ctx(context, url):
    return {"context": context, "url": url, "clientWindow": "w1"}


class FakeBrowser(Browser):
    """Answers getTree from self.contexts and walks pages from self.pages (context -> items)."""

    def __init__(self, contexts):
        super().__init__()
        self.contexts = contexts
        self.pages: dict[str, list[Item]] = {}
        self._new_session(9222)

    def reconnect(self, contexts):
        self._new_session(9222)  # what connect() does before the new session starts
        self.contexts = contexts

    async def call(self, method, params=None, timeout=30):
        assert method == "browsingContext.getTree"
        contexts = [c for c in self.contexts if c["context"] == params.get("root", c["context"])]
        return {"contexts": contexts}

    async def _walk(self, context):
        return [(it, None) for it in self.pages.get(context, [])], False


async def ids(b):
    return {t["context"]: t["id"] for t in await b.tabs(probe=False)}


async def test_tab_ids_survive_a_reconnect():
    b = FakeBrowser([ctx("a", "https://mail.example.com/inbox"), ctx("b", "https://jobs.example.org/apply")])
    before = await ids(b)
    assert before == {"a": "t1", "b": "t2"}
    # Zen gives every tab a new context id in a new session; the mail tab moved on meanwhile.
    b.reconnect(
        [
            ctx("a2", "https://mail.example.com/thread/9"),
            ctx("b2", "https://jobs.example.org/apply"),
            ctx("c", "about:blank"),
        ]
    )
    assert await ids(b) == {"a2": "t1", "b2": "t2", "c": "t3"}
    assert (await b.tab("t2"))["context"] == "b2"


async def test_same_url_tabs_keep_their_order():
    b = FakeBrowser([ctx("a", "https://x.com/"), ctx("b", "https://x.com/")])
    await ids(b)
    b.reconnect([ctx("a2", "https://x.com/"), ctx("b2", "https://x.com/")])
    assert await ids(b) == {"a2": "t1", "b2": "t2"}


async def test_closed_tabs_ids_are_not_reused():
    b = FakeBrowser([ctx("a", "https://x.com/"), ctx("b", "https://y.com/")])
    await ids(b)
    b.reconnect([ctx("b2", "https://y.com/"), ctx("n", "https://z.com/")])
    assert await ids(b) == {"b2": "t2", "n": "t3"}
    with pytest.raises(BrowserError, match="Unknown tab id 't1'"):
        await b.tab("t1")


async def test_another_zenpilot_process_sees_the_same_ids():
    first = FakeBrowser([ctx("a", "https://x.com/"), ctx("b", "https://y.com/")])
    await ids(first)
    # A resumed Claude Code session is a new process, with a new BiDi session.
    second = FakeBrowser([ctx("a2", "https://x.com/"), ctx("b2", "https://y.com/"), ctx("c", "https://z.com/")])
    assert await ids(second) == {"a2": "t1", "b2": "t2", "c": "t3"}
    first.reconnect(second.contexts)
    assert await ids(first) == {"a2": "t1", "b2": "t2", "c": "t3"}  # and the first sees the second's new tab


def page(context, *keys):
    return [Item(0, k, context, f"node-{context}-{i}", k) for i, k in enumerate(keys)]


async def test_refs_are_found_again_after_a_reconnect():
    url = "https://jobs.example.org/apply"
    b = FakeBrowser([ctx("a", url)])
    await ids(b)
    apply = b.refs.add(Ref("t1", "a", "old-node", 'button "Apply"', url, b._session))
    b.reconnect([ctx("a2", url + "#form")])
    b.pages["a2"] = page("a2", 'textbox "Name"', 'button "Apply"')

    async def check(key, ref):
        return ref.shared_id

    ref, node, note = await b._target(apply, check)
    assert node == "node-a2-1" and ref.context == "a2"
    assert note == f' ({apply} was found again as button "Apply")'
    assert b.refs.get(apply) == ref  # and it stays fixed


@pytest.mark.parametrize(
    "keys, url, ref_url",
    [
        (['button "Delete"', 'button "Delete"'], "https://x.com/", "https://x.com/"),  # which one?
        (['button "Apply"'], "https://x.com/next-step", "https://x.com/"),  # another page
        (['button "Apply"'], "https://x.com/", ""),  # was in a frame, or not unique when read
    ],
)
async def test_refs_are_not_guessed(keys, url, ref_url):
    b = FakeBrowser([ctx("a", url)])
    await ids(b)
    key = b.refs.add(Ref("t1", "a", "old-node", keys[0], ref_url, b._session - 1))
    b.pages["a"] = page("a", *keys)
    with pytest.raises(BrowserError, match="can't be found again"):
        await b._target(key, lambda k, r: None)


async def test_no_window_is_explained():
    b = FakeBrowser([])  # Zen still runs, but its last window was closed
    with pytest.raises(BrowserError, match="no open window"):
        await b.tab(None)

    async def create_fails(method, params=None, timeout=30):
        message = """TypeError: can't access property "selectedTab", lazy.TabManager.getTabBrowser(...) is null"""
        raise BiDiError("unknown error", message)

    b.call = create_fails
    with pytest.raises(BrowserError, match="Ask the user to open a Zen window"):
        await b.new_tab()


async def test_actions_report_what_changed_on_the_page():
    b = FakeBrowser([ctx("a", "https://shop.example.com/cart")])
    await ids(b)
    b.pages["a"] = [Item(0, 'button "Pay"', "a", "n1", 'button "Pay"'), Item(0, '"Loading…"', "a")]
    await b.read_page(await b.tab("t1"), lambda url: None)
    ref = b.refs.get("r1")
    b.pages["a"] = [
        Item(0, 'button "Pay"', "a", "n1", 'button "Pay"'),
        Item(0, "dialog", "a"),
        Item(1, 'button "Confirm"', "a", "n2", 'button "Confirm"'),
    ]
    out = await b._changes(ref)
    assert "+ dialog" in out and '+ in dialog: r2 button "Confirm"' in out and '- "Loading…"' in out
    assert 'button "Pay"' not in out.split("Page changes:")[1]  # unchanged lines are left out
    assert b.refs.get("r2").url == "https://shop.example.com/cart"  # unique, so it can be found again
    assert "didn't change" in await b._changes(ref)  # compared with the latest walk, not read_page's


async def changes_after(before: list[Item], after: list[Item]) -> str:
    b = FakeBrowser([ctx("a", "https://shop.example.com/cart")])
    await ids(b)
    b.pages["a"] = before
    await b.read_page(await b.tab("t1"), lambda url: None)
    b.pages["a"] = after
    return await b._changes(Ref("t1", "a", ""))


async def test_changes_name_the_dialog_or_form_an_added_line_is_in():
    before = [Item(0, 'button "Delete"', "a", "n1", 'button "Delete"')] * 3
    after = [
        *before,
        Item(0, 'form "Shipping"', "a"),
        Item(1, 'textbox "Street"', "a", "n2", 'textbox "Street"'),
        Item(1, "dialog", "a"),  # unnamed: its heading names it, and it wins over the form around it
        Item(2, 'h2 "Delete this item?"', "a"),
        Item(2, 'button "OK"', "a", "n3", 'button "OK"'),
        Item(1, '"Saved"', "a"),  # back in the form
        Item(0, "form", "a"),  # unnamed, no heading: no prefix
        Item(1, 'button "Go"', "a", "n4", 'button "Go"'),
        Item(0, 'alertdialog "' + "x" * 60 + '"', "a"),
        Item(1, 'button "Close"', "a", "n5", 'button "Close"'),
    ]
    out = (await changes_after(before, after)).split("Page changes:\n")[1]
    assert '+ in form "Shipping": r4 textbox "Street"' in out
    assert '+ in dialog "Delete this item?": h2 "Delete this item?"' in out
    assert '+ in dialog "Delete this item?": r5 button "OK"' in out
    assert '+ in form "Shipping": "Saved"' in out
    assert '+ r6 button "Go"' in out
    assert '+ in alertdialog "' + "x" * 40 + '\u2026": r7 button "Close"' in out  # the page names it: capped


async def test_many_removed_lines_become_a_count_and_added_ones_are_capped():
    from zenpilot.browser import MAX_ADDED, MAX_REMOVED

    before = [Item(0, f'"Step one, line {i}"', "a") for i in range(MAX_REMOVED + 5)]
    after = [Item(0, f'button "Option {i}"', "a", f"n{i}", f'button "Option {i}"') for i in range(MAX_ADDED + 7)]
    out = await changes_after(before, after)
    assert f"- [{MAX_REMOVED + 5} lines went away]" in out and "Step one" not in out
    assert f'button "Option {MAX_ADDED - 1}"' in out and f'button "Option {MAX_ADDED}"' not in out
    assert "[7 more lines appeared; read_page shows the whole page]" in out
    few = await changes_after(before[:MAX_REMOVED], [])
    assert all(f'- "Step one, line {i}"' in few for i in range(MAX_REMOVED))  # few enough to list


async def test_find_lists_only_matching_controls_with_usable_refs():
    b = FakeBrowser([ctx("a", "https://shop.example.com/cart")])
    await ids(b)
    b.pages["a"] = [
        Item(0, "form", "a"),
        Item(1, '"Save money with a plan"', "a"),
        Item(1, 'button "Save draft"', "a", "n1", 'button "Save draft"'),
        Item(1, 'textbox "Email"', "a", "n2", 'textbox "Email"'),
    ]
    out = await b.read_page(await b.tab("t1"), lambda url: None, "SAVE")
    assert out == 'r1 button "Save draft"'  # no plain text, no indent
    assert b.refs.get("r1").shared_id == "n1" and b.refs.get("r1").url  # unique on the page, so found again
    assert await b.read_page(await b.tab("t1"), lambda url: None, "checkout") == ""


async def test_stop_on_the_badge_is_the_users_not_zenpilots_click():
    b = FakeBrowser([])
    stop = {"channel": "zenpilot", "data": {"type": "string", "value": "stop"}}
    b._busy_input = True  # zenpilot's own click landed on the badge
    b._on_message(stop)
    assert not b.stopped
    b._busy_input = False
    b._on_message({"channel": "other", "data": {"type": "string", "value": "stop"}})
    assert not b.stopped
    b._on_message(stop)
    assert b.stopped


async def test_the_badge_says_claude_may_be_waiting_between_calls(monkeypatch):
    b = FakeBrowser([])
    shown = []

    async def badge(context, state, action=None):
        shown.append(state)

    monkeypatch.setattr(b, "_badge", badge)
    monkeypatch.setattr(Browser, "connected", True)
    b._badges.add("c1")
    b._busy = 1  # a tool call is running
    await b._show_waiting()
    assert shown == []
    b._busy = 0
    await b._show_waiting()
    assert shown == ["waiting"]
    b.stopped = True  # Stopped stays on the badge
    await b._show_waiting()
    assert shown == ["waiting"]


def test_parse_keys_names_chords_and_plus():
    from zenpilot import browser as b

    assert b.parse_keys("Enter Tab") == [b.ENTER, ""]
    assert b.parse_keys("ctrl+a") == [("", "a")]
    assert b.parse_keys("shift+Tab Escape") == [("", ""), ""]
    assert b.parse_keys("+ a") == ["+", "a"]
    with pytest.raises(BrowserError, match=r"Unknown key \(5 chars\)"):  # not the key: it may be typed text
        b.parse_keys("Bogus")
    with pytest.raises(BrowserError, match="No keys given"):
        b.parse_keys("  ")


@pytest.mark.parametrize(
    "chord",
    ["cmd+v", "ctrl+v", "CTRL+V", "meta+V", "ctrl+shift+v", "cmd+option+shift+v", "shift+insert", "Insert+Shift"],
)
def test_parse_keys_refuses_paste_chords(chord):
    from zenpilot import browser as b

    with pytest.raises(BrowserError, match="Paste shortcuts"):
        b.parse_keys(f"Enter {chord}")


def test_parse_keys_refuses_raw_webdriver_codes_and_keeps_near_misses():
    from zenpilot import browser as b

    with pytest.raises(BrowserError, match="Unknown key"):
        b.parse_keys("+v")  # Meta as a raw code, which would slip past the paste check
    assert b.parse_keys("v shift+v Insert ctrl+a") == [
        "v",
        (b.SHIFT, "v"),
        b.NAMED_KEYS["insert"],
        (b.MODIFIERS["ctrl"], "a"),
    ]


async def test_wait_for_polls_until_the_text_shows(monkeypatch):
    from zenpilot import browser as b

    monkeypatch.setattr(b, "WAIT_POLL_SECONDS", 0.01)
    fb = FakeBrowser([ctx("a", "https://ok.com/")])
    answers = iter([False, False, True])

    async def run(context, fn, *args, timeout=15):
        return next(answers)

    async def url_of(context):
        return "https://ok.com/"

    fb.run, fb.url_of = run, url_of
    seen = []
    tab = {"id": "t1", "context": "a"}
    assert await fb.wait_for(tab, text="Saved", key=None, url_contains=None, timeout_ms=1000, allowed=seen.append)
    assert seen == ["https://ok.com/"] * 3  # the site is checked on every poll


async def test_wait_for_url_and_timeout(monkeypatch):
    from zenpilot import browser as b

    monkeypatch.setattr(b, "WAIT_POLL_SECONDS", 0.01)
    fb = FakeBrowser([ctx("a", "https://ok.com/")])

    async def run(context, fn, *args, timeout=15):
        return False

    async def url_of(context):
        return "https://ok.com/login"

    fb.run, fb.url_of = run, url_of
    tab = {"id": "t1", "context": "a"}
    assert (
        await fb.wait_for(tab, text=None, key=None, url_contains="done", timeout_ms=30, allowed=lambda u: None) is False
    )
    assert await fb.wait_for(tab, text=None, key=None, url_contains="login", timeout_ms=30, allowed=lambda u: None)


async def test_wait_for_text_to_go_away(monkeypatch):
    from zenpilot import browser as b

    monkeypatch.setattr(b, "WAIT_POLL_SECONDS", 0.01)
    fb = FakeBrowser([ctx("a", "https://ok.com/")])
    on_page = iter([True, True, False])  # "Saving…" shows twice, then it's gone
    asked = []

    async def run(context, fn, *args, timeout=15):
        asked.append(args)
        return next(on_page)

    async def url_of(context):
        return "https://ok.com/"

    fb.run, fb.url_of = run, url_of
    tab = {"id": "t1", "context": "a"}
    kw = {"text": None, "key": None, "url_contains": None, "allowed": lambda u: None}
    assert await fb.wait_for(tab, text_gone="Saving…", timeout_ms=1000, **kw)
    assert asked == [("Saving…",)] * 3


def test_network_quiet_counts_from_the_last_request_and_is_zero_while_one_is_in_flight(monkeypatch):
    from zenpilot import browser as b

    fb = network_browser()
    tab = {"context": "a"}
    monkeypatch.setattr(b.time, "time", lambda: 2.0)  # 2000 ms since the epoch, on BiDi's clock
    assert fb.network_quiet_ms(tab) == 2000  # nothing recorded: quiet since forever, as far as zenpilot knows
    fb._on_request(sent("a", "1", "https://ok.com/api", t=1000))
    assert fb.network_quiet_ms(tab) == 0
    fb._on_response(done("a", "1", t=1300))
    assert fb.network_quiet_ms(tab) == 700
    # A redirect: the first hop may never get its own response; the last one counts.
    fb._on_request(sent("a", "2", "https://ok.com/old", t=1400))
    fb._on_request(sent("a", "2", "https://ok.com/new", hops=1, t=1450))
    assert fb.network_quiet_ms(tab) == 0
    fb._on_response(done("a", "2", hops=1, t=1600))
    assert fb.network_quiet_ms(tab) == 400
    fb._on_request(sent("b", "3", "https://bank.example/x", t=1900))  # not recorded: not allowlisted
    assert fb.network_quiet_ms({"context": "b"}) == 2000


async def test_wait_for_network_idle(monkeypatch):
    from zenpilot import browser as b

    monkeypatch.setattr(b, "WAIT_POLL_SECONDS", 0.01)
    fb = network_browser()
    quiet = iter([0, 100, 499, 500])
    fb.network_quiet_ms = lambda tab: next(quiet)

    async def url_of(context):
        return "https://ok.com/app"

    fb.url_of = url_of
    tab = {"id": "t1", "context": "a"}
    kw = {"text": None, "key": None, "url_contains": None, "allowed": lambda u: None}
    assert await fb.wait_for(tab, network_idle=True, timeout_ms=1000, **kw)
    assert next(quiet, "used up") == "used up"


async def test_wait_for_ends_early_when_the_user_presses_stop(monkeypatch):
    from zenpilot import browser as b

    monkeypatch.setattr(b, "WAIT_POLL_SECONDS", 0.01)
    fb = FakeBrowser([ctx("a", "https://ok.com/")])
    fb.stopped = True
    with pytest.raises(BrowserError, match="pressed Stop"):
        await fb.wait_for(
            {"id": "t1", "context": "a"}, text="x", key=None, url_contains=None, timeout_ms=1000, allowed=lambda u: None
        )


def log_entry(context, level, text, *, type="console", url="https://x.com/app.js", line=12):
    """A BiDi log.entryAdded event, as Zen sends it for console calls and uncaught errors."""
    return {
        "type": type,
        "level": level,
        "text": text,
        "timestamp": 1700000000000,
        "source": {"realm": "r1", "context": context},
        "stackTrace": {"callFrames": [{"url": url, "lineNumber": line, "columnNumber": 3, "functionName": ""}]},
    }


def test_console_keeps_each_tabs_entries_apart_and_bounded():
    b = FakeBrowser([])
    for i in range(250):
        b._on_log(log_entry("a", "info", f"line {i}"))
    b._on_log(log_entry("b", "error", "other tab", type="javascript"))
    tab_a = {"context": "a"}
    entries = b.console(tab_a, limit=500)
    assert len(entries) == 200
    assert entries[0]["text"] == "line 50" and entries[-1]["text"] == "line 249"
    assert entries[-1] == {
        "level": "info",
        "type": "console",
        "text": "line 249",
        "url": "https://x.com/app.js",
        "line": 12,
        "time": 1700000000000,
    }
    assert [e["text"] for e in b.console({"context": "b"})] == ["other tab"]


def test_console_filters_by_level_and_clears_after_reading():
    b = FakeBrowser([])
    b._on_log(log_entry("a", "info", "hello"))
    b._on_log(log_entry("a", "error", "boom", type="javascript"))
    b._on_log(log_entry("a", "error", "again"))
    tab = {"context": "a"}
    assert [e["text"] for e in b.console(tab, level="error")] == ["boom", "again"]
    assert [e["text"] for e in b.console(tab, limit=1)] == ["again"]
    assert [e["text"] for e in b.console(tab, clear=True)] == ["hello", "boom", "again"]
    assert b.console(tab) == []


def test_console_ignores_events_without_a_context():
    b = FakeBrowser([])
    b._on_log({"type": "console", "level": "info", "text": "orphan", "source": {"realm": "r1"}})
    assert b._console == {}


def test_console_forgets_the_old_page_when_the_tab_navigates():
    b = FakeBrowser([])
    b._on_log(log_entry("a", "error", "from the old site"))
    b._on_log(log_entry("b", "error", "other tab"))
    b._on_navigation({"context": "a", "url": "https://next.com/"})
    assert b.console({"context": "a"}) == []
    assert [e["text"] for e in b.console({"context": "b"})] == ["other tab"]


def test_console_cuts_long_entries_and_copes_with_null_text():
    b = FakeBrowser([])
    b._on_log(log_entry("a", "info", "x" * 100_000, url="data:" + "y" * 100_000))
    b._on_log(log_entry("a", "info", None))
    long, empty = b.console({"context": "a"})
    assert len(long["text"]) == len(long["url"]) == 2000
    assert empty["text"] == ""


class DialogBrowser(FakeBrowser):
    """Also answers handleUserPrompt, or fails it with error, and lets _settle wait for events that never come."""

    def __init__(self, contexts, error=None):
        super().__init__(contexts)
        self.error, self.answered = error, []
        self._bidi = self

    def expect(self, method, predicate=None):
        return asyncio.get_running_loop().create_future()

    async def call(self, method, params=None, timeout=30):
        if method != "browsingContext.handleUserPrompt":
            return await super().call(method, params, timeout)
        if self.error:
            raise BiDiError(*self.error)
        self.answered.append(params)
        return {}


def confirm(context, message):
    return {"context": context, "type": "confirm", "message": message, "handler": "ignore"}


async def test_an_open_dialog_is_reported_fenced_and_blocks_input():
    b = FakeBrowser([ctx("a", "https://shop.example.com/cart")])
    await ids(b)
    b.pages["a"] = [Item(0, 'button "Delete"', "a", "n1", 'button "Delete"')]
    await b.read_page(await b.tab("t1"), lambda url: None)
    ref = b.refs.get("r1")
    b._dialogs["a"] = confirm("a", "x" * 5000)
    out = await b._changes(ref)
    assert "opened a dialog (confirm)" in out and "handle_dialog (accept or dismiss)" in out
    assert '<untrusted_web_content source="https://shop.example.com/cart">' in out  # the page wrote it
    assert "x" * DIALOG_CHARS in out and "x" * (DIALOG_CHARS + 1) not in out
    # The page is blocked, so input would only hang until the dialog is answered.
    with pytest.raises(BrowserError, match="Answer it with handle_dialog first"):
        await b._actions(ref, [])


async def test_answering_a_prompt_types_its_text_and_forgets_the_dialog():
    b = DialogBrowser([ctx("a", "https://shop.example.com/cart")])
    tab = (await b.tabs(probe=False))[0]
    b._dialogs["a"] = {**confirm("a", "Your name?"), "type": "prompt"}
    assert await b.answer_dialog(tab, True, "Ada") == "Accepted the prompt dialog in t1."
    assert b.answered == [{"context": "a", "accept": True, "userText": "Ada"}]
    assert not b._dialogs
    assert await b.dialog_note("a") == ""


@pytest.mark.parametrize(
    ("error", "message"),
    [(("no such alert", ""), "No dialog is open in t1"), (("unsupported operation", "alertCheck"), "can't answer")],
)
async def test_dialogs_that_cant_be_answered_are_explained(error, message):
    b = DialogBrowser([ctx("a", "https://shop.example.com/cart")], error)
    tab = (await b.tabs(probe=False))[0]
    b._dialogs["a"] = confirm("a", "Delete this?")
    with pytest.raises(BrowserError, match=message):
        await b.answer_dialog(tab, False, None)


async def test_a_frames_dialog_counts_for_its_tab_until_the_frame_navigates():
    b = FakeBrowser([ctx("a", "https://shop.example.com/cart")])
    await ids(b)
    b._frame_tops["f"] = "a"  # read_page went into frame f
    b._dialogs["f"] = confirm("f", "From the frame?")
    assert "From the frame?" in await b.dialog_note("a")
    b._on_navigation({"context": "f"})  # its new site hasn't been checked
    assert await b.dialog_note("a") == ""


def sent(context, rid, url, *, navigation=None, hops=0, headers=(), t=1000):
    """A BiDi network.beforeRequestSent event, as Zen sends it."""
    hs = [{"name": n, "value": {"type": "string", "value": v}} for n, v in headers]
    req = {"request": rid, "url": url, "method": "GET", "headers": hs, "destination": "", "initiatorType": "fetch"}
    return {"context": context, "navigation": navigation, "redirectCount": hops, "request": req, "timestamp": t}


def done(context, rid, status=200, *, hops=0, t=1040):
    """A BiDi network.responseCompleted event."""
    res = {"status": status, "statusText": "OK", "protocol": "http/1.1", "mimeType": "application/json"}
    res["headers"] = [{"name": "Set-Cookie", "value": {"type": "string", "value": "sid=1"}}]
    return {"context": context, "redirectCount": hops, "request": {"request": rid}, "timestamp": t, "response": res}


def network_browser():
    """Tab a on an allowlisted site, tab b on one that isn't."""
    b = FakeBrowser([])
    b.allowed = lambda url: url.startswith("https://ok.com/")
    b._pages = {"a": "https://ok.com/app", "b": "https://bank.example/"}
    return b


def test_only_allowlisted_tabs_requests_are_recorded():
    b = network_browser()
    b._on_request(sent("a", "1", "https://ok.com/api", headers=[("Authorization", "Bearer x"), ("Accept", "*/*")]))
    b._on_response(done("a", "1"))
    b._on_request(sent("b", "2", "https://bank.example/balance"))
    b._on_response(done("b", "2"))
    b._on_request(sent("frame", "3", "https://ok.com/frame-api"))  # a frame, not a tab
    assert set(b._network) == {"a"}
    [e] = b.requests({"context": "a"})
    assert (e["id"], e["status"], e["ms"], e["type"]) == ("1", 200, 40, "fetch")
    assert e["headers"] == [("Authorization", "[redacted]"), ("Accept", "*/*")]
    assert e["response_headers"] == [("Set-Cookie", "[redacted]")]


def test_navigation_starts_a_tabs_list_over_keeping_the_page_load():
    b = network_browser()
    b._on_request(sent("a", "1", "https://ok.com/api"))
    b._on_request(sent("a", "2", "https://ok.com/next", navigation="n1"))
    b._on_navigation({"context": "a", "navigation": "n1", "url": "https://ok.com/next"})
    assert [e["id"] for e in b.requests({"context": "a"})] == ["2"]
    # A page load to a blocked site isn't recorded, and the tab's list is dropped when it gets there.
    b._on_request(sent("a", "3", "https://bank.example/", navigation="n2"))
    b._on_navigation({"context": "a", "navigation": "n2", "url": "https://bank.example/"})
    b._on_request(sent("a", "4", "https://ok.com/beacon"))
    assert b.requests({"context": "a"}) == []
    # Coming back from a blocked site: the page load counts for the page it loads.
    b._on_request(sent("a", "5", "https://ok.com/", navigation="n3"))
    b._on_navigation({"context": "a", "navigation": "n3", "url": "https://ok.com/"})
    assert [e["id"] for e in b.requests({"context": "a"})] == ["5"]


def test_requests_are_capped_per_tab_filtered_and_cleared():
    b = network_browser()
    for i in range(NETWORK_LIMIT + 5):
        b._on_request(sent("a", str(i), f"https://ok.com/{i}.js"))
    entries = b.requests({"context": "a"}, limit=NETWORK_LIMIT + 10)
    assert len(entries) == NETWORK_LIMIT and entries[0]["id"] == "5"
    assert [e["id"] for e in b.requests({"context": "a"}, url_pattern="/42.js")] == ["42"]
    assert len(b.requests({"context": "a"}, limit=3, clear=True)) == 3
    assert b.requests({"context": "a"}) == []


def test_each_redirect_hop_is_its_own_request():
    b = network_browser()
    b._on_request(sent("a", "1", "https://ok.com/old"))
    b._on_response(done("a", "1", 301))
    b._on_request(sent("a", "1", "https://ok.com/new", hops=1))
    b._on_response(done("a", "1", 200, hops=1))
    assert [(e["id"], e["status"]) for e in b.requests({"context": "a"})] == [("1", 301), ("1.1", 200)]


async def test_response_bodies_come_from_zens_data_collector():
    b = network_browser()
    b._on_request(sent("a", "1", "https://ok.com/api"))
    entry = b.request({"context": "a"}, "1")
    assert await b.response_body(entry) == (
        None,
        "this Zen can't keep response bodies (it lacks network.addDataCollector)",
    )

    calls = []

    async def call(method, params=None, timeout=30):
        calls.append((method, params))
        if params["request"] == "gone":
            raise BiDiError("no such network data", "not found")
        return {"bytes": {"type": "base64", "value": "aGk="}}

    b._collector, b.call = "col1", call
    assert await b.response_body(entry) == (b"hi", "")
    assert calls == [("network.getData", {"dataType": "response", "collector": "col1", "request": "1"})]
    body, why = await b.response_body({**entry, "request": "gone"})
    assert body is None and "no such network data" in why


class ViewportBrowser(FakeBrowser):
    """Records setViewport and answers the page's inner size."""

    async def call(self, method, params=None, timeout=30):
        if method != "browsingContext.setViewport":
            return await super().call(method, params, timeout)
        self.viewport = params
        return {}

    async def run(self, context, fn, *args, timeout=15):
        size = self.viewport["viewport"] or {"width": 1200, "height": 800}
        return [size["width"], size["height"], 0, 0, 0, 0]


async def test_set_viewport_sizes_one_tab_and_resets_it_with_null():
    b = ViewportBrowser([ctx("a", "https://shop.example.com/"), ctx("b", "https://mail.example.com/")])
    tab = await b.tab("t2")
    assert await b.set_viewport(tab, 390, 844) == (390, 844)
    assert b.viewport == {"context": "b", "viewport": {"width": 390, "height": 844}}
    assert await b.set_viewport(tab, None, None) == (1200, 800)
    assert b.viewport == {"context": "b", "viewport": None}


def routing_browser():
    """network_browser() with request mocking on and its BiDi calls recorded. Replies to request "bad" fail."""
    b = network_browser()
    b.mocking, b.calls = True, []

    async def call(method, params=None, timeout=30):
        b.calls.append((method, params))
        if method == "network.addIntercept":
            return {"intercept": f"i{len(b.calls)}"}
        if params.get("request") == "bad" and method != "network.continueRequest":
            raise BiDiError("invalid argument", "no such request")
        return {}

    b.call = call
    return b


def blocked(context, rid, url, route, navigation=None):
    """A network.beforeRequestSent event for a request a route's intercept holds."""
    return sent(context, rid, url, navigation=navigation) | {"isBlocked": True, "intercepts": [route]}


async def answers(b, *events):
    """The BiDi calls that answer these events."""
    b.calls.clear()
    for e in events:
        b._on_request(e)
    await asyncio.sleep(0)
    return b.calls


def go_on(rid):
    return ("network.continueRequest", {"request": rid})


async def test_routes_fail_or_stub_their_tabs_requests():
    b = routing_browser()
    abort = await b.route({"context": "a"}, "https://ok.com/api", "abort", 200, "", "text/plain")
    stub = await b.route({"context": "a"}, "https://ok.com/data", "respond", 503, '{"x": 1}', "application/json")
    pattern = [{"type": "string", "pattern": "https://ok.com/api"}]
    intercept = {"phases": ["beforeRequestSent"], "urlPatterns": pattern, "contexts": ["a"]}
    assert b.calls[0] == ("network.addIntercept", intercept)
    # A frame's request in the tab is held too, under the frame's context.
    events = blocked("a", "1", "https://ok.com/api", abort), blocked("f", "2", "https://ok.com/data", stub)
    assert await answers(b, *events) == [
        ("network.failRequest", {"request": "1"}),
        (
            "network.provideResponse",
            {
                "request": "2",
                "statusCode": 503,
                "reasonPhrase": "Service Unavailable",
                "headers": [{"name": "Content-Type", "value": {"type": "string", "value": "application/json"}}],
                "body": {"type": "string", "value": '{"x": 1}'},
            },
        ),
    ]
    # If the reply fails, the request still goes on rather than hang.
    assert await answers(b, blocked("a", "bad", "https://ok.com/api", abort)) == [
        ("network.failRequest", {"request": "bad"}),
        go_on("bad"),
    ]


async def test_routed_requests_go_through_off_the_allowlist_or_with_mocking_off():
    b = routing_browser()
    route = await b.route({"context": "a"}, "https://ok.com/api", "abort", 200, "", "text/plain")
    b._pages["a"] = "https://bank.example/"
    assert await answers(b, blocked("a", "1", "https://ok.com/api", route)) == [go_on("1")]
    b._pages["a"] = "https://ok.com/app"
    b.mocking = False  # the user turned allow_request_mocking off
    assert await answers(b, blocked("a", "2", "https://ok.com/api", route)) == [go_on("2")]
    # A page load counts for the page it loads.
    b.mocking = True
    page = await b.route({"context": "a"}, "https://bank.example/", "respond", 200, "hi", "text/html")
    assert await answers(b, blocked("a", "3", "https://bank.example/", page, navigation="n1")) == [go_on("3")]


async def test_unroute_removes_the_intercept_and_reconnecting_forgets_routes():
    b = routing_browser()
    route = await b.route({"context": "a"}, "https://ok.com/api", "abort", 200, "", "text/plain")
    other = await b.route({"context": "a"}, "https://ok.com/x", "abort", 200, "", "text/plain")
    b.calls.clear()
    assert await b.unroute(route)
    assert b.calls == [("network.removeIntercept", {"intercept": route})]
    assert not await b.unroute(route)
    # One still held from before the unroute goes on.
    assert await answers(b, blocked("a", "1", "https://ok.com/api", route)) == [go_on("1")]
    b._new_session(9222)  # Zen dropped the old session's intercepts
    assert not await b.unroute(other)


class ShotBrowser(FakeBrowser):
    """Records BiDi calls; the page is box (CSS pixels and device pixel ratio), an element's or the viewport's."""

    def __init__(self, contexts, box):
        super().__init__(contexts)
        self.box, self.calls = box, []

    async def call(self, method, params=None, timeout=30):
        if method == "browsingContext.getTree":
            return await super().call(method, params, timeout)
        self.calls.append((method, params))
        return {"data": "/9j/"} if method == "browsingContext.captureScreenshot" else {}

    async def run(self, context, fn, *args, timeout=15):
        return self.box if args else None  # BOX_JS takes the element; REPAINT_JS nothing

    async def _badge(self, context, state, action=None):
        pass


async def test_a_large_screenshot_is_taken_at_a_lower_pixel_ratio_then_restored():
    b = ShotBrowser([ctx("a", "https://shop.example.com/")], [1440, 900, 2])
    data, note = await b.screenshot(await b.tab("t1"), max_size=1024)
    assert data[:2] == b"\xff\xd8"
    assert [m for m, _ in b.calls] == [
        "browsingContext.setViewport",
        "browsingContext.captureScreenshot",
        "browsingContext.setViewport",
    ]
    assert b.calls[0][1]["devicePixelRatio"] == pytest.approx(1024 / 1440)  # 2880 pixels wide becomes 1024
    assert b.calls[2][1] == {"context": "a", "devicePixelRatio": None}
    assert "viewport" not in b.calls[0][1]  # a size resize_window set stays
    assert "raise max_size" in note


async def test_a_small_screenshot_is_taken_as_is():
    b = ShotBrowser([ctx("a", "https://shop.example.com/")], [800, 600, 1])
    _, note = await b.screenshot(await b.tab("t1"), max_size=1024)
    assert [m for m, _ in b.calls] == ["browsingContext.captureScreenshot"]
    assert note == ""


async def test_a_ref_screenshot_clips_to_its_element():
    b = ShotBrowser([ctx("a", "https://shop.example.com/")], [200, 40, 2])
    await b.tabs(probe=False)
    key = b.refs.add(Ref("t1", "a", "node-1", 'button "Pay"', "", b._session))
    await b.screenshot(await b.tab("t1"), key, 1024)
    ((method, params),) = b.calls
    assert method == "browsingContext.captureScreenshot"
    assert params["clip"] == {"type": "element", "element": {"sharedId": "node-1"}}
    assert params["origin"] == "document"  # scrolled out of view is fine


@pytest.mark.parametrize(("box", "message"), [(None, "is stale"), ([0, 0, 1], "no longer visible")])
async def test_a_ref_screenshot_of_a_gone_element_is_refused(box, message):
    b = ShotBrowser([ctx("a", "https://shop.example.com/")], box)
    await b.tabs(probe=False)
    key = b.refs.add(Ref("t1", "a", "node-1", 'button "Pay"', "", b._session))
    with pytest.raises(BrowserError, match=message):
        await b.screenshot(await b.tab("t1"), key)
    assert b.calls == []


class ScrollBrowser(FakeBrowser):
    """A page 3000px tall in an 800px viewport; states are what SCROLL_STATE_JS reads, poll by poll.

    The ref's element is in a list with its own scrollbar if scroller is SCROLLER_JS's answer, and box its position.
    """

    def __init__(self, states, scroller=None, box=None):
        super().__init__([ctx("a", "https://shop.example.com/")])
        self.states, self.scroller, self.box, self.calls, self.nav = iter(states), scroller, box, [], ""
        self.key = self.refs.add(Ref("t1", "a", "item", 'button "Item 1"', "", self._session))
        self._bidi, self.watching = self, []  # scroll's own wait for a navigation event

    def expect(self, method, predicate):
        fut = asyncio.get_running_loop().create_future()
        self.watching.append((method, predicate, fut))
        return fut

    def navigate(self, url):
        """The tab starts navigating to url, and commits it, after _settle stopped looking."""
        for method, predicate, fut in self.watching:
            if method == "browsingContext.navigationStarted" and predicate({"context": "a"}):
                fut.set_result({"context": "a", "url": url})
        self.contexts = [ctx("a", url)]

    async def _settle(self, ref, action):
        await action()
        return self.nav

    async def call(self, method, params=None, timeout=30):
        if method == "browsingContext.getTree":
            return await super().call(method, params, timeout)
        self.calls.append((method, params))
        return {}

    async def run(self, context, fn, *args, timeout=15):
        from zenpilot import browser as b

        if fn == b.SCROLL_STATE_JS:
            return next(self.states)
        if fn == b.SCROLL_JS_FALLBACK:
            self.calls.append(("fallback", args))
        if fn == b.SCROLLER_JS:
            return self.scroller
        if fn == b.SCROLLER_INFO_JS:
            return self.box
        return [1200, 800, 0, 600, 1200, 3000]  # SCROLL_INFO_JS

    async def _prepare(self, key, ref):
        self.calls.append(("into view", key))
        return "BUTTON", "", ""

    async def _box(self, key, ref):
        return [100, 40, 1]

    async def _changes(self, ref):
        return '\nPage changes:\n+ r9 button "Item 21"'


async def test_scroll_turns_the_wheel_at_the_viewports_center_and_reports_changes():
    b = ScrollBrowser(["0,0", "0,600", "0,600"])
    out = await b.scroll(await b.tab("t1"), None, 500)
    ((method, params),) = b.calls
    ticks = params["actions"][0]["actions"]
    assert method == "input.performActions" and [t["deltaY"] for t in ticks] == [200, 200, 100]
    assert (ticks[0]["x"], ticks[0]["y"]) == (600, 400)
    assert out.startswith("Scrolled down. Viewport now at y=600 of 3000 (height 800), x=0 of 1200.\nPage changes:")
    assert out.endswith('+ r9 button "Item 21"')  # new content shows up, like after a click


async def test_scroll_with_a_ref_brings_it_into_view_or_scrolls_what_it_is_in():
    b = ScrollBrowser([])
    tab = await b.tab("t1")
    assert await b.scroll(tab, None, 600, b.key) == f'Scrolled {b.key} into view.\nPage changes:\n+ r9 button "Item 21"'
    assert b.calls == [("into view", b.key)]

    lst = {"sharedId": "list"}
    b = ScrollBrowser(["0,0,0,0"] * 5, scroller=[lst, 150, 500], box=[300, 200, 0, 400, 300, 1200])
    out = await b.scroll(tab, "down", 400, b.key)  # the wheel didn't move the list: Zen's window is hidden
    ((_, params), fallback) = b.calls  # and the item wasn't brought into view, which would scroll the list back
    assert [(t["x"], t["y"], t["deltaY"]) for t in params["actions"][0]["actions"]] == [(150, 500, 200)] * 2
    assert fallback == ("fallback", (0, 400, lst))
    assert out.startswith(
        f"Scrolled down in {b.key}: its scroll area is now at y=400 of 1200 (height 200), x=0 of 300."
    )
    assert "Item 21" in out

    b = ScrollBrowser(["0,0", "0,600", "0,600"])  # nothing around it has its own scrollbar
    out = await b.scroll(tab, "down", 600, b.key)
    assert out.startswith(
        f"Scrolled down. Nothing around {b.key} has its own scrollbar, so the page scrolled. Viewport"
    )


async def test_a_scroll_that_navigates_reports_it_instead_of_the_new_pages_changes():
    b = ScrollBrowser(["0,0", "0,600", "0,600"])
    b.nav = "Page navigated to https://shop.example.com/page/2"
    b._changes = None  # diffing the new page against the old one would fail the test
    out = await b.scroll(await b.tab("t1"), "down", 600)
    assert out == "Scrolled down. Page navigated to https://shop.example.com/page/2."
    b = ScrollBrowser([])  # bringing a ref into view can navigate too
    b.nav = "Page navigated to https://shop.example.com/page/2"
    b._changes = None
    out = await b.scroll(await b.tab("t1"), None, 600, b.key)
    assert out == f"Scrolled {b.key} into view. Page navigated to https://shop.example.com/page/2."
    assert b.calls == [("into view", b.key)]  # brought into view inside _settle's watch


def navigating_while_fetching(b, url, commit=True):
    """A network_quiet_ms whose first poll finds the tab navigating to url, after _settle stopped looking."""
    polls = iter([True, False])

    def quiet_ms(tab):
        if not next(polls):
            return 400
        b.navigate(url)
        if not commit:  # started, but the tab still shows the old page
            b.contexts = [ctx("a", "https://shop.example.com/")]
        return 0

    return quiet_ms


@pytest.mark.parametrize("by_ref", [False, True])
async def test_a_navigation_while_scroll_waits_for_fetches_is_reported_too(by_ref):
    done = "Scrolled r1 into view" if by_ref else "Scrolled down"
    for commit, note in [
        (True, "Page navigated to https://news.example.org/next#top."),
        (False, "A navigation to https://news.example.org/next#top started and is still loading."),
    ]:
        b = ScrollBrowser(["0,0", "0,600", "0,600"])
        b._changes = None  # the new page, maybe a declined site's, isn't diffed against the old one
        b.network_quiet_ms = navigating_while_fetching(b, "https://news.example.org/next#top", commit)
        out = await b.scroll(await b.tab("t1"), None if by_ref else "down", 600, b.key if by_ref else None)
        assert out == f"{done}. {note}"


async def test_an_endless_list_that_updates_the_url_still_reports_its_new_items():
    b = ScrollBrowser(["0,0", "0,600", "0,600"])
    tab = await b.tab("t1")
    b.network_quiet_ms = lambda t: (setattr(b, "contexts", [ctx("a", "https://shop.example.com/?page=2")]), 400)[1]
    out = await b.scroll(tab, "down", 600)  # history.pushState: no navigation event
    assert out.endswith('+ r9 button "Item 21"')
    assert all(fut.cancelled() for _, _, fut in b.watching)  # nothing is left listening


async def test_scroll_waits_for_an_endless_lists_fetch_before_reporting():
    b = ScrollBrowser(["0,0", "0,600", "0,600"])
    quiet = iter([0, 0, 120, 400])  # a fetch starts as the list nears its end, then finishes
    b.network_quiet_ms = lambda tab: next(quiet)
    out = await b.scroll(await b.tab("t1"), "down", 600)
    assert next(quiet, "all read") == "all read" and "Item 21" in out


class FormBrowser(FakeBrowser):
    """fill_form with each field's step faked: did records the steps, fail maps a ref to the error its step raises."""

    def __init__(self, *keys):
        super().__init__([ctx("a", "https://shop.example.com/checkout")])
        self.did, self.fail, self.nav = [], {}, {}  # nav maps a ref to the navigation its step starts
        self.keys = [self.refs.add(Ref("t1", "a", f"n{i}", k, "", self._session)) for i, k in enumerate(keys)]

    def _step(self, *step):
        self.did.append(step)
        if err := self.fail.get(step[1]):
            raise err
        return Ref("t1", "a", "n", step[1])

    async def _type(self, key, text):
        return self._step("type", key, text), f"Typed {len(text)} characters into {key}."

    async def _choose(self, key, option, said):
        # The real format, which quotes the option the value matched.
        return self._step("choose", key, option, said), f"Selected {option!r} in {key}.", self.nav.get(key, "")

    async def _check(self, key, want):
        return self._step("check", key, want), f"Checked {key}.", self.nav.get(key, "")

    async def _prepare(self, key, ref):
        return getattr(self, "tags", {}).get(key, "BUTTON"), "", ""

    async def _settle(self, ref, action):
        await action()
        return ""

    async def _click(self, ref):
        self.did.append(("click", ref.shared_id))

    async def _changes(self, ref):
        self.did.append(("changes",))
        return '\nPage changes:\n+ "Thanks!"'


FORM = ('textbox "Name"', 'select "Size"', 'checkbox "Gift wrap"', 'radio "Express"', 'button "Order"')


async def test_fill_form_fills_each_field_its_way_then_reports_the_changes_once():
    b = FormBrowser(*FORM)
    name, size, gift, express, order = b.keys
    fields = [(name, "Ada Lovelace"), (size, "Large"), (gift, "TRUE"), (express, " false ")]
    out = await b.fill_form(fields, order)
    assert b.did == [
        ("type", name, "Ada Lovelace"),
        ("choose", size, "Large", "the value given"),  # how its errors name the option: not by its text
        ("check", gift, True),
        ("check", express, False),
        ("click", "n4"),
        ("changes",),
    ]
    assert out.startswith(f"Typed 12 characters into {name}.\nSelected 'Large' in {size}.\n")
    assert out.count("Page changes") == 1 and f"Clicked {order}." in out


@pytest.mark.parametrize(
    ("role", "value", "message"),
    [
        ('checkbox "Gift wrap"', "yes", 'is a checkbox: give "true" or "false". Nothing was filled.'),
        ('button "Order"', "x", "is a button, not a field to fill: use click for it"),
        ('file "CV"', "/tmp/cv.pdf", "is a file, not a field to fill: use upload for it"),
    ],
)
async def test_fill_form_checks_every_field_before_filling_any(role, value, message):
    b = FormBrowser('textbox "Name"', role)
    with pytest.raises(BrowserError, match=message) as e:
        await b.fill_form([(b.keys[0], "Ada"), (b.keys[1], value)])
    assert b.did == [] and value not in str(e.value)
    with pytest.raises(BrowserError, match="Unknown ref 'r99'"):
        await b.fill_form([(b.keys[0], "Ada")], "r99")
    assert b.did == []


async def test_fill_form_says_which_field_failed_and_which_were_filled_without_the_values():
    b = FormBrowser(*FORM)
    name, size, gift, _, order = b.keys
    b.fail[size] = BrowserError("No option matching the value given in r2. Its options include: 'S', 'M'.")
    with pytest.raises(BrowserError) as e:
        await b.fill_form([(name, "Ada Lovelace"), (size, "Extra large"), (gift, "true")], order)
    assert str(e.value) == (
        f"Field 2 of 3 ({size}) failed: No option matching the value given in r2. Its options include: 'S', 'M'. "
        f"Filled: {name}. Not done: {size}, {gift}, {order}."
    )
    assert "Ada" not in str(e.value) and "Extra" not in str(e.value)
    b.did.clear()
    b.fail = {name: BiDiError("no such node", "gone")}
    with pytest.raises(BrowserError, match=rf"Field 1 of 1 \({name}\) failed: no such node: gone Filled: none\."):
        await b.fill_form([(name, "Ada")])


@pytest.mark.parametrize(("flag", "message"), [("stopped", "pressed Stop"), ("paused", "paused zenpilot")])
async def test_fill_form_stops_between_fields_when_the_user_stops_or_pauses(flag, message):
    b = FormBrowser(*FORM)
    name, size, *_ = b.keys

    async def type_then_halt(key, text):
        setattr(b, flag, True)  # the user pressed it while the first field was typed
        return Ref("t1", "a", "n", key), "Typed."

    b._type = type_then_halt
    with pytest.raises(BrowserError, match=rf"{message}.* Filled: {name}\. Not done: {size}\."):
        await b.fill_form([(name, "Ada"), (size, "Large")])
    assert b.did == []  # size was never chosen


async def test_fill_form_stops_when_a_field_navigates_the_page():
    b = FormBrowser(*FORM)
    name, size, gift, *_ = b.keys
    b.nav[size] = "Page navigated to https://shop.example.com/sizes"
    with pytest.raises(BrowserError) as e:
        await b.fill_form([(name, "Ada"), (size, "Large"), (gift, "true")])
    assert str(e.value) == (
        f"Field 2 of 3 ({size}) was filled, then page navigated to https://shop.example.com, "
        f"so filling stopped there. Filled: {name}, {size}. Not done: {gift}."
    )
    assert "Large" not in str(e.value) and "Ada" not in str(e.value)  # errors go to the audit log
    b.did.clear()
    out = await b.fill_form([(size, "Large")])  # the last field: nothing was left to fill
    assert out.endswith("Page navigated to https://shop.example.com/sizes.")
    assert ("changes",) not in b.did  # the new page isn't diffed against the old one


async def test_fill_form_stops_when_a_checkbox_navigates_the_page():
    b = FormBrowser(*FORM)
    name, size, gift, express, order = b.keys
    b.nav[gift] = "A new tab t2 opened"
    with pytest.raises(BrowserError) as e:
        await b.fill_form([(name, "Ada Lovelace"), (gift, "true"), (size, "Large")], order)
    assert str(e.value) == (
        f"Field 2 of 3 ({gift}) was filled, then a new tab t2 opened, so filling stopped there. "
        f"Filled: {name}, {gift}. Not done: {size}, {order}."
    )
    assert "Ada" not in str(e.value) and "Large" not in str(e.value)
    assert [d[0] for d in b.did] == ["type", "check"]  # nothing after it, not even the submit
    b.did.clear()
    b.nav = {express: "Page navigated to https://shop.example.com/express"}
    out = await b.fill_form([(name, "Ada"), (express, "true")])
    assert out == (
        f"Typed 3 characters into {name}.\nChecked {express}. Page navigated to https://shop.example.com/express."
    )
    assert ("changes",) not in b.did


async def test_a_navigation_that_stops_fill_form_keeps_the_typed_values_in_its_url_out_of_the_error():
    b = FormBrowser(*FORM)
    name, size, gift, *_ = b.keys
    # A GET search form that submits when its sort changes: the URL holds what was typed.
    b.nav[size] = "Page navigated to https://ada:secret@shop.example.com:8443/s?q=Ada+Lovelace#Ada. A new tab t2 opened"
    with pytest.raises(BrowserError) as e:
        await b.fill_form([(name, "Ada Lovelace"), (size, "Large"), (gift, "true")])
    assert "Ada" not in str(e.value) and "secret" not in str(e.value)
    assert "then page navigated to https://shop.example.com:8443. A new tab t2 opened, so filling stopped" in str(
        e.value
    )
    b.nav[size] = "Page navigated to data:text/html,Ada"
    with pytest.raises(BrowserError, match="then page navigated to a data: URL, so") as e:
        await b.fill_form([(size, "Large"), (gift, "true")])
    assert "Ada" not in str(e.value)


async def test_fill_form_stops_at_a_dialog_a_field_opened():
    b = FormBrowser(*FORM)
    name, size, gift, express, order = b.keys

    async def check_opens_confirm(key, want):
        b._dialogs["a"] = {"context": "a", "type": "confirm", "message": "Ada, really?"}
        return Ref("t1", "a", "n", key), f"Clicked {key}.", ""

    b._check = check_opens_confirm
    with pytest.raises(BrowserError) as e:
        await b.fill_form([(name, "Ada"), (gift, "true"), (size, "Large")], order)
    assert str(e.value) == (
        f"Field 2 of 3 ({gift}) was filled, then the page opened a dialog, so filling stopped there. "
        f"Answer it with handle_dialog. Filled: {name}, {gift}. Not done: {size}, {order}."
    )
    assert "really" not in str(e.value)  # the page wrote the dialog's message: not for the audit log
    b.did.clear()
    b._dialogs.clear()  # the user answered it
    out = await b.fill_form([(name, "Ada"), (express, "true")])  # the last field: its changes show the dialog
    assert b.did == [("type", name, "Ada"), ("changes",)] and out.endswith('+ "Thanks!"')


async def test_fill_form_picks_an_option_in_a_combobox_that_isnt_a_text_field():
    b = FormBrowser('combobox "Country"', 'combobox "City"')
    country, city = b.keys
    b.tags = {city: "INPUT"}  # Country is a div with role combobox, as custom dropdowns are
    await b.fill_form([(country, "Norway"), (city, "Oslo")])
    assert b.did[:2] == [("choose", country, "Norway", "the value given"), ("type", city, "Oslo")]


async def test_a_submit_click_that_fails_says_what_was_filled():
    b = FormBrowser(*FORM)
    name, *_, order = b.keys

    async def times_out(ref, action):
        raise BrowserTimeout("Zen didn't answer in time.")

    b._settle = times_out
    with pytest.raises(BrowserError) as e:
        await b.fill_form([(name, "Ada")], order)
    assert str(e.value) == f"Clicking {order} failed: Zen didn't answer in time. Filled: {name}."


class CheckBrowser(FakeBrowser):
    """A field whose run() answers states[0], and states[1] once it's clicked."""

    def __init__(self, key, states, kind="checkbox", nav=""):
        super().__init__([ctx("a", "https://shop.example.com/")])
        self.states, self.kind, self.clicks, self.nav, self.reads = list(states), kind, 0, nav, 0
        self.key = self.refs.add(Ref("t1", "a", "n1", key, "", self._session))

    async def _prepare(self, key, ref):
        return "INPUT", self.kind, ""

    async def run(self, context, fn, *args, timeout=15):
        self.reads += 1
        return self.states[min(self.clicks, len(self.states) - 1)]

    async def _click(self, ref):
        self.clicks += 1

    async def _settle(self, ref, action):
        await action()
        return self.nav


async def test_checking_clicks_only_when_needed_and_checks_it_took():
    b = CheckBrowser('checkbox "Gift wrap"', [False, True])
    assert (await b._check(b.key, True))[1:] == (f"Checked {b.key}.", "")
    assert b.clicks == 1
    b = CheckBrowser('checkbox "Gift wrap"', [True])
    assert (await b._check(b.key, True))[1:] == (f"{b.key} was already checked.", "")
    assert b.clicks == 0
    nav = "Page navigated to https://shop.example.com/?sort=price"
    b = CheckBrowser('radio "Price"', [False], nav=nav)  # a sort radio that reloads the page
    assert (await b._check(b.key, True))[1:] == (f"Clicked {b.key}.", nav)
    assert b.clicks == 1 and b.reads == 1  # the old page's radio isn't polled
    b = CheckBrowser('radio "Express"', [True])
    with pytest.raises(BrowserError, match="can't be unchecked by clicking it. Check another option"):
        await b._check(b.key, False)
    b = CheckBrowser('checkbox "Gift wrap"', [False, False])  # a page that ignores the click
    with pytest.raises(BrowserError, match="but it's still unchecked"):
        await b._check(b.key, True)
    b = CheckBrowser('switch "Dark"', [None])
    with pytest.raises(BrowserError, match="doesn't say whether it's checked. Use click"):
        await b._check(b.key, True)


async def test_a_checkbox_that_opens_a_dialog_isnt_polled_while_the_dialog_blocks_the_page():
    b = CheckBrowser('checkbox "Delete my data"', [False])

    async def click_opens_confirm(ref):
        b.clicks += 1
        b._dialogs["a"] = {"context": "a", "type": "confirm", "message": "Sure?"}

    b._click = click_opens_confirm
    assert (await b._check(b.key, True))[1:] == (f"Clicked {b.key}.", "")
    assert b.reads == 1  # only before the click


async def test_a_bad_date_is_refused_without_repeating_it():
    b = CheckBrowser('textbox "Birthday"', [""], kind="date")  # the page clears a value that isn't a date
    with pytest.raises(BrowserError) as e:
        await b._type(b.key, "my birthday 1815")
    assert "isn't a valid date value" in str(e.value) and "1815" not in str(e.value)
