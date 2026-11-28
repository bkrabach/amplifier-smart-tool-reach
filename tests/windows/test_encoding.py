"""Portable format checks; actual Windows acceptance lives in native_smoke.py."""

import importlib.util
import struct
import unittest
import zlib
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
