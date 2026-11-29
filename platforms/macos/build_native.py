"""Build and probe native macOS products on their actual CPU architecture.

The signing Mac can later sign these exact CI products without recompiling them.
This probe requests no OS permission and sends no input.
"""

import argparse
import hashlib
import importlib.util
import json
import platform
import plistlib
import queue
import re
import subprocess
import tempfile
import threading
from pathlib import Path


def source_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_architecture(binary: Path, architecture: str) -> list[str]:
    actual = subprocess.check_output(["/usr/bin/lipo", "-archs", str(binary)], text=True).split()
    if actual != [architecture]:
        raise RuntimeError(
            f"Native build architecture mismatch: {binary.name}: {actual}, expected {architecture}"
        )
    return actual


def check_helper_source(app: Path, expected_hash: str) -> None:
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    if info.get("ReachNativeSourceSHA256") != expected_hash:
        raise RuntimeError("Native helper source identity does not match the source being qualified")


def probe(helper: Path, *, timeout: float = 15.0) -> dict:
    """Exercise the real line protocol without capturing pixels or sending input."""
    replies = queue.Queue()
    with tempfile.TemporaryFile(mode="w+b") as stderr:
        process = subprocess.Popen(
            [str(helper)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr, text=True
        )

        def read():
            try:
                for line in process.stdout:
                    replies.put(line)
            finally:
                replies.put(None)

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        try:
            results = {}
            for method in ("capabilities", "targets"):
                process.stdin.write(json.dumps({"id": method, "method": method}) + "\n")
                process.stdin.flush()
                try:
                    line = replies.get(timeout=timeout)
                except queue.Empty as error:
                    raise RuntimeError(f"Native {method} probe timed out after {timeout:g}s") from error
                if line is None:
                    raise RuntimeError(f"Native helper disconnected during {method} probe")
                reply = json.loads(line)
                if not isinstance(reply, dict) or reply.get("id") != method or "error" in reply:
                    raise RuntimeError(f"Native {method} probe returned an invalid or failed reply")
                results[method] = reply.get("result")
            capabilities = results["capabilities"]
            if not isinstance(capabilities, dict) or not (
                capabilities.get("platform") == "macos" and capabilities.get("native") is True
            ):
                raise RuntimeError("Native capabilities probe returned the wrong platform or backend")
            if not isinstance(results["targets"], list):
                raise RuntimeError("Native targets probe did not return a list")
            process.stdin.close()
            process.wait(timeout=5)
            if process.returncode:
                raise RuntimeError(f"Native helper did not exit cleanly: {process.returncode}")
            return {
                "passed": True,
                "methods": ["capabilities", "targets"],
                "permission_requested": False,
                "input_sent": False,
                "capabilities": {
                    key: capabilities.get(key)
                    for key in ("platform", "native", "accessibility", "screen_capture", "input_monitoring")
                },
                # Window identities and titles need not enter a public build artifact.
                "target_count": len(results["targets"]),
                "clean_exit": True,
            }
        except Exception as error:
            stderr.seek(0)
            diagnostic = stderr.read(4096).decode(errors="replace").strip()
            if diagnostic:
                error.add_note(f"Native helper stderr: {diagnostic}")
            raise
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)
            reader.join(timeout=1)
            process.stdout.close()
            if not process.stdin.closed:
                process.stdin.close()


def build_native(output: Path, revision: str, *, expected_architecture: str | None = None) -> dict:
    if platform.system() != "Darwin":
        raise RuntimeError("Build native Mac products on a Mac")
    architecture = platform.machine()
    if architecture not in {"arm64", "x86_64"}:
        raise RuntimeError(f"Unsupported native architecture: {architecture}")
    if expected_architecture and architecture != expected_architecture:
        raise RuntimeError(f"Expected {expected_architecture} Python, found {architecture}")
    translated = subprocess.run(
        ["/usr/sbin/sysctl", "-in", "sysctl.proc_translated"], capture_output=True, text=True, check=False
    )
    if translated.returncode == 0 and translated.stdout.strip() == "1":
        raise RuntimeError("Native qualification must not run under Rosetta translation")
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("--revision must be the exact 40-character source commit")
    output = output.resolve()
    if output.exists() and any(output.iterdir()):
        raise ValueError("Native output directory must be empty; preserve earlier qualified products")
    output.mkdir(parents=True, exist_ok=True)
    directory = Path(__file__).parent
    helper_source = directory / "amplifier_reach_macos/native/AmplifierReachMacOS.swift"
    launcher_source = directory / "AmplifierReachLauncher.swift"
    helper_hash = source_hash(helper_source)
    launcher_hash = source_hash(launcher_source)
    spec = importlib.util.spec_from_file_location(
        "build_reach_helper", directory / "amplifier_reach_macos/build_helper.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    app = module.build(output)
    helper = app / "Contents/MacOS/amplifier-reach-macos-helper"
    launcher = output / "Amplifier Reach"
    subprocess.run(
        [
            "/usr/bin/xcrun",
            "swiftc",
            "-O",
            str(launcher_source),
            "-target",
            f"{architecture}-apple-macos13.0",
            "-o",
            str(launcher),
        ],
        check=True,
    )
    architectures = {binary.name: check_architecture(binary, architecture) for binary in (helper, launcher)}
    check_helper_source(app, helper_hash)
    handshake = probe(helper)
    if source_hash(helper_source) != helper_hash or source_hash(launcher_source) != launcher_hash:
        raise RuntimeError("Native source changed during the build; rebuild from a stable revision")
    launcher.with_suffix(".source-sha256").write_text(launcher_hash + "\n")
    metadata = {
        "source_revision": revision,
        "architecture": architecture,
        "lipo_architectures": architectures,
        "minimum_macos_version": "13.0",
        "launcher_source_sha256": launcher_hash,
        "launcher_sha256": source_hash(launcher),
        "helper_source_sha256": helper_hash,
        "helper_sha256": source_hash(helper),
        "native_transport_probe": handshake,
        "signed": False,
    }
    (output / "native-build.json").write_text(json.dumps(metadata, indent=2) + "\n")
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--expected-architecture", choices=("arm64", "x86_64"))
    args = parser.parse_args()
    metadata = build_native(args.output, args.revision, expected_architecture=args.expected_architecture)
    print(json.dumps(metadata))


if __name__ == "__main__":
    main()
