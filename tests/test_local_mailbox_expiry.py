"""Held-mail expiry notices, clock safety, TTL clamp, stored TTL, and apelidos fallback."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta

from firefly_nexus.engine.local_mcp import (
    HELD_TTL_MAX_SECONDS,
    HELD_TTL_MIN_SECONDS,
    LocalMCP,
    held_ttl_seconds,
)


def call(srv: LocalMCP, name: str, args: dict | None = None) -> tuple[dict, bool]:
    r = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args or {}}})
    res = r["result"]
    return json.loads(res["content"][0]["text"]), res["isError"]


def _age_message(directory, msg_id: str, *, days: float = 0, future: bool = False) -> None:
    path = directory / "state.json"
    state = json.loads(path.read_text())
    stamp = datetime.now(UTC) + (timedelta(days=2) if future else -timedelta(days=days))
    for msg in state["messages"]:
        if msg.get("id") == msg_id:
            msg["created"] = stamp.isoformat(timespec="seconds").replace("+00:00", "Z")
            if msg.get("held_ttl_seconds"):
                expires = stamp + timedelta(seconds=int(msg["held_ttl_seconds"]))
                msg["expires_at"] = expires.isoformat(timespec="seconds").replace("+00:00", "Z")
    path.write_text(json.dumps(state))
    os.chmod(path, 0o600)


def test_held_receipt_includes_ttl_and_expiry_and_sender_is_notified(tmp_path):
    d = tmp_path / "mb"
    alice = LocalMCP(d, "alice")
    held, err = call(alice, "send_message", {"to": "ghost", "body": "please hold"})
    assert not err and held["held"] is True
    assert held["held_ttl_seconds"] == held_ttl_seconds()
    assert isinstance(held.get("expires_at"), str) and held["expires_at"].endswith("Z")
    _age_message(d, held["id"], days=4)
    inbox, err = call(LocalMCP(d, "alice"), "read_messages", {"include_read": True})
    assert not err
    notices = inbox.get("held_expired") or []
    assert any(n.get("id") == held["id"] and n.get("type") == "held_expired" for n in notices)
    state = json.loads((d / "state.json").read_text())
    assert all(m.get("id") != held["id"] for m in state["messages"])


def test_future_timestamp_is_not_expired(tmp_path):
    d = tmp_path / "mb"
    alice = LocalMCP(d, "alice")
    held, _ = call(alice, "send_message", {"to": "ghost", "body": "future stamp"})
    _age_message(d, held["id"], future=True)
    LocalMCP(d, "alice").store.snapshot()
    # Force a save cycle through a read.
    call(LocalMCP(d, "alice"), "read_messages")
    state = json.loads((d / "state.json").read_text())
    assert any(m.get("id") == held["id"] for m in state["messages"])


def test_ttl_is_clamped_and_huge_values_do_not_overflow(monkeypatch):
    monkeypatch.setenv("FIREFLY_NEXUS_HELD_TTL_DAYS", "0")
    assert held_ttl_seconds() == HELD_TTL_MIN_SECONDS
    monkeypatch.setenv("FIREFLY_NEXUS_HELD_TTL_DAYS", "999999999")
    assert held_ttl_seconds() == HELD_TTL_MAX_SECONDS
    monkeypatch.setenv("FIREFLY_NEXUS_HELD_TTL_DAYS", str(10**20))
    assert held_ttl_seconds() == HELD_TTL_MAX_SECONDS


def test_held_message_keeps_ttl_from_hold_time(tmp_path, monkeypatch):
    d = tmp_path / "mb"
    monkeypatch.setenv("FIREFLY_NEXUS_HELD_TTL_DAYS", "2")
    alice = LocalMCP(d, "alice")
    held, _ = call(alice, "send_message", {"to": "ghost", "body": "stored ttl"})
    state = json.loads((d / "state.json").read_text())
    stored = next(m for m in state["messages"] if m["id"] == held["id"])
    assert stored["held_ttl_seconds"] == 2 * 86400
    monkeypatch.setenv("FIREFLY_NEXUS_HELD_TTL_DAYS", "7")
    _age_message(d, held["id"], days=4)
    call(LocalMCP(d, "alice"), "read_messages")
    state = json.loads((d / "state.json").read_text())
    assert all(m.get("id") != held["id"] for m in state["messages"])


def test_empty_aliases_falls_back_to_apelidos(tmp_path):
    d = tmp_path / "mb"
    bob = LocalMCP(d, "bob")
    call(bob, "update_profile", {"role": "peer"})
    path = d / "state.json"
    state = json.loads(path.read_text())
    state["participants"]["bob"]["aliases"] = []
    state["participants"]["bob"]["apelidos"] = ["Reviewer"]
    path.write_text(json.dumps(state))
    os.chmod(path, 0o600)
    LocalMCP(d, "bob")
    cleaned = json.loads(path.read_text())
    assert cleaned["participants"]["bob"].get("aliases") == ["Reviewer"]
    alice = LocalMCP(d, "alice")
    sent, err = call(alice, "send_message", {"to": "Reviewer", "body": "via apelidos"})
    assert not err and sent["to"] == "bob" and "held" not in sent
