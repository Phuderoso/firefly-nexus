"""Loopback guided setup for people who opened the native app with no arguments.

The page binds to 127.0.0.1 only. Mutating requests need a CSRF token, a
loopback Host header, and a matching Origin.
"""

from __future__ import annotations

import json
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from firefly_nexus.wake.detect import detect
from firefly_nexus.wake.setup import setup_wake

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _plain_result(item: dict[str, Any]) -> str:
    name = str(item.get("name") or "client")
    wake = str(item.get("wake") or "")
    if wake == "ok":
        return f"{name} woke up and replied through Nexus."
    if wake == "queued_passive":
        return f"{name} will not wake on its own. Messages wait until someone opens that client."
    reason = str(item.get("reason") or "the round-trip check did not finish")
    fix = str(item.get("fix") or "Open the client, then run the check again.")
    return f"{name} did not complete the wake check ({reason}). {fix}"


class SetupApp:
    def __init__(self, *, home: str | Path | None = None, directory: str | Path | None = None) -> None:
        self.home = home
        self.directory = directory
        self.token = secrets.token_urlsafe(24)
        self.port = 0

    def detect_payload(self) -> dict[str, Any]:
        report = detect(home=self.home)
        report["token"] = self.token
        return report

    def run_setup(self, body: dict[str, Any]) -> dict[str, Any]:
        opted = [str(item) for item in (body.get("opt_in_desktop") or []) if str(item).strip()]
        payload = setup_wake(
            home=self.home,
            directory=self.directory,
            opt_in_desktop=opted,
            enable_services=True,
            start=True,
            timeout=float(body.get("timeout") or 20),
            dry_run=False,
        )
        servers = payload.pop("_servers", [])
        for server in servers:
            server.shutdown()
        payload["plain"] = [_plain_result(item) for item in payload.get("participants") or []]
        return payload


def _allowed_host(header: str, port: int) -> bool:
    host = (header or "").strip().lower()
    if not host:
        return False
    name, _, port_text = host.partition(":")
    if name not in LOOPBACK_HOSTS:
        return False
    return not (port_text and port_text != str(port))


def _allowed_origin(header: str, port: int) -> bool:
    if not header:
        return True
    parsed = urlparse(header)
    if parsed.scheme != "http":
        return False
    if (parsed.hostname or "").lower() not in LOOPBACK_HOSTS:
        return False
    return parsed.port in (None, port)


_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Firefly Nexus setup</title>
  <style>
    body { font-family: sans-serif; max-width: 42rem; margin: 2rem auto; line-height: 1.45; }
    button { font-size: 1rem; padding: 0.4rem 0.8rem; }
    .warn { color: #7a4b00; }
    li { margin: 0.4rem 0; }
  </style>
</head>
<body>
  <h1>Firefly Nexus setup</h1>
  <p>This page finds AI apps on this computer, asks before waking a desktop app, then checks that each participant can reply through Nexus.</p>
  <div id="clients">Looking for clients…</div>
  <p><button id="run" disabled>Set up and check</button></p>
  <div id="result"></div>
  <script>
    const token = %TOKEN%;
    async function load() {
      const res = await fetch("/api/detect", {headers: {"X-Nexus-Setup-Token": token}});
      const data = await res.json();
      const box = document.getElementById("clients");
      if (!data.clients || !data.clients.length) {
        box.innerHTML = "<p>No supported AI clients were found. You can still install one and open this page again.</p>";
        document.getElementById("run").disabled = false;
        return;
      }
      box.innerHTML = "<ul>" + data.clients.map(c => {
        const desk = c.kind === "desktop" ? `<label><input type="checkbox" data-id="${c.client_id}"> Allow wake for this desktop app</label>` : "";
        const warn = c.warning ? `<div class="warn">${c.warning}</div>` : "";
        return `<li><strong>${c.client_id}</strong> — ${c.adapter || "passive"} ${desk}${warn}</li>`;
      }).join("") + "</ul>";
      document.getElementById("run").disabled = false;
    }
    document.getElementById("run").onclick = async () => {
      const opted = [...document.querySelectorAll("input[data-id]:checked")].map(el => el.dataset.id);
      document.getElementById("result").textContent = "Running setup and the round-trip check…";
      const res = await fetch("/api/setup", {
        method: "POST",
        headers: {"Content-Type": "application/json", "X-Nexus-Setup-Token": token},
        body: JSON.stringify({opt_in_desktop: opted})
      });
      const data = await res.json();
      const lines = data.plain || ["Setup finished."];
      document.getElementById("result").innerHTML = "<h2>Result</h2><ul>" + lines.map(x => "<li>" + x + "</li>").join("") + "</ul>";
    };
    load();
  </script>
</body>
</html>
"""


def make_handler(app: SetupApp):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _deny(self, code: int, error: str) -> None:
            body = json.dumps({"ok": False, "error": error}).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _guard(self, *, mutating: bool) -> bool:
            if not _allowed_host(self.headers.get("Host", ""), app.port):
                self._deny(403, "bad_host")
                return False
            if mutating:
                if self.headers.get("X-Nexus-Setup-Token") != app.token:
                    self._deny(403, "csrf")
                    return False
                if not _allowed_origin(self.headers.get("Origin", ""), app.port):
                    self._deny(403, "bad_origin")
                    return False
            return True

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/":
                if not self._guard(mutating=False):
                    return
                page = _PAGE.replace("%TOKEN%", json.dumps(app.token)).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(page)
                return
            if path == "/api/detect":
                if not self._guard(mutating=True):
                    return
                body = json.dumps(app.detect_payload()).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self._deny(404, "not_found")

        def do_POST(self) -> None:
            if urlparse(self.path).path != "/api/setup":
                self._deny(404, "not_found")
                return
            if not self._guard(mutating=True):
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            raw = self.rfile.read(max(0, min(length, 65536)))
            try:
                payload = json.loads(raw.decode("utf-8") or "{}")
            except ValueError:
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            result = app.run_setup(payload)
            body = json.dumps(result).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Handler


def start_setup_server(
    *,
    home: str | Path | None = None,
    directory: str | Path | None = None,
    port: int = 0,
) -> tuple[ThreadingHTTPServer, SetupApp]:
    app = SetupApp(home=home, directory=directory)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))
    httpd.daemon_threads = True
    app.port = int(httpd.server_address[1])
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, app


def run_guided_setup(*, home: str | Path | None = None, directory: str | Path | None = None, open_browser: bool = True) -> int:
    httpd, app = start_setup_server(home=home, directory=directory)
    url = f"http://127.0.0.1:{app.port}/"
    print(f"Firefly Nexus setup is open at {url}")
    if open_browser:
        webbrowser.open(url)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.shutdown()
        httpd.server_close()
    return 0
