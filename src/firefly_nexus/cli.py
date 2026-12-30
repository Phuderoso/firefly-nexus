
"""firefly-nexus: root CLI that dispatches to installed Firefly Nexus services.

Hub commands (0.2.0): services, doctor, recover, autostart.
Exit codes: 0 ok | 1 problems found (doctor/recover) or refused write | 2 usage error
| 3 service failed to load or crashed (kept from 0.1.0).
"""

from __future__ import annotations

import importlib
import json
import os
import platform
import socket
import sys
from pathlib import Path
from typing import Any
from urllib import error as urlerror
from urllib import parse as urlparse
from urllib import request as urlrequest

from firefly_nexus import __version__, autostart, registry, resilience

PROG = "firefly-nexus"
HOMEPAGE = "https://firefly-nexus.limeprime.online"
INSTALL_HINT = "pipx install firefly-nexus   (or: uv tool install firefly-nexus; or a venv: python -m venv .venv)"
# Shortcuts for the primary built-in service: firefly-nexus <cmd> == firefly-nexus nexus <cmd>.
# doctor stays an engine shortcut when given engine flags (e.g. --local-mcp, --config PATH).
# `bridge` is a deprecated service-name alias kept so 0.4.0 autostart files keep working.
ENGINE_SHORTCUTS = ("discover", "doctor", "mcp")
HUB_COMMANDS = ("services", "doctor", "recover", "autostart", "wake")
DOCTOR_HUB_FLAGS = ("--json", "--check-url", "--timeout", "--state-dir", "--port", "-h", "--help")

EXIT_OK = 0
EXIT_PROBLEMS = 1
EXIT_USAGE = 2


def _usage(services: dict[str, registry.Service]) -> str:
    lines = [
        f"usage: {PROG} [-h] [-V] <command> [args...]",
        "",
        "Firefly Nexus: root CLI and pluggable service hub for AI agent infrastructure.",
        "",
        "commands:",
        "  services [--json]     list installed services (entry point group firefly_nexus.services)",
        "  doctor [--json] [--check-url URL] [--timeout S] [--state-dir DIR] [--port N]",
        "                        read-only health check of the hub, Nexus engine, plugins, state, ports, network",
        "  recover [--state-dir DIR] [--apply] [--json]",
        "                        find stale locks / corrupt JSON (dry-run; --apply fixes safely)",
        "  autostart [status|render] [--platform macos|linux|windows] [--output FILE] [--apply]",
        "                        reboot-survival templates (launchd, systemd --user, Task Scheduler)",
        "  wake detect|setup|doctor|status|restore|serve [--json]",
        "                        wake adapters for AI clients (JSON output for Connect)",
        "  send|who|inbox|serve|...  engine commands, e.g. firefly-nexus send <name> <message>",
        "  <service> [args...]   run an installed service, e.g. firefly-nexus nexus doctor",
        "  discover|mcp          shortcuts for the Nexus engine (doctor too, with engine flags)",
        "",
        "firefly-nexus is the main command; nexus is an optional shortcut for the same CLI.",
        "",
        "installed services:",
    ]
    if services:
        for s in services.values():
            lines.append(f"  {s.name:<20} {s.distribution or '?'} {s.version or '?'}")
    else:
        lines.append(f"  (none; install with: {INSTALL_HINT})")
    lines += ["", "options:", "  -h, --help     show this help and exit", "  -V, --version  show the version and exit",
              "", "exit codes: 0 ok, 1 problems found, 2 usage error, 3 service failed to load or crashed", "", HOMEPAGE]
    return "\n".join(lines)


