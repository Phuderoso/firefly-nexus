"""Loopback wake listener. Verifies HMAC, then nudges with the fixed string."""

from __future__ import annotations

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from firefly_nexus.wake.adapters import build_adapter
from firefly_nexus.wake.constants import MAX_BODY, SIG_HEADER
from firefly_nexus.wake.crypto import load_secret, verify
from firefly_nexus.wake.events import parse_event
from firefly_nexus.wake.guard import WakeGuard
from firefly_nexus.wake.logutil import log_event
from firefly_nexus.wake.paths import resolve_home, secret_path, state_path
from firefly_nexus.wake.store import load_config, participant_config


class _ReuseHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"


class WakeServer:
    def __init__(self, participant: str, *, home: str | Path | None = None, port: int = 0) -> None:
        self.participant = participant
        self.home = resolve_home(home)
        self.cfg = load_config(self.home)
        self.row = participant_config(participant, self.home) or {"name": participant, "adapter": "passive"}
        self.secret = load_secret(secret_path(participant, self.home))
        self.guard = WakeGuard(
            state_path(participant, self.home),
            self_names=set(self.row.get("self_names") or [participant]),
            cooldown_sec=float(30 if self.cfg.get("cooldown_sec") is None else self.cfg.get("cooldown_sec")),
            pair_limit=int(6 if self.cfg.get("pair_limit_per_hour") is None else self.cfg.get("pair_limit_per_hour")),
            hourly_limit=int(30 if self.cfg.get("hourly_limit") is None else self.cfg.get("hourly_limit")),
        )
        self.adapter = build_adapter(self.row, home=self.home)
        self._httpd = _ReuseHTTPServer(("127.0.0.1", port), self._handler())
        self._httpd.daemon_threads = True
        self._thread: threading.Thread | None = None
        self.port = int(self._httpd.server_address[1])
        self._pending_timer: threading.Timer | None = None
        self._wake_lock = threading.Lock()
        self.last_status: str | None = None
        if self.guard.pending():
            self._schedule_pending()

    def _handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 10

            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def _json(self, code: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if urlparse(self.path).path != "/health":
                    self._json(404, {"ok": False, "error": "not_found"})
                    return
                health = server.adapter.health()
                health.update({"ok": True, "participant": server.participant, "listen": "127.0.0.1"})
                self._json(200, health)

            def do_POST(self) -> None:
                parsed = urlparse(self.path)
                if parsed.path != "/wake":
                    self._json(404, {"ok": False, "error": "not_found"})
                    return
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = 0
                if length <= 0 or length > MAX_BODY:
                    log_event("rejected", home=server.home, reason="bad_length", participant=server.participant)
                    self._json(400, {"ok": False, "error": "bad_length"})
                    return
                body = self.rfile.read(length)
                header = self.headers.get(SIG_HEADER, "")
                secret = server.secret
                if not secret or not header or not verify(secret, header, body):
                    log_event("rejected", home=server.home, reason="unauthorized", participant=server.participant)
                    self._json(401, {"ok": False, "error": "unauthorized"})
                    return
                try:
                    payload = parse_event(body)
                except Exception:
                    log_event("rejected", home=server.home, reason="bad_json", participant=server.participant)
                    self._json(400, {"ok": False, "error": "bad_json"})
                    return
                dry = bool(payload.get("dry_run"))
                query = parse_qs(parsed.query)
                # Query/header dry-run is ignored unless the signed body says so.
                _ = query
                msg_id = str(payload.get("msg_id") or "")
                sender = str(payload.get("from") or "")
                recipient = str(payload.get("to") or server.participant)
                log_event(
                    "received",
                    home=server.home,
                    participant=server.participant,
                    msg_id=msg_id,
                    sender=sender,
                    dry_run=dry,
                )
                if dry:
                    probe = server.adapter.probe()
                    log_event("dry_run", home=server.home, msg_id=msg_id, adapter=server.adapter.adapter_id)
                    self._json(200, {"ok": True, "status": "dry_run", "probe": probe})
                    return
                with server._wake_lock:
                    decision = server.guard.inspect(msg_id=msg_id, sender=sender, recipient=recipient)
                    if decision["action"] == "skip":
                        log_event("skipped", home=server.home, reason=decision["status"], msg_id=msg_id)
                        self._json(200, {"ok": True, "status": decision["status"]})
                        return
                    if decision["action"] == "queue":
                        server._schedule_pending()
                        log_event("queued", home=server.home, reason="cooldown", msg_id=msg_id)
                        self._json(202, {"ok": True, "status": "queued_cooldown", "remaining_sec": decision.get("remaining_sec")})
                        return
                    server.guard.mark_woken(sender=sender, recipient=recipient, msg_id=msg_id)
                self._json(202, {"ok": True, "status": "accepted"})
                threading.Thread(
                    target=server._run_wake,
                    args=(payload, sender, recipient, msg_id),
                    daemon=True,
                ).start()

        return Handler

    def _run_wake(self, payload: dict[str, Any], sender: str, recipient: str, msg_id: str) -> None:
        with self._wake_lock:
            try:
                result = self.adapter.wake(payload)
            except Exception as exc:  # noqa: BLE001
                result = {"status": "error", "reason": type(exc).__name__}
            status = str(result.get("status") or "error")
            self.last_status = status
            log_event("wake", home=self.home, msg_id=msg_id, status=status, adapter=self.adapter.adapter_id)

    def _schedule_pending(self) -> None:
        cooldown = float(30 if self.cfg.get("cooldown_sec") is None else self.cfg.get("cooldown_sec"))

        def fire() -> None:
            pending = self.guard.take_pending()
            if not pending:
                return
            sender = str(pending.get("from") or "")
            recipient = str(pending.get("to") or self.participant)
            msg_id = str(pending.get("msg_id") or "")
            decision = self.guard.inspect(msg_id=msg_id or "pending", sender=sender, recipient=recipient)
            if decision["action"] != "wake":
                if decision["action"] == "queue":
                    self.guard.mark_pending(sender=sender, recipient=recipient, msg_id=msg_id)
                    self._schedule_pending()
                log_event("skipped", home=self.home, reason=decision["status"], pending=True)
                return
            with self._wake_lock:
                self.guard.mark_woken(sender=sender, recipient=recipient, msg_id=msg_id)
            self._run_wake({"event": "nexus.wake", "dry_run": False}, sender, recipient, msg_id)

        if self._pending_timer is not None:
            self._pending_timer.cancel()
        self._pending_timer = threading.Timer(cooldown, fire)
        self._pending_timer.daemon = True
        self._pending_timer.start()

    def serve_forever(self) -> None:
        log_event("start", home=self.home, participant=self.participant, port=self.port)
        self._httpd.serve_forever()

    def start_background(self) -> threading.Thread:
        thread = threading.Thread(target=self.serve_forever, daemon=True)
        self._thread = thread
        thread.start()
        deadline = time.time() + 2
        while time.time() < deadline:
            if self.port:
                break
            time.sleep(0.01)
        return thread

    def shutdown(self) -> None:
        if self._pending_timer is not None:
            self._pending_timer.cancel()
        if self._thread is not None and self._thread.is_alive():
            self._httpd.shutdown()
        self._httpd.server_close()


def serve_participant(participant: str, *, home: str | Path | None = None, port: int | None = None) -> None:
    row = participant_config(participant, home) or {}
    listen_port = int(port or row.get("port") or 0)
    server = WakeServer(participant, home=home, port=listen_port)
    server.serve_forever()
