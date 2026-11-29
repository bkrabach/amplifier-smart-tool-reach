"""Exercise CI-built native Mac products on a disposable GitHub Mac runner."""

import argparse
import json
import os
import plistlib
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from amplifier_reach_macos import MacOSBackend


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    args = parser.parse_args()
    if sys.platform != "darwin" or os.environ.get("GITHUB_ACTIONS") != "true":
        raise RuntimeError(
            "This suite uses only a disposable GitHub Mac runner; use the device-specific smoke scripts elsewhere"
        )
    args.output.mkdir(parents=True, exist_ok=True)
    helper = args.native.resolve() / "Amplifier Reach Control.app/Contents/MacOS/amplifier-reach-macos-helper"
    os.environ["AMPLIFIER_REACH_MACOS_HELPER"] = str(helper)
    backend = MacOSBackend()
    try:
        capabilities = backend.capabilities()
    finally:
        backend.close()
    (args.output / "capabilities.json").write_text(json.dumps(capabilities, indent=2) + "\n")
    if not all(capabilities.get(key) for key in ("accessibility", "screen_capture", "input_monitoring")):
        raise RuntimeError(
            "The disposable runner has no complete native grants; no permission was requested and no native pass is claimed"
        )
    source = Path(__file__).parent
    results = []
    with tempfile.TemporaryDirectory(prefix="amplifier-reach-macos-ci-") as temporary:
        work = Path(temporary)
        app = work / "Amplifier Reach Native Fixture.app"
        executable = app / "Contents/MacOS/ReachNativeTest"
        executable.parent.mkdir(parents=True)
        (app / "Contents/Info.plist").write_bytes(
            plistlib.dumps(
                {
                    "CFBundleIdentifier": "com.bkrabach.reach.tests.native",
                    "CFBundleName": "Amplifier Reach Native Fixture",
                    "CFBundleExecutable": "ReachNativeTest",
                    "CFBundlePackageType": "APPL",
                }
            )
        )
        modal = work / "ReachModalFixture"
        for filename, output in (("NativeFixture.swift", executable), ("ModalFixture.swift", modal)):
            subprocess.run(
                ["/usr/bin/xcrun", "swiftc", "-O", str(source / filename), "-o", str(output)], check=True
            )
        suites = [
            ("modal", "modal_smoke.py", ["--fixture", str(modal)]),
            ("native", "installed_smoke.py", ["--fixture", str(app)]),
            (
                "edge-zoom",
                "edge_zoom_smoke.py",
                ["--binary", str(args.binary.resolve()), "--revision", args.revision],
            ),
        ]
        for name, script, extra in suites:
            process = subprocess.Popen(
                [
                    sys.executable,
                    str(source / script),
                    "--helper",
                    str(helper),
                    "--output",
                    str(args.output / f"{name}.json"),
                    *extra,
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            try:
                stdout, stderr = process.communicate(timeout=240)
                code = process.returncode
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    stdout, stderr = process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    stdout, stderr = process.communicate(timeout=5)
                code = 124
                stderr += "\nOwned native test timed out; its process group was stopped.\n"
            (args.output / f"{name}.log").write_text(stdout + stderr)
            results.append({"suite": name, "returncode": code})
    report = {
        "passed": all(row["returncode"] == 0 for row in results),
        "suites": results,
        "route": "CI-built native helper; Edge uses bundled server/controller; disposable Mac, no physical-user claim",
    }
    (args.output / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report))
    if not report["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
