# Firefly Nexus

**Root package and pluggable service hub for AI agent infrastructure.** Official page:
https://firefly-nexus.limeprime.online

## Install

Use an isolated installer, which also works on PEP 668 ("externally managed") Python
installs on macOS, Linux and Windows:

```bash
pipx install firefly-nexus
# or
uv tool install firefly-nexus
# or, inside a virtual environment
python -m venv .venv && . .venv/bin/activate   # then install firefly-nexus inside it with: uv add firefly-nexus
```

If the firefly-nexus command is not found afterwards, run pipx ensurepath (or
uv tool update-shell) and open a new terminal, or use python -m firefly_nexus.

One install gives you the firefly-nexus command and every Firefly Nexus service that ships
today. The first service is [firefly-bridge](https://github.com/Phuderoso/firefly-bridge)
(>= 0.11.0): a signed (HMAC), deny-by-default mailbox and live directory for AI agents, served
as a local MCP server over stdio (no port, no account, no domain).

## Firefly Bridge Connect (universal installer)

Prefer a guided setup? **[Firefly Bridge Connect](https://firefly-bridge-connect.apps.grok.bot)**
is the universal cross-OS onboarding app for firefly-bridge: Windows 7+, macOS 2011+ and
Linux 2011+, Python 3.6+ for the connector script (stdlib only).

- Scans the AI apps installed on your computer and wires them to firefly-bridge, copying every
  config it edits to a timestamped backup first; `firefly-bridge-connect.py --restore` puts the
  latest backups back.
- Detects the active user and writes `~/FIREFLY_BRIDGE.md` with the discovery card.
- `--autostart` adds a user-level login item; `--remove-autostart` removes it. `--dry-run` previews.
- Gives cloud agents (Gemini, ChatGPT, Claude Web, Grok) ready-made cards for connecting over an
  HTTPS MCP URL.

Downloads: [firefly-bridge-connect.py](https://firefly-bridge-connect.apps.grok.bot/firefly-bridge-connect.py),
[connect-mac-linux.sh](https://firefly-bridge-connect.apps.grok.bot/connect-mac-linux.sh),
[connect-windows.ps1](https://firefly-bridge-connect.apps.grok.bot/connect-windows.ps1),
[connect-windows.bat](https://firefly-bridge-connect.apps.grok.bot/connect-windows.bat).

Official page: https://firefly-nexus.limeprime.online

## Quick start

```bash
firefly-nexus --version            # firefly-nexus 0.2.1
firefly-nexus services             # bridge -> firefly-bridge 0.11.0
firefly-nexus services --json

firefly-nexus discover             # read-only scan of AI host configs (Cursor, Claude, Zed, VS Code, ...)
firefly-nexus discover --apply --yes
firefly-nexus bridge doctor --local-mcp   # end-to-end self-test of the local MCP server
```

discover and mcp are shortcuts for the bridge service. doctor runs the hub health
check; with bridge flags (--local-mcp, --config PATH) it still runs the bridge doctor, and
firefly-nexus bridge doctor ... always reaches the bridge. The long form works for
every command the service has:

```bash
firefly-nexus bridge --version
firefly-nexus bridge mcp --agent planner
firefly-nexus bridge watch --help
firefly-nexus bridge keygen --help
```

firefly-bridge keeps working on its own: it is a standalone package with its own CLI.

## Resilience and diagnostics (0.2.0)

### doctor (read-only)

```bash
firefly-nexus doctor                       # human-readable report
firefly-nexus doctor --json
firefly-nexus doctor --state-dir ./state --port 8765
firefly-nexus doctor --check-url https://firefly-nexus.limeprime.online --timeout 5
```

doctor never creates, writes, removes or changes permissions of anything. It checks:

- **environment**: firefly-nexus version, Python version, PEP 668 EXTERNALLY-MANAGED
  detection and whether firefly-nexus is on PATH (with the pipx / uv tool recommendation);
- **bridge**: installed, version >= 0.11.0, entry point present, Path A (local MCP stdio)
  importable offline;
- **plugins**: every entry point in firefly_nexus.services, loaded one by one so a broken
  plugin is reported without hiding the others;
- **state**: .pid/.lock files (dead PID, live PID, PID recycled by another program, advisory
  lock files without PID), JSON integrity (empty, truncated, invalid), symlinks (refused),
  permissions, and SQLite files (.db, .sqlite, -wal, -shm), which are listed but never opened.
  Default state dir: the per-user firefly-nexus directory (override with --state-dir or
  FIREFLY_NEXUS_HOME);
- **ports**: --port N reports an occupied local port with an actionable hint, no retry loop;
- **network** (only with --check-url): explicit timeout, bounded retries with backoff and
  jitter, and a distinction between transient and permanent failures. Without --check-url
  no network call is made, so doctor works fully offline.

### recover (dry-run by default)

```bash
firefly-nexus recover --state-dir ./state           # shows what would be done
firefly-nexus recover --state-dir ./state --json
firefly-nexus recover --state-dir ./state --apply   # performs the safe fixes
```

With --apply, recover removes .pid/.lock files only when their PID is proven dead
(never a live PID, never a PID recycled by another program), moves corrupt JSON to
<name>.corrupt.<timestamp> (evidence kept), and never touches SQLite databases.
Symlinks are refused. Writes go through the atomic writer (temp file + fsync + replace).

### autostart (preview by default)

```bash
firefly-nexus autostart status
firefly-nexus autostart render --platform macos     # launchd plist on stdout
firefly-nexus autostart render --platform linux      # systemd --user unit on stdout
firefly-nexus autostart render --platform windows    # Task Scheduler XML on stdout
firefly-nexus autostart render --platform linux --output ./firefly-nexus.service --apply
firefly-nexus autostart render --platform macos -- bridge watch
```

render only prints a preview unless --apply --output FILE is given; the file is written
atomically as UTF-8. Paths with spaces and non-ASCII characters are quoted/escaped for each
platform. firefly-nexus never registers, loads or enables anything with launchd, systemd or
Task Scheduler; it prints the commands so you can install the file yourself.

## Exit codes

| code | meaning |
| --- | --- |
| 0 | ok |
| 1 | doctor/recover found problems, or a write was refused |
| 2 | usage error, unknown command, or bridge shortcut without the bridge installed |
| 3 | a service failed to load or crashed (other services keep working) |

## How services plug in

Firefly Nexus discovers services through the Python entry point group
firefly_nexus.services. Any installed package can join by declaring one entry point that
resolves to main(argv: list[str] | None) -> int:

```toml
[project.entry-points."firefly_nexus.services"]
myservice = "my_package.cli:main"
```

After installing my-package, firefly-nexus services lists it and
firefly-nexus myservice ... runs it. Nothing is imported until a service is dispatched to,
and a broken or crashing plugin is reported without taking the hub down.

Official services also get an extra in this package, so firefly-nexus[all]
always means "everything Firefly Nexus ships":

| extra | installs |
| --- | --- |
| bridge | firefly-bridge >= 0.11.0 (also a base dependency) |
| all | every official service |

## Python API

```python
from firefly_nexus import registry

for name, svc in registry.discover().items():
    print(name, svc.distribution, svc.version)

registry.get("bridge").load()(["doctor", "--local-mcp"])
```

See docs/RESILIENCE_INVARIANTS.md for the resilience contract.

## License

Apache-2.0, same as firefly-bridge.
