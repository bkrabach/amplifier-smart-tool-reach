import gc
import http.client
import json
import os
import shutil
import socket
import sqlite3
import ssl
import tempfile
import threading
import time
from pathlib import Path

import pytest
from amplifier_reach import server as server_module
from amplifier_reach import transport
from amplifier_reach.engine import Engine
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.server import make_server
from amplifier_reach.state import Store
from amplifier_reach.transport import request, tls_context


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


def _short_unix_socket_path(name="reach.sock"):
    root = Path(tempfile.mkdtemp(prefix="ru-"))
    return root, root / name


def _pump_stream(src, dst):
    try:
        while chunk := src.recv(65536):
            dst.sendall(chunk)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def _bridge_unix_to_tcp(client, target_port):
    upstream = None
    try:
        upstream = socket.create_connection(("127.0.0.1", target_port), timeout=5)
        t1 = threading.Thread(target=_pump_stream, args=(client, upstream), daemon=True)
        t2 = threading.Thread(target=_pump_stream, args=(upstream, client), daemon=True)
        t1.start()
        t2.start()
        t1.join(5)
        t2.join(5)
    except OSError:
        pass
    finally:
        client.close()
        if upstream is not None:
            upstream.close()


def _start_unix_tcp_forwarder(sock_path, target_port):
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(sock_path))
    listener.listen(16)
    listener.settimeout(0.1)
    stop = threading.Event()

    def accept_loop():
        while not stop.is_set():
            try:
                client, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            threading.Thread(target=_bridge_unix_to_tcp, args=(client, target_port), daemon=True).start()

    worker = threading.Thread(target=accept_loop, daemon=True)
    worker.start()

    def close():
        stop.set()
        listener.close()
        worker.join(2)

    return close


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="AF_UNIX is unavailable on this platform")
def test_unix_socket_proxy_reaches_strict_local_server_and_keeps_host_defense(tmp_path):
    engine = Engine(tmp_path)
    server = make_server(engine, host="127.0.0.1", port=0, tls=False)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    sock_root, sock_path = _short_unix_socket_path()
    stop_proxy = _start_unix_tcp_forwarder(sock_path, server.server_port)
    url = f"unix://{sock_path}"
    try:
        health = request(url, "/health", target_port=server.server_port, timeout=10)
        assert health["device_id"] == engine.store.get("device_id")

        linked = request(
            url,
            "/pair",
            {"code": engine.store.new_pairing_code(), "name": "unix-caller"},
            target_port=server.server_port,
            timeout=10,
        )
        token = linked["token"]
        info = request(
            url,
            "/call",
            {"method": "system.info"},
            token=token,
            target_port=server.server_port,
            timeout=10,
        )
        assert info["device_id"] == linked["device_id"]

        with pytest.raises(AmplifierReachError) as unauthorized:
            request(
                url,
                "/call",
                {"method": "system.info"},
                token="wrong-token",
                target_port=server.server_port,
                timeout=10,
            )
        assert unauthorized.value.code == "unauthorized"

        wrong_port = 80 if server.server_port != 80 else 81
        with pytest.raises(AmplifierReachError) as wrong_host_port:
            request(url, "/health", target_port=wrong_port, timeout=10)
        assert wrong_host_port.value.code == "host_rejected"

        # server.py must still reject forged Host headers with 403 host_rejected.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as forged:
            forged.settimeout(5)
            forged.connect(str(sock_path))
            forged.sendall(
                f"GET /health HTTP/1.1\r\nHost: evil.example:{server.server_port}\r\nConnection: close\r\n\r\n".encode()
            )
            response = http.client.HTTPResponse(forged)
            response.begin()
            payload = json.loads(response.read())
            assert response.status == 403
            assert payload["error"]["code"] == "host_rejected"
    finally:
        stop_proxy()
        shutil.rmtree(sock_root, ignore_errors=True)
        server.shutdown()
        server.server_close()
        engine.close()


