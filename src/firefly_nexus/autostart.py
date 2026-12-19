
"""Portable autostart templates so Firefly Nexus services survive reboots.

firefly-nexus autostart status            read-only: which template fits this OS and whether it is installed
firefly-nexus autostart render            preview on stdout (default, writes nothing)
firefly-nexus autostart render --apply    write the rendered template to --output (atomic UTF-8 write)

Nothing here ever registers, loads or enables a job with the OS scheduler; the
user installs the rendered file with the printed instructions.
Stdlib only; Windows / macOS / Linux.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from firefly_nexus import resilience

PLATFORMS = ("macos", "linux", "windows")
LABEL = "online.firefly-nexus.service"
DEFAULT_ARGS = ("bridge", "watch")
FILENAMES = {
    "macos": LABEL + ".plist",
    "linux": "firefly-nexus.service",
    "windows": "firefly-nexus-task.xml",
}


class AutostartError(ValueError):
    pass


def detect_platform(platform: str | None = None) -> str:
    p = sys.platform if platform is None else platform
    p = p.lower()
    if p in ("macos", "darwin", "mac", "osx"):
        return "macos"
    if p in ("windows", "win32", "win", "cygwin"):
        return "windows"
    if p.startswith("linux"):
        return "linux"
    if platform is None:
        return "linux"  # other POSIX systems can use the systemd --user template as a starting point
    raise AutostartError("unknown platform " + repr(platform) + "; choose one of: " + ", ".join(PLATFORMS))


def default_program() -> list[str]:
    """Interpreter + module form: works even when the console script is not on PATH."""
    return [sys.executable or "python", "-m", "firefly_nexus"]


def _check_args(items: list[str]) -> None:
    for a in items:
        if any(ord(c) < 0x20 or ord(c) == 0x7F for c in a):
            raise AutostartError("arguments must not contain control characters (they break plist/XML output)")


def systemd_quote(arg: str) -> str:
    out = arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    return '"' + out + '"'


def windows_quote(arg: str) -> str:
    if arg and not any(c in arg for c in ' \t"'):
        return arg
    return '"' + arg.replace('"', '\\"') + '"'


def render_macos(program: list[str], args: list[str], workdir: Path | None = None) -> str:
    argv = program + args
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">',
        '<plist version="1.0">',
        "<dict>",
        "  <key>Label</key>",
        "  <string>" + xml_escape(LABEL) + "</string>",
        "  <key>ProgramArguments</key>",
        "  <array>",
    ]
    lines += ["    <string>" + xml_escape(a) + "</string>" for a in argv]
    lines += [
        "  </array>",
        "  <key>RunAtLoad</key>",
        "  <true/>",
        "  <key>KeepAlive</key>",
        "  <dict>",
        "    <key>SuccessfulExit</key>",
        "    <false/>",
        "  </dict>",
        "  <key>ThrottleInterval</key>",
        "  <integer>30</integer>",
    ]
    if workdir is not None:
        lines += ["  <key>WorkingDirectory</key>", "  <string>" + xml_escape(str(workdir)) + "</string>"]
    lines += ["</dict>", "</plist>", ""]
    return "\n".join(lines)


def render_linux(program: list[str], args: list[str], workdir: Path | None = None) -> str:
    argv = program + args
    lines = [
        "[Unit]",
        "Description=Firefly Nexus service (survives reboot and network drops)",
        "After=default.target",
        "StartLimitIntervalSec=0",
        "",
        "[Service]",
        "Type=simple",
        "ExecStart=" + " ".join(systemd_quote(a) for a in argv),
        "Restart=on-failure",
        "RestartSec=10",
    ]
    if workdir is not None:
        wd = str(workdir)
        lines.append('WorkingDirectory="' + wd.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"')
    lines += ["", "[Install]", "WantedBy=default.target", ""]
    return "\n".join(lines)


def render_windows(program: list[str], args: list[str], workdir: Path | None = None) -> str:
    command = program[0]
    arguments = " ".join(windows_quote(a) for a in program[1:] + args)
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">',
        "  <RegistrationInfo>",
        "    <Description>Firefly Nexus service (starts at logon, restarts after failures)</Description>",
        "  </RegistrationInfo>",
        "  <Triggers>",
        "    <LogonTrigger>",
        "      <Enabled>true</Enabled>",
        "    </LogonTrigger>",
        "  </Triggers>",
        "  <Principals>",
        '    <Principal id="Author">',
        "      <LogonType>InteractiveToken</LogonType>",
        "      <RunLevel>LeastPrivilege</RunLevel>",
        "    </Principal>",
        "  </Principals>",
        "  <Settings>",
        "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>",
        "    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>",
        "    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>",
        "    <StartWhenAvailable>true</StartWhenAvailable>",
        "    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>",
        "    <RestartOnFailure>",
        "      <Interval>PT1M</Interval>",
        "      <Count>999</Count>",
        "    </RestartOnFailure>",
        "  </Settings>",
        '  <Actions Context="Author">',
        "    <Exec>",
        "      <Command>" + xml_escape(command) + "</Command>",
        "      <Arguments>" + xml_escape(arguments) + "</Arguments>",
    ]
    if workdir is not None:
        lines.append("      <WorkingDirectory>" + xml_escape(str(workdir)) + "</WorkingDirectory>")
    lines += ["    </Exec>", "  </Actions>", "</Task>", ""]
    return "\n".join(lines)


RENDERERS = {"macos": render_macos, "linux": render_linux, "windows": render_windows}


def install_hint(plat: str, path: str) -> list[str]:
    name = FILENAMES[plat]
    if plat == "macos":
        return [
            'mkdir -p "$HOME/Library/LaunchAgents" && cp "' + path + '" "$HOME/Library/LaunchAgents/' + name + '"',
            'launchctl load "$HOME/Library/LaunchAgents/' + name + '"',
        ]
    if plat == "linux":
        cfg = "$" + "{XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
        return [
            'mkdir -p "' + cfg + '" && cp "' + path + '" "' + cfg + "/" + name + '"',
            "systemctl --user daemon-reload && systemctl --user enable --now " + name,
        ]
    return ['schtasks /Create /TN "Firefly Nexus" /XML "' + path + '"']


def installed_locations(plat: str) -> list[Path]:
    home = Path.home()
    if plat == "macos":
        return [home / "Library" / "LaunchAgents" / FILENAMES[plat]]
    if plat == "linux":
        base = os.environ.get("XDG_CONFIG_HOME")
        return [(Path(base) if base else home / ".config") / "systemd" / "user" / FILENAMES[plat]]
    return []


def render(plat: str, program: list[str] | None = None, args: list[str] | None = None,
           workdir: Path | None = None) -> str:
    prog = list(program) if program else default_program()
    argv = list(DEFAULT_ARGS) if args is None else list(args)
    _check_args(prog + argv + ([str(workdir)] if workdir else []))
    return RENDERERS[plat](prog, argv, workdir)


def write_rendered(path: Path, text: str) -> Path:
    """Atomic UTF-8 write through the resilience layer (symlink refusal, previous file kept on failure)."""
    return resilience.atomic_write_text(path, text)

