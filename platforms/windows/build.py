"""Native Windows binary build with process-scoped Git long-path support.

Run with native Python 3.12-3.14; no WSL dependency. Git's longpaths setting only
applies to this build and its children, not the user's global configuration.
"""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--dist", type=Path, required=True)
    parser.add_argument("--uv", default=shutil.which("uv"))
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("Run this builder with native Windows Python")
    if not args.uv:
        parser.error("Install uv or pass --uv with the native uv.exe path")
    env = os.environ.copy()
    count = int(env.get("GIT_CONFIG_COUNT", "0"))
    env[f"GIT_CONFIG_KEY_{count}"] = "core.longpaths"
    env[f"GIT_CONFIG_VALUE_{count}"] = "true"
    env["GIT_CONFIG_COUNT"] = str(count + 1)
    subprocess.run(
        [
            args.uv,
            "sync",
            "--project",
            str(args.source),
            "--extra",
            "dev",
            "--frozen",
            "--python",
            sys.executable,
        ],
        cwd=args.source,
        env=env,
        check=True,
    )
    subprocess.run(
        [
            str(args.source / ".venv/Scripts/python.exe"),
            str(args.source / "scripts/build_binary.py"),
            "--dist",
            str(args.dist),
        ],
        cwd=args.source,
        env=env,
        check=True,
    )


if __name__ == "__main__":
    main()
