"""Guided setup result copy, Gemini unsupported line, and the test-hello send."""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from firefly_nexus.engine.hello import hello, inbox
from firefly_nexus.wake.constants import (
    DEFAULT_HOURLY_LIMIT,
    DEFAULT_PAIR_LIMIT_PER_HOUR,
)
from firefly_nexus.wake.gui import (
    _PAGE,
    WAKE_NOTE,
    build_setup_view,
    start_setup_server,
)


def test_setup_page_uses_the_real_wake_limits():
    assert DEFAULT_PAIR_LIMIT_PER_HOUR == 6
    assert DEFAULT_HOURLY_LIMIT == 30
    assert "Limited to 6 per hour per sender and 30 per hour in total." in _PAGE
    assert "Let your AI apps leave messages for each other on this Mac." in _PAGE
    assert "Connect" in _PAGE
    assert "Show me how" not in _PAGE
    assert "connected locally" not in _PAGE


def test_result_view_success_failure_gemini_and_single_wake_note():
    success = build_setup_view(
        {
            "configured": [
                {"client_id": "cursor", "participant": "cursor"},
                {"client_id": "claude-code", "participant": "claude-code"},
            ],
            "participants": [
                {"name": "cursor", "wake": "queued_passive"},
                {"name": "claude-code", "wake": "ok"},
            ],
        },
        [
            {"client_id": "cursor", "participant": "cursor"},
            {"client_id": "claude-code", "participant": "claude-code"},
        ],
    )
    assert success["heading"] == "All set"
    assert success["lines"][0]["text"] == "✓ cursor connected"
    assert success["lines"][1]["text"] == "✓ claude-code connected and replied"
    assert success["wake_note"] == WAKE_NOTE
    assert success["try_it"] is True
    assert success["connected"] == ["cursor", "claude-code"]
    joined = " ".join(line["text"] for line in success["lines"])
    assert joined.count("will not wake") == 0
    assert WAKE_NOTE.count("Apps don't wake up on their own.") == 1

    mixed = build_setup_view(
        {
            "configured": [{"client_id": "cursor", "participant": "cursor"}],
            "manual": [{"client_id": "gemini-app", "participant": "gemini", "steps": "manual"}],
            "participants": [
                {"name": "cursor", "wake": "queued_passive"},
                {"name": "opencode", "wake": "wake_failed", "reason": "no_round_trip_reply"},
            ],
        },
        [
            {"client_id": "cursor", "participant": "cursor"},
            {"client_id": "opencode", "participant": "opencode"},
            {"client_id": "gemini-app", "participant": "gemini"},
        ],
    )
    assert mixed["heading"] == "Some apps need attention"
    texts = [line["text"] for line in mixed["lines"]]
    assert "✓ cursor connected" in texts
    assert "✗ opencode couldn't connect: no_round_trip_reply" in texts
    assert "Gemini isn't supported yet." in texts
    assert mixed["try_it"] is False
    assert all("Show me how" not in text for text in texts)
    assert all("connected locally" not in text for text in texts)
    fail = next(line for line in mixed["lines"] if line["kind"] == "fail")
    assert fail["retry"] is True


def _request(url: str, *, headers: dict[str, str] | None = None, data: bytes | None = None) -> tuple[int, dict | str]:
    request = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            raw = response.read().decode("utf-8")
            try:
                return int(response.status), json.loads(raw)
            except ValueError:
                return int(response.status), raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            return int(exc.code), json.loads(raw)
        except ValueError:
            return int(exc.code), raw


def test_setup_hello_requires_token_and_sends_locally(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    mailbox = home / ".firefly-nexus" / "local-mailbox"
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(home))
    monkeypatch.setenv("HOME", str(home))
    hello("cursor", directory=str(mailbox))
    hello("claude-code", directory=str(mailbox))
    httpd, app = start_setup_server(home=home, directory=mailbox)
    app.last_connected = ["cursor", "claude-code"]
    try:
        base = f"http://127.0.0.1:{app.port}"
        code, payload = _request(base + "/api/hello", data=b"{}")
        assert code == 403
        code, payload = _request(
            base + "/api/hello",
            headers={
                "Host": "evil.example",
                "X-Nexus-Setup-Token": app.token,
                "Origin": f"http://127.0.0.1:{app.port}",
            },
            data=b"{}",
        )
        assert code == 403
        code, payload = _request(
            base + "/api/hello",
            headers={
                "X-Nexus-Setup-Token": app.token,
                "Origin": "http://evil.example",
            },
            data=b"{}",
        )
        assert code == 403
        code, payload = _request(
            base + "/api/hello",
            headers={
                "X-Nexus-Setup-Token": app.token,
                "Origin": f"http://127.0.0.1:{app.port}",
            },
            data=b"{}",
        )
        assert code == 200
        assert payload["ok"] is True
        assert payload["plain"] == "✓ cursor said hi to claude-code. Open claude-code to read it."
        messages = inbox("claude-code", directory=str(mailbox), include_read=True)
        assert any(item.get("from") == "cursor" and item.get("body") == "hi" for item in messages["messages"])
    finally:
        httpd.shutdown()
        httpd.server_close()
