"""Wake data paths under the Firefly Nexus data directory."""

from __future__ import annotations

import json
import os
from pathlib import Path

from firefly_nexus.wake.constants import (
    CONFIG_NAME,
    DATA_DIR_NAME,
    LOG_NAME,
    MANIFEST_NAME,
    WAKE_DIR_NAME,
)


def resolve_home(home: str | Path | None = None) -> Path:
    if home:
        return Path(home).expanduser().resolve()
    override = os.environ.get("FIREFLY_NEXUS_HOME")
    if override:
        return Path(override).expanduser().resolve()
    return Path.home().resolve()


def data_dir(home: str | Path | None = None) -> Path:
    return resolve_home(home) / DATA_DIR_NAME


def wake_dir(home: str | Path | None = None) -> Path:
    return data_dir(home) / WAKE_DIR_NAME


def config_path(home: str | Path | None = None) -> Path:
    return wake_dir(home) / CONFIG_NAME


def manifest_path(home: str | Path | None = None) -> Path:
    return wake_dir(home) / MANIFEST_NAME


def secrets_dir(home: str | Path | None = None) -> Path:
    return wake_dir(home) / "secrets"


def secret_path(participant: str, home: str | Path | None = None) -> Path:
    slug = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in participant.strip().lower())
    slug = slug.strip("-") or "participant"
    return secrets_dir(home) / f"{slug}.secret"


def log_path(home: str | Path | None = None) -> Path:
    return wake_dir(home) / "logs" / LOG_NAME


def state_path(participant: str, home: str | Path | None = None) -> Path:
    slug = secret_path(participant, home).stem
    return wake_dir(home) / "state" / f"{slug}.json"


def record_mailbox_home(directory: Path, home: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    marker = directory / "wake-home.json"
    marker.write_text(json.dumps({"home": str(home)}) + "\n", encoding="utf-8")
    try:
        marker.chmod(0o600)
    except OSError:
        pass


def mailbox_dir(home: str | Path | None = None, directory: str | Path | None = None) -> Path:
    if directory:
        return Path(directory).expanduser()
    env = os.environ.get("FIREFLY_NEXUS_LOCAL_DIR")
    if env:
        return Path(env).expanduser()
    return data_dir(home) / "local-mailbox"
