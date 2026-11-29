import threading

import pytest
from amplifier_reach.engine import Engine
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.server import make_server
from amplifier_reach.state import Store
from amplifier_reach.transport import request


def test_interrupt_epoch_persists_without_lock_and_resume_is_harmless(tmp_path):
    store = Store(tmp_path)
    old = store.stop("window-a")
    current = Store(tmp_path).stop("window-a")
    assert current["generation"] > old["generation"]
    assert store.resume("window-a", old["generation"])["generation"] == current["generation"]
    assert Store(tmp_path).status("window-a")["stopped"] is False


def test_pairing_single_use_bruteforce_limit_and_revocation(tmp_path):
    store = Store(tmp_path)
    code = store.new_pairing_code()
    for _ in range(10):
        with pytest.raises(AmplifierReachError):
            store.pair("incorrect", "caller")
    with pytest.raises(AmplifierReachError, match="new pairing"):
        store.pair(code, "caller")
    code = store.new_pairing_code()
    linked = store.pair(code, "caller")
    assert store.authenticate(linked["token"]) == linked["link_id"]
    with pytest.raises(AmplifierReachError):
        store.pair(code, "second")
    store.revoke(linked["link_id"])
    assert store.authenticate(linked["token"]) is None


def test_uncertain_operation_is_not_replayed(tmp_path):
    store = Store(tmp_path)
    store.begin_operation("original", "click", {"x": 2})
    with pytest.raises(AmplifierReachError, match="already started"):
        Store(tmp_path).begin_operation("original", "click", {"x": 2})
    store.finish_operation("original", {"effect": "delivered"})
    assert store.begin_operation("original", "click", {"x": 2}) == {"effect": "delivered"}
    with pytest.raises(AmplifierReachError, match="different work"):
        store.begin_operation("original", "click", {"x": 3})


def test_tls_pair_call_revoke_existing_connection(tmp_path):
    engine = Engine(tmp_path)
    server = make_server(engine, port=0, tls=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"https://127.0.0.1:{server.server_port}"
    try:
        linked = request(
            url,
            "/pair",
            {"code": engine.store.new_pairing_code(), "name": "test"},
            fingerprint=server.fingerprint,
        )
        token = linked["token"]
        result = request(url, "/call", {"method": "system.info"}, token=token, fingerprint=server.fingerprint)
        assert result["device_id"] == linked["device_id"]

        def control(method, **params):
            return request(
                url,
                "/call",
                {"method": method, "params": params},
                token=token,
                fingerprint=server.fingerprint,
            )

        assert control("control.status", scope="window-a")["stopped"] is False
        stopped = control("control.stop", scope="window-a")
        assert stopped["reason"] == "human_requested"
        assert control("control.status", scope="window-a")["stopped"] is False
        resumed = control("control.resume", scope="window-a", generation=stopped["generation"])
        assert resumed["stopped"] is False
        engine.store.revoke(linked["link_id"])
        with pytest.raises(AmplifierReachError, match="revoked"):
            request(url, "/call", {"method": "system.info"}, token=token, fingerprint=server.fingerprint)
        with pytest.raises(AmplifierReachError, match="does not match"):
            request(url, "/health", fingerprint="0" * 64)
    finally:
        server.shutdown()
        server.server_close()
        engine.close()


def test_brand_update_reuses_legacy_pairing_store(tmp_path, monkeypatch):
    from amplifier_reach.state import state_directory
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.delenv("AMPLIFIER_REACH_STATE_DIR", raising=False)
    monkeypatch.delenv("REACH_STATE_DIR", raising=False)
    monkeypatch.setattr("amplifier_reach.state.sys.platform", "linux")
    legacy = Store(tmp_path / "reach")
    device_id = legacy.get("device_id")
    linked = legacy.pair(legacy.new_pairing_code(), "existing caller")
    (tmp_path / "amplifier-reach").mkdir()
    assert state_directory() == legacy.path
    current = Store()
    assert current.get("device_id") == device_id
    assert current.authenticate(linked["token"]) == linked["link_id"]
    monkeypatch.setenv("AMPLIFIER_REACH_STATE_DIR", str(tmp_path / "chosen"))
    assert state_directory() == tmp_path / "chosen"
