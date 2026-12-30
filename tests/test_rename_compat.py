"""Short-lived aliases so 0.4.0 installs and the published plugin keep working."""

from __future__ import annotations

import os
import subprocess
import sys
import warnings
from pathlib import Path

from firefly_nexus import autostart, cli, registry
from firefly_nexus.engine.config import load_config

ROOT = Path(__file__).resolve().parents[1]


def test_documented_service_and_module_names():
    found = registry.discover()
    assert "nexus" in found
    assert "bridge" not in found
    assert registry.get("nexus") is not None
    alias = registry.get("bridge")
    current = registry.get("nexus")
    assert alias is not None and current is not None
    assert alias.name == current.name == "nexus"
    assert alias.value == current.value
    assert autostart.DEFAULT_ARGS == ("nexus", "watch")


def test_deprecated_cli_alias_still_runs_engine(capsys):
    rc = cli.main(["bridge", "--version"])
    captured = capsys.readouterr()
    assert rc == 0
    assert captured.out.startswith("firefly-nexus ")
    assert "deprecated" in captured.err


def test_legacy_bridge_config_table_still_loads(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[bridge]\nsender = "agent-a"\n', encoding="utf-8")
    cfg = load_config(path, env={}, require_target=False)
    assert cfg.sender == "agent-a"


def test_nexus_config_table_overrides_legacy_bridge_table(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("[bridge]\nlive_send = false\n\n[nexus]\nlive_send = true\n", encoding="utf-8")
    cfg = load_config(path, env={}, require_target=False)
    assert cfg.live_send is True


def test_deprecated_import_alias_resolves_engine():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", DeprecationWarning)
        import firefly_nexus.bridge as legacy
        from firefly_nexus.bridge.local_mcp import LocalMCP

        from firefly_nexus.engine.local_mcp import LocalMCP as Current

    assert LocalMCP is Current
    assert legacy.__version__
    assert any(issubclass(item.category, DeprecationWarning) for item in caught)


def _alias_env() -> dict[str, str]:
    return {**os.environ, "PYTHONPATH": str(ROOT / "src")}


def test_deprecated_module_execution_alias_runs():
    """0.4.0 docs and scripts used python -m firefly_nexus.bridge[.<module>]."""
    env = _alias_env()
    package = subprocess.run(
        [sys.executable, "-m", "firefly_nexus.bridge", "--help"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert package.returncode == 0, package.stderr
    assert "usage:" in package.stdout.lower() or "usage:" in package.stderr.lower()

    demo = subprocess.run(
        [sys.executable, "-m", "firefly_nexus.bridge.demo"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert demo.returncode == 0, demo.stderr
    assert '"ok"' in demo.stdout or "ok" in demo.stdout.lower()

    heartbeat = subprocess.run(
        [sys.executable, "-m", "firefly_nexus.bridge.presence_heartbeat", "--help"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert heartbeat.returncode == 0, heartbeat.stderr


def test_plugin_style_cli_mcp_entry_still_works():
    """Published plugin v0.1.5 pins 0.4.0 and calls cli.main(["mcp", ...])."""
    proc = subprocess.run(
        [sys.executable, "-c", "from firefly_nexus.cli import main; raise SystemExit(main(['mcp', '--help']))"],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        check=False,
    )
    assert proc.returncode == 0
    text = (proc.stdout + proc.stderr).lower()
    assert "mcp" in text or "usage" in text
