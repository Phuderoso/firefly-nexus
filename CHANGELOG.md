# Changelog

All notable changes to firefly-nexus, the root package and pluggable service hub.
Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

The engine it ships, firefly-bridge, keeps its own history:
https://github.com/Phuderoso/firefly-bridge/blob/main/CHANGELOG.md
(first public release: firefly-bridge 0.4.0, on PyPI since 2026-11-26 UTC).
Version history for readers: https://firefly-nexus.limeprime.online/#changelog

## [Unreleased]

### Added

- The local MCP mailbox holds a message when the recipient name is not in the directory yet (`held: true`, `recipient_unresolved: true`) instead of rejecting it. Ambiguous names, invalid names, and messages to self are still refused. Each agent reads its own mail; `read_messages` and `mark_read` accept optional `as` / `recipient`. Read state is per reader (`read_by`). A coordinator named in a private `operators.json` can see still-unresolved messages and may read as another participant. Listings that page set `truncated` and a stable `next_since` or `next_before` cursor. The default `read_messages` page is the newest 20. Held mail expires with the mailbox TTL. Revoking a coordinator takes effect after the MCP server restarts. An existing agent whose name starts with `.` can still start.

### Changed

- A local CLI send to a held recipient now exits `3`. It used to exit `2` when the recipient was unknown.
- `read_messages` documents `before` / `next_before` for the default newest page. `since` is a stable sequence cursor, not an offset. A cursor is omitted when only already-read messages remain. The mailbox persists its sequence counter. Held mail expires after `FIREFLY_NEXUS_HELD_TTL_DAYS` (default 2).
- Held-mail expiry is logged, the hold receipt includes `held_ttl_seconds` and `expires_at`, and the sender sees a `held_expired` notice on the next read. The TTL is stored on the message, clamped between 1 hour and 7 days, and a future timestamp is never expired. Empty `aliases` still falls back to `apelidos`.
- Text-mode `inbox` prints a `Notices:` section for `held_expired` (recipient, id, expiry time) and consumes a notice only after it has been shown. `read_messages` keeps notices until `ack_notices` is true. Unread notices expire after 7 days and are capped at 50 per sender. Held mail stored before this change without a TTL uses the default 2-day TTL. `expires_at` is the nominal TTL deadline and does not include the extra 1-hour grace before deletion. A forward clock jump larger than that grace, or a message written while the clock was behind, can still expire held mail.
- CLI `inbox` flushes stdout before acknowledging `held_expired` notices, and skips the ack if the flush fails. Notices are acknowledged by the ids that were shown, so a notice that arrives during printing stays available. `read_messages` with `ack_notices: true` also acknowledges only the notices returned in that reply.

- The native-app setup page uses the Firefly Nexus dark theme, clearer client checkboxes, and result lines that say which apps connected. Gemini is marked as not supported yet. After a full success, the page can send a local test hello between the first two connected apps.
- Guided setup Retry keeps the other selected apps and their wake opt-ins. Duplicate or invalid names are rejected before any config is written. Test hello is limited to one send per setup run and reports wake delivery honestly.
- After a reload, Cursor and Cursor Agent no longer share one prefilled mailbox name. Retry redraws every result row. A failed test hello can be sent again.
- Setup prefills each app from the agent name in that app's current config file, including after a rename.

- The built-in messaging engine is the `nexus` service (`firefly-nexus nexus …`). Autostart templates now run `nexus watch`.
- The engine package is `firefly_nexus.engine`. Documented extras use `firefly-nexus[nexus]`. Config files use the `[nexus]` table.
- Public Python names: `Nexus` (session helper), `NexusConfig`, and `join_nexus`.
- Example hostnames use `nexus.example.com`. The OpenAI-compatible sample is `examples/ecosystems/openai-compatible/tools.py`.
- Worker and REST metadata point at this repository.

### Deprecated

These 0.4.0 identifiers still work for this minor release and are not documented as current names. Using the CLI alias prints a warning.

- `firefly-nexus bridge …` (needed so autostart and service files written by 0.4.0 keep running)
- `firefly_nexus.bridge` import path
- `[bridge]` config table
- `firefly-nexus[bridge]` extra
- doctor JSON key `checks.bridge` (same object as `checks.nexus`)
- Python aliases `Bridge`, `BridgeConfig`, and `join_bridge`

### Breaking

- `firefly-nexus services` and `firefly-nexus services --json` report the built-in engine as `nexus` instead of `bridge`.

The published plugin Phuderoso/firefly-nexus-plugin v0.1.5 pins `firefly-nexus==0.4.0` and starts the server with `firefly_nexus.cli.main(["mcp", ...])`. That entry point is unchanged.

## [0.4.0] - 2026-12-30

### Added

