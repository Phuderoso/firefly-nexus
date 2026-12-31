
"""Service discovery for Firefly Nexus.

A service is any installed distribution that declares an entry point in the
firefly_nexus.services group, for example in its pyproject.toml::

    [project.entry-points."firefly_nexus.services"]
    nexus = "firefly_nexus.engine.cli:main"

The entry point must resolve to a callable main(argv: list[str] | None) -> int.
Nothing is imported until a service is actually dispatched to.

Failure isolation (0.2.0): a broken, missing or crashing plugin never takes the
hub or other services down. Load failures and runtime crashes are reported as a
single clean line (no raw traceback) with the deterministic exit code 3 kept
from 0.1.0.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib.metadata import EntryPoint, entry_points
from typing import Any

GROUP = "firefly_nexus.services"
ENGINE_SERVICE = "nexus"
DEPRECATED_ENGINE_SERVICE = "bridge"  # 0.4.0 service name; accepted for one minor release
MIN_ENGINE_VERSION = "0.11.0"
EXIT_PLUGIN_ERROR = 3
_NAME_OK = set("abcdefghijklmnopqrstuvwxyz0123456789-_")


@dataclass(frozen=True)
class Service:
    name: str
    distribution: str | None
    version: str | None
    value: str
    entry_point: EntryPoint

    def load(self) -> Callable[..., int]:
        fn = self.entry_point.load()
        if not callable(fn):
            raise TypeError(f"service {self.name!r} entry point is not callable: {self.value}")
        return fn

    def to_dict(self) -> dict[str, str | None]:
        return {"name": self.name, "distribution": self.distribution, "version": self.version, "entry_point": self.value}


BUILTIN_ENGINE = "firefly_nexus.engine.cli:main"


def builtin_engine() -> Service:
    """The engine shipped inside firefly-nexus itself (0.3.0+)."""
    from firefly_nexus import __version__

    ep = EntryPoint(name=ENGINE_SERVICE, value=BUILTIN_ENGINE, group=GROUP)
    return Service(name=ENGINE_SERVICE, distribution="firefly-nexus", version=__version__,
                   value=BUILTIN_ENGINE, entry_point=ep)


def _is_compat_engine(ep: EntryPoint) -> bool:
    """True for the engine entry point declared by firefly-nexus (compat package or <= 0.11)."""
    dist = getattr(ep, "dist", None)
    name = getattr(dist, "name", None) if dist else None
    if not name or name.lower().replace("_", "-") != "firefly-nexus":
        return False
    module = ep.value.split(":", 1)[0].strip()
    return module.startswith(("firefly_nexus.engine", "firefly_nexus.bridge"))


@dataclass
class Discovery:
    services: dict[str, Service] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


def _valid(name: str) -> bool:
    return bool(name) and set(name.lower()) <= _NAME_OK and not name.startswith("-")


def discover_safe() -> Discovery:
    """Discover services, isolating enumeration and per-entry-point failures."""
    result = Discovery()
    try:
        eps = list(entry_points(group=GROUP))
    except Exception as e:  # noqa: BLE001 - broken metadata must not crash the hub
        result.errors.append(f"could not enumerate {GROUP}: {type(e).__name__}: {e}")
        result.services = {ENGINE_SERVICE: builtin_engine()}
        return result
    found: dict[str, Service] = {}
    for ep in eps:
        try:
            key = ep.name.lower()
            if key in (ENGINE_SERVICE, DEPRECATED_ENGINE_SERVICE) and _is_compat_engine(ep):
                # firefly-nexus declaring the engine itself (current `nexus` or 0.4.0 `bridge`):
                # the built-in engine is used instead. Any other plugin with those names still wins.
                continue
            if not _valid(key) or key in found:
                continue
            dist = getattr(ep, "dist", None)
            found[key] = Service(
                name=key,
                distribution=getattr(dist, "name", None) if dist else None,
                version=getattr(dist, "version", None) if dist else None,
                value=ep.value,
                entry_point=ep,
            )
        except Exception as e:  # noqa: BLE001 - one bad entry point never hides the others
            result.errors.append(f"skipping broken entry point {getattr(ep, 'name', '?')!r}: {type(e).__name__}: {e}")
    if ENGINE_SERVICE not in found:
        found[ENGINE_SERVICE] = builtin_engine()
    result.services = dict(sorted(found.items()))
    return result


def discover() -> dict[str, Service]:
    """Installed services keyed by lowercase name (first one wins on a duplicate name)."""
    return discover_safe().services


def get(name: str) -> Service | None:
    key = name.lower()
    services = discover()
    if key in services:
        return services[key]
    if key == DEPRECATED_ENGINE_SERVICE:
        return services.get(ENGINE_SERVICE)
    return None


_PEP440_RE = re.compile(
    r"^v?(?:(?P<epoch>[0-9]+)!)?(?P<release>[0-9]+(?:\.[0-9]+)*)"
    r"(?:[-_.]?(?P<pre_l>alpha|beta|preview|pre|a|b|c|rc)[-_.]?(?P<pre_n>[0-9]+)?)?"
    r"(?:(?:-(?P<post_n1>[0-9]+))|(?:[-_.]?(?P<post_l>post|rev|r)[-_.]?(?P<post_n2>[0-9]+)?))?"
    r"(?:[-_.]?(?P<dev_l>dev)[-_.]?(?P<dev_n>[0-9]+)?)?"
    r"(?:\+(?P<local>[a-z0-9]+(?:[-_.][a-z0-9]+)*))?$"
)
_PRE_LETTER = {"alpha": "a", "beta": "b", "c": "rc", "pre": "rc", "preview": "rc"}
_PRE_ORDER = {"a": 0, "b": 1, "rc": 2}


def version_tuple(version: str | None) -> tuple[int, ...]:
    """Numeric release prefix of a version string ('0.10.0rc1' -> (0, 10, 0))."""
    if not version:
        return ()
    m = re.match(r"\s*v?(\d+(?:\.\d+)*)", str(version))
    if not m:
        return ()
    return tuple(int(p) for p in m.group(1).split("."))


def _version_key(version: str | None) -> tuple[Any, ...] | None:
    """PEP 440 ordering key: dev < a/alpha < b/beta < rc < final < post (stdlib only).

    Returns None when the string is not a recognizable version.
    """
    if not version:
        return None
    m = _PEP440_RE.match(str(version).strip().lower())
    if not m:
        return None
    epoch = int(m.group("epoch") or 0)
    release = [int(p) for p in m.group("release").split(".")]
    while len(release) > 1 and release[-1] == 0:
        release.pop()  # 0.10 == 0.10.0
    pre_l = m.group("pre_l")
    post_n: int | None = None
    if m.group("post_n1") is not None:
        post_n = int(m.group("post_n1"))
    elif m.group("post_l") is not None:
        post_n = int(m.group("post_n2") or 0)
    dev_n = int(m.group("dev_n") or 0) if m.group("dev_l") is not None else None
    if pre_l is None and post_n is None and dev_n is not None:
        pre_key: tuple[int, ...] = (-1,)  # X.Y.devN sorts before any pre-release of X.Y
    elif pre_l is None:
        pre_key = (1,)  # final release (optionally with post/dev)
    else:
        pre_key = (0, _PRE_ORDER[_PRE_LETTER.get(pre_l, pre_l)], int(m.group("pre_n") or 0))
    post_key = -1 if post_n is None else post_n
    dev_key = (1, 0) if dev_n is None else (0, dev_n)  # .devN sorts before the same release without it
    return (epoch, tuple(release), pre_key, post_key, dev_key)


def _pad_release(a: tuple[int, ...], b: tuple[int, ...]) -> tuple[tuple[int, ...], tuple[int, ...]]:
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)), b + (0,) * (n - len(b))


def _cmp_keys(k1: tuple[Any, ...], k2: tuple[Any, ...]) -> int:
    left = (k1[0],) + _pad_release(k1[1], k2[1])[:1] + k1[2:]
    right = (k2[0],) + _pad_release(k1[1], k2[1])[1:] + k2[2:]
    return (left > right) - (left < right)


def version_at_least(version: str | None, minimum: str) -> bool:
    """True when version >= minimum under PEP 440 ordering (pre-releases of minimum do not pass)."""
    have = _version_key(version)
    if have is None:
        # Fallback for unusual strings: numeric prefix only.
        nums, want = version_tuple(version), version_tuple(minimum)
        if not nums:
            return False
        a, b = _pad_release(nums, want)
        return a >= b
    want_key = _version_key(minimum)
    if want_key is None:
        return False
    return _cmp_keys(have, want_key) >= 0


def engine_version_warning(service: Service) -> str | None:
    """Warning text when the Nexus engine service is older than the version 0.2.0 expects."""
    if service.name != ENGINE_SERVICE or not service.version:
        return None
    if service.distribution == "firefly-nexus":
        return None  # built-in engine: its version is the firefly-nexus version
    if version_at_least(service.version, MIN_ENGINE_VERSION):
        return None
    return (f"firefly-nexus {service.version} is older than {MIN_ENGINE_VERSION} "
            "(watch/join/HMAC expected by firefly-nexus 0.2.1); upgrade with: pipx upgrade firefly-nexus "
            "(or: uv tool upgrade firefly-nexus)")


def _exit_from_system_exit(e: SystemExit) -> int:
    code = e.code
    if isinstance(code, int):
        return code
    if code is None:
        return 0
    print(str(code), file=sys.stderr)
    return 1


def call(service: Service, argv: list[str], prog: str = "firefly-nexus") -> int:
    """Load and run a service, isolating load failures and runtime crashes (exit 3)."""
    try:
        fn = service.load()
    except (Exception, SystemExit) as e:  # noqa: BLE001 - broken plugin: report, never crash the hub
        if isinstance(e, SystemExit) and e.code in (0, None):
            return 0
        print(f"{prog}: service {service.name!r} failed to load: {type(e).__name__}: {e}", file=sys.stderr)
        print(f"{prog}: other services are unaffected; run '{prog} doctor' for details.", file=sys.stderr)
        return EXIT_PLUGIN_ERROR
    try:
        rc = fn(argv)
    except SystemExit as e:
        return _exit_from_system_exit(e)
    except KeyboardInterrupt:
        print(f"{prog}: service {service.name!r} interrupted", file=sys.stderr)
        return 130
    except BaseException as e:  # noqa: BLE001 - runtime crash inside plugin: clean message, exit 3
        print(f"{prog}: service {service.name!r} crashed: {type(e).__name__}: {e}", file=sys.stderr)
        print(f"{prog}: other services are unaffected; run '{prog} doctor' for details.", file=sys.stderr)
        return EXIT_PLUGIN_ERROR
    return rc if isinstance(rc, int) and not isinstance(rc, bool) else 0

