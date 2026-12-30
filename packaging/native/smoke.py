"""Smoke-test a built Firefly Nexus binary. Stdlib only."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("usage: smoke.py BINARY", file=sys.stderr)
        return 2
    binary = Path(args[0])
    if not binary.exists():
        print(f"missing binary: {binary}", file=sys.stderr)
        return 1
    version = subprocess.run([str(binary), "--version"], capture_output=True, text=True, timeout=30, check=False)
    if version.returncode != 0 or "firefly-nexus" not in (version.stdout + version.stderr):
        print(version.stdout)
        print(version.stderr, file=sys.stderr)
        return 1
    detect = subprocess.run(
        [str(binary), "wake", "detect", "--json"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if detect.returncode != 0:
        print(detect.stderr, file=sys.stderr)
        return 1
    payload = json.loads(detect.stdout)
    if not payload.get("ok"):
        print(detect.stdout)
        return 1
    print(f"smoke ok: {binary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
