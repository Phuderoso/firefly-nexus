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

from firefly_nexus.engine.hello import hello
from firefly_nexus.engine.local_mcp import LocalMCP, ToolError
from firefly_nexus.wake.constants import (
    DEFAULT_HOURLY_LIMIT,
    DEFAULT_PAIR_LIMIT_PER_HOUR,
    DEFAULT_ROUND_TRIP_TIMEOUT_SEC,
)
from firefly_nexus.wake.detect import detect, detect_os
from firefly_nexus.wake.firstrun import first_run_setup
from firefly_nexus.wake.paths import mailbox_dir, resolve_home

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
UNSUPPORTED_CLIENTS = {
    "gemini-app": "Gemini isn't supported yet.",
}
WAKE_NOTE = (
    "Apps don't wake up on their own. A new message waits until you open that app. "
    "(Cursor Agent can start automatically if you turned that on above.)"
)
TRY_IT_PROMPT = "Send a test hello between two connected apps."
TRY_IT_HINT = "Next time, just ask any connected AI to message another one by name."
GEMINI_NOTE = "Gemini isn't supported yet."


def _here(os_name: str) -> str:
    return "this Mac" if os_name == "macos" else "this computer"


def _short_reason(text: str) -> str:
    reason = " ".join(str(text or "").split()) or "setup did not finish"
    if len(reason) > 140:
        return reason[:137] + "..."
    return reason


def _plain_result(item: dict[str, Any]) -> str:
    name = str(item.get("name") or "client")
    wake = str(item.get("wake") or "")
    if wake == "ok":
        return f"✓ {name} connected and replied"
    if wake == "queued_passive":
        return f"✓ {name} connected"
    reason = _short_reason(str(item.get("reason") or "the round-trip check did not finish"))
    return f"✗ {name} couldn't connect: {reason}"


