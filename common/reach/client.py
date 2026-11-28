"""Public library. Use Reach for paired helpers, Engine for embedded local use."""

import asyncio
import json
import uuid
from pathlib import Path

from reach.errors import ReachError
from reach.state import state_directory
from reach.transport import request


class Reach:
    def __init__(self, url=None, *, token=None, fingerprint=None, state_dir=None, device="default"):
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
        self.timeout = 180

    @classmethod
    def pair(cls, url, code, *, fingerprint=None, name="Reach caller", device="default", state_dir=None):
        response = request(url, "/pair", {"code": code, "name": name}, fingerprint=fingerprint)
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
        }
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(config, indent=2))
        temporary.chmod(0o600)
        temporary.replace(path)
        return cls(state_dir=root, device=device)

    def call(self, method, params=None, *, request_id=None):
        if not self.token:
            raise ReachError(
                "not_linked", "Start reach serve on the target, then use its pairing code with reach pair."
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
            raise ReachError(
                "device_identity_changed",
                "The linked endpoint reports a different device. Verify it before pairing again.",
            )
        return result

    async def acall(self, method, params=None, *, request_id=None):
        return await asyncio.to_thread(self.call, method, params, request_id=request_id)

    def stop(self, scope="device"):
        return self.call("control.stop", {"scope": scope})

    def resume(self, scope="device"):
        state = self.call("control.status", {"scope": scope})
        return self.call("control.resume", {"scope": scope, "generation": state["generation"]})

    async def perform(self, instruction, target, **kwargs):
        from reach.intelligence import perform

        return await perform(instruction, target, self.acall, state_dir=self.state_dir, **kwargs)

    async def decide(self, request, **kwargs):
        from reach.intelligence import decide

        return await decide(request, state_dir=self.state_dir, **kwargs)
