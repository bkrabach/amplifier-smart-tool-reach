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


def test_action_idle_seconds_override_and_default_behavior(tmp_path):
    import time

    from amplifier_reach.catalog import METHODS

    assert "idle_seconds" in METHODS["desktop.action"][1]
    assert "idle_seconds" in METHODS["browser.action"][1]

    class ConfigurableNative(Native):
        def __init__(self):
            super().__init__()
            self.desktop_idle = 0.0

        def activity(self, target):
            return {"desktop_idle_seconds": self.desktop_idle}

    class SimpleBrowser:
        def __init__(self):
            self.actions = []

        async def observe(self, target, **_):
            return {"target": target, "title": "live"}

        async def action(self, target, action, params):
            self.actions.append((target.get("id"), action))
            return {"status": "completed"}

        async def close(self):
            pass

    native = ConfigurableNative()
    engine = Engine(tmp_path, native, idle_seconds=2.0)
    engine.browser = SimpleBrowser()
    try:
        # Omitting idle_seconds preserves exact 2.0s default.
        with pytest.raises(AmplifierReachError) as yielded:
            engine.call("desktop.action", {"target": {"id": "busy"}, "action": "click", "wait_seconds": 0})
        assert yielded.value.code == "yielded"
        assert yielded.value.details["retry_after"] == 2.0
        assert native.effects == []

        # Explicit idle_seconds=0.0 executes immediately even when OS idle is 0.0.
        t0 = time.monotonic()
        res = engine.call(
            "desktop.action",
            {"target": {"id": "busy"}, "action": "click", "idle_seconds": 0.0, "wait_seconds": 0},
        )
        assert time.monotonic() - t0 < 0.2
        assert res["result"]["delivered"] == "busy"
        assert native.effects == ["busy"]

        # Intermediate bounded idle_seconds (e.g., 0.5) is honored.
        native.desktop_idle = 0.2
        with pytest.raises(AmplifierReachError) as yielded_half:
            engine.call(
                "desktop.action",
                {"target": {"id": "busy"}, "action": "click", "idle_seconds": 0.5, "wait_seconds": 0},
            )
        assert yielded_half.value.code == "yielded"
        assert yielded_half.value.details["retry_after"] == 0.5

        native.desktop_idle = 0.6
        res2 = engine.call(
            "desktop.action",
            {"target": {"id": "busy"}, "action": "click", "idle_seconds": 0.5, "wait_seconds": 0},
        )
        assert res2["result"]["delivered"] == "busy"

        # browser.action also accepts bounded idle_seconds.
        b_res = engine.call(
            "browser.action",
            {"target": {"kind": "browser", "id": "page"}, "action": "click", "idle_seconds": 0.0},
        )
        assert b_res["result"]["status"] == "completed"
        assert engine.browser.actions == [("page", "click")]
    finally:
        engine.close()


def test_action_idle_seconds_validation_rejects_invalid_values(tmp_path):
    class SimpleBrowser:
        def __init__(self):
            self.actions = []

        async def action(self, target, action, params):
            self.actions.append((target.get("id"), action))
            return {"status": "completed"}

        async def close(self):
            pass

    native = Native()
    native.busy = False
    engine = Engine(tmp_path, native, idle_seconds=2.0)
    engine.browser = SimpleBrowser()
    invalid_values = [True, False, -0.01, -1, 10.01, 100, float("nan"), float("inf"), float("-inf"), "0", []]
    try:
        for bad in invalid_values:
            with pytest.raises(AmplifierReachError) as desktop_err:
                engine.call(
                    "desktop.action",
                    {"target": {"id": "win"}, "action": "click", "idle_seconds": bad},
                )
            assert desktop_err.value.code == "invalid_request"
            assert desktop_err.value.details["effect"] == "none"

            with pytest.raises(AmplifierReachError) as browser_err:
                engine.call(
                    "browser.action",
                    {"target": {"kind": "browser", "id": "page"}, "action": "click", "idle_seconds": bad},
                )
            assert browser_err.value.code == "invalid_request"
            assert browser_err.value.details["effect"] == "none"
        assert native.effects == []
        assert engine.browser.actions == []
    finally:
        engine.close()


