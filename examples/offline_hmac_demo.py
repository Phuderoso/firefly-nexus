#!/usr/bin/env python3
"""Offline demo: signed HMAC request/response through an in-process mock server.

Run it with one command, no network and no config:

    python examples/offline_hmac_demo.py

or, from any directory after ``pip install firefly-nexus``:

    python -m firefly_nexus.bridge.demo

The demo logic lives in ``firefly_nexus.bridge.demo`` so the wheel ships it too.
"""

from __future__ import annotations

import sys
from pathlib import Path

try:
    from firefly_nexus.bridge.demo import main
except ImportError:  # running from a checkout without installing
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
    from firefly_nexus.bridge.demo import main

if __name__ == "__main__":
    raise SystemExit(main())
