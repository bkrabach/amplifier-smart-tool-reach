"""Transport behavior that can run on any development OS, without input access."""

import importlib.util
import re
import sys
import threading
import time
from pathlib import Path

import pytest
from amplifier_reach import browser_host

spec = importlib.util.spec_from_file_location(
    "reach_macos_backend_under_test",
    Path(__file__).parents[2] / "platforms/macos/amplifier_reach_macos/backend.py",
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.fixture
def backend(tmp_path, monkeypatch):
    helper = tmp_path / "helper"
    helper.write_text(
        f"#!{sys.executable}\n"
        + """import json,sys,threading,os
stopped=threading.Event()
write=threading.Lock()
def reply(value):
 with write:print(json.dumps(value),flush=True)
def action(request):
 if request.get('action')=='activity':
  reply({'id':request['id'],'error':'Physical activity interrupted input','error_code':'activity_interrupted'});return
 if request.get('action')=='disconnect':os._exit(1)
 if request.get('action')=='close_pipe_before_exit':
  os.close(sys.stdout.fileno());__import__('time').sleep(.3);os._exit(1)
 if not stopped.wait(3):reply({'id':request['id'],'error':'fixture never received release'})
 else:reply({'id':request['id'],'error':'cancelled during action'})
for line in sys.stdin:
 request=json.loads(line)
 if request['method']=='action':threading.Thread(target=action,args=(request,)).start()
 elif request['method']=='release_inputs':
  stopped.set();reply({'id':request['id'],'result':{'released':True}})
 else:reply({'id':request['id'],'result':{'ready':True}})
"""
    )
    helper.chmod(0o700)
    # A shebang is not an executable format on Windows. Run this synthetic
    # helper through the current interpreter on every OS, keeping the same
    # real pipe/process/cancellation behavior under test.
    original_popen = module.subprocess.Popen

    def start_helper(command, *args, **kwargs):
        if command == [str(helper)]:
            command = [sys.executable, str(helper)]
        return original_popen(command, *args, **kwargs)

    monkeypatch.setattr(module.subprocess, "Popen", start_helper)
    monkeypatch.setattr(module.sys, "platform", "darwin")
    value = module.MacOSBackend(tmp_path / "state")
    monkeypatch.setattr(value, "_helper_path", lambda: helper)
    yield value
    value.close()


def test_stop_interrupts_inflight_native_request(backend):
    cancelled = threading.Event()
    backend.set_cancel_event(cancelled)
    errors = []

    def run():
        try:
            backend.action({"id": "fixture"}, "drag", {})
        except RuntimeError as error:
            errors.append(str(error))

    task = threading.Thread(target=run)
    task.start()
    deadline = time.monotonic() + 2
    while not backend._pending and time.monotonic() < deadline:
        time.sleep(0.01)
    cancelled.set()
    task.join(timeout=2)
    assert not task.is_alive()
    assert errors == ["cancelled during action"]
    assert not backend._pending


def test_lost_reply_is_not_retried_and_next_connection_can_start(backend):
    with pytest.raises(RuntimeError, match="mutation may have happened"):
        backend.action({"id": "fixture"}, "disconnect", {})
    assert backend.capabilities() == {"ready": True}


def test_eof_before_process_exit_fences_transport(backend):
    with pytest.raises(RuntimeError, match="mutation may have happened"):
        backend.action({"id": "fixture"}, "close_pipe_before_exit", {})
    assert backend.capabilities() == {"ready": True}


def test_cancel_before_dispatch_never_starts_helper(backend):
    stopped = threading.Event()
    stopped.set()
    backend.set_cancel_event(stopped)
    with pytest.raises(RuntimeError, match="before dispatch"):
        backend.action({"id": "fixture"}, "keys", {"keys": "cmd+w"})
    assert backend._process is None


def test_release_before_use_does_not_launch_helper(backend):
    backend.release_inputs()
    assert backend._process is None


def test_app_cli_finds_its_nested_signed_helper_without_compiling(tmp_path, monkeypatch):
    app = tmp_path / "Amplifier Reach.app"
    executable = app / "Contents/Resources/runner/amplifier-reach"
    helper = app / "Contents/Helpers/Amplifier Reach Control.app/Contents/MacOS/amplifier-reach-macos-helper"
    executable.parent.mkdir(parents=True)
    executable.touch()
    helper.parent.mkdir(parents=True)
    helper.touch()
    monkeypatch.delenv("AMPLIFIER_REACH_MACOS_HELPER", raising=False)
    monkeypatch.setattr(module.sys, "executable", str(executable))
    assert module.MacOSBackend(tmp_path / "state")._helper_path() == helper


def test_physical_activity_marker_survives_native_transport(backend):
    with pytest.raises(module.NativeInputError) as captured:
        backend.action({"id": "fixture"}, "activity", {})
    assert captured.value.code == "activity_interrupted"


def test_physical_sensor_reads_without_requesting_access_or_target(backend, monkeypatch):
    calls = []

    def request(method, **arguments):
        calls.append((method, arguments))
        return {
            "input_monitoring": True,
            "desktop_idle_seconds": 4.5,
            "activity_marker": 123.0,
            "attribution": "tagged-native-events",
        }

    monkeypatch.setattr(backend, "_request", request)
    result = backend.physical_activity({"id": "ignored-page"})
    assert calls == [("activity", {"target": {}})]
    assert result["available"] and result["activity_marker"] == 123.0 and result["idle_seconds"] == 4.5


def test_foreground_is_only_a_read_only_native_request(backend, monkeypatch):
    calls = []
    def request(method, **arguments):
        calls.append((method, arguments))
        return {"available": False, "reason": "No foreground in the synthetic session"}
    monkeypatch.setattr(backend, "_request", request)
    assert backend.foreground()["available"] is False
    assert calls == [("foreground", {})]


def test_request_permissions_accepts_files_and_folders_and_forwards_to_helper(backend, monkeypatch):
    calls = []
    expected = {
        "requested": ["files_and_folders"],
        "permission_setup": {"missing": []},
        "grant_requires_os_confirmation": True,
    }

    def request(method, **arguments):
        calls.append((method, arguments))
        return expected

    monkeypatch.setattr(backend, "_request", request)
    assert backend.request_permissions("files_and_folders") == expected
    assert calls == [("request_permissions", {"params": {"kind": "files_and_folders"}})]


def test_request_permissions_files_and_folders_over_pipe(backend):
    assert backend.request_permissions("files_and_folders") == {"ready": True}


def test_request_permissions_defaults_to_all_and_validates_kinds(backend, monkeypatch):
    calls = []

    def request(method, **arguments):
        calls.append((method, arguments))
        return {"requested": [arguments["params"]["kind"]]}

    monkeypatch.setattr(backend, "_request", request)
    assert backend.request_permissions() == {"requested": ["all"]}
    for kind in ("all", "accessibility", "screen_capture", "input_monitoring", "files_and_folders"):
        assert backend.request_permissions(kind) == {"requested": [kind]}

    expected_calls = [
        ("request_permissions", {"params": {"kind": "all"}}),
        *(("request_permissions", {"params": {"kind": kind}}) for kind in (
            "all",
            "accessibility",
            "screen_capture",
            "input_monitoring",
            "files_and_folders",
        )),
    ]
    assert calls == expected_calls

    calls.clear()
    for invalid in ("wayland_portal", "unknown", ""):
        with pytest.raises(ValueError, match="Unknown macOS permission kind"):
            backend.request_permissions(invalid)
    assert calls == []


def test_edge_permission_setup_kind_is_accepted_by_macos_backend():
    assert browser_host.edge_permission_setup()["kind"] in module.MACOS_PERMISSION_KINDS


def test_macos_permission_kinds_stay_in_sync_with_swift_helper():
    swift_source = (
        Path(__file__).parents[2]
        / "platforms/macos/amplifier_reach_macos/native/AmplifierReachMacOS.swift"
    ).read_text(encoding="utf-8")
    block = re.search(r"let\s+permissionSettings\s*=\s*\[(?P<body>.*?)\]", swift_source, re.DOTALL)
    assert block is not None, "Could not locate permissionSettings dictionary in AmplifierReachMacOS.swift"
    swift_settings = dict(re.findall(r'"([^"]+)"\s*:\s*"([^"]+)"', block.group("body")))
    assert swift_settings["files_and_folders"] == (
        "x-apple.systempreferences:com.apple.preference.security?Privacy_FilesAndFolders"
    )
    assert module.MACOS_PERMISSION_KINDS == {"all"} | set(swift_settings)
