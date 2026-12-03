"""Portable format checks; actual Windows acceptance lives in native_smoke.py."""

import importlib.util
import struct
import threading
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

spec = importlib.util.spec_from_file_location(
    "reach_windows_backend",
    Path(__file__).parents[2] / "platforms/windows/amplifier_reach_windows/backend.py",
)
backend = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backend)


class EncodingTests(unittest.TestCase):
    def test_readiness_is_claimed_only_for_the_unlocked_interactive_desktop(self):
        for session, expected in [
            ({"window_station": "WinSta0", "input_desktop": "Default"}, True),
            # Locked, UAC prompt: the input desktop cannot be opened.
            ({"window_station": "WinSta0", "input_desktop": None}, False),
            ({"window_station": "WinSta0", "input_desktop": "Screen-saver"}, False),
            # A service or scheduled task without a desktop.
            ({"window_station": "Service-0x0-3e7$", "input_desktop": None}, False),
            ({"window_station": None, "input_desktop": None}, False),
        ]:
            instance = backend.WindowsBackend.__new__(backend.WindowsBackend)
            instance._session = lambda session=session: session
            capabilities = instance.capabilities()
            self.assertIs(capabilities["ready"], expected, session)
            self.assertEqual(capabilities["session"], session)
            self.assertIs(capabilities["native"], True)

    def test_physical_sensor_needs_no_window_and_preserves_stable_marker(self):
        instance = backend.WindowsBackend.__new__(backend.WindowsBackend)
        instance._hook_error = None
        instance._hook_thread = SimpleNamespace(is_alive=lambda: True)
        instance._external_held = {}
        instance._last_global = 123.0
        with patch.object(backend.time, "monotonic", return_value=130.0):
            result = instance.physical_activity()
        self.assertTrue(result["available"])
        self.assertEqual(result["idle_seconds"], 7)
        self.assertEqual(result["activity_marker"], 123.0)
        instance._external_held = {1: 100}
        self.assertEqual(instance.physical_activity()["idle_seconds"], 0)
        instance._hook_error = "monitor stopped"
        self.assertFalse(instance.physical_activity()["available"])

    def test_only_proven_activity_has_recoverable_marker(self):
        instance = backend.WindowsBackend.__new__(backend.WindowsBackend)
        instance._cancel = threading.Event()
        instance._interrupted = threading.Event()
        instance._active_scope = None
        instance._interrupted.set()
        with self.assertRaises(backend.ActivityInterrupted) as error:
            instance._check()
        self.assertEqual(error.exception.code, "activity_interrupted")
        instance._cancel.set()
        with self.assertRaises(backend.WindowsBackendError) as error:
            instance._check()
        self.assertIsNone(getattr(error.exception, "code", None))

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
            GetWindowLongPtrW=lambda hwnd, index: 0,
        )
        instance._send = lambda event: self.fail("Another window received native input")
        with patch.object(backend.time, "sleep"):
            instance._caption_focus(123)
        # Every point is checked again while the window is held on top.
        self.assertEqual(len(checked), 18)
        self.assertTrue(all(x < 0 for x, _ in checked))

    def covered(self, on_top=(), stays_covered=False, click_takes_foreground=True):
        """Window 123 with its caption under window 456 until 123 is always-on-top."""
        instance = object.__new__(backend.WindowsBackend)
        instance._check = lambda hwnd=None: None
        instance._geometry = lambda hwnd: {"x": 100, "y": 100, "width": 800, "height": 600}
        instance._input_lock = threading.RLock()
        instance._held_buttons = set()
        instance._button = lambda name, up=False: None
        instance.release_inputs = lambda: None
        state = {"on_top": set(on_top), "foreground": 456, "placed_after": [], "clicked_while_on_top": []}

        def place(hwnd, after, *rest):
            state["placed_after"].append(after)
            if after == backend.HWND_TOPMOST:
                state["on_top"].add(hwnd)
            if after == backend.HWND_NOTOPMOST:
                state["on_top"].discard(hwnd)

        def hit_test(hwnd, message, wparam, point, flags, timeout, result):
            result._obj.value = 2  # HTCAPTION
            return 1

        def click(event):
            state["clicked_while_on_top"].append(123 in state["on_top"])
            if click_takes_foreground:
                state["foreground"] = 123

        instance.u = SimpleNamespace(
            SetWindowPos=place,
            GetForegroundWindow=lambda: state["foreground"],
            MonitorFromPoint=lambda point, flags: 1,
            WindowFromPoint=lambda point: 123 if 123 in state["on_top"] and not stays_covered else 456,
            GetAncestor=lambda hwnd, flags: hwnd,
            GetWindowLongPtrW=lambda hwnd, index: 8 if hwnd in state["on_top"] else 0,
            SendMessageTimeoutW=hit_test,
            GetSystemMetrics=lambda index: {76: 0, 77: 0, 78: 2560, 79: 1440}[index],
        )
        instance._send = click
        return instance, state

    def test_covered_caption_is_held_on_top_for_its_click_and_then_released(self):
        instance, state = self.covered()
        with patch.object(backend.time, "sleep"):
            instance._caption_focus(123)
        self.assertEqual(state["clicked_while_on_top"], [True])
        self.assertEqual(state["foreground"], 123)
        self.assertEqual(state["placed_after"], [None, backend.HWND_TOPMOST, backend.HWND_NOTOPMOST])
        self.assertEqual(state["on_top"], set())

    def test_window_that_does_not_come_forward_goes_back_beneath_its_cover(self):
        back_beneath = [None, backend.HWND_TOPMOST, backend.HWND_NOTOPMOST, 456]
        # A credential prompt in front: Windows drops the click.
        instance, state = self.covered(click_takes_foreground=False)
        with patch.object(backend.time, "sleep"):
            instance._caption_focus(123)
        self.assertEqual(state["clicked_while_on_top"], [True])
        self.assertEqual(state["placed_after"], back_beneath)
        self.assertEqual(state["on_top"], set())

        # Something else still covers the caption: no input goes anywhere.
        instance, state = self.covered(stays_covered=True)
        instance._send = lambda event: self.fail("A covered caption received native input")
        with patch.object(backend.time, "sleep"):
            instance._caption_focus(123)
        self.assertEqual(state["placed_after"], back_beneath)

    def test_always_on_top_windows_keep_their_place(self):
        # 456 is a system prompt's dim layer or a window a person pinned; 123 may be pinned too.
        for on_top in ({456}, {123, 456}):
            instance, state = self.covered(on_top=on_top, stays_covered=True)
            instance._send = lambda event: self.fail("A covered caption received native input")
            with patch.object(backend.time, "sleep"):
                instance._caption_focus(123)
            self.assertEqual(state["placed_after"], [None])
            self.assertEqual(state["on_top"], on_top)


