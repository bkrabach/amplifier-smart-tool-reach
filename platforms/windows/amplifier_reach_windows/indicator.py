"""Native Windows notification-area status, never an overlay on captured apps."""

import ctypes
import threading
import uuid
from ctypes import wintypes as w


def start(state_dir):
    thread = threading.Thread(target=_run, args=(state_dir,), name="amplifier-reach-status", daemon=True)
    thread.start()
    return thread


def _run(state_dir):
    from amplifier_reach.client import AmplifierReach
    from amplifier_reach.dashboard import open_local_dashboard
    from amplifier_reach.indicator import read_activity

    user = ctypes.WinDLL("user32", use_last_error=True)
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    pointer = ctypes.c_void_p
    callback_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)

    class WindowClass(ctypes.Structure):
        _fields_ = [("style", w.UINT), ("proc", callback_type), ("class_extra", ctypes.c_int),
                    ("window_extra", ctypes.c_int), ("instance", w.HINSTANCE), ("icon", pointer),
                    ("cursor", pointer), ("background", pointer), ("menu", w.LPCWSTR), ("name", w.LPCWSTR)]

    class Icon(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("window", w.HWND), ("id", w.UINT), ("flags", w.UINT),
                    ("message", w.UINT), ("icon", pointer), ("tip", w.WCHAR * 128),
                    ("state", w.DWORD), ("state_mask", w.DWORD), ("info", w.WCHAR * 256),
                    ("timeout", w.UINT), ("title", w.WCHAR * 64), ("info_flags", w.DWORD),
                    ("guid", ctypes.c_byte * 16), ("balloon_icon", pointer)]

    kernel.GetModuleHandleW.restype = w.HINSTANCE
    user.LoadIconW.argtypes = [w.HINSTANCE, pointer]
    user.LoadIconW.restype = pointer
    user.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, w.HWND, w.HMENU,
                                   w.HINSTANCE, pointer]
    user.CreateWindowExW.restype = w.HWND
    user.DefWindowProcW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
    user.DefWindowProcW.restype = ctypes.c_ssize_t
    user.CreatePopupMenu.restype = w.HMENU
    user.AppendMenuW.argtypes = [w.HMENU, w.UINT, ctypes.c_size_t, w.LPCWSTR]
    user.TrackPopupMenu.argtypes = [w.HMENU, w.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.HWND, pointer]
    user.DestroyMenu.argtypes = [w.HMENU]
    user.SetForegroundWindow.argtypes = [w.HWND]
    user.SetTimer.argtypes = [w.HWND, ctypes.c_size_t, w.UINT, pointer]
    shell.Shell_NotifyIconW.argtypes = [w.DWORD, ctypes.POINTER(Icon)]
    instance = kernel.GetModuleHandleW(None)
    item = Icon()
    taskbar_created = user.RegisterWindowMessageW("TaskbarCreated")

    def perform(command):
        try:
            if command == 1:
                open_local_dashboard(state_dir)
            elif command == 2:
                AmplifierReach(state_dir=state_dir).stop()
        except Exception:
            pass  # Dashboard remains the detailed error surface.

    @callback_type
    def callback(window, message, wp, lp):
        if message == taskbar_created:
            shell.Shell_NotifyIconW(0, ctypes.byref(item))
        elif message == 0x401 and lp in (0x202, 0x205):
            menu = user.CreatePopupMenu()
            user.AppendMenuW(menu, 0, 1, "Open Amplifier Reach")
            user.AppendMenuW(menu, 0, 2, "Interrupt current work")
            point = w.POINT()
            user.GetCursorPos(ctypes.byref(point))
            user.SetForegroundWindow(window)  # Only after the user's tray click.
            command = user.TrackPopupMenu(menu, 0x100 | 0x2, point.x, point.y, 0, window, None)
            user.DestroyMenu(menu)
            threading.Thread(target=perform, args=(command,), daemon=True).start()
            return 0
        elif message == 0x113:
            state = read_activity(state_dir)["state"]
            label = {"working": "Agent working", "waiting": "Waiting for idle",
                     "cancelling": "Interrupting", "idle": "Ready"}.get(state, "Ready")
            item.tip = "Amplifier Reach — " + label
            item.icon = user.LoadIconW(None, pointer(32516 if state != "idle" else 32512))
            shell.Shell_NotifyIconW(1, ctypes.byref(item))
            return 0
        elif message == 2:
            shell.Shell_NotifyIconW(2, ctypes.byref(item))
            user.PostQuitMessage(0)
            return 0
        return user.DefWindowProcW(window, message, wp, lp)

    name = "AmplifierReachStatus_" + uuid.uuid4().hex
    cls = WindowClass(0, callback, 0, 0, instance, None, None, None, None, name)
    if not user.RegisterClassW(ctypes.byref(cls)):
        return
    window = user.CreateWindowExW(0x08000000, name, "Amplifier Reach", 0, 0, 0, 0, 0,
                                  None, None, instance, None)
    if not window:
        return
    item.size = ctypes.sizeof(Icon)
    item.window = window
    item.id = 1
    item.flags = 1 | 2 | 4
    item.message = 0x401
    item.icon = user.LoadIconW(None, pointer(32512))
    item.tip = "Amplifier Reach — Ready"
    shell.Shell_NotifyIconW(0, ctypes.byref(item))
    user.SetTimer(window, 1, 500, None)
    message = w.MSG()
    while user.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
        user.TranslateMessage(ctypes.byref(message))
        user.DispatchMessageW(ctypes.byref(message))
