"""Streamable HTTP MCP endpoint for the local mailbox.

Binds to loopback only. Each participant has a random bearer token stored as a
0600 file; the token selects the LocalMCP identity. Request logs never include
tokens or message bodies.
"""

from __future__ import annotations

import errno
import hashlib
import hmac
import json
import os
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from firefly_nexus.bridge.local_mcp import PROTOCOL_VERSIONS, LocalMCP, ToolError
from firefly_nexus.mcp_http.store import DEFAULT_PORT, list_participant_tokens

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MAX_BODY_BYTES = 64 * 1024
MCP_PATH = "/mcp"
SESSION_HEADER = "Mcp-Session-Id"
PROTOCOL_HEADER = "MCP-Protocol-Version"
HTTP_PROTOCOL_VERSIONS = (*PROTOCOL_VERSIONS, "2025-11-25")
SESSION_IDLE_SEC = 30 * 60
MAX_SESSIONS_PER_PARTICIPANT = 8
MAX_BATCH_ITEMS = 20
_ADDR_IN_USE = {errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", errno.EADDRINUSE)}


class MCPHttpError(ValueError):
    pass


def check_bind_host(host: str) -> str:
    if host not in LOOPBACK_HOSTS:
        raise MCPHttpError("mcp_http_binds_to_loopback_only")
    return host


def parse_host_header(header: str) -> tuple[str, str | None]:
    host = (header or "").strip().lower()
    if not host:
        return "", None
    if host.startswith("["):
        end = host.find("]")
        if end < 0:
            return "", None
        name = host[1:end]
        rest = host[end + 1 :]
        port = rest[1:] if rest.startswith(":") else None
        return name, port
    if host.count(":") == 1:
        name, port = host.rsplit(":", 1)
        return name, port
    return host, None


def allowed_host(header: str, port: int) -> bool:
    name, port_text = parse_host_header(header)
    if name not in LOOPBACK_HOSTS:
        return False
    return not (port_text and port_text != str(port))


def allowed_origin(header: str | None) -> bool:
    if not header:
        return True
    parsed = urlparse(header)
    if parsed.scheme not in {"http", "https"}:
        return False
    return (parsed.hostname or "").lower() in LOOPBACK_HOSTS


def _token_digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()


class _ReuseHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"
    daemon_threads = True


class _ReuseHTTPServerV6(_ReuseHTTPServer):
    address_family = socket.AF_INET6


def bind_address(host: str) -> str:
    return "127.0.0.1" if host == "localhost" else host


def public_url(host: str, port: int) -> str:
    listen = bind_address(host)
    if ":" in listen:
        return f"http://[{listen}]:{int(port)}{MCP_PATH}"
    return f"http://{listen}:{int(port)}{MCP_PATH}"


class MCPHttpServer:
    def __init__(
        self,
        *,
        home: str | Path | None = None,
        directory: str | Path | None = None,
        host: str = "127.0.0.1",
        port: int = DEFAULT_PORT,
        tokens: dict[str, str] | None = None,
        session_idle_sec: float = SESSION_IDLE_SEC,
        max_sessions_per_participant: int = MAX_SESSIONS_PER_PARTICIPANT,
    ) -> None:
        check_bind_host(host)
        self.home = home
        self.directory = directory
        self.host = host
        self.session_idle_sec = float(session_idle_sec)
        self.max_sessions_per_participant = int(max_sessions_per_participant)
        self._tokens_override = dict(tokens) if tokens is not None else None
        self._handlers: dict[str, LocalMCP] = {}
        self._handler_locks: dict[str, threading.Lock] = {}
        self._sessions: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        bind_host = bind_address(host)
        httpd_cls = _ReuseHTTPServerV6 if bind_host == "::1" else _ReuseHTTPServer
        try:
            self._httpd = httpd_cls((bind_host, int(port)), self._make_handler())
        except OSError as exc:
            if exc.errno in _ADDR_IN_USE:
                raise MCPHttpError(f"port_in_use: {int(port)}") from exc
            raise MCPHttpError(f"bind_failed: {bind_host}:{int(port)}") from exc
        self.port = int(self._httpd.server_address[1])
        self.url = public_url(bind_host, self.port)
        self._thread: threading.Thread | None = None
        self._serving = False

    def tokens(self) -> dict[str, str]:
        if self._tokens_override is not None:
            return dict(self._tokens_override)
        return list_participant_tokens(self.home)

    def participant_for(self, authorization: str | None) -> str | None:
        if not authorization or not authorization.startswith("Bearer "):
            return None
        presented = authorization[7:].strip()
        if not presented:
            return None
        digest = _token_digest(presented)
        matched: str | None = None
        for name, token in self.tokens().items():
            if hmac.compare_digest(digest, _token_digest(token)):
                matched = name
        return matched

    def handler_for(self, participant: str) -> tuple[LocalMCP, threading.Lock]:
        with self._lock:
            server = self._handlers.get(participant)
            if server is None:
                server = LocalMCP(self.directory, participant)
                self._handlers[participant] = server
                self._handler_locks[participant] = threading.Lock()
            return server, self._handler_locks[participant]

    def _purge_idle_locked(self, now: float) -> None:
        expired = [
            sid
            for sid, row in self._sessions.items()
            if now - float(row.get("seen") or 0) > self.session_idle_sec
        ]
        for sid in expired:
            self._sessions.pop(sid, None)

    def new_session(self, participant: str) -> str:
        sid = secrets.token_urlsafe(24)
        now = time.time()
        with self._lock:
            self._purge_idle_locked(now)
            owned = [
                (float(row.get("seen") or 0), key)
                for key, row in self._sessions.items()
                if row.get("participant") == participant
            ]
            if len(owned) >= self.max_sessions_per_participant:
                owned.sort()
                overflow = len(owned) - self.max_sessions_per_participant + 1
                for _seen, key in owned[:overflow]:
                    self._sessions.pop(key, None)
            self._sessions[sid] = {"participant": participant, "seen": now}
        return sid

    def session_participant(self, sid: str | None) -> str | None:
        if not sid:
            return None
        now = time.time()
        with self._lock:
            self._purge_idle_locked(now)
            row = self._sessions.get(sid)
            if row is None:
                return None
            row["seen"] = now
            return str(row.get("participant") or "") or None

    def drop_session(self, sid: str | None) -> None:
        if not sid:
            return
        with self._lock:
            self._sessions.pop(sid, None)

    def start_background(self) -> None:
        self._serving = True
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def serve_forever(self) -> None:
        self._serving = True
        self._httpd.serve_forever()

    def shutdown(self) -> None:
        if self._serving:
            self._httpd.shutdown()
            self._serving = False
        self._httpd.server_close()

    def _make_handler(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 15
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def _reset_body_state(self) -> None:
                self._body_read = False

            def _drain_unread_body(self) -> None:
                if getattr(self, "_body_read", False):
                    return
                encoding = (self.headers.get("Transfer-Encoding") or "").strip().lower()
                raw_len = self.headers.get("Content-Length")
                if encoding and encoding != "identity":
                    self.close_connection = True
                    self._body_read = True
                    return
                if raw_len is None or raw_len == "":
                    self._body_read = True
                    return
                try:
                    length = int(raw_len)
                except ValueError:
                    self.close_connection = True
                    self._body_read = True
                    return
                if length < 0 or length > MAX_BODY_BYTES:
                    self.close_connection = True
                    self._body_read = True
                    return
                remaining = length
                while remaining > 0:
                    chunk = self.rfile.read(remaining)
                    if not chunk:
                        break
                    remaining -= len(chunk)
                self._body_read = True

            def _deny(self, status: int, error: str) -> None:
                self._drain_unread_body()
                body = json.dumps({"error": error}, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _empty(self, status: int, extra: list[tuple[str, str]] | None = None) -> None:
                self._drain_unread_body()
                self.send_response(status)
                for key, value in extra or ():
                    self.send_header(key, value)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _guard_network(self) -> bool:
                if not allowed_host(self.headers.get("Host", ""), owner.port):
                    self._deny(403, "invalid_host")
                    return False
                if not allowed_origin(self.headers.get("Origin")):
                    self._deny(403, "invalid_origin")
                    return False
                return True

            def _participant(self) -> str | None:
                name = owner.participant_for(self.headers.get("Authorization"))
                if name is None:
                    self._deny(401, "unauthorized")
                    return None
                sid = self.headers.get(SESSION_HEADER)
                if sid:
                    bound = owner.session_participant(sid)
                    if bound is None:
                        self._deny(404, "unknown_session")
                        return None
                    if bound != name:
                        self._deny(403, "session_participant_mismatch")
                        return None
                return name

            def _read_body(self) -> bytes | None:
                raw_len = self.headers.get("Content-Length")
                try:
                    length = int(raw_len or 0)
                except ValueError:
                    self._deny(400, "invalid_content_length")
                    return None
                if length < 0 or length > MAX_BODY_BYTES:
                    self.close_connection = True
                    self._deny(413, "body_too_large")
                    return None
                data = self.rfile.read(length) if length else b""
                self._body_read = True
                return data

            def do_GET(self) -> None:
                self._reset_body_state()
                if not self._guard_network():
                    return
                path = urlparse(self.path).path
                if path != MCP_PATH:
                    self._deny(404, "not_found")
                    return
                if self._participant() is None:
                    return
                self._empty(405, [("Allow", "POST, DELETE")])

            def do_DELETE(self) -> None:
                self._reset_body_state()
                if not self._guard_network():
                    return
                if urlparse(self.path).path != MCP_PATH:
                    self._deny(404, "not_found")
                    return
                if self._participant() is None:
                    return
                owner.drop_session(self.headers.get(SESSION_HEADER))
                self._empty(200)

            def do_POST(self) -> None:
                self._reset_body_state()
                if not self._guard_network():
                    return
                if urlparse(self.path).path != MCP_PATH:
                    self._deny(404, "not_found")
                    return
                participant = self._participant()
                if participant is None:
                    return
                raw = self._read_body()
                if raw is None:
                    return
                try:
                    payload = json.loads(raw.decode("utf-8") or "null")
                except (ValueError, UnicodeDecodeError):
                    self._json_rpc(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
                    return
                version = (self.headers.get(PROTOCOL_HEADER) or "").strip()
                initializing = isinstance(payload, dict) and payload.get("method") == "initialize"
                if isinstance(payload, list):
                    initializing = any(isinstance(item, dict) and item.get("method") == "initialize" for item in payload)
                if version and not initializing and version not in HTTP_PROTOCOL_VERSIONS:
                    self._deny(400, "unsupported_protocol_version")
                    return
                if isinstance(payload, list) and len(payload) > MAX_BATCH_ITEMS:
                    self._json_rpc(
                        400,
                        {
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {"code": -32600, "message": "Invalid Request"},
                        },
                    )
                    return
                session_id = self.headers.get(SESSION_HEADER)
                issued = None
                try:
                    reply, issued = self._dispatch(participant, payload, session_id)
                except ToolError:
                    self._json_rpc(500, {"jsonrpc": "2.0", "id": None, "error": {"code": -32603, "message": "Internal error"}})
                    return
                except Exception:  # noqa: BLE001 - never crash the host; never echo internals
                    self._json_rpc(500, {"jsonrpc": "2.0", "id": None, "error": {"code": -32603, "message": "Internal error"}})
                    return
                if reply is None:
                    self.send_response(202)
                    if issued:
                        self.send_header(SESSION_HEADER, issued)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self._json_rpc(200, reply, session_id=issued)

            def _dispatch(self, participant: str, payload: Any, session_id: str | None) -> tuple[Any, str | None]:
                server, lock = owner.handler_for(participant)
                issued = None
                if isinstance(payload, list):
                    replies = []
                    for item in payload:
                        one, new_sid = self._dispatch_one(server, lock, participant, item, session_id)
                        if new_sid:
                            issued = new_sid
                            session_id = new_sid
                        if one is not None:
                            replies.append(one)
                    return (replies or None), issued
                return self._dispatch_one(server, lock, participant, payload, session_id)

            def _dispatch_one(
                self,
                server: LocalMCP,
                lock: threading.Lock,
                participant: str,
                payload: Any,
                session_id: str | None,
            ) -> tuple[Any, str | None]:
                issued = None
                method = payload.get("method") if isinstance(payload, dict) else None
                if method == "initialize" and not session_id:
                    issued = owner.new_session(participant)
                with lock:
                    try:
                        reply = server.handle(payload)
                    except Exception:  # noqa: BLE001 - never crash the host; never echo internals
                        mid = payload.get("id") if isinstance(payload, dict) else None
                        reply = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": "Internal error"}}
                return reply, issued

            def _json_rpc(self, status: int, payload: Any, session_id: str | None = None) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                if session_id:
                    self.send_header(SESSION_HEADER, session_id)
                self.end_headers()
                self.wfile.write(body)

        return Handler


def serve_in_thread(**kwargs: Any) -> tuple[MCPHttpServer, threading.Thread]:
    server = MCPHttpServer(**kwargs)
    server.start_background()
    thread = server._thread
    if thread is None:
        raise MCPHttpError("server_thread_missing")
    return server, thread
