"""Error replies survive split POST bodies without dispatch or unbounded drains."""

import http.client
import json
import socket
import threading
from email.message import Message
from types import SimpleNamespace

import pytest
from amplifier_reach import server as server_module
from amplifier_reach.engine import Engine
from amplifier_reach.mcp_server import make_http_server


@pytest.fixture(params=["helper", "adapter"])
def framed_endpoint(tmp_path, request):
    engine = Engine(tmp_path / "state")
    link = engine.store.pair(engine.store.new_pairing_code(), "Framing test")
    if request.param == "helper":
        server = server_module.make_server(engine, port=0)
        token = link["token"]
    else:
        token = "private-adapter-fixture-" + "x" * 40
        token_file = tmp_path / "token"
        token_file.write_text(token)
        client = SimpleNamespace(token=link["token"], state_dir=tmp_path,
                                 call=engine.for_link(link["link_id"]).call)
        server = make_http_server(client, token_file, port=0)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield server, token, engine
    finally:
        server.shutdown()
        server.server_close()
        worker.join(2)
        engine.close()


def request_headers(port, token, length, extra="", *, authorized=True):
    authorization = "Authorization: Bearer " + token + "\r\n" if authorized else ""
    return (
        f"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
        + authorization
        + "Accept: application/json, text/event-stream\r\nContent-Type: application/json\r\n"
        + f"Content-Length: {length}\r\n" + extra + "\r\n"
    ).encode()


@pytest.mark.parametrize("rejection,status", [("session", 404), ("auth", 401), ("origin", 403)])
def test_rejected_split_body_is_drained_and_error_response_survives(framed_endpoint, monkeypatch, rejection, status):
    server, token, engine = framed_endpoint
    draining = threading.Event()
    drains = []
    consume = server_module._consume_body

    def observed(handler, *, retain, timeout):
        if not retain:
            draining.set()
        result = consume(handler, retain=retain, timeout=timeout)
        drains.append((retain, result, handler._request_body_remaining))
        return result

    monkeypatch.setattr(server_module, "_consume_body", observed)
    monkeypatch.setattr(server_module, "REJECT_DRAIN_SECONDS", 2)
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "amplifier_reach_interrupt", "arguments": {"scope": "must-not-run"},
    }, "padding": "x" * 180000}).encode()
    extra = {"session": "Mcp-Session-Id: foreign-session\r\n",
             "origin": "Origin: https://unrelated.example\r\n", "auth": ""}[rejection]
    with socket.create_connection(server.server_address, timeout=5) as connection:
        connection.sendall(request_headers(server.server_port, token, len(body), extra,
                                           authorized=rejection != "auth"))
        # Force the rejection path to run before the body arrives. An immediate
        # close here is the Windows reset bug; no timing-based request retry.
        assert draining.wait(2)
        connection.sendall(body)
        response = http.client.HTTPResponse(connection)
        response.begin()
        assert response.status == status
        assert response.getheader("Connection") == "close"
        assert json.loads(response.read())["error"]
    assert drains == [(False, None, 0)]  # discarded in chunks, never retained/parsed
    assert engine.store.status("must-not-run")["generation"] == 0


def test_rejection_cannot_wait_indefinitely_for_missing_body(framed_endpoint, monkeypatch):
    server, token, _ = framed_endpoint
    monkeypatch.setattr(server_module, "REJECT_DRAIN_SECONDS", 0.05)
    with socket.create_connection(server.server_address, timeout=3) as connection:
        connection.sendall(request_headers(server.server_port, token, 1000, authorized=False) + b"{")
        response = http.client.HTTPResponse(connection)
        response.begin()
        assert response.status == 401
        assert json.loads(response.read())["error"]


@pytest.mark.parametrize("framing", [
    [("Content-Length", "12"), ("Content-Length", "12")],
    [("Content-Length", str(server_module.MAX_BODY + 1))],
    [("Content-Length", "-1")],
    [("Content-Length", "+12")],
    [("Content-Length", "1_000")],
    [("Content-Length", "１２")],
    [("Content-Length", "9" * 5000)],
    [("Content-Length", "invalid")],
    [("Transfer-Encoding", "chunked"), ("Content-Length", "12")],
])
def test_ambiguous_or_oversize_rejection_does_not_read_body(framing):
    headers = Message()
    for key, value in framing:
        headers[key] = value

    def forbidden(*args):
        raise AssertionError("Invalid framing must not drain or allocate its declared body")

    handler = SimpleNamespace(headers=headers, rfile=SimpleNamespace(read1=forbidden))
    server_module.discard_request_body(handler)


def test_truncated_authorized_body_returns_no_dispatch_error(framed_endpoint):
    server, token, engine = framed_endpoint
    with socket.create_connection(server.server_address, timeout=3) as connection:
        connection.sendall(request_headers(server.server_port, token, 1000) + b"{")
        connection.shutdown(socket.SHUT_WR)
        response = http.client.HTTPResponse(connection)
        response.begin()
        assert response.status == 400
        assert "no operation was dispatched" in json.loads(response.read())["error"]["message"]
    assert engine.store.status("device")["generation"] == 0
