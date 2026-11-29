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
    state = {"visible": True, "executable": "/Windows/System32/PickerHost.exe"}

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
                GetForegroundWindow=lambda: 123,
                PostMessageW=Message(),
                IsWindowVisible=lambda hwnd: state["visible"],
            )
            self.k = SimpleNamespace(
                OpenProcess=lambda *args: 1,
                QueryFullProcessImageNameW=image_name,
                CloseHandle=lambda handle: None,
            )

        def _window(self, hwnd):
            return dict(target)

        def _resolve(self, selected):
            assert selected == target
            return selected["hwnd"]

        def _owns_foreground(self, hwnd):
            return state["visible"]

        def observe(self, selected):
            calls.append(("capture", selected["hwnd"]))
            return {"target": selected, "screenshot": {"base64": base64.b64encode(b"fixture PNG").decode()}}

    monkeypatch.setitem(sys.modules, "reach_windows.backend", SimpleNamespace(WindowsBackend=Backend))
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
    result = setup.dismiss_reach_firewall_prompt(tmp_path, {"applicable": True, "windows": []})
    assert not result["matched"]
    assert native.calls == []
