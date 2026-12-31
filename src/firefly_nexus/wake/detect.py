"""Detect installed AI clients and choose a wake adapter. Read-only."""

from __future__ import annotations

import os
import platform
import shutil
from pathlib import Path
from typing import Any

from firefly_nexus.engine.discover import HOSTS, load_config_text
from firefly_nexus.wake.adapters import expected_cli_binary, platform_cli_mode
from firefly_nexus.wake.constants import (
    DESKTOP_APPS,
    EPHEMERAL_CLIENTS,
    STRICT_SCHEMA_CLIENTS,
)
from firefly_nexus.wake.desktop import select_backend
from firefly_nexus.wake.paths import resolve_home

HEADLESS_PERMISSION_WARNING = (
    "cursor-agent headless wake can still use Grep and Glob, and it can still reach other MCP servers. "
    "The allow list is not exclusive."
)


def desktop_wake_allowed() -> bool:
    """Desktop wake stays off for users in 0.4.0 unless the test-only switch is set."""
    return os.environ.get("FIREFLY_NEXUS_WAKE_DESKTOP_TEST") == "1"


def _cli_stem(binary: str) -> str:
    name = Path(binary).name.lower()
    for suffix in (".exe", ".cmd", ".bat"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def detect_os() -> str:
    system = platform.system().lower()
    if system == "darwin":
        return "macos"
    if system == "windows":
        return "windows"
    return "linux"


def _exists(path: Path) -> bool:
    try:
        return path.exists()
    except OSError:
        return False


def _desktop_candidates(home: Path, os_name: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    locations: dict[str, list[Path]] = {
        "gemini-app": [
            Path("/Applications/Gemini.app"),
            home / "Applications" / "Gemini.app",
            home / "AppData" / "Local" / "Programs" / "Gemini" / "Gemini.exe",
        ],
        "claude-desktop": [
            Path("/Applications/Claude.app"),
            home / "Applications" / "Claude.app",
            home / "AppData" / "Local" / "Programs" / "Claude" / "Claude.exe",
            home / ".config" / "Claude",
        ],
        "chatgpt-desktop": [
            Path("/Applications/ChatGPT.app"),
            home / "AppData" / "Local" / "Programs" / "ChatGPT" / "ChatGPT.exe",
        ],
        "cursor": [
            Path("/Applications/Cursor.app"),
            home / "AppData" / "Local" / "Programs" / "cursor" / "Cursor.exe",
            home / ".cursor",
        ],
        "zed": [
            Path("/Applications/Zed.app"),
            home / ".config" / "zed",
        ],
    }
    if os_name == "linux":
        locations["cursor"].append(Path("/usr/bin/cursor"))
        locations["zed"].append(Path("/usr/bin/zed"))
    for client_id, paths in locations.items():
        hit = next((path for path in paths if _exists(path)), None)
        if hit is None:
            continue
        found.append(
            {
                "client_id": client_id,
                "kind": "desktop",
                "path": str(hit),
                "session": "persistent",
                "app_name": DESKTOP_APPS.get(client_id, {}).get(os_name, client_id),
                "mcp_config": client_id in {host["host"] for host in HOSTS},
            }
        )
        if not found[-1]["mcp_config"]:
            found[-1]["warning"] = (
                f"{found[-1]['app_name']} has no automatic Nexus mailbox config. "
                "Desktop wake needs a manually connected mailbox before a round trip can succeed."
            )
    return found


def _cli_candidates() -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    mapping = {
        "claude-code": "claude",
        "gemini-cli": "gemini",
        "codex": "codex",
        "opencode": "opencode",
        "cursor-agent": "cursor-agent",
    }
    for client_id, binary in mapping.items():
        path = shutil.which(binary)
        if not path:
            continue
        found.append(
            {
                "client_id": client_id,
                "kind": "cli",
                "path": path,
                "binary": binary,
                "session": "persistent",
            }
        )
    return found


def _config_clients(home: Path) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for host in HOSTS:
        for rel in host.get("paths") or []:
            path = home / rel
            if not path.is_file():
                continue
            wired = False
            readable = True
            jsonc = False
            bom = False
            try:
                raw = path.read_text(encoding="utf-8")
                bom = raw.startswith("\ufeff")
                if path.suffix.lower() in {".json", ".jsonc"}:
                    data, jsonc = load_config_text(raw.lstrip("\ufeff"))
                    text = str(data)
                    wired = "nexus" in text or "firefly-nexus" in text
            except (OSError, ValueError, UnicodeError):
                readable = False
            found.append(
                {
                    "client_id": host["host"],
                    "kind": "config",
                    "path": str(path),
                    "wired": wired,
                    "readable": readable,
                    "jsonc": jsonc,
                    "bom": bom,
                    "session": "persistent",
                }
            )
            break
    return found


def path_collisions() -> list[dict[str, str]]:
    hits: list[dict[str, str]] = []
    for name in ("nexus", "firefly-nexus"):
        path = shutil.which(name)
        if not path:
            continue
        hits.append({"name": name, "path": path})
    return hits


def choose_adapter(
    client: dict[str, Any],
    *,
    opt_in_desktop: set[str],
    os_name: str,
    opt_in_headless: set[str] | None = None,
) -> dict[str, Any]:
    client_id = str(client.get("client_id") or "")
    if client_id in EPHEMERAL_CLIENTS or client.get("session") == "ephemeral":
        return {
            "adapter": "passive",
            "reason": "ephemeral_web_session",
            "warning": "Browser sessions lose their return path when the tab sleeps or closes.",
            "verified": False,
        }
    if client.get("kind") == "cli":
        binary = str(client.get("binary") or expected_cli_binary(client_id))
        resolved = shutil.which(binary) or binary
        session = str(client.get("tmux_session") or os.environ.get("FIREFLY_NEXUS_WAKE_TMUX_SESSION") or "")
        opted_headless = client_id in (opt_in_headless or set())
        if session and platform_cli_mode() == "tmux":
            mode = "tmux"
        elif opted_headless and _cli_stem(binary) == "cursor-agent" and os_name == "macos":
            mode = "headless"
        elif opted_headless and _cli_stem(binary) == "cursor-agent":
            return {
                "adapter": "passive",
                "reason": "headless_macos_only",
                "warning": "cursor-agent headless wake is available only on macOS in 0.4.0.",
                "verified": False,
            }
        elif opted_headless:
            return {
                "adapter": "passive",
                "reason": "headless_disabled",
                "warning": (
                    "Headless wake is available only for cursor-agent in 0.4.0. "
                    "tmux mode is unchanged for this client."
                ),
                "verified": False,
            }
        else:
            return {
                "adapter": "passive",
                "reason": "headless_opt_in_required",
                "warning": (
                    "No tmux session is set. Headless wake starts a paid unattended run, "
                    "so it stays off until you opt in."
                ),
                "verified": False,
            }
        return {
            "adapter": "cli",
            "cli_mode": mode,
            "cli_binary": resolved,
            "tmux_session": session if mode == "tmux" else "",
            "headless_opt_in": mode == "headless",
            "verified": False,
            "note": HEADLESS_PERMISSION_WARNING if mode == "headless" else "",
            "warning": HEADLESS_PERMISSION_WARNING if mode == "headless" else "",
        }
    if client.get("kind") == "desktop":
        if not desktop_wake_allowed():
            return {
                "adapter": "passive",
                "reason": "desktop_wake_disabled",
                "warning": "Desktop wake is off in 0.4.0 until a real client test enables it.",
                "verified": False,
            }
        if client_id not in opt_in_desktop and client.get("app_name") not in opt_in_desktop:
            return {
                "adapter": "passive",
                "reason": "desktop_opt_in_required",
                "warning": "Desktop wake needs explicit opt-in for this app.",
                "verified": False,
            }
        backend = select_backend()
        probe = backend.probe()
        if not probe.get("ok"):
            return {
                "adapter": "passive",
                "reason": probe.get("reason") or "desktop_unavailable",
                "warning": probe.get("warning") or probe.get("fix") or "Desktop wake is unavailable; falling back to passive.",
                "verified": False,
            }
        chosen = {
            "adapter": "desktop-app",
            "desktop_app": client.get("app_name"),
            "opt_in_desktop": True,
            "verified": False,
        }
        if client.get("warning"):
            chosen["warning"] = client["warning"]
        return chosen
    return {"adapter": "passive", "reason": "no_wake_adapter", "verified": False}


def detect(
    *,
    home: str | Path | None = None,
    opt_in_desktop: list[str] | None = None,
    opt_in_headless: list[str] | None = None,
) -> dict[str, Any]:
    root = resolve_home(home)
    os_name = detect_os()
    graphical = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") or os_name in {"macos", "windows"})
    clients = _desktop_candidates(root, os_name) + _cli_candidates() + _config_clients(root)
    # Deduplicate by client_id, preferring desktop/cli over config-only rows.
    ranked = {"desktop": 0, "cli": 1, "config": 2}
    by_id: dict[str, dict[str, Any]] = {}
    for client in clients:
        current = by_id.get(client["client_id"])
        if current is None or ranked.get(client["kind"], 9) < ranked.get(current["kind"], 9):
            merged = dict(client)
            if current:
                for key in ("wired", "readable", "jsonc", "bom"):
                    if key in current:
                        merged[key] = current[key]
            by_id[client["client_id"]] = merged
        elif current is not None:
            for key in ("wired", "readable", "jsonc", "bom"):
                if key in client:
                    current[key] = client[key]
    opted = {item.strip() for item in (opt_in_desktop or []) if item and item.strip()}
    opted_headless = {item.strip() for item in (opt_in_headless or []) if item and item.strip()}
    chosen = []
    for client in by_id.values():
        plan = choose_adapter(client, opt_in_desktop=opted, opt_in_headless=opted_headless, os_name=os_name)
        row = dict(client)
        row.update(plan)
        row["strict_schema"] = client["client_id"] in STRICT_SCHEMA_CLIENTS
        chosen.append(row)
    chosen.sort(key=lambda item: item["client_id"])
    return {
        "ok": True,
        "desktop_wake_enabled": desktop_wake_allowed(),
        "os": os_name,
        "graphical_session": graphical,
        "clients": chosen,
        "path_collisions": path_collisions(),
        "schema_notes": [
            "OpenAI and Gemini clients need explicit JSON Schema types and may reject loose anyOf/oneOf.",
            "Several clients need a restart before they reload the MCP tool catalog.",
        ],
        "unverified": [
            "gemini CLI headless -p",
            "ChatGPT desktop wake",
            "Cursor / Zed desktop composer labels",
            "Windows UI Automation wake",
            "Linux AT-SPI wake",
            "macOS Accessibility wake",
        ],
    }
