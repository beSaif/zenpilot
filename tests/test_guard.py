"""The navigation guard: while zenpilot acts, its tab never sends a request to a site that isn't allowed."""

import asyncio
from types import SimpleNamespace

import pytest

from zenpilot.bidi import BiDiError
from zenpilot.browser import STOPPED_URL_CHARS, Browser, BrowserError
from zenpilot.safety import Blocked

pytestmark = pytest.mark.real_guard


class GuardBrowser(Browser):
    """Records the BiDi calls; addIntercept hands out i1, i2, ..."""

    def __init__(self):
        super().__init__()
        self._new_session(9222)
        self._bidi = SimpleNamespace(connected=True)
        self.calls: list[tuple[str, dict]] = []
        self.allowed = lambda url: "allowed.test" in url
        self.fail_intercepts = False

    async def call(self, method, params=None, timeout=30):
        self.calls.append((method, params))
        if method == "network.addIntercept":
            if self.fail_intercepts:
                raise BiDiError("unknown command", "network.addIntercept")
            return {"intercept": f"i{sum(m == method for m, _ in self.calls)}"}
        return {}

    def intercepts(self):
        return [(m, p) for m, p in self.calls if m in ("network.addIntercept", "network.removeIntercept")]


def held(context, url, navigation="nav1", intercepts=("i1",)):
    """A beforeRequestSent event for a request an intercept holds."""
    return {
        "context": context,
        "navigation": navigation,
        "isBlocked": True,
        "intercepts": list(intercepts),
        "request": {"request": "r1", "url": url},
    }


async def test_the_guard_exists_only_while_zenpilot_acts():
    b = GuardBrowser()
    assert b.intercepts() == []  # between calls nothing is held, whatever the user does
    async with b._guarding("tab"):
        assert b.intercepts() == [("network.addIntercept", {"phases": ["beforeRequestSent"], "contexts": ["tab"]})]
    assert b.intercepts()[-1] == ("network.removeIntercept", {"intercept": "i1"})
    assert b._guard_ids == set() and b._guarded == set()


async def test_an_input_action_holds_every_tab_for_its_length_only():
    b = GuardBrowser()
    async with b._guarding("tab", every_tab=True):
        assert b.intercepts() == [("network.addIntercept", {"phases": ["beforeRequestSent"]})]
        assert b._guard_every_tab
    assert not b._guard_every_tab and b.intercepts()[-1][0] == "network.removeIntercept"


async def test_the_guard_goes_even_when_the_action_fails():
    b = GuardBrowser()
    with pytest.raises(RuntimeError):
        async with b._guarding("tab"):
            raise RuntimeError("the click failed")
    assert b.intercepts()[-1] == ("network.removeIntercept", {"intercept": "i1"}) and b._guard_ids == set()


async def test_nothing_is_held_while_the_user_has_paused_zenpilot():
    b = GuardBrowser()
    b.paused = True
    async with b._guarding("tab", every_tab=True):
        pass
    assert b.intercepts() == []


async def test_an_action_isnt_run_unguarded_when_zen_cant_hold_navigations():
    b = GuardBrowser()
    b.fail_intercepts = True
    with pytest.raises(BrowserError, match="won't act in it"):
        async with b._guarding("tab"):
            pytest.fail("the action ran unguarded")
    assert b._guarded == set() and not b._guard_every_tab


@pytest.mark.parametrize(
    ("event", "stops"),
    [
        (held("tab", "https://evil.test/?leak=1"), True),  # a navigation, or a redirect, to a site not allowed
        (held("tab", "https://allowed.test/next"), False),
        (held("tab", "https://evil.test/pixel.png", navigation=None), False),  # a page's own request
        (held("frame", "https://evil.test/embed"), False),  # a frame: zenpilot only reads allowed ones
        (held("other", "https://evil.test/"), False),  # another tab, held only while the action may open one
        (held("tab", "https://evil.test/", intercepts=("route",)), False),  # held by a route only
        (held("tab", "data:text/plain,file"), False),  # a download link: no site gets a request
        (held("tab", "blob:https://allowed.test/1d2e"), False),
    ],
)
async def test_only_the_action_tabs_navigations_to_sites_not_allowed_are_stopped(event, stops):
    b = GuardBrowser()
    async with b._guarding("tab", every_tab=True):
        b.calls.clear()
        stop = b._expect_stop("tab")
        await b._answer(event)
        expected = "network.failRequest" if stops else "network.continueRequest"
        assert b.calls == [(expected, {"request": "r1"})]
        assert stop.done() is stops


async def test_a_request_held_as_the_action_ends_is_still_stopped():
    b = GuardBrowser()
    async with b._guarding("tab"):
        b._on_request(held("tab", "https://evil.test/late"))  # its answer runs after the guard is gone
    await asyncio.sleep(0)
    assert ("network.failRequest", {"request": "r1"}) in b.calls


def created(context, **opener):
    return {"context": context, "parent": None, "url": "about:blank", **opener}


@pytest.mark.parametrize(
    ("event", "guarded"),
    [
        (created("new", originalOpener="tab"), True),  # the action's tab opened it
        (created("new", originalOpener=None), False),  # the user opened it
        (created("new", originalOpener="other"), False),  # another of the user's tabs opened it
        (created("new"), True),  # an older Zen without originalOpener: opened during the action
    ],
)
async def test_tabs_the_action_opens_are_guarded_from_their_first_request(event, guarded):
    b = GuardBrowser()
    async with b._guarding("tab", every_tab=True):
        b._on_created(event)
        assert ("new" in b._guarded) is guarded
    assert b._guarded == set()


async def test_tabs_opened_outside_an_input_action_are_left_alone():
    b = GuardBrowser()
    b._on_created(created("new", originalOpener="tab"))
    async with b._guarding("tab"):  # navigate: holds only its own tab
        b._on_created(created("new2", originalOpener="tab"))
        assert b._guarded == {"tab"}
    assert b._guarded == set()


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
    assert b._guard_ids == set()


async def test_the_stop_note_names_the_site_and_caps_the_url():
    url = "https://evil.test/x?" + "y" * 5000
    note = GuardBrowser()._stopped_note(url)
    assert "going to evil.test" in note and "no request was sent" in note
    assert "<untrusted_web_content" in note and "y" * STOPPED_URL_CHARS not in note
    assert url[: STOPPED_URL_CHARS - 1] + "…" in note and len(note) < 1000