def _services_cmd(args: list[str]) -> int:
    if args and args[0] in ("-h", "--help"):
        print(f"usage: {PROG} services [--json]")
        return 0
    unknown = [a for a in args if a != "--json"]
    if unknown:
        print(f"{PROG} services: unknown argument {unknown[0]!r}", file=sys.stderr)
        return 2
    disc = registry.discover_safe()
    services = disc.services
    warnings = [w for w in (registry.engine_version_warning(s) for s in services.values()) if w]
    if "--json" in args:
        data: dict[str, Any] = {"nexus": __version__, "group": registry.GROUP,
                                "services": [s.to_dict() for s in services.values()]}
        if disc.errors or warnings:
            data["errors"] = list(disc.errors)
            data["warnings"] = warnings
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        if not services:
            print(f"no services installed (install with: {INSTALL_HINT})")
        for s in services.values():
            print(f"{s.name} -> {s.distribution or '?'} {s.version or '?'}")
        for w in warnings:
            print(f"{PROG} services: warning: {w}", file=sys.stderr)
    for e in disc.errors:
        print(f"{PROG} services: {e}", file=sys.stderr)
    return registry.EXIT_PLUGIN_ERROR if disc.errors else 0


def _dispatch(service: registry.Service, argv: list[str]) -> int:
    return registry.call(service, argv, PROG)


# --------------------------------------------------------------------------- arg helpers


class UsageError(ValueError):
    pass


def _parse(args: list[str], *, flags: tuple[str, ...] = (), values: tuple[str, ...] = (),
           multi: tuple[str, ...] = ()) -> tuple[set[str], dict[str, Any], list[str]]:
    """Tiny parser: --flag, --opt VALUE, --opt=VALUE, repeated --multi; returns positionals."""
    seen: set[str] = set()
    opts: dict[str, Any] = {m: [] for m in multi}
    pos: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        key, eq, val = a.partition("=") if a.startswith("--") else (a, "", "")
        if key in flags and not eq:
            seen.add(key)
        elif key in values or key in multi:
            if not eq:
                i += 1
                if i >= len(args):
                    raise UsageError(f"{key} needs a value")
                val = args[i]
            if key in multi:
                opts[key].append(val)
            else:
                opts[key] = val
        elif a.startswith("-"):
            raise UsageError(f"unknown argument {a!r}")
        else:
            pos.append(a)
        i += 1
    return seen, opts, pos


def _float(val: str, name: str) -> float:
    try:
        v = float(val)
    except ValueError as e:
        raise UsageError(f"{name} must be a number, got {val!r}") from e
    if not v > 0 or v > 300:
        raise UsageError(f"{name} must be > 0 and <= 300 seconds")
    return v


# --------------------------------------------------------------------------- doctor (read-only)


def _environment_check() -> dict[str, Any]:
    pep = resilience.check_pep668(PROG).to_dict()
    py_ok = sys.version_info >= (3, 11)
    notes: list[str] = []
    if pep.get("externally_managed") and not pep.get("in_venv"):
        notes.append("PEP 668: this Python is externally managed; install with pipx or uv tool, or use a venv")
    in_venv = bool(pep.get("in_venv"))
    informational: list[str] = []
    if not pep.get("cli_on_path"):
        note = f"{PROG!r} is not on PATH (pipx ensurepath / uv tool update-shell, or run: python -m firefly_nexus)"
        if in_venv:
            # Inside a virtualenv the console script normally lives in the venv's bin/Scripts dir,
            # which is only on PATH while the venv is activated: informational, not a problem.
            informational.append(note + " [informational: running inside a virtualenv]")
        else:
            notes.append(note)
    status = "ok" if py_ok and not notes else ("error" if not py_ok else "warn")
    # Informational PATH note inside a venv: shown as "warn", but not counted as a problem (exit stays 0).
    informational_only = status == "ok" and bool(informational)
    if informational_only:
        status = "warn"
    return {"status": status, "informational_only": informational_only, "informational": informational, "in_venv": in_venv,
            "nexus_version": __version__, "python": platform.python_version(), "python_ok": py_ok,
            "executable": sys.executable, "platform": sys.platform,
            **{k: v for k, v in pep.items() if k != "in_venv"}, "notes": notes}


