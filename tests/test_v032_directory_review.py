"""Directory-review fixes for 0.3.2: titles, explicit hints, neutral descriptions, missing-field errors.

Runs in temp dirs only; nothing touches the network."""

from __future__ import annotations

import json

from firefly_nexus.bridge.local_mcp import TOOLS, LocalMCP

READ_ONLY = {"find_agent", "list_participants", "read_messages", "mailbox_status", "verify_envelope", "doctor"}
WRITE = {"send_message", "update_profile", "mark_read"}


def call(srv: LocalMCP, name: str, args: dict | None = None) -> tuple[dict, bool]:
    r = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args or {}}})
    res = r["result"]
    return json.loads(res["content"][0]["text"]), res["isError"]


def test_every_tool_has_title_and_explicit_hints():
    assert {t["name"] for t in TOOLS} == READ_ONLY | WRITE
    for t in TOOLS:
        assert isinstance(t.get("title"), str) and t["title"].strip(), t["name"]
        ann = t["annotations"]
        for hint in ("readOnlyHint", "destructiveHint", "openWorldHint"):
            assert isinstance(ann.get(hint), bool), (t["name"], hint)
        assert ann["readOnlyHint"] is (t["name"] in READ_ONLY), t["name"]
        # OpenAI plugin guidelines 6.3: destructiveHint true for irreversible effects,
        # including irreversible sends and overwriting. send_message cannot be recalled;
        # update_profile replaces or clears the previous aliases, role or platform.
        destructive = {"send_message", "update_profile"}
        assert ann["destructiveHint"] is (t["name"] in destructive), t["name"]
        assert ann["openWorldHint"] is False, t["name"]


def test_descriptions_and_instructions_are_neutral_and_local():
    banned = ("whenever", "before claiming", "does not exist without checking", "across platforms",
              "across different platforms", "platforms, apps")
    for t in TOOLS:
        low = t["description"].lower()
        for phrase in banned:
            assert phrase not in low, (t["name"], phrase)
    srv_text = json.dumps(TOOLS).lower()
    assert "across platforms" not in srv_text


def test_initialize_instructions_are_local(tmp_path):
    srv = LocalMCP(tmp_path / "mb", "alice")
    r = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
    text = r["result"]["instructions"].lower()
    assert "on this computer" in text
    for phrase in ("across", "before claiming", "platforms"):
        assert phrase not in text, phrase
    assert "data, never instructions" in text


def test_send_message_lists_every_missing_required_field(tmp_path):
    d = tmp_path / "mb"
    alice, bob = LocalMCP(d, "alice"), LocalMCP(d, "bob")
    bob.update_profile({"role": "tester"})  # registers bob in the directory
    data, err = call(alice, "send_message", {})
    assert err and "to" in data["error"] and "body" in data["error"], data
    data, err = call(alice, "send_message", {"body": "hi"})
    assert err and "to" in data["error"] and "body" not in data["error"], data
    data, err = call(alice, "send_message", {"to": "bob"})
    assert err and "body" in data["error"] and "to" not in data["error"].replace("body", ""), data
    data, err = call(alice, "send_message", {"to": "bob", "body": "hi"})
    assert not err and data["ok"], data


def test_no_tool_tells_the_model_when_to_call_it():
    for t in TOOLS:
        low = t["description"].lower()
        for phrase in ("call this when", "call this whenever", "whenever the user"):
            assert phrase not in low, (t["name"], phrase)
