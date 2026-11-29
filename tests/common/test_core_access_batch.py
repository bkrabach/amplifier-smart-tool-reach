import base64
import concurrent.futures
import json
import os
import sqlite3
import sys
import threading
import time

import httpx
import pytest
from amplifier_reach.client import AmplifierReach
from amplifier_reach.engine import Engine
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.server import make_server
from amplifier_reach.state import Store
from amplifier_reach.transport import request


class Native:
    def __init__(self):
        self.effects = []
        self.entered = threading.Event()
        self.released = threading.Event()
        self.hold = False

    def set_cancel_event(self, event):
        self.cancel = event

    def activity(self, target):
        return {"idle_seconds": 100}

    def observe(self, target, screenshot=True):
        return {"target": target, "effects": list(self.effects)}

    def release_inputs(self):
        self.released.set()

    def action(self, target, action, params):
        self.effects.append(params.get("text", action))
        self.entered.set()
        if self.hold:
            assert self.cancel.wait(2)
            assert self.released.wait(2)
            raise RuntimeError("Input interrupted after one event")
        return {"delivered": True}


class Browser:
    async def targets(self):
        return [{"id": "page", "kind": "browser"}]

    async def capabilities(self):
        return {"available": True}

    async def observe(self, target, screenshot=True):
        return {"target": target}

    async def close(self):
        pass


def test_browser_sensor_reads_activity_without_native_input_authority(tmp_path, monkeypatch):
    from amplifier_reach import browser

    class SensorNative(Native):
        def physical_activity(self, target):
            assert target["id"] == "page"
            return {"available": True, "idle_seconds": 4, "source": "fixture_sensor", "activity_marker": 12}

        def request_permissions(self, *args, **kwargs):
            raise AssertionError("Sensing must never request permission")

    class SensorBrowser(Browser):
        def __init__(self, *_):
            self.sensor = None

        def set_activity_sensor(self, callback):
            self.sensor = callback

        async def action(self, target, action, params):
            return {"activity": await self.sensor(target)}

    monkeypatch.setattr(browser, "BrowserManager", SensorBrowser)
    native = SensorNative()
    engine = Engine(tmp_path, native, idle_seconds=0)
    try:
        sensed = engine.call(
            "browser.action", {"target": {"id": "page"}, "action": "keys"}, access_mode="browser-only"
        )["result"]["activity"]
        assert sensed == {
            "available": True,
            "idle_seconds": 4.0,
            "source": "fixture_sensor",
            "activity_marker": 12,
        }
        with pytest.raises(AmplifierReachError, match="browser-only"):
            engine.call("desktop.action", {"target": {"id": "window"}}, access_mode="browser-only")
        assert native.effects == []
    finally:
        engine.close()


@pytest.mark.parametrize(
    "failure", [PermissionError("No existing permission"), {"available": True, "idle_seconds": float("nan")}]
)
def test_browser_sensor_reports_unavailable_without_prompt_or_fake_idle(tmp_path, failure):
    import asyncio

    class SensorNative(Native):
        def physical_activity(self, target):
            if isinstance(failure, Exception):
                raise failure
            return failure

    native = SensorNative()
    engine = Engine(tmp_path, native)
    try:
        value = asyncio.run(engine._browser_physical_activity({"id": "page"}))
        assert value["available"] is False
        assert "idle_seconds" not in value and "activity_marker" not in value
        assert native.effects == []
    finally:
        engine.close()


def test_existing_links_migrate_full_and_pairing_cannot_expand_scope(tmp_path):
    db = sqlite3.connect(tmp_path / "reach.sqlite3")
    db.execute("CREATE TABLE links (id TEXT PRIMARY KEY, name TEXT, token_hash TEXT, created REAL)")
    db.execute("INSERT INTO links VALUES ('old','trusted','hash',0)")
    db.commit()
    db.close()
    store = Store(tmp_path)
    assert store.link_mode("old") == "full-computer"
    code = store.new_pairing_code(mode="browser-only")
    with pytest.raises(AmplifierReachError) as denied:
        store.pair(code, "caller", mode="full-computer")
    assert denied.value.code == "access_denied"
    link = store.pair(code, "caller")
    assert store.link_mode(link["link_id"]) == "browser-only"
    assert link["access_mode"] == "browser-only"


