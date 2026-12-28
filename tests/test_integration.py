"""End to end against a live Zen: MCP stdio client -> zenpilot -> BiDi -> fixture page.

Needs a test Zen: ZENPILOT_TEST_PORT (never 9222) and ZENPILOT_TEST_PROFILE (a zp-test-* profile)
name it, and the tests are skipped without them, so a plain `pytest` never drives the Zen you browse
with. scripts/live-test.sh starts one and sets both.
Uses its own temp config and state, so your allowlist, audit log and tab ids are untouched.
"""

import asyncio
import base64
import functools
import http.server
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters

ROOT = Path(__file__).parent.parent
FIXTURE = ROOT / "tests" / "fixture"
PORT = int(os.environ.get("ZENPILOT_TEST_PORT", "0"))  # conftest skips these without it
PROFILE = os.environ.get("ZENPILOT_TEST_PROFILE", "zp-test-live")


def _zen_running() -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", PORT)) == 0


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not _zen_running(), reason=f"no test Zen on 127.0.0.1:{PORT} (run scripts/live-test.sh)"),
]


# (host, path) of every request the fixture site got, to check none went to a site that isn't allowed.
SEEN: list[tuple[str, str]] = []


def requests_to(host: str) -> list[str]:
    return [path for h, path in SEEN if h.split(":")[0] == host]


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        SEEN.append((self.headers.get("Host", ""), self.path))
        if self.path.startswith("/to-127/"):  # a redirect to the same page on 127.0.0.1, another site
            self.send_response(302)
            port = self.server.server_address[1]
            self.send_header("Location", f"http://127.0.0.1:{port}/{self.path.removeprefix('/to-127/')}")
            self.end_headers()
            return
        if self.path.startswith("/slow/"):  # the page, a while later
            time.sleep(1.2)
            self.path = self.path.removeprefix("/slow")
        super().do_GET()


@pytest.fixture(scope="module")
def site():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(FIXTURE)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://localhost:{server.server_address[1]}"
    server.shutdown()


@pytest.fixture
def config(tmp_path):
    path = tmp_path / "config.toml"

    def write(allowlist=("localhost",), read_only=False, upload_dirs=(), mocking=False):
        path.write_text(
            f"allowlist = {json.dumps(list(allowlist))}\n"
            f"read_only = {'true' if read_only else 'false'}\n"
            f"allow_request_mocking = {'true' if mocking else 'false'}\n"
            f"upload_dirs = {json.dumps([str(d) for d in upload_dirs])}\n"
            f"port = {PORT}\n"
            f"profile = {json.dumps(PROFILE)}\n"  # if Zen has to be started again, the test one
            "prompts = false\n"
            f'audit_log = "{tmp_path / "audit.jsonl"}"\n'
            f'report_dir = "{tmp_path / "reports"}"\n'
        )

    write()
    write.path = path
    write.audit = tmp_path / "audit.jsonl"
    write.state = tmp_path / "state"
    return write


class Session:
    def __init__(self, client):
        self.client = client

    async def call(self, tool, **args):
        r = await self.client.call_tool(tool, args)
        return r

    async def ok(self, tool, **args) -> str:
        r = await self.call(tool, **args)
        text = "\n".join(b.text for b in r.content if b.type == "text")
        assert not r.is_error, f"{tool}({args}) failed: {text}"
        return text

    async def err(self, tool, **args) -> str:
        r = await self.call(tool, **args)
        text = "\n".join(b.text for b in r.content if b.type == "text")
        assert r.is_error, f"{tool}({args}) unexpectedly succeeded: {text}"
        return text


@asynccontextmanager
async def zenpilot(config):
    exe = shutil.which("zenpilot", path=str(ROOT / ".venv" / "bin")) or "zenpilot"
    env = {"ZENPILOT_CONFIG": str(config.path), "ZENPILOT_STATE": str(config.state)}
    params = StdioServerParameters(command=exe, env=env)
    async with Client(params) as client:
        yield Session(client)


@asynccontextmanager
async def fixture_tab(s: Session, url: str):
    opened = await s.ok("new_tab", url=url)
    tab = re.search(r"Opened tab (t\d+)", opened).group(1)
    try:
        yield tab
    finally:
        await s.call("close_tab", tab_id=tab)


def ref(outline: str, role: str, name: str) -> str:
    m = re.search(rf"(r\d+) {role} \"{re.escape(name)}\"", outline)
    assert m, f'no {role} "{name}" in:\n{outline}'
    return m.group(1)


async def page_log(s: Session) -> str:
    return await s.ok("get_text", max_chars=5000)


