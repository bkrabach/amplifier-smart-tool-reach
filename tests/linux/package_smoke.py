"""Run with system Python: bundled Amplifier Reach needs no installed Python dependencies.

python3 tests/linux/package_smoke.py /absolute/path/reach /owned/output/directory
Uses only new synthetic state, a private X desktop and a separate browser profile.
"""

import base64
import hashlib
import json
import os
import platform
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


def main():
    executable = Path(sys.argv[1]).resolve()
    root = Path(sys.argv[2]).resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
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
            # A service or an agent often starts the helper without a UTF-8 locale.
            env={**os.environ, "LC_ALL": "C"},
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

    def post(path, body, linked=None):
        linked = linked or connection
        request = urllib.request.Request(
            linked["url"] + path,
            json.dumps(body).encode(),
            {"Content-Type": "application/json", "Authorization": "Bearer " + linked["token"]},
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.load(response)

    def call(method, params=None, linked=None):
        return post("/call", {"method": method, "params": params or {}}, linked)

    def native(target, action, params):
        fresh = call("desktop.observe", {"target": target})
        for _ in range(3):
            value = call(
                "desktop.action",
                {"target": target, "action": action, "params": params, "work": fresh["work"]},
            )
            if value["result"].get("status") != "not_started":
                return value
            view = value["result"]
            assert view["effect"] == "none" and view["observation"]["target"]["id"] == target["id"]
            fresh = {**view["observation"], "work": view["work"]}
        raise AssertionError("Owned target did not become idle; no uncertain action was replayed")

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
    narrow = None
    try:
        launch()
        report["info"] = call("system.info")
        report["capabilities"] = call("system.capabilities")
        code = post("/pairing", {"access_mode": "browser-only"})["code"]
        narrow = {
            **post("/pair", {"code": code, "name": "Owned browser-only package check"}),
            "url": connection["url"],
        }
        assert call("system.info", linked=narrow)["access_mode"] == "browser-only"
        for method, params in [
            ("desktop.targets", {}),
            ("process.run", {"argv": ["/bin/true"]}),
            ("browser.open", {"executable_path": sys.executable}),
        ]:
            try:
                call(method, params, linked=narrow)
                raise AssertionError("Browser-only accepted " + method)
            except urllib.error.HTTPError as error:
                assert json.load(error)["error"]["code"] == "access_denied"
        report["checks"]["browser_only_scope"] = True
        # A program started through the packaged helper looks for its libraries where the
        # system keeps them, not in the helper's bundled folder.
        started = call("process.run", {"argv": ["/bin/sh", "-c", "printf %s \"${LD_LIBRARY_PATH-unset}\""]})
        started = started.get("result", started)
        assert started["stdout"] == "unset", started
        report["checks"]["started_programs_do_not_get_the_bundled_library_folder"] = True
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
                    "Amplifier Reach package terminal",
                    "-e",
                    "/bin/sh",
                ]
            },
        )
        terminal = window("Amplifier Reach package terminal")
        proof = root / "typed-proof.txt"
        expected = "Amplifier Reach package typed this"
        command = {"text": f"printf %s {shlex.quote(expected)} > {shlex.quote(str(proof))}"}
        typed = native(terminal, "type", command)["result"]
        if typed.get("status") == "not_started":
            # A newly started input monitor can initially wait for idle. Consume
            # the fresh view and select our still-empty owned terminal again;
            # this is a new action, not a replay of an uncertain dispatch.
            assert typed["code"] == "reobserve_required" and typed["effect"] == "none"
            fresh = typed["observation"]
            assert fresh["target"]["id"] == terminal["id"]
            assert base64.b64decode(fresh["screenshot"]["base64"]).startswith(b"\x89PNG")
            current = window("Amplifier Reach package terminal")
            assert current["window_id"] == terminal["window_id"]
            assert not proof.exists()
            typed = native(current, "type", command)["result"]
            report["checks"]["initial_idle_refresh"] = True
        assert typed.get("status") != "not_started", typed
        native(terminal, "keys", {"keys": "Return"})
        until = time.monotonic() + 4
        while not proof.exists() and time.monotonic() < until:
            time.sleep(0.05)
        assert proof.read_text() == expected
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
                "url": "data:text/html,<title>Amplifier Reach package zoom</title><h1>Native keyboard zoom</h1><p>200 percent proof</p><input id=typed>",
                "headless": False,
                "display": desktop["display"],
                "xauthority": desktop["xauthority"],
                "viewport": {"width": 800, "height": 500},
            },
        )["result"]["target"]
        browser_window = window("Amplifier Reach package zoom")

        def typed():
            return call(
                "browser.action",
                {
                    "target": page,
                    "action": "eval",
                    "params": {
                        "expression": "({value:document.getElementById('typed').value,active:document.activeElement.id,focused:document.hasFocus()})"
                    },
                },
            )["result"]["result"]

        def until_typed(expected):
            until = time.monotonic() + 4
            while typed() != {"value": expected, "active": "typed", "focused": True}:
                assert time.monotonic() < until, typed()
                time.sleep(0.05)

        # Text outside the keymap must arrive exactly, also from a helper started in a C locale.
        # A new browser can still hold the keyboard in its own chrome, so give it to the field first.
        native(browser_window, "focus", {})
        call("browser.action", {"target": page, "action": "click", "params": {"selector": "#typed"}})
        until_typed("")
        outside = "Nätive ✓ 日本 😀"
        native(browser_window, "type", {"text": outside})
        until_typed(outside)
        report["checks"]["native_typing_outside_keymap_in_c_locale"] = True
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

        previous = call("desktop.observe", {"target": terminal})["work"]
        stopped = call("control.stop", {"scope": terminal["id"]})
        assert stopped["reason"] == "human_requested" and not stopped["stopped"]
        try:
            call(
                "desktop.action",
                {"target": terminal, "action": "keys", "params": {"keys": "Shift_L"}, "work": previous},
            )
            raise AssertionError("Interrupted operation accepted late input")
        except urllib.error.HTTPError as error:
            rejected = json.load(error)["error"]
            assert rejected["code"] == "human_requested", rejected
        report["checks"]["interrupt_rejects_late_work"] = True
        native(terminal, "keys", {"keys": "Shift_L"})
        before_restart = call("desktop.observe", {"target": terminal})["work"]
        report["checks"]["fresh_work_without_resume"] = True
        process.terminate()
        process.wait(timeout=10)
        process = None
        launch()
        assert not call("control.status", {"scope": terminal["id"]})["stopped"]
        assert window("Amplifier Reach package terminal")["window_id"] == terminal["window_id"]
        try:
            call(
                "desktop.action",
                {"target": terminal, "action": "keys", "params": {"keys": "Shift_L"}, "work": before_restart},
            )
            raise AssertionError("Prior helper work reference survived restart")
        except urllib.error.HTTPError as error:
            assert json.load(error)["error"]["code"] == "human_requested"
        report["checks"]["desktop_retained_old_work_invalidated_on_restart"] = True
        native(terminal, "keys", {"keys": "Shift_L"})
        report["checks"]["fresh_work_after_restart"] = True
        report["passed"] = True
    except urllib.error.HTTPError as error:
        report["error"] = json.load(error)
        print(json.dumps(report["error"]))
        raise
    finally:
        if process and process.poll() is None:
            if narrow:
                try:
                    report["narrow_link_cleanup"] = call("links.revoke", {"link_id": narrow["link_id"]})
                except Exception as error:
                    report["link_cleanup_error"] = str(error)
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
