"""Frozen entry point for native Firefly Nexus installers."""

from __future__ import annotations

import sys

from firefly_nexus.cli import main


def run() -> int:
    argv = sys.argv[1:]
    if getattr(sys, "frozen", False) and not argv:
        from firefly_nexus.wake.gui import run_guided_setup

        return run_guided_setup()
    return main(argv)


if __name__ == "__main__":
    raise SystemExit(run())
