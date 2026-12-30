"""Guided setup, service argv, log retention, and Mac composer helpers."""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from firefly_nexus.wake.desktop import composer_is_empty, process_names_for
from firefly_nexus.wake.gui import start_setup_server
from firefly_nexus.wake.launch import wake_serve_argv
from firefly_nexus.wake.logutil import LOG_CAP_BYTES, log_event, log_path, rotate_log
from firefly_nexus.wake.paths import log_path as wake_log_path
from firefly_nexus.wake.setup import restore_wake
from firefly_nexus.wake.store import save_manifest


def test_placeholder_text_is_treated_as_empty():
    assert composer_is_empty("")
    assert composer_is_empty("Ask Gemini")
    assert not composer_is_empty("please keep this draft")


def test_process_names_cover_known_apps():
    assert "Gemini" in process_names_for("Gemini")
    assert "Zed" in process_names_for("Zed")


def test_frozen_service_argv_uses_binary_not_module(tmp_path, monkeypatch):
    monkeypatch.setattr("firefly_nexus.wake.launch.sys.frozen", True, raising=False)
    monkeypatch.setenv("FIREFLY_NEXUS_WAKE_TEST", "1")
    binary = tmp_path / "Firefly Nexus"
    binary.write_bytes(b"fake")
    monkeypatch.setattr("firefly_nexus.wake.launch.sys.executable", str(binary))
    argv = wake_serve_argv("bob", str(tmp_path / "home"))
    assert argv[0].endswith("firefly-nexus")
    assert "/.firefly-nexus/bin/" in argv[0] or argv[0].endswith("firefly-nexus")
    assert "-m" not in argv
    assert argv[1:3] == ["wake", "serve"]


def test_log_rotates_and_restore_removes_logs(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("FIREFLY_NEXUS_HOME", str(home))
    path = log_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x" * (LOG_CAP_BYTES + 10), encoding="utf-8")
    rotate_log(home)
    assert path.with_name(path.name + ".1").is_file()
    log_event("received", home=home, participant="bob", msg_id="m-1")
    assert wake_log_path(home).is_file()
    save_manifest({"files": [], "services": [], "secrets": [], "urls": []}, home)
    restored = restore_wake(home=home, isolated=True)
    assert restored["ok"] is True
    assert not wake_log_path(home).exists()
    assert not wake_log_path(home).with_name("wake.log.1").exists()


def _request(url: str, *, headers: dict[str, str] | None = None, data: bytes | None = None) -> tuple[int, dict | str]:
    request = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            raw = response.read().decode("utf-8")
            try:
                return int(response.status), json.loads(raw)
            except ValueError:
                return int(response.status), raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            return int(exc.code), json.loads(raw)
        except ValueError:
            return int(exc.code), raw


def test_guided_setup_rejects_rebinding_and_csrf(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    httpd, app = start_setup_server(home=home)
    try:
        base = f"http://127.0.0.1:{app.port}"
        code, page = _request(base + "/")
        assert code == 200
        assert "Firefly Nexus setup" in str(page)
        code, payload = _request(base + "/api/detect")
        assert code == 403
        code, payload = _request(
            base + "/api/detect",
            headers={"Host": "evil.example", "X-Nexus-Setup-Token": app.token},
        )
        assert code == 403
        code, payload = _request(
            base + "/api/detect",
            headers={"X-Nexus-Setup-Token": app.token, "Origin": "http://evil.example"},
        )
        assert code == 403
        code, payload = _request(
            base + "/api/detect",
            headers={"X-Nexus-Setup-Token": app.token, "Origin": f"http://127.0.0.1:{app.port}"},
        )
        assert code == 200
        assert payload["ok"] is True
    finally:
        httpd.shutdown()
        httpd.server_close()
