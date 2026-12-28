"""Build the addons.mozilla.org zip of the sidebar extension, without dev files.

Run: uv run python scripts/build_extension.py [--lint]

The source folder `extension/` is itself the dev build (load it as a temporary add-on); it includes
dev/fake-engine.js. The AMO build leaves out everything under dev/ and drops it from the manifest.
--lint runs `web-ext lint` on the result through npx, if npx is installed.
"""

import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "extension"
OUT = ROOT / "dist"
WEB_EXT = "web-ext@10.9.0"
SKIP_NAMES = {".DS_Store", "README.md"}


def shipped(path: Path) -> bool:
    rel = path.relative_to(SRC)
    return path.is_file() and rel.parts[0] != "dev" and path.name not in SKIP_NAMES


def build(out: Path = OUT) -> Path:
    """Stage the AMO build in out/extension and zip it. Returns the zip's path."""
    manifest = json.loads((SRC / "manifest.json").read_text())
    bg = manifest["background"]
    bg["scripts"] = [s for s in bg["scripts"] if not s.startswith("dev/")]
    stage = out / "extension"
    if stage.is_symlink() or (stage.exists() and not stage.resolve().is_relative_to(out.resolve())):
        sys.exit(f"refusing to replace {stage}")
    shutil.rmtree(stage, ignore_errors=True)
    files = sorted(p for p in SRC.rglob("*") if shipped(p))
    for f in files:
        dest = stage / f.relative_to(SRC)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(f, dest)
    (stage / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    leaked = [p for p in stage.rglob("*") if p.is_file() and "class FakeEngine" in p.read_text(errors="ignore")]
    if leaked:
        sys.exit(f"dev code in the AMO build: {leaked}")
    archive = out / f"zenpilot-extension-{manifest['version']}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(p for p in stage.rglob("*") if p.is_file()):
            info = zipfile.ZipInfo(str(f.relative_to(stage)), date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, f.read_bytes())
    return archive


def lint(stage: Path) -> int:
    if not shutil.which("npx"):
        print("npx not found; skipped web-ext lint")
        return 0
    return subprocess.run(["npx", "--yes", WEB_EXT, "lint", "--source-dir", str(stage)]).returncode


def main() -> None:
    archive = build()
    print(f"built {archive.relative_to(ROOT)}")
    if "--lint" in sys.argv:
        sys.exit(lint(OUT / "extension"))


if __name__ == "__main__":
    main()
