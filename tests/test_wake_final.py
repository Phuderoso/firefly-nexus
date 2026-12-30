"""Final wake regressions: round-trip wait, opt-in registration, and restore leftovers."""

from __future__ import annotations

import json

from firefly_nexus.cli import main
from firefly_nexus.wake.constants import DEFAULT_ROUND_TRIP_TIMEOUT_SEC
from firefly_nexus.wake.gui import _PAGE
from firefly_nexus.wake.paths import state_path, wake_dir
from firefly_nexus.wake.setup import restore_wake, setup_wake
from firefly_nexus.wake.store import save_manifest


def test_default_round_trip_timeout_is_120_seconds():
    assert DEFAULT_ROUND_TRIP_TIMEOUT_SEC == 120.0
    assert "120 seconds" in _PAGE


def test_setup_and_doctor_cli_use_the_default_timeout(tmp_path, monkeypatch, capsys):
    seen: dict[str, float] = {}

    def fake_setup(**kwargs):
        seen["setup"] = float(kwargs["timeout"])
        return {"ok": True, "participants": []}

    def fake_doctor(**kwargs):
        seen["doctor"] = float(kwargs["timeout"])
        return {"ok": True, "participants": []}

    monkeypatch.setattr("firefly_nexus.wake.cli.setup_wake", fake_setup)
    monkeypatch.setattr("firefly_nexus.wake.cli.doctor_wake", fake_doctor)
    home = tmp_path / "home"
    home.mkdir()
    assert main(["wake", "setup", "--json", "--yes", "--home", str(home)]) == 0
    assert main(["wake", "doctor", "--json", "--home", str(home)]) == 0
    capsys.readouterr()
    assert seen == {"setup": 120.0, "doctor": 120.0}


def test_opt_in_headless_registers_participant_on_fresh_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(home))
    monkeypatch.setattr(
        "firefly_nexus.wake.detect.shutil.which",
        lambda name: "/usr/bin/cursor-agent" if name == "cursor-agent" else None,
    )
    report = setup_wake(
        home=home,
        opt_in_headless=["cursor-agent"],
        timeout=0.2,
        start=False,
        isolated=True,
        enable_services=False,
    )
    assert report.get("reason") != "no_participants"
    assert any(item["name"] == "cursor-agent" for item in report["participants"])


def test_restore_removes_state_and_headless_logs(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    state = state_path("cursor-agent", home)
    state.parent.mkdir(parents=True)
    state.write_text("{}\n", encoding="utf-8")
    log = wake_dir(home) / "logs" / "headless-cursor-agent.log"
    log.parent.mkdir(parents=True)
    log.write_text("exit\n", encoding="utf-8")
    save_manifest({"files": [], "services": [], "secrets": [], "urls": []}, home)
    restored = restore_wake(home=home, isolated=True)
    assert restored["ok"] is True
    assert not state.exists()
    assert not log.exists()
    assert not state.parent.exists()


def test_setup_cli_opt_in_headless_on_fresh_home(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(home))
    monkeypatch.setattr(
        "firefly_nexus.wake.detect.shutil.which",
        lambda name: "/usr/bin/cursor-agent" if name == "cursor-agent" else None,
    )
    rc = main(
        [
            "wake",
            "setup",
            "--json",
            "--yes",
            "--home",
            str(home),
            "--opt-in-headless",
            "cursor-agent",
            "--timeout",
            "0.2",
            "--no-start",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert rc in (0, 1)
    assert payload.get("reason") != "no_participants"
    assert any(item["name"] == "cursor-agent" for item in payload["participants"])
