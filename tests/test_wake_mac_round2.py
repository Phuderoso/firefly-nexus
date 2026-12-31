"""Regressions from the second Apple Silicon wake test."""

from __future__ import annotations

import json
import stat
from pathlib import Path

from firefly_nexus.engine.local_mcp import _wake_home_from_mailbox
from firefly_nexus.wake.adapters import CliAdapter
from firefly_nexus.wake.desktop import macos_dialog_script, system_dialog_blocks
from firefly_nexus.wake.headless import prepare_headless
from firefly_nexus.wake.paths import record_mailbox_home
from firefly_nexus.wake.services import loaded_job_state
from firefly_nexus.wake.setup import _map_client_for_participant, restore_wake
from firefly_nexus.wake.store import save_manifest


def test_empty_service_label_is_not_treated_as_loaded():
    state = loaded_job_state({"kind": "launchd", "path": "/tmp/missing.plist"}, "macos")
    assert state == {"loaded": False, "owner": "absent", "reason": "empty_label"}


def test_restore_with_unlabeled_service_stays_ok(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    service = home / "wake.service"
    service.write_text("unit\n", encoding="utf-8")
    save_manifest({"files": [str(service)], "services": [{"path": str(service)}], "secrets": [], "urls": []}, home)
    restored = restore_wake(home=home)
    assert restored["ok"] is True
    assert restored["still_loaded"] == []


def test_participant_mapping_prefers_exact_then_longest():
    clients = [
        {"client_id": "cursor", "kind": "desktop"},
        {"client_id": "cursor-agent", "kind": "cli"},
    ]
    assert _map_client_for_participant("cursor-agent", clients)["client_id"] == "cursor-agent"
    assert _map_client_for_participant("cursor", clients)["client_id"] == "cursor"


def test_empty_untitled_system_dialog_is_ignored():
    script = macos_dialog_script("Gemini")
    assert "subroleText" in script
    assert "childRoles" in script
    assert not system_dialog_blocks(subrole="AXSystemDialog", title="", child_roles=[], has_composer=False)


def test_mailbox_outside_home_keeps_the_setup_home(tmp_path):
    home = tmp_path / "home"
    mailbox = tmp_path / "mailbox"
    home.mkdir()
    record_mailbox_home(mailbox, home)
    assert _wake_home_from_mailbox(mailbox) == home


def test_headless_early_exit_is_a_failure(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    script = tmp_path / "fake-cli"
    script.write_text("#!/bin/sh\necho trust >&2\nexit 7\n", encoding="utf-8")
    script.chmod(0o755)
    adapter = CliAdapter(
        {
            "cli_mode": "headless",
            "cli_binary": str(script),
            "headless_opt_in": True,
            "headless_argv": [str(script)],
        },
        home=home,
    )
    result = adapter.wake({})
    assert result["status"] == "wake_failed"
    assert result["reason"] == "headless_exit"
    assert result["exit_status"] == 7
    log = home / ".firefly-nexus" / "wake" / "logs" / f"headless-{script.name}.log"
    assert log.is_file()
    assert stat.S_IMODE(log.stat().st_mode) == 0o600


def test_cursor_headless_profile_allows_only_nexus_tools(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr("firefly_nexus.wake.headless.approve_cursor_mcp", lambda profile: {"ok": True})
    prepared = prepare_headless("cursor-agent", home, mailbox=home / "mailbox")
    assert prepared["ok"] is True
    assert "--force" not in prepared["argv"]
    assert "--yolo" not in prepared["argv"]
    assert "--trust" in prepared["argv"]
    cli = json.loads((Path(prepared["cwd"]) / ".cursor" / "cli.json").read_text(encoding="utf-8"))
    assert "Mcp(nexus:read_messages)" in cli["permissions"]["allow"]
    assert "Shell(*)" in cli["permissions"]["deny"]
    assert "Write(**)" in cli["permissions"]["deny"]
    assert "Read(**)" in cli["permissions"]["deny"]
    assert "Mcp(*:*)" not in cli["permissions"]["deny"]


def test_first_run_wires_cursor_agent_and_restore_removes_backup(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(home))
    monkeypatch.setattr(
        "firefly_nexus.wake.detect.shutil.which",
        lambda name: "/usr/bin/cursor-agent" if name == "cursor-agent" else None,
    )
    from firefly_nexus.wake.firstrun import first_run_setup

    report = first_run_setup(
        home=home,
        directory=tmp_path / "mailbox",
        clients=[{"client_id": "cursor-agent", "participant": "cursor-agent"}],
        timeout=0.2,
        enable_services=False,
    )
    assert not any(item.get("client_id") == "cursor-agent" for item in report["manual"])
    config = home / ".cursor" / "mcp.json"
    data = json.loads(config.read_text(encoding="utf-8"))
    env = data["mcpServers"]["nexus"]["env"]
    assert env["FIREFLY_NEXUS_LOCAL_DIR"] == str(tmp_path / "mailbox")
    assert env["FIREFLY_NEXUS_HOME"] == str(home)
    assert report["ok"] is False
    backups = list((home / ".cursor").glob("mcp.json.bak-*"))
    assert backups
    restored = restore_wake(home=home)
    assert restored["ok"] is True
    assert not list((home / ".cursor").glob("mcp.json.bak-*"))
    assert not (home / ".firefly-nexus" / "registry.json").exists()
