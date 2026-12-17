"""macOS backend and compiled Swift helper tests for clipboard image and capture support."""

import base64
import concurrent.futures
import hashlib
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import uuid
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

    row = b"\x00" + b"\x10\x90\xf0\xff" * width
    compressor = zlib.compressobj(level=1)
    idat_parts = [compressor.compress(row) for _ in range(height)]
    idat_parts.append(compressor.flush())
    ihdr = struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", b"".join(idat_parts)) + chunk(b"IEND", b"")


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

    def _helper_env(self) -> dict[str, str]:
        return {
            "AMPLIFIER_REACH_MACOS_HELPER": str(self.binaries["native"]),
            "AMPLIFIER_REACH_TEST_PASTEBOARD": f"com.amplifier.reach.test.{os.getpid()}.{uuid.uuid4().hex}",
        }

    def test_live_helper_clipboard_write_and_read_image(self):
        state_dir = self.path / "state-write"
        with patch.dict(os.environ, self._helper_env()):
            backend = MacOSBackend(state_dir)
            try:
                caps = backend.capabilities()
                self.assertIs(caps.get("clipboard_image"), True)
                self.assertIn("clipboard_capture", caps.get("actions", []))

                before = backend.action({}, "clipboard_read", {})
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
                self.assertEqual(readback["change_count"], wrote["change_count"])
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

                # Verify TIFF representation on pasteboard is LZW-compressed rather than uncompressed.
                pb_name = os.environ["AMPLIFIER_REACH_TEST_PASTEBOARD"]
                flat_png = _make_png(512, 512)
                wrote_flat = backend.action({}, "clipboard_write", {"png_base64": base64.b64encode(flat_png).decode()})
                self.assertEqual((wrote_flat["image_width"], wrote_flat["image_height"]), (512, 512))
                tiff_probe = subprocess.run(
                    [
                        "/usr/bin/swift",
                        "-e",
                        "import AppKit; import Foundation; "
                        "let pb = NSPasteboard(name: NSPasteboard.Name(ProcessInfo.processInfo.arguments[1])); "
                        "print(pb.data(forType: .tiff)?.count ?? -1)",
                        pb_name,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(tiff_probe.returncode, 0, tiff_probe.stderr)
                tiff_bytes = int(tiff_probe.stdout.strip())
                # Uncompressed 512x512 RGBA TIFF is >1,048,576 bytes; LZW-compressed flat TIFF is <50 KB.
                self.assertGreater(tiff_bytes, 0)
                self.assertLess(tiff_bytes, 100_000)

                wrote_text = backend.action({}, "clipboard_write", {"text": "reach-clipboard-check"})
                self.assertEqual(wrote_text["status"], "completed")
                read_text = backend.action({}, "clipboard_read", {})
                self.assertEqual(read_text["text"], "reach-clipboard-check")
                self.assertIs(read_text["has_image"], False)
                self.assertNotIn("image_width", read_text)
                self.assertNotIn("image_height", read_text)

                # Exercise concurrent clipboard reads/writes against the isolated test pasteboard.
                png_b64 = base64.b64encode(png1).decode()
                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                    futures = [
                        pool.submit(
                            backend.action,
                            {},
                            "clipboard_write",
                            {"png_base64": png_b64} if idx % 2 == 0 else {"text": f"concurrent-{idx}"},
                        )
                        if idx % 3 != 2
                        else pool.submit(backend.action, {}, "clipboard_read", {})
                        for idx in range(12)
                    ]
                    for future in futures:
                        res = future.result()
                        self.assertEqual(res["status"], "completed")
                        self.assertEqual(res["delivery"], "pasteboard")
                        if res.get("has_image") is True:
                            self.assertEqual((res["image_width"], res["image_height"]), (14, 9))

                for bad in (
                    {"png_base64": "!!!"},
                    {"png_base64": base64.b64encode(b"not a png").decode()},
                    {"png_base64": base64.b64encode(_make_png(16385, 1)).decode()},
                    {"png_base64": base64.b64encode(_make_png(9000, 9000)).decode()},
                    {"image_path": str(self.path)},
                    {"text": "a", "png_base64": base64.b64encode(png1).decode()},
                ):
                    with self.subTest(bad=bad), self.assertRaises(NativeInputError) as caught:
                        backend.action({}, "clipboard_write", bad)
                    self.assertEqual(caught.exception.code, "invalid_request")
            finally:
                backend.close()

    def test_live_helper_display_id_validation_and_test_pasteboard_prefix(self):
        state_dir = self.path / "state-validation"
        with patch.dict(os.environ, self._helper_env()):
            backend = MacOSBackend(state_dir)
            try:
                caps = backend.capabilities()
                if caps.get("region_capture") is True:
                    main_display = next(d for d in backend.displays() if d.get("is_main") is True)
                    fx, fy = main_display["frame"]["x"], main_display["frame"]["y"]
                    for bad_id in ("999", True, 1.5, -1):
                        with self.subTest(bad_id=bad_id), self.assertRaises(NativeInputError) as caught:
                            backend.action(
                                {
                                    "kind": "region",
                                    "display_id": bad_id,
                                    "rect": {"x": fx, "y": fy, "width": 50, "height": 50},
                                },
                                "clipboard_capture",
                                {},
                            )
                        self.assertEqual(caught.exception.code, "invalid_request")

                        with self.subTest(observe_bad_id=bad_id), self.assertRaises(NativeInputError) as obs_caught:
                            backend.observe({"kind": "display", "display_id": bad_id}, screenshot=False)
                        self.assertEqual(obs_caught.exception.code, "invalid_request")
            finally:
                backend.close()

        # A non-prefixed AMPLIFIER_REACH_TEST_PASTEBOARD must be ignored (read-only check
        # against NSPasteboard.general without mutating the user's clipboard).
        general_cc_probe = subprocess.run(
            ["/usr/bin/swift", "-e", "import AppKit; print(NSPasteboard.general.changeCount)"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(general_cc_probe.returncode, 0, general_cc_probe.stderr)
        expected_general_cc = int(general_cc_probe.stdout.strip())
        with patch.dict(
            os.environ,
            {
                "AMPLIFIER_REACH_MACOS_HELPER": str(self.binaries["native"]),
                "AMPLIFIER_REACH_TEST_PASTEBOARD": "not.a.reach.test.board",
            },
        ):
            backend = MacOSBackend(self.path / "state-bad-pb")
            try:
                readback = backend.action({}, "clipboard_read", {})
                self.assertEqual(readback["change_count"], expected_general_cc)
            finally:
                backend.close()

    def test_live_helper_release_inputs_cancels_clipboard_write_without_mutating_pasteboard(self):
        pb_name = f"com.amplifier.reach.test.{os.getpid()}.{uuid.uuid4().hex}"
        env = dict(os.environ)
        env["AMPLIFIER_REACH_TEST_PASTEBOARD"] = pb_name
        proc = subprocess.Popen(
            [str(self.binaries["native"])],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=env,
        )
        try:
            def send(req: dict) -> dict:
                proc.stdin.write(json.dumps(req) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                self.assertTrue(line, "helper closed stdout unexpectedly")
                return json.loads(line)

            seed = send(
                {
                    "id": "seed",
                    "method": "action",
                    "target": {},
                    "action": "clipboard_write",
                    "params": {"text": "sentinel-before-cancel"},
                }
            )
            self.assertNotIn("error", seed)
            seed_cc = seed["result"]["change_count"]

            # Pipeline a large image clipboard_write immediately followed by release_inputs
            # across 8 rounds so both pre-dispatch and inside-clipboardLock fences are exercised
            # deterministically without ever mutating the isolated test pasteboard.
            big_png_b64 = base64.b64encode(_make_png(2048, 2048)).decode()
            for round_idx in range(8):
                wid = f"cancel-write-{round_idx}"
                rid = f"cancel-release-{round_idx}"
                write_req = json.dumps(
                    {
                        "id": wid,
                        "method": "action",
                        "target": {},
                        "action": "clipboard_write",
                        "params": {"png_base64": big_png_b64},
                    }
                )
                release_req = json.dumps({"id": rid, "method": "release_inputs"})
                proc.stdin.write(write_req + "\n" + release_req + "\n")
                proc.stdin.flush()

                replies = {}
                for _ in range(2):
                    line = proc.stdout.readline()
                    self.assertTrue(line, "helper closed stdout while waiting for replies")
                    parsed = json.loads(line)
                    replies[parsed["id"]] = parsed

                self.assertNotIn("error", replies[rid])
                write_reply = replies[wid]
                self.assertIn("error", write_reply, f"round {round_idx}: expected cancelled write error, got {write_reply}")
                self.assertIn("cancelled", write_reply["error"].lower())
                if "clipboard write" in write_reply["error"].lower():
                    self.assertEqual(write_reply.get("error_code"), "interrupted")

            after = send(
                {
                    "id": "verify",
                    "method": "action",
                    "target": {},
                    "action": "clipboard_read",
                    "params": {},
                }
            )
            self.assertNotIn("error", after)
            self.assertEqual(after["result"]["text"], "sentinel-before-cancel")
            self.assertIs(after["result"]["has_image"], False)
            self.assertEqual(after["result"]["change_count"], seed_cc)
        finally:
            if proc.stdin:
                proc.stdin.close()
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()
            proc.wait(timeout=5)

    def test_live_helper_clipboard_capture_guards(self):
        state_dir = self.path / "state-capture-guards"
        with patch.dict(os.environ, self._helper_env()):
            backend = MacOSBackend(state_dir)
            try:
                caps = backend.capabilities()
                main_display = next(d for d in backend.displays() if d.get("is_main") is True)
                fx, fy = main_display["frame"]["x"], main_display["frame"]["y"]

                if caps.get("region_capture") is True:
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

                    with self.assertRaises(NativeInputError) as bad_inc_region:
                        backend.action(
                            {"kind": "region", "rect": {"x": fx, "y": fy, "width": 50, "height": 50}},
                            "clipboard_capture",
                            {"include_overlays": "true"},
                        )
                    self.assertEqual(bad_inc_region.exception.code, "invalid_request")
                else:
                    with self.assertRaises(NativeInputError) as unsupported_region:
                        backend.action(
                            {
                                "kind": "region",
                                "display_id": main_display["display_id"],
                                "rect": {"x": fx + 10, "y": fy + 10, "width": 50, "height": 50},
                            },
                            "clipboard_capture",
                            {},
                        )
                    self.assertEqual(unsupported_region.exception.code, "unsupported")

                with self.assertRaises(NativeInputError) as bad_inc:
                    backend.action({}, "clipboard_capture", {"include_overlays": "true"})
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
                        expected_code = (
                            "sensitive_target_redacted"
                            if caps.get("overlay_exclusion") is True
                            else "unsupported"
                        )
                        self.assertEqual(excluded.exception.code, expected_code)
                        break
            finally:
                backend.close()

    def test_live_helper_clipboard_capture_region(self):
        state_dir = self.path / "state-capture-region"
        with patch.dict(os.environ, self._helper_env()):
            backend = MacOSBackend(state_dir)
            try:
                caps = backend.capabilities()
                if caps.get("region_capture") is not True:
                    self.skipTest("region_capture requires macOS 14.0 or newer")
                if not caps.get("screen_capture"):
                    self.skipTest("Screen Recording not granted to unsigned scratch binary")

                main_display = next(d for d in backend.displays() if d.get("is_main") is True)
                fx, fy = main_display["frame"]["x"], main_display["frame"]["y"]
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
                self.assertEqual(rb["change_count"], cap["change_count"])
            finally:
                backend.close()


if __name__ == "__main__":
    unittest.main()
