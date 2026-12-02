import json
import socket
import sys
import threading
import time
from contextlib import contextmanager
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from amplifier_reach.client import AmplifierReach
from amplifier_reach.engine import Engine
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.installation import ensure_running, inspect_installation, local_client
from amplifier_reach.server import make_server


class Native:
    def release_inputs(self):
        pass

    def capabilities(self):
        return {"platform": "windows", "native": True}

    def foreground(self):
        return {"available": True, "target": {"id": "exact-foreground", "kind": "window"}}


@contextmanager
def endpoint(root):
    engine = Engine(root, Native())
    link = engine.store.create_link("setup-test", mode="full-computer")
    server = make_server(engine, port=0)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    url = f"http://127.0.0.1:{server.server_port}"
    client = AmplifierReach(url, token=link["token"], device_id=link["device_id"], state_dir=root)
    try:
        yield engine, link, client
    finally:
        server.shutdown()
        server.server_close()
        worker.join(2)
        engine.close()


def test_one_use_handoff_retains_scope_and_revocation(tmp_path):
    with endpoint(tmp_path) as (engine, full, client), httpx.Client(trust_env=False) as http:
        browser = client.enroll("integrated-browser", access_mode="browser-only")
        narrow = AmplifierReach(client.url, token=browser["token"], state_dir=tmp_path)
        with pytest.raises(AmplifierReachError, match="browser-only"):
            narrow.handoff("access")
        with pytest.raises(AmplifierReachError, match="full-computer"):
            narrow.enroll("cannot-escalate")
        handoff = narrow.handoff("profiles")
        assert full["token"] not in handoff["url"] and browser["token"] not in handoff["url"]
        ticket = parse_qs(urlsplit(handoff["url"]).fragment)["handoff"][0]
        denied = http.post(client.url + "/handoff/claim", json={"handoff": ticket}, headers={"Origin": "https://foreign.example"})
        assert denied.status_code == 403
        claim = http.post(client.url + "/handoff/claim", json={"handoff": ticket})
        assert claim.status_code == 200
        session = claim.json()
        assert session["access_mode"] == "browser-only"
        replay = http.post(client.url + "/handoff/claim", json={"handoff": ticket})
        assert replay.json()["error"]["code"] == "handoff_expired"
        ui = AmplifierReach(client.url, token=session["token"], state_dir=tmp_path)
        assert ui.call("system.info")["access_mode"] == "browser-only"
        with pytest.raises(AmplifierReachError, match="browser-only"):
            ui.call("desktop.foreground")
        engine.store.revoke(browser["link_id"])
        with pytest.raises(AmplifierReachError, match="revoked"):
            ui.call("system.info")


def test_link_enrollment_does_not_consume_existing_pairing_and_inventory_is_secret_free(tmp_path):
    with endpoint(tmp_path) as (engine, _, client):
        code = engine.store.new_pairing_code()
        delegated = client.enroll("host integration")
        assert delegated["access_mode"] == "browser-only"
        paired = engine.store.pair(code, "other caller")
        assert paired["link_id"] != delegated["link_id"]
        (tmp_path / "connections.json").write_text(json.dumps({"owned": delegated}))
        values = client.connections()
        assert values == [{"id": "owned", "name": "owned", "device_id": delegated["device_id"], "access_mode": "browser-only"}]
        assert "token" not in json.dumps(values) and "http" not in json.dumps(values)


def test_local_inspection_ignores_saved_remote_default_and_never_replaces_revoked(tmp_path, monkeypatch):
    with endpoint(tmp_path) as (engine, link, client):
        (tmp_path / "local-connection.json").write_text(json.dumps({**link, "url": client.url}))
        (tmp_path / "connections.json").write_text(json.dumps({"default": {"url": "https://unreachable.invalid", "token": "other"}}))
        assert local_client(tmp_path).call("system.info")["device_id"] == link["device_id"]
        assert inspect_installation(tmp_path)["ready"]
        # Even unrelated damaged remote config cannot redirect or prevent local reuse.
        (tmp_path / "connections.json").write_text("broken")
        monkeypatch.setattr("amplifier_reach.installation.subprocess.Popen", lambda *a, **k: pytest.fail("unexpected launch"))
        assert ensure_running(tmp_path)["reused"]
        engine.store.revoke(link["link_id"])
        result = ensure_running(tmp_path)
        assert result["status"] == "unavailable" and not result["started"]
        assert result["error"]["code"] == "unauthorized"


