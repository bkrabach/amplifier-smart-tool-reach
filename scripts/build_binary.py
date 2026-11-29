"""Build an installable folder with its Python/runtime dependencies included."""

import argparse
import importlib.metadata
import json
import platform
import shutil
import struct
import subprocess
import sys
from pathlib import Path


def architecture(value):
    return {"arm64": "arm64", "aarch64": "arm64", "amd64": "x86_64", "x86_64": "x86_64"}.get(
        value.lower(), value.lower()
    )


def pe_architecture(path):
    with Path(path).open("rb") as stream:
        if stream.read(2) != b"MZ":
            raise ValueError(f"Not a Windows executable: {path}")
        stream.seek(0x3C)
        stream.seek(struct.unpack("<I", stream.read(4))[0])
        if stream.read(4) != b"PE\0\0":
            raise ValueError(f"Missing PE header: {path}")
        machine = struct.unpack("<H", stream.read(2))[0]
    known = {0xAA64: "arm64", 0x8664: "x86_64", 0x14C: "x86"}
    if machine not in known:
        raise ValueError(f"Unsupported PE machine 0x{machine:04x}: {path}")
    return known[machine]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dist", default="dist")
    parser.add_argument("--expected-architecture", choices=["arm64", "aarch64", "x86_64", "AMD64"])
    args = parser.parse_args()
    root = Path(__file__).resolve().parent.parent
    actual_architecture = (
        pe_architecture(sys.executable)
        if platform.system() == "Windows"
        else architecture(platform.machine())
    )
    if args.expected_architecture and actual_architecture != architecture(args.expected_architecture):
        raise RuntimeError(
            f"Expected {args.expected_architecture} Python, found {actual_architecture}: {sys.executable}"
        )
    if platform.system() == "Windows":
        subprocess.run([sys.executable, "-m", "amplifier_reach_windows.build_helpers"], check=True)
    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--name",
        "amplifier-reach",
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
                "architecture": actual_architecture,
            }
        )
    )
    command.extend(["--add-data", f"{identity}:amplifier_reach"])
    for name in (
        "amplifier_reach",
        "amplifier_reach_linux",
        "amplifier_reach_windows",
        "amplifier_reach_macos",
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
    # Distribution roots are independently discoverable, not dependent on a
    # source checkout or a PyInstaller-internal path known to the caller.
    output = root / args.dist / "amplifier-reach"
    shutil.copyfile(root / "common/amplifier_reach/SMART_TOOL.md", output / "SMART_TOOL.md")
    (output / "smart-tool.json").write_text(json.dumps({
        "manifest": "SMART_TOOL.md",
        "cli_argv": ["./amplifier-reach.exe" if platform.system() == "Windows" else "./amplifier-reach"],
        "deterministic_smoke": ["manifest"],
    }, indent=2) + "\n")
    if platform.system() == "Windows":
        binary = root / args.dist / "amplifier-reach" / "amplifier-reach.exe"
        built_architecture = pe_architecture(binary)
        if built_architecture != actual_architecture:
            raise RuntimeError(f"Built executable is {built_architecture}, expected {actual_architecture}")
        print(json.dumps({"binary": str(binary), "verified_pe_architecture": built_architecture}))


if __name__ == "__main__":
    main()
