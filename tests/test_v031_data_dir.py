"""0.3.1: data lives in ~/.firefly-nexus/, which may already hold unrelated files."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from firefly_nexus.bridge import manifest
from firefly_nexus.bridge.local_mcp import LocalStore


def _house(home: Path) -> dict[str, bytes]:
    root = home / ".firefly-nexus"
    (root / "ponte" / "tokens").mkdir(parents=True)
    (root / "ponte-universal-local").mkdir()
    files = {
        root / "ponte" / "tokens" / "casa.token": b"house-token\n",
        root / "ponte" / "estado.json": b'{"casa": true}\n',
        root / "ponte-universal-local" / "README": b"house\n",
        root / "backup-casa.txt": b"backup\n",
    }
    for path, data in files.items():
        path.write_bytes(data)
    os.chmod(root, 0o755)
    old = home / ".firefly-bridge"
    (old / "local-mailbox").mkdir(parents=True)
    (old / "local-mailbox" / "local.key").write_text("old\n")
    return {str(p): p.read_bytes() for p in files}


def _snapshot(root: Path) -> dict[str, bytes]:
    return {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_existing_house_files_stay_intact_and_manifest_lists_only_ours(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("FIREFLY_NEXUS_LOCAL_DIR", raising=False)
    before = _house(home)
    old_before = _snapshot(home / ".firefly-bridge")
    root = home / ".firefly-nexus"

    store = LocalStore()
    with store.locked(True):
        store.save({"participants": {}, "messages": []})
    from firefly_nexus.bridge.local_mcp import load_or_create_key
    load_or_create_key(store.dir)

    after = _snapshot(root)
    for path, data in before.items():
        assert after[path] == data
    assert stat.S_IMODE(root.stat().st_mode) == 0o755
    assert _snapshot(home / ".firefly-bridge") == old_before

    listed = set(manifest.listed())
    assert "local-mailbox" in listed
    assert "local-mailbox/state.json" in listed
    assert not any(p.startswith("ponte") or p == "backup-casa.txt" for p in listed)
    manifest_doc = json.loads((root / ".nexus-manifest.json").read_text())
    assert manifest_doc["version"] == 1

    # Running again changes nothing outside the package files.
    LocalStore()
    again = _snapshot(root)
    for path, data in before.items():
        assert again[path] == data

    result = manifest.clean()
    assert result["ok"], result
    left = _snapshot(root)
    for path, data in before.items():
        assert left[path] == data
    assert not (root / "local-mailbox").exists()
    assert not (root / ".nexus-manifest.json").exists()
    assert root.is_dir()
    assert (root / "ponte" / "tokens").is_dir()
    assert _snapshot(home / ".firefly-bridge") == old_before


def test_foreign_file_with_package_name_is_not_overwritten(tmp_path, monkeypatch):
    home = tmp_path / "home"
    root = home / ".firefly-nexus"
    root.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    foreign = root / "CONTACTS.md"
    foreign.write_text("not ours\n")
    from firefly_nexus.bridge.contacts import ContactsError, export_contacts
    try:
        export_contacts([])
    except ContactsError:
        pass
    else:
        raise AssertionError("expected refusal to overwrite a foreign CONTACTS.md")
    assert foreign.read_text() == "not ours\n"
