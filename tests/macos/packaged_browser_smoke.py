"""Run the bundled CLI and private headless Edge without desktop grants.

The dedicated profile never opens a visible window or borrows a personal profile.
This verifies a browser-protocol route, not native keyboard or OS permissions.
"""

import argparse
import json
import socket
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path


def run(args):
    report = {"started": time.time(), "route": "bundled CLI -> private headless Edge", "checks": []}
    target = None
    server = None
    with socket.socket() as connection:
        if connection.connect_ex(("127.0.0.1", args.port)) == 0:
            raise RuntimeError("The test port is already used; no existing service was changed")
    args.state.mkdir(parents=True, exist_ok=True, mode=0o700)

    def call(method, params=None):
        result = subprocess.run(
            [
                str(args.runner),
                "--state-dir",
                str(args.state),
                "call",
                method,
                "--params",
                json.dumps(params or {}),
            ],
            capture_output=True,
            text=True,
            timeout=90,
        )
        if result.returncode:
            raise RuntimeError(result.stderr[:2000])
        return json.loads(result.stdout)

    def record(name, evidence):
        report["checks"].append({"name": name, "passed": True, "evidence": evidence})

    try:
        with (args.state / "test-server.log").open("wb") as log:
            server = subprocess.Popen(
                [
                    str(args.runner),
                    "--state-dir",
                    str(args.state),
                    "serve",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(args.port),
                ],
                stdout=log,
                stderr=log,
            )
        deadline = time.monotonic() + 30
        while True:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{args.port}/health", timeout=1) as response:
                    health = json.load(response)
                if health["name"] == "Amplifier Reach":
                    break
            except (OSError, ValueError):
                pass
            if time.monotonic() > deadline:
                raise RuntimeError("Bundled test server did not start")
            time.sleep(0.2)
        if args.expected_revision:
            assert (
                health["build"]["source_revision"] == args.expected_revision
                and health["build"]["source_dirty"] is False
            )
        record("bundled_cli_server", health)
        html = "<title>Amplifier Reach isolated browser check</title><input id='entry'><button id='copy' onclick='document.querySelector(\"#result\").textContent=document.querySelector(\"#entry\").value'>Copy</button><p id='result'></p>"
        opened = call(
            "browser.open",
            {"url": "data:text/html," + urllib.parse.quote(html), "channel": "msedge", "headless": True},
        )
        target = opened["result"]["target"]
        record("dedicated_headless_edge", {"target": target, "route": opened["result"]["route"]})
        call(
            "browser.action",
            {
                "target": target,
                "action": "type",
                "params": {"selector": "#entry", "text": "Amplifier Reach packaged browser ✓"},
            },
        )
        call("browser.action", {"target": target, "action": "click", "params": {"selector": "#copy"}})
        value = call(
            "browser.action",
            {
                "target": target,
                "action": "eval",
                "params": {"expression": "document.querySelector('#result').textContent"},
            },
        )["result"]["result"]
        assert value == "Amplifier Reach packaged browser ✓", value
        record("dom_type_click_and_readback", {"value": value, "native_input": False})
        captured = call("browser.action", {"target": target, "action": "screenshot", "params": {}})["result"][
            "result"
        ]
        assert captured.get("base64"), captured
        record("browser_capture", {k: v for k, v in captured.items() if k != "base64"})
        call("browser.close", {"target": target})
        target = None
        report["passed"] = True
    except BaseException as error:
        report.update(passed=False, error=str(error))
        raise
    finally:
        if target:
            try:
                call("browser.close", {"target": target})
            except Exception:
                pass
        if server is not None and server.poll() is None:
            server.terminate()
            try:
                server.wait(timeout=15)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
        report["finished"] = time.time()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("runner", "state", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--port", type=int, default=17331)
    parser.add_argument("--expected-revision")
    run(parser.parse_args())
