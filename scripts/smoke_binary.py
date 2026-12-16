"""Check an actual installed folder without importing Amplifier Reach from the checkout."""

import argparse
import base64
import errno
import hashlib
import json
import os
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def remove_fixture(state: Path):
    # Chromium-family children can release, delete, or finish writing profile
    # files shortly after shutdown. Retry only these observed teardown races,
    # and require the whole owned fixture directory to be removed.
    for attempt in range(50):
        try:
            shutil.rmtree(state)
            return
        except FileNotFoundError:
            if not state.exists():
                return
            if attempt == 49:
                raise
        except OSError as error:
            if attempt == 49 or not (
                error.errno == errno.ENOTEMPTY or (os.name == "nt" and isinstance(error, PermissionError))
            ):
                raise
        time.sleep(0.1)


def native_host_without_helper(binary: Path, folder: Path):
    """The packaged browser host with no helper behind it, while the browser keeps its pipe open."""
    manifest = Path(__file__).resolve().parents[1] / "common/amplifier_reach/extension/manifest.json"
    digest = hashlib.sha256(base64.b64decode(json.loads(manifest.read_text())["key"])).hexdigest()[:32]
    origin = "chrome-extension://" + "".join(chr(ord("a") + int(n, 16)) for n in digest) + "/"
    with socket.socket() as probe:  # a local port where nothing listens
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    (folder / "state/browser-extension").mkdir(parents=True)
    (folder / "home").mkdir()
    (folder / "state/browser-extension/host.json").write_text(json.dumps({"endpoint": f"http://127.0.0.1:{port}/browser"}))
    (folder / "state/browser-extension/host-token").write_text("synthetic-token")
    # Every place the host looks for a browser registration is this folder, so the machine's own is never read.
    home = str(folder / "home")
    environment = {**os.environ, "AMPLIFIER_REACH_STATE_DIR": str(folder / "state"), "LOCALAPPDATA": home,
                   "XDG_CONFIG_HOME": home, "HOME": home}
    host = subprocess.Popen([str(binary), origin], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=environment)
    try:
        hello = json.dumps({"type": "hello", "profile_id": "profile", "connection_id": "one"}).encode()
        host.stdin.write(struct.pack("=I", len(hello)) + hello)
        host.stdin.flush()
        code = host.wait(timeout=90)
    finally:
        if host.poll() is None:
            host.kill()
            host.wait(timeout=15)
        host.stdin.close()
    out, error = host.stdout.read(), host.stderr.read().decode(errors="replace")
    reply = json.loads(out[4 : 4 + struct.unpack("=I", out[:4])[0]]) if len(out) >= 4 else None
    assert reply == {"disconnect": True, "reason": "local_helper_unavailable"}, reply
    # It ends with 1. Ending in interpreter shutdown while its reader still waits on the pipe is a crash on Windows.
    assert code == 1 and "Fatal Python error" not in error, (code, error[-400:])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("--revision")
    args = parser.parse_args()
    binary = args.binary.resolve()
    process = None

    def stop():
        if process is None:
            return
        if os.name == "nt":
            if process.poll() is None:
                # Windows terminate() kills only the helper. Its owned browser
                # and driver may otherwise retain this test's profile handles.
                subprocess.run(
                    ["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                    capture_output=True,
                    check=False,
                )
            process.wait(timeout=15)
        else:
            # start() gives this fixture its own process group, including any
            # browser children. Never match or terminate another host process.
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                pass
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass  # macOS refuses a group that holds only processes that have already ended.
            process.wait(timeout=15)

    with tempfile.TemporaryDirectory(prefix="reach-installed-smoke-") as directory:
        state = Path(directory)

        def start(environment=None):
            nonlocal process
            process = subprocess.Popen(
                [str(binary), "--state-dir", str(state), "serve", "--port", "0"],
                stdout=subprocess.PIPE,
                text=True,
                start_new_session=os.name != "nt",
                env={**os.environ, **environment} if environment else None,
            )
            startup = json.loads(process.stdout.readline())
            assert startup["listening"].startswith("http://127.0.0.1:")
            assert startup["running"] is True and startup["dashboard_command"].endswith(" open")
            return json.loads((state / "local-connection.json").read_text())

        def call(method, params=None):
            data = json.dumps({"method": method, "params": params or {}}).encode()
            request = Request(
                connection["url"] + "/call",
                data,
                {"Content-Type": "application/json", "Authorization": "Bearer " + connection["token"]},
            )
            try:
                with urlopen(request, timeout=30) as response:
                    return json.load(response)
            except HTTPError as error:
                return json.load(error)

        def mcp(method, params=None):
            notification = method.startswith("notifications/")
            message = {"jsonrpc": "2.0", "method": method, "params": params or {}}
            if not notification:
                message["id"] = 1
            request = Request(
                connection["url"] + "/mcp",
                json.dumps(message).encode(),
                {
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                    "MCP-Protocol-Version": "2025-11-25",
                    "Authorization": "Bearer " + connection["token"],
                },
            )
            with urlopen(request, timeout=30) as response:
                if notification:
                    assert response.status == 202 and response.read() == b""
                    return None
                result = json.load(response)
            assert result["id"] == 1 and "error" not in result, result
            return result["result"]

        def mcp_call(method, params=None):
            result = mcp(
                "tools/call",
                {
                    "name": "amplifier_reach_call",
                    "arguments": {
                        "method": method,
                        "params": params or {},
                    },
                },
            )
            assert not result.get("isError"), result
            return json.loads(result["content"][0]["text"])

        try:
            connection = start()
            info = call("system.info")
            if args.revision:
                assert info["build"]["source_revision"] == args.revision
                assert info["build"]["source_dirty"] is False
            initialized = mcp(
                "initialize",
                {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "reach-installed-smoke", "version": "1"},
                },
            )
            assert initialized["protocolVersion"] == "2025-11-25"
            mcp("notifications/initialized")
            assert {tool["name"] for tool in mcp("tools/list")["tools"]} == {
                "amplifier_reach_call",
                "amplifier_reach_methods",
                "amplifier_reach_interrupt",
            }
            assert mcp_call("system.info")["device_id"] == info["device_id"]
            # Exercise the frozen caller adapter too: helper HTTP discovery
            # does not include caller-only methods and cannot catch that path.
            messages = [
                {"jsonrpc": "2.0", "id": "init", "method": "initialize",
                 "params": {"protocolVersion": "2025-11-25", "capabilities": {}}},
                {"jsonrpc": "2.0", "id": "discover", "method": "tools/call",
                 "params": {"name": "amplifier_reach_methods", "arguments": {}}},
            ]
            caller = subprocess.run(
                [str(binary), "--state-dir", str(state), "--local", "mcp"],
                input="".join(json.dumps(message) + "\n" for message in messages),
                # The packaged program starts slowly on the slowest CI machines; thirty seconds were not always enough.
                text=True, capture_output=True, check=True, timeout=90,
            )
            replies = {reply["id"]: reply for reply in map(json.loads, caller.stdout.splitlines())}
            assert replies["init"]["result"]["protocolVersion"] == "2025-11-25"
            discovery = replies["discover"]["result"]
            assert not discovery.get("isError"), discovery
            methods = json.loads(discovery["content"][0]["text"])["methods"]
            assert isinstance(methods, list)
            names = {row["method"] for row in methods}
            assert len(names) == len(methods)
            assert {"system.info", "desktop.foreground", "caller.connections", "caller.readiness", "caller.handoff",
                    "caller.wait", "caller.diagnose", "process.start"} <= names
            assert info["boot_id"] and info["helper_started"]
            assert all(isinstance(row["arguments"], dict) and row["model_backed"] is False for row in methods)
            page = call("browser.open")["result"]["target"]
            mcp_call(
                "browser.action",
                {
                    "target": page,
                    "action": "eval",
                    "params": {
                        "expression": "() => {document.body.innerHTML='<input id=name><button>Save</button>';document.querySelector('button').onclick=()=>{document.title=document.querySelector('#name').value;};}"
                    },
                },
            )
            call(
                "browser.action",
                {
                    "target": page,
                    "action": "type",
                    "params": {"selector": "#name", "text": "Amplifier Reach installed"},
                },
            )
            mcp_call("browser.action", {"target": page, "action": "click", "params": {"selector": "button"}})
            observed = call("browser.observe", {"target": page})
            assert observed["title"] == "Amplifier Reach installed"
            assert observed["screenshot"]["base64"]
            call("browser.close", {"target": page})
            call("control.stop")
            # A background job needs the packaged program to start itself again as the job's runner.
            job = call("process.start", {"argv": [str(binary), "--version"]})["result"]
            finished = call("process.wait", {"job": job["job"], "timeout": 60})
            assert finished["status"] == "completed" and finished["returncode"] == 0, finished
            assert finished["stdout"].strip() == info["version"], finished
            if os.name != "nt":
                # stop() below ends the helper's whole process tree on Windows, runner
                # included, so only the other platforms carry a job across the restart.
                spanning = call("process.start", {"argv": ["/bin/sh", "-c", "sleep 4; echo survived"]})["result"]
                assert spanning["status"] == "running", spanning
            stop()
            connection = start()
            restarted = call("system.info")
            assert restarted["device_id"] == info["device_id"]
            # The helper restarted; the device did not.
            assert restarted["boot_id"] == info["boot_id"] and restarted["helper_started"] > info["helper_started"]
            kept = call("process.output", {"job": job["job"]})
            assert kept["status"] == "completed" and kept["stdout"].strip() == info["version"], kept
            if os.name != "nt":
                survived = call("process.wait", {"job": spanning["job"], "timeout": 60})
                assert survived["status"] == "completed" and survived["stdout"].strip() == "survived", survived
            interrupted = call("control.status")
            assert interrupted["stopped"] is False
            assert interrupted["generation"] > 0
            page = call("browser.open")["result"]["target"]
            call("browser.close", {"target": page})
            # Edge's profile list as Edge writes it: UTF-8, with names outside ASCII. The text encoding of
            # Windows is another one, and a name read with it comes out garbled or empties the whole list.
            # A Mac keeps the list in the user's Library, which this check does not stand in for.
            names = {"Default": "Ángel", "Profile 1": "仕事 😁", "Profile 2": "Persönlich"}
            if sys.platform != "darwin":
                stop()
                edge = state / "edge" / ("Microsoft/Edge/User Data" if os.name == "nt" else "microsoft-edge")
                edge.mkdir(parents=True)
                listing = {"profile": {"info_cache": {folder: {"name": name} for folder, name in names.items()}}}
                (edge / "Local State").write_bytes(json.dumps(listing, ensure_ascii=False).encode("utf-8"))
                connection = start({"LOCALAPPDATA" if os.name == "nt" else "XDG_CONFIG_HOME": str(state / "edge")})
                listed = {row["profile_directory"]: row["name"] for row in call("browser.profiles")
                          if row.get("status") == "discovered"}
                assert listed == names, listed
            native_host_without_helper(binary, state / "native-host")
            report = {
                "passed": True,
                "info": info,
                "checks": [
                    "http_mcp_initialize_and_discover",
                    "http_mcp_device_identity",
                    "caller_stdio_method_discovery",
                    "http_mcp_observed_browser_effect",
                    "bundled_browser_launch",
                    "observed_form_effect",
                    "screenshot",
                    "background_job_result_kept_after_restart",
                    "background_job_outlives_helper" if os.name != "nt" else "background_job_outlives_helper_not_run",
                    "device_identity_after_restart",
                    "same_boot_identity_after_helper_restart",
                    "interruption_epoch_after_restart",
                    "fresh_work_without_resume",
                    "edge_profile_names_outside_ascii" if sys.platform != "darwin"
                    else "edge_profile_names_outside_ascii_not_run",
                    "native_host_ends_plainly_without_helper",
                ],
            }
        finally:
            stop()
            remove_fixture(state)
    print(json.dumps(report))


if __name__ == "__main__":
    main()
