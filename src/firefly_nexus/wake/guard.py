"""HMAC is checked by the caller. This module enforces replay, loop, cooldown, and rate limits."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from firefly_nexus.wake.constants import (
    DEFAULT_COOLDOWN_SEC,
    DEFAULT_HOURLY_LIMIT,
    DEFAULT_PAIR_LIMIT_PER_HOUR,
)


class WakeGuard:
    def __init__(
        self,
        state_file: Path,
        *,
        self_names: set[str] | None = None,
        cooldown_sec: float = DEFAULT_COOLDOWN_SEC,
        pair_limit: int = DEFAULT_PAIR_LIMIT_PER_HOUR,
        hourly_limit: int = DEFAULT_HOURLY_LIMIT,
    ) -> None:
        self.state_file = state_file
        self.self_names = {name.strip().lower() for name in (self_names or set()) if name}
        self.cooldown_sec = float(cooldown_sec)
        self.pair_limit = int(pair_limit)
        self.hourly_limit = int(hourly_limit)
        self._lock = threading.Lock()
        self._state = self._load()

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("seen", [])
                data.setdefault("pair_hits", [])
                data.setdefault("hour_hits", [])
                data.setdefault("last_wake_epoch", 0.0)
                data.setdefault("pending", False)
                return data
        except (OSError, ValueError):
            pass
        return {
            "seen": [],
            "pair_hits": [],
            "hour_hits": [],
            "last_wake_epoch": 0.0,
            "pending": False,
        }

    def _save(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self._state, indent=2, sort_keys=True) + "\n"
        self.state_file.write_text(payload, encoding="utf-8")
        try:
            self.state_file.chmod(0o600)
        except OSError:
            pass

    def _prune(self, now: float) -> None:
        cutoff = now - 3600
        self._state["pair_hits"] = [hit for hit in self._state.get("pair_hits", []) if hit.get("t", 0) >= cutoff]
        self._state["hour_hits"] = [stamp for stamp in self._state.get("hour_hits", []) if stamp >= cutoff]
        seen = list(self._state.get("seen", []))
        if len(seen) > 500:
            self._state["seen"] = seen[-400:]

    def inspect(self, *, msg_id: str, sender: str, recipient: str, now: float | None = None) -> dict[str, Any]:
        clock = time.time() if now is None else now
        with self._lock:
            self._prune(clock)
            sender_key = (sender or "").strip().lower()
            if sender_key and sender_key in self.self_names:
                return {"action": "skip", "status": "skipped_self_sender"}
            if msg_id and msg_id in self._state.get("seen", []):
                return {"action": "skip", "status": "skipped_replay"}
            pair_count = sum(
                1
                for hit in self._state.get("pair_hits", [])
                if hit.get("from") == sender_key and hit.get("to") == (recipient or "").strip().lower()
            )
            if pair_count >= self.pair_limit:
                return {"action": "skip", "status": "skipped_pair_limit"}
            if len(self._state.get("hour_hits", [])) >= self.hourly_limit:
                return {"action": "skip", "status": "skipped_hourly_limit"}
            elapsed = clock - float(self._state.get("last_wake_epoch") or 0)
            if elapsed < self.cooldown_sec:
                self._state["pending"] = True
                self._state["pending_event"] = {
                    "from": sender,
                    "to": recipient,
                    "msg_id": msg_id,
                }
                self._save()
                remaining = round(self.cooldown_sec - elapsed, 3)
                return {"action": "queue", "status": "queued_cooldown", "remaining_sec": remaining}
            return {"action": "wake", "status": "ready"}

    def mark_seen(self, msg_id: str) -> None:
        if not msg_id:
            return
        with self._lock:
            seen = list(self._state.get("seen", []))
            if msg_id not in seen:
                seen.append(msg_id)
                self._state["seen"] = seen
                self._save()

    def mark_woken(self, *, sender: str, recipient: str, msg_id: str, now: float | None = None) -> None:
        clock = time.time() if now is None else now
        with self._lock:
            self._prune(clock)
            if msg_id and msg_id not in self._state.get("seen", []):
                self._state.setdefault("seen", []).append(msg_id)
            self._state["last_wake_epoch"] = clock
            self._state["pending"] = False
            self._state.pop("pending_event", None)
            self._state.setdefault("hour_hits", []).append(clock)
            self._state.setdefault("pair_hits", []).append(
                {
                    "t": clock,
                    "from": (sender or "").strip().lower(),
                    "to": (recipient or "").strip().lower(),
                }
            )
            self._save()

    def take_pending(self, now: float | None = None) -> dict[str, Any] | None:
        clock = time.time() if now is None else now
        with self._lock:
            if not self._state.get("pending"):
                return None
            elapsed = clock - float(self._state.get("last_wake_epoch") or 0)
            if elapsed < self.cooldown_sec:
                return None
            event = dict(self._state.get("pending_event") or {})
            self._state["pending"] = False
            self._state.pop("pending_event", None)
            self._save()
            return event

    def mark_pending(self, *, sender: str, recipient: str, msg_id: str) -> None:
        with self._lock:
            self._state["pending"] = True
            self._state["pending_event"] = {"from": sender, "to": recipient, "msg_id": msg_id}
            self._save()

    def pending(self) -> bool:
        with self._lock:
            return bool(self._state.get("pending"))
