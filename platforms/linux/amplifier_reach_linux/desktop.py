"""Small, reconnectable X11 sessions; not a container or VM orchestrator."""

import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import time
from pathlib import Path

# Names through which a program finds the desktop session the helper itself was started in.
# A program started for one X display must not find that session: a toolkit that prefers
# Wayland would open its window there, where the person works, and not on its display.
_OWN_SESSION = ("WAYLAND_DISPLAY", "WAYLAND_SOCKET", "SESSION_MANAGER", "DESKTOP_STARTUP_ID", "XDG_ACTIVATION_TOKEN")
# What the common toolkits read to choose X11. Leaving WAYLAND_DISPLAY out does not decide
# it alone: a compositor that listens under the default name is found without it.
_X11_CHOICE = {
    "XDG_SESSION_TYPE": "x11",
    "GDK_BACKEND": "x11",
    "QT_QPA_PLATFORM": "xcb",
    "SDL_VIDEODRIVER": "x11",
    "CLUTTER_BACKEND": "x11",
    "MOZ_ENABLE_WAYLAND": "0",
    "ELECTRON_OZONE_PLATFORM_HINT": "x11",
}
# The same choice for a Chromium browser, which also takes it as an argument.
X11_BROWSER_ARGS = ("--ozone-platform=x11",)


def x11_env(display=None, xauthority=None, base=None):
    """The environment of a program that belongs on one X display and nowhere else."""
    env = dict(os.environ if base is None else base)
    for name in _OWN_SESSION:
        env.pop(name, None)
    env.update(_X11_CHOICE)
    if display:
        env["DISPLAY"] = display
    if xauthority:
        env["XAUTHORITY"] = str(xauthority)
    return env


class DesktopManager:
    def __init__(self, state_dir):
        self.root = Path(state_dir).expanduser().resolve() / "desktops"
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)

    def _path(self, name):
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", name):
            raise ValueError("Desktop names use 1–64 letters, digits, underscores or hyphens.")
        return self.root / name

    def list(self):
        result = []
        for path in sorted(self.root.glob("*/desktop.json")):
            item = json.loads(path.read_text())
            item["running"] = self._alive(item)
            result.append(item)
        return result

    @staticmethod
    def _alive(item):
        try:
            cmd = Path(f"/proc/{item['pid']}/cmdline").read_bytes().decode().split("\0")
            return item["display"] in cmd and "Xvfb" in Path(cmd[0]).name
        except (OSError, KeyError):
            return False

    @staticmethod
    def _display_env(display, authority):
        # The private window manager is not a continuation of the helper's desktop session.
        return x11_env(display, authority)

    @staticmethod
    def _ready(env, *, window_manager=False):
        argv = ["xprop", "-root"]
        if window_manager:
            argv.extend(["_NET_SUPPORTING_WM_CHECK", "_NET_SUPPORTED"])
        try:
            probe = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            return False
        if probe.returncode:
            return False
        if not window_manager:
            return True
        return (
            bool(re.search(r"_NET_SUPPORTING_WM_CHECK.*0x[1-9a-fA-F]", probe.stdout))
            and "_NET_ACTIVE_WINDOW" in probe.stdout
        )

    @classmethod
    def _wait_ready(cls, env, process, wm=None, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if process.poll() is not None or (wm is not None and wm.poll() is not None):
                return False
            if cls._ready(env, window_manager=wm is not None):
                return True
            time.sleep(0.03)
        return False

    @staticmethod
    def _stop_started(process):
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)

    @staticmethod
    def _collect(item):
        """Take the finished display server and window manager out of the process table.

        When this helper started them they stay there as finished entries until it asks how
        they ended. After a helper restart they are not its children, and there is nothing to do.
        """
        for key in ("pid", "wm_pid"):
            for _ in range(20):
                try:
                    done, _status = os.waitpid(int(item[key]), os.WNOHANG)
                except (ChildProcessError, KeyError, TypeError, ValueError, OSError):
                    break
                if done:
                    break
                time.sleep(0.05)

    @staticmethod
    def _startup_error(path, stage):
        log = path / "session.log"
        detail = (
            log.read_text(errors="replace")[-2000:].strip() if log.exists() else "No session log was written."
        )
        return RuntimeError(f"Private desktop {stage} did not become ready. Inspect {log}. {detail}")

    def create(self, name="amplifier-reach", width=1440, height=900, retained=True):
        path = self._path(name)
        existing = path / "desktop.json"
        if existing.exists():
            item = json.loads(existing.read_text())
            if self._alive(item):
                if not self._ready(
                    self._display_env(item["display"], item["xauthority"]), window_manager=True
                ):
                    raise self._startup_error(path, "window manager")
                return item
        for binary in ["Xvfb", "xauth", "openbox", "xprop"]:
            if not shutil.which(binary):
                raise RuntimeError(
                    f"{binary} is missing. Run reach setup linux-desktop to install the private-desktop prerequisites."
                )
        width, height = int(width), int(height)
        if not (320 <= width <= 7680 and 240 <= height <= 4320):
            raise ValueError("Desktop dimensions must be within 320x240 and 7680x4320.")
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        authority = path / "Xauthority"
        for number in range(100, 300):
            if Path(f"/tmp/.X11-unix/X{number}").exists() or Path(f"/tmp/.X{number}-lock").exists():
                continue
            display = f":{number}"
            subprocess.run(
                ["xauth", "-f", str(authority), "add", display, ".", secrets.token_hex(16)],
                check=True,
                capture_output=True,
            )
            authority.chmod(0o600)
            log = (path / "session.log").open("ab")
            process = subprocess.Popen(
                [
                    "Xvfb",
                    display,
                    "-screen",
                    "0",
                    f"{width}x{height}x24",
                    "-nolisten",
                    "tcp",
                    "-noreset",
                    "-auth",
                    str(authority),
                ],
                stdout=log,
                stderr=log,
                start_new_session=True,
            )
            env = self._display_env(display, authority)
            if not self._wait_ready(env, process):
                self._stop_started(process)
                log.close()
                raise self._startup_error(path, "X server")
            wm = None
            try:
                wm = subprocess.Popen(
                    ["openbox", "--sm-disable"], env=env, stdout=log, stderr=log, start_new_session=True
                )
                if not self._wait_ready(env, process, wm):
                    raise self._startup_error(path, "window manager")
            except BaseException:
                self._stop_started(wm)
                self._stop_started(process)
                log.close()
                raise
            log.close()
            item = {
                "id": f"desktop:{name}",
                "session_id": secrets.token_hex(16),
                "kind": "desktop",
                "name": name,
                "display": display,
                "xauthority": str(authority),
                "pid": process.pid,
                "wm_pid": wm.pid,
                "width": width,
                "height": height,
                "retained": bool(retained),
                "created": time.time(),
                "private": True,
            }
            existing.write_text(json.dumps(item, indent=2))
            return item
        raise RuntimeError("No private X display could be started. Inspect the Amplifier Reach desktop session log.")

    def close(self, name):
        path = self._path(name)
        metadata = path / "desktop.json"
        if not metadata.exists():
            return {"name": name, "closed": True}
        item = json.loads(metadata.read_text())
        if self._alive(item):
            # Terminating the display closes its clients; do not kill arbitrary reused PIDs.
            os.kill(item["pid"], signal.SIGTERM)
            for _ in range(30):
                if not self._alive(item):
                    break
                time.sleep(0.1)
        running = self._alive(item)
        if running:
            raise RuntimeError("The private display has not exited; its state is retained for inspection.")
        self._collect(item)
        metadata.unlink()
        return {"name": name, "closed": True, "state_directory": str(path)}
