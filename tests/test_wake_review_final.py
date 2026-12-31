"""Regressions for the final wake review, including the reviewer's cases."""

from __future__ import annotations

import json
import time
import tomllib

from firefly_nexus.engine.discover import toml_with_entry, undo_setup_entry
from firefly_nexus.engine.hello import hello
from firefly_nexus.cli import main
from firefly_nexus.wake.detect import choose_adapter
from firefly_nexus.wake.firstrun import _host_config_path, first_run_setup
from firefly_nexus.wake.gui import _PAGE, start_setup_server
from firefly_nexus.wake.launch import install_stable_copy
from firefly_nexus.wake.paths import state_path
from firefly_nexus.wake.server import WakeServer
from firefly_nexus.wake.services import write_service
from firefly_nexus.wake.setup import restore_wake
from firefly_nexus.wake.store import save_config, save_manifest
from tests.test_wake_acceptance import _post
from firefly_nexus.wake.crypto import generate_secret, sign, write_secret
from firefly_nexus.wake.events import build_event, encode_event
from firefly_nexus.wake.paths import secret_path


def test_pending_wake_counts_toward_limits_and_cooldown(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    mailbox = home / ".firefly-nexus" / "local-mailbox"
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(home))
    monkeypatch.setenv("HOME", str(home))
    hello("bob", directory=str(mailbox))
    secret_text = generate_secret()
    write_secret(secret_path("bob", home), secret_text)
    secret = secret_text.encode("utf-8")
    fake = tmp_path / "fake-desktop.json"
    fake.write_text(json.dumps({"composer": "", "focused": True, "locked": False, "permission": True, "typed": []}))
    monkeypatch.setenv("FIREFLY_NEXUS_WAKE_FAKE_DESKTOP", str(fake))
    monkeypatch.setenv("FIREFLY_NEXUS_WAKE_TEST", "1")
    save_config(
        {
            "cooldown_sec": 0.4,
            "pair_limit_per_hour": 30,
            "hourly_limit": 20,
            "participants": {
                "bob": {
                    "name": "bob",
                    "adapter": "desktop-app",
                    "desktop_app": "TestApp",
                    "opt_in_desktop": True,
                    "self_names": ["bob"],
                    "port": 0,
                }
            },
        },
        home,
    )
    server = WakeServer("bob", home=home, port=0)
    port = server.port
    server.shutdown()
    cfg = json.loads((home / ".firefly-nexus" / "wake" / "config.json").read_text(encoding="utf-8"))
    cfg["participants"]["bob"]["port"] = port
    save_config(cfg, home)
    server = WakeServer("bob", home=home, port=port)
    server.start_background()
    try:
        url = f"http://127.0.0.1:{port}/wake"
        for msg_id in ("m1", "m2"):
            body = encode_event(build_event(msg_id=msg_id, sender="alice", recipient="bob", created="t", dry_run=False))
            code, payload = _post(url, body, sign(secret, body))
            assert code in (200, 202)
            assert payload["ok"] is True
        time.sleep(0.7)
        state = json.loads(state_path("bob", home).read_text(encoding="utf-8"))
        assert len(state.get("hour_hits") or []) >= 2
        assert float(state.get("last_wake_epoch") or 0) > 0
        body = encode_event(build_event(msg_id="m3", sender="alice", recipient="bob", created="t", dry_run=False))
        code, payload = _post(url, body, sign(secret, body))
        assert payload["status"] == "queued_cooldown"
    finally:
        server.shutdown()


