import concurrent.futures
import threading

import pytest
from amplifier_reach.engine import Engine
from amplifier_reach.errors import AmplifierReachError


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
        with pytest.raises(AmplifierReachError, match="cancelled"):
            waiting.result(timeout=1)
    engine.close()
    replacement = Engine(tmp_path, native, idle_seconds=0.02)
    try:
        observation = replacement.call("desktop.observe", {"target": {"id": "busy"}})
        assert replacement.call("control.status", {"scope": "busy"})["generation"] == stopped["generation"]
        replacement.call(
            "desktop.action", {"target": {"id": "busy"}, "action": "type", "work": observation["work"]}
        )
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
            with pytest.raises(AmplifierReachError, match="cancelled by a Stop"):
                waiting.result(timeout=1)
            assert native.effects == []
    finally:
        engine.close()


def test_readiness_wait_never_replays_original_input_and_cannot_cross_stop(tmp_path):
    native = Native()
    engine = Engine(tmp_path, native, idle_seconds=0.02)
    try:
        with pytest.raises(AmplifierReachError) as yielded:
            engine.call("desktop.action", {"target": {"id": "busy"}, "action": "click", "wait_seconds": 0})
        assert yielded.value.code == "yielded"
        assert yielded.value.details["effect"] == "none"
        waiting = {
            "target": {"id": "busy"},
            "route": "desktop",
            "action": "click",
            "params": {"x": 10},
            "generations": yielded.value.details["generations"],
        }
        stopped = engine.call("control.stop", {"scope": "busy"})
        engine.call("control.resume", {"scope": "busy", "generation": stopped["generation"]})
        native.busy = False
        with pytest.raises(AmplifierReachError, match="cancelled by a Stop"):
            engine.call("control.wait_ready", waiting)
        assert native.effects == []
    finally:
        engine.close()


def test_browser_readiness_wait_is_nonmutating_and_stop_does_not_wait_for_it(tmp_path):
    from amplifier_reach.browser import BrowserError

    class Browser:
        def set_stop_checker(self, check):
            self.check = check

        async def action(self, *_):
            raise BrowserError("user_active", "the page is busy")

        async def target_idle_seconds(self, _):
            waiting.set()
            return 0

        async def observe(self, *_args, **_kwargs):
            pytest.fail("Stop must cancel before an observation")

        async def close(self):
            pass

    waiting = threading.Event()
    engine = Engine(tmp_path, idle_seconds=0.02)
    engine.browser = Browser()
    target = {"kind": "browser", "id": "page"}
    try:
        with pytest.raises(AmplifierReachError) as yielded:
            engine.call("browser.action", {"target": target, "action": "click"})
        assert yielded.value.code == "user_active"
        assert yielded.value.details["effect"] == "none"
        with concurrent.futures.ThreadPoolExecutor() as pool:
            ready = pool.submit(
                engine.call,
                "control.wait_ready",
                {
                    "target": target,
                    "route": "browser",
                    "action": "click",
                    "generations": yielded.value.details["generations"],
                },
            )
            assert waiting.wait(1)
            assert engine.call("control.stop", {"scope": "page"})["reason"] == "human_requested"
            with pytest.raises(AmplifierReachError, match="cancelled"):
                ready.result(timeout=1)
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
        refreshed = engine.call("desktop.action", {**params, "viewer_activity": current})
        assert refreshed["result"]["status"] == "not_started"
        assert native.effects == ["busy"]
    finally:
        engine.close()


def test_interrupted_helper_hands_a_work_reference_for_browser_targets_without_a_page(tmp_path):
    from amplifier_reach.browser import BrowserError

    class Browser:
        def __init__(self):
            self.actions = []

        async def observe(self, target, **_):
            if target.get("tab_id") is None:
                raise BrowserError("tab_required", "A browser profile has no page to observe.")
            if target.get("asleep"):
                raise BrowserError("would_wake", "This tab is discarded or frozen.")
            if target.get("replaced"):
                raise BrowserError("stale_target", "Select this profile's current connection.")
            return {"target": target, "title": "live"}

        async def action(self, target, action, params):
            self.actions.append((target.get("id"), action))
            return {"status": "completed"}

        async def close(self):
            pass

    engine = Engine(tmp_path, idle_seconds=0.02)
    engine.browser = Browser()
    profile = {"kind": "browser", "route": "browser_extension", "profile_id": "profile"}
    asleep = {**profile, "id": "asleep", "tab_id": 7, "asleep": True}
    live = {**profile, "id": "live", "tab_id": 8}
    try:
        engine.call("control.stop", {"scope": "device"})
        # No page to view: the refusal still carries the work reference, and says why.
        for target, action in ((profile, "tabs"), (asleep, "tab_close")):
            refused = engine.call("browser.action", {"target": target, "action": action})["result"]
            assert refused["status"] == "not_started" and refused["code"] == "reobserve_required"
            assert refused["observation"] is None and refused["effect"] == "none"
            assert refused["observation_error"]["code"] in {"tab_required", "would_wake"}
            assert engine.browser.actions == [a for a in engine.browser.actions if a[1] != action]
            done = engine.call("browser.action", {"target": target, "action": action, "work": refused["work"]})
            assert done["result"]["status"] == "completed"
        assert engine.browser.actions == [(None, "tabs"), ("asleep", "tab_close")]
        # A live page is still viewed before any new action.
        refused = engine.call("browser.action", {"target": live, "action": "click"})["result"]
        assert refused["code"] == "reobserve_required" and refused["observation"]["title"] == "live"
        assert "observation_error" not in refused
        # A target that is wrong, not merely pageless, is still reported as such.
        with pytest.raises(AmplifierReachError) as stale:
            engine.call("browser.action", {"target": {**live, "id": "old", "replaced": True}, "action": "click"})
        assert stale.value.code == "stale_target"
    finally:
        engine.close()