def _read_http_request(conn):
    raw = b""
    while b"\r\n\r\n" not in raw:
        chunk = conn.recv(65536)
        if not chunk:
            break
        raw += chunk
    if b"\r\n\r\n" not in raw:
        return raw
    head, _, body = raw.partition(b"\r\n\r\n")
    content_length = 0
    for line in head.split(b"\r\n")[1:]:
        name, sep, value = line.partition(b":")
        if sep and name.strip().lower() == b"content-length":
            content_length = int(value.strip())
            break
    while len(body) < content_length:
        chunk = conn.recv(65536)
        if not chunk:
            break
        body += chunk
    return head + b"\r\n\r\n" + body


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="AF_UNIX is unavailable on this platform")
def test_unix_socket_sends_default_port_7331_host_header_and_bearer_auth():
    sock_root, sock_path = _short_unix_socket_path()
    captured = []
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(sock_path))
    listener.listen(4)
    listener.settimeout(5)

    def serve_once(status_line, body_bytes):
        def run():
            conn, _ = listener.accept()
            with conn:
                conn.settimeout(5)
                data = _read_http_request(conn)
                captured.append(data.decode("utf-8", errors="replace"))
                conn.sendall(
                    f"{status_line}\r\nContent-Type: application/json\r\n"
                    f"Content-Length: {len(body_bytes)}\r\nConnection: close\r\n\r\n".encode()
                    + body_bytes
                )

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        return worker

    try:
        worker = serve_once("HTTP/1.1 200 OK", b'{"ok": true}')
        assert request(f"unix://{sock_path}", "/health", timeout=5) == {"ok": True}
        worker.join(2)
        assert "Host: 127.0.0.1:7331\r\n" in captured[-1]

        worker = serve_once("HTTP/1.1 200 OK", b'{"called": true}')
        assert request(
            f"unix://{sock_path}",
            "/call",
            {"method": "system.info"},
            token="bearer-secret",
            timeout=5,
        ) == {"called": True}
        worker.join(2)
        assert "Host: 127.0.0.1:7331\r\n" in captured[-1]
        assert "Authorization: Bearer bearer-secret\r\n" in captured[-1]
        assert "Content-Type: application/json\r\n" in captured[-1]

        worker = serve_once("HTTP/1.1 302 Found", b"{}")
        with pytest.raises(AmplifierReachError) as redirected:
            request(f"unix://{sock_path}", "/health", timeout=5)
        worker.join(2)
        assert redirected.value.code == "redirect_rejected"
    finally:
        listener.close()
        shutil.rmtree(sock_root, ignore_errors=True)


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="AF_UNIX is unavailable on this platform")
def test_unix_socket_url_validation_and_connection_errors(tmp_path):
    for bad in (
        "unix://localhost/tmp/reach.sock",
        "unix:///tmp/reach.sock?foo=1",
        "unix:///tmp/reach.sock#frag",
        "unix:///",
        "unix:///tmp/dir/",
        "unix:relative.sock",
        "unix:///tmp/bad\x00.sock",
        "unix:///tmp/bad\n.sock",
    ):
        with pytest.raises(AmplifierReachError) as exc:
            request(bad, "/health")
        assert exc.value.code == "invalid_url"

    with pytest.raises(AmplifierReachError) as fp_exc:
        tls_context("unix:///tmp/reach.sock", fingerprint="a" * 64)
    assert fp_exc.value.code == "invalid_url"

    with pytest.raises(AmplifierReachError) as fp_req_exc:
        request("unix:///tmp/reach.sock", "/health", fingerprint="a" * 64)
    assert fp_req_exc.value.code == "invalid_url"

    for bad_port in (0, -1, 65536, True, "7331"):
        with pytest.raises(AmplifierReachError) as port_exc:
            request("unix:///tmp/reach.sock", "/health", target_port=bad_port)
        assert port_exc.value.code == "invalid_url"

    with pytest.raises(AmplifierReachError) as tcp_port_exc:
        request("http://127.0.0.1:7331", "/health", target_port=7331)
    assert tcp_port_exc.value.code == "invalid_url"

    missing = tmp_path / "missing.sock"
    with pytest.raises(AmplifierReachError) as get_err:
        request(f"unix://{missing}", "/health", timeout=2)
    assert get_err.value.code == "connection_failed"
    assert get_err.value.details["effect"] == "none"

    with pytest.raises(AmplifierReachError) as post_err:
        request(f"unix://{missing}", "/call", {"method": "system.info"}, timeout=2)
    assert post_err.value.code == "connection_failed"
    assert post_err.value.details["effect"] == "unknown"

    sock_root, sock_path = _short_unix_socket_path()
    stalled = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stalled.bind(str(sock_path))
    stalled.listen(2)
    accepted = []

    def accept_and_stall():
        try:
            conn, _ = stalled.accept()
            accepted.append(conn)
        except OSError:
            pass

    worker = threading.Thread(target=accept_and_stall, daemon=True)
    worker.start()
    try:
        started = time.monotonic()
        with pytest.raises(AmplifierReachError) as timed_out:
            request(f"unix://{sock_path}", "/health", timeout=0.25)
        assert timed_out.value.code == "connection_failed"
        assert time.monotonic() - started < 3.0
    finally:
        for conn in accepted:
            conn.close()
        stalled.close()
        worker.join(1)
        shutil.rmtree(sock_root, ignore_errors=True)


