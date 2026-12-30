"""Cross-platform resilience primitives for Firefly Nexus.

Stdlib-only, Windows/macOS/Linux portable helpers for:
- Atomic UTF-8 JSON writes with symlink refusal and fsync.
- Corruption-tolerant JSON reads and forensic `.corrupt.<ts>` quarantine.
- Cross-platform file locking (`fcntl` on POSIX, `msvcrt` on Windows).
- Stale PID/lock inspection with process identity verification (guards recycled PIDs).
- Occupied port diagnostics, bounded backoff+jitter retries, PEP 668 checks.
- Safe dry-run-by-default state recovery (`recover_state`).
"""

from __future__ import annotations

import copy
import json
import os
import random
import shutil
import socket
import stat
import subprocess
import sys
import sysconfig
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self, TypeVar

T = TypeVar("T")

DEFAULT_TIMEOUT_SECONDS: float = 5.0
_SQLITE_SUFFIXES = (
    ".db", ".db-wal", ".db-shm", ".db-journal",
    ".sqlite", ".sqlite-wal", ".sqlite-shm", ".sqlite-journal",
    ".sqlite3", ".sqlite3-wal", ".sqlite3-shm", ".sqlite3-journal",
)


class ResilienceError(Exception):
    """Base error for Firefly Nexus resilience helpers."""


class SymlinkRefusedError(ResilienceError):
    """Raised when a target path is an unexpected symlink."""


class TransientError(ResilienceError):
    """Retryable failure (network blip, temporary lock contention, timeout)."""


class PermanentError(ResilienceError):
    """Non-retryable failure (invalid config, auth error, unsupported schema)."""


@dataclass(frozen=True)
class ReadJsonResult:
    ok: bool
    data: Any
    status: str  # "ok" | "missing" | "corrupt" | "schema_invalid" | "symlink_refused" | "io_error"
    error: str | None = None
    quarantine_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PidStatus:
    path: str
    pid: int | None
    status: str  # "alive" | "dead" | "recycled" | "invalid" | "missing" | "symlink_refused"
    expected_cmd: str | None = None
    actual_cmd: str | None = None
    detail: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PortStatus:
    host: str
    port: int
    available: bool
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Pep668Status:
    externally_managed: bool
    marker_path: str | None
    in_venv: bool
    cli_on_path: bool
    cli_path: str | None
    recommended_install: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PermStatus:
    path: str
    ok: bool
    mode: str | None
    expected_max: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RecoveryAction:
    kind: str  # "quarantine_corrupt_json" | "remove_stale_pid" | "tighten_permissions" | "warn_recycled_pid" | "skip_sqlite"
    path: str
    applied: bool
    detail: str
    backup_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RecoveryReport:
    state_dir: str
    dry_run: bool
    ok: bool
    actions: list[RecoveryAction] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "state_dir": self.state_dir,
            "dry_run": self.dry_run,
            "ok": self.ok,
            "actions": [a.to_dict() for a in self.actions],
            "errors": list(self.errors),
        }


def _utc_stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def default_state_dir(app_name: str = "firefly-nexus") -> Path:
    """Return a cross-platform per-user state directory without hardcoded /tmp or ~."""
    env_override = os.environ.get("FIREFLY_NEXUS_HOME")
    if env_override:
        return Path(env_override).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            return Path(base) / app_name
        return Path.home() / "AppData" / "Local" / app_name
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / app_name
    xdg = os.environ.get("XDG_STATE_HOME")
    if xdg:
        return Path(xdg) / app_name
    return Path.home() / ".local" / "state" / app_name


def reject_symlink(path: Path) -> None:
    """Raise SymlinkRefusedError if `path` itself is a symlink."""
    if path.is_symlink():
        raise SymlinkRefusedError(f"Refusing to operate on symlink: {path}")


def _guarded_chmod(path: Path, mode: int) -> None:
    """Apply POSIX file permissions only on POSIX platforms."""
    if os.name == "posix" and hasattr(os, "chmod"):
        os.chmod(path, mode)


def atomic_write_text(path: Path, text: str, *, mode: int = 0o600) -> Path:
    """Atomically write UTF-8 text via same-directory temp file + fsync + os.replace."""
    reject_symlink(path)
    parent = path.parent
    if parent.is_symlink():
        raise SymlinkRefusedError(f"Refusing to write inside symlink directory: {parent}")
    parent.mkdir(parents=True, exist_ok=True)

    tmp_path: Path | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(parent))
        tmp_path = Path(tmp_name)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                # Some virtual filesystems do not support fsync; atomic replace still holds.
                pass
        _guarded_chmod(tmp_path, mode)
        reject_symlink(path)
        os.replace(tmp_path, path)
        return path
    except Exception:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise


