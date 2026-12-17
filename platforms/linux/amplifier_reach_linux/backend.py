"""Linux native input/capture across X11, Wayland portals (RemoteDesktop/ScreenCast), and AT-SPI2."""

import base64
import io
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from PIL import Image

from amplifier_reach_linux import edge_setup as linux_edge_setup
from amplifier_reach_linux.activity import InputMonitor
from amplifier_reach_linux.atspi import AtSpiTree, discover_atspi_address, probe_atspi
from amplifier_reach_linux.desktop import DesktopManager, x11_env
from amplifier_reach_linux.wayland import (
    WaylandPortalSession,
    keysym_for_key,
    probe_portal,
    read_wayland_idle_seconds,
)

# How long X11 clients get to take a changed keymap before and after typing with it.
KEYMAP_SETTLE_SECONDS = 0.25
_PROBE_CACHE_TTL = 5.0
_KEY_ALIASES = {
    "Meta": "Super_L",
    "Enter": "Return",
    "Space": "space",
    "Backspace": "BackSpace",
    "ArrowLeft": "Left",
    "ArrowRight": "Right",
    "ArrowUp": "Up",
    "ArrowDown": "Down",
}


class NativeCommandError(RuntimeError):
    code = "native_command_failed"

    def __init__(self, message, remedy):
        super().__init__(message + " " + remedy)
        self.remedy = remedy


class ActivityInterrupted(RuntimeError):
    code = "activity_interrupted"


