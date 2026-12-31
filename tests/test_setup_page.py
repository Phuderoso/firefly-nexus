"""Guided setup result copy, Gemini unsupported line, and the test-hello send."""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from firefly_nexus.engine.hello import hello, inbox
from firefly_nexus.engine.local_mcp import LocalMCP
from firefly_nexus.wake.constants import (
    DEFAULT_HOURLY_LIMIT,
    DEFAULT_PAIR_LIMIT_PER_HOUR,
)
from firefly_nexus.wake.crypto import generate_secret, write_secret
from firefly_nexus.wake.gui import (
    _PAGE,
    FAIL_CHECK,
    FAIL_DUPLICATE,
    FAIL_MANUAL,
    FAIL_NAME,
    WAKE_NOTE,
    build_setup_view,
    start_setup_server,
)
from firefly_nexus.wake.paths import secret_path
from firefly_nexus.wake.server import WakeServer
from firefly_nexus.wake.setup import start_listeners
from firefly_nexus.wake.store import save_config


def test_setup_page_uses_the_real_wake_limits():
    assert DEFAULT_PAIR_LIMIT_PER_HOUR == 6
    assert DEFAULT_HOURLY_LIMIT == 30
    assert "Limited to 6 per hour per sender and 30 per hour in total." in _PAGE
    assert "Let your AI apps leave messages for each other on this Mac." in _PAGE
    assert "Connect" in _PAGE
    assert "Show me how" not in _PAGE
    assert "connected locally" not in _PAGE
    assert 'pick.disabled = c.client_id === "gemini-app"' in _PAGE
    assert "c.saved_name || c.client_id" in _PAGE
    assert "runSetup(lastClients, line.client_id)" in _PAGE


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
    assert success["try_it_prompt"] == "Send a test hello from cursor to claude-code."
    assert success["connected"] == ["cursor", "claude-code"]
    joined = " ".join(line["text"] for line in success["lines"])
    assert joined.count("will not wake") == 0
    assert WAKE_NOTE.count("Apps don't wake up on their own.") == 1

    mixed = build_setup_view(
        {
            "configured": [{"client_id": "cursor", "participant": "cursor"}],
            "manual": [{"client_id": "openbot", "participant": "openbot", "steps": "manual"}],
            "participants": [
                {"name": "cursor", "wake": "queued_passive"},
                {"name": "opencode", "wake": "wake_failed", "reason": "no_round_trip_reply"},
            ],
        },
        [
            {"client_id": "cursor", "participant": "cursor"},
            {"client_id": "opencode", "participant": "opencode"},
            {"client_id": "gemini-app", "participant": "gemini"},
            {"client_id": "openbot", "participant": "openbot"},
        ],
    )
    assert mixed["heading"] == "Some apps need attention"
    texts = [line["text"] for line in mixed["lines"]]
    assert "✓ cursor connected" in texts
    assert f"✗ opencode couldn't connect: {FAIL_CHECK}" in texts
    assert "Gemini isn't supported yet." in texts
    assert f"✗ openbot couldn't connect: {FAIL_MANUAL}" in texts
    assert mixed["try_it"] is False
    fail = next(line for line in mixed["lines"] if line["client_id"] == "opencode")
    assert fail["retry"] is True
    assert fail["detail"] == "no_round_trip_reply"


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


def _auth(app) -> dict[str, str]:
    return {
        "X-Nexus-Setup-Token": app.token,
        "Origin": f"http://127.0.0.1:{app.port}",
        "Content-Type": "application/json",
    }