def test_browser_mode_blocks_every_full_route_and_batch_preflights(tmp_path):
    engine = Engine(tmp_path / "state")
    engine.browser = Browser()
    link = engine.store.pair(engine.store.new_pairing_code(mode="browser-only"), "browser")
    client = engine.for_link(link["link_id"])
    path = tmp_path / "must-not-exist"
    try:
        assert client.call("system.info")["access_mode"] == "browser-only"
        assert client.call("system.capabilities")["native"]["available"] is False
        assert engine.backend is None
        for method in (
            "desktop.targets",
            "files.read",
            "files.write",
            "process.run",
            "environment.create",
            "links.list",
            "links.revoke",
        ):
            with pytest.raises(AmplifierReachError) as denied:
                client.call(method, {"path": str(path), "access_mode": "full-computer"})
            assert denied.value.code == "access_denied"
        for options in (
            {"executable_path": sys.executable},
            {"args": ["--load-extension=/tmp/untrusted"]},
            {"user_data_dir": str(tmp_path)},
            {"env": {"LD_PRELOAD": "untrusted"}},
            {"channel": sys.executable},
        ):
            with pytest.raises(AmplifierReachError) as launch:
                client.call("browser.open", options)
            assert launch.value.code == "access_denied"
        engine._authorize("browser.open", {"channel": "msedge", "headless": True}, "browser-only")
        with pytest.raises(AmplifierReachError):
            client.call(
                "operations.batch",
                {"steps": [{"method": "files.write", "params": {"path": str(path), "base64": "eA=="}}]},
            )
        assert not path.exists()
        interrupted = client.call("control.stop")
        assert interrupted["scope"] == "browser"
        assert engine.store.status("device")["generation"] == 0
        with pytest.raises(AmplifierReachError):
            client.call("control.stop", {"scope": "native-window"})
        assert engine.store.status("native-window")["generation"] == 0
        engine.store.revoke(link["link_id"])
        with pytest.raises(AmplifierReachError) as revoked:
            client.call("system.info")
        assert revoked.value.code == "unauthorized"
    finally:
        engine.close()


def test_late_work_and_queued_input_cancel_but_fresh_observed_work_runs(tmp_path):
    native = Native()
    native.hold = True
    engine = Engine(tmp_path, native, idle_seconds=0.01)
    target = {"id": "window"}
    old = engine.call("desktop.observe", {"target": target})["work"]
    action = {"target": target, "action": "type", "params": {"text": "old"}, "work": old}
    try:
        with concurrent.futures.ThreadPoolExecutor() as pool:
            active = pool.submit(engine.call, "desktop.action", action)
            assert native.entered.wait(2)
            queued = pool.submit(engine.call, "desktop.action", {**action, "params": {"text": "queued"}})
            engine.call("control.stop", {"scope": "window"})
            for future in (active, queued):
                with pytest.raises(AmplifierReachError) as cancelled:
                    future.result(timeout=2)
                assert cancelled.value.code == "human_requested"
            assert native.effects == ["old"]
            assert native.released.is_set()
        with pytest.raises(AmplifierReachError) as late:
            engine.call("desktop.action", action)
        assert late.value.code == "human_requested"
        native.hold = False
        fresh = engine.call("control.begin", {"route": "desktop", "target": target})["work"]
        result = engine.call("desktop.action", {**action, "work": fresh, "params": {"text": "new"}})
        # Waiting for recent Stop activity returns fresh observation, never stale input.
        if result["result"].get("status") == "not_started":
            engine.call(
                "desktop.action", {**action, "work": result["result"]["work"], "params": {"text": "new"}}
            )
        assert native.effects == ["old", "new"]
        assert engine.call("control.status")["activity"] == []
    finally:
        engine.close()
    restarted = Engine(tmp_path, native, idle_seconds=0)
    try:
        with pytest.raises(AmplifierReachError):
            restarted.call("desktop.action", {**action, "work": fresh})
        latest = restarted.call("desktop.observe", {"target": target})["work"]
        restarted.call("desktop.action", {**action, "work": latest, "params": {"text": "restart"}})
        assert native.effects[-1] == "restart"
    finally:
        restarted.close()


