"""Check an actual installed folder without importing Reach from the checkout."""

import argparse
import json
import subprocess
import tempfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("--revision")
    args = parser.parse_args()
    binary = args.binary.resolve()
    process = None
    with tempfile.TemporaryDirectory(prefix="reach-installed-smoke-") as directory:
        state = Path(directory)

        def start():
            nonlocal process
            process = subprocess.Popen(
                [str(binary), "--state-dir", str(state), "serve", "--port", "0"],
                stdout=subprocess.PIPE,
                text=True,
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
            process.terminate()
            process.wait(timeout=15)
            connection = start()
            assert call("system.info")["device_id"] == info["device_id"]
            stopped = call("control.status")
            assert stopped["stopped"]
            assert call("browser.open")["error"]["code"] == "stopped"
            call("control.resume", {"generation": stopped["generation"]})
            page = call("browser.open")["result"]["target"]
            call("browser.close", {"target": page})
            print(
                json.dumps(
                    {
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
                )
            )
        finally:
            if process is not None and process.poll() is None:
                process.terminate()
                process.wait(timeout=15)


if __name__ == "__main__":
    main()
