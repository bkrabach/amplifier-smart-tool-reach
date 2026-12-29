"""Tests for generic cross-OS structured host diagnostics (library, CLI, remote transport, MCP)."""

from __future__ import annotations

import json
import plistlib
import re
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx
import pytest
from amplifier_reach import __version__, collect_diagnostics
from amplifier_reach.cli import main
from amplifier_reach.client import AmplifierReach
from amplifier_reach.diagnostics import (
    format_diagnostics_summary,
    redact_text,
)
from amplifier_reach.engine import OBSERVE_ONLY_METHODS, Engine
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.mcp_server import dispatch
from amplifier_reach.server import make_server

FIXED_NOW = datetime(2026, 12, 29, 20, 0, 0, tzinfo=timezone.utc)


class FakeNative:
    def capabilities(self):
        return {"platform": "linux", "native": True, "ready": True}

    def release_inputs(self):
        pass


@contextmanager
def paired_helper(root: Path, *, access_mode: str = "full-computer"):
    engine = Engine(root, FakeNative())
    link = engine.store.create_link("diag-test", mode=access_mode)
    server = make_server(engine, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"
    (root / "local-connection.json").write_text(json.dumps({**link, "url": url}))
    try:
        client = AmplifierReach(url, token=link["token"], device_id=link["device_id"], state_dir=root)
        yield engine, link, client, url
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        engine.close()


@contextmanager
def health_server(payload: dict, *, status_code: int = 200):
    body = json.dumps(payload).encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/api/health"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _ok_probe(url: str, *, timeout: float, verify_tls: bool):
    synth_key = "sk-" + "proj-" + "syntheticval123456789"
    return {
        "reachable": True,
        "http_status": 200,
        "body": json.dumps({"status": "ok", "version": "0.145.29", "api_key": synth_key}),
        "latency_ms": 8.5,
        "tls_verified": verify_tls if url.startswith("https://") else None,
        "error": None,
    }


def _fake_reach_info(state_dir: Path) -> dict:
    return {
        "version": __version__,
        "state_dir": str(state_dir),
        "helper_running": True,
        "helper_reachable": True,
        "helper_version": __version__,
        "device_id": "dev-test-1",
        "access_mode": "full-computer",
        "native_ready": True,
        "native_platform": "linux",
        "error": None,
    }


def test_windows_collector_discovers_dynamic_paths_services_processes_and_logs(tmp_path):
    home = tmp_path / "Users" / "win_synth_user"
    local_app = home / "AppData" / "Local"
    roaming_app = home / "AppData" / "Roaming"
    prog_files = tmp_path / "ProgramFiles"

    install_dir = local_app / "Amplifier"
    logs_dir = install_dir / "logs"
    logs_dir.mkdir(parents=True)
    (install_dir / "version.txt").write_text("0.145.29\n")
    (install_dir / "amplifier-unified.exe").write_text("stub")
    (install_dir / "server.json").write_text(json.dumps({"host": "127.0.0.1", "port": 8941}))
    (home / ".amplifier-unified").mkdir(parents=True)
    (roaming_app / "Amplifier").mkdir(parents=True)
    (logs_dir / "host.log").write_text(
        "2026-12-29 INFO startup complete\n"
        "2026-12-29 ERROR request failed Authorization: " + "Bearer " + "win_synth_val_123456\n"
    )

    created_ms = int((FIXED_NOW.timestamp() - 3661) * 1000)

    def run_cmd(argv, *, timeout=5.0):
        cmd_text = " ".join(argv)
        if "Get-ScheduledTask" in cmd_text:
            # Single object JSON (PowerShell returns object, not array, when count==1)
            return 0, json.dumps({"TaskName": "AmplifierHost", "TaskPath": "\\Amplifier\\", "State": "Running"}), ""
        if "Get-Service" in cmd_text:
            return 0, json.dumps([{"Name": "AmplifierSvc", "DisplayName": "Amplifier Service", "Status": "Stopped"}]), ""
        if "Win32_Process" in cmd_text:
            return 0, json.dumps([
                {
                    "ProcessId": 1024,
                    "Name": "amplifier-unified.exe",
                    "CreationDate": f"/Date({created_ms})/",
                    "CommandLine": "amplifier-unified.exe --tok" + "en=" + "synthval999 --port 8941",
                },
                {
                    "ProcessId": 2048,
                    "Name": "amplifier-tray.exe",
                    "CreationDate": "2026-12-29T19:30:00Z",
                    "CommandLine": "amplifier-tray.exe",
                },
                {
                    "ProcessId": 3072,
                    "Name": "amplifier-reach.exe",
                    "CreationDate": "2026-12-29T19:00:00Z",
                    "CommandLine": "amplifier-reach.exe serve --remote",
                },
            ]), ""
        return 1, "", "unexpected command"

    env = {
        "USERNAME": "win_synth_user",
        "USERPROFILE": str(home),
        "LOCALAPPDATA": str(local_app),
        "APPDATA": str(roaming_app),
        "PROGRAMFILES": str(prog_files),
    }

    report = collect_diagnostics(
        platform_name="Windows",
        environ=env,
        home=home,
        state_dir=tmp_path / "reach-state",
        reach_info=_fake_reach_info(tmp_path / "reach-state"),
        run_command=run_cmd,
        http_probe=_ok_probe,
        which=lambda _name: None,
        now=FIXED_NOW,
    )

    assert report["schema_version"] == 1
    assert report["platform"]["os"] == "windows"
    assert report["platform"]["user"] == "win_synth_user"

    host = report["amplifier_host"]
    assert host["installed"] is True
    assert host["state_dir"] == str(home / ".amplifier-unified")
    assert host["binary"]["version"] == "0.145.29"
    assert host["binary"]["path"] == str(install_dir / "amplifier-unified.exe")
    assert host["configured_url"] == "http://127.0.0.1:8941/api/health"

    assert report["service"]["manager"] == "windows"
    assert report["service"]["status"] == "running"
    assert {(item["name"], item["kind"], item["status"]) for item in report["service"]["items"]} == {
        ("AmplifierHost", "scheduled_task", "running"),
        ("AmplifierSvc", "windows_service", "stopped"),
    }

    assert report["health"]["url"] == "http://127.0.0.1:8941/api/health"
    assert report["health"]["source"] == "config"
    assert report["health"]["status"] == "ok"
    assert report["health"]["details"]["api_key"] == "[REDACTED]"

    procs = {item["pid"]: item for item in report["processes"]["items"]}
    assert set(procs) == {1024, 2048, 3072}
    assert procs[1024]["role"] == "amplifier_host"
    assert procs[1024]["uptime_seconds"] == 3661.0
    assert "synthval999" not in procs[1024]["command"]
    assert "[REDACTED]" in procs[1024]["command"]
    assert procs[2048]["role"] == "amplifier_tray"
    assert procs[2048]["uptime_seconds"] == 1800.0
    assert procs[3072]["role"] == "reach_helper"

    assert len(report["recent_errors"]["entries"]) == 1
    err_msg = report["recent_errors"]["entries"][0]["message"]
    assert "win_synth_val_123456" not in err_msg
    assert "Bearer [REDACTED]" in err_msg


def test_macos_collector_reads_app_plist_launchctl_and_bsd_ps_silently(tmp_path):
    home = tmp_path / "Users" / "mac_synth_user"
    sys_root = tmp_path / "sysroot"
    app_bundle = sys_root / "Applications" / "Amplifier.app"
    (app_bundle / "Contents" / "MacOS").mkdir(parents=True)
    (app_bundle / "Contents" / "MacOS" / "Amplifier").write_text("mach-o-stub")
    with (app_bundle / "Contents" / "Info.plist").open("wb") as handle:
        plistlib.dump({"CFBundleShortVersionString": "0.146.0"}, handle)

    (home / "Library" / "Application Support" / "Amplifier").mkdir(parents=True)
    mac_logs = home / "Library" / "Logs" / "Amplifier"
    mac_logs.mkdir(parents=True)
    (mac_logs / "launcher.log").write_text(
        "2026-12-29 CRITICAL crash token=" + "ghp_" + "abcdefghijklmnopqrstuvwxyz1234\n"
    )

    launch_agents = home / "Library" / "LaunchAgents"
    launch_agents.mkdir(parents=True)
    with (launch_agents / "com.microsoft.amplifier.host.plist").open("wb") as handle:
        plistlib.dump({"Label": "com.microsoft.amplifier.host"}, handle)
    with (launch_agents / "com.microsoft.amplifier.helper.plist").open("wb") as handle:
        plistlib.dump({"Label": "com.microsoft.amplifier.helper"}, handle)

    invoked_commands: list[list[str]] = []

    def run_cmd(argv, *, timeout=5.0):
        invoked_commands.append(argv)
        if argv == ["launchctl", "list"]:
            return 0, (
                "PID\tStatus\tLabel\n"
                "4321\t0\tcom.microsoft.amplifier.host\n"
                "-\t78\tcom.microsoft.amplifier.helper\n"
                "999\t0\tcom.apple.Finder\n"
            ), ""
        if argv[:2] == ["ps", "-axo"]:
            return 0, (
                "  4321  2-01:02:03 /Applications/Amplifier.app/Contents/MacOS/Amplifier "
                "/Applications/Amplifier.app/Contents/MacOS/Amplifier --serve\n"
                "  4322       05:10 amplifier-reach amplifier-reach serve --remote\n"
                "   100    10:00:00 Finder /System/Library/CoreServices/Finder\n"
            ), ""
        return 1, "", "unexpected"

    report = collect_diagnostics(
        platform_name="Darwin",
        environ={"USER": "mac_synth_user", "HOME": str(home)},
        home=home,
        system_root=sys_root,
        state_dir=tmp_path / "reach-state",
        reach_info=_fake_reach_info(tmp_path / "reach-state"),
        run_command=run_cmd,
        http_probe=_ok_probe,
        which=lambda _name: None,
        now=FIXED_NOW,
    )

    assert report["platform"]["os"] == "macos"
    assert report["platform"]["user"] == "mac_synth_user"
    assert report["amplifier_host"]["binary"]["version"] == "0.146.0"
    # Verify GUI .app executable was never launched with --version
    assert not any("Amplifier.app" in " ".join(cmd) for cmd in invoked_commands)

    assert report["service"]["manager"] == "launchd"
    assert report["service"]["status"] == "running"
    svcs = {item["name"]: item for item in report["service"]["items"]}
    assert svcs["com.microsoft.amplifier.host"]["status"] == "running"
    assert svcs["com.microsoft.amplifier.host"]["pid"] == 4321
    assert svcs["com.microsoft.amplifier.helper"]["status"] == "failed"

    procs = {item["pid"]: item for item in report["processes"]["items"]}
    assert set(procs) == {4321, 4322}
    assert procs[4321]["role"] == "amplifier_desktop"
    assert procs[4321]["uptime_seconds"] == float(2 * 86400 + 3600 + 120 + 3)
    assert procs[4322]["role"] == "reach_helper"
    assert procs[4322]["uptime_seconds"] == 310.0

    assert len(report["recent_errors"]["entries"]) == 1
    assert report["recent_errors"]["entries"][0]["level"] == "critical"
    assert "ghp_" not in report["recent_errors"]["entries"][0]["message"]


def test_linux_collector_discovers_consumer_installation_systemd_and_handles_errors(tmp_path):
    home = tmp_path / "home" / "linux_synth_user"
    xdg_data = home / ".local" / "share"
    host_dir = xdg_data / "amplifier-host"
    host_dir.mkdir(parents=True)
    (home / ".amplifier-unified" / "logs").mkdir(parents=True)
    (host_dir / "consumer-installation.json").write_text(json.dumps({
        "version": "0.142.20",
        "probe": {"version": "0.145.30"},
        "network": {"origin": "https://127.0.0.1:8941"},
    }))
    (home / ".amplifier-unified" / "logs" / "server.log").write_text(
        "INFO ok\n"
        "Traceback (most recent call last):\n"
        "RuntimeError: failed with " + "xoxb" + "-1234567890-abcdef123456\n"
    )

    def run_cmd(argv, *, timeout=5.0):
        if argv[:3] == ["systemctl", "--user", "list-units"]:
            return 0, (
                "amplifier-host.service loaded active running Amplifier Host\n"
                "amplifier-watch.service loaded failed failed Amplifier Watch\n"
            ), ""
        if argv[:3] == ["systemctl", "--user", "list-unit-files"]:
            return 0, (
                "amplifier-host.service enabled\n"
                "amplifier-extra.service disabled\n"
            ), ""
        if argv[:2] == ["ps", "-axo"]:
            return 0, (
                " 5001 01:00:05 python3 /opt/venv/bin/python3 -m amplifier_web.server\n"
                " 5002 00:45 amplifier-reach amplifier-reach serve --remote\n"
            ), ""
        return 1, "", "unexpected"

    report = collect_diagnostics(
        platform_name="Linux",
        environ={
            "USER": "linux_synth_user",
            "HOME": str(home),
            "XDG_DATA_HOME": str(xdg_data),
        },
        home=home,
        system_root=tmp_path / "sysroot",
        state_dir=tmp_path / "reach-state",
        reach_info=_fake_reach_info(tmp_path / "reach-state"),
        run_command=run_cmd,
        http_probe=_ok_probe,
        which=lambda name: str(host_dir / "bin" / name) if name == "amplifier-unified" else None,
        now=FIXED_NOW,
    )

    assert report["platform"]["os"] == "linux"
    assert report["amplifier_host"]["binary"]["version"] == "0.145.30"
    assert report["amplifier_host"]["configured_url"] == "https://127.0.0.1:8941/api/health"
    assert report["health"]["url"] == "https://127.0.0.1:8941/api/health"
    assert report["health"]["source"] == "config"

    assert report["service"]["manager"] == "systemd"
    assert report["service"]["status"] == "running"
    units = {item["name"]: item["status"] for item in report["service"]["items"]}
    assert units == {
        "amplifier-host.service": "running",
        "amplifier-watch.service": "failed",
        "amplifier-extra.service": "disabled",
    }

    procs = {item["pid"]: item["role"] for item in report["processes"]["items"]}
    assert procs == {5001: "amplifier_host", 5002: "reach_helper"}

    entries = report["recent_errors"]["entries"]
    assert len(entries) == 2
    assert all("xoxb-" not in entry["message"] for entry in entries)


def test_service_and_process_collectors_never_crash_when_os_tools_fail(tmp_path):
    home = tmp_path / "empty_home"
    home.mkdir()

    def failing_cmd(argv, *, timeout=5.0):
        return 127, "", "command not found"

    for os_name, expected_mgr in (("Windows", "windows"), ("Darwin", "launchd"), ("Linux", "systemd")):
        report = collect_diagnostics(
            platform_name=os_name,
            environ={"USER": "nobody_synth", "HOME": str(home)},
            home=home,
            system_root=tmp_path / "sysroot",
            state_dir=tmp_path / "state",
            reach_info=_fake_reach_info(tmp_path / "state"),
            run_command=failing_cmd,
            http_probe=lambda url, **kw: {
                "reachable": False,
                "http_status": None,
                "body": "",
                "latency_ms": 1.0,
                "tls_verified": None,
                "error": "Connection refused",
            },
            which=lambda _n: None,
            now=FIXED_NOW,
        )
        assert report["service"]["manager"] == expected_mgr
        assert report["service"]["status"] == "error"
        assert report["service"]["error"]
        assert report["processes"]["status"] == "error"
        assert report["processes"]["error"]
        assert report["health"]["reachable"] is False
        assert report["health"]["status"] == "unreachable"
        assert report["recent_errors"]["status"] == "no_logs"


def test_dynamic_path_discovery_has_no_hardcoded_users_or_git_shas(tmp_path):
    home_a = tmp_path / "alice_home"
    home_b = tmp_path / "bob_home"
    (home_a / ".amplifier-unified").mkdir(parents=True)
    (home_b / ".amplifier-unified").mkdir(parents=True)

    noop = lambda argv, **kw: (0, "", "")  # noqa: E731
    rep_a = collect_diagnostics(
        platform_name="Linux",
        environ={"USER": "alice_synth", "HOME": str(home_a)},
        home=home_a,
        system_root=tmp_path / "sysroot",
        state_dir=tmp_path / "s1",
        reach_info=_fake_reach_info(tmp_path / "s1"),
        run_command=noop,
        http_probe=_ok_probe,
        which=lambda _n: None,
    )
    rep_b = collect_diagnostics(
        platform_name="Linux",
        environ={"USER": "bob_synth", "HOME": str(home_b)},
        home=home_b,
        system_root=tmp_path / "sysroot",
        state_dir=tmp_path / "s2",
        reach_info=_fake_reach_info(tmp_path / "s2"),
        run_command=noop,
        http_probe=_ok_probe,
        which=lambda _n: None,
    )

    assert rep_a["platform"]["user"] == "alice_synth"
    assert rep_b["platform"]["user"] == "bob_synth"
    assert rep_a["amplifier_host"]["state_dir"] == str(home_a / ".amplifier-unified")
    assert rep_b["amplifier_host"]["state_dir"] == str(home_b / ".amplifier-unified")

    # Source hygiene guard: ensure diagnostics module itself never embeds personal paths or commit SHAs.
    import amplifier_reach.diagnostics as diag_mod

    source = Path(diag_mod.__file__).read_text(encoding="utf-8")
    assert "charl" not in source.lower()
    assert "bkrabach" not in source.lower()
    assert not re.search(r"\b[0-9a-f]{40}\b", source)


def test_secret_redaction_covers_headers_tokens_keys_jwts_and_urls():
    # Construct synthetic token shapes dynamically so secret scanners never flag test fixtures.
    jwt = ".".join(["eyJ" + "hbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9", "eyJ" + "zdWIiOiIxMjM0NTY3ODkwIn0", "sigPayloadXYZ123"])
    samples = [
        ("Authorization: " + "Bearer " + "synth_token_val_999", "synth_token_val_999"),
        ("Proxy-Authorization: " + "Basic " + "dXNlcjpwYXNzMTIz", "dXNlcjpwYXNzMTIz"),
        ("X-API-Key: my-header-synth-key", "my-header-synth-key"),
        ("Cookie: sessionid=abc123def456", "abc123def456"),
        ("key=" + "sk-" + "ant-api03-" + "synthvalue1234567890", "synthvalue1234567890"),
        ("ghp_" + "1234567890abcdef1234567890abcdef", "1234567890abcdef"),
        ("github_" + "pat_" + "11ABCDEF0123456789_synthpayload", "synthpayload"),
        ("xoxb" + "-123456789012-123456789012-synthToken", "synthToken"),
        ("AIza" + "SyD-ExampleGoogleKey1234567890123", "ExampleGoogleKey"),
        ("AKIA" + "IOSFODNN7EXAMPLE", "IOSFODNN7EXAMPLE"),
        (f"jwt={jwt}", "sigPayloadXYZ123"),
        ("password=mySuperPassword!", "mySuperPassword!"),
        ("https://alice:" + "hunter2" + "@internal.example/api", "hunter2"),
    ]
    for raw, leaked in samples:
        cleaned = redact_text(raw)
        assert leaked not in cleaned, f"Secret leaked in: {cleaned}"
        assert "[REDACTED" in cleaned


def test_log_tail_bounding_and_max_error_lines_truncation(tmp_path):
    home = tmp_path / "home"
    logs = home / ".amplifier-unified" / "logs"
    logs.mkdir(parents=True)
    log_file = logs / "amplifier.log"
    early_error = "ERROR early-outside-tail-window\n"
    filler = ("INFO padding line for testing tail seek behavior\n") * 200
    late_errors = "".join(f"ERROR late-error-{idx} token=secret_{idx}\n" for idx in range(15))
    log_file.write_text(early_error + filler + late_errors)

    report = collect_diagnostics(
        platform_name="Linux",
        environ={"USER": "tail_user", "HOME": str(home)},
        home=home,
        system_root=tmp_path / "sysroot",
        state_dir=tmp_path / "state",
        reach_info=_fake_reach_info(tmp_path / "state"),
        run_command=lambda argv, **kw: (0, "", ""),
        http_probe=_ok_probe,
        which=lambda _n: None,
        max_error_lines=5,
        log_tail_bytes=2048,
    )

    errs = report["recent_errors"]
    assert errs["status"] == "ok"
    assert errs["truncated"] is True
    assert len(errs["entries"]) == 5
    messages = [entry["message"] for entry in errs["entries"]]
    assert all("early-outside-tail-window" not in msg for msg in messages)
    assert "late-error-14" in messages[-1]
    assert all("secret_" not in msg for msg in messages)


def test_health_probe_real_http_and_url_precedence(tmp_path):
    home = tmp_path / "home"
    (home / ".amplifier-unified").mkdir(parents=True)

    with health_server({"status": "ok", "version": "0.145.99", "token": "never-expose"}) as ok_url:
        report = collect_diagnostics(
            health_url=ok_url,
            platform_name="Linux",
            environ={"USER": "probe_user", "HOME": str(home)},
            home=home,
            system_root=tmp_path / "sysroot",
            state_dir=tmp_path / "state",
            reach_info=_fake_reach_info(tmp_path / "state"),
            run_command=lambda argv, **kw: (0, "", ""),
            which=lambda _n: None,
        )
        assert report["health"]["reachable"] is True
        assert report["health"]["status"] == "ok"
        assert report["health"]["http_status"] == 200
        assert report["health"]["source"] == "explicit"
        assert report["health"]["version"] == "0.145.99"
        assert report["health"]["latency_ms"] >= 0
        assert report["health"]["details"]["token"] == "[REDACTED]"

    with health_server({"status": "unhealthy"}, status_code=503) as bad_url:
        report_bad = collect_diagnostics(
            health_url=bad_url,
            platform_name="Linux",
            environ={"USER": "probe_user", "HOME": str(home)},
            home=home,
            system_root=tmp_path / "sysroot",
            state_dir=tmp_path / "state",
            reach_info=_fake_reach_info(tmp_path / "state"),
            run_command=lambda argv, **kw: (0, "", ""),
            which=lambda _n: None,
        )
        assert report_bad["health"]["reachable"] is True
        assert report_bad["health"]["status"] == "unhealthy"
        assert report_bad["health"]["http_status"] == 503

    # Env precedence over config
    report_env = collect_diagnostics(
        platform_name="Linux",
        environ={"USER": "probe_user", "HOME": str(home), "AMPLIFIER_UNIFIED_URL": "http://127.0.0.1:9999"},
        home=home,
        system_root=tmp_path / "sysroot",
        state_dir=tmp_path / "state",
        reach_info=_fake_reach_info(tmp_path / "state"),
        run_command=lambda argv, **kw: (0, "", ""),
        http_probe=_ok_probe,
        which=lambda _n: None,
    )
    assert report_env["health"]["url"] == "http://127.0.0.1:9999/api/health"
    assert report_env["health"]["source"] == "env"

    with pytest.raises(AmplifierReachError) as invalid:
        collect_diagnostics(health_url="ftp://127.0.0.1/health")
    assert invalid.value.code == "invalid_request"

    with pytest.raises(AmplifierReachError) as bad_max:
        collect_diagnostics(max_error_lines=-1)
    assert bad_max.value.code == "invalid_request"


def test_engine_remote_transport_silent_execution_and_access_modes(tmp_path, monkeypatch):
    import amplifier_reach.diagnostics as diag_mod

    monkeypatch.setattr(diag_mod, "_default_run_command", lambda argv, timeout=5.0: (0, "", ""))
    monkeypatch.setattr(diag_mod, "_default_http_probe", _ok_probe)

    assert "system.diagnostics" not in OBSERVE_ONLY_METHODS

    with paired_helper(tmp_path / "target") as (engine, link, client, _url):
        info = client.call("system.info")
        assert "host-diagnostics" in info["protocol"]["features"]

        report = client.diagnostics(max_error_lines=10)
        assert set(report) >= {
            "schema_version",
            "collected_at",
            "platform",
            "amplifier_host",
            "service",
            "health",
            "processes",
            "reach",
            "recent_errors",
        }
        assert report["reach"]["helper_running"] is True
        assert report["reach"]["device_id"] == link["device_id"]
        assert report["reach"]["native_ready"] is True
        # Silent and read-only: never marks device as actively worked or raises indicator
        assert engine.worked == 0.0
        assert engine.indicator is None

        # Unknown argument fails with invalid_request
        with pytest.raises(AmplifierReachError) as unknown:
            client.call("system.diagnostics", {"bogus": 1})
        assert unknown.value.code == "invalid_request"

        # Access mode enforcement: observe-only and browser-only are refused
        for restricted in ("observe-only", "browser-only"):
            with pytest.raises(AmplifierReachError) as denied:
                engine.call("system.diagnostics", {}, access_mode=restricted)
            assert denied.value.code == "access_denied"


def test_cli_diagnostics_json_human_summary_and_remote_vs_local_fallback(tmp_path, monkeypatch, capsys):
    import amplifier_reach.diagnostics as diag_mod

    monkeypatch.setattr(diag_mod, "_default_run_command", lambda argv, timeout=5.0: (0, "", ""))
    monkeypatch.setattr(diag_mod, "_default_http_probe", _ok_probe)

    with paired_helper(tmp_path / "helper-state") as (_engine, link, _client, _url):
        rc_json = main(["--state-dir", str(tmp_path / "helper-state"), "--local", "diagnostics", "--json"])
        assert rc_json == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["reach"]["device_id"] == link["device_id"]
        assert payload["health"]["status"] == "ok"

        rc_human = main(["--state-dir", str(tmp_path / "helper-state"), "--local", "diagnostics"])
        assert rc_human == 0
        summary = capsys.readouterr().out
        assert "Host Diagnostics (" in summary
        assert "Amplifier Host:" in summary
        assert "Service:" in summary
        assert "Health:" in summary
        assert "Processes:" in summary
        assert "Reach:" in summary
        assert "Recent Errors:" in summary

    # Local fallback when no local helper is running
    empty_state = tmp_path / "no-helper-state"
    rc_fallback = main(["--state-dir", str(empty_state), "diagnostics", "--json"])
    assert rc_fallback == 0
    fallback_payload = json.loads(capsys.readouterr().out)
    assert fallback_payload["reach"]["helper_running"] is False

    # Explicit remote device must NOT silently fall back to local
    rc_remote_fail = main(["--state-dir", str(empty_state), "--device", "remote-laptop", "diagnostics", "--json"])
    assert rc_remote_fail == 1
    err_output = json.loads(capsys.readouterr().err)
    assert err_output["error"]["code"] == "not_linked"

    # --help prints diagnostics capability documentation
    rc_help = main(["diagnostics", "--help"])
    assert rc_help in (0, None)
    help_text = capsys.readouterr().out
    assert "amplifier-reach-diagnostics" in help_text
    assert "--json" in help_text


def test_mcp_discovery_and_dispatch_for_system_diagnostics(tmp_path, monkeypatch):
    import amplifier_reach.diagnostics as diag_mod

    monkeypatch.setattr(diag_mod, "_default_run_command", lambda argv, timeout=5.0: (0, "", ""))
    monkeypatch.setattr(diag_mod, "_default_http_probe", _ok_probe)

    with paired_helper(tmp_path / "mcp-target") as (_engine, link, client, url):
        # 1. MCP tools/list keeps exact 3 base tools on direct helper endpoint
        with httpx.Client(
            base_url=url,
            headers={
                "Authorization": f"Bearer {link['token']}",
                "Accept": "application/json, text/event-stream",
            },
            trust_env=False,
        ) as http:
            listed = http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
            assert listed.status_code == 200
            tool_names = {t["name"] for t in listed.json()["result"]["tools"]}
            assert tool_names == {"amplifier_reach_call", "amplifier_reach_methods", "amplifier_reach_interrupt"}

            # 2. amplifier_reach_methods advertises system.diagnostics with exact schema
            methods_resp = http.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "amplifier_reach_methods", "arguments": {}},
                },
            )
            discovered = json.loads(methods_resp.json()["result"]["content"][0]["text"])
            diag_method = next(row for row in discovered["methods"] if row["method"] == "system.diagnostics")
            assert set(diag_method) == {"method", "description", "arguments", "model_backed"}
            assert diag_method["model_backed"] is False
            assert {"health_url", "health_timeout", "verify_tls", "max_error_lines", "log_tail_bytes"} <= set(
                diag_method["arguments"]
            )

            # 3. HTTP /mcp tools/call dispatches system.diagnostics
            call_resp = http.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "amplifier_reach_call",
                        "arguments": {"method": "system.diagnostics", "params": {"max_error_lines": 5}},
                    },
                },
            )
            result = call_resp.json()["result"]
            assert not result.get("isError"), result
            payload = json.loads(result["content"][0]["text"])
            assert payload["reach"]["device_id"] == link["device_id"]
            assert payload["recent_errors"]["max_lines"] == 5

        # 4. Stdio MCP dispatch() also works through caller client
        stdio_reply = dispatch(
            client,
            {
                "jsonrpc": "2.0",
                "id": "stdio-diag",
                "method": "tools/call",
                "params": {
                    "name": "amplifier_reach_call",
                    "arguments": {"method": "system.diagnostics", "params": {"max_error_lines": 3}},
                },
            },
        )["result"]
        assert not stdio_reply.get("isError"), stdio_reply
        stdio_payload = json.loads(stdio_reply["content"][0]["text"])
        assert stdio_payload["reach"]["device_id"] == link["device_id"]
        assert stdio_payload["recent_errors"]["max_lines"] == 3


