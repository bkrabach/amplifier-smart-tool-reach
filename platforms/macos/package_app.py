"""Package a prepared PyInstaller onedir runner as a signed, notarized Amplifier Reach.app.

Run on the signing Mac. --identity and --notary-profile select existing Keychain
entries; this script never imports or exports private credentials.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

MACHO = {
    b"\xfe\xed\xfa\xce",
    b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
    b"\xbe\xba\xfe\xca",
    b"\xca\xfe\xba\xbf",
    b"\xbf\xba\xfe\xca",
}


def command(*args):
    subprocess.run([str(arg) for arg in args], check=True)


def notarize(archive: Path, profile: str, receipt_path: Path, *, keychain: str | None = None):
    argv = [
        "/usr/bin/xcrun",
        "notarytool",
        "submit",
        str(archive),
        "--keychain-profile",
        profile,
        "--wait",
        "--timeout",
        "20m",
        "--output-format",
        "json",
    ]
    if keychain:
        argv.extend(["--keychain", keychain])
    result = subprocess.run(
        argv,
        capture_output=True,
        text=True,
        check=True,
    )
    receipt = json.loads(result.stdout)
    receipt_path.write_text(json.dumps(receipt, indent=2) + "\n")
    if receipt.get("status") != "Accepted":
        raise RuntimeError(f"Apple did not accept {archive.name}; inspect {receipt_path.name}")


def zip_app(app: Path, archive: Path):
    """Archive the app so that any tool unpacks the same, validly signed bundle.

    By default `ditto -c -k` adds an AppleDouble entry (`._name`) for each file
    that has extended attributes. ditto and Archive Utility fold those back, but a
    tool that writes every entry as a file puts them inside the bundle, and the
    application then fails its signature check. The bundle needs none of them.
    """
    command("/usr/bin/ditto", "-c", "-k", "--norsrc", "--noextattr", "--keepParent", app, archive)
    with zipfile.ZipFile(archive) as package:
        extra = [name for name in package.namelist() if name.startswith("__MACOSX/") or PurePosixPath(name).name.startswith("._")]
    if extra:
        raise RuntimeError(f"{archive.name} holds {len(extra)} entries that are not part of the app, such as {extra[0]}")


def disk_image(app: Path, archive: Path, identity=None, notary_profile=None, *, keychain: str | None = None):
    """Wrap the prepared app in a drag-to-Applications image and verify its contents."""
    if archive.exists():
        raise ValueError("Disk image already exists; use a fresh output directory")
    if notary_profile and not identity:
        raise ValueError("Notarization requires a signing identity")
    with tempfile.TemporaryDirectory(prefix="reach-dmg-", dir=archive.parent) as temporary:
        stage = Path(temporary) / "contents"
        stage.mkdir()
        command("/usr/bin/ditto", app, stage / "Amplifier Reach.app")
        (stage / "Applications").symlink_to("/Applications", target_is_directory=True)
        command(
            "/usr/bin/hdiutil",
            "create",
            "-volname",
            "Amplifier Reach",
            "-fs",
            "HFS+",
            "-format",
            "UDZO",
            "-srcfolder",
            stage,
            archive,
        )
        if identity:
            sign_args = ["/usr/bin/codesign", "--sign", identity, "--timestamp"]
            if keychain:
                sign_args.extend(["--keychain", keychain])
            command(*sign_args, archive)
            command("/usr/bin/codesign", "--verify", "--strict", archive)
        if notary_profile:
            notarize(archive, notary_profile, archive.with_suffix(".notarization.json"), keychain=keychain)
            command("/usr/bin/xcrun", "stapler", "staple", archive)
            command("/usr/bin/xcrun", "stapler", "validate", archive)
            command(
                "/usr/sbin/spctl",
                "--assess",
                "--type",
                "open",
                "--context",
                "context:primary-signature",
                archive,
            )
        command("/usr/bin/hdiutil", "verify", archive)
        mount = Path(temporary) / "mounted"
        mount.mkdir()
        command("/usr/bin/hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint", mount, archive)
        try:
            installed = mount / "Amplifier Reach.app"
            if (mount / "Applications").readlink() != Path("/Applications"):
                raise RuntimeError("Disk image is missing its Applications shortcut")
            for relative in ("Contents/Info.plist", "Contents/MacOS/Amplifier Reach"):
                if (installed / relative).read_bytes() != (app / relative).read_bytes():
                    raise RuntimeError("Disk image changed the prepared application")
            if identity:
                command("/usr/bin/codesign", "--verify", "--deep", "--strict", installed)
            if notary_profile:
                command("/usr/bin/xcrun", "stapler", "validate", installed)
        finally:
            command("/usr/bin/hdiutil", "detach", mount)
    return {
        "archive": archive.name,
        "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "bytes": archive.stat().st_size,
        "signed": bool(identity),
        "notarized": bool(notary_profile),
        "read_only_mount_verified": True,
        "applications_shortcut": True,
    }


def package(args):
    if sys.platform != "darwin":
        raise RuntimeError("Package Amplifier Reach.app on macOS")
    if not (args.runner / "amplifier-reach").is_file():
        raise ValueError("--runner must be a PyInstaller onedir folder containing amplifier-reach")
    if not (args.helper / "Contents/MacOS/amplifier-reach-macos-helper").is_file():
        raise ValueError("--helper must be a built Amplifier Reach Control.app")
    helper_info = plistlib.loads((args.helper / "Contents/Info.plist").read_bytes())
    helper_source = Path(__file__).parent / "amplifier_reach_macos/native/AmplifierReachMacOS.swift"
    helper_source_hash = hashlib.sha256(helper_source.read_bytes()).hexdigest()
    if helper_info.get("ReachNativeSourceSHA256") != helper_source_hash:
        raise ValueError(
            "The native helper was built from different or unrecorded source; rebuild it before packaging"
        )
    expected_arches = {"arm64", "x86_64"} if args.arch == "universal" else {args.arch}
    actual_arches = set(
        subprocess.check_output(["/usr/bin/lipo", "-archs", str(args.runner / "amplifier-reach")], text=True).split()
    )
    if not expected_arches.issubset(actual_arches):
        raise ValueError("Runner architecture does not match the requested archive label")
    helper_arches = set(
        subprocess.check_output(
            ["/usr/bin/lipo", "-archs", str(args.helper / "Contents/MacOS/amplifier-reach-macos-helper")], text=True
        ).split()
    )
    if not expected_arches.issubset(helper_arches):
        raise ValueError("Native helper architecture does not match the requested archive label")
    source = Path(__file__).with_name("AmplifierReachLauncher.swift")
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    launcher = getattr(args, "launcher", None)
    if launcher:
        if Path(str(launcher) + ".source-sha256").read_text().strip() != source_hash:
            raise ValueError("Prebuilt launcher source differs from the packaging source")
        launcher_arches = set(
            subprocess.check_output(["/usr/bin/lipo", "-archs", str(launcher)], text=True).split()
        )
        if not expected_arches.issubset(launcher_arches):
            raise ValueError("Prebuilt launcher architecture does not match the requested archive label")
    app = args.output / "Amplifier Reach.app"
    if app.exists():
        raise ValueError("Output Amplifier Reach.app already exists; select a fresh staging directory")
    contents = app / "Contents"
    resources = contents / "Resources"
    native = contents / "MacOS"
    native.mkdir(parents=True)
    resources.mkdir()
    (resources / "integration.json").write_text(json.dumps({"schema_version": 1, "quiet_start": True}))
    shutil.copytree(args.runner, resources / "runner", symlinks=True)
    shutil.copytree(args.helper, contents / "Helpers/Amplifier Reach Control.app", symlinks=True)
    (contents / "Info.plist").write_bytes(
        plistlib.dumps(
            {
                "CFBundleIdentifier": "com.bkrabach.reach",
                "CFBundleName": "Amplifier Reach",
                "CFBundleDisplayName": "Amplifier Reach",
                "CFBundleExecutable": "Amplifier Reach",
                "CFBundlePackageType": "APPL",
                "CFBundleShortVersionString": args.version,
                "CFBundleVersion": args.version,
                "LSUIElement": True,
                "LSMinimumSystemVersion": "13.0",
                "NSHighResolutionCapable": True,
                "NSScreenCaptureUsageDescription": "Amplifier Reach captures selected windows so you and your agents can see and control them.",
                "ReachSourceRevision": args.source_revision,
            }
        )
    )
    if launcher:
        shutil.copy2(launcher, native / "Amplifier Reach")
    else:
        launcher_parts = []
        for arch in sorted(expected_arches):
            piece = args.output / f"Reach-{arch}"
            command(
                "/usr/bin/xcrun", "swiftc", "-O", source, "-target", f"{arch}-apple-macos13.0", "-o", piece
            )
            launcher_parts.append(piece)
        command("/usr/bin/lipo", "-create", *launcher_parts, "-output", native / "Amplifier Reach")
        for piece in launcher_parts:
            piece.unlink()
    # Preserve the nested helper bundle identity when moving it inside Amplifier Reach.app.
    # Sign executable dependencies inside-out, then their containing bundles.
    entitlements = args.output / "runtime-entitlements.plist"
    entitlements.write_bytes(plistlib.dumps({"com.apple.security.cs.allow-jit": True}))
    keychain = getattr(args, "keychain", None) or os.environ.get("AMPLIFIER_SIGNING_KEYCHAIN") or None
    if args.identity:
        keychain_args = ["--keychain", keychain] if keychain else []
        binaries = []
        for path in app.rglob("*"):
            if path.is_symlink() or not path.is_file():
                continue
            with path.open("rb") as stream:
                magic = stream.read(4)
            if magic in MACHO:
                binaries.append(path)
        for path in sorted(binaries, key=lambda p: len(p.parts), reverse=True):
            command(
                "/usr/bin/codesign",
                "--force",
                "--sign",
                args.identity,
                "--options",
                "runtime",
                "--timestamp",
                "--entitlements",
                entitlements,
                *keychain_args,
                path,
            )
        bundles = [
            p
            for p in app.rglob("*")
            if p.is_dir() and not p.is_symlink() and p.suffix in {".app", ".framework", ".xpc", ".bundle"}
        ]
        for path in sorted(bundles, key=lambda p: len(p.parts), reverse=True) + [app]:
            command(
                "/usr/bin/codesign",
                "--force",
                "--sign",
                args.identity,
                "--options",
                "runtime",
                "--timestamp",
                "--entitlements",
                entitlements,
                *keychain_args,
                path,
            )
        command("/usr/bin/codesign", "--verify", "--deep", "--strict", app)
    manifest = {
        "version": args.version,
        "source_revision": args.source_revision,
        "top_level_bundle": "com.bkrabach.reach",
        "helper_bundle": "com.bkrabach.reach.control",
        "signed": bool(args.identity),
        "notarized": False,
        "native_helper_source_sha256": helper_source_hash,
        "native_helper_binary_sha256": hashlib.sha256(
            (contents / "Helpers/Amplifier Reach Control.app/Contents/MacOS/amplifier-reach-macos-helper").read_bytes()
        ).hexdigest(),
        "launcher_source_sha256": source_hash,
        "launcher_binary_sha256": hashlib.sha256((native / "Amplifier Reach").read_bytes()).hexdigest(),
        "prebuilt_launcher": bool(launcher),
    }
    archive = args.output / f"amplifier-reach-{args.version}-macos-{args.arch}.zip"
    zip_app(app, archive)
    if args.notary_profile:
        notarize(archive, args.notary_profile, args.output / "notarization.json", keychain=keychain)
        command("/usr/bin/xcrun", "stapler", "staple", app)
        command("/usr/bin/xcrun", "stapler", "validate", app)
        command("/usr/sbin/spctl", "--assess", "--type", "execute", app)
        zip_app(app, archive)
        manifest["notarized"] = True
    manifest.update(
        archive=archive.name,
        sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
        bytes=archive.stat().st_size,
    )
    manifest["disk_image"] = disk_image(
        app, archive.with_suffix(".dmg"), args.identity, args.notary_profile, keychain=keychain
    )
    (args.output / "package.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps(manifest))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runner", type=Path, required=True)
    parser.add_argument("--helper", type=Path, required=True)
    parser.add_argument("--launcher", type=Path, help="CI-native launcher with adjacent .source-sha256 file")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--version", default="0.6.12")
    parser.add_argument("--arch", choices=["arm64", "x86_64", "universal"], default="arm64")
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--identity")
    parser.add_argument("--notary-profile")
    parser.add_argument("--keychain", help="Optional explicit macOS keychain path for CI signing")
    args = parser.parse_args()
    if args.notary_profile and not args.identity:
        parser.error("--notary-profile requires --identity")
    package(args)
