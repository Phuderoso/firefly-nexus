"""Held-mail expiry notices, clock safety, TTL clamp, stored TTL, and apelidos fallback."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import pytest

from firefly_nexus.engine import cli
from firefly_nexus.engine.hello import ack_shown_notices
from firefly_nexus.engine.hello import inbox as hello_inbox
from firefly_nexus.engine.local_mcp import (
    HELD_TTL_DEFAULT_SECONDS,
    HELD_TTL_MAX_SECONDS,
    HELD_TTL_MIN_SECONDS,
    MAX_NOTICES_PER_SENDER,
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


def _expire_held_for(directory, sender: str = "alice") -> dict:
    srv = LocalMCP(directory, sender)
    held, err = call(srv, "send_message", {"to": "ghost", "body": "please hold"})
    assert not err and held["held"] is True
    _age_message(directory, held["id"], days=4)
    LocalMCP(directory, sender).store.snapshot()
    return held


def test_text_inbox_prints_held_expired_notice_then_consumes_it(tmp_path, capsys):
    d = tmp_path / "mb"
    held = _expire_held_for(d)
    rc = cli.main(["inbox", "--as", "alice", "--dir", str(d), "--all"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "Notices:" in out
    assert "held_expired" in out
    assert "recipient=ghost" in out
    assert held["id"] in out
    assert "expired_at=" in out
    state = json.loads((d / "state.json").read_text())
    assert not any(
        isinstance(n, dict) and n.get("id") == held["id"] and n.get("type") == "held_expired"
        for n in state.get("notices") or []
    )


def test_unshown_held_expired_notice_stays_available(tmp_path):
    d = tmp_path / "mb"
    held = _expire_held_for(d)
    peeked = hello_inbox("alice", directory=str(d), include_read=True)
    assert any(n.get("id") == held["id"] for n in peeked.get("held_expired") or [])
    state = json.loads((d / "state.json").read_text())
    assert any(
        isinstance(n, dict) and n.get("id") == held["id"] and n.get("type") == "held_expired"
        for n in state.get("notices") or []
    )
    again, err = call(LocalMCP(d, "alice"), "read_messages", {"include_read": True})
    assert not err
    assert any(n.get("id") == held["id"] for n in again.get("held_expired") or [])


def test_public_text_inbox_prints_notice(tmp_path, capsys):
    d = tmp_path / "mb"
    held = _expire_held_for(d)
    rc = cli.main(["inbox", "--as", "alice", "--dir", str(d), "--from", "nobody", "--all"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "Notices:" in out and held["id"] in out and "recipient=ghost" in out


def test_unread_notices_expire_and_are_capped(tmp_path, capsys):
    d = tmp_path / "mb"
    call(LocalMCP(d, "alice"), "update_profile", {"role": "peer"})
    path = d / "state.json"
    state = json.loads(path.read_text())
    old = (datetime.now(UTC) - timedelta(days=8)).isoformat(timespec="seconds").replace("+00:00", "Z")
    fresh = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    notices = [{
        "type": "held_expired",
        "id": "m-old",
        "to": "ghost",
        "from": "alice",
        "expires_at": old,
        "created": old,
    }]
    for i in range(MAX_NOTICES_PER_SENDER + 1):
        notices.append({
            "type": "held_expired",
            "id": "m-n" + str(i),
            "to": "ghost",
            "from": "alice",
            "expires_at": fresh,
            "created": fresh,
        })
    state["notices"] = notices
    path.write_text(json.dumps(state))
    os.chmod(path, 0o600)
    call(LocalMCP(d, "alice"), "read_messages", {"include_read": True})
    err = capsys.readouterr().err
    kept = json.loads(path.read_text()).get("notices") or []
    ids = [n.get("id") for n in kept if isinstance(n, dict)]
    assert "m-old" not in ids
    assert len(ids) == MAX_NOTICES_PER_SENDER
    assert "m-n0" not in ids
    assert "dropped expired notice" in err
    assert "dropped oldest notice" in err


def test_legacy_held_mail_uses_default_ttl_not_process_env(tmp_path, monkeypatch):
    d = tmp_path / "mb"
    alice = LocalMCP(d, "alice")
    held, _ = call(alice, "send_message", {"to": "ghost", "body": "legacy"})
    path = d / "state.json"
    state = json.loads(path.read_text())
    for msg in state["messages"]:
        if msg.get("id") == held["id"]:
            msg.pop("held_ttl_seconds", None)
            msg.pop("expires_at", None)
    path.write_text(json.dumps(state))
    os.chmod(path, 0o600)
    monkeypatch.setenv("FIREFLY_NEXUS_HELD_TTL_DAYS", "7")
    _age_message(d, held["id"], days=4)
    call(LocalMCP(d, "alice"), "read_messages")
    state = json.loads(path.read_text())
    assert all(m.get("id") != held["id"] for m in state["messages"])
    assert HELD_TTL_DEFAULT_SECONDS == 2 * 86400


def test_duplicate_held_receipt_includes_ttl_and_expiry(tmp_path):
    d = tmp_path / "mb"
    alice = LocalMCP(d, "alice")
    first, err = call(alice, "send_message", {"to": "ghost", "body": "hold once", "client_id": "dup-1"})
    assert not err and first["held"] is True
    dup, err = call(alice, "send_message", {"to": "ghost", "body": "hold once", "client_id": "dup-1"})
    assert not err and dup.get("duplicate") is True and dup.get("held") is True
    assert dup["held_ttl_seconds"] == first["held_ttl_seconds"]
    assert dup["expires_at"] == first["expires_at"]


def _notice_ids(directory) -> list[str]:
    state = json.loads((directory / "state.json").read_text())
    return [
        str(n.get("id"))
        for n in state.get("notices") or []
        if isinstance(n, dict) and n.get("type") == "held_expired"
    ]


def _run_inbox(directory, extra: list[str], *, stdout) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "firefly_nexus", "inbox", "--as", "alice", "--dir", str(directory), "--all", *extra],
        stdout=stdout,
        stderr=subprocess.PIPE,
        timeout=20,
        check=False,
    )


def test_closed_pipe_does_not_consume_held_expired_notice(tmp_path):
    d = tmp_path / "mb"
    held = _expire_held_for(d)
    proc = subprocess.Popen(
        [sys.executable, "-m", "firefly_nexus", "inbox", "--as", "alice", "--dir", str(d), "--all"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdout is not None
    proc.stdout.close()
    proc.wait(timeout=20)
    assert held["id"] in _notice_ids(d)


def test_closed_pipe_json_inbox_does_not_consume_notice(tmp_path):
    d = tmp_path / "mb"
    held = _expire_held_for(d)
    proc = subprocess.Popen(
        [sys.executable, "-m", "firefly_nexus", "inbox", "--as", "alice", "--dir", str(d), "--all", "--json"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdout is not None
    proc.stdout.close()
    proc.wait(timeout=20)
    assert held["id"] in _notice_ids(d)


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="needs /dev/full")
def test_full_stdout_does_not_consume_held_expired_notice(tmp_path):
    d = tmp_path / "mb"
    held = _expire_held_for(d)
    with open("/dev/full", "wb") as full:
        text = _run_inbox(d, [], stdout=full)
    assert text.returncode != 0
    assert held["id"] in _notice_ids(d)
    with open("/dev/full", "wb") as full:
        json_out = _run_inbox(d, ["--json"], stdout=full)
    assert json_out.returncode != 0
    assert held["id"] in _notice_ids(d)


def test_notice_arriving_between_peek_and_ack_survives(tmp_path):
    d = tmp_path / "mb"
    held = _expire_held_for(d)
    peeked = hello_inbox("alice", directory=str(d), include_read=True)
    shown = peeked.get("held_expired") or []
    assert any(n.get("id") == held["id"] for n in shown)
    path = d / "state.json"
    state = json.loads(path.read_text())
    state.setdefault("notices", []).append({
        "type": "held_expired",
        "id": "m-later",
        "to": "ghost",
        "from": "alice",
        "expires_at": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "created": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
    })
    path.write_text(json.dumps(state))
    os.chmod(path, 0o600)
    ack_shown_notices("alice", peeked, directory=str(d))
    ids = _notice_ids(d)
    assert held["id"] not in ids
    assert "m-later" in ids


def test_ack_notices_true_only_acks_returned_ids(tmp_path):
    d = tmp_path / "mb"
    held = _expire_held_for(d)
    path = d / "state.json"
    state = json.loads(path.read_text())
    state.setdefault("notices", []).append({
        "type": "held_expired",
        "id": "m-other",
        "to": "ghost",
        "from": "alice",
        "expires_at": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "created": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
    })
    path.write_text(json.dumps(state))
    os.chmod(path, 0o600)
    inbox, err = call(LocalMCP(d, "alice"), "read_messages", {"include_read": True, "ack_notices": True})
    assert not err
    returned = {n.get("id") for n in inbox.get("held_expired") or []}
    assert held["id"] in returned and "m-other" in returned
    assert held["id"] not in _notice_ids(d)
    assert "m-other" not in _notice_ids(d)
