"""The effect gate: what it holds, how the browser fails it, and how the server asks and redoes the action."""

import time
from types import SimpleNamespace

import pytest

from zenpilot import server
from zenpilot.bidi import BiDiError
from zenpilot.browser import Browser, BrowserError
from zenpilot.gate import WINDOW_SECONDS, Gate, card, site
from zenpilot.safety import Blocked

PAGE = "https://shop.example.com/cart"


def acting() -> Gate:
    g = Gate()
    g.acted = time.monotonic()
    return g


def test_form_submits_and_same_site_posts_right_after_an_action_are_held():
    g = acting()
    assert g.reason("POST", "https://shop.example.com/order", PAGE, navigation=True) == "it submits a form"
    assert "last action" in g.reason("POST", "https://shop.example.com/api/cart", PAGE, navigation=False)
    assert g.reason("GET", "https://shop.example.com/next", PAGE, navigation=True) is None  # a link
    assert g.reason("GET", "https://cdn.other.com/a.js", PAGE, navigation=False) is None


def test_nothing_is_held_outside_the_window_after_an_action():
    g = Gate()
    g.acted = time.monotonic() - WINDOW_SECONDS - 0.1
    assert g.reason("POST", "https://shop.example.com/order", PAGE, navigation=True) is None
    g.acting = True  # an action is running
    assert g.reason("POST", "https://shop.example.com/order", PAGE, navigation=True)


def test_typed_text_is_held_when_sent_anywhere_but_a_same_site_get():
    g = acting()
    g.agent_typed("Sam Rivera")
    g.agent_typed("ok")  # too short to say anything
    assert g.typed == ["Sam Rivera"]
    # a search on the same site is fine
    assert g.reason("GET", "https://shop.example.com/search?q=Sam+Rivera", PAGE, navigation=True) is None
    leak = g.reason("GET", "https://evil.test/c?d=sam%20rivera", PAGE, navigation=False)
    assert leak == "it carries text zenpilot typed"
    assert g.reason("POST", "https://other.test/x", PAGE, False, body='{"name":"Sam Rivera"}')
    assert g.reason("POST", "https://other.test/x", PAGE, False, body="name=Sam+Rivera")


def test_analytics_and_beacons_pass_unless_they_carry_typed_text():
    g = acting()
    assert g.reason("POST", "https://www.google-analytics.com/g/collect", PAGE, False) is None
    assert g.reason("POST", "https://shop.example.com/log", PAGE, False, initiator="beacon") is None
    g.agent_typed("secret-note")
    assert g.reason("POST", "https://www.google-analytics.com/g/collect?x=secret-note", PAGE, False)


def test_an_approved_endpoint_passes_for_the_rest_of_the_chat():
    g = acting()
    g.approved.add(("https://shop.example.com", "/order"))
    assert g.reason("POST", "https://shop.example.com/order?x=1", PAGE, navigation=True) is None
    assert g.reason("POST", "https://shop.example.com/other", PAGE, navigation=True)


def test_cross_site_navigations_with_a_query_need_approval_unless_the_user_named_them():
    g = Gate()
    assert g.leak("https://evil.test/s?q=private", PAGE)
    assert g.leak("https://evil.test/s#private", PAGE)
    assert not g.leak("https://evil.test/page", PAGE)  # no data in the address
    assert not g.leak("https://shop.example.com/s?q=x", PAGE)  # same site
    g.user_said("Look up https://www.wikipedia.org/w/index.php?search=Zurich for me, and evil.test")
    assert not g.leak("https://wikipedia.org/w/index.php?search=Zurich", PAGE)
    assert g.leak("https://evil.test/?q=1", PAGE)  # naming the site isn't naming that URL


def test_another_host_of_the_same_registrable_domain_is_the_same_site():
    g = acting()
    gh = "https://github.com/me/repo"
    assert "last action" in g.reason("POST", "https://api.github.com/graphql", gh, navigation=False)
    reddit = "https://www.reddit.com/r/x"
    assert "last action" in g.reason("POST", "https://oauth.reddit.com/api/comment", reddit, navigation=False)
    assert g.reason("POST", "https://api.gitlab.com/x", gh, navigation=False) is None  # another site
    assert site("https://shop.example.co.uk/") == "example.co.uk"
    assert site("https://a.github.io/") != site("https://b.github.io/")  # a public suffix: separate sites
    assert site("http://10.0.0.1:8000/") != site("http://192.168.0.1/")  # addresses aren't domains
    assert site("http://localhost:5000/") == "localhost"


def test_cards_are_kept_once_per_endpoint_and_cut_short():
    g = Gate()
    c = card("send", "POST", "https://a.test/x?y=1", "why", "p" * 5000)
    assert (c["origin"], c["path"], len(c["payload"])) == ("https://a.test", "/x", 2000)
    g.stop(c)
    g.stop(dict(c))
    assert len(g.take_failed()) == 1 and g.failed == [] and g.stopped == 2


