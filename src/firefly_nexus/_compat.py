"""Deprecated import alias: ``firefly_nexus.bridge`` maps to ``firefly_nexus.engine``.

The alias is undocumented and kept for one minor release so existing scripts
and 0.4.0 installs keep importing. New code uses ``firefly_nexus.engine``.
"""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import importlib.util
import sys
import types
import warnings

_OLD = "firefly_nexus.bridge"
_NEW = "firefly_nexus.engine"
_WARNED = False


def _warn() -> None:
    global _WARNED
    if _WARNED:
        return
    _WARNED = True
    warnings.warn(
        "firefly_nexus.bridge is deprecated; import firefly_nexus.engine instead",
        DeprecationWarning,
        stacklevel=3,
    )


class _AliasLoader(importlib.abc.Loader):
    def __init__(self, real_name: str) -> None:
        self.real_name = real_name

    def create_module(self, spec):
        _warn()
        real = importlib.import_module(self.real_name)
        # Keep a distinct module object so aliasing the package does not rewrite
        # firefly_nexus.engine.__spec__ / resources.files() for the real package.
        module = types.ModuleType(spec.name)
        skipped = {"__name__", "__loader__", "__package__", "__spec__", "__path__", "__file__", "__cached__"}
        for key, value in real.__dict__.items():
            if key not in skipped:
                module.__dict__[key] = value
        if getattr(real, "__file__", None):
            module.__file__ = real.__file__
        if hasattr(real, "__path__"):
            module.__path__ = list(real.__path__)
        sys.modules[spec.name] = module
        return module

    def exec_module(self, module) -> None:
        return None

    def _real_loader(self):
        spec = importlib.util.find_spec(self.real_name)
        return None if spec is None else spec.loader

    def get_code(self, fullname):
        loader = self._real_loader()
        get_code = getattr(loader, "get_code", None)
        if get_code is None:
            return None
        return get_code(self.real_name)

    def is_package(self, fullname):
        loader = self._real_loader()
        is_package = getattr(loader, "is_package", None)
        if is_package is None:
            return False
        return bool(is_package(self.real_name))


class _AliasFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname != _OLD and not fullname.startswith(_OLD + "."):
            return None
        suffix = fullname[len(_OLD) :]
        real = _NEW + suffix
        if suffix == ".bridge":
            real = _NEW + ".session"
        real_spec = importlib.util.find_spec(real)
        if real_spec is None:
            return None
        is_pkg = real_spec.submodule_search_locations is not None
        spec = importlib.machinery.ModuleSpec(fullname, _AliasLoader(real), origin=real_spec.origin, is_package=is_pkg)
        if is_pkg:
            spec.submodule_search_locations = real_spec.submodule_search_locations
        return spec


def install() -> None:
    if not any(isinstance(finder, _AliasFinder) for finder in sys.meta_path):
        sys.meta_path.insert(0, _AliasFinder())
