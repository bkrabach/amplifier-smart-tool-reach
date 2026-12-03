"""A power loss can leave a just-written state file empty. The helper must still start."""

import json
import os
import stat

import pytest
from amplifier_reach.browser_extension import ExtensionBroker
from amplifier_reach.client import AmplifierReach
from amplifier_reach.engine import Engine
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.installation import inspect_installation, local_client
from amplifier_reach.server import local_connection
from amplifier_reach.state import write_durable
from amplifier_reach.transport import certificate


def test_durable_write_replaces_whole_private_files(tmp_path):
    path = tmp_path / "state.json"
    write_durable(path, "first")
    write_durable(path, "second")
    assert path.read_text() == "second"
    assert [p.name for p in tmp_path.iterdir()] == ["state.json"]
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("left_behind", ["", "{\"token\": ", "[]"])
def test_helper_makes_its_local_link_again_when_the_file_is_unreadable(tmp_path, left_behind):
    engine = Engine(tmp_path)
    try:
        first = local_connection(engine, "http://127.0.0.1:7331", None)
        assert local_connection(engine, "http://127.0.0.1:7331", None)["token"] == first["token"]
        (tmp_path / "local-connection.json").write_text(left_behind)
        repaired = local_connection(engine, "http://127.0.0.1:7331", None)
        assert repaired["token"] != first["token"] and engine.store.authenticate(repaired["token"])
        assert repaired["device_id"] == first["device_id"]
        assert json.loads((tmp_path / "local-connection.json").read_text()) == repaired
    finally:
        engine.close()


def test_an_emptied_local_link_reads_as_a_helper_to_start_not_one_to_repair(tmp_path):
    (tmp_path / "local-connection.json").write_text("")
    with pytest.raises(AmplifierReachError) as stopped:
        local_client(tmp_path)
    assert stopped.value.code == "not_running"
    assert inspect_installation(tmp_path)["status"] == "not_running"
    assert AmplifierReach(state_dir=tmp_path).token is None
    (tmp_path / "local-connection.json").write_text("{\"token\": ")
    with pytest.raises(AmplifierReachError) as damaged:
        local_client(tmp_path)
    assert damaged.value.code == "invalid_local_connection"


def test_an_emptied_browser_host_token_is_replaced_and_never_accepted(tmp_path):
    first = ExtensionBroker(tmp_path)
    token_path = tmp_path / "browser-extension" / "host-token"
    token = token_path.read_text()
    assert first.authorize(token) and ExtensionBroker(tmp_path).authorize(token)
    token_path.write_text("")
    after = ExtensionBroker(tmp_path)
    renewed = token_path.read_text()
    assert len(renewed) >= 32 and renewed != token
    assert after.authorize(renewed) and not after.authorize("") and not after.authorize(token)


def test_tls_identity_is_kept_while_usable_and_made_again_when_emptied(tmp_path, capsys):
    cert, key, fingerprint = certificate(tmp_path)
    assert certificate(tmp_path)[2] == fingerprint
    assert capsys.readouterr().err == ""
    saved_key = key.read_text()
    key.write_text("")
    assert certificate(tmp_path)[2] != fingerprint
    assert "recreated" in capsys.readouterr().err
    # A certificate that belongs to another key is as unusable as an empty one.
    renewed = certificate(tmp_path)[2]
    key.write_text(saved_key)
    assert certificate(tmp_path)[2] not in {fingerprint, renewed}
    if os.name != "nt":
        assert stat.S_IMODE(key.stat().st_mode) == 0o600


def test_caller_reports_an_unreadable_connection_inventory_instead_of_crashing(tmp_path):
    (tmp_path / "connections.json").write_text("")
    with pytest.raises(AmplifierReachError) as unreadable:
        AmplifierReach(state_dir=tmp_path, device="laptop")
    assert unreadable.value.code == "invalid_connections"