class PointerProtocolTests(unittest.TestCase):
    def fixture(self):
        instance = object.__new__(backend.WindowsBackend)
        instance._input_lock = threading.RLock()
        instance._held_keys = []
        instance._held_buttons = set()
        instance.u = SimpleNamespace(GetAsyncKeyState=lambda key: 0)
        instance._geometry = lambda hwnd: {"x": 10, "y": 20, "width": 500, "height": 500}
        instance._point = lambda hwnd, point: (point["x"], point["y"])
        instance._check = lambda hwnd=None: None
        events = []
        instance._move = lambda hwnd, x, y: events.append(("move", x, y))
        instance._button = lambda name, up=False: events.append(("button", name, up))
        instance._key_event = lambda key, up=False, scan=0: events.append(("key", key, up))
        instance._send = lambda event: events.append(("wheel", event.mi.mouseData, event.mi.dwFlags))
        return instance, events

    def test_modified_double_click_releases_owned_modifier_and_each_button(self):
        instance, events = self.fixture()
        instance._pointer_action(10, "click", {"x": 20, "y": 30, "count": 2, "modifiers": ["Control"]})
        self.assertEqual(events[0], ("key", 0x11, False))
        self.assertEqual(
            [e for e in events if e[0] == "button"], [("button", "left", False), ("button", "left", True)] * 2
        )
        self.assertEqual(events[-1], ("key", 0x11, True))
        self.assertFalse(instance._held_keys or instance._held_buttons)

    def test_drag_visits_intermediate_point_and_releases_after_interruption(self):
        instance, events = self.fixture()
        with patch.object(backend.time, "sleep"):
            instance._pointer_action(
                10,
                "drag",
                {
                    "path": [{"x": 10, "y": 10}, {"x": 50, "y": 80}, {"x": 100, "y": 10}],
                    "modifiers": ["Shift"],
                },
            )
        self.assertIn(("move", 50, 80), events)
        self.assertIn(("move", 100, 10), events)
        self.assertFalse(instance._held_keys or instance._held_buttons)
        instance._move = lambda *args: (_ for _ in ()).throw(backend.WindowsBackendError("interrupted"))
        with self.assertRaisesRegex(backend.WindowsBackendError, "interrupted"):
            instance._pointer_action(10, "click", {"x": 20, "y": 30, "modifiers": ["Control"]})
        self.assertFalse(instance._held_keys or instance._held_buttons)

    def test_wheel_units_are_not_pixel_approximations(self):
        instance, events = self.fixture()
        with self.assertRaisesRegex(ValueError, "not pixels"):
            instance._pointer_action(
                10, "scroll", {"unit": "pixels", "delta_y": 12, "origin": {"x": 10, "y": 10}}
            )
        self.assertEqual(events, [])
        instance._pointer_action(
            10,
            "scroll",
            {"unit": "wheel_clicks", "direction": "down", "amount": 2, "origin": {"x": 10, "y": 10}},
        )
        self.assertEqual(events[-1], ("wheel", (-240) & 0xFFFFFFFF, 0x800))


