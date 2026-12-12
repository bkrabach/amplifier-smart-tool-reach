"""Programs started by the packaged Windows helper do not inherit its bundled DLL folder."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows DLL search order")

# Stands in for the packaged program: its launcher names the bundled folder with
# SetDllDirectoryW before Python starts. Then it loads a DLL from that folder by name and
# starts another program, which reports the DLL folder it was given.
PROGRAM = """
import ctypes, subprocess, sys
folder, keep, other = sys.argv[1:]
kernel = ctypes.WinDLL("kernel32", use_last_error=True)
assert kernel.SetDllDirectoryW(folder)
if keep == "keep":
    from amplifier_reach import _keep_bundled_libraries_to_this_program
    held = _keep_bundled_libraries_to_this_program(frozen=True)
ctypes.CDLL("reach_bundled_probe")
report = "import ctypes; print(ctypes.windll.kernel32.GetDllDirectoryW(0, None))"
print(subprocess.run([other, "-c", report], capture_output=True, text=True, check=True).stdout.strip())
"""


def started_program_dll_folder(folder: Path, keep: str) -> int:
    folder.mkdir(parents=True)
    # Any DLL the system does not already hold under this name.
    shutil.copyfile(Path(sys.base_prefix) / "python3.dll", folder / "reach_bundled_probe.dll")
    other = getattr(sys, "_base_executable", sys.executable)
    result = subprocess.run(
        [sys.executable, "-c", PROGRAM, str(folder), keep, other], capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stderr
    return int(result.stdout.strip())


def test_started_programs_do_not_inherit_the_bundled_dll_folder(tmp_path):
    # As launched, Windows hands the folder on to every program started from here.
    assert started_program_dll_folder(tmp_path / "as-launched", "as-launched") > 0
    # Kept to this program, it still loads its DLLs from there, and started programs get none.
    assert started_program_dll_folder(tmp_path / "kept", "keep") == 0
