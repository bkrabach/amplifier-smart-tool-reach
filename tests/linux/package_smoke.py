"""Run with system Python: bundled Reach needs no installed Python dependencies.

python3 tests/linux/package_smoke.py /absolute/path/reach /owned/output/directory
Uses only new synthetic state, a private X desktop and a separate browser profile.
"""

import base64
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


def main():
    executable = Path(sys.argv[1]).resolve()
    root = Path(sys.argv[2]).resolve()
    root.mkdir(parents=True, exist_ok=True)
    state = root / "state"
    started = time.time()
    connection = None
    process = None
    log = (root / "helper.log").open("ab")
    os.chmod(root / "helper.log", 0o600)
    report = {
        "platform": platform.platform(),
        "binary_sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
        "checks": {},
    }

    def launch():
        nonlocal process, connection
        process = subprocess.Popen(
            [str(executable), "--state-dir", str(state), "serve", "--port", "0"],
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
        until = time.monotonic() + 30
        while time.monotonic() < until:
            if process.poll() is not None:
                raise RuntimeError("Bundled helper exited; inspect its private log")
            try:
                connection = json.loads((state / "local-connection.json").read_text())
                call("system.info")
                return
            except (OSError, ValueError, urllib.error.URLError):
                time.sleep(0.1)
        raise RuntimeError("Bundled helper did not become ready")

    def call(method, params=None):
        request = urllib.request.Request(
            connection["url"] + "/call",
            json.dumps({"method": method, "params": params or {}}).encode(),
            {"Content-Type": "application/json", "Authorization": "Bearer " + connection["token"]},
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.load(response)

    def native(target, action, params):
        return call("desktop.action", {"target": target, "action": action, "params": params})

    def window(title):
        until = time.monotonic() + 20
        while time.monotonic() < until:
            match = next(
                (t for t in call("desktop.targets") if t.get("window_id") and title in t.get("title", "")),
                None,
            )
            if match:
                return match
            time.sleep(0.1)
        raise RuntimeError("Owned test window did not appear: " + title)

    desktop = None
    page = None
    try:
        launch()
        report["info"] = call("system.info")
        report["capabilities"] = call("system.capabilities")
        desktop = call("environment.create", {"name": "package-proof", "width": 1440, "height": 1000})[
            "result"
        ]
        native(
            desktop,
            "open",
            {
                "argv": [
                    "xterm",
                    "-bg",
                    "#123456",
                    "-fg",
                    "white",
                    "-geometry",
                    "60x12+150+100",
                    "-title",
                    "Reach package terminal",
                    "-e",
                    "/bin/sh",
                ]
            },
        )
        terminal = window("Reach package terminal")
        proof = root / "typed-proof.txt"
        command = {"text": f"printf 'Reach package typed this' > {proof}"}
        typed = native(terminal, "type", command)["result"]
        if typed.get("status") == "not_started":
            # A newly started input monitor can initially wait for idle. Consume
            # the fresh view and select our still-empty owned terminal again;
            # this is a new action, not a replay of an uncertain dispatch.
            assert typed["code"] == "reobserve_required" and typed["effect"] == "none"
            fresh = typed["observation"]
            assert fresh["target"]["id"] == terminal["id"]
            assert base64.b64decode(fresh["screenshot"]["base64"]).startswith(b"\x89PNG")
            current = window("Reach package terminal")
            assert current["window_id"] == terminal["window_id"]
            assert not proof.exists()
            typed = native(current, "type", command)["result"]
            report["checks"]["initial_idle_refresh"] = True
        assert typed.get("status") != "not_started", typed
        native(terminal, "keys", {"keys": "Return"})
        until = time.monotonic() + 4
        while not proof.exists() and time.monotonic() < until:
            time.sleep(0.05)
        assert proof.read_text() == "Reach package typed this"
        report["checks"]["native_typing"] = True
        observation = call("desktop.observe", {"target": terminal})
        assert observation["geometry"]["x"] >= 100
        (root / "native-terminal.png").write_bytes(base64.b64decode(observation["screenshot"]["base64"]))
        report["checks"]["native_capture"] = {
            "geometry": observation["geometry"],
            "bytes": (root / "native-terminal.png").stat().st_size,
        }

        page = call(
            "browser.open",
            {
                "url": "data:text/html,<title>Reach package zoom</title><h1>Native keyboard zoom</h1><p>200 percent proof</p>",
                "headless": False,
                "display": desktop["display"],
                "xauthority": desktop["xauthority"],
                "viewport": {"width": 800, "height": 500},
            },
        )["result"]["target"]
        browser_window = window("Reach package zoom")
        native(browser_window, "keys", {"keys": ["ctrl+0"] + ["ctrl+plus"] * 5})
        time.sleep(0.3)
        zoom = call(
            "browser.action",
            {
                "target": page,
                "action": "eval",
                "params": {"expression": "({ratio:devicePixelRatio,width:innerWidth})"},
            },
        )["result"]["result"]
        assert zoom["ratio"] == 2, zoom
        report["checks"]["native_keyboard_zoom_200"] = zoom
        observed_zoom = call("desktop.observe", {"target": browser_window})
        (root / "native-zoom.png").write_bytes(base64.b64decode(observed_zoom["screenshot"]["base64"]))
        call("browser.close", {"target": page})
        page = None

        stopped = call("control.stop", {"scope": terminal["id"]})
        try:
            native(terminal, "keys", {"keys": "Shift_L"})
            raise AssertionError("Stopped target accepted input")
        except urllib.error.HTTPError as error:
            rejected = json.load(error)["error"]
            assert rejected["code"] == "stopped", rejected
        report["checks"]["stop_rejects_input"] = True
        process.terminate()
        process.wait(timeout=10)
        process = None
        launch()
        assert call("control.status", {"scope": terminal["id"]})["stopped"]
        assert window("Reach package terminal")["window_id"] == terminal["window_id"]
        report["checks"]["stop_and_desktop_survive_helper_restart"] = True
        call("control.resume", {"scope": terminal["id"], "generation": stopped["generation"]})
        native(terminal, "keys", {"keys": "Shift_L"})
        report["checks"]["scoped_resume"] = True
        report["passed"] = True
    except urllib.error.HTTPError as error:
        report["error"] = json.load(error)
        print(json.dumps(report["error"]))
        raise
    finally:
        if process and process.poll() is None:
            if page:
                try:
                    call("browser.close", {"target": page})
                except Exception:
                    pass
            if desktop:
                try:
                    report["cleanup"] = call("environment.close", {"name": "package-proof"})["result"]
                except Exception as error:
                    report["cleanup_error"] = str(error)
            process.terminate()
            process.wait(timeout=10)
        log.close()
        report["duration_seconds"] = round(time.time() - started, 3)
        (root / "report.json").write_text(json.dumps(report, indent=2))
        print(
            json.dumps(
                {
                    "passed": report.get("passed", False),
                    "checks": report["checks"],
                    "duration_seconds": report["duration_seconds"],
                    "report": str(root / "report.json"),
                }
            )
        )


if __name__ == "__main__":
    main()
