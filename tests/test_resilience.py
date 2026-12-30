"""Adversarial resilience test suite for Firefly Nexus 0.2.0.

Covers all ordinary-user failure modes & Co-Pilot invariants (deterministic, /tmp only, 0 network):
- Atomic UTF-8 JSON write, fsync, symlink refusal, and write-error preservation.
- Corrupt / empty / truncated / schema-invalid JSON tolerance and `.corrupt.<ts>` quarantine.
- Stale PID/lock detection, live PID preservation, and recycled-PID identity protection.
- Occupied port diagnostic (no overwrite, no infinite loop).
- Bounded exponential backoff + jitter retry distinguishing transient vs. permanent errors.
- Cross-platform FileLock, PEP 668 detection, POSIX permission checks, SQLite untouchability.
- Dry-run vs. `--apply` recovery, plus AST static guards (UTF-8, no unguarded POSIX calls, no /tmp).
"""

from __future__ import annotations

import ast
import json
import os
import socket
import stat
from pathlib import Path
from typing import Self

import pytest

from firefly_nexus import resilience as res


def test_atomic_write_and_safe_read_utf8(tmp_path: Path) -> None:
    target = tmp_path / "state.json"
    payload = {"owner": "usuário-comum", "emoji": "🔥", "count": 3}
    res.atomic_write_json(target, payload)

    out = res.safe_read_json(target, required_keys=("owner", "count"))
    assert out.ok is True
    assert out.status == "ok"
    assert out.data == payload


def test_atomic_write_refuses_symlink_target_and_parent(tmp_path: Path) -> None:
    real = tmp_path / "real.json"
    real.write_text('{"ok": true}\n', encoding="utf-8")
    link = tmp_path / "link.json"
    link.symlink_to(real)

    with pytest.raises(res.SymlinkRefusedError):
        res.atomic_write_json(link, {"hacked": True})
    assert json.loads(real.read_text(encoding="utf-8")) == {"ok": True}

    link_dir = tmp_path / "linkdir"
    link_dir.symlink_to(tmp_path)
    with pytest.raises(res.SymlinkRefusedError):
        res.atomic_write_json(link_dir / "child.json", {"x": 1})


def test_write_failure_preserves_previous_valid_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "config.json"
    res.atomic_write_json(target, {"version": 1})

    def boom_replace(src: object, dst: object) -> None:
        raise PermissionError("simulated read-only / ENOSPC failure")

    monkeypatch.setattr(os, "replace", boom_replace)
    with pytest.raises(PermissionError):
        res.atomic_write_json(target, {"version": 2})

    # Original file remains intact and no stray .tmp files are left behind.
    assert json.loads(target.read_text(encoding="utf-8")) == {"version": 1}
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize(
    ("raw", "expected_status"),
    [
        ("", "corrupt"),
        ("   \n", "corrupt"),
        ('{"truncated": ', "corrupt"),
        ("not-json-at-all", "corrupt"),
        ('["wrong-root-type"]', "schema_invalid"),
        ('{"present": 1}', "schema_invalid"),
    ],
)
def test_safe_read_json_tolerates_corruption_and_quarantines(
    tmp_path: Path, raw: str, expected_status: str
) -> None:
    path = tmp_path / "state.json"
    path.write_text(raw, encoding="utf-8")

    # Read-only mode never modifies disk.
    ro = res.safe_read_json(path, default={"safe": True}, required_keys=("required_key",), quarantine=False)
    assert ro.ok is False
    assert ro.status == expected_status
    assert ro.data == {"safe": True}
    assert ro.quarantine_path is None
    assert path.exists()

    # Quarantine mode preserves evidence in .corrupt.<ts>.
    rw = res.safe_read_json(path, default={"safe": True}, required_keys=("required_key",), quarantine=True)
    assert rw.ok is False
    assert rw.status == expected_status
    assert rw.quarantine_path is not None
    qpath = Path(rw.quarantine_path)
    assert qpath.exists()
    assert ".corrupt." in qpath.name
    assert qpath.read_text(encoding="utf-8") == raw
    assert not path.exists()


def test_safe_read_json_refuses_symlink(tmp_path: Path) -> None:
    real = tmp_path / "real.json"
    real.write_text('{"a": 1}', encoding="utf-8")
    link = tmp_path / "alias.json"
    link.symlink_to(real)

    out = res.safe_read_json(link, default={})
    assert out.ok is False
    assert out.status == "symlink_refused"


