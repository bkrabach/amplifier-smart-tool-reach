"""Verify actual native Cmd shortcuts produce 200% zoom in an owned Edge window.

The page only observes devicePixelRatio. It never sets CSS or browser zoom.
"""

import argparse
import json
import re
import subprocess
import time
from pathlib import Path

from reach_macos import MacOSBackend


def run(root: Path, output: Path):
    root.mkdir(parents=True, exist_ok=True)
    page = root / "native-zoom.html"
    page.write_text("""<!doctype html><meta charset="utf-8"><title>Reach Edge Native Zoom</title>
<h1>Reach dedicated keyboard zoom test</h1><p id="ratio"></p>
<script>function read(){document.title='Reach Edge Native Zoom ratio='+devicePixelRatio.toFixed(3);document.querySelector('#ratio').textContent='Observed pixel ratio: '+devicePixelRatio.toFixed(3)};addEventListener('resize',read);setInterval(read,100);read();</script>""")
    executable = Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")
    process = subprocess.Popen(
        [
            str(executable),
            "--user-data-dir=" + str(root / "profile"),
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-sync",
            "--new-window",
            page.as_uri(),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    backend = MacOSBackend()
    report = {"test": "native Edge keyboard zoom", "started": time.time(), "CSS_or_protocol_zoom_used": False}
    target = None
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            candidates = [
                t
                for t in backend.targets()
                if t["title"].startswith("Reach Edge Native Zoom ratio=") and t["pid"] == process.pid
            ]
            if len(candidates) == 1:
                target = candidates[0]
                break
            time.sleep(0.2)
        if target is None:
            raise RuntimeError("Dedicated Edge window did not appear")

        def key(chord):
            deadline = time.monotonic() + 90
            while backend.activity(target)["desktop_idle_seconds"] < 1.5:
                if time.monotonic() > deadline:
                    raise RuntimeError("Mac stayed busy; keyboard test did not proceed")
                time.sleep(0.2)
            result = backend.action(target, "keys", {"keys": chord})
            assert result["delivery"] == "native-hid"
            time.sleep(0.15)

        def ratio():
            row = next(t for t in backend.targets() if t["id"] == target["id"])
            return float(re.search(r"ratio=([0-9.]+)", row["title"])[1])

        key("cmd+0")
        baseline = ratio()
        for _ in range(5):
            key("cmd+=")
        current = ratio()
        assert abs(current / baseline - 2) < 0.01, (baseline, current)
        report.update(
            passed=True,
            baseline_pixel_ratio=baseline,
            zoomed_pixel_ratio=current,
            zoom_percent=200,
            keys=["cmd+0"] + ["cmd+="] * 5,
            delivery="native-hid",
            target={k: target[k] for k in ("id", "pid", "app")},
        )
        key("cmd+0")
        assert abs(ratio() - baseline) < 0.01
        report["restored_100_percent"] = True
    except BaseException as error:
        report.update(passed=False, error=str(error))
        raise
    finally:
        if target is not None:
            try:
                backend.action(target, "window_close", {})
            except RuntimeError:
                pass
        backend.close()
        # This Popen is the dedicated profile process created above.
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
        report["finished"] = time.time()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.root, args.output)
