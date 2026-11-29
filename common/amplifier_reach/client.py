"""Public library. Use Amplifier Reach for paired helpers, Engine for embedded local use."""

import asyncio
import json
import os
import uuid
from pathlib import Path

from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.state import state_directory
from amplifier_reach.transport import request


class AmplifierReach:
    def __init__(self, url=None, *, token=None, fingerprint=None, state_dir=None, device=None):
        device = device if device is not None else os.getenv("AMPLIFIER_REACH_DEVICE", os.getenv("REACH_DEVICE", "default"))
        self.state_dir = Path(state_dir or state_directory())
        config_path = self.state_dir / "connections.json"
        config = json.loads(config_path.read_text()).get(device, {}) if config_path.exists() else {}
        local = self.state_dir / "local-connection.json"
        if not config and not url and device == "default" and local.exists():
            config = json.loads(local.read_text())
        self.url = url or config.get("url", "http://127.0.0.1:7331")
        self.token = token or config.get("token")
        self.fingerprint = fingerprint or config.get("fingerprint")
        self.device_id = config.get("device_id")
        self.access_mode = config.get("access_mode", "full-computer")
        self.timeout = 180

    @classmethod
    def pair(
        cls,
        url,
        code,
        *,
        fingerprint=None,
        name="Amplifier Reach caller",
        device=None,
        state_dir=None,
        access_mode=None,
    ):
        device = device if device is not None else os.getenv("AMPLIFIER_REACH_DEVICE", os.getenv("REACH_DEVICE", "default"))
        body = {"code": code, "name": name}
        if access_mode is not None:
            body["access_mode"] = access_mode
        response = request(url, "/pair", body, fingerprint=fingerprint)
        root = Path(state_dir or state_directory())
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = root / "connections.json"
        config = json.loads(path.read_text()) if path.exists() else {}
        config[device] = {
            "url": url,
            "token": response["token"],
            "fingerprint": fingerprint,
            "device_id": response["device_id"],
            "link_id": response["link_id"],
            "access_mode": response.get("access_mode", "full-computer"),
        }
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(config, indent=2))
        temporary.chmod(0o600)
        temporary.replace(path)
        return cls(state_dir=root, device=device)

    def call(self, method, params=None, *, request_id=None):
        if not self.token:
            raise AmplifierReachError(
                "not_linked", "Start amplifier-reach serve on the target, then use its pairing code with amplifier-reach pair."
            )
        result = request(
            self.url,
            "/call",
            {"method": method, "params": params or {}, "request_id": request_id or uuid.uuid4().hex},
            token=self.token,
            fingerprint=self.fingerprint,
            timeout=self.timeout,
        )
        if (
            self.device_id
            and isinstance(result, dict)
            and result.get("device_id", self.device_id) != self.device_id
        ):
            raise AmplifierReachError(
                "device_identity_changed",
                "The linked endpoint reports a different device. Verify it before pairing again.",
            )
        return result

    async def acall(self, method, params=None, *, request_id=None):
        return await asyncio.to_thread(self.call, method, params, request_id=request_id)

    def interrupt(self, scope="device"):
        return self.call("control.stop", {"scope": scope})

    def stop(self, scope="device"):
        """Compatibility spelling for interrupt."""
        return self.interrupt(scope)

    def begin(self, target, *, route="browser", task=None, screenshot=True):
        """Observe the target and obtain a reference for cancellable related calls."""
        params = {"target": target, "route": route, "screenshot": screenshot}
        if task is not None:
            params["task"] = task
        return self.call("control.begin", params)

    def batch(self, steps, *, work=None, task=None, request_id=None):
        """Execute ordered ordinary calls; stop at the first non-completion.

        Receipts distinguish completed, uncertain and unstarted steps. Reusing
        request_id reads the durable result and never replays completed input.
        Supply work from begin/observe to fence late submissions after Stop.
        """
        params = {"steps": list(steps)}
        if work is not None:
            params["work"] = work
        if task is not None:
            params["task"] = task
        return self.call("operations.batch", params, request_id=request_id)

    async def abatch(self, steps, **kwargs):
        return await asyncio.to_thread(self.batch, steps, **kwargs)

    def resume(self, scope="device"):
        state = self.call("control.status", {"scope": scope})
        return self.call("control.resume", {"scope": scope, "generation": state["generation"]})

    async def perform(self, instruction, target, **kwargs):
        from amplifier_reach.intelligence import perform

        return await perform(instruction, target, self.acall, state_dir=self.state_dir, **kwargs)

    async def decide(self, request, **kwargs):
        from amplifier_reach.intelligence import decide

        return await decide(request, state_dir=self.state_dir, **kwargs)
