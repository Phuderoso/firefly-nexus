"""Write, load, and unload per-participant wake services."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from firefly_nexus.autostart import systemd_quote, windows_quote
from firefly_nexus.wake.launch import service_path, wake_serve_argv
from firefly_nexus.wake.paths import wake_dir


def service_plan(home: Path, participant: str, os_name: str) -> dict[str, Any]:
    args = wake_serve_argv(participant, home)
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in participant)
    if os_name == "macos":
        path = home / "Library" / "LaunchAgents" / f"com.firefly-nexus.wake.{safe}.plist"
        kind = "launchd"
        label = f"com.firefly-nexus.wake.{safe}"
    elif os_name == "windows":
        path = wake_dir(home) / "services" / f"wake-{safe}.xml"
        kind = "windows-task"
        label = f"FireflyNexusWake-{safe}"
    else:
        path = home / ".config" / "systemd" / "user" / f"firefly-nexus-wake-{safe}.service"
        kind = "systemd"
        label = f"firefly-nexus-wake-{safe}.service"
    return {
        "kind": kind,
        "path": str(path),
        "argv": args,
        "participant": participant,
        "label": label,
        "home": str(home),
    }


def write_service(plan: dict[str, Any], os_name: str) -> None:
    path = Path(plan["path"])
    path.parent.mkdir(parents=True, exist_ok=True)
    argv = list(plan["argv"])
    if os_name == "macos":
        items = "\n".join(f"    <string>{xml_escape(item)}</string>" for item in argv)
        text = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>{xml_escape(plan['label'])}</string>
  <key>ProgramArguments</key>
  <array>
{items}
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>LimitLoadToSessionType</key>
  <string>Aqua</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>{xml_escape(service_path(plan.get("home")))}</string>
  </dict>
</dict>
</plist>
"""
    elif os_name == "windows":
        launcher = path.with_suffix(".cmd")
        quoted = " ".join(windows_quote(item) for item in argv)
        launcher.write_text(
            "@echo off\r\n"
            f"set PATH={service_path(plan.get('home'))}\r\n"
            f"{quoted}\r\n",
            encoding="utf-8",
        )
        command = str(launcher)
        arguments = ""
        text = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers><LogonTrigger><Enabled>true</Enabled></LogonTrigger></Triggers>
  <Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><ExecutionTimeLimit>PT0S</ExecutionTimeLimit></Settings>
  <Actions Context="Author"><Exec><Command>{xml_escape(command)}</Command><Arguments>{xml_escape(arguments)}</Arguments></Exec></Actions>
