import threading

import pytest
from reach.engine import Engine
from reach.errors import ReachError
from reach.server import make_server
from reach.state import Store
from reach.transport import request


def test_stop_persists_and_stale_resume_does_not_clear_newer_stop(tmp_path):
    store = Store(tmp_path)
    old = store.stop("window-a")
    current = Store(tmp_path).stop("window-a")
    with pytest.raises(ReachError, match="newer Stop"):
        store.resume("window-a", old["generation"])
    assert Store(tmp_path).status("window-a")["stopped"] is True
    store.resume("window-a", current["generation"])
    assert Store(tmp_path).status("window-a")["stopped"] is False


def test_pairing_single_use_bruteforce_limit_and_revocation(tmp_path):
    store = Store(tmp_path)
    code = store.new_pairing_code()
    for _ in range(10):
        with pytest.raises(ReachError):
            store.pair("incorrect", "caller")
    with pytest.raises(ReachError, match="new pairing"):
        store.pair(code, "caller")
    code = store.new_pairing_code()
    linked = store.pair(code, "caller")
    assert store.authenticate(linked["token"]) == linked["link_id"]
    with pytest.raises(ReachError):
        store.pair(code, "second")
    store.revoke(linked["link_id"])
    assert store.authenticate(linked["token"]) is None


def test_uncertain_operation_is_not_replayed(tmp_path):
    store = Store(tmp_path)
    store.begin_operation("original", "click", {"x": 2})
    with pytest.raises(ReachError, match="already started"):
        Store(tmp_path).begin_operation("original", "click", {"x": 2})
    store.finish_operation("original", {"effect": "delivered"})
    assert store.begin_operation("original", "click", {"x": 2}) == {"effect": "delivered"}
    with pytest.raises(ReachError, match="different work"):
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
        assert stopped["stopped"] is True
        assert control("control.status", scope="window-a")["stopped"] is True
        resumed = control("control.resume", scope="window-a", generation=stopped["generation"])
        assert resumed["stopped"] is False
        engine.store.revoke(linked["link_id"])
        with pytest.raises(ReachError, match="revoked"):
            request(url, "/call", {"method": "system.info"}, token=token, fingerprint=server.fingerprint)
        with pytest.raises(ReachError, match="does not match"):
            request(url, "/health", fingerprint="0" * 64)
    finally:
        server.shutdown()
        server.server_close()
        engine.close()
