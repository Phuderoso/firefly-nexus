"""Regressions from the Apple Silicon wake test of commit 30f43d4."""

from __future__ import annotations

from pathlib import Path

from firefly_nexus.engine.hello import hello
from firefly_nexus.wake.adapters import CliAdapter
from firefly_nexus.wake.desktop import (
    macos_composer_script,
    macos_dialog_script,
    macos_focus_script,
)
from firefly_nexus.wake.detect import choose_adapter, detect
from firefly_nexus.wake.dispatch import dispatch_wake
from firefly_nexus.wake.launch import service_path
from firefly_nexus.wake.paths import secret_path
from firefly_nexus.wake.services import service_plan, write_service
from firefly_nexus.wake.setup import restore_wake, setup_wake
from firefly_nexus.wake.store import load_config, save_config


def test_macos_scripts_store_entire_contents_before_iterating():
    scripts = [
        macos_composer_script("Gemini"),
        macos_focus_script("Gemini", "Gemini"),
        macos_dialog_script("Gemini"),
    ]
    for script in scripts:
        assert "entire contents of w)" not in script
        assert "set ec to entire contents of w" in script
        assert "repeat with e in ec" in script
    composer = macos_composer_script("Gemini")
    assert "lookup_failed" in composer
    assert "set wins to windows" in composer
    dialog = macos_dialog_script("Gemini")
    assert "subroleText" in dialog
    assert "set ec to entire contents of w" in dialog


def test_service_definitions_persist_homebrew_path(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    path = service_path(home)
    assert "/opt/homebrew/bin" in path
    for os_name in ("macos", "linux", "windows"):
        plan = service_plan(home, "bob", os_name)
        write_service(plan, os_name)
        text = Path(plan["path"]).read_text(encoding="utf-16" if os_name == "windows" else "utf-8")
        if os_name == "windows":
            launcher = Path(plan["path"]).with_suffix(".cmd").read_text(encoding="utf-8")
            assert "/opt/homebrew/bin" in launcher or "homebrew" in launcher or "PATH=" in launcher
        else:
            assert "/opt/homebrew/bin" in text
            assert "PATH" in text


def test_detect_and_setup_never_save_tmux_without_a_session(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    mailbox = home / "mailbox"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(home))
    monkeypatch.delenv("FIREFLY_NEXUS_WAKE_TMUX_SESSION", raising=False)
    monkeypatch.setattr("firefly_nexus.wake.detect.shutil.which", lambda name: "/opt/homebrew/bin/" + name if name in {"claude", "tmux"} else None)
    monkeypatch.setattr("firefly_nexus.wake.detect.platform_cli_mode", lambda: "tmux")
    report = detect(home=home)
    claude = next((item for item in report["clients"] if item["client_id"] == "claude-code"), None)
    if claude is None:
        plan = choose_adapter(
            {"client_id": "claude-code", "kind": "cli", "binary": "claude"},
            opt_in_desktop=set(),
            os_name="macos",
        )
    else:
        plan = claude
    assert plan["adapter"] == "passive"
    assert plan["reason"] == "headless_opt_in_required"
    assert plan["verified"] is False
    assert not plan.get("tmux_session")

    hello("claude-code", directory=str(mailbox))
    setup_wake(home=home, directory=mailbox, start=False, timeout=0.2, isolated=True)
    row = load_config(home)["participants"]["claude-code"]
    assert row.get("cli_mode") != "tmux"
    assert row.get("adapter") == "passive"
    assert "tmux_session" not in row or row.get("tmux_session")


def test_cli_probe_does_not_start_headless_without_opt_in():
    probe = CliAdapter({"cli_mode": "tmux", "cli_binary": "claude", "tmux_session": ""}).probe()
    assert probe.get("ok") is False
    assert probe.get("reason") == "tmux_session_missing"
    refused = CliAdapter({"cli_mode": "headless", "cli_binary": "claude"}).wake({})
    assert refused["reason"] == "headless_opt_in_required"


def test_isolated_restore_does_not_unload_a_foreign_job(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    plist = home / "Library" / "LaunchAgents" / "com.firefly-nexus.wake.bob.plist"
    plist.parent.mkdir(parents=True)
    plist.write_text("plist", encoding="utf-8")
    from firefly_nexus.wake.store import save_manifest

    save_manifest(
        {
            "files": [str(plist)],
            "secrets": [],
            "urls": [],
            "services": [
                {
                    "kind": "launchd",
                    "path": str(plist),
                    "label": "com.firefly-nexus.wake.bob",
                    "home": str(home),
                    "participant": "bob",
                }
            ],
        },
        home,
    )
    calls: list[list[str]] = []

    def fake_run(argv, capture_output=True, text=True, timeout=20, check=False):
        calls.append(list(argv))

        class Result:
            returncode = 0
            stdout = "path = /Users/real/Library/LaunchAgents/com.firefly-nexus.wake.bob.plist\n--home\n/Users/real\n"
            stderr = ""

        if argv[:2] == ["launchctl", "print"]:
            return Result()
        Result.returncode = 1
        Result.stdout = ""
        return Result()

    monkeypatch.setattr("firefly_nexus.wake.services.subprocess.run", fake_run)
    monkeypatch.setattr("firefly_nexus.wake.detect.detect_os", lambda: "macos")
    restored = restore_wake(home=home, isolated=True)
    assert restored["ok"] is False
    assert restored["still_loaded"]
    assert not any(call[:2] == ["launchctl", "bootout"] for call in calls)


def test_stopped_listener_reports_adapter_unreachable(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(home))
    from firefly_nexus.wake.crypto import generate_secret, write_secret

    write_secret(secret_path("bob", home), generate_secret())
    save_config(
        {
            "participants": {
                "bob": {
                    "adapter": "cli",
                    "cli_mode": "headless",
                    "cli_binary": "claude",
                    "listen_url": "http://127.0.0.1:9/wake",
                }
            }
        },
        home,
    )
    result = dispatch_wake(recipient="bob", sender="alice", msg_id="m-down", created="", home=home)
    assert result["wake"] == "wake_failed"
    assert result["reason"] == "adapter_unreachable"


def test_cli_setup_drops_the_passive_warning(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    mailbox = home / "mailbox"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(home))
    monkeypatch.setattr(
        "firefly_nexus.wake.setup.detect",
        lambda **kwargs: {
            "os": "linux",
            "clients": [
                {
                    "client_id": "claude-code",
                    "adapter": "cli",
                    "cli_mode": "headless",
                    "cli_binary": "/opt/homebrew/bin/claude",
                }
            ],
            "schema_notes": [],
            "unverified": [],
            "path_collisions": [],
        },
    )
    hello("claude-code", directory=str(mailbox))
    setup_wake(home=home, directory=mailbox, start=False, timeout=0.2, isolated=True)
    row = load_config(home)["participants"]["claude-code"]
    assert row["adapter"] == "cli"
    assert "does not wake on its own" not in str(row.get("warning") or "")