def test_missing_inspection_is_read_only(tmp_path):
    absent = tmp_path / "absent"
    assert not inspect_installation(absent)["ready"]
    assert not absent.exists()


def test_local_mcp_discovery_outlives_the_short_installation_probe(tmp_path):
    import subprocess

    class SlowCapabilities(Native):
        def capabilities(self):
            # A cold native capability probe can take longer than installation
            # liveness inspection. Ordinary MCP calls must retain their budget.
            time.sleep(3.3)
            return super().capabilities()

    with endpoint(tmp_path) as (engine, link, client):
        engine.backend = SlowCapabilities()
        (tmp_path / "local-connection.json").write_text(json.dumps({**link, "url": client.url}))
        assert inspect_installation(tmp_path, timeout=0.5)["ready"]
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-11-25", "capabilities": {}}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "amplifier_reach_methods", "arguments": {}}},
        ]
        completed = subprocess.run(
            [sys.executable, "-m", "amplifier_reach", "--state-dir", str(tmp_path), "--local", "mcp"],
            input="".join(json.dumps(row) + "\n" for row in messages),
            text=True, capture_output=True, check=True, timeout=20,
        )
        responses = {row["id"]: row for row in map(json.loads, completed.stdout.splitlines())}
        result = responses[2]["result"]
        assert not result.get("isError"), result
        value = json.loads(result["content"][0]["text"])
        assert "caller.readiness" in {row["method"] for row in value["methods"]}
        assert value["capabilities"]["native"]["platform"] == "windows"


@pytest.mark.parametrize("native,expected", [
    ({}, "native_readiness_unknown"),
    ({"platform": "windows", "native": True}, "native_readiness_unknown"),
    ({"platform": "windows", "native": True, "ready": False}, "native_readiness_unknown"),
    ({"platform": "windows", "native": True, "ready": True}, None),
    ({"platform": "macos", "native": True}, "native_readiness_unknown"),
    ({"platform": "macos", "native": True, "permission_setup": {"missing": ["screen_capture"]}}, "native_setup_required"),
    ({"platform": "macos", "native": True, "permission_setup": {"missing": []}}, None),
    ({"platform": "linux", "native_input": False, "capture": True}, "native_setup_required"),
])
def test_readiness_never_infers_native_setup_from_missing_flags(tmp_path, native, expected):
    client = AmplifierReach(state_dir=tmp_path)
    def call(method):
        return {"system.info": {"access_mode": "full-computer"}, "system.capabilities": {"native": native}, "browser.profiles": []}[method]
    client.call = call
    result = client.readiness(require_native=True)
    assert result["ready"] == (expected is None)
    assert result["target_verified"] is False
    if expected:
        assert result["issues"][0]["code"] == expected


def test_foreground_is_read_only_and_exact(tmp_path):
    with endpoint(tmp_path) as (_, _, client):
        assert client.call("desktop.foreground")["target"]["id"] == "exact-foreground"


def test_real_quiet_source_start_reuses_one_owned_helper(tmp_path, monkeypatch):
    import subprocess

    from amplifier_reach import installation

    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    original = subprocess.Popen
    processes = []
    def start(*args, **kwargs):
        process = original(*args, **kwargs)
        processes.append(process)
        return process
    monkeypatch.setattr(installation.subprocess, "Popen", start)
    try:
        first = ensure_running(tmp_path, executable=sys.executable, port=port, timeout=15)
        assert first["ready"] and first["started"], first
        second = ensure_running(tmp_path, executable=sys.executable, port=port, timeout=15)
        assert second["ready"] and second["reused"] and not second["started"]
        assert len(processes) == 1
        connection = json.loads((tmp_path / "local-connection.json").read_text())
        assert connection["url"].startswith("http://127.0.0.1:")
        assert "--remote" not in processes[0].args and "--open" not in processes[0].args
    finally:
        for process in processes:
            process.terminate()
            process.wait(timeout=10)