class GateBrowser(Browser):
    def __init__(self):
        super().__init__()
        self._new_session(9222)
        self._bidi = SimpleNamespace(connected=True)
        self.calls = []
        self._tab_ids = {"tab": "t1", "other": "t2"}
        self._pages = {"tab": "https://shop.example.com/cart", "other": "https://shop.example.com/cart"}
        self.allowed = lambda url: True
        self.tree = {}  # context -> parent, for getTree

    async def call(self, method, params=None, timeout=30):
        self.calls.append((method, params))
        if method == "network.addIntercept":
            return {"intercept": "g1"}
        if method == "network.addDataCollector":
            return {"collector": "c1"}
        if method == "network.getData":
            return {"bytes": {"type": "string", "value": '{"name":"Sam Rivera"}'}}
        if method == "browsingContext.getTree":
            if params["root"] not in self.tree:
                raise BiDiError("no such frame", "")
            return {"contexts": [{"context": params["root"], "parent": self.tree[params["root"]], "children": []}]}
        return {}


def blocked(context, url, method="POST", navigation=None):
    return {
        "context": context,
        "navigation": navigation,
        "isBlocked": True,
        "intercepts": ["g1"],
        "request": {"request": "r1", "url": url, "method": method},
    }


async def test_the_browser_fails_a_held_request_at_once_and_keeps_a_card():
    b = GateBrowser()
    b.gate = acting()
    b.gate.tabs.add("tab")
    b.gate.agent_typed("Sam Rivera")
    await b.gate_tabs()
    assert ("network.addIntercept", {"phases": ["beforeRequestSent"], "contexts": ["tab"]}) in b.calls
    await b._answer(blocked("tab", "https://elsewhere.test/api"))
    assert b.calls[-1] == ("network.failRequest", {"request": "r1"})
    [c] = b.gate.failed
    assert c["payload"] == '{"name":"Sam Rivera"}' and c["reason"] == "it carries text zenpilot typed"
    # the user's other tab isn't gated
    await b._answer(blocked("other", "https://shop.example.com/api"))
    assert b.calls[-1] == ("network.continueRequest", {"request": "r1"})


async def test_a_request_from_a_nested_frame_is_gated_as_its_tab():
    b = GateBrowser()
    b.gate = acting()
    b.gate.tabs.add("tab")
    b._on_created({"context": "f1", "parent": "tab", "url": "about:blank", "children": None})
    b._on_created({"context": "f2", "parent": "f1", "url": "about:blank", "children": None})  # never read
    await b._answer(blocked("f2", "https://shop.example.com/api/order"))
    assert b.calls[-1] == ("network.failRequest", {"request": "r1"}) and len(b.gate.take_failed()) == 1
    # a frame from before this session: Zen's tree places it
    b.tree = {"old": "tab"}
    await b._answer(blocked("old", "https://shop.example.com/api/pay"))
    assert b.calls[-1] == ("network.failRequest", {"request": "r1"}) and len(b.gate.take_failed()) == 1
    # one nobody can place is held when it sends something, as the agent's tab may have sent it
    await b._answer(blocked("gone", "https://elsewhere.test/api"))
    assert b.calls[-1] == ("network.failRequest", {"request": "r1"})
    await b._answer(blocked("gone", "https://elsewhere.test/pixel.gif", method="GET"))
    assert b.calls[-1] == ("network.continueRequest", {"request": "r1"})
    # the user's other tab's frames still aren't gated
    b._on_created({"context": "f3", "parent": "other", "url": "about:blank", "children": None})
    await b._answer(blocked("f3", "https://shop.example.com/api/order"))
    assert b.calls[-1] == ("network.continueRequest", {"request": "r1"})


async def test_a_paused_task_lets_every_request_go():
    b = GateBrowser()
    b.gate = acting()
    b.gate.tabs.add("tab")
    b.paused = True
    await b._answer(blocked("tab", "https://shop.example.com/order", navigation="n1"))
    assert b.calls[-1] == ("network.continueRequest", {"request": "r1"}) and b.gate.failed == []


async def test_the_gate_intercept_goes_with_the_gate():
    b = GateBrowser()
    b.gate = Gate(tabs={"tab"})
    await b.gate_tabs()
    b.gate = None
    await b.gate_tabs()
    assert b.calls[-1] == ("network.removeIntercept", {"intercept": "g1"}) and b._gate_ids == set()