def test_action_idle_seconds_zero_still_enforces_stop_fences_and_viewer_activity(tmp_path):
    class SimpleBrowser:
        def __init__(self):
            self.actions = []

        async def observe(self, target, **_):
            return {"target": target, "title": "fresh"}

        async def action(self, target, action, params):
            self.actions.append((target.get("id"), action))
            return {"status": "completed"}

        async def close(self):
            pass

    native = Native()
    engine = Engine(tmp_path, native, idle_seconds=0.5)
    engine.browser = SimpleBrowser()
    desktop_target = {"id": "busy"}
    browser_target = {"kind": "browser", "id": "page"}
    try:
        # 1. Active human viewer gesture (control.activity) MUST still yield even with idle_seconds=0.0.
        engine.call("control.activity", {"scope": "busy"})
        with pytest.raises(AmplifierReachError) as desktop_yielded:
            engine.call(
                "desktop.action",
                {"target": desktop_target, "action": "click", "idle_seconds": 0.0, "wait_seconds": 0},
            )
        assert desktop_yielded.value.code == "yielded"
        assert desktop_yielded.value.details["effect"] == "none"
        assert desktop_yielded.value.details["retry_after"] == 0.5
        assert native.effects == []

        engine.call("control.activity", {"scope": "page"})
        with pytest.raises(AmplifierReachError) as browser_yielded:
            engine.call(
                "browser.action",
                {"target": browser_target, "action": "click", "idle_seconds": 0.0, "wait_seconds": 0},
            )
        assert browser_yielded.value.code == "yielded"
        assert browser_yielded.value.details["effect"] == "none"
        assert engine.browser.actions == []

        # 2. Explicit Stop + interrupt epochs + work fences MUST still hold with idle_seconds=0.0.
        desktop_obs = engine.call("desktop.observe", {"target": desktop_target})
        browser_obs = engine.call("browser.observe", {"target": browser_target})
        engine.call("control.stop", {"scope": "device"})

        # Stale work reference from before Stop is rejected with human_requested.
        with pytest.raises(AmplifierReachError) as stopped_desktop:
            engine.call(
                "desktop.action",
                {
                    "target": desktop_target,
                    "action": "click",
                    "idle_seconds": 0.0,
                    "wait_seconds": 0,
                    "work": desktop_obs["work"],
                },
            )
        assert stopped_desktop.value.code == "human_requested"
        assert stopped_desktop.value.details["effect"] == "none"

        with pytest.raises(AmplifierReachError) as stopped_browser:
            engine.call(
                "browser.action",
                {
                    "target": browser_target,
                    "action": "click",
                    "idle_seconds": 0.0,
                    "wait_seconds": 0,
                    "work": browser_obs["work"],
                },
            )
        assert stopped_browser.value.code == "human_requested"
        assert stopped_browser.value.details["effect"] == "none"

        # Clear viewer activity timestamps so we isolate the post-Stop work fence.
        engine._activity.clear()
        fenced_desktop = engine.call(
            "desktop.action",
            {"target": desktop_target, "action": "click", "idle_seconds": 0.0, "wait_seconds": 0},
        )["result"]
        assert fenced_desktop["status"] == "not_started"
        assert fenced_desktop["code"] == "reobserve_required"
        assert fenced_desktop["effect"] == "none"

        fenced_browser = engine.call(
            "browser.action",
            {"target": browser_target, "action": "click", "idle_seconds": 0.0, "wait_seconds": 0},
        )["result"]
        assert fenced_browser["status"] == "not_started"
        assert fenced_browser["code"] == "reobserve_required"
        assert fenced_browser["effect"] == "none"
        assert native.effects == []
        assert engine.browser.actions == []

        # After re-observing with fresh work reference, idle_seconds=0.0 proceeds cleanly.
        done_desktop = engine.call(
            "desktop.action",
            {
                "target": desktop_target,
                "action": "click",
                "idle_seconds": 0.0,
                "wait_seconds": 0,
                "work": fenced_desktop["work"],
            },
        )
        assert done_desktop["result"]["delivered"] == "busy"
        done_browser = engine.call(
            "browser.action",
            {
                "target": browser_target,
                "action": "click",
                "idle_seconds": 0.0,
                "wait_seconds": 0,
                "work": fenced_browser["work"],
            },
        )
        assert done_browser["result"]["status"] == "completed"
    finally:
        engine.close()


