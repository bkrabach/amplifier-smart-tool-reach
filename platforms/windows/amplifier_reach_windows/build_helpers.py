"""Build the small .NET accessibility helper with Windows' installed compiler.

Release packaging can prebuild and place uia.exe beside backend.py. Source installs
cache this helper in private user state; no PowerShell execution policy is changed.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
from pathlib import Path


def compile_helper(source: Path, output: Path, *, gui=False) -> Path:
    root = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Microsoft.NET"
    framework = next(
        (
            root / arch / "v4.0.30319"
            for arch in ("Framework64", "Framework")
            if (root / arch / "v4.0.30319/csc.exe").exists()
        ),
        None,
    )
    if framework is None:
        raise RuntimeError(
            "The .NET helper compiler is unavailable; install an Amplifier Reach Windows artifact with its prebuilt UIA helper"
        )
    output.parent.mkdir(parents=True, exist_ok=True)
    references = [
        framework / "System.Web.Extensions.dll",
        framework / "System.Windows.Forms.dll",
        framework / "System.Drawing.dll",
        framework / "WPF/UIAutomationClient.dll",
        framework / "WPF/UIAutomationTypes.dll",
        framework / "WPF/WindowsBase.dll",
    ]
    with tempfile.TemporaryDirectory(prefix="compile-", dir=output.parent) as temporary:
        candidate = Path(temporary) / output.name
        command = [
            str(framework / "csc.exe"),
            "/nologo",
            "/optimize+",
            "/platform:anycpu",
            "/target:winexe" if gui else "/target:exe",
            "/out:" + str(candidate),
        ]
        command.extend("/reference:" + str(path) for path in references)
        command.append(str(source))
        result = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if result.returncode:
            raise RuntimeError(
                "Could not build the Windows helper: " + result.stdout[-2000:] + result.stderr[-1000:]
            )
        os.replace(candidate, output)
    return output


def uia_helper(state_dir: Path | None = None) -> Path:
    packaged = Path(__file__).with_name("uia.exe")
    if packaged.exists():
        return packaged
    source = Path(__file__).with_name("uia.cs")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()[:16]
    state = state_dir or Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Amplifier Reach"
    cached = state / "native" / digest / "uia.exe"
    if not cached.exists():
        compile_helper(source, cached)
    return cached


if __name__ == "__main__":
    compile_helper(Path(__file__).with_name("uia.cs"), Path(__file__).with_name("uia.exe"))
