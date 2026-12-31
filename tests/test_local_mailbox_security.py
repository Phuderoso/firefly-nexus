"""Security regressions for the shared local mailbox (PR review blockers and follow-ups)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from firefly_nexus.engine.local_mcp import MAX_HELD_PER_SENDER, LocalMCP


def call(srv: LocalMCP, name: str, args: dict | None = None) -> tuple[dict, bool]:
    r = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args or {}}})
    res = r["result"]
    return json.loads(res["content"][0]["text"]), res["isError"]


def _write_operators(directory: Path, coordinator: str, *, mode: int = 0o600) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "operators.json"
    path.write_text(json.dumps({"coordinator": coordinator, "operators": [coordinator]}) + "\n", encoding="utf-8")
    os.chmod(path, mode)
    return path


def test_b1_alias_normalize_handle_cannot_read_or_mark_others_mail(tmp_path):
    d = tmp_path / "mb"
    alice, bob, mallory = LocalMCP(d, "alice"), LocalMCP(d, "bob"), LocalMCP(d, "mallory")
    call(bob, "update_profile", {"role": "peer"})
    sent, _ = call(alice, "send_message", {"to": "bob", "body": "private for bob"})
    data, err = call(mallory, "update_profile", {"aliases": ["bob [tag]"]})
    assert err and data["status"] == 409
    call(LocalMCP(d, "bob-x"), "update_profile", {"role": "peer"})
    data, err = call(mallory, "update_profile", {"aliases": ["bob_x"]})
    assert err and data["status"] == 409
    stolen, _ = call(mallory, "read_messages")
    assert all(m.get("id") != sent["id"] for m in stolen["messages"])
    _marked, mark_err = call(mallory, "mark_read", {"id": sent["id"]})
    assert mark_err
    assert call(bob, "mailbox_status")[0]["unread"] == 1


def test_b2_alias_cannot_capture_held_mail_or_block_real_registration(tmp_path):
    d = tmp_path / "mb"
    alice, mallory = LocalMCP(d, "alice"), LocalMCP(d, "mallory")
    held, err = call(alice, "send_message", {"to": "bob", "body": "held for bob"})
    assert not err and held["held"] is True
    data, err = call(mallory, "update_profile", {"aliases": ["bob"]})
    assert err and data["status"] == 409
    stolen, _ = call(mallory, "read_messages")
    assert all(m.get("id") != held["id"] for m in stolen["messages"])
    bob = LocalMCP(d, "bob")
    profile, err = call(bob, "update_profile", {"role": "peer"})
    assert not err and profile["ok"] is True
    inbox, _ = call(bob, "read_messages")
    assert any(m.get("id") == held["id"] for m in inbox["messages"])
    # Declared name stays bob even if a stale alias exists in state.
    path = d / "state.json"
    state = json.loads(path.read_text())
    state["participants"]["mallory"] = {"aliases": ["bob"], "role": "x"}
    path.write_text(json.dumps(state))
    again, _ = call(LocalMCP(d, "bob"), "read_messages", {"include_read": True})
    assert any(m.get("id") == held["id"] for m in again["messages"])


def test_i1_env_coordinator_does_not_grant_read_as(tmp_path, monkeypatch):
    d = tmp_path / "mb"
    alice, bob = LocalMCP(d, "alice"), LocalMCP(d, "bob")
    call(bob, "update_profile", {"role": "peer"})
    call(alice, "send_message", {"to": "bob", "body": "secret"})
    monkeypatch.setenv("FIREFLY_NEXUS_COORDINATOR", "carol")
    carol = LocalMCP(d, "carol")
    data, err = call(carol, "read_messages", {"as": "bob"})
    assert err and "own mailbox" in data["error"]


def test_i1_operators_file_loaded_once_at_start(tmp_path):
    d = tmp_path / "mb"
    _write_operators(d, "coordinator")
    alice, bob, coordinator = LocalMCP(d, "alice"), LocalMCP(d, "bob"), LocalMCP(d, "coordinator")
    call(bob, "update_profile", {"role": "peer"})
    sent, _ = call(alice, "send_message", {"to": "bob", "body": "for bob"})
    seen, err = call(coordinator, "read_messages", {"as": "bob"})
    assert not err and any(m.get("id") == sent["id"] for m in seen["messages"])


def test_i2_operators_file_mode_and_symlink_are_rejected(tmp_path):
    d = tmp_path / "mb"
    path = _write_operators(d, "coordinator", mode=0o644)
    alice, bob = LocalMCP(d, "alice"), LocalMCP(d, "bob")
    call(bob, "update_profile", {"role": "peer"})
    call(alice, "send_message", {"to": "bob", "body": "secret"})
    coordinator = LocalMCP(d, "coordinator")
    _data, err = call(coordinator, "read_messages", {"as": "bob"})
    assert err
    os.chmod(path, 0o600)
    outside = tmp_path / "outside-operators.json"
    outside.write_text(path.read_text(), encoding="utf-8")
    os.chmod(outside, 0o600)
    path.unlink()
    path.symlink_to(outside)
    coordinator = LocalMCP(d, "coordinator")
    _data, err = call(coordinator, "read_messages", {"as": "bob"})
    assert err


def test_i2_profile_flags_do_not_grant_operator(tmp_path):
    d = tmp_path / "mb"
    alice, bob = LocalMCP(d, "alice"), LocalMCP(d, "bob")
    call(bob, "update_profile", {"role": "peer"})
    call(alice, "send_message", {"to": "bob", "body": "secret"})
    carol = LocalMCP(d, "carol")
    call(carol, "update_profile", {"role": "desk"})
    path = d / "state.json"
    state = json.loads(path.read_text())
    state["participants"]["carol"]["coordinator"] = True
    state["participants"]["carol"]["operator"] = True
    path.write_text(json.dumps(state))
    _data, err = call(LocalMCP(d, "carol"), "read_messages", {"as": "bob"})
    assert err


def test_i3_held_quota_does_not_evict_delivered_mail(tmp_path, monkeypatch):
    d = tmp_path / "mb"
    alice, bob = LocalMCP(d, "alice"), LocalMCP(d, "bob")
    call(bob, "update_profile", {"role": "peer"})
    delivered, _ = call(alice, "send_message", {"to": "bob", "body": "keep me"})
    monkeypatch.setattr("firefly_nexus.engine.local_mcp.MAX_HELD_PER_SENDER", 3)
    for i in range(3):
        held, err = call(alice, "send_message", {"to": f"ghost-{i}", "body": f"held {i}"})
        assert not err and held["held"] is True
    over, err = call(alice, "send_message", {"to": "ghost-x", "body": "too many"})
    assert err and "quota" in over["error"]
    inbox, _ = call(bob, "read_messages", {"include_read": True})
    assert any(m.get("id") == delivered["id"] for m in inbox["messages"])
    assert MAX_HELD_PER_SENDER >= 3


def test_m1_cursor_does_not_duplicate_default_page(tmp_path):
    d = tmp_path / "mb"
    alice, bob = LocalMCP(d, "alice"), LocalMCP(d, "bob")
    call(bob, "update_profile", {"role": "peer"})
    ids = [call(alice, "send_message", {"to": "bob", "body": f"m{i}"})[0]["id"] for i in range(25)]
    first, _ = call(bob, "read_messages", {"include_read": True, "since": 0})
    assert first["truncated"] is True
    rest, _ = call(bob, "read_messages", {"include_read": True, "since": first["next_since"]})
    first_ids = [m["id"] for m in first["messages"]]
    rest_ids = [m["id"] for m in rest["messages"]]
    assert not set(first_ids) & set(rest_ids)
    assert first_ids + rest_ids == ids


def test_m2_invalid_since_and_limit_are_errors(tmp_path):
    d = tmp_path / "mb"
    bob = LocalMCP(d, "bob")
    data, err = call(bob, "read_messages", {"since": -1})
    assert err and "since" in data["error"]
    data, err = call(bob, "read_messages", {"since": "nope"})
    assert err and "since" in data["error"]
    data, err = call(bob, "read_messages", {"limit": 0})
    assert err and "limit" in data["error"]
    data, err = call(bob, "list_participants", {"since": -3})
    assert err and "since" in data["error"]


def test_m3_m4_coordinator_inspect_does_not_mark_target_read(tmp_path):
    d = tmp_path / "mb"
    _write_operators(d, "coordinator")
    alice, bob, coordinator = LocalMCP(d, "alice"), LocalMCP(d, "bob"), LocalMCP(d, "coordinator")
    call(bob, "update_profile", {"role": "peer"})
    call(coordinator, "update_profile", {"role": "desk"})
    sent, _ = call(alice, "send_message", {"to": "bob", "body": "for bob"})
    assert not call(coordinator, "mark_read", {"id": sent["id"], "as": "bob"})[1]
    state = json.loads((d / "state.json").read_text())
    stored = next(m for m in state["messages"] if m["id"] == sent["id"])
    assert "coordinator" in stored.get("read_by", [])
    assert "bob" not in stored.get("read_by", [])
    assert stored.get("read") is not True
    inbox, _ = call(bob, "read_messages")
    assert any(m.get("id") == sent["id"] and m.get("read") is False for m in inbox["messages"])
    assert call(bob, "mailbox_status")[0]["unread"] == 1


def test_m5_path_like_held_names_are_rejected(tmp_path):
    d = tmp_path / "mb"
    alice = LocalMCP(d, "alice")
    for name in (".", "..", "foo..bar", "../bob"):
        _data, err = call(alice, "send_message", {"to": name, "body": "no"})
        assert err, name


@pytest.mark.skipif(os.name != "posix", reason="POSIX mode bits")
def test_i2_operators_file_must_be_owner_only(tmp_path):
    d = tmp_path / "mb"
    _write_operators(d, "coordinator", mode=0o640)
    LocalMCP(d, "alice")
    coordinator = LocalMCP(d, "coordinator")
    assert coordinator._is_operator() is False
