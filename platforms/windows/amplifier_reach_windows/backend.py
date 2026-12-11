"""Window-bound Win32 input/capture and Windows UI Automation.

The companion must run in the signed-in interactive Windows session. All native
input uses SendInput, checks the bound HWND before each event, and reports its
foreground requirement. Semantic UIA actions use the OS's .NET accessibility
assemblies through a small native helper, without third-party Python dependencies.
"""

from __future__ import annotations

import base64
import ctypes as C
import json
import math
import os
import struct
import subprocess
import threading
import time
import zlib
from ctypes import wintypes as W
from datetime import UTC, datetime
from pathlib import Path


class WindowsBackendError(RuntimeError):
    """A concrete native failure, including possible partial input delivery."""


class ActivityInterrupted(WindowsBackendError):
    code = "activity_interrupted"


ULONG_PTR = C.c_size_t
LRESULT = C.c_ssize_t
INPUT_TAG = 0x52454143
HWND_TOPMOST, HWND_NOTOPMOST = -1, -2


class MOUSEINPUT(C.Structure):
    _fields_ = [
        ("dx", W.LONG),
        ("dy", W.LONG),
        ("mouseData", W.DWORD),
        ("dwFlags", W.DWORD),
        ("time", W.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(C.Structure):
    _fields_ = [
        ("wVk", W.WORD),
        ("wScan", W.WORD),
        ("dwFlags", W.DWORD),
        ("time", W.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(C.Structure):
    _fields_ = [("uMsg", W.DWORD), ("wParamL", W.WORD), ("wParamH", W.WORD)]


class INPUTUNION(C.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(C.Structure):
    _anonymous_ = ("value",)
    _fields_ = [("type", W.DWORD), ("value", INPUTUNION)]


class KBDHOOK(C.Structure):
    _fields_ = [
        ("vkCode", W.DWORD),
        ("scanCode", W.DWORD),
        ("flags", W.DWORD),
        ("time", W.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class MOUSEHOOK(C.Structure):
    _fields_ = [
        ("pt", W.POINT),
        ("mouseData", W.DWORD),
        ("flags", W.DWORD),
        ("time", W.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class LASTINPUTINFO(C.Structure):
    _fields_ = [("cbSize", W.UINT), ("dwTime", W.DWORD)]


class BITMAPINFOHEADER(C.Structure):
    _fields_ = [
        ("biSize", W.DWORD),
        ("biWidth", W.LONG),
        ("biHeight", W.LONG),
        ("biPlanes", W.WORD),
        ("biBitCount", W.WORD),
        ("biCompression", W.DWORD),
        ("biSizeImage", W.DWORD),
        ("biXPelsPerMeter", W.LONG),
        ("biYPelsPerMeter", W.LONG),
        ("biClrUsed", W.DWORD),
        ("biClrImportant", W.DWORD),
    ]


KEYS = {
    "ctrl": 0x11,
    "control": 0x11,
    "shift": 0x10,
    "alt": 0x12,
    "win": 0x5B,
    "meta": 0x5B,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 9,
    "escape": 0x1B,
    "esc": 0x1B,
    "backspace": 8,
    "delete": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "left": 0x25,
    "arrowleft": 0x25,
    "arrowup": 0x26,
    "arrowright": 0x27,
    "arrowdown": 0x28,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "space": 0x20,
    "plus": 0xBB,
    "equal": 0xBB,
    "=": 0xBB,
    "minus": 0xBD,
    "-": 0xBD,
    **{f"f{i}": 0x6F + i for i in range(1, 25)},
}
EXTENDED_KEYS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B}


def key_codes(keys: str | list[str]) -> list[int]:
    """Resolve a chord; use 'plus' or 'equal' for the +/= key."""
    names = keys.split("+") if isinstance(keys, str) else keys
    if not names or len(names) > 12:
        raise ValueError("keys must be a nonempty chord of at most 12 keys")
    result = []
    for name in names:
        key = str(name).strip().lower()
        if key in KEYS:
            result.append(KEYS[key])
        elif len(key) == 1 and key.isascii() and key.isalnum():
            result.append(ord(key.upper()))
        else:
            raise ValueError(f"Unsupported native key {name!r}; use named keys, letters or digits")
    return result


def _png(width: int, height: int, bgra: bytes) -> bytes:
    """Encode a top-down GDI BGRA bitmap as opaque RGB PNG using stdlib only."""
    if width <= 0 or height <= 0 or len(bgra) != width * height * 4:
        raise ValueError("Invalid screenshot geometry or pixel buffer")
    rgb = bytearray(width * height * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = bgra[2::4], bgra[1::4], bgra[0::4]
    stride = width * 3
    rows = b"".join(b"\0" + rgb[y * stride : (y + 1) * stride] for y in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def interactive(session: dict) -> bool:
    """Whether native input and capture reach a person's signed-in, unlocked desktop.

    A locked workstation, a UAC prompt or a screen saver moves input to another
    desktop this process cannot open; a service has no interactive window station.
    """
    return (session.get("window_station") or "").lower() == "winsta0" and (
        session.get("input_desktop") or ""
    ).lower() == "default"


class WindowsBackend:
    def __init__(self, state_dir: Path | None = None):
        if os.name != "nt":
            raise WindowsBackendError(
                "WindowsBackend requires native Windows Python in the signed-in desktop session"
            )
        self.state_dir = Path(state_dir) if state_dir else None
        self.u = C.WinDLL("user32", use_last_error=True)
        self.k = C.WinDLL("kernel32", use_last_error=True)
        self.g = C.WinDLL("gdi32", use_last_error=True)
        self._bind()
        try:
            self.u.SetProcessDpiAwarenessContext(C.c_void_p(-4))
        except AttributeError:
            self.u.SetProcessDPIAware()
        self._cancel = threading.Event()
        self._interrupted = threading.Event()
        self._held_keys: list[tuple[int, int]] = []
        self._held_buttons: set[str] = set()
        self._action_lock = threading.RLock()
        self._input_lock = threading.RLock()
        self._active_hwnd = None
        self._active_scope = None
        self._last_global = time.monotonic() - self._system_idle()
        self._initial_activity = self._last_global
        self._last_app: dict[int, float] = {}
        initial_pid = self._pid(self.u.GetForegroundWindow())
        self._external_held: dict[int, int] = {
            key: initial_pid
            for key in range(1, 255)
            if key not in (0x10, 0x11, 0x12) and self.u.GetAsyncKeyState(key) & 0x8000
        }
        self._hook_ready = threading.Event()
        self._hook_error = None
        self._hook_thread_id = None
        self._hook_thread = threading.Thread(
            target=self._watch_input, daemon=True, name="amplifier-reach-windows-input"
        )
        self._hook_thread.start()
        if not self._hook_ready.wait(3) or self._hook_error:
            raise WindowsBackendError(
                f"Could not monitor Windows input: {self._hook_error or 'hook startup timeout'}"
            )

    def _bind(self):
        def sig(dll, name, result, args):
            fn = getattr(dll, name)
            fn.restype, fn.argtypes = result, args

        sig(self.u, "GetForegroundWindow", W.HWND, [])
        sig(self.u, "GetAsyncKeyState", C.c_short, [C.c_int])
        sig(self.u, "GetWindowThreadProcessId", W.DWORD, [W.HWND, C.POINTER(W.DWORD)])
        sig(self.u, "GetAncestor", W.HWND, [W.HWND, W.UINT])
        sig(self.u, "IsWindow", W.BOOL, [W.HWND])
        sig(self.u, "IsWindowVisible", W.BOOL, [W.HWND])
        sig(self.u, "IsWindowEnabled", W.BOOL, [W.HWND])
        sig(self.u, "IsIconic", W.BOOL, [W.HWND])
        sig(self.u, "GetWindowTextLengthW", C.c_int, [W.HWND])
        sig(self.u, "GetWindowTextW", C.c_int, [W.HWND, W.LPWSTR, C.c_int])
        sig(self.u, "GetClassNameW", C.c_int, [W.HWND, W.LPWSTR, C.c_int])
        sig(self.u, "GetWindowRect", W.BOOL, [W.HWND, C.POINTER(W.RECT)])
        sig(self.u, "GetClientRect", W.BOOL, [W.HWND, C.POINTER(W.RECT)])
        sig(self.u, "ClientToScreen", W.BOOL, [W.HWND, C.POINTER(W.POINT)])
        sig(self.u, "SetForegroundWindow", W.BOOL, [W.HWND])
        sig(self.u, "SetWindowPos", W.BOOL, [W.HWND, W.HWND, C.c_int, C.c_int, C.c_int, C.c_int, W.UINT])
        sig(self.u, "GetWindowLongPtrW", C.c_ssize_t, [W.HWND, C.c_int])
        sig(
            self.u,
            "SendMessageTimeoutW",
            W.LPARAM,
            [W.HWND, W.UINT, W.WPARAM, W.LPARAM, W.UINT, W.UINT, C.POINTER(C.c_size_t)],
        )
        sig(self.u, "ShowWindow", W.BOOL, [W.HWND, C.c_int])
        sig(self.u, "WindowFromPoint", W.HWND, [W.POINT])
        sig(self.u, "MonitorFromPoint", W.HANDLE, [W.POINT, W.DWORD])
        sig(self.u, "GetDC", W.HDC, [W.HWND])
        sig(self.u, "ReleaseDC", C.c_int, [W.HWND, W.HDC])
        sig(self.u, "PrintWindow", W.BOOL, [W.HWND, W.HDC, W.UINT])
        sig(self.u, "SendInput", W.UINT, [W.UINT, C.POINTER(INPUT), C.c_int])
        sig(self.u, "MapVirtualKeyW", W.UINT, [W.UINT, W.UINT])
        sig(self.u, "GetProcessWindowStation", W.HANDLE, [])
        sig(self.u, "OpenInputDesktop", W.HANDLE, [W.DWORD, W.BOOL, W.DWORD])
        sig(self.u, "CloseDesktop", W.BOOL, [W.HANDLE])
        sig(
            self.u,
            "GetUserObjectInformationW",
            W.BOOL,
            [W.HANDLE, C.c_int, C.c_void_p, W.DWORD, C.POINTER(W.DWORD)],
        )
        sig(self.u, "CallNextHookEx", LRESULT, [W.HHOOK, C.c_int, W.WPARAM, W.LPARAM])
        sig(self.u, "SetWindowsHookExW", W.HHOOK, [C.c_int, C.c_void_p, W.HINSTANCE, W.DWORD])
        sig(self.u, "UnhookWindowsHookEx", W.BOOL, [W.HHOOK])
        sig(self.u, "PostThreadMessageW", W.BOOL, [W.DWORD, W.UINT, W.WPARAM, W.LPARAM])
        sig(self.k, "GetModuleHandleW", W.HMODULE, [W.LPCWSTR])
        sig(self.k, "GetTickCount64", C.c_ulonglong, [])
        sig(self.k, "OpenProcess", W.HANDLE, [W.DWORD, W.BOOL, W.DWORD])
        sig(self.k, "CloseHandle", W.BOOL, [W.HANDLE])
        sig(self.k, "QueryFullProcessImageNameW", W.BOOL, [W.HANDLE, W.DWORD, W.LPWSTR, C.POINTER(W.DWORD)])
        sig(self.k, "GetProcessTimes", W.BOOL, [W.HANDLE] + [C.POINTER(W.FILETIME)] * 4)
        sig(self.g, "CreateCompatibleDC", W.HDC, [W.HDC])
        sig(self.g, "CreateCompatibleBitmap", W.HBITMAP, [W.HDC, C.c_int, C.c_int])
        sig(self.g, "SelectObject", W.HANDLE, [W.HDC, W.HANDLE])
        sig(self.g, "DeleteObject", W.BOOL, [W.HANDLE])
        sig(self.g, "DeleteDC", W.BOOL, [W.HDC])
        sig(self.g, "GetDIBits", C.c_int, [W.HDC, W.HBITMAP, W.UINT, W.UINT, C.c_void_p, C.c_void_p, W.UINT])
        sig(self.u, "OpenClipboard", W.BOOL, [W.HWND])
        sig(self.u, "GetClipboardOwner", W.HWND, [])
        sig(self.u, "GetClipboardData", W.HANDLE, [W.UINT])
        sig(self.u, "SetClipboardData", W.HANDLE, [W.UINT, W.HANDLE])
        sig(self.k, "GlobalAlloc", W.HGLOBAL, [W.UINT, C.c_size_t])
        sig(self.k, "GlobalLock", C.c_void_p, [W.HGLOBAL])
        sig(self.k, "GlobalUnlock", W.BOOL, [W.HGLOBAL])
        sig(self.k, "GlobalFree", W.HGLOBAL, [W.HGLOBAL])

    @property
    def edge_setup(self):
        """How Edge's setup controls are recognised here; used by amplifier_reach.edge_setup."""
        from . import edge_setup

        return edge_setup

    def set_cancel_event(self, event: threading.Event):
        self._cancel = event

    def _pid(self, hwnd):
        pid = W.DWORD()
        self.u.GetWindowThreadProcessId(hwnd, C.byref(pid))
        return pid.value

    def _process(self, pid):
        handle = self.k.OpenProcess(0x1000, False, pid)
        if not handle:
            return {"app": "", "process_started": None}
        try:
            path = C.create_unicode_buffer(32768)
            size = W.DWORD(len(path))
            self.k.QueryFullProcessImageNameW(handle, 0, path, C.byref(size))
            times = [W.FILETIME() for _ in range(4)]
            ok = self.k.GetProcessTimes(handle, *[C.byref(t) for t in times])
            return {
                "app": Path(path.value).name,
                "process_started": ((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime) if ok else None,
            }
        finally:
            self.k.CloseHandle(handle)

    def _window(self, hwnd):
        title = C.create_unicode_buffer(self.u.GetWindowTextLengthW(hwnd) + 1)
        self.u.GetWindowTextW(hwnd, title, len(title))
        cls = C.create_unicode_buffer(256)
        self.u.GetClassNameW(hwnd, cls, len(cls))
        pid = self._pid(hwnd)
        return {
            "id": f"hwnd:{hwnd:x}",
            "kind": "window",
            "hwnd": hwnd,
            "title": title.value,
            "class": cls.value,
            "pid": pid,
            **self._process(pid),
        }

    def _resolve(self, target):
        raw = target.get("hwnd", target.get("window_id", target.get("id")))
        try:
            hwnd = int(str(raw).split(":", 1)[1], 16) if str(raw).startswith("hwnd:") else int(raw)
        except (ValueError, TypeError):
            raise WindowsBackendError(
                "Select a Windows window from targets(); a bound HWND is required"
            ) from None
        if not self.u.IsWindow(hwnd):
            raise WindowsBackendError(
                "The selected Windows window no longer exists; observe and select its replacement"
            )
        current = self._window(hwnd)
        for key in ("pid", "process_started", "class"):
            if target.get(key) is not None and current.get(key) != target[key]:
                raise WindowsBackendError(
                    "Stale Windows target: the HWND now belongs to a different process/window"
                )
        return hwnd

    def _session(self):
        """Name the window station and input desktop this process can actually reach."""

        def name(handle):
            if not handle:
                return None
            needed = W.DWORD()
            self.u.GetUserObjectInformationW(handle, 2, None, 0, C.byref(needed))  # UOI_NAME
            buffer = C.create_unicode_buffer(needed.value // 2 + 1)
            if not self.u.GetUserObjectInformationW(
                handle, 2, buffer, C.sizeof(buffer), C.byref(needed)
            ):
                return None
            return buffer.value

        desktop = self.u.OpenInputDesktop(0, False, 0x0001)  # DESKTOP_READOBJECTS
        try:
            return {
                "window_station": name(self.u.GetProcessWindowStation()),
                "input_desktop": name(desktop),
            }
        finally:
            if desktop:
                self.u.CloseDesktop(desktop)

    def capabilities(self):
        session = self._session()
        return {
            "platform": "windows",
            "native": True,
            "ready": interactive(session),
            "session": session,
            "requires_wsl": False,
            "targets": ["window"],
            "observation": ["uia", "window", "screenshot"],
            "actions": [
                "key",
                "type",
                "click",
                "hover",
                "move",
                "scroll",
                "drag",
                "focus",
                "ui.invoke",
                "ui.set_value",
                "ui.select",
                "ui.toggle",
                "ui.expand",
                "ui.collapse",
                "ui.focus",
                "clipboard.read",
                "clipboard.write",
            ],
            "input_features": {
                "click_count": True,
                "key_repeat": True,
                "modifiers": True,
                "drag_path": True,
                "scroll_origin": True,
                "scroll_units": ["wheel_clicks", "wheel_delta"],
                "hover": True,
            },
            "background": {
                "ui.set_value": "background=true: UIA2 ValuePattern with automatic focus disabled; app-dependent",
                "native_input": False,
            },
            "input_scope": "desktop for native input; target for UIA set_value",
            "activity": "native keyboard/mouse hooks; own synthetic events excluded",
            "limitations": [
                "Requires the signed-in interactive Windows desktop",
                "Elevated/secure desktops may reject input",
                "Some apps do not render through PrintWindow",
            ],
        }

    def targets(self):
        result = []
        callback = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)

        @callback
        def visit(hwnd, _):
            if self.u.IsWindowVisible(hwnd) and self.u.GetWindowTextLengthW(hwnd):
                result.append(self._window(hwnd))
            return True

        self.u.EnumWindows(visit, 0)
        return result

    def foreground(self):
        hwnd = self.u.GetForegroundWindow()
        if not hwnd or not self.u.IsWindow(hwnd):
            return {"available": False, "reason": "No accessible foreground window in this Windows session."}
        try:
            target = self._window(hwnd)
            if self.u.GetForegroundWindow() != hwnd:
                return {"available": False, "reason": "Foreground changed during observation. Observe again."}
            self._resolve(target)
            return {"available": True, "target": target, "route": "win32.GetForegroundWindow"}
        except WindowsBackendError as error:
            return {"available": False, "reason": str(error)}

    def _geometry(self, hwnd):
        rect = W.RECT()
        if not self.u.GetWindowRect(hwnd, C.byref(rect)):
            raise WindowsBackendError("Could not read the selected window's bounds")
        return {
            "x": rect.left,
            "y": rect.top,
            "width": rect.right - rect.left,
            "height": rect.bottom - rect.top,
            "coordinate_space": "physical_screen_pixels",
        }

    def observe(self, target: dict, screenshot: bool = True):
        hwnd = self._resolve(target)
        geometry = self._geometry(hwnd)
        result = {
            "target": self._window(hwnd),
            "geometry": geometry,
            "captured_at": datetime.now(UTC).isoformat(),
            "foreground": self.u.GetForegroundWindow() == hwnd,
            "route": "win32+uia",
        }
        try:
            result["accessibility"] = self._uia(hwnd, "observe", {})
        except WindowsBackendError as exc:
            result["accessibility"] = {"available": False, "error": str(exc)}
        if screenshot:
            result["screenshot"] = self._capture(hwnd, geometry)
        self._resolve(target)
        return result

    def _capture(self, hwnd, geometry):
        if self.u.IsIconic(hwnd):
            raise WindowsBackendError(
                "The selected window is minimized; restore it before requesting a screenshot"
            )
        width, height = geometry["width"], geometry["height"]
        if width <= 0 or height <= 0 or width * height > 40_000_000:
            raise WindowsBackendError("The selected window has unsupported screenshot dimensions")
        dc = self.u.GetDC(hwnd)
        mem = self.g.CreateCompatibleDC(dc)
        bitmap = self.g.CreateCompatibleBitmap(dc, width, height)
        old = self.g.SelectObject(mem, bitmap)
        try:
            if not self.u.PrintWindow(hwnd, mem, 2):
                raise WindowsBackendError(
                    "This application did not provide a window capture; no unrelated screen capture was substituted"
                )
            self.g.SelectObject(mem, old)
            old = None
            header = BITMAPINFOHEADER(C.sizeof(BITMAPINFOHEADER), width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
            pixels = C.create_string_buffer(width * height * 4)
            if self.g.GetDIBits(mem, bitmap, 0, height, pixels, C.byref(header), 0) != height:
                raise WindowsBackendError("Windows did not return the complete screenshot bitmap")
            return {
                "mime_type": "image/png",
                "base64": base64.b64encode(_png(width, height, pixels.raw)).decode("ascii"),
                "width": width,
                "height": height,
                "origin": {"x": geometry["x"], "y": geometry["y"]},
                "scale": 1,
                "route": "win32.PrintWindow",
                "content_verified": False,
            }
        finally:
            if old:
                self.g.SelectObject(mem, old)
            self.g.DeleteObject(bitmap)
            self.g.DeleteDC(mem)
            self.u.ReleaseDC(hwnd, dc)

    def _system_idle(self):
        info = LASTINPUTINFO(C.sizeof(LASTINPUTINFO), 0)
        if not self.u.GetLastInputInfo(C.byref(info)):
            return 0.0
        return ((self.k.GetTickCount64() & 0xFFFFFFFF) - info.dwTime) % (1 << 32) / 1000

    def _watch_input(self):
        callback = C.WINFUNCTYPE(LRESULT, C.c_int, W.WPARAM, W.LPARAM)

        def record(hwnd, kind, flags, extra):
            now = time.monotonic()
            self._last_external_input = {
                "kind": kind,
                "injected": bool(flags & (16 if kind == "keyboard" else 1)),
                "extra_info": int(extra),
            }
            self._last_global = now
            pid = self._pid(hwnd) if hwnd else 0
            self._last_app[pid] = now
            if self._active_scope == "desktop" or (
                self._active_scope == "target" and pid == self._pid(self._active_hwnd)
            ):
                self._interrupted.set()

        @callback
        def keyboard(code, wparam, lparam):
            if code >= 0:
                event = C.cast(lparam, C.POINTER(KBDHOOK)).contents
                if event.dwExtraInfo != INPUT_TAG:
                    self._track_external_hold(
                        int(event.vkCode), int(wparam) in (0x100, 0x104), self.u.GetForegroundWindow()
                    )
                    record(self.u.GetForegroundWindow(), "keyboard", event.flags, event.dwExtraInfo)
            return self.u.CallNextHookEx(None, code, wparam, lparam)

        @callback
        def mouse(code, wparam, lparam):
            if code >= 0:
                event = C.cast(lparam, C.POINTER(MOUSEHOOK)).contents
                if event.dwExtraInfo != INPUT_TAG:
                    message = int(wparam)
                    buttons = {
                        0x201: (1, True),
                        0x202: (1, False),
                        0x204: (2, True),
                        0x205: (2, False),
                        0x207: (4, True),
                        0x208: (4, False),
                    }
                    if message in buttons:
                        key, down = buttons[message]
                        self._track_external_hold(key, down, self.u.WindowFromPoint(event.pt))
                    elif message in (0x20B, 0x20C):
                        key = 5 if event.mouseData >> 16 == 1 else 6
                        self._track_external_hold(key, message == 0x20B, self.u.WindowFromPoint(event.pt))
                    record(self.u.WindowFromPoint(event.pt), "mouse", event.flags, event.dwExtraInfo)
            return self.u.CallNextHookEx(None, code, wparam, lparam)

        hooks = []
        try:
            self._hook_thread_id = self.k.GetCurrentThreadId()
            for hook_id, fn in ((13, keyboard), (14, mouse)):
                hook = self.u.SetWindowsHookExW(hook_id, fn, self.k.GetModuleHandleW(None), 0)
                if not hook:
                    raise C.WinError(C.get_last_error())
                hooks.append(hook)
            self._hook_ready.set()
            msg = W.MSG()
            while self.u.GetMessageW(C.byref(msg), None, 0, 0) > 0:
                self.u.TranslateMessage(C.byref(msg))
                self.u.DispatchMessageW(C.byref(msg))
        except Exception as exc:  # noqa: BLE001 - surface thread startup failures to the caller.
            self._hook_error = str(exc)
            self._hook_ready.set()
        finally:
            for hook in hooks:
                self.u.UnhookWindowsHookEx(hook)

    def _track_external_hold(self, key, down, hwnd):
        if down:
            self._external_held[key] = self._pid(hwnd) if hwnd else 0
        else:
            self._external_held.pop(key, None)

    def _held_conflicts(self, hwnd, scope):
        held = self._external_held.copy()
        return bool(held) if scope == "desktop" else self._pid(hwnd) in held.values()

    def physical_activity(self, target=None):
        """Read the desktop sensor without selecting/focusing a window."""
        available = not self._hook_error and self._hook_thread.is_alive()
        return {
            "available": bool(available),
            "idle_seconds": 0.0
            if self._external_held or not available
            else max(0.0, time.monotonic() - self._last_global),
            "source": "win32_input_hooks",
            "activity_marker": self._last_global if available else None,
            "held_input": bool(self._external_held),
            "own_input_excluded": True,
        }

    def activity(self, target):
        hwnd = self._resolve(target)
        # Global idle is conservative for native foreground operations. Structured
        # background operations can request target scope without broad reservations.
        return {
            "idle_seconds": 0.0 if self._external_held else max(0.0, time.monotonic() - self._last_global),
            "scope": "desktop",
            "target_idle_seconds": 0.0
            if self._held_conflicts(hwnd, "target")
            else max(0.0, time.monotonic() - self._last_app.get(self._pid(hwnd), self._initial_activity)),
            "source": "win32_input_hooks",
            "own_input_excluded": True,
            "last_external_input": getattr(self, "_last_external_input", None),
            "held_external_input_count": len(self._external_held),
        }

    def input_scope(self, target, action, params):
        if action in ("clipboard.read",):
            return "none"
        return "target" if action == "ui.set_value" and params.get("background") else "desktop"

    def _check(self, hwnd=None):
        if self._cancel.is_set():
            raise WindowsBackendError(
                "Windows input stopped by cancellation; prior delivered events may have taken effect"
            )
        if self._interrupted.is_set():
            raise ActivityInterrupted(
                "Windows input yielded to human activity; observe again after idle before continuing"
            )
        if self._active_scope not in (None, "none") and self._held_conflicts(
            self._active_hwnd, self._active_scope
        ):
            raise ActivityInterrupted(
                "Windows input yielded to held human activity; wait for keys and buttons to be released before retrying"
            )
        if hwnd and not self.u.IsWindowEnabled(hwnd):
            raise WindowsBackendError(
                "The selected window is disabled by a modal dialog; observe and select that dialog explicitly"
            )
        if hwnd and (not self.u.IsWindow(hwnd) or not self._owns_foreground(hwnd)):
            foreground = self.u.GetForegroundWindow()
            raise WindowsBackendError(
                f"The selected window lost foreground; input yielded without choosing another target (selected={hwnd}, foreground={foreground}, foreground_owner={self.u.GetAncestor(foreground, 3)})"
            )

    def _owns_foreground(self, hwnd):
        foreground = self.u.GetForegroundWindow()
        # Native menus/zoom bubbles owned by this exact window remain its UI.
        # Another window in the same browser process does not satisfy this test.
        return foreground == hwnd or self.u.GetAncestor(foreground, 3) == hwnd

    def _foreground(self, hwnd):
        self._check()
        if not self.u.IsWindowEnabled(hwnd):
            raise WindowsBackendError(
                "The selected window is disabled by a modal dialog; select that dialog explicitly"
            )
        if self.u.IsIconic(hwnd):
            self.u.ShowWindow(hwnd, 9)
        if not self._owns_foreground(hwnd):
            self.u.SetForegroundWindow(hwnd)
            time.sleep(0.05)
        if not self._owns_foreground(hwnd):
            self._caption_focus(hwnd)
            time.sleep(0.05)
        if not self._owns_foreground(hwnd):
            raise WindowsBackendError(
                "Windows did not allow the selected window to become foreground; native input was not delivered. "
                + self._foreground_holder()
            )
        self._check(hwnd)

    def _foreground_holder(self):
        """Say which app kept the foreground and what can change that."""
        remedy = (
            "The window could not be brought forward through a click on its own title bar. "
            "If a system prompt is in front, a person has to answer it: such a prompt can dim its "
            "whole display or stop all sent input. Otherwise move the window clear of an always-on-top window."
        )
        holder = self.u.GetForegroundWindow()
        if not holder:
            return "No window holds the foreground. " + remedy
        try:
            window = self._window(holder)
        except (OSError, WindowsBackendError):
            return "Another window holds the foreground. " + remedy
        # The title can be a person's content; the app and window class are enough.
        return (
            f"{window.get('app') or 'Another app'} holds the foreground "
            f"(window class {window.get('class') or 'unknown'}). " + remedy
        )

    def _caption_focus(self, hwnd):
        """Activate by clicking a verified caption, never another app's input."""
        self._check()
        self.u.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x13)
        time.sleep(0.1)
        self._caption_diagnostic = {"target": hwnd, "before": self.u.GetForegroundWindow(), "candidates": []}
        if self._caption_click(hwnd):
            return
        cover = next(
            (c["root"] for c in self._caption_diagnostic["candidates"] if c.get("root") not in (None, 0, hwnd)),
            None,
        )
        # Nothing rises above an always-on-top window or a system prompt's dim layer.
        if not cover or any(self.u.GetWindowLongPtrW(window, -20) & 0x8 for window in (hwnd, cover)):
            return
        # Windows keeps a background app's window beneath the one in use. Always-on-top
        # needs no foreground right, so the selected window is held there for this one click.
        self._caption_diagnostic["raised"] = True
        self.u.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, 0x13)
        try:
            time.sleep(0.1)
            if self._caption_click(hwnd):
                for _ in range(10):
                    if self._owns_foreground(hwnd):
                        break
                    time.sleep(0.05)
        finally:
            self.u.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, 0x13)
            if not self._owns_foreground(hwnd):
                # Sent input was refused or a person took over: back beneath the window that covered it.
                self.u.SetWindowPos(hwnd, cover, 0, 0, 0, 0, 0x13)

    def _caption_click(self, hwnd):
        """Click the first caption point that hit testing places on this exact window."""
        geometry = self._geometry(hwnd)
        for dx in (geometry["width"] // 2, 80, geometry["width"] - 160):
            for dy in (12, 20, 28):
                x, y = geometry["x"] + dx, geometry["y"] + dy
                if not (0 <= dx < geometry["width"] and 0 <= dy < geometry["height"]):
                    continue
                # WindowFromPoint can find an off-screen part of a window.
                # Such a point cannot be reached by absolute mouse input;
                # monitor gaps are also outside the physical display surface.
                if not self.u.MonitorFromPoint(W.POINT(x, y), 0):
                    self._caption_diagnostic["candidates"].append(
                        {"x": x, "y": y, "skipped": "outside_monitors"}
                    )
                    continue
                candidate_root = self.u.GetAncestor(self.u.WindowFromPoint(W.POINT(x, y)), 2)
                self._caption_diagnostic["candidates"].append({"x": x, "y": y, "root": candidate_root})
                if candidate_root != hwnd:
                    continue
                hit = C.c_size_t()
                point = ((y & 0xFFFF) << 16) | (x & 0xFFFF)
                if (
                    not self.u.SendMessageTimeoutW(hwnd, 0x84, 0, point, 2, 200, C.byref(hit))
                    or hit.value != 2
                ):
                    continue
                with self._input_lock:
                    self._caption_diagnostic["clicked"] = {"x": x, "y": y}
                    self._check()
                    if not self.u.MonitorFromPoint(W.POINT(x, y), 0):
                        return False
                    if self.u.GetAncestor(self.u.WindowFromPoint(W.POINT(x, y)), 2) != hwnd:
                        return False
                    left, top = self.u.GetSystemMetrics(76), self.u.GetSystemMetrics(77)
                    width, height = self.u.GetSystemMetrics(78), self.u.GetSystemMetrics(79)
                    mx = round((x - left) * 65535 / max(1, width - 1))
                    my = round((y - top) * 65535 / max(1, height - 1))
                    self._send(INPUT(type=0, mi=MOUSEINPUT(mx, my, 0, 0xC001, 0, INPUT_TAG)))
                    self._check()
                    self._held_buttons.add("left")
                    self._button("left")
                    self.release_inputs()
                return True
        return False

    def _send(self, event):
        if self.u.SendInput(1, C.byref(event), C.sizeof(INPUT)) != 1:
            raise WindowsBackendError(
                "Windows rejected native input (desktop access or application elevation may differ); effect is unverified"
            )

    def _key_event(self, vk, up=False, scan=0):
        flags = (2 if up else 0) | (4 if scan else 0) | (1 if vk in EXTENDED_KEYS else 0)
        native_scan = scan if scan else self.u.MapVirtualKeyW(vk, 0)
        self._send(INPUT(type=1, ki=KEYBDINPUT(vk, native_scan, flags, 0, INPUT_TAG)))

    def _chord(self, hwnd, keys):
        for vk in key_codes(keys):
            with self._input_lock:
                self._check(hwnd)
                if self.u.GetAsyncKeyState(vk) & 0x8000:
                    raise WindowsBackendError(
                        "A requested key is already held; wait for input to become idle"
                    )
                self._held_keys.append((vk, 0))
                self._key_event(vk)
            time.sleep(0.03)
        self.release_inputs()

    def _point(self, hwnd, params, prefix=""):
        geometry = self._geometry(hwnd)
        x, y = int(params[f"{prefix}x"]), int(params[f"{prefix}y"])
        space = params.get("coordinate_space", "window")
        if space == "window":
            x += geometry["x"]
            y += geometry["y"]
        elif space != "screen":
            raise ValueError("coordinate_space must be window or screen")
        if not (
            geometry["x"] <= x < geometry["x"] + geometry["width"]
            and geometry["y"] <= y < geometry["y"] + geometry["height"]
        ):
            raise WindowsBackendError("Pointer coordinates lie outside the selected window")
        if not self.u.MonitorFromPoint(W.POINT(x, y), 0):
            raise WindowsBackendError("Pointer coordinate is outside the physical monitors; observe again.")
        hit = self.u.WindowFromPoint(W.POINT(x, y))
        if self.u.GetAncestor(hit, 2) != hwnd:
            raise WindowsBackendError(
                f"The selected window is occluded or outside the visible desktop at ({x}, {y}); hit={hit}, root={self.u.GetAncestor(hit, 2)}, selected={hwnd}"
            )
        return x, y

    def _move(self, hwnd, x, y):
        with self._input_lock:
            self._check(hwnd)
            left, top = self.u.GetSystemMetrics(76), self.u.GetSystemMetrics(77)
            width, height = self.u.GetSystemMetrics(78), self.u.GetSystemMetrics(79)
            dx = round((x - left) * 65535 / max(1, width - 1))
            dy = round((y - top) * 65535 / max(1, height - 1))
            self._send(INPUT(type=0, mi=MOUSEINPUT(dx, dy, 0, 0xC001, 0, INPUT_TAG)))

    def _button(self, name, up=False):
        flags = {
            "left": (2, 4),
            "right": (8, 16),
            "middle": (32, 64),
            "back": (0x80, 0x100),
            "forward": (0x80, 0x100),
        }
        if name not in flags:
            raise ValueError("button must be left, right, middle, back or forward")
        data = 1 if name == "back" else 2 if name == "forward" else 0
        self._send(INPUT(type=0, mi=MOUSEINPUT(0, 0, data, flags[name][up], 0, INPUT_TAG)))

    def release_inputs(self):
        with self._input_lock:
            errors = []
            for vk, scan in reversed(tuple(self._held_keys)):
                try:
                    self._key_event(vk, True, scan)
                except WindowsBackendError as exc:
                    errors.append(str(exc))
                else:
                    self._held_keys.remove((vk, scan))
            for name in tuple(self._held_buttons):
                try:
                    self._button(name, True)
                except WindowsBackendError as exc:
                    errors.append(str(exc))
                else:
                    self._held_buttons.discard(name)
            if errors:
                raise WindowsBackendError("Could not release all held input: " + "; ".join(errors))

    def _pointer_action(self, hwnd, action, params):
        modifiers = params.get("modifiers", [])
        mapping = {"Control": 0x11, "Alt": 0x12, "Shift": 0x10, "Meta": 0x5B}
        if (
            not isinstance(modifiers, list)
            or any(key not in mapping for key in modifiers)
            or len(set(modifiers)) != len(modifiers)
        ):
            raise ValueError("modifiers must be distinct Control, Alt, Shift or Meta names")
        button = params.get("button", "left")
        if button not in {"left", "middle", "right", "back", "forward"}:
            raise ValueError("Unsupported pointer button")
        count = params.get("count", 1)
        if type(count) is not int or not 1 <= count <= 3:
            raise ValueError("count must be 1, 2 or 3")
        geometry = self._geometry(hwnd)
        path = params.get("path")
        if action == "drag":
            if path is None:
                path = [
                    {"x": params.get("x"), "y": params.get("y")},
                    {"x": params.get("to_x"), "y": params.get("to_y")},
                ]
            if not isinstance(path, list) or len(path) < 2:
                raise ValueError("drag needs at least two path points")
        else:
            origin = params.get("origin", params)
            if action == "scroll" and "x" not in origin:
                origin = {"x": geometry["width"] // 2, "y": geometry["height"] // 2}
            path = [origin]
        # Validate the whole path before pressing any key or button.
        points = [
            self._point(hwnd, {**point, "coordinate_space": params.get("coordinate_space", "window")})
            for point in path
        ]
        if action == "scroll":
            unit = params.get("unit", "wheel_delta")
            if unit == "pixels" or "delta_x" in params or "delta_y" in params:
                raise ValueError(
                    "Windows SendInput scroll uses wheel_delta (120 per notch) or wheel_clicks, not pixels. Use those units or a browser pixel-scroll route."
                )
            if unit == "wheel_clicks":
                direction, amount = params.get("direction"), params.get("amount", 1)
                if (
                    direction not in {"up", "down", "left", "right"}
                    or type(amount) not in (int, float)
                    or not math.isfinite(amount)
                    or amount < 0
                ):
                    raise ValueError("wheel_clicks requires direction and a nonnegative finite amount")
                delta = round(amount * 120) * (-1 if direction in {"down", "left"} else 1)
                horizontal = direction in {"left", "right"}
            elif unit == "wheel_delta":
                delta = params.get("delta", params.get("amount", -120))
                if type(delta) is not int:
                    raise ValueError("wheel_delta must be an integer (120 per notch)")
                horizontal = bool(params.get("horizontal", False))
            else:
                raise ValueError("Scroll unit must be wheel_delta or wheel_clicks")

        def check_geometry():
            self._check(hwnd)
            if self._geometry(hwnd) != geometry:
                raise WindowsBackendError("Selected window moved during input; observe again")

        try:
            for name in modifiers:
                with self._input_lock:
                    check_geometry()
                    vk = mapping[name]
                    if self.u.GetAsyncKeyState(vk) & 0x8000:
                        raise WindowsBackendError("A requested modifier is already held; wait for idle")
                    self._held_keys.append((vk, 0))
                    self._key_event(vk)
            self._move(hwnd, *points[0])
            if action == "scroll":
                with self._input_lock:
                    check_geometry()
                    self._send(
                        INPUT(
                            type=0,
                            mi=MOUSEINPUT(
                                0, 0, delta & 0xFFFFFFFF, 0x1000 if horizontal else 0x800, 0, INPUT_TAG
                            ),
                        )
                    )
            elif action in {"click", "drag"}:
                for _ in range(count if action == "click" else 1):
                    with self._input_lock:
                        check_geometry()
                        self._held_buttons.add(button)
                        self._button(button)
                    if action == "drag":
                        for first, last in zip(points, points[1:]):
                            for step in range(1, 21):
                                check_geometry()
                                x, y = (
                                    round(first[0] + (last[0] - first[0]) * step / 20),
                                    round(first[1] + (last[1] - first[1]) * step / 20),
                                )
                                self._point(hwnd, {"x": x, "y": y, "coordinate_space": "screen"})
                                self._move(hwnd, x, y)
                                time.sleep(0.01)
                    with self._input_lock:
                        self._button(button, True)
                        self._held_buttons.discard(button)
        finally:
            self.release_inputs()

    def action(self, target, action, params):
        aliases = {"press": "key", "keys": "key", "type_text": "type", "activate": "focus"}
        action = aliases.get(action, action)
        hwnd = self._resolve(target)
        with self._action_lock:
            self._interrupted.clear()
            self._active_hwnd, self._active_scope = hwnd, self.input_scope(target, action, params)
            try:
                self._check()
                if action.startswith("ui."):
                    if self._active_scope == "desktop":
                        self._foreground(hwnd)
                    return self._uia(hwnd, action, params)
                if action.startswith("clipboard."):
                    return self._clipboard(hwnd, action, params)
                if action not in ("key", "type", "click", "hover", "move", "scroll", "drag", "focus"):
                    raise WindowsBackendError(
                        f"Unsupported Windows action {action!r}; inspect capabilities()"
                    )
                self._foreground(hwnd)
                if action == "key":
                    repeat = params.get("repeat", 1)
                    if type(repeat) is not int or not 1 <= repeat <= 100:
                        raise ValueError("repeat must be an integer from 1 to 100")
                    for _ in range(repeat):
                        self._chord(hwnd, params.get("keys", params.get("key", "")))
                elif action == "type":
                    encoded = str(params["text"]).encode("utf-16-le")
                    for (scan,) in struct.iter_unpack("<H", encoded):
                        with self._input_lock:
                            self._check(hwnd)
                            self._held_keys.append((0, scan))
                            self._key_event(0, scan=scan)
                            self._key_event(0, True, scan)
                            self._held_keys.pop()
                        time.sleep(0.002)
                elif action in ("click", "drag", "hover", "move", "scroll"):
                    self._pointer_action(hwnd, action, params)
                return {
                    "target": self._window(hwnd),
                    "action": action,
                    "route": "win32.SendInput" if action != "focus" else "win32.SetForegroundWindow",
                    "status": "delivered",
                    "effect_verified": False,
                    "input_scope": "desktop",
                }
            finally:
                self._active_scope = self._active_hwnd = None
                self.release_inputs()

    def _uia(self, hwnd, action, params):
        from .build_helpers import uia_helper

        request = json.dumps({"hwnd": hwnd, "action": action, "params": params}, ensure_ascii=False)
        command = [str(uia_helper(self.state_dir))]
        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        started = time.monotonic()
        try:
            payload = request
            while True:
                if action != "observe":
                    self._check()
                if time.monotonic() - started > 12:
                    raise WindowsBackendError(
                        "UI Automation timed out; inspect the target before retrying a mutation"
                    )
                try:
                    stdout, stderr = process.communicate(payload, timeout=0.05)
                    break
                except subprocess.TimeoutExpired:
                    payload = None
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
        try:
            response = json.loads(stdout.lstrip("\ufeff"))
        except ValueError as exc:
            raise WindowsBackendError(
                "UI Automation returned an unreadable response: " + stderr[-500:]
            ) from exc
        if not response.get("ok"):
            raise WindowsBackendError(response.get("error", "UI Automation failed"))
        return response["result"]

    def _clipboard(self, hwnd, action, params):
        if not self.u.OpenClipboard(hwnd):
            raise WindowsBackendError(
                "The Windows clipboard is busy; try again after the current clipboard operation"
            )
        try:
            sequence = self.u.GetClipboardSequenceNumber()
            if action == "clipboard.read":
                formats = []
                format_id = self.u.EnumClipboardFormats(0)
                while format_id:
                    formats.append(format_id)
                    format_id = self.u.EnumClipboardFormats(format_id)
                handle = self.u.GetClipboardData(13)
                pointer = self.k.GlobalLock(handle) if handle else None
                try:
                    text = C.wstring_at(pointer) if pointer else None
                finally:
                    if pointer:
                        self.k.GlobalUnlock(handle)
                return {
                    "text": text,
                    "sequence": sequence,
                    "route": "win32.Clipboard",
                    "format": "unicode_text",
                    "formats": formats,
                }
            if action != "clipboard.write":
                raise WindowsBackendError(f"Unsupported clipboard action {action}")
            if params.get("expected_sequence") is not None and int(params["expected_sequence"]) != sequence:
                raise WindowsBackendError(
                    "Clipboard changed since it was read; the newer contents were preserved"
                )
            data = str(params["text"]).encode("utf-16-le") + b"\0\0"
            handle = self.k.GlobalAlloc(0x42, len(data))
            if not handle:
                raise WindowsBackendError("Could not allocate clipboard text")
            pointer = self.k.GlobalLock(handle)
            if not pointer:
                self.k.GlobalFree(handle)
                raise WindowsBackendError("Could not access clipboard text allocation")
            C.memmove(pointer, data, len(data))
            self.k.GlobalUnlock(handle)
            if not self.u.EmptyClipboard() or not self.u.SetClipboardData(13, handle):
                self.k.GlobalFree(handle)
                raise WindowsBackendError("Windows did not accept clipboard text")
            sequence = self.u.GetClipboardSequenceNumber()
        finally:
            self.u.CloseClipboard()
        # Windows adds the other text formats as the clipboard closes, which moves the
        # sequence once more. A later write is bound to that settled number, unless
        # another app has already taken the clipboard: then its copy must not be bound.
        if self.u.GetClipboardOwner() == hwnd:
            sequence = self.u.GetClipboardSequenceNumber()
        return {"status": "delivered", "sequence": sequence, "route": "win32.Clipboard"}

    def close(self):
        self.release_inputs()
        if self._hook_thread_id:
            self.u.PostThreadMessageW(self._hook_thread_id, 0x12, 0, 0)
            self._hook_thread.join(timeout=2)
