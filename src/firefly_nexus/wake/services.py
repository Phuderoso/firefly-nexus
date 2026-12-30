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
    <string>{xml_escape(service_path())}</string>
  </dict>
</dict>
</plist>
"""
    elif os_name == "windows":
        command = argv[0]
        arguments = " ".join(windows_quote(item) for item in argv[1:])
        text = f"""<?xml version="1.0" encoding="UTF-8"?>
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
            f"Environment=PATH={service_path()}\n"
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


def unload_service(plan: dict[str, Any], os_name: str, *, isolated: bool) -> dict[str, Any]:
    if isolated:
        return {"unloaded": False, "reason": "isolated_home"}
    path = str(plan.get("path") or "")
    label = str(plan.get("label") or "")
    kind = str(plan.get("kind") or "")
    if os_name == "macos" or kind == "launchd":
        uid = os.getuid() if hasattr(os, "getuid") else ""
        boot = _run(["launchctl", "bootout", f"gui/{uid}", path])
        unloaded = _run(["launchctl", "unload", path])
        return {"unloaded": boot == 0 or unloaded == 0, "kind": "launchd"}
    if os_name == "windows" or kind == "windows-task":
        _run(["schtasks", "/End", "/TN", label])
        deleted = _run(["schtasks", "/Delete", "/TN", label, "/F"])
        return {"unloaded": deleted == 0, "kind": "windows-task"}
    disabled = _run(["systemctl", "--user", "disable", "--now", label]) if label else 1
    return {"unloaded": disabled == 0, "kind": "systemd"}
