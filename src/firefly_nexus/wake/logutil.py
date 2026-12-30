"""Wake logs never include secrets, signatures, or message bodies."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from firefly_nexus.wake.paths import log_path

_REDACT_KEYS = frozenset(
    {
        "secret",
        "signature",
        "sig",
        "authorization",
        "body",
        "corpo",
        "text",
        "message",
        "prompt",
        "nudge",
        "token",
    }
)


def _clean(value: Any) -> str:
    text = str(value).replace("\n", " ").replace("\r", " ")
    return text[:200]


def log_event(event: str, *, home: str | Path | None = None, **fields: Any) -> None:
    path = log_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).isoformat(timespec="seconds")
    parts = [stamp, event]
    for key, value in fields.items():
        if value is None:
            continue
        if key.lower() in _REDACT_KEYS:
            continue
        parts.append(f"{key}={_clean(value)}")
    line = " ".join(parts) + "\n"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line)
    try:
        path.chmod(0o600)
    except OSError:
        pass
