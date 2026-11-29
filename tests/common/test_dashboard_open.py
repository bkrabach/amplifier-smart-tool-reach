import json
import threading
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import amplifier_reach.browser as browser_module
import amplifier_reach.dashboard as dashboard_module
import pytest
from amplifier_reach.cli import main
from amplifier_reach.engine import Engine
from amplifier_reach.server import make_server


@pytest.fixture
def local_helper(tmp_path):
    state = tmp_path / "selected-installation"
    engine = Engine(state)
    server = make_server(engine, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    connection = engine.store.pair(engine.store.new_pairing_code(), "This device")
    connection.update(url=f"http://127.0.0.1:{server.server_port}", fingerprint=None)
    path = state / "local-connection.json"
    path.write_text(json.dumps(connection))
    try:
        yield state, engine, connection
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        engine.close()


def test_reopen_uses_same_local_connection_edge_and_preserves_stop(local_helper, monkeypatch, capsys):
    state, engine, connection = local_helper
    # A saved remote default must not change which local installation opens.
    (state / "connections.json").write_text(json.dumps({"default": {"url": "https://elsewhere.invalid"}}))
    monkeypatch.setenv("AMPLIFIER_REACH_STATE_DIR", str(state.parent / "not-selected"))
    monkeypatch.delenv("BROWSER", raising=False)
    monkeypatch.setattr(browser_module, "installed_edge", lambda: "/installed/edge")
    process = Mock(poll=Mock(return_value=None))
    launch = Mock(return_value=process)
    monkeypatch.setattr(browser_module.subprocess, "Popen", launch)
    device_stop = engine.store.stop("device")
    window_stop = engine.store.stop("window-a")
    links = engine.store.links()
    credential = (state / "local-connection.json").read_bytes()
    with engine.store.connect() as database:
        pairing = [tuple(row) for row in database.execute("SELECT * FROM pairing")]
    for _ in range(2):
        assert main(["--state-dir", str(state), "open"]) == 0
    assert all(call.args[0][0] == "/installed/edge" for call in launch.call_args_list)
    assert all(
        call.kwargs["stdout"] == browser_module.subprocess.DEVNULL
        and call.kwargs["stderr"] == browser_module.subprocess.DEVNULL
        for call in launch.call_args_list
    )
    urls = [call.args[0][1] for call in launch.call_args_list]
    assert len(urls) == 2 and urls[0] == urls[1]
    assert urls[0].startswith(connection["url"] + "/#")
    assert parse_qs(urlsplit(urls[0]).fragment) == {"token": [connection["token"]]}
    assert (state / "local-connection.json").read_bytes() == credential
    assert engine.store.links() == links
    assert engine.store.status("device") == device_stop
    assert engine.store.status("window-a") == window_stop
    with engine.store.connect() as database:
        assert [tuple(row) for row in database.execute("SELECT * FROM pairing")] == pairing
    assert not (state.parent / "not-selected").exists()
    output = capsys.readouterr()
    assert [json.loads(line) for line in output.out.splitlines()] == [{"status": "opened"}] * 2
    assert not output.err and connection["token"] not in output.out


def test_reopen_does_not_replace_a_revoked_credential(local_helper, monkeypatch, capsys):
    state, engine, connection = local_helper
    browser = Mock()
    monkeypatch.setattr(dashboard_module, "open_dashboard_browser", browser)
    engine.store.revoke(connection["link_id"])
    before = (state / "local-connection.json").read_bytes()
    assert main(["--state-dir", str(state), "open"]) == 1
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "local_connection_unavailable"
    assert (state / "local-connection.json").read_bytes() == before
    assert not engine.store.links()
    browser.assert_not_called()


def test_reopen_missing_installation_does_not_create_state(tmp_path, capsys):
    absent = tmp_path / "absent"
    assert main(["--state-dir", str(absent), "open"]) == 1
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "not_running"
    assert not absent.exists()


def test_reopen_does_not_expose_credential_when_browser_fails(local_helper, monkeypatch, capsys):
    state, _, connection = local_helper
    monkeypatch.setattr(
        dashboard_module, "open_dashboard_browser", Mock(side_effect=RuntimeError(connection["token"]))
    )
    assert main(["--state-dir", str(state), "open"]) == 1
    output = capsys.readouterr()
    assert json.loads(output.err)["error"]["code"] == "browser_open_failed"
    assert connection["token"] not in output.out + output.err


@pytest.mark.parametrize("url", ["https://elsewhere.invalid", "http://127.0.0.1:7331/#token=unexpected"])
def test_reopen_keeps_local_credential_on_local_dashboard(tmp_path, monkeypatch, capsys, url):
    (tmp_path / "local-connection.json").write_text(json.dumps({"url": url, "token": "private-token"}))
    network = Mock(side_effect=AssertionError("Do not send this credential"))
    monkeypatch.setattr(dashboard_module, "request", network)
    assert main(["--state-dir", str(tmp_path), "open"]) == 1
    output = capsys.readouterr()
    assert json.loads(output.err)["error"]["code"] == "invalid_local_connection"
    assert "private-token" not in output.out + output.err
    network.assert_not_called()