def test_toml_restore_keeps_a_later_projects_table(tmp_path):
    path = tmp_path / "config.toml"
    original = 'model = "example"\n'
    path.write_text(original, encoding="utf-8")
    written = toml_with_entry(original, ["firefly-nexus", "mcp"], {"FIREFLY_NEXUS_AGENT": "codex"})
    assert written is not None
    path.write_text(written + '\n[projects.demo]\npath = "/tmp/demo"\n', encoding="utf-8")
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    result = undo_setup_entry(
        path,
        {
            "fmt": "toml",
            "written": data["mcp_servers"]["nexus"],
            "changed": True,
        },
    )
    assert result == "removed_entry"
    kept = path.read_text(encoding="utf-8")
    assert "mcp_servers.nexus" not in kept
    assert "[projects.demo]" in kept
    assert 'path = "/tmp/demo"' in kept


def test_restore_keeps_backup_when_toml_undo_cannot_finish(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    config = home / ".codex" / "config.toml"
    config.parent.mkdir()
    config.write_text("model = 1\n", encoding="utf-8")
    backup = config.with_name("config.toml.bak-test")
    backup.write_text("model = 1\n", encoding="utf-8")
    save_manifest(
        {
            "files": [],
            "services": [],
            "secrets": [],
            "urls": [],
            "configs": [
                {
                    "path": str(config),
                    "fmt": "toml",
                    "written": {"command": "firefly-nexus"},
                    "changed": True,
                    "backup": str(backup),
                }
            ],
        },
        home,
    )
    restored = restore_wake(home=home, isolated=True)
    assert restored["ok"] is True
    assert backup.is_file()


def test_host_config_path_follows_the_operating_system(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr("firefly_nexus.wake.firstrun.platform.system", lambda: "Darwin")
    mac = _host_config_path(home, "claude-desktop")
    assert mac == home / "Library/Application Support/Claude/claude_desktop_config.json"
    vscode = _host_config_path(home, "vscode")
    assert vscode == home / "Library/Application Support/Code/User/mcp.json"
    monkeypatch.setattr("firefly_nexus.wake.firstrun.platform.system", lambda: "Windows")
    win = _host_config_path(home, "claude-desktop")
    assert win == home / "AppData/Roaming/Claude/claude_desktop_config.json"


def test_custom_participant_is_not_duplicated(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(home))
    monkeypatch.setattr(
        "firefly_nexus.wake.detect.shutil.which",
        lambda name: "/usr/bin/cursor-agent" if name == "cursor-agent" else None,
    )
    report = first_run_setup(
        home=home,
        directory=home / ".firefly-nexus" / "local-mailbox",
        clients=[{"client_id": "cursor-agent", "participant": "local-agent", "opt_in_headless": True}],
        timeout=0.2,
        enable_services=False,
    )
    names = {item["name"] for item in report["participants"]}
    assert names == {"local-agent"}
    row = report["participants"][0]
    assert row.get("client") == "cursor-agent" or row.get("adapter") in {"cli", "passive"}


def test_restore_leaves_a_preexisting_nexus_entry(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(home))
    config = home / ".cursor" / "mcp.json"
    config.parent.mkdir()
    config.write_text(
        json.dumps({"mcpServers": {"nexus": {"command": "already-there"}}}) + "\n",
        encoding="utf-8",
    )
    first_run_setup(
        home=home,
        directory=home / ".firefly-nexus" / "local-mailbox",
        clients=[{"client_id": "cursor", "participant": "cursor"}],
        timeout=0.2,
        enable_services=False,
    )
    restore_wake(home=home)
    data = json.loads(config.read_text(encoding="utf-8"))
    assert data["mcpServers"]["nexus"]["command"] == "already-there"


def test_headless_opt_in_is_cursor_agent_only_and_warns():
    cursor = choose_adapter(
        {"client_id": "cursor-agent", "kind": "cli", "binary": "cursor-agent"},
        opt_in_desktop=set(),
        opt_in_headless={"cursor-agent"},
        os_name="macos",
    )
    assert cursor["cli_mode"] == "headless"
    assert "Grep and Glob" in cursor["warning"]
    linux = choose_adapter(
        {"client_id": "cursor-agent", "kind": "cli", "binary": "cursor-agent"},
        opt_in_desktop=set(),
        opt_in_headless={"cursor-agent"},
        os_name="linux",
    )
    assert linux["adapter"] == "passive"
    assert linux["reason"] == "headless_macos_only"
    claude = choose_adapter(
        {"client_id": "claude-code", "kind": "cli", "binary": "claude"},
        opt_in_desktop=set(),
        opt_in_headless={"claude-code"},
        os_name="linux",
    )
    assert claude["adapter"] == "passive"
    assert claude["reason"] == "headless_disabled"
    windows = choose_adapter(
        {"client_id": "cursor-agent", "kind": "cli", "binary": "cursor-agent.exe"},
        opt_in_desktop=set(),
        opt_in_headless={"cursor-agent"},
        os_name="windows",
    )
    assert windows["adapter"] == "passive"
    assert windows["reason"] == "headless_macos_only"


def test_windows_headless_pid_check_never_calls_os_kill(tmp_path, monkeypatch):
    from firefly_nexus.wake.adapters import _headless_running

    pid_path = tmp_path / "cursor-agent.pid"
    pid_path.write_text("123\n", encoding="utf-8")
    monkeypatch.setattr("firefly_nexus.wake.adapters.os.name", "nt")

    def boom(pid, sig):
        raise AssertionError("os.kill must not run on Windows")

    monkeypatch.setattr("firefly_nexus.wake.adapters.os.kill", boom)
    assert _headless_running(pid_path) is False


def test_cli_prints_the_cursor_headless_warning(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(
        "firefly_nexus.wake.cli.setup_wake",
        lambda **kwargs: {"ok": True, "participants": []},
    )
    monkeypatch.setattr("firefly_nexus.wake.cli.sys.platform", "darwin")
    assert main(["wake", "setup", "--json", "--yes", "--home", str(home), "--opt-in-headless", "cursor-agent"]) == 0
    err = capsys.readouterr().err
    assert "Grep and Glob" in err
    monkeypatch.setattr("firefly_nexus.wake.cli.sys.platform", "linux")
    assert main(["wake", "setup", "--json", "--yes", "--home", str(home), "--opt-in-headless", "cursor-agent"]) == 0
    assert "only on macOS" in capsys.readouterr().err


def test_wizard_labels_cursor_agent_and_hides_desktop_wake():
    assert "Let new messages start Cursor Agent automatically (optional)" in _PAGE
    assert "Allow paid headless Claude wake" not in _PAGE
    assert "data.desktop_wake_enabled" in _PAGE
    assert 'data.os === "macos"' in _PAGE
    assert "You can close this tab." in _PAGE
    assert "asks before waking a desktop app" not in _PAGE
    assert "offersMissingOption" in _PAGE
    assert "Gemini isn't supported yet." in _PAGE
    assert "Show me how" not in _PAGE


def test_guided_setup_from_empty_home_offers_cursor_agent(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(
        "firefly_nexus.wake.detect.shutil.which",
        lambda name: "/usr/bin/cursor-agent" if name == "cursor-agent" else None,
    )
    httpd, app = start_setup_server(home=home)
    try:
        payload = app.detect_payload()
        ids = {item["client_id"] for item in payload["clients"]}
        assert "cursor-agent" in ids
        result = app.run_setup(
            {
                "clients": [
                    {
                        "client_id": "cursor-agent",
                        "participant": "cursor-agent",
                        "opt_in_headless": True,
                    }
                ],
                "timeout": 0.2,
            }
        )
        assert any(item.get("name") == "cursor-agent" for item in result.get("participants") or [])
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_gemini_app_has_no_automatic_mailbox_config(tmp_path, monkeypatch):
    home = tmp_path / "home"
    app = home / "Applications" / "Gemini.app"
    app.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    report = first_run_setup(
        home=home,
        directory=home / ".firefly-nexus" / "local-mailbox",
        clients=[{"client_id": "gemini-app", "participant": "gemini", "opt_in_desktop": True}],
        timeout=0.2,
        enable_services=False,
    )
    steps = " ".join(str(item.get("steps") or "") for item in report["manual"])
    assert "manually" in steps
    assert "mailbox" in steps


def test_desktop_opt_in_is_refused_without_the_test_switch(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.delenv("FIREFLY_NEXUS_WAKE_DESKTOP_TEST", raising=False)
    rc = main(["wake", "setup", "--json", "--yes", "--home", str(home), "--opt-in-desktop", "gemini-app"])
    assert rc == 2
    assert "refused" in capsys.readouterr().err


def test_headless_debug_keeps_client_output(tmp_path, monkeypatch):
    from firefly_nexus.wake.adapters import CliAdapter

    home = tmp_path / "home"
    home.mkdir()
    script = tmp_path / "cursor-agent"
    script.write_text("#!/bin/sh\necho SECRET_MODEL_OUTPUT\n", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setattr("firefly_nexus.wake.headless.approve_cursor_mcp", lambda profile: {"ok": True})
    monkeypatch.setattr("firefly_nexus.wake.adapters.shutil.which", lambda name: str(script))
    adapter = CliAdapter(
        {
            "name": "local-agent",
            "cli_mode": "headless",
            "cli_binary": str(script),
            "headless_opt_in": True,
            "headless_debug": True,
        },
        home=home,
    )
    adapter._wake_headless()
    log = home / ".firefly-nexus" / "wake" / "logs" / "headless-cursor-agent.log"
    text = log.read_text(encoding="utf-8")
    assert "SECRET_MODEL_OUTPUT" in text
    assert "elapsed_ms" in text


def test_stable_copy_includes_the_macos_bundle(tmp_path):
    source = tmp_path / "Firefly Nexus.app" / "Contents" / "MacOS" / "Firefly Nexus"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"exe")
    lib = tmp_path / "Firefly Nexus.app" / "Contents" / "Frameworks" / "libpython"
    lib.parent.mkdir(parents=True)
    lib.write_bytes(b"lib")
    home = tmp_path / "home"
    copied = install_stable_copy(source, home)
    assert copied.is_file()
    assert (home / ".firefly-nexus" / "bin" / "Firefly Nexus.app" / "Contents" / "Frameworks" / "libpython").is_file()


def test_windows_task_xml_declares_utf16(tmp_path):
    plan = {
        "path": str(tmp_path / "wake.xml"),
        "argv": ["firefly-nexus", "wake", "serve"],
        "label": "FireflyNexusWake-bob",
        "home": str(tmp_path),
    }
    write_service(plan, "windows")
    raw = (tmp_path / "wake.xml").read_bytes()
    text = raw.decode("utf-16")
    assert 'encoding="UTF-16"' in text


def test_headless_log_does_not_store_model_output(tmp_path, monkeypatch):
    from firefly_nexus.wake.adapters import CliAdapter

    home = tmp_path / "home"
    home.mkdir()
    script = tmp_path / "cursor-agent"
    script.write_text("#!/bin/sh\necho SECRET_MODEL_OUTPUT\n", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setattr("firefly_nexus.wake.headless.approve_cursor_mcp", lambda profile: {"ok": True})
    adapter = CliAdapter(
        {
            "name": "local-agent",
            "cli_mode": "headless",
            "cli_binary": str(script),
            "headless_opt_in": True,
        },
        home=home,
    )
    # The adapter resolves the binary name; point which() at the script.
    monkeypatch.setattr("firefly_nexus.wake.adapters.shutil.which", lambda name: str(script))
    result = adapter._wake_headless()
    assert result["status"] in {"woken", "wake_failed"}
    log = home / ".firefly-nexus" / "wake" / "logs" / "headless-cursor-agent.log"
    text = log.read_text(encoding="utf-8")
    assert "SECRET_MODEL_OUTPUT" not in text
    assert "exit " in text
    assert "elapsed_ms" in text
