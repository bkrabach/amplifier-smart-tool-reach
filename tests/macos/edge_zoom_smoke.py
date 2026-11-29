"""Real keyboard zoom against an owned visible Edge profile, with readback.

The page reports devicePixelRatio in its title. No CSS/protocol zoom is used.
"""

import argparse
import json
import os
import re
import select
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from amplifier_reach.browser import installed_edge
from amplifier_reach.errors import AmplifierReachError


class PackagedEngine:
    """The tested engine runs in the downloaded/built executable, not this checkout."""

    def __init__(self, binary, state, revision):
        self.process = subprocess.Popen(
            [str(binary), "--state-dir", str(state), "serve", "--port", "0"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        try:
            if not select.select([self.process.stdout], [], [], 30)[0]:
                raise RuntimeError("Packaged native server did not start")
            startup = json.loads(self.process.stdout.readline())
            assert startup["listening"].startswith("http://127.0.0.1:")
            self.connection = json.loads((state / "local-connection.json").read_text())
            info = self.call("system.info")
            assert info["build"]["source_revision"] == revision and info["build"]["source_dirty"] is False
        except BaseException:
            self.close()
            raise

    def call(self, method, params=None):
        request = Request(
            self.connection["url"] + "/call",
            json.dumps({"method": method, "params": params or {}}).encode(),
            {"Content-Type": "application/json", "Authorization": "Bearer " + self.connection["token"]},
        )
        try:
            with urlopen(request, timeout=60) as response:
                result = json.load(response)
        except HTTPError as error:
            result = json.load(error)
        if "error" in result:
            error = result["error"]
            raise AmplifierReachError(error["code"], error["message"], details=error.get("details"))
        return result

    def close(self):
        try:
            os.killpg(self.process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            self.process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.process.wait(timeout=5)


def close_owned_window(engine, target, validate_view, attempts):
    """Close only the freshly verified fixture; never replay uncertain input."""
    for _ in range(4):
        view = engine.call("desktop.observe", {"target": target, "screenshot": False})
        validate_view(view)
        receipt = engine.call(
            "desktop.action",
            {
                "target": target,
                "action": "keys",
                "params": {"keys": "cmd+w"},
                "wait_seconds": 30,
                "work": view["work"],
            },
        )["result"]
        attempts.append({key: receipt[key] for key in ("status", "code", "effect", "delivery") if key in receipt})
        if receipt.get("code") != "reobserve_required":
            assert receipt.get("delivery") == "native-hid", attempts[-1]
            return
        assert receipt["status"] == "not_started" and receipt["effect"] == "none"
        validate_view(receipt["observation"])
    raise RuntimeError("The desktop stayed active; the owned window close chord was not sent")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--helper", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    args = parser.parse_args()
    executable = installed_edge()
    if not executable:
        raise RuntimeError("Microsoft Edge is required for the native Edge zoom check")
    os.environ["AMPLIFIER_REACH_MACOS_HELPER"] = str(args.helper.resolve())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    checks = []
    report = {"checks": checks, "started": time.time(), "browser": "Microsoft Edge", "delivery": "native-hid"}
    with tempfile.TemporaryDirectory(prefix="reach-edge-native-") as temporary:
        directory = Path(temporary)
        page = directory / "zoom.html"
        page.write_text(
            "<title>Amplifier Reach CI Native Zoom</title><h1>Dedicated keyboard zoom fixture</h1>"
            '<script>function update(){document.title="Amplifier Reach CI Native Zoom ratio="+'
            'devicePixelRatio.toFixed(3)};addEventListener("resize",update);'
            "setInterval(update,100);update()</script>"
        )
        edge = subprocess.Popen(
            [
                executable,
                "--user-data-dir=" + str(directory / "profile"),
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-sync",
                "--new-window",
                page.as_uri(),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        state = directory / "state"
        engine = None
        target = None
        baseline = None

        def read_ratio(view):
            if "accessibility" not in view:
                raise RuntimeError(
                    "Selected Edge window Accessibility is unavailable: "
                    + str(view.get("accessibility_error", "no reason supplied"))
                )
            match = re.search(r"Amplifier Reach CI Native Zoom ratio=([0-9.]+)", view["accessibility"].get("title", ""))
            if not match:
                raise RuntimeError("Selected Edge window is no longer the owned zoom fixture")
            return float(match[1])

        def ratio(*, deadline=None, context="observation"):
            while True:
                view = engine.call("desktop.observe", {"target": target, "screenshot": False})
                if "accessibility" in view:
                    return read_ratio(view)
                report.setdefault("unavailable_readbacks", []).append(
                    {
                        "context": context,
                        **{
                            name: view.get(name)
                            for name in ("target", "observed_at", "geometry", "accessibility_error")
                        },
                    }
                )
                # Edge can briefly stop exposing its AX window after a chord.
                # Repeat only reads of the same target within the existing
                # effect deadline; never replay input or substitute a window.
                if (
                    deadline is None
                    or time.monotonic() >= deadline
                    or view.get("accessibility_error")
                    != "Cannot uniquely bind this native window to Accessibility; window input was not sent"
                ):
                    return read_ratio(view)
                time.sleep(min(0.1, max(0, deadline - time.monotonic())))

        def key(value):
            before = ratio()
            work = engine.call("desktop.observe", {"target": target, "screenshot": False})["work"]
            try:
                receipt = engine.call(
                    "desktop.action",
                    {"target": target, "action": "keys", "params": {"keys": value}, "wait_seconds": 30, "work": work},
                )
            except AmplifierReachError as error:
                if error.code != "human_requested":
                    # Observe an uncertain result without replaying the key.
                    failure = {"keys": value, "ratio_before": before, "error": str(error)}
                    try:
                        failure["ratio_after"] = ratio()
                        failure["owned_windows"] = [
                            {k: row.get(k) for k in ("id", "window_id", "geometry", "onscreen")}
                            for row in engine.call("desktop.targets")
                            if row.get("pid") == edge.pid
                        ]
                    except Exception as readback_error:
                        failure["readback_error"] = str(readback_error)
                    report["failed_native_action_readback"] = failure
                raise
            result = receipt["result"]
            if result.get("code") == "reobserve_required":
                # Validate the fresh target view; the caller then recomputes its
                # next key from the newly observed ratio instead of replaying.
                read_ratio(result["observation"])
                assert result["effect"] == "none"
                return False
            assert result["delivery"] == "native-hid"
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                observed = ratio(deadline=deadline, context="after " + value)
                if value == "cmd+=" and observed > before:
                    break
                if value == "cmd+0" and (baseline is None or abs(observed - baseline) < 0.01):
                    break
                time.sleep(0.1)
            else:
                raise RuntimeError(
                    "Native key was dispatched but its zoom effect was not observed; no key was retried"
                )
            return True

        try:
            engine = PackagedEngine(args.binary.resolve(), state, args.revision)
            deadline = time.monotonic() + 30
            while target is None and time.monotonic() < deadline:
                for candidate in engine.call("desktop.targets"):
                    if candidate["pid"] != edge.pid or not candidate.get("onscreen"):
                        continue
                    view = engine.call("desktop.observe", {"target": candidate, "screenshot": False})
                    if "Amplifier Reach CI Native Zoom ratio=" in view["accessibility"].get("title", ""):
                        target = candidate
                        break
                if target is None:
                    time.sleep(0.2)
            assert target is not None, "The dedicated Edge fixture window did not appear"
            checks.append("exact_owned_edge_window_discovered")
            # A new browser can expose its window before macOS completes app
            # activation. Prepare only that exact window, with fresh readback;
            # no key or gesture is replayed after an uncertain dispatch.
            preparations = report["focus_preparation"] = []
            for attempt in range(1, 4):
                view = engine.call("desktop.observe", {"target": target, "screenshot": False})
                preparation = {"attempt": attempt, "target": target["id"], "ratio_before": read_ratio(view)}
                preparations.append(preparation)
                try:
                    focus = engine.call(
                        "desktop.action",
                        {"target": target, "action": "window_focus", "params": {}, "wait_seconds": 30},
                    )["result"]
                except AmplifierReachError as error:
                    preparation["error"] = str(error)
                    preparation["ratio_after"] = ratio()
                    if str(error) != "Selected app did not acquire foreground focus; input was not sent":
                        raise
                    preparation["keyboard_input"] = "not_sent"
                    if attempt == 3:
                        raise
                    time.sleep(0.2)
                    continue
                if focus.get("code") == "reobserve_required":
                    preparation["fresh_ratio"] = read_ratio(focus["observation"])
                    assert focus["effect"] == "none"
                    preparation["effect"] = "none"
                    continue
                assert focus["delivery"] == "native-hid"
                preparation["focused"] = True
                break
            else:
                raise RuntimeError("The desktop stayed active; Edge focus preparation did not complete")
            checks.append("exact_owned_edge_window_prepared_without_key_replay")
            for _ in range(4):
                if key("cmd+0"):
                    break
            else:
                raise RuntimeError("The desktop stayed active; initial keyboard reset did not run")
            baseline = ratio()
            device_id = engine.call("system.info")["device_id"]
            old_work = engine.call("desktop.observe", {"target": target, "screenshot": False})["work"]
            interrupted = engine.call("control.stop", {"scope": target["id"]})
            engine.close()
            engine = PackagedEngine(args.binary.resolve(), state, args.revision)
            status = engine.call("control.status", {"scope": target["id"]})
            assert status["stopped"] is False and status["scope"] == target["id"]
            assert status["generation"] == interrupted["generation"]
            assert engine.call("system.info")["device_id"] == device_id
            try:
                engine.call("desktop.action", {"target": target, "action": "keys",
                            "params": {"keys": "cmd+="}, "work": old_work})
            except AmplifierReachError as error:
                assert error.code == "human_requested", error.code
            else:
                raise AssertionError("Old helper work permitted native input")
            assert ratio() == baseline
            checks.append("interruption_and_restart_fence_old_input_without_resume_lock")
            engine.call("control.activity", {"scope": target["id"]})
            assert key("cmd+=") is False
            assert ratio() == baseline
            checks.append("activity_wait_requires_fresh_observation_without_replaying_key")
            for _ in range(15):
                observed = ratio()
                if abs(observed / baseline - 2) < 0.01:
                    break
                assert observed < baseline * 2, "Keyboard zoom unexpectedly overshot 200%"
                key("cmd+=")
            assert abs(ratio() / baseline - 2) < 0.01
            report.update(
                baseline_pixel_ratio=baseline, zoomed_pixel_ratio=ratio(), CSS_or_protocol_zoom_used=False
            )
            checks.append("native_cmd_plus_reaches_200_percent_with_accessibility_readback")
            for _ in range(4):
                if key("cmd+0") and abs(ratio() - baseline) < 0.01:
                    break
            assert abs(ratio() - baseline) < 0.01
            checks.append("native_cmd_zero_restores_100_percent")
            close_owned_window(engine, target, read_ratio, report.setdefault("close_attempts", []))
            deadline = time.monotonic() + 5
            while any(row["id"] == target["id"] for row in engine.call("desktop.targets")):
                if time.monotonic() >= deadline:
                    raise RuntimeError("The delivered close chord did not close its selected fixture window")
                time.sleep(0.1)
            checks.append("native_cmd_w_dispatches_then_selected_window_closure_is_observed")
            report["passed"] = True
        except BaseException as error:
            report.update(passed=False, error=str(error))
            raise
        finally:
            if engine is not None:
                engine.close()
            try:
                os.killpg(edge.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                edge.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(edge.pid, signal.SIGKILL)
                edge.wait(timeout=5)
            # Chromium descendants can finish profile writes after the browser
            # exits. Reclaim only this owned temporary profile, with a bound.
            for attempt in range(50):
                try:
                    shutil.rmtree(directory)
                    break
                except FileNotFoundError:
                    break
                except OSError:
                    if attempt == 49:
                        raise
                    time.sleep(0.1)
            report["finished"] = time.time()
            args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
