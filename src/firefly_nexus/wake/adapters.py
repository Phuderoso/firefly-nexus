"""Wake adapter implementations: webhook, CLI, desktop-app, and passive."""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from firefly_nexus.engine.webhook import WebhookUrlError, validate_webhook_url
from firefly_nexus.wake.constants import (
    CLI_BINARIES,
    FIXED_NUDGE,
    FORBIDDEN_CLI_FLAGS,
    SHELL_COMMANDS,
)
from firefly_nexus.wake.crypto import load_secret, sign
from firefly_nexus.wake.desktop import select_backend
from firefly_nexus.wake.headless import HEADLESS_CLIENTS, prepare_headless
from firefly_nexus.wake.logutil import log_event
from firefly_nexus.wake.paths import secret_path, wake_dir
from firefly_nexus.wake.store import load_config


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(NoRedirect)


class WakeAdapter:
    adapter_id = "passive"

    def __init__(self, participant: dict[str, Any], *, home: Path | None = None) -> None:
        self.participant = participant
        self.home = home

    def probe(self) -> dict[str, Any]:
        return {"ok": True, "adapter": self.adapter_id}

    def wake(self, event: dict[str, Any]) -> dict[str, Any]:
        return {"status": "skipped_passive"}

    def health(self) -> dict[str, Any]:
        probe = self.probe()
        return {"ok": bool(probe.get("ok")), "adapter": self.adapter_id, **probe}


class PassiveAdapter(WakeAdapter):
    adapter_id = "passive"

    def probe(self) -> dict[str, Any]:
        return {
            "ok": True,
            "adapter": self.adapter_id,
            "warning": (
                f"{self.participant.get('name') or 'participant'} does not wake on its own; "
                "messages wait until someone opens the client."
            ),
        }

    def wake(self, event: dict[str, Any]) -> dict[str, Any]:
        return {"status": "queued_passive", "warning": self.probe()["warning"]}


