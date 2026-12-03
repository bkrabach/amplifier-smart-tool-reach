"""Portable discovery/error checks; actual X11 acceptance is in test_x11."""

import subprocess
from pathlib import Path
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
    # This portable fixture represents a Linux process; do not read the build
    # host's /proc (which does not exist on macOS or Windows).
    monkeypatch.setattr(
        "amplifier_reach_linux.backend.Path",
        lambda path: SimpleNamespace(read_text=lambda: "123 (fixture) S " + "0 " * 18 + "45678")
        if str(path) == "/proc/123/stat"
        else Path(path),
    )

    def run(target, argv):
        if target["display"] == ":42":
            raise NativeCommandError("Display unavailable.", "Check its DISPLAY and XAUTHORITY.")
        if argv[1] == "search":
            return "10\n11"
        if argv[-1] == "11":
            raise RuntimeError("Window disappeared")
        return "Owned window" if argv[1] == "getwindowname" else "123"

    monkeypatch.setattr(backend, "_run", run)
    targets = backend.targets()
    windows = [t for t in targets if t["kind"] == "window"]
    assert len(windows) == 1
    assert windows[0]["process_started"] == "45678"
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


def test_keyboard_aliases_preserve_full_x11_keysyms(tmp_path, monkeypatch):
    backend = LinuxBackend(tmp_path)
    calls = []
    monkeypatch.setattr(backend, "_run", lambda target, argv, **kwargs: calls.append(argv))
    backend._action({}, "keys", {"keys": ["ctrl+BackSpace", "Backspace", "KP_Enter",
                                          "Meta+ArrowLeft", "Space", "Shift_L"]})
    assert calls == [["xdotool", "key", key] for key in
                     ["ctrl+BackSpace", "BackSpace", "KP_Enter", "super+Left", "space", "Shift_L"]]


@pytest.mark.parametrize(
    ("locale", "expected"),
    [
        # A service or agent starts the helper with no locale at all.
        ({}, {"LC_CTYPE": "C.UTF-8"}),
        ({"LANG": "C"}, {"LANG": "C", "LC_CTYPE": "C.UTF-8"}),
        ({"LANG": "en_US.ISO-8859-1"}, {"LANG": "en_US.ISO-8859-1", "LC_CTYPE": "C.UTF-8"}),
        # LC_ALL outranks the others, so it is the one that has to change.
        ({"LC_ALL": "POSIX", "LANG": "de_DE.UTF-8"}, {"LC_ALL": "C.UTF-8", "LANG": "de_DE.UTF-8"}),
        # A person's UTF-8 locale is left exactly as it is.
        ({"LANG": "de_DE.UTF-8"}, {"LANG": "de_DE.UTF-8"}),
        ({"LC_CTYPE": "ja_JP.utf8", "LANG": "C"}, {"LC_CTYPE": "ja_JP.utf8", "LANG": "C"}),
    ],
)
def test_native_tools_always_read_typed_text_as_utf8(tmp_path, monkeypatch, locale, expected):
    for name in ("LC_ALL", "LC_CTYPE", "LANG"):
        monkeypatch.delenv(name, raising=False)
    for name, value in locale.items():
        monkeypatch.setenv(name, value)
    env = LinuxBackend(tmp_path)._env({"display": ":41"})
    assert {name: env[name] for name in ("LC_ALL", "LC_CTYPE", "LANG") if name in env} == expected
