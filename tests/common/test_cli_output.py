"""CLI JSON remains writable and lossless through Windows redirected streams."""

import json
import threading
from contextlib import redirect_stderr, redirect_stdout

import pytest
from amplifier_reach.cli import main
from amplifier_reach.client import AmplifierReach
from amplifier_reach.engine import Engine
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.mcp_server import dispatch
from amplifier_reach.server import make_server

TITLE = "Window\u200b — café 日本語 🧪"


def test_discovery_and_installed_help_report_the_runtime_version(capsys):
    from amplifier_reach import __version__
    from amplifier_reach.catalog import manifest, skill

    assert manifest()["version"] == __version__
    assert f"Version: {__version__}" in skill()
    assert main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == __version__


@pytest.fixture
def title_helper(tmp_path):
    class Backend:
        fail = False

        def targets(self):
            if self.fail:
                raise AmplifierReachError("target_unavailable", "Cannot read " + TITLE, details={"title": TITLE})
            return [{"id": "owned-fixture", "kind": "window", "title": TITLE}]

        def release_inputs(self):
            pass

    engine = Engine(tmp_path / "target", backend=Backend())
    server = make_server(engine, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state = tmp_path / "caller"
    try:
        AmplifierReach.pair(
            f"http://127.0.0.1:{server.server_port}",
            engine.store.new_pairing_code(),
            state_dir=state,
        )
        yield state, engine.backend
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        engine.close()
        assert not thread.is_alive()


@pytest.mark.parametrize("encoding", ["ascii", "cp1252"])
def test_desktop_titles_round_trip_through_redirected_cli(title_helper, tmp_path, encoding):
    state, _ = title_helper
    output = tmp_path / "targets.json"
    with output.open("w", encoding=encoding, errors="strict") as stream, redirect_stdout(stream):
        status = main(["--state-dir", str(state), "call", "desktop.targets"])
    assert status == 0
    raw = output.read_bytes()
    assert raw.isascii() and b"\\u200b" in raw
    assert json.loads(raw.decode(encoding)) == [{"id": "owned-fixture", "kind": "window", "title": TITLE}]


@pytest.mark.parametrize("encoding", ["ascii", "cp1252"])
def test_non_ascii_errors_remain_structured_on_redirected_stderr(title_helper, tmp_path, encoding):
    state, backend = title_helper
    backend.fail = True
    output = tmp_path / "error.json"
    with output.open("w", encoding=encoding, errors="strict") as stream, redirect_stderr(stream):
        status = main(["--state-dir", str(state), "call", "desktop.targets"])
    assert status == 1
    raw = output.read_bytes()
    assert raw.isascii()
    result = json.loads(raw.decode(encoding))["error"]
    assert result["code"] == "target_unavailable"
    assert result["message"] == "Cannot read " + TITLE
    assert result["details"]["title"] == TITLE


@pytest.mark.parametrize("status", ["not_started", "partial", "unknown"])
def test_incomplete_receipts_remain_readable_and_fail_adapters(monkeypatch, capsys, status):
    receipt = {"request_id": "fixture", "result": {"status": status, "steps": [{"status": "complete"}]}}
    monkeypatch.setattr(AmplifierReach, "call", lambda *_args, **_kwargs: receipt)
    assert main(["call", "operations.batch", "--params", '{"steps":[]}']) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out) == receipt
    assert json.loads(captured.err)["error"]["code"] == status
    rpc = dispatch(AmplifierReach(), {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "amplifier_reach_call", "arguments": {"method": "operations.batch"}}})
    assert rpc["result"]["isError"] is True


def test_page_data_is_not_misclassified_as_execution_failure(monkeypatch, capsys):
    receipt = {"request_id": "fixture", "result": {"status": "completed", "data": {"status": "failed"}}}
    monkeypatch.setattr(AmplifierReach, "call", lambda *_args, **_kwargs: receipt)
    assert main(["call", "browser.action"]) == 0
    assert not capsys.readouterr().err


def test_uncertain_effect_cannot_claim_completed(monkeypatch, capsys):
    receipt = {"request_id": "fixture", "result": {"status": "completed", "effect": "unknown"}}
    monkeypatch.setattr(AmplifierReach, "call", lambda *_args, **_kwargs: receipt)
    assert main(["call", "browser.action"]) == 1
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "uncertain"


def test_the_packaged_program_keeps_its_bundled_library_folder_to_itself():
    from amplifier_reach import _keep_bundled_libraries_to_this_program as keep

    # The launcher found no value: programs started from here get none either.
    env = {"LD_LIBRARY_PATH": "/opt/amplifier-reach/_internal", "PATH": "/usr/bin"}
    keep(env, frozen=True, platform="linux")
    assert env == {"PATH": "/usr/bin"}
    # The launcher found one and kept it: that one goes back.
    env = {"LD_LIBRARY_PATH": "/opt/amplifier-reach/_internal", "LD_LIBRARY_PATH_ORIG": "/opt/site/lib"}
    keep(env, frozen=True, platform="linux")
    assert env == {"LD_LIBRARY_PATH": "/opt/site/lib"}
    # A source installation and the Mac are left as they are; tests/windows/test_dll_folder.py
    # covers Windows, where the bundled folder is not named in the environment.
    for frozen, platform in ((False, "linux"), (True, "darwin")):
        env = {"LD_LIBRARY_PATH": "/somewhere", "LD_LIBRARY_PATH_ORIG": "/else"}
        keep(env, frozen=frozen, platform=platform)
        assert env == {"LD_LIBRARY_PATH": "/somewhere", "LD_LIBRARY_PATH_ORIG": "/else"}
