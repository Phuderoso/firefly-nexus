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

from firefly_nexus.wake.constants import DEFAULT_ROUND_TRIP_TIMEOUT_SEC
from firefly_nexus.wake.detect import detect
from firefly_nexus.wake.firstrun import first_run_setup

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
        self._setup_lock = threading.Lock()
        self.stop = threading.Event()

    def detect_payload(self) -> dict[str, Any]:
        report = detect(home=self.home)
        report["token"] = self.token
        return report

    def run_setup(self, body: dict[str, Any]) -> dict[str, Any]:
        if not self._setup_lock.acquire(blocking=False):
            return {"ok": False, "error": "setup_already_running", "plain": ["Setup is already running."]}
        try:
            clients = body.get("clients") if isinstance(body.get("clients"), list) else []
            payload = first_run_setup(
                home=self.home,
                directory=self.directory,
                clients=clients,
                timeout=float(body.get("timeout") or DEFAULT_ROUND_TRIP_TIMEOUT_SEC),
                enable_services=True,
            )
            payload["plain"] = [_plain_result(item) for item in payload.get("participants") or []]
            for item in payload.get("manual") or []:
                payload["plain"].append(str(item.get("steps") or ""))
            return payload
        finally:
            self._setup_lock.release()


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
  <p>This page finds AI apps, connects Nexus, and checks that each participant can reply.</p>
  <div id="clients">Looking for clients…</div>
  <p><button id="run" disabled>Connect, set up, and check</button> <button id="quit">Quit</button></p>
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
      box.replaceChildren();
      const list = document.createElement("ul");
      for (const c of data.clients) {
        const li = document.createElement("li");
        const pick = document.createElement("input");
        pick.type = "checkbox";
        pick.dataset.client = c.client_id;
        pick.checked = true;
        pick.id = "pick-" + c.client_id;
        const pickLabel = document.createElement("label");
        pickLabel.htmlFor = pick.id;
        pickLabel.textContent = " " + c.client_id;
        const name = document.createElement("input");
        name.dataset.participant = c.client_id;
        name.value = c.client_id;
        li.append(pick, pickLabel, document.createTextNode(" as "), name);
        const headlessOffered = c.kind === "cli" && c.client_id === "cursor-agent" && data.os === "macos";
        if (c.kind === "desktop" && data.desktop_wake_enabled) {
          const desk = document.createElement("input");
          desk.type = "checkbox";
          desk.dataset.desktop = c.client_id;
          desk.id = "desk-" + c.client_id;
          const deskLabel = document.createElement("label");
          deskLabel.htmlFor = desk.id;
          deskLabel.textContent = " Allow wake";
          li.append(document.createTextNode(" "), desk, deskLabel);
        }
        if (headlessOffered) {
          const headless = document.createElement("input");
          headless.type = "checkbox";
          headless.dataset.headless = c.client_id;
          headless.id = "headless-" + c.client_id;
          const headlessLabel = document.createElement("label");
          headlessLabel.htmlFor = headless.id;
          headlessLabel.textContent = " Allow paid headless cursor-agent wake";
          const note = document.createElement("div");
          note.className = "warn";
          note.hidden = true;
          note.textContent = "cursor-agent headless wake can still use Grep and Glob, and it can still reach other MCP servers. The allow list is not exclusive.";
          headless.onchange = () => { note.hidden = !headless.checked; };
          li.append(document.createTextNode(" "), headless, headlessLabel, note);
        }
        const warning = String(c.warning || "");
        const offersMissingOption = warning.includes("until you opt in") || warning.includes("Desktop wake");
        if (warning && !offersMissingOption) {
          const warn = document.createElement("div");
          warn.className = "warn";
          warn.textContent = warning;
          li.append(warn);
        }
        if (c.kind === "desktop" && c.mcp_config === false) {
          const manual = document.createElement("div");
          manual.className = "warn";
          manual.textContent = (c.app_name || c.client_id) + " has no automatic Nexus mailbox config. Connect the local mailbox manually.";
          li.append(manual);
        }
        list.append(li);
      }
      box.append(list);
      document.getElementById("run").disabled = false;
    }
    document.getElementById("run").onclick = async () => {
      const clients = [...document.querySelectorAll("input[data-client]:checked")].map(el => ({
        client_id: el.dataset.client,
        participant: document.querySelector(`input[data-participant="${el.dataset.client}"]`).value,
        opt_in_desktop: !!document.querySelector(`input[data-desktop="${el.dataset.client}"]:checked`),
        opt_in_headless: !!document.querySelector(`input[data-headless="${el.dataset.client}"]:checked`)
      }));
      const run = document.getElementById("run");
      run.disabled = true;
      document.getElementById("result").textContent = "Connecting clients and waiting for each reply. This can take up to 120 seconds, and it finishes as soon as the reply arrives.";
      try {
        const res = await fetch("/api/setup", {
          method: "POST",
          headers: {"Content-Type": "application/json", "X-Nexus-Setup-Token": token},
          body: JSON.stringify({clients})
        });
        const data = await res.json();
        const lines = data.plain || ["Setup finished."];
        const result = document.getElementById("result");
        result.replaceChildren();
        const heading = document.createElement("h2");
        heading.textContent = "Result";
        const out = document.createElement("ul");
        for (const line of lines) {
          const li = document.createElement("li");
          li.textContent = line;
          out.append(li);
        }
        result.append(heading, out);
      } catch (err) {
        document.getElementById("result").textContent = "Setup did not finish. Leave this page open and try again.";
      } finally {
        run.disabled = false;
      }
    };
    document.getElementById("quit").onclick = async () => {
      document.getElementById("run").disabled = true;
      document.getElementById("quit").disabled = true;
      document.getElementById("result").textContent = "Setup has stopped. You can close this tab.";
      await fetch("/api/quit", {method: "POST", headers: {"X-Nexus-Setup-Token": token}});
    };
    load();
  </script>
</body>
</html>
"""


def make_handler(app: SetupApp):
    class Handler(BaseHTTPRequestHandler):
        timeout = 180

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
            path = urlparse(self.path).path
            if path == "/api/quit":
                if not self._guard(mutating=True):
                    return
                app.stop.set()
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path != "/api/setup":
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
        app.stop.wait()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.shutdown()
        httpd.server_close()
    return 0
