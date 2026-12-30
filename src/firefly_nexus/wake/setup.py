"""Detect clients, provision wake adapters, and run the round-trip gate."""

from __future__ import annotations

import json
import os
import secrets
import socket
import sys
import time
from pathlib import Path
from typing import Any

from firefly_nexus.bridge.hello import hello
from firefly_nexus.bridge.local_mcp import LocalMCP
from firefly_nexus.wake.constants import PING_PREFIX, PROBE_AGENT
from firefly_nexus.wake.crypto import generate_secret, secret_mode_ok, write_secret
from firefly_nexus.wake.detect import detect
from firefly_nexus.wake.dispatch import dispatch_wake
from firefly_nexus.wake.paths import (
    mailbox_dir,
    resolve_home,
    secret_path,
    secrets_dir,
    wake_dir,
)
from firefly_nexus.wake.server import WakeServer
from firefly_nexus.wake.store import load_config, load_manifest, save_config, save_manifest


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    return port


def _participants(directory: Path) -> list[str]:
    try:
        data = json.loads((directory / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    names = list((data.get("participants") or {}).keys())
    return [name for name in names if name != PROBE_AGENT]


def _map_client_for_participant(name: str, clients: list[dict[str, Any]]) -> dict[str, Any] | None:
    folded = name.strip().lower().replace(" ", "-")
    for client in clients:
        cid = str(client.get("client_id") or "")
        if cid == folded or cid.replace("-", "") == folded.replace("-", ""):
            return client
        if folded in cid or cid in folded:
            return client
    return None


def _service_plan(home: Path, participant: str, os_name: str) -> dict[str, Any]:
    python = sys.executable or "python3"
    args = [python, "-m", "firefly_nexus", "wake", "serve", "--participant", participant, "--home", str(home)]
    if os_name == "macos":
        path = home / "Library" / "LaunchAgents" / f"com.firefly-nexus.wake.{participant}.plist"
        kind = "launchd"
    elif os_name == "windows":
        path = wake_dir(home) / "services" / f"wake-{participant}.xml"
        kind = "windows-task"
    else:
        path = home / ".config" / "systemd" / "user" / f"firefly-nexus-wake-{participant}.service"
        kind = "systemd"
    return {"kind": kind, "path": str(path), "argv": args, "participant": participant}


def _write_service(plan: dict[str, Any], os_name: str) -> None:
    path = Path(plan["path"])
    path.parent.mkdir(parents=True, exist_ok=True)
    argv = plan["argv"]
    if os_name == "macos":
        items = "\n".join(f"    <string>{item}</string>" for item in argv)
        text = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.firefly-nexus.wake.{plan['participant']}</string>
  <key>ProgramArguments</key>
  <array>
{items}
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
</dict>
</plist>
"""
    elif os_name == "windows":
        command = argv[0]
        arguments = " ".join(argv[1:])
        text = f"""<?xml version="1.0" encoding="UTF-8"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers><LogonTrigger><Enabled>true</Enabled></LogonTrigger></Triggers>
  <Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Actions Context="Author"><Exec><Command>{command}</Command><Arguments>{arguments}</Arguments></Exec></Actions>
</Task>
"""
    else:
        exec_start = " ".join(argv)
        text = (
            "[Unit]\nDescription=Firefly Nexus wake listener\n\n"
            "[Service]\nType=simple\n"
            f"ExecStart={exec_start}\nRestart=on-failure\n\n"
            "[Install]\nWantedBy=default.target\n"
        )
    path.write_text(text, encoding="utf-8")


def start_listeners(home: Path) -> list[WakeServer]:
    cfg = load_config(home)
    servers: list[WakeServer] = []
    for name, row in (cfg.get("participants") or {}).items():
        if str(row.get("adapter") or "passive") == "passive":
            continue
        port = int(row.get("port") or 0)
        server = WakeServer(name, home=home, port=port)
        server.start_background()
        servers.append(server)
    return servers


def _wait_reply(directory: Path, nonce: str, participant: str, timeout: float) -> dict[str, Any]:
    deadline = time.time() + timeout
    probe = LocalMCP(directory, PROBE_AGENT)
    while time.time() < deadline:
        box = probe.read_messages({"include_read": True})
        for message in box.get("messages") or []:
            body = str(message.get("body") or "")
            sender = str(message.get("from") or "")
            if nonce in body and sender == participant:
                return {"ok": True, "from": sender, "id": message.get("id")}
            if nonce in body and sender != participant:
                return {"ok": False, "reason": "wrong_participant", "from": sender}
        time.sleep(0.1)
    return {"ok": False, "reason": "no_round_trip_reply"}


def round_trip(
    participant: str,
    *,
    home: Path,
    directory: Path,
    timeout: float,
) -> dict[str, Any]:
    hello(PROBE_AGENT, directory=str(directory), platform="cli")
    nonce = secrets.token_hex(8)
    sender = LocalMCP(directory, PROBE_AGENT)
    sent = sender.send_message({"to": participant, "body": f"{PING_PREFIX}{nonce}", "subject": "wake-ping"})
    dispatched = dispatch_wake(
        recipient=participant,
        sender=PROBE_AGENT,
        msg_id=str(sent.get("id")),
        created="",
        home=home,
    )
    reply = _wait_reply(directory, nonce, participant, timeout)
    if reply.get("ok"):
        return {
            "wake": "ok",
            "round_trip": True,
            "nonce_confirmed": True,
            "dispatch": dispatched,
        }
    adapter = (load_config(home).get("participants") or {}).get(participant, {}).get("adapter") or "passive"
    if adapter == "passive" or dispatched.get("wake") == "passive":
        status = "queued_passive"
    else:
        status = "wake_failed"
    reason = reply.get("reason") or dispatched.get("reason") or "no_round_trip_reply"
    if dispatched.get("wake") == "wake_failed":
        reason = dispatched.get("reason") or reason
    return {
        "wake": status,
        "round_trip": False,
        "reason": reason,
        "fix": dispatched.get("fix")
        or "Confirm the client can call read_messages and send_message, then re-run wake doctor.",
        "dispatch": dispatched,
    }


def setup_wake(
    *,
    home: str | Path | None = None,
    directory: str | Path | None = None,
    opt_in_desktop: list[str] | None = None,
    enable_services: bool = False,
    start: bool = True,
    timeout: float = 20.0,
    dry_run: bool = False,
) -> dict[str, Any]:
    root = resolve_home(home)
    box = mailbox_dir(root, directory)
    detected = detect(home=root, opt_in_desktop=opt_in_desktop)
    names = _participants(box)
    report: dict[str, Any] = {
        "ok": False,
        "command": "wake.setup",
        "os": detected["os"],
        "clients": detected["clients"],
        "participants": [],
        "warnings": [],
        "schema_notes": detected["schema_notes"],
        "unverified": detected["unverified"],
        "path_collisions": detected["path_collisions"],
    }
    if dry_run:
        for name in names:
            client = _map_client_for_participant(name, detected["clients"])
            adapter = (client or {}).get("adapter") or "passive"
            report["participants"].append(
                {
                    "name": name,
                    "adapter": adapter,
                    "wake": "planned",
                    "client": None if client is None else client.get("client_id"),
                }
            )
        report["ok"] = True
        report["dry_run"] = True
        return report

    cfg = load_config(root)
    manifest = load_manifest(root)
    secrets_dir(root).mkdir(parents=True, exist_ok=True)
    try:
        secrets_dir(root).chmod(0o700)
    except OSError:
        pass

    planned_rows: dict[str, Any] = {}
    for name in names:
        client = _map_client_for_participant(name, detected["clients"])
        adapter = "passive"
        row: dict[str, Any] = {
            "name": name,
            "adapter": "passive",
            "self_names": [name],
            "warning": f"{name} does not wake on its own; messages wait until someone opens the client.",
        }
        if client:
            adapter = str(client.get("adapter") or "passive")
            row["adapter"] = adapter
            row["client_id"] = client.get("client_id")
            if adapter == "cli":
                row["cli_mode"] = client.get("cli_mode") or "headless"
                row["cli_binary"] = client.get("cli_binary")
                row["tmux_session"] = client.get("tmux_session") or os.environ.get("FIREFLY_NEXUS_WAKE_TMUX_SESSION") or ""
            if adapter == "desktop-app":
                row["desktop_app"] = client.get("desktop_app")
                row["opt_in_desktop"] = True
            if adapter == "webhook":
                row["target_url"] = client.get("target_url")
            if client.get("warning"):
                row["warning"] = client["warning"]
                report["warnings"].append({"participant": name, "warning": client["warning"]})
        if adapter != "passive":
            port = int((cfg.get("participants") or {}).get(name, {}).get("port") or 0) or _free_port()
            row["port"] = port
            row["listen_url"] = f"http://127.0.0.1:{port}/wake"
            secret_file = secret_path(name, root)
            if not secret_file.is_file():
                write_secret(secret_file, generate_secret())
                manifest["secrets"].append(str(secret_file))
            if not secret_mode_ok(secret_file) and os.name != "nt":
                report["warnings"].append({"participant": name, "warning": "secret file mode is not 0600"})
            plan = _service_plan(root, name, detected["os"])
            _write_service(plan, detected["os"])
            manifest["services"].append(plan)
            manifest["files"].append(plan["path"])
            manifest["urls"].append(row["listen_url"])
        planned_rows[name] = row
        if adapter == "passive":
            report["warnings"].append(
                {
                    "participant": name,
                    "warning": row["warning"],
                }
            )

    cfg["participants"] = planned_rows
    save_config(cfg, root)
    save_manifest(manifest, root)

    servers: list[WakeServer] = []
    if start:
        servers = start_listeners(root)
        time.sleep(0.05)

    try:
        all_ok = True
        for name in names:
            row = planned_rows[name]
            adapter = row.get("adapter") or "passive"
            if adapter == "passive":
                entry = {
                    "name": name,
                    "adapter": "passive",
                    "wake": "queued_passive",
                    "reason": row.get("warning"),
                    "fix": "Install a supported client adapter or keep the visible passive warning.",
                }
                all_ok = False
            else:
                gate = round_trip(name, home=root, directory=box, timeout=timeout)
                entry = {
                    "name": name,
                    "adapter": adapter,
                    "wake": gate["wake"],
                    "round_trip": gate.get("round_trip"),
                    "reason": gate.get("reason"),
                    "fix": gate.get("fix"),
                }
                if gate["wake"] != "ok":
                    all_ok = False
            report["participants"].append(entry)
        # Health or tools/list is never enough: ok only when every participant completed the round trip.
        report["ok"] = bool(names) and all_ok and all(item.get("wake") == "ok" for item in report["participants"])
        if not names:
            report["ok"] = False
            report["reason"] = "no_participants"
            report["fix"] = "Register participants with firefly-nexus hello --as NAME first."
    finally:
        if start and not enable_services:
            # Listeners started for the gate stay up only when the caller asked to keep them.
            # Tests pass start=True and then shut down via the returned handle if needed.
            report["_servers"] = servers
        elif not start:
            for server in servers:
                server.shutdown()
    if enable_services:
        report["services_enabled"] = False
        report["warnings"].append(
            {
                "warning": "Service files were written. firefly-nexus does not load launchd, systemd, or Task Scheduler unless --enable-services is used on a real user session.",
            }
        )
    return report


def doctor_wake(
    *,
    home: str | Path | None = None,
    directory: str | Path | None = None,
    timeout: float = 20.0,
) -> dict[str, Any]:
    root = resolve_home(home)
    box = mailbox_dir(root, directory)
    cfg = load_config(root)
    names = _participants(box)
    servers = start_listeners(root)
    time.sleep(0.05)
    participants = []
    try:
        for name in names:
            row = (cfg.get("participants") or {}).get(name) or {"adapter": "passive"}
            adapter = str(row.get("adapter") or "passive")
            if adapter == "passive":
                participants.append(
                    {
                        "name": name,
                        "adapter": "passive",
                        "wake": "queued_passive",
                        "reason": row.get("warning")
                        or f"{name} does not wake on its own; messages wait until someone opens the client.",
                    }
                )
                continue
            # Unsigned POST must fail; this is not the success gate.
            gate = round_trip(name, home=root, directory=box, timeout=timeout)
            participants.append(
                {
                    "name": name,
                    "adapter": adapter,
                    "wake": gate["wake"],
                    "round_trip": gate.get("round_trip"),
                    "reason": gate.get("reason"),
                    "fix": gate.get("fix"),
                }
            )
    finally:
        for server in servers:
            server.shutdown()
    ok = bool(participants) and all(item.get("wake") == "ok" for item in participants)
    return {
        "ok": ok,
        "command": "wake.doctor",
        "participants": participants,
        "note": "wake=ok requires a Nexus reply carrying the ping nonce from the same participant.",
    }


def restore_wake(*, home: str | Path | None = None, dry_run: bool = False) -> dict[str, Any]:
    root = resolve_home(home)
    manifest = load_manifest(root)
    removed: list[str] = []
    planned = list(manifest.get("files") or []) + list(manifest.get("secrets") or [])
    planned.append(str(wake_dir(root) / "config.json"))
    planned.append(str(wake_dir(root) / "manifest.json"))
    if dry_run:
        return {"ok": True, "command": "wake.restore", "dry_run": True, "would_remove": planned}
    for item in planned:
        path = Path(item)
        if path.is_file() and not path.is_symlink():
            try:
                path.unlink()
                removed.append(str(path))
            except OSError:
                pass
    cfg_path = wake_dir(root) / "config.json"
    if cfg_path.exists():
        try:
            cfg_path.unlink()
        except OSError:
            pass
    man_path = wake_dir(root) / "manifest.json"
    if man_path.exists():
        try:
            man_path.unlink()
        except OSError:
            pass
    leftover_secrets = []
    folder = secrets_dir(root)
    if folder.is_dir():
        leftover_secrets = [str(path) for path in folder.glob("*.secret")]
    leftover_urls = []
    cfg = load_config(root)
    for row in (cfg.get("participants") or {}).values():
        if row.get("listen_url"):
            leftover_urls.append(row["listen_url"])
    return {
        "ok": not leftover_secrets and not leftover_urls,
        "command": "wake.restore",
        "removed": removed,
        "leftover_secrets": leftover_secrets,
        "leftover_urls": leftover_urls,
    }


def status_wake(*, home: str | Path | None = None, directory: str | Path | None = None) -> dict[str, Any]:
    root = resolve_home(home)
    box = mailbox_dir(root, directory)
    cfg = load_config(root)
    rows = []
    for name in _participants(box):
        row = (cfg.get("participants") or {}).get(name) or {"adapter": "passive"}
        rows.append(
            {
                "name": name,
                "adapter": row.get("adapter") or "passive",
                "listen_url": row.get("listen_url"),
                "warning": row.get("warning"),
            }
        )
    return {"ok": True, "command": "wake.status", "participants": rows}
