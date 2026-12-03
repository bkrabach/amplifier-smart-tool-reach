"""A bounded wait reports the helper, the boot and the desktop as separate facts."""

import json
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager

import pytest
from amplifier_reach.client import AmplifierReach
from amplifier_reach.engine import Engine
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.server import make_server


class Native:
    ready = True

    def capabilities(self):
        return {"platform": "windows", "native": True, "ready": self.ready}

    def release_inputs(self):
        pass


@contextmanager
def helper(root, port=0):
    engine = Engine(root, Native())
    link = engine.store.create_link("wait-test", mode="full-computer")
    server = make_server(engine, port=port)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    url = f"http://127.0.0.1:{server.server_port}"
    try:
        yield engine, link, AmplifierReach(url, token=link["token"], device_id=link["device_id"], state_dir=root)
    finally:
        server.shutdown()
        server.server_close()
        worker.join(2)
        engine.close()


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_boot_identity_is_stable_opaque_and_separate_from_the_helper_start(tmp_path):
    from amplifier_reach import jobs

    with helper(tmp_path) as (engine, link, client):
        first, again = client.call("system.info"), client.call("system.info")
        assert first["boot_id"] and first["boot_id"] == again["boot_id"]
        assert first["boot_id"] != jobs.boot_identity() and len(first["boot_id"]) == 32
        assert first["helper_started"] == again["helper_started"] <= time.time()
        assert "boot-identity" in first["protocol"]["features"]
    with helper(tmp_path) as (engine, link, client):
        restarted_helper = client.call("system.info")
        assert restarted_helper["boot_id"] == first["boot_id"]
        assert restarted_helper["helper_started"] > first["helper_started"]


def test_an_answering_helper_is_ready_at_once_and_a_restart_needs_its_own_evidence(tmp_path):
    with helper(tmp_path) as (engine, link, client):
        before = client.call("system.info")
        ready = client.wait(timeout=5)
        assert ready["status"] == "ready" and ready["ready"] and ready["waited_seconds"] < 3
        assert ready["helper"]["reachable"] and ready["helper"]["authenticated"]
        assert ready["boot"] == {"changed": None, "before": None, "now": before["boot_id"]}
        assert ready["desktop"]["ready"] is True and ready["target_verified"] is False
        # A restart was "requested" but the device kept running: same boot, so not restarted.
        same = client.wait(timeout=3, since=before)
        assert same["status"] == "not_restarted" and not same["ready"]
        assert same["boot"]["changed"] is False and same["helper"]["reachable"]
        assert 2 <= same["waited_seconds"] <= 6
        # The helper answering from another boot is the evidence of a restart.
        other = client.wait(timeout=3, since="identity-of-an-earlier-boot")
        assert other["status"] == "ready" and other["boot"]["changed"] is True
        assert "restarted" in other["message"] and "restarted" not in ready["message"]
        assert client.call("caller.wait", {"timeout": 1})["status"] == "ready"


def test_silence_is_reported_as_unknown_and_a_refused_route_as_just_that(tmp_path):
    client = AmplifierReach(f"http://127.0.0.1:{free_port()}", token="unused", state_dir=tmp_path)
    silent = client.wait(timeout=1, since="earlier-boot")
    assert silent["status"] == "unreachable" and not silent["ready"]
    assert silent["helper"] == {"reachable": False}
    assert silent["boot"]["changed"] is None and silent["desktop"]["ready"] is None
    assert silent["route"] == {"answered": True, "detail": "refused"}
    assert "cannot tell" in silent["message"] and "refused" in silent["message"]


def test_the_wait_ends_when_the_helper_comes_back(tmp_path):
    port = free_port()
    with helper(tmp_path, port) as (engine, link, client):
        before = client.call("system.info")
    appeared = {}

    def later():
        time.sleep(1.5)
        with helper(tmp_path, port):
            appeared["at"] = time.monotonic()
            time.sleep(6)

    worker = threading.Thread(target=later, daemon=True)
    worker.start()
    began = time.monotonic()
    report = AmplifierReach(f"http://127.0.0.1:{port}", token=link["token"], state_dir=tmp_path).wait(timeout=15)
    assert report["status"] == "ready" and report["boot"]["now"] == before["boot_id"]
    assert 1 <= report["waited_seconds"] <= 8 and appeared["at"] - began < report["waited_seconds"] + 1
    assert report["helper"]["started"] > before["helper_started"]
    worker.join(10)


def test_a_helper_that_refuses_this_caller_ends_the_wait_with_its_reason(tmp_path):
    with helper(tmp_path) as (engine, link, client):
        engine.store.revoke(link["link_id"])
        refused = client.wait(timeout=10)
        assert refused["status"] == "unauthorized" and not refused["ready"]
        assert refused["helper"]["reachable"] and refused["helper"]["authenticated"] is False
        assert refused["waited_seconds"] < 3


def test_desktop_readiness_is_its_own_fact(tmp_path):
    with helper(tmp_path) as (engine, link, client):
        engine.backend.ready = False
        report = client.wait(timeout=1, require_native=True)
        assert report["status"] == "desktop_not_ready" and report["helper"]["reachable"]
        assert report["desktop"]["ready"] is None
        assert report["desktop"]["issues"][0]["code"] == "native_readiness_unknown"
        assert client.wait(timeout=1)["status"] == "ready"
    for bad in ({"timeout": -1}, {"timeout": 3601}, {"timeout": float("nan")}, {"since": 5}):
        with pytest.raises(AmplifierReachError) as refused:
            client.wait(**bad)
        assert refused.value.code == "invalid_request"


def test_cli_wait_prints_the_report_and_exits_nonzero_until_ready(tmp_path):
    with helper(tmp_path) as (engine, link, client):
        (tmp_path / "local-connection.json").write_text(json.dumps({**link, "url": client.url}))
        base = [sys.executable, "-m", "amplifier_reach", "--state-dir", str(tmp_path), "--local", "wait"]
        ready = subprocess.run([*base, "--timeout", "5"], capture_output=True, text=True, timeout=30)
        assert ready.returncode == 0 and json.loads(ready.stdout)["status"] == "ready"
        boot = json.loads(ready.stdout)["boot"]["now"]
        same = subprocess.run([*base, "--timeout", "1", "--since", boot], capture_output=True, text=True, timeout=30)
        assert same.returncode == 1 and json.loads(same.stdout)["status"] == "not_restarted"
        assert json.loads(same.stderr)["error"]["code"] == "not_restarted"
