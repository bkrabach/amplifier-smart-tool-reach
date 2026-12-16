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
    assert "/usr/sbin/screencapture" not in source
    assert "SCScreenshotManager.captureImage" in source
    assert "CGImageDestinationCreateWithData" in source
    assert "SCContentFilter(display:" in source
    assert "SCContentFilter(desktopIndependentWindow:" in source
    assert "AXSecureTextField" in source
    assert '"secure_text_field"' in source
    assert "IsSecureEventInputEnabled()" in source
    assert '"sensitive_target_redacted"' in source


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


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS native helper compilation requires darwin")
def test_swift_helper_compiles_for_native_and_macos13_target(tmp_path):
    arch = platform.machine()
    native_out = tmp_path / "helper-native"
    res_native = subprocess.run(
        ["/usr/bin/xcrun", "swiftc", "-O", "-o", str(native_out), str(SWIFT_SOURCE)],
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert res_native.returncode == 0, res_native.stderr
    assert native_out.is_file()

    if arch in {"arm64", "x86_64"}:
        m13_out = tmp_path / "helper-macos13"
        res_m13 = subprocess.run(
            [
                "/usr/bin/xcrun",
                "swiftc",
                "-O",
                "-target",
                f"{arch}-apple-macos13.0",
                "-o",
                str(m13_out),
                str(SWIFT_SOURCE),
            ],
            capture_output=True,
            text=True,
            timeout=180,
        )
        assert res_m13.returncode == 0, res_m13.stderr
        assert m13_out.is_file()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS native helper requires darwin")
def test_macos_live_helper_capabilities_displays_targets_and_region_validation(tmp_path, monkeypatch):
    monkeypatch.delenv("AMPLIFIER_REACH_MACOS_HELPER", raising=False)
    module = _load_backend_module()
    backend = module.MacOSBackend(tmp_path / "state")
    try:
        caps = backend.capabilities()
        assert caps["platform"] == "macos"
        assert caps["native"] is True
        assert isinstance(caps["secure_input_active"], bool)
        assert caps["display_capture"] is True
        assert caps["region_capture"] is True
        assert caps["overlay_exclusion"] is True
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

        if not caps["secure_input_active"]:
            display_obs = backend.observe({"kind": "display", "display_id": main["display_id"]}, screenshot=False)
            assert display_obs["display_id"] == main["display_id"]
            assert display_obs["scale"] == main["scale"]
            assert display_obs["secure_input_active"] is False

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
    finally:
        backend.close()
