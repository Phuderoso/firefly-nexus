"""Shared wake constants. The nudge never interpolates event fields."""

from __future__ import annotations

ADAPTER_IDS = ("webhook", "cli", "desktop-app", "passive")

# 100% static. No sender, recipient, message id, nonce, or body.
FIXED_NUDGE = (
    "You have a new signed message in Nexus. Run read_messages and reply through Nexus."
)

SIG_HEADER = "X-Nexus-Signature"
EVENT_NAME = "nexus.wake"
TOLERANCE_SEC = 300
DEFAULT_COOLDOWN_SEC = 30.0
DEFAULT_PAIR_LIMIT_PER_HOUR = 6
DEFAULT_HOURLY_LIMIT = 30
DEFAULT_ROUND_TRIP_TIMEOUT_SEC = 120.0
MAX_BODY = 64 * 1024
PROBE_AGENT = "nexus-wake-probe"
PING_PREFIX = "NEXUS_WAKE_PING nonce="
PING_INSTRUCTION = (
    "Reply through Nexus with this exact nonce so setup can confirm the round trip. "
    "Then call read_messages."
)

DATA_DIR_NAME = ".firefly-nexus"
WAKE_DIR_NAME = "wake"
CONFIG_NAME = "config.json"
MANIFEST_NAME = "manifest.json"
LOG_NAME = "wake.log"

FORBIDDEN_CLI_FLAGS = frozenset(
    {
        "--dangerously-skip-permissions",
        "--dangerously-allow-all",
        "--yolo",
        "--full-auto",
        "--auto-approve",
        "--skip-permissions",
        "--trust-all-tools",
        "--no-sandbox",
    }
)

SHELL_COMMANDS = frozenset(
    {
        "bash",
        "sh",
        "zsh",
        "fish",
        "dash",
        "csh",
        "tcsh",
        "ksh",
        "pwsh",
        "powershell",
        "cmd",
        "cmd.exe",
        "login",
        "tmux",
    }
)

# Headless argv templates. The nudge is appended as a single argument.
# Flags that skip tool approval are never included.
# Only Claude can be limited to Nexus MCP tools in headless mode.
# Gemini, Codex, and Cursor headless runs are not started by wake.
NEXUS_MCP_TOOLS = (
    "mcp__nexus__read_messages",
    "mcp__nexus__send_message",
    "mcp__nexus__mark_read",
)
HEADLESS_ARGV: dict[str, tuple[str, ...]] = {
    "claude": ("claude", "-p", "--allowedTools", ",".join(NEXUS_MCP_TOOLS)),
}

CLI_BINARIES: dict[str, str] = {
    "claude-code": "claude",
    "gemini-cli": "gemini",
    "codex": "codex",
    "opencode": "opencode",
    "cursor-agent": "cursor-agent",
}

DESKTOP_APPS: dict[str, dict[str, str]] = {
    "gemini-app": {"macos": "Gemini", "windows": "Gemini", "linux": "gemini"},
    "claude-desktop": {"macos": "Claude", "windows": "Claude", "linux": "claude"},
    "chatgpt-desktop": {"macos": "ChatGPT", "windows": "ChatGPT", "linux": "chatgpt"},
    "cursor": {"macos": "Cursor", "windows": "Cursor", "linux": "cursor"},
    "zed": {"macos": "Zed", "windows": "Zed", "linux": "zed"},
}

EPHEMERAL_CLIENTS = frozenset(
    {
        "chatgpt-web",
        "claude-web",
        "gemini-web",
        "grok-web",
    }
)

STRICT_SCHEMA_CLIENTS = frozenset(
    {
        "chatgpt-desktop",
        "chatgpt-web",
        "gemini-app",
        "gemini-cli",
        "gemini-web",
    }
)
