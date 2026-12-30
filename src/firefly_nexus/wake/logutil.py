"""Wake logs never include secrets, signatures, or message bodies.

The active log is capped and rotated so it cannot grow without bound.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from firefly_nexus.wake.paths import log_path

LOG_CAP_BYTES = 256 * 1024
LOG_BACKUP_SUFFIX = ".1"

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


def log_backup_path(home: str | Path | None = None) -> Path:
    path = log_path(home)
    return path.with_name(path.name + LOG_BACKUP_SUFFIX)


def log_paths(home: str | Path | None = None) -> list[Path]:
    return [log_path(home), log_backup_path(home)]


def _clean(value: Any) -> str:
    text = str(value).replace("\n", " ").replace("\r", " ")
    return text[:200]


def rotate_log(home: str | Path | None = None) -> None:
    path = log_path(home)
    if not path.is_file():
        return
    try:
        size = path.stat().st_size
    except OSError:
        return
    if size <= LOG_CAP_BYTES:
        return
    backup = log_backup_path(home)
    try:
        if backup.exists():
            backup.unlink()
        path.replace(backup)
    except OSError:
        return


def log_event(event: str, *, home: str | Path | None = None, **fields: Any) -> None:
    path = log_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    rotate_log(home)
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
    rotate_log(home)


def remove_logs(home: str | Path | None = None) -> list[str]:
    removed: list[str] = []
    for path in log_paths(home):
        if path.is_file() and not path.is_symlink():
            try:
                path.unlink()
                removed.append(str(path))
            except OSError:
                pass
    folder = log_path(home).parent
    if folder.is_dir() and not folder.is_symlink():
        try:
            next(folder.iterdir())
        except StopIteration:
            try:
                folder.rmdir()
            except OSError:
                pass
        except OSError:
            pass
    return removed
