"""Let a built package update itself, without importing Amplifier Reach from the checkout.

A real helper from a copy of the built folder first reads the project's real release address, as
every installation does. It is then started again as if it were an older version. A local web
server stands in for the release address and offers the same build as its newest release. The
helper is asked to install it. The trial passes when the new helper answers, the folders were
exchanged, the state was kept, and the folder set aside is there as the way back.

usage: update_trial.py DIST_FOLDER [--evidence FILE]
On macOS the built folder is not an application, which is what an update replaces there, so after
reading the real release address the trial only checks that the helper says it cannot replace itself.
"""

import argparse
import hashlib
import http.server
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from urllib.request import Request, urlopen

POSED = "0.0.1"


def package_name(build):
    arm = build["architecture"].lower() in {"arm64", "aarch64"}
    if build["platform"] == "Linux":
        return f"amplifier-reach-linux-{'aarch64' if arm else 'x86_64'}.tar.gz"
    return f"amplifier-reach-windows-{'arm64' if arm else 'x86_64'}.zip"


def pack(folder, archive):
    if archive.name.endswith(".tar.gz"):
        with tarfile.open(archive, "w:gz", compresslevel=1) as bundle:
            bundle.add(folder, arcname="amplifier-reach")
        return
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as bundle:
        for item in sorted(folder.rglob("*")):
            if item.is_file():
                bundle.write(item, "amplifier-reach/" + item.relative_to(folder).as_posix())


def running_from(folder):
    """The processes whose program lives in this folder: what the trial must not leave behind."""
    root = str(folder)
    if os.name == "nt":
        script = ("Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and "
                  "$_.ExecutablePath.StartsWith($env:TRIAL_FOLDER + '\\', [StringComparison]::OrdinalIgnoreCase) } "
                  "| ForEach-Object { $_.ProcessId }")
        done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                              capture_output=True, text=True, env={**os.environ, "TRIAL_FOLDER": root}, check=False)
        return [int(word) for word in done.stdout.split() if word.isdigit()]
    found = []
    if sys.platform == "darwin":
        done = subprocess.run(["/bin/ps", "-axo", "pid=,comm="], capture_output=True, text=True, check=False)
        for line in done.stdout.splitlines():
            pid, _, program = line.strip().partition(" ")
            if pid.isdigit() and program.strip().startswith(root + "/"):
                found.append(int(pid))
        return found
    for entry in Path("/proc").iterdir() if Path("/proc").is_dir() else []:
        if entry.name.isdigit():
            try:
                if os.readlink(entry / "exe").startswith(root + "/"):
                    found.append(int(entry.name))
            except OSError:
                continue
    return found


