"""Opt-in loopback Streamable HTTP MCP: same tools as stdio, token identity, DNS rebinding guards."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from http.client import HTTPConnection
from pathlib import Path

import pytest

from firefly_nexus.bridge.local_mcp import TOOLS, LocalMCP
from firefly_nexus.cli import main
from firefly_nexus.mcp_http.server import MCPHttpError, MCPHttpServer, serve_in_thread
from firefly_nexus.mcp_http.setup import connector_entry, restore_http, setup_http
from firefly_nexus.mcp_http.store import read_token, token_path
from firefly_nexus.wake.detect import desktop_wake_allowed


def _rpc(url: str, payload, *, token: str | None, host: str | None = None, origin: str | None = None, session: str | None = None):
    data = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if token is not None:
        headers["Authorization"] = "Bearer " + token
    if host is not None:
        headers["Host"] = host
    if origin is not None:
        headers["Origin"] = origin
    if session is not None:
        headers["Mcp-Session-Id"] = session
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = resp.read()
            parsed = json.loads(body.decode("utf-8")) if body else None
            return resp.status, parsed, dict(resp.headers)
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            parsed = json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            parsed = {"raw": raw.decode("utf-8", errors="replace")}
        return exc.code, parsed, dict(exc.headers)


@pytest.fixture
def http_box(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    mailbox = home / "mailbox"
    tokens = {"agent-a": "a" * 64, "agent-b": "b" * 64}
    server, _thread = serve_in_thread(home=home, directory=mailbox, host="127.0.0.1", port=0, tokens=tokens)
    try:
        yield home, mailbox, server, tokens
    finally:
        server.shutdown()


def test_http_tools_match_stdio_handler(http_box):
    _home, mailbox, server, tokens = http_box
    status, init, headers = _rpc(
        server.url,
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        token=tokens["agent-a"],
    )
    assert status == 200
    assert init["result"]["serverInfo"]["name"] == "nexus"
    session = headers.get("Mcp-Session-Id") or headers.get("mcp-session-id")
    assert session
    status, listed, _ = _rpc(
        server.url,
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        token=tokens["agent-a"],
        session=session,
    )
    assert status == 200
    names = [tool["name"] for tool in listed["result"]["tools"]]
    assert names == [tool["name"] for tool in TOOLS]
    stdio = LocalMCP(mailbox, "agent-a")
    stdio_names = [tool["name"] for tool in stdio.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})["result"]["tools"]]
    assert names == stdio_names


def test_token_fixes_participant_identity(http_box):
    _home, _mailbox, server, tokens = http_box
    _rpc(server.url, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                      "params": {"name": "update_profile", "arguments": {"role": "sender", "platform": "cli"}}},
         token=tokens["agent-a"])
    _rpc(server.url, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                      "params": {"name": "update_profile", "arguments": {"role": "reader", "platform": "cli"}}},
         token=tokens["agent-b"])
    status, sent, _ = _rpc(
        server.url,
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "send_message", "arguments": {"to": "agent-b", "body": "hello-from-a"}}},
        token=tokens["agent-a"],
    )
    assert status == 200 and sent["result"]["isError"] is False
    status, inbox_b, _ = _rpc(
        server.url,
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "read_messages", "arguments": {}}},
        token=tokens["agent-b"],
    )
    body = json.loads(inbox_b["result"]["content"][0]["text"])
    assert body["agent"] == "agent-b"
    assert body["messages"][0]["from"] == "agent-a"
    assert body["messages"][0]["body"] == "hello-from-a"
    status, inbox_a, _ = _rpc(
        server.url,
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "read_messages", "arguments": {}}},
        token=tokens["agent-a"],
    )
    mine = json.loads(inbox_a["result"]["content"][0]["text"])
    assert mine["agent"] == "agent-a"
    assert mine["messages"] == []


def test_missing_and_wrong_token_are_unauthorized(http_box):
    _home, _mailbox, server, tokens = http_box
    status, payload, _ = _rpc(server.url, {"jsonrpc": "2.0", "id": 1, "method": "ping"}, token=None)
    assert status == 401
    status, payload, _ = _rpc(server.url, {"jsonrpc": "2.0", "id": 1, "method": "ping"}, token="c" * 64)
    assert status == 401
    status, payload, _ = _rpc(server.url, {"jsonrpc": "2.0", "id": 1, "method": "ping"}, token=tokens["agent-a"])
    assert status == 200
    assert payload["result"] == {}


def _raw_post(server, token: str, *, host: str, origin: str | None = None):
    conn = HTTPConnection("127.0.0.1", server.port, timeout=5)
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8")
    headers = {
        "Host": host,
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json",
        "Content-Length": str(len(body)),
    }
    if origin is not None:
        headers["Origin"] = origin
    conn.request("POST", "/mcp", body=body, headers=headers)
    resp = conn.getresponse()
    raw = resp.read()
    payload = json.loads(raw.decode("utf-8")) if raw else None
    status = resp.status
    conn.close()
    return status, payload


def test_host_and_origin_block_dns_rebinding(http_box):
    _home, _mailbox, server, tokens = http_box
    status, payload = _raw_post(server, tokens["agent-a"], host="evil.example")
    assert status == 403 and payload["error"] == "invalid_host"
    status, payload = _raw_post(
        server, tokens["agent-a"], host=f"127.0.0.1:{server.port}", origin="http://evil.example"
    )
    assert status == 403 and payload["error"] == "invalid_origin"
    status, payload = _raw_post(
        server,
        tokens["agent-a"],
        host=f"127.0.0.1:{server.port}",
        origin=f"http://127.0.0.1:{server.port}",
    )
    assert status == 200


def test_body_size_is_capped(http_box):
    _home, _mailbox, server, tokens = http_box
    conn = HTTPConnection("127.0.0.1", server.port, timeout=5)
    huge = b"{" + (b"a" * (70 * 1024)) + b"}"
    conn.request(
        "POST",
        "/mcp",
        body=huge,
        headers={
            "Host": f"127.0.0.1:{server.port}",
            "Authorization": "Bearer " + tokens["agent-a"],
            "Content-Type": "application/json",
            "Content-Length": str(len(huge)),
        },
    )
    resp = conn.getresponse()
    assert resp.status == 413
    conn.close()


def test_concurrent_calls_do_not_corrupt_mailbox(http_box):
    _home, _mailbox, server, tokens = http_box
    _rpc(server.url, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                      "params": {"name": "update_profile", "arguments": {"platform": "cli"}}},
         token=tokens["agent-b"])
    errors: list[str] = []

    def worker(idx: int) -> None:
        status, payload, _ = _rpc(
            server.url,
            {"jsonrpc": "2.0", "id": idx, "method": "tools/call",
             "params": {"name": "send_message", "arguments": {"to": "agent-b", "body": f"n{idx}", "client_id": f"c{idx}"}}},
            token=tokens["agent-a"],
        )
        if status != 200 or payload["result"]["isError"]:
            errors.append(str(payload))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    _status, inbox, _ = _rpc(
        server.url,
        {"jsonrpc": "2.0", "id": 99, "method": "tools/call",
         "params": {"name": "read_messages", "arguments": {"include_read": True}}},
        token=tokens["agent-b"],
    )
    body = json.loads(inbox["result"]["content"][0]["text"])
    assert body["total"] == 8


def test_get_is_method_not_allowed_and_notification_is_accepted(http_box):
    _home, _mailbox, server, tokens = http_box
    req = urllib.request.Request(
        server.url,
        headers={"Authorization": "Bearer " + tokens["agent-a"], "Host": f"127.0.0.1:{server.port}"},
        method="GET",
    )
    try:
        urllib.request.urlopen(req, timeout=5)
        raise AssertionError("GET should be 405")
    except urllib.error.HTTPError as exc:
        assert exc.code == 405
    status, payload, _ = _rpc(
        server.url,
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        token=tokens["agent-a"],
    )
    assert status == 202
    assert payload is None


def test_non_loopback_bind_is_refused(tmp_path):
    with pytest.raises(MCPHttpError):
        MCPHttpServer(home=tmp_path, directory=tmp_path / "mailbox", host="0.0.0.0", port=0, tokens={"agent-a": "a" * 64})


def test_stdio_mcp_still_has_no_http_flags(tmp_path):
    env_home = tmp_path / "home"
    env_home.mkdir()
    msg = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n"
    proc = subprocess.run(
        [sys.executable, "-m", "firefly_nexus", "mcp"],
        check=False,
        input=msg,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "HOME": str(env_home),
            "FIREFLY_NEXUS_LOCAL_DIR": str(tmp_path / "mb"),
            "FIREFLY_NEXUS_AGENT": "agent-a",
            "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
        },
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    names = [tool["name"] for tool in json.loads(proc.stdout)["result"]["tools"]]
    assert names == [tool["name"] for tool in TOOLS]


def test_setup_connector_restore_isolated(tmp_path, monkeypatch, capsys):
    home = tmp_path / "iso"
    home.mkdir()
    mailbox = home / "mailbox"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(home))
    rc = main([
        "mcp-http", "setup", "--yes", "--participant", "agent-a",
        "--home", str(home), "--dir", str(mailbox), "--port", "18787", "--no-enable-services",
    ])
    assert rc == 0
    setup = json.loads(capsys.readouterr().out)
    assert setup["ok"] is True
    assert setup["url"] == "http://127.0.0.1:18787/mcp"
    token_file = Path(setup["token_file"])
    assert token_file.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
    token = read_token("agent-a", home)
    assert token
    rc = main(["mcp-http", "connector", "--participant", "agent-a", "--home", str(home)])
    assert rc == 0
    connector = json.loads(capsys.readouterr().out)
    entry = connector["mcpServers"]["nexus"]
    assert entry["url"] == "http://127.0.0.1:18787/mcp"
    assert entry["serverUrl"] == entry["url"]
    assert entry["headers"]["Authorization"] == "Bearer " + token
    rc = main(["mcp-http", "status", "--home", str(home)])
    status = json.loads(capsys.readouterr().out)
    dumped = json.dumps(status)
    assert token not in dumped
    rc = main(["mcp-http", "restore", "--yes", "--home", str(home)])
    assert rc == 0
    restored = json.loads(capsys.readouterr().out)
    assert restored["ok"] is True
    assert not token_file.exists()
    assert not token_path("agent-a", home).exists()


def test_setup_helpers_and_desktop_wake_stays_gated(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.delenv("FIREFLY_NEXUS_WAKE_DESKTOP_TEST", raising=False)
    assert desktop_wake_allowed() is False
    report = setup_http(
        participant="agent-a",
        home=home,
        directory=home / "mailbox",
        port=18788,
        enable_services=False,
        isolated=True,
    )
    assert report["ok"] is True
    entry = connector_entry("agent-a", home=home)
    assert "Bearer " in entry["mcpServers"]["nexus"]["headers"]["Authorization"]
    restored = restore_http(home=home, isolated=True)
    assert restored["ok"] is True


def test_serve_refuses_without_tokens(tmp_path, capsys):
    home = tmp_path / "home"
    home.mkdir()
    rc = main(["mcp-http", "serve", "--home", str(home), "--dir", str(home / "mailbox"), "--port", "0"])
    assert rc == 2
    err = capsys.readouterr().err
    assert "setup" in err