def test_action_idle_seconds_zero_fails_closed_when_idle_sensor_is_unavailable(tmp_path):
    unavailable_reports = [
        # Linux Wayland without org.gnome.Mutter.IdleMonitor
        {
            "idle_seconds": 0,
            "scope": "desktop",
            "physical_input_attribution": "wayland_idle_unavailable",
            "during_action_cancellation": False,
            "reason": "No Wayland idle monitor (org.gnome.Mutter.IdleMonitor) is available.",
        },
        # Linux X11 without xinput or xprintidle
        {"idle_seconds": 0, "scope": "desktop", "reason": "Install xprintidle to detect activity."},
        # Generic unavailable sensor markers
        {"available": False, "idle_seconds": 0.0, "source": "x11_sensor_unavailable"},
        {"idle_available": False, "idle_seconds": 0.0},
        {"idle_seconds": 0.0, "source": "unavailable"},
        {"idle_seconds": 0.0, "sensor": "unavailable"},
        {},
    ]

    class SensorNative(Native):
        def __init__(self):
            super().__init__()
            self.report = unavailable_reports[0]

        def activity(self, target):
            return dict(self.report)

    native = SensorNative()
    engine = Engine(tmp_path, native, idle_seconds=2.0)
    try:
        for report in unavailable_reports:
            native.report = report
            with pytest.raises(AmplifierReachError) as yielded:
                engine.call(
                    "desktop.action",
                    {"target": {"id": "busy"}, "action": "click", "idle_seconds": 0.0, "wait_seconds": 0},
                )
            assert yielded.value.code == "yielded", report
            assert yielded.value.details["effect"] == "none", report
            assert yielded.value.details["retry_after"] == 2.0, report
        assert native.effects == []

        # A real working sensor reporting 0.0s idle IS allowed when idle_seconds=0.0.
        native.report = {
            "idle_seconds": 0.0,
            "scope": "desktop",
            "physical_input_attribution": "mutter_idle_monitor",
            "during_action_cancellation": False,
        }
        res = engine.call(
            "desktop.action",
            {"target": {"id": "busy"}, "action": "click", "idle_seconds": 0.0, "wait_seconds": 0},
        )
        assert res["result"]["delivered"] == "busy"
        assert native.effects == ["busy"]
    finally:
        engine.close()


def test_browser_action_threads_idle_seconds_into_playwright_idle_check(tmp_path):
    from amplifier_reach.browser import BrowserManager, _Page

    class FakeBrowser:
        headless = True
        display = None
        selection = "fixture"

    class FakePage:
        def __init__(self):
            self.url = "https://example.test/"
            self.frames = []

        def is_closed(self):
            return False

    pw_manager = BrowserManager(tmp_path / "pw")
    record = _Page(
        page=FakePage(),
        browser_id="browser_1",
        page_id="page_1",
        owned=True,
        browser=FakeBrowser(),
    )
    pw_manager._pages["page_1"] = record
    page_idle_value = 0.2
    pw_actions = []

    async def fake_activity(_target):
        return {"scope": "page", "idle_seconds": page_idle_value, "generation": 0}

    async def fake_pw_action(_record, action, params):
        pw_actions.append((action, dict(params)))
        return {"clicked": True}

    pw_manager.activity = fake_activity
    pw_manager._action = fake_pw_action

    engine_pw = Engine(tmp_path / "engine_pw", idle_seconds=2.0)
    engine_pw.browser = pw_manager
    pw_target = {"kind": "browser", "id": "page_1"}
    try:
        # Page idle is 0.2s: default (1.0s) refuses with user_active, while idle_seconds=0.0 succeeds.
        with pytest.raises(AmplifierReachError) as active_default:
            engine_pw.call(
                "browser.action",
                {"target": pw_target, "action": "click", "params": {"selector": "button"}, "wait_seconds": 0},
            )
        assert active_default.value.code == "user_active"
        assert pw_actions == []

        done_zero = engine_pw.call(
            "browser.action",
            {
                "target": pw_target,
                "action": "click",
                "params": {"selector": "button"},
                "idle_seconds": 0.0,
                "wait_seconds": 0,
            },
        )
        assert done_zero["result"]["status"] == "completed"
        assert len(pw_actions) == 1

        # Page idle is 2.0s: idle_seconds=5.0 refuses with user_active, while 6.0s succeeds.
        page_idle_value = 2.0
        with pytest.raises(AmplifierReachError) as active_five:
            engine_pw.call(
                "browser.action",
                {
                    "target": pw_target,
                    "action": "click",
                    "params": {"selector": "button"},
                    "idle_seconds": 5.0,
                    "wait_seconds": 0,
                },
            )
        assert active_five.value.code == "user_active"
        assert len(pw_actions) == 1

        page_idle_value = 6.0
        done_five = engine_pw.call(
            "browser.action",
            {
                "target": pw_target,
                "action": "click",
                "params": {"selector": "button"},
                "idle_seconds": 5.0,
                "wait_seconds": 0,
            },
        )
        assert done_five["result"]["status"] == "completed"
        assert len(pw_actions) == 2
    finally:
        engine_pw.close()


