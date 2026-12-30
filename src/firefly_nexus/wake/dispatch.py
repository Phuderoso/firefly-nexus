"""Deliver a signed wake after a Nexus message is stored. Failures never undo the send."""

from __future__ import annotations

import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from firefly_nexus.wake.adapters import NoRedirect
from firefly_nexus.wake.constants import SIG_HEADER
from firefly_nexus.wake.crypto import load_secret, sign
from firefly_nexus.wake.events import build_event, encode_event
from firefly_nexus.wake.logutil import log_event
from firefly_nexus.wake.paths import secret_path
from firefly_nexus.wake.store import participant_config

RETRY_DELAYS = (0.15, 0.4, 0.9)


def _post(url: str, body: bytes, signature: str) -> tuple[int, dict[str, Any]]:
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", SIG_HEADER: signature},
        method="POST",
    )
    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(request, timeout=5) as response:
            code = int(getattr(response, "status", None) or response.getcode() or 0)
            raw = response.read()
    except urllib.error.HTTPError as exc:
        if 300 <= exc.code < 400:
            return exc.code, {"status": "wake_failed", "reason": "redirect_blocked"}
        raw = exc.read() if hasattr(exc, "read") else b"{}"
        try:
            payload = json_loads(raw)
        except Exception:
            payload = {}
        return int(exc.code), payload
    except Exception as exc:  # noqa: BLE001
        raise ConnectionError(type(exc).__name__) from exc
    try:
        payload = json_loads(raw)
    except Exception:
        payload = {}
    return code, payload


def json_loads(raw: bytes) -> dict[str, Any]:
    import json

    data = json.loads(raw.decode("utf-8") or "{}")
    return data if isinstance(data, dict) else {}


def dispatch_wake(
    *,
    recipient: str,
    sender: str,
    msg_id: str,
    created: str,
    home: str | Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    row = participant_config(recipient, home)
    if not row:
        return {
            "wake": "passive",
            "wake_mode": "passive",
            "warning": f"{recipient} does not wake on its own; messages wait until someone opens the client.",
        }
    adapter = str(row.get("adapter") or "passive")
    if adapter == "passive":
        return {
            "wake": "passive",
            "wake_mode": "passive",
            "warning": row.get("warning")
            or f"{recipient} does not wake on its own; messages wait until someone opens the client.",
        }
    url = str(row.get("listen_url") or "")
    secret = load_secret(secret_path(recipient, home))
    if not url or not secret:
        log_event("dispatch_failed", home=home, recipient=recipient, reason="adapter_unconfigured")
        return {
            "wake": "wake_failed",
            "wake_mode": adapter,
            "reason": "adapter_unconfigured",
            "fix": "Run firefly-nexus wake setup --json --yes",
        }
    event = build_event(msg_id=msg_id, sender=sender, recipient=recipient, created=created, dry_run=dry_run)
    body = encode_event(event)
    last_reason = "adapter_unreachable"
    for delay in (0.0,) + RETRY_DELAYS:
        if delay:
            time.sleep(delay)
        signature = sign(secret, body)
        try:
            code, payload = _post(url, body, signature)
        except ConnectionError as exc:
            last_reason = str(exc) or "adapter_unreachable"
            continue
        if code == 401:
            return {"wake": "wake_failed", "wake_mode": adapter, "reason": "unauthorized"}
        status = str(payload.get("status") or "")
        if code == 200 and status in {"woken", "queued_cooldown", "queued_passive", "dry_run", "skipped_replay", "skipped_self_sender"}:
            wake = "ok" if status == "woken" else status
            # Send receipts never claim round-trip success; that is a setup/doctor gate.
            if status == "woken":
                wake = "woken"
            return {"wake": wake, "wake_mode": adapter, "adapter_status": status}
        last_reason = status or f"http_{code}"
        if code in {400, 401, 403, 404}:
            break
    log_event("dispatch_failed", home=home, recipient=recipient, reason=last_reason, msg_id=msg_id)
    return {
        "wake": "wake_failed",
        "wake_mode": adapter,
        "reason": last_reason,
        "fix": "Start the wake listener or run firefly-nexus wake doctor --json",
    }
