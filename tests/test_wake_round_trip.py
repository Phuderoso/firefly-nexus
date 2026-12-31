"""Round-trip gate: wake=ok only after the same participant returns the ping nonce."""

from __future__ import annotations

import json
import threading
import time

from firefly_nexus.engine.hello import hello
from firefly_nexus.engine.local_mcp import LocalMCP
from firefly_nexus.wake.constants import PING_PREFIX
from firefly_nexus.wake.crypto import generate_secret, write_secret
from firefly_nexus.wake.paths import secret_path
from firefly_nexus.wake.server import WakeServer
from firefly_nexus.wake.setup import round_trip
from firefly_nexus.wake.store import save_config


def test_round_trip_ok_when_same_participant_returns_nonce(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    mailbox = home / ".firefly-nexus" / "local-mailbox"
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(home))
    hello("bob", directory=str(mailbox))
    fake = tmp_path / "desk.json"
    fake.write_text(json.dumps({"composer": "", "focused": True, "locked": False, "permission": True, "typed": []}))
    monkeypatch.setenv("FIREFLY_NEXUS_WAKE_FAKE_DESKTOP", str(fake))
    monkeypatch.setenv("FIREFLY_NEXUS_WAKE_TEST", "1")
    secret = generate_secret()
    write_secret(secret_path("bob", home), secret)
    save_config(
        {
            "cooldown_sec": 0,
            "participants": {
                "bob": {
                    "adapter": "desktop-app",
                    "desktop_app": "TestApp",
                    "opt_in_desktop": True,
                    "self_names": ["bob"],
                }
            },
        },
        home,
    )
    server = WakeServer("bob", home=home, port=0)
    port = server.port
    server.shutdown()
    cfg = {
        "cooldown_sec": 0,
        "participants": {
            "bob": {
                "adapter": "desktop-app",
                "desktop_app": "TestApp",
                "opt_in_desktop": True,
                "self_names": ["bob"],
                "port": port,
                "listen_url": f"http://127.0.0.1:{port}/wake",
            }
        },
    }
    save_config(cfg, home)
    server = WakeServer("bob", home=home, port=port)
    server.start_background()

    stop = threading.Event()

    def client() -> None:
        bob = LocalMCP(mailbox, "bob")
        while not stop.is_set():
            box = bob.read_messages({})
            for message in box.get("messages") or []:
                body = str(message.get("body") or "")
                if body.startswith(PING_PREFIX):
                    nonce = body[len(PING_PREFIX) :]
                    bob.send_message({"to": "nexus-wake-probe", "body": f"{PING_PREFIX}{nonce}"})
                    bob.mark_read({"id": message["id"]})
                    return
            time.sleep(0.05)

    thread = threading.Thread(target=client, daemon=True)
    thread.start()
    try:
        result = round_trip("bob", home=home, directory=mailbox, timeout=3.0)
        assert result["wake"] == "ok"
        assert result["nonce_confirmed"] is True
    finally:
        stop.set()
        server.shutdown()
