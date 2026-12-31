"""Detect clients, provision wake adapters, and run the round-trip gate."""

from __future__ import annotations

import json
import os
import secrets
import socket
import time
from pathlib import Path
from typing import Any

from firefly_nexus.engine.discover import undo_setup_entry
from firefly_nexus.engine.hello import hello
from firefly_nexus.engine.local_mcp import LocalMCP
from firefly_nexus.wake.constants import (
    DEFAULT_ROUND_TRIP_TIMEOUT_SEC,
    PING_INSTRUCTION,
    PING_PREFIX,
    PROBE_AGENT,
)
from firefly_nexus.wake.crypto import generate_secret, secret_mode_ok, write_secret
from firefly_nexus.wake.detect import detect
from firefly_nexus.wake.headless import cleanup_headless
from firefly_nexus.wake.logutil import log_paths, remove_logs
from firefly_nexus.wake.paths import (
    mailbox_dir,
    record_mailbox_home,
    resolve_home,
    secret_path,
    secrets_dir,
    wake_dir,
)
from firefly_nexus.wake.server import WakeServer
from firefly_nexus.wake.services import (
    load_service,
    service_plan,
    unload_service,
    write_service,
)
from firefly_nexus.wake.store import (
    load_config,
    load_manifest,
    save_config,
    save_manifest,
)


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    return port


def _register_opted_participants(
    directory: Path,
    *groups: list[str] | None,
    client_map: dict[str, str] | None = None,
) -> None:
    seen: set[str] = set()
    existing = set(_participants(directory))
    mapped_clients = set((client_map or {}).values())
    for group in groups:
        for raw in group or []:
            name = str(raw).strip()
            if not name or name in seen or name == PROBE_AGENT:
                continue
            seen.add(name)
            if name in existing or name in mapped_clients:
                continue
            hello(name, directory=str(directory), platform=name)


