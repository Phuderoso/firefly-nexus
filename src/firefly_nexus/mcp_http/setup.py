"""Opt-in setup and restore for the local HTTP MCP user service."""

from __future__ import annotations

import os
import shlex
from pathlib import Path
from typing import Any

from firefly_nexus.autostart import windows_quote
from firefly_nexus.bridge.local_mcp import validate_name
from firefly_nexus.mcp_http.paths import (
    config_path,
    http_dir,
    manifest_path,
    resolve_home,
    resolve_mailbox,
    token_path,
    tokens_dir,
)
from firefly_nexus.mcp_http.server import MCPHttpError, MCPHttpServer
from firefly_nexus.mcp_http.services import (
    load_http_service,
    os_name_for,
    service_plan,
    service_target,
    unload_http_service,
    write_service,
)
from firefly_nexus.mcp_http.store import (
    DEFAULT_PORT,
    ensure_token,
    list_participant_tokens,
    load_config,
    load_manifest,
    read_token,
    save_config,
    save_manifest,
)


def quote_cli_arg(value: str) -> str:
    if os.name == "nt":
        return windows_quote(value)
    return shlex.quote(value)


def connector_cmd(participant: str, home: str | Path) -> str:
    return (
        "firefly-nexus mcp-http connector --participant "
        + quote_cli_arg(participant)
        + " --home "
        + quote_cli_arg(str(home))
    )


def connector_entry(participant: str, *, home: str | Path | None = None, port: int | None = None) -> dict[str, Any]:
    name = validate_name(participant)
    cfg = load_config(home)
    listen_port = int(port if port is not None else cfg.get("port") or DEFAULT_PORT)
    token = read_token(name, home)
    if not token:
        raise MCPHttpError("no_token_for_participant")
    url = f"http://127.0.0.1:{listen_port}/mcp"
    return {
        "mcpServers": {
            "nexus": {
                "url": url,
                "serverUrl": url,
                "headers": {"Authorization": "Bearer " + token},
            }
        }
    }


def setup_http(
    *,
    participant: str,
    home: str | Path | None = None,
    directory: str | Path | None = None,
    port: int | None = None,
    enable_services: bool = False,
    dry_run: bool = False,
    isolated: bool | None = None,
) -> dict[str, Any]:
    isolated_home = bool(home) if isolated is None else isolated
    name = validate_name(participant)
    root = resolve_home(home)
    cfg = load_config(root)
    saved_directory = cfg.get("directory")
    if directory is None and saved_directory:
        box = resolve_mailbox(root, saved_directory)
    else:
        box = resolve_mailbox(root, directory)
    if port is None:
        listen_port = int(cfg.get("port") or DEFAULT_PORT)
    else:
        listen_port = int(port)
    os_name = os_name_for(root)
    plan = service_plan(root, box, listen_port, os_name, install=not dry_run)
    report: dict[str, Any] = {
        "ok": True,
        "command": "mcp-http.setup",
        "participant": name,
        "home": str(root),
        "directory": str(box),
        "port": listen_port,
        "url": f"http://127.0.0.1:{listen_port}/mcp",
        "token_file": str(token_path(name, root)),
        "service": {"kind": plan["kind"], "path": plan["path"], "label": plan["label"]},
        "isolated": isolated_home,
    }
    if dry_run:
        report["dry_run"] = True
        return report
    ensure_token(name, root)
    cfg = load_config(root)
    participants = [str(item) for item in (cfg.get("participants") or []) if str(item).strip()]
    if name not in participants:
        participants.append(name)
    cfg.update({"port": listen_port, "directory": str(box), "participants": participants})
    save_config(cfg, root)
    write_service(plan, os_name)
    manifest = load_manifest(root)
    files = [str(config_path(root)), str(manifest_path(root)), str(plan["path"])]
    if os_name == "windows":
        files.append(str(Path(plan["path"]).with_suffix(".cmd")))
    tokens = [str(token_path(item, root)) for item in participants]
    manifest["files"] = sorted(set(list(manifest.get("files") or []) + files))
    manifest["tokens"] = sorted(set(list(manifest.get("tokens") or []) + tokens))
    manifest["services"] = [plan]
    save_manifest(manifest, root)
    loaded = load_http_service(plan, os_name, isolated=isolated_home or not enable_services)
    report["service"].update(loaded)
    report["connector_cmd"] = connector_cmd(name, root)
    return report


