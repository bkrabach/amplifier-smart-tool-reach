"""Amplifier Reach: ordinary tools for local and remote browsers and desktops."""

__version__ = "0.4.2"


def __getattr__(name):
    if name == "AmplifierReach":
        from amplifier_reach.client import AmplifierReach

        return AmplifierReach
    if name == "Engine":
        from amplifier_reach.engine import Engine

        return Engine
    raise AttributeError(name)
