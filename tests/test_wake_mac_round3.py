"""Regressions from the third Apple Silicon wake test."""

from __future__ import annotations

import json
import os
import subprocess
import sys

from firefly_nexus.bridge.local_mcp import default_dir
from firefly_nexus.wake.desktop import system_dialog_blocks
from firefly_nexus.wake.headless import approve_cursor_mcp, prepare_headless
from firefly_nexus.wake.paths import secret_path
from firefly_nexus.wake.setup import restore_wake
from firefly_nexus.wake.store import save_manifest


def test_empty_hosting_view_is_not_a_dialog():
    assert not system_dialog_blocks(
        subrole="AXSystemDialog",
        title="",
        child_roles=["AXGroup", "AXHostingView"],
        has_composer=False,
    )
    assert system_dialog_blocks(
        subrole="AXSystemDialog",
        title="Permission",
        child_roles=["AXGroup", "AXHostingView"],
        has_composer=False,
    )
    assert system_dialog_blocks(
        subrole="AXSystemDialog",
        title="",
        child_roles=["AXGroup", "AXButton"],
        has_composer=False,
    )


def test_default_dir_honors_nexus_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.delenv("FIREFLY_NEXUS_LOCAL_DIR", raising=False)
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(home))
    assert default_dir() == home / ".firefly-nexus" / "local-mailbox"


def test_mcp_server_starts_with_generated_home_env(tmp_path):
    home = tmp_path / "home"
    mailbox = home / ".firefly-nexus" / "local-mailbox"
    home.mkdir()
    env = os.environ.copy()
    env["FIREFLY_NEXUS_HOME"] = str(home)
    env.pop("FIREFLY_NEXUS_LOCAL_DIR", None)
    script = (
        "from firefly_nexus.bridge.local_mcp import default_dir\n"
        "print(default_dir())\n"
    )
    proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, env=env, check=False)
    assert proc.returncode == 0
    assert proc.stdout.strip() == str(mailbox)

    env["FIREFLY_NEXUS_AGENT"] = "agent-a"
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "mailbox_status", "arguments": {}}},
    ]
    started = subprocess.run(
        [sys.executable, "-m", "firefly_nexus", "mcp"],
        input="\n".join(json.dumps(item) for item in msgs) + "\n",
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
        check=False,
    )
    assert started.returncode == 0, started.stderr
    replies = [json.loads(line) for line in started.stdout.splitlines() if line.strip()]
    assert replies[0]["result"]["serverInfo"]["name"] == "nexus"
    status = json.loads(replies[1]["result"]["content"][0]["text"])
    assert status["agent"] == "agent-a"
    assert mailbox.is_dir()


def test_cursor_mcp_enable_and_list_are_required(tmp_path, monkeypatch):
    calls = []

    def fake_run(argv, cwd=None, capture_output=True, text=True, timeout=30, check=False):
        calls.append(argv)

        class Result:
            returncode = 0
            stdout = "nexus: ready\n"
            stderr = ""

        if argv[1:3] == ["mcp", "list"]:
            Result.stdout = "nexus: not loaded (needs approval)\n"
        return Result()

    monkeypatch.setattr("firefly_nexus.wake.headless.shutil.which", lambda name: "/usr/bin/cursor-agent")
    monkeypatch.setattr("firefly_nexus.wake.headless.subprocess.run", fake_run)
    result = approve_cursor_mcp(tmp_path)
    assert result["ok"] is False
    assert result["reason"] == "mcp_not_loaded"
    assert calls[0][1:] == ["mcp", "enable", "nexus"]
    assert calls[1][1:] == ["mcp", "list"]


def test_headless_profiles_always_set_local_dir(tmp_path, monkeypatch):
    home = tmp_path / "home"
    mailbox = tmp_path / "mailbox"
    home.mkdir()
    monkeypatch.setattr("firefly_nexus.wake.headless.approve_cursor_mcp", lambda profile: {"ok": True})
    prepared = prepare_headless("cursor-agent", home, mailbox=mailbox, agent="local-agent")
    assert prepared["ok"] is True
    assert prepared["env"]["FIREFLY_NEXUS_LOCAL_DIR"] == str(mailbox)
    assert prepared["env"]["FIREFLY_NEXUS_HOME"] == str(home)
    assert prepared["env"]["FIREFLY_NEXUS_AGENT"] == "local-agent"
    for binary in ("claude", "gemini", "codex", "opencode"):
        assert prepare_headless(binary, home, mailbox=mailbox)["ok"] is False


def test_restore_removes_leftover_secret_files(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    secret = secret_path("bob", home)
    secret.parent.mkdir(parents=True)
    secret.write_text("secret\n", encoding="utf-8")
    save_manifest({"files": [], "services": [], "secrets": [], "urls": []}, home)
    restored = restore_wake(home=home)
    assert not secret.exists()
    assert restored["leftover_secrets"] == []
    assert restored["ok"] is True
