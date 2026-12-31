"""Public Nexus engine API and the single runtime version source.

Lazy exports preserve the import surface without eagerly importing transport
or daemon modules (and without creating version/import cycles).
"""

from importlib import import_module
from typing import TYPE_CHECKING

__version__ = "0.4.0"
__all__ = ["Nexus", "Receipt", "__version__"]

if TYPE_CHECKING:
    from firefly_nexus.engine.messages import Receipt as Receipt
    from firefly_nexus.engine.session import Nexus as Nexus


def __getattr__(name):
    modules = {"Nexus": ".session", "Receipt": ".messages", "Bridge": ".session"}
    if name not in modules:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(modules[name], __name__), name)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(__all__))
