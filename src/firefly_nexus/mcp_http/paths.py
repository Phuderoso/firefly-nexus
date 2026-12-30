"""Paths for the opt-in local HTTP MCP transport."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from firefly_nexus.wake.paths import data_dir, mailbox_dir, resolve_home

HTTP_DIR_NAME = "mcp-http"
CONFIG_NAME = "config.json"
MANIFEST_NAME = "manifest.json"
TOKENS_DIR_NAME = "tokens"


def http_dir(home: str | Path | None = None) -> Path:
    return data_dir(home) / HTTP_DIR_NAME


def config_path(home: str | Path | None = None) -> Path:
    return http_dir(home) / CONFIG_NAME


def manifest_path(home: str | Path | None = None) -> Path:
    return http_dir(home) / MANIFEST_NAME


def tokens_dir(home: str | Path | None = None) -> Path:
    return http_dir(home) / TOKENS_DIR_NAME


def participant_token_id(participant: str) -> str:
    """Stable file id for the exact participant name, including case and punctuation."""
    digest = hashlib.sha256(participant.encode("utf-8")).hexdigest()[:20]
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in participant)
    safe = safe.strip("-")[:32] or "participant"
    return f"{safe}-{digest}"


def token_path(participant: str, home: str | Path | None = None) -> Path:
    return tokens_dir(home) / f"{participant_token_id(participant)}.token"


def resolve_mailbox(home: str | Path | None = None, directory: str | Path | None = None) -> Path:
    if directory:
        return Path(directory).expanduser()
    env = os.environ.get("FIREFLY_NEXUS_LOCAL_DIR")
    if env:
        return Path(env).expanduser()
    return mailbox_dir(home, None)


__all__ = [
    "config_path",
    "http_dir",
    "manifest_path",
    "participant_token_id",
    "resolve_home",
    "resolve_mailbox",
    "token_path",
    "tokens_dir",
]