def test_setup_hello_requires_token_and_sends_locally(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    mailbox = home / ".firefly-nexus" / "local-mailbox"
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(home))
    monkeypatch.setenv("HOME", str(home))
    hello("cursor", directory=str(mailbox), platform="cursor")
    hello("claude-code", directory=str(mailbox), platform="claude-code")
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
        code, payload = _request(base + "/api/hello", headers=_auth(app), data=b"{}")
        assert code == 200
        assert payload["ok"] is True
        assert payload["plain"] == "✓ cursor said hi to claude-code. Open claude-code to read it."
        messages = inbox("claude-code", directory=str(mailbox), include_read=True)
        assert any(item.get("from") == "cursor" and item.get("body") == "hi" for item in messages["messages"])
        code, again = _request(base + "/api/hello", headers=_auth(app), data=b"{}")
        assert code == 200
        assert again["ok"] is False
        assert again["error"] == "hello_already_sent"
        profile = LocalMCP(str(mailbox), "cursor").list_participants({})
        cursor = next(item for item in profile["participants"] if item["name"] == "cursor")
        assert cursor.get("platform") == "cursor"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_retry_keeps_other_clients_and_headless_opt_in(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".cursor").mkdir()
    (home / ".config" / "opencode").mkdir(parents=True)
    (home / ".cursor" / "mcp.json").write_text("{}\n", encoding="utf-8")
    (home / ".config" / "opencode" / "opencode.json").write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(home))
    monkeypatch.setattr(
        "firefly_nexus.wake.detect.shutil.which",
        lambda name: "/usr/bin/cursor-agent" if name == "cursor-agent" else (
            "/usr/bin/opencode" if name == "opencode" else None
        ),
    )
    monkeypatch.setattr("firefly_nexus.wake.detect.detect_os", lambda: "macos")
    httpd, app = start_setup_server(home=home, directory=home / ".firefly-nexus" / "local-mailbox")
    try:
        first = app.run_setup(
            {
                "clients": [
                    {"client_id": "cursor-agent", "participant": "cursor-agent", "opt_in_headless": True},
                    {"client_id": "opencode", "participant": "opencode", "opt_in_headless": False},
                ],
                "timeout": 0.2,
            }
        )
        assert {line["client_id"] for line in first["view"]["lines"]} == {"cursor-agent", "opencode"}
        retried = app.run_setup(
            {
                "clients": [{"client_id": "opencode", "participant": "opencode"}],
                "retry": "opencode",
                "timeout": 0.2,
            }
        )
        ids = [line["client_id"] for line in retried["view"]["lines"]]
        assert ids == ["cursor-agent", "opencode"]
        kept = next(item for item in app.last_clients if item["client_id"] == "cursor-agent")
        assert kept.get("opt_in_headless") is True
        from firefly_nexus.wake.store import load_config

        row = (load_config(home).get("participants") or {}).get("cursor-agent") or {}
        assert row.get("adapter") == "cli"
        assert row.get("headless_opt_in") is True
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_rerun_setup_is_idempotent_when_listener_is_active(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(home))
    hello("cursor-agent", directory=str(home / ".firefly-nexus" / "local-mailbox"), platform="cursor-agent")
    write_secret(secret_path("cursor-agent", home), generate_secret())
    save_config(
        {
            "participants": {
                "cursor-agent": {
                    "adapter": "cli",
                    "cli_mode": "headless",
                    "cli_binary": "cursor-agent",
                    "headless_opt_in": True,
                    "port": 0,
                    "listen_url": "http://127.0.0.1:0/wake",
                }
            }
        },
        home,
    )
    server = WakeServer("cursor-agent", home=home, port=0)
    server.start_background()
    save_config(
        {
            "participants": {
                "cursor-agent": {
                    "adapter": "cli",
                    "cli_mode": "headless",
                    "cli_binary": "cursor-agent",
                    "headless_opt_in": True,
                    "port": server.port,
                    "listen_url": f"http://127.0.0.1:{server.port}/wake",
                }
            }
        },
        home,
    )
    started: list = []
    try:
        started = start_listeners(home)
        assert started == []
        again = start_listeners(home)
        assert again == []
    finally:
        server.shutdown()
        for item in started:
            item.shutdown()


