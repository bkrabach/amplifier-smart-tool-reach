"""X11 native input/capture. Wayland uses explicit capability reporting."""

import base64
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

from amplifier_reach_linux.activity import InputMonitor
from amplifier_reach_linux.desktop import DesktopManager, x11_env

# How long X11 clients get to take a changed keymap before and after typing with it.
KEYMAP_SETTLE_SECONDS = 0.25


class NativeCommandError(RuntimeError):
    code = "native_command_failed"

    def __init__(self, message, remedy):
        super().__init__(message + " " + remedy)
        self.remedy = remedy


class ActivityInterrupted(RuntimeError):
    code = "activity_interrupted"


class LinuxBackend:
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
            "activity_limits": "XI2 excludes XTEST sources. Amplifier Reach viewer input is reported separately; other synthetic injectors are not physical activity.",
            "input_features": {
                "click_count": True,
                "key_repeat": True,
                "modifiers": True,
                "drag_path": True,
                "scroll_origin": True,
                "scroll_units": ["wheel_clicks"],
                "hover": True,
            },
            "wayland_native": False,
            "wayland_remedy": "Use an Amplifier Reach private desktop or browser protocol on this build.",
            "actions": [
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
            ],
        }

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
        return result

    def foreground(self, display=None):
        display = display or os.getenv("DISPLAY")
        if not display:
            return {"available": False, "reason": "No current X11 display. Select an explicit private display or use browser control."}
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

    def close(self):
        self.release_inputs()
        for monitor in list(self._monitors.values()):
            monitor.close()
        self._monitors.clear()

    def action(self, target, action, params):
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