def test_batch_preserves_partial_result_skips_later_effects_and_does_not_replay(tmp_path):
    engine = Engine(tmp_path / "state")
    written, skipped = tmp_path / "written", tmp_path / "skipped"
    steps = [
        {"method": "files.write", "params": {"path": str(written), "base64": "eA=="}},
        {"method": "files.read", "params": {"path": str(tmp_path / "missing")}},
        {"method": "files.write", "params": {"path": str(skipped), "base64": "eA=="}},
    ]
    try:
        result = engine.call("operations.batch", {"steps": steps}, request_id="batch")
        assert result["status"] == "partial"
        assert result["steps"][0]["status"] == "complete"
        assert result["steps"][1]["status"] == "failed"
        assert result["steps"][2]["status"] == "not_started"
        assert not skipped.exists()
        written.write_text("changed after batch")
        assert engine.call("operations.batch", {"steps": steps}, request_id="batch") == result
        assert written.read_text() == "changed after batch"
        assert engine.call("operations.get", {"request_id": "batch"})["result"] == result
        with pytest.raises(AmplifierReachError):
            engine.call("operations.get", {"request_id": "batch"}, access_mode="browser-only")
    finally:
        engine.close()


def test_nonzero_process_exit_retains_output_and_stops_dependent_batch_work(tmp_path):
    from amplifier_reach.errors import incomplete_result

    engine = Engine(tmp_path / "state")
    dependent = tmp_path / "must-not-run"
    try:
        receipt = engine.call(
            "operations.batch",
            {
                "steps": [
                    {
                        "method": "process.run",
                        "params": {
                            "argv": [
                                sys.executable,
                                "-c",
                                "import sys; print('partial output'); print('failure reason', file=sys.stderr); sys.exit(1)",
                            ]
                        },
                    },
                    {"method": "files.write", "params": {"path": str(dependent), "base64": "eA=="}},
                ]
            },
        )
        assert receipt["status"] == "partial" and not dependent.exists()
        assert [step["status"] for step in receipt["steps"]] == ["failed", "not_started"]
        process_receipt = receipt["steps"][0]["result"]
        assert process_receipt["result"]["returncode"] == 1
        assert process_receipt["result"]["stdout"] == "partial output" + os.linesep
        assert process_receipt["result"]["stderr"] == "failure reason" + os.linesep
        assert incomplete_result(process_receipt)["code"] == "process_failed"
    finally:
        engine.close()


@pytest.mark.parametrize(
    "operation,status",
    [
        ({"status": "partial", "archive_id": "retained"}, "partial"),
        ({"status": "unknown", "effect": "unknown"}, "uncertain"),
        ({"status": "completed", "effect": "unknown"}, "uncertain"),
    ],
)
def test_batch_halts_incomplete_returned_receipt_and_preserves_recovery(tmp_path, operation, status):
    class PartialBrowser(Browser):
        def __init__(self):
            self.calls = 0

        async def action(self, *_):
            self.calls += 1
            return operation

    engine = Engine(tmp_path / "state")
    browser = PartialBrowser()
    engine.browser = browser
    skipped = tmp_path / "dependent-output"
    steps = [
        {"method": "browser.action", "params": {"target": {"id": "page"}, "action": "archive"}},
        {"method": "files.write", "params": {"path": str(skipped), "base64": "eA=="}},
    ]
    try:
        receipt = engine.call("operations.batch", {"steps": steps}, request_id="partial-batch")
        assert receipt["status"] == "partial"
        assert [step["status"] for step in receipt["steps"]] == [status, "not_started"]
        assert receipt["steps"][0]["result"]["result"] == operation
        assert not skipped.exists()
        assert engine.call("operations.batch", {"steps": steps}, request_id="partial-batch") == receipt
        assert browser.calls == 1
    finally:
        engine.close()


def test_batch_does_not_treat_page_content_status_as_operation_failure(tmp_path):
    class PageBrowser(Browser):
        async def action(self, *_):
            return {"status": "completed", "result": {"status": "partial", "effect": "unknown"}}

    engine = Engine(tmp_path / "state")
    engine.browser = PageBrowser()
    written = tmp_path / "after-eval"
    try:
        receipt = engine.call(
            "operations.batch",
            {
                "steps": [
                    {"method": "browser.action", "params": {"target": {"id": "page"}, "action": "eval"}},
                    {"method": "files.write", "params": {"path": str(written), "base64": "eA=="}},
                ]
            },
        )
        assert receipt["status"] == "complete" and written.read_bytes() == b"x"
    finally:
        engine.close()


