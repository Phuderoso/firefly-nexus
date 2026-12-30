"""Complete first-run setup: participants, MCP config, wake, and round trip."""

from __future__ import annotations

import platform
import sys
import tomllib
from pathlib import Path
from typing import Any

from firefly_nexus.engine.discover import (
    ENTRY_NAME,
    HOSTS,
    apply,
    host_section,
    load_config_text,
)
from firefly_nexus.engine.hello import hello
from firefly_nexus.wake.constants import DEFAULT_ROUND_TRIP_TIMEOUT_SEC
from firefly_nexus.wake.detect import desktop_wake_allowed, detect
from firefly_nexus.wake.launch import mcp_command, stable_executable
from firefly_nexus.wake.paths import mailbox_dir, resolve_home
from firefly_nexus.wake.setup import setup_wake
from firefly_nexus.wake.store import load_manifest, save_manifest

MANUAL_HOSTS = {
    "openbot": "OpenBot keeps MCP settings in a database. Add the Nexus server manually.",
}


def _host_config_path(home: Path, client_id: str) -> Path | None:
    for host in HOSTS:
        if host["host"] != client_id:
            continue
        rels = [str(rel) for rel in (host.get("paths") or [])]
        candidates = [home / rel for rel in rels]
        for path in candidates:
            if path.is_file():
                return path
        system = platform.system()
        for rel, path in zip(rels, candidates, strict=True):
            if system == "Darwin" and rel.startswith("Library/"):
                return path
            if system == "Windows" and rel.startswith("AppData/"):
                return path
        for rel, path in zip(rels, candidates, strict=True):
            if not rel.startswith("Library/") and not rel.startswith("AppData/"):
                return path
        return candidates[0] if candidates else None
    return None


def _ensure_config(path: Path, fmt: str) -> bool:
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "toml":
        path.write_text("", encoding="utf-8")
    else:
        path.write_text("{}\n", encoding="utf-8")
    return True