def atomic_write_json(path: Path, data: Any, *, mode: int = 0o600) -> Path:
    """Atomically write JSON with UTF-8 encoding and trailing newline."""
    payload = json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    return atomic_write_text(path, payload, mode=mode)


def quarantine_corrupt_file(path: Path, *, stamp: str | None = None) -> Path:
    """Move a corrupt file to `<name>.corrupt.<ts>` without deleting forensic evidence."""
    reject_symlink(path)
    ts = stamp or _utc_stamp()
    candidate = path.with_name(f"{path.name}.corrupt.{ts}")
    counter = 1
    while candidate.exists() or candidate.is_symlink():
        candidate = path.with_name(f"{path.name}.corrupt.{ts}.{counter}")
        counter += 1
    os.replace(path, candidate)
    return candidate


def safe_read_json(
    path: Path,
    *,
    default: Any = None,
    required_keys: Sequence[str] = (),
    quarantine: bool = False,
) -> ReadJsonResult:
    """Read JSON safely, tolerating missing, empty, truncated, or schema-invalid files."""
    if path.is_symlink():
        return ReadJsonResult(
            ok=False,
            data=copy.deepcopy(default),
            status="symlink_refused",
            error=f"Refusing to read symlink: {path}",
        )
    if not path.exists():
        return ReadJsonResult(ok=True, data=copy.deepcopy(default), status="missing")

    try:
        raw = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        qpath = str(quarantine_corrupt_file(path)) if quarantine else None
        return ReadJsonResult(
            ok=False,
            data=copy.deepcopy(default),
            status="corrupt",
            error=f"Invalid UTF-8 bytes in JSON file: {exc}",
            quarantine_path=qpath,
        )
    except OSError as exc:
        return ReadJsonResult(
            ok=False,
            data=copy.deepcopy(default),
            status="io_error",
            error=f"{type(exc).__name__}: {exc}",
        )

    if not raw.strip():
        qpath = str(quarantine_corrupt_file(path)) if quarantine else None
        return ReadJsonResult(
            ok=False,
            data=copy.deepcopy(default),
            status="corrupt",
            error="JSON file is empty",
            quarantine_path=qpath,
        )

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        qpath = str(quarantine_corrupt_file(path)) if quarantine else None
        return ReadJsonResult(
            ok=False,
            data=copy.deepcopy(default),
            status="corrupt",
            error=f"Invalid JSON at line {exc.lineno} col {exc.colno}: {exc.msg}",
            quarantine_path=qpath,
        )

    if required_keys:
        if not isinstance(parsed, dict):
            qpath = str(quarantine_corrupt_file(path)) if quarantine else None
            return ReadJsonResult(
                ok=False,
                data=copy.deepcopy(default),
                status="schema_invalid",
                error=f"Expected JSON object, got {type(parsed).__name__}",
                quarantine_path=qpath,
            )
        missing = [k for k in required_keys if k not in parsed]
        if missing:
            qpath = str(quarantine_corrupt_file(path)) if quarantine else None
            return ReadJsonResult(
                ok=False,
                data=copy.deepcopy(default),
                status="schema_invalid",
                error=f"Missing required keys: {', '.join(missing)}",
                quarantine_path=qpath,
            )

    return ReadJsonResult(ok=True, data=parsed, status="ok")


