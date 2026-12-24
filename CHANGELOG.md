# Changelog

All notable changes to firefly-nexus, the root package and pluggable service hub.
Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

The engine it ships, firefly-bridge, keeps its own history:
https://github.com/Phuderoso/firefly-bridge/blob/main/CHANGELOG.md
(first public release: firefly-bridge 0.4.0, on PyPI since 2026-11-26 UTC).
Version history for readers: https://firefly-nexus.limeprime.online/#changelog

## [Unreleased]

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