</Task>
"""
    else:
        exec_start = " ".join(systemd_quote(item) for item in argv)
        text = (
            "[Unit]\nDescription=Firefly Nexus wake listener\n\n"
            "[Service]\nType=simple\n"
            f"Environment=PATH={service_path(plan.get('home'))}\n"
            f"ExecStart={exec_start}\nRestart=on-failure\n\n"
            "[Install]\nWantedBy=default.target\n"
        )
    if os_name == "windows":
        path.write_text(text, encoding="utf-16")
    else:
        path.write_text(text, encoding="utf-8")


def _run(argv: list[str]) -> int:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=20, check=False)
    except OSError:
        return 1
    return int(proc.returncode)


def load_service(plan: dict[str, Any], os_name: str, *, isolated: bool) -> dict[str, Any]:
    if isolated:
        return {"loaded": False, "reason": "isolated_home"}
    path = str(plan["path"])
    label = str(plan["label"])
    unload_service(plan, os_name, isolated=False)
    if os_name == "macos":
        uid = os.getuid() if hasattr(os, "getuid") else ""
        loaded = _run(["launchctl", "bootstrap", f"gui/{uid}", path])
        if loaded != 0:
            loaded = _run(["launchctl", "load", path])
        if loaded == 0:
            _run(["launchctl", "kickstart", "-k", f"gui/{uid}/{label}"])
        return {"loaded": loaded == 0, "kind": "launchd", "label": label}
    if os_name == "windows":
        created = _run(["schtasks", "/Create", "/TN", label, "/XML", path, "/F"])
        started = _run(["schtasks", "/Run", "/TN", label]) if created == 0 else 1
        return {"loaded": created == 0, "started": started == 0, "kind": "windows-task", "label": label}
    reloaded = _run(["systemctl", "--user", "daemon-reload"])
    enabled = _run(["systemctl", "--user", "enable", "--now", label])
    return {"loaded": reloaded == 0 and enabled == 0, "kind": "systemd", "label": label}


def _capture(argv: list[str]) -> tuple[int, str]:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=20, check=False)
    except OSError:
        return 1, ""
    return int(proc.returncode), (proc.stdout or "") + (proc.stderr or "")


def loaded_job_state(plan: dict[str, Any], os_name: str) -> dict[str, Any]:
    """Say whether a loaded job belongs to this plan's home.

    Isolated restore may unload a job only when the plist path or --home
    argument matches. A same-label job for another home is left alone.
    """
    label = str(plan.get("label") or "").strip()
    home = str(plan.get("home") or "")
    path = str(plan.get("path") or "")
    kind = str(plan.get("kind") or "")
    if not label:
        return {"loaded": False, "owner": "absent", "reason": "empty_label"}
    if os_name == "macos" or kind == "launchd":
        uid = os.getuid() if hasattr(os, "getuid") else ""
        code, text = _capture(["launchctl", "print", f"gui/{uid}/{label}"])
        if code != 0 or not text.strip():
            return {"loaded": False, "owner": "absent"}
        belongs = (path and path in text) or (home and "--home" in text and home in text)
        return {"loaded": True, "owner": "ours" if belongs else "foreign", "detail": text[:200]}
    if os_name == "windows" or kind == "windows-task":
        code, text = _capture(["schtasks", "/Query", "/TN", label, "/XML"])
        if code != 0:
            return {"loaded": False, "owner": "absent"}
        belongs = (path and path in text) or (home and home in text)
        return {"loaded": True, "owner": "ours" if belongs else "foreign"}
    code, text = _capture(["systemctl", "--user", "show", label, "-p", "FragmentPath", "-p", "ExecStart", "-p", "ActiveState"])
    if code != 0 or "ActiveState=inactive" in text or "could not be found" in text.lower():
        return {"loaded": False, "owner": "absent"}
    belongs = (path and path in text) or (home and home in text)
    active = "ActiveState=active" in text or "ActiveState=activating" in text
    if not active and "FragmentPath=" in text and path and path not in text:
        return {"loaded": False, "owner": "absent"}
    return {"loaded": active or bool(text.strip()), "owner": "ours" if belongs else "foreign"}


def unload_service(plan: dict[str, Any], os_name: str, *, isolated: bool) -> dict[str, Any]:
    state = loaded_job_state(plan, os_name)
    if isolated and state.get("owner") != "ours":
        if state.get("loaded"):
            return {"unloaded": False, "still_loaded": True, "reason": "loaded_job_not_owned", "owner": state.get("owner")}
        return {"unloaded": False, "reason": "isolated_home"}
    if state.get("owner") == "foreign":
        return {"unloaded": False, "still_loaded": True, "reason": "loaded_job_not_owned", "owner": "foreign"}
    path = str(plan.get("path") or "")
    label = str(plan.get("label") or "")
    kind = str(plan.get("kind") or "")
    if os_name == "macos" or kind == "launchd":
        uid = os.getuid() if hasattr(os, "getuid") else ""
        boot = _run(["launchctl", "bootout", f"gui/{uid}", path])
        unloaded = _run(["launchctl", "unload", path])
        after = loaded_job_state(plan, os_name)
        return {"unloaded": not after.get("loaded"), "still_loaded": bool(after.get("loaded")), "kind": "launchd", "boot": boot, "unload": unloaded}
    if os_name == "windows" or kind == "windows-task":
        _run(["schtasks", "/End", "/TN", label])
        deleted = _run(["schtasks", "/Delete", "/TN", label, "/F"])
        return {"unloaded": deleted == 0, "kind": "windows-task"}
    disabled = _run(["systemctl", "--user", "disable", "--now", label]) if label else 1
    return {"unloaded": disabled == 0, "kind": "systemd"}
