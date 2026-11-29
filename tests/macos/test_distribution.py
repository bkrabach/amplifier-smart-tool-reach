"""Disk image contents are checked on both Intel and Apple Silicon macOS CI."""

import hashlib
import importlib.util
import json
import plistlib
import subprocess
import sys
from pathlib import Path

import pytest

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


def test_rejected_notarization_retains_receipt_and_fails(tmp_path, monkeypatch):
    receipt = {"status": "Invalid", "id": "fixture-submission"}
    monkeypatch.setattr(
        distribution.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, json.dumps(receipt)),
    )
    saved = tmp_path / "notarization.json"
    with pytest.raises(RuntimeError, match="did not accept"):
        distribution.notarize(tmp_path / "AmplifierReach.dmg", "local-keychain-profile", saved)
    assert json.loads(saved.read_text()) == receipt
