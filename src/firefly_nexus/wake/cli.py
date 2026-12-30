"""Machine-readable wake CLI for Firefly Nexus Connect."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from firefly_nexus.wake.constants import DEFAULT_ROUND_TRIP_TIMEOUT_SEC
from firefly_nexus.wake.detect import desktop_wake_allowed, detect
from firefly_nexus.wake.gui import run_guided_setup
from firefly_nexus.wake.server import serve_participant
from firefly_nexus.wake.setup import doctor_wake, restore_wake, setup_wake, status_wake


def _emit(payload: dict[str, Any], as_json: bool) -> None:
    clean = {key: value for key, value in payload.items() if not str(key).startswith("_")}
    if as_json:
        print(json.dumps(clean, indent=2, ensure_ascii=False))
        return
    print(json.dumps(clean, indent=2, ensure_ascii=False))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="firefly-nexus wake", description="Wake adapters for Firefly Nexus clients.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    detect_p = sub.add_parser("detect", help="Read-only scan of installed clients")
    setup_p = sub.add_parser("setup", help="Provision adapters and run the round-trip gate")
    doctor_p = sub.add_parser("doctor", help="Round-trip wake check for every participant")
    status_p = sub.add_parser("status", help="Show configured wake adapters")
    restore_p = sub.add_parser("restore", help="Remove wake services, secrets, and URLs created by setup")
    serve_p = sub.add_parser("serve", help="Run one participant wake listener on 127.0.0.1")
    gui_p = sub.add_parser("gui", help="Open the guided setup page on 127.0.0.1")

    for item in (detect_p, setup_p, doctor_p, status_p, restore_p, serve_p, gui_p):
        item.add_argument("--json", action="store_true", help="Print machine-readable JSON")
        item.add_argument("--home", default=None, help="Home directory override")
        item.add_argument("--dir", default=None, help="Local mailbox directory")

    setup_p.add_argument("--yes", action="store_true", help="Apply setup without prompting")
    setup_p.add_argument("--dry-run", action="store_true")
    setup_p.add_argument("--opt-in-desktop", action="append", default=[], help="Allow desktop wake for this app id")
    setup_p.add_argument("--opt-in-headless", action="append", default=[], help="Allow paid headless wake for cursor-agent")
    setup_p.add_argument("--headless-debug", action="store_true", help="Keep full headless client output in the diagnostic log")
    setup_p.add_argument("--enable-services", action="store_true", help="Load and start wake services after writing them")
    setup_p.add_argument("--no-enable-services", action="store_true", help="Write service files without loading the OS scheduler")
    setup_p.add_argument("--timeout", type=float, default=DEFAULT_ROUND_TRIP_TIMEOUT_SEC)
    setup_p.add_argument("--no-start", action="store_true", help="Write config without starting listeners")

    doctor_p.add_argument("--timeout", type=float, default=DEFAULT_ROUND_TRIP_TIMEOUT_SEC)
    restore_p.add_argument("--yes", action="store_true")
    restore_p.add_argument("--dry-run", action="store_true")
    serve_p.add_argument("--participant", required=True)
    serve_p.add_argument("--port", type=int, default=None)

    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "json", False))

    if args.cmd == "detect":
        _emit(detect(home=args.home), as_json)
        return 0
    if args.cmd == "status":
        _emit(status_wake(home=args.home, directory=args.dir), as_json)
        return 0
    if args.cmd == "setup":
        if not args.yes and not args.dry_run:
            print("wake setup needs --yes (or --dry-run).", file=sys.stderr)
            return 2
        if args.opt_in_desktop:
            if not desktop_wake_allowed():
                print(
                    "Desktop wake is off in 0.4.0. --opt-in-desktop is refused unless the test-only switch is set.",
                    file=sys.stderr,
                )
                return 2
        enable_services = bool(args.enable_services) or (bool(args.yes) and not args.home and not args.no_enable_services)
        opted_headless = list(args.opt_in_headless or [])
        if "cursor-agent" in opted_headless and sys.platform != "darwin":
            print(
                "cursor-agent headless wake is available only on macOS in 0.4.0.",
                file=sys.stderr,
            )
        elif "cursor-agent" in opted_headless:
            print(
                "cursor-agent headless wake can still use Grep and Glob, and it can still reach other MCP servers. "
                "The allow list is not exclusive.",
                file=sys.stderr,
            )
        for client_id in opted_headless:
            if client_id != "cursor-agent":
                print(
                    f"Headless wake is available only for cursor-agent in 0.4.0. {client_id} stays on tmux or passive.",
                    file=sys.stderr,
                )
        payload = setup_wake(
            home=args.home,
            directory=args.dir,
            opt_in_desktop=list(args.opt_in_desktop or []),
            opt_in_headless=list(args.opt_in_headless or []),
            enable_services=enable_services,
            start=not args.no_start,
            timeout=float(args.timeout),
            dry_run=bool(args.dry_run),
            isolated=bool(args.home),
            headless_debug=bool(args.headless_debug),
        )
        servers = payload.pop("_servers", [])
        _emit(payload, as_json)
        for server in servers:
            server.shutdown()
        return 0 if payload.get("ok") else 1
    if args.cmd == "doctor":
        payload = doctor_wake(home=args.home, directory=args.dir, timeout=float(args.timeout))
        _emit(payload, as_json)
        return 0 if payload.get("ok") else 1
    if args.cmd == "restore":
        if not args.yes and not args.dry_run:
            print("wake restore needs --yes (or --dry-run).", file=sys.stderr)
            return 2
        payload = restore_wake(home=args.home, dry_run=bool(args.dry_run), isolated=bool(args.home))
        _emit(payload, as_json)
        return 0 if payload.get("ok") else 1
    if args.cmd == "serve":
        serve_participant(args.participant, home=args.home, port=args.port)
        return 0
    if args.cmd == "gui":
        return run_guided_setup(home=args.home, directory=args.dir, open_browser=True)
    return 2
