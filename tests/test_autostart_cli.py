
"""Tests for the Firefly 0.2.0 half: registry isolation, doctor, recover, autostart, CLI.

Every test runs against tmp_path with HOME / FIREFLY_NEXUS_HOME pointed into tmp_path,
never the real home directory, and never the external network.
"""

from __future__ import annotations

import ast
import errno
import itertools
import json
import os
import plistlib
import re
import socket
import subprocess
import sys
import tarfile
import threading
import tomllib
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, HTTPServer
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

import firefly_nexus
from firefly_nexus import autostart, cli, registry, resilience

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "firefly_nexus"
LUME_FILES = ("resilience.py",)
CALLS: list = []


# --------------------------------------------------------------------------- helpers


def fake_main(argv=None):
    CALLS.append(argv)
    return 7


def crash_main(argv=None):
    raise RuntimeError("boom in plugin")


def systemexit_main(argv=None):
    raise SystemExit(3)


class FakeDist:
    def __init__(self, name, version):
        self.name, self.version = name, version


def make_ep(name, value, dist=("pkg", "1.2.3")):
    ep = EntryPoint(name=name, value=value, group=registry.GROUP)
    try:
        return ep._for(FakeDist(*dist))  # type: ignore[attr-defined]
    except AttributeError:  # pragma: no cover
        return ep


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    home = tmp_path / "home dir ação"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(tmp_path / "nexus-state"))
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    CALLS.clear()
    return home


@pytest.fixture
def plugins(monkeypatch):
    eps = [
        make_ep("nexus", "tests.test_autostart_cli:fake_main", ("firefly-nexus", "0.10.0")),
        make_ep("broken", "tests.no_such_module_xyz:main", ("broken-svc", "0.1")),
        make_ep("crash", "tests.test_autostart_cli:crash_main", ("crash-svc", "0.1")),
    ]
    monkeypatch.setattr(registry, "entry_points", lambda group: [e for e in eps if group == registry.GROUP])
    return eps


def snapshot(root: Path) -> dict:
    out = {}
    for p in sorted(root.rglob("*")):
        try:
            st = p.lstat()
            out[str(p)] = (st.st_mode, st.st_size, st.st_mtime_ns, p.read_bytes() if p.is_file() and not p.is_symlink() else None)
        except OSError:
            pass
    return out


def dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


# --------------------------------------------------------------------------- version parity


def test_version_parity_020():
    assert firefly_nexus.__version__ == "0.4.0"
    proj = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert proj["version"] == "0.4.0"
    assert proj["dependencies"] == []  # 0.3.1 ships the engine itself
    assert proj["optional-dependencies"]["nexus"] == []
    assert proj["optional-dependencies"]["bridge"] == []  # deprecated alias
    assert proj["optional-dependencies"]["all"] == []
    assert cli.main(["--version"]) == 0


# --------------------------------------------------------------------------- registry / plugins (R5)


def test_broken_entry_point_exit_3_clean(plugins, capsys):
    assert cli.main(["broken"]) == 3
    err = capsys.readouterr().err
    assert "failed to load" in err and "Traceback" not in err


def test_runtime_crash_exit_3_clean_and_others_survive(plugins, capsys):
    assert cli.main(["crash"]) == 3
    err = capsys.readouterr().err
    assert "crashed" in err and "RuntimeError: boom in plugin" in err and "Traceback" not in err
    assert cli.main(["nexus", "x"]) == 7
    assert cli.main(["services"]) == 0
    out = capsys.readouterr().out
    assert "nexus -> firefly-nexus 0.10.0" in out and "crash -> crash-svc" in out


def test_plugin_systemexit_code_passthrough(monkeypatch):
    monkeypatch.setattr(registry, "entry_points",
                        lambda group: [make_ep("sx", "tests.test_autostart_cli:systemexit_main")])
    assert cli.main(["sx"]) == 3


def test_discovery_enumeration_failure_isolated(monkeypatch, capsys):
    def boom(group):
        raise RuntimeError("metadata exploded")

    monkeypatch.setattr(registry, "entry_points", boom)
    assert list(registry.discover()) == ["nexus"]  # 0.3.1: the built-in engine survives enumeration failures
    assert cli.main(["services"]) == 3
    assert "metadata exploded" in capsys.readouterr().err
    assert cli.main(["--help"]) == 0


class BadEp:
    name = "bad"

    @property
    def value(self):
        raise ValueError("bad metadata")


def test_one_bad_entry_point_does_not_hide_others(monkeypatch):
    good = make_ep("nexus", "tests.test_autostart_cli:fake_main", ("firefly-nexus", "0.10.0"))
    monkeypatch.setattr(registry, "entry_points", lambda group: [BadEp(), good])
    disc = registry.discover_safe()
    assert list(disc.services) == ["nexus"] and disc.errors