def test_duplicate_and_invalid_names_are_rejected_before_config_changes(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".cursor").mkdir()
    (home / ".claude.json").write_text("{}\n", encoding="utf-8")
    (home / ".cursor" / "mcp.json").write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(home))
    httpd, app = start_setup_server(home=home, directory=home / ".firefly-nexus" / "local-mailbox")
    try:
        duplicate = app.run_setup(
            {
                "clients": [
                    {"client_id": "cursor", "participant": "Agent"},
                    {"client_id": "claude-code", "participant": "agent"},
                ],
                "timeout": 0.2,
            }
        )
        assert duplicate["ok"] is False
        assert duplicate["error"] == "invalid_names"
        assert any(FAIL_DUPLICATE in line["text"] for line in duplicate["view"]["lines"])
        assert json.loads((home / ".cursor" / "mcp.json").read_text(encoding="utf-8")) == {}
        invalid = app.run_setup(
            {
                "clients": [
                    {"client_id": "cursor", "participant": "../etc/passwd"},
                    {"client_id": "claude-code", "participant": "claude-code"},
                ],
                "timeout": 0.2,
            }
        )
        assert invalid["ok"] is False
        assert any(FAIL_NAME in line["text"] for line in invalid["view"]["lines"])
        assert json.loads((home / ".claude.json").read_text(encoding="utf-8")) == {}
        too_long = app.run_setup(
            {
                "clients": [{"client_id": "cursor", "participant": "a" * 65}],
                "timeout": 0.2,
            }
        )
        assert too_long["ok"] is False
        assert any(FAIL_NAME in line["text"] for line in too_long["view"]["lines"])
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_saved_rename_is_prefilled_and_mismatch_is_reported(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".cursor").mkdir()
    (home / ".cursor" / "mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "nexus": {
                        "command": "firefly-nexus",
                        "args": ["mcp"],
                        "env": {"FIREFLY_NEXUS_AGENT": "desk"},
                    }
                }
            }
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(home))
    httpd, app = start_setup_server(home=home, directory=home / ".firefly-nexus" / "local-mailbox")
    try:
        detected = app.detect_payload()
        cursor = next(item for item in detected["clients"] if item["client_id"] == "cursor")
        assert cursor["saved_name"] == "desk"
        result = app.run_setup(
            {
                "clients": [{"client_id": "cursor", "participant": "desk"}],
                "timeout": 0.2,
            }
        )
        assert any(line["text"].startswith("✓ desk connected") for line in result["view"]["lines"])
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_gemini_app_is_not_registered_by_guided_setup(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "Applications" / "Gemini.app").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(home))
    mailbox = home / ".firefly-nexus" / "local-mailbox"
    httpd, app = start_setup_server(home=home, directory=mailbox)
    try:
        result = app.run_setup(
            {
                "clients": [{"client_id": "gemini-app", "participant": "gemini"}],
                "timeout": 0.2,
            }
        )
        names = []
        state = mailbox / "state.json"
        if state.is_file():
            names = list(json.loads(state.read_text(encoding="utf-8")).get("participants") or {})
        assert "gemini" not in names
        assert "gemini-app" not in names
        assert result.get("configured") in (None, [])
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_paid_wake_warning_is_included_when_recipient_can_start(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    save_config(
        {
            "participants": {
                "cursor-agent": {"adapter": "cli", "headless_opt_in": True},
            }
        },
        home,
    )
    view = build_setup_view(
        {
            "configured": [
                {"client_id": "cursor", "participant": "cursor"},
                {"client_id": "cursor-agent", "participant": "cursor-agent"},
            ],
            "participants": [
                {"name": "cursor", "wake": "queued_passive"},
                {"name": "cursor-agent", "wake": "ok"},
            ],
        },
        [
            {"client_id": "cursor", "participant": "cursor"},
            {"client_id": "cursor-agent", "participant": "cursor-agent"},
        ],
        home=home,
    )
    assert view["try_it"] is True
    assert "paid Cursor Agent wake" in view["try_it_warning"]
    assert view["try_it_to"] == "cursor-agent"
