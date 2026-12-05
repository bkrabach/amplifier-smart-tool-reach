"""Small, nonblocking activity feed for native status indicators.

The native shell renders outside application content. This is display state,
not a control lock, and is never consulted to authorize an operation.
"""

import json
import os
import sys
import threading
import time
import uuid
from pathlib import Path


class Indicator:
    def __init__(self, state_dir):
        self.path = Path(state_dir) / "activity.json"
        self._lock = threading.Lock()
        self._active = 0
        self._target = ""
        self._operation = ""
        self._remove_abandoned()
        self._write("idle")

    def _remove_abandoned(self):
        """Remove update files that an earlier helper could not put in place."""
        try:
            for leftover in self.path.parent.glob(".activity-*.tmp"):
                if time.time() - leftover.stat().st_mtime > 60:
                    leftover.unlink()
        except OSError:
            pass

    def _write(self, state):
        temporary = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            temporary = self.path.with_name(f".activity-{uuid.uuid4().hex}.tmp")
            data = {
                "product": "Amplifier Reach",
                "state": state,
                "active_operations": self._active,
                "target": self._target,
                "operation": self._operation,
                "pid": os.getpid(),
                "updated_at": time.time(),
            }
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(data, stream)
            temporary.replace(self.path)
        except OSError:
            # A display failure must never turn delivered input into a retry. Windows
            # refuses the replacement while a reader has the file open; the update
            # file must not stay behind.
            try:
                if temporary is not None:
                    temporary.unlink()
            except OSError:
                pass

    def begin(self, target, operation):
        with self._lock:
            self._active += 1
            self._target = str(target.get("title") or target.get("id") or "Selected target")
            self._operation = str(operation)
            self._write("working")

    def update(self, state):
        with self._lock:
            self._write("idle" if not self._active else state if state in {"working", "waiting", "cancelling", "idle"} else "working")

    def end(self):
        with self._lock:
            self._active = max(0, self._active - 1)
            if not self._active:
                self._target = self._operation = ""
            self._write("working" if self._active else "idle")


def read_activity(state_dir):
    """Read transient status; a missing/dead helper is never shown as working."""
    try:
        value = json.loads((Path(state_dir) / "activity.json").read_text())
        if not isinstance(value, dict) or value.get("state") not in {
            "working", "waiting", "cancelling", "idle"
        }:
            raise ValueError("Invalid activity")
        pid = int(value["pid"])
        if sys.platform == "win32":
            # os.kill(pid, 0) is not a portable process-existence probe on Windows.
            import ctypes

            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.restype = ctypes.c_void_p
            kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
            kernel.CloseHandle.argtypes = [ctypes.c_void_p]
            handle = kernel.OpenProcess(0x100000, False, pid)
            if not handle:
                raise OSError("Activity process is no longer available")
            try:
                if kernel.WaitForSingleObject(handle, 0) != 0x102:
                    raise OSError("Activity process has ended")
            finally:
                kernel.CloseHandle(handle)
        else:
            os.kill(pid, 0)
        return value
    except (OSError, ValueError, TypeError, KeyError):
        return {"product": "Amplifier Reach", "state": "idle", "active_operations": 0}


def start_native_indicator(state_dir):
    """Start the platform status tray; macOS is owned by the signed app launcher."""
    try:
        if sys.platform == "win32":
            from amplifier_reach_windows.indicator import start
        elif sys.platform.startswith("linux") and os.environ.get("DISPLAY"):
            from amplifier_reach_linux.indicator import start
        else:
            return None
        return start(state_dir)
    except (ImportError, OSError):
        return None
