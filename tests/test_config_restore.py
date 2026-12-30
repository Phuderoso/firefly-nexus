"""Restore removes only the Nexus entry setup added."""

from __future__ import annotations

import os
import stat

from firefly_nexus.wake.firstrun import first_run_setup
from firefly_nexus.wake.setup import restore_wake


def test_restore_keeps_later_config_edits_and_permissions(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(home))
    config = home / ".cursor" / "mcp.json"
    config.parent.mkdir()
    config.write_text(
        '{\n  // keep this comment\n  "mcpServers": {\n    "other": {"command": "other-tool"}\n  }\n}\n',
        encoding="utf-8",
    )
    os.chmod(config, 0o640)
    first_run_setup(
        home=home,
        directory=home / ".firefly-nexus" / "local-mailbox",
        clients=[{"client_id": "cursor", "participant": "cursor"}],
        timeout=0.2,
        enable_services=False,
    )
    text = config.read_text(encoding="utf-8")
    text = text.replace('"other-tool"', '"other-tool-edited"')
    config.write_text(text + "\n", encoding="utf-8")
    os.chmod(config, 0o640)
    restored = restore_wake(home=home)
    assert restored["ok"] is True
    kept = config.read_text(encoding="utf-8")
    assert "nexus" not in kept
    assert "other-tool-edited" in kept
    assert "keep this comment" in kept
    assert stat.S_IMODE(config.stat().st_mode) == 0o640
    from firefly_nexus.engine.discover import load_config_text

    data, _ = load_config_text(kept)
    assert "nexus" not in data["mcpServers"]
    assert data["mcpServers"]["other"]["command"] == "other-tool-edited"
