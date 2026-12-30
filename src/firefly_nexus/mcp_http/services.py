"""Write, load, and unload the local HTTP MCP user service."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from firefly_nexus.autostart import systemd_quote, windows_quote
from firefly_nexus.mcp_http.paths import http_dir
from firefly_nexus.wake.detect import detect
from firefly_nexus.wake.launch import app_bundle_for, service_path, stable_executable
from firefly_nexus.wake.paths import data_dir
from firefly_nexus.wake.services import load_service, unload_service


def planned_executable(home: str | Path | None = None) -> Path:
    """Return the service executable path without copying or creating files."""
    source = Path(sys.executable or "python3")
    if not getattr(sys, "frozen", False):
        return source
    dest_dir = data_dir(home) / "bin"
    bundle = app_bundle_for(source)
    if bundle is not None:
        return dest_dir / bundle.name / "Contents" / "MacOS" / source.name
    return dest_dir / ("firefly-nexus.exe" if os.name == "nt" else "firefly-nexus")


def serve_argv(
    home: str | Path,
    directory: str | Path | None,
    port: int,
    *,
    install: bool = True,
) -> list[str]:
    exe = stable_executable(home) if install else planned_executable(home)
    args = ["mcp-http", "serve", "--home", str(home), "--port", str(int(port))]
    if directory:
        args.extend(["--dir", str(directory)])
    if getattr(sys, "frozen", False):
        return [str(exe), *args]
    return [str(exe), "-m", "firefly_nexus", *args]


def service_target(home: Path, os_name: str) -> dict[str, str]:
    if os_name == "macos":
        path = home / "Library" / "LaunchAgents" / "com.firefly-nexus.mcp-http.plist"
        kind = "launchd"
        label = "com.firefly-nexus.mcp-http"
    elif os_name == "windows":
        path = http_dir(home) / "services" / "mcp-http.xml"
        kind = "windows-task"
        label = "FireflyNexusMcpHttp"
    else:
        path = home / ".config" / "systemd" / "user" / "firefly-nexus-mcp-http.service"
        kind = "systemd"
        label = "firefly-nexus-mcp-http.service"
    return {"kind": kind, "path": str(path), "label": label}


def service_plan(
    home: Path,
    directory: str | Path | None,
    port: int,
    os_name: str,
    *,
    install: bool = True,
) -> dict[str, Any]:
    target = service_target(home, os_name)
    return {
        **target,
        "argv": serve_argv(home, directory, port, install=install),
        "home": str(home),
        "port": int(port),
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
        text = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers><LogonTrigger><Enabled>true</Enabled></LogonTrigger></Triggers>
  <Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><ExecutionTimeLimit>PT0S</ExecutionTimeLimit></Settings>
  <Actions Context="Author"><Exec><Command>{xml_escape(command)}</Command><Arguments></Arguments></Exec></Actions>
</Task>
"""
    else:
        exec_start = " ".join(systemd_quote(item) for item in argv)
        text = (
            "[Unit]\nDescription=Firefly Nexus local HTTP MCP\n\n"
            "[Service]\nType=simple\n"
            f"Environment=PATH={service_path(plan.get('home'))}\n"
            f"ExecStart={exec_start}\nRestart=on-failure\n\n"
            "[Install]\nWantedBy=default.target\n"
        )
    blob = text
    if "Bearer " in blob or "token=" in blob.lower():
        raise ValueError("refusing to write a service file that looks like it contains a token")
    if os_name == "windows":
        path.write_text(blob, encoding="utf-16")
    else:
        path.write_text(blob, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def os_name_for(home: Path) -> str:
    return str(detect(home=home).get("os") or "linux")


def load_http_service(plan: dict[str, Any], os_name: str, *, isolated: bool) -> dict[str, Any]:
    return load_service(plan, os_name, isolated=isolated)


def unload_http_service(plan: dict[str, Any], os_name: str, *, isolated: bool) -> dict[str, Any]:
    return unload_service(plan, os_name, isolated=isolated)