@pytest.mark.parametrize(
    ("content_type", "body"),
    [
        ("text/plain", b"Internal Server Error"),
        ("application/json", b'["oops"]'),
        ("application/json", b'{"detail": "boom"}'),
        ("application/json", b'{"error": "string-not-dict"}'),
        ("application/json", b"null"),
    ],
)
def test_http_500_without_structured_error_always_raises_on_tcp_and_unix(content_type, body):
    def _serve_one_http_500(listener):
        conn, _ = listener.accept()
        with conn:
            conn.settimeout(5)
            _read_http_request(conn)
            conn.sendall(
                f"HTTP/1.1 500 Internal Server Error\r\nContent-Type: {content_type}\r\n"
                f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
                + body
            )

    tcp_listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    tcp_listener.bind(("127.0.0.1", 0))
    tcp_listener.listen(2)
    tcp_listener.settimeout(5)
    tcp_port = tcp_listener.getsockname()[1]
    tcp_worker = threading.Thread(target=_serve_one_http_500, args=(tcp_listener,), daemon=True)
    tcp_worker.start()
    try:
        with pytest.raises(AmplifierReachError) as tcp_err:
            request(f"http://127.0.0.1:{tcp_port}", "/health", timeout=5)
        assert tcp_err.value.code == "http_error"
    finally:
        tcp_worker.join(2)
        tcp_listener.close()

    if hasattr(socket, "AF_UNIX"):
        sock_root, sock_path = _short_unix_socket_path()
        unix_listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        unix_listener.bind(str(sock_path))
        unix_listener.listen(2)
        unix_listener.settimeout(5)
        unix_worker = threading.Thread(target=_serve_one_http_500, args=(unix_listener,), daemon=True)
        unix_worker.start()
        try:
            with pytest.raises(AmplifierReachError) as unix_err:
                request(f"unix://{sock_path}", "/health", timeout=5)
            assert unix_err.value.code == "http_error"
        finally:
            unix_worker.join(2)
            unix_listener.close()
            shutil.rmtree(sock_root, ignore_errors=True)


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="AF_UNIX is unavailable on this platform")
def test_unix_socket_rejects_oversized_response(monkeypatch):
    monkeypatch.setattr(transport, "MAX_RESPONSE_BYTES", 128)
    sock_root, sock_path = _short_unix_socket_path()
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(sock_path))
    listener.listen(4)
    listener.settimeout(5)

    def serve_once(body_bytes):
        def run():
            conn, _ = listener.accept()
            with conn:
                conn.settimeout(5)
                _read_http_request(conn)
                conn.sendall(
                    f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    f"Content-Length: {len(body_bytes)}\r\nConnection: close\r\n\r\n".encode()
                    + body_bytes
                )

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        return worker

    try:
        small = b'{"ok": true}'
        worker = serve_once(small)
        assert request(f"unix://{sock_path}", "/health", timeout=5) == {"ok": True}
        worker.join(2)

        oversized = json.dumps({"blob": "x" * 256}).encode()
        worker = serve_once(oversized)
        with pytest.raises(AmplifierReachError) as too_large:
            request(f"unix://{sock_path}", "/health", timeout=5)
        worker.join(2)
        assert too_large.value.code == "response_too_large"
        assert too_large.value.details["max_bytes"] == 128
    finally:
        listener.close()
        shutil.rmtree(sock_root, ignore_errors=True)


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="AF_UNIX is unavailable on this platform")
def test_client_plumbs_target_port_over_unix_and_connect_remote_rejects_unix(tmp_path):
    from amplifier_reach.client import AmplifierReach
    from amplifier_reach.installation import connect_remote

    engine = Engine(tmp_path / "server")
    server = make_server(engine, host="127.0.0.1", port=0, tls=False)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    sock_root, sock_path = _short_unix_socket_path()
    stop_proxy = _start_unix_tcp_forwarder(sock_path, server.server_port)
    url = f"unix://{sock_path}"
    try:
        with pytest.raises(AmplifierReachError) as remote_err:
            connect_remote("remote-caller", [url], "123456", state_dir=tmp_path / "remote")
        assert remote_err.value.code == "invalid_url"

        caller_state = tmp_path / "caller"
        code = engine.store.new_pairing_code()
        client = AmplifierReach.pair(
            url,
            code,
            state_dir=caller_state,
            device="sandbox",
            target_port=server.server_port,
        )
        assert client.target_port == server.server_port
        info = client.call("system.info")
        assert info["device_id"] == engine.store.get("device_id")

        conn_file = tmp_path / "sandbox-conn.json"
        conn_file.write_text(
            json.dumps(
                {
                    "url": url,
                    "token": client.token,
                    "device_id": info["device_id"],
                    "target_port": server.server_port,
                }
            )
        )
        from_file = AmplifierReach.from_connection_file(conn_file)
        assert from_file.call("system.info")["device_id"] == info["device_id"]
    finally:
        stop_proxy()
        shutil.rmtree(sock_root, ignore_errors=True)
        server.shutdown()
        server.server_close()
        engine.close()