def _owned_restore_paths(root: Path, os_name: str) -> list[Path]:
    target = service_target(root, os_name)
    owned = [
        config_path(root),
        manifest_path(root),
        Path(target["path"]),
    ]
    if os_name == "windows":
        owned.append(Path(target["path"]).with_suffix(".cmd"))
    folder = tokens_dir(root)
    if folder.is_dir() and not folder.is_symlink():
        owned.extend(sorted(path for path in folder.glob("*.token") if path.is_file() and not path.is_symlink()))
    return owned


def _is_owned_path(path: Path, root: Path, os_name: str) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        return False
    expected = {item.resolve() for item in _owned_restore_paths(root, os_name) if item.exists() or item == path}
    if resolved in expected:
        return True
    tokens = tokens_dir(root)
    try:
        resolved.relative_to(tokens.resolve())
    except (OSError, ValueError):
        return False
    return resolved.parent == tokens.resolve() and resolved.suffix == ".token" and resolved.is_file()


def restore_http(
    *,
    home: str | Path | None = None,
    dry_run: bool = False,
    isolated: bool | None = None,
) -> dict[str, Any]:
    isolated_home = bool(home) if isolated is None else isolated
    root = resolve_home(home)
    os_name = os_name_for(root)
    planned = [str(path) for path in _owned_restore_paths(root, os_name)]
    if dry_run:
        return {"ok": True, "command": "mcp-http.restore", "dry_run": True, "would_remove": planned}
    manifest = load_manifest(root)
    still_loaded: list[dict[str, Any]] = []
    expected_service = service_target(root, os_name)
    for service in manifest.get("services") or []:
        if str(service.get("path") or "") != str(expected_service["path"]):
            continue
        if str(service.get("label") or "") != str(expected_service["label"]):
            continue
        result = unload_http_service(expected_service, os_name, isolated=isolated_home)
        if result.get("still_loaded"):
            still_loaded.append({"label": expected_service.get("label"), "reason": result.get("reason")})
    removed: list[str] = []
    seen: set[str] = set()
    for item in planned:
        if item in seen:
            continue
        seen.add(item)
        path = Path(item)
        if not _is_owned_path(path, root, os_name):
            continue
        if path.is_file() and not path.is_symlink():
            try:
                path.unlink()
                removed.append(str(path))
            except OSError:
                pass
    folder = tokens_dir(root)
    for extra in (folder, http_dir(root) / "services", http_dir(root)):
        if extra.is_dir() and not extra.is_symlink():
            try:
                extra.rmdir()
            except OSError:
                pass
    leftover_tokens = []
    if folder.is_dir():
        leftover_tokens = [str(path) for path in folder.glob("*.token")]
    return {
        "ok": not leftover_tokens and not still_loaded,
        "command": "mcp-http.restore",
        "removed": removed,
        "leftover_tokens": leftover_tokens,
        "still_loaded": still_loaded,
    }


def serve_http(
    *,
    home: str | Path | None = None,
    directory: str | Path | None = None,
    host: str = "127.0.0.1",
    port: int | None = None,
    participant: str | None = None,
) -> MCPHttpServer:
    root = resolve_home(home)
    cfg = load_config(root)
    if participant:
        name = validate_name(participant)
        ensure_token(name, root)
        participants = [str(item) for item in (cfg.get("participants") or []) if str(item).strip()]
        if name not in participants:
            participants.append(name)
        cfg["participants"] = participants
        if directory:
            cfg["directory"] = str(resolve_mailbox(root, directory))
        if port is not None:
            cfg["port"] = int(port)
        save_config(cfg, root)
    box = resolve_mailbox(root, directory or cfg.get("directory"))
    listen_port = int(port if port is not None else cfg.get("port") or DEFAULT_PORT)
    if not list_participant_tokens(root):
        raise MCPHttpError("no_participant_tokens; run mcp-http setup --participant NAME --yes")
    return MCPHttpServer(home=root, directory=box, host=host, port=listen_port)


def status_http(*, home: str | Path | None = None) -> dict[str, Any]:
    root = resolve_home(home)
    cfg = load_config(root)
    names = [str(item) for item in (cfg.get("participants") or []) if str(item).strip()]
    return {
        "ok": True,
        "command": "mcp-http.status",
        "home": str(root),
        "port": int(cfg.get("port") or DEFAULT_PORT),
        "directory": cfg.get("directory"),
        "url": f"http://127.0.0.1:{int(cfg.get('port') or DEFAULT_PORT)}/mcp",
        "participants": names,
        "token_files": [str(token_path(name, root)) for name in names],
    }


__all__ = [
    "MCPHttpError",
    "connector_entry",
    "restore_http",
    "serve_http",
    "setup_http",
    "status_http",
]
