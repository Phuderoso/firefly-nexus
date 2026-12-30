"""Load and save wake configuration. Secrets stay in separate 0600 files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from firefly_nexus.resilience import atomic_write_json
from firefly_nexus.wake.paths import config_path, manifest_path, wake_dir


def empty_config() -> dict[str, Any]:
    return {
        "version": 1,
        "cooldown_sec": 30,
        "pair_limit_per_hour": 6,
        "hourly_limit": 30,
        "participants": {},
    }


def load_config(home: str | Path | None = None) -> dict[str, Any]:
    path = config_path(home)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty_config()
    if not isinstance(data, dict):
        return empty_config()
    data.setdefault("participants", {})
    data.setdefault("cooldown_sec", 30)
    data.setdefault("pair_limit_per_hour", 6)
    data.setdefault("hourly_limit", 30)
    return data


def save_config(data: dict[str, Any], home: str | Path | None = None) -> Path:
    folder = wake_dir(home)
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
        return {"files": [], "services": [], "secrets": [], "urls": []}
    if not isinstance(data, dict):
        return {"files": [], "services": [], "secrets": [], "urls": []}
    for key in ("files", "services", "secrets", "urls"):
        data.setdefault(key, [])
    return data


def save_manifest(data: dict[str, Any], home: str | Path | None = None) -> Path:
    folder = wake_dir(home)
    folder.mkdir(parents=True, exist_ok=True)
    return atomic_write_json(manifest_path(home), data, mode=0o600)


def participant_config(name: str, home: str | Path | None = None) -> dict[str, Any] | None:
    cfg = load_config(home)
    parts = cfg.get("participants") or {}
    if name in parts and isinstance(parts[name], dict):
        row = dict(parts[name])
        row.setdefault("name", name)
        return row
    lowered = name.strip().lower()
    for key, value in parts.items():
        if str(key).strip().lower() == lowered and isinstance(value, dict):
            row = dict(value)
            row.setdefault("name", key)
            return row
    return None
