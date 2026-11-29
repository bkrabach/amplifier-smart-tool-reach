"""One execution path for local, remote, scripted and agent-driven operations."""

import asyncio
import base64
import inspect
import json
import math
import platform
import subprocess
import threading
import time
import uuid
from contextvars import ContextVar
from pathlib import Path

from reach import __version__
from reach.errors import ReachError
from reach.state import Store

READ_ACTIONS = {"clipboard.read", "query", "evaluate", "eval", "read", "text", "screenshot", "get_zoom"}


class Engine:
    def __init__(self, state_dir=None, backend=None, *, idle_seconds=2.0):
        self.store = Store(state_dir)
        self.idle_seconds = idle_seconds
        self.backend = backend
        self.browser = None
        self.environments = None
        self._locks = {}
        self._activity = {}
        self._cancel = threading.Event()
        self._native_scopes = set()
        self._browser_stop_snapshot = ContextVar("reach_browser_stop_snapshot", default=None)
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="reach-control", daemon=True)
        self._thread.start()

    def native(self):
        if self.backend is None:
            if platform.system() == "Darwin":
                from reach_macos.backend import MacOSBackend as Backend
            elif platform.system() == "Windows":
                from reach_windows.backend import WindowsBackend as Backend
            else:
                from reach_linux.backend import LinuxBackend as Backend
            self.backend = Backend(state_dir=self.store.path)
        if hasattr(self.backend, "set_cancel_event"):
            self.backend.set_cancel_event(self._cancel)
        return self.backend

    def browsers(self):
        if self.browser is None:
            from reach.browser import BrowserManager

            self.browser = BrowserManager(self.store.path)
            if hasattr(self.browser, "set_stop_checker"):
                self.browser.set_stop_checker(
                    lambda target: self._check_control(
                        [str(target.get("id", "device"))], self._browser_stop_snapshot.get()
                    )
                )
        return self.browser

    def desktops(self):
        if platform.system() != "Linux":
            raise ReachError(
                "unsupported", "Private desktop creation runs on a Linux target. Connect to a Linux helper."
            )
        if self.environments is None:
            from reach_linux.desktop import DesktopManager

            self.environments = DesktopManager(self.store.path)
        return self.environments

    def call(self, method, params=None, *, request_id=None):
        return asyncio.run_coroutine_threadsafe(
            self.acall(method, params, request_id=request_id), self._loop
        ).result()

    async def _invoke(self, function, *args, **kwargs):
        if inspect.iscoroutinefunction(function):
            return await function(*args, **kwargs)
        return await asyncio.to_thread(function, *args, **kwargs)

    async def _target(self, target, native=False):
        if isinstance(target, dict):
            return target
        if not target:
            return {}
        backend = self.native() if native else self.browsers()
        targets = await self._invoke(backend.targets)
        match = next((t for t in targets if str(t.get("id")) == str(target)), None)
        if not match:
            raise ReachError(
                "target_missing",
                "The selected target no longer exists. List targets and select the intended one again.",
            )
        return match

    def _check_control(self, scopes, snapshot=None):
        self.store.check_stopped(scopes)
        if snapshot and any(
            self.store.status(scope)["generation"] != generation for scope, generation in snapshot.items()
        ):
            raise ReachError(
                "cancelled",
                "This request was cancelled by a Stop. Observe current state before submitting new work.",
            )

    async def _wait_ready(
        self,
        target,
        scopes,
        native,
        action,
        arguments,
        wait_seconds,
        snapshot=None,
        viewer_activity=None,
        browser_activity=False,
    ):
        start = time.monotonic()
        waited = False
        while True:
            self._check_control(scopes, snapshot)
            scope = scopes[0]
            reported = self._activity.get(scope, 0)
            # A direct viewer gesture reports activity to pause automation. It
            # must not pause itself on that same report. Actual OS activity and
            # any later viewer report still apply, as does every explicit Stop.
            if viewer_activity is not None and viewer_activity == reported:
                reported = 0
            activity_age = time.monotonic() - max(reported, self._activity.get("device", 0))
            idle = activity_age
            if native:
                backend = self.native()
                required = (
                    backend.input_scope(target, action, arguments)
                    if hasattr(backend, "input_scope")
                    else "desktop"
                )
                if required != "none":
                    activity = await self._invoke(backend.activity, target)
                    field = "desktop_idle_seconds" if required == "desktop" else "target_idle_seconds"
                    idle = min(idle, float(activity.get(field, activity.get("idle_seconds", 0))))
            elif browser_activity:
                page_idle = await self._invoke(self.browsers().target_idle_seconds, target)
                if page_idle is not None:
                    idle = min(idle, page_idle)
            if idle >= self.idle_seconds:
                return waited
            waited = True
            if time.monotonic() - start >= wait_seconds:
                raise ReachError(
                    "yielded",
                    "The target is being used. Retry automatically after idle; no new approval is needed.",
                    details={
                        "scope": scope,
                        "retry_after": self.idle_seconds,
                        "reobserve": True,
                        "effect": "none",
                        "generations": snapshot,
                    },
                )
            await asyncio.sleep(min(0.2, self.idle_seconds))

    async def acall(self, method, params=None, *, request_id=None):
        """Execute a documented method; failed calls raise ReachError with a remedy."""
        params = dict(params or {})
        request_id = request_id or uuid.uuid4().hex
        if method == "system.info":
            identity = Path(__file__).parent / "build-info.json"
            return {
                "name": "Reach",
                "version": __version__,
                "device_id": self.store.get("device_id"),
                "platform": platform.system(),
                "architecture": platform.machine(),
                "hostname": platform.node(),
                "build": json.loads(identity.read_text()) if identity.exists() else {"source_install": True},
            }
        if method == "system.capabilities":
            return {
                "native": await self._invoke(self.native().capabilities),
                "browser": await self._invoke(self.browsers().capabilities),
                "private_desktops": platform.system() == "Linux",
                "model_required": False,
            }
        if method == "system.connection":
            return self.store.get("connection", {})
        if method == "control.status":
            return self.store.status(params.get("scope", "device"))
        if method == "control.wait_ready":
            route = params.get("route")
            if route not in {"desktop", "browser"}:
                raise ReachError("invalid_request", "Select route desktop or browser for the idle wait.")
            native = route == "desktop"
            target = await self._target(params.get("target"), native)
            if not target.get("id"):
                raise ReachError("target_required", "Select a concrete target before waiting for idle.")
            scopes = [str(target["id"])]
            wait_seconds = float(params.get("wait_seconds", 10))
            if not math.isfinite(wait_seconds) or not 0 <= wait_seconds <= 30:
                raise ReachError(
                    "invalid_request", "An idle readiness wait must be between 0 and 30 seconds."
                )
            current = {scope: self.store.status(scope)["generation"] for scope in {"device", *scopes}}
            snapshot = params.get("generations") or current
            if (
                not isinstance(snapshot, dict)
                or snapshot.keys() != current.keys()
                or any(isinstance(value, bool) or not isinstance(value, int) for value in snapshot.values())
            ):
                raise ReachError("invalid_request", "Use the Stop generations from the yielded result.")
            await self._wait_ready(
                target,
                scopes,
                native,
                params.get("action", ""),
                params.get("params", {}),
                wait_seconds,
                snapshot,
                browser_activity=not native,
            )
            backend = self.native() if native else self.browsers()
            observation = await self._invoke(
                backend.observe, target, screenshot=params.get("screenshot", True)
            )
            self._check_control(scopes, snapshot)
            return {
                "status": "not_started",
                "code": "reobserve_required",
                "effect": "none",
                "target": target,
                "observation": observation,
                "message": "The target is idle. Choose a new action from this fresh observation; the earlier action was not replayed.",
            }
        if method == "control.stop":
            scope = params.get("scope", "device")
            result = self.store.stop(scope)
            if scope == "device" or scope in self._native_scopes:
                self._cancel.set()
            if self.backend is not None and (scope == "device" or scope in self._native_scopes):
                await self._invoke(self.backend.release_inputs)
            return result
        if method == "control.resume":
            result = self.store.resume(params.get("scope", "device"), params.get("generation"))
            return result
        if method == "control.activity":
            scope = params.get("scope", "device")
            self._activity[scope] = time.monotonic()
            if scope == "device" or scope in self._native_scopes:
                self._cancel.set()
            if self.backend is not None and (scope == "device" or scope in self._native_scopes):
                await self._invoke(self.backend.release_inputs)
            return {"yielding": scope, "activity": self._activity[scope]}
        if method == "operations.get":
            return self.store.operation(params["request_id"])
        if method == "links.list":
            return self.store.links()
        if method == "links.revoke":
            return self.store.revoke(params["link_id"])
        if method in {"desktop.targets", "desktop.observe", "browser.targets", "browser.observe"}:
            native = method.startswith("desktop")
            backend = self.native() if native else self.browsers()
            if method.endswith("targets"):
                return await self._invoke(backend.targets)
            target = await self._target(params.get("target"), native)
            return await self._invoke(backend.observe, target, screenshot=params.get("screenshot", True))
        if method == "environment.list":
            return await self._invoke(self.desktops().list)
        if method == "files.read":
            path = Path(params["path"]).expanduser()
            if path.stat().st_size > 64 * 1024 * 1024:
                raise ReachError(
                    "too_large",
                    "Read files up to 64 MiB per call, or transfer this file through your existing route.",
                )
            return {"path": str(path), "base64": base64.b64encode(path.read_bytes()).decode()}
        if method == "files.list":
            return [
                {"name": p.name, "directory": p.is_dir()} for p in Path(params["path"]).expanduser().iterdir()
            ]

        from reach.catalog import METHODS

        if method not in METHODS:
            raise ReachError(
                "unknown_method", f"Unknown method {method!r}. Run reach methods for the supported interface."
            )
        native = method == "desktop.action"
        target = (
            await self._target(params.get("target"), native)
            if method.endswith("action")
            else params.get("target", {})
        )
        if not isinstance(target, dict):
            target = {"id": target}
        scope = str(target.get("id", params.get("scope", "device")))
        scopes = [scope]
        if params.get("task"):
            scopes.append("task:" + str(params["task"]))
        snapshot = {s: self.store.status(s)["generation"] for s in {"device", *scopes}}
        lock_scope = "native-input" if native else scope
        lock = self._locks.setdefault(lock_scope, asyncio.Lock())
        action = params.get("action", "")
        arguments = params.get("params", {})
        waited = False
        if method.endswith("action"):
            # A busy shared desktop must not occupy the input lock while an
            # unrelated private desktop is ready to work.
            waited = await self._wait_ready(
                target,
                scopes,
                native,
                action,
                arguments,
                float(params.get("wait_seconds", 10)),
                snapshot,
                params.get("viewer_activity"),
            )
        async with lock:
            cleanup = method in {"browser.close", "environment.close"}
            if not cleanup:
                self._check_control(scopes, snapshot)
            if method.endswith("action"):
                await self._wait_ready(
                    target, scopes, native, action, arguments, 0, snapshot, params.get("viewer_activity")
                )
            replay = self.store.begin_operation(request_id, method, params)
            if replay is not None:
                return replay
            try:
                if method.endswith("action") and waited:
                    backend = self.native() if native else self.browsers()
                    observation = await self._invoke(backend.observe, target, screenshot=True)
                    self._check_control(scopes, snapshot)
                    result = {
                        "status": "not_started",
                        "code": "reobserve_required",
                        "effect": "none",
                        "target": target,
                        "observation": observation,
                        "message": "Activity interrupted this action. Use this fresh view to choose the next action; no input was sent and no approval is needed.",
                    }
                elif method == "desktop.action":
                    self._native_scopes = set(scopes)
                    self._check_control(scopes, snapshot)
                    self._cancel.clear()
                    result = await self._invoke(self.native().action, target, action, arguments)
                elif method == "browser.action":
                    token = self._browser_stop_snapshot.set(snapshot)
                    try:
                        result = await self._invoke(self.browsers().action, target, action, arguments)
                    finally:
                        self._browser_stop_snapshot.reset(token)
                elif method == "browser.open":
                    result = await self._invoke(self.browsers().open, **params)
                elif method == "browser.connect":
                    result = await self._invoke(self.browsers().connect, params["endpoint"])
                elif method == "browser.close":
                    target = await self._target(params.get("target"))
                    result = await self._invoke(self.browsers().close, target)
                elif method == "environment.create":
                    result = await self._invoke(self.desktops().create, **params)
                elif method == "native.request_permissions":
                    backend = self.native()
                    if not hasattr(backend, "request_permissions"):
                        raise ReachError("unsupported", "This platform does not use macOS permission setup.")
                    result = await self._invoke(backend.request_permissions, kind=params.get("kind", "all"))
                elif method == "environment.close":
                    result = await self._invoke(self.desktops().close, params["name"])
                elif method == "files.write":
                    path = Path(params["path"]).expanduser()
                    data = base64.b64decode(params["base64"], validate=True)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
                    result = {"path": str(path), "bytes": len(data)}
                elif method == "process.run":
                    completed = await asyncio.to_thread(
                        subprocess.run,
                        params["argv"],
                        cwd=params.get("cwd"),
                        timeout=params.get("timeout", 60),
                        capture_output=True,
                        text=True,
                    )
                    result = {
                        "returncode": completed.returncode,
                        "stdout": completed.stdout,
                        "stderr": completed.stderr,
                    }
                else:
                    raise ReachError(
                        "unknown_method",
                        f"Unknown method {method!r}. Run reach methods for the supported interface.",
                    )
                receipt = {
                    "request_id": request_id,
                    "device_id": self.store.get("device_id"),
                    "result": result,
                }
                self.store.finish_operation(request_id, receipt)
                return receipt
            except BaseException as error:
                self.store.finish_operation(request_id, {"message": str(error)}, "uncertain")
                if (
                    getattr(error, "code", None) == "user_active"
                    and getattr(error, "outcome", None) == "not_started"
                ):
                    raise ReachError(
                        "user_active",
                        str(error),
                        details={
                            "scope": scope,
                            "effect": "none",
                            "reobserve": True,
                            "generations": snapshot,
                        },
                    ) from error
                raise
            finally:
                if native:
                    self._native_scopes.clear()

    def close(self):
        """Close the caller loop. Retained desktop processes remain available."""
        if self.backend:
            self.backend.release_inputs()
            if hasattr(self.backend, "close"):
                self.backend.close()
        if self.browser and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(self.browser.close(), self._loop).result(timeout=15)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=3)
