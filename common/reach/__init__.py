"""Reach: ordinary tools for local and remote browsers and desktops."""

__version__ = "0.1.2"


def __getattr__(name):
    if name == "Reach":
        from reach.client import Reach

        return Reach
    if name == "Engine":
        from reach.engine import Engine

        return Engine
    raise AttributeError(name)
