"""Check an actual installed folder without importing Amplifier Reach from the checkout."""

import argparse
import errno
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

MIN_BUNDLED_NODE_VERSION = (26, 15, 1)
MIN_HOST_FALLBACK_MAJOR = 22
_STRICT_NODE_VERSION_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")


def _clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return process environment with PLAYWRIGHT_NODEJS_PATH explicitly unset."""
    env = dict(os.environ)
    env.pop("PLAYWRIGHT_NODEJS_PATH", None)
    if extra:
        env.update(extra)
    return env


def _parse_node_version(raw: str) -> tuple[int, int, int] | None:
    match = _STRICT_NODE_VERSION_RE.fullmatch(raw.strip())
    if match is None:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def _find_bundled_node(binary: Path) -> Path:
    node_name = "node.exe" if os.name == "nt" else "node"
    candidates = [
        binary.parent / "_internal" / "playwright" / "driver" / node_name,
        binary.parent / "playwright" / "driver" / node_name,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise AssertionError(
        f"Bundled Playwright Node.js binary not found in frozen artifact; checked {[str(p) for p in candidates]}"
    )


def _verify_bundled_node(binary: Path) -> tuple[Path, str]:
    """Verify the frozen artifact bundles a compliant Playwright Node.js binary."""
    bundled = _find_bundled_node(binary)
    completed = subprocess.run(
        [str(bundled), "--version"],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
        env=_clean_env(),
    )
    raw_version = completed.stdout.strip()
    parsed = _parse_node_version(raw_version)
    assert parsed is not None and parsed >= MIN_BUNDLED_NODE_VERSION, (
        f"Bundled Playwright Node.js at {bundled} reported {raw_version!r}, "
        f"expected >= v{'.'.join(map(str, MIN_BUNDLED_NODE_VERSION))}"
    )
    return bundled, raw_version


def _trusted_posix_gids() -> set[int]:
    gids = {0}
    try:
        import grp

        gids.add(grp.getgrnam("admin").gr_gid)
    except (ImportError, KeyError):
        pass
    return gids


def _is_trusted_runner_node(candidate: Path) -> bool:
    if not candidate.is_absolute():
        return False
    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        return False
    if not resolved.is_file():
        return False
    if os.name == "nt":
        return resolved.suffix.lower() == ".exe"
    st = resolved.stat()
    if not (st.st_mode & 0o111) or not os.access(resolved, os.X_OK):
        return False
    allowed_uids = {0, os.geteuid()}
    trusted_gids = _trusted_posix_gids()
    for entry in dict.fromkeys([resolved, *resolved.parents, candidate.parent, *candidate.parent.parents]):
        try:
            est = entry.stat()
        except OSError:
            return False
        if est.st_uid not in allowed_uids or (est.st_mode & stat.S_IWOTH):
            return False
        if (est.st_mode & stat.S_IWGRP) and est.st_gid not in trusted_gids:
            return False
    return True


def _runner_node_roots() -> tuple[list[Path], str]:
    if sys.platform == "win32":
        roots = [Path(base) / "nodejs" for var in ("ProgramFiles", "ProgramFiles(x86)") if (base := os.environ.get(var, "").strip())]
        if local_app := os.environ.get("LOCALAPPDATA", "").strip():
            roots.append(Path(local_app) / "Programs" / "nodejs")
        return roots, "node.exe"
    if sys.platform == "darwin":
        roots = [Path("/opt/homebrew/bin"), Path("/usr/local/bin"), Path("/usr/bin")]
        for opt_root in (Path("/opt/homebrew/opt"), Path("/usr/local/opt")):
            roots.append(opt_root / "node" / "bin")
            if opt_root.is_dir():
                roots.extend(keg / "bin" for keg in sorted(opt_root.glob("node@*"), reverse=True))
        return roots, "node"
    return [Path("/usr/local/bin"), Path("/usr/bin"), Path("/snap/bin")], "node"


def _find_trusted_host_node() -> tuple[Path, str] | None:
    """Return a trusted compliant host Node >= 22 on this runner, if present."""
    roots, node_name = _runner_node_roots()
    for root in roots:
        candidate = root / node_name
        if not _is_trusted_runner_node(candidate):
            continue
        try:
            completed = subprocess.run(
                [str(candidate), "--version"],
                capture_output=True,
                text=True,
                timeout=5,
                env=_clean_env(),
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if completed.returncode != 0:
            continue
        raw = completed.stdout.strip()
        parsed = _parse_node_version(raw)
        if parsed is not None and parsed[0] >= MIN_HOST_FALLBACK_MAJOR:
            return candidate.resolve(), raw
    return None


def _stop_process(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    if os.name == "nt":
        if proc.poll() is None:
            # Windows terminate() kills only the helper. Its owned browser
            # and driver may otherwise retain this test's profile handles.
            subprocess.run(
                ["taskkill.exe", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                check=False,
            )
        proc.wait(timeout=15)
    else:
        # start() gives this fixture its own process group, including any
        # browser children. Never match or terminate another host process.
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass  # macOS refuses a group that holds only processes that have already ended.
        proc.wait(timeout=15)


def _http_call(connection: dict, method: str, params: dict | None = None) -> dict:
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


def _run_sweep_simulation(binary: Path, bundled_node: Path, workspace: Path) -> tuple[dict, str]:
    """Delete bundled driver/node from a disposable copy and verify fallback or clean error."""
    sweep_dist = workspace / "sweep-dist"
    sweep_state = workspace / "sweep-state"
    sweep_state.mkdir(parents=True, exist_ok=True)
    shutil.copytree(binary.parent, sweep_dist, symlinks=True)
    copied_node = sweep_dist / bundled_node.relative_to(binary.parent)
    assert copied_node.is_file(), f"Expected copied bundled node at {copied_node}"
    copied_node.unlink()
    assert not copied_node.exists()

    expected_host = _find_trusted_host_node()
    copied_binary = sweep_dist / binary.name
    sweep_proc = subprocess.Popen(
        [str(copied_binary), "--state-dir", str(sweep_state), "serve", "--port", "0"],
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=os.name != "nt",
        env=_clean_env(),
    )
    try:
        startup = json.loads(sweep_proc.stdout.readline())
        assert startup["running"] is True, startup
        sweep_conn = json.loads((sweep_state / "local-connection.json").read_text())
        opened = _http_call(sweep_conn, "browser.open")
        if expected_host is not None:
            assert isinstance(opened.get("result"), dict) and opened["result"].get("target"), (
                f"Expected host Node fallback using {expected_host}, got {opened!r}"
            )
            _http_call(sweep_conn, "browser.close", {"target": opened["result"]["target"]})
            return (
                {
                    "status": "host_fallback_passed",
                    "host_node": str(expected_host[0]),
                    "host_node_version": expected_host[1],
                },
                "missing_bundled_node_host_fallback",
            )
        error = opened.get("error", {})
        assert error.get("code") == "node_missing", f"Expected node_missing error, got {opened!r}"
        assert "PLAYWRIGHT_NODEJS_PATH" in error.get("message", ""), error
        return (
            {"status": "clean_error_no_trusted_host_node"},
            "missing_bundled_node_clean_error",
        )
    finally:
        _stop_process(sweep_proc)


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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("--revision")
    args = parser.parse_args()
    binary = args.binary.resolve()
    bundled_node, bundled_node_version = _verify_bundled_node(binary)
    process = None

    def stop():
        nonlocal process
        _stop_process(process)
        process = None

    with tempfile.TemporaryDirectory(prefix="reach-installed-smoke-") as directory:
        state = Path(directory)

        def start(environment=None):
            nonlocal process
            process = subprocess.Popen(
                [str(binary), "--state-dir", str(state), "serve", "--port", "0"],
                stdout=subprocess.PIPE,
                text=True,
                start_new_session=os.name != "nt",
                env=_clean_env(environment),
            )
            startup = json.loads(process.stdout.readline())
            assert startup["listening"].startswith("http://127.0.0.1:")
            assert startup["running"] is True and startup["dashboard_command"].endswith(" open")
            return json.loads((state / "local-connection.json").read_text())

        def call(method, params=None):
            return _http_call(connection, method, params)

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
                text=True, capture_output=True, check=True, timeout=90, env=_clean_env(),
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
            stop()
            sweep_report, sweep_check = _run_sweep_simulation(binary, bundled_node, state)
            report = {
                "passed": True,
                "info": info,
                "bundled_node_version": bundled_node_version,
                "sweep_simulation": sweep_report,
                "checks": [
                    "bundled_playwright_node_compliant",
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
                    sweep_check,
                ],
            }
        finally:
            stop()
            remove_fixture(state)
    print(json.dumps(report))


if __name__ == "__main__":
    main()
