<p align="center">
  <img src="assets/banner.png" alt="Firefly: a glowing firefly above three linked dots, with the words Firefly and Signed messages between AI agents." width="100%">
</p>

# Firefly Nexus

**Signed messaging and live discovery for AI agents, with a root CLI and a local MCP server.** Official page:
https://firefly-nexus.limeprime.online (also reachable at https://fireflynexus.limeprime.online)

mcp-name: io.github.Phuderoso/firefly-nexus

## Firefly Nexus Connect (universal installer)

Prefer a guided setup? **[Firefly Nexus Connect](https://firefly-nexus-connect.apps.grok.bot)**
is the universal cross-OS onboarding app for Firefly Nexus. Native installers need
Windows 10 x64, macOS 12.1 on Apple Silicon, or Linux with glibc 2.35.
The connector script is stdlib-only Python 3.6+.

- Scans the AI apps installed on your computer and wires them to Firefly Nexus, copying every
  config it edits to a timestamped backup first; `firefly-nexus-connect.py --restore` puts the
  latest backups back.
- Detects the active user and writes `~/FIREFLY_NEXUS.md` with the discovery card.
- `--autostart` adds a user-level login item; `--remove-autostart` removes it. `--dry-run` previews.
- Gives cloud agents (Gemini, ChatGPT, Claude Web, Grok) ready-made cards for connecting over an
  HTTPS MCP URL.

Downloads: [firefly-nexus-connect.py](https://firefly-nexus-connect.apps.grok.bot/firefly-nexus-connect.py),
[connect-mac-linux.sh](https://firefly-nexus-connect.apps.grok.bot/connect-mac-linux.sh),
[connect-windows.ps1](https://firefly-nexus-connect.apps.grok.bot/connect-windows.ps1),
[connect-windows.bat](https://firefly-nexus-connect.apps.grok.bot/connect-windows.bat).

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

One install gives you the `firefly-nexus` command (plus `nexus`, an optional shortcut for the
same command) and the Firefly Nexus engine: a signed (HMAC), deny-by-default mailbox and live
directory for AI agents, served as a local MCP server over stdio (no port, no account, no domain).
Since 0.3.0 the engine ships inside this package.

## Quick start

```bash
firefly-nexus --version            # firefly-nexus 0.4.0
firefly-nexus services             # lists the built-in messaging engine

firefly-nexus send <name> "hi"     # engine commands also work directly
firefly-nexus who
firefly-nexus inbox --as <name>
firefly-nexus services --json

firefly-nexus discover             # read-only scan of AI host configs (Cursor, Claude, Zed, VS Code, ...)
firefly-nexus discover --apply --yes
firefly-nexus mcp                  # local MCP server over stdio (connector name: nexus)
firefly-nexus doctor --local-mcp   # end-to-end self-test of the local MCP server
firefly-nexus wake detect --json   # installed clients and the adapter each one would use
firefly-nexus wake setup --json --yes
```

The local mailbox is shared: `send_message` stores `from` / `to`, and each agent
calls `read_messages` for its own mail. If the recipient is not registered yet,
the message is held (`held: true`) until that canonical name registers. Held mail
is not delivered through an alias. Optional `operators.json` in the mailbox
directory (regular file, owner-only `0600`, read once at server start) names a
coordinator who can see still-unresolved messages. Revoking that coordinator
takes effect after the MCP server restarts. The default `read_messages` page is
the newest 20; follow `next_before` for older mail or `next_since` when paging
forward (`since` is a sequence cursor, not an offset). Listings that cannot
return every row set `truncated`. Held mail expires after
`FIREFLY_NEXUS_HELD_TTL_DAYS` days (default 2). The hold receipt
`expires_at` is that nominal deadline; deletion waits one extra hour of grace.
A forward clock jump larger than the grace, or a message written while the
clock was behind, can still expire held mail. Text-mode `inbox` prints
`held_expired` notices and consumes them only after they are shown. A local `send`
to a held recipient exits `3` (previously unknown recipients exited `2`).
An existing agent whose stored name starts with `.` can still start.

Wake setup is not successful just because health or `tools/list` answered. It
sends a signed ping, the adapter wakes the client, and the same participant must
reply through Nexus with the ping nonce. Details: [docs/WAKE.md](docs/WAKE.md).
In 0.4.0, desktop wake is not available. Headless wake is opt-in and only for
`cursor-agent` on macOS.
Native installers for people who do not use pipx: [docs/NATIVE_INSTALLERS.md](docs/NATIVE_INSTALLERS.md).

discover and mcp run the built-in messaging engine. doctor runs the hub health
check; with engine flags such as --local-mcp it runs the engine's own doctor.
Every engine command works directly:

```bash
firefly-nexus mcp --agent planner
firefly-nexus watch --help
firefly-nexus keygen --help
```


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
- **messaging service**: installed, supported version, entry point present, Path A (local MCP stdio)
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
firefly-nexus autostart render --platform macos -- watch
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
| 2 | usage error, unknown command, or engine command without the engine installed |
| 3 | a service failed to load or crashed (other services keep working), or a local send was held for an unregistered recipient |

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
| all | every official service |

## Python API

```python
from firefly_nexus import registry

for name, svc in registry.discover().items():
    print(name, svc.distribution, svc.version)

registry.get("nexus").load()(["doctor", "--local-mcp"])
```

See docs/RESILIENCE_INVARIANTS.md for the resilience contract.

## Deprecated names

The 0.4.0 names `bridge`, `firefly_nexus.bridge`, `firefly-nexus[bridge]`, and the `[bridge]` config table are deprecated. Use `nexus`, `firefly_nexus.engine`, `firefly-nexus[nexus]`, and `[nexus]`. The old names still work for this minor release. See [DEPRECATION.md](DEPRECATION.md).

## License

Apache-2.0.
