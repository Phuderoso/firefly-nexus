"""Service discovery for Firefly Nexus.

A service is any installed distribution that declares an entry point in the
`firefly_nexus.services` group, for example in its pyproject.toml::

    [project.entry-points."firefly_nexus.services"]
    bridge = "firefly_bridge.cli:main"

The entry point must resolve to a callable `main(argv: list[str] | None) -> int`.
Nothing is imported until a service is actually dispatched to.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from importlib.metadata import EntryPoint, entry_points

GROUP = "firefly_nexus.services"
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


def _valid(name: str) -> bool:
    return bool(name) and set(name.lower()) <= _NAME_OK and not name.startswith("-")


def discover() -> dict[str, Service]:
    """Installed services keyed by lowercase name (first one wins on a duplicate name)."""
    found: dict[str, Service] = {}
    for ep in entry_points(group=GROUP):
        key = ep.name.lower()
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
    return dict(sorted(found.items()))


def get(name: str) -> Service | None:
    return discover().get(name.lower())
