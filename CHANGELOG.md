# Changelog

All notable changes to firefly-nexus, the root package and pluggable service hub.
Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

The engine it ships, firefly-bridge, keeps its own history:
https://github.com/Phuderoso/firefly-bridge/blob/main/CHANGELOG.md
(first public release: firefly-bridge 0.4.0, on PyPI since 2026-11-26 UTC).
Version history for readers: https://firefly-nexus.limeprime.online/#changelog

## [Unreleased]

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

[Unreleased]: https://github.com/Phuderoso/firefly-nexus/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/Phuderoso/firefly-nexus/releases/tag/v0.1.0
