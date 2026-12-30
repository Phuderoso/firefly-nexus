"""Stable executable path and wake-service command line."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from firefly_nexus.wake.paths import data_dir


def stable_executable(home: str | Path | None = None) -> Path:
    """Copy a frozen or temporary binary into the Nexus data directory."""
    source = Path(sys.executable or "python3")
    if not getattr(sys, "frozen", False):
        return source
    dest_dir = data_dir(home) / "bin"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / ("firefly-nexus.exe" if os.name == "nt" else "firefly-nexus")
    if source.resolve() != dest.resolve():
        shutil.copy2(source, dest)
        try:
            dest.chmod(0o755)
        except OSError:
            pass
    return dest


def wake_serve_argv(participant: str, home: str | Path) -> list[str]:
    """Return argv that starts one wake listener from a stable path."""
    exe = stable_executable(home)
    args = ["wake", "serve", "--participant", participant, "--home", str(home)]
    if getattr(sys, "frozen", False):
        return [str(exe), *args]
    return [str(exe), "-m", "firefly_nexus", *args]


def mcp_command(home: str | Path | None = None) -> list[str]:
    exe = stable_executable(home)
    if getattr(sys, "frozen", False):
        return [str(exe), "mcp"]
    return [str(exe), "-m", "firefly_nexus", "mcp"]


def service_path(home: str | Path | None = None) -> str:
    parts = [
        str(Path.home() / ".local" / "bin"),
        "/opt/homebrew/bin",
        "/opt/homebrew/sbin",
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
        "/usr/sbin",
        "/sbin",
    ]
    if os.name == "nt":
        parts = [
            str(Path.home() / ".local" / "bin"),
            str(Path.home() / "AppData" / "Roaming" / "npm"),
            os.environ.get("SystemRoot", r"C:\Windows") + r"\System32",
        ]
    if home:
        parts.insert(0, str(Path(home) / ".local" / "bin"))
    current = os.environ.get("PATH") or ""
    for item in current.split(os.pathsep):
        if item and item not in parts:
            parts.append(item)
    return os.pathsep.join(parts)