def _participants(directory: Path) -> list[str]:
    try:
        data = json.loads((directory / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    names = list((data.get("participants") or {}).keys())
    return [name for name in names if name != PROBE_AGENT]


def _map_client_for_participant(
    name: str,
    clients: list[dict[str, Any]],
    client_map: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    mapped = (client_map or {}).get(name)
    if mapped:
        for client in clients:
            if str(client.get("client_id") or "") == mapped:
                return client
    folded = name.strip().lower().replace(" ", "-")
    exact = []
    partial = []
    for client in clients:
        cid = str(client.get("client_id") or "")
        if cid == folded or cid.replace("-", "") == folded.replace("-", ""):
            exact.append(client)
            continue
        if folded in cid or cid in folded:
            partial.append(client)
    if exact:
        return exact[0]
    if not partial:
        return None
    partial.sort(key=lambda item: len(str(item.get("client_id") or "")), reverse=True)
    return partial[0]


def start_listeners(home: Path) -> list[WakeServer]:
    cfg = load_config(home)
    servers: list[WakeServer] = []
    for name, row in (cfg.get("participants") or {}).items():
        if str(row.get("adapter") or "passive") == "passive":
            continue
        port = int(row.get("port") or 0)
        try:
            server = WakeServer(name, home=home, port=port)
        except OSError:
            # A previous setup or service may already be listening on this port.
            continue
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
    sent = sender.send_message(
        {"to": participant, "body": f"{PING_PREFIX}{nonce}\n{PING_INSTRUCTION}", "subject": "wake-ping"}
    )
    dispatched = {
        "wake": sent.get("wake"),
        "wake_mode": sent.get("wake_mode"),
        "reason": sent.get("reason"),
        "fix": sent.get("fix"),
    }
    reply = _wait_reply(directory, nonce, participant, timeout)
    dispatch_failed = dispatched.get("wake") == "wake_failed"
    if reply.get("ok") and not dispatch_failed:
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
    if dispatch_failed:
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
    opt_in_headless: list[str] | None = None,
    enable_services: bool = False,
    start: bool = True,
    timeout: float = DEFAULT_ROUND_TRIP_TIMEOUT_SEC,
    dry_run: bool = False,
    isolated: bool | None = None,
    client_map: dict[str, str] | None = None,
    headless_debug: bool = False,
) -> dict[str, Any]:
    isolated_home = bool(home) if isolated is None else isolated
    root = resolve_home(home)
    box = mailbox_dir(root, directory)
    record_mailbox_home(box, root)
    detected = detect(home=root, opt_in_desktop=opt_in_desktop, opt_in_headless=opt_in_headless)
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
            client = _map_client_for_participant(name, detected["clients"], client_map)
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

    _register_opted_participants(box, opt_in_desktop, opt_in_headless, client_map=client_map)
    names = _participants(box)
    cfg = load_config(root)
    manifest = load_manifest(root)
    secrets_dir(root).mkdir(parents=True, exist_ok=True)
    try:
        secrets_dir(root).chmod(0o700)
    except OSError:
        pass

    planned_rows: dict[str, Any] = {}
    for name in names:
        client = _map_client_for_participant(name, detected["clients"], client_map)
        adapter = "passive"
        row: dict[str, Any] = {
            "name": name,
            "adapter": "passive",
            "self_names": [name],
        }
        if client:
            adapter = str(client.get("adapter") or "passive")
            row["adapter"] = adapter
            row["client_id"] = client.get("client_id")
            if adapter == "cli":
                session = str(client.get("tmux_session") or os.environ.get("FIREFLY_NEXUS_WAKE_TMUX_SESSION") or "")
                mode = str(client.get("cli_mode") or "headless")
                if mode == "tmux" and not session:
                    mode = "headless" if client.get("headless_opt_in") else "passive"
                    if mode == "passive":
                        adapter = "passive"
                        row["adapter"] = "passive"
                row["cli_mode"] = mode
                row["cli_binary"] = client.get("cli_binary")
                if mode == "tmux":
                    row["tmux_session"] = session
                if mode == "headless":
                    row["headless_opt_in"] = bool(client.get("headless_opt_in"))
            if adapter == "desktop-app":
                row["desktop_app"] = client.get("desktop_app")
                row["opt_in_desktop"] = True
            if adapter == "webhook":
                row["target_url"] = client.get("target_url")
            if adapter == "passive":
                row["warning"] = client.get("warning") or (
                    f"{name} does not wake on its own; messages wait until someone opens the client."
                )
                report["warnings"].append({"participant": name, "warning": row["warning"]})
            elif client.get("warning"):
                row["warning"] = client["warning"]
                report["warnings"].append({"participant": name, "warning": client["warning"]})
        else:
            row["warning"] = f"{name} does not wake on its own; messages wait until someone opens the client."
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
            plan = service_plan(root, name, detected["os"])
            write_service(plan, detected["os"])
            manifest["services"].append(plan)
            manifest["files"].append(plan["path"])
            manifest["urls"].append(row["listen_url"])
        planned_rows[name] = row
        if adapter == "passive" and not client:
            report["warnings"].append(
                {
                    "participant": name,
                    "warning": row["warning"],
                }
            )

    cfg["participants"] = planned_rows
    cfg["mailbox"] = str(box)
    cfg["headless_debug"] = bool(headless_debug)
    save_config(cfg, root)
    if enable_services:
        for plan in manifest.get("services") or []:
            unload_service(plan, detected["os"], isolated=isolated_home)
            plan["load"] = load_service(plan, detected["os"], isolated=isolated_home)
    save_manifest(manifest, root)

    servers: list[WakeServer] = []
    services_live = enable_services and not isolated_home and any(
        (item.get("load") or {}).get("loaded") for item in manifest.get("services") or []
    )
    if start and not services_live:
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
        loaded = [item.get("load") or {} for item in load_manifest(root).get("services") or []]
        report["services_enabled"] = bool(loaded) and all(item.get("loaded") for item in loaded if item.get("reason") != "isolated_home")
        if isolated_home:
            report["services_enabled"] = False
            report["warnings"].append({"warning": "Service files were written. Isolated --home installs do not load the OS scheduler."})
    return report


def doctor_wake(
    *,
    home: str | Path | None = None,
    directory: str | Path | None = None,
    timeout: float = DEFAULT_ROUND_TRIP_TIMEOUT_SEC,
) -> dict[str, Any]:
    root = resolve_home(home)
    box = mailbox_dir(root, directory)
    record_mailbox_home(box, root)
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


def _wake_leftover_paths(root: Path) -> list[Path]:
    found: list[Path] = []
    state_dir = wake_dir(root) / "state"
    if state_dir.is_dir():
        found.extend(sorted(state_dir.glob("*.json")))
    logs = wake_dir(root) / "logs"
    if logs.is_dir():
        found.extend(sorted(logs.glob("headless-*.log")))
    return found


def _remove_wake_leftovers(root: Path) -> list[str]:
    removed: list[str] = []
    for path in _wake_leftover_paths(root):
        if path.is_file() and not path.is_symlink():
            try:
                path.unlink()
                removed.append(str(path))
            except OSError:
                pass
    for folder in (wake_dir(root) / "state", wake_dir(root) / "logs"):
        if folder.is_dir() and not folder.is_symlink():
            try:
                folder.rmdir()
            except OSError:
                pass
    return removed


def restore_wake(*, home: str | Path | None = None, dry_run: bool = False, isolated: bool | None = None) -> dict[str, Any]:
    isolated_home = bool(home) if isolated is None else isolated
    root = resolve_home(home)
    manifest = load_manifest(root)
    removed: list[str] = []
    planned = list(manifest.get("files") or []) + list(manifest.get("secrets") or [])
    planned.extend(str(path) for path in log_paths(root))
    planned.extend(str(path) for path in _wake_leftover_paths(root))
    planned.append(str(wake_dir(root) / "config.json"))
    planned.append(str(wake_dir(root) / "manifest.json"))
    if dry_run:
        return {"ok": True, "command": "wake.restore", "dry_run": True, "would_remove": planned}
    restored_configs: list[str] = []
    for item in manifest.get("configs") or []:
        path = Path(str(item.get("path") or ""))
        result = undo_setup_entry(path, item)
        if result in {"removed_entry", "removed_created_file"}:
            restored_configs.append(str(path))
        backup = Path(str(item.get("backup") or ""))
        if result in {"removed_entry", "removed_created_file"} and backup.is_file() and not backup.is_symlink():
            backup.unlink()
            removed.append(str(backup))
    os_name = detect(home=root).get("os") or "linux"
    still_loaded: list[dict[str, Any]] = []
    for service in manifest.get("services") or []:
        result = unload_service(service, str(os_name), isolated=isolated_home)
        if result.get("still_loaded"):
            still_loaded.append({"label": service.get("label"), "reason": result.get("reason")})
    removed.extend(remove_logs(root))
    removed.extend(_remove_wake_leftovers(root))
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
    registry = root / ".firefly-nexus" / "registry.json"
    if manifest.get("configs") and registry.is_file() and not registry.is_symlink():
        registry.unlink()
        removed.append(str(registry))
    cleanup_headless(root)
    folder = secrets_dir(root)
    if folder.is_dir():
        for secret_file in folder.glob("*.secret"):
            if secret_file.is_file() and not secret_file.is_symlink():
                secret_file.unlink()
                removed.append(str(secret_file))
        try:
            folder.rmdir()
        except OSError:
            pass
    leftover_secrets = []
    if folder.is_dir():
        leftover_secrets = [str(path) for path in folder.glob("*.secret")]
    leftover_urls = []
    cfg = load_config(root)
    for row in (cfg.get("participants") or {}).values():
        if row.get("listen_url"):
            leftover_urls.append(row["listen_url"])
    return {
        "ok": not leftover_secrets and not leftover_urls and not still_loaded,
        "still_loaded": still_loaded,
        "command": "wake.restore",
        "removed": removed,
        "leftover_secrets": leftover_secrets,
        "leftover_urls": leftover_urls,
        "restored_configs": restored_configs,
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
