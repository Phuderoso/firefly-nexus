"""Loopback guided setup for people who opened the native app with no arguments.

The page binds to 127.0.0.1 only. Mutating requests need a CSRF token, a
loopback Host header, and a matching Origin.
"""

from __future__ import annotations

import json
import secrets
import threading
import tomllib
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from firefly_nexus.engine.discover import (
    ENTRY_NAME,
    HOSTS,
    host_section,
    load_config_text,
)
from firefly_nexus.engine.local_mcp import LocalMCP, ToolError, validate_name
from firefly_nexus.wake.constants import (
    DEFAULT_HOURLY_LIMIT,
    DEFAULT_PAIR_LIMIT_PER_HOUR,
    DEFAULT_ROUND_TRIP_TIMEOUT_SEC,
)
from firefly_nexus.wake.detect import detect, detect_os
from firefly_nexus.wake.firstrun import _host_config_path, first_run_setup
from firefly_nexus.wake.paths import mailbox_dir, resolve_home
from firefly_nexus.wake.store import load_config

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
UNSUPPORTED_CLIENTS = {
    "gemini-app": "Gemini isn't supported yet.",
}
WAKE_NOTE = (
    "Apps don't wake up on their own. A new message waits until you open that app. "
    "(Cursor Agent can start automatically if you turned that on above.)"
)
TRY_IT_HINT = "Next time, just ask any connected AI to message another one by name."
GEMINI_NOTE = "Gemini isn't supported yet."
FAIL_CHECK = "The connection check failed. Try again."
FAIL_MANUAL = "This app needs to be connected manually."
FAIL_UNKNOWN = "Setup couldn't finish for this app. Try again."
FAIL_NAME = "That name can't be used. Pick another name."
FAIL_DUPLICATE = "Two apps can't use the same name."
FAIL_SHARED = "Cursor and Cursor Agent share one config file. Keep the saved name, or rename them together."
REASON_TEXT = {
    "no_round_trip_reply": FAIL_CHECK,
    "wrong_participant": FAIL_CHECK,
    "wake_failed": FAIL_CHECK,
    "adapter_unreachable": FAIL_CHECK,
    "setup_already_running": "Setup is already running.",
}


def _here(os_name: str) -> str:
    return "this Mac" if os_name == "macos" else "this computer"


def _config_host(client_id: str) -> str:
    return "cursor" if client_id == "cursor-agent" else client_id


def _plain_reason(raw: str, *, manual: bool = False) -> str:
    text = " ".join(str(raw or "").split())
    if manual or "manually" in text.lower() or "manual" in text.lower():
        return FAIL_MANUAL
    if text in REASON_TEXT:
        return REASON_TEXT[text]
    if text in {FAIL_CHECK, FAIL_MANUAL, FAIL_UNKNOWN, FAIL_NAME, FAIL_DUPLICATE}:
        return text
    return FAIL_UNKNOWN


def _entry_agent(entry: Any) -> str:
    if not isinstance(entry, dict):
        return ""
    env = entry.get("env") if isinstance(entry.get("env"), dict) else entry.get("environment")
    if isinstance(env, dict):
        return str(env.get("FIREFLY_NEXUS_AGENT") or "").strip()
    return ""


def read_saved_agent(home: str | Path | None, client_id: str) -> str:
    root = resolve_home(home)
    host_id = _config_host(client_id)
    host = next((item for item in HOSTS if item["host"] == host_id), None)
    path = _host_config_path(root, host_id)
    if host is None or path is None or not path.is_file() or path.is_symlink():
        return ""
    try:
        raw = path.read_text(encoding="utf-8")
        if str(host.get("fmt") or "json") == "toml":
            data = tomllib.loads(raw)
            return _entry_agent((data.get("mcp_servers") or {}).get(ENTRY_NAME))
        data, _ = load_config_text(raw.lstrip("\ufeff"))
        node: Any = data
        for key in host_section(host, data):
            node = node.get(key) if isinstance(node, dict) else None
        entry = node.get(ENTRY_NAME) if isinstance(node, dict) else None
        return _entry_agent(entry)
    except (OSError, ValueError, UnicodeError, tomllib.TOMLDecodeError):
        return ""


