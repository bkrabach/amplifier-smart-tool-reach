"""macOS backend and compiled Swift helper tests for clipboard image and capture support."""

import base64
import hashlib
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from amplifier_reach_macos.backend import MacOSBackend, NativeInputError

ROOT = Path(__file__).parents[2]
SWIFT_SOURCE = ROOT / "platforms/macos/amplifier_reach_macos/native/AmplifierReachMacOS.swift"


def _make_png(width: int, height: int) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

    raw = b"".join(b"\x00" + b"\x10\x90\xf0\xff" * width for _ in range(height))
    ihdr = struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


class MacOSClipboardBackendTests(unittest.TestCase):
    def test_input_scope_treats_clipboard_capture_as_none(self):
        backend = MacOSBackend()
        for action in ("clipboard_read", "clipboard_write", "clipboard_capture"):
            self.assertEqual(backend.input_scope({}, action, {}), "none")

    def test_older_packaged_helper_fails_closed_for_clipboard_image_actions(self):
        backend = MacOSBackend()
        old_caps = {"actions": ["clipboard_read", "clipboard_write"]}
        with patch.object(backend, "_request", return_value={"status": "completed"}) as request, patch.object(
            backend, "capabilities", return_value=old_caps
        ) as caps:
            for target, action, params in (
                ({"kind": "region", "rect": {"x": 0, "y": 0, "width": 50, "height": 50}}, "clipboard_capture", {}),
                ({"id": "macos:window:1", "pid": 10}, "clipboard_capture", {}),
                ({}, "clipboard_write", {"image_path": "/tmp/example.png"}),
                ({}, "clipboard_write", {"png_base64": "iVBORw0KGgo="}),
            ):
                with self.subTest(action=action, params=params), self.assertRaises(NativeInputError) as caught:
                    backend.action(target, action, params)
                self.assertEqual(caught.exception.code, "unsupported")
                self.assertEqual(caught.exception.details, {"effect": "none"})
            request.assert_not_called()

            # Legacy text write and read do not probe capabilities.
            caps.reset_mock()
            backend.action({}, "clipboard_write", {"text": "hello"})
            backend.action({}, "clipboard_read", {})
            caps.assert_not_called()
            self.assertEqual(request.call_count, 2)

    def test_clipboard_capture_subcapabilities_and_forwarding(self):
        backend = MacOSBackend()
        caps = {
            "actions": ["clipboard_read", "clipboard_write", "clipboard_capture"],
            "clipboard_image": True,
            "display_capture": False,
            "region_capture": True,
            "overlay_exclusion": False,
        }
        with patch.object(backend, "_request", return_value={"status": "completed"}) as request, patch.object(
            backend, "capabilities", return_value=caps
        ):
            with self.assertRaises(NativeInputError) as caught:
                backend.action({"kind": "display"}, "clipboard_capture", {})
            self.assertEqual(caught.exception.code, "unsupported")

            with self.assertRaises(NativeInputError) as caught:
                backend.action(
                    {"kind": "region", "rect": {"x": 0, "y": 0, "width": 20, "height": 20}},
                    "clipboard_capture",
                    {"exclude_window_ids": [123]},
                )
            self.assertEqual(caught.exception.code, "unsupported")
            request.assert_not_called()

            # include_overlays=True bypasses overlay_exclusion requirement.
            region = {"kind": "region", "rect": {"x": 0, "y": 0, "width": 20, "height": 20}}
            backend.action(
                region,
                "clipboard_capture",
                {"include_overlays": True, "exclude_window_ids": [123], "denylist": ["Passwords"]},
            )
            request.assert_called_once_with(
                "action",
                target=region,
                action="clipboard_capture",
                params={"include_overlays": True, "exclude_window_ids": [123], "denylist": ["Passwords"]},
            )


