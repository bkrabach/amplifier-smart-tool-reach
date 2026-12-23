"""Model-free native macOS control through the bundled Swift helper.

The helper runs in the logged-in user's session. JSON request IDs let a Stop
interrupt an in-flight gesture without waiting for that gesture's reply.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import uuid
from pathlib import Path

from amplifier_reach.native_input import INPUT_PROTOCOL_FEATURES, input_requirements

MACOS_PERMISSION_KINDS = frozenset(
    {"all", "accessibility", "screen_capture", "input_monitoring", "files_and_folders"}
)


class NativeInputError(RuntimeError):
    def __init__(self, message, code=None, details=None):
        super().__init__(message)
        self.code = code
        if isinstance(details, dict):
            self.details = dict(details)
        else:
            self.details = {"effect": "none"} if code == "unsupported" else {}


class MacOSBackend:
    # Static protocol declarations: health probes must never launch/compile the helper.
    input_protocol_features = INPUT_PROTOCOL_FEATURES

    def __init__(self, state_dir: Path | None = None):
        self.state_dir = Path(state_dir or Path.home() / ".reach" / "macos")
        self._process = None
        self._reader_closed = False
        self._pending: dict[str, tuple[queue.Queue, subprocess.Popen]] = {}
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._cancel = threading.Event()

    def set_cancel_event(self, event: threading.Event) -> None:
        self._cancel = event

    def _helper_path(self) -> Path:
        configured = os.environ.get("AMPLIFIER_REACH_MACOS_HELPER")
        if configured:
            path = Path(configured).expanduser()
            if not path.is_file():
                raise RuntimeError(f"Amplifier Reach macOS helper does not exist: {path}")
            return path
        # The app's CLI can also be invoked directly, without the launcher's
        # environment. Find its own nested helper before considering a compiler.
        for parent in Path(sys.executable).resolve().parents:
            if parent.suffix == ".app":
                nested = (
                    parent
                    / "Contents"
                    / "Helpers"
                    / "Amplifier Reach Control.app"
                    / "Contents"
                    / "MacOS"
                    / "amplifier-reach-macos-helper"
                )
                if nested.is_file():
                    return nested
        bundled = Path(__file__).parent / "bin" / "amplifier-reach-macos-helper"
        if bundled.is_file():
            return bundled
        source = Path(__file__).parent / "native" / "AmplifierReachMacOS.swift"
        cached = self.state_dir / "native" / "amplifier-reach-macos-helper"
        if not cached.is_file() or cached.stat().st_mtime < source.stat().st_mtime:
            cached.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            building = cached.with_name(f".build-{uuid.uuid4().hex}")
            try:
                result = subprocess.run(
                    ["/usr/bin/xcrun", "swiftc", "-O", "-o", str(building), str(source)],
                    capture_output=True,
                    text=True,
                    timeout=180,
                )
                if result.returncode:
                    raise RuntimeError(
                        "Cannot build Amplifier Reach's native helper. Install Apple's command-line tools or use a packaged helper. "
                        + result.stderr[-2000:]
                    )
                building.replace(cached)
            finally:
                building.unlink(missing_ok=True)
        return cached

    def _start(self) -> None:
        with self._lock:
            if self._process is not None and self._process.poll() is None and not self._reader_closed:
                return
            # Pipe EOF can precede the OS publishing the process exit status,
            # especially on Windows. Fence that transport immediately instead
            # of sending a new request through its closed stdin pipe.
            if self._process is not None and self._reader_closed and self._process.poll() is None:
                try:
                    self._process.stdin.close()
                except OSError:
                    pass
                try:
                    self._process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    self._process.terminate()
                    self._process.wait(timeout=3)
            if sys.platform != "darwin":
                raise RuntimeError(
                    "The macOS backend must run on the target Mac, in its logged-in user session"
                )
            self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            self._process = subprocess.Popen(
                [str(self._helper_path())],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
            self._reader_closed = False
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
                if self._process is process:
                    self._reader_closed = True
                waiters = [entry[0] for entry in self._pending.values() if entry[1] is process]
            for waiter in waiters:
                waiter.put(
                    {
                        "error": "Native helper disconnected; an in-flight mutation may have happened. Observe before retrying."
                    }
                )

    def _request(self, method: str, *, target=None, action=None, params=None, timeout=45.0):
        if method == "release_inputs":
            with self._lock:
                process = self._process
                if process is None or self._reader_closed or process.poll() is not None:
                    return {"released": False, "helper_disconnected": True}
        else:
            self._start()
            with self._lock:
                process = self._process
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
            self._pending[request_id] = (waiter, process)
        try:
            with self._write_lock:
                process.stdin.write(json.dumps(request, allow_nan=False) + "\n")
                process.stdin.flush()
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
                    raise RuntimeError(
                        "Native helper timed out; delivery is uncertain. Observe before retrying."
                    )
                try:
                    reply = waiter.get(timeout=min(0.05, remaining))
                except queue.Empty:
                    continue
                if reply.get("error"):
                    raise NativeInputError(
                        reply["error"],
                        reply.get("error_code"),
                        reply.get("error_details"),
                    )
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

    def request_permissions(self, kind: str = "all") -> dict:
        if kind not in MACOS_PERMISSION_KINDS:
            valid = ", ".join(sorted(MACOS_PERMISSION_KINDS))
            raise ValueError(f"Unknown macOS permission kind: {kind!r}; expected one of {valid}")
        return self._request("request_permissions", params={"kind": kind})

    def displays(self) -> list[dict]:
        return self._request("displays")

    def targets(self) -> list[dict]:
        return self._request("targets")

    def foreground(self) -> dict:
        return self._request("foreground")

    def observe(
        self,
        target: dict,
        screenshot: bool = True,
        *,
        accessibility: bool = True,
        detail: str | None = None,
        exclude_window_ids: list[int] | None = None,
        denylist: list[str] | None = None,
    ) -> dict:
        params: dict = {
            "screenshot": screenshot,
            "accessibility": accessibility,
        }
        if detail is not None:
            params["detail"] = detail
        if exclude_window_ids:
            params["exclude_window_ids"] = list(exclude_window_ids)
        if denylist:
            params["denylist"] = list(denylist)
        return self._request("observe", target=target, params=params)

    def input_scope(self, target: dict, action: str, params: dict) -> str:
        if action in {"accessibility", "set_value", "window_close", "window_minimize"}:
            return "target"
        if action in {"clipboard_read", "clipboard_write", "clipboard_capture", "app_open"}:
            return "none"
        return "desktop"

    def action(self, target: dict, action: str, params: dict) -> dict:
        params = {} if params is None else params
        if self._cancel.is_set():
            raise RuntimeError("Amplifier Reach action cancelled before dispatch")
        # A configured/packaged helper can be older than this Python adapter.
        # Never let it silently ignore safety-relevant new drag arguments or
        # newer clipboard image operations.
        requirements = input_requirements(action, params)
        clipboard_image_requested = action == "clipboard_capture" or (
            action == "clipboard_write"
            and isinstance(params, dict)
            and any(params.get(key) is not None for key in ("image_path", "png_base64"))
        )
        if requirements or clipboard_image_requested:
            capabilities = self.capabilities()
            if (
                any(capabilities.get(name) is not True for name in requirements)
                or (action == "hold" and "hold" not in capabilities.get("actions", []))
            ):
                raise NativeInputError("Configured helper does not support this input primitive", "unsupported")
            if clipboard_image_requested:
                if (
                    capabilities.get("clipboard_image") is not True
                    or (
                        action == "clipboard_capture"
                        and "clipboard_capture" not in capabilities.get("actions", [])
                    )
                ):
                    raise NativeInputError(
                        "Configured helper does not support clipboard image operations", "unsupported"
                    )
                if action == "clipboard_capture":
                    kind = target.get("kind") if isinstance(target, dict) else None
                    if kind == "display" and capabilities.get("display_capture") is not True:
                        raise NativeInputError(
                            "Configured helper does not support display capture", "unsupported"
                        )
                    if kind == "region" and capabilities.get("region_capture") is not True:
                        raise NativeInputError(
                            "Configured helper does not support region capture", "unsupported"
                        )
                    if (
                        isinstance(params, dict)
                        and params.get("exclude_window_ids")
                        and params.get("include_overlays") is not True
                        and capabilities.get("overlay_exclusion") is not True
                    ):
                        raise NativeInputError(
                            "Configured helper does not support overlay exclusion", "unsupported"
                        )
        if "denylist" in params:
            params = {**params, "denylist": list(params["denylist"] or [])}
        return self._request("action", target=target, action=action, params=params)

    def physical_activity(self, target=None):
        """Read desktop attribution; never request a permission or focus an app."""
        activity = self._request("activity", target={})
        available = bool(activity.get("input_monitoring"))
        return {
            "available": available,
            "idle_seconds": activity.get("desktop_idle_seconds", 0.0) if available else 0.0,
            "source": activity.get("attribution", "macos_sensor_unavailable"),
            "activity_marker": activity.get("activity_marker") if available else None,
            "held_input": bool(activity.get("held_input")),
            "own_input_excluded": available,
        }

    def activity(self, target: dict) -> dict:
        return self._request("activity", target=target)

    def release_inputs(self) -> None:
        if self._process is not None and self._process.poll() is None:
            result = self._request("release_inputs", timeout=5)
            if result.get("released") is False:
                raise NativeInputError(f"Native input cleanup is incomplete: {result}", "input_cleanup_failed")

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
