# Wake adapters

A client can be connected to Nexus over MCP and still never read a new message
until a human pokes it. Wake adapters close that gap: after Nexus stores a
message, a local listener nudges the recipient so it can call `read_messages`.

Setup never reports success just because `/health` or `tools/list` answered.
`wake=ok` requires a round trip: Nexus sends a signed ping, the adapter wakes
the client, the same participant replies through Nexus with the ping nonce, and
setup confirms that receipt.

## CLI for Connect

All of these commands print JSON when `--json` is set.

```bash
firefly-nexus wake detect --json
firefly-nexus wake setup --json --yes
firefly-nexus wake doctor --json
firefly-nexus wake status --json
firefly-nexus wake restore --json --yes
firefly-nexus wake serve --participant NAME
firefly-nexus wake gui
```

Optional flags:

- `--home DIR` and `--dir MAILBOX` for isolated installs
- `--opt-in-desktop APP` (repeatable) to allow desktop-app wake
- `--opt-in-headless CLIENT` (repeatable) to allow a paid headless wake and to register that participant
- `--timeout SEC` for the round-trip wait (default 120). Setup, doctor, and guided setup return as soon as the reply arrives.
- `--yes` on setup and restore
- `--dry-run` on setup and restore
- `--enable-services` / `--no-enable-services` / `--no-start` on setup
- `--participant NAME` on serve

Connect should treat a non-zero exit as “not fully awake”. Every registered
participant appears in the setup and doctor reports.

## Adapters

| id | When it is chosen | Notes |
| --- | --- | --- |
| `webhook` | The participant has its own HTTP endpoint | Signed POST, no redirects, SSRF checks |
| `cli` | A terminal client is installed | tmux only when a target session is set. Headless wake starts only after explicit opt-in. Claude, Cursor CLI, Gemini CLI, Codex, and OpenCode each get a Nexus-owned profile that allows only Nexus MCP tools. Without that opt-in the client stays passive. |
| `desktop-app` | A graphical app is installed **and** the owner opted in | Types only the fixed nudge. Never overwrites a draft. Never clicks approval dialogs. |
| `passive` | Nothing else can wake the client | Explicit fallback with a visible warning |

Unsupported platforms degrade to `passive` with a warning.

## Safety

- The nudge is exactly: `You have a new signed message in Nexus. Run read_messages and reply through Nexus.`
- The public wake event carries `msg_id`, sender, and recipient. It does not carry the message body.
- HMAC header: `X-Nexus-Signature: t=<unix>,v1=<hex>`. The dry-run flag is inside the signed body.
- Missing, wrong, or stale signatures return 401 and do not wake anyone.
- Replay is keyed by `msg_id`. Cooldown keeps one pending wake instead of dropping the burst.
- Per-pair and hourly limits stop two agents from waking each other forever.
- Secrets are written as 0600 files (Windows: user-only ACL) and are never printed.
- Listeners bind to `127.0.0.1`.
- `send_message` still stores the message if the adapter is down, and returns `wake_failed`.
- `wake.log` rotates at 256 KiB and keeps one previous file, `wake.log.1`.
- `wake restore` unloads services and removes the wake logs, headless diagnostic logs, participant state files, secrets, and URLs created by setup.
- Confirmed setup loads launchd, systemd `--user`, or a user-session Task Scheduler job. Isolated `--home` installs write the files and skip the OS scheduler.

## What is verified

Unit and acceptance tests cover HMAC, replay, the fixed nudge, cooldown, pair
limits, tmux shell refusal, desktop typed errors with a fake backend, the
round-trip gate, adapter-down send, log redaction, and restore.

Headless `cursor-agent` on macOS was verified end to end with a real client:
the signed ping woke the CLI, the client replied through Nexus, and the
round trip completed.

These items stay **unverified** until someone runs them against the real client:

- Cursor project permissions can deny `Read(**)`. `Grep` and `Glob` are not covered by that token, and a deny of `Mcp(*:*)` would also deny Nexus because deny wins over allow. The Cursor headless profile is therefore not an exclusive tool allow list.
- Gemini admin policy denies other MCP servers at a lower priority than the Nexus allow rules. Codex uses a dedicated `CODEX_HOME` that contains only the Nexus server. OpenCode project permissions deny read, edit, and bash; other MCP servers from a global OpenCode config are not exclusively blocked. These headless profiles have not been re-run against the real CLIs in this round.
- A dedicated `CODEX_HOME` does not contain the user's login by itself. Wake links `auth.json` from the real Codex home when that file exists.
- Gemini CLI headless `-p`
- ChatGPT desktop wake
- Cursor and Zed composer labels
- Windows UI Automation wake
- Linux AT-SPI wake
- macOS Accessibility wake against Gemini.app, Claude.app, and similar apps

See also [NATIVE_INSTALLERS.md](NATIVE_INSTALLERS.md).
