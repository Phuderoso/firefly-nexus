"""Round-2 mailbox review: colliding stored aliases, stable unread cursor, quotas, doctor, legacy names."""

from __future__ import annotations

import json
import os

import pytest

from firefly_nexus.engine.local_mcp import MAX_HELD_PER_SENDER, MAX_READ, LocalMCP


def call(srv: LocalMCP, name: str, args: dict | None = None) -> tuple[dict, bool]:
    r = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args or {}}})
    res = r["result"]
    return json.loads(res["content"][0]["text"]), res["isError"]


def test_n1_preupgrade_colliding_alias_cannot_read_or_mark(tmp_path):
    d = tmp_path / "mb"
    alice, bob = LocalMCP(d, "alice"), LocalMCP(d, "bob")
    call(bob, "update_profile", {"role": "peer"})
    sent, _ = call(alice, "send_message", {"to": "bob", "body": "private for bob"})
    path = d / "state.json"
    state = json.loads(path.read_text())
    state["participants"]["mallory"] = {"aliases": ["bob [tag]"], "role": "x"}
    path.write_text(json.dumps(state))
    os.chmod(path, 0o600)
    mallory = LocalMCP(d, "mallory")
    stolen, _ = call(mallory, "read_messages", {"include_read": True})
    assert all(m.get("id") != sent["id"] for m in stolen["messages"])
    _marked, mark_err = call(mallory, "mark_read", {"id": sent["id"]})
    assert mark_err
    assert call(bob, "mailbox_status")[0]["unread"] == 1
    cleaned = json.loads(path.read_text())
    assert "bob [tag]" not in (cleaned["participants"].get("mallory") or {}).get("aliases", [])


def test_n3_unread_paging_survives_mark_read(tmp_path):
    d = tmp_path / "mb"
    alice, bob = LocalMCP(d, "alice"), LocalMCP(d, "bob")
    call(bob, "update_profile", {"role": "peer"})
    ids = [call(alice, "send_message", {"to": "bob", "body": f"n{i}"})[0]["id"] for i in range(25)]
    first, err = call(bob, "read_messages", {"since": 0, "limit": 10})
    assert not err
    first_ids = [m["id"] for m in first["messages"]]
    assert first_ids == ids[:10]
    for mid in first_ids:
        assert not call(bob, "mark_read", {"id": mid})[1]
    second, err = call(bob, "read_messages", {"since": first["next_since"], "limit": 10})
    assert not err
    second_ids = [m["id"] for m in second["messages"]]
    assert second_ids == ids[10:20]
    third, err = call(bob, "read_messages", {"since": second["next_since"], "limit": 10})
    assert not err
    third_ids = [m["id"] for m in third["messages"]]
    assert third_ids == ids[20:]
    collected = first_ids + second_ids + third_ids
    assert collected == ids
    assert len(collected) == len(set(collected))


def test_n2_per_sender_held_quota_is_twenty(tmp_path):
    assert MAX_HELD_PER_SENDER == 20
    d = tmp_path / "mb"
    alice = LocalMCP(d, "alice")
    for i in range(MAX_HELD_PER_SENDER):
        held, err = call(alice, "send_message", {"to": f"ghost-{i:02d}", "body": f"held {i}"})
        assert not err and held["held"] is True
    over, err = call(alice, "send_message", {"to": "ghost-xx", "body": "too many"})
    assert err and "quota" in over["error"]


def test_n4_doctor_reports_rejected_operators_file(tmp_path):
    d = tmp_path / "mb"
    alice = LocalMCP(d, "alice")
    call(alice, "update_profile", {"role": "peer"})
    path = d / "operators.json"
    path.write_text("{not json", encoding="utf-8")
    os.chmod(path, 0o600)
    report, err = call(LocalMCP(d, "alice"), "doctor")
    assert not err
    assert report["operators"]["status"] == "parse"
    assert report["operators"]["loaded"] is False


@pytest.mark.skipif(os.name != "posix", reason="POSIX mode bits")
def test_n4_doctor_reports_open_operators_mode(tmp_path):
    d = tmp_path / "mb"
    LocalMCP(d, "alice")
    path = d / "operators.json"
    path.write_text(json.dumps({"coordinator": "coordinator"}) + "\n", encoding="utf-8")
    os.chmod(path, 0o644)
    report, _ = call(LocalMCP(d, "alice"), "doctor")
    assert report["operators"]["status"] == "mode"


def test_n5_existing_leading_dot_agent_starts(tmp_path):
    d = tmp_path / "mb"
    srv = LocalMCP(d, ".oldname")
    assert srv.agent == ".oldname"
    data, err = call(srv, "update_profile", {"role": "legacy"})
    assert not err and data["ok"] is True
    inbox, err = call(srv, "read_messages")
    assert not err and inbox["agent"] == ".oldname"


def test_n7_default_page_is_newest_twenty(tmp_path):
    d = tmp_path / "mb"
    alice, bob = LocalMCP(d, "alice"), LocalMCP(d, "bob")
    call(bob, "update_profile", {"role": "peer"})
    ids = [call(alice, "send_message", {"to": "bob", "body": f"n{i}"})[0]["id"] for i in range(MAX_READ + 3)]
    page, err = call(bob, "read_messages", {"include_read": True})
    assert not err
    assert [m["id"] for m in page["messages"]] == ids[-MAX_READ:]
    assert page["truncated"] is True
    older, err = call(bob, "read_messages", {"include_read": True, "before": page["next_before"]})
    assert not err
    assert [m["id"] for m in older["messages"]] == ids[:-MAX_READ]