def _engine_check(services: dict[str, registry.Service]) -> dict[str, Any]:
    svc = services.get(registry.ENGINE_SERVICE)
    builtin = svc is not None and svc.distribution == "firefly-nexus"
    version = svc.version if svc else None
    compat_version = None
    try:
        from importlib.metadata import version as dist_version

        compat_version = dist_version("firefly-nexus")
    except Exception:  # noqa: BLE001
        compat_version = None
    if version is None:
        version = compat_version
    info: dict[str, Any] = {"installed": version is not None, "version": version,
                            "minimum": registry.MIN_ENGINE_VERSION, "entry_point": svc is not None,
                            "builtin": builtin, "compat_package": compat_version}
    if builtin:
        info.update(status="ok", detail=f"Nexus engine built into firefly-nexus {version}")
    elif version is None:
        info.update(status="error", detail="the Nexus engine is not installed",
                    hint=f"install with: {INSTALL_HINT}")
    elif not registry.version_at_least(version, registry.MIN_ENGINE_VERSION):
        info.update(status="warn", detail=f"firefly-nexus {version} is older than {registry.MIN_ENGINE_VERSION}; "
                    "watch/join/HMAC expected by firefly-nexus 0.2.1 may be missing; upgrade firefly-nexus")
    else:
        info.update(status="ok", detail=f"firefly-nexus {version} >= {registry.MIN_ENGINE_VERSION}")
    if version is not None and svc is None:
        info["status"] = "warn" if info["status"] == "ok" else info["status"]
        info["detail"] += "; entry point 'nexus' in firefly_nexus.services not found"
    # Path A = local MCP over stdio, must work offline: import check only, no process, no network.
    if version is None:
        info["path_a_stdio"] = "unavailable"
    else:
        try:
            importlib.import_module("firefly_nexus.engine")
            try:
                importlib.import_module("firefly_nexus.engine.local_mcp")
            except ModuleNotFoundError:
                pass
            info["path_a_stdio"] = "ok"
        except Exception as e:  # noqa: BLE001
            info["path_a_stdio"] = f"error: {type(e).__name__}: {e}"
            info["status"] = "error"
    return info


def _plugins_check(disc: registry.Discovery) -> dict[str, Any]:
    items = []
    broken = bool(disc.errors)
    for svc in disc.services.values():
        item: dict[str, Any] = dict(svc.to_dict())
        try:
            svc.load()
            item["load"] = "ok"
        except (Exception, SystemExit) as e:  # noqa: BLE001 - isolate per plugin
            item["load"] = "error"
            item["error"] = f"{type(e).__name__}: {e}"
            broken = True
        warn = registry.engine_version_warning(svc)
        if warn:
            item["version_warning"] = warn
        items.append(item)
    return {"status": "error" if broken else "ok", "group": registry.GROUP, "services": items,
            "errors": list(disc.errors)}


def _is_sqlite(path: Path) -> bool:
    """Single shared list: SQLite databases and all WAL/SHM/journal sidecars (resilience.is_sqlite_path)."""
    return resilience.is_sqlite_path(path)


def _lock_status(path: Path) -> dict[str, Any]:
    st = resilience.inspect_pid_file(path).to_dict()
    if st.get("status") == "invalid":
        try:
            raw = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            raw = "x"
        if not raw.strip():
            # Advisory flock files (e.g. firefly-nexus .lock) hold no PID: never stale by PID.
            st["status"] = "no_pid"
            st["detail"] = "lock file holds no PID metadata (advisory lock); left untouched"
    return st


