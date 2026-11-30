"""Concurrent caller-side model work; device helpers remain model-free."""

import asyncio
import threading
import uuid

from amplifier_reach.errors import AmplifierReachError


class CallerOperations:
    def __init__(self, client):
        self.client = client
        self._lock = threading.Lock()
        self._active = {}
        self._epoch = 0

    def epoch(self):
        with self._lock:
            return self._epoch

    def interrupt(self, scope="device"):
        with self._lock:
            self._epoch += 1
            selected = [entry for entry in self._active.values() if scope == "device" or scope in entry["scopes"]]
            for entry in selected:
                entry["cancel"].set()
        local = {"requested": len(selected), "reason": "human_requested"}
        if selected and all(entry["method"] == "decide" for entry in selected):
            return {"status": "completed", "reason": "human_requested", "local_cancellation": local,
                    "device_interruption": {"attempted": False, "reason": "Decisions do not operate a device."}}
        try:
            result = self.client.call("control.stop", {"scope": scope}, timeout=3)
            return {**result, "local_cancellation": local, "device_interruption": {"attempted": True, "confirmed": True}}
        except AmplifierReachError as error:
            return {"status": "partial", "reason": "human_requested", "local_cancellation": local,
                    "device_interruption": {"attempted": True, "confirmed": False, "error": error.as_dict()},
                    "effect": "unknown"}

    def cancel_local(self):
        with self._lock:
            self._epoch += 1
            for entry in self._active.values():
                entry["cancel"].set()

    async def execute(self, method, arguments, *, admitted_epoch=None):
        arguments = dict(arguments)
        identifier = uuid.uuid4().hex
        cancel = threading.Event()
        target = arguments.get("target", {})
        scopes = {"device"}
        if method == "perform":
            arguments.setdefault("task_id", identifier)
            scopes.add("task:" + arguments["task_id"])
            scopes.add(str(target.get("id", target.get("page_id", target.get("window_id", "")))))
        with self._lock:
            if admitted_epoch is not None and admitted_epoch != self._epoch:
                return {"status": "not_started", "effect": "none", "error": {
                    "code": "human_requested", "message": "This request preceded an interruption. Submit fresh work after observation."}}
            if method == "perform" and any("task:" + arguments["task_id"] in entry["scopes"] for entry in self._active.values()):
                return {"status": "not_started", "effect": "none", "error": {
                    "code": "task_busy", "message": "This task already has active work. Wait or interrupt it before continuing its session."}}
            self._active[identifier] = {"cancel": cancel, "scopes": scopes, "method": method}

        async def snapshot():
            return {scope: (await self.client.acall("control.status", {"scope": scope}, timeout=3))["generation"]
                    for scope in scopes}

        async def watch(initial):
            while not cancel.is_set():
                await asyncio.sleep(0.5)
                try:
                    if await snapshot() != initial:
                        cancel.set()
                except Exception:
                    cancel.reason = {"code": "connection_unavailable", "message": "The selected helper could not confirm current work. Inspect its connection and receipts before new work."}
                    cancel.set()

        watcher = None
        try:
            # A decision needs no device. A perform attempt observes cancellation
            # from other callers as well as this adapter's independent interrupt.
            if method == "perform":
                initial = await snapshot()
                watcher = asyncio.create_task(watch(initial))
            function = getattr(self.client, method, None)
            if function is None:
                raise AmplifierReachError("unsupported", "Model-backed work runs through the caller adapter.")
            return await function(**arguments, cancel_event=cancel)
        finally:
            if watcher:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
            with self._lock:
                self._active.pop(identifier, None)
