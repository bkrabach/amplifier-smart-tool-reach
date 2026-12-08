import gc
import json
import os
import socket
import sqlite3
import ssl
import threading
import time

import pytest
from amplifier_reach import server as server_module
from amplifier_reach import transport
from amplifier_reach.engine import Engine
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.server import make_server
from amplifier_reach.state import Store
from amplifier_reach.transport import request


def test_a_state_connection_is_closed_when_its_work_ends(tmp_path):
    store = Store(tmp_path)
    with store.connect() as database:
        database.execute("SELECT 1")
    with pytest.raises(sqlite3.ProgrammingError):
        database.execute("SELECT 1")
    with pytest.raises(ZeroDivisionError):
        with store.connect() as database:
            database.execute("INSERT OR REPLACE INTO settings VALUES ('probe', '1')")
            1 / 0
    with pytest.raises(sqlite3.ProgrammingError):
        database.execute("SELECT 1")
    assert store.get("probe") is None  # rolled back, as before


def _descriptors_on(path):
    target = os.stat(path)
    count = 0
    for name in os.listdir("/dev/fd"):
        try:
            status = os.fstat(int(name))
        except (OSError, ValueError):
            continue
        count += (status.st_dev, status.st_ino) == (target.st_dev, target.st_ino)
    return count


def test_state_work_leaves_no_connection_open(tmp_path):
    store = Store(tmp_path)
    token = store.pair(store.new_pairing_code(), "test")["token"]

    def work():
        for index in range(25):
            request = f"{threading.get_ident()}-{index}"
            assert store.authenticate("not a credential") is None
            assert store.authenticate(token)
            store.status("window")
            store.stop("window")
            store.set("key", index)
            store.get("key")
            store.begin_operation(request, "method", {})
            store.finish_operation(request, {"ok": True})
            store.operation(request)
            store.links()

    gc.disable()  # nothing may depend on a collection to close a connection
    try:
        threads = [threading.Thread(target=work) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        if os.name == "nt":
            moved = store.db.with_name("moved.sqlite3")
            os.replace(store.db, moved)  # Windows refuses this while a connection is open
            os.replace(moved, store.db)
        else:
            assert _descriptors_on(store.db) == 0
    finally:
        gc.enable()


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


def _tls_server(tmp_path):
    engine = Engine(tmp_path)
    server = make_server(engine, port=0, tls=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return engine, server


def test_remote_connections_complete_tls_independently_within_the_time_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(server_module, "CONNECTION_START_SECONDS", 1.0)
    engine, server = _tls_server(tmp_path)
    waiting = socket.create_connection(("127.0.0.1", server.server_port), timeout=10)  # has not started TLS
    try:
        started = time.monotonic()
        health = request(f"https://127.0.0.1:{server.server_port}", "/health", fingerprint=server.fingerprint, timeout=10)
        assert health["device_id"] == engine.store.get("device_id")
        assert time.monotonic() - started < 5
        # The helper closes the first connection by itself when its time is up.
        assert waiting.recv(1) == b""
        assert time.monotonic() - started < 8
    finally:
        waiting.close()
        server.shutdown()
        server.server_close()
        engine.close()


def test_remote_connection_has_the_time_limit_until_its_request_head_is_read(tmp_path, monkeypatch):
    monkeypatch.setattr(server_module, "CONNECTION_START_SECONDS", 1.0)
    engine, server = _tls_server(tmp_path)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE

    def connect():
        return context.wrap_socket(socket.create_connection(("127.0.0.1", server.server_port), timeout=10))

    try:
        # Without a request, the helper closes the connection when the time is up.
        with connect() as idle:
            started = time.monotonic()
            try:
                closed = idle.recv(1) == b""
            except (ssl.SSLError, ConnectionError):  # a close without notice may be reported as an error
                closed = True
            assert closed and time.monotonic() - started < 8
        # Once the head has arrived the limit is over: a body that follows later is still read.
        body = json.dumps({"code": engine.store.new_pairing_code(), "name": "late"}).encode()
        with connect() as late:
            late.sendall(
                f"POST /pair HTTP/1.1\r\nHost: 127.0.0.1:{server.server_port}\r\n"
                f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n".encode()
            )
            time.sleep(2.0)
            late.sendall(body)
            reply = b""
            while chunk := late.recv(65536):
                reply += chunk
        head, _, answer = reply.partition(b"\r\n\r\n")
        assert head.split(b"\r\n", 1)[0].split()[1] == b"200"
        assert engine.store.authenticate(json.loads(answer)["token"])
    finally:
        server.shutdown()
        server.server_close()
        engine.close()


def test_request_opens_each_connection_again_when_an_attempt_gets_no_answer(tmp_path, monkeypatch):
    engine, server = _tls_server(tmp_path)
    opened = socket.create_connection
    attempts = []

    def first_attempt_of_each_connection_gets_no_answer(address, timeout, source_address=None):
        attempts.append(timeout)
        if len(attempts) % 2:
            raise TimeoutError("timed out")
        return opened(address, timeout, source_address)

    monkeypatch.setattr(socket, "create_connection", first_attempt_of_each_connection_gets_no_answer)
    try:
        info = request(f"https://127.0.0.1:{server.server_port}", "/health", fingerprint=server.fingerprint, timeout=30)
        assert info["device_id"]
        # The certificate check and the request each have their own connection, and each was
        # opened on its second attempt, within the short limit of an attempt.
        assert len(attempts) == 4
        assert all(limit <= max(transport.CONNECT_ATTEMPT_SECONDS) for limit in attempts)
    finally:
        monkeypatch.undo()
        server.shutdown()
        server.server_close()
        engine.close()


def test_connection_keeps_its_callers_timeout_and_a_refusal_is_reported_at_once(monkeypatch):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    address = listener.getsockname()
    try:
        with transport.connect(address, 42) as connection:
            assert connection.gettimeout() == 42
    finally:
        listener.close()
    opened = socket.create_connection
    attempts = []

    def counted(*args):
        attempts.append(args)
        return opened(*args)

    monkeypatch.setattr(socket, "create_connection", counted)
    with pytest.raises(ConnectionRefusedError):
        transport.connect(address, 42)
    assert len(attempts) == 1


def test_connection_attempts_end_within_the_time_allowed(monkeypatch):
    clock = [100.0]
    attempts = []

    def no_answer(address, timeout, source_address=None):
        attempts.append(timeout)
        clock[0] += timeout
        raise TimeoutError("timed out")

    monkeypatch.setattr(transport.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(socket, "create_connection", no_answer)
    with pytest.raises(TimeoutError):
        transport.connect(("192.0.2.1", 7332), 180)
    assert attempts == list(transport.CONNECT_ATTEMPT_SECONDS)
    attempts.clear()
    first = transport.CONNECT_ATTEMPT_SECONDS[0]
    with pytest.raises(TimeoutError):
        transport.connect(("192.0.2.1", 7332), first + 0.5)
    assert attempts == [first, 0.5]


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
