"""Config, tokens, and restore manifest for local HTTP MCP. Tokens are never printed."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from firefly_nexus.mcp_http.paths import (
    config_path,
    http_dir,
    manifest_path,
    token_path,
    tokens_dir,
)
from firefly_nexus.resilience import atomic_write_json
from firefly_nexus.wake.crypto import (
    generate_secret,
    load_secret,
    secret_mode_ok,
    write_secret,
)

DEFAULT_PORT = 17321


def empty_config() -> dict[str, Any]:
    return {"version": 1, "port": DEFAULT_PORT, "directory": None, "participants": []}


def load_config(home: str | Path | None = None) -> dict[str, Any]:
    path = config_path(home)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty_config()
    if not isinstance(data, dict):
        return empty_config()
    data.setdefault("port", DEFAULT_PORT)
    data.setdefault("participants", [])
    data.setdefault("directory", None)
    return data


def save_config(data: dict[str, Any], home: str | Path | None = None) -> Path:
    folder = http_dir(home)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        folder.chmod(0o700)
    except OSError:
        pass
    return atomic_write_json(config_path(home), data, mode=0o600)


def load_manifest(home: str | Path | None = None) -> dict[str, Any]:
    path = manifest_path(home)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"files": [], "services": [], "tokens": []}
    if not isinstance(data, dict):
        return {"files": [], "services": [], "tokens": []}
    for key in ("files", "services", "tokens"):
        data.setdefault(key, [])
    return data


def save_manifest(data: dict[str, Any], home: str | Path | None = None) -> Path:
    folder = http_dir(home)
    folder.mkdir(parents=True, exist_ok=True)
    return atomic_write_json(manifest_path(home), data, mode=0o600)


def ensure_token(participant: str, home: str | Path | None = None) -> Path:
    path = token_path(participant, home)
    folder = tokens_dir(home)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        folder.chmod(0o700)
        http_dir(home).chmod(0o700)
    except OSError:
        pass
    if path.is_file() and not path.is_symlink() and secret_mode_ok(path) and load_secret(path):
        return path
    write_secret(path, generate_secret())
    return path


def read_token(participant: str, home: str | Path | None = None) -> str | None:
    path = token_path(participant, home)
    if not path.is_file() or path.is_symlink() or not secret_mode_ok(path):
        return None
    raw = load_secret(path)
    if not raw:
        return None
    return raw.decode("ascii", errors="strict")


def list_participant_tokens(home: str | Path | None = None) -> dict[str, str]:
    cfg = load_config(home)
    found: dict[str, str] = {}
    for name in (cfg.get("participants") or []):
        label = str(name).strip()
        if not label:
            continue
        token = read_token(label, home)
        if token:
            found[label] = token
    return found
