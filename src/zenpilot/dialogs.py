"""Native dialogs: questions only the person at the computer can answer, whatever the MCP client.

MCP elicitation would be the protocol-native way, but Claude Desktop doesn't support it.
On macOS text is passed as osascript arguments, never spliced into the script. On Linux it uses
zenity or kdialog, and notify-send for notifications. On Windows a WinForms window shown by
PowerShell, its text passed in an environment variable, never spliced into the script. With none
of them (or no display) every question is unanswered; available() tells callers so, rather than
"nobody was there".
"""

import base64
import json
import os
import shutil
import subprocess
import sys

# Claude's MCP clients time out a tool call after 60s by default; answer or give up before.
TIMEOUT = 45

MAC = sys.platform == "darwin"
WINDOWS = sys.platform == "win32"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _run(cmd: list[str], timeout: float = TIMEOUT + 5) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _osascript_run(line: str, args: list[str]) -> subprocess.CompletedProcess | None:
    return _run(["osascript", "-e", "on run argv", "-e", line, "-e", "end run", *args])


def _osascript(line: str, args: list[str]) -> str | None:
    r = _osascript_run(line, args)
    return r.stdout.strip() if r and r.returncode == 0 else None


def _linux_tool() -> str | None:
    """zenity or kdialog, when there's a screen to show it on."""
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        return None
    # Prefer the toolkit of the desktop the person is on.
    order = ("kdialog", "zenity") if "KDE" in os.environ.get("XDG_CURRENT_DESKTOP", "") else ("zenity", "kdialog")
    return next((t for t in order if shutil.which(t)), None)


def available() -> bool:
    """Whether a popup can be shown at all, so a question nobody answered isn't mistaken for one never seen."""
    return MAC or WINDOWS or _linux_tool() is not None


def ask(message: str, buttons: list[str], default: str, cancel: str | None = None) -> str | None:
    """The button clicked, or None if the dialog timed out or couldn't be shown.

    Enter picks default; Esc or closing the popup picks cancel, which is default unless given.
    """
    cancel = cancel or default
    message += f"\n\nThis closes in {TIMEOUT} seconds."
    others = [b for b in buttons if b not in (default, cancel)]
    if WINDOWS:
        picked = _windows({"kind": "ask", "message": message, "items": buttons, "default": buttons.index(default)})
        return cancel if picked == "closed" else None if picked is None else buttons[picked]
    if MAC:
        # macOS order: the cancel button leftmost, the default rightmost.
        order = [cancel, *others, default] if cancel != default else [*others, default]
        clause = " cancel button (item 3 of argv)" if cancel != default else ""
        r = _osascript_run(
            "display dialog (item 1 of argv) buttons (items 4 thru -1 of argv) default button (item 2 of argv)"
            f'{clause} with title "zenpilot" with icon note giving up after {TIMEOUT}',
            [message, default, cancel, *order],
        )
        if r and r.returncode != 0 and "(-128)" in r.stderr:  # "User canceled": Esc or the cancel button
            return cancel
        out = r.stdout.strip() if r and r.returncode == 0 else ""
        if not out or out.endswith("gave up:true"):
            return None
        answer = out.removeprefix("button returned:").rsplit(", gave up:", 1)[0]
        return answer if answer in buttons else None
    tool = _linux_tool()
    if tool == "zenity":
        # Enter is OK and Esc is Cancel: OK is the default, Cancel the cancel answer, and the rest
        # are extra buttons that print their label. With one safe answer for both, the Cancel
        # button stays "Cancel" rather than repeat the default's label.
        cmd = ["zenity", "--question", "--title=zenpilot", f"--text={message}", "--no-markup"]
        cmd += [f"--ok-label={default}", f"--cancel-label={cancel if cancel != default else 'Cancel'}"]
        cmd += [f"--extra-button={b}" for b in others]
        # Not zenity's own --timeout: on a timeout it has printed the last extra button, as if it was clicked.
        r = _run(cmd, TIMEOUT)
        if not r or r.returncode not in (0, 1):
            return None
        out = r.stdout.strip()
        if r.returncode == 0:
            return default
        return cancel if not out else out if out in others else None
    if tool == "kdialog":
        # kdialog has too few buttons: use a list with the default preselected.
        r = _pick("kdialog", message, [default, *(b for b in buttons if b != default)], TIMEOUT)
        if not r or r.returncode not in (0, 1):
            return None
        if r.returncode == 1:  # Cancel or closing it
            return cancel
        out = r.stdout.strip()
        return out if out in buttons else None
    return None