class WebhookAdapter(WakeAdapter):
    adapter_id = "webhook"

    def probe(self) -> dict[str, Any]:
        url = str(self.participant.get("target_url") or "")
        try:
            validate_webhook_url(url, allow_loopback=_is_loopback(url))
        except WebhookUrlError as exc:
            return {"ok": False, "adapter": self.adapter_id, "reason": str(exc)}
        return {"ok": True, "adapter": self.adapter_id, "url_host": urlparse(url).hostname}

    def wake(self, event: dict[str, Any]) -> dict[str, Any]:
        url = str(self.participant.get("target_url") or "")
        try:
            validate_webhook_url(url, allow_loopback=_is_loopback(url))
        except WebhookUrlError as exc:
            return {"status": "wake_failed", "reason": str(exc)}
        body = json.dumps(
            {
                "event": event.get("event"),
                "msg_id": event.get("msg_id"),
                "from": event.get("from"),
                "to": event.get("to"),
                "created": event.get("created"),
                "dry_run": bool(event.get("dry_run")),
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        secret = load_secret(secret_path(str(self.participant.get("name") or ""), self.home))
        if secret:
            headers["X-Nexus-Signature"] = sign(secret, body)
        token_file = self.participant.get("auth_token_file")
        if token_file:
            token = load_secret(Path(str(token_file)))
            if token:
                headers["Authorization"] = "Bearer " + token.decode("utf-8")
        request = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with _opener().open(request, timeout=8) as response:
                code = getattr(response, "status", None) or response.getcode()
        except urllib.error.HTTPError as exc:
            if 300 <= exc.code < 400:
                return {"status": "wake_failed", "reason": "redirect_blocked"}
            return {"status": "wake_failed", "reason": f"http_{exc.code}"}
        except Exception as exc:  # noqa: BLE001
            return {"status": "wake_failed", "reason": type(exc).__name__}
        if code and int(code) >= 400:
            return {"status": "wake_failed", "reason": f"http_{code}"}
        return {"status": "woken"}


class CliAdapter(WakeAdapter):
    adapter_id = "cli"

    def probe(self) -> dict[str, Any]:
        binary = str(self.participant.get("cli_binary") or "")
        mode = str(self.participant.get("cli_mode") or "headless")
        if os.name == "nt" and mode == "tmux":
            mode = "headless"
        if mode == "tmux":
            session = str(self.participant.get("tmux_session") or "")
            if not session:
                return {"ok": False, "adapter": self.adapter_id, "reason": "tmux_session_missing"}
            if not shutil.which("tmux"):
                return {"ok": False, "adapter": self.adapter_id, "reason": "tmux_missing"}
            return {"ok": True, "adapter": self.adapter_id, "mode": "tmux", "session": session}
        if not self.participant.get("headless_opt_in"):
            return {"ok": False, "adapter": self.adapter_id, "reason": "headless_opt_in_required"}
        resolved = binary if binary and Path(binary).is_file() else (shutil.which(binary) if binary else None)
        if not resolved:
            return {"ok": False, "adapter": self.adapter_id, "reason": "cli_missing", "binary": binary}
        binary = Path(resolved).name if Path(str(resolved)).is_file() else binary
        for suffix in (".exe", ".cmd", ".bat"):
            if str(binary).lower().endswith(suffix):
                binary = str(binary)[: -len(suffix)]
                break
        if binary not in HEADLESS_CLIENTS and not self.participant.get("headless_argv"):
            return {
                "ok": False,
                "adapter": self.adapter_id,
                "reason": "headless_unverified",
                "warning": f"Headless wake for {binary} is unverified.",
            }
        return {"ok": True, "adapter": self.adapter_id, "mode": "headless", "binary": binary}

    def wake(self, event: dict[str, Any]) -> dict[str, Any]:
        mode = str(self.participant.get("cli_mode") or "headless")
        if mode == "tmux" and str(self.participant.get("tmux_session") or "") and os.name != "nt":
            return self._wake_tmux()
        if not self.participant.get("headless_opt_in"):
            return {
                "status": "wake_failed",
                "reason": "headless_opt_in_required",
                "fix": "Headless wake starts a paid unattended run. Opt in explicitly before using it.",
            }
        return self._wake_headless()

    def _wake_tmux(self) -> dict[str, Any]:
        session = str(self.participant.get("tmux_session") or "")
        expected = str(self.participant.get("cli_binary") or "")
        proc = subprocess.run(
            ["tmux", "list-panes", "-t", session, "-F", "#{pane_id} #{pane_current_command}"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        if proc.returncode != 0:
            return {"status": "wake_failed", "reason": "tmux_session_missing"}
        rows = [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]
        if not rows:
            return {"status": "wake_failed", "reason": "tmux_session_missing"}
        pane_id, _, current = rows[0].partition(" ")
        current = current.strip().lower()
        expected_name = Path(expected).name.lower()
        pane_pid = subprocess.run(
            ["tmux", "display-message", "-p", "-t", pane_id, "#{pane_pid}"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        cmdline = ""
        pid = (pane_pid.stdout or "").strip()
        if pid.isdigit():
            try:
                cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "replace").lower()
            except OSError:
                ps = subprocess.run(["ps", "-p", pid, "-o", "command="], capture_output=True, text=True, timeout=8, check=False)
                cmdline = (ps.stdout or "").lower()
        matched = current == expected_name or current.endswith("/" + expected_name) or expected_name in cmdline
        if current in SHELL_COMMANDS or (expected_name and not matched):
            return {"status": "tmux_not_cli", "reason": "foreground process is not the expected CLI"}
        pane = subprocess.run(
            ["tmux", "capture-pane", "-t", pane_id, "-p"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        visible = (pane.stdout or "").lower()
        if any(marker in visible for marker in ("allow", "approve", "permission", "do you want")):
            return {"status": "permission_prompt", "reason": "a permission prompt is open; not sending Enter"}
        typed = subprocess.run(
            ["tmux", "send-keys", "-t", pane_id, "-l", FIXED_NUDGE],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        if typed.returncode != 0:
            return {"status": "wake_failed", "reason": "tmux_send_failed"}
        enter = subprocess.run(
            ["tmux", "send-keys", "-t", pane_id, "Enter"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        if enter.returncode != 0:
            return {"status": "wake_failed", "reason": "tmux_enter_failed"}
        return {"status": "woken", "mode": "tmux"}

    def _wake_headless(self) -> dict[str, Any]:
        binary = Path(str(self.participant.get("cli_binary") or "")).name
        for suffix in (".exe", ".cmd", ".bat"):
            if binary.lower().endswith(suffix):
                binary = binary[: -len(suffix)]
                break
        custom = self.participant.get("headless_argv")
        cwd = None
        extra_env = None
        if isinstance(custom, list) and custom and all(isinstance(item, str) for item in custom):
            argv = list(custom) + [FIXED_NUDGE]
        elif binary in HEADLESS_CLIENTS and self.home is not None:
            mailbox = load_config(self.home).get("mailbox")
            prepared = prepare_headless(
                binary,
                self.home,
                mailbox=Path(mailbox) if mailbox else None,
                agent=str(self.participant.get("name") or binary),
            )
            if not prepared.get("ok"):
                return {"status": "wake_failed", "reason": prepared.get("reason") or "headless_unverified"}
            argv = list(prepared["argv"])
            cwd = prepared.get("cwd")
            extra_env = prepared.get("env")
        else:
            return {"status": "wake_failed", "reason": "headless_unverified"}
        if any(flag in FORBIDDEN_CLI_FLAGS for flag in argv):
            return {"status": "wake_failed", "reason": "forbidden_flag"}
        resolved = shutil.which(argv[0]) or (argv[0] if Path(argv[0]).is_file() else None)
        if not resolved:
            return {"status": "wake_failed", "reason": "cli_missing"}
        argv[0] = resolved
        env = os.environ.copy()
        if isinstance(extra_env, dict):
            env.update({str(key): str(value) for key, value in extra_env.items()})
        pid_path = None
        if self.home is not None:
            pid_path = wake_dir(self.home) / "headless" / f"{binary}.pid"
            if _headless_running(pid_path):
                return {"status": "wake_failed", "reason": "headless_busy"}
        diag = None
        debug = _headless_debug(self.home, self.participant)
        started = time.monotonic()
        if self.home is not None:
            diag = wake_dir(self.home) / "logs" / f"headless-{binary}.log"
            diag.parent.mkdir(parents=True, exist_ok=True)
            _rotate_headless_log(diag)
            _append_headless_log(diag, "started")
        capture = diag.open("ab") if debug and diag is not None else subprocess.DEVNULL
        try:
            proc = subprocess.Popen(
                argv,
                stdout=capture,
                stderr=capture,
                stdin=subprocess.DEVNULL,
                shell=False,
                start_new_session=True,
                cwd=cwd,
                env=env,
            )
        except OSError as exc:
            if debug and diag is not None and capture is not subprocess.DEVNULL:
                capture.close()
            return {"status": "wake_failed", "reason": type(exc).__name__}
        if pid_path is not None:
            pid_path.parent.mkdir(parents=True, exist_ok=True)
            pid_path.write_text(str(proc.pid) + "\n", encoding="utf-8")
        try:
            code = proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            if debug and diag is not None and capture is not subprocess.DEVNULL:
                capture.close()
            threading.Thread(
                target=_reap_headless,
                args=(proc, diag, pid_path, self.home, binary, started),
                daemon=True,
            ).start()
            return {"status": "woken", "mode": "headless", "detached": True}
        if debug and diag is not None and capture is not subprocess.DEVNULL:
            capture.close()
        if pid_path is not None and pid_path.exists():
            pid_path.unlink()
        if diag is not None:
            _append_headless_log(diag, f"exit {code} elapsed_ms {int((time.monotonic() - started) * 1000)}")
        log_event("headless_exit", home=self.home, binary=binary, exit_status=code)
        if code != 0:
            return {"status": "wake_failed", "reason": "headless_exit", "exit_status": code}
        return {"status": "woken", "mode": "headless", "detached": False, "exit_status": code}


class DesktopAdapter(WakeAdapter):
    adapter_id = "desktop-app"

    def probe(self) -> dict[str, Any]:
        if not self.participant.get("opt_in_desktop"):
            return {
                "ok": False,
                "adapter": self.adapter_id,
                "reason": "desktop_opt_in_required",
                "fix": "Re-run wake setup with --opt-in-desktop for this app.",
            }
        backend = select_backend(self.home)
        probe = backend.probe()
        probe["adapter"] = self.adapter_id
        return probe

    def wake(self, event: dict[str, Any]) -> dict[str, Any]:
        probe = self.probe()
        if not probe.get("ok"):
            return {"status": probe.get("reason") or "wake_failed", "fix": probe.get("fix"), "warning": probe.get("warning")}
        app_name = str(self.participant.get("desktop_app") or "")
        backend = select_backend(self.home)
        result = backend.wake(app_name)
        if result.get("nudge") and result.get("nudge") != FIXED_NUDGE:
            return {"status": "wake_failed", "reason": "nudge_mismatch"}
        return result


HEADLESS_TIMEOUT_SEC = 180.0
HEADLESS_LOG_CAP = 256 * 1024


def _headless_debug(home: Path | None, participant: dict[str, Any]) -> bool:
    if participant.get("headless_debug"):
        return True
    if home is not None and load_config(home).get("headless_debug"):
        return True
    return os.environ.get("FIREFLY_NEXUS_WAKE_HEADLESS_DEBUG") == "1"


def _headless_running(pid_path: Path) -> bool:
    if os.name == "nt":
        return False
    try:
        pid = int(pid_path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _rotate_headless_log(path: Path) -> None:
    try:
        if path.is_file() and path.stat().st_size > HEADLESS_LOG_CAP:
            path.write_text("", encoding="utf-8")
    except OSError:
        return


def _append_headless_log(path: Path, line: str) -> None:
    _rotate_headless_log(path)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def _reap_headless(
    proc: subprocess.Popen[bytes],
    diag: Path | None,
    pid_path: Path | None,
    home: Path | None,
    binary: str,
    started: float,
) -> None:
    try:
        code = proc.wait(timeout=HEADLESS_TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            code = proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            code = -1
        if diag is not None:
            _append_headless_log(diag, "timeout")
    if diag is not None:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        _append_headless_log(diag, f"exit {code} elapsed_ms {elapsed_ms}")
    if pid_path is not None and pid_path.exists():
        try:
            pid_path.unlink()
        except OSError:
            pass
    log_event("headless_exit", home=home, binary=binary, exit_status=code)


def build_adapter(participant: dict[str, Any], *, home: Path | None = None) -> WakeAdapter:
    adapter_id = str(participant.get("adapter") or "passive")
    mapping = {
        "webhook": WebhookAdapter,
        "cli": CliAdapter,
        "cli-tmux": CliAdapter,
        "desktop-app": DesktopAdapter,
        "passive": PassiveAdapter,
    }
    cls = mapping.get(adapter_id, PassiveAdapter)
    return cls(participant, home=home)


def _is_loopback(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in {"127.0.0.1", "localhost", "::1"}


def expected_cli_binary(client_id: str) -> str:
    return CLI_BINARIES.get(client_id, client_id)


def platform_cli_mode() -> str:
    if os.name == "nt" or platform.system() == "Windows":
        return "headless"
    return "tmux" if shutil.which("tmux") else "headless"
