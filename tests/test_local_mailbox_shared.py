"""Shared local mailbox: held unknown recipients, per-reader state, coordinator view, no silent truncation."""

from __future__ import annotations

import json
import os
from pathlib import Path

from firefly_nexus.engine.local_mcp import HELD_HINT, MAX_READ, LocalMCP


def call(srv: LocalMCP, name: str, args: dict | None = None) -> tuple[dict, bool]:
    r = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args or {}}})
    res = r["result"]
    return json.loads(res["content"][0]["text"]), res["isError"]


def _write_operators(directory: Path, coordinator: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "operators.json"
    path.write_text(json.dumps({"coordinator": coordinator, "operators": [coordinator]}) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)


def test_unknown_recipient_is_held_not_rejected(tmp_path):
    d = tmp_path / "mb"
    alice = LocalMCP(d, "alice")
    data, err = call(alice, "send_message", {"to": "nobody", "body": "please read later"})
    assert not err
    assert data["ok"] is True and data["held"] is True and data["recipient_unresolved"] is True
    assert data["to"] == "nobody"
    assert data["hint"] == HELD_HINT
    assert "error" not in data
    state = json.loads((d / "state.json").read_text())
    stored = state["messages"][0]
    assert stored["from"] == "alice" and stored["to"] == "nobody" and stored["recipient_unresolved"] is True
    env = json.loads(stored["envelope"])
    assert env["to"] == "nobody"


def test_held_message_visible_after_recipient_registers(tmp_path):
    d = tmp_path / "mb"
    alice = LocalMCP(d, "alice")
    sent, err = call(alice, "send_message", {"to": "bob", "body": "hello future bob"})
    assert not err and sent["held"] is True
    bob = LocalMCP(d, "bob")
    call(bob, "update_profile", {"role": "reviewer"})
    inbox, err = call(bob, "read_messages")
    assert not err
    assert any(m.get("id") == sent["id"] and m.get("body") == "hello future bob" for m in inbox["messages"])
    state = json.loads((d / "state.json").read_text())
    stored = next(m for m in state["messages"] if m["id"] == sent["id"])
    env = json.loads(stored["envelope"])
    assert stored["to"] == "bob" and env["to"] == "bob"
    assert any(e.get("type") == "recipient_available" and e.get("id") == sent["id"] for e in state.get("events") or [])


def test_held_message_matches_alias_after_register(tmp_path):
    d = tmp_path / "mb"
    alice = LocalMCP(d, "alice")
    sent, err = call(alice, "send_message", {"to": "Reviewer", "body": "alias hold"})
    assert not err and sent["held"] is True
    bob = LocalMCP(d, "bob")
    call(bob, "update_profile", {"aliases": ["Reviewer"], "role": "reviews"})
    inbox, _ = call(bob, "read_messages")
    assert all(m.get("id") != sent["id"] for m in inbox["messages"])
    reviewer = LocalMCP(d, "Reviewer")
    call(reviewer, "update_profile", {"role": "reviews"})
    claimed, _ = call(reviewer, "read_messages")
    assert any(m.get("id") == sent["id"] for m in claimed["messages"])


def test_coordinator_sees_unresolved_other_agent_does_not(tmp_path):
    d = tmp_path / "mb"
    _write_operators(d, "coordinator")
    alice = LocalMCP(d, "alice")
    coordinator = LocalMCP(d, "coordinator")
    bob = LocalMCP(d, "bob")
    call(bob, "update_profile", {"role": "peer"})
    call(coordinator, "update_profile", {"role": "local operator desk"})
    held, err = call(alice, "send_message", {"to": "future-agent", "body": "held for later"})
    assert not err and held["held"] is True
    other, _ = call(bob, "read_messages")
    assert all(m.get("id") != held["id"] for m in other["messages"])
    seen, err = call(coordinator, "read_messages")
    assert not err
    assert any(m.get("id") == held["id"] and m.get("recipient_unresolved") is True for m in seen["messages"])
    assert call(coordinator, "mailbox_status")[0]["unread"] >= 1
    assert call(bob, "mailbox_status")[0]["unread"] == 0


def test_ordinary_agent_cannot_read_as_another(tmp_path):
    d = tmp_path / "mb"
    alice, bob = LocalMCP(d, "alice"), LocalMCP(d, "bob")
    call(bob, "update_profile", {"role": "peer"})
    call(alice, "send_message", {"to": "bob", "body": "secret to bob"})
    data, err = call(alice, "read_messages", {"as": "bob"})
    assert err and "own mailbox" in data["error"]
    data, err = call(alice, "mark_read", {"id": "m-missing", "as": "bob"})
    assert err


def test_coordinator_can_read_as_another_without_stealing_unread(tmp_path):
    d = tmp_path / "mb"
    _write_operators(d, "coordinator")
    alice, bob, coordinator = LocalMCP(d, "alice"), LocalMCP(d, "bob"), LocalMCP(d, "coordinator")
    call(bob, "update_profile", {"role": "peer"})
    call(coordinator, "update_profile", {"role": "desk"})
    sent, _ = call(alice, "send_message", {"to": "bob", "body": "for bob only"})
    default, _ = call(coordinator, "read_messages")
    assert all(m.get("id") != sent["id"] for m in default["messages"])
    as_bob, err = call(coordinator, "read_messages", {"as": "bob"})
    assert not err and any(m.get("id") == sent["id"] for m in as_bob["messages"])
    assert call(bob, "read_messages")[0]["total"] == 1


def test_mark_read_by_one_reader_does_not_affect_another(tmp_path):
    d = tmp_path / "mb"
    _write_operators(d, "coordinator")
    alice = LocalMCP(d, "alice")
    coordinator = LocalMCP(d, "coordinator")
    call(coordinator, "update_profile", {"role": "desk"})
    held, _ = call(alice, "send_message", {"to": "bob", "body": "wait for bob"})
    seen, _ = call(coordinator, "read_messages")
    assert any(m.get("id") == held["id"] for m in seen["messages"])
    assert not call(coordinator, "mark_read", {"id": held["id"]})[1]
    assert call(coordinator, "read_messages")[0]["total"] == 0
    bob = LocalMCP(d, "bob")
    call(bob, "update_profile", {"role": "peer"})
    inbox, _ = call(bob, "read_messages")
    assert any(m.get("id") == held["id"] and m.get("read") is False for m in inbox["messages"])
    assert not call(bob, "mark_read", {"id": held["id"]})[1]
    assert call(bob, "read_messages")[0]["total"] == 0


def test_legacy_read_flag_counts_for_original_to(tmp_path):
    d = tmp_path / "mb"
    alice, bob = LocalMCP(d, "alice"), LocalMCP(d, "bob")
    call(bob, "update_profile", {"role": "peer"})
    sent, _ = call(alice, "send_message", {"to": "bob", "body": "legacy"})
    path = d / "state.json"
    state = json.loads(path.read_text())
    msg = next(m for m in state["messages"] if m["id"] == sent["id"])
    msg["read"] = True
    msg.pop("read_by", None)
    path.write_text(json.dumps(state))
    os.chmod(path, 0o600)
    assert call(bob, "read_messages")[0]["total"] == 0
    assert call(bob, "read_messages", {"include_read": True})[0]["total"] == 1


def test_ambiguous_recipient_still_errors_with_candidates(tmp_path):
    d = tmp_path / "mb"
    seed = LocalMCP(d, "seed")
    call(seed, "update_profile", {"role": "seed"})
    path = d / "state.json"
    state = json.loads(path.read_text())
    state["participants"]["peer-x"] = {"role": "plans"}
    state["participants"]["peer_x"] = {"role": "plans"}
    path.write_text(json.dumps(state))
    data, err = call(LocalMCP(d, "alice"), "send_message", {"to": "peer x", "body": "hi"})
    assert err
    assert "ambiguous" in data["error"]
    assert "peer-x" in data["error"] and "peer_x" in data["error"]


def test_invalid_and_self_recipients_still_rejected(tmp_path):
    d = tmp_path / "mb"
    alice = LocalMCP(d, "alice")
    assert call(alice, "send_message", {"to": "x", "body": "no"})[1]
    assert call(alice, "send_message", {"to": "alice", "body": "no"})[1]
    assert call(alice, "send_message", {"to": "", "body": "no"})[1]


def test_read_messages_never_silently_truncates(tmp_path):
    d = tmp_path / "mb"
    alice, bob = LocalMCP(d, "alice"), LocalMCP(d, "bob")
    call(bob, "update_profile", {"role": "peer"})
    ids = []
    for i in range(MAX_READ + 5):
        sent, err = call(alice, "send_message", {"to": "bob", "body": f"msg-{i}"})
        assert not err
        ids.append(sent["id"])
    page, err = call(bob, "read_messages", {"include_read": True})
    assert not err
    assert page["total"] == MAX_READ + 5
    assert len(page["messages"]) == MAX_READ
    assert page["truncated"] is True
    assert "next_before" in page
    newest_ids = [m["id"] for m in page["messages"]]
    assert newest_ids == ids[-MAX_READ:]
    collected = []
    since = 0
    while True:
        chunk, err = call(bob, "read_messages", {"include_read": True, "since": since, "limit": MAX_READ})
        assert not err
        chunk_ids = [m["id"] for m in chunk["messages"]]
        assert not set(chunk_ids) & set(collected)
        collected.extend(chunk_ids)
        if not chunk.get("truncated"):
            break
        since = chunk["next_since"]
    assert collected == ids


def test_list_participants_sets_truncated_when_paged(tmp_path):
    d = tmp_path / "mb"
    for i in range(51):
        call(LocalMCP(d, f"agent-{i:02d}"), "update_profile", {"role": "peer"})
    listing, err = call(LocalMCP(d, "agent-00"), "list_participants")
    assert not err
    assert listing["total"] == 51
    assert listing["truncated"] is True
    assert listing["next_since"] == 50
    rest, _ = call(LocalMCP(d, "agent-00"), "list_participants", {"since": listing["next_since"]})
    assert rest["total"] == 51 and len(rest["participants"]) == 1
    assert "truncated" not in rest


def test_existing_registered_send_and_read_without_as(tmp_path):
    d = tmp_path / "mb"
    alice, bob = LocalMCP(d, "alice"), LocalMCP(d, "bob")
    call(bob, "update_profile", {"aliases": ["Reviewer"], "role": "reviews"})
    sent, err = call(alice, "send_message", {"to": "Reviewer", "body": "hi"})
    assert not err and sent["to"] == "bob" and "held" not in sent
    inbox, err = call(bob, "read_messages")
    assert not err and inbox["messages"][0]["body"] == "hi" and inbox["total"] == 1
