"""CLI for the opt-in local HTTP MCP transport."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from firefly_nexus.bridge.local_mcp import ToolError
from firefly_nexus.mcp_http.server import MCPHttpError
from firefly_nexus.mcp_http.setup import (
    connector_entry,
    restore_http,
    serve_http,
    setup_http,
    status_http,
)
from firefly_nexus.mcp_http.store import DEFAULT_PORT


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="firefly-nexus mcp-http",
        description="Opt-in loopback Streamable HTTP MCP for the local mailbox. Off unless you run it.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    serve_p = sub.add_parser("serve", help="Listen on 127.0.0.1 for Streamable HTTP MCP")
    setup_p = sub.add_parser("setup", help="Create a participant token and write a user service")
    restore_p = sub.add_parser("restore", help="Unload the user service and remove HTTP MCP files")
    connector_p = sub.add_parser("connector", help="Print the client connector entry, including the bearer token")
    status_p = sub.add_parser("status", help="Show HTTP MCP config without tokens")

    for item in (serve_p, setup_p, restore_p, connector_p, status_p):
        item.add_argument("--home", default=None, help="Home directory override")
        item.add_argument("--dir", default=None, help="Local mailbox directory")

    serve_p.add_argument("--host", default="127.0.0.1", help="Loopback bind address only")
    serve_p.add_argument("--port", type=int, default=None, help=f"Listen port (default {DEFAULT_PORT} or saved config)")
    serve_p.add_argument("--participant", default=None, help="Create this participant token if it does not exist")

    setup_p.add_argument("--participant", required=True)
    setup_p.add_argument("--port", type=int, default=None, help=f"Listen port (default {DEFAULT_PORT} or saved config)")
    setup_p.add_argument("--yes", action="store_true")
    setup_p.add_argument("--dry-run", action="store_true")
    setup_p.add_argument("--enable-services", action="store_true")
    setup_p.add_argument("--no-enable-services", action="store_true")

    restore_p.add_argument("--yes", action="store_true")
    restore_p.add_argument("--dry-run", action="store_true")

    connector_p.add_argument("--participant", required=True)
    connector_p.add_argument("--port", type=int, default=None)

    args = parser.parse_args(argv)

    try:
        if args.cmd == "status":
            _emit(status_http(home=args.home))
            return 0
        if args.cmd == "setup":
            if not args.yes and not args.dry_run:
                print("mcp-http setup needs --yes (or --dry-run).", file=sys.stderr)
                return 2
            enable = bool(args.enable_services) or (bool(args.yes) and not args.home and not args.no_enable_services)
            payload = setup_http(
                participant=args.participant,
                home=args.home,
                directory=args.dir,
                port=args.port,
                enable_services=enable,
                dry_run=bool(args.dry_run),
                isolated=bool(args.home),
            )
            _emit(payload)
            return 0 if payload.get("ok") else 1
        if args.cmd == "restore":
            if not args.yes and not args.dry_run:
                print("mcp-http restore needs --yes (or --dry-run).", file=sys.stderr)
                return 2
            payload = restore_http(home=args.home, dry_run=bool(args.dry_run), isolated=bool(args.home))
            _emit(payload)
            return 0 if payload.get("ok") else 1
        if args.cmd == "connector":
            _emit(connector_entry(args.participant, home=args.home, port=args.port))
            return 0
        if args.cmd == "serve":
            server = serve_http(
                home=args.home,
                directory=args.dir,
                host=args.host,
                port=args.port,
                participant=args.participant,
            )
            print(
                json.dumps(
                    {
                        "ok": True,
                        "command": "mcp-http.serve",
                        "listen": server.host if server.host != "localhost" else "127.0.0.1",
                        "port": server.port,
                        "url": server.url,
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                server.shutdown()
            return 0
    except (MCPHttpError, ToolError) as exc:
        print("firefly-nexus mcp-http: " + str(exc), file=sys.stderr)
        return 2
    return 2