def _shared_config_paths(home: str | Path | None, client_ids: list[str]) -> set[str]:
    root = resolve_home(home)
    counts: dict[str, int] = {}
    for client_id in client_ids:
        path = _host_config_path(root, _config_host(client_id))
        if path is None:
            continue
        key = str(path)
        counts[key] = counts.get(key, 0) + 1
    return {path for path, count in counts.items() if count > 1}


def try_update_saved_agent(
    home: str | Path | None,
    client_id: str,
    new_name: str,
    *,
    shared_paths: set[str],
) -> str:
    """Update FIREFLY_NEXUS_AGENT when this client uniquely owns a plain JSON config."""
    current = read_saved_agent(home, client_id)
    if not current or current == new_name:
        return current
    root = resolve_home(home)
    host_id = _config_host(client_id)
    host = next((item for item in HOSTS if item["host"] == host_id), None)
    path = _host_config_path(root, host_id)
    if host is None or path is None or not path.is_file() or path.is_symlink():
        return current
    if str(path) in shared_paths or str(host.get("fmt") or "json") == "toml":
        return current
    try:
        raw = path.read_text(encoding="utf-8")
        data, jsonc = load_config_text(raw.lstrip("\ufeff"))
        if jsonc or not isinstance(data, dict):
            return current
        section = host_section(host, data)
        node: Any = data
        for key in section:
            if not isinstance(node.get(key), dict):
                return current
            node = node[key]
        entry = node.get(ENTRY_NAME)
        if not isinstance(entry, dict):
            return current
        env_key = "environment" if isinstance(entry.get("environment"), dict) else "env"
        env = dict(entry.get(env_key) or {})
        env["FIREFLY_NEXUS_AGENT"] = new_name
        entry[env_key] = env
        node[ENTRY_NAME] = entry
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return new_name
    except (OSError, ValueError, UnicodeError):
        return current


