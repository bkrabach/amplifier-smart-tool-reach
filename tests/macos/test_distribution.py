"""Disk image contents are checked on both Intel and Apple Silicon macOS CI."""

import hashlib
import importlib.util
import json
import plistlib
import subprocess
import sys
import zipfile
from pathlib import Path, PurePosixPath

import pytest
from amplifier_reach import bootstrap

spec = importlib.util.spec_from_file_location(
    "reach_mac_distribution", Path(__file__).parents[2] / "platforms/macos/package_app.py"
)
distribution = importlib.util.module_from_spec(spec)
spec.loader.exec_module(distribution)


@pytest.mark.skipif(sys.platform != "darwin", reason="Requires macOS disk image tools")
def test_drag_install_disk_image_preserves_application(tmp_path):
    app = tmp_path / "Amplifier Reach.app"
    executable = app / "Contents/MacOS/Amplifier Reach"
    executable.parent.mkdir(parents=True)
    executable.write_text("#!/bin/sh\nexit 0\n")
    executable.chmod(0o755)
    (app / "Contents/Info.plist").write_bytes(
        plistlib.dumps({"CFBundleIdentifier": "com.bkrabach.reach", "CFBundleExecutable": "Amplifier Reach"})
    )
    image = tmp_path / "AmplifierReach.dmg"
    result = distribution.disk_image(app, image)
    assert result["read_only_mount_verified"] and result["applications_shortcut"]
    assert result["sha256"] == hashlib.sha256(image.read_bytes()).hexdigest()
    assert not result["signed"] and not result["notarized"]
    # A repeated build must not replace the archive already checked for release.
    with pytest.raises(ValueError, match="already exists"):
        distribution.disk_image(app, image)


@pytest.mark.skipif(sys.platform != "darwin", reason="Requires ditto and extended attributes")
def test_zip_holds_the_application_alone_and_any_tool_unpacks_the_same(tmp_path):
    app = tmp_path / "source/Amplifier Reach.app"
    executable = app / "Contents/MacOS/Amplifier Reach"
    executable.parent.mkdir(parents=True)
    executable.write_text("#!/bin/sh\nexit 0\n")
    executable.chmod(0o755)
    (app / "Contents/Info.plist").write_bytes(
        plistlib.dumps({"CFBundleIdentifier": "com.bkrabach.reach", "CFBundleExecutable": "Amplifier Reach"})
    )
    (app / "Contents/MacOS/link").symlink_to("Amplifier Reach")
    for path in (app, executable, app / "Contents/Info.plist"):
        subprocess.run(["/usr/bin/xattr", "-w", "com.example.note", "kept by the file system", str(path)], check=True)

    def files(root):
        return sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if not path.is_dir())

    expected = files(app.parent)
    assert len(expected) == 3

    # Every release up to 0.6.2 was archived this way: one more entry for each
    # file that has extended attributes.
    before = tmp_path / "before.zip"
    subprocess.run(["/usr/bin/ditto", "-c", "-k", "--keepParent", str(app), str(before)], check=True)
    with zipfile.ZipFile(before) as package:
        assert any(PurePosixPath(name).name.startswith("._") for name in package.namelist())

    archive = tmp_path / "after.zip"
    distribution.zip_app(app, archive)
    with zipfile.ZipFile(archive) as package:
        assert sorted(name for name in package.namelist() if not name.endswith("/")) == expected

    # The bootstrap writes each entry as a file. It gives back the application
    # alone from an archive of either kind.
    for name, package in (("before", before), ("after", archive)):
        unpacked = tmp_path / f"unpacked-{name}"
        unpacked.mkdir()
        bootstrap._extract(package, unpacked)
        assert files(unpacked) == expected, name
        assert (unpacked / "Amplifier Reach.app/Contents/MacOS/link").is_symlink()
        assert (unpacked / "Amplifier Reach.app/Contents/MacOS/Amplifier Reach").stat().st_mode & 0o100


def test_rejected_notarization_retains_receipt_and_fails(tmp_path, monkeypatch):
    receipt = {"status": "Invalid", "id": "fixture-submission"}
    seen = []

    def fake_run(argv, **kwargs):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, json.dumps(receipt))

    monkeypatch.setattr(distribution.subprocess, "run", fake_run)
    saved = tmp_path / "notarization.json"
    with pytest.raises(RuntimeError, match="did not accept"):
        distribution.notarize(
            tmp_path / "AmplifierReach.dmg",
            "local-keychain-profile",
            saved,
            keychain="/tmp/ci.keychain-db",
        )
    assert json.loads(saved.read_text()) == receipt
    assert "--keychain" in seen[0] and "/tmp/ci.keychain-db" in seen[0]


def test_ci_signing_imports_exports_and_cleans_up_disposable_keychain(tmp_path, monkeypatch):
    import base64

    signing_spec = importlib.util.spec_from_file_location(
        "reach_ci_signing", Path(__file__).parents[2] / "platforms/macos/ci_signing.py"
    )
    ci_signing = importlib.util.module_from_spec(signing_spec)
    signing_spec.loader.exec_module(ci_signing)

    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    github_env = tmp_path / "github_env"
    monkeypatch.setenv("GITHUB_ENV", str(github_env))
    monkeypatch.setenv("AMPLIFIER_CERTIFICATE_P12", base64.b64encode(b"fake-p12").decode())
    monkeypatch.setenv("AMPLIFIER_CERTIFICATE_PASSWORD", "fake-pass")
    monkeypatch.setenv("AMPLIFIER_SIGNING_IDENTITY", "Developer ID Application: Test (TEAM123)")
    monkeypatch.setenv("AMPLIFIER_NOTARY_KEY_P8", "-----BEGIN PRIVATE KEY-----\nfake\n-----END PRIVATE KEY-----\n")
    monkeypatch.setenv("AMPLIFIER_NOTARY_KEY_ID", "KEY123")
    monkeypatch.setenv("AMPLIFIER_NOTARY_ISSUER_ID", "ISSUER123")

    calls = []

    def fake_run(*args):
        calls.append(args)
        if args[:3] == ("security", "list-keychains", "-d") and "-s" not in args:
            return '    "/Users/runner/Library/Keychains/login.keychain-db"\n'
        return ""

    monkeypatch.setattr(ci_signing, "_run", fake_run)
    exported = ci_signing.setup()
    root = tmp_path / "reach-signing"
    assert exported["AMPLIFIER_NOTARY_PROFILE"] == "reach-release"
    assert exported["AMPLIFIER_SIGNING_KEYCHAIN"] == str(root / "release.keychain-db")
    assert not (root / "certificate.p12").exists()
    assert not (root / "notary.p8").exists()
    assert "AMPLIFIER_NOTARY_PROFILE=reach-release" in github_env.read_text()

    (root / "release.keychain-db").write_bytes(b"")
    ci_signing.cleanup()
    assert not root.exists()
    assert ("security", "delete-keychain", str(root / "release.keychain-db")) in calls
