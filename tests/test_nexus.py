from __future__ import annotations

import json
import os
import subprocess
import sys
import tomllib
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

import firefly_nexus
from firefly_nexus import cli, registry

ROOT = Path(__file__).resolve().parents[1]
CALLS: list[list[str] | None] = []


def fake_main(argv=None):
    CALLS.append(argv)
    return 7


def exits_main(argv=None):
    raise SystemExit(0)


def broken_main(argv=None):  # pragma: no cover - never reached
    return 0


class FakeDist:
    def __init__(self, name, version):
        self.name, self.version = name, version


def make_ep(name, value, dist=("pkg", "1.2.3")):
    ep = EntryPoint(name=name, value=value, group=registry.GROUP)
    try:
        return ep._for(FakeDist(*dist))  # type: ignore[attr-defined]
    except AttributeError:  # pragma: no cover
        return ep


@pytest.fixture
def fake_services(monkeypatch):
    CALLS.clear()
    eps = [
        make_ep("nexus", "tests.test_nexus:fake_main", ("firefly-nexus", "0.9.1")),
        make_ep("echo", "tests.test_nexus:exits_main", ("echo-svc", "0.0.1")),
        make_ep("broken", "tests.no_such_module:main", ("broken-svc", "0.1")),
        make_ep("Nexus", "tests.test_nexus:broken_main", ("dupe", "9")),
        make_ep("--bad", "tests.test_nexus:fake_main"),
    ]
    monkeypatch.setattr(registry, "entry_points", lambda group: [e for e in eps if group == registry.GROUP])
    return eps


def test_version_and_metadata():
    assert firefly_nexus.__version__ == "0.4.0"
    proj = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert proj["name"] == "firefly-nexus" and proj["version"] == "0.4.0"
    assert proj["dependencies"] == []  # 0.3.1 ships the engine itself
    assert proj["optional-dependencies"]["nexus"] == []
    assert proj["optional-dependencies"]["bridge"] == []  # deprecated alias
    assert proj["optional-dependencies"]["all"] == []
    assert proj["scripts"]["firefly-nexus"] == "firefly_nexus.cli:main"
    assert proj["scripts"]["nexus"] == "firefly_nexus.cli:main"  # optional shortcut
    assert proj["urls"]["Homepage"] == "https://firefly-nexus.limeprime.online"
    assert proj["requires-python"] == ">=3.11"


@pytest.mark.parametrize("flag", ["--version", "-V"])
def test_version_flag(flag, capsys):
    assert cli.main([flag]) == 0
    assert capsys.readouterr().out.strip() == "firefly-nexus 0.4.0"


def test_registry_discovers_dedupes_and_validates(fake_services):
    found = registry.discover()
    assert list(found) == ["broken", "echo", "nexus"]
    b = found["nexus"]
    assert (b.distribution, b.version, b.value) == ("firefly-nexus", "0.9.1", "tests.test_nexus:fake_main")
    assert b.load() is fake_main
    assert registry.get("NEXUS").name == "nexus" and registry.get("nope") is None


def test_services_text_and_json(fake_services, capsys):
    assert cli.main(["services"]) == 0
    out = capsys.readouterr().out
    assert "nexus -> firefly-nexus 0.9.1" in out and "echo -> echo-svc 0.0.1" in out
    assert cli.main(["services", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["nexus"] == "0.4.0" and data["group"] == "firefly_nexus.services"
    assert {"name": "nexus", "distribution": "firefly-nexus", "version": "0.9.1",
            "entry_point": "tests.test_nexus:fake_main"} in data["services"]
    assert cli.main(["services", "--bogus"]) == 2


def test_dispatch_to_service(fake_services):
    assert cli.main(["nexus", "discover", "--json"]) == 7
    assert CALLS[-1] == ["discover", "--json"]


@pytest.mark.parametrize("cmd", ["discover", "doctor", "mcp"])
def test_engine_shortcuts(fake_services, cmd):
    assert cli.main([cmd, "--x"]) == 7
    assert CALLS[-1] == [cmd, "--x"]


def test_system_exit_is_converted(fake_services):
    assert cli.main(["echo"]) == 0


def test_broken_plugin_reported(fake_services, capsys):
    assert cli.main(["broken"]) == 3
    assert "failed to load" in capsys.readouterr().err


def test_unknown_command(fake_services, capsys):
    assert cli.main(["nope"]) == 2
    assert "firefly-nexus services" in capsys.readouterr().err


def test_shortcut_without_engine(monkeypatch, capsys):
    monkeypatch.setattr(registry, "entry_points", lambda group: [])
    # 0.3.1: the engine is built in, so the shortcut works even with no plugin installed.
    assert cli.main(["doctor", "--local-mcp"]) in (0, 1)
    assert "needs the Nexus engine" not in capsys.readouterr().err
    assert cli.main(["services"]) == 0


def test_help_lists_services(fake_services, capsys):
    assert cli.main(["--help"]) == 0
    out = capsys.readouterr().out
    assert "usage: firefly-nexus" in out and "firefly-nexus 0.9.1" in out
    assert cli.main([]) == 2


def test_real_engine_if_installed():
    pytest.importorskip("firefly_nexus.engine")
    svc = registry.get("nexus")
    if svc is None:
        pytest.skip("firefly-nexus without the firefly_nexus.services entry point")
    assert svc.distribution == "firefly-nexus"
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src") + os.pathsep + os.environ.get("PYTHONPATH", "")}
    out = subprocess.run([sys.executable, "-m", "firefly_nexus", "nexus", "--version"], capture_output=True, text=True, env=env, check=False)
    assert out.returncode == 0 and out.stdout.startswith("firefly-nexus ")
