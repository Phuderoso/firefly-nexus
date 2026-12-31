"""Firefly Nexus: root package and pluggable service hub (engine included: firefly_nexus.engine)."""

from firefly_nexus._compat import install as _install_engine_alias

_install_engine_alias()

__version__ = "0.4.0"
__all__ = ["__version__"]