def is_pid_alive(pid: int) -> bool:
    """Cross-platform check for whether a numeric PID is currently running."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            ERROR_ACCESS_DENIED = 5
            ctypes.set_last_error(0)
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                return int(ctypes.get_last_error()) == ERROR_ACCESS_DENIED
            try:
                code = ctypes.c_ulong()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return code.value == STILL_ACTIVE
                return False
            finally:
                kernel32.CloseHandle(handle)
        except (OSError, AttributeError, ValueError):
            return False

    if hasattr(os, "kill"):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
        return True
    return False


def get_process_cmdline(pid: int) -> str | None:
    """Best-effort, read-only lookup of a running process command line.

    Note: on Windows (`win32`), stdlib does not expose another process's command line
    without external tools, so this returns `None` and recycled-PID checks fall back
    to PID liveness only.
    """
    if pid <= 0:
        return None
    if sys.platform.startswith("linux"):
        proc_cmd = Path(f"/proc/{pid}/cmdline")
        try:
            raw = proc_cmd.read_bytes()
            if raw:
                return " ".join(part.decode("utf-8", errors="replace") for part in raw.split(b"\x00") if part)
        except OSError:
            return None
        return None
    if sys.platform == "darwin":
        try:
            out = subprocess.check_output(
                ["ps", "-p", str(pid), "-o", "command="],
                stderr=subprocess.DEVNULL,
                timeout=2.0,
                text=True,
                encoding="utf-8",
            )
            return out.strip() or None
        except (OSError, subprocess.SubprocessError):
            return None
    return None


def _parse_pid_metadata(raw: str) -> tuple[int | None, str | None]:
    stripped = raw.strip()
    if not stripped:
        return None, None
    if stripped.isdigit():
        return int(stripped), None
    try:
        obj = json.loads(stripped)
        if isinstance(obj, dict) and isinstance(obj.get("pid"), int):
            cmd = obj.get("cmd")
            return obj["pid"], str(cmd) if isinstance(cmd, str) and cmd else None
    except json.JSONDecodeError:
        pass
    return None, None


def _normalize_cmd_token(token: str) -> str:
    base = token.replace("\\", "/").rsplit("/", 1)[-1]
    if base.lower().endswith(".exe"):
        base = base[:-4]
    return base.lower().replace("-", "_")


def cmdline_matches_label(want_cmd: str, actual_cmd: str) -> bool:
    """Return True when a process command line belongs to the recorded label.

    Match executable basenames and ``python -m`` module names. A parent directory
    named after the project must not count as identity.
    """
    want = want_cmd.lower().replace("-", "_")
    if not want:
        return True
    for raw in actual_cmd.split():
        token = _normalize_cmd_token(raw)
        if token == want or token.startswith((want + ".", want + ":")):
            return True
    return False


def inspect_pid_file(
    path: Path,
    *,
    expected_cmd: str | None = None,
    pid_alive_fn: Callable[[int], bool] = is_pid_alive,
    cmdline_fn: Callable[[int], str | None] = get_process_cmdline,
) -> PidStatus:
    """Inspect a .pid or .lock file and verify both liveness and process identity."""
    if path.is_symlink():
        return PidStatus(str(path), None, "symlink_refused", expected_cmd=expected_cmd, detail="Refusing symlink")
    if not path.exists():
        return PidStatus(str(path), None, "missing", expected_cmd=expected_cmd)

    try:
        raw = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        return PidStatus(
            str(path),
            None,
            "invalid",
            expected_cmd=expected_cmd,
            detail=f"Binary or non-UTF-8 PID metadata: {exc}",
        )
    except OSError as exc:
        return PidStatus(str(path), None, "invalid", expected_cmd=expected_cmd, detail=str(exc))

    pid, recorded_cmd = _parse_pid_metadata(raw)
    want_cmd = expected_cmd or recorded_cmd
    if pid is None or pid <= 0:
        return PidStatus(str(path), pid, "invalid", expected_cmd=want_cmd, detail="Unparseable PID metadata")

    if not pid_alive_fn(pid):
        return PidStatus(str(path), pid, "dead", expected_cmd=want_cmd, detail="Process is no longer running")

    actual_cmd = cmdline_fn(pid)
    if want_cmd and actual_cmd and not cmdline_matches_label(want_cmd, actual_cmd):
        return PidStatus(
            str(path),
            pid,
            "recycled",
            expected_cmd=want_cmd,
            actual_cmd=actual_cmd,
            detail="PID is alive but belongs to a different process; will not signal or remove blindly",
        )

    return PidStatus(str(path), pid, "alive", expected_cmd=want_cmd, actual_cmd=actual_cmd, detail="Process is active")


class FileLock:
    """Cross-platform advisory file lock (`fcntl` on POSIX, `msvcrt` on Windows)."""

    def __init__(
        self,
        path: Path,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        poll_interval: float = 0.05,
        cmd_label: str = "firefly-nexus",
    ) -> None:
        self.path = path
        self.timeout = max(0.0, timeout)
        self.poll_interval = max(0.01, poll_interval)
        self.cmd_label = cmd_label
        self._fh: Any = None

    def acquire(self) -> None:
        reject_symlink(self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.timeout
        fh = self.path.open("a+", encoding="utf-8")
        try:
            while True:
                try:
                    self._lock_fh(fh)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out acquiring lock: {self.path}")
                    time.sleep(self.poll_interval)
            fh.seek(0)
            fh.truncate()
            meta = {"pid": os.getpid(), "cmd": self.cmd_label, "started_at": _utc_stamp()}
            fh.write(json.dumps(meta, sort_keys=True) + "\n")
            fh.flush()
            self._fh = fh
        except Exception:
            fh.close()
            raise

    @staticmethod
    def _lock_fh(fh: Any) -> None:
        if os.name == "posix":
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        elif sys.platform == "win32":
            import msvcrt

            fh.seek(0)
            try:
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise BlockingIOError(str(exc)) from exc

    @staticmethod
    def _unlock_fh(fh: Any) -> None:
        if os.name == "posix":
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        elif sys.platform == "win32":
            import msvcrt

            fh.seek(0)
            try:
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass

    def release(self) -> None:
        if self._fh is not None:
            try:
                self._unlock_fh(self._fh)
            finally:
                self._fh.close()
                self._fh = None

    def __enter__(self) -> Self:
        self.acquire()
        return self

    def __exit__(self, *_: object) -> None:
        self.release()


def check_port_available(host: str, port: int, *, timeout: float = 1.0) -> PortStatus:
    """Check whether (host, port) can be bound without overwriting or looping."""
    if not (1 <= port <= 65535):
        return PortStatus(host, port, False, f"Invalid port number: {port}")
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        try:
            sock.bind((host, port))
            return PortStatus(host, port, True, f"Port {host}:{port} is available")
        except socket.gaierror as exc:
            hint = (
                f"Cannot resolve host {host!r} ({exc}). "
                "Check the hostname or DNS configuration."
            )
            return PortStatus(host, port, False, hint)
        except OSError as exc:
            hint = (
                f"Port {host}:{port} is already in use ({exc}). "
                "Stop the conflicting process or configure a different port."
            )
            return PortStatus(host, port, False, hint)


def retry_with_backoff(
    fn: Callable[[], T],
    *,
    max_attempts: int = 4,
    base_delay: float = 0.25,
    max_delay: float = 4.0,
    jitter: float = 0.2,
    is_transient: Callable[[BaseException], bool] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    rng: Callable[[], float] = random.random,
) -> T:
    """Run `fn` with bounded exponential backoff + jitter; permanent errors fail fast."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")

    def _default_transient(exc: BaseException) -> bool:
        if isinstance(exc, PermanentError):
            return False
        return isinstance(exc, (TransientError, TimeoutError, socket.timeout, ConnectionError))

    classifier = is_transient or _default_transient
    attempt = 0
    while True:
        attempt += 1
        try:
            return fn()
        except BaseException as exc:
            if attempt >= max_attempts or not classifier(exc):
                raise
            raw_delay = min(max_delay, base_delay * (2 ** (attempt - 1)))
            jitter_span = raw_delay * max(0.0, jitter)
            delay = max(0.0, raw_delay + (rng() * 2.0 - 1.0) * jitter_span)
            sleep(min(max_delay, delay))


