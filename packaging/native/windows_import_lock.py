"""Import Firefly Nexus and take the mailbox lock. Used by the Windows installer job."""

from __future__ import annotations

import tempfile
from pathlib import Path

import firefly_nexus
import firefly_nexus.bridge.cli
import firefly_nexus.bridge.filelock
import firefly_nexus.bridge.ledger
import firefly_nexus.bridge.local_mcp
import firefly_nexus.cli
from firefly_nexus.bridge.filelock import LOCK_EX, LOCK_UN, flock
from firefly_nexus.bridge.local_mcp import LocalMCP


def main() -> int:
    if firefly_nexus.__version__ != "0.4.0":
        raise SystemExit("unexpected version")
    with tempfile.TemporaryDirectory() as folder:
        lock = Path(folder) / "mailbox.lock"
        fd = lock.open("a+")
        try:
            flock(fd.fileno(), LOCK_EX)
            flock(fd.fileno(), LOCK_UN)
        finally:
            fd.close()
        mcp = LocalMCP(folder, "agent-a")
        mcp.list_participants({})
    print("windows import and lock ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
