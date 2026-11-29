"""Portable discovery/error checks; actual X11 acceptance is in test_x11."""

import os
import subprocess
from types import SimpleNamespace

import pytest
from amplifier_reach_linux.backend import LinuxBackend, NativeCommandError
from amplifier_reach_linux.desktop import DesktopManager


def test_inventory_reports_failed_display_and_window_without_losing_successes(tmp_path, monkeypatch):
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.setattr(
        DesktopManager,
        "list",
        lambda _: [
            {"id": "desktop:good", "kind": "desktop", "display": ":41", "running": True},
            {"id": "desktop:failed", "kind": "desktop", "display": ":42", "running": True},
        ],
    )
    backend = LinuxBackend(tmp_path)

    def run(target, argv):
        if target["display"] == ":42":
            raise NativeCommandError("Display unavailable.", "Check its DISPLAY and XAUTHORITY.")
        if argv[1] == "search":
            return "10\n11"
        if argv[-1] == "11":
            raise RuntimeError("Window disappeared")
        return "Owned window" if argv[1] == "getwindowname" else str(os.getpid())

    monkeypatch.setattr(backend, "_run", run)
    targets = backend.targets()
    assert len([t for t in targets if t["kind"] == "window"]) == 1
    assert targets[0]["discovery"]["status"] == "partial"
    assert targets[0]["discovery"]["omissions"][0]["window_id"] == "11"
    assert targets[1]["discovery"]["omissions"][0]["remedy"] == "Check its DISPLAY and XAUTHORITY."


def test_normal_empty_search_is_not_a_missing_display(tmp_path, monkeypatch):
    backend = LinuxBackend(tmp_path)
    monkeypatch.setattr("amplifier_reach_linux.backend.shutil.which", lambda _: "/usr/bin/xdotool")
    monkeypatch.setattr(
        "amplifier_reach_linux.backend.subprocess.run",
        lambda *a, **k: SimpleNamespace(returncode=1, stdout=b"", stderr=b""),
    )
    assert backend._run({"display": ":41"}, ["xdotool", "search", "--name", "."]) == ""


def test_timeout_names_recovery_without_echoing_private_input(tmp_path, monkeypatch):
    backend = LinuxBackend(tmp_path)
    monkeypatch.setattr("amplifier_reach_linux.backend.shutil.which", lambda _: "/usr/bin/xdotool")

    def timed_out(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 15)

    monkeypatch.setattr("amplifier_reach_linux.backend.subprocess.run", timed_out)
    with pytest.raises(NativeCommandError) as captured:
        backend._run({"display": ":41"}, ["xdotool", "type", "private-password-text"])
    assert "private-password-text" not in str(captured.value)
    assert "desktop.targets" in str(captured.value)
    assert "unconfirmed" in str(captured.value)


def test_missing_binary_names_the_supported_setup(tmp_path, monkeypatch):
    monkeypatch.setattr("amplifier_reach_linux.backend.shutil.which", lambda _: None)
    with pytest.raises(NativeCommandError, match="amplifier-reach setup linux-desktop"):
        LinuxBackend(tmp_path)._run({}, ["xdotool", "search"])
