"""Portable checks for native artifact identity and the bounded CI handshake."""

import importlib.util
import json
import plistlib
import subprocess
import sys
import time
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "reach_mac_native_build", Path(__file__).parents[2] / "platforms/macos/build_native.py"
)
native = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native)


@pytest.fixture
def helper(tmp_path, monkeypatch):
    script = tmp_path / "helper.py"
    requests = tmp_path / "requests.jsonl"
    processes = []
    original = subprocess.Popen

    def start(command, *args, **kwargs):
        assert command == [str(script)]
        process = original([sys.executable, str(script)], *args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(native.subprocess, "Popen", start)

    def prepare(body):
        script.write_text(
            "import json,sys,time\n"
            f"with open({str(requests)!r}, 'w') as log:\n"
            " for line in sys.stdin:\n"
            "  request=json.loads(line)\n"
            "  log.write(line);log.flush()\n" + "\n".join("  " + line for line in body.splitlines()) + "\n"
        )
        return script, requests, processes

    yield prepare
    for process in processes:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=2)


def test_handshake_uses_only_read_only_methods_and_hides_window_titles(helper):
    script, requests, processes = helper(
        "result = ({'platform':'macos','native':True,'accessibility':False} "
        "if request['method']=='capabilities' else [{'id':'42','title':'private window title'}])\n"
        "print(json.dumps({'id':request['id'],'result':result}),flush=True)"
    )
    result = native.probe(script)
    sent = [json.loads(line) for line in requests.read_text().splitlines()]
    assert sent == [
        {"id": "capabilities", "method": "capabilities"},
        {"id": "targets", "method": "targets"},
    ]
    assert result["passed"] and result["clean_exit"]
    assert result["capabilities"]["accessibility"] is False
    assert result["target_count"] == 1
    assert "private window title" not in json.dumps(result)
    assert not result["permission_requested"] and not result["input_sent"]
    assert processes[0].returncode == 0


@pytest.mark.parametrize(
    "reply",
    [
        "{'id':'wrong-request','result':{}}",
        "{'id':request['id'],'error':'unavailable'}",
        "{'id':request['id'],'result':{'platform':'windows','native':True}}",
        "{'id':request['id'],'result':{'platform':'macos','native':False}}",
    ],
)
def test_failed_or_mismatched_handshake_terminates_owned_helper(helper, reply):
    script, _, processes = helper(f"print(json.dumps({reply}),flush=True)")
    with pytest.raises(RuntimeError, match="probe"):
        native.probe(script)
    assert processes[0].poll() is not None


def test_partial_reply_cannot_hang_ci_and_owned_helper_is_reaped(helper):
    script, requests, processes = helper("print('{',end='',flush=True)\ntime.sleep(60)")
    started = time.monotonic()
    # Long enough for the helper to start and take the request on a slow runner,
    # and far short of the 60 s it then stays silent.
    with pytest.raises(RuntimeError, match="capabilities probe timed out"):
        native.probe(script, timeout=2)
    assert time.monotonic() - started < 10
    assert len(requests.read_text().splitlines()) == 1
    assert processes[0].poll() is not None


def test_helper_from_different_source_is_rejected(tmp_path):
    app = tmp_path / "Amplifier Reach Control.app"
    info = app / "Contents/Info.plist"
    info.parent.mkdir(parents=True)
    info.write_bytes(plistlib.dumps({"ReachNativeSourceSHA256": "a" * 64}))
    native.check_helper_source(app, "a" * 64)
    with pytest.raises(RuntimeError, match="source identity"):
        native.check_helper_source(app, "b" * 64)


@pytest.mark.parametrize("actual", ["arm64", "arm64 x86_64"])
def test_wrong_or_universal_binary_is_rejected_for_native_intel_label(monkeypatch, actual):
    monkeypatch.setattr(native.subprocess, "check_output", lambda *args, **kwargs: actual + "\n")
    with pytest.raises(RuntimeError, match="architecture mismatch"):
        native.check_architecture(Path("Amplifier Reach"), "x86_64")


def test_native_architecture_is_recorded(monkeypatch):
    monkeypatch.setattr(native.subprocess, "check_output", lambda *args, **kwargs: "arm64\n")
    assert native.check_architecture(Path("Amplifier Reach"), "arm64") == ["arm64"]
