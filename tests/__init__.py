"""Marks tests/ as a package so the fake plugin entry points (tests.test_nexus:...) used by the
hub tests resolve to the same module objects pytest imports (tests.<module>).
"""

import sys
from pathlib import Path

# The engine tests import sibling test modules by bare name (e.g. ``from test_rc2 import ...``).
_here = str(Path(__file__).resolve().parent)
if _here not in sys.path:
    sys.path.insert(0, _here)
