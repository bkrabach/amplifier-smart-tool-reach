import concurrent.futures
import threading

import pytest
from reach.engine import Engine
from reach.errors import ReachError


class Native:
    def __init__(self):
        self.waiting = threading.Event()
        self.busy = True
        self.effects = []
        self.focus = "original field"

    def set_cancel_event(self, event):
        self.cancel = event

    def input_scope(self, target, action, params):
        return "desktop"

    def activity(self, target):
        if target["id"] == "busy" and self.busy:
            self.waiting.set()
            return {"desktop_idle_seconds": 0}
        return {"desktop_idle_seconds": 100}

    def action(self, target, action, params):
        self.effects.append(target["id"])
        return {"delivered": target["id"]}

    def observe(self, target, screenshot=True):
        return {"target": target, "focused": self.focus}

    def release_inputs(self):
        pass


def test_busy_desktop_does_not_block_private_desktop_and_idle_resumes(tmp_path):
    native = Native()
    engine = Engine(tmp_path, native, idle_seconds=0.02)
    with concurrent.futures.ThreadPoolExecutor() as pool:
        waiting = pool.submit(engine.call, "desktop.action", {"target": {"id": "busy"}, "action": "type"})
        assert native.waiting.wait(2)
        try:
            result = pool.submit(
                engine.call, "desktop.action", {"target": {"id": "private"}, "action": "type"}
            ).result(timeout=1)
            assert result["result"]["delivered"] == "private"
            assert not waiting.done()
            native.focus = "field selected by human"
            native.busy = False
            refreshed = waiting.result(timeout=1)["result"]
            assert refreshed["status"] == "not_started"
            assert refreshed["effect"] == "none"
            assert refreshed["observation"]["focused"] == "field selected by human"
            assert native.effects == ["private"]
            engine.call("desktop.action", {"target": {"id": "busy"}, "action": "type"})
            assert native.effects == ["private", "busy"]
        finally:
            native.busy = False
            engine.close()


def test_queued_action_does_not_cross_a_stop_and_restart(tmp_path):
    native = Native()
    engine = Engine(tmp_path, native, idle_seconds=0.02)
    with concurrent.futures.ThreadPoolExecutor() as pool:
        waiting = pool.submit(engine.call, "desktop.action", {"target": {"id": "busy"}, "action": "type"})
        assert native.waiting.wait(2)
        stopped = engine.call("control.stop", {"scope": "busy"})
        native.busy = False
        with pytest.raises(ReachError, match="stopped"):
            waiting.result(timeout=1)
    engine.close()
    replacement = Engine(tmp_path, native, idle_seconds=0.02)
    try:
        with pytest.raises(ReachError, match="stopped"):
            replacement.call("desktop.action", {"target": {"id": "busy"}, "action": "type"})
        replacement.call("control.resume", {"scope": "busy", "generation": stopped["generation"]})
        replacement.call("desktop.action", {"target": {"id": "busy"}, "action": "type"})
        assert native.effects == ["busy"]
    finally:
        replacement.close()


def test_stop_then_immediate_resume_cancels_old_queued_input(tmp_path):
    native = Native()
    engine = Engine(tmp_path, native, idle_seconds=0.1)
    try:
        with concurrent.futures.ThreadPoolExecutor() as pool:
            waiting = pool.submit(engine.call, "desktop.action", {"target": {"id": "busy"}, "action": "type"})
            assert native.waiting.wait(2)
            stopped = engine.call("control.stop", {"scope": "busy"})
            engine.call("control.resume", {"scope": "busy", "generation": stopped["generation"]})
            native.busy = False
            with pytest.raises(ReachError, match="cancelled by a Stop"):
                waiting.result(timeout=1)
            assert native.effects == []
    finally:
        engine.close()


def test_viewer_activity_echo_avoids_self_pause_but_never_bypasses_new_activity_or_stop(tmp_path):
    native = Native()
    native.busy = False
    engine = Engine(tmp_path, native, idle_seconds=0.03)
    try:
        activity = engine.call("control.activity", {"scope": "busy"})["activity"]
        params = {"target": {"id": "busy"}, "action": "type", "viewer_activity": activity}
        assert engine.call("desktop.action", params)["result"]["delivered"] == "busy"
        engine.call("control.activity", {"scope": "busy"})
        assert engine.call("desktop.action", params)["result"]["status"] == "not_started"
        assert native.effects == ["busy"]
        current = engine.call("control.activity", {"scope": "busy"})["activity"]
        engine.call("control.stop", {"scope": "busy"})
        with pytest.raises(ReachError, match="stopped"):
            engine.call("desktop.action", {**params, "viewer_activity": current})
        assert native.effects == ["busy"]
    finally:
        engine.close()
