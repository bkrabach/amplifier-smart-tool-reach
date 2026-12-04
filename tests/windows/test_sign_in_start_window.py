"""The sign-in entry starts a console program through conhost --headless; that must show no window."""

import ctypes
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from amplifier_reach import installation

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows console windows")

CLASSIC = "ConsoleWindowClass"
TERMINAL = "CASCADIA_HOSTING_WINDOW_CLASS"
CONSOLE_CLASSES = {CLASSIC, TERMINAL}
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


class ProcessEntry(ctypes.Structure):
    """One process in a Windows process snapshot (PROCESSENTRY32W)."""

    _fields_ = [
        ("size", ctypes.c_uint32),
        ("usage", ctypes.c_uint32),
        ("process", ctypes.c_uint32),
        ("heap", ctypes.c_size_t),
        ("module", ctypes.c_uint32),
        ("threads", ctypes.c_uint32),
        ("parent", ctypes.c_uint32),
        ("priority", ctypes.c_int32),
        ("flags", ctypes.c_uint32),
        ("name", ctypes.c_uint16 * 260),
    ]


def process_parents():
    """Every running process with the process that started it."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [ctypes.c_ulong, ctypes.c_ulong]
    kernel.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ProcessEntry)]
    kernel.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ProcessEntry)]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    snapshot = kernel.CreateToolhelp32Snapshot(0x2, 0)  # every process
    if snapshot in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry, parents = ProcessEntry(size=ctypes.sizeof(ProcessEntry)), {}
        more = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            parents[entry.process] = entry.parent
            more = kernel.Process32NextW(snapshot, ctypes.byref(entry))
        return parents
    finally:
        kernel.CloseHandle(snapshot)


def started_from(process, started, parents):
    """Whether a process is the started one or was started, however indirectly, from it."""
    seen = set()
    while process not in seen:
        if process == started:
            return True
        seen.add(process)
        process = parents.get(process)
    return False


def of_another_program(kind, owner, started, parents):
    """Whether a console window is known to belong to a program the test did not start.

    A classic console window reports the program that runs in it. A terminal window reports
    the terminal, which the program it shows did not start, so it is never set aside. Neither
    is a window whose process has already ended.
    """
    return kind == CLASSIC and owner in parents and not started_from(owner, started, parents)


def console_windows():
    """The console windows a person could see right now: handle, then description, owning process and class."""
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
            described = f"{name.value} of {program(owner.value)}, process {owner.value}"
            found[window] = (described, owner.value, name.value)
        return True

    user.EnumWindows(each, None)
    return found


def new_console_windows(command, flags, marker, explain=False):
    """The console windows that appear while the command runs, those of other programs, and the started process."""
    before = console_windows()
    # No standard handles, as at sign-in. Given any, conhost --headless takes them for a
    # terminal connection and ends without running the program.
    process = subprocess.Popen(command, creationflags=flags)
    try:
        appeared, others = {}, {}
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            for window, (described, owner, kind) in console_windows().items():
                if window in before or window in appeared or window in others:
                    continue
                if of_another_program(kind, owner, process.pid, process_parents()):
                    # A hosted runner updated its Linux subsystem in a console window just then.
                    others[window] = described
                else:
                    # Where no window is expected, say at once where its process came from.
                    appeared[window] = described + (parentage(owner) if explain else "")
            time.sleep(0.1)
        assert marker.read_text() == "ran", "the program did not run"
        return appeared, others, process.pid
    finally:
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)


def test_only_a_classic_console_window_of_another_running_program_is_set_aside():
    parents = {10: 4, 20: 10, 21: 20, 22: 21, 30: 4, 31: 30}
    started = 20
    assert not of_another_program(CLASSIC, 20, started, parents)  # the started process itself
    assert not of_another_program(CLASSIC, 22, started, parents)  # started from it, two steps down
    assert of_another_program(CLASSIC, 31, started, parents)  # as the runner's own update was
    assert of_another_program(CLASSIC, 10, started, parents)  # the process that started it
    assert not of_another_program(CLASSIC, 99, started, parents)  # already ended, so not known
    assert not of_another_program(TERMINAL, 31, started, parents)  # a terminal reports itself
    assert not started_from(40, started, {40: 41, 41: 40})  # reused numbers must not loop


@windows_only
def test_headless_start_runs_the_program_and_shows_no_console_window(tmp_path):
    # A user folder with a space in its name is common. Reach the program and its argument
    # through such paths, written as the sign-in entry writes its command line.
    import _winapi

    assert started_from(os.getpid(), os.getppid(), process_parents()), "the process list lacks this test's parent"
    folder = tmp_path / "program folder"
    _winapi.CreateJunction(str(Path(sys._base_executable).parent), str(folder))
    try:
        marker = tmp_path / "headless marker"
        entry = installation._sign_in_entries([str(folder / "python.exe"), "-c", MARK, str(marker)])[0]["text"]
        assert entry.startswith("conhost.exe --headless ")
        # The headless start goes first: a terminal that the plain start below is still opening
        # on a slow machine must not be taken for a window of this one.
        headless, _, started = new_console_windows(entry, subprocess.DETACHED_PROCESS, marker, explain=True)
    finally:
        folder.rmdir()
    assert not headless, f"process {started} was started headless and these console windows appeared: {headless}"
    # Show that this desktop does display a console window for a plain start, so that
    # seeing none for the headless start means something.
    program = [sys.executable, "-c", MARK]
    plain, others, _ = new_console_windows(
        [*program, str(tmp_path / "plain")], subprocess.CREATE_NEW_CONSOLE, tmp_path / "plain"
    )
    # Were the plain start's own window set aside, the check above could not see a window either.
    assert plain or not others, f"the plain start showed no console window of its own, only these: {others}"
    if not plain:
        pytest.skip("This session displays no console windows, so a hidden one cannot be told apart.")
