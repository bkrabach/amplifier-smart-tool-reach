"""Run real native acceptance in dedicated Windows fixture/Edge windows.

Usage: python native_smoke.py --backend-root PATH --evidence-dir PATH
Requires a signed-in Windows session. Creates only its own fixture, Edge profile,
and evidence files. Deliberately does not run as part of ordinary unit tests.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path


def wait_for(fn, description, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(0.15)
    raise AssertionError("Timed out waiting for " + description)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend-root", type=Path)
    parser.add_argument("--evidence-dir", required=True, type=Path)
    args = parser.parse_args()
    if args.backend_root:
        sys.path.insert(0, str(args.backend_root))
    from amplifier_reach_windows.backend import (
        INPUT,
        KEYBDINPUT,
        MOUSEINPUT,
        WindowsBackend,
        WindowsBackendError,
    )
    from amplifier_reach_windows.build_helpers import compile_helper

    evidence = args.evidence_dir
    evidence.mkdir(parents=True, exist_ok=True)
    report = {
        "started_at": datetime.now(UTC).isoformat(),
        "python": sys.version,
        "executable": sys.executable,
        "platform": sys.platform,
        "backend_module": sys.modules[WindowsBackend.__module__].__file__,
        "checks": [],
    }
    backend = WindowsBackend()
    fixture = None
    edge = None
    target = None
    browser = None

    def passed(name, **detail):
        report["checks"].append({"name": name, "passed": True, **detail})
        print(name, flush=True)

    def state():
        try:
            return json.loads((evidence / "fixture-state.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return {}

    try:
        report["capabilities"] = backend.capabilities()
        assert report["capabilities"]["ready"] is True, report["capabilities"]["session"]
        # Do not inject into a desktop that is currently receiving human input.
        wait_for(lambda: time.monotonic() - backend._last_global >= 2, "desktop idle", 30)
        fixture_exe = compile_helper(
            Path(__file__).with_name("fixture.cs"), evidence / "fixture.exe", gui=True
        )
        fixture = subprocess.Popen(
            [str(fixture_exe), str(evidence / "fixture-state.json")],
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        target = wait_for(
            lambda: next(
                (
                    t
                    for t in backend.targets()
                    if t["title"] == "Amplifier Reach native acceptance fixture" and t["pid"] == fixture.pid
                ),
                None,
            ),
            "fixture window",
        )
        report["fixture_target"] = target
        observed = backend.observe(target)
        (evidence / "fixture.png").write_bytes(base64.b64decode(observed["screenshot"]["base64"]))
        observed["screenshot"].pop("base64")
        report["fixture_observation"] = observed
        assert observed["accessibility"]["available"]
        passed("window discovery + UIA + PNG screenshot", geometry=observed["geometry"])
        backend.action(
            target, "ui.set_value", {"selector": {"automation_id": "ReachValue"}, "value": "semantic value"}
        )
        wait_for(lambda: state().get("text") == "semantic value", "semantic value readback")
        passed("UIA ValuePattern writes actual textbox")
        backend.action(target, "ui.invoke", {"selector": {"automation_id": "ReachIncrement"}})
        wait_for(lambda: state().get("clicks") == 1, "UIA Invoke click")
        passed("UIA InvokePattern causes actual button event")
        backend.action(target, "ui.focus", {"selector": {"automation_id": "ReachValue"}})
        backend.action(target, "key", {"keys": "Ctrl+a"})
        backend.action(target, "type", {"text": "Amplifier Reach native Ω 中文 123"})
        wait_for(lambda: state().get("text") == "Amplifier Reach native Ω 中文 123", "native Unicode typing")
        passed("native Unicode typing and Ctrl+A")
        node = next(n for n in observed["accessibility"]["nodes"] if n["automation_id"] == "ReachIncrement")
        bounds = node["bounds"]
        backend.action(
            target,
            "click",
            {
                "x": round(bounds["x"] + bounds["width"] / 2),
                "y": round(bounds["y"] + bounds["height"] / 2),
                "coordinate_space": "screen",
            },
        )
        wait_for(lambda: state().get("clicks") == 2, "native pointer click")
        passed("native pointer reaches bound window")
        backend.action(target, "drag", {"x": 300, "y": 220, "to_x": 420, "to_y": 240})
        wait_for(lambda: state().get("drags", 0) >= 1, "native mouse-up event")
        assert not backend._held_buttons and not backend._held_keys
        passed("native drag releases held inputs")
        backend.action(target, "scroll", {"delta": -120, "x": 400, "y": 240})
        wait_for(lambda: state().get("scrolls", 0) >= 1, "native wheel event")
        passed("native scroll delivered")
        original = backend.action(target, "clipboard.read", {})
        # Preserve nontext clipboard formats by skipping a mutation if unavailable.
        if original["text"] is not None and set(original["formats"]).issubset({1, 7, 13, 16}):
            written = backend.action(
                target,
                "clipboard.write",
                {"text": "Amplifier Reach fixture clipboard", "expected_sequence": original["sequence"]},
            )
            assert backend.action(target, "clipboard.read", {})["text"] == "Amplifier Reach fixture clipboard"
            backend.action(
                target,
                "clipboard.write",
                {"text": original["text"], "expected_sequence": written["sequence"]},
            )
            passed("clipboard text roundtrip with sequence-bound restore")
        else:
            report["checks"].append(
                {
                    "name": "clipboard mutation",
                    "passed": None,
                    "reason": "Original clipboard has rich/nontext/empty data; preserved",
                }
            )
        idle_before = backend.activity(target)["idle_seconds"]
        backend.action(target, "key", {"keys": "Ctrl+a"})
        assert backend.activity(target)["idle_seconds"] >= idle_before
        passed("own SendInput does not reset human idle")
        event = threading.Event()
        backend.set_cancel_event(event)
        timer = threading.Timer(0.08, event.set)
        timer.start()
        try:
            backend.action(target, "type", {"text": "x" * 300})
            raise AssertionError("Cancellation did not interrupt native type")
        except WindowsBackendError as exc:
            assert "cancel" in str(exc)
        finally:
            timer.join()
            event.clear()
        assert not backend._held_keys and not backend._held_buttons
        passed("cancellation interrupts batch and releases input")

        # An independent input source uses the same OS hook path as human input.
        # This is an injected sensor probe, not a claim of a physical-user trial.
        def other_input():
            event = INPUT(type=0, mi=MOUSEINPUT(1, 0, 0, 1, 0, 0x54455354))
            backend.u.SendInput(1, ctypes.byref(event), ctypes.sizeof(INPUT))

        timer = threading.Timer(0.08, other_input)
        timer.start()
        try:
            backend.action(target, "type", {"text": "x" * 300})
            raise AssertionError("Other input did not cause yield")
        except WindowsBackendError as exc:
            assert "human activity" in str(exc)
        finally:
            timer.join()
        assert not backend._held_keys and not backend._held_buttons
        time.sleep(0.2)
        backend.action(target, "key", {"keys": "escape"})
        passed(
            "external input hook yields and ordinary idle can continue",
            sensor_probe="injected independent source",
        )

        def external_control(up=False):
            event = INPUT(type=1, ki=KEYBDINPUT(0x11, 0x1D, 2 if up else 0, 0, 0x54455354))
            assert backend.u.SendInput(1, ctypes.byref(event), ctypes.sizeof(INPUT)) == 1

        external_control()
        try:
            time.sleep(2.1)
            assert backend.activity(target)["idle_seconds"] == 0
            assert backend.activity(target)["held_external_input_count"] >= 1
            try:
                backend.action(target, "key", {"keys": "escape"})
                raise AssertionError("Native input mixed with a held external Control key")
            except WindowsBackendError as exc:
                assert "held human activity" in str(exc)
        finally:
            external_control(True)
        wait_for(
            lambda: backend.activity(target)["held_external_input_count"] == 0, "external Control release"
        )
        backend.action(target, "key", {"keys": "escape"})
        passed(
            "held external Control prevents idle resume until release",
            sensor_probe="injected independent source",
        )
        try:
            backend.observe({**target, "pid": target["pid"] + 1}, False)
            raise AssertionError("Recycled target mismatch was accepted")
        except WindowsBackendError:
            passed("stale target process rejected")
        html = evidence / "zoom.html"
        html.write_text(
            """<!doctype html><title>Amplifier Reach zoom fixture</title><h1>Amplifier Reach native keyboard zoom</h1><p id="result"></p><pre id="keys"></pre><script>function update(){document.title='ReachZoom dpr='+devicePixelRatio.toFixed(3)+' width='+innerWidth;document.getElementById('result').textContent=document.title;}addEventListener('keydown',e=>document.getElementById('keys').textContent+=JSON.stringify({key:e.key,code:e.code,ctrl:e.ctrlKey,shift:e.shiftKey})+'\\n');addEventListener('resize',update);setInterval(update,100);update();</script>"""
        )
        edge_path = (
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
            / "Microsoft/Edge/Application/msedge.exe"
        )
        edge = subprocess.Popen(
            [
                str(edge_path),
                "--guest",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-background-mode",
                "--user-data-dir=" + str(evidence / "edge-profile"),
                "--window-size=1000,700",
                "--new-window",
                html.as_uri(),
            ]
        )
        browser = wait_for(
            lambda: next((t for t in backend.targets() if "ReachZoom dpr=" in t["title"]), None),
            "private Edge fixture",
            25,
        )
        backend.action(browser, "key", {"keys": "Ctrl+0"})
        time.sleep(0.3)

        def zoom_title():
            return next(t["title"] for t in backend.targets() if t["id"] == browser["id"])

        before = zoom_title()
        dpr = float(before.split("dpr=")[1].split()[0])
        report["zoom_samples"] = [before]
        for _ in range(5):
            backend.action(browser, "key", {"keys": "Ctrl+Shift+equal"})
            time.sleep(0.3)
            report["zoom_samples"].append(zoom_title())
        after = wait_for(
            lambda: (
                zoom_title()
                if abs(float(zoom_title().split("dpr=")[1].split()[0]) / dpr - 2) < 0.01
                else None
            ),
            "200 percent native keyboard zoom",
        )
        shot = backend.observe(browser)
        (evidence / "edge-zoom-200.png").write_bytes(base64.b64decode(shot["screenshot"]["base64"]))
        passed(
            "Edge native Ctrl+equal zoom to 200%",
            before=before,
            after=after,
            scale_ratio=float(after.split("dpr=")[1].split()[0]) / dpr,
            route="win32.SendInput",
        )
        foreground = backend.u.GetForegroundWindow()
        backend.action(
            target,
            "ui.set_value",
            {"selector": {"automation_id": "ReachValue"}, "value": "background UIA", "background": True},
        )
        wait_for(lambda: state().get("text") == "background UIA", "background value readback")
        assert backend.u.GetForegroundWindow() == foreground
        passed("background UIA value write preserves foreground Edge")
        # The fallback selects an already visible caption. Arrange only these
        # two owned fixtures side by side so this test does not require clicking
        # through an occluding browser or another user's window.
        bounds = backend._geometry(target["hwnd"])
        right = bounds["x"] + bounds["width"] + 20
        assert backend.u.SetWindowPos(
            browser["hwnd"],
            None,
            right,
            bounds["y"],
            max(500, backend.u.GetSystemMetrics(0) - right - 10),
            bounds["height"],
            0x14,
        )
        time.sleep(0.2)
        activation = backend.u.SetForegroundWindow
        backend.u.SetForegroundWindow = lambda hwnd: False
        try:
            backend.action(target, "focus", {})
            assert backend.u.GetForegroundWindow() == target["hwnd"]
        finally:
            backend.u.SetForegroundWindow = activation
        passed("verified caption click activates exact window when programmatic activation is refused")
        # A window a person is using often covers the selected one. Put the Edge
        # fixture over the other fixture's caption and refuse activation again.
        backend.action(browser, "focus", {})
        assert backend.u.SetWindowPos(
            browser["hwnd"], None, bounds["x"], bounds["y"], bounds["width"] + 200, bounds["height"], 0x14
        )
        time.sleep(0.2)
        backend.u.SetForegroundWindow = lambda hwnd: False
        try:
            backend.action(target, "focus", {})
            assert backend.u.GetForegroundWindow() == target["hwnd"]
            assert not backend.u.GetWindowLongPtrW(target["hwnd"], -20) & 0x8
        finally:
            backend.u.SetForegroundWindow = activation
        passed(
            "covered window comes forward and is not left always-on-top",
            held_on_top_for_the_click=bool(backend._caption_diagnostic.get("raised")),
        )
        # Exact binding: switch to our other fixture and check input still chooses
        # the requested Edge window, not whichever window happened to be active.
        backend.action(target, "focus", {})
        backend.action(browser, "key", {"keys": "Ctrl+0"})
        wait_for(
            lambda: abs(float(zoom_title().split("dpr=")[1].split()[0]) - dpr) < 0.01, "bound zoom reset"
        )
        passed("native key retargets exact HWND after foreground switch")
        report["passed"] = True
    except Exception as exc:
        report["passed"] = False
        report["error"] = repr(exc)
        report["caption_diagnostic"] = getattr(backend, "_caption_diagnostic", None)
        if target:
            report["failure_activity"] = backend.activity(target)
        if browser:
            try:
                debug = backend.observe(browser)
                (evidence / "edge-failure.png").write_bytes(
                    base64.b64decode(debug["screenshot"].pop("base64"))
                )
                (evidence / "edge-failure.json").write_text(json.dumps(debug, indent=2), encoding="utf-8")
            except Exception as capture_error:  # noqa: BLE001 - preserve the original test failure.
                report["failure_capture_error"] = str(capture_error)
        raise
    finally:
        backend.release_inputs()
        for win in (browser, target):
            if win and backend.u.IsWindow(win["hwnd"]):
                backend.u.PostMessageW(win["hwnd"], 0x10, 0, 0)
        if fixture:
            try:
                fixture.wait(timeout=5)
            except subprocess.TimeoutExpired:
                fixture.terminate()
                fixture.wait(timeout=5)
        if edge:
            try:
                edge.wait(timeout=5)
            except subprocess.TimeoutExpired:
                subprocess.run(
                    ["taskkill.exe", "/PID", str(edge.pid), "/T", "/F"],
                    check=False,
                    capture_output=True,
                    timeout=10,
                )
        backend.close()
        report["finished_at"] = datetime.now(UTC).isoformat()
        (evidence / "native-result.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
