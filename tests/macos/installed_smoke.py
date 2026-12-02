"""Exercise Amplifier Reach against a dedicated native fixture, never a user's document.

Run on macOS after building NativeFixture.swift as an app. Use --output outside
the source tree. The report contains fixture observations only.
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from amplifier_reach_macos import MacOSBackend


def walk(node):
    yield node
    for child in node.get("children", []):
        yield from walk(child)


def run(args):
    os.environ["AMPLIFIER_REACH_MACOS_HELPER"] = args.helper
    backend = MacOSBackend()
    report = {"platform": "macos", "checks": [], "started": time.time()}
    fixture_process = None
    anchor_process = None
    owned_targets = []
    external_work = tempfile.TemporaryDirectory(prefix="reach-native-event-")
    external_program = Path(external_work.name) / "external-input"
    interrupt_marker = Path(external_work.name) / "interruption"

    def record(name, evidence):
        report["checks"].append({"name": name, "passed": True, "evidence": evidence})

    def observation(target):
        return backend.observe(target, screenshot=False)

    def node(target, **match):
        state = observation(target)
        return next(n for n in walk(state["accessibility"]) if all(n.get(k) == v for k, v in match.items()))

    def wait_idle(target):
        deadline = time.monotonic() + 90
        while backend.activity(target).get("desktop_idle_seconds", 0) < 1.5:
            if time.monotonic() > deadline:
                raise RuntimeError("Mac remained active; native-input checks did not run")
            time.sleep(0.2)

    def act(target, action, params):
        if backend.input_scope(target, action, params) == "desktop":
            wait_idle(target)
        return backend.action(target, action, params)

    try:
        capabilities = backend.capabilities()
        assert capabilities["accessibility"] and capabilities["screen_capture"]
        record("native_permissions", capabilities)
        subprocess.run(
            [
                "/usr/bin/xcrun",
                "swiftc",
                "-O",
                str(Path(__file__).with_name("ExternalInput.swift")),
                "-o",
                str(external_program),
            ],
            check=True,
            capture_output=True,
        )
        # Two windows at identical bounds whose Accessibility titles differ from their
        # names: each must bind to itself, by window number, not be refused as ambiguous.
        twins_process = subprocess.Popen(
            [str(Path(args.fixture) / "Contents/MacOS/ReachNativeTest")],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={**os.environ, "AMPLIFIER_REACH_NATIVE_FIXTURE_TWINS": "1"},
        )
        try:
            deadline = time.monotonic() + 15
            while True:
                twins = {t["title"][-1]: t for t in backend.targets() if t["pid"] == twins_process.pid and t["title"]}
                if set(twins) == {"A", "B"}:
                    break
                if time.monotonic() > deadline:
                    raise RuntimeError("Dedicated fixture did not create its twin windows")
                time.sleep(0.2)
            assert twins["A"]["geometry"] == twins["B"]["geometry"]
            for name, other in (("A", "B"), ("B", "A")):
                state = observation(twins[name])
                assert "accessibility_error" not in state, state["accessibility_error"]
                identifiers = {n.get("identifier") for n in walk(state["accessibility"])}
                assert f"reach-entry-{name}" in identifiers and f"reach-entry-{other}" not in identifiers
            record("same_bounds_windows_bind_to_themselves", {"geometry": twins["A"]["geometry"]})
        finally:
            twins_process.terminate()
            twins_process.wait(timeout=10)
        fixture_process = subprocess.Popen(
            [str(Path(args.fixture) / "Contents/MacOS/ReachNativeTest")],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={**os.environ, "AMPLIFIER_REACH_NATIVE_INTERRUPT_MARKER": str(interrupt_marker)},
        )
        deadline = time.monotonic() + 15
        while True:
            found = {
                t["title"]: t
                for t in backend.targets()
                if t["pid"] == fixture_process.pid
                and t["title"] in {"Amplifier Reach Native Test A", "Amplifier Reach Native Test B"}
            }
            if len(found) == 2:
                break
            if time.monotonic() > deadline:
                raise RuntimeError("Dedicated fixture did not create its two windows")
            time.sleep(0.2)
        a, b = found["Amplifier Reach Native Test A"], found["Amplifier Reach Native Test B"]
        owned_targets = [a, b]
        record("two_window_targets", {"distinct_ids": a["id"] != b["id"], "same_pid": a["pid"] == b["pid"]})
        field = node(a, identifier="reach-entry-A")
        result = act(a, "set_value", {"ref": field["ref"], "text": "background change"})
        assert node(a, identifier="reach-entry-A")["value"] == "background change"
        assert node(b, identifier="reach-entry-B")["value"] == "original B"
        record("background_accessibility_exact_window", result)
        stale = field["ref"]
        try:
            backend.action(a, "set_value", {"ref": stale, "text": "must not land"})
        except RuntimeError as error:
            record("stale_reference_rejected", str(error))
        else:
            raise AssertionError("Stale reference accepted")
        # Begin with another overlapping app in front. Native actions must
        # reach only the selected window and keep it focused between calls;
        # returning to another app is an explicit window_focus action.
        anchor_app = Path(external_work.name) / "Amplifier Reach Foreground Anchor.app"
        shutil.copytree(args.fixture, anchor_app)
        info_path = anchor_app / "Contents/Info.plist"
        info = plistlib.loads(info_path.read_bytes())
        info.update(
            CFBundleIdentifier="com.bkrabach.reach.tests.foreground",
            CFBundleName="Amplifier Reach Foreground Anchor",
        )
        info_path.write_bytes(plistlib.dumps(info))
        anchor_process = subprocess.Popen(
            [str(anchor_app / "Contents/MacOS/ReachNativeTest")],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={**os.environ, "AMPLIFIER_REACH_NATIVE_FIXTURE_PREFIX": "Anchor "},
        )
        deadline = time.monotonic() + 15
        while True:
            anchor_owned = [t for t in backend.targets() if t["pid"] == anchor_process.pid]
            anchor_targets = [
                t
                for t in anchor_owned
                if t["title"] in {"Anchor Amplifier Reach Native Test A", "Anchor Amplifier Reach Native Test B"}
            ]
            if len(anchor_targets) == 2:
                break
            if anchor_process.poll() is not None or time.monotonic() >= deadline:
                report["anchor_startup_failure"] = {
                    "exit_code": anchor_process.poll(),
                    "owned_windows": anchor_owned,
                }
                raise AssertionError("Owned foreground anchor did not create its two named windows")
            time.sleep(0.1)
        owned_targets.extend(anchor_targets)
        anchor = next(t for t in anchor_targets if t["title"] == "Anchor Amplifier Reach Native Test A")
        report["foreground_anchor"] = {"pid": anchor["pid"], "target": anchor["id"]}

        def assert_foreground(target):
            current = backend.foreground()
            report.setdefault("foreground_readbacks", []).append(current)
            assert current.get("available"), current
            assert current["target"]["id"] == target["id"], current
            assert current["target"]["pid"] == target["pid"], current

        act(anchor, "window_focus", {})
        assert backend.activity(anchor)["frontmost"]
        assert_foreground(anchor)
        focus_observations = []
        report["consecutive_focus_observations"] = focus_observations

        def selected_still_focused():
            current = backend.activity(a)
            focus_observations.append(current)
            assert current["frontmost"], "Native action unexpectedly moved focus away from its target"
            assert_foreground(a)

        field = node(a, identifier="reach-entry-A")
        g = field["geometry"]
        w = a["geometry"]
        act(a, "click", {"x": g["x"] - w["x"] + 20, "y": g["y"] - w["y"] + 10})
        selected_still_focused()
        act(a, "keys", {"keys": "cmd+a"})
        selected_still_focused()
        act(a, "type", {"text": "Amplifier Reach native ✓"})
        selected_still_focused()
        time.sleep(0.2)
        assert node(a, identifier="reach-entry-A")["value"] == "Amplifier Reach native ✓"
        assert node(b, identifier="reach-entry-B")["value"] == "original B"
        record(
            "real_native_keyboard_and_unicode_exact_window",
            {"delivery": "native-hid", "value": "Amplifier Reach native ✓"},
        )
        record("selected_window_keeps_focus_between_native_actions", {"observations": focus_observations})
        act(anchor, "window_focus", {})
        assert backend.activity(anchor)["frontmost"]
        assert_foreground(anchor)
        record("foreground_tracks_native_app_switches", {"observations": report["foreground_readbacks"]})
        record("explicit_focus_returns_to_other_app", {"target": anchor["id"]})
        # Scroll must independently activate the selected window when the
        # overlapping app is in front; no keyboard or click prepares it first.
        pad = node(a, identifier="reach-pad-A")
        g = pad["geometry"]
        x, y = g["x"] - w["x"] + 30, g["y"] - w["y"] + 40
        act(a, "scroll", {"x": x, "y": y, "delta_y": -60})
        time.sleep(0.1)
        selected_scroll = node(a, identifier="reach-status-A")["value"]
        anchor_scroll = node(anchor, identifier="reach-status-A")["value"]
        assert selected_scroll.startswith("scroll "), selected_scroll
        assert anchor_scroll == "count 0", anchor_scroll
        record(
            "scroll_reaches_selected_window_under_other_app",
            {"selected": selected_scroll, "other_app": anchor_scroll},
        )
        button = node(a, title="Increment A")
        act(a, "accessibility", {"ref": button["ref"], "action": "AXPress"})
        time.sleep(0.1)
        assert node(a, identifier="reach-status-A")["value"] == "count 1"
        record("background_button_press", {"value": "count 1"})
        pad = node(a, identifier="reach-pad-A")
        g = pad["geometry"]
        x, y = g["x"] - w["x"] + 30, g["y"] - w["y"] + 40
        act(a, "drag", {"x": x, "y": y, "to_x": x + 100, "to_y": y + 40, "duration": 0.3})
        time.sleep(0.1)
        value = node(a, identifier="reach-status-A")["value"]
        assert value.startswith("pointer up ") and value != "pointer up 0"
        record("native_drag", value)
        act(a, "scroll", {"x": x, "y": y, "delta_y": -60})
        time.sleep(0.1)
        value = node(a, identifier="reach-status-A")["value"]
        assert value.startswith("scroll ")
        record("native_scroll", value)
        shot = backend.observe(a, screenshot=True)["screenshot"]
        assert shot["mime_type"] == "image/png" and shot["width"] > 0 and shot["scale_x"] > 0
        record("window_screenshot_geometry", {k: v for k, v in shot.items() if k != "base64"})
        cancel = threading.Event()
        backend.set_cancel_event(cancel)
        errors = []
        wait_idle(a)

        def dragging():
            try:
                backend.action(a, "drag", {"x": x, "y": y, "to_x": x + 100, "to_y": y + 40, "duration": 5})
            except RuntimeError as error:
                errors.append(str(error))

        def start_interruptible_drag(*, block=False):
            # Start with the pointer already at the owned drag origin. A file
            # acknowledgment proves the fixture consumed down before we test
            # interruption, rather than counting an earlier yield as success.
            for attempt in range(1, 4):
                wait_idle(a)
                view = observation(a)
                assert view["accessibility"]["title"] == "Amplifier Reach Native Test A"
                preparation = {"attempt": attempt, "target": a["id"], "block": block}
                report.setdefault("fixture_focus_preparations", []).append(preparation)
                try:
                    backend.action(a, "window_focus", {})
                except RuntimeError as error:
                    preparation["error"] = str(error)
                    # macOS activation can still be completing. This exact
                    # error proves no input
                    # was sent. Retry only focus preparation after a new view;
                    # never replay keys, gestures, or uncertain mutations.
                    if str(error) != "Selected app did not acquire foreground focus; input was not sent":
                        raise
                    if attempt == 3:
                        raise
                    time.sleep(0.2)
                else:
                    preparation["focused"] = True
                    break
            act(a, "click", {"x": x, "y": y})
            wait_idle(a)
            errors.clear()
            for suffix in (".started", ".finished"):
                interrupt_marker.with_suffix(suffix).unlink(missing_ok=True)
            interrupt_marker.with_suffix(".armed").write_text("block" if block else "observe")
            running = threading.Thread(target=dragging)
            running.start()
            end = time.monotonic() + 5
            while not interrupt_marker.with_suffix(".started").exists():
                assert running.is_alive() and not errors, errors
                if time.monotonic() >= end:
                    raise RuntimeError("The fixture did not acknowledge its drag mouse-down")
                time.sleep(0.01)
            time.sleep(0.05)
            assert running.is_alive() and not errors, errors
            held = backend.activity(a)
            assert held["agent_held_button_count"] == 1, held
            return running, held

        thread, before = start_interruptible_drag()
        cancel.set()
        backend.release_inputs()
        after = backend.activity(a)
        assert after["agent_held_button_count"] == after["agent_held_key_count"] == 0, after
        thread.join(timeout=5)
        assert not thread.is_alive() and any("Native action cancelled" in error for error in errors), errors
        record(
            "cancel_mid_drag_releases_inputs",
            {"mouse_down_acknowledged": True, "before": before, "after": after, "errors": list(errors)},
        )
        cancel.clear()
        thread, before = start_interruptible_drag(block=True)
        assert not interrupt_marker.with_suffix(".finished").exists()
        started = time.monotonic()
        backend.release_inputs()
        release_seconds = time.monotonic() - started
        assert not interrupt_marker.with_suffix(".finished").exists()
        after = backend.activity(a)
        assert after["agent_held_button_count"] == after["agent_held_key_count"] == 0, after
        thread.join(timeout=5)
        assert not thread.is_alive() and any("Native action cancelled" in error for error in errors), errors
        assert release_seconds < 0.75, release_seconds
        record(
            "stop_release_does_not_wait_for_unresponsive_target",
            {
                "release_seconds": release_seconds,
                "mouse_down_acknowledged": True,
                "target_ui_blocked_during_release": True,
                "before": before,
                "after": after,
                "errors": list(errors),
            },
        )
        thread, before = start_interruptible_drag()
        # A separate OS event source exercises attribution through the native
        # event tap. This is simulated external input, not a physical-user claim.
        subprocess.run(
            [str(external_program), "move", str(w["x"] + x), str(w["y"] + y)], check=True, capture_output=True
        )
        thread.join(timeout=5)
        assert not thread.is_alive() and any("Yielded to physical user input" in e for e in errors), errors
        after = backend.activity(a)
        assert after["agent_held_button_count"] == after["agent_held_key_count"] == 0, after
        record(
            "yield_to_external_untagged_native_event",
            {
                "simulation": True,
                "mouse_down_acknowledged": True,
                "before": before,
                "after": after,
                "errors": list(errors),
            },
        )
        # Human-activity yield does not latch a durable stop in this backend.
        wait_idle(a)
        act(a, "keys", {"keys": "left"})
        record("activity_yield_clears_after_idle", {"resumed_without_permission": True})
        # A held external button must remain a conflict even when its event
        # timestamp would otherwise look idle. Always deliver the matching up.
        act(a, "window_focus", {})

        def external_button(down):
            subprocess.run(
                [str(external_program), "down" if down else "up", str(w["x"] + x), str(w["y"] + y)],
                check=True,
                capture_output=True,
            )

        try:
            external_button(True)
            time.sleep(1.7)
            held = backend.activity(a)
            assert (
                held["held_input"] and held["held_button_count"] >= 1 and held["desktop_idle_seconds"] == 0
            ), held
            try:
                backend.action(a, "keys", {"keys": "left"})
            except RuntimeError as error:
                assert "Yielded" in str(error), str(error)
                record(
                    "held_external_button_prevents_idle_admission",
                    {"simulation": True, "activity": held, "error": str(error)},
                )
            else:
                raise AssertionError("Native input admitted while an external button was held")
        finally:
            external_button(False)
        wait_idle(a)
        assert not backend.activity(a)["held_input"]
        act(a, "keys", {"keys": "left"})
        record(
            "released_external_button_resumes_after_idle",
            {"simulation": True, "resumed_without_permission": True},
        )
        bad = dict(a, pid=-1)
        try:
            backend.action(bad, "keys", {"keys": "cmd+w"})
        except RuntimeError as error:
            record("mismatched_target_rejected", str(error))
        else:
            raise AssertionError("Wrong process identity accepted")
        report["passed"] = True
    except BaseException as error:
        report["passed"] = False
        report["error"] = str(error)
        raise
    finally:
        report["finished"] = time.time()
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output).write_text(json.dumps(report, indent=2) + "\n")
        backend.set_cancel_event(threading.Event())
        for target in owned_targets:
            try:
                backend.action(target, "window_close", {})
            except RuntimeError:
                pass
        backend.close()
        if fixture_process is not None and fixture_process.poll() is None:
            fixture_process.terminate()
            try:
                fixture_process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                fixture_process.kill()
                fixture_process.wait(timeout=5)
        if anchor_process is not None and anchor_process.poll() is None:
            anchor_process.terminate()
            try:
                anchor_process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                anchor_process.kill()
                anchor_process.wait(timeout=5)
        external_work.cleanup()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--helper", required=True)
    parser.add_argument("--fixture", required=True)
    parser.add_argument("--output", required=True)
    run(parser.parse_args())
