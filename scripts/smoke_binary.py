"""Check an actual installed folder without importing Reach from the checkout."""

import argparse
import errno
import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def remove_fixture(state: Path):
    # Chromium-family children can release, delete, or finish writing profile
    # files shortly after shutdown. Retry only these observed teardown races,
    # and require the whole owned fixture directory to be removed.
    for attempt in range(50):
        try:
            shutil.rmtree(state)
            return
        except FileNotFoundError:
            if not state.exists():
                return
            if attempt == 49:
                raise
        except OSError as error:
            if attempt == 49 or not (
                error.errno == errno.ENOTEMPTY
                or (os.name == "nt" and isinstance(error, PermissionError))
            ):
                raise
        time.sleep(0.1)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("--revision")
    args = parser.parse_args()
    binary = args.binary.resolve()
    process = None

    def stop():
        if process is None:
            return
        if os.name == "nt":
            if process.poll() is None:
                # Windows terminate() kills only the helper. Its owned browser
                # and driver may otherwise retain this test's profile handles.
                subprocess.run(
                    ["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                    capture_output=True,
                    check=False,
                )
            process.wait(timeout=15)
        else:
            # start() gives this fixture its own process group, including any
            # browser children. Never match or terminate another host process.
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                pass
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=15)

    with tempfile.TemporaryDirectory(prefix="reach-installed-smoke-") as directory:
        state = Path(directory)

        def start():
            nonlocal process
            process = subprocess.Popen(
                [str(binary), "--state-dir", str(state), "serve", "--port", "0"],
                stdout=subprocess.PIPE,
                text=True,
                start_new_session=os.name != "nt",
            )
            startup = json.loads(process.stdout.readline())
            assert startup["listening"].startswith("http://127.0.0.1:")
            return json.loads((state / "local-connection.json").read_text())

        def call(method, params=None):
            data = json.dumps({"method": method, "params": params or {}}).encode()
            request = Request(
                connection["url"] + "/call",
                data,
                {"Content-Type": "application/json", "Authorization": "Bearer " + connection["token"]},
            )
            try:
                with urlopen(request, timeout=30) as response:
                    return json.load(response)
            except HTTPError as error:
                return json.load(error)

        try:
            connection = start()
            info = call("system.info")
            if args.revision:
                assert info["build"]["source_revision"] == args.revision
                assert info["build"]["source_dirty"] is False
            page = call("browser.open")["result"]["target"]
            call(
                "browser.action",
                {
                    "target": page,
                    "action": "eval",
                    "params": {
                        "expression": "() => {document.body.innerHTML='<input id=name><button>Save</button>';document.querySelector('button').onclick=()=>{document.title=document.querySelector('#name').value;};}"
                    },
                },
            )
            call(
                "browser.action",
                {
                    "target": page,
                    "action": "type",
                    "params": {"selector": "#name", "text": "Reach installed"},
                },
            )
            call("browser.action", {"target": page, "action": "click", "params": {"selector": "button"}})
            observed = call("browser.observe", {"target": page})
            assert observed["title"] == "Reach installed"
            assert observed["screenshot"]["base64"]
            call("browser.close", {"target": page})
            call("control.stop")
            stop()
            connection = start()
            assert call("system.info")["device_id"] == info["device_id"]
            stopped = call("control.status")
            assert stopped["stopped"]
            assert call("browser.open")["error"]["code"] == "stopped"
            call("control.resume", {"generation": stopped["generation"]})
            page = call("browser.open")["result"]["target"]
            call("browser.close", {"target": page})
            report = {
                "passed": True,
                "info": info,
                "checks": [
                    "bundled_browser_launch",
                    "observed_form_effect",
                    "screenshot",
                    "device_identity_after_restart",
                    "durable_stop",
                    "stop_rejects_input",
                    "explicit_resume",
                ],
            }
        finally:
            stop()
            remove_fixture(state)
    print(json.dumps(report))


if __name__ == "__main__":
    main()
