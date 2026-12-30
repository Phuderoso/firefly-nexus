"""First-run setup from an empty home directory."""

from __future__ import annotations

import json

from firefly_nexus.wake.firstrun import first_run_setup
from firefly_nexus.wake.setup import restore_wake


def test_first_run_from_empty_home_wires_cursor_and_restore_undoes_it(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(home))
    (home / ".cursor").mkdir()
    report = first_run_setup(
        home=home,
        directory=home / ".firefly-nexus" / "local-mailbox",
        clients=[{"client_id": "cursor", "participant": "cursor", "opt_in_desktop": False}],
        timeout=0.4,
        enable_services=False,
    )
    config = home / ".cursor" / "mcp.json"
    assert config.is_file()
    data = json.loads(config.read_text(encoding="utf-8"))
    assert "nexus" in data["mcpServers"]
    assert data["mcpServers"]["nexus"]["command"]
    env = data["mcpServers"]["nexus"].get("env") or {}
    assert env.get("FIREFLY_NEXUS_HOME") == str(home)
    assert env.get("FIREFLY_NEXUS_LOCAL_DIR") == str(home / ".firefly-nexus" / "local-mailbox")
    from firefly_nexus.bridge.local_mcp import LocalMCP

    listing = LocalMCP(str(home / ".firefly-nexus" / "local-mailbox"), "cursor").list_participants({})
    assert any(item["name"] == "cursor" for item in listing["participants"])
    assert report["configured"]
    restored = restore_wake(home=home)
    assert restored["ok"] is True
    assert not config.exists()