def build_setup_view(
    payload: dict[str, Any],
    selected: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Turn a first-run payload into the guided-setup result copy."""
    selected = [item for item in (selected or []) if isinstance(item, dict)]
    configured = {
        str(item.get("client_id") or ""): item
        for item in payload.get("configured") or []
        if isinstance(item, dict)
    }
    manual = {
        str(item.get("client_id") or ""): item
        for item in payload.get("manual") or []
        if isinstance(item, dict)
    }
    participants = {
        str(item.get("name") or ""): item
        for item in payload.get("participants") or []
        if isinstance(item, dict)
    }
    lines: list[dict[str, Any]] = []
    connected: list[str] = []
    needs_attention = False
    rows = selected or [
        {"client_id": item.get("name"), "participant": item.get("name")}
        for item in payload.get("participants") or []
        if isinstance(item, dict)
    ]
    seen: set[str] = set()
    for item in rows:
        client_id = str(item.get("client_id") or "").strip()
        participant = str(item.get("participant") or client_id).strip() or client_id
        if not client_id or client_id in seen:
            continue
        seen.add(client_id)
        if client_id in UNSUPPORTED_CLIENTS:
            lines.append(
                {
                    "kind": "unsupported",
                    "client_id": client_id,
                    "name": participant,
                    "text": UNSUPPORTED_CLIENTS[client_id],
                    "retry": False,
                }
            )
            needs_attention = True
            continue
        part = participants.get(participant) or {}
        wake = str(part.get("wake") or "")
        if client_id in configured and wake in {"ok", "queued_passive"}:
            text = (
                f"✓ {participant} connected and replied"
                if wake == "ok"
                else f"✓ {participant} connected"
            )
            lines.append(
                {
                    "kind": "ok",
                    "client_id": client_id,
                    "name": participant,
                    "text": text,
                    "retry": False,
                }
            )
            connected.append(participant)
            continue
        if wake == "ok":
            lines.append(
                {
                    "kind": "ok",
                    "client_id": client_id,
                    "name": participant,
                    "text": f"✓ {participant} connected and replied",
                    "retry": False,
                }
            )
            connected.append(participant)
            continue
        reason_src = (
            part.get("reason")
            or (manual.get(client_id) or {}).get("steps")
            or payload.get("error")
            or "setup did not finish"
        )
        lines.append(
            {
                "kind": "fail",
                "client_id": client_id,
                "name": participant,
                "text": f"✗ {participant} couldn't connect: {_short_reason(str(reason_src))}",
                "retry": True,
            }
        )
        needs_attention = True
    heading = "Some apps need attention" if needs_attention or not lines else "All set"
    if payload.get("error") == "setup_already_running":
        heading = "Some apps need attention"
        lines = [
            {
                "kind": "fail",
                "client_id": "",
                "name": "",
                "text": "✗ Setup is already running.",
                "retry": False,
            }
        ]
        connected = []
    view = {
        "heading": heading,
        "lines": lines,
        "wake_note": WAKE_NOTE,
        "connected": connected,
        "try_it": heading == "All set" and len(connected) >= 2,
        "try_it_prompt": TRY_IT_PROMPT,
        "try_it_hint": TRY_IT_HINT,
    }
    return view


def _page_html(*, token: str, os_name: str) -> str:
    here = _here(os_name)
    first_launch = ""
    if os_name == "macos":
        first_launch = (
            '<p class="fine">macOS may block the first open. Right-click Firefly Nexus '
            "in Applications and choose Open.</p>"
        )
    wake_help = (
        "Off by default. When on, an incoming message can start a Cursor Agent run on "
        f"{here}, which may use your paid Cursor plan. Limited to "
        f"{DEFAULT_PAIR_LIMIT_PER_HOUR} per hour per sender and "
        f"{DEFAULT_HOURLY_LIMIT} per hour in total."
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="dark">
  <title>Firefly Nexus setup</title>
  <style>
    :root {{
      color-scheme: dark;
      --bg: #07080d;
      --text: #f4f7fb;
      --muted: #b7c0d0;
      --lime: #c8ff4d;
      --amber: #ffb84d;
      --ink: #10140a;
      --line: rgba(255,255,255,.1);
      --danger: #ff8d7a;
      --ok: #7dffb2;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      min-height: 100vh;
      color: var(--text);
      font-family: "Segoe UI", Outfit, sans-serif;
      font-size: 17px;
      line-height: 1.55;
      background-color: var(--bg);
      background-image:
        radial-gradient(720px 380px at 8% -8%, rgba(200,255,77,.18), transparent 58%),
        radial-gradient(640px 360px at 92% 4%, rgba(155,123,255,.2), transparent 60%);
    }}
    main {{
      width: min(42rem, calc(100% - 32px));
      margin: 0 auto;
      padding: 2.4rem 0 3rem;
    }}
    .brand {{
      display: flex;
      align-items: center;
      gap: 10px;
      font-weight: 700;
      letter-spacing: -.03em;
    }}
    .dot {{
      width: 14px;
      height: 14px;
      border-radius: 50%;
      background: var(--lime);
      box-shadow: 0 0 16px 4px #c8ff4dbf;
    }}
    h1 {{
      margin: .7rem 0 .35rem;
      font-size: clamp(1.8rem, 4vw, 2.4rem);
      letter-spacing: -.03em;
    }}
    .sub, .intro, .fine, .help, .wake-note, .try-hint {{ color: var(--muted); }}
    .fine, .help {{ font-size: .92rem; }}
    .card {{
      margin-top: 1.3rem;
      padding: 1.1rem 1.15rem;
      border-radius: 20px;
      background: linear-gradient(180deg, #ffffff0e, #ffffff06);
      border: 1px solid var(--line);
    }}
    ul.clients, ul.results {{ list-style: none; padding: 0; margin: .4rem 0 0; }}
    ul.clients li, ul.results li {{
      padding: .7rem 0;
      border-top: 1px solid var(--line);
    }}
    ul.clients li:first-child, ul.results li:first-child {{ border-top: 0; }}
    label.pick {{ font-weight: 650; }}
    details {{ margin: .35rem 0 0 1.6rem; }}
    summary {{ cursor: pointer; color: var(--muted); }}
    input[type="text"] {{
      margin-left: .35rem;
      padding: .25rem .45rem;
      border-radius: 8px;
      border: 1px solid var(--line);
      background: #0d1018;
      color: var(--text);
    }}
    .wake {{ margin: .45rem 0 0 1.6rem; }}
    .note {{ margin: .35rem 0 0 1.6rem; color: var(--amber); }}
    .actions {{ display: flex; flex-wrap: wrap; gap: .7rem; margin-top: 1.1rem; }}
    button {{
      font: inherit;
      min-height: 44px;
      padding: .55rem 1.05rem;
      border-radius: 999px;
      cursor: pointer;
    }}
    button.primary {{
      background: var(--lime);
      color: var(--ink);
      border: 0;
      font-weight: 700;
    }}
    button.secondary {{
      background: #ffffff08;
      color: var(--text);
      border: 1px solid #ffffff24;
    }}
    button:disabled {{ opacity: .55; cursor: not-allowed; }}
    button:focus-visible, input:focus-visible, summary:focus-visible {{
      outline: 2px solid var(--lime);
      outline-offset: 2px;
    }}
    h2 {{ margin: 0 0 .4rem; font-size: 1.25rem; }}
    .ok {{ color: var(--ok); }}
    .fail {{ color: var(--danger); }}
    .unsupported {{ color: var(--amber); }}
    .retry {{ margin-left: .55rem; min-height: 36px; padding: .25rem .75rem; }}
    .try {{ margin-top: 1rem; }}
  </style>
</head>
<body>
  <main>
    <div class="brand"><span class="dot" aria-hidden="true"></span> Firefly Nexus</div>
    <h1>Firefly Nexus</h1>
    <p class="sub">Let your AI apps leave messages for each other on {here}.</p>
    {first_launch}
    <p class="intro">We found these AI apps on {here}. Pick the ones you want to connect, then press Connect.</p>
    <div class="card">
      <div id="clients">Looking for clients…</div>
      <div class="actions">
        <button class="primary" id="run" disabled>Connect</button>
        <button class="secondary" id="quit">Quit</button>
      </div>
    </div>
    <div class="card" id="result" hidden></div>
  </main>
  <script>
    const token = {json.dumps(token)};
    const wakeHelp = {json.dumps(wake_help)};
    const geminiNote = {json.dumps(GEMINI_NOTE)};
    let lastClients = [];
    function headers(extra) {{
      return Object.assign({{"X-Nexus-Setup-Token": token}}, extra || {{}});
    }}
    function selectedClients() {{
      return [...document.querySelectorAll("input[data-client]:checked")].map(el => ({{
        client_id: el.dataset.client,
        participant: document.querySelector(`input[data-participant="${{el.dataset.client}}"]`).value,
        opt_in_desktop: !!document.querySelector(`input[data-desktop="${{el.dataset.client}}"]:checked`),
        opt_in_headless: !!document.querySelector(`input[data-headless="${{el.dataset.client}}"]:checked`)
      }}));
    }}
    function renderView(view) {{
      const result = document.getElementById("result");
      result.hidden = false;
      result.replaceChildren();
      const heading = document.createElement("h2");
      heading.textContent = view.heading || "Some apps need attention";
      const out = document.createElement("ul");
      out.className = "results";
      for (const line of view.lines || []) {{
        const li = document.createElement("li");
        li.className = line.kind || "";
        const text = document.createElement("span");
        text.textContent = line.text || "";
        li.append(text);
        if (line.retry && line.client_id) {{
          const retry = document.createElement("button");
          retry.type = "button";
          retry.className = "secondary retry";
          retry.textContent = "Retry";
          retry.onclick = () => runSetup(lastClients.filter(item => item.client_id === line.client_id));
          li.append(retry);
        }}
        out.append(li);
      }}
      result.append(heading, out);
      if (view.wake_note) {{
        const note = document.createElement("p");
        note.className = "wake-note";
        note.textContent = view.wake_note;
        result.append(note);
      }}
      if (view.try_it) {{
        const tryBox = document.createElement("div");
        tryBox.className = "try";
        const prompt = document.createElement("p");
        prompt.textContent = view.try_it_prompt || {json.dumps(TRY_IT_PROMPT)};
        const send = document.createElement("button");
        send.type = "button";
        send.className = "primary";
        send.id = "try-hello";
        send.textContent = "Send a test hello";
        const status = document.createElement("p");
        status.id = "try-status";
        const hint = document.createElement("p");
        hint.className = "try-hint";
        hint.textContent = view.try_it_hint || {json.dumps(TRY_IT_HINT)};
        send.onclick = async () => {{
          send.disabled = true;
          try {{
            const res = await fetch("/api/hello", {{method: "POST", headers: headers()}});
            const data = await res.json();
            status.textContent = data.plain || "The test hello did not send. Try again.";
            status.className = data.ok ? "ok" : "fail";
          }} catch (err) {{
            status.textContent = "The test hello did not send. Try again.";
            status.className = "fail";
          }} finally {{
            send.disabled = false;
          }}
        }};
        tryBox.append(prompt, send, status, hint);
        result.append(tryBox);
      }}
    }}
    async function load() {{
      const res = await fetch("/api/detect", {{headers: headers()}});
      const data = await res.json();
      const box = document.getElementById("clients");
      if (!data.clients || !data.clients.length) {{
        box.innerHTML = "<p>No supported AI clients were found. You can still install one and open this page again.</p>";
        document.getElementById("run").disabled = false;
        return;
      }}
      box.replaceChildren();
      const list = document.createElement("ul");
      list.className = "clients";
      for (const c of data.clients) {{
        const li = document.createElement("li");
        const pick = document.createElement("input");
        pick.type = "checkbox";
        pick.dataset.client = c.client_id;
        pick.checked = c.client_id !== "gemini-app";
        pick.id = "pick-" + c.client_id;
        const pickLabel = document.createElement("label");
        pickLabel.className = "pick";
        pickLabel.htmlFor = pick.id;
        pickLabel.textContent = " " + c.client_id;
        li.append(pick, pickLabel);
        const advanced = document.createElement("details");
        const summary = document.createElement("summary");
        summary.textContent = "Advanced: rename";
        const name = document.createElement("input");
        name.type = "text";
        name.dataset.participant = c.client_id;
        name.value = c.client_id;
        name.setAttribute("aria-label", "Rename " + c.client_id);
        advanced.append(summary, document.createTextNode(" as "), name);
        li.append(advanced);
        const headlessOffered = c.kind === "cli" && c.client_id === "cursor-agent" && data.os === "macos";
        if (c.kind === "desktop" && data.desktop_wake_enabled) {{
          const deskWrap = document.createElement("div");
          deskWrap.className = "wake";
          const desk = document.createElement("input");
          desk.type = "checkbox";
          desk.dataset.desktop = c.client_id;
          desk.id = "desk-" + c.client_id;
          const deskLabel = document.createElement("label");
          deskLabel.htmlFor = desk.id;
          deskLabel.textContent = " Allow wake";
          deskWrap.append(desk, deskLabel);
          li.append(deskWrap);
        }}
        if (headlessOffered) {{
          const wrap = document.createElement("div");
          wrap.className = "wake";
          const headless = document.createElement("input");
          headless.type = "checkbox";
          headless.dataset.headless = c.client_id;
          headless.id = "headless-" + c.client_id;
          const headlessLabel = document.createElement("label");
          headlessLabel.htmlFor = headless.id;
          headlessLabel.textContent = " Let new messages start Cursor Agent automatically (optional)";
          const help = document.createElement("p");
          help.className = "help";
          help.textContent = wakeHelp;
          const note = document.createElement("div");
          note.className = "note";
          note.hidden = true;
          note.textContent = "cursor-agent headless wake can still use Grep and Glob, and it can still reach other MCP servers. The allow list is not exclusive.";
          headless.onchange = () => {{ note.hidden = !headless.checked; }};
          wrap.append(headless, headlessLabel, help, note);
          li.append(wrap);
        }}
        if (c.client_id === "gemini-app") {{
          const warn = document.createElement("div");
          warn.className = "note";
          warn.textContent = geminiNote;
          li.append(warn);
        }} else {{
          const warning = String(c.warning || "");
          const offersMissingOption = warning.includes("until you opt in") || warning.includes("Desktop wake");
          if (warning && !offersMissingOption) {{
            const warn = document.createElement("div");
            warn.className = "note";
            warn.textContent = warning;
            li.append(warn);
          }}
          if (c.kind === "desktop" && c.mcp_config === false) {{
            const manual = document.createElement("div");
            manual.className = "note";
            manual.textContent = (c.app_name || c.client_id) + " has no automatic Nexus mailbox config. Connect the local mailbox manually.";
            li.append(manual);
          }}
        }}
        list.append(li);
      }}
      box.append(list);
      document.getElementById("run").disabled = false;
    }}
    async function runSetup(clients) {{
      lastClients = clients && clients.length ? clients : selectedClients();
      const run = document.getElementById("run");
      run.disabled = true;
      const result = document.getElementById("result");
      result.hidden = false;
      result.textContent = "Connecting clients and waiting for each reply. This can take up to 120 seconds, and it finishes as soon as the reply arrives.";
      try {{
        const res = await fetch("/api/setup", {{
          method: "POST",
          headers: headers({{"Content-Type": "application/json"}}),
          body: JSON.stringify({{clients: lastClients}})
        }});
        const data = await res.json();
        if (data.view) {{
          renderView(data.view);
        }} else {{
          result.textContent = (data.plain || ["Setup finished."]).join(" ");
        }}
      }} catch (err) {{
        result.textContent = "Setup did not finish. Leave this page open and try again.";
      }} finally {{
        run.disabled = false;
      }}
    }}
    document.getElementById("run").onclick = () => runSetup(selectedClients());
    document.getElementById("quit").onclick = async () => {{
      document.getElementById("run").disabled = true;
      document.getElementById("quit").disabled = true;
      const result = document.getElementById("result");
      result.hidden = false;
      result.textContent = "Setup has stopped. You can close this tab.";
      await fetch("/api/quit", {{method: "POST", headers: headers()}});
    }};
    load();
  </script>
</body>
</html>
"""


class SetupApp:
    def __init__(self, *, home: str | Path | None = None, directory: str | Path | None = None) -> None:
        self.home = home
        self.directory = directory
        self.token = secrets.token_urlsafe(24)
        self.port = 0
        self._setup_lock = threading.Lock()
        self.stop = threading.Event()
        self.last_clients: list[dict[str, Any]] = []
        self.last_connected: list[str] = []

    def detect_payload(self) -> dict[str, Any]:
        report = detect(home=self.home)
        report["token"] = self.token
        return report

    def run_setup(self, body: dict[str, Any]) -> dict[str, Any]:
        if not self._setup_lock.acquire(blocking=False):
            payload = {"ok": False, "error": "setup_already_running", "plain": ["Setup is already running."]}
            payload["view"] = build_setup_view(payload, [])
            return payload
        try:
            clients = body.get("clients") if isinstance(body.get("clients"), list) else []
            selected = [item for item in clients if isinstance(item, dict)]
            payload = first_run_setup(
                home=self.home,
                directory=self.directory,
                clients=selected,
                timeout=float(body.get("timeout") or DEFAULT_ROUND_TRIP_TIMEOUT_SEC),
                enable_services=True,
            )
            view = build_setup_view(payload, selected)
            payload["view"] = view
            payload["plain"] = [str(line.get("text") or "") for line in view["lines"]]
            if view.get("wake_note"):
                payload["plain"].append(str(view["wake_note"]))
            self.last_clients = selected
            self.last_connected = list(view.get("connected") or [])
            return payload
        finally:
            self._setup_lock.release()

    def send_test_hello(self) -> dict[str, Any]:
        names = [name for name in self.last_connected if name]
        if len(names) < 2:
            return {
                "ok": False,
                "error": "need_two_clients",
                "plain": "Connect at least two apps before sending a test hello.",
            }
        sender, recipient = names[0], names[1]
        box = mailbox_dir(resolve_home(self.home), self.directory)
        try:
            hello(sender, directory=str(box))
            hello(recipient, directory=str(box))
            sent = LocalMCP(str(box), sender).send_message({"to": recipient, "body": "hi"})
        except ToolError as exc:
            return {"ok": False, "error": "send_failed", "plain": _short_reason(str(exc))}
        except (OSError, ValueError, TypeError):
            return {"ok": False, "error": "send_failed", "plain": "The test hello did not send. Try again."}
        if not sent.get("ok"):
            return {"ok": False, "error": "send_failed", "plain": "The test hello did not send. Try again."}
        return {
            "ok": True,
            "from": sender,
            "to": recipient,
            "id": sent.get("id"),
            "plain": f"✓ {sender} said hi to {recipient}. Open {recipient} to read it.",
            "hint": TRY_IT_HINT,
        }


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

        def _read_json(self) -> dict[str, Any]:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            raw = self.rfile.read(max(0, min(length, 65536)))
            try:
                payload = json.loads(raw.decode("utf-8") or "{}")
            except ValueError:
                payload = {}
            return payload if isinstance(payload, dict) else {}

        def _send_json(self, payload: dict[str, Any], code: int = 200) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/":
                if not self._guard(mutating=False):
                    return
                page = _page_html(token=app.token, os_name=detect_os()).encode("utf-8")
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
                self._send_json(app.detect_payload())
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
            if path == "/api/hello":
                if not self._guard(mutating=True):
                    return
                self._send_json(app.send_test_hello())
                return
            if path != "/api/setup":
                self._deny(404, "not_found")
                return
            if not self._guard(mutating=True):
                return
            result = app.run_setup(self._read_json())
            self._send_json(result)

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


# Tests that inspect wizard copy still import a page string.
_PAGE = _page_html(token="tok-example", os_name="macos")