class LinuxBackend:
    edge_setup = linux_edge_setup

    def __init__(self, state_dir=None):
        self.state_dir = Path(state_dir or Path.home() / ".local/state/reach")
        self.cancel = threading.Event()
        self._synthetic = {}
        self._monitors = {}
        self._active_target = None
        self._physical_interrupted = False
        self._held_buttons = set()
        self._held_keys = set()
        self._input_lock = threading.RLock()
        self._wayland = WaylandPortalSession(self.state_dir)
        self._atspi = AtSpiTree()
        self._probe_cache = None

    def set_cancel_event(self, event):
        self.cancel = event

    @staticmethod
    def _detect_wayland_session() -> bool:
        if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland":
            return True
        runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        try:
            return any(Path(runtime_dir).glob("wayland-*"))
        except OSError:
            return False

    def _probes(self):
        now = time.monotonic()
        if self._probe_cache is not None and now - self._probe_cache[0] < _PROBE_CACHE_TTL:
            return self._probe_cache[1], self._probe_cache[2]
        portal_info = probe_portal()
        atspi_info = probe_atspi()
        self._probe_cache = (now, portal_info, atspi_info)
        return portal_info, atspi_info

    @staticmethod
    def _is_wayland_target(target) -> bool:
        if not isinstance(target, dict):
            return False
        if target.get("private") or target.get("display"):
            return False
        if target.get("backend") == "wayland":
            return True
        tid = str(target.get("id") or "")
        return tid.startswith(("wayland:", "atspi:"))

    def request_permissions(self, kind="all"):
        """Request persistent Wayland RemoteDesktop/ScreenCast portal consent or enable AT-SPI2."""
        valid = {"all", "screen_capture", "input_monitoring", "accessibility", "wayland_portal"}
        if kind not in valid:
            raise ValueError(f"Unsupported Linux permission kind: {kind!r}. Choose from {sorted(valid)}.")
        self._probe_cache = None
        if kind == "accessibility":
            addr = discover_atspi_address(enable=True)
            return {
                "granted": bool(addr),
                "status": "ready" if addr else "unavailable",
                "accessibility": bool(addr),
                "atspi_address": addr,
            }
        portal_info = probe_portal()
        if not portal_info.get("available"):
            return {
                "granted": False,
                "status": "unavailable",
                "wayland_native": False,
                "message": "XDG Desktop Portal (RemoteDesktop/ScreenCast) is not available in this session.",
                "remedy": "Run inside an active Wayland desktop session or create a private X11 desktop with environment.create.",
            }
        result = self._wayland.start(interactive=True)
        atspi_addr = discover_atspi_address(enable=True)
        self._probe_cache = None
        return {
            **result,
            "wayland_native": self._wayland.active,
            "accessibility": bool(atspi_addr),
        }

    def capabilities(self):
        portal_info, atspi_info = self._probes()
        wayland_session = self._detect_wayland_session()
        wayland_active = self._wayland.active
        atspi_available = bool(atspi_info.get("available"))
        x11_input = bool(shutil.which("xdotool"))
        x11_capture = bool(shutil.which("scrot"))
        wayland_capture = wayland_active and bool(portal_info.get("gstreamer_pipewire"))
        actions = [
            "key",
            "keys",
            "type",
            "click",
            "hover",
            "move",
            "scroll",
            "drag",
            "focus",
            "open",
            "close",
            "clipboard.read",
            "clipboard.write",
        ]
        if atspi_available:
            actions.extend(["ui.invoke", "ui.press", "ui.toggle", "ui.set_value", "ui.focus"])
        if wayland_active:
            remedy = "Wayland portal session is active."
        elif portal_info.get("available"):
            remedy = (
                "Call native.request_permissions to grant persistent Wayland desktop access, "
                "or use an Amplifier Reach private desktop or browser protocol."
            )
        else:
            remedy = "Use an Amplifier Reach private desktop or browser protocol on this build."
        # Report coherent single-route native_input/capture rather than OR-ing unrelated routes.
        native_input = wayland_active if wayland_active else x11_input
        capture = wayland_capture if wayland_active else x11_capture
        caps = {
            "platform": "linux",
            "backend": "wayland+x11" if (wayland_active or (wayland_session and portal_info.get("available"))) else "x11",
            "native_input": native_input,
            "capture": capture,
            "private_desktops": bool(shutil.which("Xvfb")),
            "accessibility": atspi_available,
            "routes": {
                "x11": {"native_input": x11_input, "capture": x11_capture},
                "wayland": {"active": wayland_active, "native_input": wayland_active, "capture": wayland_capture},
            },
            "activity_sensor": (
                "mutter_idle_monitor" if wayland_active else ("xinput_xi2_raw" if shutil.which("xinput") else "idle_fallback")
            ),
            "activity_limits": (
                "Wayland uses GNOME Mutter IdleMonitor when available (fails closed otherwise); explicit control.stop cancels in-flight steps."
                if wayland_active
                else "XI2 excludes XTEST sources. Amplifier Reach viewer input is reported separately; other synthetic injectors are not physical activity."
            ),
            "input_features": {
                "click_count": True,
                "key_repeat": True,
                "modifiers": True,
                "drag_path": True,
                "scroll_origin": True,
                "scroll_units": ["wheel_clicks"],
                "hover": True,
            },
            "wayland_session": wayland_session,
            "wayland_native": wayland_active,
            "wayland_portal": {
                "available": bool(portal_info.get("available")),
                "interactive_ready": bool(portal_info.get("interactive_ready")),
                "has_restore_token": bool(self._wayland.saved_restore_token()),
                "gstreamer_pipewire": bool(portal_info.get("gstreamer_pipewire")),
            },
            "wayland_remedy": remedy,
            "actions": actions,
        }
        return caps

    def _env(self, target):
        display = target.get("display", os.environ.get("DISPLAY"))
        if not display:
            raise RuntimeError(
                "No X11 display is selected. Create a private desktop with amplifier-reach call environment.create."
            )
        # Tools and opened programs alike belong on that display, not in the helper's own session.
        env = x11_env(display, target.get("xauthority"))
        # xdotool reads the text to type in the locale's encoding. An ordinary Python
        # start turns a C locale into C.UTF-8 by itself; the packaged helper does not.
        if "utf" not in (env.get("LC_ALL") or env.get("LC_CTYPE") or env.get("LANG") or "").lower():
            env["LC_ALL" if env.get("LC_ALL") else "LC_CTYPE"] = "C.UTF-8"
        return env

    def _run(self, target, argv, *, capture=True, **kw):
        if not shutil.which(argv[0]):
            raise NativeCommandError(f"{argv[0]} is missing.", "Run amplifier-reach setup linux-desktop.")
        remedy = "Check the selected DISPLAY/XAUTHORITY and running window manager. Refresh desktop.targets and observe the target before retrying input."
        # A command that leaves a process behind (xclip serving the clipboard) keeps
        # captured pipes open, so waiting for their end would wait for that process.
        output = {"capture_output": True} if capture else {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        try:
            done = subprocess.run(argv, env=self._env(target), timeout=15, **output, **kw)
        except subprocess.TimeoutExpired as error:
            # Do not serialize argv: type/clipboard commands may contain private text.
            raise NativeCommandError(
                f"{argv[0]} did not finish within 15 seconds; its effects are unconfirmed.", remedy
            ) from error
        except OSError as error:
            raise NativeCommandError(
                f"Could not start {argv[0]}: {error.strerror or type(error).__name__}.", remedy
            ) from error
        if done.returncode:
            diagnostic = (done.stderr or b"").decode(errors="replace").strip()
            # Xdotool uses exit 1 for a successful search with no matching windows.
            if argv[:2] == ["xdotool", "search"] and done.returncode == 1 and not diagnostic:
                return ""
            raise NativeCommandError(
                f"{argv[0]} failed (exit {done.returncode}): {diagnostic[:2000] or 'no diagnostic output'}.",
                remedy,
            )
        return (done.stdout or b"").decode(errors="replace").strip()

    def _geometry(self, target):
        window = target.get("window_id")
        if window:
            output = self._run(target, ["xdotool", "getwindowgeometry", "--shell", str(window)])
            values = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
            absolute = self._run(target, ["xwininfo", "-id", str(window)])
            x = re.search(r"Absolute upper-left X:\s*(-?\d+)", absolute)
            y = re.search(r"Absolute upper-left Y:\s*(-?\d+)", absolute)
            return {
                "x": int(x.group(1)),
                "y": int(y.group(1)),
                "width": int(values["WIDTH"]),
                "height": int(values["HEIGHT"]),
            }
        size = self._run(target, ["xdotool", "getdisplaygeometry"]).split()
        return {"x": 0, "y": 0, "width": int(size[0]), "height": int(size[1])}

    def targets(self):
        desktops = [d for d in DesktopManager(self.state_dir).list() if d["running"]]
        if os.getenv("DISPLAY") and not any(d["display"] == os.environ["DISPLAY"] for d in desktops):
            desktops.append(
                {
                    "id": "desktop:current",
                    "kind": "desktop",
                    "display": os.environ["DISPLAY"],
                    "private": False,
                }
            )
        result = list(desktops)
        for desktop in desktops:
            discovery = {"status": "complete", "omissions": []}
            desktop["discovery"] = discovery

            def omitted(error, window=None):
                discovery["status"] = "partial"
                discovery["omissions"].append(
                    {
                        "window_id": window,
                        "error": str(error),
                        "remedy": getattr(
                            error,
                            "remedy",
                            "Refresh desktop.targets; the window may have closed during discovery. Observe a current target before input.",
                        ),
                    }
                )

            try:
                windows = self._run(
                    desktop, ["xdotool", "search", "--onlyvisible", "--name", "."]
                ).splitlines()
            except RuntimeError as error:
                omitted(error)
                continue
            for window in windows:
                try:
                    title = self._run(desktop, ["xdotool", "getwindowname", window])
                    pid_text = self._run(desktop, ["xdotool", "getwindowpid", window])
                    item = dict(
                        desktop,
                        id=f"x11:{desktop['display']}:{window}",
                        kind="window",
                        window_id=window,
                        title=title,
                        pid=int(pid_text),
                    )
                    item["process_started"] = Path(f"/proc/{pid_text}/stat").read_text().split()[21]
                    result.append(item)
                except (RuntimeError, OSError, ValueError, IndexError) as error:
                    omitted(error, window)
        # Include active Wayland portal desktop and AT-SPI2 accessible windows.
        # Never call self._wayland.start() passively here: an expired token could pop a consent dialog.
        if self._wayland.active:
            streams = self._wayland.streams()
            if streams:
                primary = streams[0]
                result.append(
                    {
                        "id": "wayland:portal",
                        "kind": "desktop",
                        "backend": "wayland",
                        "name": "Wayland desktop",
                        "private": False,
                        "streams": streams,
                        "geometry": {
                            "x": int(primary["x"]),
                            "y": int(primary["y"]),
                            "width": int(primary["width"]),
                            "height": int(primary["height"]),
                        },
                        "discovery": {"status": "complete", "omissions": []},
                    }
                )
            try:
                for win in self._atspi.windows():
                    win["backend"] = "wayland"
                    result.append(win)
            except Exception:
                pass
        return result

    def foreground(self, display=None):
        if display is None and self._wayland.active:
            try:
                win = self._atspi.foreground()
                if win is not None:
                    win["backend"] = "wayland"
                    return {"available": True, "target": win, "route": "atspi.foreground"}
            except Exception:
                pass
        display = display or os.getenv("DISPLAY")
        if not display:
            return {"available": False, "reason": "No current X11 display. Select an explicit private display, grant Wayland access via native.request_permissions, or use browser control."}
        targets = self.targets()
        desktop = next((row for row in targets if row.get("display") == display and row.get("kind") == "desktop"), None)
        if desktop is None:
            return {"available": False, "reason": "That X11 display is not in the current desktop inventory."}
        try:
            window = self._run(desktop, ["xdotool", "getactivewindow"])
            target = next((row for row in targets if row.get("display") == display and str(row.get("window_id")) == window), None)
            if target is None:
                return {"available": False, "reason": "The active X11 window could not be bound to a current target."}
            self._check(target)
            if self._run(desktop, ["xdotool", "getactivewindow"]) != window:
                return {"available": False, "reason": "Foreground changed during observation. Observe again."}
            return {"available": True, "target": target, "route": "x11.getactivewindow"}
        except (RuntimeError, OSError) as error:
            return {"available": False, "reason": str(error)}

    def _check(self, target):
        if target.get("private") and target.get("session_id"):
            metadata = DesktopManager(self.state_dir)._path(target["name"]) / "desktop.json"
            try:
                current = json.loads(metadata.read_text())
            except (OSError, ValueError) as error:
                raise RuntimeError(
                    "The selected private desktop no longer exists. Select a current target."
                ) from error
            if current.get("session_id") != target["session_id"]:
                raise RuntimeError("The selected private desktop was replaced. Select its new session.")
        if target.get("window_id"):
            pid = int(self._run(target, ["xdotool", "getwindowpid", str(target["window_id"])]))
            if target.get("pid") and pid != int(target["pid"]):
                raise RuntimeError("The selected window was replaced. Observe and select it again.")
            if (
                target.get("process_started")
                and Path(f"/proc/{pid}/stat").read_text().split()[21] != target["process_started"]
            ):
                raise RuntimeError("The selected process was replaced. Select the intended window again.")

    def _observe_wayland(self, target, screenshot=True):
        streams = self._wayland.streams()
        if screenshot and (not self._wayland.active or not streams):
            raise RuntimeError(
                "Wayland ScreenCast session is not active. Call native.request_permissions to grant access."
            )
        primary = streams[0] if streams else None
        geometry = dict(target.get("geometry") or ({
            "x": int(primary["x"]),
            "y": int(primary["y"]),
            "width": int(primary["width"]),
            "height": int(primary["height"]),
        } if primary else {"x": 0, "y": 0, "width": 0, "height": 0}))
        accessibility = {"supported": False}
        if target.get("bus") and target.get("path"):
            try:
                nodes = self._atspi.nodes(target["bus"], target["path"])
                accessibility = {"supported": True, "nodes": nodes}
            except Exception as exc:
                accessibility = {"supported": True, "nodes": [], "error": str(exc)}
        else:
            _, atspi_info = self._probes()
            if atspi_info.get("available"):
                accessibility = {"supported": True}
        result = {
            "target": target,
            "geometry": geometry,
            "captured_at": time.time(),
            "route": "wayland_portal",
            "accessibility": accessibility,
        }
        if screenshot:
            stream_idx = 0
            if target.get("kind") == "window" and streams:
                cx = float(geometry.get("x", 0)) + float(geometry.get("width", 0)) / 2.0
                cy = float(geometry.get("y", 0)) + float(geometry.get("height", 0)) / 2.0
                for idx, st in enumerate(streams):
                    if st["x"] <= cx < st["x"] + st["width"] and st["y"] <= cy < st["y"] + st["height"]:
                        stream_idx = idx
                        break
            png_bytes, logical_w, logical_h, stream = self._wayland.capture_png(stream_index=stream_idx)
            with Image.open(io.BytesIO(png_bytes)) as im:
                frame_w, frame_h = im.width, im.height
                if target.get("kind") == "window":
                    if geometry.get("width", 0) <= 0 or geometry.get("height", 0) <= 0:
                        raise RuntimeError("Window geometry is empty; cannot crop Wayland capture safely.")
                    sx = frame_w / max(1.0, float(logical_w))
                    sy = frame_h / max(1.0, float(logical_h))
                    rel_x = float(geometry["x"]) - float(stream["x"])
                    rel_y = float(geometry["y"]) - float(stream["y"])
                    x0 = max(0, int(round(rel_x * sx)))
                    y0 = max(0, int(round(rel_y * sy)))
                    x1 = min(frame_w, int(round((rel_x + float(geometry["width"])) * sx)))
                    y1 = min(frame_h, int(round((rel_y + float(geometry["height"])) * sy)))
                    if x1 <= x0 or y1 <= y0:
                        raise RuntimeError(
                            "Requested window bounds do not intersect the captured Wayland monitor stream."
                        )
                    cropped = im.crop((x0, y0, x1, y1))
                    out = io.BytesIO()
                    cropped.save(out, format="PNG")
                    png_bytes = out.getvalue()
                    out_w, out_h = cropped.width, cropped.height
                else:
                    out_w, out_h = frame_w, frame_h
            result["screenshot"] = {
                "mime_type": "image/png",
                "base64": base64.b64encode(png_bytes).decode(),
                "width": out_w,
                "height": out_h,
                "geometry": geometry,
            }
        return result

    def _x11_accessibility(self, target):
        if not target.get("window_id") or target.get("private"):
            return {"supported": False}
        _, atspi_info = self._probes()
        if not atspi_info.get("available"):
            return {"supported": False}
        title = str(target.get("title") or "").strip()
        if not title:
            return {"supported": True, "nodes": []}
        try:
            matches = [
                win for win in self._atspi.windows(timeout=2.0) if str(win.get("title") or "").strip() == title
            ]
            # Only bind AT-SPI2 nodes when the title uniquely identifies one accessible window.
            if len(matches) == 1:
                win = matches[0]
                return {"supported": True, "nodes": self._atspi.nodes(win["bus"], win["path"], timeout=2.0)}
        except Exception:
            pass
        return {"supported": True, "nodes": []}

    def observe(self, target, screenshot=True):
        if self._is_wayland_target(target):
            return self._observe_wayland(target, screenshot=screenshot)
        self._check(target)
        geometry = self._geometry(target)
        result = {
            "target": target,
            "geometry": geometry,
            "captured_at": time.time(),
            "route": "x11_screen",
            "accessibility": self._x11_accessibility(target),
        }
        if screenshot:
            fd, name = tempfile.mkstemp(suffix=".png")
            os.close(fd)
            try:
                self._run(target, ["scrot", "--overwrite", name])
                with Image.open(name) as im:
                    if target.get("window_id"):
                        x, y, width, height = (geometry[k] for k in ("x", "y", "width", "height"))
                        im = im.crop((x, y, x + width, y + height))
                    im.save(name)
                    result["screenshot"] = {
                        "mime_type": "image/png",
                        "base64": base64.b64encode(Path(name).read_bytes()).decode(),
                        "width": im.width,
                        "height": im.height,
                        "geometry": geometry,
                    }
            finally:
                Path(name).unlink(missing_ok=True)
        return result

    def input_scope(self, target, action, params):
        if action in {"open", "close", "clipboard.read"}:
            return "none"
        return "target" if target.get("private") else "desktop"

    def _monitor(self, target):
        env = self._env(target)
        display = env["DISPLAY"]
        with self._input_lock:
            monitor = self._monitors.get(display)
            if monitor and monitor.alive:
                return monitor
            if monitor:
                monitor.close()

            def on_activity():
                # Mark cancellation before waiting for an in-flight X11 command's
                # lock. Otherwise a rapid sequence can finish before the sensor
                # gets the lock and the user's interruption would be lost.
                active = self._active_target
                if active is not None and self._env(active)["DISPLAY"] == display:
                    self._physical_interrupted = True
                    self.cancel.set()
                    self.release_inputs()

            monitor = InputMonitor(env, on_activity)
            self._monitors[display] = monitor
            return monitor

    def physical_activity(self, target=None):
        """Read the selected X11 display's attributable sensor, without input."""
        try:
            monitor = self._monitor(target or {})
            if monitor.alive:
                return {
                    "available": True,
                    "idle_seconds": 0.0
                    if monitor.held
                    else max(0.0, time.monotonic() - monitor.last_activity),
                    "source": "xi2_raw_excluding_xtest",
                    "activity_marker": monitor.last_activity,
                    "held_input": bool(monitor.held),
                    "own_input_excluded": True,
                }
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError):
            pass
        return {"available": False, "idle_seconds": 0.0, "source": "x11_sensor_unavailable"}

    def activity(self, target):
        if self._is_wayland_target(target):
            idle = read_wayland_idle_seconds()
            if idle is None:
                # Fail closed when no compositor idle monitor is available so we never bypass yield-to-person.
                return {
                    "idle_seconds": 0,
                    "scope": "desktop",
                    "physical_input_attribution": "wayland_idle_unavailable",
                    "during_action_cancellation": False,
                    "reason": "No Wayland idle monitor (org.gnome.Mutter.IdleMonitor) is available.",
                }
            return {
                "idle_seconds": idle,
                "scope": "desktop",
                "physical_input_attribution": "mutter_idle_monitor",
                "during_action_cancellation": False,
            }
        try:
            monitor = self._monitor(target)
            if monitor.alive:
                return {
                    "idle_seconds": 0 if monitor.held else max(0, time.monotonic() - monitor.last_activity),
                    "scope": "display",
                    "physical_input_attribution": "xi2_raw_excluding_xtest",
                    "during_action_cancellation": True,
                    "physical_input_held": bool(monitor.held),
                }
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError):
            pass
        try:
            idle = float(self._run(target, ["xprintidle"])) / 1000
            event = time.monotonic() - idle
            own = self._synthetic.get(target.get("display", ""), 0)
            # XTEST events reset the X idle timer; don't mistake our last completed input for a human.
            if abs(event - own) < 0.25:
                idle = 999999
            return {
                "idle_seconds": idle,
                "scope": "desktop",
                "physical_input_attribution": "idle_with_synthetic_timestamp",
                "during_action_cancellation": False,
            }
        except RuntimeError:
            return {"idle_seconds": 0, "scope": "desktop", "reason": "Install xprintidle to detect activity."}

    def release_inputs(self):
        self.cancel.set()
        wayland_error = None
        try:
            self._wayland.release_inputs()
        except Exception as exc:
            wayland_error = exc
        # Release only Amplifier Reach-held input on its active display. Releasing all
        # modifiers or all private displays can interfere with another caller.
        with self._input_lock:
            if self._active_target is not None:
                for key in list(self._held_keys):
                    try:
                        self._run(self._active_target, ["xdotool", "keyup", key])
                    except RuntimeError:
                        pass
                    self._held_keys.discard(key)
                for button in list(self._held_buttons):
                    try:
                        self._run(self._active_target, ["xdotool", "mouseup", str(button)])
                    except RuntimeError:
                        pass
                    self._held_buttons.discard(button)
        if wayland_error is not None:
            raise wayland_error

    def close(self):
        try:
            self.release_inputs()
        except Exception:
            pass
        finally:
            self._wayland.close()
            self._probe_cache = None
            for monitor in list(self._monitors.values()):
                monitor.close()
            self._monitors.clear()

    @staticmethod
    def _resolve_ui_node(target, params):
        params = params or {}
        has_explicit = any(key in params for key in ("selector", "bus", "path", "id"))
        if "selector" in params:
            sel = params.get("selector")
            if not isinstance(sel, dict):
                raise ValueError("UI selector must be an object containing bus/path or id='bus|path'.")
        else:
            sel = params
        bus = sel.get("bus") if isinstance(sel, dict) else None
        path = sel.get("path") if isinstance(sel, dict) else None
        raw_id = sel.get("id") if isinstance(sel, dict) else None
        if (not bus or not path) and isinstance(raw_id, str) and "|" in raw_id:
            bus, path = raw_id.split("|", 1)
        if not has_explicit and (not bus or not path) and isinstance(target, dict):
            bus = bus or target.get("bus")
            path = path or target.get("path")
        if not isinstance(bus, str) or not bus or not isinstance(path, str) or not path:
            raise ValueError("UI actions require selector/bus/path (or id='bus|path') from an observed AT-SPI2 node.")
        return bus, path

    def _ui_action(self, target, action, params):
        self._check_cancel()
        bus, path = self._resolve_ui_node(target, params)
        if action in {"ui.invoke", "ui.press", "ui.toggle"}:
            ok = self._atspi.invoke(bus, path, int((params or {}).get("action_index", 0)))
        elif action == "ui.set_value":
            if "value" not in (params or {}):
                raise ValueError("ui.set_value requires value.")
            ok = self._atspi.set_value(bus, path, str(params["value"]))
        elif action == "ui.focus":
            ok = self._atspi.focus(bus, path)
        else:
            raise ValueError(f"Unsupported AT-SPI2 UI action: {action}")
        if not ok:
            raise RuntimeError(f"AT-SPI2 {action} did not succeed on {bus}{path}.")
        return {"ok": True, "action": action, "route": "atspi"}

    def _require_wayland_window_focus(self, target):
        if target.get("kind") != "window":
            return
        if not (target.get("bus") and target.get("path")):
            raise RuntimeError("Wayland window action requires an AT-SPI2 window identity to verify focus.")
        is_focused = getattr(self._atspi, "is_focused", None)
        # If the window is already active/focused, do not fail when GTK4 returns NOT_SUPPORTED for GrabFocus.
        if callable(is_focused):
            try:
                if is_focused(target["bus"], target["path"]):
                    return
            except Exception:
                pass
        if not self._atspi.focus(target["bus"], target["path"]):
            raise RuntimeError(f"Could not focus selected Wayland window {target.get('id')}; input was not sent.")
        if callable(is_focused) and not is_focused(target["bus"], target["path"]):
            raise RuntimeError(
                f"Selected Wayland window {target.get('id')} did not become active after GrabFocus; input was not sent."
            )

    def _wayland_action(self, target, action, params):
        self._check_cancel()
        params = params or {}
        if action == "open":
            argv = params.get("argv")
            if not isinstance(argv, list) or not argv:
                raise ValueError("open requires argv as a nonempty array.")
            from amplifier_reach_linux.dbus_client import graphical_session_env

            proc = subprocess.Popen(
                argv,
                env=graphical_session_env(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return {"pid": proc.pid, "route": "native_process"}
        if action == "clipboard.read":
            if shutil.which("wl-paste"):
                out = subprocess.run(["wl-paste", "--no-newline"], capture_output=True, text=True, timeout=5)
                if out.returncode == 0:
                    return {"text": out.stdout, "route": "wayland_clipboard"}
            if shutil.which("xclip") and os.environ.get("DISPLAY"):
                out = subprocess.run(["xclip", "-selection", "clipboard", "-o"], capture_output=True, text=True, timeout=5)
                if out.returncode == 0:
                    return {"text": out.stdout, "route": "x11_clipboard"}
            raise NativeCommandError("Clipboard read unavailable on Wayland.", "Install wl-clipboard (wl-paste/wl-copy).")
        if action == "clipboard.write":
            text = str(params["text"])
            if shutil.which("wl-copy"):
                subprocess.run(["wl-copy"], input=text.encode("utf-8"), capture_output=True, timeout=5, check=True)
                return {"written": True, "route": "wayland_clipboard"}
            if shutil.which("xclip") and os.environ.get("DISPLAY"):
                subprocess.run(["xclip", "-selection", "clipboard"], input=text.encode("utf-8"), capture_output=True, timeout=5, check=True)
                return {"written": True, "route": "x11_clipboard"}
            raise NativeCommandError("Clipboard write unavailable on Wayland.", "Install wl-clipboard (wl-paste/wl-copy).")
        if action == "focus":
            self._require_wayland_window_focus(target)
            return {"action": action, "target_id": target.get("id"), "route": "wayland_portal", "applied_at": time.time()}
        if not self._wayland.active:
            raise RuntimeError(
                "Wayland RemoteDesktop session is not active. Call native.request_permissions to grant access."
            )
        if action == "close":
            self._require_wayland_window_focus(target)
            self._wayland.send_key_combo("Alt_L+F4", cancel_check=self._check_cancel)
        elif action in {"key", "keys"}:
            self._require_wayland_window_focus(target)
            keys = params.get("keys", params.get("key"))
            if isinstance(keys, str):
                keys = [keys]
            if not keys:
                raise ValueError("key requires keys, a string or list of key combinations.")
            repeat = params.get("repeat", 1)
            if type(repeat) is not int or not 1 <= repeat <= 100:
                raise ValueError("repeat must be an integer from 1 to 100.")
            for combo in keys * repeat:
                self._check_cancel()
                normalized = "+".join(_KEY_ALIASES.get(tok, tok) for tok in str(combo).split("+"))
                self._wayland.send_key_combo(normalized, cancel_check=self._check_cancel)
        elif action == "type":
            self._require_wayland_window_focus(target)
            self._wayland.type_text(str(params["text"]), cancel_check=self._check_cancel)
        elif action in {"move", "hover", "click", "drag", "scroll"}:
            geom = target.get("geometry") or {"x": 0, "y": 0}
            ox = float(geom.get("x", 0))
            oy = float(geom.get("y", 0))
            raw_mods = params.get("modifiers") or []
            if isinstance(raw_mods, str):
                raw_mods = [raw_mods]
            mod_syms = [keysym_for_key(_KEY_ALIASES.get(str(m), str(m))) for m in raw_mods]
            pressed_mods = []
            try:
                for sym in mod_syms:
                    self._check_cancel()
                    self._wayland.keyboard_keysym(sym, True)
                    pressed_mods.append(sym)
                if action in {"move", "hover"}:
                    self._wayland.move_absolute(ox + float(params["x"]), oy + float(params["y"]))
                elif action == "click":
                    button = str(params.get("button", "left")).lower()
                    count = params.get("count", 1)
                    if type(count) is not int or not 1 <= count <= 5:
                        raise ValueError("click count must be an integer from 1 to 5.")
                    self._wayland.move_absolute(ox + float(params["x"]), oy + float(params["y"]))
                    for _ in range(count):
                        self._check_cancel()
                        self._wayland.pointer_button(button, True)
                        try:
                            time.sleep(0.01)
                        finally:
                            self._wayland.pointer_button(button, False)
                elif action == "drag":
                    button = str(params.get("button", "left")).lower()
                    raw_path = params.get("path")
                    if isinstance(raw_path, list) and len(raw_path) >= 2:
                        points = [(ox + float(pt["x"]), oy + float(pt["y"])) for pt in raw_path]
                    else:
                        points = [
                            (ox + float(params.get("from_x", params.get("x", 0))), oy + float(params.get("from_y", params.get("y", 0)))),
                            (ox + float(params["to_x"]), oy + float(params["to_y"])),
                        ]
                    steps = max(2, min(40, int(params.get("steps", 10))))
                    self._wayland.move_absolute(points[0][0], points[0][1])
                    self._wayland.pointer_button(button, True)
                    try:
                        for p0, p1 in zip(points, points[1:]):
                            for step in range(1, steps + 1):
                                self._check_cancel()
                                self._wayland.move_absolute(
                                    p0[0] + (p1[0] - p0[0]) * step / steps,
                                    p0[1] + (p1[1] - p0[1]) * step / steps,
                                )
                                time.sleep(0.01)
                    finally:
                        self._wayland.pointer_button(button, False)
                elif action == "scroll":
                    if params.get("units") not in (None, "wheel_clicks"):
                        raise ValueError("Linux scroll supports integer wheel_clicks only.")
                    origin = params.get("origin")
                    if isinstance(origin, dict) and "x" in origin and "y" in origin:
                        self._wayland.move_absolute(ox + float(origin["x"]), oy + float(origin["y"]))
                    elif "x" in params and "y" in params:
                        self._wayland.move_absolute(ox + float(params["x"]), oy + float(params["y"]))
                    direction = str(params.get("direction", "down")).lower()
                    amount = params.get("amount", 3)
                    if type(amount) is not int or not 1 <= amount <= 100:
                        raise ValueError("scroll amount must be an integer from 1 to 100.")
                    if direction in {"up", "down"}:
                        self._wayland.scroll_discrete("vertical", -amount if direction == "up" else amount)
                    elif direction in {"left", "right"}:
                        self._wayland.scroll_discrete("horizontal", -amount if direction == "left" else amount)
                    else:
                        raise ValueError(f"Unsupported scroll direction: {direction!r}")
            finally:
                for sym in reversed(pressed_mods):
                    try:
                        self._wayland.keyboard_keysym(sym, False)
                    except Exception:
                        pass
        else:
            raise ValueError(f"Unsupported Wayland desktop action: {action}")
        self._synthetic["wayland"] = time.monotonic()
        return {"action": action, "target_id": target.get("id"), "route": "wayland_portal", "applied_at": time.time()}

    def action(self, target, action, params):
        if action.startswith("ui."):
            return self._ui_action(target, action, params)
        if self._is_wayland_target(target):
            return self._wayland_action(target, action, params)
        with self._input_lock:
            self._active_target = dict(target)
            self._physical_interrupted = False
        try:
            # Start the display sensor even for direct backend consumers.
            self.activity(target)
            return self._action(target, action, params)
        finally:
            with self._input_lock:
                for key in list(self._held_keys):
                    try:
                        self._run(target, ["xdotool", "keyup", key])
                    finally:
                        self._held_keys.discard(key)
                for button in list(self._held_buttons):
                    try:
                        self._run(target, ["xdotool", "mouseup", str(button)])
                    finally:
                        self._held_buttons.discard(button)
                self._active_target = None

    def _check_cancel(self):
        if self.cancel.is_set():
            if self._physical_interrupted:
                raise ActivityInterrupted(
                    "Input yielded to physical activity; observe partial effects after idle before continuing."
                )
            raise RuntimeError("Input cancelled; observe the target before continuing.")

    def _type(self, target, text):
        """Type text exactly, including characters the keymap does not contain.

        xdotool binds such a character to a spare key for a single keystroke.
        Applications that reload their keymap late then see no key or the wrong
        one: "Nätive" arrived as "Ntive". Bind those characters first, give
        clients a moment to take the new keymap, type, then release the keys.
        """
        pending = text
        while pending:
            self._check_cancel()
            foreign = [c for c in dict.fromkeys(pending[:32]) if ord(c) > 126]
            spare = []
            if foreign:
                listing = self._run(target, ["xmodmap", "-pke"])
                spare = [row.split()[1] for row in listing.splitlines() if len(row.split()) == 3]
                if not spare:
                    raise NativeCommandError(
                        "This X11 keymap has no spare key for characters outside it.",
                        "Type the remaining text through browser control or the clipboard.",
                    )
            # Stop this chunk before the first character that has no spare key left.
            bound = dict(zip(foreign, spare))
            chunk = pending[:32]
            for index, character in enumerate(chunk):
                if ord(character) > 126 and character not in bound:
                    chunk = chunk[:index]
                    break
            pending = pending[len(chunk):]

            def keymap(symbol):
                # One call per direction; a private desktop has about nineteen spare keys.
                expressions = [f"keycode {key} = {symbol(c)}" for c, key in bound.items() if c in chunk]
                if expressions:
                    self._run(target, ["xmodmap", *[part for e in expressions for part in ("-e", e)]])
                return bool(expressions)

            if keymap(lambda character: f"U{ord(character):04X}"):
                time.sleep(KEYMAP_SETTLE_SECONDS)
            try:
                self._run(target, ["xdotool", "type", "--delay", "1", "--", chunk])
            finally:
                if any(c in bound for c in chunk):
                    # The keystrokes must be consumed under this keymap before it goes.
                    time.sleep(KEYMAP_SETTLE_SECONDS)
                    keymap(lambda character: "NoSymbol")

    def _pointer_action(self, target, action, params):
        geometry = self._geometry(target)
        button = {"left": 1, "middle": 2, "right": 3, "back": 8, "forward": 9}.get(
            params.get("button"), params.get("button", 1)
        )
        if type(button) is not int or button not in {1, 2, 3, 8, 9}:
            raise ValueError("button must be left, middle, right, back or forward.")
        count = params.get("count", 1)
        if type(count) is not int or not 1 <= count <= 3:
            raise ValueError("count must be 1, 2 or 3.")
        mapping = {"Control": "Control_L", "Alt": "Alt_L", "Shift": "Shift_L", "Meta": "Super_L"}
        modifiers = params.get("modifiers", [])
        if not isinstance(modifiers, list) or any(key not in mapping for key in modifiers):
            raise ValueError("modifiers must be a list of Control, Alt, Shift or Meta.")

        def point(value):
            if not isinstance(value, dict):
                raise ValueError("A pointer coordinate needs x and y.")
            x, y = value.get("x"), value.get("y")
            if any(type(v) not in (int, float) or not math.isfinite(v) for v in [x, y]):
                raise ValueError("Pointer coordinates must be finite numbers.")
            if not 0 <= x < geometry["width"] or not 0 <= y < geometry["height"]:
                raise ValueError("Pointer coordinate is outside the selected window; observe again.")
            return round(x + geometry["x"]), round(y + geometry["y"])

        path = params.get("path")
        if action == "drag":
            if path is None:
                path = [
                    {"x": params.get("x"), "y": params.get("y")},
                    {"x": params.get("to_x"), "y": params.get("to_y")},
                ]
            if not isinstance(path, list) or len(path) < 2:
                raise ValueError("drag needs a path with at least two points.")
            points = [point(item) for item in path]
        else:
            location = params.get("origin", params)
            if action == "scroll" and "x" not in location:
                location = {"x": geometry["width"] / 2, "y": geometry["height"] / 2}
            points = [point(location)]
        if action == "scroll":
            unit = params.get("unit", "wheel_clicks")
            if unit != "wheel_clicks" or "delta_x" in params or "delta_y" in params:
                raise ValueError(
                    "X11 scroll supports integer wheel_clicks, not pixel deltas. Use direction/amount or a browser pixel-scroll route."
                )
            direction = params.get("direction")
            if direction is None:
                delta = params.get("delta", params.get("dy", 3))
                direction, amount = ("down" if delta >= 0 else "up"), abs(delta)
            else:
                amount = params.get("amount", 1)
            if direction not in {"up", "down", "left", "right"} or type(amount) is not int or amount < 0:
                raise ValueError("scroll requires up/down/left/right and a nonnegative integer amount.")
            wheel_button = {"up": 4, "down": 5, "left": 6, "right": 7}[direction]

        def check():
            self._check_cancel()
            self._check(target)
            if self._geometry(target) != geometry:
                raise RuntimeError("Selected window moved; observe before a new attempt.")
            if target.get("window_id"):
                active = self._run(target, ["xdotool", "getactivewindow"])
                if int(active) != int(target["window_id"]):
                    raise RuntimeError("Selected window lost focus; no further pointer input was sent.")

        def move(at):
            with self._input_lock:
                check()
                self._run(target, ["xdotool", "mousemove", str(at[0]), str(at[1])])

        try:
            for modifier in modifiers:
                with self._input_lock:
                    check()
                    key = mapping[modifier]
                    self._held_keys.add(key)
                    self._run(target, ["xdotool", "keydown", key])
            move(points[0])
            if action == "scroll":
                for _ in range(amount):
                    with self._input_lock:
                        check()
                        self._run(target, ["xdotool", "click", str(wheel_button)])
            elif action in {"click", "drag"}:
                for _ in range(count if action == "click" else 1):
                    with self._input_lock:
                        check()
                        self._held_buttons.add(button)
                        self._run(target, ["xdotool", "mousedown", str(button)])
                    if action == "drag":
                        for first, last in zip(points, points[1:]):
                            for step in range(1, 11):
                                move(
                                    (
                                        round(first[0] + (last[0] - first[0]) * step / 10),
                                        round(first[1] + (last[1] - first[1]) * step / 10),
                                    )
                                )
                    with self._input_lock:
                        self._run(target, ["xdotool", "mouseup", str(button)])
                        self._held_buttons.discard(button)
        finally:
            # Cleanup never waits for focus/identity/idle admission.
            with self._input_lock:
                for held in list(self._held_buttons):
                    self._run(target, ["xdotool", "mouseup", str(held)])
                    self._held_buttons.discard(held)
                for key in list(self._held_keys):
                    self._run(target, ["xdotool", "keyup", key])
                    self._held_keys.discard(key)

    def _action(self, target, action, params):
        self._check(target)
        self._check_cancel()
        if action == "open":
            argv = params.get("argv")
            if not isinstance(argv, list) or not argv:
                raise ValueError("open requires argv as a nonempty array.")
            proc = subprocess.Popen(
                argv,
                env=self._env(target),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return {"pid": proc.pid, "route": "native_process"}
        if action.startswith("clipboard."):
            if action == "clipboard.read":
                value = self._run(target, ["xclip", "-selection", "clipboard", "-o"])
                return {"text": value, "route": "x11_clipboard"}
            self._run(
                target, ["xclip", "-selection", "clipboard"], capture=False, input=str(params["text"]).encode()
            )
            return {"written": True, "route": "x11_clipboard"}
        if target.get("window_id") and action != "close":
            self._run(target, ["xdotool", "windowactivate", "--sync", str(target["window_id"])])
        if action in {"key", "keys"}:
            keys = params.get("keys", params.get("key"))
            if isinstance(keys, str):
                keys = [keys]
            if not keys:
                raise ValueError("key requires keys, a string or list of xdotool key combinations.")
            repeat = params.get("repeat", 1)
            if type(repeat) is not int or not 1 <= repeat <= 100:
                raise ValueError("repeat must be an integer from 1 to 100.")
            for key in keys * repeat:
                # Normalize complete chord tokens only. Substring replacement
                # corrupts valid X11 keysyms such as BackSpace and KP_Enter.
                aliases = {"Meta": "super", "Enter": "Return", "Space": "space",
                           "Backspace": "BackSpace", "ArrowLeft": "Left", "ArrowRight": "Right",
                           "ArrowUp": "Up", "ArrowDown": "Down"}
                key = "+".join(aliases.get(token, token) for token in str(key).split("+"))
                self._check_cancel()
                self._run(target, ["xdotool", "key", str(key)])
        elif action == "type":
            self._type(target, str(params["text"]))
        elif action in {"click", "hover", "move", "scroll", "drag"}:
            self._pointer_action(target, action, params)
        elif action == "close":
            self._run(target, ["xdotool", "windowclose", str(target["window_id"])])
        elif action != "focus":
            raise ValueError(f"Unsupported native Linux action: {action}")
        self._synthetic[target.get("display", "")] = time.monotonic()
        return {
            "target": target,
            "action": action,
            "route": "native_x11",
            "delivered": True,
            "effect": "Observe to verify the application result.",
        }
