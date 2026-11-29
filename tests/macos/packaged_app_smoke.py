"""Launch the installed .app through LaunchServices and test its actual server.

Requires a built dedicated NativeFixture app. The state and receipt paths must
be outside the checkout. Does not use the user's documents or existing Amplifier Reach data.
"""

import argparse
import json
import socket
import subprocess
import time
import urllib.request
from pathlib import Path


def walk(node):
    yield node
    for child in node.get("children", []):
        yield from walk(child)


def run(args):
    app = args.app.resolve()
    runner = app / "Contents/Resources/runner/amplifier-reach"
    report = {
        "started": time.time(),
        "route": "LaunchServices app -> bundled server -> native helper",
        "checks": [],
    }
    fixture = None
    targets = []
    for port in (7331, 7332):
        with socket.socket() as connection:
            if connection.connect_ex(("127.0.0.1", port)) == 0:
                raise RuntimeError(f"Port {port} is already used; no existing process was changed")

    def call(method, params=None):
        result = subprocess.run(
            [
                str(runner),
                "--state-dir",
                str(args.state),
                "call",
                method,
                "--params",
                json.dumps(params or {}),
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if result.returncode:
            raise RuntimeError(result.stderr[:1500])
        return json.loads(result.stdout)

    def record(name, evidence):
        report["checks"].append({"name": name, "passed": True, "evidence": evidence})

    def node(target, **match):
        observed = call("desktop.observe", {"target": target, "screenshot": False})
        if "accessibility_error" in observed:
            raise RuntimeError(observed["accessibility_error"])
        return next(
            n for n in walk(observed["accessibility"]) if all(n.get(k) == v for k, v in match.items())
        )

    try:
        subprocess.run(
            ["/usr/bin/open", "-n", str(app), "--args", "--state-dir", str(args.state)], check=True
        )
        deadline = time.monotonic() + 30
        while True:
            try:
                with urllib.request.urlopen("http://127.0.0.1:7331/health", timeout=1) as response:
                    health = json.load(response)
                if health["name"] == "Amplifier Reach":
                    break
            except (OSError, ValueError):
                pass
            if time.monotonic() > deadline:
                raise RuntimeError("Installed Amplifier Reach app did not start its local server")
            time.sleep(0.2)
        record("app_launch_and_health", health)
        if args.expected_revision:
            assert health.get("build", {}).get("source_revision") == args.expected_revision
            assert health["build"].get("source_dirty") is False
            record("installed_source_identity", health["build"])
        caps = call("system.capabilities")
        assert caps["native"]["accessibility"] and caps["native"]["screen_capture"], caps["native"]
        record("actual_app_native_permissions", caps["native"])
        fixture = subprocess.Popen(
            [str(args.fixture / "Contents/MacOS/ReachNativeTest")],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 15
        while True:
            targets = [
                t
                for t in call("desktop.targets")
                if t["pid"] == fixture.pid and t["title"].startswith("Amplifier Reach Native Test")
            ]
            if len(targets) == 2:
                break
            if time.monotonic() > deadline:
                raise RuntimeError("Dedicated fixture windows did not appear")
            time.sleep(0.2)
        target = next(t for t in targets if t["title"] == "Amplifier Reach Native Test A")
        field = node(target, identifier="reach-entry-A")
        receipt = call(
            "desktop.action",
            {
                "target": target,
                "action": "set_value",
                "params": {"ref": field["ref"], "text": "Amplifier Reach installed app"},
            },
        )
        assert node(target, identifier="reach-entry-A")["value"] == "Amplifier Reach installed app"
        record(
            "installed_semantic_action_and_receipt",
            {"request_id": receipt["request_id"], "delivery": receipt["result"]["delivery"]},
        )
        field = node(target, identifier="reach-entry-A")
        g = field["geometry"]
        w = target["geometry"]
        for action, params in [
            ("click", {"x": g["x"] - w["x"] + 20, "y": g["y"] - w["y"] + 10}),
            ("keys", {"keys": "cmd+a"}),
            ("type", {"text": "Packaged native ✓"}),
        ]:
            call("desktop.action", {"target": target, "action": action, "params": params, "wait_seconds": 90})
        assert node(target, identifier="reach-entry-A")["value"] == "Packaged native ✓"
        record("installed_native_keyboard", {"value": "Packaged native ✓", "delivery": "native-hid"})
        shot = call("desktop.observe", {"target": target, "screenshot": True})["screenshot"]
        record("installed_window_capture", {k: v for k, v in shot.items() if k != "base64"})
        old = call("desktop.observe", {"target": target, "screenshot": False})["work"]
        call("control.stop", {"scope": target["id"]})
        status = call("control.status", {"scope": target["id"]})
        assert status["stopped"] is False
        record("installed_interruption_without_persistent_lock", status)
        fresh = call("desktop.observe", {"target": target, "screenshot": False})
        assert fresh["work"] != old
        field = node(target, identifier="reach-entry-A")
        result = call("desktop.action", {"target": target, "action": "set_value",
                      "params": {"ref": field["ref"], "text": "Fresh work without Resume"},
                      "work": fresh["work"]})
        assert node(target, identifier="reach-entry-A")["value"] == "Fresh work without Resume"
        record("installed_fresh_input_without_resume", {"request_id": result["request_id"]})
        report["passed"] = True
    except BaseException as error:
        report.update(passed=False, error=str(error))
        raise
    finally:
        for target in targets:
            try:
                call("desktop.action", {"target": target, "action": "window_close", "params": {}})
            except Exception:
                pass
        if fixture is not None and fixture.poll() is None:
            fixture.terminate()
            try:
                fixture.wait(timeout=3)
            except subprocess.TimeoutExpired:
                fixture.kill()
        # Only stop the launcher whose executable is in the app tested here.
        executable = str(app / "Contents/MacOS/Amplifier Reach")
        rows = subprocess.check_output(["/bin/ps", "-axo", "pid=,command="], text=True)
        for row in rows.splitlines():
            values = row.strip().split(None, 1)
            if len(values) == 2 and (values[1] == executable or values[1].startswith(executable + " ")):
                # Ask this exact app PID to quit normally so its owned server
                # is terminated by applicationWillTerminate.
                code = "import AppKit; NSRunningApplication(processIdentifier:" + values[0] + ")?.terminate()"
                subprocess.run(["/usr/bin/swift", "-e", code], check=True, capture_output=True)
        report["finished"] = time.time()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("app", "fixture", "state", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument(
        "--expected-revision", help="Required exact clean source identity for final release qualification"
    )
    run(parser.parse_args())
