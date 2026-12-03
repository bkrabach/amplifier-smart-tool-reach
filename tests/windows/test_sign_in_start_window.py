"""The sign-in entry starts a console program through conhost --headless; that must show no window."""

import ctypes
import subprocess
import sys
import time
from pathlib import Path

import pytest
from amplifier_reach import installation

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows console windows")

CONSOLE_CLASSES = {"ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS"}
MARK = "import pathlib,sys,time; pathlib.Path(sys.argv[1]).write_text('ran'); time.sleep(6)"


def console_windows():
    """Handles of the console windows a person could see right now."""
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.IsWindowVisible.argtypes = [ctypes.c_void_p]
    user.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    found = set()

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def each(window, _):
        name = ctypes.create_unicode_buffer(256)
        user.GetClassNameW(window, name, 256)
        if name.value in CONSOLE_CLASSES and user.IsWindowVisible(window):
            found.add(window)
        return True

    user.EnumWindows(each, None)
    return found


def new_console_windows(command, flags, marker):
    before = console_windows()
    # No standard handles, as at sign-in. Given any, conhost --headless takes them for a
    # terminal connection and ends without running the program.
    process = subprocess.Popen(command, creationflags=flags)
    try:
        appeared = set()
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            appeared |= console_windows() - before
            time.sleep(0.1)
        assert marker.read_text() == "ran", "the program did not run"
        return appeared
    finally:
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)


def test_headless_start_runs_the_program_and_shows_no_console_window(tmp_path):
    program = [sys.executable, "-c", MARK]
    # First show that this desktop does display a console window for the plain start,
    # so that seeing none for the headless start means something.
    plain = new_console_windows([*program, str(tmp_path / "plain")], subprocess.CREATE_NEW_CONSOLE, tmp_path / "plain")
    if not plain:
        pytest.skip("This session displays no console windows, so a hidden one cannot be told apart.")
    # A user folder with a space in its name is common. Reach the program and its argument
    # through such paths, written as the sign-in entry writes its command line.
    import _winapi

    folder = tmp_path / "program folder"
    _winapi.CreateJunction(str(Path(sys._base_executable).parent), str(folder))
    try:
        marker = tmp_path / "headless marker"
        entry = installation._sign_in_entries([str(folder / "python.exe"), "-c", MARK, str(marker)])[0]["text"]
        assert entry.startswith("conhost.exe --headless ")
        headless = new_console_windows(entry, subprocess.DETACHED_PROCESS, marker)
    finally:
        folder.rmdir()
    assert headless == set()