def test_inspect_pid_file_dead_alive_and_recycled(tmp_path: Path) -> None:
    dead_pid = tmp_path / "dead.pid"
    dead_pid.write_text(json.dumps({"pid": 999999, "cmd": "firefly-nexus"}), encoding="utf-8")
    st_dead = res.inspect_pid_file(dead_pid, pid_alive_fn=lambda _: False)
    assert st_dead.status == "dead"

    live_pid = tmp_path / "live.pid"
    live_pid.write_text(json.dumps({"pid": 12345, "cmd": "firefly-nexus"}), encoding="utf-8")
    st_live = res.inspect_pid_file(
        live_pid,
        pid_alive_fn=lambda _: True,
        cmdline_fn=lambda _: "python -m firefly_nexus watch",
    )
    assert st_live.status == "alive"

    # Recycled PID: PID is alive, but cmdline belongs to an unrelated program.
    recycled = tmp_path / "recycled.pid"
    recycled.write_text(json.dumps({"pid": 54321, "cmd": "firefly-nexus"}), encoding="utf-8")
    st_recycled = res.inspect_pid_file(
        recycled,
        pid_alive_fn=lambda _: True,
        cmdline_fn=lambda _: "/usr/bin/postgres -D /var/lib/postgresql",
    )
    assert st_recycled.status == "recycled"
    assert "different process" in (st_recycled.detail or "")

    # A checkout path that contains the project name is not process identity.
    st_path = res.inspect_pid_file(
        live_pid,
        pid_alive_fn=lambda _: True,
        cmdline_fn=lambda _: "/home/runner/work/firefly-nexus/firefly-nexus/.venv/bin/pytest -q",
    )
    assert st_path.status == "recycled"


def test_check_port_available_reports_occupied_port() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]

        busy = res.check_port_available("127.0.0.1", port)
        assert busy.available is False
        assert str(port) in busy.detail

    free = res.check_port_available("127.0.0.1", port)
    assert free.available is True


def test_retry_with_backoff_transient_vs_permanent() -> None:
    sleeps: list[float] = []
    attempts = 0

    def flaky() -> str:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise res.TransientError("network blip")
        return "recovered"

    result = res.retry_with_backoff(
        flaky,
        max_attempts=4,
        base_delay=0.5,
        max_delay=1.0,
        jitter=0.0,
        sleep=sleeps.append,
        rng=lambda: 0.5,
    )
    assert result == "recovered"
    assert attempts == 3
    assert sleeps == [0.5, 1.0]

    # Permanent error must fail fast with zero retries.
    perm_sleeps: list[float] = []
    perm_calls = 0

    def fatal() -> str:
        nonlocal perm_calls
        perm_calls += 1
        raise res.PermanentError("bad token")

    with pytest.raises(res.PermanentError):
        res.retry_with_backoff(fatal, max_attempts=5, sleep=perm_sleeps.append)
    assert perm_calls == 1
    assert perm_sleeps == []


def test_file_lock_acquire_and_contention(tmp_path: Path) -> None:
    lock_path = tmp_path / "nexus.lock"
    with res.FileLock(lock_path, timeout=0.5, cmd_label="firefly-nexus") as lk1:
        assert lock_path.exists()
        meta = json.loads(lock_path.read_text(encoding="utf-8"))
        assert meta["pid"] == os.getpid()
        assert meta["cmd"] == "firefly-nexus"

        # A second lock attempt on POSIX must time out cleanly rather than hanging.
        if os.name == "posix":
            lk2 = res.FileLock(lock_path, timeout=0.08, poll_interval=0.02)
            with pytest.raises(TimeoutError):
                lk2.acquire()
        assert lk1.path == lock_path


