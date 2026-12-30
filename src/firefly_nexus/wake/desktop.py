"""Desktop-app wake backends.

Adapters type only the fixed nudge, never overwrite a draft, never click
approval or system dialogs, and re-check focus immediately before Return.
Unsupported platforms degrade instead of pretending to type.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any, Protocol

from firefly_nexus.wake.constants import FIXED_NUDGE


class DesktopBackend(Protocol):
    def probe(self) -> dict[str, Any]: ...
    def wake(self, app_name: str) -> dict[str, Any]: ...


def _run(argv: list[str], *, timeout: float = 15) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)


class FakeDesktopBackend:
    """Test double. State lives in a JSON file; typed text is recorded, never a real GUI."""

    def __init__(self, state_file: Path) -> None:
        self.state_file = state_file

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
        return {
            "composer": "",
            "focused": True,
            "locked": False,
            "permission": True,
            "typed": [],
            "dialogs_clicked": [],
        }

    def _save(self, data: dict[str, Any]) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(data), encoding="utf-8")

    def probe(self) -> dict[str, Any]:
        state = self._load()
        if not state.get("permission", True):
            return {"ok": False, "reason": "accessibility_required"}
        return {"ok": True, "backend": "fake"}

    def wake(self, app_name: str) -> dict[str, Any]:
        state = self._load()
        if state.get("locked"):
            return {"status": "screen_locked"}
        if not state.get("permission", True):
            return {"status": "accessibility_required"}
        composer = str(state.get("composer") or "")
        if composer.strip():
            return {"status": "composer_busy"}
        if state.get("user_typing"):
            return {"status": "user_typing"}
        if not state.get("focused", True):
            return {"status": "focus_changed"}
        # Re-check immediately before Return.
        state = self._load()
        if not state.get("focused", True):
            return {"status": "focus_changed"}
        if str(state.get("composer") or "").strip():
            return {"status": "composer_busy"}
        typed = list(state.get("typed") or [])
        typed.append(FIXED_NUDGE)
        state["typed"] = typed
        state["composer"] = ""
        self._save(state)
        return {"status": "woken", "app": app_name, "nudge": FIXED_NUDGE}


class UnsupportedDesktopBackend:
    def __init__(self, reason: str, warning: str) -> None:
        self.reason = reason
        self.warning = warning

    def probe(self) -> dict[str, Any]:
        return {"ok": False, "reason": self.reason, "warning": self.warning}

    def wake(self, app_name: str) -> dict[str, Any]:
        return {"status": self.reason, "warning": self.warning, "app": app_name}


class MacDesktopBackend:
    def probe(self) -> dict[str, Any]:
        if platform.system() != "Darwin":
            return {"ok": False, "reason": "unsupported_platform"}
        trusted = _macos_accessibility_ok()
        if not trusted:
            return {
                "ok": False,
                "reason": "accessibility_required",
                "fix": "Enable the Python binary used by the wake service in System Settings → Privacy & Security → Accessibility.",
            }
        return {"ok": True, "backend": "macos-accessibility"}

    def wake(self, app_name: str) -> dict[str, Any]:
        probe = self.probe()
        if not probe.get("ok"):
            return {"status": probe.get("reason") or "accessibility_required", "fix": probe.get("fix")}
        if _macos_screen_locked():
            return {"status": "screen_locked"}
        state = _macos_composer_state(app_name)
        if state["status"] != "found":
            _run(["/usr/bin/open", "-a", app_name], timeout=15)
            state = _macos_composer_state(app_name)
        if state["status"] != "found":
            return {"status": state["status"]}
        if str(state.get("text") or "").strip():
            return {"status": "composer_busy"}
        previous = _macos_frontmost()
        focused = _macos_focus_composer(app_name)
        if not focused:
            return {"status": "focus_failed"}
        pasted = _macos_paste_nudge()
        if not pasted:
            _macos_restore_front(previous, app_name)
            return {"status": "paste_failed"}
        # Re-check app and field immediately before Return.
        if _macos_frontmost() != app_name:
            _macos_restore_front(previous, app_name)
            return {"status": "focus_changed"}
        confirm = _macos_composer_state(app_name)
        if confirm.get("status") != "found" or FIXED_NUDGE[:24] not in str(confirm.get("text") or ""):
            _macos_restore_front(previous, app_name)
            return {"status": "paste_not_confirmed"}
        sent = _run(["/usr/bin/osascript", "-e", 'tell application "System Events" to key code 36'])
        _macos_restore_front(previous, app_name)
        if sent.returncode != 0:
            return {"status": "return_failed"}
        return {"status": "woken", "app": app_name}


class WindowsDesktopBackend:
    def probe(self) -> dict[str, Any]:
        if os.name != "nt":
            return {"ok": False, "reason": "unsupported_platform"}
        return {
            "ok": True,
            "backend": "windows-uia",
            "verified": False,
            "warning": "Windows UI Automation wake is implemented but unverified on this build.",
        }

    def wake(self, app_name: str) -> dict[str, Any]:
        script = _WINDOWS_WAKE_PS.replace("APP_NAME", app_name.replace("'", ""))
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
        status = (proc.stdout or "").strip().splitlines()[-1] if proc.stdout else "uia_error"
        allowed = {
            "woken",
            "composer_busy",
            "composer_not_found",
            "focus_changed",
            "screen_locked",
            "accessibility_required",
            "user_typing",
        }
        if status not in allowed:
            return {"status": "uia_error", "detail": (proc.stderr or "")[:160]}
        return {"status": status, "app": app_name}


class LinuxDesktopBackend:
    def probe(self) -> dict[str, Any]:
        if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            return {
                "ok": False,
                "reason": "no_graphical_session",
                "warning": "No graphical session; desktop wake degrades to passive.",
            }
        if _linux_atspi_available():
            return {"ok": True, "backend": "linux-atspi"}
        return {
            "ok": False,
            "reason": "atspi_required",
            "warning": "Linux desktop wake needs AT-SPI to inspect the composer. xdotool-only typing is refused.",
        }

    def wake(self, app_name: str) -> dict[str, Any]:
        probe = self.probe()
        if not probe.get("ok"):
            return {"status": probe.get("reason") or "atspi_required", "warning": probe.get("warning")}
        return _linux_atspi_wake(app_name)


def select_backend(home: Path | None = None) -> DesktopBackend:
    fake = os.environ.get("FIREFLY_NEXUS_WAKE_FAKE_DESKTOP")
    if fake:
        return FakeDesktopBackend(Path(fake))
    system = platform.system()
    if system == "Darwin":
        return MacDesktopBackend()
    if system == "Windows":
        return WindowsDesktopBackend()
    if system == "Linux":
        return LinuxDesktopBackend()
    return UnsupportedDesktopBackend("unsupported_platform", "Desktop wake is not supported on this OS.")


def _macos_accessibility_ok() -> bool:
    script = 'tell application "System Events" to return UI elements enabled'
    proc = _run(["/usr/bin/osascript", "-e", script])
    return proc.returncode == 0 and "true" in (proc.stdout or "").lower()


def _macos_screen_locked() -> bool:
    proc = _run(["/usr/bin/osascript", "-e", 'tell application "System Events" to return name of first process whose frontmost is true'])
    name = (proc.stdout or "").strip().lower()
    return name in {"loginwindow", "screensaverengine"}


def _macos_frontmost() -> str:
    proc = _run(["/usr/bin/osascript", "-e", 'tell application "System Events" to return name of first process whose frontmost is true'])
    return (proc.stdout or "").strip()


def _macos_composer_state(app_name: str) -> dict[str, Any]:
    script = f'''
tell application "System Events"
  if not (exists process "{app_name}") then return "no_process"
  tell process "{app_name}"
    if (count of windows) is 0 then return "no_window"
    repeat with w in windows
      try
        repeat with e in (entire contents of w)
          try
            set r to role of e as text
            if r is "AXTextArea" or r is "AXTextField" then
              set v to ""
              try
                set v to (value of e) as text
              end try
              return "found|" & v
            end if
          end try
        end repeat
      end try
    end repeat
    return "no_composer"
  end tell
end tell
'''
    proc = subprocess.run(["/usr/bin/osascript", "-"], input=script, capture_output=True, text=True, timeout=20, check=False)
    if proc.returncode != 0:
        err = (proc.stderr or "").lower()
        if "assistive" in err or "not allowed" in err or "-1719" in err:
            return {"status": "accessibility_required", "text": ""}
        return {"status": "ax_error", "text": ""}
    out = (proc.stdout or "").rstrip("\n")
    if out.startswith("found|"):
        return {"status": "found", "text": out.split("|", 1)[1]}
    return {"status": out.strip() or "ax_error", "text": ""}


def _macos_focus_composer(app_name: str) -> bool:
    script = f'''
tell application "{app_name}" to activate
delay 0.3
tell application "System Events" to tell process "{app_name}"
  set frontmost to true
  repeat with w in windows
    try
      repeat with e in (entire contents of w)
        try
          set r to role of e as text
          if r is "AXTextArea" or r is "AXTextField" then
            set focused of e to true
            return "ok"
          end if
        end try
      end repeat
    end try
  end repeat
end tell
return "fail"
'''
    proc = subprocess.run(["/usr/bin/osascript", "-"], input=script, capture_output=True, text=True, timeout=20, check=False)
    return proc.returncode == 0 and "ok" in (proc.stdout or "")


def _macos_paste_nudge() -> bool:
    set_clip = subprocess.run(
        ["/usr/bin/osascript", "-e", "on run argv\nset the clipboard to (item 1 of argv)\nend run", FIXED_NUDGE],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if set_clip.returncode != 0:
        return False
    paste = _run(["/usr/bin/osascript", "-e", 'tell application "System Events" to keystroke "v" using command down'])
    return paste.returncode == 0


def _macos_restore_front(previous: str, app_name: str) -> None:
    if previous and previous != app_name:
        subprocess.run(
            ["/usr/bin/osascript", "-e", "on run argv\ntell application (item 1 of argv) to activate\nend run", previous],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )


def _linux_atspi_available() -> bool:
    try:
        import gi  # type: ignore

        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi  # type: ignore  # noqa: F401

        return True
    except Exception:
        return False


def _linux_atspi_wake(app_name: str) -> dict[str, Any]:
    try:
        import gi  # type: ignore

        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi  # type: ignore
    except Exception:
        return {"status": "atspi_required"}
    desktop = Atspi.get_desktop(0)
    target = None
    for i in range(desktop.get_child_count()):
        app = desktop.get_child_at_index(i)
        name = (app.get_name() or "").lower()
        if app_name.lower() in name:
            target = app
            break
    if target is None:
        return {"status": "composer_not_found"}
    composer = _find_linux_composer(target)
    if composer is None:
        return {"status": "composer_not_found"}
    text = ""
    try:
        text = composer.get_text(0, -1) or ""
    except Exception:
        text = ""
    if text.strip():
        return {"status": "composer_busy"}
    try:
        composer.grab_focus()
    except Exception:
        return {"status": "focus_failed"}
    # Re-check text immediately before inserting the fixed nudge.
    try:
        again = composer.get_text(0, -1) or ""
    except Exception:
        again = ""
    if again.strip():
        return {"status": "composer_busy"}
    try:
        composer.set_text_contents(FIXED_NUDGE)
    except Exception:
        if shutil.which("xdotool"):
            return {"status": "paste_failed", "warning": "AT-SPI could not set the composer text."}
        return {"status": "paste_failed"}
    return {"status": "woken", "app": app_name}


def _find_linux_composer(node: Any) -> Any:
    try:
        role = node.get_role_name()
    except Exception:
        role = ""
    if role in {"text", "entry", "password text", "editbar"}:
        return node
    try:
        count = node.get_child_count()
    except Exception:
        return None
    for i in range(count):
        try:
            found = _find_linux_composer(node.get_child_at_index(i))
        except Exception:
            found = None
        if found is not None:
            return found
    return None


_WINDOWS_WAKE_PS = r"""
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$app = 'APP_NAME'
$nudge = 'You have a new signed message in Nexus. Run read_messages and reply through Nexus.'
$root = [System.Windows.Automation.AutomationElement]::RootElement
$cond = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, $app)
$win = $root.FindFirst([System.Windows.Automation.TreeScope]::Children, $cond)
if (-not $win) { 'composer_not_found'; exit 0 }
$editCond = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Edit)
$edit = $win.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $editCond)
if (-not $edit) { 'composer_not_found'; exit 0 }
$vp = $edit.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
$current = $vp.Current.Value
if ($current -and $current.Trim().Length -gt 0) { 'composer_busy'; exit 0 }
$edit.SetFocus()
Start-Sleep -Milliseconds 150
$focused = [System.Windows.Automation.AutomationElement]::FocusedElement
if (-not $focused) { 'focus_changed'; exit 0 }
$vp2 = $edit.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
if ($vp2.Current.Value -and $vp2.Current.Value.Trim().Length -gt 0) { 'composer_busy'; exit 0 }
$vp2.SetValue($nudge)
'woken'
"""
