"""Amplifier Reach: ordinary tools for local and remote browsers and desktops."""

__version__ = "0.6.13"


def _keep_bundled_libraries_to_this_program(environ=None, *, frozen=None, platform=None):
    """Let programs started from here find their libraries where the system keeps them.

    On Linux the packaged program finds its bundled libraries through LD_LIBRARY_PATH. Its
    launcher sets that before Python starts, when the loader reads it, and keeps the value
    it found in LD_LIBRARY_PATH_ORIG. Left in the environment it reaches every program
    started from here, and a system program built against a newer library than the bundled
    one then does not load.

    On Windows the launcher names the bundled folder with SetDllDirectoryW. Windows hands
    that folder to every program started from here, which then takes a DLL from it before
    the system's copy. The folder is kept for this program alone with os.add_dll_directory,
    which Python's imports and ctypes search and which started programs do not inherit.

    This program starts itself again through the same launcher, which sets both anew.
    Returns what keeps the folder added on Windows, so that the caller holds it.
    """
    import os
    import sys

    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    platform = sys.platform if platform is None else platform
    if not frozen:
        return None
    if platform == "win32":
        import ctypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        # Asked with no buffer, Windows gives the size the folder needs with its terminator.
        folder = ctypes.create_unicode_buffer(kernel.GetDllDirectoryW(0, None) + 1)
        kernel.GetDllDirectoryW(len(folder), folder)
        if not folder.value:
            return None
        kept = os.add_dll_directory(folder.value)
        if not kernel.SetDllDirectoryW(None):
            raise ctypes.WinError(ctypes.get_last_error())
        return kept
    if platform.startswith("linux"):
        environ = os.environ if environ is None else environ
        found = environ.pop("LD_LIBRARY_PATH_ORIG", None)
        if found:
            environ["LD_LIBRARY_PATH"] = found
        else:
            environ.pop("LD_LIBRARY_PATH", None)
    return None


_BUNDLED_DLL_FOLDER = _keep_bundled_libraries_to_this_program()


def __getattr__(name):
    if name == "AmplifierReach":
        from amplifier_reach.client import AmplifierReach

        return AmplifierReach
    if name == "Engine":
        from amplifier_reach.engine import Engine

        return Engine
    if name == "collect_diagnostics":
        from amplifier_reach.diagnostics import collect_diagnostics

        return collect_diagnostics
    raise AttributeError(name)