def test_recovery_details_survive_http_error_and_durable_operation_receipt(tmp_path):
    from amplifier_reach.browser import BrowserError

    recovery = {"archive_id": "retained", "manifest": {"path": str(tmp_path / "manifest.json")}}

    class InterruptedBrowser(Browser):
        async def action(self, *_):
            error = BrowserError("cancelled", "Archive capture was interrupted")
            error.details = {"effect": "unknown", "recovery": recovery}
            raise error

    engine = Engine(tmp_path / "state")
    engine.browser = InterruptedBrowser()
    server = make_server(engine, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    link = engine.store.pair(engine.store.new_pairing_code(mode="browser-only"), "narrow")
    try:
        with pytest.raises(AmplifierReachError) as error:
            request(
                f"http://127.0.0.1:{server.server_port}",
                "/call",
                {
                    "method": "browser.action",
                    "params": {"target": {"id": "page"}, "action": "archive"},
                    "request_id": "recoverable",
                },
                token=link["token"],
            )
        assert error.value.details["recovery"] == recovery
        retained = engine.call("operations.get", {"request_id": "recoverable"})
        assert retained["result"]["error"]["details"]["recovery"] == recovery
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        engine.close()


def test_new_native_input_waits_for_interrupt_release_acknowledgement(tmp_path):
    class SlowRelease(Native):
        def __init__(self):
            super().__init__()
            self.release_entered = threading.Event()
            self.allow_release = threading.Event()

        def release_inputs(self):
            self.release_entered.set()
            assert self.allow_release.wait(2)

    native = SlowRelease()
    engine = Engine(tmp_path, native, idle_seconds=0)
    try:
        with concurrent.futures.ThreadPoolExecutor() as pool:
            stop = pool.submit(engine.call, "control.stop")
            assert native.release_entered.wait(1)
            target = {"id": "window"}
            work = engine.call("desktop.observe", {"target": target})["work"]
            action = pool.submit(
                engine.call, "desktop.action", {"target": target, "action": "type", "work": work}
            )
            assert not native.entered.wait(0.05)
            assert not action.done()
            native.allow_release.set()
            stop.result(timeout=1)
            assert action.result(timeout=1)["result"]["delivered"]
    finally:
        native.allow_release.set()
        engine.close()


def test_interrupted_batch_preserves_uncertain_step_and_skips_queued_input(tmp_path):
    native = Native()
    native.hold = True
    engine = Engine(tmp_path, native, idle_seconds=0)
    target = {"id": "window"}
    try:
        work = engine.call("desktop.observe", {"target": target})["work"]
        with concurrent.futures.ThreadPoolExecutor() as pool:
            batch = pool.submit(
                engine.call,
                "operations.batch",
                {
                    "work": work,
                    "steps": [
                        {
                            "method": "desktop.action",
                            "params": {"target": target, "action": "type", "params": {"text": text}},
                        }
                        for text in ("first", "must not run")
                    ],
                },
            )
            assert native.entered.wait(1)
            engine.call("control.stop")
            result = batch.result(timeout=2)
            assert result["status"] == "partial"
            assert result["steps"][0]["status"] == "uncertain"
            assert result["steps"][0]["error"]["code"] == "human_requested"
            assert result["steps"][1]["status"] == "not_started"
            assert native.effects == ["first"]
    finally:
        engine.close()


def test_process_stop_terminates_owned_child_and_reports_uncertain_effect(tmp_path):
    engine = Engine(tmp_path)
    try:
        with concurrent.futures.ThreadPoolExecutor() as pool:
            future = pool.submit(
                engine.call, "process.run", {"argv": [sys.executable, "-c", "import time;time.sleep(30)"]}
            )
            for _ in range(100):
                active = engine.call("control.status")["activity"]
                if active and active[0].get("pid"):
                    break
                time.sleep(0.01)
            else:
                pytest.fail("owned process did not start")
            engine.call("control.stop")
            with pytest.raises(AmplifierReachError) as cancelled:
                future.result(timeout=2)
            assert cancelled.value.code == "human_requested"
            assert cancelled.value.details["effect"] == "unknown"
    finally:
        engine.close()


def test_positive_activity_marker_keeps_partial_work_for_readback_not_replay(tmp_path):
    class InterruptedNative(Native):
        def action(self, target, action, params):
            self.effects.append("partial input")
            error = RuntimeError("An input sensor observed external activity")
            error.code = "activity_interrupted"
            raise error

    native = InterruptedNative()
    engine = Engine(tmp_path, native, idle_seconds=0)
    target = {"id": "window"}
    try:
        work = engine.call("desktop.observe", {"target": target})["work"]
        with pytest.raises(AmplifierReachError) as interrupted:
            engine.call(
                "desktop.action", {"target": target, "action": "type", "work": work}, request_id="partial"
            )
        error = interrupted.value
        assert error.code == "activity_interrupted"
        assert error.details["effect"] == "unknown"
        assert error.details["work"] == work
        assert (
            engine.call("operations.get", {"request_id": "partial"})["result"]["error"]["details"]["work"]
            == work
        )
        fresh = engine.call(
            "control.wait_ready",
            {"route": "desktop", "target": target, "work": work, "generations": error.details["generations"]},
        )
        assert fresh["observation"]["effects"] == ["partial input"]
        assert native.effects == ["partial input"]
        engine.call("control.stop", {"scope": target["id"]})
        with pytest.raises(AmplifierReachError) as stopped:
            engine.call("control.wait_ready", {"route": "desktop", "target": target, "work": work})
        assert stopped.value.code == "human_requested"
    finally:
        engine.close()


def test_generic_native_failure_is_not_inferred_to_be_human_activity(tmp_path):
    class FailedNative(Native):
        def action(self, *_):
            self.cancel.set()
            raise RuntimeError("Unknown failure mentioning human activity")

    engine = Engine(tmp_path, FailedNative(), idle_seconds=0)
    try:
        with pytest.raises(RuntimeError) as failed:
            engine.call(
                "desktop.action", {"target": {"id": "window"}, "action": "type"}, request_id="unknown"
            )
        assert getattr(failed.value, "code", None) != "activity_interrupted"
        receipt = engine.call("operations.get", {"request_id": "unknown"})
        assert receipt["state"] == "uncertain"
        assert receipt["result"]["error"]["code"] == "operation_failed"
    finally:
        engine.close()


def test_http_and_mcp_enforce_mode_host_origin_and_no_proxy(tmp_path, monkeypatch):
    engine = Engine(tmp_path / "target")
    engine.browser = Browser()
    server = make_server(engine, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"
    link = engine.store.pair(engine.store.new_pairing_code(mode="browser-only"), "narrow")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.setenv("no_proxy", "")
    try:
        assert (
            request(url, "/call", {"method": "system.info"}, token=link["token"])["access_mode"]
            == "browser-only"
        )
        with httpx.Client(
            base_url=url, headers={"Authorization": "Bearer " + link["token"]}, trust_env=False
        ) as client:
            assert (
                client.post(
                    "/call",
                    json={
                        "method": "files.list",
                        "params": {"path": str(tmp_path)},
                        "access_mode": "full-computer",
                    },
                ).status_code
                == 403
            )
            for path in ("/health", "/", "/mcp"):
                assert (
                    client.get(path, headers={"Host": f"attacker.example:{server.server_port}"}).status_code
                    == 403
                )
            assert client.post("/pairing", json={"access_mode": "full-computer"}).status_code == 403
            assert (
                client.post(
                    "/call", json={"method": "system.info"}, headers={"Origin": url + "/bad"}
                ).status_code
                == 403
            )
            reply = client.post(
                "/mcp",
                headers={"Accept": "application/json, text/event-stream"},
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "amplifier_reach_call",
                        "arguments": {"method": "files.read", "params": {"path": str(tmp_path)}},
                    },
                },
            )
            assert reply.json()["result"]["isError"]
            assert "access_denied" in reply.json()["result"]["content"][0]["text"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)
        engine.close()


def test_library_default_device_and_absolute_write_receipt(tmp_path, monkeypatch):
    monkeypatch.setenv("AMPLIFIER_REACH_DEVICE", "chosen")
    (tmp_path / "connections.json").write_text(
        json.dumps({"chosen": {"url": "http://localhost:1234", "token": "selected"}})
    )
    assert AmplifierReach(state_dir=tmp_path).token == "selected"
    engine = Engine(tmp_path / "state")
    monkeypatch.chdir(tmp_path)
    try:
        result = engine.call(
            "files.write", {"path": "relative.txt", "base64": base64.b64encode(b"test").decode()}
        )
        assert result["result"]["path"] == str(tmp_path / "relative.txt")
        with pytest.raises(AmplifierReachError) as missing:
            engine.call("files.read", {"path": "missing"})
        assert missing.value.code == "filesystem_error"
    finally:
        engine.close()
