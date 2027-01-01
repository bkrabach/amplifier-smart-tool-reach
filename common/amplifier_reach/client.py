"""Public library. Use Amplifier Reach for paired helpers, Engine for embedded local use."""

import asyncio
import errno
import json
import math
import os
import socket
import time
import uuid
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.state import state_directory, write_durable
from amplifier_reach.transport import request

CALLER_METHODS = {
    "caller.connections": ("List saved device names and identities without credentials", {}),
    "caller.readiness": ("Inspect the selected helper without input or permission prompts", {"require_native": "boolean", "profile_id": "optional connected profile identity"}),
    "caller.handoff": ("Open authenticated device configuration through a one-use URL", {"section": "workspace, profiles, access, connections or settings"}),
    "caller.diagnose": (
        "One report of the program in use, other programs of its name on PATH, versions, state folder, connection and desktop readiness, with repairs that keep pairings and settings",
        {},
    ),
    "caller.wait": (
        "Wait, within a time limit, for the selected helper to answer, and report separately whether it answered, whether the device restarted and whether its desktop is ready",
        {
            "timeout": "seconds, 0 to 3600; default 60",
            "since": "boot_id from a system.info taken before a restart was requested; the wait then lasts until the helper answers from a different boot",
            "require_native": "boolean; also wait for a ready native desktop",
        },
    ),
}


def _route(error):
    """What a failed connection shows about the route to the helper, and nothing beyond that."""
    cause = getattr(error.__cause__, "reason", error.__cause__)
    if isinstance(cause, ConnectionRefusedError):
        return {"answered": True, "detail": "refused"}
    if isinstance(cause, socket.gaierror):
        return {"answered": False, "detail": "name_not_found"}
    if isinstance(cause, TimeoutError) or getattr(cause, "errno", None) in {
        errno.ETIMEDOUT, errno.EHOSTUNREACH, errno.ENETUNREACH, errno.EHOSTDOWN,
    }:
        return {"answered": False, "detail": "no_answer"}
    return {"answered": None, "detail": "failed"}