- Guided setup connects selected clients: creates the participant, registers the Nexus MCP server with a backup, then sets up wake and runs the round trip.
- Wake listeners answer a signed event immediately and perform the wake in the background.
- Pluggable wake adapters (`webhook`, `cli`, `desktop-app`, `passive`). Desktop wake is not available to users in 0.4.0.
- `firefly-nexus wake detect|setup|doctor|status|restore|serve` with `--json` for Firefly Nexus Connect.
- Round-trip gate: setup and doctor report `wake=ok` only after the same participant replies through Nexus with the ping nonce.
- Native installer workflow for a Windows `.exe`, macOS `.dmg`/`.app`, and Linux `.AppImage`, with checksums and unsigned-build notes. Minimums: Windows 10 x64, macOS 12.1 on Apple Silicon, Linux glibc 2.35.
- Guided setup page on `127.0.0.1` when the native app is opened with no arguments.
- Confirmed wake setup loads and starts user services; restore unloads them.
- Bounded `wake.log` rotation; restore removes the wake logs.

### Changed

- `doctor` user-facing text says Nexus instead of bridge.
- Local `send_message` still stores the message when a wake adapter is down, and returns `wake_failed` instead of claiming the recipient was notified.
- macOS composer lookup stores `entire contents` before iterating, and a total lookup failure is reported instead of `no_composer`.
- Wake services persist a PATH that includes Homebrew and other user binary directories.
- Isolated restore unloads a launchd job only when that job belongs to the isolated home.
- Client config restore removes only the Nexus entry setup added and keeps later edits.
- Headless wake in 0.4.0 is opt-in and limited to `cursor-agent` on macOS, with the permission warning shown at opt-in. Gemini, Codex, Claude, and OpenCode stay on tmux or passive.
- Cursor headless wake approves only the Nexus MCP server with `cursor-agent mcp enable nexus` and checks `mcp list`.
- Local MCP mailbox resolution honors `FIREFLY_NEXUS_HOME`, and headless profiles always set `FIREFLY_NEXUS_LOCAL_DIR`.
- Untitled Gemini `AXSystemDialog` windows that only contain an empty hosting view are not treated as blocking dialogs.
- Wake restore removes leftover secret files and the headless profile directory.
- Setup, doctor, and guided setup wait up to 120 seconds for a round-trip reply and return as soon as it arrives.
- `wake setup --opt-in-headless` registers that participant on a fresh home.
- Wake restore removes participant state files and headless diagnostic logs.
- The guided setup Quit button confirms on screen, and the page no longer offers wake options that are turned off.
- Restore of a TOML config removes only the Nexus tables and keeps later user sections.
- A frozen macOS service runs from a complete copy of the app bundle.
- Desktop wake stays off for users in 0.4.0 unless a test-only switch is set.
- Headless diagnostic logs keep exit status and timing by default. Full output needs `--headless-debug`.
- The Linux AppImage is built on Ubuntu 22.04.
- File locks use a Windows-safe helper so native Windows can import and lock without an fcntl shim.
- Public docs use Firefly Nexus wording for the built-in messaging engine, point GitHub and PyPI links at this repository, and drop the removed community notes under `docs/community/aura`. Compatibility identifiers such as the `bridge` service name, `firefly_nexus.bridge`, and `firefly-nexus[bridge]` are unchanged.

## 0.3.4 (2026-12-24)

- `doctor` output uses neutral wording ("messaging service", "local stdio connector") instead of internal names.
- `send_message` description and the unknown-recipient error are neutral and no longer list every registered peer; closest matches are still suggested.

## [0.3.3] - 2026-12-24

### Changed

- `list_participants` description is neutral: it lists the agents registered in the local directory on this computer, and no longer tells the model to call the tool when the user asks who is available.
- The other tool descriptions and the server `instructions` were reviewed with the same rule: they say what the tool does, without "call this when" or "call this whenever".

## [0.3.2] - 2026-12-24

### Changed

- Every local MCP tool has a `title`.
- Tool annotations state `readOnlyHint`, `destructiveHint` and `openWorldHint` explicitly. `send_message` and `update_profile` set `destructiveHint: true`, because a delivered message cannot be recalled and a profile update replaces or clears the previous aliases, role or platform.
- `find_agent` and `send_message` descriptions are neutral: they say what the tool does, without telling the model to call it whenever the user asks or before saying a contact does not exist.
- Server `instructions` and `find_agent` say the local server reaches agents on this computer, and no longer promise reach across platforms, apps and environments.
- `send_message` reports every missing required field (`to`, `body`) in one error.

## [0.3.1] - Unreleased

### Added

- Public registry files for Firefly Nexus: `server.json` (MCP Registry name `io.github.Phuderoso/firefly-nexus`, PyPI package `firefly-nexus`, stdio via `firefly-nexus mcp`), `glama.json`, and `.github/workflows/mcp-registry-publish.yml` (runs on a published release).
- `~/.firefly-nexus/.nexus-manifest.json` records the files and directories the package creates inside `~/.firefly-nexus/`. `firefly-nexus clean-data` removes only the paths listed there, never the folder itself and never anything else.

### Changed

