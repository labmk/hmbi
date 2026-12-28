"""hmbi — Family daily-planning assistant."""

from importlib.metadata import version as _version

try:
    __version__ = _version(__name__)
except Exception:
    __version__ = "0.2.0"

__all__ = ["__version__"]