def _mailbox_participants(home: str | Path | None, directory: str | Path | None) -> dict[str, dict[str, Any]]:
    box = mailbox_dir(resolve_home(home), directory)
    try:
        data = json.loads((box / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rows = data.get("participants") or {}
    return {str(name): row for name, row in rows.items() if isinstance(row, dict)}


def _mailbox_owners(home: str | Path | None, directory: str | Path | None) -> dict[str, str]:
    owners: dict[str, str] = {}
    for name, row in _mailbox_participants(home, directory).items():
        platform = str(row.get("platform") or "")
        owners[name.casefold()] = platform or name
    return owners


def assign_saved_names(
    home: str | Path | None,
    clients: list[dict[str, Any]],
    *,
    directory: str | Path | None = None,
) -> None:
    """Prefill each client from the agent name in that client's own config file."""
    del directory
    root = resolve_home(home)
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in clients:
        client_id = str(item.get("client_id") or "")
        path = _host_config_path(root, _config_host(client_id))
        key = str(path) if path is not None else client_id
        groups.setdefault(key, []).append(item)
    used: set[str] = set()
    for group in groups.values():
        saved = ""
        for item in group:
            saved = read_saved_agent(home, str(item.get("client_id") or ""))
            if saved:
                break
        if len(group) == 1:
            client_id = str(group[0].get("client_id") or "")
            group[0]["saved_name"] = saved or client_id
            used.add(str(group[0]["saved_name"]).casefold())
            continue
        owner = next(
            (
                item
                for item in group
                if saved and saved.casefold() == str(item.get("client_id") or "").casefold()
            ),
            group[0] if saved else None,
        )
        for item in group:
            client_id = str(item.get("client_id") or "")
            if owner is item and saved:
                item["saved_name"] = saved
            else:
                item["saved_name"] = client_id
            name = str(item["saved_name"])
            if name.casefold() in used:
                name = f"{client_id}-2"
                item["saved_name"] = name
            used.add(name.casefold())


def _clients_share_config(home: str | Path | None, left: str, right: str) -> bool:
    root = resolve_home(home)
    left_path = _host_config_path(root, _config_host(left))
    right_path = _host_config_path(root, _config_host(right))
    return bool(left_path and right_path and left_path == right_path)


def _shared_rename_errors(
    home: str | Path | None,
    selected: list[dict[str, Any]],
    shared_paths: set[str],
) -> list[dict[str, Any]]:
    root = resolve_home(home)
    errors: list[dict[str, Any]] = []
    for item in selected:
        client_id = str(item.get("client_id") or "")
        participant = str(item.get("participant") or client_id).strip() or client_id
        path = _host_config_path(root, _config_host(client_id))
        if path is None or str(path) not in shared_paths:
            continue
        saved = read_saved_agent(home, client_id)
        if saved and participant != saved and participant != client_id:
            errors.append(
                {
                    "client_id": client_id,
                    "name": participant,
                    "reason": FAIL_SHARED,
                    "detail": "shared_config_rename",
                }
            )
    return errors


def validate_selection(
    selected: list[dict[str, Any]],
    *,
    home: str | Path | None = None,
    directory: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Return per-client name errors. Empty means the selection is safe to apply."""
    errors: list[dict[str, Any]] = []
    seen: dict[str, str] = {}
    owners = _mailbox_owners(home, directory)
    for item in selected:
        client_id = str(item.get("client_id") or "").strip()
        raw = str(item.get("participant") or client_id)
        if client_id in UNSUPPORTED_CLIENTS:
            continue
        try:
            name = validate_name(raw)
        except ToolError:
            errors.append(
                {
                    "client_id": client_id,
                    "name": raw,
                    "reason": FAIL_NAME,
                    "detail": "invalid_name",
                }
            )
            continue
        if name in {".", ".."} or set(name) <= {"."}:
            errors.append(
                {
                    "client_id": client_id,
                    "name": name,
                    "reason": FAIL_NAME,
                    "detail": "invalid_name",
                }
            )
            continue
        key = name.casefold()
        if key in seen:
            other_id = seen[key]
            shared = _clients_share_config(home, client_id, other_id)
            saved = read_saved_agent(home, client_id) if shared else ""
            if not (shared and saved and key == saved.casefold()):
                errors.append(
                    {
                        "client_id": client_id,
                        "name": name,
                        "reason": FAIL_DUPLICATE,
                        "detail": "duplicate_name",
                    }
                )
                continue
        seen[key] = client_id
        owner = owners.get(key)
        if owner and owner not in {client_id, name}:
            errors.append(
                {
                    "client_id": client_id,
                    "name": name,
                    "reason": FAIL_DUPLICATE,
                    "detail": "duplicate_name",
                }
            )
    return errors


def _plain_result(item: dict[str, Any]) -> str:
    name = str(item.get("name") or "client")
    wake = str(item.get("wake") or "")
    if wake == "ok":
        return f"✓ {name} connected and replied"
    if wake == "queued_passive":
        return f"✓ {name} connected"
    reason = _plain_reason(str(item.get("reason") or ""))
    return f"✗ {name} couldn't connect: {reason}"


def _line(
    *,
    kind: str,
    client_id: str,
    name: str,
    text: str,
    retry: bool = False,
    detail: str = "",
) -> dict[str, Any]:
    row = {
        "kind": kind,
        "client_id": client_id,
        "name": name,
        "text": text,
        "retry": retry,
    }
    if detail:
        row["detail"] = detail
    return row


def _try_it_fields(connected: list[str], home: str | Path | None) -> dict[str, Any]:
    if len(connected) < 2:
        return {
            "try_it": False,
            "try_it_prompt": "",
            "try_it_from": "",
            "try_it_to": "",
            "try_it_warning": "",
            "try_it_hint": TRY_IT_HINT,
        }
    sender, recipient = connected[0], connected[1]
    warning = ""
    row = (load_config(home).get("participants") or {}).get(recipient) or {}
    if str(row.get("adapter") or "") == "cli" and row.get("headless_opt_in"):
        warning = (
            f"{recipient} has paid Cursor Agent wake on. "
            "This test hello can start a paid Cursor Agent run."
        )
    return {
        "try_it": True,
        "try_it_prompt": f"Send a test hello from {sender} to {recipient}.",
        "try_it_from": sender,
        "try_it_to": recipient,
        "try_it_warning": warning,
        "try_it_hint": TRY_IT_HINT,
    }


def build_setup_view(
    payload: dict[str, Any],
    selected: list[dict[str, Any]] | None = None,
    *,
    home: str | Path | None = None,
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
                _line(
                    kind="unsupported",
                    client_id=client_id,
                    name=participant,
                    text=UNSUPPORTED_CLIENTS[client_id],
                )
            )
            needs_attention = True
            continue
        part = participants.get(participant) or {}
        wake = str(part.get("wake") or "")
        saved = str((configured.get(client_id) or {}).get("saved_agent") or "")
        note = ""
        if saved and saved != participant:
            note = f" This app still uses the name {saved}."
        if client_id in configured and wake in {"ok", "queued_passive"}:
            text = (
                f"✓ {participant} connected and replied"
                if wake == "ok"
                else f"✓ {participant} connected"
            )
            lines.append(
                _line(
                    kind="ok",
                    client_id=client_id,
                    name=participant,
                    text=text + note,
                    detail=saved if note else "",
                )
            )
            connected.append(participant)
            if note:
                needs_attention = True
            continue
        if wake == "ok":
            lines.append(
                _line(
                    kind="ok",
                    client_id=client_id,
                    name=participant,
                    text=f"✓ {participant} connected and replied" + note,
                    detail=saved if note else "",
                )
            )
            connected.append(participant)
            if note:
                needs_attention = True
            continue
        raw = str(
            part.get("reason")
            or (manual.get(client_id) or {}).get("steps")
            or payload.get("error")
            or ""
        )
        reason = _plain_reason(raw, manual=client_id in manual)
        lines.append(
            _line(
                kind="fail",
                client_id=client_id,
                name=participant,
                text=f"✗ {participant} couldn't connect: {reason}",
                retry=True,
                detail=raw,
            )
        )
        needs_attention = True
    heading = "Some apps need attention" if needs_attention or not lines else "All set"
    if payload.get("error") == "setup_already_running":
        heading = "Some apps need attention"
        lines = [
            _line(
                kind="fail",
                client_id="",
                name="",
                text="✗ Setup is already running.",
            )
        ]
        connected = []
    view = {
        "heading": heading,
        "lines": lines,
        "wake_note": WAKE_NOTE,
        "connected": connected,
        **_try_it_fields(connected if heading == "All set" else [], home),
    }
    if heading != "All set":
        view["try_it"] = False
    return view


def merge_setup_views(
    previous: dict[str, Any] | None,
    current: dict[str, Any],
    retried_ids: set[str],
    *,
    home: str | Path | None = None,
) -> dict[str, Any]:
    if not previous or not retried_ids:
        return current
    prev_lines = [line for line in previous.get("lines") or [] if isinstance(line, dict)]
    new_by_id = {
        str(line.get("client_id") or ""): line
        for line in current.get("lines") or []
        if isinstance(line, dict)
    }
    lines: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line in prev_lines:
        client_id = str(line.get("client_id") or "")
        if client_id in retried_ids and client_id in new_by_id:
            lines.append(new_by_id[client_id])
        else:
            lines.append(line)
        if client_id:
            seen.add(client_id)
    for client_id, line in new_by_id.items():
        if client_id and client_id not in seen:
            lines.append(line)
    connected = [str(line.get("name") or "") for line in lines if line.get("kind") == "ok" and line.get("name")]
    needs_attention = any(line.get("kind") != "ok" or "still uses the name" in str(line.get("text") or "") for line in lines)
    heading = "Some apps need attention" if needs_attention or not lines else "All set"
    view = {
        "heading": heading,
        "lines": lines,
        "wake_note": WAKE_NOTE,
        "connected": connected,
        **_try_it_fields(connected if heading == "All set" else [], home),
    }
    if heading != "All set":
        view["try_it"] = False
    return view


def _merge_clients(
    previous: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    by_id = {str(item.get("client_id") or ""): dict(item) for item in previous if item.get("client_id")}
    order = [str(item.get("client_id") or "") for item in previous if item.get("client_id")]
    for item in incoming:
        client_id = str(item.get("client_id") or "")
        if not client_id:
            continue
        by_id[client_id] = dict(item)
        if client_id not in order:
            order.append(client_id)
    return [by_id[client_id] for client_id in order if client_id in by_id]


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
    .sub, .intro, .fine, .help, .wake-note, .try-hint, .try-route {{ color: var(--muted); }}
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
    .detail {{ margin: .25rem 0 0; }}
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
          retry.onclick = () => {{
            lastClients = selectedClients();
            runSetup(lastClients, line.client_id);
          }};
          li.append(retry);
        }}
        if (line.detail) {{
          const detail = document.createElement("details");
          detail.className = "detail";
          const summary = document.createElement("summary");
          summary.textContent = "Details";
          const raw = document.createElement("p");
          raw.className = "help";
          raw.textContent = line.detail;
          detail.append(summary, raw);
          li.append(detail);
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
        prompt.className = "try-route";
        prompt.textContent = view.try_it_prompt || "";
        if (view.try_it_warning) {{
          const warn = document.createElement("p");
          warn.className = "note";
          warn.textContent = view.try_it_warning;
          tryBox.append(prompt, warn);
        }} else {{
          tryBox.append(prompt);
        }}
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
            if (!data.ok) {{
              send.disabled = false;
            }}
          }} catch (err) {{
            status.textContent = "The test hello did not send. Try again.";
            status.className = "fail";
            send.disabled = false;
          }}
        }};
        tryBox.append(send, status, hint);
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
        pick.disabled = c.client_id === "gemini-app";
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
        name.value = c.saved_name || c.client_id;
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
    async function runSetup(clients, retryId) {{
      if (!retryId) {{
        lastClients = clients && clients.length ? clients : selectedClients();
      }} else if (clients && clients.length) {{
        lastClients = clients;
      }}
      const run = document.getElementById("run");
      run.disabled = true;
      const result = document.getElementById("result");
      result.hidden = false;
      result.textContent = "Connecting clients and waiting for each reply. This can take up to 120 seconds, and it finishes as soon as the reply arrives.";
      try {{
        const res = await fetch("/api/setup", {{
          method: "POST",
          headers: headers({{"Content-Type": "application/json"}}),
          body: JSON.stringify({{clients: lastClients, retry: retryId || ""}})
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


def _hello_plain(sender: str, recipient: str, sent: dict[str, Any]) -> str:
    wake = str(sent.get("wake") or sent.get("wake_mode") or "")
    if wake in {"accepted", "ok"}:
        return f"✓ {sender} said hi to {recipient}. {recipient} should start and read it."
    if wake == "wake_failed":
        return (
            f"✓ {sender} said hi to {recipient}. "
            f"The message is waiting, but {recipient} did not start."
        )
    if wake in {"queued_passive", "passive", ""}:
        return f"✓ {sender} said hi to {recipient}. Open {recipient} to read it."
    return f"✓ {sender} said hi to {recipient}. Delivery status: {wake}."


class SetupApp:
    def __init__(self, *, home: str | Path | None = None, directory: str | Path | None = None) -> None:
        self.home = home
        self.directory = directory
        self.token = secrets.token_urlsafe(24)
        self.port = 0
        self._setup_lock = threading.Lock()
        self._hello_lock = threading.Lock()
        self.stop = threading.Event()
        self.last_clients: list[dict[str, Any]] = []
        self.last_connected: list[str] = []
        self.last_view: dict[str, Any] | None = None
        self.hello_sent = False

    def detect_payload(self) -> dict[str, Any]:
        report = detect(home=self.home)
        assign_saved_names(self.home, list(report.get("clients") or []))
        report["token"] = self.token
        return report

    def run_setup(self, body: dict[str, Any]) -> dict[str, Any]:
        if not self._setup_lock.acquire(blocking=False):
            payload = {"ok": False, "error": "setup_already_running", "plain": ["Setup is already running."]}
            payload["view"] = build_setup_view(payload, [], home=self.home)
            return payload
        try:
            clients = body.get("clients") if isinstance(body.get("clients"), list) else []
            incoming = [item for item in clients if isinstance(item, dict)]
            retry_id = str(body.get("retry") or "").strip()
            selected = _merge_clients(self.last_clients, incoming) if retry_id and self.last_clients else incoming
            selected = [item for item in selected if str(item.get("client_id") or "") not in UNSUPPORTED_CLIENTS]
            errors = validate_selection(selected, home=self.home, directory=self.directory)
            if errors:
                lines = [
                    _line(
                        kind="fail",
                        client_id=str(item.get("client_id") or ""),
                        name=str(item.get("name") or ""),
                        text=f"✗ {item.get('name') or item.get('client_id')} couldn't connect: {item.get('reason')}",
                        retry=True,
                        detail=str(item.get("detail") or ""),
                    )
                    for item in errors
                ]
                view = {
                    "heading": "Some apps need attention",
                    "lines": lines,
                    "wake_note": WAKE_NOTE,
                    "connected": [],
                    "try_it": False,
                    "try_it_prompt": "",
                    "try_it_hint": TRY_IT_HINT,
                }
                return {"ok": False, "error": "invalid_names", "view": view, "plain": [line["text"] for line in lines]}
            detected_ids = [str(item.get("client_id") or "") for item in detect(home=self.home).get("clients") or []]
            shared = _shared_config_paths(self.home, detected_ids)
            shared_errors = _shared_rename_errors(self.home, selected, shared)
            if shared_errors:
                lines = [
                    _line(
                        kind="fail",
                        client_id=str(item.get("client_id") or ""),
                        name=str(item.get("name") or ""),
                        text=f"✗ {item.get('name') or item.get('client_id')} couldn't connect: {item.get('reason')}",
                        retry=True,
                        detail=str(item.get("detail") or ""),
                    )
                    for item in shared_errors
                ]
                view = {
                    "heading": "Some apps need attention",
                    "lines": lines,
                    "wake_note": WAKE_NOTE,
                    "connected": [],
                    "try_it": False,
                    "try_it_prompt": "",
                    "try_it_hint": TRY_IT_HINT,
                }
                return {"ok": False, "error": "shared_config_rename", "view": view, "plain": [line["text"] for line in lines]}
            saved_after: dict[str, str] = {}
            for item in selected:
                client_id = str(item.get("client_id") or "")
                participant = str(item.get("participant") or client_id).strip() or client_id
                saved_after[client_id] = try_update_saved_agent(
                    self.home,
                    client_id,
                    participant,
                    shared_paths=shared,
                ) or read_saved_agent(self.home, client_id)
            try:
                payload = first_run_setup(
                    home=self.home,
                    directory=self.directory,
                    clients=selected,
                    timeout=float(body.get("timeout") or DEFAULT_ROUND_TRIP_TIMEOUT_SEC),
                    enable_services=True,
                )
            except (OSError, ValueError, TypeError, ToolError):
                view = {
                    "heading": "Some apps need attention",
                    "lines": [
                        _line(
                            kind="fail",
                            client_id="",
                            name="",
                            text="✗ Setup couldn't finish. Try again.",
                            retry=False,
                        )
                    ],
                    "wake_note": WAKE_NOTE,
                    "connected": [],
                    "try_it": False,
                    "try_it_prompt": "",
                    "try_it_hint": TRY_IT_HINT,
                }
                return {"ok": False, "error": "setup_failed", "view": view, "plain": [view["lines"][0]["text"]]}
            for row in payload.get("configured") or []:
                client_id = str(row.get("client_id") or "")
                row["saved_agent"] = read_saved_agent(self.home, client_id) or saved_after.get(client_id) or ""
            view = build_setup_view(payload, selected, home=self.home)
            payload["view"] = view
            payload["plain"] = [str(line.get("text") or "") for line in view["lines"]]
            if view.get("wake_note"):
                payload["plain"].append(str(view["wake_note"]))
            self.last_clients = selected
            self.last_connected = list(view.get("connected") or [])
            self.last_view = view
            self.hello_sent = False
            return payload
        finally:
            self._setup_lock.release()

    def send_test_hello(self) -> dict[str, Any]:
        with self._hello_lock:
            if self.hello_sent:
                return {
                    "ok": False,
                    "error": "hello_already_sent",
                    "plain": "A test hello was already sent for this setup.",
                }
            names = [name for name in self.last_connected if name]
            if len(names) < 2:
                return {
                    "ok": False,
                    "error": "need_two_clients",
                    "plain": "Connect at least two apps before sending a test hello.",
                }
            self.hello_sent = True
        sender, recipient = names[0], names[1]
        box = mailbox_dir(resolve_home(self.home), self.directory)
        try:
            sent = LocalMCP(str(box), sender).send_message({"to": recipient, "body": "hi"})
        except ToolError as exc:
            with self._hello_lock:
                self.hello_sent = False
            return {"ok": False, "error": "send_failed", "plain": str(exc)}
        except (OSError, ValueError, TypeError):
            with self._hello_lock:
                self.hello_sent = False
            return {"ok": False, "error": "send_failed", "plain": "The test hello did not send. Try again."}
        if not sent.get("ok"):
            with self._hello_lock:
                self.hello_sent = False
            return {"ok": False, "error": "send_failed", "plain": "The test hello did not send. Try again."}
        return {
            "ok": True,
            "from": sender,
            "to": recipient,
            "id": sent.get("id"),
            "wake": sent.get("wake") or sent.get("wake_mode") or "passive",
            "plain": _hello_plain(sender, recipient, sent),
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
