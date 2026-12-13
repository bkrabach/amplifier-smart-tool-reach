"""Exercise an actual Windows download with private state and an owned Edge window.

Run with an installed Amplifier Reach Python environment. The executable under test supplies
the server/backend; this script is only the HTTP client and fixture launcher.
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import hashlib
import json
import os
import struct
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.request import urlopen

from amplifier_reach.browser import installed_edge
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.transport import request
from amplifier_reach_windows.build_helpers import compile_helper


def wait_for(fn, description, timeout=20):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            value = fn()
            if value:
                return value
        except (OSError, ValueError):
            pass
        time.sleep(0.2)
    raise AssertionError("Timed out waiting for " + description)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--evidence-dir", required=True, type=Path)
    parser.add_argument("--expected-architecture", choices=["arm64", "x86_64"])
    parser.add_argument(
        "--port",
        type=int,
        default=7331,
        help="Owned local listener; TLS uses port+1. Default also tests no-argument launch.",
    )
    parser.add_argument("--wsl-host", help="Also call the native helper over this address from installed WSL")
    parser.add_argument(
        "--edge-setup",
        action="store_true",
        help="Also let the helper put its companion into this machine's own default Edge profile. "
        "For a disposable machine only: it changes that profile.",
    )
    parser.add_argument(
        "--remote-hold-seconds", type=float, default=0, help="Bounded window for a second caller's acceptance"
    )
    args = parser.parse_args()
    root = args.evidence_dir.resolve()
    root.mkdir(parents=True, exist_ok=True)
    state_dir = root / "state"
    edge_pid_path = root / "edge-pids.jsonl"
    profile = root / "dashboard-edge-profile"
    edge = installed_edge()
    assert edge, "This Windows acceptance requires installed Microsoft Edge"
    edge_path = Path(edge)
    launcher = root / "open_browser.py"
    launcher.write_text(
        "import json,subprocess,sys\n"
        + "command="
        + repr(
            [
                str(edge_path),
                "--guest",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-background-mode",
                "--user-data-dir=" + str(profile),
                "--new-window",
            ]
        )
        + "\np=subprocess.Popen(command+[sys.argv[1]])\n"
        + "with open("
        + repr(str(edge_pid_path))
        + ",'a') as f: f.write(json.dumps({'pid':p.pid})+'\\n')\n",
        encoding="utf-8",
    )
    env = dict(os.environ, REACH_STATE_DIR=str(state_dir))
    env["BROWSER"] = f'"{sys.executable}" "{launcher}" %s &'
    report = {
        "started_at": datetime.now(UTC).isoformat(),
        "binary": str(args.binary),
        "binary_sha256": hashlib.sha256(args.binary.read_bytes()).hexdigest(),
        "checks": [],
    }
    process = fixture = None
    log = None
    local = None
    target = None

    def passed(name, **detail):
        report["checks"].append({"name": name, "passed": True, **detail})
        print(name, flush=True)

    def stop_helper():
        if process and process.poll() is None:
            subprocess.run(
                ["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
                check=False,
            )
            process.wait(timeout=10)

    def launch(number):
        nonlocal process, log, local
        log = (root / f"server-{number}.log").open("w", encoding="utf-8")
        # Keep native dependency diagnostics visible without mixing them into
        # the helper's JSON startup protocol.
        with (root / f"server-{number}.stderr.log").open("w", encoding="utf-8") as diagnostics:
            command = [str(args.binary)]
            if args.port != 7331:
                command += ["serve", "--open", "--remote", "--port", str(args.port)]
            process = subprocess.Popen(command, env=env, stdout=log, stderr=diagnostics)
        wait_for(lambda: (state_dir / "local-connection.json").exists(), "local connection")
        local = json.loads((state_dir / "local-connection.json").read_text())
        wait_for(lambda: request(local["url"], "/health"), "binary health")
        return json.loads((root / f"server-{number}.log").read_text().splitlines()[0])

    def call(method, params=None, request_id=None):
        return request(
            local["url"],
            "/call",
            {"method": method, "params": params or {}, "request_id": request_id},
            token=local["token"],
        )

    def text():
        return json.loads((root / "fixture-state.json").read_text(encoding="utf-8-sig"))["text"]

    def set_value(value, **extra):
        return call(
            "desktop.action",
            {
                "target": target,
                "action": "ui.set_value",
                "params": {"selector": {"automation_id": "ReachValue"}, "value": value},
                **extra,
            },
        )

    from prepare_ci_desktop import dismiss_reach_firewall_prompt, setup_dialog_snapshot

    try:
        setup_before = setup_dialog_snapshot()
        report["setup_before_launch"] = setup_before
        receipt = launch(1)
        report["system"] = call("system.info")
        image = args.binary.read_bytes()
        pe_offset = struct.unpack_from("<I", image, 0x3C)[0]
        assert image[:2] == b"MZ" and image[pe_offset : pe_offset + 4] == b"PE\0\0"
        machine = struct.unpack_from("<H", image, pe_offset + 4)[0]
        report["pe_architecture"] = {0xAA64: "arm64", 0x8664: "x86_64"}[machine]
        if args.expected_architecture:
            assert report["pe_architecture"] == args.expected_architecture
            assert report["system"]["build"]["architecture"] == args.expected_architecture
        with urlopen(local["url"] + "/", timeout=5) as response:
            assert b"Amplifier Reach" in response.read()
        wait_for(lambda: edge_pid_path.exists(), "no-argument browser launch")
        dashboard = wait_for(
            lambda: next(
                (t for t in call("desktop.targets") if "Amplifier Reach · This device" in t["title"]), None
            ),
            "visible dashboard window",
        )
        report["dashboard_target"] = dashboard
        passed("executable starts dashboard and opens dedicated Edge guest", no_arguments=args.port == 7331)
        connection = call("system.connection")
        remote_url = f"https://127.0.0.1:{args.port + 1}"
        remote = request(
            remote_url,
            "/pair",
            {"code": receipt["pairing_code"], "name": "Binary acceptance"},
            fingerprint=connection["fingerprint"],
        )
        remote_info = request(
            remote_url,
            "/call",
            {"method": "system.info"},
            token=remote["token"],
            fingerprint=connection["fingerprint"],
        )
        assert remote_info["device_id"] == report["system"]["device_id"]
        passed("TLS listener pairs and performs authenticated call with pinned identity")
        # A program started through the packaged helper takes its DLLs from where Windows
        # looks for them, not first from the helper's bundled folder.
        report_folder = (
            "import ctypes; folder = ctypes.create_unicode_buffer(32768); "
            "ctypes.windll.kernel32.GetDllDirectoryW(32768, folder); print(len(folder.value))"
        )
        started = call(
            "process.run", {"argv": [getattr(sys, "_base_executable", sys.executable), "-c", report_folder]}
        )
        started = started.get("result", started)
        assert started["stdout"].strip() == "0", started
        passed("started programs do not get the bundled DLL folder")
        capabilities = call("system.capabilities")
        report["capabilities"] = capabilities
        passed("packaged native and browser capabilities load")
        opened = call(
            "browser.open",
            {
                "url": "data:text/html,<title>Amplifier Reach packaged browser fixture</title><h1>Packaged browser works</h1>",
                "headless": True,
            },
        )["result"]["target"]
        try:
            assert opened["browser_selection"]["name"] == "Microsoft Edge"
            assert not opened["browser_selection"]["fallback"]
            report["browser_selection"] = opened["browser_selection"]
            browser_observation = call("browser.observe", {"target": opened})
            assert browser_observation["screenshot"]["base64"]
            assert "Packaged browser works" in json.dumps(browser_observation)
            passed("packaged Playwright driver opens and observes isolated headless Edge")
        finally:
            call("browser.close", {"target": opened})
        fixture_exe = compile_helper(Path(__file__).with_name("fixture.cs"), root / "fixture.exe", gui=True)
        fixture = subprocess.Popen([str(fixture_exe), str(root / "fixture-state.json")])
        listed = {}

        def fixture_window():
            if fixture.poll() is not None:
                raise AssertionError(f"The fixture program ended with exit code {fixture.returncode} before its window")
            windows = call("desktop.targets")
            listed["windows"] = len(windows)
            return next((t for t in windows if t["pid"] == fixture.pid), None)

        try:
            # A new program's first window has taken more than twenty seconds on a slow runner.
            target = wait_for(fixture_window, "binary native fixture target", timeout=90)
        except AssertionError as error:
            raise AssertionError(f"{error}; the helper last listed {listed.get('windows')} windows") from None
        # A window that has just appeared may not answer accessibility requests yet. Observe until
        # it does, and keep what the first observations said.
        early = []

        def accessible():
            seen = call("desktop.observe", {"target": target})
            if not seen["accessibility"]["available"]:
                early.append({key: seen["accessibility"].get(key) for key in ("reason", "error")})
            return seen if seen["accessibility"]["available"] else None

        try:
            # One unanswered request takes ten seconds, and a slow machine has needed more than two.
            observed = wait_for(accessible, "accessibility of the new window", timeout=90)
        except AssertionError as error:
            raise AssertionError(f"{error}; its answers began with {early[:5]}") from None
        if early:
            report["accessibility_not_ready_at_first"] = early[:5]
        png = base64.b64decode(observed["screenshot"]["base64"])
        assert png.startswith(b"\x89PNG")
        (root / "binary-fixture.png").write_bytes(png)
        passed("binary bundled UIA and PNG observe actual native window")
        if args.wsl_host:
            # The owned state carries the same pairing identity across the WSL
            # boundary; no global trust or networking configuration is changed.
            remote_config = root / "wsl-connection.json"
            remote_config.write_text(
                json.dumps(
                    {
                        "url": "https://" + args.wsl_host + f":{args.port + 1}/call",
                        "token": remote["token"],
                        "target": target,
                        "certificate": (state_dir / "certificate.pem").read_text(),
                    }
                )
            )
            wsl_script = root / "wsl_check.py"
            wsl_script.write_text(
                "import base64,json,ssl,sys,urllib.request\n"
                "c=json.load(open(sys.argv[1])); ctx=ssl.create_default_context(cadata=c['certificate']); ctx.check_hostname=False\n"
                "r=urllib.request.Request(c['url'],data=json.dumps({'method':'desktop.observe','params':{'target':c['target']}}).encode(),headers={'Content-Type':'application/json','Authorization':'Bearer '+c['token']})\n"
                "with urllib.request.urlopen(r,context=ctx,timeout=15) as response: value=json.load(response)\n"
                "assert value['accessibility']['available']\n"
                "assert base64.b64decode(value['screenshot']['base64']).startswith(b'\\x89PNG')\n"
                "print(json.dumps({'passed':True,'route':'WSL -> native Windows Tailscale TLS','target_id':value['target']['id']}))\n"
            )

            def wsl_path(path):
                return "/mnt/" + path.drive[0].lower() + "/" + path.as_posix()[3:]

            probe = subprocess.run(
                ["wsl.exe", "--exec", "python3", wsl_path(wsl_script), wsl_path(remote_config)],
                capture_output=True,
                text=True,
                timeout=25,
            )
            assert probe.returncode == 0, probe.stderr
            passed(
                "WSL caller controls outer native Windows over Tailscale TLS",
                receipt=json.loads(probe.stdout),
            )
            time.sleep(max(0, min(60, args.remote_hold_seconds)))
        report["firewall_setup"] = dismiss_reach_firewall_prompt(root / "firewall-setup-1", setup_before)
        refused = []

        def first_value():
            try:
                return set_value("binary installed")
            except AmplifierReachError as error:
                if "did not allow the selected window to become foreground" not in str(error):
                    raise
                if not refused and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted":
                    # Only a disposable runner's screen is pictured; it shows what was in front.
                    try:
                        from PIL import ImageGrab

                        ImageGrab.grab().save(root / "foreground-refused.png")
                    except Exception as failure:  # the picture is evidence only and never the outcome
                        report["foreground_picture_error"] = repr(failure)[:200]
                refused.append(str(error))
                report["foreground_refused_at_first"] = {"times": len(refused), "first": refused[0]}
                # Each request may click the title bar; two clicks close together would maximize it.
                time.sleep(1)
                return None

        try:
            # A refused foreground delivers nothing, so asking again is safe. On a new desktop a
            # shell window of its own has kept the foreground through the first request.
            wait_for(first_value, "the fixture window to take the foreground", timeout=30)
        except AssertionError as error:
            raise AssertionError(f"{error}; refused {len(refused)} times, first: {refused[:1]}") from None
        wait_for(lambda: text() == "binary installed", "binary value mutation")
        passed("binary native mutation changes actual application")
        call("control.activity", {"scope": target["id"]})
        try:
            set_value("must yield", wait_seconds=0)
            raise AssertionError("Recent activity did not yield")
        except AmplifierReachError as error:
            assert error.code == "yielded", error
        # Waiting for idle cannot make a previously chosen action safe to replay.
        # The application may have changed while the person was using it.
        call("control.activity", {"scope": target["id"]})
        waiting = set_value("stale action must not be delivered", wait_seconds=5)["result"]
        assert waiting["status"] == "not_started" and waiting["code"] == "reobserve_required"
        assert waiting["effect"] == "none"
        fresh = waiting["observation"]
        assert fresh["target"]["id"] == target["id"]
        assert fresh["accessibility"]["available"]
        assert base64.b64decode(fresh["screenshot"]["base64"]).startswith(b"\x89PNG")
        field = next(n for n in fresh["accessibility"]["nodes"] if n["automation_id"] == "ReachValue")
        assert field["value"] == "binary installed"
        time.sleep(0.2)  # Allow the fixture's independent readback timer to run.
        assert text() == "binary installed", "Waiting for idle delivered the stale mutation"
        assert not call("control.status", {"scope": target["id"]})["stopped"]
        # The caller deliberately chooses a new action using the returned UIA
        # identity. There is no human approval or control.resume step here.
        call(
            "desktop.action",
            {
                "target": fresh["target"],
                "action": "ui.set_value",
                "params": {"selector": {"id": field["id"]}, "value": "chosen from fresh view"},
                "wait_seconds": 0,
            },
        )
        wait_for(lambda: text() == "chosen from fresh view", "new action from fresh observation")
        passed(
            "activity waits for idle without input; fresh observation supports a new action without approval"
        )
        # Interrupt actual input, not just an idle helper. The independent fixture
        # readback proves this sequence began before Stop and did not finish.
        set_value("")
        call(
            "desktop.action",
            {"target": target, "action": "ui.focus", "params": {"selector": {"automation_id": "ReachValue"}}},
        )
        interrupted_text = "Amplifier Reach interrupted " + "x" * 4000
        ended_early = []  # how a typing request ended when it ended before any text arrived
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            for _ in range(3):
                old_work = call("desktop.observe", {"target": target})["work"]
                active = pool.submit(
                    call,
                    "desktop.action",
                    {
                        "target": target,
                        "action": "type",
                        "params": {"text": interrupted_text},
                        "work": old_work,
                    },
                )
                began = wait_for(
                    lambda: text().startswith("Amplifier Reach interrupted ") or (active.done() and "ended"),
                    "input began before interruption",
                )
                if began is True:
                    break
                # The request ended with nothing typed. An error raises here with its own message; a
                # window that changed asks for a fresh observation, and the request is made again.
                ended_early.append(active.result()["result"].get("code") or "no code")
                report["interrupted_input_ended_early"] = ended_early
                assert ended_early[-1] == "reobserve_required", f"Typing ended before it began: {ended_early}"
            else:
                raise AssertionError(f"Typing never began: {ended_early}")
            interrupted = call("control.stop", {"scope": target["id"]})
            assert interrupted["reason"] == "human_requested"
            try:
                active.result(timeout=10)
                raise AssertionError("Interrupted input incorrectly reported success")
            except AmplifierReachError as error:
                assert error.code == "human_requested", error
                report["interrupted_input"] = error.as_dict()
        partial_text = text()
        assert partial_text and partial_text != interrupted_text
        assert not call("control.status", {"scope": target["id"]})["stopped"]
        try:
            set_value("late input must not run", work=old_work)
            raise AssertionError("Interrupted work was admitted again")
        except AmplifierReachError as error:
            assert error.code == "human_requested", error
        observed = call("desktop.observe", {"target": target})
        fresh = call(
            "control.wait_ready",
            {"target": target, "route": "desktop", "work": observed["work"], "wait_seconds": 5},
        )
        set_value("new observed work", work=fresh["work"])
        wait_for(lambda: text() == "new observed work", "fresh input without Resume")
        before_restart = call("desktop.observe", {"target": target})["work"]
        stop_helper()
        log.close()
        setup_before = setup_dialog_snapshot()
        launch(2)
        report["firewall_restart"] = dismiss_reach_firewall_prompt(root / "firewall-setup-2", setup_before)
        state = call("control.status", {"scope": target["id"]})
        assert not state["stopped"]
        assert state["generation"] == interrupted["generation"]
        try:
            set_value("pre-restart input must not run", work=before_restart)
            raise AssertionError("Earlier helper incarnation admitted old work")
        except AmplifierReachError as error:
            assert error.code == "human_requested", error
        restarted = call("desktop.observe", {"target": target})
        set_value("fresh work after restart", work=restarted["work"])
        wait_for(lambda: text() == "fresh work after restart", "new incarnation accepts fresh work")
        passed(
            "Stop cancels current input and late work; fresh observation proceeds without Resume, including after restart",
            partial_characters=len(partial_text),
            requested_characters=len(interrupted_text),
        )
        # Verify real OS keyboard zoom through the installed helper, independently
        # of Playwright's page keyboard API or a screenshot scale change.
        zoom_html = root / "binary-zoom.html"
        zoom_html.write_text(
            "<!doctype html><h1>Amplifier Reach binary native keyboard zoom</h1><p id='r'></p>"
            "<script>function show(){document.title='ReachBinaryZoom dpr='+devicePixelRatio.toFixed(3)"
            "+' width='+innerWidth;document.getElementById('r').textContent=document.title;}"
            "setInterval(show,100);show();</script>",
            encoding="utf-8",
        )
        fixture.terminate()
        fixture.wait(timeout=5)
        zoom_edge = subprocess.Popen(
            [
                str(edge_path),
                "--guest",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-background-mode",
                "--user-data-dir=" + str(root / "zoom-edge-profile"),
                "--window-size=1000,700",
                "--new-window",
                zoom_html.as_uri(),
            ]
        )
        with edge_pid_path.open("a") as stream:
            stream.write(json.dumps({"pid": zoom_edge.pid}) + "\n")
        zoom_target = wait_for(
            lambda: next(
                (t for t in call("desktop.targets") if t["title"].startswith("ReachBinaryZoom")), None
            ),
            "separate Edge zoom window",
        )

        asked_again = []  # shortcuts chosen again after the window changed

        def key(keys):
            for _ in range(5):
                result = call(
                    "desktop.action", {"target": zoom_target, "action": "key", "params": {"keys": keys}}
                )
                if result["result"].get("code") != "reobserve_required":
                    return result
                # A fresh observation invalidates the queued gesture; explicitly
                # choose this fixture shortcut again after inspecting the target.
                assert result["result"]["observation"]["target"]["id"] == zoom_target["id"]
                asked_again.append(keys)
            raise AssertionError(f"{keys} was never sent; the window kept changing: {asked_again}")

        def zoom_title():
            return next(t["title"] for t in call("desktop.targets") if t["id"] == zoom_target["id"])

        key("Ctrl+0")
        time.sleep(0.3)
        before = zoom_title()
        dpr = float(before.split("dpr=")[1].split()[0])
        samples = [before]
        try:
            for _ in range(5):
                shown = samples[-1]
                key("Ctrl+Shift+equal")
                # One step at a time: the next shortcut waits until this one shows in the page's title.
                samples.append(
                    wait_for(
                        lambda: (lambda title: title if title != shown else None)(zoom_title()),
                        "one more zoom step in the page",
                    )
                )
            after = wait_for(
                lambda: (
                    zoom_title()
                    if abs(float(zoom_title().split("dpr=")[1].split()[0]) / dpr - 2) < 0.01
                    else None
                ),
                "real binary 200% zoom",
            )
        except AssertionError:
            report["zoom_evidence"] = {"samples": samples, "asked_again": asked_again}
            raise
        zoom = call("desktop.observe", {"target": zoom_target})
        png = base64.b64decode(zoom["screenshot"]["base64"])
        (root / "binary-edge-200.png").write_bytes(png)
        passed(
            "installed binary drives real Edge keyboard zoom to 200%",
            before=before,
            after=after,
            samples=samples,
            asked_again=asked_again,
        )
        key("Ctrl+0")
        if args.edge_setup:
            # Edge as a person has it: its own default profile, already running, and never set up.
            subprocess.run(
                ["reg.exe", "add", r"HKLM\SOFTWARE\Policies\Microsoft\Edge", "/v", "HideFirstRunExperience",
                 "/t", "REG_DWORD", "/d", "1", "/f"],
                capture_output=True,
                check=False,
            )
            own_edge = subprocess.Popen(
                [str(edge_path), "--no-first-run", "--no-default-browser-check", "--new-window", "about:blank"]
            )
            with edge_pid_path.open("a") as stream:
                stream.write(json.dumps({"pid": own_edge.pid}) + "\n")
            listed = wait_for(
                lambda: [p for p in call("browser.profiles") if p.get("status") == "discovered"],
                "Edge's own profile in the profile list",
                timeout=90,
            )
            directory = listed[0]["profile_directory"]
            began = time.monotonic()
            setup = call("browser.extension.load", {"profile_directory": directory})["result"]
            report["edge_setup"] = {
                **{key: value for key, value in setup.items() if key != "extension_directory"},
                "seconds": round(time.monotonic() - began, 1),
                "profiles_listed": len(listed),
            }
            if setup["status"] != "connected":
                # What Edge showed, so that the recognition can be corrected from this one run.
                shown = []
                for number, window in enumerate(
                    t for t in call("desktop.targets") if str(t.get("app", "")).lower() == "msedge.exe"
                ):
                    seen = call("desktop.observe", {"target": window})
                    (root / f"edge-setup-{number}.png").write_bytes(base64.b64decode(seen["screenshot"]["base64"]))
                    shown.append(
                        {
                            "title": window.get("title"),
                            "truncated": seen["accessibility"].get("truncated"),
                            "controls": [
                                [n.get("depth"), str(n.get("control_type"))[12:], n.get("automation_id"),
                                 str(n.get("name"))[:40], [str(x)[:6] for x in n.get("patterns") or []]]
                                for n in seen["accessibility"].get("nodes", [])
                            ],
                        }
                    )
                report["edge_setup"]["windows"] = shown
                raise AssertionError(f"Edge setup did not finish: {setup['reason']}: {setup['message']}")
            rows = call("browser.profiles")
            connected = [p for p in rows if p.get("connected")]
            assert len(connected) == 1, rows
            assert connected[0]["edge_profile"]["profile_directory"] == directory, connected
            assert [p["companion"]["connected"] for p in rows if p.get("companion")] == [True], rows
            assert setup["window_closed"], setup
            passed(
                "installed binary puts its companion into Edge's own profile and that profile connects",
                profile_directory=directory,
                seconds=report["edge_setup"]["seconds"],
            )
        report["passed"] = True
    except Exception as error:
        report["passed"] = False
        report["error"] = repr(error)
        raise
    finally:
        stop_helper()
        if log:
            log.close()
        if fixture and fixture.poll() is None:
            fixture.terminate()
            fixture.wait(timeout=5)
        if edge_pid_path.exists():
            for line in edge_pid_path.read_text().splitlines():
                subprocess.run(
                    ["taskkill.exe", "/PID", str(json.loads(line)["pid"]), "/T", "/F"],
                    capture_output=True,
                    check=False,
                )
        report["finished_at"] = datetime.now(UTC).isoformat()
        (root / "binary-result.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
