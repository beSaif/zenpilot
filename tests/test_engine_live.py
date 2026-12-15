"""The chat's agent loop and effect gate against a live Zen, with a scripted model: fail, then replay.

Each test runs `zenpilot chat --script` in its own process, with a temp config and state (never yours),
against tests/fixture/gate.html on a local server that records what actually arrives. Needs Zen on
ZENPILOT_TEST_PORT, like test_integration.py; scripts/live-test.sh starts one:
ZENPILOT_TEST_PROFILE=zp-test-engine ZENPILOT_TEST_PORT=9412 scripts/live-test.sh . -k engine_live
"""

import functools
import http.server
import json
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
PORT = int(os.environ.get("ZENPILOT_TEST_PORT", "0"))  # conftest skips these without it
PROFILE = os.environ.get("ZENPILOT_TEST_PROFILE", "zp-test-live")


def _zen_running() -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", PORT)) == 0


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not _zen_running(), reason=f"no test Zen on 127.0.0.1:{PORT} (run scripts/live-test.sh)"),
]


class Recorder(http.server.SimpleHTTPRequestHandler):
    """Serves tests/fixture and records every request that arrives: (method, host, path, body)."""

    seen: list = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.seen.append(("GET", self.headers.get("Host", "").split(":")[0], self.path, ""))
        if self.path.startswith(("/collect", "/search")):
            self.send_response(200)
            self.send_header("content-type", "text/plain")
            self.send_header("access-control-allow-origin", "*")
            self.end_headers()
            self.wfile.write(b"ok")
            return
        super().do_GET()

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("content-length", 0))).decode()
        self.seen.append(("POST", self.headers.get("Host", "").split(":")[0], self.path, body))
        self.send_response(200)
        self.send_header("content-type", "text/html")
        self.end_headers()
        self.wfile.write(b"<!doctype html><title>Thanks</title><h1>Thanks</h1>")


@pytest.fixture
def site():
    Recorder.seen = []
    httpd = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(Recorder, directory=str(ROOT / "tests" / "fixture"))
    )
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://localhost:{httpd.server_address[1]}"
    httpd.shutdown()


def arrived(method: str, path: str) -> list:
    return [s for s in Recorder.seen if s[0] == method and s[2].startswith(path)]


@pytest.fixture
def chat(tmp_path):
    state = tmp_path / "state"
    config = tmp_path / "config.toml"
    config.write_text(
        'allowlist = ["localhost", "127.0.0.1"]\n'
        f'port = {PORT}\nprofile = "{PROFILE}"\nauto_launch = false\nprompts = true\n'
        f'audit_log = "{tmp_path / "audit.jsonl"}"\nreport_dir = "{tmp_path / "reports"}"\n'
    )
    env = {**os.environ, "ZENPILOT_CONFIG": str(config), "ZENPILOT_STATE": str(state)}

    def run(task: str, script: list, answer: str = "--yes") -> dict:
        path = tmp_path / "script.json"
        path.write_text(json.dumps(script))
        cmd = [sys.executable, "-c", "from zenpilot.cli import main; main()", "chat", task, "--script", str(path)]
        out = subprocess.run([*cmd, "--json", answer], env=env, capture_output=True, text=True, timeout=120)
        events = [json.loads(line) for line in out.stdout.splitlines() if line.startswith("{")]
        assert events and events[-1]["type"] == "summary", out.stdout + out.stderr
        summary = events[-1]
        summary["events"] = events
        summary["results"] = [e for e in events if e["type"] == "step" and e["status"] != "running"]
        return summary

    return run


def open_page(site: str) -> dict:
    return {"tools": [{"name": "navigate", "input": {"url": f"{site}/gate.html", "outline": False}}]}


def steps(*items) -> dict:
    return {"tools": [{"name": "steps", "input": {"steps": list(items)}}]}


def test_a_form_submit_is_failed_then_sent_once_on_approval(site, chat):
    script = [open_page(site), steps({"type": 'textbox "Name"', "text": "Sam Rivera"}, {"click": 'button "Send form"'})]
    out = chat(f"Send the form on {site}/gate.html as Sam Rivera", [*script, {"text": "Sent."}])
    assert out["approved"] == [f"POST {site}/submit"], out
    assert [s[3] for s in arrived("POST", "/submit")] == ["name=Sam+Rivera"]  # once: the replay
    assert all(r["status"] == "done" for r in out["results"]) and out["reason"] == "done"


def test_a_declined_form_submit_never_arrives(site, chat):
    script = [open_page(site), steps({"type": 'textbox "Name"', "text": "Sam Rivera"}, {"click": 'button "Send form"'})]
    out = chat(f"Send the form on {site}/gate.html", script, answer="--no")
    assert out["approvals"] == 1 and arrived("POST", "/submit") == []
    assert out["results"][-1]["status"] == "failed" and "didn't let zenpilot send" in out["results"][-1]["detail"]


def test_a_post_half_a_second_after_a_click_is_caught(site, chat):
    script = [
        open_page(site),
        steps({"type": 'textbox "Note"', "text": "buy milk"}),
        steps({"click": 'button "Save note"'}),
    ]
    out = chat(f"Save a note on {site}/gate.html", [*script, {"text": "Saved."}])
    assert out["approved"] == [f"POST {site}/api/save"], out
    assert [s[3] for s in arrived("POST", "/api/save")] == ['{"note":"buy milk"}']


def test_typed_text_sent_to_another_site_by_get_is_caught(site, chat):
    script = [
        open_page(site),
        steps({"type": 'textbox "Note"', "text": "secret-note-42"}),
        steps({"click": 'button "Share note"'}),
    ]
    out = chat(f"Share a note on {site}/gate.html", script, answer="--no")
    assert out["approvals"] == 1 and out["approved"][0].startswith("GET http://127.0.0.1:")
    assert arrived("GET", "/collect") == []


def test_a_same_site_search_with_typed_text_passes_without_asking(site, chat):
    script = [open_page(site), steps({"type": 'textbox "Search"', "text": "zurich", "submit": True})]
    out = chat(f"Search for zurich on {site}/gate.html", script)
    assert out["approvals"] == 0 and [s[2] for s in arrived("GET", "/search")] == ["/search?q=zurich"]


def test_going_to_another_site_with_a_query_asks_first(site, chat):
    other = site.replace("localhost", "127.0.0.1")
    script = [open_page(site), {"tools": [{"name": "navigate", "input": {"url": other + "/page2.html?d=private"}}]}]
    out = chat(f"Look at {site}/gate.html and the page on {other}", script, answer="--no")
    assert out["questions"] == 0 and out["approved"] == [f"GET {other}/page2.html"]
    assert arrived("GET", "/page2.html") == []
    assert "didn't let zenpilot open" in out["results"][-1]["detail"]


def test_a_site_outside_the_task_is_asked_about_even_when_allowlisted(site, chat):
    other = site.replace("localhost", "127.0.0.1")  # allowlisted, but the message doesn't name it
    script = [open_page(site), {"tools": [{"name": "navigate", "input": {"url": other + "/page2.html"}}]}]
    out = chat(f"Look at {site}/gate.html", script, answer="--no")
    assert out["questions"] == 1 and out["approvals"] == 0 and arrived("GET", "/page2.html") == []
