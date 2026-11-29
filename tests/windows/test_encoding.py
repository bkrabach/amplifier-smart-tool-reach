"""Portable format checks; actual Windows acceptance lives in native_smoke.py."""

import importlib.util
import struct
import threading
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "reach_windows_backend", Path(__file__).parents[2] / "platforms/windows/reach_windows/backend.py"
)
backend = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backend)


class EncodingTests(unittest.TestCase):
    def test_zoom_chord_has_control_and_physical_equal_key(self):
        self.assertEqual(backend.key_codes("Ctrl+equal"), [0x11, 0xBB])
        self.assertEqual(backend.key_codes(["Ctrl", "0"]), [0x11, 0x30])

    def test_invalid_or_empty_key_is_not_silently_typed(self):
        for value in ("", "Ctrl++", "arbitrary", []):
            with self.subTest(value=value), self.assertRaises(ValueError):
                backend.key_codes(value)

    def test_png_contains_correct_rgb_pixels(self):
        encoded = backend._png(2, 1, bytes([0, 0, 255, 0, 0, 255, 0, 0]))
        self.assertEqual(encoded[:8], b"\x89PNG\r\n\x1a\n")
        position, raw = 8, b""
        while position < len(encoded):
            size = struct.unpack(">I", encoded[position : position + 4])[0]
            kind, data = encoded[position + 4 : position + 8], encoded[position + 8 : position + 8 + size]
            checksum = struct.unpack(">I", encoded[position + 8 + size : position + 12 + size])[0]
            self.assertEqual(checksum, zlib.crc32(kind + data))
            if kind == b"IDAT":
                raw += data
            position += size + 12
        self.assertEqual(zlib.decompress(raw), b"\0\xff\0\0\0\xff\0")

    def test_failed_release_keeps_input_for_next_release_attempt(self):
        instance = object.__new__(backend.WindowsBackend)
        instance._input_lock = threading.RLock()
        instance._held_keys = [(0x11, 0), (0x41, 0)]
        instance._held_buttons = {"left"}
        released = []

        def key(vk, up, scan):
            if vk == 0x11:
                raise backend.WindowsBackendError("injected release failure")
            released.append(vk)

        instance._key_event = key
        instance._button = lambda *args: None
        with self.assertRaises(backend.WindowsBackendError):
            instance.release_inputs()
        self.assertEqual(released, [0x41])
        self.assertEqual(instance._held_keys, [(0x11, 0)])
        self.assertEqual(instance._held_buttons, set())
        instance._key_event = lambda *args: None
        instance.release_inputs()
        self.assertEqual(instance._held_keys, [])

    def test_external_hold_blocks_desktop_and_only_its_app_scope(self):
        instance = object.__new__(backend.WindowsBackend)
        instance._external_held = {}
        instance._pid = lambda hwnd: hwnd
        instance._track_external_hold(0xA2, True, 10)
        self.assertTrue(instance._held_conflicts(20, "desktop"))
        self.assertTrue(instance._held_conflicts(10, "target"))
        self.assertFalse(instance._held_conflicts(20, "target"))
        instance._track_external_hold(0xA2, False, 20)
        self.assertFalse(instance._held_conflicts(10, "desktop"))

    def test_caption_outside_physical_monitors_is_not_hit_tested_or_clicked(self):
        instance = object.__new__(backend.WindowsBackend)
        instance._check = lambda: None
        instance._geometry = lambda hwnd: {"x": 20, "y": -370, "width": 2592, "height": 1868}
        points = []

        def monitor(point, flags):
            self.assertEqual(flags, 0)  # MONITOR_DEFAULTTONULL, never nearest.
            points.append((point.x, point.y))
            return None

        instance.u = SimpleNamespace(
            SetWindowPos=lambda *args: None,
            GetForegroundWindow=lambda: 99,
            MonitorFromPoint=monitor,
            WindowFromPoint=lambda point: self.fail("Off-screen point reached window hit testing"),
        )
        instance._send = lambda event: self.fail("Off-screen point caused native input")
        with patch.object(backend.time, "sleep"):
            instance._caption_focus(123)
        self.assertEqual(len(points), 9)
        self.assertTrue(all(y < 0 for _, y in points))
        self.assertTrue(
            all(c["skipped"] == "outside_monitors" for c in instance._caption_diagnostic["candidates"])
        )

    def test_caption_on_negative_coordinate_monitor_still_checks_window_identity(self):
        instance = object.__new__(backend.WindowsBackend)
        instance._check = lambda: None
        instance._geometry = lambda hwnd: {"x": -600, "y": 100, "width": 400, "height": 300}
        checked = []

        def window(point):
            checked.append((point.x, point.y))
            return 456

        instance.u = SimpleNamespace(
            SetWindowPos=lambda *args: None,
            GetForegroundWindow=lambda: 99,
            MonitorFromPoint=lambda point, flags: 1,
            WindowFromPoint=window,
            GetAncestor=lambda hwnd, flags: hwnd,
        )
        instance._send = lambda event: self.fail("Another window received native input")
        with patch.object(backend.time, "sleep"):
            instance._caption_focus(123)
        self.assertEqual(len(checked), 9)
        self.assertTrue(all(x < 0 for x, _ in checked))


if __name__ == "__main__":
    unittest.main()