class AmplifierReach:
    caller_side = True
    def __init__(
        self,
        url=None,
        *,
        token=None,
        fingerprint=None,
        state_dir=None,
        device=None,
        device_id=None,
        target_port=None,
    ):
        device = device if device is not None else os.getenv("AMPLIFIER_REACH_DEVICE", os.getenv("REACH_DEVICE", "default"))
        self.state_dir = Path(state_dir or state_directory())
        config_path = self.state_dir / "connections.json"
        config = {}
        if not url and config_path.exists():
            try:
                config = json.loads(config_path.read_text()).get(device, {})
            except (OSError, ValueError, AttributeError):
                raise AmplifierReachError("invalid_connections", "The saved connection inventory could not be read. Preserve it and repair its configuration.") from None
        local = self.state_dir / "local-connection.json"
        if not config and not url and device == "default" and local.exists():
            try:
                config = json.loads(local.read_text())
            except ValueError:
                config = {}  # Emptied by a power loss; the helper writes it again when it starts.
        self.url = url or config.get("url", "http://127.0.0.1:7331")
        self.token = token or config.get("token")
        self.fingerprint = fingerprint or config.get("fingerprint")
        self.device_id = device_id or config.get("device_id")
        self.link_id = config.get("link_id")
        self.target_port = target_port if target_port is not None else config.get("target_port")
        self.access_mode = config.get("access_mode", "full-computer")
        self._connection_file = None
        self.timeout = 180

    @classmethod
    def from_connection_file(cls, path, *, state_dir=None):
        """Read the public enrollment result without adopting its helper state."""
        try:
            resolved = Path(path).expanduser()
            value = json.loads(resolved.read_text())
            if not isinstance(value, dict) or any(not isinstance(value.get(key), str) or not value[key] for key in ("url", "token", "device_id")):
                raise ValueError("Incomplete connection")
            client = cls(value["url"], token=value["token"], device_id=value["device_id"],
                         fingerprint=value.get("fingerprint"), state_dir=state_dir,
                         target_port=value.get("target_port"))
            client.link_id = value.get("link_id")
            client.access_mode = value.get("access_mode", "full-computer")
            client._connection_file = resolved
            return client
        except (OSError, ValueError, TypeError):
            raise AmplifierReachError("invalid_connection", "Select the private connection file returned by installation link; preserve an unreadable file for repair.") from None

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
        target_port=None,
    ):
        device = device if device is not None else os.getenv("AMPLIFIER_REACH_DEVICE", os.getenv("REACH_DEVICE", "default"))
        body = {"code": code, "name": name}
        if access_mode is not None:
            body["access_mode"] = access_mode
        response = request(url, "/pair", body, fingerprint=fingerprint, target_port=target_port)
        root = Path(state_dir or state_directory())
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = root / "connections.json"
        config = json.loads(path.read_text()) if path.exists() else {}
        entry = {
            "url": url,
            "token": response["token"],
            "fingerprint": fingerprint,
            "device_id": response["device_id"],
            "link_id": response["link_id"],
            "access_mode": response.get("access_mode", "full-computer"),
        }
        if target_port is not None:
            entry["target_port"] = target_port
        config[device] = entry
        write_durable(path, json.dumps(config, indent=2))
        return cls(state_dir=root, device=device)

    def call(self, method, params=None, *, request_id=None, timeout=None):
        if method in CALLER_METHODS:
            function = {"caller.connections": self.connections, "caller.readiness": self.readiness,
                        "caller.handoff": self.handoff, "caller.wait": self.wait,
                        "caller.diagnose": self.diagnose}[method]
            return function(**(params or {}))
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
            timeout=self.timeout if timeout is None else timeout,
            target_port=self.target_port,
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

    def connections(self):
        """Inventory saved destinations without returning URLs or bearer material."""
        path = self.state_dir / "connections.json"
        try:
            values = json.loads(path.read_text()) if path.exists() else {}
            local = self.state_dir / "local-connection.json"
            if "default" not in values and local.exists():
                values["default"] = {**json.loads(local.read_text()), "name": "This device"}
            return [{"id": name, "name": value.get("name", name), "device_id": value.get("device_id"),
                     "access_mode": value.get("access_mode", "full-computer")}
                    for name, value in values.items()]
        except (OSError, ValueError, TypeError, AttributeError):
            raise AmplifierReachError("invalid_connections", "The saved connection inventory could not be read. Preserve it and repair its configuration.") from None

    def readiness(self, *, require_native=False, profile_id=None):
        """Report connection/setup facts, never claim an unobserved input result."""
        info = self.call("system.info")
        protocol = info.get("protocol", {})
        if protocol and (protocol.get("name") != "amplifier-reach" or protocol.get("version") != 1):
            raise AmplifierReachError("incompatible_helper", "Update this caller or select a compatible Amplifier Reach helper.")
        capabilities = self.call("system.capabilities")
        profiles = self.call("browser.profiles")
        issues = []
        native = capabilities.get("native", {})
        if require_native:
            missing = native.get("permission_setup", {}).get("missing", [])
            if info.get("access_mode") != "full-computer":
                issues.append({"code": "access_denied", "message": f"This connection has {info.get('access_mode')} access."})
            else:
                known_ready = native.get("ready") is True
                if native.get("platform") == "macos":
                    known_ready = native.get("native") is True and "missing" in native.get("permission_setup", {}) and not missing
                elif native.get("platform") == "linux":
                    routes = native.get("routes") if isinstance(native.get("routes"), dict) else {}
                    if routes:
                        x11_ok = bool((routes.get("x11") or {}).get("native_input")) and bool((routes.get("x11") or {}).get("capture"))
                        wl_ok = bool((routes.get("wayland") or {}).get("native_input")) and bool((routes.get("wayland") or {}).get("capture"))
                        has_viable_route = x11_ok or wl_ok
                    else:
                        x11_ok = wl_ok = False
                        has_viable_route = native.get("native_input") is True and native.get("capture") is True
                    if has_viable_route:
                        desktop_rows = [
                            row for row in self.call("desktop.targets")
                            if row.get("kind") == "desktop" and row.get("discovery", {}).get("status") == "complete"
                        ]
                        if routes:
                            known_ready = any(
                                (row.get("backend") == "wayland" and wl_ok) or (row.get("backend") != "wayland" and x11_ok)
                                for row in desktop_rows
                            )
                        else:
                            known_ready = bool(desktop_rows)
                if missing or native.get("available") is False or native.get("native_input") is False or native.get("capture") is False:
                    issue = {"code": "native_setup_required", "message": "Finish native access setup on the selected device.", "missing": missing}
                    if native.get("platform") == "linux":
                        if native.get("wayland_session") is True:
                            issue["wayland_session"] = True
                        if isinstance(native.get("wayland_remedy"), str) and native["wayland_remedy"]:
                            issue["remedy"] = native["wayland_remedy"]
                    issues.append(issue)
                elif not known_ready:
                    issue = {
                        "code": "native_readiness_unknown",
                        "message": "The helper has not established native session readiness. Select and observe an exact target before input.",
                    }
                    if native.get("platform") == "linux":
                        if native.get("wayland_session") is True:
                            issue["wayland_session"] = True
                        if isinstance(native.get("wayland_remedy"), str) and native["wayland_remedy"]:
                            issue["remedy"] = native["wayland_remedy"]
                    issues.append(issue)
        if profile_id is not None and not any(p.get("profile_id") == profile_id and p.get("connected") for p in profiles):
            issues.append({"code": "profile_disconnected", "message": "Connect the selected profile in Amplifier Reach."})
        return {"status": "needs_setup" if issues else "connected", "ready": not issues,
                "device": info, "capabilities": capabilities, "profiles": profiles, "issues": issues,
                "target_verified": False}

    def wait(self, *, timeout=60, since=None, require_native=False):
        """Wait, within a time limit, for this helper to answer; report each fact on its own.

        since is the boot_id of a system.info taken before a restart was
        requested (or that whole result). The wait then lasts until the helper
        answers from a different boot. An accepted restart request is not a
        restart: boot.changed is true only when the helper itself shows it.
        """
        if isinstance(since, dict):
            since = since.get("boot_id")
        timeout = float(timeout)
        if not math.isfinite(timeout) or not 0 <= timeout <= 3600:
            raise AmplifierReachError("invalid_request", "Wait between 0 and 3600 seconds; call again to keep waiting.")
        if since is not None and (not isinstance(since, str) or not since):
            raise AmplifierReachError("invalid_request", "Pass the boot_id of an earlier system.info as since.")
        began = time.monotonic()
        helper, route, desktop = {"reachable": False}, {"answered": None}, {"ready": None}
        boot = {"changed": None, "before": since, "now": None}
        while True:
            left = timeout - (time.monotonic() - began)
            try:
                # Windows takes about two seconds to report a refused connection, so no attempt is shorter.
                info = self.call("system.info", timeout=max(3, min(10, left)))
                helper = {"reachable": True, "authenticated": True, "version": info.get("version"),
                          "started": info.get("helper_started")}
                route = {"answered": True, "detail": "helper"}
                boot["now"] = info.get("boot_id")
                if since is not None and boot["now"] is not None:
                    boot["changed"] = boot["now"] != since
                state = self.readiness(require_native=True)
                unknown = any(issue["code"] == "native_readiness_unknown" for issue in state["issues"])
                desktop = {"ready": None if unknown else state["ready"], "issues": state["issues"]}
            except AmplifierReachError as error:
                if error.code == "not_linked":
                    raise
                if error.code == "connection_failed":
                    helper, route = {"reachable": False}, _route(error)
                else:
                    # Something answered and refused this caller. Waiting longer cannot change that.
                    helper = {"reachable": True, "authenticated": False, "error": error.as_dict()}
                    route = {"answered": True, "detail": "helper"}
                    break
            if helper["reachable"] and (since is None or boot["changed"]) and (not require_native or desktop["ready"]):
                break
            if time.monotonic() - began + 2 > timeout:
                break
            time.sleep(2)
        if not helper["reachable"]:
            status, message = "unreachable", (
                "The helper did not answer. Amplifier Reach cannot tell from here whether the device is off, still "
                "starting, waiting for sign-in or running without its helper."
                + (" The route's last hop refused the connection, so something is up and no helper is "
                   "listening there." if route.get("detail") == "refused" else "")
            )
        elif not helper["authenticated"]:
            status, message = helper["error"]["code"], helper["error"]["message"]
        elif since is not None and boot["changed"] is None:
            status, message = "restart_unknown", (
                "The helper answers but reports no boot identity, so a restart can be neither confirmed nor ruled out.")
        elif since is not None and not boot["changed"]:
            status, message = "not_restarted", (
                "The helper answers from the same boot as before. The device has not restarted; a restart "
                "request that was accepted did not take effect in this time.")
        elif require_native and not desktop["ready"]:
            status, message = "desktop_not_ready", (
                "The helper answers, but its native desktop is not known to be ready. See desktop.issues.")
        elif since is not None:
            status, message = "ready", "The helper answers from a different boot than before: the device restarted."
        else:
            status, message = "ready", "The helper answers."
        return {"status": status, "ready": status == "ready", "message": message,
                "waited_seconds": round(time.monotonic() - began, 1),
                "helper": helper, "boot": boot, "desktop": desktop, "route": route, "target_verified": False}

    def diagnose(self):
        """Report this caller's program, state and connection with a repair for each finding."""
        from amplifier_reach.installation import diagnose

        return diagnose(self, state_dir=self.state_dir)

    def diagnostics(
        self,
        *,
        health_url=None,
        health_timeout=None,
        verify_tls=None,
        max_error_lines=None,
        log_tail_bytes=None,
    ):
        """Collect structured, redacted Amplifier host diagnostics on the selected device."""
        params = {}
        if health_url is not None:
            params["health_url"] = health_url
        if health_timeout is not None:
            params["health_timeout"] = health_timeout
        if verify_tls is not None:
            params["verify_tls"] = verify_tls
        if max_error_lines is not None:
            params["max_error_lines"] = max_error_lines
        if log_tail_bytes is not None:
            params["log_tail_bytes"] = log_tail_bytes
        return self.call("system.diagnostics", params)

    def handoff(self, section="workspace"):
        # Authenticate identity before handing a navigation URL to another surface.
        self.call("system.info")
        result = request(self.url, "/handoff", {"section": section}, token=self.token,
                         fingerprint=self.fingerprint, timeout=10, target_port=self.target_port)
        return {"url": self.url.rstrip("/") + "/#" + urlencode({"handoff": result.pop("handoff")}),
                "local_only": urlsplit(self.url).hostname in {"localhost", "127.0.0.1", "::1"}, **result}

    def enroll(self, name, *, access_mode="browser-only"):
        """Create a separately revocable integration credential; never persist it implicitly.

        Treat the returned object as a secret and store it with the caller's own
        credential owner. Requires existing full-computer access. Do not retry a
        lost response blindly: inspect links before issuing another credential.
        """
        self.call("system.info")
        result = request(self.url, "/links", {"name": name, "access_mode": access_mode},
                         token=self.token, fingerprint=self.fingerprint, timeout=10,
                         target_port=self.target_port)
        return {
            **result,
            "url": self.url,
            "fingerprint": self.fingerprint,
            **({"target_port": self.target_port} if self.target_port is not None else {}),
        }

    def create_link_file(self, name, output_file, *, access_mode="browser-only"):
        """Create a separately revocable link and save its credential exclusively to a private file.

        Refuses overwriting an existing file. If writing fails after the server created the link,
        raises AmplifierReachError with details={'link_id': ..., 'effect': 'partial'} so the caller
        can inspect or revoke the created link rather than blindly retrying.
        """
        path = Path(output_file).expanduser()
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            raise AmplifierReachError(
                "file_exists",
                f"Output file already exists: {path}. Choose a new path or remove the existing file first.",
                details={"effect": "none"},
            ) from None
        except FileNotFoundError:
            raise AmplifierReachError(
                "invalid_path",
                f"Parent directory does not exist for output file: {path.parent}. Create it first.",
                details={"effect": "none"},
            ) from None
        connection = None
        try:
            connection = self.enroll(name, access_mode=access_mode)
            with os.fdopen(descriptor, "w") as output:
                descriptor = None
                json.dump(connection, output)
                output.flush()
                os.fsync(output.fileno())
        except BaseException as error:
            if descriptor is not None:
                os.close(descriptor)
            path.unlink(missing_ok=True)
            if connection is not None and isinstance(error, OSError):
                raise AmplifierReachError(
                    "credential_write_failed",
                    f"Link {connection['link_id']} was created on the device, but writing {path} failed: {error}. Revoke {connection['link_id']} before retrying.",
                    details={"link_id": connection["link_id"], "effect": "partial"},
                ) from error
            raise
        return {
            "status": "linked",
            "device_id": connection["device_id"],
            "link_id": connection["link_id"],
            "access_mode": connection["access_mode"],
            "connection_file": str(path),
        }

    def _sync_saved_access_mode(self, link_id, new_mode):
        if not link_id or not new_mode:
            return
        if self.link_id == link_id:
            self.access_mode = new_mode
        try:
            if self._connection_file and self._connection_file.is_file():
                saved = json.loads(self._connection_file.read_text())
                if isinstance(saved, dict) and saved.get("link_id") == link_id and saved.get("access_mode") != new_mode:
                    saved["access_mode"] = new_mode
                    write_durable(self._connection_file, json.dumps(saved))
        except (OSError, ValueError, TypeError):
            pass  # Server state is authoritative; local metadata sync is best-effort.

    def links_self(self):
        """Inspect this caller's own link identity, access mode and device self-service setting."""
        return self.call("links.self")

    def update_link(self, link_id=None, *, access_mode=None, name=None):
        """Update a link's access mode and/or name in place without replacing its credential."""
        params = {}
        if link_id is not None:
            params["link_id"] = link_id
        if access_mode is not None:
            params["access_mode"] = access_mode
        if name is not None:
            params["name"] = name
        updated = self.call("links.update", params)
        if isinstance(updated, dict):
            self._sync_saved_access_mode(updated.get("id"), updated.get("access_mode"))
        return updated

    def link_settings(self, *, self_service=None):
        """Read or update device link settings (such as allowing connected assistants to change their own access)."""
        params = {} if self_service is None else {"self_service": self_service}
        return self.call("links.settings", params)

    async def acall(self, method, params=None, *, request_id=None, timeout=None):
        return await asyncio.to_thread(self.call, method, params, request_id=request_id, timeout=timeout)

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

    def start_job(self, argv, *, cwd=None, task=None, request_id=None):
        """Start a program as a background job that outlives this call, caller and helper.

        The receipt's result names the job. Repeating request_id returns that
        job's current state; the program is never started a second time.
        """
        params = {"argv": list(argv)}
        if cwd is not None:
            params["cwd"] = cwd
        if task is not None:
            params["task"] = task
        return self.call("process.start", params, request_id=request_id)

    def follow_job(self, job, *, stdout_offset=0, stderr_offset=0, wait=30):
        """Yield a job's state with each new piece of output until it has ended.

        After a lost connection, call again with the offsets of the last item
        received. The job kept running on the device and nothing runs again.
        """
        while True:
            state = self.call(
                "process.wait",
                {"job": job, "timeout": wait, "stdout_offset": stdout_offset, "stderr_offset": stderr_offset},
                timeout=wait + 30,
            )
            stdout_offset, stderr_offset = state["stdout_offset"], state["stderr_offset"]
            yield state
            if (state["status"] not in {"starting", "running"}
                    and stdout_offset >= state["stdout_bytes"] and stderr_offset >= state["stderr_bytes"]):
                return

    def resume(self, scope="device"):
        state = self.call("control.status", {"scope": scope})
        return self.call("control.resume", {"scope": scope, "generation": state["generation"]})

    async def perform(self, instruction, target, **kwargs):
        from amplifier_reach.intelligence import perform

        return await perform(instruction, target, self.acall, state_dir=self.state_dir, **kwargs)

    async def decide(self, request, **kwargs):
        from amplifier_reach.intelligence import decide

        return await decide(request, state_dir=self.state_dir, **kwargs)