def check_pep668(cli_name: str = "firefly-nexus") -> Pep668Status:
    """Read-only detection of PEP 668 externally-managed Python and PATH visibility."""
    stdlib = sysconfig.get_path("stdlib")
    marker = Path(stdlib) / "EXTERNALLY-MANAGED" if stdlib else None
    externally_managed = bool(marker and marker.exists())
    in_venv = sys.prefix != getattr(sys, "base_prefix", sys.prefix)
    cli_path = shutil.which(cli_name)
    recommended = f"pipx install {cli_name}  # or: uv tool install {cli_name}"
    return Pep668Status(
        externally_managed=externally_managed,
        marker_path=str(marker) if externally_managed and marker else None,
        in_venv=in_venv,
        cli_on_path=cli_path is not None,
        cli_path=cli_path,
        recommended_install=recommended,
    )


def check_permissions(path: Path, *, max_mode: int | None = None) -> PermStatus:
    """Read-only permission check; skips cleanly on non-POSIX platforms."""
    target_max = max_mode if max_mode is not None else (0o700 if path.is_dir() else 0o600)
    expected_str = oct(target_max)
    if os.name != "posix":
        return PermStatus(str(path), True, None, expected_str, "Non-POSIX platform; POSIX chmod check skipped")
    if not path.exists():
        return PermStatus(str(path), True, None, expected_str, "Path does not exist yet")
    mode = stat.S_IMODE(path.stat().st_mode)
    too_open = bool(mode & ~target_max & 0o077)
    if too_open:
        return PermStatus(
            str(path),
            False,
            oct(mode),
            expected_str,
            f"Permissions {oct(mode)} are broader than recommended {expected_str}",
        )
    return PermStatus(str(path), True, oct(mode), expected_str, f"Permissions {oct(mode)} OK")


