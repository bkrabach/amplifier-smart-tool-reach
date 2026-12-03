"""Dismiss one identified onboarding window on disposable GitHub ARM runners."""

from __future__ import annotations

import argparse
import base64
import ctypes as C
import json
import os
import sys
import time
from ctypes import wintypes as W
from pathlib import Path


def _wait_for_window_close(backend, hwnd: int, evidence_path: Path, timeout: float = 10):
    """Allow visibility and foreground ownership to settle after one WM_CLOSE."""
    started = time.monotonic()
    while True:
        visible = bool(backend.u.IsWindowVisible(hwnd))
        owns_foreground = bool(backend._owns_foreground(hwnd))
        elapsed = time.monotonic() - started
        result = {
            "hwnd": hwnd,
            "visible": visible,
            "owns_foreground": owns_foreground,
            "closed": not visible and not owns_foreground,
            "elapsed_seconds": elapsed,
            "timeout_seconds": timeout,
        }
        if result["closed"] or elapsed >= timeout:
            evidence_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
            return result
        time.sleep(min(0.1, timeout - elapsed))


def prepare(backend_root: Path, evidence_dir: Path):
    if not (
        os.environ.get("GITHUB_ACTIONS") == "true"
        and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
        and os.environ.get("RUNNER_OS") == "Windows"
        and os.environ.get("RUNNER_ARCH", "").upper() == "ARM64"
    ):
        raise RuntimeError("This fixture preparation is only for a disposable GitHub Windows ARM runner")
    sys.path.insert(0, str(backend_root.resolve()))
    from amplifier_reach_windows.backend import WindowsBackend

    evidence_dir.mkdir(parents=True, exist_ok=True)
    backend = WindowsBackend(evidence_dir / "preparation-state")
    candidates = {target["hwnd"]: target for target in backend.targets()}
    # EnumWindows enumerates desktop-app top-level windows; the runner's
    # immersive CoreWindow may only be visible through GetForegroundWindow.
    foreground = backend.u.GetForegroundWindow()
    if foreground:
        candidates[foreground] = backend._window(foreground)
    matches = [
        target
        for target in candidates.values()
        if target["title"] == "Microsoft account"
        and target["class"] == "Windows.UI.Core.CoreWindow"
        and target["app"].lower() == "wwahost.exe"
    ]
    report = {
        "matches": len(matches),
        "foreground": candidates.get(foreground),
        "windows": [],
    }
    for target in matches:
        # Validate the exact system executable as well as title/class/PID before
        # sending a normal window-close request. Never kill a named process.
        handle = backend.k.OpenProcess(0x1000, False, target["pid"])
        if not handle:
            raise RuntimeError("Could not verify the onboarding process")
        try:
            value, size = C.create_unicode_buffer(32768), W.DWORD(32768)
            if not backend.k.QueryFullProcessImageNameW(handle, 0, value, C.byref(size)):
                raise RuntimeError("Could not verify the onboarding executable")
            expected = Path(os.environ["SystemRoot"]) / "System32" / "WWAHost.exe"
            if Path(value.value) != expected:
                raise RuntimeError("Unexpected executable for the onboarding window: " + value.value)
        finally:
            backend.k.CloseHandle(handle)
        observed = backend.observe(target)
        png = base64.b64decode(observed["screenshot"].pop("base64"))
        stem = f"onboarding-{target['hwnd']:x}"
        (evidence_dir / f"{stem}.png").write_bytes(png)
        (evidence_dir / f"{stem}.json").write_text(json.dumps(observed, indent=2), encoding="utf-8")
        hwnd = backend._resolve(target)
        backend.u.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
        backend.u.PostMessageW.restype = W.BOOL
        if not backend.u.PostMessageW(hwnd, 0x10, 0, 0):
            raise RuntimeError("Windows rejected the exact onboarding window close request")
        close_state = _wait_for_window_close(backend, hwnd, evidence_dir / f"{stem}-close.json")
        if not close_state["closed"]:
            raise RuntimeError("The exact onboarding window did not close; no broader cleanup attempted")
        report["windows"].append(
            {"target": target, "operation": "WM_CLOSE", "disappeared": True, "close_state": close_state}
        )
    (evidence_dir / "preparation.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def setup_dialog_snapshot():
    """Read existing setup-window identities before starting the owned helper."""
    if not (
        os.environ.get("GITHUB_ACTIONS") == "true"
        and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
        and os.environ.get("RUNNER_OS") == "Windows"
        and os.environ.get("RUNNER_ARCH", "").upper() == "ARM64"
    ):
        return {"applicable": False, "windows": []}
    from amplifier_reach_windows.backend import WindowsBackend

    backend = WindowsBackend()
    candidates = {target["hwnd"]: target for target in backend.targets()}
    foreground = backend.u.GetForegroundWindow()
    if foreground:
        candidates[foreground] = backend._window(foreground)
    return {
        "applicable": True,
        "windows": [t for t in candidates.values() if t["title"] == "Windows Security"],
    }


def dismiss_reach_firewall_prompt(evidence_dir: Path, before: dict, wait: float = 10):
    """Cancel the observed Amplifier Reach setup prompt on an isolated hosted ARM runner.

    The package acceptance uses loopback TLS and needs no inbound firewall rule.
    This handles the normal setup window explicitly; it never changes firewall
    policy or relaxes the backend's selected-window input checks.
    """
    if not (
        os.environ.get("GITHUB_ACTIONS") == "true"
        and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
        and os.environ.get("RUNNER_OS") == "Windows"
        and os.environ.get("RUNNER_ARCH", "").upper() == "ARM64"
    ):
        return {"applicable": False}
    from amplifier_reach_windows.backend import WindowsBackend

    evidence_dir.mkdir(parents=True, exist_ok=True)
    backend = WindowsBackend(evidence_dir / "observer-state")

    def prompts():
        """The firewall setup windows on this desktop, whether or not one of them has the foreground."""
        candidates = {window["hwnd"]: window for window in backend.targets()}
        foreground = backend.u.GetForegroundWindow()
        if foreground:
            candidates[foreground] = backend._window(foreground)
        # A system dialog lives above the desktop's own windows, where plain enumeration does not
        # look. Asking for its window class by name finds it there.
        find = backend.u.FindWindowExW
        find.argtypes, find.restype = [W.HWND, W.HWND, W.LPCWSTR, W.LPCWSTR], W.HWND
        dialog = None
        while dialog := find(None, dialog, "Shell_SystemDialog", None):
            if backend.u.IsWindowVisible(dialog):
                candidates[dialog] = backend._window(dialog)
        return foreground, candidates.get(foreground), [
            window
            for window in candidates.values()
            if window["title"] == "Windows Security"
            and window["class"] == "Shell_SystemDialog"
            and window["app"].lower() == "pickerhost.exe"
        ]

    # The prompt does not always get the foreground: another shell window can keep it, and the
    # prompt then stays open and stops all sent input. It can also appear a moment late.
    deadline = time.monotonic() + wait
    while True:
        hwnd, holder, found = prompts()
        if found or time.monotonic() >= deadline:
            break
        time.sleep(0.25)
    if not found:
        return {"applicable": True, "matched": False, "foreground": holder}
    if len(found) > 1:
        raise RuntimeError("More than one firewall setup dialog is open; leaving them untouched")
    target = found[0]
    had_foreground = target["hwnd"] == hwnd
    hwnd = target["hwnd"]
    if not before.get("applicable"):
        raise RuntimeError("Missing pre-launch setup-window snapshot")
    if any(
        old["hwnd"] == target["hwnd"]
        and old["pid"] == target["pid"]
        and old["process_started"] == target["process_started"]
        for old in before["windows"]
    ):
        raise RuntimeError("Setup dialog existed before the owned Amplifier Reach launch; leaving it untouched")
    handle = backend.k.OpenProcess(0x1000, False, target["pid"])
    if not handle:
        raise RuntimeError("Could not verify the Amplifier Reach setup dialog process")
    try:
        value, size = C.create_unicode_buffer(32768), W.DWORD(32768)
        if not backend.k.QueryFullProcessImageNameW(handle, 0, value, C.byref(size)):
            raise RuntimeError("Could not verify the Amplifier Reach setup dialog executable")
        expected = Path(os.environ["SystemRoot"]) / "System32" / "PickerHost.exe"
        if Path(value.value) != expected:
            raise RuntimeError("Unexpected executable for the setup dialog: " + value.value)
    finally:
        backend.k.CloseHandle(handle)
    observed = backend.observe(target)
    png = base64.b64decode(observed["screenshot"].pop("base64"))
    (evidence_dir / "reach-firewall-prompt.png").write_bytes(png)
    (evidence_dir / "reach-firewall-prompt.json").write_text(json.dumps(observed, indent=2))
    backend.u.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    backend.u.PostMessageW.restype = W.BOOL
    if not backend.u.PostMessageW(backend._resolve(target), 0x10, 0, 0):
        raise RuntimeError("Windows rejected closing the exact Amplifier Reach firewall setup dialog")
    close_state = _wait_for_window_close(backend, hwnd, evidence_dir / "reach-firewall-close.json")
    if not close_state["closed"]:
        raise RuntimeError("The exact Amplifier Reach setup prompt did not close; no broader action attempted")
    result = {
        "applicable": True,
        "matched": True,
        "had_foreground": had_foreground,
        "foreground": None if had_foreground else holder,
        "target": target,
        "operation": "WM_CLOSE",
        "disappeared": True,
        "close_state": close_state,
        "prelaunch": before,
    }
    (evidence_dir / "result.json").write_text(json.dumps(result, indent=2))
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend-root", required=True, type=Path)
    parser.add_argument("--evidence-dir", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(prepare(args.backend_root, args.evidence_dir)))


if __name__ == "__main__":
    main()
