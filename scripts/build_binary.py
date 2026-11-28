"""Build an installable folder with its Python/runtime dependencies included."""

import argparse
import importlib.metadata
import json
import platform
import subprocess
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dist", default="dist")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent.parent
    if platform.system() == "Windows":
        subprocess.run([sys.executable, "-m", "reach_windows.build_helpers"], check=True)
    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--name",
        "reach",
        "--distpath",
        args.dist,
        "--paths",
        str(root / "common"),
    ]
    identity = root / "build" / "build-info.json"
    identity.parent.mkdir(exist_ok=True)
    identity.write_text(
        json.dumps(
            {
                "source_revision": subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], cwd=root, text=True
                ).strip(),
                "source_dirty": bool(
                    subprocess.check_output(["git", "status", "--porcelain"], cwd=root, text=True).strip()
                ),
                "platform": platform.system(),
                "architecture": platform.machine(),
            }
        )
    )
    command.extend(["--add-data", f"{identity}:reach"])
    for name in (
        "reach",
        "reach_linux",
        "reach_windows",
        "reach_macos",
        "playwright",
        "amplifier_agent",
        "amplifier_agent_engine",
    ):
        command.extend(["--collect-all", name])
    # Agent discovers providers and ordinary modules dynamically. Carry both code and distribution metadata.
    for distribution in importlib.metadata.distributions():
        name = distribution.metadata.get("Name", "")
        if name.startswith("amplifier-"):
            command.extend(["--copy-metadata", name])
            top_level = distribution.read_text("top_level.txt")
            modules = top_level.splitlines() if top_level else [name.replace("-", "_")]
            for module in modules:
                command.extend(["--collect-all", module])
    command.append(str(root / "scripts/entrypoint.py"))
    subprocess.run(command, cwd=root, check=True)


if __name__ == "__main__":
    main()