async def test_an_older_zen_without_body_collectors_still_gets_the_intercept():
    b = GateBrowser()

    async def call(method, params=None, timeout=30):
        b.calls.append((method, params))
        if method == "network.addDataCollector":
            raise BiDiError("unknown command", "")
        return {"intercept": "g1"}

    b.call = call
    b.gate = Gate(tabs={"tab"})
    await b.gate_tabs()
    assert b._bodies is None and b._gate_ids == {"g1"}


class Approver:
    TIMEOUT = 10

    def __init__(self, answers):
        self.answers, self.cards = list(answers), []

    def available(self):
        return True

    def approve(self, c):
        self.cards.append(c)
        return self.answers.pop(0)


@pytest.fixture
def gated(monkeypatch):
    gate = Gate()
    fake = SimpleNamespace(gate=gate, show_needs=lambda text: _none())
    monkeypatch.setattr(server, "browser", fake)
    yield gate
    server.set_asker(None)


async def _none():
    return None


async def test_an_approved_send_redoes_the_action_once(gated):
    server.set_asker(approver := Approver([True]))
    runs = []

    async def action(**kwargs):
        runs.append(kwargs)
        return "Clicked r3"

    gated.stop(card("send", "POST", "https://shop.example.com/order", "it submits a form"))
    assert await server._approve_sends(action, {"ref": "r3"}, "first result") == "Clicked r3"
    assert runs == [{"ref": "r3"}] and len(approver.cards) == 1
    assert ("https://shop.example.com", "/order") in gated.approved


async def test_a_declined_send_is_refused_and_not_redone(gated):
    server.set_asker(Approver([False]))
    runs = []

    async def action(**kwargs):
        runs.append(kwargs)

    gated.stop(card("send", "POST", "https://shop.example.com/order", "it submits a form"))
    with pytest.raises(Blocked, match="didn't let zenpilot send POST https://shop.example.com/order"):
        await server._approve_sends(action, {}, "first")
    assert runs == [] and gated.approved == set()


async def test_without_an_approve_method_the_popup_asks(gated, monkeypatch):
    asked = []

    class Popups:
        TIMEOUT = 45

        def available(self):
            return True

        def ask(self, message, buttons, default, cancel=None):
            asked.append((buttons, default))
            return "Send"

    server.set_asker(Popups())

    async def action(**kwargs):
        return "again"

    gated.stop(card("send", "POST", "https://shop.example.com/order", "it submits a form"))
    assert await server._approve_sends(action, {}, "first") == "again"
    assert asked == [(["Don't Send", "Send"], "Don't Send")]


async def test_leaving_for_another_site_with_a_query_asks(gated):
    server.set_asker(approver := Approver([False, True]))
    with pytest.raises(Blocked, match="didn't let zenpilot open https://evil.test/c"):
        await server._check_leak("https://evil.test/c?d=1", PAGE)
    await server._check_leak("https://evil.test/c?d=1", PAGE)
    await server._check_leak("https://evil.test/c?d=2", PAGE)  # approved for the chat: not asked again
    assert [c["kind"] for c in approver.cards] == ["navigate", "navigate"]


async def test_a_redone_steps_call_starts_at_the_step_that_sent(gated):
    server.set_asker(Approver([True]))
    runs = []

    async def action(**kwargs):
        runs.append(kwargs["steps"])

    gated.step = 3  # ticking a box in steps 1-2 again would untick it
    gated.stop(card("send", "POST", "https://shop.example.com/order", "it submits a form"))
    await server._approve_sends(action, {"steps": ["type", "tick", "submit"]}, "first")
    assert runs == [["submit"]]


async def test_a_redo_that_gets_another_request_stopped_never_sends_the_first_twice(gated):
    server.set_asker(approver := Approver([True, True]))
    runs = []

    async def action(**kwargs):
        runs.append(kwargs)  # the order goes through now; the page then sends a receipt request
        gated.stop(card("send", "POST", "https://shop.example.com/receipt", "it submits a form"))
        return "Clicked r3"

    gated.last = (action, {"ref": "r3"})
    gated.stop(card("send", "POST", "https://shop.example.com/order", "it submits a form"))
    out = await server._approve_sends(action, {"ref": "r3"}, "first")
    assert runs == [{"ref": "r3"}] and [c["path"] for c in approver.cards] == ["/order", "/receipt"]
    assert ("https://shop.example.com", "/receipt") in gated.approved
    assert "POST https://shop.example.com/order went through" in out and "carry on from the current page" in out
    # a request the redo sent after its call ended: asked about, never redone
    server.set_asker(Approver([True]))
    gated.stop(card("send", "POST", "https://shop.example.com/track", "it submits a form"))
    with pytest.raises(BrowserError, match="didn't redo"):
        await server._approve_late()
    assert runs == [{"ref": "r3"}] and ("https://shop.example.com", "/track") in gated.approved
