import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import build_extension  # noqa: E402

DATA_TYPES = {
    "authenticationInfo", "bookmarksInfo", "browsingActivity", "financialAndPaymentInfo", "healthInfo",
    "locationInfo", "personalCommunications", "personallyIdentifyingInfo", "searchTerms", "websiteActivity",
    "websiteContent",
}  # fmt: skip


def test_amo_build_leaves_out_dev_files(tmp_path):
    archive = build_extension.build(tmp_path)
    with zipfile.ZipFile(archive) as z:
        names = z.namelist()
        manifest = json.loads(z.read("manifest.json"))
    assert not any(n.startswith("dev/") for n in names)
    assert {
        "manifest.json",
        "background.js",
        "sidebar.html",
        "sidebar.js",
        "float.js",
        "wire.js",
        "vendor/markdown-it.umd.min.js",
    } <= set(names)
    assert manifest["background"]["scripts"] == ["wire.js", "background.js"]


def test_manifest_matches_the_design():
    m = json.loads((ROOT / "extension/manifest.json").read_text())
    gecko = m["browser_specific_settings"]["gecko"]
    assert gecko["id"] == "sidebar@zenpilot.codesaif.dev"
    assert gecko["strict_min_version"] == "140.0"
    assert set(gecko["data_collection_permissions"]["required"]) <= DATA_TYPES
    assert set(m["permissions"]) == {"nativeMessaging", "storage", "identity", "scripting"}
    # All-sites access only when the user turns on the floating panel; never at install.
    assert not m.get("host_permissions") and not m.get("content_scripts")
    assert m["optional_host_permissions"] == ["<all_urls>"]
    # Pages may frame only the chat and its logo, and the background still wants float.js's token.
    assert [set(w["resources"]) for w in m["web_accessible_resources"]] == [{"sidebar.html", "logo.svg"}]
    assert not any("use_dynamic_url" in w for w in m["web_accessible_resources"])  # Firefox won't load it
    assert m["sidebar_action"]["open_at_install"] is True
    for f in m["background"]["scripts"]:
        assert (ROOT / "extension" / f).is_file()


WIRE_TEST = """
const Wire = require(process.argv[1]);
const big = { type: "chat", re: "7", messages: [{ role: "assistant", text: "é✓".repeat(900000) }] };
const frames = Wire.frame(big, "x");
if (frames.length < 2) throw new Error("not chunked");
for (const f of frames) if (Buffer.byteLength(JSON.stringify(f)) >= Wire.MAX) throw new Error("frame too big");
const j = new Wire.Joiner();
let out = null;
for (const f of frames) out = j.push(f) || out;
if (JSON.stringify(out) !== JSON.stringify(big)) throw new Error("round trip differs");
const small = { type: "ok", re: "1" };
if (Wire.frame(small)[0] !== small || j.push(small) !== small) throw new Error("small message changed");
let threw = false;
try { j.push({ ...frames[frames.length - 1], of: "other" }); } catch { threw = true; }
if (!threw) throw new Error("missing parts not detected");
console.log("ok", frames.length);
"""


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_wire_chunks_round_trip():
    out = subprocess.run(
        ["node", "-e", WIRE_TEST, str(ROOT / "extension/wire.js")], capture_output=True, text=True, timeout=60
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.startswith("ok")
