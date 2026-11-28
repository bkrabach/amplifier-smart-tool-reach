"""Exercise Reach against a dedicated native fixture, never a user's document.

Run on macOS after building NativeFixture.swift as an app. Use --output outside
the source tree. The report contains fixture observations only.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from reach_macos import MacOSBackend


def walk(node):
    yield node
    for child in node.get("children", []):
        yield from walk(child)


def run(args):
    os.environ["REACH_MACOS_HELPER"] = args.helper
    backend = MacOSBackend()
    report = {"platform": "macos", "checks": [], "started": time.time()}
    fixture_process = None
    owned_targets = []
    external_work = tempfile.TemporaryDirectory(prefix="reach-native-event-")
    external_program = Path(external_work.name) / "external-input"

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
        fixture_process = subprocess.Popen(
            [str(Path(args.fixture) / "Contents/MacOS/ReachNativeTest")],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 15
        while True:
            found = {
                t["title"]: t
                for t in backend.targets()
                if t["pid"] == fixture_process.pid
                and t["title"] in {"Reach Native Test A", "Reach Native Test B"}
            }
            if len(found) == 2:
                break
            if time.monotonic() > deadline:
                raise RuntimeError("Dedicated fixture did not create its two windows")
            time.sleep(0.2)
        a, b = found["Reach Native Test A"], found["Reach Native Test B"]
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
        field = node(a, identifier="reach-entry-A")
        g = field["geometry"]
        w = a["geometry"]
        act(a, "click", {"x": g["x"] - w["x"] + 20, "y": g["y"] - w["y"] + 10})
        act(a, "keys", {"keys": "cmd+a"})
        act(a, "type", {"text": "Reach native ✓"})
        time.sleep(0.2)
        assert node(a, identifier="reach-entry-A")["value"] == "Reach native ✓"
        assert node(b, identifier="reach-entry-B")["value"] == "original B"
        record(
            "real_native_keyboard_and_unicode_exact_window",
            {"delivery": "native-hid", "value": "Reach native ✓"},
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

        thread = threading.Thread(target=dragging)
        thread.start()
        time.sleep(0.3)
        cancel.set()
        backend.release_inputs()
        thread.join(timeout=5)
        assert not thread.is_alive() and errors
        record("cancel_mid_drag_releases_inputs", errors)
        cancel.clear()
        errors.clear()
        wait_idle(a)
        thread = threading.Thread(target=dragging)
        thread.start()
        time.sleep(0.3)
        # Freeze only this synthetic target to make AX IPC wait. Stop must
        # still release input promptly while the target cannot answer it.
        try:
            os.kill(fixture_process.pid, signal.SIGSTOP)
            time.sleep(0.1)
            started = time.monotonic()
            backend.release_inputs()
            release_seconds = time.monotonic() - started
        finally:
            os.kill(fixture_process.pid, signal.SIGCONT)
        thread.join(timeout=5)
        assert not thread.is_alive() and errors
        assert release_seconds < 0.75, release_seconds
        record(
            "stop_release_does_not_wait_for_unresponsive_target",
            {"release_seconds": release_seconds, "synthetic_target_suspended": True, "errors": errors},
        )
        errors.clear()
        wait_idle(a)
        thread = threading.Thread(target=dragging)
        thread.start()
        time.sleep(0.3)
        # A separate OS event source exercises attribution through the native
        # event tap. This is simulated external input, not a physical-user claim.
        subprocess.run(
            [str(external_program), "move", str(w["x"] + x), str(w["y"] + y)], check=True, capture_output=True
        )
        thread.join(timeout=5)
        assert not thread.is_alive() and any("Yielded to physical user input" in e for e in errors), errors
        record("yield_to_external_untagged_native_event", {"simulation": True, "errors": errors})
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
        external_work.cleanup()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--helper", required=True)
    parser.add_argument("--fixture", required=True)
    parser.add_argument("--output", required=True)
    run(parser.parse_args())
