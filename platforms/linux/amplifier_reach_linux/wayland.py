"""Wayland-native screen capture and input via XDG Desktop Portal (RemoteDesktop + ScreenCast).

Follows the upstream XDG portal specification:
- In combined RemoteDesktop + ScreenCast sessions, persist_mode and restore_token
  belong ONLY on RemoteDesktop.SelectDevices (when RemoteDesktop version >= 2),
  never on ScreenCast.SelectSources.
- Each PipeWire frame capture opens a fresh independent PipeWire remote FD via
  ScreenCast.OpenPipeWireRemote, serialized under a capture lock and closed
  immediately after the frame is read.
- Monitors org.freedesktop.portal.Session.Closed so externally terminated portal
  sessions clear readiness immediately.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from amplifier_reach.state import write_durable

from amplifier_reach_linux.dbus_client import (
    DBusConnection,
    DBusError,
    ObjectPath,
    Variant,
    session_bus_address,
)

PORTAL_BUS = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
REMOTE_DESKTOP_IFACE = "org.freedesktop.portal.RemoteDesktop"
SCREENCAST_IFACE = "org.freedesktop.portal.ScreenCast"
REQUEST_IFACE = "org.freedesktop.portal.Request"
SESSION_IFACE = "org.freedesktop.portal.Session"
MUTTER_IDLE_BUS = "org.gnome.Mutter.IdleMonitor"
MUTTER_IDLE_PATH = "/org/gnome/Mutter/IdleMonitor/Core"
MUTTER_IDLE_IFACE = "org.gnome.Mutter.IdleMonitor"

# Linux input-event-codes.h mouse buttons
BTN_LEFT = 0x110
BTN_RIGHT = 0x111
BTN_MIDDLE = 0x112
_BUTTON_MAP = {"left": BTN_LEFT, "right": BTN_RIGHT, "middle": BTN_MIDDLE}

# X11 keysyms accepted by org.freedesktop.portal.RemoteDesktop.NotifyKeyboardKeysym
_KEYSYMS: dict[str, int] = {
    "return": 0xFF0D,
    "enter": 0xFF0D,
    "tab": 0xFF09,
    "escape": 0xFF1B,
    "esc": 0xFF1B,
    "backspace": 0xFF08,
    "delete": 0xFFFF,
    "space": 0x0020,
    "up": 0xFF52,
    "down": 0xFF54,
    "left": 0xFF51,
    "right": 0xFF53,
    "home": 0xFF50,
    "end": 0xFF57,
    "page_up": 0xFF55,
    "pageup": 0xFF55,
    "page_down": 0xFF56,
    "pagedown": 0xFF56,
    "control_l": 0xFFE3,
    "ctrl": 0xFFE3,
    "control": 0xFFE3,
    "control_r": 0xFFE4,
    "shift_l": 0xFFE1,
    "shift": 0xFFE1,
    "shift_r": 0xFFE2,
    "alt_l": 0xFFE9,
    "alt": 0xFFE9,
    "alt_r": 0xFFEA,
    "super_l": 0xFFEB,
    "super": 0xFFEB,
    "meta": 0xFFEB,
    "minus": 0x002D,
    "plus": 0x002B,
    "equal": 0x003D,
    "slash": 0x002F,
    "colon": 0x003A,
    "period": 0x002E,
    "comma": 0x002C,
    **{f"f{n}": 0xFFBD + n for n in range(1, 13)},
}


def keysym_for_char(ch: str) -> int:
    """Map one literal text character (including space, tab, and newline) to an X11 keysym."""
    if len(ch) != 1:
        raise ValueError(f"Expected a single character, got {ch!r}")
    if ch in ("\n", "\r"):
        return 0xFF0D
    if ch == "\t":
        return 0xFF09
    cp = ord(ch)
    if 0x20 <= cp <= 0x7E:
        return cp
    if cp >= 0xA0:
        return 0x01000000 | cp
    raise ValueError(f"Unsupported control character for Wayland typing: {ch!r}")


def keysym_for_key(name: str) -> int:
    """Resolve an Amplifier Reach / X11 key name or single character to an X11 keysym."""
    if len(name) == 1:
        return keysym_for_char(name)
    cleaned = name.strip()
    if len(cleaned) == 1:
        return keysym_for_char(cleaned)
    low = cleaned.lower()
    if low in _KEYSYMS:
        return _KEYSYMS[low]
    if low.startswith("0x"):
        return int(low, 16)
    raise ValueError(f"Unknown Wayland keysym: {name!r}")


def _gstreamer_elements_ready() -> bool:
    if not shutil.which("gst-launch-1.0"):
        return False
    inspect = shutil.which("gst-inspect-1.0")
    if not inspect:
        return True
    for elem in ("pipewiresrc", "videoconvert", "pngenc", "fdsink"):
        try:
            res = subprocess.run([inspect, elem], stdin=subprocess.DEVNULL, capture_output=True, timeout=3)
            if res.returncode != 0:
                return False
        except (OSError, subprocess.SubprocessError):
            return False
    return True


def read_wayland_idle_seconds(address: str | None = None) -> float | None:
    """Read real compositor idle time (seconds) from GNOME Mutter IdleMonitor, or None if unavailable."""
    bus_addr = address or session_bus_address()
    if not bus_addr:
        return None
    try:
        with DBusConnection(bus_addr, timeout=2.0) as bus:
            vals, fds = bus.call(
                MUTTER_IDLE_BUS, MUTTER_IDLE_PATH, MUTTER_IDLE_IFACE, "GetIdletime", timeout=2.0
            )
            for fd in fds:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if vals:
                return max(0.0, float(int(vals[0])) / 1000.0)
    except (DBusError, TimeoutError, OSError, ValueError, TypeError):
        pass
    return None


def probe_portal(address: str | None = None) -> dict[str, Any]:
    """Read-only probe of XDG Desktop Portal RemoteDesktop + ScreenCast availability."""
    bus_addr = address or session_bus_address()
    if not bus_addr:
        return {"available": False, "reason": "no_session_bus"}
    try:
        with DBusConnection(bus_addr, timeout=3.0) as bus:
            rd = bus.get_all_properties(PORTAL_BUS, PORTAL_PATH, REMOTE_DESKTOP_IFACE, timeout=3.0)
            sc = bus.get_all_properties(PORTAL_BUS, PORTAL_PATH, SCREENCAST_IFACE, timeout=3.0)
            device_types = int(rd.get("AvailableDeviceTypes", 0))
            source_types = int(sc.get("AvailableSourceTypes", 0))
            return {
                "available": True,
                "remote_desktop_version": int(rd.get("version", 0)),
                "screencast_version": int(sc.get("version", 0)),
                "available_device_types": device_types,
                "available_source_types": source_types,
                "interactive_ready": (device_types & 3) == 3 and (source_types & 1) == 1,
                "gstreamer_pipewire": _gstreamer_elements_ready(),
            }
    except Exception as exc:
        return {"available": False, "reason": str(exc)}


class WaylandPortalSession:
    """Persistent RemoteDesktop + ScreenCast session on a Linux Wayland desktop."""

    def __init__(self, state_dir: Path, *, bus_factory=DBusConnection):
        self.state_dir = Path(state_dir)
        self._bus_factory = bus_factory
        self._lock = threading.RLock()
        self._capture_lock = threading.Lock()
        self._bus: DBusConnection | None = None
        self._session_handle: str | None = None
        self._streams: list[dict[str, Any]] = []
        self._devices: int = 0
        self._active = False
        self._held_keysyms: list[int] = []
        self._held_buttons: list[str] = []

    @property
    def token_path(self) -> Path:
        return self.state_dir / "wayland-portal.json"

    def saved_restore_token(self) -> str | None:
        try:
            data = json.loads(self.token_path.read_text(encoding="utf-8"))
            token = data.get("restore_token")
            return token if isinstance(token, str) and token.strip() else None
        except (OSError, ValueError, AttributeError):
            return None

    def _save_restore_token(self, token: str) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        write_durable(
            self.token_path,
            json.dumps({"restore_token": token, "updated_at": time.time()}, indent=2),
        )

    def clear_restore_token(self) -> None:
        try:
            self.token_path.unlink(missing_ok=True)
        except OSError:
            pass

    def _check_external_closure(self) -> bool:
        """Check queued/buffered D-Bus signals for Session.Closed or transport disconnect."""
        if not self._active or self._bus is None or self._session_handle is None:
            return False
        poll = getattr(self._bus, "poll_signals", None)
        if not callable(poll):
            return True
        try:
            signals = poll()
        except TimeoutError:
            return True
        except (DBusError, OSError):
            self.close()
            return False
        for sig in signals:
            if (
                sig.headers.get(2) == SESSION_IFACE
                and sig.headers.get(3) == "Closed"
                and sig.headers.get(1) == self._session_handle
            ):
                self.close()
                return False
        return True

    @property
    def active(self) -> bool:
        with self._lock:
            return self._check_external_closure()

    def streams(self) -> list[dict[str, Any]]:
        with self._lock:
            if not self._check_external_closure():
                return []
            return [dict(s) for s in self._streams]

    def _request_token(self) -> tuple[str, str]:
        assert self._bus is not None
        token = f"ar_{uuid.uuid4().hex[:16]}"
        sender = self._bus.unique_name.lstrip(":").replace(".", "_")
        req_path = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"
        return token, req_path

    def _portal_call(
        self, interface: str, method: str, signature: str, args: tuple[Any, ...], req_path: str, timeout: float = 60.0
    ) -> tuple[int, dict[str, Any]]:
        assert self._bus is not None
        self._bus.add_match(f"type='signal',interface='{REQUEST_IFACE}',member='Response',path='{req_path}'")
        _, fds = self._bus.call(PORTAL_BUS, PORTAL_PATH, interface, method, signature, args, timeout=15.0)
        for fd in fds:
            try:
                os.close(fd)
            except OSError:
                pass
        sig = self._bus.wait_signal(interface=REQUEST_IFACE, member="Response", path=req_path, timeout=timeout)
        code = int(sig.body[0]) if sig.body else 2
        results = dict(sig.body[1]) if len(sig.body) > 1 and isinstance(sig.body[1], dict) else {}
        return code, results

    def start(self, *, interactive: bool = True, timeout: float = 60.0) -> dict[str, Any]:
        """Establish (or restore) a RemoteDesktop + ScreenCast portal session.

        Only call when explicitly requested (e.g. native.request_permissions);
        expired restore tokens may cause the portal to show a consent prompt.
        """
        with self._lock:
            if self._check_external_closure():
                return {"granted": True, "status": "ready", "streams": self.streams(), "devices": self._devices}
            saved = self.saved_restore_token()
            if not interactive:
                return {
                    "granted": False,
                    "status": "consent_required",
                    "message": "Call native.request_permissions to establish a Wayland portal session.",
                }
            if not _gstreamer_elements_ready():
                return {
                    "granted": False,
                    "status": "unavailable",
                    "message": "GStreamer PipeWire elements (gst-launch-1.0, pipewiresrc, videoconvert, pngenc) are required for Wayland capture.",
                }
            self.close()
            try:
                bus = self._bus_factory(timeout=15.0)
                self._bus = bus
                rd_props = bus.get_all_properties(PORTAL_BUS, PORTAL_PATH, REMOTE_DESKTOP_IFACE, timeout=5.0)
                sc_props = bus.get_all_properties(PORTAL_BUS, PORTAL_PATH, SCREENCAST_IFACE, timeout=5.0)
                rd_version = int(rd_props.get("version", 1))
                sc_version = int(sc_props.get("version", 1))
                cursor_modes = int(sc_props.get("AvailableCursorModes", 0))

                # 1) CreateSession
                tok, req = self._request_token()
                sess_tok = f"ar_sess_{uuid.uuid4().hex[:12]}"
                code, res = self._portal_call(
                    REMOTE_DESKTOP_IFACE,
                    "CreateSession",
                    "a{sv}",
                    ({"handle_token": Variant("s", tok), "session_handle_token": Variant("s", sess_tok)},),
                    req,
                    timeout=15.0,
                )
                if code != 0 or not res.get("session_handle"):
                    self.close()
                    return {"granted": False, "status": "cancelled" if code == 1 else "failed", "code": code}
                handle = str(res["session_handle"])
                self._session_handle = handle
                bus.add_match(f"type='signal',interface='{SESSION_IFACE}',member='Closed',path='{handle}'")

                # 2) SelectDevices (KEYBOARD=1 | POINTER=2 -> 3).
                # Per XDG portal spec, persist_mode & restore_token belong ONLY on RemoteDesktop.SelectDevices
                # in combined RemoteDesktop + ScreenCast sessions (and require RemoteDesktop v2+).
                tok, req = self._request_token()
                dev_opts: dict[str, Variant] = {
                    "handle_token": Variant("s", tok),
                    "types": Variant("u", 3),
                }
                if rd_version >= 2:
                    dev_opts["persist_mode"] = Variant("u", 2)
                    if saved:
                        dev_opts["restore_token"] = Variant("s", saved)
                code, _ = self._portal_call(
                    REMOTE_DESKTOP_IFACE, "SelectDevices", "oa{sv}", (ObjectPath(handle), dev_opts), req, timeout=15.0
                )
                if code != 0:
                    self.close()
                    return {"granted": False, "status": "failed", "stage": "select_devices", "code": code}

                # 3) SelectSources (MONITOR=1). Never pass persist_mode/restore_token here for combined sessions.
                tok, req = self._request_token()
                src_opts: dict[str, Variant] = {
                    "handle_token": Variant("s", tok),
                    "types": Variant("u", 1),
                    "multiple": Variant("b", False),
                }
                if sc_version >= 2 and (cursor_modes & 2):
                    src_opts["cursor_mode"] = Variant("u", 2)
                code, _ = self._portal_call(
                    SCREENCAST_IFACE, "SelectSources", "oa{sv}", (ObjectPath(handle), src_opts), req, timeout=15.0
                )
                if code != 0:
                    self.close()
                    return {"granted": False, "status": "failed", "stage": "select_sources", "code": code}

                # 4) Start (shows one-time GNOME consent dialog if no valid restore_token)
                tok, req = self._request_token()
                code, res = self._portal_call(
                    REMOTE_DESKTOP_IFACE,
                    "Start",
                    "osa{sv}",
                    (ObjectPath(handle), "", {"handle_token": Variant("s", tok)}),
                    req,
                    timeout=timeout,
                )
                if code != 0:
                    if saved and code == 1:
                        self.clear_restore_token()
                    self.close()
                    return {
                        "granted": False,
                        "status": "cancelled" if code == 1 else "failed",
                        "stage": "start",
                        "code": code,
                    }

                new_token = res.get("restore_token")
                if isinstance(new_token, str) and new_token.strip():
                    self._save_restore_token(new_token)

                devices = int(res.get("devices", 0))
                streams = []
                for entry in res.get("streams") or []:
                    if not isinstance(entry, (tuple, list)) or len(entry) < 2:
                        continue
                    node_id = int(entry[0])
                    props = entry[1] if isinstance(entry[1], dict) else {}
                    size = props.get("size")
                    if not isinstance(size, (tuple, list)) or len(size) != 2 or int(size[0]) <= 0 or int(size[1]) <= 0:
                        continue
                    pos = props.get("position") or (0, 0)
                    streams.append(
                        {
                            "node_id": node_id,
                            "width": int(size[0]),
                            "height": int(size[1]),
                            "x": int(pos[0]),
                            "y": int(pos[1]),
                        }
                    )

                if not streams or (devices & 3) != 3:
                    self.close()
                    return {
                        "granted": False,
                        "status": "incomplete_grant",
                        "devices": devices,
                        "streams": streams,
                        "message": "Portal session did not grant both monitor ScreenCast stream and keyboard+pointer RemoteDesktop devices.",
                    }

                # Verify OpenPipeWireRemote yields a usable FD, then close the probe FD immediately.
                probe_fd = self._open_pipewire_fd(bus, handle)
                if probe_fd is None:
                    self.close()
                    return {
                        "granted": False,
                        "status": "pipewire_unavailable",
                        "message": "ScreenCast.OpenPipeWireRemote did not return a PipeWire file descriptor.",
                    }
                try:
                    os.close(probe_fd)
                except OSError:
                    pass

                self._devices = devices
                self._streams = streams
                self._active = True
                return {
                    "granted": True,
                    "status": "ready",
                    "streams": self.streams(),
                    "devices": self._devices,
                    "token_supplied": bool(saved),
                    "pipewire_ready": True,
                }
            except (DBusError, TimeoutError, OSError) as exc:
                self.close()
                return {"granted": False, "status": "unavailable", "message": str(exc)}

    @staticmethod
    def _open_pipewire_fd(bus: DBusConnection, handle: str) -> int | None:
        _, fds = bus.call(
            PORTAL_BUS,
            PORTAL_PATH,
            SCREENCAST_IFACE,
            "OpenPipeWireRemote",
            "oa{sv}",
            (ObjectPath(handle), {}),
            timeout=10.0,
        )
        primary = fds[0] if fds else None
        for extra_fd in fds[1:]:
            try:
                os.close(extra_fd)
            except OSError:
                pass
        return primary

    def capture_png(self, stream_index: int = 0, *, timeout: float = 10.0) -> tuple[bytes, int, int, dict[str, Any]]:
        """Capture one in-memory PNG frame using a fresh per-capture PipeWire remote FD."""
        with self._capture_lock:
            with self._lock:
                if (
                    not self._check_external_closure()
                    or not self._streams
                    or self._bus is None
                    or self._session_handle is None
                ):
                    raise RuntimeError("Wayland ScreenCast session is not active.")
                gst = shutil.which("gst-launch-1.0")
                if not gst:
                    raise RuntimeError("gst-launch-1.0 (gstreamer1.0-pipewire) is required for Wayland capture.")
                stream = dict(self._streams[min(stream_index, len(self._streams) - 1)])
                try:
                    pw_fd = self._open_pipewire_fd(self._bus, self._session_handle)
                except (DBusError, TimeoutError, OSError) as exc:
                    self.close()
                    raise RuntimeError(f"Wayland portal session lost while opening PipeWire stream: {exc}") from exc
                if pw_fd is None:
                    raise RuntimeError("Wayland PipeWire remote file descriptor is unavailable.")
            try:
                proc = subprocess.run(
                    [
                        gst,
                        "-q",
                        "pipewiresrc",
                        f"fd={pw_fd}",
                        f"path={stream['node_id']}",
                        "num-buffers=1",
                        "!",
                        "videoconvert",
                        "!",
                        "pngenc",
                        "!",
                        "fdsink",
                        "fd=1",
                    ],
                    pass_fds=(pw_fd,),
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=timeout,
                )
            finally:
                try:
                    os.close(pw_fd)
                except OSError:
                    pass
            if proc.returncode != 0 or not proc.stdout.startswith(b"\x89PNG"):
                detail = proc.stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"Wayland PipeWire capture failed: {detail or f'exit {proc.returncode}'}")
            return proc.stdout, int(stream["width"]), int(stream["height"]), stream

    def _require_input(self) -> tuple[DBusConnection, str, dict[str, Any]]:
        if not self._check_external_closure() or self._bus is None or self._session_handle is None or not self._streams:
            raise RuntimeError("Wayland RemoteDesktop session is not active.")
        return self._bus, self._session_handle, self._streams[0]

    def _notify(self, method: str, signature: str, args: tuple[Any, ...]) -> None:
        bus, _, _ = self._require_input()
        try:
            _, fds = bus.call(PORTAL_BUS, PORTAL_PATH, REMOTE_DESKTOP_IFACE, method, signature, args)
            for fd in fds:
                try:
                    os.close(fd)
                except OSError:
                    pass
        except (DBusError, OSError):
            self.close()
            raise

    def stream_for_point(self, x: float, y: float) -> dict[str, Any] | None:
        with self._lock:
            self._require_input()
            for s in self._streams:
                if s["x"] <= x < s["x"] + s["width"] and s["y"] <= y < s["y"] + s["height"]:
                    return dict(s)
            return None

    def move_absolute(self, x: float, y: float, stream: dict[str, Any] | None = None) -> None:
        """Move pointer in logical desktop coordinates, translated to stream-local coordinates."""
        with self._lock:
            _, handle, _ = self._require_input()
            chosen = stream if stream is not None else self.stream_for_point(x, y)
            if chosen is None:
                raise ValueError(
                    f"Coordinates ({x}, {y}) are outside all granted Wayland ScreenCast monitor streams."
                )
            local_x = float(x) - float(chosen["x"])
            local_y = float(y) - float(chosen["y"])
            if not (0.0 <= local_x < float(chosen["width"]) and 0.0 <= local_y < float(chosen["height"])):
                raise ValueError(
                    f"Coordinates ({x}, {y}) fall outside target Wayland stream bounds."
                )
            self._notify(
                "NotifyPointerMotionAbsolute",
                "oa{sv}udd",
                (ObjectPath(handle), {}, int(chosen["node_id"]), local_x, local_y),
            )

    def pointer_button(self, button: str, pressed: bool) -> None:
        key = button.lower()
        code = _BUTTON_MAP.get(key)
        if code is None:
            raise ValueError(f"Unsupported Wayland mouse button: {button!r}")
        with self._lock:
            _, handle, _ = self._require_input()
            self._notify("NotifyPointerButton", "oa{sv}iu", (ObjectPath(handle), {}, code, 1 if pressed else 0))
            if pressed:
                if key not in self._held_buttons:
                    self._held_buttons.append(key)
            elif key in self._held_buttons:
                self._held_buttons.remove(key)

    def scroll_discrete(self, axis: str, steps: int) -> None:
        axis_code = 0 if axis == "vertical" else 1
        with self._lock:
            _, handle, _ = self._require_input()
            self._notify("NotifyPointerAxisDiscrete", "oa{sv}ui", (ObjectPath(handle), {}, axis_code, int(steps)))

    def keyboard_keysym(self, keysym: int, pressed: bool) -> None:
        sym = int(keysym)
        with self._lock:
            _, handle, _ = self._require_input()
            self._notify("NotifyKeyboardKeysym", "oa{sv}iu", (ObjectPath(handle), {}, sym, 1 if pressed else 0))
            if pressed:
                self._held_keysyms.append(sym)
            elif sym in self._held_keysyms:
                self._held_keysyms.remove(sym)

    def send_key_combo(self, combo: str, *, cancel_check=None) -> None:
        parts = [p.strip() for p in combo.split("+") if p.strip()]
        if not parts:
            raise ValueError("Empty key combination")
        syms = [keysym_for_key(p) for p in parts]
        with self._lock:
            pressed: list[int] = []
            try:
                for sym in syms:
                    if cancel_check:
                        cancel_check()
                    self.keyboard_keysym(sym, True)
                    pressed.append(sym)
                time.sleep(0.01)
            finally:
                for sym in reversed(pressed):
                    try:
                        self.keyboard_keysym(sym, False)
                    except Exception:
                        pass

    def type_text(self, text: str, *, cancel_check=None) -> None:
        with self._lock:
            for ch in text:
                if cancel_check:
                    cancel_check()
                sym = keysym_for_char(ch)
                self.keyboard_keysym(sym, True)
                try:
                    time.sleep(0.002)
                finally:
                    try:
                        self.keyboard_keysym(sym, False)
                    except Exception:
                        pass

    def _best_effort_release(
        self, bus: DBusConnection | None, handle: str | None, *, raise_on_failure: bool = False
    ) -> None:
        """Attempt every held button/keysym release without re-entering close().

        When raise_on_failure is True (live release_inputs), any inputs whose release
        failed remain tracked and a RuntimeError is raised so the engine knows cleanup
        is incomplete.
        """
        buttons = list(reversed(self._held_buttons))
        keysyms = list(reversed(self._held_keysyms))
        self._held_buttons.clear()
        self._held_keysyms.clear()
        if bus is None or handle is None:
            return
        failed_buttons: list[str] = []
        failed_keysyms: list[int] = []
        errors: list[str] = []
        for btn in buttons:
            code = _BUTTON_MAP.get(btn)
            if code is None:
                continue
            try:
                _, fds = bus.call(
                    PORTAL_BUS,
                    PORTAL_PATH,
                    REMOTE_DESKTOP_IFACE,
                    "NotifyPointerButton",
                    "oa{sv}iu",
                    (ObjectPath(handle), {}, code, 0),
                    timeout=1.0,
                )
                for fd in fds:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
            except Exception as exc:
                failed_buttons.append(btn)
                errors.append(f"button:{btn}:{exc}")
        for sym in keysyms:
            try:
                _, fds = bus.call(
                    PORTAL_BUS,
                    PORTAL_PATH,
                    REMOTE_DESKTOP_IFACE,
                    "NotifyKeyboardKeysym",
                    "oa{sv}iu",
                    (ObjectPath(handle), {}, int(sym), 0),
                    timeout=1.0,
                )
                for fd in fds:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
            except Exception as exc:
                failed_keysyms.append(sym)
                errors.append(f"key:0x{int(sym):x}:{exc}")
        if raise_on_failure and errors:
            self._held_buttons.extend(reversed(failed_buttons))
            self._held_keysyms.extend(reversed(failed_keysyms))
            raise RuntimeError(f"Incomplete Wayland input release: {'; '.join(errors)}")

    def release_inputs(self) -> None:
        with self._lock:
            bus = self._bus if self._active else None
            handle = self._session_handle if self._active else None
            self._best_effort_release(bus, handle, raise_on_failure=True)

    def close(self) -> None:
        with self._lock:
            was_active = self._active
            bus = self._bus
            handle = self._session_handle
            # Mark inactive and detach handles FIRST so failed cleanup can never recurse into close().
            self._active = False
            self._session_handle = None
            self._streams = []
            self._devices = 0
            self._bus = None
            if was_active and bus is not None and handle is not None:
                self._best_effort_release(bus, handle)
            else:
                self._held_buttons.clear()
                self._held_keysyms.clear()
            if bus is not None and handle is not None:
                try:
                    bus.call(PORTAL_BUS, handle, SESSION_IFACE, "Close", timeout=2.0)
                except Exception:
                    pass
            if bus is not None:
                bus.close()
