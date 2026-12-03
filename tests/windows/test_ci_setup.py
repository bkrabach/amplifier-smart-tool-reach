"""Keep disposable-runner setup handling narrower than ordinary native control."""

import base64
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def setup(monkeypatch):
    path = Path(__file__).with_name("prepare_ci_desktop.py")
    spec = importlib.util.spec_from_file_location("reach_ci_setup", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name, value in {
        "GITHUB_ACTIONS": "true",
        "RUNNER_ENVIRONMENT": "github-hosted",
        "RUNNER_OS": "Windows",
        "RUNNER_ARCH": "ARM64",
        "SystemRoot": "/Windows",
    }.items():
        monkeypatch.setenv(name, value)
    return module


@pytest.fixture
def native(monkeypatch):
    calls = []
    target = {
        "hwnd": 123,
        "pid": 456,
        "process_started": 789,
        "title": "Windows Security",
        "class": "Shell_SystemDialog",
        "app": "PickerHost.exe",
    }
    other = {**target, "hwnd": 999, "title": "Search", "class": "Windows.UI.Core.CoreWindow", "app": "SearchHost.exe"}
    # The dialog has the foreground, is in the plain window list, and is found by its class.
    state = {"visible": True, "executable": "/Windows/System32/PickerHost.exe", "foreground": 123, "listed": [123], "dialogs": [123]}

    def by_class(parent, after, name, title):
        assert name == "Shell_SystemDialog"
        later = state["dialogs"][state["dialogs"].index(after) + 1 if after else 0 :]
        return later[0] if later else None

    class Message:
        def __call__(self, hwnd, message, wparam, lparam):
            calls.append(("message", hwnd, message, wparam, lparam))
            state["visible"] = False
            return True

    def image_name(handle, flags, value, size):
        value.value = state["executable"]
        return True

    class Backend:
        def __init__(self, *args):
            self.u = SimpleNamespace(
                GetForegroundWindow=lambda: state["foreground"],
                PostMessageW=Message(),
                IsWindowVisible=lambda hwnd: state["visible"],
                FindWindowExW=by_class,
            )
            self.k = SimpleNamespace(
                OpenProcess=lambda *args: 1,
                QueryFullProcessImageNameW=image_name,
                CloseHandle=lambda handle: None,
            )

        def _window(self, hwnd):
            return {**target, "hwnd": hwnd} if hwnd in (123, 124) else dict(other)

        def targets(self):
            return [self._window(hwnd) for hwnd in state["listed"]]

        def _resolve(self, selected):
            assert selected == target
            return selected["hwnd"]

        def _owns_foreground(self, hwnd):
            return state.get("owns_foreground", state["visible"])

        def observe(self, selected):
            calls.append(("capture", selected["hwnd"]))
            return {"target": selected, "screenshot": {"base64": base64.b64encode(b"fixture PNG").decode()}}

    monkeypatch.setitem(sys.modules, "amplifier_reach_windows.backend", SimpleNamespace(WindowsBackend=Backend))
    return SimpleNamespace(target=target, state=state, calls=calls)


@pytest.mark.parametrize("name,value", [("GITHUB_ACTIONS", "false"), ("RUNNER_ARCH", "X64")])
def test_regular_device_never_handles_setup(setup, monkeypatch, tmp_path, name, value):
    monkeypatch.setenv(name, value)
    assert setup.dismiss_reach_firewall_prompt(tmp_path, {}) == {"applicable": False}
    assert not list(tmp_path.iterdir())


def test_preexisting_setup_is_untouched(setup, native, tmp_path):
    with pytest.raises(RuntimeError, match="existed before"):
        setup.dismiss_reach_firewall_prompt(tmp_path, {"applicable": True, "windows": [native.target]})
    assert native.calls == []


def test_wrong_system_executable_is_untouched(setup, native, tmp_path):
    native.state["executable"] = "/unrelated/PickerHost.exe"
    with pytest.raises(RuntimeError, match="Unexpected executable"):
        setup.dismiss_reach_firewall_prompt(tmp_path, {"applicable": True, "windows": []})
    assert native.calls == []


def test_new_dialog_captured_before_bound_close_and_disappearance(setup, native, tmp_path):
    result = setup.dismiss_reach_firewall_prompt(tmp_path, {"applicable": True, "windows": []})
    assert result["matched"] and result["disappeared"]
    assert native.calls == [("capture", 123), ("message", 123, 0x10, 0, 0)]
    assert json.loads((tmp_path / "result.json").read_text()) == result
    assert (tmp_path / "reach-firewall-prompt.png").read_bytes() == b"fixture PNG"


def test_other_foreground_is_untouched(setup, native, tmp_path):
    native.target["title"] = "Other application"
    result = setup.dismiss_reach_firewall_prompt(tmp_path, {"applicable": True, "windows": []}, wait=0)
    assert not result["matched"] and result["foreground"]["title"] == "Other application"
    assert native.calls == []


def test_dialog_without_the_foreground_is_found_by_its_class_and_closed(setup, native, tmp_path):
    # Another shell window kept the foreground, and plain enumeration does not list a system dialog.
    native.state.update(foreground=999, listed=[])
    result = setup.dismiss_reach_firewall_prompt(tmp_path, {"applicable": True, "windows": []}, wait=0)
    assert result["matched"] and result["disappeared"] and result["had_foreground"] is False
    assert result["foreground"]["app"] == "SearchHost.exe"
    assert native.calls == [("capture", 123), ("message", 123, 0x10, 0, 0)]


def test_dialog_that_appears_a_moment_late_is_waited_for(setup, native, monkeypatch, tmp_path):
    native.state.update(foreground=999, listed=[], dialogs=[])
    waits = []

    def appear(_seconds):
        waits.append(True)
        if len(waits) == 2:
            native.state["dialogs"] = [123]

    monkeypatch.setattr(setup.time, "sleep", appear)
    result = setup.dismiss_reach_firewall_prompt(tmp_path, {"applicable": True, "windows": []})
    assert len(waits) == 2 and result["matched"] and result["had_foreground"] is False


def test_two_dialogs_are_left_alone(setup, native, tmp_path):
    native.state.update(dialogs=[123, 124])
    with pytest.raises(RuntimeError, match="More than one"):
        setup.dismiss_reach_firewall_prompt(tmp_path, {"applicable": True, "windows": []})
    assert native.calls == []


def test_hidden_onboarding_waits_for_foreground_to_clear(setup, native, monkeypatch, tmp_path):
    native.target.update(
        title="Microsoft account", **{"class": "Windows.UI.Core.CoreWindow"}, app="WWAHost.exe"
    )
    native.state.update(executable="/Windows/System32/WWAHost.exe", owns_foreground=True)
    waits = []

    def settle(_seconds):
        waits.append(True)
        if len(waits) == 2:
            native.state["owns_foreground"] = False

    monkeypatch.setattr(setup.time, "sleep", settle)
    result = setup.prepare(tmp_path, tmp_path)
    assert len(waits) == 2
    assert result["windows"][0]["disappeared"]
    assert native.calls == [("capture", 123), ("message", 123, 0x10, 0, 0)]
    close = json.loads((tmp_path / "onboarding-7b-close.json").read_text())
    assert close["closed"] and not close["visible"] and not close["owns_foreground"]


def test_hidden_setup_still_owning_foreground_fails_bounded_and_records_state(
    setup, native, monkeypatch, tmp_path
):
    native.state["owns_foreground"] = True
    times = iter([0, 0, 10])
    monkeypatch.setattr(setup.time, "monotonic", lambda: next(times))
    monkeypatch.setattr(setup.time, "sleep", lambda _seconds: None)
    with pytest.raises(RuntimeError, match="no broader action attempted"):
        setup.dismiss_reach_firewall_prompt(tmp_path, {"applicable": True, "windows": []})
    assert native.calls == [("capture", 123), ("message", 123, 0x10, 0, 0)]
    close = json.loads((tmp_path / "reach-firewall-close.json").read_text())
    assert not close["closed"] and not close["visible"] and close["owns_foreground"]
    assert close["elapsed_seconds"] == close["timeout_seconds"] == 10