def test_browser_action_threads_idle_seconds_into_extension_check_and_preserves_overlap(tmp_path):
    from amplifier_reach.browser import BrowserManager

    ext_manager = BrowserManager(tmp_path / "ext")
    ext_target = {
        "kind": "browser",
        "id": "ext_1",
        "profile_id": "p",
        "connection_id": "c",
        "tab_id": 1,
        "route": "browser_extension",
    }
    sensor_samples = []
    seen_args = []

    async def sensor(_):
        return dict(sensor_samples.pop(0))

    async def fake_ext_command(name, selected, args, check_cancel):
        if name == "activity":
            return {"tab_active": True, "window_focused": True}
        seen_args.append((name, dict(args)))
        await check_cancel(selected)
        return {"delivery": "cdp"}

    ext_manager.set_activity_sensor(sensor)
    ext_manager.extension.command = fake_ext_command

    engine_ext = Engine(tmp_path / "engine_ext", idle_seconds=0.5)
    engine_ext.browser = ext_manager
    try:
        # Sensor reports 0.2s idle: default (1.0s) refuses with user_active.
        sensor_samples[:] = [{"available": True, "idle_seconds": 0.2, "activity_marker": 10.0, "source": "fixture"}]
        with pytest.raises(AmplifierReachError) as ext_default:
            engine_ext.call("browser.action", {"target": ext_target, "action": "click", "params": {"x": 5, "y": 5}})
        assert ext_default.value.code == "user_active"

        # With idle_seconds=0.0 and NO human overlap during command, action succeeds.
        sensor_samples[:] = [
            {"available": True, "idle_seconds": 0.2, "activity_marker": 10.0, "source": "fixture"},
            {"available": True, "idle_seconds": 0.25, "activity_marker": 10.0, "source": "fixture"},
            {"available": True, "idle_seconds": 0.3, "activity_marker": 10.0, "source": "fixture"},
        ]
        res_zero = engine_ext.call(
            "browser.action",
            {"target": ext_target, "action": "click", "params": {"x": 5, "y": 5}, "idle_seconds": 0.0},
        )
        assert res_zero["result"]["status"] == "completed"
        assert res_zero["result"]["result"]["physical_activity_sensor"]["used"] is True
        assert seen_args[-1][1]["idle_ms"] == 0

        # With idle_seconds=0.0 and human input DURING action (activity_marker changes),
        # in-action overlap MUST still raise activity_interrupted!
        sensor_samples[:] = [
            {"available": True, "idle_seconds": 0.2, "activity_marker": 10.0, "source": "fixture"},
            {"available": True, "idle_seconds": 0.0, "activity_marker": 10.5, "source": "fixture"},
        ]
        with pytest.raises(AmplifierReachError) as ext_overlap:
            engine_ext.call(
                "browser.action",
                {"target": ext_target, "action": "click", "params": {"x": 5, "y": 5}, "idle_seconds": 0.0},
            )
        assert ext_overlap.value.code == "activity_interrupted"

        # With idle_seconds=5.0 and sensor at 2.0s: refuses with user_active.
        sensor_samples[:] = [{"available": True, "idle_seconds": 2.0, "activity_marker": 20.0, "source": "fixture"}]
        with pytest.raises(AmplifierReachError) as ext_five_busy:
            engine_ext.call(
                "browser.action",
                {"target": ext_target, "action": "click", "params": {"x": 5, "y": 5}, "idle_seconds": 5.0},
            )
        assert ext_five_busy.value.code == "user_active"

        # With idle_seconds=5.0 and sensor at 6.0s: succeeds.
        sensor_samples[:] = [
            {"available": True, "idle_seconds": 6.0, "activity_marker": 20.0, "source": "fixture"},
            {"available": True, "idle_seconds": 6.1, "activity_marker": 20.0, "source": "fixture"},
            {"available": True, "idle_seconds": 6.2, "activity_marker": 20.0, "source": "fixture"},
        ]
        res_five = engine_ext.call(
            "browser.action",
            {"target": ext_target, "action": "click", "params": {"x": 5, "y": 5}, "idle_seconds": 5.0},
        )
        assert res_five["result"]["status"] == "completed"
        assert seen_args[-1][1]["idle_ms"] == 5000

        # control.activity MUST still yield even with idle_seconds=0.0.
        engine_ext.call("control.activity", {"scope": "ext_1"})
        with pytest.raises(AmplifierReachError) as ext_viewer_busy:
            engine_ext.call(
                "browser.action",
                {
                    "target": ext_target,
                    "action": "click",
                    "params": {"x": 5, "y": 5},
                    "idle_seconds": 0.0,
                    "wait_seconds": 0,
                },
            )
        assert ext_viewer_busy.value.code == "yielded"
    finally:
        engine_ext.close()