def end(pids):
    for pid in pids:
        if os.name == "nt":
            subprocess.run(["taskkill.exe", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
        else:
            try:
                os.kill(pid, 15)
            except OSError:
                pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("dist", type=Path)
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    dist = args.dist.resolve()
    name = "amplifier-reach.exe" if os.name == "nt" else "amplifier-reach"
    build = json.loads((dist / "_internal/amplifier_reach/build-info.json").read_text())
    version = subprocess.run([str(dist / name), "--version"], capture_output=True, text=True, check=True).stdout.split()[-1]
    work = Path(tempfile.mkdtemp(prefix="reach-update-trial-")).resolve()
    installed, state, site = work / "apps" / "amplifier-reach", work / "state", work / "site"
    shutil.copytree(dist, installed, symlinks=True)
    state.mkdir(mode=0o700)
    report = {"version": version, "platform": build["platform"], "architecture": build["architecture"]}
    helper = server = None

    def call(method, params=None, timeout=60):
        link = json.loads((state / "local-connection.json").read_text())
        request = Request(link["url"] + "/call", data=json.dumps({"method": method, "params": params or {}}).encode(),
                          headers={"Authorization": "Bearer " + link["token"], "Content-Type": "application/json"})
        with urlopen(request, timeout=timeout) as response:  # noqa: S310 - this trial's own helper on loopback
            return json.load(response)

    def answers(seconds):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            try:
                return call("system.info", timeout=10)
            except Exception:  # noqa: BLE001 - not up yet, or between the two helpers
                time.sleep(0.5)
        return None

    try:
        environment = {**os.environ, "AMPLIFIER_REACH_UPDATE_AS": POSED}
        if build["platform"] in {"Linux", "Windows"}:
            archive = site / "download" / f"v{version}" / package_name(build)
            archive.parent.mkdir(parents=True)
            (site / "latest" / "download").mkdir(parents=True)
            pack(dist, archive)
            sums = f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {archive.name}\n" \
                   f"{'0' * 64}  amplifier_smart_tool_reach-{version}-py3-none-any.whl\n"
            (site / "latest" / "download" / "SHA256SUMS.txt").write_text(sums)
            class Quiet(http.server.SimpleHTTPRequestHandler):
                def __init__(self, *arguments, **named):
                    super().__init__(*arguments, directory=str(site), **named)

                def log_message(self, *arguments):
                    pass

            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            environment["AMPLIFIER_REACH_RELEASES"] = f"http://127.0.0.1:{server.server_port}"
        def start(with_environment):
            with open(work / "helper.log", "ab") as log:
                return subprocess.Popen([str(installed / name), "--state-dir", str(state), "serve", "--port", "0"],
                                        stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=with_environment,
                                        cwd=str(work), start_new_session=os.name != "nt")

        # First, as any installation runs: the packaged helper reads the project's real release address.
        # This is where a packaged Python without usable certificates shows.
        helper = start({k: v for k, v in os.environ.items() if not k.startswith("AMPLIFIER_REACH_")})
        assert answers(120), "The packaged helper did not answer."
        real = call("update.check")
        report["release_address"] = {"latest": real.get("latest"), "problem": real.get("problem")}
        assert real.get("problem") is None and real.get("source") is None, real
        assert real.get("latest") and all(part.isdigit() for part in real["latest"].split(".")), real
        end(running_from(work))
        if helper.poll() is None:
            helper.terminate()
        try:
            helper.wait(timeout=30)
        except subprocess.TimeoutExpired:
            helper.kill()
            helper.wait(timeout=30)
        (state / "local-connection.json").unlink(missing_ok=True)  # written anew by the next start
        # Then the same helper as if it were an older version, with the stand-in for the release address.
        helper = start(environment)
        first = answers(120)
        assert first, "The packaged helper did not answer."
        before = call("update.status")
        report["before"] = {key: before[key] for key in ("current", "can_install", "why_not", "automatic", "interval_minutes")}
        assert before["current"] == POSED and before["automatic"] is True and before["interval_minutes"] == 60, before
        if build["platform"] not in {"Linux", "Windows"}:
            assert before["can_install"] is False and before["why_not"], before
            report["result"] = "not offered here: " + before["why_not"]
            return
        assert before["can_install"] is True, before
        started = call("update.install")
        assert started["status"] == "installing", started
        began = time.monotonic()
        result = None
        while time.monotonic() - began < 240:
            try:
                result = json.loads((state / "updates" / "result.json").read_text())
                break
            except (OSError, ValueError):
                time.sleep(0.5)
        status_text = None
        try:
            status_text = call("update.status", timeout=10)
        except Exception:  # noqa: BLE001, S110 - reported below as no answer
            pass
        assert result, {"no result after": round(time.monotonic() - began), "status": status_text,
                        "log": (state / "updates" / "update.log").read_text()[-600:] if (state / "updates" / "update.log").exists() else None}
        report["result"] = result["status"]
        report["seconds"] = round(time.monotonic() - began, 1)
        assert result["status"] == "installed" and (result["from"], result["to"]) == (POSED, version), result
        after = answers(60)
        assert after and after["version"] == version, after
        # The same state and the same local link: the call above used the token from before the update.
        assert after["device_id"] == first["device_id"] and after["helper_started"] > first["helper_started"], (first, after)
        assert call("update.status")["current"] == version  # the new helper no longer poses as an older one
        aside = installed.with_name(f"amplifier-reach.rollback-{POSED}")
        assert (aside / name).is_file() and (installed / name).is_file(), sorted(p.name for p in installed.parent.iterdir())
        assert helper.wait(timeout=30) is not None  # the helper that was replaced has ended
        report["helpers_now"] = len(running_from(installed))
        assert report["helpers_now"] >= 1 and not running_from(aside)
    finally:
        end(running_from(work))
        if helper is not None and helper.poll() is None:
            helper.kill()
        if server is not None:
            server.shutdown()
            server.server_close()
        for attempt in range(60):
            try:
                shutil.rmtree(work)
                break
            except OSError:
                if attempt == 59:
                    raise
                time.sleep(0.5)
        print(json.dumps(report))
        if args.evidence:
            args.evidence.parent.mkdir(parents=True, exist_ok=True)
            args.evidence.write_text(json.dumps(report, indent=2))


if __name__ == "__main__":
    sys.exit(main())
