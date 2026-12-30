"""Tests for generic cross-OS structured host diagnostics (library, CLI, remote transport, MCP)."""

from __future__ import annotations

import json
import os
import plistlib
import re
import socket
import threading
import time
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
    DEFAULT_HEALTH_URL,
    MAX_HEALTH_DETAIL_KEYS,
    MAX_PROCESS_ITEMS,
    MAX_PROCESS_NAME_LENGTH,
    MAX_REDACT_INPUT_LENGTH,
    _derive_process_name,
    _redact_mapping,
    format_diagnostics_summary,
    redact_text,
)
from amplifier_reach.engine import NOT_WORK, OBSERVE_ONLY_METHODS, Engine
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.mcp_server import dispatch
from amplifier_reach.server import make_server

FIXED_NOW = datetime(2026, 12, 29, 20, 0, 0, tzinfo=timezone.utc)


def _unused_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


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
def health_server(payload: dict | str, *, status_code: int = 200, headers: dict[str, str] | None = None):
    if isinstance(payload, dict):
        body = json.dumps(payload).encode("utf-8")
        content_type = "application/json"
    else:
        body = payload.encode("utf-8")
        content_type = "text/html"
    extra_headers = headers or {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(status_code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for k, v in extra_headers.items():
                self.send_header(k, v)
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
        "body": json.dumps({"ok": True, "status": "ok", "version": "0.145.29", "api_key": synth_key}),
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
    app_home = install_dir / "app"
    svc_logs = app_home / "config" / "services"
    svc_logs.mkdir(parents=True)
    (install_dir / "consumer-install.json").write_text(
        json.dumps({"version": "0.145.20", "network": {"origin": "https://127.0.0.1:8941"}})
    )
    (install_dir / "amplifier-unified.exe").write_text("stub")
    (home / ".amplifier-unified").mkdir(parents=True)
    (roaming_app / "Amplifier").mkdir(parents=True)
    (svc_logs / "task-output.log").write_text(
        "2026-12-29 INFO startup complete\n"
        "2026-12-29 ERROR request failed Authorization: " + "Bearer " + "win_synth_val_123456\n"
    )

    created_ms = int((FIXED_NOW.timestamp() - 3661) * 1000)
    ps_invocations: list[list[str]] = []

    def run_cmd(argv, *, timeout=5.0):
        ps_invocations.append(argv)
        cmd_text = " ".join(argv)
        if "Get-ScheduledTask" in cmd_text and "Win32_Process" in cmd_text:
            return 0, json.dumps({
                "tasks": {"TaskName": "AmplifierUnified-S-1-5-21", "TaskPath": "\\Amplifier\\", "State": "Running"},
                "services": [{"Name": "AmplifierSvc", "DisplayName": "Amplifier Service", "Status": "Stopped"}],
                "processes": [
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
                ],
                "errors": {},
            }), ""
        return 1, "", "unexpected command"

    env = {
        "USERNAME": "win_synth_user",
        "USERPROFILE": str(home),
        "LOCALAPPDATA": str(local_app),
        "APPDATA": str(roaming_app),
        "PROGRAMFILES": str(prog_files),
        "SYSTEMROOT": r"C:\Windows",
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

    assert DEFAULT_HEALTH_URL == "https://127.0.0.1:8941/api/health"
    assert len(ps_invocations) == 1
    assert ps_invocations[0][0] == r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    assert "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8" in ps_invocations[0][-1]

    assert report["schema_version"] == 1
    assert report["platform"]["os"] == "windows"
    assert report["platform"]["user"] == "win_synth_user"

    host = report["amplifier_host"]
    assert host["installed"] is True
    assert host["has_state_only"] is False
    assert "consumer-install.json" in host["install_evidence"]
    assert host["baseline_version"] == "0.145.20"
    assert host["baseline_version_source"] == "consumer-install.json"
    assert host["binary"]["path"] == str(install_dir / "amplifier-unified.exe")
    assert host["configured_url"] == "https://127.0.0.1:8941/api/health"
    assert str(svc_logs) in host["log_dirs"]

    assert report["service"]["manager"] == "windows"
    assert report["service"]["status"] == "running"
    assert {(item["name"], item["kind"], item["role"], item["status"]) for item in report["service"]["items"]} == {
        ("AmplifierUnified-S-1-5-21", "scheduled_task", "host", "running"),
        ("AmplifierSvc", "windows_service", "host", "stopped"),
    }

    assert report["health"]["url"] == "https://127.0.0.1:8941/api/health"
    assert report["health"]["source"] == "config"
    assert report["health"]["status"] == "ok"
    assert report["health"]["version"] == "0.145.29"
    assert report["health"]["details"]["api_key"] == "[REDACTED]"

    procs = {item["pid"]: item for item in report["processes"]["items"]}
    assert set(procs) == {1024, 2048, 3072}
    assert report["processes"]["truncated"] is False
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

    # Fresh macOS install layout: <root>/app/logs/launchd.err.log
    mac_host_root = home / "Library" / "Application Support" / "amplifier-host"
    mac_app_logs = mac_host_root / "app" / "logs"
    mac_app_logs.mkdir(parents=True)
    (mac_app_logs / "launchd.err.log").write_text(
        "2026-12-29 CRITICAL crash token=" + "ghp_" + "abcdefghijklmnopqrstuvwxyz1234\n"
    )

    launch_agents = home / "Library" / "LaunchAgents"
    launch_agents.mkdir(parents=True)
    with (launch_agents / "com.microsoft.amplifier-unified.plist").open("wb") as handle:
        plistlib.dump({"Label": "com.microsoft.amplifier-unified"}, handle)
    with (launch_agents / "com.microsoft.amplifier.helper.plist").open("wb") as handle:
        plistlib.dump({"Label": "com.microsoft.amplifier.helper"}, handle)

    invoked_commands: list[list[str]] = []

    def run_cmd(argv, *, timeout=5.0):
        invoked_commands.append(argv)
        if argv == ["launchctl", "list"]:
            return 0, (
                "PID\tStatus\tLabel\n"
                "4321\t0\tcom.microsoft.amplifier-unified\n"
                "-\t78\tcom.microsoft.amplifier.helper\n"
                "999\t0\tcom.apple.Finder\n"
            ), ""
        if argv == ["ps", "-axww", "-o", "pid=,etime=,args="]:
            return 0, (
                "  4321  2-01:02:03 /Applications/Amplifier.app/Contents/MacOS/Amplifier --serve\n"
                "  4322       05:10 /Applications/Amplifier Reach.app/Contents/MacOS/Amplifier Reach --remote\n"
                "   100    10:00:00 /System/Library/CoreServices/Finder\n"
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
    assert report["amplifier_host"]["baseline_version"] == "0.146.0"
    assert not any("Amplifier.app" in " ".join(cmd) for cmd in invoked_commands)
    assert ["ps", "-axww", "-o", "pid=,etime=,args="] in invoked_commands

    assert report["service"]["manager"] == "launchd"
    assert report["service"]["status"] == "running"
    svcs = {item["name"]: item for item in report["service"]["items"]}
    assert svcs["com.microsoft.amplifier-unified"]["status"] == "running"
    assert svcs["com.microsoft.amplifier-unified"]["role"] == "host"
    assert svcs["com.microsoft.amplifier-unified"]["pid"] == 4321
    assert svcs["com.microsoft.amplifier.helper"]["status"] == "failed"
    assert svcs["com.microsoft.amplifier.helper"]["role"] == "helper"

    procs = {item["pid"]: item for item in report["processes"]["items"]}
    assert set(procs) == {4321, 4322}
    assert procs[4321]["name"] == "Amplifier"
    assert procs[4321]["role"] == "amplifier_desktop"
    assert procs[4321]["uptime_seconds"] == float(2 * 86400 + 3600 + 120 + 3)
    # Path with spaces in macOS .app parses without mis-splitting
    assert procs[4322]["name"] == "Amplifier Reach"
    assert procs[4322]["role"] == "reach_helper"
    assert procs[4322]["command"] == "/Applications/Amplifier Reach.app/Contents/MacOS/Amplifier Reach --remote"
    assert procs[4322]["uptime_seconds"] == 310.0

    assert len(report["recent_errors"]["entries"]) == 1
    assert report["recent_errors"]["entries"][0]["level"] == "critical"
    assert "ghp_" not in report["recent_errors"]["entries"][0]["message"]


def test_linux_collector_discovers_consumer_installation_systemd_and_journalctl_fallback(tmp_path):
    home = tmp_path / "home" / "linux_synth_user"
    xdg_data = home / ".local" / "share"
    host_dir = xdg_data / "amplifier-host"
    web_home = home / "custom-web-home"
    (web_home / "config" / "tls").mkdir(parents=True)
    host_dir.mkdir(parents=True)

    ca_crt = web_home / "config" / "tls" / "ca.crt"
    ca_crt.write_text("SYNTH-CA-PEM")
    (web_home / "config" / "consumer-installation.json").write_text(json.dumps({"root": str(host_dir)}))
    (web_home / "config" / "consumer-network.json").write_text(
        json.dumps({"origin": "https://127.0.0.1:8941", "caCertificate": str(ca_crt)})
    )
    (host_dir / "consumer-installation.json").write_text(json.dumps({
        "version": "0.142.20",
        "probe": {"version": "0.145.30"},
    }))

    captured_ca: list[str | None] = []

    def probe_with_ca(url: str, *, timeout: float, verify_tls: bool, ca_file: str | None = None):
        captured_ca.append(ca_file)
        return _ok_probe(url, timeout=timeout, verify_tls=verify_tls)

    def run_cmd(argv, *, timeout=5.0):
        if argv[:3] == ["systemctl", "--user", "list-units"]:
            return 0, (
                "amplifier-unified.service loaded active running Amplifier Host\n"
                "amplifier-watch.service loaded failed failed Amplifier Watch\n"
            ), ""
        if argv[:3] == ["systemctl", "--user", "list-unit-files"]:
            return 0, (
                "amplifier-unified.service enabled\n"
                "amplifier-extra.service disabled\n"
            ), ""
        if argv == ["ps", "-axww", "-o", "pid=,etime=,args="]:
            return 0, (
                " 5001 01:00:05 /opt/venv/bin/python3 -m amplifier_web.server\n"
                " 5002 00:45 amplifier-reach serve --remote\n"
            ), ""
        if argv[:4] == ["journalctl", "--user", "-u", "amplifier-unified.service"]:
            return 0, (
                "Dec 29 12:00:01 host amplifier-unified[5001]: bind failed with "
                + "xoxb"
                + "-1234567890-abcdef123456\n"
            ), ""
        return 1, "", "unexpected"

    report = collect_diagnostics(
        platform_name="Linux",
        environ={
            "USER": "linux_synth_user",
            "HOME": str(home),
            "XDG_DATA_HOME": str(xdg_data),
            "AMPLIFIER_WEB_HOME": str(web_home),
        },
        home=home,
        system_root=tmp_path / "sysroot",
        state_dir=tmp_path / "reach-state",
        reach_info=_fake_reach_info(tmp_path / "reach-state"),
        run_command=run_cmd,
        http_probe=probe_with_ca,
        which=lambda name: str(host_dir / "bin" / name) if name == "amplifier-unified" else None,
        now=FIXED_NOW,
    )

    assert report["platform"]["os"] == "linux"
    assert report["amplifier_host"]["state_dir"] == str(web_home)
    assert report["amplifier_host"]["baseline_version"] == "0.145.30"
    assert report["amplifier_host"]["configured_url"] == "https://127.0.0.1:8941/api/health"
    assert report["health"]["url"] == "https://127.0.0.1:8941/api/health"
    assert report["health"]["source"] == "config"
    assert captured_ca == [str(ca_crt)]

    assert report["service"]["manager"] == "systemd"
    assert report["service"]["status"] == "running"
    units = {item["name"]: (item["role"], item["status"]) for item in report["service"]["items"]}
    assert units == {
        "amplifier-unified.service": ("host", "running"),
        "amplifier-watch.service": ("helper", "failed"),
        "amplifier-extra.service": ("helper", "disabled"),
    }

    procs = {item["pid"]: item["role"] for item in report["processes"]["items"]}
    assert procs == {5001: "amplifier_host", 5002: "reach_helper"}

    # No log files present -> journalctl fallback kicked in and redacted secret
    errs = report["recent_errors"]
    assert errs["status"] == "ok"
    assert errs["source"] == "journald"
    assert errs["scanned_files"] == ["journald:amplifier-unified.service"]
    assert len(errs["entries"]) == 1
    assert "xoxb-" not in errs["entries"][0]["message"]
    assert "[REDACTED]" in errs["entries"][0]["message"]


def test_host_vs_helper_services_never_mask_host_failure(tmp_path):
    home = tmp_path / "home"
    home.mkdir()

    # Linux: failed host + running Reach helper MUST report overall "failed"
    def linux_cmd(argv, *, timeout=5.0):
        if argv[:3] == ["systemctl", "--user", "list-units"]:
            return 0, (
                "amplifier-unified.service loaded failed failed Amplifier Host\n"
                "amplifier-reach.service loaded active running Amplifier Reach\n"
                "vigil-amplifier-assistant.service loaded active running Vigil\n"
            ), ""
        if argv[:3] == ["systemctl", "--user", "list-unit-files"]:
            return 0, "", ""
        if argv[:2] == ["ps", "-axww"]:
            return 0, "", ""
        if argv[0] == "journalctl":
            return 0, "-- No entries --\n", ""
        return 1, "", "unexpected"

    linux_rep = collect_diagnostics(
        platform_name="Linux",
        environ={"USER": "u", "HOME": str(home)},
        home=home,
        system_root=tmp_path / "sysroot",
        state_dir=tmp_path / "s",
        reach_info=_fake_reach_info(tmp_path / "s"),
        run_command=linux_cmd,
        http_probe=_ok_probe,
        which=lambda _n: None,
    )
    assert linux_rep["service"]["status"] == "failed"
    assert [i["name"] for i in linux_rep["service"]["host_items"]] == ["amplifier-unified.service"]
    assert {i["name"] for i in linux_rep["service"]["helper_items"]} == {
        "amplifier-reach.service",
        "vigil-amplifier-assistant.service",
    }

    # macOS: failed host launch agent + running Reach helper MUST report "failed"
    def mac_cmd(argv, *, timeout=5.0):
        if argv == ["launchctl", "list"]:
            return 0, (
                "PID\tStatus\tLabel\n"
                "-\t78\tcom.microsoft.amplifier-unified\n"
                "1234\t0\tio.github.bkrabach.amplifier-reach\n"
            ), ""
        return 0, "", ""

    mac_rep = collect_diagnostics(
        platform_name="Darwin",
        environ={"USER": "u", "HOME": str(home)},
        home=home,
        system_root=tmp_path / "sysroot",
        state_dir=tmp_path / "s",
        reach_info=_fake_reach_info(tmp_path / "s"),
        run_command=mac_cmd,
        http_probe=_ok_probe,
        which=lambda _n: None,
    )
    assert mac_rep["service"]["status"] == "failed"

    # Windows: stopped host task + running Reach helper task MUST report "stopped"
    def win_cmd(argv, *, timeout=5.0):
        return 0, json.dumps({
            "tasks": [
                {"TaskName": "AmplifierUnified-S-1-5-21", "TaskPath": "\\", "State": "Stopped"},
                {"TaskName": "AmplifierReachHelper", "TaskPath": "\\", "State": "Running"},
            ],
            "services": [],
            "processes": [],
            "errors": {},
        }), ""

    win_rep = collect_diagnostics(
        platform_name="Windows",
        environ={"USERNAME": "u", "USERPROFILE": str(home)},
        home=home,
        state_dir=tmp_path / "s",
        reach_info=_fake_reach_info(tmp_path / "s"),
        run_command=win_cmd,
        http_probe=_ok_probe,
        which=lambda _n: None,
    )
    assert win_rep["service"]["status"] == "stopped"


def test_windows_gui_and_non_allowlisted_binaries_never_executed_for_version(tmp_path):
    for idx, exe_name in enumerate(("amplifier.exe", "Amplifier.exe", "AMPLIFIER.EXE", "amplifier-host.exe")):
        case_dir = tmp_path / f"case_{idx}"
        local_app = case_dir / "AppData" / "Local"
        install_dir = local_app / "Amplifier"
        install_dir.mkdir(parents=True)
        # Missing metadata files so version probe branch is reached
        (install_dir / exe_name).write_text("gui-stub")

        version_calls: list[list[str]] = []

        def run_cmd(argv, *, timeout=5.0):
            if "--version" in argv:
                version_calls.append(argv)
                return 0, "0.999.0", ""
            return 0, json.dumps({"tasks": [], "services": [], "processes": [], "errors": {}}), ""

        report = collect_diagnostics(
            platform_name="Windows",
            environ={"USERNAME": "u", "USERPROFILE": str(case_dir), "LOCALAPPDATA": str(local_app)},
            home=case_dir,
            state_dir=case_dir / "reach-state",
            reach_info=_fake_reach_info(case_dir / "reach-state"),
            run_command=run_cmd,
            http_probe=_ok_probe,
            which=lambda _n: None,
        )
        assert version_calls == [], f"Unexpected --version launch for {exe_name}: {version_calls}"
        assert report["amplifier_host"]["baseline_version"] is None

    # Bare "amplifier" on POSIX must also never be launched with --version
    posix_home = tmp_path / "posix_bare"
    posix_home.mkdir()
    posix_calls: list[list[str]] = []

    def posix_cmd(argv, *, timeout=5.0):
        if "--version" in argv:
            posix_calls.append(argv)
        return 0, "", ""

    collect_diagnostics(
        platform_name="Linux",
        environ={"USER": "u", "HOME": str(posix_home)},
        home=posix_home,
        system_root=tmp_path / "sysroot",
        state_dir=posix_home / "reach-state",
        reach_info=_fake_reach_info(posix_home / "reach-state"),
        run_command=posix_cmd,
        http_probe=_ok_probe,
        which=lambda name: "/usr/local/bin/amplifier" if name == "amplifier" else None,
    )
    assert posix_calls == []

    # Explicit allowlisted amplifier-unified.exe IS permitted to run --version
    ok_dir = tmp_path / "allowlisted"
    ok_install = ok_dir / "AppData" / "Local" / "Amplifier"
    ok_install.mkdir(parents=True)
    (ok_install / "amplifier-unified.exe").write_text("cli-stub")
    ok_calls: list[list[str]] = []

    def ok_cmd(argv, *, timeout=5.0):
        if "--version" in argv:
            ok_calls.append(argv)
            return 0, "amplifier-unified 0.145.31\n", ""
        return 0, json.dumps({"tasks": [], "services": [], "processes": [], "errors": {}}), ""

    ok_report = collect_diagnostics(
        platform_name="Windows",
        environ={"USERNAME": "u", "USERPROFILE": str(ok_dir), "LOCALAPPDATA": str(ok_dir / "AppData" / "Local")},
        home=ok_dir,
        state_dir=ok_dir / "reach-state",
        reach_info=_fake_reach_info(ok_dir / "reach-state"),
        run_command=ok_cmd,
        http_probe=_ok_probe,
        which=lambda _n: None,
    )
    assert len(ok_calls) == 1
    assert ok_report["amplifier_host"]["baseline_version"] == "0.145.31"
    assert ok_report["amplifier_host"]["baseline_version_source"] == "cli"


def test_residual_state_dir_distinguished_from_real_install(tmp_path):
    home = tmp_path / "residual_home"
    (home / ".amplifier-unified").mkdir(parents=True)

    report = collect_diagnostics(
        platform_name="Linux",
        environ={"USER": "residual_user", "HOME": str(home)},
        home=home,
        system_root=tmp_path / "sysroot",
        state_dir=tmp_path / "s",
        reach_info=_fake_reach_info(tmp_path / "s"),
        run_command=lambda argv, **kw: (0, "", ""),
        http_probe=lambda url, **kw: {
            "reachable": False,
            "http_status": None,
            "body": "",
            "latency_ms": 1.0,
            "tls_verified": None,
            "error": "Connection refused",
        },
        which=lambda _n: None,
    )
    assert report["amplifier_host"]["installed"] is False
    assert report["amplifier_host"]["has_state_only"] is True
    assert report["amplifier_host"]["install_evidence"] == []
    summary = format_diagnostics_summary(report)
    assert "state only (no installation)" in summary


def test_service_and_process_collectors_never_crash_when_os_tools_fail(tmp_path):
    home = tmp_path / "empty_home"
    home.mkdir()

    def failing_cmd(argv, *, timeout=5.0):
        return 127, "", "command not found Authorization: " + "Bearer " + "leak_in_stderr_999"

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
        assert "leak_in_stderr_999" not in report["service"]["error"]
        assert report["processes"]["status"] == "error"
        assert report["processes"]["error"]
        assert "leak_in_stderr_999" not in report["processes"]["error"]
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


def test_secret_redaction_covers_headers_tokens_keys_jwts_json_cookies_and_urls():
    # Construct all synthetic token shapes dynamically so secret scanners never flag test fixtures.
    jwt = ".".join(["eyJ" + "hbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9", "eyJ" + "zdWIiOiIxMjM0NTY3ODkwIn0", "sigPayloadXYZ123"])
    s_pass = "mySuper" + "PassWithSpaces!"
    s_aws = "wJalrXUtn" + "FEMI_K7MDENG_synthAwsVal"
    s_az = "azOpenAi" + "SynthKeyVal987654"
    s_acct = "storageAcct" + "SynthKeyVal=="
    samples = [
        # HTTP Auth headers (schemed and raw)
        ("Authorization: " + "Bearer " + "synth_token_val_999", ["synth_token_val_999"]),
        ("Proxy-Authorization: " + "Basic " + "dXNlcjpwYXNzMTIz", ["dXNlcjpwYXNzMTIz"]),
        ("Authorization: " + "rawAuthValWithoutPrefix99", ["rawAuthValWithoutPrefix99"]),
        ("authorization=" + "rawEqAuthVal88", ["rawEqAuthVal88"]),
        ("X-API-Key: " + "my-header-synth-key", ["my-header-synth-key"]),
        # Full Cookie header (including every cookie after ';')
        ("Cookie: sid=" + "cookieValOne" + "; csrf=" + "cookieValTwo" + "; auth=" + "cookieValThree",
         ["cookieValOne", "cookieValTwo", "cookieValThree"]),
        ("Set-Cookie: session=" + "setCookieSecret1" + "; Path=/; HttpOnly", ["setCookieSecret1"]),
        # JSON-quoted key/value pairs (double and single quotes, with and without spaces)
        ('{"password": "' + s_pass + '", "ok": true}', [s_pass]),
        ('"api_' + 'key":"' + "jsonCompactVal42" + '"', ["jsonCompactVal42"]),
        ("'client_" + "secret': '" + "singleQuotedSec 99" + "'", ["singleQuotedSec 99"]),
        # Quoted values with spaces
        ('password="' + s_pass + '" user=alice', [s_pass]),
        ("passphrase='" + "alpha beta gamma secret" + "'", ["alpha beta gamma secret"]),
        # Env / key patterns
        ("AWS_SECRET_" + "ACCESS_KEY=" + s_aws, [s_aws]),
        ("AZURE_OPENAI_" + "KEY=" + s_az, [s_az]),
        ("DefaultEndpointsProtocol=https;AccountName=demo;Account" + "Key=" + s_acct + ";EndpointSuffix=core.windows.net",
         [s_acct]),
        ("CUSTOM_CREDENTIAL_DATA=" + "credBlobVal123", ["credBlobVal123"]),
        # Well-known tokens and JWT
        ("key=" + "sk-" + "ant-api03-" + "synthvalue1234567890", ["synthvalue1234567890"]),
        ("ghp_" + "1234567890abcdef1234567890abcdef", ["1234567890abcdef"]),
        ("github_" + "pat_" + "11ABCDEF0123456789_synthpayload", ["synthpayload"]),
        ("xoxb" + "-123456789012-123456789012-synthToken", ["synthToken"]),
        ("AIza" + "SyD-ExampleGoogleKey1234567890123", ["ExampleGoogleKey"]),
        ("AKIA" + "IOSFODNN7EXAMPLE", ["IOSFODNN7EXAMPLE"]),
        (f"jwt={jwt}", ["sigPayloadXYZ123"]),
        # Userinfo in ANY scheme URL
        ("https://alice:" + "hunter2" + "@internal.example/api", ["hunter2"]),
        ("postgres://dbadmin:" + "pgSynthPass9" + "@db.internal:5432/prod", ["pgSynthPass9"]),
        ("redis://:" + "redisSynthPass8" + "@cache.internal:6379/0", ["redisSynthPass8"]),
        ("wss://relay:" + "wsSynthPass7" + "@gateway.internal/acp", ["wsSynthPass7"]),
        # URL query, fragment, and matrix parameters
        ("https://example.com/cb?token=" + "qTok1" + "&code=" + "qCode2" + "&sig=" + "qSig3" + "&api_key=" + "qKey4" + "&ok=1",
         ["qTok1", "qCode2", "qSig3", "qKey4"]),
        ("https://example.com/cb#access_token=" + "fragTok99" + "&state=ok", ["fragTok99"]),
        ("https://s3.example/obj?X-Amz-Signature=" + "amzSigVal88" + "&pass=" + "qPassVal77" + "&ok=1",
         ["amzSigVal88", "qPassVal77"]),
        ("https://app.example/view;jsessionid=" + "jSessVal66" + "?ok=1", ["jSessVal66"]),
        # Authorization through end-of-line (custom schemes, Digest, AWS4)
        ("Authorization: " + "CustomScheme " + "customVal11 extra=" + "customVal22", ["customVal11", "customVal22"]),
        ("Authorization: " + 'Digest username="u", realm="r", response="' + "digestResp33" + '"', ["digestResp33"]),
        ("Authorization: " + "AWS4-HMAC-SHA256 Credential=demo/us-east-1/s3/aws4_request, Signature=" + "aws4Sig44",
         ["aws4Sig44"]),
        # Log prefixes & PowerShell env assignments
        ("ERROR:root:password=" + "logPrefixPass55", ["logPrefixPass55"]),
        ("$env:OPENAI_API_" + "KEY=" + "psEnvKey66", ["psEnvKey66"]),
        # Escaped JSON and nested JSON objects/arrays
        (r'{\"api_' + r'key\": \"' + "escJsonVal77" + r'\"}', ["escJsonVal77"]),
        ('{"secret": {"value": "' + "nestedObjSec88" + '"}, "ok": true}', ["nestedObjSec88"]),
        (r'{\"secret\": {\"value\": \"' + "escNestedSec99" + r'\"}}', ["escNestedSec99"]),
        # Lowercase set-cookie header & JSON array form
        ("set-cookie: sid=" + "lowerSetCook11" + "; Path=/; HttpOnly", ["lowerSetCook11"]),
        ('{"set-cookie": ["sid=' + "arrSetCook22" + '", "csrf=' + "arrSetCook33" + '"], "ok": true}',
         ["arrSetCook22", "arrSetCook33"]),
        # Userinfo without colon and passwords containing '@' or '/' before last @host
        ("https://" + "bareUrlTok44" + "@internal.example/api", ["bareUrlTok44"]),
        ("https://svc:" + "p@ss/w@rd55" + "@internal.example:8443/api", ["p@ss/w@rd55"]),
    ]
    for raw, leaked_values in samples:
        cleaned = redact_text(raw)
        for leaked in leaked_values:
            assert leaked not in cleaned, f"Secret {leaked!r} leaked in: {cleaned!r}"
        assert "[REDACTED" in cleaned

    # Benign fields, URL emails, & tracebacks are NOT over-redacted
    benign_query = redact_text("https://example.com/cb?token=" + "qTok1" + "&ok=1")
    assert "&ok=1" in benign_query
    assert redact_text("https://example.com:8080/users/alice@domain.com") == (
        "https://example.com:8080/users/alice@domain.com"
    )
    assert redact_text('{"secret": {"value": "' + "nestedObjSec88" + '"}, "ok": true}') == (
        '{"secret": "[REDACTED]", "ok": true}'
    )
    assert redact_text("KeyError: 'missing_field'") == "KeyError: 'missing_field'"
    assert redact_text('{"max_tokens": 4096, "tokens_used": 120}') == '{"max_tokens": 4096, "tokens_used": 120}'

    # _redact_mapping redacts key, session_id, access_key_id, dsn, auth while preserving token counters
    mapped = _redact_mapping({
        "key": "val1",
        "session_id": "sess-999",
        "access_key_id": "ak-123",
        "dsn": "postgres://u:" + "pw9" + "@host/db",
        "auth": "raw-auth",
        "max_tokens": 4096,
        "tokens_used": 128,
        "prompt_tokens": 64,
        "status": "ok",
    })
    for sensitive in ("key", "session_id", "access_key_id", "dsn", "auth"):
        assert mapped[sensitive] == "[REDACTED]"
    assert mapped["max_tokens"] == 4096
    assert mapped["tokens_used"] == 128
    assert mapped["prompt_tokens"] == 64
    assert mapped["status"] == "ok"


def test_health_and_configured_urls_redact_userinfo_and_query_secrets(tmp_path):
    home = tmp_path / "home"
    install_dir = home / ".local" / "share" / "amplifier-host"
    install_dir.mkdir(parents=True)
    secret_url = "https://admin:" + "urlSynthPw1" + "@127.0.0.1:8941/api/health?token=" + "urlSynthTok2"
    (install_dir / "consumer-installation.json").write_text(json.dumps({"network": {"origin": secret_url}}))

    report = collect_diagnostics(
        platform_name="Linux",
        environ={"USER": "u", "HOME": str(home), "XDG_DATA_HOME": str(home / ".local" / "share")},
        home=home,
        system_root=tmp_path / "sysroot",
        state_dir=tmp_path / "s",
        reach_info=_fake_reach_info(tmp_path / "s"),
        run_command=lambda argv, **kw: (0, "", ""),
        http_probe=_ok_probe,
        which=lambda _n: None,
    )
    for field in (report["amplifier_host"]["configured_url"], report["health"]["url"]):
        assert "urlSynthPw1" not in field
        assert "urlSynthTok2" not in field
        assert "[REDACTED]" in field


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


def test_health_probe_real_http_status_semantics_redirects_ca_scoping_and_insecure_guard(tmp_path):
    home = tmp_path / "home"
    (home / ".amplifier-unified").mkdir(parents=True)

    def _run(url, **extra):
        return collect_diagnostics(
            health_url=url,
            platform_name="Linux",
            environ={"USER": "probe_user", "HOME": str(home)},
            home=home,
            system_root=tmp_path / "sysroot",
            state_dir=tmp_path / "state",
            reach_info=_fake_reach_info(tmp_path / "state"),
            run_command=lambda argv, **kw: (0, "", ""),
            which=lambda _n: None,
            **extra,
        )

    # 1. Amplifier's real {"ok": True, "app": "amplifier-unified", "version": "..."} payload
    with health_server({"ok": True, "app": "amplifier-unified", "version": "0.145.99", "token": "never-expose"}) as ok_url:
        report = _run(ok_url)
        assert report["health"]["reachable"] is True
        assert report["health"]["status"] == "ok"
        assert report["health"]["http_status"] == 200
        assert report["health"]["source"] == "explicit"
        assert report["health"]["version"] == "0.145.99"
        assert report["health"]["latency_ms"] >= 0
        assert report["health"]["details"]["token"] == "[REDACTED]"

    # 2. HTTP 200 with ok=False or status=failed MUST be "unhealthy"
    with health_server({"ok": False, "status": "ok"}) as false_url:
        assert _run(false_url)["health"]["status"] == "unhealthy"

    with health_server({"status": "failed"}) as failed_url:
        assert _run(failed_url)["health"]["status"] == "unhealthy"

    with health_server({"status": "degraded"}) as deg_url:
        assert _run(deg_url)["health"]["status"] == "degraded"

    # 3. HTTP 200 with HTML / malformed JSON / empty dict MUST be "unknown" (never "ok")
    with health_server("<html><body>Login required</body></html>") as html_url:
        rep_html = _run(html_url)
        assert rep_html["health"]["reachable"] is True
        assert rep_html["health"]["http_status"] == 200
        assert rep_html["health"]["status"] == "unknown"

    with health_server({}) as empty_json_url:
        assert _run(empty_json_url)["health"]["status"] == "unknown"

    # 4. HTTP 302 redirect MUST NOT be followed
    with health_server("", status_code=302, headers={"Location": "http://127.0.0.1:1/other"}) as redir_url:
        rep_redir = _run(redir_url)
        assert rep_redir["health"]["reachable"] is True
        assert rep_redir["health"]["http_status"] == 302
        assert rep_redir["health"]["status"] == "unhealthy"

    # 5. HTTP 503 -> unhealthy
    with health_server({"status": "unhealthy"}, status_code=503) as bad_url:
        report_bad = _run(bad_url)
        assert report_bad["health"]["reachable"] is True
        assert report_bad["health"]["status"] == "unhealthy"
        assert report_bad["health"]["http_status"] == 503

    # 6. Config ca_file must NOT be passed when explicit health_url is supplied
    ca_file = home / ".amplifier-unified" / "config" / "tls" / "ca.crt"
    ca_file.parent.mkdir(parents=True)
    ca_file.write_text("SYNTH-CA")
    (home / ".amplifier-unified" / "config" / "consumer-network.json").write_text(
        json.dumps({"origin": "https://127.0.0.1:8941", "caCertificate": str(ca_file)})
    )
    seen_ca: list[str | None] = []

    def spy_probe(url: str, *, timeout: float, verify_tls: bool, ca_file: str | None = None):
        seen_ca.append(ca_file)
        return _ok_probe(url, timeout=timeout, verify_tls=verify_tls)

    _run("https://public.example.com/api/health", http_probe=spy_probe)
    assert seen_ca == [None]

    # 7. verify_tls=False (--insecure) is refused for non-loopback hosts, permitted for loopback
    with pytest.raises(AmplifierReachError) as non_loopback:
        _run("https://example.com/api/health", verify_tls=False, http_probe=_ok_probe)
    assert non_loopback.value.code == "invalid_request"

    ok_loopback = _run("https://127.0.0.1:8941/api/health", verify_tls=False, http_probe=_ok_probe)
    assert ok_loopback["health"]["status"] == "ok"

    # 8. Env precedence over config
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


def test_processes_and_health_details_are_bounded_with_truncated_flags(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    ps_lines = "\n".join(
        f" {1000 + i} 00:10 /opt/bin/amplifier-unified --worker {i}"
        for i in range(MAX_PROCESS_ITEMS + 15)
    )
    huge_health = {"ok": True, **{f"metric_{i}": i for i in range(MAX_HEALTH_DETAIL_KEYS + 10)}}

    report = collect_diagnostics(
        platform_name="Linux",
        environ={"USER": "cap_user", "HOME": str(home)},
        home=home,
        system_root=tmp_path / "sysroot",
        state_dir=tmp_path / "state",
        reach_info=_fake_reach_info(tmp_path / "state"),
        run_command=lambda argv, **kw: (0, ps_lines, "") if argv[:2] == ["ps", "-axww"] else (0, "", ""),
        http_probe=lambda url, **kw: {
            "reachable": True,
            "http_status": 200,
            "body": json.dumps(huge_health),
            "latency_ms": 2.0,
            "tls_verified": None,
            "error": None,
        },
        which=lambda _n: None,
    )
    assert len(report["processes"]["items"]) == MAX_PROCESS_ITEMS
    assert report["processes"]["truncated"] is True
    assert len(report["health"]["details"]) == MAX_HEALTH_DETAIL_KEYS
    assert report["health"]["details_truncated"] is True


def test_inspect_installation_reads_nested_device_and_state_dir_keys(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    helper_state = tmp_path / "live-helper"

    with paired_helper(helper_state) as (_engine, link, _client, _url):
        report = collect_diagnostics(
            platform_name="Linux",
            environ={"USER": "u", "HOME": str(home)},
            home=home,
            system_root=tmp_path / "sysroot",
            state_dir=helper_state,
            reach_info=None,  # Exercise real inspect_installation() path
            run_command=lambda argv, **kw: (0, "", ""),
            http_probe=_ok_probe,
            which=lambda _n: None,
        )
        reach = report["reach"]
        assert reach["helper_running"] is True
        assert reach["helper_reachable"] is True
        assert reach["helper_version"] == __version__
        assert reach["device_id"] == link["device_id"]
        assert reach["access_mode"] == "full-computer"
        assert reach["state_dir"] == str(helper_state.resolve())


def test_engine_remote_transport_silent_execution_and_access_modes(tmp_path, monkeypatch):
    import amplifier_reach.diagnostics as diag_mod

    monkeypatch.setattr(diag_mod, "_default_run_command", lambda argv, timeout=5.0: (0, "", ""))
    monkeypatch.setattr(diag_mod, "_default_http_probe", _ok_probe)

    assert "system.diagnostics" not in OBSERVE_ONLY_METHODS
    # system.diagnostics inspects host state/subprocesses, so it stays out of NOT_WORK
    assert "system.diagnostics" not in NOT_WORK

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
        # Counts as quiet-window work for updates while never raising a visible indicator
        assert engine.worked > 0.0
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
        assert "collected_via" not in payload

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

    # Local fallback when no saved remote connection and no local helper is running
    empty_state = tmp_path / "no-helper-state"
    rc_fallback = main(["--state-dir", str(empty_state), "diagnostics", "--json"])
    assert rc_fallback == 0
    fallback_payload = json.loads(capsys.readouterr().out)
    assert fallback_payload["reach"]["helper_running"] is False
    assert fallback_payload["collected_via"] == "local_fallback"

    # Saved default unix:/// connection MUST NOT silently fall back to local (POSIX only)
    if os.name != "nt":
        unix_state = tmp_path / "unix-default-state"
        unix_state.mkdir()
        (unix_state / "connections.json").write_text(json.dumps({
            "default": {
                "url": f"unix://{unix_state / 'missing.sock'}",
                "token": "synth-tok",
                "device_id": "remote-unix-1",
            }
        }))
        rc_unix_fail = main(["--state-dir", str(unix_state), "diagnostics", "--json"])
        assert rc_unix_fail == 1
        unix_err = json.loads(capsys.readouterr().err)
        assert unix_err["error"]["code"] == "connection_failed"

    # Saved default unreachable TCP connection MUST NOT silently fall back to local (all OSes)
    unused_port = _unused_loopback_port()
    tunnel_state = tmp_path / "tunnel-default-state"
    tunnel_state.mkdir()
    (tunnel_state / "connections.json").write_text(json.dumps({
        "default": {
            "url": f"http://127.0.0.1:{unused_port}",
            "token": "synth-tok",
            "device_id": "remote-tunnel-1",
        }
    }))
    rc_tunnel_fail = main(["--state-dir", str(tunnel_state), "diagnostics", "--json"])
    assert rc_tunnel_fail == 1
    tunnel_err = json.loads(capsys.readouterr().err)
    assert tunnel_err["error"]["code"] == "connection_failed"

    # Explicit --local still falls back cleanly even when connections.json has a saved default
    rc_local_override = main(["--state-dir", str(tunnel_state), "--local", "diagnostics", "--json"])
    assert rc_local_override == 0
    local_override = json.loads(capsys.readouterr().out)
    assert local_override["collected_via"] == "local_fallback"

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


def test_format_diagnostics_summary_distinguishes_baseline_vs_live_version():
    summary = format_diagnostics_summary({
        "collected_via": "local_fallback",
        "platform": {"os": "windows", "arch": "AMD64", "hostname": "devbox", "user": "alice"},
        "amplifier_host": {
            "installed": True,
            "state_dir": "D:\\amp",
            "baseline_version": "0.142.20",
            "binary": {"version": "0.142.20"},
        },
        "service": {
            "manager": "windows",
            "status": "running",
            "items": [{"name": "Amp"}],
            "host_items": [{"name": "Amp"}],
            "helper_items": [{"name": "Reach"}],
            "error": None,
        },
        "health": {
            "url": "https://127.0.0.1:8941/api/health",
            "status": "ok",
            "http_status": 200,
            "latency_ms": 4.2,
            "version": "0.145.29",
        },
        "processes": {
            "items": [{"role": "amplifier_host", "pid": 123}, {"role": "reach_helper", "pid": 456}],
            "truncated": True,
        },
        "reach": {"helper_running": True, "helper_version": "0.6.13", "native_ready": True},
        "recent_errors": {
            "truncated": True,
            "scanned_files": ["host.log"],
            "entries": [{"file": "/logs/host.log", "line_number": 99, "message": "ERROR sample"}],
        },
    })
    assert "Host Diagnostics (windows / AMD64 / devbox / alice) [local_fallback]" in summary
    assert "installed (running v0.145.29, baseline v0.142.20)" in summary
    assert "installed v0.142.20" not in summary
    assert "1 host / 1 helper" in summary
    assert "amplifier_host:123, reach_helper:456" in summary
    assert "(truncated)" in summary
    assert "[host.log:99] ERROR sample" in summary


def test_redaction_linear_time_no_redos_on_truncated_paths_and_large_lines(tmp_path):
    # (a) Truncated Windows-path JSON with 30 escaped separators and no closing quote
    truncated_json = '{"level":"error","path":"C:' + "".join(f"\\\\d{i}" for i in range(30))
    # (b) Truncated key="C:\dir0\dir1..." without closing quote (benign and sensitive keys)
    truncated_kv_benign = 'path="C:' + "".join(f"\\dir{i}" for i in range(30))
    truncated_kv_secret = 'password="C:' + "".join(f"\\sec{i}" for i in range(30))
    # (c) 64 KB whitespace-free line and repeated key:prefix line
    huge_line_a = "ERROR:" + ("x" * 65536)
    huge_line_b = "a:" * 32768

    t0 = time.monotonic()
    out_json = redact_text(truncated_json)
    out_benign = redact_text(truncated_kv_benign)
    out_secret = redact_text(truncated_kv_secret)
    out_huge_a = redact_text(huge_line_a)
    out_huge_b = redact_text(huge_line_b)
    elapsed_direct = time.monotonic() - t0
    assert elapsed_direct < 2.0, f"Direct redaction took too long: {elapsed_direct:.4f}s"
    assert out_json == truncated_json
    assert out_benign == truncated_kv_benign
    assert "sec15" not in out_secret
    assert "[REDACTED]" in out_secret
    assert out_huge_a.endswith("...")
    assert out_huge_b.endswith("...")

    # Also verify _collect_recent_errors caps line length before running regexes/redaction
    home = tmp_path / "redos_home"
    logs = home / ".amplifier-unified" / "logs"
    logs.mkdir(parents=True)
    (logs / "host.log").write_text(
        truncated_json + "\n" + "ERROR " + truncated_kv_benign + "\n" + huge_line_a + "\n",
        encoding="utf-8",
    )

    t1 = time.monotonic()
    report = collect_diagnostics(
        platform_name="Linux",
        environ={"USER": "u", "HOME": str(home)},
        home=home,
        system_root=tmp_path / "sysroot",
        state_dir=tmp_path / "s",
        reach_info=_fake_reach_info(tmp_path / "s"),
        run_command=lambda argv, **kw: (0, "", ""),
        http_probe=_ok_probe,
        which=lambda _n: None,
        log_tail_bytes=131072,
    )
    elapsed_collect = time.monotonic() - t1
    assert elapsed_collect < 2.0, f"Log collection took too long: {elapsed_collect:.4f}s"
    assert len(report["recent_errors"]["entries"]) == 3


def test_real_consumer_network_json_server_yaml_and_loopback_http_fallback(tmp_path, monkeypatch):
    import amplifier_reach.diagnostics as diag_mod

    # 1. Real consumer-network.json schema: {schemaVersion, installationId, stableName, port}
    home_real = tmp_path / "real_consumer"
    cfg_real = home_real / ".amplifier-unified" / "config"
    tls_real = cfg_real / "tls"
    tls_real.mkdir(parents=True)
    ca_crt = tls_real / "ca.crt"
    ca_crt.write_text("SYNTH-LOCAL-CA")
    (cfg_real / "consumer-network.json").write_text(
        json.dumps({
            "schemaVersion": 1,
            "installationId": "inst-synth-001",
            "stableName": "workstation-synth",
            "port": 8942,
        })
    )
    seen_real: list[tuple[str, str | None]] = []

    def spy_real(url: str, *, timeout: float, verify_tls: bool, ca_file: str | None = None):
        seen_real.append((url, ca_file))
        return _ok_probe(url, timeout=timeout, verify_tls=verify_tls)

    rep_real = collect_diagnostics(
        platform_name="Linux",
        environ={"USER": "u", "HOME": str(home_real)},
        home=home_real,
        system_root=tmp_path / "sysroot",
        state_dir=tmp_path / "s1",
        reach_info=_fake_reach_info(tmp_path / "s1"),
        run_command=lambda argv, **kw: (0, "", ""),
        http_probe=spy_real,
        which=lambda _n: None,
    )
    assert rep_real["amplifier_host"]["configured_url"] == "https://127.0.0.1:8942/api/health"
    assert rep_real["health"]["url"] == "https://127.0.0.1:8942/api/health"
    assert rep_real["health"]["source"] == "config"
    assert seen_real == [("https://127.0.0.1:8942/api/health", str(ca_crt))]

    # 2. Dev/source config/server.yaml with tls.method: none -> http://
    home_dev = tmp_path / "dev_source"
    cfg_dev = home_dev / ".amplifier-unified" / "config"
    cfg_dev.mkdir(parents=True)
    (cfg_dev / "server.yaml").write_text("host: 0.0.0.0\nport: 8943\ntls:\n  method: none\n")
    rep_dev = collect_diagnostics(
        platform_name="Linux",
        environ={"USER": "u", "HOME": str(home_dev)},
        home=home_dev,
        system_root=tmp_path / "sysroot",
        state_dir=tmp_path / "s2",
        reach_info=_fake_reach_info(tmp_path / "s2"),
        run_command=lambda argv, **kw: (0, "", ""),
        http_probe=_ok_probe,
        which=lambda _n: None,
    )
    assert rep_dev["amplifier_host"]["configured_url"] == "http://127.0.0.1:8943/api/health"
    assert rep_dev["health"]["url"] == "http://127.0.0.1:8943/api/health"
    assert rep_dev["health"]["source"] == "config"

    # 3. Default loopback HTTPS probe hitting plain-HTTP server gets SSL WRONG_VERSION_NUMBER -> falls back to http://
    home_empty = tmp_path / "default_fallback"
    home_empty.mkdir()
    with health_server({"ok": True, "version": "0.146.1"}) as plain_http_url:
        https_same_port = "https://" + plain_http_url[len("http://") :]
        monkeypatch.setattr(diag_mod, "DEFAULT_HEALTH_URL", https_same_port)

        rep_fallback = collect_diagnostics(
            platform_name="Linux",
            environ={"USER": "u", "HOME": str(home_empty)},
            home=home_empty,
            system_root=tmp_path / "sysroot",
            state_dir=tmp_path / "s3",
            reach_info=_fake_reach_info(tmp_path / "s3"),
            run_command=lambda argv, **kw: (0, "", ""),
            which=lambda _n: None,
        )
        assert rep_fallback["health"]["source"] == "default"
        assert rep_fallback["health"]["reachable"] is True
        assert rep_fallback["health"]["status"] == "ok"
        assert rep_fallback["health"]["url"] == plain_http_url
        assert rep_fallback["health"]["version"] == "0.146.1"

        # Explicit https:// health_url MUST NOT silently downgrade to http://
        rep_explicit = collect_diagnostics(
            health_url=https_same_port,
            platform_name="Linux",
            environ={"USER": "u", "HOME": str(home_empty)},
            home=home_empty,
            system_root=tmp_path / "sysroot",
            state_dir=tmp_path / "s3",
            reach_info=_fake_reach_info(tmp_path / "s3"),
            run_command=lambda argv, **kw: (0, "", ""),
            which=lambda _n: None,
        )
        assert rep_explicit["health"]["source"] == "explicit"
        assert rep_explicit["health"]["reachable"] is False
        assert rep_explicit["health"]["status"] == "unreachable"
        assert rep_explicit["health"]["url"] == https_same_port


def test_linear_time_process_name_and_crafted_url_kv_redaction():
    # 1. _derive_process_name with 120,000 spaces in macOS .app args must complete linearly
    spaced_cmd = "/Applications/Amplifier Reach.app/Contents/MacOS/Amplifier Reach" + (" " * 120_000) + "tail"
    t0 = time.monotonic()
    name_spaced = _derive_process_name(spaced_cmd)
    name_flagged = _derive_process_name(
        "/Applications/Amplifier Reach.app/Contents/MacOS/Amplifier Reach   --remote " + (" " * 120_000)
    )
    elapsed_proc = time.monotonic() - t0
    assert elapsed_proc < 2.0, f"_derive_process_name took too long: {elapsed_proc:.4f}s"
    assert name_spaced == "Amplifier Reach"
    assert name_flagged == "Amplifier Reach"

    # 2. 100 crafted 4096-char URL/KV/CLI-flag lines (including schemeless "://" and "1://") must stay linear
    crafted_templates = [
        "a" * MAX_REDACT_INPUT_LENGTH,
        ("a." * (MAX_REDACT_INPUT_LENGTH // 2)),
        ("-a" * (MAX_REDACT_INPUT_LENGTH // 2)),
        ("--" * (MAX_REDACT_INPUT_LENGTH // 2)),
        ("a://b " * 682) + "a://",
        ("://" * (MAX_REDACT_INPUT_LENGTH // 3)),
        ("1://" * (MAX_REDACT_INPUT_LENGTH // 4)),
        ("a://b," * (MAX_REDACT_INPUT_LENGTH // 6)),
        "https://a" + ("://" * ((MAX_REDACT_INPUT_LENGTH - 9) // 3)),
    ]
    crafted_lines = [crafted_templates[idx % len(crafted_templates)] for idx in range(100)]
    t1 = time.monotonic()
    results = [redact_text(line) for line in crafted_lines]
    elapsed_redact = time.monotonic() - t1
    assert elapsed_redact < 5.0, f"100 crafted 4096-char lines took too long: {elapsed_redact:.4f}s"
    assert len(results) == 100

    # 3. Scaling check: 8x input growth on schemeless and glued URL patterns must stay sub-quadratic
    def _measure_url_batch(scale: int) -> float:
        batch = [
            "://" * scale,
            "1://" * scale,
            "a://b," * scale,
            "https://a" + ("://" * scale),
        ]
        # Take minimum across 3 rounds to reduce CI runner scheduling jitter
        best = float("inf")
        for _ in range(3):
            start = time.perf_counter()
            for _ in range(10):
                for item in batch:
                    redact_text(item)
            best = min(best, time.perf_counter() - start)
        return best

    small_elapsed = _measure_url_batch(64)
    large_elapsed = _measure_url_batch(512)  # 8x larger (quadratic would be ~64x slower)
    assert large_elapsed < 5.0, f"Large URL redaction batch took too long: {large_elapsed:.4f}s"
    assert large_elapsed <= max(small_elapsed * 25.0, 0.1), (
        f"Non-linear scaling detected: small={small_elapsed:.4f}s large={large_elapsed:.4f}s "
        f"ratio={large_elapsed / max(small_elapsed, 1e-9):.1f}x"
    )


def test_glued_urls_non_ascii_kv_and_process_name_redaction():
    # 1. Glued URLs (comma-separated, query-embedded, back-to-back) redact every embedded scheme:// credential
    sec_a = "gluedUrl" + "Pass101"
    sec_b = "redirectUrl" + "Pass202"
    sec_c = "firstUrl" + "Pass303"

    glued_comma = "https://a.example/x,https://" + "u:" + sec_a + "@h.example/p"
    cleaned_comma = redact_text(glued_comma)
    assert sec_a not in cleaned_comma
    assert cleaned_comma == "https://a.example/x,https://[REDACTED]@h.example/p"

    glued_redirect = "https://login.example/r?next=https://" + "u:" + sec_b + "@h/"
    cleaned_redirect = redact_text(glued_redirect)
    assert sec_b not in cleaned_redirect
    assert cleaned_redirect == "https://login.example/r?next=https://[REDACTED]@h/"

    glued_both = (
        "https://" + "u1:" + sec_c + "@a.example/x,https://" + "u2:" + sec_a + "@b.example/y"
    )
    cleaned_both = redact_text(glued_both)
    assert sec_c not in cleaned_both
    assert sec_a not in cleaned_both
    assert cleaned_both == "https://[REDACTED]@a.example/x,https://[REDACTED]@b.example/y"

    glued_adjacent = "https://https://" + "u:" + sec_a + "@h/"
    cleaned_adjacent = redact_text(glued_adjacent)
    assert sec_a not in cleaned_adjacent
    assert cleaned_adjacent == "https://https://[REDACTED]@h/"

    # Pathless credentialed URLs glued directly onto a subsequent scheme:// (empty-host guard regression)
    for glued_case in (
        "http://" + "u:" + sec_a + "@hosthttps://x/",
        "https://" + "u:" + sec_a + "@h1https://" + "u:" + sec_b + "@h2",
        "https://" + "u:" + sec_a + "@a.example...https://b/",
        "https://" + "u:" + sec_a + "@h://",
        "https://" + "u:p/" + sec_a + "@hosthttps://x/",
        "postgres://" + "app:ab/" + sec_a + "==@db.internalhttps://x/",
        "https://" + "user:pa#" + sec_a + "@host/x",
        "https://" + "user:pa?" + sec_a + "@host/x",
        "HTTPS_PROXY=http://" + r"corp\user:pa#" + sec_a + "@proxy:8080",
    ):
        cleaned_case = redact_text(glued_case)
        assert sec_a not in cleaned_case, f"Leaked in: {cleaned_case}"
        assert sec_b not in cleaned_case, f"Leaked in: {cleaned_case}"
        assert "[REDACTED]@" in cleaned_case

    # Benign query/fragment emails without credentials stay unredacted
    assert redact_text("https://host.example?email=alice@example.com") == "https://host.example?email=alice@example.com"

    assert redact_text("://" * 20) == "://" * 20
    assert redact_text("1://" * 20) == "1://" * 20

    # 2. Keys directly after non-ASCII text redact cleanly
    sec_pw = "cjkPrefix" + "Secret404"
    sec_cli = "cjkCli" + "Secret505"
    cleaned_kv = redact_text("失败pass" + "word=" + sec_pw + " ok=1")
    assert sec_pw not in cleaned_kv
    assert cleaned_kv == "失败password=[REDACTED] ok=1"

    cleaned_cli = redact_text("失败--tok" + "en " + sec_cli + " --ok")
    assert sec_cli not in cleaned_cli
    assert cleaned_cli == "失败--token [REDACTED] --ok"

    # 3. _derive_process_name redacts secrets and bounds length on macOS .app commands without flags
    sec_proc = "procMac" + "Secret606"
    mac_cmd_secret = "/Applications/Amplifier.app/Contents/MacOS/Amplifier serve tok" + "en=" + sec_proc
    derived_secret = _derive_process_name(mac_cmd_secret)
    assert sec_proc not in derived_secret
    assert "[REDACTED]" in derived_secret

    mac_cmd_url = "/Applications/Amplifier.app/Contents/MacOS/Amplifier serve https://" + "u:" + sec_proc + "@h.example"
    derived_url = _derive_process_name(mac_cmd_url)
    assert sec_proc not in derived_url

    mac_cmd_long = "/Applications/Amplifier.app/Contents/MacOS/Amplifier " + ("argvalue " * 40)
    derived_long = _derive_process_name(mac_cmd_long)
    assert len(derived_long) <= MAX_PROCESS_NAME_LENGTH


def test_redaction_escaped_quotes_sensitive_pass_cookies_and_truncation_boundary(tmp_path):
    # 1. Escaped quotes after unquoted keys, CLI flags, and headers (e.g. JSON-embedded commands)
    sec_api = "escApi" + "Val With Spaces 11"
    sec_pw = "escPass" + "Val 22"
    sec_tok = "escCliTok" + "Val 33"
    sec_sgl = "escSingle" + "Val 44"
    sec_hdr = "escHeader" + "Val 55"
    escaped_cases = [
        ('{"command": "export API_' + 'KEY=\\"' + sec_api + '\\""}', sec_api),
        ('password=\\"' + sec_pw + '\\" user=alice', sec_pw),
        ('{"cmd": "cli --tok' + 'en \\"' + sec_tok + '\\" --ok"}', sec_tok),
        ("sec" + "ret=\\'" + sec_sgl + "\\' ok=1", sec_sgl),
        ("cli --sec" + "ret \\'" + sec_sgl + "\\' --ok", sec_sgl),
        ('{"log": "X-API-' + 'Key: \\"' + sec_hdr + '\\""}', sec_hdr),
    ]
    for raw, leaked in escaped_cases:
        cleaned = redact_text(raw)
        assert leaked not in cleaned, f"Escaped-quote secret {leaked!r} leaked in: {cleaned!r}"
        assert "[REDACTED]" in cleaned
    # Structure around escaped-quote redaction stays clean
    assert redact_text('{"command": "export API_' + 'KEY=\\"' + sec_api + '\\""}') == (
        '{"command": "export API_KEY=\\"[REDACTED]\\""}'
    )

    # 2. pass, *_pass, and cookies are redacted without over-redacting benign words
    p_val = "synthPass" + "Val66"
    c_val = "synthCookie" + "Val77"
    for raw, leaked in (
        ("pa" + "ss=" + p_val, p_val),
        ("db_pa" + "ss=" + p_val, p_val),
        ('{"redisPa' + 'ss": "' + p_val + '", "cookies": "' + c_val + '"}', p_val),
        ("Cookies: sid=" + c_val + "; csrf=" + p_val, c_val),
    ):
        cleaned = redact_text(raw)
        assert leaked not in cleaned, f"Key secret {leaked!r} leaked in: {cleaned!r}"
        assert "[REDACTED]" in cleaned
    assert redact_text("bypass=true compass=north tests_passed=12") == "bypass=true compass=north tests_passed=12"
    mapped = _redact_mapping({"pass": p_val, "db_pass": p_val, "cookies": c_val, "bypass": True, "passed": 5})
    assert mapped["pass"] == "[REDACTED]"
    assert mapped["db_pass"] == "[REDACTED]"
    assert mapped["cookies"] == "[REDACTED]"
    assert mapped["bypass"] is True
    assert mapped["passed"] == 5

    # 3. Truncation-boundary safety: URL credential and JWT straddling char 4096 after earlier prefix redaction
    early_secret = "earlyPrefix" + "Secret888"
    url_user = "aliceBoundary"
    url_pass = "boundaryUrl" + "Pass999"
    straddling_url = "https://" + url_user + ":" + url_pass + "@internal.example/api"
    prefix_head = f"ERROR auth failed api_key={early_secret} "
    pad_len = MAX_REDACT_INPUT_LENGTH - len(prefix_head) - 18  # Places url_user:url_pass right across char 4096
    url_line = prefix_head + ("x " * (pad_len // 2)) + straddling_url
    assert len(url_line) > MAX_REDACT_INPUT_LENGTH

    redacted_url_line = redact_text(url_line)
    assert early_secret not in redacted_url_line
    assert url_user not in redacted_url_line
    assert "boundaryUrl" not in redacted_url_line
    assert url_pass not in redacted_url_line
    assert "api_key=[REDACTED]" in redacted_url_line
    assert redacted_url_line.endswith("...")

    jwt_hdr = "eyJ" + "hbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"
    jwt_body = "eyJ" + "zdWIiOiJib3VuZGFyeVRlc3RVc2VyIn0"
    jwt_sig = "boundarySig" + "PayloadXYZ123"
    straddling_jwt = f"{jwt_hdr}.{jwt_body}.{jwt_sig}"
    jwt_pad_len = MAX_REDACT_INPUT_LENGTH - len(prefix_head) - (len(jwt_hdr) + 10)
    jwt_line = prefix_head + ("y " * (jwt_pad_len // 2)) + straddling_jwt
    assert len(jwt_line) > MAX_REDACT_INPUT_LENGTH

    redacted_jwt_line = redact_text(jwt_line)
    assert early_secret not in redacted_jwt_line
    assert jwt_hdr not in redacted_jwt_line
    assert jwt_body[:10] not in redacted_jwt_line
    assert jwt_sig not in redacted_jwt_line
    assert "api_key=[REDACTED]" in redacted_jwt_line
    assert redacted_jwt_line.endswith("...")

    # Also verify _collect_recent_errors preserves boundary safety (does not pre-slice before redact_text)
    home = tmp_path / "trunc_home"
    logs = home / ".amplifier-unified" / "logs"
    logs.mkdir(parents=True)
    (logs / "host.log").write_text(url_line + "\n", encoding="utf-8")
    report = collect_diagnostics(
        platform_name="Linux",
        environ={"USER": "u", "HOME": str(home)},
        home=home,
        system_root=tmp_path / "sysroot",
        state_dir=tmp_path / "s",
        reach_info=_fake_reach_info(tmp_path / "s"),
        run_command=lambda argv, **kw: (0, "", ""),
        http_probe=_ok_probe,
        which=lambda _n: None,
        log_tail_bytes=16384,
    )
    assert len(report["recent_errors"]["entries"]) == 1
    logged_msg = report["recent_errors"]["entries"][0]["message"]
    assert early_secret not in logged_msg
    assert url_user not in logged_msg
    assert "boundaryUrl" not in logged_msg
    assert "api_key=[REDACTED]" in logged_msg
