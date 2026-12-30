"""Public wake events carry routing fields only. Message bodies stay in Nexus."""

from __future__ import annotations

import json
from typing import Any

from firefly_nexus.wake.constants import EVENT_NAME

PUBLIC_FIELDS = ("event", "msg_id", "from", "to", "created", "dry_run")


def build_event(
    *,
    msg_id: str,
    sender: str,
    recipient: str,
    created: str,
    dry_run: bool = False,
) -> dict[str, Any]:
    return {
        "event": EVENT_NAME,
        "msg_id": str(msg_id),
        "from": str(sender),
        "to": str(recipient),
        "created": str(created),
        "dry_run": bool(dry_run),
    }


def encode_event(event: dict[str, Any]) -> bytes:
    public = {key: event[key] for key in PUBLIC_FIELDS if key in event}
    public.setdefault("event", EVENT_NAME)
    public.setdefault("dry_run", False)
    return json.dumps(public, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


def parse_event(body: bytes) -> dict[str, Any]:
    payload = json.loads(body.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("event must be an object")
    return payload


def event_has_body_field(payload: dict[str, Any]) -> bool:
    return any(key in payload for key in ("body", "corpo", "text", "message", "prompt"))
