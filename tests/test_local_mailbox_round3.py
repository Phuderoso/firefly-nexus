"""Round-3 mailbox follow-ups: cursor docs, empty pages, seq persistence, apelidos, held TTL."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta

from firefly_nexus.engine.local_mcp import TOOLS, LocalMCP, held_ttl_days


def call(srv: LocalMCP, name: str, args: dict | None = None) -> tuple[dict, bool]:
    r = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args or {}}})
    res = r["result"]
    return json.loads(res["content"][0]["text"]), res["isError"]


def test_read_messages_schema_documents_stable_cursors():
    tool = next(t for t in TOOLS if t["name"] == "read_messages")
    desc = tool["description"]
    props = tool["inputSchema"]["properties"]
    assert "before" in props and "next_before" in desc
    assert "Not an offset" in props["since"]["description"]
    assert "before=next_before" in desc


def test_no_cursor_when_only_read_messages_remain(tmp_path):
    d = tmp_path / "mb"
    alice, bob = LocalMCP(d, "alice"), LocalMCP(d, "bob")
    call(bob, "update_profile", {"role": "peer"})
    ids = [call(alice, "send_message", {"to": "bob", "body": f"n{i}"})[0]["id"] for i in range(3)]
    _page, _ = call(bob, "read_messages")
    for mid in ids:
        call(bob, "mark_read", {"id": mid})
    again, err = call(bob, "read_messages")
    assert not err
    assert again["messages"] == []
    assert "next_before" not in again and "next_since" not in again
    assert again.get("truncated") is not True
    forward, _ = call(bob, "read_messages", {"since": 0})
    assert forward["messages"] == []
    assert "next_since" not in forward


def test_sequence_does_not_restart_when_mailbox_empties(tmp_path):
    d = tmp_path / "mb"
    alice, bob = LocalMCP(d, "alice"), LocalMCP(d, "bob")
    call(bob, "update_profile", {"role": "peer"})
    first, _ = call(alice, "send_message", {"to": "bob", "body": "one"})
    state = json.loads((d / "state.json").read_text())
    first_seq = next(m["seq"] for m in state["messages"] if m["id"] == first["id"])
    state["messages"] = []
    (d / "state.json").write_text(json.dumps(state))
    os.chmod(d / "state.json", 0o600)
    second, _ = call(LocalMCP(d, "alice"), "send_message", {"to": "bob", "body": "two"})
    state = json.loads((d / "state.json").read_text())
    second_seq = next(m["seq"] for m in state["messages"] if m["id"] == second["id"])
    assert second_seq > first_seq
    assert state["seq"] == second_seq


def test_apelidos_colliding_alias_is_removed_on_load(tmp_path):
    d = tmp_path / "mb"
    alice, bob = LocalMCP(d, "alice"), LocalMCP(d, "bob")
    call(bob, "update_profile", {"role": "peer"})
    sent, _ = call(alice, "send_message", {"to": "bob", "body": "private"})
    path = d / "state.json"
    state = json.loads(path.read_text())
    state["participants"]["mallory"] = {"apelidos": ["bob [tag]"], "role": "x"}
    path.write_text(json.dumps(state))
    os.chmod(path, 0o600)
    mallory = LocalMCP(d, "mallory")
    stolen, _ = call(mallory, "read_messages", {"include_read": True})
    assert all(m.get("id") != sent["id"] for m in stolen["messages"])
    cleaned = json.loads(path.read_text())
    profile = cleaned["participants"].get("mallory") or {}
    assert "bob [tag]" not in (profile.get("aliases") or [])
    assert "bob [tag]" not in (profile.get("apelidos") or [])


def test_alias_cleanup_still_assigns_sequence_numbers(tmp_path):
    d = tmp_path / "mb"
    alice, bob = LocalMCP(d, "alice"), LocalMCP(d, "bob")
    call(bob, "update_profile", {"role": "peer"})
    sent, _ = call(alice, "send_message", {"to": "bob", "body": "keep seq"})
    path = d / "state.json"
    state = json.loads(path.read_text())
    state["participants"]["mallory"] = {"aliases": ["bob [tag]"]}
    for msg in state["messages"]:
        msg.pop("seq", None)
    path.write_text(json.dumps(state))
    os.chmod(path, 0o600)
    LocalMCP(d, "bob")
    cleaned = json.loads(path.read_text())
    stored = next(m for m in cleaned["messages"] if m["id"] == sent["id"])
    assert isinstance(stored.get("seq"), int) and stored["seq"] >= 1
    assert "bob [tag]" not in (cleaned["participants"].get("mallory") or {}).get("aliases", [])


def test_held_mail_expires_after_configured_days(tmp_path, monkeypatch):
    d = tmp_path / "mb"
    alice = LocalMCP(d, "alice")
    held, err = call(alice, "send_message", {"to": "ghost", "body": "old hold"})
    assert not err and held["held"] is True
    path = d / "state.json"
    state = json.loads(path.read_text())
    old = (datetime.now(UTC) - timedelta(days=3)).isoformat(timespec="seconds").replace("+00:00", "Z")
    state["messages"][0]["created"] = old
    path.write_text(json.dumps(state))
    os.chmod(path, 0o600)
    monkeypatch.setenv("FIREFLY_NEXUS_HELD_TTL_DAYS", "2")
    assert held_ttl_days() == 2
    # Expiry also waits out the one-hour grace period.
    bob = LocalMCP(d, "bob")
    call(bob, "update_profile", {"role": "peer"})
    state = json.loads(path.read_text())
    assert all(m.get("id") != held["id"] for m in state["messages"])
    again, err = call(alice, "send_message", {"to": "ghost-2", "body": "new hold"})
    assert not err and again["held"] is True
