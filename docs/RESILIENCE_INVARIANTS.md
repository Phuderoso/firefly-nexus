# Firefly Nexus 0.2.0 — Resilience & Infrastructure Invariants

This document defines the resilience contract for `firefly-nexus 0.2.0` on Windows, macOS, and Linux, aligned with the Co-Pilot verification gate.

## 1. Atomic State & Corruption Tolerance
- Every state or config read tolerates missing, empty, truncated, invalid JSON, or missing required keys without raising raw tracebacks.
- Read-only checks (`doctor`, `recover` without `--apply`) never mutate disk.
- Recovery (`recover --apply`) preserves forensic evidence by quarantining corrupt JSON files to `<filename>.corrupt.<timestamp>` (leaving callers/services to recreate defaults cleanly on next run).
- Every state or config write is atomic (temporary file in the same directory, `encoding="utf-8"`, `flush()`, `os.fsync()`, `os.replace()`).
- Unexpected symlinks are refused on read, write, lock, and quarantine operations (`SymlinkRefusedError`).
- Write failures (`PermissionError`, `ENOSPC`, `OSError`) clean up temporary files and never corrupt an existing valid file.

## 2. Reboots, Stale Locks/PIDs, Ports, and Databases
- Stale `.pid` / `.lock` detection checks both PID liveness and process identity (`cmd` metadata when available), never killing or misidentifying a recycled PID belonging to another program.
- Platform note: on Windows (`win32`), `get_process_cmdline()` returns `None` under Python stdlib without external tools (WMI/`psutil`), so Windows PID checks rely on liveness (treating `ERROR_ACCESS_DENIED` as alive) and Windows coverage in CI is verified via static AST checks and mocks until tested on a native Windows host.
- Occupied port detection reports a clear, actionable diagnostic without silent overwrites or infinite retry loops.
- SQLite databases (`.db`, `.sqlite`, `.sqlite3`, `-wal`, `-shm`) are never touched or modified by generic state recovery.

## 3. Network Instability & Offline-First Behavior
- Network/remote operations use explicit timeouts and bounded retries with exponential backoff and jitter.
- Transient failures are retried up to the configured cap; permanent failures fail fast with actionable diagnostics.
- Local workflows (`services`, `doctor` offline, Path A `stdio`) operate 100% offline without blocking on DNS or HTTP.

## 4. Plugin Isolation
- A broken `entry_point`, import error, incompatible version, or runtime crash in one plugin never crashes `firefly-nexus` or hides healthy services.
- Exit codes remain deterministic (preserving exit code `3` for plugin load failure from `0.1.0`).

## 5. Clean-Machine Install (PEP 668 & PATH)
- `doctor` detects PEP 668 (`EXTERNALLY-MANAGED`) environments and missing `PATH` entries.
- CLI hints and documentation lead with `pipx` / `uv tool` alongside virtual environments rather than assuming global `pip install`.
- Source distributions exclude `.pyc` and `__pycache__`.

## 6. Cross-Platform Portability (Windows / macOS / Linux)
- Zero unguarded POSIX-only calls (`fcntl`, `os.kill`, `os.chmod`, `os.getuid`) and zero hardcoded `/tmp` or unexpanded `~` paths.
- Explicit `encoding="utf-8"` on all text I/O.
- `autostart` renders native templates (`launchd`, `systemd --user`, Windows Task Scheduler) in preview mode by default and only writes when explicitly requested.

## 7. Public Product Boundary
- Zero private/house identifiers, credentials, or single-machine assumptions in the public package (only allowed public homepage host: https://firefly-nexus.limeprime.online).
