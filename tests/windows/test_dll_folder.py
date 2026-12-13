"""Programs started by the packaged Windows helper do not inherit its bundled DLL folder."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows DLL search order")

# Prints the length of the DLL folder that the program running it was given.
REPORT = (
    "import ctypes; folder = ctypes.create_unicode_buffer(32768); "
    "ctypes.windll.kernel32.GetDllDirectoryW(32768, folder); print(len(folder.value))"
)

# Stands in for the packaged program: its launcher names the bundled folder with
# SetDllDirectoryW before Python starts. Then it loads a DLL from that folder by name and
# starts another program, which reports the DLL folder it was given.
PROGRAM = """
import ctypes, subprocess, sys
folder, keep, other, report = sys.argv[1:]
kernel = ctypes.WinDLL("kernel32", use_last_error=True)
if folder:
    assert kernel.SetDllDirectoryW(folder)
if keep == "keep":
    from amplifier_reach import _keep_bundled_libraries_to_this_program
    held = _keep_bundled_libraries_to_this_program(frozen=True)
    assert (held is None) == (not folder)
if folder:
    ctypes.CDLL("reach_bundled_probe")
print(subprocess.run([other, "-c", report], capture_output=True, text=True, check=True).stdout.strip())
"""


def started_program_dll_folder(folder: Path | None, keep: str) -> int:
    if folder is not None:
        folder.mkdir(parents=True)
        # Any DLL the system does not already hold under this name.
        shutil.copyfile(Path(sys.base_prefix) / "python3.dll", folder / "reach_bundled_probe.dll")
    other = getattr(sys, "_base_executable", sys.executable)
    result = subprocess.run(
        [sys.executable, "-c", PROGRAM, str(folder or ""), keep, other, REPORT],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    return int(result.stdout.strip())


def test_started_programs_do_not_inherit_the_bundled_dll_folder(tmp_path):
    # As launched, Windows hands the folder on to every program started from here.
    assert started_program_dll_folder(tmp_path / "as-launched", "as-launched") > 0
    # Kept to this program, it still loads its DLLs from there, and started programs get none.
    assert started_program_dll_folder(tmp_path / "kept", "keep") == 0
    # A launcher that names no folder leaves nothing to keep.
    assert started_program_dll_folder(None, "keep") == 0
