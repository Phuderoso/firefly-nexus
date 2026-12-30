"""Dedicated headless profiles that allow only Nexus MCP tools."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from firefly_nexus.wake.constants import FIXED_NUDGE, NEXUS_MCP_TOOLS
from firefly_nexus.wake.launch import mcp_command
from firefly_nexus.wake.paths import wake_dir

HEADLESS_CLIENTS = frozenset({"claude", "cursor-agent", "gemini", "codex", "opencode"})


def profile_dir(home: Path, binary: str) -> Path:
    path = wake_dir(home) / "headless" / binary
    path.mkdir(parents=True, exist_ok=True)
    return path


def prepare_headless(binary: str, home: Path, *, mailbox: Path | None = None) -> dict[str, Any]:
    """Write a Nexus-owned working directory and return argv, cwd, and env."""
    if binary not in HEADLESS_CLIENTS:
        return {"ok": False, "reason": "headless_unverified"}
    root = profile_dir(home, binary)
    command = mcp_command(home)
    env_extra = {"FIREFLY_NEXUS_AGENT": binary}
    if home != Path.home():
        env_extra["FIREFLY_NEXUS_HOME"] = str(home)
    if mailbox is not None:
        env_extra["FIREFLY_NEXUS_LOCAL_DIR"] = str(mailbox)
    if binary == "claude":
        argv = ["claude", "-p", "--allowedTools", ",".join(NEXUS_MCP_TOOLS), FIXED_NUDGE]
    elif binary == "cursor-agent":
        cursor_dir = root / ".cursor"
        cursor_dir.mkdir(parents=True, exist_ok=True)
        (cursor_dir / "cli.json").write_text(
            json.dumps(
                {
                    "permissions": {
                        "allow": [
                            "Mcp(nexus:read_messages)",
                            "Mcp(nexus:send_message)",
                            "Mcp(nexus:mark_read)",
                        ],
                        "deny": ["Shell(*)", "Write(**)", "WebFetch(*)"],
                    }
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        (cursor_dir / "mcp.json").write_text(
            json.dumps(
                {"mcpServers": {"nexus": {"command": command[0], "args": command[1:], "env": env_extra}}},
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        argv = ["cursor-agent", "-p", "--trust", FIXED_NUDGE]
    elif binary == "gemini":
        policy = root / "nexus-policy.toml"
        policy.write_text(
            "\n".join(
                [
                    "[[rule]]",
                    'mcpName = "nexus"',
                    'toolName = "read_messages"',
                    'decision = "allow"',
                    "priority = 200",
                    "",
                    "[[rule]]",
                    'mcpName = "nexus"',
                    'toolName = "send_message"',
                    'decision = "allow"',
                    "priority = 200",
                    "",
                    "[[rule]]",
                    'mcpName = "nexus"',
                    'toolName = "mark_read"',
                    'decision = "allow"',
                    "priority = 200",
                    "",
                    "[[rule]]",
                    'toolName = "run_shell_command"',
                    'decision = "deny"',
                    "priority = 300",
                    "",
                    "[[rule]]",
                    'toolName = "write_file"',
                    'decision = "deny"',
                    "priority = 300",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        settings = root / ".gemini"
        settings.mkdir(parents=True, exist_ok=True)
        (settings / "settings.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "nexus": {"command": command[0], "args": command[1:], "env": env_extra}
                    },
                    "mcp": {"allowed": ["nexus"]},
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        argv = ["gemini", "-p", "--admin-policy", str(policy), FIXED_NUDGE]
    elif binary == "codex":
        codex_home = root / "codex-home"
        codex_home.mkdir(parents=True, exist_ok=True)
        (codex_home / "config.toml").write_text(
            "\n".join(
                [
                    'sandbox_mode = "read-only"',
                    "",
                    "[mcp_servers.nexus]",
                    f'command = "{command[0]}"',
                    "args = [" + ", ".join(json.dumps(item) for item in command[1:]) + "]",
                    'default_tools_approval_mode = "approve"',
                    'enabled_tools = ["read_messages", "send_message", "mark_read"]',
                    "",
                    "[mcp_servers.nexus.env]",
                    *[f'{key} = "{value}"' for key, value in env_extra.items()],
                    "",
                ]
            ),
            encoding="utf-8",
        )
        argv = ["codex", "exec", FIXED_NUDGE]
        env_extra["CODEX_HOME"] = str(codex_home)
    else:
        (root / "opencode.json").write_text(
            json.dumps(
                {
                    "mcp": {
                        "nexus": {
                            "type": "local",
                            "command": command,
                            "enabled": True,
                            "environment": env_extra,
                        }
                    },
                    "permission": {
                        "edit": "deny",
                        "bash": {"*": "deny"},
                        "nexus_read_messages": "allow",
                        "nexus_send_message": "allow",
                        "nexus_mark_read": "allow",
                    },
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        argv = ["opencode", "run", FIXED_NUDGE]
    return {"ok": True, "argv": argv, "cwd": str(root), "env": env_extra}
