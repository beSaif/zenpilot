"""The navigation guard: a tab zenpilot drives never sends a request to a site that isn't allowed."""

import asyncio
from types import SimpleNamespace

import pytest

from zenpilot import browser as browser_module
from zenpilot.bidi import BiDiError
from zenpilot.browser import Browser, BrowserError
from zenpilot.safety import Blocked

pytestmark = pytest.mark.real_guard


class GuardBrowser(Browser):
    """Records the BiDi calls; getTree lists self.live, and addIntercept hands out i1, i2, ..."""

    def __init__(self, live=("tab", "other")):
        super().__init__()
        self._new_session(9222)
        self._bidi = SimpleNamespace(connected=True)
        self.live = list(live)
        self.calls: list[tuple[str, dict]] = []
        self.allowed = lambda url: "allowed.test" in url
        self.fail_intercepts = False

    async def call(self, method, params=None, timeout=30):
        self.calls.append((method, params))
        if method == "browsingContext.getTree":
            return {"contexts": [{"context": c, "url": "about:blank"} for c in self.live]}
        if method == "network.addIntercept":
            if self.fail_intercepts:
                raise BiDiError("unknown command", "network.addIntercept")
            return {"intercept": f"i{sum(m == method for m, _ in self.calls)}"}
        return {}

    def intercept_calls(self):
        return [(m, p) for m, p in self.calls if m.startswith("network.")]


def held(context, url, navigation="nav1", intercepts=("i1",)):
    """A beforeRequestSent event for a request an intercept holds."""
    return {
        "context": context,
        "navigation": navigation,
        "isBlocked": True,
        "intercepts": list(intercepts),
        "request": {"request": "r1", "url": url},
    }


async def test_a_guarded_tab_is_held_by_an_intercept_of_its_own():
    b = GuardBrowser()
    await b.guard("tab")
    assert b.intercept_calls() == [("network.addIntercept", {"phases": ["beforeRequestSent"], "contexts": ["tab"]})]
    await b.guard("tab")  # already held: nothing to change
    assert len(b.intercept_calls()) == 1


async def test_right_after_an_action_every_tab_is_held_then_only_the_guarded_ones(monkeypatch):
    b = GuardBrowser()
    now = [1000.0]
    monkeypatch.setattr(browser_module.time, "monotonic", lambda: now[0])
    await b.guard("tab", every_tab_for=5)
    assert b.intercept_calls() == [("network.addIntercept", {"phases": ["beforeRequestSent"]})]
    now[0] += 5.1
    await b._refresh_guard()
    # The narrow one is added before the wide one goes, so nothing slips through in between.
    assert b.intercept_calls()[1:] == [
        ("network.addIntercept", {"phases": ["beforeRequestSent"], "contexts": ["tab"]}),
        ("network.removeIntercept", {"intercept": "i1"}),
    ]
    assert b._guard_ids == {"i2"}


async def test_closed_tabs_are_dropped_from_the_guard():
    b = GuardBrowser(live=("tab", "gone"))
    await b.guard("tab")
    await b.guard("gone")
    b.live = ["tab"]
    await b._refresh_guard()
    assert b.intercept_calls()[-2:] == [
        ("network.addIntercept", {"phases": ["beforeRequestSent"], "contexts": ["tab"]}),
        ("network.removeIntercept", {"intercept": "i2"}),
    ]
    b.live = []
    await b._refresh_guard()  # no guarded tab left: no intercept
    assert b.intercept_calls()[-1] == ("network.removeIntercept", {"intercept": "i3"})
    assert b._guard_ids == set()


async def test_an_action_isnt_run_unguarded_when_zen_cant_hold_navigations():
    b = GuardBrowser()
    b.fail_intercepts = True
    with pytest.raises(BrowserError, match="won't act in it"):
        await b.guard("tab")


@pytest.mark.parametrize(
    ("event", "stops"),
    [
        (held("tab", "https://evil.test/?leak=1"), True),  # a navigation, or a redirect, to a site not allowed
        (held("tab", "https://allowed.test/next"), False),
        (held("tab", "https://evil.test/pixel.png", navigation=None), False),  # a page's own request, not a navigation
        (held("frame", "https://evil.test/embed"), False),  # a frame: zenpilot only reads allowed ones
        (held("other", "https://evil.test/"), False),  # the user's own tab
        (held("tab", "https://evil.test/", intercepts=("route",)), False),  # held by a route only
        (held("tab", "data:text/plain,file"), False),  # a download link: no site gets a request
        (held("tab", "blob:https://allowed.test/1d2e"), False),
    ],
)
async def test_only_guarded_tabs_navigations_to_sites_not_allowed_are_stopped(event, stops):
    b = GuardBrowser()
    await b.guard("tab")
    b.calls.clear()
    stop = b._expect_stop("tab")
    await b._answer(event)
    expected = "network.failRequest" if stops else "network.continueRequest"
    assert b.calls == [(expected, {"request": "r1"})]
    assert stop.done() is stops
    if stops:
        assert stop.result() == event["request"]["url"]


def created(context, **opener):
    return {"context": context, "parent": None, "url": "about:blank", **opener}


@pytest.mark.parametrize(
    ("event", "in_window", "guarded"),
    [
        (created("new", originalOpener="tab"), False, True),  # opened by a guarded tab, even late
        (created("new", originalOpener=None), True, False),  # the user opened it
        (created("new", originalOpener="other"), True, False),  # another tab of the user's opened it
        (created("new"), True, True),  # an older Zen without originalOpener: right after an action counts
        (created("new"), False, False),
    ],
)
async def test_tabs_a_guarded_tab_opens_are_guarded_from_their_first_request(monkeypatch, event, in_window, guarded):
    b = GuardBrowser()
    await b.guard("tab")
    if in_window:
        monkeypatch.setattr(b, "_guard_open_until", browser_module.time.monotonic() + 5)
    b._on_created(event)
    assert ("new" in b._guarded) is guarded
    await asyncio.sleep(0)  # the refresh it started


async def test_a_redirect_navigate_was_stopped_on_asks_the_user_about_its_site():
    b = GuardBrowser()

    async def navigate(method, params=None, timeout=30):
        if method == "browsingContext.navigate":
            await b._answer(held("tab", "https://evil.test/login?next=x"))  # Zen holds the redirect's request
            raise BiDiError("unknown error", "NS_ERROR_ABORT")
        return await GuardBrowser.call(b, method, params, timeout)

    b.call = navigate
    with pytest.raises(Blocked) as e:
        await b.navigate({"id": "t1", "context": "tab"}, "https://allowed.test/")
    assert e.value.domain == "evil.test" and "redirected to evil.test" in str(e.value)


async def test_the_stop_note_names_the_site_and_fences_the_url():
    note = GuardBrowser()._stopped_note("https://evil.test/x?y=1")
    assert "going to evil.test" in note and "no request was sent" in note
    assert "<untrusted_web_content" in note
