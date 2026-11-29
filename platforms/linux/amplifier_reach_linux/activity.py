"""Display-local physical input from XI2; XTEST and Amplifier Reach viewer input stay separate."""

import re
import shutil
import subprocess
import threading
import time


class InputMonitor:
    def __init__(self, env, on_activity):
        self.env = env
        self.on_activity = on_activity
        self.last_activity = time.monotonic()
        self.synthetic_devices = set()
        self.held = set()
        self.process = None
        self._raw = False
        self._event = None
        self._closed = threading.Event()
        for binary in ("xinput", "stdbuf", "xprintidle"):
            if not shutil.which(binary):
                raise RuntimeError(f"{binary} is missing. Run reach setup linux-desktop.")
        self._refresh_devices()
        idle = subprocess.run(["xprintidle"], env=env, capture_output=True, text=True, timeout=3, check=True)
        self.last_activity -= max(0, float(idle.stdout.strip()) / 1000)
        self.process = subprocess.Popen(
            ["stdbuf", "-oL", "xinput", "test-xi2", "--root"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        self.thread = threading.Thread(target=self._read, name="reach-x11-activity", daemon=True)
        self.thread.start()

    def _refresh_devices(self):
        output = subprocess.run(
            ["xinput", "list", "--short"],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=3,
            check=True,
        ).stdout
        # Master devices report the actual source in parentheses. Ignore only the
        # server's XTEST source devices, never all events from a master keyboard.
        self.synthetic_devices = {
            int(match.group(1))
            for line in output.splitlines()
            if "XTEST" in line and (match := re.search(r"\bid=(\d+)", line))
        }
        if not self.synthetic_devices:
            raise RuntimeError("X11 did not identify its XTEST sources; physical attribution is unavailable.")
        physical_sources = {
            int(match.group(1))
            for line in output.splitlines()
            if "slave" in line and "XTEST" not in line and (match := re.search(r"\bid=(\d+)", line))
        }
        held = set()
        for source in physical_sources:
            state = subprocess.run(
                ["xinput", "query-state", str(source)],
                env=self.env,
                capture_output=True,
                text=True,
                timeout=3,
            )
            for kind, detail in re.findall(r"(key|button)\[(\d+)\]=down", state.stdout):
                held.add((source, kind, int(detail)))
        self.held = held

    def _line(self, line):
        if line.startswith("EVENT type"):
            event = re.search(r"\((Raw\w+)\)", line)
            self._event = {"kind": event.group(1)} if event else None
            self._raw = bool(
                re.search(r"\(Raw(?:KeyPress|KeyRelease|ButtonPress|ButtonRelease|Motion)\)", line)
            )
            if "HierarchyChanged" in line:
                self._refresh_devices()
        elif self._raw and (match := re.search(r"device:\s*(\d+)\s*\((\d+)\)", line)):
            self._raw = False
            source = int(match.group(2))
            self._event["source"] = source
            if source not in self.synthetic_devices:
                self.last_activity = time.monotonic()
                self.on_activity()
        elif self._event and (match := re.search(r"detail:\s*(\d+)", line)):
            source = self._event.get("source")
            if source is not None and source not in self.synthetic_devices:
                event = self._event["kind"]
                kind = "key" if "Key" in event else "button"
                key = (source, kind, int(match.group(1)))
                if event.endswith("Press"):
                    self.held.add(key)
                elif event.endswith("Release"):
                    self.held.discard(key)

    def _read(self):
        try:
            for line in self.process.stdout:
                if self._closed.is_set():
                    break
                self._line(line)
        except (OSError, ValueError, subprocess.SubprocessError):
            # A dead/unreadable sensor is reported by alive; it never grants idle.
            self._closed.set()
        finally:
            if self.process.poll() is None:
                self.process.terminate()

    @property
    def alive(self):
        return not self._closed.is_set() and self.process.poll() is None and self.thread.is_alive()

    def close(self):
        self._closed.set()
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=2)
        if self.process and self.process.stdout:
            self.process.stdout.close()
        if getattr(self, "thread", None) and self.thread is not threading.current_thread():
            self.thread.join(timeout=2)
