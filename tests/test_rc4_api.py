"""Backward-compatible exports and RC4 version in fresh import orders."""

import subprocess
import sys
import tomllib
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "prefix",
    [
        "",
        "import firefly_nexus.engine.daemon\n",
        "import firefly_nexus.engine.session\n",
        "import firefly_nexus.engine.config\n",
    ],
)
def test_public_exports_in_fresh_process_have_no_import_cycle(prefix):
    script = (
        prefix
        + """
import firefly_nexus.engine as nexus_engine
from firefly_nexus.engine import Nexus, Receipt
from firefly_nexus.engine.session import Nexus as InternalNexus
from firefly_nexus.engine.messages import Receipt as InternalReceipt
assert Nexus is InternalNexus and Receipt is InternalReceipt
assert {"Nexus", "Receipt", "__version__"} <= set(nexus_engine.__all__)
assert {"Nexus", "Receipt"} <= set(dir(nexus_engine))
assert nexus_engine.__version__ == "0.4.0"
try:
    nexus_engine.nonexistent_export
except AttributeError:
    pass
else:
    raise AssertionError("unknown export unexpectedly resolved")
"""
    )
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr.decode()


def test_rc4_runtime_and_project_version():
    from firefly_nexus.engine import __version__

    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())
    assert __version__ == project["project"]["version"] == "0.4.0"