def test_format_diagnostics_summary_handles_populated_and_minimal_reports():
    summary = format_diagnostics_summary({
        "platform": {"os": "windows", "arch": "AMD64", "hostname": "devbox", "user": "alice"},
        "amplifier_host": {"installed": True, "state_dir": "D:\\amp", "binary": {"version": "0.145.29"}},
        "service": {"manager": "windows", "status": "running", "items": [{"name": "Amp"}], "error": None},
        "health": {"url": "http://127.0.0.1:7777/api/health", "status": "ok", "http_status": 200, "latency_ms": 4.2, "version": "0.145.29"},
        "processes": {"items": [{"role": "amplifier_host", "pid": 123}, {"role": "reach_helper", "pid": 456}]},
        "reach": {"helper_running": True, "helper_version": "0.6.13", "native_ready": True},
        "recent_errors": {
            "truncated": True,
            "scanned_files": ["host.log"],
            "entries": [{"file": "/logs/host.log", "line_number": 99, "message": "ERROR sample"}],
        },
    })
    assert "Host Diagnostics (windows / AMD64 / devbox / alice)" in summary
    assert "v0.145.29" in summary
    assert "amplifier_host:123, reach_helper:456" in summary
    assert "(truncated)" in summary
    assert "[host.log:99] ERROR sample" in summary
