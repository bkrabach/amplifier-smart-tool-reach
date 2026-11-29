"""Exercise the native smoke caller's fences without a personal desktop."""

import importlib.util
from pathlib import Path

import pytest
from amplifier_reach.engine import Engine
from amplifier_reach.errors import AmplifierReachError

spec = importlib.util.spec_from_file_location("edge_zoom_smoke", Path(__file__).with_name("edge_zoom_smoke.py"))
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)


class Native:
    def __init__(self):
        self.sent = []

    def input_scope(self, target, action, params):
        return "desktop"

    def activity(self, target):
        return {"desktop_idle_seconds": 100}

    def observe(self, target, screenshot=True):
        return {"target": target, "title": "owned fixture"}

    def action(self, target, action, params):
        self.sent.append((target["id"], action, params))
        return {"status": "dispatched", "delivery": "native-hid"}

    def release_inputs(self):
        pass


def owned(view):
    assert view["title"] == "owned fixture"


def test_close_after_interruption_and_restart_uses_fresh_work(tmp_path):
    target = {"id": "owned"}
    native = Native()
    original = Engine(tmp_path, native, idle_seconds=0)
    original.call("control.stop", {"scope": target["id"]})
    original.close()
    engine = Engine(tmp_path, native, idle_seconds=0)
    try:
        # Reproduce the CI failure: an unfenced close after Stop never dispatches.
        denied = engine.call("desktop.action", {"target": target, "action": "keys", "params": {"keys": "cmd+w"}})
        assert denied["result"]["code"] == "reobserve_required"
        assert native.sent == []
        attempts = []
        smoke.close_owned_window(engine, target, owned, attempts)
        assert native.sent == [("owned", "keys", {"keys": "cmd+w"})]
        assert attempts == [{"status": "dispatched", "delivery": "native-hid"}]
    finally:
        engine.close()


@pytest.mark.parametrize("code", ["human_requested", "operation_failed"])
def test_close_never_retries_interruption_or_uncertain_delivery(code):
    class Failed:
        actions = 0

        def call(self, method, params):
            if method == "desktop.observe":
                return {"title": "owned fixture", "work": {"incarnation": "original", "generations": {}}}
            self.actions += 1
            raise AmplifierReachError(code, "Interrupted or uncertain input")

    engine = Failed()
    with pytest.raises(AmplifierReachError) as error:
        smoke.close_owned_window(engine, {"id": "owned"}, owned, [])
    assert error.value.code == code
    assert engine.actions == 1
