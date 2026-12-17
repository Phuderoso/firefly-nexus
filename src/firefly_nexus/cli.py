"""firefly-nexus: root CLI that dispatches to installed Firefly Nexus services."""

from __future__ import annotations

import json
import sys

from firefly_nexus import __version__, registry

PROG = "firefly-nexus"
HOMEPAGE = "https://firefly-nexus.limeprime.online"
# Shortcuts for the primary built-in service: firefly-nexus <cmd> == firefly-nexus bridge <cmd>.
BRIDGE_SHORTCUTS = ("discover", "doctor", "mcp")
RESERVED = {"services", "help", "version"}


def _usage(services: dict[str, registry.Service]) -> str:
    lines = [
        f"usage: {PROG} [-h] [-V] <command> [args...]",
        "",
        "Firefly Nexus: root CLI and pluggable service hub for AI agent infrastructure.",
        "",
        "commands:",
        "  services [--json]     list installed services (entry point group firefly_nexus.services)",
        "  <service> [args...]   run an installed service, e.g. firefly-nexus bridge doctor",
        "  discover|doctor|mcp   shortcuts for the bridge service",
        "",
        "installed services:",
    ]
    if services:
        for s in services.values():
            lines.append(f"  {s.name:<20} {s.distribution or '?'} {s.version or '?'}")
    else:
        lines.append("  (none; pip install firefly-nexus[all])")
    lines += ["", "options:", "  -h, --help     show this help and exit", "  -V, --version  show the version and exit", "", HOMEPAGE]
    return "\n".join(lines)


def _services_cmd(args: list[str]) -> int:
    services = registry.discover()
    if args and args[0] in ("-h", "--help"):
        print(f"usage: {PROG} services [--json]")
        return 0
    unknown = [a for a in args if a != "--json"]
    if unknown:
        print(f"{PROG} services: unknown argument {unknown[0]!r}", file=sys.stderr)
        return 2
    if "--json" in args:
        print(json.dumps({"nexus": __version__, "group": registry.GROUP,
                          "services": [s.to_dict() for s in services.values()]}, indent=2))
        return 0
    if not services:
        print("no services installed (pip install firefly-nexus[all])")
        return 0
    for s in services.values():
        print(f"{s.name} -> {s.distribution or '?'} {s.version or '?'}")
    return 0


def _dispatch(service: registry.Service, argv: list[str]) -> int:
    try:
        fn = service.load()
    except Exception as e:  # noqa: BLE001 - broken plugin: report, never crash the hub
        print(f"{PROG}: service {service.name!r} failed to load: {type(e).__name__}: {e}", file=sys.stderr)
        return 3
    try:
        rc = fn(argv)
    except SystemExit as e:
        code = e.code
        return code if isinstance(code, int) else (0 if code is None else 1)
    return rc if isinstance(rc, int) else 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        print(_usage(registry.discover()))
        return 0 if args else 2
    head, rest = args[0], args[1:]
    if head in ("-V", "--version", "version"):
        print(f"{PROG} {__version__}")
        return 0
    if head == "services":
        return _services_cmd(rest)
    services = registry.discover()
    svc = services.get(head.lower()) if not head.startswith("-") else None
    if svc is not None:
        return _dispatch(svc, rest)
    if head in BRIDGE_SHORTCUTS:
        bridge = services.get("bridge")
        if bridge is None:
            print(f"{PROG}: '{head}' needs the bridge service (pip install firefly-nexus[bridge])", file=sys.stderr)
            return 2
        return _dispatch(bridge, args)
    print(f"{PROG}: unknown command or service {head!r}. Try '{PROG} services'.", file=sys.stderr)
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