def _state_check(state_dir: Path) -> dict[str, Any]:
    out: dict[str, Any] = {"path": str(state_dir), "exists": False, "status": "ok", "locks": [], "json": [],
                           "sqlite_skipped": [], "symlinks": [], "notes": []}
    if state_dir.is_symlink():
        out.update(exists=True, status="warn", symlinks=[str(state_dir)])
        out["notes"].append("state dir is a symlink; refused")
        return out
    if not state_dir.exists():
        out["notes"].append("directory does not exist yet (created on first use)")
        return out
    out["exists"] = True
    if not state_dir.is_dir():
        out.update(status="error")
        out["notes"].append("state path exists but is not a directory")
        return out
    if not os.access(state_dir, os.R_OK):
        out.update(status="error")
        out["notes"].append("state directory is not readable (permission denied)")
        return out
    if not os.access(state_dir, os.W_OK):
        out["status"] = "warn"
        out["notes"].append("state directory is not writable; services may fail to save state")
    perm = resilience.check_permissions(state_dir, max_mode=0o700)
    out["permissions"] = perm.to_dict()
    try:
        entries = sorted(state_dir.iterdir(), key=lambda p: p.name)
    except OSError as e:
        out.update(status="error")
        out["notes"].append(f"cannot list directory: {e}")
        return out

    def warn() -> None:
        if out["status"] == "ok":
            out["status"] = "warn"

    for entry in entries:
        if entry.is_symlink():
            out["symlinks"].append(str(entry))
            warn()
            continue
        if not entry.is_file():
            continue
        if _is_sqlite(entry):
            out["sqlite_skipped"].append(entry.name)  # never opened
            continue
        low = entry.name.lower()
        if low.endswith((".pid", ".lock")):
            st = _lock_status(entry)
            out["locks"].append(st)
            if st.get("status") in ("dead", "recycled", "invalid"):
                warn()
        elif low.endswith(".json") and ".corrupt." not in low:
            res = resilience.safe_read_json(entry, quarantine=False)
            out["json"].append({"path": str(entry), "status": res.status, "error": res.error})
            if res.status not in ("ok", "missing"):
                warn()
    if out["symlinks"]:
        out["notes"].append("symlink entries refused (not followed)")
    if any(lk.get("status") == "dead" for lk in out["locks"]) or any(
            j["status"] in ("corrupt", "schema_invalid") for j in out["json"]):
        out["notes"].append(f'hint: {PROG} recover --state-dir "{state_dir}" (dry-run), then add --apply')
    return out


def _classify_network_error(exc: BaseException) -> str:
    if isinstance(exc, resilience.PermanentError):
        return "permanent"
    if isinstance(exc, urlerror.HTTPError):
        return "transient" if exc.code in (408, 425, 429) or exc.code >= 500 else "permanent"
    if isinstance(exc, (TimeoutError, socket.timeout, ConnectionError, resilience.TransientError)):
        return "transient"
    if isinstance(exc, urlerror.URLError):
        reason = exc.reason
        if isinstance(reason, socket.gaierror):
            return "transient" if reason.errno == getattr(socket, "EAI_AGAIN", -3) else "permanent"
        if isinstance(reason, (TimeoutError, socket.timeout, ConnectionError)):
            return "transient"
        return "permanent"
    return "permanent"



def _network_check(url: str, timeout: float) -> dict[str, Any]:
    parsed = urlparse.urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return {"url": url, "status": "error", "reachable": False, "failure": "permanent", "attempts": 0,
                "detail": "--check-url must start with http:// or https://"}
    counter = {"n": 0}

    def once() -> dict[str, Any]:
        counter["n"] += 1
        req = urlrequest.Request(url, method="GET", headers={"User-Agent": f"{PROG}/{__version__}"})
        try:
            with urlrequest.urlopen(req, timeout=timeout) as resp:
                code = getattr(resp, "status", None) or resp.getcode()
        except urlerror.HTTPError as e:
            if e.code < 500 and e.code not in (408, 425, 429):
                return {"url": url, "status": "warn", "reachable": True, "http_status": e.code,
                        "failure": "permanent", "detail": f"server answered HTTP {e.code}"}
            raise resilience.TransientError(f"HTTP {e.code}") from e
        return {"url": url, "status": "ok", "reachable": True, "http_status": code,
                "detail": f"reachable (HTTP {code})"}

    try:
        out = resilience.retry_with_backoff(once, max_attempts=3, base_delay=0.25, max_delay=2.0)
    except Exception as e:  # noqa: BLE001 - report, never traceback
        kind = _classify_network_error(e)
        out = {"url": url, "status": "warn", "reachable": False, "failure": kind,
               "detail": f"{type(e).__name__}: {e} ({kind} failure; local stdio mode keeps working offline)"}
    out["attempts"] = counter["n"]
    return out