@unittest.skipUnless(sys.platform == "darwin", "requires macOS Swift compiler and NSPasteboard")
class MacOSLiveClipboardHelperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory(prefix="reach-clipboard-helper-")
        cls.addClassCleanup(cls.directory.cleanup)
        cls.path = Path(cls.directory.name)
        cls.binaries = {}
        env = dict(os.environ)
        if Path("/Applications/Xcode.app/Contents/Developer").is_dir():
            env.setdefault("DEVELOPER_DIR", "/Applications/Xcode.app/Contents/Developer")
        for name, extra_args in (
            ("native", []),
            ("arm64-macos13", ["-target", "arm64-apple-macos13.0"]),
            ("x86_64-macos13", ["-target", "x86_64-apple-macos13.0"]),
        ):
            binary = cls.path / name
            result = subprocess.run(
                ["/usr/bin/xcrun", "swiftc", "-O", *extra_args, "-o", str(binary), str(SWIFT_SOURCE)],
                capture_output=True,
                text=True,
                timeout=180,
                env=env,
            )
            if result.returncode or result.stderr:
                raise AssertionError(f"{name}: {result.stderr}")
            cls.binaries[name] = binary

    def test_live_helper_clipboard_write_and_read_image(self):
        state_dir = self.path / "state-write"
        with patch.dict(os.environ, {"AMPLIFIER_REACH_MACOS_HELPER": str(self.binaries["native"])}):
            backend = MacOSBackend(state_dir)
            prior_text = None
            try:
                caps = backend.capabilities()
                self.assertIs(caps.get("clipboard_image"), True)
                self.assertIn("clipboard_capture", caps.get("actions", []))

                before = backend.action({}, "clipboard_read", {})
                prior_text = before.get("text", "")
                self.assertEqual(before["status"], "completed")
                self.assertEqual(before["delivery"], "pasteboard")
                self.assertIsInstance(before["change_count"], int)
                self.assertIsInstance(before["types"], list)
                self.assertIsInstance(before["has_image"], bool)

                png1 = _make_png(14, 9)
                wrote = backend.action({}, "clipboard_write", {"png_base64": base64.b64encode(png1).decode()})
                self.assertEqual(wrote["status"], "completed")
                self.assertEqual(wrote["delivery"], "pasteboard")
                self.assertIs(wrote["has_image"], True)
                self.assertEqual(wrote["image_width"], 14)
                self.assertEqual(wrote["image_height"], 9)
                self.assertEqual(wrote["bytes"], len(png1))
                self.assertEqual(wrote["sha256"], hashlib.sha256(png1).hexdigest())
                self.assertGreater(wrote["change_count"], before["change_count"])

                readback = backend.action({}, "clipboard_read", {})
                self.assertIs(readback["has_image"], True)
                self.assertEqual(readback["image_width"], 14)
                self.assertEqual(readback["image_height"], 9)
                self.assertIn("public.png", readback["types"])
                self.assertIn("public.tiff", readback["types"])

                png2 = _make_png(18, 12)
                img_file = self.path / "sample.png"
                img_file.write_bytes(png2)
                wrote_file = backend.action({}, "clipboard_write", {"image_path": str(img_file)})
                self.assertIs(wrote_file["has_image"], True)
                self.assertEqual(wrote_file["image_width"], 18)
                self.assertEqual(wrote_file["image_height"], 12)
                self.assertEqual(wrote_file["sha256"], hashlib.sha256(png2).hexdigest())

                wrote_text = backend.action({}, "clipboard_write", {"text": "reach-clipboard-check"})
                self.assertEqual(wrote_text["status"], "completed")
                read_text = backend.action({}, "clipboard_read", {})
                self.assertEqual(read_text["text"], "reach-clipboard-check")
                self.assertIs(read_text["has_image"], False)
                self.assertNotIn("image_width", read_text)
                self.assertNotIn("image_height", read_text)

                for bad in (
                    {"png_base64": "!!!"},
                    {"png_base64": base64.b64encode(b"not a png").decode()},
                    {"image_path": str(self.path)},
                    {"text": "a", "png_base64": base64.b64encode(png1).decode()},
                ):
                    with self.subTest(bad=bad), self.assertRaises(NativeInputError) as caught:
                        backend.action({}, "clipboard_write", bad)
                    self.assertEqual(caught.exception.code, "invalid_request")
            finally:
                if prior_text is not None:
                    backend.action({}, "clipboard_write", {"text": prior_text})
                backend.close()

    def test_live_helper_clipboard_capture_guards_and_region(self):
        state_dir = self.path / "state-capture"
        with patch.dict(os.environ, {"AMPLIFIER_REACH_MACOS_HELPER": str(self.binaries["native"])}):
            backend = MacOSBackend(state_dir)
            prior_text = None
            try:
                caps = backend.capabilities()
                prior_text = backend.action({}, "clipboard_read", {}).get("text", "")

                main_display = next(d for d in backend.displays() if d.get("is_main") is True)
                fx, fy = main_display["frame"]["x"], main_display["frame"]["y"]
                with self.assertRaises(NativeInputError) as oob:
                    backend.action(
                        {
                            "kind": "region",
                            "display_id": main_display["display_id"],
                            "rect": {"x": fx + 999999, "y": fy + 999999, "width": 50, "height": 50},
                        },
                        "clipboard_capture",
                        {},
                    )
                self.assertIn("outside the selected display bounds", str(oob.exception))

                with self.assertRaises(NativeInputError) as bad_inc:
                    backend.action(
                        {"kind": "region", "rect": {"x": fx, "y": fy, "width": 50, "height": 50}},
                        "clipboard_capture",
                        {"include_overlays": "true"},
                    )
                self.assertEqual(bad_inc.exception.code, "invalid_request")

                for item in backend.targets():
                    if item.get("app") and item.get("window_id"):
                        minimal = {"id": item["id"], "pid": item["pid"]}
                        with self.assertRaises(NativeInputError) as denied:
                            backend.action(
                                minimal,
                                "clipboard_capture",
                                {"include_overlays": True, "denylist": [item["app"]]},
                            )
                        self.assertEqual(denied.exception.code, "sensitive_target_redacted")

                        with self.assertRaises(NativeInputError) as excluded:
                            backend.action(
                                minimal,
                                "clipboard_capture",
                                {"exclude_window_ids": [item["window_id"]]},
                            )
                        self.assertEqual(excluded.exception.code, "sensitive_target_redacted")
                        break

                if caps.get("screen_capture"):
                    cap = backend.action(
                        {
                            "kind": "region",
                            "display_id": main_display["display_id"],
                            "rect": {"x": fx + 10, "y": fy + 10, "width": 80, "height": 60},
                        },
                        "clipboard_capture",
                        {},
                    )
                    self.assertEqual(cap["status"], "completed")
                    self.assertEqual(cap["delivery"], "pasteboard")
                    self.assertGreater(cap["width"], 0)
                    self.assertGreater(cap["height"], 0)
                    self.assertGreater(cap["bytes"], 0)
                    rb = backend.action({}, "clipboard_read", {})
                    self.assertIs(rb["has_image"], True)
                    self.assertEqual(rb["image_width"], cap["width"])
                    self.assertEqual(rb["image_height"], cap["height"])
            finally:
                if prior_text is not None:
                    backend.action({}, "clipboard_write", {"text": prior_text})
                backend.close()


if __name__ == "__main__":
    unittest.main()
