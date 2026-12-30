"""Desktop-app wake backends.

Adapters type only the fixed nudge, never overwrite a draft, never click
approval or system dialogs, and re-check focus immediately before Return.
Unsupported platforms degrade instead of pretending to type.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
import platform
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Protocol

from firefly_nexus.wake.constants import FIXED_NUDGE

PLACEHOLDER_TEXTS = frozenset(
    {
        "ask gemini",
        "message claude",
        "ask chatgpt",
        "message chatgpt",
        "plan, search, build anything",
        "ask anything",
    }
)

PROCESS_NAMES = {
    "Gemini": ("Gemini",),
    "Claude": ("Claude",),
    "ChatGPT": ("ChatGPT",),
    "Cursor": ("Cursor",),
    "Zed": ("Zed", "zed"),
}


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
                "fix": "Enable the Firefly Nexus binary used by the wake service in System Settings → Privacy & Security → Accessibility.",
            }
        return {"ok": True, "backend": "macos-accessibility"}

    def wake(self, app_name: str) -> dict[str, Any]:
        probe = self.probe()
        if not probe.get("ok"):
            return {"status": probe.get("reason") or "accessibility_required", "fix": probe.get("fix")}
        if _macos_screen_locked():
            return {"status": "screen_locked"}
        if _macos_dialog_present(app_name):
            return {"status": "dialog_present"}
        state = _macos_composer_state(app_name)
        launched = False
        if state["status"] in {"no_process", "no_window"}:
            _run(["/usr/bin/open", "-a", app_name], timeout=15)
            launched = True
            for _ in range(20):
                time.sleep(0.5)
                state = _macos_composer_state(app_name)
                if state["status"] == "found":
                    break
        if state["status"] != "found":
            return {"status": state["status"] if state["status"] != "found" else "composer_not_found"}
        if _macos_user_typing(app_name, str(state.get("text") or "")):
            return {"status": "user_typing"}
        if not composer_is_empty(str(state.get("text") or "")):
            return {"status": "composer_busy"}
        previous = _macos_frontmost()
        snap = None
        saved = False
        result: dict[str, Any] = {"status": "error"}
        try:
            fd, snap = tempfile.mkstemp(prefix="clip-", suffix=".json")
            os.close(fd)
            os.chmod(snap, 0o600)
            saved = _jxa(_CLIP_SAVE, snap).returncode == 0
            focused = _macos_focus_composer(app_name)
            if not focused:
                result = {"status": "focus_failed"}
                return result
            pasted = _macos_paste_nudge()
            if not pasted:
                result = {"status": "paste_failed"}
                return result
            confirmed = False
            for _ in range(10):
                time.sleep(0.3)
                confirm = _macos_composer_state(app_name)
                if confirm.get("status") == "found" and FIXED_NUDGE[:24] in str(confirm.get("text") or ""):
                    confirmed = True
                    break
            if not confirmed:
                result = {"status": "paste_not_confirmed"}
                return result
            if _macos_dialog_present(app_name):
                result = {"status": "dialog_present"}
                return result
            if not _macos_frontmost_matches(app_name):
                result = {"status": "focus_changed"}
                return result
            sent = _run(["/usr/bin/osascript", "-e", 'tell application "System Events" to key code 36'])
            if sent.returncode != 0:
                result = {"status": "return_failed"}
                return result
            delivered = False
            for _ in range(10):
                time.sleep(0.4)
                after = _macos_composer_state(app_name)
                if after.get("status") == "found" and FIXED_NUDGE[:24] not in str(after.get("text") or ""):
                    delivered = True
                    break
            result = {"status": "woken" if delivered else "return_not_confirmed", "launched": launched, "app": app_name}
            return result
        finally:
            time.sleep(0.3)
            if saved and snap:
                _jxa(_CLIP_RESTORE, snap)
            if snap:
                try:
                    os.unlink(snap)
                except OSError:
                    pass
            _macos_restore_front(previous, app_name)
            result["clipboard_restored"] = saved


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
    if fake and os.environ.get("FIREFLY_NEXUS_WAKE_TEST") == "1":
        return FakeDesktopBackend(Path(fake))
    system = platform.system()
    if system == "Darwin":
        return MacDesktopBackend()
    if system == "Windows":
        return WindowsDesktopBackend()
    if system == "Linux":
        return LinuxDesktopBackend()
    return UnsupportedDesktopBackend("unsupported_platform", "Desktop wake is not supported on this OS.")


def composer_is_empty(text: str) -> bool:
    value = (text or "").strip()
    if not value:
        return True
    return value.lower() in PLACEHOLDER_TEXTS


def process_names_for(app_name: str) -> tuple[str, ...]:
    return PROCESS_NAMES.get(app_name, (app_name,))


def _macos_accessibility_ok() -> bool:
    try:
        lib = ctypes.cdll.LoadLibrary(ctypes.util.find_library("ApplicationServices"))
        lib.AXIsProcessTrusted.restype = ctypes.c_bool
        return bool(lib.AXIsProcessTrusted())
    except Exception:
        script = 'tell application "System Events" to return UI elements enabled'
        proc = _run(["/usr/bin/osascript", "-e", script])
        return proc.returncode == 0 and "true" in (proc.stdout or "").lower()


def _macos_screen_locked() -> bool:
    proc = _run(["/usr/sbin/ioreg", "-n", "Root", "-d1", "-w0"])
    text = proc.stdout or ""
    if "CGSSessionScreenIsLocked" in text:
        return "CGSSessionScreenIsLocked\"=Yes" in text or "CGSSessionScreenIsLocked = Yes" in text
    proc = _run(["/usr/bin/osascript", "-e", 'tell application "System Events" to return name of first process whose frontmost is true'])
    name = (proc.stdout or "").strip().lower()
    return name in {"loginwindow", "screensaverengine"}


def _macos_frontmost() -> str:
    proc = _run(["/usr/bin/osascript", "-e", 'tell application "System Events" to return name of first process whose frontmost is true'])
    return (proc.stdout or "").strip()


def _macos_frontmost_matches(app_name: str) -> bool:
    front = _macos_frontmost()
    return front in process_names_for(app_name) or front == app_name


def _macos_hid_idle_seconds() -> float | None:
    proc = _run(["/usr/sbin/ioreg", "-c", "IOHIDSystem", "-d4"])
    for line in (proc.stdout or "").splitlines():
        if "HIDIdleTime" not in line:
            continue
        digits = "".join(ch for ch in line.split("=")[-1] if ch.isdigit())
        if digits:
            return int(digits) / 1_000_000_000
    return None


def _macos_user_typing(app_name: str, first_text: str) -> bool:
    idle = _macos_hid_idle_seconds()
    if idle is not None and idle < 1.2:
        return True
    time.sleep(0.35)
    second = _macos_composer_state(app_name)
    return str(second.get("text") or "") != first_text


_DIALOG_CONTENT_ROLES = frozenset(
    {
        "AXButton",
        "AXTextArea",
        "AXTextField",
        "AXStaticText",
        "AXCheckBox",
        "AXRadioButton",
        "AXPopUpButton",
        "AXComboBox",
        "AXLink",
    }
)
def system_dialog_blocks(*, subrole: str, title: str, child_roles: list[str], has_composer: bool) -> bool:
    """Untitled system dialogs that only host an empty view are not blocking dialogs."""
    if subrole != "AXSystemDialog" or has_composer:
        return False
    if (title or "").strip():
        return True
    return any(role in _DIALOG_CONTENT_ROLES for role in child_roles)


def macos_dialog_script(process: str) -> str:
    """Return one line per window: subrole|title|child roles."""
    return f'''
tell application "System Events"
  if not (exists process "{process}") then return "no_process"
  tell process "{process}"
    set wins to windows
    set out to ""
    repeat with w in wins
      set roleText to ""
      set subroleText to ""
      set titleText to ""
      try
        set roleText to role of w as text
      end try
      try
        set subroleText to subrole of w as text
      end try
      try
        set titleText to title of w as text
      end try
      set childRoles to ""
      try
        set ec to entire contents of w
        repeat with e in ec
          try
            set childRoles to childRoles & (role of e as text) & ","
          end try
        end repeat
      end try
      set out to out & roleText & "|" & subroleText & "|" & titleText & "|" & childRoles & linefeed
    end repeat
    return out
  end tell
end tell
'''


def macos_composer_script(process: str) -> str:
    """Look up the composer. Store entire contents before iterating."""
    return f'''
tell application "System Events"
  if not (exists process "{process}") then return "no_process"
  tell process "{process}"
    set wins to windows
    if (count of wins) is 0 then return "no_window"
    set fallback to missing value
    set scanned to 0
    set failures to 0
    repeat with w in wins
      try
        set ec to entire contents of w
        repeat with e in ec
          set scanned to scanned + 1
          try
            set r to role of e as text
            if r is "AXTextArea" or r is "AXTextField" then
              set v to ""
              try
                set v to (value of e) as text
              end try
              set d to ""
              try
                set d to (description of e) as text
              end try
              if d is "Ask Gemini" or d is "Message Claude" then
                return "found|" & v
              end if
              if fallback is missing value then set fallback to v
            end if
          on error
            set failures to failures + 1
          end try
        end repeat
      on error
        set failures to failures + 1
      end try
    end repeat
    if fallback is not missing value then return "found|" & fallback
    if scanned is 0 or failures is greater than or equal to scanned then return "lookup_failed"
    return "no_composer"
  end tell
end tell
'''


def macos_focus_script(app_name: str, process: str) -> str:
    return f'''
tell application "{app_name}" to activate
delay 0.4
tell application "System Events" to tell process "{process}"
  set frontmost to true
  set wins to windows
  repeat with w in wins
    try
      set ec to entire contents of w
      repeat with e in ec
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


def _macos_dialog_present(app_name: str) -> bool:
    process = process_names_for(app_name)[0]
    proc = subprocess.run(
        ["/usr/bin/osascript", "-"],
        input=macos_dialog_script(process),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        return True
    for line in (proc.stdout or "").splitlines():
        parts = line.split("|", 3)
        if len(parts) < 4:
            continue
        role, subrole, title, child_text = parts
        child_roles = [item for item in child_text.split(",") if item]
        has_composer = any(item in {"AXTextArea", "AXTextField"} for item in child_roles)
        if role == "AXSheet" or subrole == "AXDialog":
            return True
        if system_dialog_blocks(subrole=subrole, title=title, child_roles=child_roles, has_composer=has_composer):
            return True
    return False


def _macos_composer_state(app_name: str) -> dict[str, Any]:
    process = process_names_for(app_name)[0]
    proc = subprocess.run(
        ["/usr/bin/osascript", "-"],
        input=macos_composer_script(process),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or "").lower()
        if "assistive" in err or "not allowed" in err or "-1719" in err or "-25211" in err:
            return {"status": "accessibility_required", "text": ""}
        return {"status": "lookup_failed", "text": ""}
    out = (proc.stdout or "").rstrip("\n")
    if out.startswith("found|"):
        return {"status": "found", "text": out.split("|", 1)[1]}
    status = out.strip() or "lookup_failed"
    return {"status": status, "text": ""}


def _macos_focus_composer(app_name: str) -> bool:
    process = process_names_for(app_name)[0]
    proc = subprocess.run(
        ["/usr/bin/osascript", "-"],
        input=macos_focus_script(app_name, process),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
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
    if previous and previous not in process_names_for(app_name) and previous != app_name:
        subprocess.run(
            [
                "/usr/bin/osascript",
                "-e",
                'on run argv\ntell application "System Events" to set frontmost of first process whose name is (item 1 of argv) to true\nend run',
                previous,
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )


def _jxa(script: str, *args: str, timeout: float = 15) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/usr/bin/osascript", "-l", "JavaScript", "-", *args],
        input=script,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


_CLIP_SAVE = r'''
ObjC.import('AppKit');
function run(argv) {
  var pb = $.NSPasteboard.generalPasteboard;
  var items = pb.pasteboardItems;
  var saved = [];
  if (!items.isNil()) {
    for (var i = 0; i < items.count; i++) {
      var it = items.objectAtIndex(i);
      var types = it.types;
      var rec = {};
      for (var j = 0; j < types.count; j++) {
        var ty = types.objectAtIndex(j);
        var d = it.dataForType(ty);
        if (d.isNil()) continue;
        rec[ty.js] = d.base64EncodedStringWithOptions(0).js;
      }
      saved.push(rec);
    }
  }
  $.NSString.alloc.initWithUTF8String(JSON.stringify(saved))
    .writeToFileAtomicallyEncodingError(argv[0], true, $.NSUTF8StringEncoding, null);
  return "ok";
}
'''

_CLIP_RESTORE = r'''
ObjC.import('AppKit');
function run(argv) {
  var txt = $.NSString.stringWithContentsOfFileEncodingError(argv[0], $.NSUTF8StringEncoding, null).js;
  var saved = JSON.parse(txt);
  var pb = $.NSPasteboard.generalPasteboard;
  pb.clearContents;
  var arr = [];
  for (var i = 0; i < saved.length; i++) {
    var item = $.NSPasteboardItem.alloc.init;
    var rec = saved[i];
    for (var ty in rec) {
      var d = $.NSData.alloc.initWithBase64EncodedStringOptions(rec[ty], 0);
      if (!d.isNil()) item.setDataForType(d, ty);
    }
    arr.push(item);
  }
  if (arr.length) pb.writeObjects($(arr));
  return "ok";
}
'''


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