def run_doctor(state_dirs: list[Path] | None = None, ports: list[int] | None = None, url: str | None = None,
               timeout: float = resilience.DEFAULT_TIMEOUT_SECONDS) -> dict[str, Any]:
    checks: dict[str, Any] = {}
    checks["environment"] = _environment_check()
    disc = registry.discover_safe()
    checks["nexus"] = _engine_check(disc.services)
    checks["bridge"] = checks["nexus"]  # deprecated alias for one minor release
    checks["plugins"] = _plugins_check(disc)
    dirs = state_dirs if state_dirs else [resilience.default_state_dir()]
    checks["state"] = [_state_check(d) for d in dirs]
    checks["ports"] = []
    for p in ports or []:
        ps = resilience.check_port_available("127.0.0.1", p, timeout=min(timeout, 2.0)).to_dict()
        ps["status"] = "ok" if ps["available"] else "warn"
        checks["ports"].append(ps)
    if url:
        checks["network"] = _network_check(url, timeout)
    else:
        checks["network"] = {"status": "skipped",
                             "detail": "offline check only (pass --check-url URL to probe); "
                                       "the local stdio connector does not need the network"}
    env_status = checks["environment"]["status"]
    if checks["environment"].get("informational_only"):
        env_status = "ok"  # warn shown to the user, but not a failure
    statuses = [env_status] + [checks[k]["status"] for k in ("nexus", "plugins", "network")]
    statuses += [s["status"] for s in checks["state"]] + [p["status"] for p in checks["ports"]]
    problems = any(s in ("warn", "error") for s in statuses)
    code = registry.EXIT_PLUGIN_ERROR if checks["plugins"]["status"] == "error" else (EXIT_PROBLEMS if problems else 0)
    return {"nexus": __version__, "ok": not problems, "exit_code": code, "read_only": True, "checks": checks}


def _format_doctor(rep: dict[str, Any]) -> str:
    c = rep["checks"]
    env = c["environment"]
    lines = [f"{PROG} {__version__} doctor (read-only)"]
    lines.append(f"[{env['status']}] environment: Python {env['python']} on {env['platform']}; "
                 f"PEP 668 externally managed: {'yes' if env.get('externally_managed') else 'no'}; "
                 f"in venv: {'yes' if env.get('in_venv') else 'no'}; on PATH: {'yes' if env.get('cli_on_path') else 'no'}")
    for n in env["notes"]:
        lines.append(f"       - {n}")
    for n in env.get("informational", []):
        lines.append(f"       - info: {n}")
    if env["notes"] or env.get("informational"):
        lines.append(f"       - recommended install: {env.get('recommended_install')}")
    b = c["nexus"]
    lines.append(f"[{b['status']}] messaging service: {b['detail']}; local stdio connector (offline): {b['path_a_stdio']}")
    p = c["plugins"]
    lines.append(f"[{p['status']}] plugins ({p['group']}): {len(p['services'])} found")
    for s in p["services"]:
        extra = f" ({s['error']})" if s.get("error") else ""
        warn = f" [warn: {s['version_warning']}]" if s.get("version_warning") else ""
        shown = s["name"]
        lines.append(f"       - {shown}: {s['distribution'] or '?'} {s['version'] or '?'} "
                     f"load={s['load']}{extra}{warn}")
    for e in p["errors"]:
        lines.append(f"       - discovery error: {e}")
    for s in c["state"]:
        lines.append(f"[{s['status']}] state: {s['path']}" + ("" if s["exists"] else " (absent)"))
        for lk in s["locks"]:
            pid = f" (pid {lk['pid']})" if lk.get("pid") else ""
            lines.append(f"       - lock/pid {Path(lk['path']).name}: {lk['status']}{pid}")
        for js in s["json"]:
            err = f" ({js['error']})" if js.get("error") else ""
            lines.append(f"       - json {Path(js['path']).name}: {js['status']}{err}")
        if s["sqlite_skipped"]:
            lines.append(f"       - sqlite left untouched: {', '.join(s['sqlite_skipped'])}")
        for n in s["notes"]:
            lines.append(f"       - {n}")
    for pt in c["ports"]:
        lines.append(f"[{pt['status']}] port: {pt['detail']}")
    n = c["network"]
    lines.append(f"[{n['status']}] network: {n['detail']}")
    lines.append(f"result: {'ok' if rep['ok'] else 'problems found'} (exit {rep['exit_code']})")
    return "\n".join(lines)


