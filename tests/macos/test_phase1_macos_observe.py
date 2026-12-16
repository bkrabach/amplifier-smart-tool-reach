"""Phase 1 macOS observe, display/region capture, and redaction tests."""

import importlib.util
import platform
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parents[2]
SWIFT_SOURCE = REPO_ROOT / "platforms/macos/amplifier_reach_macos/native/AmplifierReachMacOS.swift"
BACKEND_PATH = REPO_ROOT / "platforms/macos/amplifier_reach_macos/backend.py"


def _load_backend_module():
    spec = importlib.util.spec_from_file_location("reach_macos_phase1_backend", BACKEND_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_swift_source_uses_in_memory_screencapturekit_and_redaction_guards():
    source = SWIFT_SOURCE.read_text()
    capture_window = source.split("func captureWindow(", 1)[1].split("func observe(", 1)[0]
    modern, legacy = capture_window.split("} else {", 1)
    assert "if #available(macOS 14.0, *)" in modern
    assert "SCScreenshotManager.captureImage" in modern
    assert "/usr/sbin/screencapture" not in modern
    assert "/usr/sbin/screencapture" in legacy
    assert '["-x", "-o", "-l", String(windowNumberInt), path.path]' in legacy
    assert "defer { try? FileManager.default.removeItem(at: path) }" in legacy
    assert "SCScreenshotManager.captureImage" in source
    assert "CGImageDestinationCreateWithData" in source
    assert "SCContentFilter(display:" in source
    assert "SCContentFilter(desktopIndependentWindow:" in source
    assert "AXSecureTextField" in source
    assert '"secure_text_field"' in source
    assert "IsSecureEventInputEnabled()" in source
    assert '"sensitive_target_redacted"' in source
    assert '"secure_input_active": false' not in source
    assert "if IsSecureEventInputEnabled()" not in source
    assert "semaphore.wait(timeout: .now() + .seconds(30))" in source
    assert "onScreenWindowsOnly: false" in modern
    records = source.split("func displayRecords()", 1)[1].split("func displays()", 1)[0]
    assert "CGGetActiveDisplayList" in records
    assert "CGDisplayCopyDisplayMode" in records
    assert "NSScreen.screens" not in records


def test_macos_backend_forwards_displays_and_observe_options(tmp_path, monkeypatch):
    module = _load_backend_module()
    backend = module.MacOSBackend(tmp_path / "state")
    calls = []

    def fake_request(method, **kwargs):
        calls.append((method, kwargs))
        return [] if method == "displays" else {"ok": True}

    monkeypatch.setattr(backend, "_request", fake_request)
    assert backend.displays() == []
    assert calls[-1] == ("displays", {})

    backend.observe({"id": "macos:window:1"}, screenshot=False)
    assert calls[-1] == (
        "observe",
        {"target": {"id": "macos:window:1"}, "params": {"screenshot": False, "accessibility": True}},
    )

    backend.observe(
        {"kind": "display", "display_id": 1},
        screenshot=True,
        accessibility=False,
        exclude_window_ids=[12, 34],
        denylist=["1password", "passwords"],
    )
    assert calls[-1] == (
        "observe",
        {
            "target": {"kind": "display", "display_id": 1},
            "params": {
                "screenshot": True,
                "accessibility": False,
                "exclude_window_ids": [12, 34],
                "denylist": ["1password", "passwords"],
            },
        },
    )


@pytest.fixture(scope="module")
def compiled_helpers(tmp_path_factory):
    if sys.platform != "darwin":
        pytest.skip("macOS native helper compilation requires darwin")
    directory = tmp_path_factory.mktemp("phase1-helpers")
    binaries = {}
    for name, options in (
        ("native", []),
        ("arm64-macos13", ["-target", "arm64-apple-macos13.0"]),
        ("x86_64-macos13", ["-target", "x86_64-apple-macos13.0"]),
    ):
        output = directory / name
        result = subprocess.run(
            ["/usr/bin/xcrun", "swiftc", "-O", *options, "-o", str(output), str(SWIFT_SOURCE)],
            capture_output=True,
            text=True,
            timeout=180,
        )
        assert result.returncode == 0, result.stderr
        assert result.stderr == "", result.stderr  # no warnings, either architecture
        assert output.is_file()
        binaries[name] = output
    return binaries


def test_swift_helper_compiles_for_native_and_macos13_targets(compiled_helpers):
    assert set(compiled_helpers) == {"native", "arm64-macos13", "x86_64-macos13"}


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS native helper requires darwin")
def test_macos_live_helper_capabilities_displays_targets_and_region_validation(tmp_path, monkeypatch, compiled_helpers):
    monkeypatch.setenv("AMPLIFIER_REACH_MACOS_HELPER", str(compiled_helpers["native"]))
    module = _load_backend_module()
    backend = module.MacOSBackend(tmp_path / "state")
    try:
        caps = backend.capabilities()
        assert caps["platform"] == "macos"
        assert caps["native"] is True
        assert isinstance(caps["secure_input_active"], bool)
        modern_capture = int(platform.mac_ver()[0].split(".")[0]) >= 14
        assert caps["display_capture"] is modern_capture
        assert caps["region_capture"] is modern_capture
        assert caps["overlay_exclusion"] is modern_capture
        assert caps["secure_text_redaction"] is True

        displays = backend.displays()
        assert isinstance(displays, list) and len(displays) >= 1
        main_displays = [d for d in displays if d.get("is_main") is True]
        assert len(main_displays) == 1
        main = main_displays[0]
        assert isinstance(main["display_id"], int) and main["display_id"] > 0
        assert isinstance(main["scale"], (int, float)) and main["scale"] >= 1
        for key in ("frame", "visible_frame"):
            rect = main[key]
            assert rect["width"] > 0 and rect["height"] > 0

        targets = backend.targets()
        assert isinstance(targets, list)
        for item in targets[:10]:
            assert "display_id" in item and isinstance(item["display_id"], int)
            assert "scale" in item and isinstance(item["scale"], (int, float))
            assert "minimized" in item and isinstance(item["minimized"], bool)

        # A minimal target must be checked against OS-resolved metadata, never
        # caller-supplied app/title. No screenshot or accessibility read needed.
        for item in targets:
            if item.get("app"):
                with pytest.raises(module.NativeInputError) as denied:
                    backend.observe(
                        {"id": item["id"], "pid": item["pid"]}, screenshot=False, accessibility=False,
                        denylist=[item["app"].upper() + ".APP"],
                    )
                assert denied.value.code == "sensitive_target_redacted"
                break

        if modern_capture:
            display_obs = backend.observe({"kind": "display", "display_id": main["display_id"]}, screenshot=False)
            assert display_obs["display_id"] == main["display_id"]
            assert display_obs["scale"] == main["scale"]
            assert isinstance(display_obs["secure_input_active"], bool)

            fx, fy = main["frame"]["x"], main["frame"]["y"]
            region_obs = backend.observe(
                {
                    "kind": "region",
                    "display_id": main["display_id"],
                    "rect": {"x": fx, "y": fy, "width": 64, "height": 64},
                },
                screenshot=False,
            )
            assert region_obs["geometry"]["width"] == 64
            assert region_obs["geometry"]["height"] == 64

            with pytest.raises(module.NativeInputError, match="outside the selected display bounds"):
                backend.observe(
                    {
                        "kind": "region",
                        "display_id": main["display_id"],
                        "rect": {"x": fx + 999999, "y": fy + 999999, "width": 64, "height": 64},
                    },
                    screenshot=False,
                )
        else:
            for kind in ("display", "region"):
                with pytest.raises(module.NativeInputError) as unsupported:
                    backend.observe({"kind": kind, "display_id": main["display_id"]}, screenshot=False)
                assert unsupported.value.code == "unsupported"
    finally:
        backend.close()