def test_engine_version_drift_warning(monkeypatch, capsys):
    monkeypatch.setattr(registry, "entry_points",
                        lambda group: [make_ep("nexus", "tests.test_autostart_cli:fake_main", ("firefly-nexus", "0.9.3"))])
    assert cli.main(["services"]) == 0
    out = capsys.readouterr()
    # 0.3.1: the engine is built in; an entry point from this distribution is not a separate old engine.
    assert "nexus -> firefly-nexus" in out.out
    assert registry.version_at_least("0.10.0", "0.10.0")
    assert registry.version_at_least("0.10.1", "0.10.0")
    assert not registry.version_at_least("0.9.9", "0.10.0")
    assert not registry.version_at_least(None, "0.10.0")


# --------------------------------------------------------------------------- doctor


def _doctor_json(capsys, *args):
    rc = cli.main(["doctor", "--json", *args])
    return rc, json.loads(capsys.readouterr().out)


def test_doctor_is_read_only_and_offline(plugins, tmp_path, capsys, monkeypatch):
    state = tmp_path / "nexus-state"
    state.mkdir()
    (state / "state.json").write_text('{"ok": true}', encoding="utf-8")
    (state / "broken.json").write_text('{"trunc": ', encoding="utf-8")
    (state / "old.pid").write_text(json.dumps({"pid": dead_pid(), "cmd": "firefly-nexus"}), encoding="utf-8")
    before = snapshot(tmp_path)

    def no_network(*a, **k):
        raise AssertionError("doctor without --check-url must not touch the network")

    monkeypatch.setattr(cli.urlrequest, "urlopen", no_network)
    rc, rep = _doctor_json(capsys)
    assert snapshot(tmp_path) == before
    assert rep["read_only"] is True
    assert rep["checks"]["network"]["status"] == "skipped"
    st = rep["checks"]["state"][0]
    assert any(j["status"] == "corrupt" for j in st["json"])
    assert any(lk["status"] == "dead" for lk in st["locks"])
    names = {s["name"]: s for s in rep["checks"]["plugins"]["services"]}
    assert names["broken"]["load"] == "error" and names["nexus"]["load"] == "ok"
    assert rep["exit_code"] == 3 and rc == 3
    rc2 = cli.main(["doctor"])
    text = capsys.readouterr().out
    assert "doctor (read-only)" in text and "Traceback" not in text and rc2 == 3
    assert snapshot(tmp_path) == before