def _doctor_cmd(args: list[str]) -> int:
    if args and args[0] in ("-h", "--help"):
        print(f"usage: {PROG} doctor [--json] [--check-url URL] [--timeout S] [--state-dir DIR] [--port N]\n"
              "read-only. Nexus flags (--local-mcp, --config PATH) run the Nexus doctor instead.")
        return 0
    try:
        seen, opts, pos = _parse(args, flags=("--json",), values=("--check-url", "--timeout"),
                                 multi=("--state-dir", "--port"))
        if pos:
            raise UsageError(f"unexpected argument {pos[0]!r}")
        timeout = _float(opts["--timeout"], "--timeout") if "--timeout" in opts else resilience.DEFAULT_TIMEOUT_SECONDS
        ports = []
        for raw in opts["--port"]:
            try:
                ports.append(int(raw))
            except ValueError as e:
                raise UsageError(f"--port must be an integer, got {raw!r}") from e
    except UsageError as e:
        print(f"{PROG} doctor: {e}", file=sys.stderr)
        return EXIT_USAGE
    dirs = [Path(d).expanduser() for d in opts["--state-dir"]]
    try:
        rep = run_doctor(dirs, ports, opts.get("--check-url"), timeout)
    except (OSError, ValueError) as e:  # UnicodeDecodeError is a ValueError: never a raw traceback
        rep = {"nexus": __version__, "ok": False, "exit_code": EXIT_PROBLEMS, "read_only": True,
               "error": f"{type(e).__name__}: {e}"}
        if "--json" in seen:
            print(json.dumps(rep, indent=2, ensure_ascii=False))
        else:
            print(f"{PROG} doctor: could not complete diagnostics: {rep['error']}")
        return EXIT_PROBLEMS
    print(json.dumps(rep, indent=2, ensure_ascii=False) if "--json" in seen else _format_doctor(rep))
    return int(rep["exit_code"])


DOCTOR_VALUE_FLAGS = ("--check-url", "--timeout", "--state-dir", "--port")


def _doctor_is_engine(rest: list[str]) -> bool:
    """Engine doctor when any flag is not a hub doctor flag (keeps 0.1.0 shortcut, e.g. --local-mcp)."""
    i = 0
    while i < len(rest):
        a = rest[i]
        key, eq, _ = a.partition("=") if a.startswith("--") else (a, "", "")
        if key not in DOCTOR_HUB_FLAGS:
            return True
        if key in DOCTOR_VALUE_FLAGS and not eq:
            i += 1  # skip the option value
        i += 1
    return False


# --------------------------------------------------------------------------- recover


def _recover_cmd(args: list[str]) -> int:
    if args and args[0] in ("-h", "--help"):
        print(f"usage: {PROG} recover [--state-dir DIR] [--apply] [--json]\n"
              "dry-run by default; --apply removes dead PID files and quarantines corrupt JSON as .corrupt.<ts>.\n"
              "Never touches SQLite files (.db/.sqlite/-wal/-shm) and never removes live or recycled PIDs.")
        return 0
    try:
        seen, opts, pos = _parse(args, flags=("--apply", "--json"), values=("--state-dir",))
        if pos:
            raise UsageError(f"unexpected argument {pos[0]!r}")
    except UsageError as e:
        print(f"{PROG} recover: {e}", file=sys.stderr)
        return EXIT_USAGE
    state_dir = Path(opts["--state-dir"]).expanduser() if "--state-dir" in opts else resilience.default_state_dir()
    if _is_sqlite(state_dir):
        print(f"{PROG} recover: refusing to operate on a SQLite database path: {state_dir}", file=sys.stderr)
        return EXIT_USAGE
    apply = "--apply" in seen
    try:
        rep = resilience.recover_state(state_dir, apply=apply).to_dict()
    except (OSError, ValueError) as e:  # UnicodeDecodeError is a ValueError: clean report, no traceback
        rep = {"state_dir": str(state_dir), "dry_run": not apply, "ok": False, "actions": [],
               "errors": [f"{type(e).__name__}: {e}"]}
    if "--json" in seen:
        print(json.dumps(rep, indent=2, ensure_ascii=False))
    else:
        mode = "dry-run (nothing changed; pass --apply to act)" if rep.get("dry_run") else "apply"
        print(f"{PROG} recover [{mode}]: {rep.get('state_dir')}")
        for a in rep.get("actions", []):
            kind = str(a.get("kind"))
            if kind.startswith(("skip_", "warn_")):
                state = "kept"
            else:
                state = "applied" if a.get("applied") else ("planned" if rep.get("dry_run") else "not applied")
            line = f"  - {kind}: {a.get('path')} [{state}] {a.get('detail') or ''}".rstrip()
            if a.get("backup_path"):
                line += f" -> {a['backup_path']}"
            print(line)
        if not rep.get("actions"):
            print("  - nothing to recover")
        for e in rep.get("errors", []):
            print(f"  ! {e}")
    return EXIT_OK if rep.get("ok") else EXIT_PROBLEMS


