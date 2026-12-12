"""Let a built package update itself, without importing Amplifier Reach from the checkout.

A real helper from a copy of the built folder first reads the project's real release address, as
every installation does. It is then started again as if it were an older version. A local web
server stands in for the release address and offers the same build as its newest release.

First the helper is left to update by itself while the trial keeps asking it for short pieces of
work, as an assistant does. It must not begin until a minute after the last of them. Then the
helper is started as the older version once more and asked to install now, a moment after another
piece of work, as a person does with Update now. Each time the trial passes when the new helper
answers, the folders were exchanged, the state was kept, and the folder set aside is there as the
way back.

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
QUIET = 60  # the helper's quiet minute, in seconds
WORKED = 105  # for how long the trial keeps working: longer than the quiet minute and the helper's next look after it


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
        result_file = state / "updates" / "result.json"

        def outcome(after, seconds=240):
            """What the program that exchanged the folders wrote, once it is newer than ``after``."""
            until = time.monotonic() + seconds
            while time.monotonic() < until:
                try:
                    found = json.loads(result_file.read_text())
                    if found.get("at", 0) > after:
                        return found
                except (OSError, ValueError):
                    pass
                time.sleep(0.5)
            return None

        def nothing():
            """What to say when no update came: the helper's own account of it."""
            status_text = None
            try:
                status_text = call("update.status", timeout=10)
            except Exception:  # noqa: BLE001, S110 - reported as no answer
                pass
            log = state / "updates" / "update.log"
            return {"status": status_text, "log": log.read_text()[-600:] if log.exists() else None}

        def replaced(result, earlier):
            """The new helper answers with the state of the one before it, and the way back is there."""
            assert result["status"] == "installed" and (result["from"], result["to"]) == (POSED, version), result
            after = answers(60)
            assert after and after["version"] == version, after
            # The same state and the same local link: the call above used the token from before the update.
            assert after["device_id"] == earlier["device_id"] and after["helper_started"] > earlier["helper_started"], (earlier, after)
            assert call("update.status")["current"] == version  # the new helper no longer poses as an older one
            aside = installed.with_name(f"amplifier-reach.rollback-{POSED}")
            assert (aside / name).is_file() and (installed / name).is_file(), sorted(p.name for p in installed.parent.iterdir())
            assert helper.wait(timeout=30) is not None  # the helper that was replaced has ended
            assert running_from(installed) and not running_from(aside)

        # By itself, while an assistant works: short pieces of work, each over long before the helper next
        # looks. Left alone, the helper would begin after its first quiet minute, well inside this time.
        pieces, until = 0, time.monotonic() + WORKED
        while True:
            last_work = time.time()
            call("files.list", {"path": str(work)})
            pieces += 1
            now = call("update.status")
            assert not result_file.exists() and now["state"] in {"idle", "checking"}, now
            assert now["current"] == POSED and now["available"] is True, now
            if time.monotonic() >= until:
                break
            time.sleep(15)
        result = outcome(0)
        assert result, nothing()
        report["by_itself"] = {"result": result["status"], "worked_for_seconds": WORKED, "pieces_of_work": pieces,
                               "began_seconds_after_last_work": round(result["at"] - last_work, 1)}
        assert result["at"] - last_work >= QUIET - 1, report["by_itself"]
        replaced(result, first)

        # Then as a person does with Update now: the same helper as the older version once more, asked a
        # moment after a piece of work. That install does not wait for a quiet minute.
        end(running_from(work))
        until = time.monotonic() + 30
        while running_from(work) and time.monotonic() < until:
            time.sleep(0.5)
        (state / "local-connection.json").unlink(missing_ok=True)
        helper = start(environment)
        again = answers(120)
        assert again and call("update.status")["current"] == POSED, again
        call("files.list", {"path": str(work)})
        started = call("update.install")
        assert started["status"] == "installing", started
        began = time.monotonic()
        result = outcome(result["at"])
        assert result, nothing()
        report["result"] = result["status"]
        report["seconds"] = round(time.monotonic() - began, 1)
        replaced(result, again)
        report["helpers_now"] = len(running_from(installed))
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