- Local data lives only in `~/.firefly-nexus/` (`local-mailbox`, `registry.json`, `CONTACTS.md`, keys). The mailbox directory variable is `FIREFLY_NEXUS_LOCAL_DIR`.
- Configuration lives in `~/.config/firefly-nexus/config.toml`; environment overrides use `FIREFLY_NEXUS_*` only.
- The watch LaunchAgent is `com.firefly-nexus.watch.plist`; the printed systemd unit runs `firefly-nexus watch`.
- If `~/.firefly-nexus/` already exists, the package creates only its own files there, keeps the existing folder permissions, and does not overwrite a file it did not create.
- Texts that agents read (MCP `instructions`, contact snippets, README, `llms.txt`) name `firefly-nexus` and `nexus`.
- PyPI summary, keywords and project URLs updated; the `Bridge` project URL is removed. The README carries `mcp-name: io.github.Phuderoso/firefly-nexus`.

## [0.3.0] - Unreleased

### Added

- The Firefly Nexus engine (formerly the firefly-bridge package) now ships inside firefly-nexus as `firefly_nexus.bridge`, with the local MCP server, the hosted-mailbox client, discovery and the GitHub comment channel scripts (`channel`, `channel-gh`, `channel-keygen`, `channel-knock`, `channel-call`).
- Engine commands work directly: `firefly-nexus send`, `firefly-nexus who`, `firefly-nexus inbox`, `firefly-nexus serve`, and the other engine subcommands. `firefly-nexus bridge <command>` keeps working.
- Optional shortcut command `nexus`, the same CLI as `firefly-nexus`. `firefly-nexus` stays the documented command.

### Changed

- firefly-nexus no longer depends on firefly-bridge. The extras `bridge` and `all` stay available and install nothing extra.
- The `bridge` service is built in. If the compatibility package firefly-bridge is installed too, the built-in engine is used; other plugins named `bridge` keep priority.
- `discover --apply` writes the MCP connector entry as `nexus`, pointing at the absolute path of `firefly-nexus`. Existing `firefly-bridge` entries are treated as already wired and left unchanged.
- The local MCP server reports its name as `nexus`.
- README and project URL `Connect` now point to Firefly Nexus Connect: https://firefly-nexus-connect.apps.grok.bot
- Data paths are unchanged: `~/.firefly-bridge/`, `~/.config/firefly-bridge/`, `FIREFLY_BRIDGE_*`.

## [0.2.1] - 2026-12-23

### Changed

- Dependency raised to firefly-bridge >= 0.11.0 (public send/who/inbox CLI, alias-aware
  contact directory, --body-file/stdin, closest-alias suggestions, check_reply_cmd receipts).
  doctor and services use the new minimum.
- README links Firefly Bridge Connect, the universal cross-OS onboarding app
  (https://firefly-bridge-connect.apps.grok.bot), and the official page
  https://firefly-nexus.limeprime.online.

## [0.2.0] - 2026-12-19

Resilience and infrastructure.

### Added

- New hub command firefly-nexus doctor (read-only): environment and PEP 668 / PATH detection,
  firefly-bridge presence and version >= 0.10.0, per-plugin load isolation, stale or recycled
  PID/lock detection, JSON integrity, symlink refusal, SQLite files never opened, optional
  --port check and optional --check-url probe with explicit timeout, bounded backoff and
  transient/permanent classification. Human output and --json.
- doctor with bridge flags (--local-mcp, --config) keeps running the bridge doctor as in 0.1.0.
- New firefly-nexus recover [--state-dir DIR] [--apply] [--json]: dry-run by default; --apply
  removes only proven-dead PID files and quarantines corrupt JSON as .corrupt.<timestamp>;
  SQLite files and live/recycled PIDs are never touched.
- New firefly-nexus autostart [status|render] for macOS launchd, Linux systemd --user and
  Windows Task Scheduler: status is read-only, render is a preview unless --apply --output FILE.
- Plugin isolation: runtime crashes inside a service are reported as one clean line without a
  raw traceback, exit code 3 (same as load failures in 0.1.0); broken entry point metadata
  never hides healthy services.
- Dependency raised to firefly-bridge >= 0.10.0.
- Install docs lead with pipx / uv tool (works on PEP 668 systems).
- MANIFEST.in excludes *.py[cod] and __pycache__ from source distributions.

## [0.1.0] - 2026-12-17

First release of Firefly Nexus. GitHub Release v0.1.0 on 2026-12-17; on PyPI since
2026-12-17 12:06 UTC (05:06 PT).

### Added

- Root CLI `firefly-nexus`: `--version`, `services [--json]`, and `firefly-nexus <service> [args...]` to dispatch to any installed service.
- Shortcuts `discover`, `doctor` and `mcp` for the bridge service.
- Pluggable services through the Python entry point group `firefly_nexus.services`; nothing is imported until a service is dispatched, and a broken plugin is reported without taking the hub down.
- First service: firefly-bridge (>= 0.9.1), also the `bridge` and `all` extras.
- Python API: `firefly_nexus.registry.discover()` and `registry.get(name)`.
- Apache-2.0, Python 3.11+.

[Unreleased]: https://github.com/Phuderoso/firefly-nexus/compare/v0.2.1...HEAD
[0.2.1]: https://github.com/Phuderoso/firefly-nexus/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/Phuderoso/firefly-nexus/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/Phuderoso/firefly-nexus/releases/tag/v0.1.0