def test_doctor_healthy_when_plugins_ok(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(registry, "entry_points", lambda group: [])
    monkeypatch.setattr(cli, "_engine_check", lambda services: {"status": "ok", "detail": "x", "path_a_stdio": "ok"})
    monkeypatch.setattr(cli, "_environment_check", lambda: {"status": "ok", "notes": [], "python": "3", "platform": "x"})
    rc, rep = _doctor_json(capsys)
    assert rc == 0 and rep["ok"] is True


def test_doctor_engine_flags_still_go_to_engine(plugins):
    assert cli.main(["doctor", "--local-mcp"]) == 7
    assert CALLS[-1] == ["doctor", "--local-mcp"]
    assert cli.main(["doctor", "--config", "x.toml"]) == 7
    assert CALLS[-1] == ["doctor", "--config", "x.toml"]


def test_doctor_usage_errors(capsys):
    assert cli.main(["doctor", "--timeout", "abc"]) == 2
    assert cli.main(["doctor", "--check-url"]) == 2
    assert cli.main(["doctor", "--help"]) == 0


def test_doctor_pep668_detection(monkeypatch, tmp_path, capsys):
    stdlib = tmp_path / "stdlib"
    stdlib.mkdir()
    (stdlib / "EXTERNALLY-MANAGED").write_text("[externally-managed]\n", encoding="utf-8")
    monkeypatch.setattr(resilience.sysconfig, "get_path", lambda name: str(stdlib))
    monkeypatch.setattr(resilience.sys, "prefix", "/same")
    monkeypatch.setattr(resilience.sys, "base_prefix", "/same")
    _, rep = _doctor_json(capsys)
    env = rep["checks"]["environment"]
    assert env["externally_managed"] is True
    assert "pipx install" in env["recommended_install"] and "uv tool install" in env["recommended_install"]
    assert any("PEP 668" in n for n in env["notes"])


def test_doctor_lock_alive_vs_orphan_and_recycled(tmp_path, capsys, monkeypatch):
    state = tmp_path / "s"
    state.mkdir()
    (state / "live.pid").write_text(json.dumps({"pid": os.getpid(), "cmd": "firefly-nexus"}), encoding="utf-8")
    (state / "dead.pid").write_text(json.dumps({"pid": dead_pid(), "cmd": "firefly-nexus"}), encoding="utf-8")
    (state / "recycled.pid").write_text(json.dumps({"pid": os.getpid(), "cmd": "firefly-nexus"}), encoding="utf-8")
    (state / ".lock").write_text("", encoding="utf-8")
    real = resilience.get_process_cmdline

    def fake_cmd(pid):
        return real(pid)

    monkeypatch.setattr(resilience, "get_process_cmdline", fake_cmd)
    _, rep = _doctor_json(capsys, "--state-dir", str(state))
    locks = {Path(lk["path"]).name: lk["status"] for lk in rep["checks"]["state"][0]["locks"]}
    assert locks["dead.pid"] == "dead"
    assert locks["live.pid"] in ("alive", "recycled")
    assert locks[".lock"] == "no_pid"
    assert (state / "dead.pid").exists() and (state / "live.pid").exists()


def test_doctor_recycled_pid_detected(tmp_path, capsys, monkeypatch):
    state = tmp_path / "s"
    state.mkdir()
    (state / "recycled.pid").write_text(json.dumps({"pid": os.getpid(), "cmd": "firefly-nexus-unique-label"}), encoding="utf-8")
    monkeypatch.setattr(resilience, "get_process_cmdline", lambda pid: "/usr/bin/some-other-program")
    _, rep = _doctor_json(capsys, "--state-dir", str(state))
    assert rep["checks"]["state"][0]["locks"][0]["status"] == "recycled"


def test_doctor_symlink_and_sqlite(tmp_path, capsys):
    state = tmp_path / "s"
    state.mkdir()
    target = tmp_path / "target.json"
    target.write_text("{}", encoding="utf-8")
    try:
        (state / "link.json").symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    (state / "mailbox.sqlite3").write_bytes(b"SQLite format 3\x00")
    (state / "mailbox.sqlite3-wal").write_bytes(b"wal")
    _, rep = _doctor_json(capsys, "--state-dir", str(state))
    st = rep["checks"]["state"][0]
    assert st["symlinks"] and st["status"] == "warn"
    assert sorted(st["sqlite_skipped"]) == ["mailbox.sqlite3", "mailbox.sqlite3-wal"]
    linkdir = tmp_path / "linkdir"
    linkdir.symlink_to(state, target_is_directory=True)
    _, rep = _doctor_json(capsys, "--state-dir", str(linkdir))
    assert rep["checks"]["state"][0]["symlinks"]


def test_doctor_invalid_config_state_is_file(tmp_path, capsys):
    f = tmp_path / "not-a-dir"
    f.write_text("x", encoding="utf-8")
    _, rep = _doctor_json(capsys, "--state-dir", str(f))
    assert rep["checks"]["state"][0]["status"] == "error"


def test_doctor_port_occupied(capsys):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    try:
        _, rep = _doctor_json(capsys, "--port", str(port))
    finally:
        srv.close()
    p = rep["checks"]["ports"][0]
    assert p["available"] is False and p["status"] == "warn"
    assert "different port" in p["detail"] or "in use" in p["detail"]
    assert cli.main(["doctor", "--port", "abc"]) == 2
    capsys.readouterr()


class _Handler(BaseHTTPRequestHandler):
    code = 200
    hits = 0

    def do_GET(self):
        type(self).hits += 1
        self.send_response(type(self).code)
        self.end_headers()

    def log_message(self, *a):
        pass


@pytest.fixture
def http_server():
    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def test_doctor_check_url_ok(http_server, capsys, monkeypatch):
    monkeypatch.setattr(registry, "entry_points", lambda group: [])
    _Handler.code, _Handler.hits = 200, 0
    url = f"http://127.0.0.1:{http_server.server_port}/"
    _, rep = _doctor_json(capsys, "--check-url", url, "--timeout", "2")
    assert rep["checks"]["network"]["status"] == "ok" and _Handler.hits == 1


def test_doctor_check_url_transient_5xx_bounded(http_server, capsys, monkeypatch):
    _Handler.code, _Handler.hits = 503, 0
    monkeypatch.setattr(resilience.time, "sleep", lambda s: None)
    url = f"http://127.0.0.1:{http_server.server_port}/"
    _, rep = _doctor_json(capsys, "--check-url", url, "--timeout", "2")
    net = rep["checks"]["network"]
    assert net["reachable"] is False and net["failure"] == "transient"
    assert 1 < _Handler.hits <= 3


def test_doctor_check_url_permanent_404(http_server, capsys):
    _Handler.code, _Handler.hits = 404, 0
    url = f"http://127.0.0.1:{http_server.server_port}/missing"
    _, rep = _doctor_json(capsys, "--check-url", url)
    assert rep["checks"]["network"]["reachable"] is True and _Handler.hits == 1


def test_doctor_network_down_connection_refused(capsys, monkeypatch):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    monkeypatch.setattr(resilience.time, "sleep", lambda x: None)
    _, rep = _doctor_json(capsys, "--check-url", f"http://127.0.0.1:{port}/", "--timeout", "1")
    net = rep["checks"]["network"]
    assert net["reachable"] is False and net["failure"] in ("transient", "permanent")
    assert "offline" in net["detail"]


def test_doctor_network_timeout_is_transient(capsys, monkeypatch):
    def slow(*a, **k):
        raise TimeoutError("timed out")

    monkeypatch.setattr(cli.urlrequest, "urlopen", slow)
    monkeypatch.setattr(resilience.time, "sleep", lambda x: None)
    _, rep = _doctor_json(capsys, "--check-url", "https://example.invalid/", "--timeout", "0.5")
    assert rep["checks"]["network"]["failure"] == "transient"
    assert rep["checks"]["network"]["attempts"] == 3


def test_doctor_bad_url_permanent(capsys):
    _, rep = _doctor_json(capsys, "--check-url", "ftp://example.invalid/")
    assert rep["checks"]["network"]["failure"] == "permanent"


# --------------------------------------------------------------------------- recover


def _recover_fixture(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "broken.json").write_text('{"incomplete": ', encoding="utf-8")
    (state / "empty.json").write_text("", encoding="utf-8")
    (state / "old.pid").write_text(json.dumps({"pid": dead_pid(), "cmd": "firefly-nexus"}), encoding="utf-8")
    (state / "live.pid").write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
    (state / "openbot.db").write_bytes(b"SQLite format 3\x00dummy")
    (state / "broker.sqlite3").write_bytes(b"SQLite format 3\x00dummy2")
    return state


def test_recover_dry_run_changes_nothing(tmp_path, capsys):
    state = _recover_fixture(tmp_path)
    before = snapshot(state)
    assert cli.main(["recover", "--state-dir", str(state), "--json"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["dry_run"] is True
    kinds = {a["kind"] for a in rep["actions"]}
    assert {"quarantine_corrupt_json", "remove_stale_pid", "skip_sqlite"} <= kinds
    assert snapshot(state) == before


def test_recover_apply_quarantines_and_removes_dead_only(tmp_path, capsys):
    state = _recover_fixture(tmp_path)
    rc = cli.main(["recover", "--state-dir", str(state), "--apply"])
    out = capsys.readouterr().out
    assert rc == 0 and "apply" in out
    assert not (state / "broken.json").exists() and list(state.glob("broken.json.corrupt.*"))
    assert not (state / "old.pid").exists()
    assert (state / "live.pid").exists()
    assert (state / "openbot.db").read_bytes() == b"SQLite format 3\x00dummy"
    assert (state / "broker.sqlite3").read_bytes() == b"SQLite format 3\x00dummy2"


def test_recover_never_removes_recycled_pid(tmp_path, monkeypatch, capsys):
    state = tmp_path / "state"
    state.mkdir()
    (state / "recycled.pid").write_text(json.dumps({"pid": os.getpid(), "cmd": "firefly-nexus-unique-label"}), encoding="utf-8")
    monkeypatch.setattr(resilience, "get_process_cmdline", lambda pid: "/usr/bin/other-app")
    assert cli.main(["recover", "--state-dir", str(state), "--apply", "--json"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert (state / "recycled.pid").exists()
    assert any(a["kind"] == "warn_recycled_pid" for a in rep["actions"])


def test_recover_refuses_sqlite_path_and_symlink_dir(tmp_path, capsys):
    db = tmp_path / "x.sqlite"
    db.write_bytes(b"SQLite format 3\x00")
    assert cli.main(["recover", "--state-dir", str(db), "--apply"]) == 2
    assert db.read_bytes() == b"SQLite format 3\x00"
    state = tmp_path / "state"
    state.mkdir()
    (state / "a.json").write_text("{bad", encoding="utf-8")
    link = tmp_path / "lnk"
    try:
        link.symlink_to(state, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    assert cli.main(["recover", "--state-dir", str(link), "--apply", "--json"]) == 1
    rep = json.loads(capsys.readouterr().out)
    assert rep["ok"] is False and (state / "a.json").exists()


def test_recover_default_state_dir_and_usage(tmp_path, capsys):
    assert cli.main(["recover"]) == 0
    assert str(tmp_path / "nexus-state") in capsys.readouterr().out
    assert not (tmp_path / "nexus-state").exists()  # dry-run creates nothing
    assert cli.main(["recover", "--bogus"]) == 2
    assert cli.main(["recover", "--help"]) == 0


def test_atomic_write_failure_preserves_previous_file(tmp_path, monkeypatch):
    target = tmp_path / "unit.service"
    autostart.write_rendered(target, "old\n")

    def enospc(*a, **k):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(resilience.os, "replace", enospc)
    with pytest.raises(OSError):
        autostart.write_rendered(target, "new\n")
    assert target.read_text(encoding="utf-8") == "old\n"
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]


# --------------------------------------------------------------------------- autostart


ACCENT_PROG = "/Users/josé/My Apps/Ação/bin/python3"
WIN_PROG = "C:\\Users\\josé silva\\Meus Aplicativos\\python.exe"


def test_autostart_render_preview_writes_nothing(tmp_path, capsys):
    before = snapshot(tmp_path)
    for plat in ("macos", "linux", "windows"):
        assert cli.main(["autostart", "render", "--platform", plat]) == 0
        assert capsys.readouterr().out.strip()
    assert snapshot(tmp_path) == before


def test_autostart_macos_plist_spaces_and_accents(capsys):
    assert cli.main(["autostart", "render", "--platform", "macos", "--program", ACCENT_PROG,
                     "--workdir", "/Users/josé/Meus dados"]) == 0
    text = capsys.readouterr().out
    data = plistlib.loads(text.encode("utf-8"))
    assert data["ProgramArguments"][0] == ACCENT_PROG
    assert data["ProgramArguments"][1:] == ["-m", "firefly_nexus", "nexus", "watch"]
    assert data["RunAtLoad"] is True and data["WorkingDirectory"] == "/Users/josé/Meus dados"


def test_autostart_linux_unit_quoting(capsys):
    assert cli.main(["autostart", "render", "--platform", "linux", "--program", ACCENT_PROG]) == 0
    text = capsys.readouterr().out
    assert f'ExecStart="{ACCENT_PROG}" "-m" "firefly_nexus" "nexus" "watch"' in text
    assert "Restart=on-failure" in text and "WantedBy=default.target" in text
    assert autostart.systemd_quote("100%") == '"100%%"'
    assert autostart.systemd_quote('a"b') == '"a\\"b"'


def test_autostart_windows_task_xml(capsys):
    assert cli.main(["autostart", "render", "--platform", "win32", "--program", WIN_PROG,
                     "--", "nexus", "watch", "--name", "olá mundo"]) == 0
    text = capsys.readouterr().out
    root = ET.fromstring(text.encode("utf-8"))
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    assert root.find(".//t:Command", ns).text == WIN_PROG
    args = root.find(".//t:Arguments", ns).text
    assert args == '-m firefly_nexus nexus watch --name "olá mundo"'
    assert root.find(".//t:LogonTrigger", ns) is not None
    assert root.find(".//t:RestartOnFailure", ns) is not None


def test_autostart_custom_service_args_and_xml_escape(capsys):
    assert cli.main(["autostart", "render", "--platform", "macos", "--", "nexus", "serve", "--x", "a&b<c"]) == 0
    data = plistlib.loads(capsys.readouterr().out.encode("utf-8"))
    assert data["ProgramArguments"][-1] == "a&b<c"


def test_autostart_apply_requires_output_and_writes_atomically(tmp_path, capsys):
    assert cli.main(["autostart", "render", "--platform", "linux", "--apply"]) == 2
    out = tmp_path / "saída dir" / "firefly-nexus.service"
    out.parent.mkdir()
    assert cli.main(["autostart", "render", "--platform", "linux", "--output", str(out), "--apply", "--json"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["written"] == str(out) and rep["preview"] is False
    assert "ExecStart=" in out.read_text(encoding="utf-8")
    # --output without --apply is still a preview
    other = tmp_path / "preview.service"
    assert cli.main(["autostart", "render", "--platform", "linux", "--output", str(other)]) == 0
    assert not other.exists()


def test_autostart_apply_refuses_symlink_and_reports_permission_error(tmp_path, capsys):
    real = tmp_path / "real.service"
    real.write_text("keep", encoding="utf-8")
    link = tmp_path / "link.service"
    try:
        link.symlink_to(real)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    assert cli.main(["autostart", "render", "--platform", "linux", "--output", str(link), "--apply"]) == 1
    assert real.read_text(encoding="utf-8") == "keep"
    assert "previous file was left unchanged" in capsys.readouterr().err


def test_autostart_status_read_only_and_win32_sim(tmp_path, capsys, monkeypatch):
    before = snapshot(tmp_path)
    assert cli.main(["autostart", "status", "--json"]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["read_only"] is True
    monkeypatch.setattr(autostart.sys, "platform", "win32")
    assert cli.main(["autostart", "status", "--json"]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["platform"] == "windows" and "schtasks" in info["note"]
    assert cli.main(["autostart", "render", "--json"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["platform"] == "windows" and "<Task" in rep["content"]
    monkeypatch.setattr(autostart.sys, "platform", "darwin")
    assert autostart.detect_platform() == "macos"
    assert snapshot(tmp_path) == before


def test_autostart_usage_errors(capsys):
    assert cli.main(["autostart", "render", "--platform", "amiga"]) == 2
    assert cli.main(["autostart", "bogus"]) == 2
    assert cli.main(["autostart", "status", "--apply"]) == 2
    assert cli.main(["autostart", "--help"]) == 0
    with pytest.raises(autostart.AutostartError):
        autostart.render("linux", ["/bin/py"], ["a\nb"])


# --------------------------------------------------------------------------- static guards (R8/R10)


FIREFLY_MODULES = ("cli.py", "registry.py", "autostart.py", "__init__.py")


def test_static_portability_of_firefly_modules():
    for name in FIREFLY_MODULES:
        source = (SRC / name).read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in tree.body:
            if isinstance(node, ast.Import):
                assert not ({a.name for a in node.names} & {"fcntl", "msvcrt", "pwd", "grp"}), name
            if isinstance(node, ast.ImportFrom):
                assert node.module not in {"fcntl", "msvcrt", "pwd", "grp"}, name
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "os":
                assert node.attr not in {"getuid", "geteuid", "kill", "fchmod", "chown", "chmod", "fork"}, (name, node.attr)
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert not node.value.startswith(("/tmp", "/home/", "~")), (name, node.value)
        for m in re.finditer(r"\.(read_text|write_text)\(([^)]*)\)", source):
            assert "encoding=" in m.group(2), (name, m.group(0))
        for m in re.finditer(r"(?<!os)\bopen\(([^)]*)\)", source):
            if '"rb"' not in m.group(1) and "'rb'" not in m.group(1):
                assert "encoding=" in m.group(1), (name, m.group(0))


def test_public_boundary_no_house_identifiers():
    forbidden = ["host" + "inger", "singularity" + "piratebay", "singularity" + "bay", "casa" + "-ponte", "correio" + "-aura",
                 "/ho" + "me/box", "/work" + "space/", "tab" + "erna", "firefly-nexus" + "-fase2"]
    skip = {"__pycache__", ".ruff_cache", "dist", "build", ".venv", ".git", ".pytest_cache", "node_modules"}
    files = [p for p in ROOT.rglob("*") if p.is_file() and not (set(p.parts) & skip)
             and not any(x.endswith(".egg-info") for x in p.parts)]
    for p in files:
        if p.suffix == ".mjs" and "test" in p.parts:
            continue  # Worker test fixtures contain example local paths that must be rejected
        try:
            text = p.read_text(encoding="utf-8").lower()
        except (UnicodeDecodeError, OSError):
            continue
        for term in forbidden:
            assert term not in text, (p, term)
        for host in re.findall(r"[a-z0-9.-]*lime" + r"prime\.online", text):
            assert host in ("firefly-nexus.lime" + "prime.online", "fireflynexus.lime" + "prime.online", "remote.firefly-nexus.lime" + "prime.online", "lime" + "prime.online"), (p, host)


def test_docs_lead_with_pipx_and_uv():
    bare = re.compile(r"(?<![\w-])(?:pip3?|python3? -m pip|py -m pip)\s+install\b")
    for name in ("README.md", "CHANGELOG.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "pipx install" in text or name == "CHANGELOG.md"
        assert "uv tool install" in text or name == "CHANGELOG.md"
        assert not bare.search(text), name
    assert "0.2.0" in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")


def test_manifest_excludes_bytecode():
    text = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
    assert "global-exclude *.py[cod]" in text and "__pycache__" in text


def test_sdist_has_no_bytecode(tmp_path):
    pytest.importorskip("build")
    out = tmp_path / "dist"
    proc = subprocess.run([sys.executable, "-m", "build", "--sdist", "--outdir", str(out), str(ROOT)],
                          check=False, capture_output=True, text=True, encoding="utf-8", timeout=180)
    if proc.returncode != 0 and "No module named build" in proc.stderr:
        pytest.skip("python -m build not installed")
    assert proc.returncode == 0, proc.stderr
    sdists = list(out.glob("*.tar.gz"))
    assert sdists
    with tarfile.open(sdists[0]) as tf:
        names = tf.getnames()
    assert not [n for n in names if n.endswith((".pyc", ".pyo")) or "__pycache__" in n]
    assert any(n.endswith("firefly_nexus/autostart.py") for n in names)
    assert any(n.endswith("firefly_nexus/resilience.py") for n in names)



# --------------------------------------------------------------------------- Round 2 regressions (audit findings)


def _run_cli(args, capsys):
    rc = cli.main(args)
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


def _binary_state(tmp_path):
    state = tmp_path / "binary-state"
    state.mkdir()
    (state / "binary.json").write_bytes(b"\xff\xfe\x00\x81")
    (state / "bin.pid").write_bytes(b"\xff\xfe")
    return state


@pytest.mark.parametrize("as_json", [False, True])
def test_round2_doctor_binary_json_and_pid_no_traceback(tmp_path, capsys, as_json):
    state = _binary_state(tmp_path)
    before = snapshot(state)
    rc, out, err = _run_cli(["doctor", "--state-dir", str(state)] + (["--json"] if as_json else []), capsys)
    assert "Traceback" not in out and "Traceback" not in err
    assert rc in (0, 1)
    if as_json:
        st = json.loads(out)["checks"]["state"][0]
        assert any(j["status"] == "corrupt" for j in st["json"])
        assert any(lk["status"] == "invalid" for lk in st["locks"])
    else:
        assert "binary.json: corrupt" in out and "bin.pid: invalid" in out
    assert snapshot(state) == before  # doctor stays read-only


@pytest.mark.parametrize("apply", [False, True])
@pytest.mark.parametrize("as_json", [False, True])
def test_round2_recover_binary_json_and_pid_no_traceback(tmp_path, capsys, apply, as_json):
    state = _binary_state(tmp_path)
    args = ["recover", "--state-dir", str(state)] + (["--apply"] if apply else []) + (["--json"] if as_json else [])
    rc, out, err = _run_cli(args, capsys)
    assert "Traceback" not in out and "Traceback" not in err
    assert rc == 0
    if as_json:
        rep = json.loads(out)
        assert rep["ok"] is True
        assert any(a["kind"] == "quarantine_corrupt_json" and a["applied"] is apply for a in rep["actions"])
    else:
        assert "quarantine_corrupt_json" in out and "binary.json" in out
    if apply:
        assert not (state / "binary.json").exists()
        assert list(state.glob("binary.json.corrupt.*"))
    else:
        assert (state / "binary.json").read_bytes() == b"\xff\xfe\x00\x81"
    assert (state / "bin.pid").read_bytes() == b"\xff\xfe"  # invalid PID metadata is never deleted blindly


def test_round2_recover_cmd_reports_decode_errors_cleanly(tmp_path, capsys, monkeypatch):
    state = _binary_state(tmp_path)

    def boom(*a, **k):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    monkeypatch.setattr(resilience, "recover_state", boom)
    rc, out, err = _run_cli(["recover", "--state-dir", str(state), "--apply", "--json"], capsys)
    assert rc == 1 and "Traceback" not in out + err
    rep = json.loads(out)
    assert rep["ok"] is False and "UnicodeDecodeError" in rep["errors"][0]


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_round2_recover_apply_keeps_sqlite_sidecars_mode(tmp_path, capsys):
    state = tmp_path / "sqlite-state"
    state.mkdir()
    names = ("data.sqlite3-wal", "data.sqlite3-shm", "data.db-journal")
    for n in names + ("data.sqlite3",):
        (state / n).write_bytes(b"SQLite sidecar dummy")
        os.chmod(state / n, 0o644)
    rc, out, err = _run_cli(["recover", "--state-dir", str(state), "--apply", "--json"], capsys)
    assert rc == 0 and "Traceback" not in out + err
    rep = json.loads(out)
    for n in names:
        p = state / n
        assert p.exists() and (p.stat().st_mode & 0o777) == 0o644, n
        assert not list(state.glob(n + ".corrupt.*"))
        acts = [a for a in rep["actions"] if Path(a["path"]).name == n]
        assert acts and all(a["kind"] == "skip_sqlite" for a in acts), acts
    rc, out, err = _run_cli(["doctor", "--state-dir", str(state), "--json"], capsys)
    skipped = json.loads(out)["checks"]["state"][0]["sqlite_skipped"]
    assert set(names) <= set(skipped)


def test_round2_cli_uses_shared_sqlite_check():
    assert not hasattr(cli, "SQLITE_EXTRA_SUFFIXES")
    for n in ("a.db", "a.sqlite", "a.sqlite3", "a.sqlite3-wal", "a.sqlite3-shm", "a.sqlite3-journal",
              "a.db-journal", "A.SQLITE3-WAL"):
        assert cli._is_sqlite(Path(n)) and resilience.is_sqlite_path(Path(n)), n
    assert not cli._is_sqlite(Path("state.json"))


@pytest.mark.parametrize("bad", ["\x01", "\x07", "\x7f", "\t", "\x1b"])
@pytest.mark.parametrize("plat", ["macos", "linux", "windows"])
def test_round2_autostart_rejects_control_characters(bad, plat):
    with pytest.raises(ValueError):
        autostart.render(plat, args=["nexus", "watch" + bad])
    with pytest.raises(ValueError):
        autostart.render(plat, program=["/opt/fire fly/" + bad + "python"])


@pytest.mark.parametrize("ver", ["0.10.0rc1", "0.10.0.dev0", "0.10.0a1", "0.10.0b1", "0.10.0-rc.1", "0.10.0rc1.post1"])
def test_round2_prereleases_do_not_satisfy_minimum(ver):
    assert registry.version_at_least(ver, "0.10.0") is False


@pytest.mark.parametrize("ver", ["0.10.0", "0.10.0.post1", "0.10.1rc1", "0.10", "v0.10.0", "0.11.0.dev1", "1.0.0a1"])
def test_round2_releases_satisfy_minimum(ver):
    assert registry.version_at_least(ver, "0.10.0") is True


def test_round2_pep440_ordering_chain():
    chain = ["0.10.0.dev0", "0.10.0a1.dev1", "0.10.0a1", "0.10.0b1", "0.10.0rc1", "0.10.0", "0.10.0.post1"]
    for lo, hi in itertools.pairwise(chain):
        assert registry.version_at_least(hi, lo) and not registry.version_at_least(lo, hi), (lo, hi)


def _fake_pep(cli_on_path, in_venv):
    return resilience.Pep668Status(externally_managed=True, marker_path="/x/EXTERNALLY-MANAGED", in_venv=in_venv,
                                   cli_on_path=cli_on_path, cli_path=None,
                                   recommended_install="pipx install firefly-nexus  # or: uv tool install firefly-nexus")


def test_round2_doctor_cli_not_on_path_in_venv_is_informational(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(registry, "entry_points", lambda group: [])
    monkeypatch.setattr(cli, "_engine_check", lambda services: {"status": "ok", "detail": "x", "path_a_stdio": "ok"})
    monkeypatch.setattr(resilience, "check_pep668", lambda cli_name="firefly-nexus": _fake_pep(False, True))
    state = tmp_path / "clean-state"
    state.mkdir()
    rc = cli.main(["doctor", "--json", "--state-dir", str(state)])
    rep = json.loads(capsys.readouterr().out)
    env = rep["checks"]["environment"]
    assert env["status"] == "warn" and env["informational_only"] is True
    assert rc == 0 and rep["exit_code"] == 0 and rep["ok"] is True
    rc = cli.main(["doctor", "--state-dir", str(state)])
    assert rc == 0 and "info:" in capsys.readouterr().out


def test_round2_doctor_cli_not_on_path_outside_venv_still_warns(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(registry, "entry_points", lambda group: [])
    monkeypatch.setattr(cli, "_engine_check", lambda services: {"status": "ok", "detail": "x", "path_a_stdio": "ok"})
    monkeypatch.setattr(resilience, "check_pep668", lambda cli_name="firefly-nexus": _fake_pep(False, False))
    monkeypatch.setattr(cli.sys, "prefix", "/same")
    monkeypatch.setattr(cli.sys, "base_prefix", "/same")
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    state = tmp_path / "clean-state"
    state.mkdir()
    rc = cli.main(["doctor", "--json", "--state-dir", str(state)])
    rep = json.loads(capsys.readouterr().out)
    assert rep["checks"]["environment"]["status"] == "warn" and rc == 1


def test_autostart_rejects_control_chars_in_output(capsys):
    for bad in ("/tmp/out\x01.plist", "/tmp/out\x7f.service"):
        rc = cli.main(["autostart", "render", "--platform", "macos", "--output", bad])
        assert rc == cli.EXIT_USAGE
        assert "control" in capsys.readouterr().err.lower()


def test_doctor_in_venv_aligns_with_pep668_even_with_virtual_env_set(monkeypatch):
    class FakePep:
        def to_dict(self):
            return {
                "externally_managed": True,
                "in_venv": False,
                "cli_on_path": False,
                "cli_path": None,
                "marker_path": "/usr/lib/python3.12/EXTERNALLY-MANAGED",
            }

    monkeypatch.setenv("VIRTUAL_ENV", "/tmp/fake-venv")
    monkeypatch.setattr(cli.resilience, "check_pep668", lambda _prog: FakePep())
    env = cli._environment_check()
    assert env["in_venv"] is False
    assert env["informational_only"] is False
    assert env["status"] == "warn"
