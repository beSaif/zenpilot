"""Claude Desktop runs this with `uv run`. It first updates zenpilot from PyPI, so the extension
stays current without reinstalling it; offline or slow, the installed version starts."""

import importlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

# manifest.json passes the "Upload folders" setting as arguments after --upload-dirs: Claude Desktop
# expands a list of folders only into separate arguments, not into an environment variable.
# zenpilot reads them from the environment, one per line, and its CLI must not see them.
args = sys.argv[1:]
if "--upload-dirs" in args:
    folders = args[args.index("--upload-dirs") + 1 :]
    os.environ["ZENPILOT_EXTRA_UPLOAD_DIRS"] = "\n".join(f for f in folders if not f.startswith("${"))
del sys.argv[1:]

uv = os.environ.get("UV") or shutil.which("uv")  # uv run sets UV to itself
if uv:
    try:
        subprocess.run(
            [
                uv,
                "sync",
                "--directory",
                str(Path(__file__).parent),
                "--upgrade-package",
                "zenpilot",
                "--refresh-package",
                "zenpilot",
                "--quiet",
            ],
            capture_output=True,  # stdout is the MCP channel
            timeout=20,
            env={**os.environ, "UV_HTTP_TIMEOUT": "8", "UV_HTTP_RETRIES": "0"},
        )
    except (OSError, subprocess.TimeoutExpired):
        pass
    importlib.invalidate_caches()

from zenpilot import main  # noqa: E402

main()
