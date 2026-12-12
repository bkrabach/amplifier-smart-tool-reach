"""Amplifier Reach: ordinary tools for local and remote browsers and desktops."""

__version__ = "0.6.2"


def _keep_bundled_libraries_to_this_program(environ=None, *, frozen=None, platform=None):
    """Let programs started from here find their libraries where the system keeps them.

    The packaged program finds its bundled libraries through LD_LIBRARY_PATH. Its launcher
    sets that before Python starts, when the loader reads it, and keeps the value it found
    in LD_LIBRARY_PATH_ORIG. Left in the environment it reaches every program started from
    here, and a system program built against a newer library than the bundled one then
    does not load. This program starts itself again through the same launcher, which sets
    the name anew.
    """
    import os
    import sys

    environ = os.environ if environ is None else environ
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    if not frozen or not (sys.platform if platform is None else platform).startswith("linux"):
        return
    found = environ.pop("LD_LIBRARY_PATH_ORIG", None)
    if found:
        environ["LD_LIBRARY_PATH"] = found
    else:
        environ.pop("LD_LIBRARY_PATH", None)


_keep_bundled_libraries_to_this_program()


def __getattr__(name):
    if name == "AmplifierReach":
        from amplifier_reach.client import AmplifierReach

        return AmplifierReach
    if name == "Engine":
        from amplifier_reach.engine import Engine

        return Engine
    raise AttributeError(name)
