"""X11 native input/capture. Wayland uses explicit capability reporting."""

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from PIL import Image

from reach_linux.activity import InputMonitor
from reach_linux.desktop import DesktopManager


class LinuxBackend:
    def __init__(self, state_dir=None):
        self.state_dir = Path(state_dir or Path.home() / ".local/state/reach")
        self.cancel = threading.Event()
        self._synthetic = {}
        self._monitors = {}
        self._active_target = None
        self._held_buttons = set()
        self._input_lock = threading.RLock()

    def set_cancel_event(self, event):
        self.cancel = event

    def capabilities(self):
        return {
            "platform": "linux",
            "backend": "x11",
            "native_input": bool(shutil.which("xdotool")),
            "capture": bool(shutil.which("scrot")),
            "private_desktops": bool(shutil.which("Xvfb")),
            "accessibility": False,
            "activity_sensor": "xinput_xi2_raw" if shutil.which("xinput") else "idle_fallback",
            "activity_limits": "XI2 excludes XTEST sources. Reach viewer input is reported separately; other synthetic injectors are not physical activity.",
            "wayland_native": False,
            "wayland_remedy": "Use a Reach private desktop or browser protocol on this build.",
            "actions": [
                "key",
                "keys",
                "type",
                "click",
                "scroll",
                "drag",
                "focus",
                "open",
                "close",
                "clipboard.read",
                "clipboard.write",
            ],
        }

    def _env(self, target):
        env = dict(os.environ)
        display = target.get("display", env.get("DISPLAY"))
        if not display:
            raise RuntimeError(
                "No X11 display is selected. Create a private desktop with reach call environment.create."
            )
        env["DISPLAY"] = display
        if target.get("xauthority"):
            env["XAUTHORITY"] = target["xauthority"]
        return env

    def _run(self, target, argv, **kw):
        if not shutil.which(argv[0]):
            raise RuntimeError(f"{argv[0]} is missing. Run reach setup linux-desktop.")
        done = subprocess.run(argv, env=self._env(target), capture_output=True, timeout=15, **kw)
        if done.returncode:
            raise RuntimeError(
                done.stderr.decode(errors="replace").strip() or f"{argv[0]} exited {done.returncode}"
            )
        return done.stdout.decode(errors="replace").strip()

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
            try:
                windows = self._run(
                    desktop, ["xdotool", "search", "--onlyvisible", "--name", "."]
                ).splitlines()
            except RuntimeError:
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
                except (RuntimeError, OSError, ValueError):
                    continue
        return result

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

    def observe(self, target, screenshot=True):
        self._check(target)
        geometry = self._geometry(target)
        result = {
            "target": target,
            "geometry": geometry,
            "captured_at": time.time(),
            "route": "x11_screen",
            "accessibility": {"supported": False},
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
                with self._input_lock:
                    active = self._active_target
                    if active is not None and self._env(active)["DISPLAY"] == display:
                        self.cancel.set()

            monitor = InputMonitor(env, on_activity)
            self._monitors[display] = monitor
            return monitor

    def activity(self, target):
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
        # Release only Reach-held input on its active display. Releasing all
        # modifiers or all private displays can interfere with another caller.
        with self._input_lock:
            if self._active_target is not None:
                for button in list(self._held_buttons):
                    try:
                        self._run(self._active_target, ["xdotool", "mouseup", str(button)])
                    except RuntimeError:
                        pass
                    self._held_buttons.discard(button)

    def close(self):
        self.release_inputs()
        for monitor in list(self._monitors.values()):
            monitor.close()
        self._monitors.clear()

    def action(self, target, action, params):
        with self._input_lock:
            self._active_target = dict(target)
        try:
            # Start the display sensor even for direct backend consumers.
            self.activity(target)
            return self._action(target, action, params)
        finally:
            with self._input_lock:
                for button in list(self._held_buttons):
                    try:
                        self._run(target, ["xdotool", "mouseup", str(button)])
                    finally:
                        self._held_buttons.discard(button)
                self._active_target = None

    def _action(self, target, action, params):
        self._check(target)
        if self.cancel.is_set():
            raise RuntimeError("Input cancelled; observe the target before continuing.")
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
            self._run(target, ["xclip", "-selection", "clipboard"], input=str(params["text"]).encode())
            return {"written": True, "route": "x11_clipboard"}
        if target.get("window_id") and action != "close":
            self._run(target, ["xdotool", "windowactivate", "--sync", str(target["window_id"])])
        if action in {"key", "keys"}:
            keys = params.get("keys", params.get("key"))
            if isinstance(keys, str):
                keys = [keys]
            if not keys:
                raise ValueError("key requires keys, a string or list of xdotool key combinations.")
            for key in keys:
                if self.cancel.is_set():
                    raise RuntimeError("Key sequence yielded to user activity or Stop.")
                self._run(target, ["xdotool", "key", str(key)])
        elif action == "type":
            for chunk in [str(params["text"])[i : i + 32] for i in range(0, len(str(params["text"])), 32)]:
                if self.cancel.is_set():
                    raise RuntimeError("Typing yielded to user activity or Stop.")
                self._run(target, ["xdotool", "type", "--delay", "1", "--", chunk])
        elif action == "click":
            geometry = self._geometry(target)
            x, y = int(params["x"]) + geometry["x"], int(params["y"]) + geometry["y"]
            self._run(
                target,
                ["xdotool", "mousemove", "--sync", str(x), str(y), "click", str(params.get("button", 1))],
            )
        elif action == "scroll":
            delta = int(params.get("delta", params.get("dy", 3)))
            for _ in range(min(abs(delta), 100)):
                if self.cancel.is_set():
                    raise RuntimeError("Scroll yielded to user activity or Stop.")
                self._run(target, ["xdotool", "click", "5" if delta > 0 else "4"])
        elif action == "drag":
            g = self._geometry(target)
            self._run(
                target,
                [
                    "xdotool",
                    "mousemove",
                    str(int(params["x"]) + g["x"]),
                    str(int(params["y"]) + g["y"]),
                    "mousedown",
                    "1",
                ],
            )
            with self._input_lock:
                self._held_buttons.add(1)
            try:
                for n in range(1, 11):
                    if self.cancel.is_set():
                        raise RuntimeError("Drag yielded to user activity or Stop.")
                    x = params["x"] + (params["to_x"] - params["x"]) * n / 10 + g["x"]
                    y = params["y"] + (params["to_y"] - params["y"]) * n / 10 + g["y"]
                    self._run(target, ["xdotool", "mousemove", str(int(x)), str(int(y))])
            finally:
                with self._input_lock:
                    if 1 in self._held_buttons:
                        self._run(target, ["xdotool", "mouseup", "1"])
                        self._held_buttons.discard(1)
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
