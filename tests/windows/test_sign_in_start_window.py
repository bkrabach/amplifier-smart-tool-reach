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


def parentage(process):
    """A process's parent and command line while it still runs, for a failure message."""
    asked = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            f"Get-CimInstance Win32_Process -Filter 'ProcessId={process}' | "
            "ForEach-Object { 'parent ' + $_.ParentProcessId + ', command line ' + $_.CommandLine }",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    return ", " + (asked.stdout.strip() or "already ended")


def console_windows():
    """The console windows a person could see right now: handle, then what it is and its owning process."""
    user = ctypes.WinDLL("user32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    user.IsWindowVisible.argtypes = [ctypes.c_void_p]
    user.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    user.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.QueryFullProcessImageNameW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_wchar_p,
        ctypes.POINTER(ctypes.c_ulong),
    ]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    found = {}

    def program(owner):
        process = kernel.OpenProcess(0x1000, False, owner)  # query limited information
        if not process:
            return "an unnamed program"
        try:
            path, size = ctypes.create_unicode_buffer(1024), ctypes.c_ulong(1024)
            named = kernel.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size))
            return Path(path.value).name if named else "an unnamed program"
        finally:
            kernel.CloseHandle(process)

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def each(window, _):
        name = ctypes.create_unicode_buffer(256)
        user.GetClassNameW(window, name, 256)
        if name.value in CONSOLE_CLASSES and user.IsWindowVisible(window):
            owner = ctypes.c_ulong()
            user.GetWindowThreadProcessId(window, ctypes.byref(owner))
            found[window] = (f"{name.value} of {program(owner.value)}, process {owner.value}", owner.value)
        return True

    user.EnumWindows(each, None)
    return found


def new_console_windows(command, flags, marker, explain=False):
    """The console windows that appear while the command runs, and the process that was started."""
    before = console_windows()
    # No standard handles, as at sign-in. Given any, conhost --headless takes them for a
    # terminal connection and ends without running the program.
    process = subprocess.Popen(command, creationflags=flags)
    try:
        appeared = {}
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            for window, (described, owner) in console_windows().items():
                if window not in before and window not in appeared:
                    # Where no window is expected, say at once where its process came from.
                    appeared[window] = described + (parentage(owner) if explain else "")
            time.sleep(0.1)
        assert marker.read_text() == "ran", "the program did not run"
        return appeared, process.pid
    finally:
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)


def test_headless_start_runs_the_program_and_shows_no_console_window(tmp_path):
    # A user folder with a space in its name is common. Reach the program and its argument
    # through such paths, written as the sign-in entry writes its command line.
    import _winapi

    folder = tmp_path / "program folder"
    _winapi.CreateJunction(str(Path(sys._base_executable).parent), str(folder))
    try:
        marker = tmp_path / "headless marker"
        entry = installation._sign_in_entries([str(folder / "python.exe"), "-c", MARK, str(marker)])[0]["text"]
        assert entry.startswith("conhost.exe --headless ")
        # The headless start goes first: a terminal that the plain start below is still opening
        # on a slow machine must not be taken for a window of this one.
        headless, started = new_console_windows(entry, subprocess.DETACHED_PROCESS, marker, explain=True)
    finally:
        folder.rmdir()
    assert not headless, f"process {started} was started headless and these console windows appeared: {headless}"
    # Show that this desktop does display a console window for a plain start, so that
    # seeing none for the headless start means something.
    program = [sys.executable, "-c", MARK]
    plain, _ = new_console_windows([*program, str(tmp_path / "plain")], subprocess.CREATE_NEW_CONSOLE, tmp_path / "plain")
    if not plain:
        pytest.skip("This session displays no console windows, so a hidden one cannot be told apart.")