def first_run_setup(
    *,
    home: str | Path | None = None,
    directory: str | Path | None = None,
    clients: list[dict[str, Any]] | None = None,
    timeout: float = DEFAULT_ROUND_TRIP_TIMEOUT_SEC,
    enable_services: bool = True,
) -> dict[str, Any]:
    root = resolve_home(home)
    box = mailbox_dir(root, directory)
    detected = detect(home=root)
    by_id = {str(item.get("client_id")): item for item in detected.get("clients") or []}
    selected = clients or []
    report: dict[str, Any] = {
        "ok": False,
        "command": "wake.first_run",
        "configured": [],
        "manual": [],
        "participants": [],
    }
    stable = stable_executable(root)
    command = mcp_command(root)
    manifest = load_manifest(root)
    manifest.setdefault("configs", [])
    manifest.setdefault("participants", [])
    if getattr(sys, "frozen", False):
        manifest.setdefault("files", [])
        if str(stable) not in manifest["files"]:
            manifest["files"].append(str(stable))

    opted: list[str] = []
    opted_headless: list[str] = []
    client_map: dict[str, str] = {}
    for item in selected:
        client_id = str(item.get("client_id") or "")
        participant = str(item.get("participant") or client_id).strip() or client_id
        client_map[participant] = client_id
        if item.get("opt_in_desktop") and desktop_wake_allowed():
            opted.append(client_id)
        if item.get("opt_in_headless"):
            opted_headless.append(client_id)
        detected_client = by_id.get(client_id) or {}
        if detected_client.get("kind") == "desktop" and not detected_client.get("mcp_config", True):
            hello(participant, directory=str(box), platform=client_id)
            manifest["participants"].append(participant)
            report["manual"].append(
                {
                    "client_id": client_id,
                    "participant": participant,
                    "steps": (
                        f"{detected_client.get('app_name') or client_id} has no automatic Nexus mailbox config. "
                        "Connect the local mailbox manually. Desktop wake stays off in 0.4.0."
                    ),
                }
            )
            continue
        if client_id in MANUAL_HOSTS or client_id not in by_id and client_id not in {h["host"] for h in HOSTS}:
            report["manual"].append(
                {
                    "client_id": client_id,
                    "steps": MANUAL_HOSTS.get(client_id)
                    or f"Add the Nexus MCP server manually for {client_id}, then run read_messages.",
                }
            )
            continue
        hello(participant, directory=str(box), platform=client_id)
        manifest["participants"].append(participant)
        config_host = "cursor" if client_id == "cursor-agent" else client_id
        host = next((h for h in HOSTS if h["host"] == config_host), None)
        config_path = _host_config_path(root, config_host)
        if host is None or config_path is None:
            report["manual"].append(
                {
                    "client_id": client_id,
                    "participant": participant,
                    "steps": f"Register `{' '.join(command)}` as the Nexus MCP server in {client_id}.",
                }
            )
            continue
        created = _ensure_config(config_path, str(host.get("fmt") or "json"))
        try:
            extra_env = {}
            if home is not None or directory is not None or root != Path.home().resolve():
                extra_env["FIREFLY_NEXUS_HOME"] = str(root)
                extra_env["FIREFLY_NEXUS_LOCAL_DIR"] = str(box)
            applied = apply(
                root,
                yes=True,
                only=config_host,
                agent=participant,
                command=command,
                extra_env=extra_env or None,
            )
        except Exception as exc:  # noqa: BLE001
            report["manual"].append(
                {
                    "client_id": client_id,
                    "participant": participant,
                    "steps": f"Could not edit {config_path}: {exc}. Add the Nexus MCP server manually.",
                }
            )
            continue
        changed = [row for row in applied.get("changed") or [] if row.get("config") == str(config_path)]
        written = None
        section: list[str] = []
        if config_path.is_file() and str(host.get("fmt") or "json") != "toml":
            data, _ = load_config_text(config_path.read_text(encoding="utf-8"))
            section = host_section(host, data)
            node = data
            for key in section:
                node = node.get(key) if isinstance(node, dict) else None
            written = node.get(ENTRY_NAME) if isinstance(node, dict) else None
        elif config_path.is_file():
            data = tomllib.loads(config_path.read_text(encoding="utf-8"))
            written = (data.get("mcp_servers") or {}).get(ENTRY_NAME)
            section = ["mcp_servers"]
        manifest["configs"].append(
            {
                "client_id": client_id,
                "path": str(config_path),
                "created": created,
                "fmt": str(host.get("fmt") or "json"),
                "section": section,
                "written": written,
                "changed": bool(changed),
                "backup": next((row.get("backup") for row in applied.get("changed") or [] if row.get("backup")), None),
                "participant": participant,
            }
        )
        report["configured"].append({"client_id": client_id, "participant": participant, "apply": applied})

    save_manifest(manifest, root)
    wake = setup_wake(
        home=root,
        directory=box,
        opt_in_desktop=opted,
        opt_in_headless=opted_headless,
        enable_services=enable_services,
        start=True,
        timeout=timeout,
        isolated=bool(home),
        client_map=client_map,
    )
    servers = wake.pop("_servers", [])
    for server in servers:
        server.shutdown()
    report["wake"] = wake
    report["participants"] = wake.get("participants") or []
    report["ok"] = bool(wake.get("ok"))
    report["stable_executable"] = str(stable)
    return report


def restore_first_run(*, home: str | Path | None = None) -> dict[str, Any]:
    root = resolve_home(home)
    manifest = load_manifest(root)
    restored: list[str] = []
    for item in manifest.get("configs") or []:
        path = Path(str(item.get("path") or ""))
        if item.get("created") and path.is_file() and not path.is_symlink():
            path.unlink()
            restored.append(str(path))
            continue
        backup = Path(str(item.get("backup") or ""))
        if backup.is_file() and not backup.is_symlink() and not path.is_symlink():
            path.write_bytes(backup.read_bytes())
            restored.append(str(path))
    return {"ok": True, "restored_configs": restored}
