"""Build/sign a self-contained macOS helper app using the local Apple toolchain.

Signing identities and notarization profiles stay in the Mac's Keychain.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import plistlib
import subprocess
import sys
from pathlib import Path


def build(output: Path, *, identity: str | None = None, universal: bool = False) -> Path:
    if sys.platform != "darwin":
        raise RuntimeError("Build the helper on macOS with Apple's command-line tools installed")
    app = output / "Amplifier Reach Control.app"
    contents = app / "Contents"
    executable = contents / "MacOS" / "amplifier-reach-macos-helper"
    executable.parent.mkdir(parents=True, exist_ok=True)
    source = Path(__file__).parent / "native" / "AmplifierReachMacOS.swift"
    (contents / "Info.plist").write_bytes(
        plistlib.dumps(
            {
                "CFBundleIdentifier": "com.bkrabach.reach.control",
                "CFBundleName": "Amplifier Reach Control",
                "CFBundleDisplayName": "Amplifier Reach Control",
                "CFBundleExecutable": "amplifier-reach-macos-helper",
                "CFBundlePackageType": "APPL",
                "CFBundleShortVersionString": "0.6.10",
                "CFBundleVersion": "0.6.10",
                "LSUIElement": True,
                "LSMinimumSystemVersion": "13.0",
                "NSHighResolutionCapable": True,
                "NSScreenCaptureUsageDescription": "Amplifier Reach captures selected windows so you and your agents can see and control them.",
                "ReachNativeSourceSHA256": hashlib.sha256(source.read_bytes()).hexdigest(),
            }
        )
    )
    command = ["/usr/bin/xcrun", "swiftc", "-O", str(source), "-o", str(executable)]
    if universal:
        pieces = []
        for arch in ("arm64", "x86_64"):
            piece = output / f"amplifier-reach-macos-helper-{arch}"
            subprocess.run(command[:-1] + [str(piece), "-target", f"{arch}-apple-macos13.0"], check=True)
            pieces.append(piece)
        subprocess.run(
            ["/usr/bin/lipo", "-create", *[str(p) for p in pieces], "-output", str(executable)], check=True
        )
        for piece in pieces:
            piece.unlink()
    else:
        architecture = platform.machine()
        if architecture not in {"arm64", "x86_64"}:
            raise RuntimeError(f"Unsupported native Mac architecture: {architecture}")
        subprocess.run(command + ["-target", f"{architecture}-apple-macos13.0"], check=True)
    if identity:
        subprocess.run(
            [
                "/usr/bin/codesign",
                "--force",
                "--sign",
                identity,
                "--options",
                "runtime",
                "--timestamp",
                str(app),
            ],
            check=True,
        )
        subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)], check=True)
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--identity", help="Existing local Developer ID identity; no credential import")
    parser.add_argument("--universal", action="store_true")
    parser.add_argument("--notary-profile", help="Existing local Keychain profile; requires --identity")
    args = parser.parse_args()
    if args.notary_profile and not args.identity:
        parser.error("--notary-profile requires --identity")
    app = build(args.output, identity=args.identity, universal=args.universal)
    archive = args.output / "amplifier-reach-macos-control.zip"
    subprocess.run(["/usr/bin/ditto", "-c", "-k", "--norsrc", "--noextattr", "--keepParent", str(app), str(archive)], check=True)
    if args.notary_profile:
        result = subprocess.run(
            [
                "/usr/bin/xcrun",
                "notarytool",
                "submit",
                str(archive),
                "--keychain-profile",
                args.notary_profile,
                "--wait",
                "--timeout",
                "20m",
                "--output-format",
                "json",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        receipt = json.loads(result.stdout)
        if receipt.get("status") != "Accepted":
            raise RuntimeError("Apple did not accept the notarization submission")
        (args.output / "notarization.json").write_text(json.dumps(receipt, indent=2) + "\n")
        subprocess.run(["/usr/bin/xcrun", "stapler", "staple", str(app)], check=True)
        subprocess.run(["/usr/bin/xcrun", "stapler", "validate", str(app)], check=True)
        subprocess.run(["/usr/sbin/spctl", "--assess", "--type", "execute", str(app)], check=True)
        subprocess.run(["/usr/bin/ditto", "-c", "-k", "--norsrc", "--noextattr", "--keepParent", str(app), str(archive)], check=True)
    print(
        json.dumps(
            {
                "app": str(app),
                "archive": str(archive),
                "signed": bool(args.identity),
                "notarized": bool(args.notary_profile),
            }
        )
    )


if __name__ == "__main__":
    main()