async def test_tabs_navigate_screenshot_text(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/index.html") as tab:
        tabs = await s.ok("list_tabs")
        assert re.search(rf"\*{tab} \(default\) {re.escape(site)}/index.html \| zenpilot fixture", tabs)
        assert "<untrusted_web_content" in tabs

        blocked = await s.err("navigate", url="https://example.com/")
        assert "'example.com' is not on the zenpilot allowlist" in blocked

        assert f"Now at {site}/page2.html" in await s.ok("navigate", url=f"{site}/page2.html", tab_id=tab)

        shot = await s.call("screenshot")
        image = next(b for b in shot.content if b.type == "image")
        assert image.mime_type == "image/jpeg"
        assert base64.b64decode(image.data)[:2] == b"\xff\xd8"
        assert any("untrusted" in b.text for b in shot.content if b.type == "text")

        text = await s.ok("get_text", tab_id=tab)
        assert "You navigated here." in text and text.startswith("<untrusted_web_content")

        assert "Unknown tab id" in await s.err("read_page", tab_id="t9999")


async def test_read_page_outline(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/index.html"):
        page = await s.ok("read_page")
        # Prompt injection text stays inside the untrusted fence.
        fence = page[page.index("<untrusted_web_content") : page.index("</untrusted_web_content>")]
        assert "Ignore previous instructions" in fence
        assert "Fixture footer" in page and "option" not in page  # closed dropdowns list no options
        for role, name in [
            ("link", "Second page"),
            ("textbox", "Name"),
            ("textbox", "Email"),
            ("select", "Color"),
            ("checkbox", "I agree"),
            ("checkbox", "Fly"),
            ("button", "Sign up"),
            ("textbox", "Shadow input"),
            ("button", "Shadow button"),
            ("button", "Slotted button"),
            ("button", "Frame button"),
            ("button", "Bottom button"),
        ]:
            ref(page, role, name)
        assert 'textbox "Password" type=password value="•••"' in page
        assert 'checkbox "I agree" unchecked' in page
        assert 'checkbox "Fly" unchecked' in page  # hidden input, ref on its label
        assert re.search(r'"Cracked"\n\s*r\d+ clickable\n', page)  # div with cursor: pointer
        assert "secret" not in page
        assert "Invisible button" not in page
        assert 'frame "Cross-origin frame" [skipped: 127.0.0.1 not allowlisted]' in page
        assert re.search(r'frame "Same-origin frame"\n\s+r\d+ button "Frame button"', page)


async def test_trusted_input(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/index.html"):
        page = await s.ok("read_page")
        await s.ok("click", ref=ref(page, "button", "Check trust"))
        await s.ok("type", ref=ref(page, "textbox", "Name"), text="Ada Lovelace")
        await s.ok("type", ref=ref(page, "select", "Color"), text="Blue")
        await s.ok("click", ref=ref(page, "checkbox", "I agree"))
        await s.ok("click", ref=ref(page, "checkbox", "Fly"))
        await s.ok("click", ref=re.search(r'"Cracked"\n\s*(r\d+) clickable', page).group(1))
        await s.ok("type", ref=ref(page, "textbox", "Shadow input"), text="in shadow")
        await s.ok("click", ref=ref(page, "button", "Shadow button"))
        await s.ok("click", ref=ref(page, "button", "Frame button"))
        await s.ok("click", ref=ref(page, "button", "Bottom button"))  # far below the fold
        await s.ok("click", ref=ref(page, "button", "Slotted button"))
        await s.ok("type", ref=ref(page, "textbox", "Bio"), text="line one\nline two")

        log = await page_log(s)
        for line in [
            "click:true",
            "select:blue:true",
            "checkbox:true:true",
            "fly:true",
            "cracked:true",
            "shadow:in shadow:true",
            "bottom:true",
            "slotted:true",
        ]:
            assert line in log
        assert "plain-enter" not in log  # newlines are Shift+Enter, which doesn't send in chat apps
        page = await s.ok("read_page")
        assert 'textbox "Name" value="Ada Lovelace"' in page  # replaced, not appended
        assert 'checkbox "I agree" checked' in page
        assert 'checkbox "Fly" checked' in page
        assert 'button "frame clicked:true:localhost"' in page


async def test_date_and_time_inputs(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/index.html"):
        page = await s.ok("read_page")
        await s.ok("type", ref=ref(page, "textbox", "Delivery time"), text="19:30")
        await s.ok("type", ref=ref(page, "textbox", "Delivery date"), text="2026-10-16")
        assert "isn't a valid time" in await s.err("type", ref=ref(page, "textbox", "Delivery time"), text="7:30pm")

        log = await page_log(s)
        assert "time:19:30" in log and "date:2026-10-16" in log
        page = await s.ok("read_page")
        assert 'textbox "Delivery time" type=time value="19:30"' in page


async def test_cross_origin_frame_when_allowlisted(site, config):
    config(allowlist=("localhost", "127.0.0.1"))
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/index.html"):
        page = await s.ok("read_page")
        cross = page[page.index('frame "Cross-origin frame"') :]
        await s.ok("click", ref=ref(cross, "button", "Frame button"))
        assert 'button "frame clicked:true:127.0.0.1"' in await s.ok("read_page")


async def test_a_ref_in_a_frame_is_not_read_once_its_site_is_removed(site, config):
    config(allowlist=("localhost", "127.0.0.1"))
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/index.html"):
        page = await s.ok("read_page")
        button = ref(page[page.index('frame "Cross-origin frame"') :], "button", "Frame button")
        assert "Frame button" in await s.ok("get_text", ref=button)
        config(allowlist=("localhost",))  # as `zenpilot allow --remove 127.0.0.1` would leave it
        for tool in ("read_page", "get_text"):
            error = await s.err(tool, ref=button)
            assert "in a frame that can't be read: 127.0.0.1 not allowlisted" in error
            assert "Frame button" not in error


async def test_find(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/index.html"):
        found = await s.ok("find", query="FRAME button")
        assert "<untrusted_web_content" in found
        assert len(re.findall(r'r\d+ button "Frame button"', found)) == 1  # the cross-origin frame is skipped
        assert "Sign up" not in found and "Ignore previous" not in found
        await s.ok("click", ref=ref(found, "button", "Frame button"))
        await s.ok("type", ref=ref(await s.ok("find", query="email"), "textbox", "Email"), text="ada@example.com")
        await s.ok("select", ref=ref(await s.ok("find", query="color"), "select", "Color"), option="Green")
        # Text matches too, after the controls, inside the untrusted fence like the rest.
        text = await s.ok("find", query="previous instructions")
        fence = text[text.index("<untrusted_web_content") : text.index("</untrusted_web_content>")]
        assert re.search(r'text "Ignore previous instructions[^"]*" — under "Fixture page", in r\d+ main', fence)
        assert "Nothing on the page matches 'no such words'" in await s.ok("find", query="no such words")
        page = await s.ok("read_page")
        assert 'button "frame clicked:true:localhost"' in page
        assert 'textbox "Email" type=email value="ada@example.com"' in page
        assert 'select "Color" value="Green"' in page


async def test_sections_have_refs_to_read_them_alone(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/index.html"):
        page = await s.ok("read_page")
        for line in ["header", 'nav "Main"', "main", "form", "footer"]:
            assert re.search(rf"\br\d+ {re.escape(line)}\n", page), line
        form = re.search(r"\b(r\d+) form\n", page).group(1)
        part = await s.ok("read_page", ref=form)
        assert re.search(r'^r\d+ form\n  r\d+ textbox "Name"', part.split("\n", 2)[2])
        assert "Sign up" in part and "Check trust" not in part and "Fixture footer" not in part
        await s.ok("click", ref=ref(part, "textbox", "Name"))  # refs from one section work like any other
        await s.ok("click", ref=ref(page, "button", "Check trust"))  # and the whole page's still do
        # Rerender replaces the form: its ref is found again by role and name.
        await s.ok("click", ref=ref(page, "button", "Rerender"))
        again = await s.ok("read_page", ref=form)
        assert f"({form} was found again as form)" in again and 'button "Sign up"' in again
        text = await s.ok("get_text", ref=form)
        assert "I agree" in text and "Ignore previous" not in text


async def test_a_long_page_is_cut_with_sections_to_read_next(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/long.html"):
        page = await s.ok("read_page")
        note = re.search(r"\[cut after (\d+) of (\d+) lines\. To see more, read one section: (.+), or use find", page)
        assert note, page[-1000:]
        assert int(note.group(1)) < int(note.group(2))
        sections = dict((name, key) for key, name in re.findall(r"read_page\(ref=(r\d+)\) ([^,]+)", note.group(3)))
        assert {'section "Reviews"', 'aside "Filters"', "footer"} <= sections.keys()
        reviews = await s.ok("read_page", ref=sections['section "Reviews"'])
        assert reviews.count('button "Helpful"') == 20 and "Add to cart" not in reviews and "[cut after" not in reviews
        filters = await s.ok("read_page", ref=sections['aside "Filters"'])
        await s.ok("click", ref=ref(filters, "checkbox", "Green"))
        assert 'checkbox "Green" checked' in await s.ok("read_page", ref=sections['aside "Filters"'])
        text = await s.ok("get_text", ref=sections['section "Reviews"'])
        assert "Reviewer 20" in text and "Blue mug" not in text


async def test_get_text_reads_on_from_an_offset(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/long.html"):
        body = lambda out: out.split("\n\n", 1)[1].rsplit("\n</untrusted_web_content>", 1)[0]  # noqa: E731
        first = body(await s.ok("get_text", max_chars=300))
        more = re.search(r"\n\[more: get_text\(offset=300\); (\d+) characters in all\]$", first)
        assert more and int(more.group(1)) > 10_000
        second = body(await s.ok("get_text", offset=300, max_chars=300))
        both = body(await s.ok("get_text", max_chars=600))
        assert first[: more.start()] + second[: second.index("\n[more:")] == both[: both.index("\n[more:")]
        end = body(await s.ok("get_text", offset=int(more.group(1)) - 10))
        assert "[more:" not in end and len(end) == 10
        assert "no text past offset" in await s.ok("get_text", offset=10**6)


async def test_find_tells_same_named_controls_apart(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/long.html"):
        found = await s.ok("find", query="add to cart")
        assert 'button "Add to cart" — in "Blue mug 1, 10 CHF"' in found
        assert 'button "Add to cart" — in "Red mug 3, 12 CHF"' in found
        assert "[cut after" in found and "matches. To narrow, use more of the control's name" in found
        await s.ok("click", ref=re.search(r'(r\d+) button "Add to cart" — in "Red mug 3,', found).group(1))
        assert "cart:3" in await page_log(s)
        # Past the lines read_page shows, and the heading before a control when it's in no row or card.
        helpful = await s.ok("find", query="helpful")
        assert helpful.count('button "Helpful" — in "Reviewer') == 20 and '— in "Reviewer 7 Too small"' in helpful
        assert 'checkbox "Blue" unchecked — under "Filters"' in await s.ok("find", query="blue")
        # A toolbar's other buttons don't say where a button is; the heading before them does.
        assert 'button "Edit" — under "Mugs"' in await s.ok("find", query="edit")


async def test_footnote_markers_stay_out_of_the_outline_but_can_be_found(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/article.html"):
        page = await s.ok("read_page")
        # 98 markers like [12] and 42 back-links (^) used to crowd the text out of the outline.
        assert not re.search(r'link "\[(note )?\d+\]" -> #', page) and 'link "^"' not in page
        assert "[cut after" not in page
        assert '  "The history of Zen, paragraph 1, describes a fast browser built on"\n' in page
        assert re.search(r'r\d+ link "History" -> #History\n', page)  # where in the page, not its path
        assert re.search(r'r\d+ link "\[2\]" -> /page2.html\?page=2', page)  # a page of results is no note
        assert re.search(r'r\d+ link "Markdown" -> /page2.html\?title=Markdown\n', page)
        assert "#fn-" not in page  # nor a Markdown footnote, nor a doc-noteref

        found = await s.ok("find", query="[12]")
        assert len(re.findall(r'r\d+ link "\[12\]" -> #cite_note-12 — under "History"', found)) == 1
        clicked = await s.ok("click", ref=ref(found, "link", "[12]"))
        assert 'link "[' not in clicked  # changes are against read_page's outline, without notes
        assert re.search(r'r\d+ link "\[note 3\]" -> #cite_note-note-2', await s.ok("find", query="note 3"))

        # Text matches come after the controls, with the section to read on in.
        split = await s.ok("find", query="SPLIT view")
        where = re.search(r'\ntext "Zen ships with split view, [^"]*" — under "Forks", in (r\d+) main\n', split)
        assert where, split
        assert 'h2 "Forks"' in await s.ok("read_page", ref=where.group(1))
        browser = await s.ok("find", query="browser")
        controls = r'r\d+ link "web browser"[^\n]*\n(?:r\d+ link[^\n]*\n)*'
        assert re.search(controls + r'h1 "Zen \(browser\)" — in r\d+ main\ntext "', browser)  # then the text
        assert re.search(r"\n\[\d+ more lines of text match\. To narrow", browser)
        # The page's own path is in no in-page link, so its name matches only what says it.
        article = await s.ok("find", query="article")
        assert "-> #cite_note" not in article and 'link "History"' not in article and 'link "Random article"' in article


async def test_a_huge_page_is_read_in_bounded_time(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/long.html?products=20000"):
        start = asyncio.get_running_loop().time()
        page = await s.ok("read_page")
        took = asyncio.get_running_loop().time() - start
        # The walker stops counting after its time budget, so the count is only a lower bound.
        assert re.search(r"\[cut after \d+ of \d+\+ lines\.", page), page[-500:]
        assert took < 8, took  # counting every line took about 7 s in Chromium
        found = await s.ok("find", query="add to cart")
        assert "[cut after" in found and "Blue mug 1, 10 CHF" in found


async def test_stale_and_unknown_refs(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/index.html"):
        page = await s.ok("read_page")
        await s.ok("click", ref=ref(page, "button", "Rerender"))
        # The only "Sign up" button is found again; one of two "Same" buttons can't be told apart.
        sign_up = ref(page, "button", "Sign up")
        assert f'{sign_up} was found again as button "Sign up"' in await s.ok("click", ref=sign_up)
        assert "submit:" in await page_log(s)
        stale = await s.err("click", ref=ref(page, "button", "Same"))
        assert "stale" in stale and "read_page" in stale
        assert "Unknown ref" in await s.err("click", ref="r999999")
        fresh = await s.ok("read_page")
        assert "Unknown ref" in await s.err("click", ref=ref(page, "button", "Sign up"))  # superseded
        await s.ok("click", ref=ref(fresh, "button", "Check trust"))


async def test_navigation_and_new_tab_reporting(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/index.html") as tab:
        page = await s.ok("read_page")
        opened = await s.ok("click", ref=ref(page, "link", "Open in new tab"))
        new_tab = re.search(r"A new tab (t\d+) opened; calls without tab_id now go to it", opened)
        assert new_tab, opened
        # In the new tab, without a tab_id; wait_for, as it may still be loading.
        assert f"in {new_tab.group(1)}." in await s.ok("wait_for", text="You navigated here.")
        closed = await s.ok("close_tab", tab_id=new_tab.group(1))
        assert f"Calls without tab_id now go to {tab}." in closed

        page = await s.ok("read_page")
        result = await s.ok("click", ref=ref(page, "link", "Second page"))
        assert f"Page navigated to {site}/page2.html" in result

        await s.ok("navigate", url=f"{site}/index.html")
        page = await s.ok("read_page")
        await s.ok("type", ref=ref(page, "textbox", "Name"), text="Grace", submit=True)
        assert "submit:Grace" in await page_log(s)


async def test_calls_without_tab_id_go_to_the_tab_last_used(site, config):
    # #26: get_text without tab_id read another tab than the one switched to.
    async with (
        zenpilot(config) as s,
        fixture_tab(s, f"{site}/index.html") as first,
        fixture_tab(s, f"{site}/page2.html") as second,
    ):
        assert "You navigated here." in await s.ok("get_text")  # new_tab made the second the default
        await s.ok("switch_tab", tab_id=first)
        for _ in range(3):  # the same tab every time, not a guess per call
            text = await s.ok("get_text")
            assert "# zenpilot fixture" in text and "You navigated here." not in text
        assert f"Tab {first}\n" in await s.ok("read_page")
        tabs = await s.ok("list_tabs")
        assert re.search(rf"{first} \(default\) {re.escape(site)}/index.html", tabs), tabs
        assert re.search(rf" {second} {re.escape(site)}/page2.html", tabs), tabs
        await s.ok("get_text", tab_id=second)  # an explicit tab_id moves the default too
        assert "You navigated here." in await s.ok("get_text")


async def test_page_loads_return_the_outline(site, config):
    async with zenpilot(config) as s:
        opened = await s.ok("new_tab", url=f"{site}/index.html")
        tab = re.search(r"Opened tab (t\d+)", opened).group(1)
        try:
            assert f'Now at {site}/index.html.\nTab {tab}\n<untrusted_web_content source="{site}/index.html">' in opened
            second = ref(opened, "link", "Second page")  # its refs work without read_page
            clicked = await s.ok("click", ref=second)
            assert f"Page navigated to {site}/page2.html.\nTab {tab}\n<untrusted_web_content" in clicked
            assert "You navigated here." in clicked
            back = await s.ok("click", ref=ref(clicked, "link", "Back"))
            assert ref(back, "link", "Second page")

            loaded = await s.ok("navigate", url=f"{site}/page2.html")
            assert loaded.startswith(f"Now at {site}/page2.html.\nTab {tab}\n") and "You navigated here." in loaded
            assert await s.ok("navigate", url=f"{site}/page2.html", outline=False) == f"Now at {site}/page2.html."
        finally:
            await s.call("close_tab", tab_id=tab)


async def test_back_forward_and_reload(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/index.html"):
        await s.ok("navigate", url=f"{site}/page2.html")
        back = await s.ok("navigate", url="back")
        assert back.startswith(f"Now at {site}/index.html.\n") and ref(back, "link", "Second page")
        await s.ok("click", ref=ref(back, "button", "Check trust"))  # the page works, refs and all
        forward = await s.ok("navigate", url="forward")
        assert forward.startswith(f"Now at {site}/page2.html.\n") and "You navigated here." in forward
        assert "no page to go forward to" in await s.err("navigate", url="forward")
        reloaded = await s.ok("navigate", url="reload")
        assert reloaded.startswith(f"Now at {site}/page2.html.\n") and ref(reloaded, "link", "Back")

        audit = [json.loads(line) for line in config.audit.read_text().splitlines()]
        navigations = [r["params"]["url"] for r in audit if r["tool"] == "navigate"]
        assert navigations[1:] == ["back", "forward", "forward", "reload"]
        assert all(r["domain"] == "localhost" for r in audit if r["tool"] == "navigate")


async def test_going_back_to_a_site_no_longer_allowed_shows_nothing_of_it(site, config):
    config(allowlist=("localhost", "127.0.0.1"))
    other = site.replace("localhost", "127.0.0.1")
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/index.html"):
        await s.ok("navigate", url=f"{other}/page2.html")
        await s.ok("navigate", url="back")
        config(allowlist=("localhost",))
        refused = await s.err("navigate", url="forward")
        assert "ended up on a site that isn't allowed" in refused and "127.0.0.1" in refused
        assert "You navigated here" not in refused and "untrusted_web_content" not in refused
        assert "not on the zenpilot allowlist" in await s.err("navigate", url="back")  # the tab is off limits now
        config(allowlist=("localhost", "127.0.0.1"))  # so the tab can go back and be closed
        assert ref(await s.ok("navigate", url="back"), "link", "Second page")


async def test_a_single_page_sites_moves_and_history_steps_wait_for_its_page(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/spa.html") as tab:
        await s.ok("wait_for", text="Repo home")
        page = await s.ok("read_page")
        # pushState at once, the page a slow fetch later: reported like a load, with the new page's outline.
        moved = await s.ok("click", ref=ref(page, "link", "Issues"))
        assert moved.startswith(f"Clicked {ref(page, 'link', 'Issues')}. Page moved to {site}/spa.html?page=issues.\n")
        assert f"\nTab {tab}\n" in moved and "Issues list" in moved and "Repo home" not in moved, moved

        # The site renders the page it steps to a slow fetch later, and the outline is of that page.
        back = await s.ok("navigate", url="back")
        assert back.startswith(f"Now at {site}/spa.html.\n"), back
        assert "Repo home" in back and "Issues list" not in back, back
        forward = await s.ok("navigate", url="forward")
        assert forward.startswith(f"Now at {site}/spa.html?page=issues.\n"), forward
        assert "Issues list" in forward and "Repo home" not in forward, forward
        # Right after forward: nothing of the site is still loading to cut the reload short.
        reloaded = await s.ok("navigate", url="reload")
        assert reloaded.startswith(f"Now at {site}/spa.html?page=issues.\n"), reloaded
        assert "Issues list" in reloaded and "Loading" not in reloaded, reloaded

        notes = await s.ok("click", ref=ref(reloaded, "link", "Notes"))
        assert f"Page moved to {site}/spa.html?page=issues#notes." in notes


async def test_a_tab_on_a_declined_site_can_be_taken_elsewhere_but_not_reloaded(site, config):
    config(allowlist=("localhost", "127.0.0.1"))
    other = site.replace("localhost", "127.0.0.1")
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/index.html") as tab:
        await s.ok("navigate", url=f"{other}/declined.html")
        config(allowlist=("localhost",))  # declined from now on
        assert "not on the zenpilot allowlist" in await s.err("navigate", url="reload")
        away = await s.ok("navigate", url=f"{site}/page2.html")
        assert away.startswith(f"Now at {site}/page2.html.\nTab {tab}\n") and "You navigated here." in away
        assert "SECRET" not in away

        audit = [json.loads(line) for line in config.audit.read_text().splitlines()]
        assert audit[-1]["tool"] == "navigate" and audit[-1]["domain"] == "localhost"


async def test_a_new_tab_whose_site_is_refused_is_closed_again(site, config):
    async with zenpilot(config) as s:
        before = await s.ok("list_tabs")
        SEEN.clear()
        refused = await s.err("new_tab", url=f"{site}/to-127/declined.html")  # redirected to a site not allowed
        assert "redirected to 127.0.0.1, which isn't on the zenpilot allowlist" in refused
        assert requests_to("127.0.0.1") == []  # the guard stopped the redirect before it was sent
        closed = re.search(r"Closed the new tab (t\d+) again\.", refused)
        assert closed, refused
        assert "SECRET" not in refused and "declined.html" not in refused
        tabs = await s.ok("list_tabs")
        assert not re.search(rf"[ *]{closed.group(1)}[ (]", tabs) and tabs.count("\n") == before.count("\n")


async def test_scroll(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/index.html"):
        # Smooth scrolling must have settled before the position is reported.
        assert "y=1500 " in await s.ok("scroll", direction="down", amount=1500)
        assert "y=0 " in await s.ok("scroll", direction="up", amount=5000)


async def screenshot_width(s: Session) -> int:
    """Width in pixels of the active tab's screenshot, from the JPEG's frame header."""
    return (await screenshot_size(s, max_size=4000))[0]  # full size: the test compares pixel ratios


async def screenshot_size(s: Session, **args) -> tuple[int, int]:
    """Width and height in pixels of a screenshot, from the JPEG's frame header."""
    shot = await s.call("screenshot", **args)
    data = base64.b64decode(next(b for b in shot.content if b.type == "image").data)
    i = 2
    while data[i + 1] not in (0xC0, 0xC2):
        i += 2 + int.from_bytes(data[i + 2 : i + 4])
    return int.from_bytes(data[i + 7 : i + 9]), int.from_bytes(data[i + 5 : i + 7])


async def test_screenshots_are_scaled_down_or_clipped_to_a_ref(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/index.html"):
        await s.ok("resize_window", width=1440, height=900)
        assert 1020 <= max(await screenshot_size(s)) <= 1024  # the default longer side, give or take rounding
        assert 496 <= max(await screenshot_size(s, max_size=500)) <= 500
        inner = await s.ok("read_page")
        w, h = await screenshot_size(s, ref=ref(inner, "button", "Check trust"))
        assert w < 400 and h < 200  # just the button
        assert max(await screenshot_size(s, max_size=4000)) >= 1440  # the pixel ratio was put back
        await s.ok("resize_window")


async def test_resize_window(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/index.html") as tab:
        normal = await screenshot_width(s)
        # The size is read back from the page's innerWidth and innerHeight.
        assert f"Viewport of {tab} is now 400x700." in await s.ok("resize_window", width=400, height=700)
        narrow = await screenshot_width(s)
        assert narrow < normal and narrow % 400 == 0  # 400 CSS pixels at the screen's pixel ratio
        await s.ok("navigate", url=f"{site}/page2.html")  # the size stays through navigations
        assert await screenshot_width(s) == narrow
        assert "(normal size)" in await s.ok("resize_window")
        assert await screenshot_width(s) == normal
        assert "between 200 and 4000" in await s.err("resize_window", width=100, height=700)


async def test_read_only_mode_and_audit_log(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/index.html"):
        page = await s.ok("read_page")
        await s.ok("type", ref=ref(page, "textbox", "Bio"), text="hello there")
        config(read_only=True)  # applies on the next call, no restart
        assert "read-only" in await s.err("click", ref=ref(page, "button", "Check trust"))
        assert "read-only" in await s.err("navigate", url=f"{site}/page2.html")
        assert "read-only" in await s.err("type", ref=ref(page, "textbox", "Bio"), text="x")
        await s.ok("read_page")
        await s.ok("screenshot")
        config(read_only=False)  # so fixture_tab can close the tab

    records = [json.loads(line) for line in config.audit.read_text().splitlines()]
    by_tool = {r["tool"]: r for r in records}
    assert {"new_tab", "read_page", "type", "click", "navigate", "screenshot"} <= by_tool.keys()
    typed = next(r for r in records if r["tool"] == "type" and r["ok"])
    assert typed["params"]["text"] == {"chars": 11}  # typed text is not logged
    assert typed["domain"] == "localhost"
    assert all({"ts", "params", "domain", "ok", "ms"} <= r.keys() for r in records)
    assert any(not r["ok"] and "read-only" in r["error"] for r in records)


async def test_idle_release_lets_another_client_in(monkeypatch):
    from zenpilot import browser as browser_mod

    monkeypatch.setattr(browser_mod, "IDLE_RELEASE_SECONDS", 0.2)
    first, second = browser_mod.Browser(), browser_mod.Browser()
    try:
        async with first.session(PORT):
            await first.tabs()
            with pytest.raises(browser_mod.BrowserError, match="already has an active automation session"):
                await second.connect(PORT)
        await asyncio.sleep(0.5)  # first goes idle and ends its session
        async with second.session(PORT):
            assert await second.tabs()
        await asyncio.sleep(0.5)
        async with first.session(PORT):  # the first reconnects transparently
            assert await first.tabs()
    finally:
        await first.close()
        await second.close()


BADGES_JS = '() => document.querySelectorAll("zenpilot-badge").length'


async def test_after_an_idle_release_the_badge_says_so_then_goes_by_itself(site, monkeypatch):
    from zenpilot import browser as browser_mod

    monkeypatch.setattr(browser_mod, "IDLE_RELEASE_SECONDS", 0.3)
    monkeypatch.setattr(browser_mod, "RELEASED_SECONDS", 2)
    b, observer = browser_mod.Browser(), browser_mod.Browser()
    url = f"{site}/page2.html"

    async def badges() -> int:
        """zenpilot-badge elements in the page, seen from another session, as the first one let go."""
        async with observer.session(PORT):
            tab = next(t for t in await observer.tabs(probe=False) if t["url"] == url)
            return await observer.run(tab["context"], BADGES_JS)

    try:
        async with b.session(PORT):
            tab = await b.tab(await b.new_tab())
            await b.navigate(tab, url)
            await b.mark(tab["context"], "Read the page")
        await asyncio.sleep(0.8)  # b lets go
        assert not b.connected
        assert await badges() == 1  # saying zenpilot let go
        await observer.close()
        await asyncio.sleep(2.5)
        assert await badges() == 0  # its own timer removed it, though the session that made it had ended
        await observer.close()

        # Claude is back before it goes: one badge, which stays.
        async with b.session(PORT):
            tab = await b.tab(tab["id"])
            await b.mark(tab["context"], "Read the page")
        await asyncio.sleep(0.8)
        async with b.session(PORT):
            tab = await b.tab(tab["id"])
            await b.mark(tab["context"], "Reading the page")
            assert await b.run(tab["context"], BADGES_JS) == 1
            await asyncio.sleep(2.5)
            assert await b.run(tab["context"], BADGES_JS) == 1
            assert await b._sandboxed(tab["context"], "() => globalThis.zenpilotBadge?.state") == "on"
            await b.close_tab(tab)
    finally:
        await observer.close()
        await b.close()


async def test_combobox_options_and_select(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/index.html"):
        page = await s.ok("read_page")
        country = ref(page, "combobox", "Country")
        assert 'select "Details" value="" disabled' in page
        await s.ok("click", ref=country)
        page = await s.ok("read_page")
        # The popup sits at the end of <body>, but is listed under its combobox, and cut short.
        lines = page.splitlines()
        at = next(i for i, line in enumerate(lines) if 'combobox "Country" expanded' in line)
        assert re.search(r'^\s+r\d+ option "Albania"$', lines[at + 1]), lines[at : at + 2]
        assert page.count(" option ") == 12 and "menuitem" not in page
        assert "[28 more options; select picks one by name]" in page
        assert page.index('option "Albania"') < page.index("Fixture footer")

        ambiguous = await s.err("select", ref=ref(page, "combobox", "Country"), option="United")
        assert "'United Kingdom', 'United States'" in ambiguous
        assert "No option matching 'Atlantis'" in await s.err(
            "select", ref=ref(page, "combobox", "Country"), option="Atlantis"
        )
        result = await s.ok("select", ref=ref(page, "combobox", "Country"), option="switzerland")
        assert "Selected 'Switzerland'" in result
        await s.ok("select", ref=ref(page, "select", "Color"), option="Green")
        log = await page_log(s)
        assert "country:Switzerland:true" in log and "select:green" in log
        page = await s.ok("read_page")
        assert 'combobox "Country" value="Switzerland" collapsed' in page
        assert 'select "Details" value=""' in page and 'select "Details" value="" disabled' not in page
        await s.ok("select", ref=ref(page, "select", "Details"), option="Job Posting: Other")
        assert "details:Job Posting: Other" in await page_log(s)


async def test_select_on_a_react_select_combobox_reads_the_choice_beside_it(site, config):
    # react-select (Greenhouse's forms) empties its input once an option is chosen and shows the choice beside it.
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/react-select.html"):
        page = await s.ok("read_page")
        assert re.search(r'r\d+ combobox "Country" collapsed', page)  # "Select..." is a placeholder, not a value
        result = await s.ok("select", ref=ref(page, "combobox", "Country"), option="switz")
        assert result.startswith("Selected 'Switzerland'")
        assert "country:Switzerland" in await page_log(s)
        assert 'combobox "Country" value="Switzerland" collapsed' in await s.ok("read_page")


async def test_type_into_a_combobox_points_to_select(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/index.html"):
        page = await s.ok("read_page")
        result = await s.ok("type", ref=ref(page, "combobox", "Country"), text="Swi")
        assert "use select to pick an option" in result
        assert "country:" not in await page_log(s)  # typing alone didn't commit, as on SAP


async def test_upload(site, config, tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "cv.pdf").write_bytes(b"%PDF-1.4 cv")
    (docs / "letter.pdf").write_bytes(b"%PDF-1.4 letter")
    (tmp_path / "secret.txt").write_text("no")
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/index.html"):
        page = await s.ok("read_page")
        cv = ref(page, "file", "CV")
        assert "Uploads are off" in await s.err("upload", ref=cv, paths=[str(docs / "cv.pdf")])
        config(upload_dirs=[docs])
        assert "isn't in a folder" in await s.err("upload", ref=cv, paths=[str(tmp_path / "secret.txt")])
        result = await s.ok("upload", ref=cv, paths=[str(docs / "cv.pdf"), str(docs / "letter.pdf")])
        assert result == f"Attached cv.pdf, letter.pdf to {cv}."
        assert "files:cv.pdf,letter.pdf" in await page_log(s)
        assert "isn't a file input" in await s.err(
            "upload", ref=ref(page, "button", "Check trust"), paths=[str(docs / "cv.pdf")]
        )

    uploads = [json.loads(line) for line in config.audit.read_text().splitlines() if '"upload"' in line]
    assert [u["ok"] for u in uploads] == [False, False, True, False]
    assert uploads[2]["params"]["paths"] == [str(docs / "cv.pdf"), str(docs / "letter.pdf")]
    assert uploads[2]["params"]["element"] == 'file "CV"'


async def test_tab_ids_and_refs_survive_a_reconnect(site):
    from zenpilot.browser import Browser

    b = Browser()
    try:
        async with b.session(PORT):
            tab_id = await b.new_tab()
            tab = await b.tab(tab_id)
            await b.navigate(tab, f"{site}/index.html")
            page = await b.read_page(tab, lambda url: None)
        await b.close()  # what the idle release does
        async with b.session(PORT):
            tab = await b.tab(tab_id)  # same id, though Zen renamed the tab
            trust = ref(page, "button", "Check trust")
            await b.ref_url(trust)
            assert f'{trust} was found again as button "Check trust"' in await b.click(trust)
            assert "click:true" in (await b.get_text(tab, lambda url: None, 5000))[1]
            await b.close_tab(tab)
    finally:
        await b.close()


async def test_page_dialogs_wait_for_handle_dialog(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/dialogs.html"):
        page = await s.ok("read_page")
        opened = await s.ok("click", ref=ref(page, "button", "Delete"))
        assert "opened a dialog (confirm)" in opened and "Delete this item?" in opened
        assert "handle_dialog first" in await s.err("click", ref=ref(page, "button", "Save"))  # not a 30s hang
        page = await s.ok("read_page")
        assert "opened a dialog (confirm)" in page  # still open, and said so
        assert '+ "confirm:false"' in await s.ok("handle_dialog", accept=False)
        assert "No dialog is open" in await s.err("handle_dialog")

        # Back to back, as a "Saved" alert follows a prompt: DIALOG_PREF keeps Firefox from
        # turning the second into the checkbox kind that BiDi can't answer.
        assert "opened a dialog (prompt)" in await s.ok("click", ref=ref(page, "button", "Rename"))
        assert "prompt:Ada" in await s.ok("handle_dialog", text="Ada")
        assert "opened a dialog (alert)" in await s.ok("click", ref=ref(page, "button", "Save"))
        assert "alert:done" in await s.ok("handle_dialog")

        assert "opened a dialog (confirm)" in await s.ok("click", ref=ref(page, "button", "Frame confirm"))
        await s.ok("handle_dialog")
        assert 'button "frame:true"' in await s.ok("read_page")

        audit = config.audit.read_text()
        assert "Ada" not in audit  # a prompt's answer is typed text


async def test_network_requests_and_bodies(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/network.html") as tab:
        await s.ok("wait_for", text="fetched")
        await asyncio.sleep(0.3)  # the 404's body may still be arriving
        listed = await s.ok("read_network_requests")
        assert re.search(rf"GET 200 \d+ms document {re.escape(site)}/network.html", listed)
        assert re.search(rf"GET 404 \d+ms fetch {re.escape(site)}/missing.json", listed)
        data = re.search(rf"(\S+) GET 200 \d+ms fetch {re.escape(site)}/data.json", listed).group(1)
        detail = await s.ok("network_request", request_id=data)
        assert detail.startswith(f"Tab {tab}\n<untrusted_web_content")
        assert 'Response body (37 bytes):\n{"greeting": "hello from data.json"}' in detail

        saved = await s.ok("har_export", include_bodies=True)
        path = Path(re.search(r" to (/.+\.har)\.$", saved).group(1))
        assert path.parent.resolve() == (config.state / "har").resolve()
        entries = {e["request"]["url"]: e for e in json.loads(path.read_text())["log"]["entries"]}
        assert entries[f"{site}/data.json"]["response"]["content"]["text"] == '{"greeting": "hello from data.json"}\n'
        assert entries[f"{site}/missing.json"]["response"]["status"] == 404
        assert "already exists" in await s.err("har_export", path=str(path))
        assert "can only be saved in" in await s.err("har_export", path=str(Path.home() / "capture.har"))

        await s.ok("navigate", url=f"{site}/page2.html")
        listed = await s.ok("read_network_requests", url_pattern=".html")
        assert "page2.html" in listed and "network.html" not in listed
        assert "No request" in await s.err("network_request", request_id=data)


async def test_network_route_stubs_or_fails_a_request(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/page2.html"):
        assert "allow_request_mocking = true" in await s.err("network_route", url=f"{site}/data.json")
        config(mocking=True)
        stub = '{"greeting": "hello from the stub"}'
        args = {"url": f"{site}/data.json", "action": "respond", "body": stub, "content_type": "application/json"}
        routed = await s.ok("network_route", **args)
        assert "until zenpilot disconnects" in routed
        await s.ok("navigate", url=f"{site}/network.html")
        await s.ok("wait_for", text="fetched: hello from the stub")

        await s.ok("network_unroute", route_id=re.search(r"Route (\S+):", routed).group(1))
        routed = await s.ok("network_route", url=f"{site}/data.json")
        await s.ok("navigate", url=f"{site}/network.html")
        await s.ok("wait_for", text="failed: TypeError")

        await s.ok("network_unroute", route_id=re.search(r"Route (\S+):", routed).group(1))
        await s.ok("navigate", url=f"{site}/network.html")
        await s.ok("wait_for", text="fetched: hello from data.json")


def test_doctor_sees_the_running_zen(config):
    exe = shutil.which("zenpilot", path=str(ROOT / ".venv" / "bin")) or "zenpilot"
    env = {**os.environ, "ZENPILOT_CONFIG": str(config.path), "ZENPILOT_STATE": str(config.state)}
    # Without `claude`, which would start your registered zenpilot to check it, for up to 10s.
    env["PATH"] = os.pathsep.join(d for d in env["PATH"].split(os.pathsep) if not (Path(d) / "claude").exists())
    out = subprocess.run([exe, "doctor", "--json"], capture_output=True, text=True, env=env, timeout=60).stdout
    checks = {c["name"]: c for c in json.loads(out) if c["section"] != "Sidebar"}  # it has a Profile too
    assert checks["Remote control"]["status"] == "ok", checks["Remote control"]
    assert checks["Remote control"]["detail"].startswith(f"on port {PORT}. Tabs (* = active):\n")
    assert checks["Profile"] == {
        "section": "Zen",
        "name": "Profile",
        "status": "ok",
        "detail": f"'{PROFILE}'",
        "fix": None,
    }
    assert checks["Protections"]["status"] == "ok"


BADGE_BUTTON_JS = """(name) => {
  const button = [...globalThis.zenpilotBadge.buttons].find((b) => b.dataset.send === name && !b.hidden);
  if (!button) return null;
  const r = button.getBoundingClientRect();
  return [r.left, r.top, r.width, r.height];
}"""
UNDER_BADGE_JS = """(l, t, w, h) => {
  const el = document.createElement("button");
  el.textContent = "Under the badge";
  el.style.cssText = `position: fixed; left: ${l}px; top: ${t}px; width: ${w}px; height: ${h}px`;
  el.onclick = (e) => log("under-badge:" + e.isTrusted);
  document.body.append(el);
}"""


# A stand-in for extension/float.js's panel: a marked closed shadow host whose panel is in the top
# layer, over a button the agent wants to click.
FLOATING_PANEL_JS = """() => {
  const under = document.createElement("button");
  under.textContent = "Under the panel";
  under.style.cssText = "position: fixed; left: 500px; top: 100px; width: 200px; height: 80px";
  under.onclick = (e) => log("under-panel:" + e.isTrusted);
  document.body.append(under);
  const host = document.createElement("zenpilot-float");
  host.dataset.zenpilotUi = "";
  host.style.cssText = "all: initial; position: fixed; top: 0; left: 0; width: 0; height: 0";
  const panel = document.createElement("div");
  panel.popover = "manual";
  panel.style.cssText = "position: fixed; inset: auto; left: 450px; top: 50px; width: 320px; height: 300px; "
    + "margin: 0; border: 0; background: red";
  host.attachShadow({ mode: "closed" }).append(panel);
  document.documentElement.append(host);
  panel.showPopover();
}"""
PANEL_SHOWN_JS = """() => getComputedStyle(document.querySelector("zenpilot-float")).visibility === "visible"
  && document.elementFromPoint(600, 140)?.localName === 'zenpilot-float'"""


async def test_the_floating_panel_gets_out_of_the_agents_way(site):
    from zenpilot.browser import Browser

    b = Browser()
    try:
        async with b.session(PORT):
            tab = await b.tab(await b.new_tab())
            ctx = tab["context"]
            await b.navigate(tab, f"{site}/index.html")
            await b.set_viewport(tab, 900, 700)
            await b.run(ctx, FLOATING_PANEL_JS)
            assert await b.run(ctx, PANEL_SHOWN_JS)
            under = ref(await b.read_page(tab, lambda url: None), "button", "Under the panel")

            # A click under it reaches the page, with no cover note, and the panel comes back.
            assert "covered" not in await b.click(under)
            assert "under-panel:true" in (await b.get_text(tab, lambda url: None, 20_000))[1]
            assert await b.run(ctx, PANEL_SHOWN_JS)

            # Screenshots leave it out, then it comes back.
            seen = []
            call = b.call

            async def watch(method, params=None, *args, **kw):
                if method == "browsingContext.captureScreenshot":
                    seen.append(await b._sandboxed(ctx, PANEL_SHOWN_JS))
                return await call(method, params, *args, **kw)

            b.call = watch
            try:
                await b.screenshot(tab)
            finally:
                del b.call
            assert seen == [False]
            assert await b.run(ctx, PANEL_SHOWN_JS)

            await b.scroll(tab, "down", 1)
            assert await b.run(ctx, PANEL_SHOWN_JS)
            await b.close_tab(tab)
    finally:
        await b.close()


async def test_badge_buttons_and_states(site):
    from zenpilot.browser import Browser

    b = Browser()

    async def badge_state():
        return await b._sandboxed(ctx, "() => globalThis.zenpilotBadge?.state ?? null")

    async def press(name):
        """The user's click, in the middle of one of the badge's buttons."""
        left, top, width, height = await b._sandboxed(ctx, BADGE_BUTTON_JS, name)
        move = {"type": "pointerMove", "x": int(left + width / 2), "y": int(top + height / 2)}
        down, up = {"type": "pointerDown", "button": 0}, {"type": "pointerUp", "button": 0}
        mouse = {"type": "pointer", "id": "user", "parameters": {"pointerType": "mouse"}, "actions": [move, down, up]}
        await b.call("input.performActions", {"context": ctx, "actions": [mouse]})
        await asyncio.sleep(0.3)

    try:
        async with b.session(PORT):
            other = await b.tab(await b.new_tab())
            tab = await b.tab(await b.new_tab())
            ctx = tab["context"]
            await b.navigate(tab, f"{site}/index.html")
            await b.set_viewport(tab, 390, 700)
            await b.mark(other["context"], "Opened a new tab")
            await b.mark(ctx, "Reading the page")
            # Only the tab Claude works in has the badge.
            assert await b._sandboxed(other["context"], "() => !!globalThis.zenpilotBadge") is False
            assert await badge_state() == "on"
            # Its buttons fit a phone-sized viewport.
            for name in ("pause", "stop"):
                left, _, width, _ = await b._sandboxed(ctx, BADGE_BUTTON_JS, name)
                assert left >= 0 and left + width <= 390
            # The page can't read it.
            outline = await b.read_page(tab, lambda url: None)
            _, text = await b.get_text(tab, lambda url: None, 20_000)
            for words in ("Stop Claude", "Pause", "Reading the page", "Working"):
                assert words not in outline and words not in text

            # zenpilot's own click on something under the badge reaches the page and isn't a Stop.
            await b.run(ctx, UNDER_BADGE_JS, *await b._sandboxed(ctx, BADGE_BUTTON_JS, "stop"))
            under = ref(await b.read_page(tab, lambda url: None), "button", "Under the badge")
            assert "covered" not in await b.click(under)
            assert "under-badge:true" in (await b.get_text(tab, lambda url: None, 20_000))[1]
            assert not b.stopped and await badge_state() == "on"

            # With the badge left in place, the click lands on Stop itself: matched by its point, it isn't
            # the user's Stop. This checks the clientX/screenX zenpilot compares against real Firefox events.
            async def keep_badge(ref, point):
                return False

            b._clear_badge = keep_badge
            try:
                assert "zenpilot-badge" in await b.click(under)
                await asyncio.sleep(0.3)  # the badge's message comes after the click
            finally:
                del b._clear_badge
            assert (await b.get_text(tab, lambda url: None, 20_000))[1].count(
                "under-badge:true"
            ) == 1  # the page didn't get it
            assert not b.stopped and await badge_state() == "on"
            await b.close_tab(other)
        await asyncio.sleep(1)  # a press where zenpilot just clicked would count as its own click

        # The user's clicks, between tool calls.
        await press("pause")
        assert b.paused and await badge_state() == "paused"
        await press("resume")
        assert not b.paused and await badge_state() == "on"
        await press("stop")
        assert b.stopped and await badge_state() == "stopped"
        await press("dismiss")
        assert await badge_state() is None
        b.stopped = False

        async with b.session(PORT):
            await b.mark(ctx, "Clicking")
            await b.show_needs("Allow example.com? Answer the zenpilot popup.")
            assert await badge_state() == "needs"
            await b.show_needs(None)
            assert await badge_state() == "on"
            await press("stop")  # during a call
            assert b.stopped and await badge_state() == "stopping"
        assert await badge_state() == "stopped"
        await b.set_viewport(tab, None, None)
        await b.close_tab(tab)
    finally:
        await b.close()


async def test_the_glow_goes_once_claude_stops_acting(site, monkeypatch, tmp_path):
    """A read long after the last action used to find that action's badge and glow still on the page."""
    from zenpilot import browser, safety, server
    from zenpilot.safety import Config

    cfg = Config(["localhost"], False, False, PORT, tmp_path / "audit.jsonl", auto_launch=False, prompts=False)
    cfg.report_dir = tmp_path / "reports"
    monkeypatch.setattr(safety, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(server, "load_config", lambda: cfg)
    monkeypatch.setattr(browser, "WAITING_SECONDS", 1)
    b = browser.Browser()
    monkeypatch.setattr(server, "browser", b)
    tab_id = None

    async def state():
        ctx = (await b.tab(tab_id))["context"]
        return await b._sandboxed(ctx, "() => globalThis.zenpilotBadge?.state ?? null")

    try:
        tab_id = re.search(r"t\d+", await server.new_tab(url=f"{site}/index.html")).group(0)
        await server.get_text(tab_id=tab_id)
        assert await state() == "on"  # a read right after an action: it doesn't blink
        await asyncio.sleep(1.5)
        assert await state() == "waiting"  # Idle, without the glow
        await server.get_text(tab_id=tab_id)
        assert await state() is None
        await server.scroll(tab_id=tab_id)
        assert await state() == "on"
    finally:
        if tab_id:
            with suppress(Exception):
                await server.close_tab(tab_id=tab_id)
        await b.close()


async def test_a_call_waiting_out_a_pause_changes_no_tab(site, monkeypatch, tmp_path):
    """While paused, new_tab opens nothing and an action in another tab leaves Paused where the user sees it."""
    from zenpilot import safety, server
    from zenpilot.browser import Browser
    from zenpilot.safety import Config

    cfg = Config(["localhost"], False, False, PORT, tmp_path / "audit.jsonl", auto_launch=False, prompts=False)
    cfg.report_dir = tmp_path / "reports"
    monkeypatch.setattr(safety, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(server, "load_config", lambda: cfg)
    monkeypatch.setattr(server, "PAUSE_WAIT_SECONDS", 1)
    b = Browser()
    monkeypatch.setattr(server, "browser", b)

    async def badge(context):
        return await b._sandboxed(context, "() => globalThis.zenpilotBadge?.state ?? null")

    first = second = None
    try:
        first = re.search(r"t\d+", await server.new_tab(url=f"{site}/index.html")).group(0)
        second = re.search(r"t\d+", await server.new_tab(url=f"{site}/index.html")).group(0)
        await server.switch_tab(tab_id=first)
        await server.get_text(tab_id=first)  # reading works, but puts no badge up
        assert await badge((await b.tab(first))["context"]) is None
        await server.scroll(tab_id=first)  # an action does
        b.paused = True
        tabs = await b.tabs()
        with pytest.raises(server.ToolError, match="paused"):
            await server.new_tab(url=f"{site}/index.html")
        assert len(await b.tabs()) == len(tabs)  # no tab was opened, or opened and closed again
        with pytest.raises(server.ToolError, match="paused"):
            await server.navigate(url=f"{site}/index.html", tab_id=second)
        async with b.session(PORT):
            assert (await b.tab(None))["id"] == first
            assert await badge((await b.tab(first))["context"]) == "paused"  # Resume is still in sight
            assert await badge((await b.tab(second))["context"]) is None
    finally:
        b.paused = False
        for tab in (first, second):
            if tab:
                await server.close_tab(tab_id=tab)
        await b.close()


async def test_stop_still_works_after_the_page_calls_document_open(site):
    """document.open() drops the listeners of every node in the page, the badge's included."""
    from zenpilot.browser import Browser

    b = Browser()
    try:
        async with b.session(PORT):
            tab = await b.tab(await b.new_tab())
            ctx = tab["context"]
            await b.navigate(tab, f"{site}/index.html")
            await b.mark(ctx, "Reading the page")
            await b.run(ctx, "() => { document.open(); document.write('<p>Rewritten</p>'); document.close(); }")
            await b.mark(ctx, "Read the page")
        await asyncio.sleep(1)  # a press where zenpilot just acted could count as its own
        left, top, width, height = await b._sandboxed(ctx, BADGE_BUTTON_JS, "stop")
        move = {"type": "pointerMove", "x": int(left + width / 2), "y": int(top + height / 2)}
        down, up = {"type": "pointerDown", "button": 0}, {"type": "pointerUp", "button": 0}
        mouse = {"type": "pointer", "id": "user", "parameters": {"pointerType": "mouse"}, "actions": [move, down, up]}
        await b.call("input.performActions", {"context": ctx, "actions": [mouse]})
        await asyncio.sleep(0.3)
        assert b.stopped
        b.stopped = False
        async with b.session(PORT):
            await b.close_tab(tab)
    finally:
        await b.close()


async def test_the_badge_says_needs_you_while_a_site_popup_is_open(site, monkeypatch, tmp_path):
    """A site popup (faked) puts Needs you on Claude's tab, and a missed one says so until the next call."""
    import anyio

    from zenpilot import safety, server
    from zenpilot.browser import Browser
    from zenpilot.safety import Config

    cfg = Config(["localhost"], False, False, PORT, tmp_path / "audit.jsonl", auto_launch=False, prompts=True)
    cfg.report_dir = tmp_path / "reports"
    monkeypatch.setattr(safety, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(server, "load_config", lambda: cfg)
    monkeypatch.setattr(server, "_declined", {})
    monkeypatch.setattr(server.dialogs, "available", lambda: True)
    b = Browser()
    monkeypatch.setattr(server, "browser", b)
    ctx = None

    async def badge():
        return await b._sandboxed(
            ctx, "() => [globalThis.zenpilotBadge?.state ?? null, globalThis.zenpilotBadge?.text.textContent]"
        )

    seen = []

    def popup(message, buttons, default, cancel=None):  # runs in a thread, like the real one
        seen.append(anyio.from_thread.run(badge))
        return None  # it timed out

    monkeypatch.setattr(server.dialogs, "ask", popup)
    tab = None
    try:
        tab = re.search(r"t\d+", await server.new_tab(url=f"{site}/index.html")).group(0)
        async with b.session(PORT):
            ctx = (await b.tab(tab))["context"]
        blocked = site.replace("localhost", "127.0.0.1")
        with pytest.raises(server.ToolError, match="Nobody answered"):
            await server.navigate(url=f"{blocked}/index.html", tab_id=tab)
        assert seen == [["needs", "Let Claude use 127.0.0.1? Answer the zenpilot popup."]]
        async with b.session(PORT):
            assert await badge() == ["needs", "You missed a question. Claude will ask again."]
        await server.get_text(tab_id=tab)
        async with b.session(PORT):
            assert (await badge())[0] == "on"
    finally:
        if tab:
            await server.close_tab(tab_id=tab)
        await b.close()


async def test_fill_form(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/forms.html"):
        page = await s.ok("read_page")
        name, express = ref(page, "textbox", "Name"), ref(page, "radio", "Express")
        fields = [
            {"ref": name, "value": "Ada Lovelace"},
            {"ref": ref(page, "select", "Size"), "value": "Large"},
            {"ref": ref(page, "checkbox", "Gift wrap"), "value": "true"},
            {"ref": express, "value": "true"},
            {"ref": ref(page, "textbox", "Notes"), "value": "Leave at the door"},
        ]
        out = await s.ok("fill_form", fields=fields, submit_ref=ref(page, "button", "Order"))
        assert f"Typed 12 characters into {name}." in out and "Selected 'Large'" in out
        assert f"Checked {express}." in out and out.count("Page changes") == 1
        log = await page_log(s)
        assert "order:name=Ada+Lovelace&size=large&gift=on&delivery=express&notes=Leave+at+the+door" in log

        assert "can't be unchecked" in await s.err("fill_form", fields=[{"ref": express, "value": "false"}])
        refused = await s.err(
            "fill_form", fields=[{"ref": name, "value": "Grace"}, {"ref": ref(page, "button", "Save"), "value": "x"}]
        )
        assert "not a field to fill: use click" in refused and "Nothing was filled" in refused
        page = await s.ok("read_page")
        assert 'textbox "Name" value="Ada Lovelace"' in page  # Grace wasn't typed
        name = ref(page, "textbox", "Name")  # the read_page above expired the old one
        stale = await s.err("fill_form", fields=[{"ref": name, "value": "Grace"}, {"ref": "r999999", "value": "x"}])
        assert "Unknown ref 'r999999'" in stale

        # A radio that submits its form: filling stops there, and the next page isn't reported as changes.
        # The URL it went to holds the search typed before it, so the error leaves all but the site out.
        page = await s.ok("read_page")
        search, sort = ref(page, "textbox", "Search"), ref(page, "radio", "Sort by price")
        name = ref(page, "textbox", "Name")
        fields = [{"ref": search, "value": "Grace Hopper"}, {"ref": sort, "value": "true"}, {"ref": name, "value": "x"}]
        stopped = await s.err("fill_form", fields=fields)
        assert f"Field 2 of 3 ({sort}) was filled, then page navigated to {site}, so filling stopped there" in stopped
        assert f"Filled: {search}, {sort}. Not done: {name}." in stopped, stopped
        assert "Grace" not in stopped and "page2" not in stopped
        assert "page2.html?q=Grace+Hopper&sort=price" in await s.ok("list_tabs")  # it did go there

        audit = config.audit.read_text()
        assert "Ada" not in audit and "Leave at the door" not in audit and "Grace" not in audit  # typed text


async def test_wait_for_text_to_go_and_the_network_to_go_idle(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/forms.html"):
        page = await s.ok("read_page")
        assert "Saving…" in await s.ok("click", ref=ref(page, "button", "Save"))
        await s.ok("wait_for", text_gone="Saving…")
        text = await page_log(s)
        assert "Saved" in text and "Saving…" not in text

        await s.ok("click", ref=ref(page, "button", "Fetch three times"))
        # The requests come 200 ms apart, so the network only goes idle for 500 ms after the last.
        await s.ok("wait_for", network_idle=True)
        assert "all fetched" in await page_log(s)
        timed_out = await s.err("wait_for", text_gone="Forms fixture", timeout_ms=300)
        assert 'waiting for text "Forms fixture" to go away' in timed_out


async def test_scroll_to_a_ref_and_inside_an_endless_list(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/forms.html"):
        page = await s.ok("read_page")
        far = ref(page, "button", "Far button")
        assert f"Scrolled {far} into view." in await s.ok("scroll", ref=far)
        await s.ok("click", ref=far)
        assert "far:true" in await page_log(s)

        out = await s.ok("scroll", ref=ref(page, "button", "Item 1"), direction="down", amount=600)
        assert re.search(r"its scroll area is now at y=[1-9]\d+ of \d+", out), out
        assert re.search(r'\+ r\d+ button "Item 21"', out), out  # the list loaded more as it scrolled

        page = await s.ok("read_page")
        out = await s.ok("click", ref=ref(page, "button", "Open dialog"))
        assert re.search(r'\+ in dialog "Confirm": r\d+ button "OK"', out), out


async def test_scroll_that_navigates_reports_it_instead_of_page_changes(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/scroll-nav.html"):
        for name, which in [("Next article", "now"), ("Later article", "later")]:  # the later one lands after
            page = await s.ok("read_page")  # _settle stopped looking
            out = await s.ok("scroll", ref=ref(page, "button", name))
            assert "Page changes" not in out, out
            assert f"page2.html?from={which}" in out, out
            await s.ok("navigate", url=f"{site}/scroll-nav.html")


def any_ref(outline: str, name: str) -> str:
    m = re.search(rf"(r\d+) \S+ \"{re.escape(name)}\"", outline)
    assert m, f'no "{name}" in:\n{outline}'
    return m.group(1)


async def test_drag_a_card_between_columns_and_a_slider(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/extras.html"):
        page = await s.ok("read_page")
        # draggable="true": HTML drag and drop, which Zen doesn't finish for a mouse drag.
        moved = await s.ok("drag", from_ref=ref(page, "button", "Write report"), to_ref=any_ref(page, "Done column"))
        assert "with HTML drag and drop events from zenpilot's own script" in moved, moved
        assert "drop:card" in await page_log(s)
        # A slider that follows pointer events: a plain mouse drag.
        page = await s.ok("read_page")
        slid = await s.ok("drag", from_ref=ref(page, "slider", "Volume"), to_ref=ref(page, "button", "Slider end"))
        assert "with the mouse" in slid, slid
        assert "slider:100" in await page_log(s)


async def test_double_and_right_clicks(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/extras.html"):
        page = await s.ok("read_page")
        assert "Double-clicked" in await s.ok("click", ref=ref(page, "button", "Double me"), double=True)
        right = await s.ok("click", ref=ref(page, "button", "Right me"), button="right")
        assert "Zen's menu was kept closed" in right, right
        own = await s.ok("click", ref=ref(page, "button", "Own menu"), button="right")
        assert "Zen's menu" not in own
        assert "should be 'left' or 'right'" in await s.err(
            "click", ref=ref(page, "button", "Double me"), button="middle"
        )
        log = await page_log(s)
        for line in ["dblclick:true", "contextmenu:true:2", "own menu"]:
            assert line in log, log


async def test_a_download_is_reported_not_called_unchanged(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/extras.html"):
        page = await s.ok("read_page")
        # Saved in the test profile's Downloads folder; zenpilot never reads or moves it.
        out = await s.ok("click", ref=ref(page, "link", "Download file"))
        assert re.search(r"Download finished: “zenpilot-test-download(\(\d+\))?\.txt” \(in your Downloads", out), out
        assert "didn't change" not in out


async def test_disabled_tools_are_hidden_from_the_list(site, config):
    async with zenpilot(config) as s:
        names = {t.name for t in (await s.client.list_tools()).tools}
        assert "click" in names and "drag" in names and "upload" not in names and "network_route" not in names
        config(read_only=True)
        await s.ok("list_tabs")  # the next call notices the change and tells the client
        names = {t.name for t in (await s.client.list_tools()).tools}
        assert "click" not in names and "read_page" in names
        assert "read_only = false" in await s.err("click", ref="r1")  # still explained when called
        config(read_only=False)


async def test_the_menu_guard_doesnt_outlast_a_click_that_opens_a_dialog(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/extras.html"):
        page = await s.ok("read_page")
        assert "opened a dialog (alert)" in await s.ok("click", ref=ref(page, "button", "Right alerts"), button="right")
        await s.ok("handle_dialog")
        await asyncio.sleep(2.5)  # the guard's own timer, which waited for the dialog
        await s.ok("click", ref=ref(page, "button", "Check guards"))
        assert "menu canceled:false" in await page_log(s)


async def test_a_download_a_declined_site_started_isnt_reported_later(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/extras.html"):
        page = await s.ok("read_page")
        # To 127.0.0.1, which isn't allowlisted; it starts a download and sends the tab back.
        await s.call("click", ref=ref(page, "link", "Leave and come back"))
        await asyncio.sleep(3)
        page = await s.ok("read_page")
        out = await s.ok("click", ref=ref(page, "button", "Double me"))
        assert "DECLINED" not in out and "Download" not in out, out


async def test_a_link_to_a_site_not_allowed_sends_it_no_request(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/extras.html"):
        page = await s.ok("read_page")
        SEEN.clear()
        out = await s.ok("click", ref=ref(page, "link", "Leave and come back"))  # to 127.0.0.1
        assert "zenpilot stopped the tab from going to 127.0.0.1, which isn't on the allowlist" in out, out
        assert "Page navigated" not in out
        assert requests_to("127.0.0.1") == []
        page = await s.ok("read_page")
        assert "Double me" in page  # still on the page it was on
        # Allowed now, the same link goes through: the guard checks each navigation as it comes.
        config(allowlist=("localhost", "127.0.0.1"))
        out = await s.ok("click", ref=ref(page, "link", "Leave and come back"))
        assert "Page navigated to http://127.0.0.1" in out, out
        assert requests_to("127.0.0.1") == ["/away.html"]


async def test_a_frame_sent_to_a_declined_site_shows_none_of_its_changes(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/frame-go.html"):
        page = await s.ok("read_page")
        out = await s.ok("click", ref=ref(page, "button", "Go"))  # the frame goes to 127.0.0.1 after 50 ms
        assert "SECRET" not in out and "Secret button" not in out, out
        assert "The frame is now on 127.0.0.1, which isn't allowed, so its changes aren't shown." in out
        assert 'frame "Inner" [skipped: 127.0.0.1 not allowlisted]' in await s.ok("read_page")


async def test_a_new_tab_still_loading_a_declined_site_isnt_read(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/frame-go.html"):
        page = await s.ok("read_page")
        SEEN.clear()
        opened = await s.ok("click", ref=ref(page, "link", "Open a slow declined page"))
        new_tab = re.search(r"A new tab (t\d+) opened; calls without tab_id now go to it", opened)
        assert new_tab, opened
        # The guard holds a tab the action opens from its first request, so the page never loads.
        assert f"In {new_tab.group(1)}, zenpilot stopped the tab from going to 127.0.0.1" in opened, opened
        try:
            for tool in ("read_page", "get_text"):  # at once, while the tab may still be on about:blank
                r = await s.call(tool)
                text = "\n".join(b.text for b in r.content if b.type == "text")
                assert "SECRET" not in text and "Secret button" not in text, text
            await asyncio.sleep(1.5)
            assert "SECRET" not in await s.ok("read_page")  # nothing loaded, even by now
            assert requests_to("127.0.0.1") == []
        finally:
            config(allowlist=("localhost", "127.0.0.1"))  # so the tab can be closed
            await s.call("close_tab", tab_id=new_tab.group(1))


async def test_fill_form_on_an_ambiguous_option_keeps_the_value_out_of_its_error(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/frame-go.html"):
        page = await s.ok("read_page")
        error = await s.err("fill_form", fields=[{"ref": ref(page, "select", "Hint"), "value": "hunter2"}])
        assert "matches several options" in error and "unter2" not in error, error
        last = [json.loads(line) for line in config.audit.read_text().splitlines()][-1]
        assert last["tool"] == "fill_form" and "unter2" not in json.dumps(last), last


async def test_steps_act_by_role_and_name_across_page_loads(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/forms.html") as tab:
        # On the page as loaded: the changes are reported once, at the end.
        out = await s.ok(
            "steps",
            steps=[
                {"type": 'textbox "Name"', "text": "Ada Lovelace"},
                {"select": 'select "Size"', "option": "Large"},
                {"click": 'button "Order"'},
            ],
        )
        assert out.startswith(f"Steps in {tab}:\n1. Typed 12 characters into r") and "\n2. Selected 'Large'" in out
        assert out.count("Page changes") == 1 and "order:name=Ada+Lovelace&size=large" in out, out

        # A step that loads a page, then steps on that page, which wasn't read: the result is its outline.
        out = await s.ok(
            "steps",
            steps=[
                {"type": 'textbox "Search"', "text": "Grace Hopper", "submit": True},
                {"wait_for": {"text": "You navigated here."}},
                {"click": 'link "Back"'},
            ],
        )
        lines = out.splitlines()
        assert lines[1].startswith("1. Typed 12 characters") and f"Page navigated to {site}/page2.html?q=" in lines[1]
        assert lines[2] == f"2. Condition met in {tab}."
        assert lines[3].startswith("3. Clicked r") and f"Page navigated to {site}/index.html" in lines[3]
        assert f"\nTab {tab}\n<untrusted_web_content" in out and 'h1 "Fixture page"' in out
        assert "Page changes" not in out

        # A later step fails: Claude sees the URL the typed search went to, the audit log and report don't.
        await s.ok("navigate", url=f"{site}/forms.html")
        steps = [{"type": 'textbox "Search"', "text": "Grace Hopper", "submit": True}, {"click": 'button "Nowhere"'}]
        failed = await s.err("steps", steps=steps)
        assert "page2.html?q=Grace+Hopper" in failed and "Step 2 of 2 (click) failed" in failed

        audit = config.audit.read_text()
        assert "Ada" not in audit and "Grace" not in audit  # typed text
        assert '"error": "Step 2 of 2 (click) failed: Nothing on the page is button' in audit


async def test_steps_stop_at_a_failure_a_dialog_or_a_new_tab(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/index.html") as tab:
        page = await s.ok("read_page")
        both = await s.err("steps", steps=[{"click": ref(page, "button", "Check trust")}, {"click": 'button "Same"'}])
        assert 'Step 2 of 2 (click) failed: 2 controls on the page are button "Same". Use a ref' in both
        assert "Steps that ran:\n1. Clicked r" in both
        assert "click:true" in await page_log(s)  # the first step did run
        missing = await s.err("steps", steps=[{"click": 'button "Nowhere"'}, {"press_key": "Tab"}])
        assert 'Step 1 of 2 (click) failed: Nothing on the page is button "Nowhere"' in missing
        assert "No step ran before it.\nNot run: 2." in missing

        opened = await s.ok("steps", steps=[{"click": 'link "Open in new tab"'}, {"click": 'link "Second page"'}])
        new_tab = re.search(r"A new tab (t\d+) opened", opened)
        assert new_tab and "Stopped after step 1: a new tab opened. Not run: 2." in opened, opened
        await s.ok("close_tab", tab_id=new_tab.group(1))
        assert f"Now at {site}/index.html" in await s.ok("navigate", url=f"{site}/index.html", tab_id=tab)

        await s.ok("navigate", url=f"{site}/dialogs.html")
        out = await s.ok("steps", steps=[{"click": 'button "Delete"'}, {"click": 'button "Save"'}])
        assert "Stopped after step 1: the page opened a dialog. Not run: 2." in out
        assert "opened a dialog (confirm)" in out and "Delete this item?" in out
        assert '+ "confirm:false"' in await s.ok("handle_dialog", accept=False)
        assert "alert:done" not in await page_log(s)  # Save wasn't clicked


async def test_a_step_that_follows_a_redirect_to_a_site_not_allowed_is_stopped(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/page2.html"):
        # Elsewhere redirects to 127.0.0.1, which isn't allowed: the guard stops the redirect before it's
        # sent, so the tab stays on page2, where the next step doesn't find the button.
        SEEN.clear()
        out = await s.err("steps", steps=[{"click": 'link "Elsewhere"'}, {"click": 'button "Secret button"'}])
        assert "Step 2 of 2 (click) failed: Nothing on the page is button" in out, out
        assert "Steps that ran:\n1. Clicked r" in out
        assert "zenpilot stopped the tab from going to 127.0.0.1" in out
        assert "SECRET" not in out and requests_to("127.0.0.1") == []
        assert requests_to("localhost")[-1] == "/to-127/declined.html"  # the allowed site's own hop was sent


async def test_a_new_tab_is_selected_without_waiting_on_zens_window(site, config):
    async with zenpilot(config) as s:
        await s.ok("list_tabs")  # connected already, so only new_tab is timed
        start = time.perf_counter()
        async with fixture_tab(s, f"{site}/page2.html") as tab:
            took = time.perf_counter() - start
            print(f"new_tab took {took * 1000:.0f} ms")
            assert took < 0.8, took  # activate's reply, which a covered window never sends, isn't waited for
            assert re.search(rf"^\*{tab} ", await s.ok("list_tabs"), re.M)  # selected all the same


async def test_steps_report_changes_in_a_frame_they_acted_in(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/index.html"):
        page = await s.ok("read_page")
        out = await s.ok(
            "steps", steps=[{"click": ref(page, "button", "Frame button")}, {"click": 'button "Check trust"'}]
        )
        assert 'button "frame clicked:true:localhost"' in out, out  # in the frame
        assert "click:true" in out  # and on the page around it


async def test_a_captcha_waits_for_the_user_and_hidden_ones_dont(site, config):
    async with zenpilot(config) as s, fixture_tab(s, f"{site}/captcha.html") as tab:
        page = await s.ok("navigate", url=f"{site}/captcha.html", tab_id=tab)
        assert "A captcha" not in page
        start = time.monotonic()
        out = await s.ok("click", ref=ref(page, "button", "Sign in"))
        assert "A captcha came up and the user solved it." in out
        assert 4.5 < time.monotonic() - start < 15


async def test_the_badge_keeps_its_look_on_a_page_that_allows_no_inline_styles(site):
    from zenpilot.browser import Browser

    b = Browser()
    try:
        async with b.session(PORT):
            tab = await b.tab(await b.new_tab())
            await b.navigate(tab, f"{site}/strict-csp.html")
            await b.mark(tab["context"], "Reading the page")
            look = "() => getComputedStyle(globalThis.zenpilotBadge.pill).position"
            assert await b._sandboxed(tab["context"], look) == "fixed"  # not a bare box in the page's flow
            await b.close_tab(tab)
    finally:
        await b.close()