def test_browser_action_rejects_top_level_action_args_preserves_envelope_keys_and_batch_reports_failed(tmp_path):
    from amplifier_reach.browser import BrowserError

    class RecordingBrowser:
        def __init__(self):
            self.received = []

        def set_cancel_event(self, _event):
            pass

        def set_stop_checker(self, _cb):
            pass

        def set_activity_sensor(self, _cb):
            pass

        async def target_idle_seconds(self, _target):
            return 100.0

        async def close(self):
            pass

        async def action(self, target, action, params=None):
            self.received.append((action, dict(params or {})))
            if action == "type" and not isinstance((params or {}).get("text"), str):
                raise BrowserError("invalid_arguments", "type requires a string text parameter.", details={"effect": "none"})
            return {"status": "completed", "action": action, "params": params}

    browser = RecordingBrowser()
    engine = Engine(tmp_path, Native())
    engine.browser = browser
    target = {"kind": "browser", "id": "page", "route": "browser_extension", "profile_id": "p", "tab_id": 1}
    try:
        # Stray top-level action keys (and mixed nested + stray) are rejected before reaching the browser.
        for bad_payload in (
            {"target": target, "action": "click", "ref": "doc:1:2"},
            {"target": target, "action": "click", "selector": "button[type='submit']"},
            {"target": target, "action": "type", "params": {"ref": "doc:1:1"}, "text": "Charlie"},
            {"target": target, "action": "eval", "script": "1+1"},
        ):
            with pytest.raises(AmplifierReachError) as err:
                engine.call("browser.action", bad_payload, request_id="reuse-me")
            assert err.value.code == "invalid_request"
            assert err.value.details["effect"] == "none"
            assert "params" in str(err.value)
        assert engine.browser.received == []

        # The rejected request_id was not burned and succeeds with the corrected nested shape + valid task/scope metadata.
        ok = engine.call(
            "browser.action",
            {
                "target": target,
                "action": "click",
                "params": {"ref": "doc:1:2"},
                "task": "task-123",
                "scope": "page",
                "wait_seconds": 0,
                "idle_seconds": 0.0,
            },
            request_id="reuse-me",
        )
        assert ok["result"]["status"] == "completed"
        assert engine.browser.received == [("click", {"ref": "doc:1:2", "idle_seconds": 0.0, "wait_seconds": 0})]

        # operations.batch exercises real BrowserManager ExtensionError -> BrowserError conversion:
        # pre-mutation not_started refusals report failed (effect=none), while post-focus unknown reports uncertain.
        from amplifier_reach.browser import BrowserManager
        from amplifier_reach.browser_extension import ExtensionError

        real_manager = BrowserManager(tmp_path / "ext-state")

        async def fake_ext_cmd(command, _target, _params, _check=None):
            if command == "activity":
                return {"tab_active": False, "window_focused": False}
            if _params.get("selector") == "#disabled":
                raise ExtensionError("element_not_editable", "disabled", outcome="not_started")
            raise ExtensionError("focus_lost", "focus moved", outcome="unknown")

        real_manager.extension.command = fake_ext_cmd
        engine.browser = real_manager

        batch_not_started = engine.call(
            "operations.batch",
            {
                "steps": [
                    {
                        "method": "browser.action",
                        "params": {
                            "target": target,
                            "action": "type",
                            "params": {"selector": "#disabled", "text": "x"},
                        },
                    }
                ]
            },
        )
        assert batch_not_started["steps"][0]["status"] == "failed"
        assert batch_not_started["steps"][0]["error"]["code"] == "element_not_editable"
        assert batch_not_started["steps"][0]["error"]["details"]["effect"] == "none"

        batch_unknown = engine.call(
            "operations.batch",
            {
                "steps": [
                    {
                        "method": "browser.action",
                        "params": {
                            "target": target,
                            "action": "type",
                            "params": {"selector": "#redirect", "text": "x"},
                        },
                    }
                ]
            },
        )
        assert batch_unknown["steps"][0]["status"] == "uncertain"
        assert batch_unknown["steps"][0]["error"]["code"] == "focus_lost"
    finally:
        engine.close()