def is_sqlite_path(path: Path) -> bool:
    """Return True for SQLite databases and their WAL/SHM/journal sidecar files."""
    name_low = path.name.lower()
    return any(name_low.endswith(suf) for suf in _SQLITE_SUFFIXES)


_is_sqlite_path = is_sqlite_path


def recover_state(
    state_dir: Path,
    *,
    apply: bool = False,
    expected_cmd: str | None = None,
    pid_alive_fn: Callable[[int], bool] = is_pid_alive,
    cmdline_fn: Callable[[int], str | None] = get_process_cmdline,
) -> RecoveryReport:
    """Audit (dry-run by default) or safely recover corrupt JSON, dead PIDs, and open perms.

    Never touches SQLite databases (`.db`/`.sqlite`/`-wal`/`-shm`), never follows symlinks,
    and never removes a PID file whose process is alive or recycled.
    """
    report = RecoveryReport(state_dir=str(state_dir), dry_run=not apply, ok=True)
    if state_dir.is_symlink():
        report.ok = False
        report.errors.append(f"Refusing to operate on symlink state_dir: {state_dir}")
        return report
    if not state_dir.exists():
        return report

    # 1. Check directory permissions on POSIX.
    dir_perm = check_permissions(state_dir, max_mode=0o700)
    if not dir_perm.ok:
        applied = False
        if apply:
            try:
                _guarded_chmod(state_dir, 0o700)
                applied = True
            except OSError as exc:
                report.ok = False
                report.errors.append(f"chmod {state_dir}: {exc}")
        report.actions.append(
            RecoveryAction(
                kind="tighten_permissions",
                path=str(state_dir),
                applied=applied,
                detail=dir_perm.detail,
            )
        )

    for entry in sorted(state_dir.iterdir(), key=lambda p: p.name):
        if entry.is_symlink():
            report.ok = False
            report.errors.append(f"Refusing symlink inside state_dir: {entry}")
            continue
        if entry.is_dir():
            continue
        if is_sqlite_path(entry):
            report.actions.append(
                RecoveryAction(
                    kind="skip_sqlite",
                    path=str(entry),
                    applied=False,
                    detail="SQLite file left untouched by generic state recovery",
                )
            )
            continue

        # 2. JSON files (skip existing .corrupt.* backups).
        if entry.suffix.lower() == ".json" and ".corrupt." not in entry.name:
            res = safe_read_json(entry, quarantine=False)
            if not res.ok:
                backup: str | None = None
                applied = False
                if apply:
                    try:
                        backup = str(quarantine_corrupt_file(entry))
                        applied = True
                    except OSError as exc:
                        report.ok = False
                        report.errors.append(f"quarantine {entry}: {exc}")
                report.actions.append(
                    RecoveryAction(
                        kind="quarantine_corrupt_json",
                        path=str(entry),
                        applied=applied,
                        detail=res.error or "Corrupt JSON file",
                        backup_path=backup,
                    )
                )

        # 3. PID / lock files.
        if entry.suffix.lower() in (".pid", ".lock"):
            st = inspect_pid_file(
                entry,
                expected_cmd=expected_cmd,
                pid_alive_fn=pid_alive_fn,
                cmdline_fn=cmdline_fn,
            )
            if st.status == "dead":
                applied = False
                if apply:
                    try:
                        entry.unlink(missing_ok=True)
                        applied = True
                    except OSError as exc:
                        report.ok = False
                        report.errors.append(f"remove {entry}: {exc}")
                report.actions.append(
                    RecoveryAction(
                        kind="remove_stale_pid",
                        path=str(entry),
                        applied=applied,
                        detail=f"Stale PID {st.pid} is dead",
                    )
                )
            elif st.status == "recycled":
                report.actions.append(
                    RecoveryAction(
                        kind="warn_recycled_pid",
                        path=str(entry),
                        applied=False,
                        detail=st.detail or f"PID {st.pid} recycled by another process",
                    )
                )

        # 4. File permissions on POSIX.
        fperm = check_permissions(entry, max_mode=0o600)
        if not fperm.ok and entry.exists():
            applied = False
            if apply:
                try:
                    _guarded_chmod(entry, 0o600)
                    applied = True
                except OSError as exc:
                    report.ok = False
                    report.errors.append(f"chmod {entry}: {exc}")
            report.actions.append(
                RecoveryAction(
                    kind="tighten_permissions",
                    path=str(entry),
                    applied=applied,
                    detail=fperm.detail,
                )
            )

    return report