# --------------------------------------------------------------------------- autostart


def _autostart_cmd(args: list[str]) -> int:
    usage = (f"usage: {PROG} autostart [status|render] [--platform macos|linux|windows] [--program PATH] "
             "[--workdir DIR] [--output FILE] [--apply] [--json] [-- <service args...>]")
    if args and args[0] in ("-h", "--help"):
        print(usage + "\nrender prints a preview by default; --apply writes the template to --output (atomic).\n"
              "Nothing is ever registered with launchd, systemd or Task Scheduler by this command.")
        return 0
    extra: list[str] | None = None
    if "--" in args:
        k = args.index("--")
        args, extra = args[:k], args[k + 1:]
    try:
        seen, opts, pos = _parse(args, flags=("--apply", "--json"),
                                 values=("--platform", "--program", "--workdir", "--output"))
        if len(pos) > 1 or (pos and pos[0] not in ("status", "render")):
            raise UsageError(f"unexpected argument {pos[0] if pos else ''!r}")
        plat = autostart.detect_platform(opts.get("--platform"))
    except (UsageError, autostart.AutostartError) as e:
        print(f"{PROG} autostart: {e}", file=sys.stderr)
        return EXIT_USAGE
    action = pos[0] if pos else "status"
    as_json = "--json" in seen
    if action == "status":
        if "--apply" in seen:
            print(f"{PROG} autostart: --apply is only valid with 'render'", file=sys.stderr)
            return EXIT_USAGE
        locs = autostart.installed_locations(plat)
        info = {"platform": plat, "sys_platform": sys.platform, "template_file": autostart.FILENAMES[plat],
                "installed": any(p.is_file() for p in locs), "checked": [str(p) for p in locs],
                "read_only": True, "render": f"{PROG} autostart render --platform {plat}"}
        if plat == "windows":
            info["note"] = "check registered tasks with: schtasks /Query /TN \"Firefly Nexus\""
        if as_json:
            print(json.dumps(info, indent=2, ensure_ascii=False))
        else:
            print(f"{PROG} autostart status (read-only): platform={plat}")
            for p in locs:
                print(f"  - {p}: {'installed' if p.is_file() else 'not installed'}")
            if "note" in info:
                print(f"  - {info['note']}")
            print(f"  - preview a template: {info['render']}")
        return EXIT_OK
    if "--output" in opts and any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in opts["--output"]):
        print(f"{PROG} autostart: --output must not contain control characters", file=sys.stderr)
        return EXIT_USAGE
    program = [opts["--program"], "-m", "firefly_nexus"] if "--program" in opts else None
    workdir = Path(opts["--workdir"]).expanduser() if "--workdir" in opts else None
    try:
        text = autostart.render(plat, program, extra, workdir)
    except autostart.AutostartError as e:
        print(f"{PROG} autostart: {e}", file=sys.stderr)
        return EXIT_USAGE
    if "--apply" not in seen:
        if as_json:
            print(json.dumps({"platform": plat, "preview": True, "written": None, "content": text,
                              "would_write": opts.get("--output"),
                              "install": autostart.install_hint(plat, opts.get("--output") or autostart.FILENAMES[plat])},
                             indent=2, ensure_ascii=False))
        else:
            sys.stdout.write(text)
            print("# preview only: nothing written. Add --apply --output FILE to save it.", file=sys.stderr)
        return EXIT_OK
    if "--output" not in opts:
        print(f"{PROG} autostart render: --apply needs --output FILE (nothing is installed automatically)",
              file=sys.stderr)
        return EXIT_USAGE
    out = Path(opts["--output"]).expanduser()
    if out.is_dir():
        out = out / autostart.FILENAMES[plat]
    try:
        autostart.write_rendered(out, text)
    except (OSError, resilience.ResilienceError) as e:
        print(f"{PROG} autostart render: could not write {out}: {type(e).__name__}: {e} "
              "(any previous file was left unchanged)", file=sys.stderr)
        return EXIT_PROBLEMS
    hints = autostart.install_hint(plat, str(out))
    if as_json:
        print(json.dumps({"platform": plat, "preview": False, "written": str(out), "install": hints},
                         indent=2, ensure_ascii=False))
    else:
        print(f"wrote {out}")
        print("to install it yourself (not done automatically):")
        for h in hints:
            print(f"  {h}")
    return EXIT_OK


