"""Command line used by wake services, including frozen native binaries."""

from __future__ import annotations

import sys
from pathlib import Path


def wake_serve_argv(participant: str, home: str | Path) -> list[str]:
    """Return argv that starts one wake listener.

    A frozen installer is the interpreter itself, so ``-m firefly_nexus`` is
    not available. The service must call the same binary with ``wake serve``.
    """
    exe = sys.executable or "python3"
    args = ["wake", "serve", "--participant", participant, "--home", str(home)]
    if getattr(sys, "frozen", False):
        return [exe, *args]
    return [exe, "-m", "firefly_nexus", *args]
