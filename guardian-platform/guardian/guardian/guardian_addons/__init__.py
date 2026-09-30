"""Guardian add-ons: extension API, caller reputation, live call cues.

Imports are lazy so that the desktop sentinel can use redact / attackshape / sealed without
pulling in FastAPI."""
from importlib import import_module

__all__ = ["mount_addons", "CallState", "analyze"]


def __getattr__(name):
    if name == "mount_addons":
        return import_module(".api", __name__).mount_addons
    if name in ("CallState", "analyze"):
        return getattr(import_module(".cues", __name__), name)
    raise AttributeError(name)