def test_recover_state_dry_run_vs_apply_and_sqlite_untouched(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    if os.name == "posix":
        os.chmod(state_dir, 0o755)

    corrupt_json = state_dir / "broken.json"
    corrupt_json.write_text('{"incomplete": ', encoding="utf-8")

    dead_pid = state_dir / "old.pid"
    dead_pid.write_text(json.dumps({"pid": 999998, "cmd": "firefly-nexus"}), encoding="utf-8")

    recycled_pid = state_dir / "recycled.pid"
    recycled_pid.write_text(json.dumps({"pid": 424242, "cmd": "firefly-nexus"}), encoding="utf-8")

    db_file = state_dir / "openbot.db"
    db_file.write_bytes(b"SQLite format 3\x00dummy")

    def fake_alive(pid: int) -> bool:
        return pid == 424242

    def fake_cmd(pid: int) -> str | None:
        return "/usr/bin/other-app" if pid == 424242 else None

    # Dry-run MUST NOT modify disk.
    dry = res.recover_state(state_dir, apply=False, pid_alive_fn=fake_alive, cmdline_fn=fake_cmd)
    assert dry.dry_run is True
    assert corrupt_json.exists()
    assert dead_pid.exists()
    assert recycled_pid.exists()
    assert db_file.read_bytes() == b"SQLite format 3\x00dummy"
    kinds = {a.kind for a in dry.actions}
    assert {"quarantine_corrupt_json", "remove_stale_pid", "warn_recycled_pid", "skip_sqlite"} <= kinds

    # Apply fixes only safe items, preserves corrupt backup, never deletes recycled PID or SQLite.
    applied = res.recover_state(state_dir, apply=True, pid_alive_fn=fake_alive, cmdline_fn=fake_cmd)
    assert applied.dry_run is False
    assert applied.ok is True
    assert not corrupt_json.exists()
    assert list(state_dir.glob("broken.json.corrupt.*"))
    assert not dead_pid.exists()
    assert recycled_pid.exists()
    assert db_file.read_bytes() == b"SQLite format 3\x00dummy"
    if os.name == "posix":
        assert stat.S_IMODE(state_dir.stat().st_mode) == 0o700


def test_pep668_and_default_state_dir_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    st = res.check_pep668()
    assert "pipx install" in st.recommended_install
    assert "uv tool install" in st.recommended_install

    custom = tmp_path / "custom-home"
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(custom))
    assert res.default_state_dir() == custom


def test_static_portability_and_boundary_guards() -> None:
    """AST & source checks enforcing Co-Pilot invariants on resilience.py."""
    src_path = Path(__file__).resolve().parents[1] / "src" / "firefly_nexus" / "resilience.py"
    source = src_path.read_text(encoding="utf-8")
    tree = ast.parse(source)

    # No top-level import of POSIX-only or Windows-only modules.
    for node in tree.body:
        if isinstance(node, ast.Import):
            names = {alias.name for alias in node.names}
            assert not (names & {"fcntl", "msvcrt", "pwd", "grp"})
        if isinstance(node, ast.ImportFrom):
            assert node.module not in {"fcntl", "msvcrt", "pwd", "grp"}

    # No hardcoded /tmp path string literals.
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert not node.value.startswith("/tmp/"), f"Hardcoded /tmp path found: {node.value}"
            assert node.value != "/tmp", "Hardcoded /tmp path found"


def test_binary_corrupt_json_and_pid_no_traceback(tmp_path: Path) -> None:
    bin_json = tmp_path / "binary.json"
    bin_json.write_bytes(b"\xff\xfe\x00\x81")

    ro = res.safe_read_json(bin_json, default={"ok": False}, quarantine=False)
    assert ro.ok is False
    assert ro.status == "corrupt"
    assert "UTF-8" in (ro.error or "")
    assert bin_json.exists()

    rw = res.safe_read_json(bin_json, default={"ok": False}, quarantine=True)
    assert rw.ok is False
    assert rw.status == "corrupt"
    assert rw.quarantine_path is not None
    assert Path(rw.quarantine_path).read_bytes() == b"\xff\xfe\x00\x81"
    assert not bin_json.exists()

    bin_pid = tmp_path / "bin.pid"
    bin_pid.write_bytes(b"\xff\xfe")
    pst = res.inspect_pid_file(bin_pid)
    assert pst.status == "invalid"
    assert "UTF-8" in (pst.detail or "")


def test_sqlite_sidecars_untouched_including_chmod(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    sidecars = [
        state_dir / "data.sqlite3",
        state_dir / "data.sqlite3-wal",
        state_dir / "data.sqlite3-shm",
        state_dir / "data.sqlite3-journal",
        state_dir / "openbot.db-journal",
    ]
    for f in sidecars:
        assert res.is_sqlite_path(f) is True
        f.write_bytes(b"sqlite-sidecar-bytes")
        if os.name == "posix":
            os.chmod(f, 0o644)

    rep = res.recover_state(state_dir, apply=True)
    assert rep.ok is True
    for f in sidecars:
        assert f.read_bytes() == b"sqlite-sidecar-bytes"
        if os.name == "posix":
            assert stat.S_IMODE(f.stat().st_mode) == 0o644


def test_check_port_available_reports_dns_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeSock:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def settimeout(self, _: float) -> None:
            return None

        def bind(self, _: object) -> None:
            raise socket.gaierror(-2, "Name or service not known")

    monkeypatch.setattr(socket, "socket", lambda *a, **kw: FakeSock())
    st = res.check_port_available("nonexistent.invalid", 8770)
    assert st.available is False
    assert "Cannot resolve host" in st.detail
    assert "already in use" not in st.detail