# --------------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        return _main(args)
    except KeyboardInterrupt:
        print(f"{PROG}: interrupted", file=sys.stderr)
        return 130
    except BrokenPipeError:
        return 0


def _engine_commands() -> frozenset[str]:
    """Subcommands of the built-in engine (send, who, inbox, serve, ...), read from its parser."""
    try:
        import argparse
        import contextlib
        import io

        from firefly_nexus.engine import cli as engine_cli

        captured: list[argparse.ArgumentParser] = []
        original = argparse.ArgumentParser.parse_args

        def grab(self, *a, **k):  # noqa: ANN001
            captured.append(self)
            raise _StopParsing

        argparse.ArgumentParser.parse_args = grab  # type: ignore[method-assign]
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                engine_cli.main(["--help"])
        except _StopParsing:
            pass
        finally:
            argparse.ArgumentParser.parse_args = original  # type: ignore[method-assign]
        names: set[str] = set()
        for parser in captured[:1]:
            for action in parser._actions:
                if isinstance(action, argparse._SubParsersAction):
                    names.update(action.choices)
        return frozenset(names)
    except Exception:  # noqa: BLE001 - never crash the hub because of introspection
        return frozenset()


class _StopParsing(BaseException):
    pass


def _main(args: list[str]) -> int:
    if not args or args[0] in ("-h", "--help", "help"):
        print(_usage(registry.discover()))
        return 0 if args else 2
    head, rest = args[0], args[1:]
    if head in ("-V", "--version", "version"):
        print(f"{PROG} {__version__}")
        return 0
    if head == "services":
        return _services_cmd(rest)
    if head == "recover":
        return _recover_cmd(rest)
    if head == "autostart":
        return _autostart_cmd(rest)
    if head == "wake":
        from firefly_nexus.wake.cli import main as wake_main

        return wake_main(rest)
    if head == "doctor" and not _doctor_is_engine(rest):
        return _doctor_cmd(rest)
    services = registry.discover()
    key = head.lower() if not head.startswith("-") else ""
    svc = services.get(key) if key else None
    if svc is None and key == registry.DEPRECATED_ENGINE_SERVICE:
        svc = services.get(registry.ENGINE_SERVICE)
        if svc is not None:
            print(f"{PROG}: 'bridge' is deprecated; use '{PROG} nexus' or '{PROG} <command>'", file=sys.stderr)
    if svc is not None:
        return _dispatch(svc, rest)
    engine = services.get(registry.ENGINE_SERVICE)
    if head in ENGINE_SHORTCUTS or (engine is not None and not head.startswith("-")
                                    and head in _engine_commands()):
        if engine is None:
            print(f"{PROG}: '{head}' needs the Nexus engine (pipx install firefly-nexus)", file=sys.stderr)
            return 2
        return _dispatch(engine, args)
    print(f"{PROG}: unknown command or service {head!r}. Try '{PROG} services'.", file=sys.stderr)
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

