"""HMAC signatures and per-participant wake secrets. Secrets are never printed."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import stat
import subprocess
import time
from pathlib import Path

from firefly_nexus.wake.constants import TOLERANCE_SEC


def generate_secret() -> str:
    return secrets.token_hex(32)


def sign(secret: bytes, body: bytes, timestamp: int | None = None) -> str:
    ts = int(time.time() if timestamp is None else timestamp)
    mac = hmac.new(secret, f"{ts}.".encode("ascii") + body, hashlib.sha256).hexdigest()
    return f"t={ts},v1={mac}"


def verify(secret: bytes, header: str, body: bytes, *, now: float | None = None) -> bool:
    if not secret or not header:
        return False
    parts: dict[str, str] = {}
    for item in header.split(","):
        if "=" not in item:
            continue
        key, value = item.split("=", 1)
        parts[key.strip()] = value.strip()
    ts_text, mac = parts.get("t", ""), parts.get("v1", "")
    if not ts_text.isdigit() or not mac:
        return False
    ts = int(ts_text)
    clock = time.time() if now is None else now
    if abs(clock - ts) > TOLERANCE_SEC:
        return False
    expected = hmac.new(secret, f"{ts}.".encode("ascii") + body, hashlib.sha256).hexdigest()
    try:
        return hmac.compare_digest(expected, mac)
    except (TypeError, ValueError):
        return False


def _restrict_windows(path: Path) -> bool:
    user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    if not user:
        return False
    proc = subprocess.run(
        ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:(R,W)"],
        check=False,
        capture_output=True,
        text=True,
    )
    return proc.returncode == 0


def write_secret(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(value.strip() + "\n")
        os.replace(str(tmp), str(path))
    except Exception:
        try:
            os.unlink(str(tmp))
        except OSError:
            pass
        raise
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    if os.name == "nt" and not _restrict_windows(path):
        raise OSError("could not restrict the wake secret to the current Windows user")


def load_secret(path: Path) -> bytes | None:
    try:
        data = path.read_bytes().strip()
    except OSError:
        return None
    return data or None


def secret_mode_ok(path: Path) -> bool:
    if os.name == "nt":
        if not path.is_file():
            return False
        proc = subprocess.run(["icacls", str(path)], check=False, capture_output=True, text=True)
        text = (proc.stdout or "") + (proc.stderr or "")
        user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
        if proc.returncode != 0 or not user:
            return False
        lowered = text.lower()
        if "everyone" in lowered or "builtin\\users" in lowered:
            return False
        return user.lower() in lowered
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return False
    return mode == 0o600
