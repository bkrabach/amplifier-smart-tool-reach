"""Model-free native macOS control through the bundled Swift helper.

The helper runs in the logged-in user's session. JSON request IDs let a Stop
interrupt an in-flight gesture without waiting for that gesture's reply.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import uuid


class MacOSBackend:
    def __init__(self, state_dir: Path | None = None):
        self.state_dir = Path(state_dir or Path.home() / ".reach" / "macos")
        self._process = None
        self._pending: dict[str, tuple[queue.Queue, subprocess.Popen]] = {}
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._cancel = threading.Event()

    def set_cancel_event(self, event: threading.Event) -> None:
        self._cancel = event

    def _helper_path(self) -> Path:
        configured = os.environ.get("REACH_MACOS_HELPER")
        if configured:
            path = Path(configured).expanduser()
            if not path.is_file():
                raise RuntimeError(f"Reach macOS helper does not exist: {path}")
            return path
        # The app's CLI can also be invoked directly, without the launcher's
        # environment. Find its own nested helper before considering a compiler.
        for parent in Path(sys.executable).resolve().parents:
            if parent.suffix == ".app":
                nested = parent / "Contents" / "Helpers" / "Reach Control.app" / "Contents" / "MacOS" / "reach-macos-helper"
                if nested.is_file():
                    return nested
        bundled = Path(__file__).parent / "bin" / "reach-macos-helper"
        if bundled.is_file():
            return bundled
        source = Path(__file__).parent / "native" / "ReachMacOS.swift"
        cached = self.state_dir / "native" / "reach-macos-helper"
        if not cached.is_file() or cached.stat().st_mtime < source.stat().st_mtime:
            cached.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            building = cached.with_name(f".build-{uuid.uuid4().hex}")
            try:
                result = subprocess.run(
                    ["/usr/bin/xcrun", "swiftc", "-O", "-o", str(building), str(source)],
                    capture_output=True, text=True, timeout=180,
                )
                if result.returncode:
                    raise RuntimeError("Cannot build Reach's native helper. Install Apple's command-line tools or use a packaged helper. " + result.stderr[-2000:])
                building.replace(cached)
            finally:
                building.unlink(missing_ok=True)
        return cached

    def _start(self) -> None:
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                return
            if sys.platform != "darwin":
                raise RuntimeError("The macOS backend must run on the target Mac, in its logged-in user session")
            self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            self._process = subprocess.Popen(
                [str(self._helper_path())], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1,
            )
            process = self._process
            threading.Thread(target=self._read, args=(process,), daemon=True).start()

    def _read(self, process) -> None:
        try:
            for line in process.stdout:
                try:
                    reply = json.loads(line)
                    with self._lock:
                        entry = self._pending.get(reply.get("id"))
                    if entry and entry[1] is process:
                        entry[0].put(reply)
                except (ValueError, TypeError):
                    continue
        finally:
            with self._lock:
                waiters = [entry[0] for entry in self._pending.values() if entry[1] is process]
            for waiter in waiters:
                waiter.put({"error": "Native helper disconnected; an in-flight mutation may have happened. Observe before retrying."})

    def _request(self, method: str, *, target=None, action=None, params=None, timeout=45.0):
        self._start()
        request_id = uuid.uuid4().hex
        waiter: queue.Queue = queue.Queue()
        request = {"id": request_id, "method": method}
        if target is not None:
            request["target"] = target
        if action is not None:
            request["action"] = action
        if params is not None:
            request["params"] = params
        with self._lock:
            self._pending[request_id] = (waiter, self._process)
        try:
            with self._write_lock:
                self._process.stdin.write(json.dumps(request, allow_nan=False) + "\n")
                self._process.stdin.flush()
            import time
            deadline = time.monotonic() + timeout
            cancellation_sent = False
            while True:
                if method == "action" and self._cancel.is_set() and not cancellation_sent:
                    cancellation_sent = True
                    self._send_release()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._send_release()
                    raise RuntimeError("Native helper timed out; delivery is uncertain. Observe before retrying.")
                try:
                    reply = waiter.get(timeout=min(.05, remaining))
                except queue.Empty:
                    continue
                if reply.get("error"):
                    raise RuntimeError(reply["error"])
                return reply.get("result")
        except (BrokenPipeError, OSError) as exc:
            raise RuntimeError("Native helper connection failed; observe before retrying a mutation") from exc
        finally:
            with self._lock:
                self._pending.pop(request_id, None)

    def _send_release(self) -> None:
        if self._process is None or self._process.poll() is not None:
            return
        with self._write_lock:
            self._process.stdin.write(json.dumps({"id": uuid.uuid4().hex, "method": "release_inputs"}) + "\n")
            self._process.stdin.flush()

    def capabilities(self) -> dict:
        return self._request("capabilities")

    def targets(self) -> list[dict]:
        return self._request("targets")

    def observe(self, target: dict, screenshot: bool = True) -> dict:
        return self._request("observe", target=target, params={"screenshot": screenshot})

    def input_scope(self, target: dict, action: str, params: dict) -> str:
        if action in {"accessibility", "set_value", "window_close", "window_minimize"}:
            return "target"
        if action in {"clipboard_read", "clipboard_write", "app_open"}:
            return "none"
        return "desktop"

    def action(self, target: dict, action: str, params: dict) -> dict:
        if self._cancel.is_set():
            raise RuntimeError("Reach action cancelled before dispatch")
        return self._request("action", target=target, action=action, params=params)

    def activity(self, target: dict) -> dict:
        return self._request("activity", target=target)

    def release_inputs(self) -> None:
        if self._process is not None and self._process.poll() is None:
            self._request("release_inputs", timeout=5)

    def close(self) -> None:
        process = self._process
        if process is not None and process.poll() is None:
            try:
                self.release_inputs()
            finally:
                process.stdin.close()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.terminate()
        self._process = None