def test_old_mac_app_is_not_launched_without_quiet_support(tmp_path, monkeypatch):
    from amplifier_reach import installation

    monkeypatch.setattr(installation, "inspect_installation", lambda *a, **k: {
        "status": "not_running", "ready": False, "installation": {
            "launcher": {"kind": "mac-app", "quiet_start": False, "command": ["not-run"]}}})
    monkeypatch.setattr(installation.subprocess, "Popen", lambda *a, **k: pytest.fail("old app launch"))
    result = ensure_running(tmp_path)
    assert result["status"] == "needs_update" and not result["ready"]


def test_handoff_expiry_and_revoked_unclaimed_ticket(tmp_path, monkeypatch):
    from amplifier_reach.handoff import Handoffs
    from amplifier_reach.state import Store

    now = [10.0]
    monkeypatch.setattr("amplifier_reach.handoff.time.monotonic", lambda: now[0])
    store = Store(tmp_path)
    link = store.create_link("owned", mode="full-computer")
    handoffs = Handoffs(store)
    expired = handoffs.create(link["link_id"])["handoff"]
    now[0] += 61
    with pytest.raises(AmplifierReachError, match="expired"):
        handoffs.claim(expired)
    ticket = handoffs.create(link["link_id"])["handoff"]
    session = handoffs.claim(ticket)
    now[0] += 1801
    assert handoffs.authenticate(session["token"]) is None
    pending = handoffs.create(link["link_id"])["handoff"]
    store.revoke(link["link_id"])
    with pytest.raises(AmplifierReachError, match="revoked"):
        handoffs.claim(pending)


def test_extension_setup_preserves_another_installations_registration(tmp_path, monkeypatch):
    import sys

    from amplifier_reach import browser_host

    pointer = tmp_path / "registration.json"
    previous = json.dumps({"state_dir": str(tmp_path / "existing")})
    pointer.write_text(previous)
    monkeypatch.setattr(browser_host, "registration_pointer", lambda: pointer)
    candidate = tmp_path / "new"
    with pytest.raises(AmplifierReachError) as failure:
        browser_host.configure(candidate, "http://127.0.0.1:7331", sys.executable)
    assert failure.value.code == "registration_in_use"
    assert pointer.read_text() == previous and not candidate.exists()


def test_local_cli_cannot_silently_select_saved_remote(tmp_path, capsys):
    from amplifier_reach.cli import main

    with endpoint(tmp_path) as (_, link, client):
        (tmp_path / "local-connection.json").write_text(json.dumps({**link, "url": client.url}))
        (tmp_path / "connections.json").write_text(json.dumps({"default": {"url": "https://unreachable.invalid", "token": "other"}}))
        assert main(["--state-dir", str(tmp_path), "--local", "call", "system.info"]) == 0
        assert json.loads(capsys.readouterr().out)["device_id"] == link["device_id"]


def test_enrollment_file_is_directly_usable_without_private_state_format(tmp_path, capsys):
    from amplifier_reach.cli import main

    with endpoint(tmp_path / "helper") as (engine, link, client):
        root = tmp_path / "helper"
        (root / "local-connection.json").write_text(json.dumps({**link, "url": client.url}))
        credential = tmp_path / "integration.json"
        assert main(["--state-dir", str(root), "installation", "link", "--output-file", str(credential)]) == 0
        emitted = capsys.readouterr()
        assert "token" not in emitted.out
        delegated = AmplifierReach.from_connection_file(credential, state_dir=tmp_path / "caller")
        assert delegated.call("system.info")["access_mode"] == "browser-only"
        assert main(["--state-dir", str(tmp_path / "caller"), "--connection-file", str(credential), "call", "system.info"]) == 0
        assert json.loads(capsys.readouterr().out)["device_id"] == link["device_id"]
        assert not (tmp_path / "caller" / "connections.json").exists()
        engine.store.revoke(json.loads(credential.read_text())["link_id"])
        with pytest.raises(AmplifierReachError, match="revoked"):
            delegated.call("system.info")