if __name__ == "__main__":
    unittest.main()


def test_clipboard_write_returns_the_sequence_a_later_write_can_be_bound_to():
    instance = object.__new__(backend.WindowsBackend)
    clipboard = {"sequence": 40, "owner": None, "text": None}

    def close():
        # Windows adds the other text formats here, after the write has been accepted.
        clipboard["sequence"] += 3
        if clipboard.pop("taken_by", None):
            clipboard.update(sequence=clipboard["sequence"] + 2, owner=999)
        return True

    def empty():
        clipboard.update(sequence=clipboard["sequence"] + 1, owner=42)
        return True

    def set_data(format_id, handle):
        clipboard["sequence"] += 1
        return handle

    instance.u = SimpleNamespace(
        OpenClipboard=lambda hwnd: True,
        CloseClipboard=close,
        EmptyClipboard=empty,
        SetClipboardData=set_data,
        GetClipboardSequenceNumber=lambda: clipboard["sequence"],
        GetClipboardOwner=lambda: clipboard["owner"],
    )
    instance.k = SimpleNamespace(
        GlobalAlloc=lambda flags, size: 7, GlobalLock=lambda handle: 1, GlobalUnlock=lambda handle: True
    )
    with patch.object(backend.C, "memmove"):
        first = instance._clipboard(42, "clipboard.write", {"text": "fixture"})
        assert first["sequence"] == clipboard["sequence"] == 45
        restored = instance._clipboard(
            42, "clipboard.write", {"text": "original", "expected_sequence": first["sequence"]}
        )
        assert restored["status"] == "delivered"

        # Another app copies as this write closes: its copy is never the one a later write is bound to.
        clipboard["taken_by"] = "another app"
        raced = instance._clipboard(42, "clipboard.write", {"text": "fixture"})
        assert raced["sequence"] != clipboard["sequence"]
        with pytest.raises(backend.WindowsBackendError, match="newer contents were preserved"):
            instance._clipboard(42, "clipboard.write", {"text": "original", "expected_sequence": raced["sequence"]})


def test_foreground_uses_exact_current_hwnd_and_rejects_change():
    instance = object.__new__(backend.WindowsBackend)
    current = iter([42, 42, 42, 99])
    instance.u = SimpleNamespace(GetForegroundWindow=lambda: next(current), IsWindow=lambda hwnd: hwnd == 42)
    instance._window = lambda hwnd: {"hwnd": hwnd, "id": "exact-window"}
    checked = []
    instance._resolve = lambda target: checked.append(target)
    result = instance.foreground()
    assert result["available"] and result["target"]["hwnd"] == 42
    assert instance.foreground()["available"] is False
    assert len(checked) == 1


def test_refused_foreground_names_the_app_that_holds_it_without_its_title():
    instance = object.__new__(backend.WindowsBackend)
    instance._check = lambda hwnd=None: None
    instance._owns_foreground = lambda hwnd: False
    instance._caption_focus = lambda hwnd: None
    instance.u = SimpleNamespace(
        IsWindowEnabled=lambda hwnd: True,
        IsIconic=lambda hwnd: False,
        SetForegroundWindow=lambda hwnd: False,
        GetForegroundWindow=lambda: 77,
    )
    instance._window = lambda hwnd: {
        "hwnd": hwnd,
        "app": "PickerHost.exe",
        "class": "Shell_SystemDialogProxy",
        "title": "Private title",
    }
    with patch.object(backend.time, "sleep"), pytest.raises(backend.WindowsBackendError) as refused:
        instance._foreground(42)
    message = str(refused.value)
    assert "native input was not delivered" in message
    assert "PickerHost.exe holds the foreground (window class Shell_SystemDialogProxy)" in message
    assert "could not be brought forward through a click on its own title bar" in message
    assert "If a system prompt is in front, a person has to answer it" in message
    assert "move the window clear of an always-on-top window" in message
    assert "Private title" not in message

    instance.u.GetForegroundWindow = lambda: 0
    with patch.object(backend.time, "sleep"), pytest.raises(backend.WindowsBackendError) as refused:
        instance._foreground(42)
    assert "No window holds the foreground. The window could not be brought forward" in str(refused.value)

