"""CLI JSON surface and dispatch helpers for wake adapters."""

from __future__ import annotations

import json
from pathlib import Path

from firefly_nexus.bridge.hello import hello
from firefly_nexus.cli import main
from firefly_nexus.wake.constants import FIXED_NUDGE
from firefly_nexus.wake.crypto import sign, verify
from firefly_nexus.wake.detect import detect
from firefly_nexus.wake.events import build_event, encode_event


def test_fixed_nudge_has_no_placeholders():
    assert "read_messages" in FIXED_NUDGE
    assert "{" not in FIXED_NUDGE
    assert "msg" not in FIXED_NUDGE.lower()


def test_signature_covers_body_and_rejects_tamper():
    secret = b"a" * 32
    body = encode_event(build_event(msg_id="m", sender="a", recipient="b", created="t", dry_run=True))
    header = sign(secret, body, timestamp=1_800_000_000)
    assert verify(secret, header, body, now=1_800_000_000)
    assert not verify(secret, header, body + b" ", now=1_800_000_000)


def test_detect_json_cli(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    rc = main(["wake", "detect", "--json", "--home", str(home)])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert "clients" in payload
    assert "unverified" in payload


def test_setup_lists_every_participant(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    mailbox = home / ".firefly-nexus" / "local-mailbox"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(home))
    hello("alice", directory=str(mailbox))
    hello("bob", directory=str(mailbox))
    rc = main(["wake", "setup", "--json", "--yes", "--home", str(home), "--dir", str(mailbox), "--timeout", "0.3"])
    payload = json.loads(capsys.readouterr().out)
    names = {item["name"] for item in payload["participants"]}
    assert names == {"alice", "bob"}
    assert rc in (0, 1)
    assert all(item["wake"] in {"ok", "queued_passive", "wake_failed"} for item in payload["participants"])
    assert payload["ok"] is False


def test_webhook_url_blocks_metadata():
    from firefly_nexus.bridge.webhook import WebhookUrlError, validate_webhook_url
    import pytest

    with pytest.raises(WebhookUrlError):
        validate_webhook_url("https://169.254.169.254/latest")
    with pytest.raises(WebhookUrlError):
        validate_webhook_url("http://example.com/hook")


def test_jsonc_and_bom_config_are_readable(tmp_path):
    home = tmp_path / "home"
    cursor = home / ".cursor"
    cursor.mkdir(parents=True)
    text = "\ufeff{\n  // comment\n  \"mcpServers\": {\"nexus\": {\"command\": \"firefly-nexus\"},},\n}\n"
    (cursor / "mcp.json").write_text(text, encoding="utf-8")
    report = detect(home=home)
    cursor_row = next(item for item in report["clients"] if item["client_id"] == "cursor")
    assert cursor_row["readable"] is True
    assert cursor_row["bom"] is True
