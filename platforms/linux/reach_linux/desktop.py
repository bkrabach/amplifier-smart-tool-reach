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

    def create(self, name="reach", width=1440, height=900, retained=True):
        path = self._path(name)
        existing = path / "desktop.json"
        if existing.exists():
            item = json.loads(existing.read_text())
            if self._alive(item):
                return item
        for binary in ["Xvfb", "xauth", "openbox"]:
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
            for _ in range(30):
                if process.poll() is not None:
                    break
                if Path(f"/tmp/.X11-unix/X{number}").exists():
                    break
                time.sleep(0.1)
            if process.poll() is not None:
                log.close()
                continue
            env = dict(os.environ, DISPLAY=display, XAUTHORITY=str(authority))
            wm = subprocess.Popen(
                ["openbox", "--sm-disable"], env=env, stdout=log, stderr=log, start_new_session=True
            )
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
        raise RuntimeError("No private X display could be started. Inspect the Reach desktop session log.")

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
        metadata.unlink()
        return {"name": name, "closed": True, "state_directory": str(path)}