def choose(message: str, items: list[str]) -> str | None:
    """The item picked (the first is preselected), or None if cancelled or unavailable."""
    if WINDOWS:
        picked = _windows({"kind": "choose", "message": message, "items": items, "default": 0})
        return items[picked] if isinstance(picked, int) else None
    if MAC:
        out = _osascript(
            'return choose from list (items 2 thru -1 of argv) with title "zenpilot" with prompt (item 1 of argv) '
            "default items {item 2 of argv}",
            [message, *items],
        )
        return None if out in (None, "false") else out
    tool = _linux_tool()
    r = _pick(tool, message, items, TIMEOUT) if tool else None
    out = r.stdout.strip() if r and r.returncode == 0 else ""
    return out or None


def _pick(tool: str, message: str, items: list[str], timeout: float) -> subprocess.CompletedProcess | None:
    """A radio list with the first item preselected, printing the one chosen."""
    if tool == "zenity":
        rows = [x for i, item in enumerate(items) for x in ("TRUE" if i == 0 else "FALSE", item)]
        cmd = ["zenity", "--list", "--radiolist", "--title=zenpilot", f"--text={message}", "--no-markup"]
        cmd += ["--column=", "--column=Choice", "--print-column=2", "--width=560", "--height=360", *rows]
    else:
        rows = [x for i, item in enumerate(items) for x in (item, item, "on" if i == 0 else "off")]
        cmd = ["kdialog", "--title", "zenpilot", "--radiolist", message, *rows]
    return _run(cmd, timeout)


def notify(message: str, subtitle: str = "") -> None:
    """A notification in the corner of the screen; nothing to answer."""
    if MAC:
        _osascript(
            'display notification (item 1 of argv) with title "zenpilot" subtitle (item 2 of argv)',
            [message, subtitle],
        )
    elif WINDOWS:
        # A balloon from a tray icon, in a PowerShell left to show it: nothing waits for it.
        spec = json.dumps({"title": f"zenpilot: {subtitle}" if subtitle else "zenpilot", "message": message})
        try:
            subprocess.Popen(
                _powershell(_BALLOON),
                env={**os.environ, "ZENPILOT_DIALOG": spec},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_NO_WINDOW,
            )
        except OSError:
            pass
    elif shutil.which("notify-send"):
        # notify-send has no subtitle, so it starts the body.
        body = f"{subtitle}\n{message}" if subtitle else message
        _run(["notify-send", "--app-name=zenpilot", "--", "zenpilot", body])


