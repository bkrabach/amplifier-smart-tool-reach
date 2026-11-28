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
            native.busy = False
            assert waiting.result(timeout=1)["result"]["delivered"] == "busy"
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
