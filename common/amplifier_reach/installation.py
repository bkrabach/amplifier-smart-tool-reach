"""Inspect/reuse an installed local helper. This module never installs or updates it."""

import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from amplifier_reach.client import AmplifierReach
from amplifier_reach.dashboard import _local_url
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.state import state_directory


def _launcher(executable=None):
    if executable:
        path = Path(executable).expanduser().absolute()
    elif sys.platform == "darwin":
        candidates = [p for p in Path(sys.executable).parents if p.suffix == ".app"]
        if not candidates:
            candidates = [p for p in (Path.home() / "Applications/Amplifier Reach.app",
                                      Path("/Applications/Amplifier Reach.app")) if p.is_dir()]
        if len(candidates) != 1:
            return None
        path = candidates[0]
    else:
        path = Path(sys.executable).absolute()
    if sys.platform == "darwin" and path.suffix == ".app" and path.is_dir():
        try:
            quiet = json.loads((path / "Contents/Resources/integration.json").read_text()).get("quiet_start") is True
        except (OSError, ValueError, AttributeError):
            quiet = False
        return {"kind": "mac-app", "quiet_start": quiet,
                "command": ["/usr/bin/open", "-g", "-a", str(path), "--args", "--quiet"]}
    if not path.is_file():
        return None
    command = [str(path)]
    if not getattr(sys, "frozen", False) and path == Path(sys.executable).absolute():
        command += ["-m", "amplifier_reach"]
    return {"kind": "executable", "command": command}


def local_client(state_dir=None, *, timeout=None):
    root = Path(state_dir or state_directory()).expanduser().resolve()
    try:
        connection = json.loads((root / "local-connection.json").read_text())
    except FileNotFoundError:
        raise AmplifierReachError("not_running", "Start this installed Amplifier Reach helper.") from None
    except (OSError, ValueError):
        raise AmplifierReachError("invalid_local_connection", "Preserve and repair this installation's local connection file.") from None
    url = _local_url(connection)
    if not connection.get("device_id"):
        raise AmplifierReachError("invalid_local_connection", "This local connection is missing its device identity. Reopen its owning application.")
    client = AmplifierReach(url, token=connection["token"], fingerprint=connection.get("fingerprint"),
                            state_dir=root, device_id=connection["device_id"])
    if timeout is not None:
        client.timeout = timeout
    return client


def inspect_installation(state_dir=None, *, executable=None, timeout=3):
    """Read existing configuration and authenticate; never create state or start a process."""
    root = Path(state_dir or state_directory()).expanduser().resolve()
    launcher = _launcher(executable)
    result = {"status": "not_running", "ready": False, "running": False,
              "installation": {"state_dir": str(root), "launcher": launcher}}
    try:
        info = local_client(root, timeout=timeout).call("system.info")
        protocol = info.get("protocol", {})
        if protocol and (protocol.get("name") != "amplifier-reach" or protocol.get("version") != 1):
            raise AmplifierReachError("incompatible_helper", "Select a compatible helper or update its caller.")
        return {**result, "status": "ready", "ready": True, "running": True, "device": info}
    except AmplifierReachError as error:
        # A revoked/mismatched identity must never trigger replacement or a new link.
        return {**result, "status": "not_running" if error.code in {"not_running", "connection_failed"} else "unavailable",
                "error": error.as_dict()}


@contextmanager
def startup_lock(root, timeout):
    """Serialize independent setup callers without retaining a service supervisor."""
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(root / "startup.lock", os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(descriptor, "r+b") as stream:
        if os.name == "nt":
            import msvcrt
            if stream.seek(0, 2) == 0:
                stream.write(b"\0")
                stream.flush()
            def acquire():
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            def release():
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            def acquire():
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            def release():
                fcntl.flock(stream, fcntl.LOCK_UN)
        deadline = time.monotonic() + timeout
        while True:
            try:
                acquire()
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise AmplifierReachError("startup_busy", "Another setup operation is starting this helper. Inspect its readiness before retrying.") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            release()


def ensure_running(state_dir=None, *, executable=None, remote=False, timeout=30, port=7331):
    """Quietly reuse/start an installed helper; never stop, update or reconfigure a borrowed one."""
    if not 0 < timeout <= 120 or type(port) is not int or not 0 < port < 65535:
        raise AmplifierReachError("invalid_request", "Use a startup timeout of 1–120 seconds and a valid port.")
    root = Path(state_dir or state_directory()).expanduser().resolve()
    with startup_lock(root, timeout):
        observed = inspect_installation(root, executable=executable)
        if observed["ready"]:
            return {**observed, "reused": True, "started": False}
        if observed["status"] != "not_running":
            return {**observed, "reused": False, "started": False}
        launcher = observed["installation"]["launcher"]
        if launcher is None:
            return {**observed, "status": "not_installed", "error": {
                "code": "installation_required", "message": "Install or select the packaged Amplifier Reach application, then check setup again."}}
        if launcher["kind"] == "mac-app" and not launcher["quiet_start"]:
            return {**observed, "status": "needs_update", "error": {
                "code": "quiet_start_unavailable", "message": "This installed Mac app predates quiet setup. Update through its installation owner; it was not launched or replaced."}}
        command = [*launcher["command"], "--state-dir", str(root)]
        if launcher["kind"] != "mac-app":
            command += ["serve", "--port", str(port)]
        elif port != 7331:
            raise AmplifierReachError("invalid_request", "The installed Mac application owns port 7331.")
        if remote:
            command += ["--remote"]
        log_path = root / "startup.log"
        with os.fdopen(os.open(log_path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600), "ab") as log:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                       start_new_session=os.name != "nt",
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            observed = inspect_installation(root, executable=executable, timeout=min(1, timeout))
            if observed["ready"]:
                return {**observed, "reused": False, "started": True}
            if observed["status"] == "unavailable" or (process.poll() is not None and (launcher["kind"] != "mac-app" or process.returncode != 0)):
                break
            time.sleep(0.1)
        return {**observed, "status": "startup_unconfirmed", "ready": False, "started": True,
                "error": {"code": "startup_unconfirmed", "message": "Startup did not confirm readiness. Inspect this installation before retrying; its process and state were preserved.",
                          "diagnostic_path": str(log_path), "effect": "unknown"}}


# Short public spelling used by native setup adapters.
inspect = inspect_installation