# Reads {kind, message, items, default, timeout} from ZENPILOT_DIALOG. Prints the index of the button or
# item picked; "closed" for Esc, Cancel or the window's X; nothing on a timeout. Enter picks the default.
_WINFORMS = r"""
$ProgressPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()
$d = $env:ZENPILOT_DIALOG | ConvertFrom-Json
$global:picked = 'closed'

$form = New-Object System.Windows.Forms.Form
$form.Text = 'zenpilot'
$form.TopMost = $true
$form.StartPosition = 'CenterScreen'
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.MinimizeBox = $false
$form.AutoSize = $true
$form.AutoSizeMode = 'GrowAndShrink'
$form.Padding = New-Object System.Windows.Forms.Padding(12)
$form.Font = [System.Drawing.SystemFonts]::MessageBoxFont
$form.Icon = [System.Drawing.SystemIcons]::Information

$page = New-Object System.Windows.Forms.FlowLayoutPanel
$page.FlowDirection = 'TopDown'
$page.AutoSize = $true
$page.WrapContents = $false
$form.Controls.Add($page)

$label = New-Object System.Windows.Forms.Label
$label.Text = $d.message
$label.UseMnemonic = $false
$label.AutoSize = $true
$label.MaximumSize = New-Object System.Drawing.Size(460, 0)
$label.Margin = New-Object System.Windows.Forms.Padding(0, 0, 0, 12)
$page.Controls.Add($label)

$row = New-Object System.Windows.Forms.FlowLayoutPanel
$row.AutoSize = $true
$row.WrapContents = $false

function Add-Button($text, $onClick) {
    $b = New-Object System.Windows.Forms.Button
    $b.Text = $text
    $b.UseMnemonic = $false
    $b.AutoSize = $true
    $b.MinimumSize = New-Object System.Drawing.Size(88, 0)
    $b.Add_Click($onClick)
    $row.Controls.Add($b)
    return $b
}

if ($d.kind -eq 'choose') {
    $list = New-Object System.Windows.Forms.ListBox
    $list.Width = 460
    $list.IntegralHeight = $true
    $list.Height = [Math]::Min(12, [Math]::Max(4, $d.items.Count)) * $list.ItemHeight + 4
    foreach ($item in $d.items) { [void]$list.Items.Add([string]$item) }
    $list.SelectedIndex = $d.default
    $pick = { if ($list.SelectedIndex -ge 0) { $global:picked = [string]$list.SelectedIndex; $form.Close() } }
    $list.Add_DoubleClick($pick)
    $page.Controls.Add($list)
    $form.AcceptButton = Add-Button 'OK' $pick
    $form.CancelButton = Add-Button 'Cancel' { $form.Close() }
    $global:focus = $list
} else {
    for ($i = 0; $i -lt $d.items.Count; $i++) {
        $b = Add-Button ([string]$d.items[$i]) { $global:picked = [string]$this.Tag; $form.Close() }
        $b.Tag = $i
        if ($i -eq $d.default) { $form.AcceptButton = $b; $global:focus = $b }
    }
    $form.Add_KeyDown({ if ($_.KeyCode -eq 'Escape') { $form.Close() } })
    $form.KeyPreview = $true
}
$page.Controls.Add($row)

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = [int]$d.timeout * 1000
$timer.Add_Tick({ $timer.Stop(); $global:picked = ''; $form.Close() })
$form.Add_Shown({ $form.Activate(); [void]$global:focus.Focus(); $timer.Start() })
[void]$form.ShowDialog()
[Console]::Out.Write($global:picked)
"""

# Reads {title, message} from ZENPILOT_DIALOG and shows them in a balloon for a few seconds.
_BALLOON = r"""
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$d = $env:ZENPILOT_DIALOG | ConvertFrom-Json
$icon = New-Object System.Windows.Forms.NotifyIcon
$icon.Icon = [System.Drawing.SystemIcons]::Information
$icon.Visible = $true
$icon.ShowBalloonTip(8000, $d.title, $d.message, 'Info')
Start-Sleep -Seconds 9
$icon.Dispose()
"""


def _powershell(script: str) -> list[str]:
    encoded = base64.b64encode(script.encode("utf-16-le")).decode()
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded]


def _windows(spec: dict) -> int | str | None:
    """Show the WinForms dialog: the index picked, "closed" if it was dismissed, or None (timed out, or failed)."""
    env = {**os.environ, "ZENPILOT_DIALOG": json.dumps({**spec, "timeout": TIMEOUT})}
    try:
        r = subprocess.run(
            _powershell(_WINFORMS),
            capture_output=True,
            text=True,
            env=env,
            timeout=TIMEOUT + 15,
            creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = r.stdout.strip()
    if r.returncode != 0:
        return None
    if out == "closed":
        return out
    return int(out) if out.isdigit() and int(out) < len(spec["items"]) else None
