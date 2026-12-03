import asyncio
import base64
import io
import json
import queue
import subprocess
import sys
import threading
import time
from collections import deque
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pytest
from amplifier_reach.client import AmplifierReach
from amplifier_reach.engine import Engine
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.mcp_server import PROTOCOL_VERSIONS, dispatch, make_http_server, run
from amplifier_reach.server import make_server


@contextmanager
def running(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)
        assert not thread.is_alive()


@pytest.fixture
def endpoint(tmp_path):
    engine = Engine(tmp_path / "target")
    link = engine.store.pair(engine.store.new_pairing_code(), "MCP test")
    try:
        with running(make_server(engine, port=0)) as server:
            url = f"http://127.0.0.1:{server.server_port}"
            with httpx.Client(
                base_url=url,
                headers={
                    "Authorization": f"Bearer {link['token']}",
                    "Accept": "application/json, text/event-stream",
                },
                trust_env=False,
            ) as http:
                yield engine, link, http, url
    finally:
        engine.close()


def rpc(http, method, params=None, **kwargs):
    return http.post(
        "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}, **kwargs
    )


def value(reply):
    result = reply.json()["result"]
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


@pytest.mark.parametrize("locale_encoding", ["cp1252", "utf-8"])
def test_stdio_decodes_utf8_wire_bytes_independently_of_locale(monkeypatch, locale_encoding):
    expected = "café 漢字 ✓"
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "amplifier_reach_call", "arguments": {"method": "fixture.echo", "params": {"text": expected}}
    }}
    wire = json.dumps(request, ensure_ascii=False).encode("utf-8") + b"\n"
    stdin = io.TextIOWrapper(io.BytesIO(wire), encoding=locale_encoding)
    stdout = io.StringIO()
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", stdout)
    run(SimpleNamespace(call=lambda method, params, **kwargs: params))
    response = json.loads(stdout.getvalue())
    assert not response["result"].get("isError")
    assert json.loads(response["result"]["content"][0]["text"])["text"] == expected


def test_stdio_invalid_utf8_is_reported_and_next_message_is_read(monkeypatch):
    request = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
    wire = b'\x80invalid\n' + json.dumps(request).encode("utf-8") + b"\n"
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(wire), encoding="cp1252"))
    stdout = io.StringIO()
    monkeypatch.setattr(sys, "stdout", stdout)
    run(SimpleNamespace())
    replies = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert replies[0]["error"]["code"] == -32700
    assert replies[1]["id"] == 2 and len(replies[1]["result"]["tools"]) == 3


def test_http_initialize_discover_call_stop_and_restart_session(endpoint):
    engine, link, http, _ = endpoint
    initialized = rpc(http, "initialize", {"protocolVersion": "2025-11-25", "capabilities": {}})
    assert initialized.status_code == 200
    assert initialized.json()["result"]["protocolVersion"] == "2025-11-25"
    assert "mcp-session-id" not in initialized.headers
    ready = http.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert ready.status_code == 202 and ready.content == b""
    listed = rpc(http, "tools/list").json()["result"]["tools"]
    assert {x["name"] for x in listed} == {"amplifier_reach_call", "amplifier_reach_methods", "amplifier_reach_interrupt"}
    info = value(rpc(http, "tools/call", {"name": "amplifier_reach_call", "arguments": {"method": "system.info"}}))
    assert info["device_id"] == link["device_id"]
    assert (
        value(rpc(http, "tools/call", {"name": "amplifier_reach_stop", "arguments": {"scope": "test-window"}}))[
            "reason"
        ]
        == "human_requested"
    )
    # Reconnection retains cancellation epochs but never a persistent lock.
    rpc(http, "initialize", {"protocolVersion": "2025-03-26"})
    assert not engine.store.status("test-window")["stopped"]
    result = value(rpc(http, "tools/call", {"name": "amplifier_reach_resume", "arguments": {"scope": "test-window"}}))
    assert not result["stopped"]
    unknown = rpc(http, "tools/list", headers={"Mcp-Session-Id": "foreign-session"})
    assert unknown.status_code == 404
    # No session is minted or needed after reconnecting.
    assert rpc(http, "tools/list").status_code == 200


@pytest.mark.parametrize("verb", ["post", "get", "delete"])
def test_mcp_requires_auth_and_rejects_foreign_origins_for_every_method(endpoint, verb):
    engine, link, http, _ = endpoint
    request = getattr(http, verb)
    body = {"json": {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}} if verb == "post" else {}
    denied = request("/mcp", headers={"Authorization": ""}, **body)
    assert denied.status_code == 401 and denied.headers["www-authenticate"].startswith("Bearer")
    for origin in ["https://unrelated.example", "null", "http://[broken"]:
        denied = request("/mcp", headers={"Origin": origin}, **body)
        assert denied.status_code == 403
    engine.store.revoke(link["link_id"])
    assert request("/mcp", **body).status_code == 401


def test_http_negotiation_methods_and_error_shapes(endpoint):
    _, _, http, url = endpoint
    assert (
        rpc(http, "initialize", {"protocolVersion": "future-version"}).json()["result"]["protocolVersion"]
        == PROTOCOL_VERSIONS[-1]
    )
    for version in PROTOCOL_VERSIONS:
        assert (
            rpc(http, "tools/list", headers={"MCP-Protocol-Version": version, "Origin": url}).status_code
            == 200
        )
    assert rpc(http, "tools/list", headers={"MCP-Protocol-Version": "2026-07-28"}).status_code == 400
    for verb in [http.get, http.delete]:
        response = verb("/mcp")
        assert response.status_code == 405 and response.headers["allow"] == "POST"
    assert rpc(http, "missing-method").json()["error"]["code"] == -32601
    assert rpc(http, "tools/call", {"name": "no-such-tool"}).json()["error"]["code"] == -32602
    assert (
        rpc(http, "tools/call", {"name": "amplifier_reach_call", "arguments": {"method": []}}).json()["error"]["code"]
        == -32602
    )
    assert rpc(http, "tools/list", headers={"Accept": "text/html"}).status_code == 406
    malformed = http.post("/mcp", content=b"{", headers={"Content-Type": "application/json"})
    assert malformed.status_code == 400 and malformed.json()["error"]["code"] == -32700
    assert http.post("/mcp", content=b"{}", headers={"Content-Type": "text/plain"}).status_code == 415
    batch = http.post("/mcp", json=[{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}])
    assert batch.status_code == 400



def test_caller_method_discovery_preserves_catalog_shape_and_calls_advertised_readiness(endpoint, tmp_path):
    engine, link, http, url = endpoint
    # Catalog/transport qualification is portable; it must not compile or ask
    # for access to the test machine's native helper. Packaged platform smoke
    # separately exercises discovery with the actual native backend.
    engine.backend = SimpleNamespace(
        capabilities=lambda: {"available": False, "reason": "catalog fixture"}, release_inputs=lambda: None
    )
    helper = value(rpc(http, "tools/call", {"name": "amplifier_reach_methods", "arguments": {}}))
    client = AmplifierReach(url, token=link["token"], device_id=link["device_id"], state_dir=tmp_path / "caller")
    message = {"jsonrpc": "2.0", "id": "discover", "method": "tools/call",
               "params": {"name": "amplifier_reach_methods", "arguments": {}}}
    reply = dispatch(client, message)["result"]
    assert not reply.get("isError"), reply
    discovered = json.loads(reply["content"][0]["text"])
    rows = discovered["methods"]
    assert isinstance(rows, list)
    indexed = {row["method"]: row for row in rows}
    assert len(indexed) == len(rows)
    assert all(set(row) == {"method", "description", "arguments", "model_backed"}
               and isinstance(row["arguments"], dict) and row["model_backed"] is False for row in rows)
    helper_names = {row["method"] for row in helper["methods"]}
    assert set(indexed) - helper_names == {"caller.connections", "caller.readiness", "caller.handoff", "caller.wait",
                                           "caller.diagnose"}
    assert discovered["capabilities"] == helper["capabilities"]
    message["params"] = {"name": "amplifier_reach_call", "arguments": {"method": indexed["caller.readiness"]["method"]}}
    ready = dispatch(client, message)["result"]
    assert not ready.get("isError"), ready
    assert json.loads(ready["content"][0]["text"])["device"]["device_id"] == link["device_id"]


def test_stdio_and_http_share_errors_and_notifications_do_not_mutate(monkeypatch):
    class Client:
        def call(self, method, params=None, **kwargs):
            raise AmplifierReachError(
                "outcome_unknown",
                "Inspect the original operation.",
                details={"request_id": "original", "state": "uncertain"},
            )

    call = {
        "jsonrpc": "2.0",
        "id": "x",
        "method": "tools/call",
        "params": {"name": "amplifier_reach_call", "arguments": {"method": "browser.action"}},
    }
    expected = dispatch(Client(), call)
    assert expected["result"]["isError"]
    details = json.loads(expected["result"]["content"][0]["text"])["error"]["details"]
    assert details == {"request_id": "original", "state": "uncertain"}
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(json.dumps(call) + '\n{"jsonrpc":"2.0","method":"notifications/initialized"}\n{\n'),
    )
    output = io.StringIO()
    monkeypatch.setattr("sys.stdout", output)
    run(Client())
    replies = [json.loads(x) for x in output.getvalue().splitlines()]
    assert replies[0] == expected
    assert len(replies) == 2 and replies[1]["id"] is None and replies[1]["error"]["code"] == -32700
    no_id = {k: v for k, v in call.items() if k != "id"}
    assert dispatch(Client(), no_id)["error"]["code"] == -32600


def test_stdio_preserves_2024_negotiation(monkeypatch):
    message = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(message) + "\n"))
    output = io.StringIO()
    monkeypatch.setattr("sys.stdout", output)
    run(None)
    assert json.loads(output.getvalue())["result"]["protocolVersion"] == "2024-11-05"
    assert dispatch(None, message)["result"]["protocolVersion"] == "2025-11-25"


def test_http_cli_starts_for_saved_device_without_exposing_credentials(endpoint, tmp_path, request):
    engine, _, _, url = endpoint
    state = tmp_path / "caller"
    client = AmplifierReach.pair(url, engine.store.new_pairing_code(), device="chosen", state_dir=state)
    token = "private-test-adapter-token-" + "z" * 32
    token_file = tmp_path / "token"
    token_file.write_text(token)
    token_file.chmod(0o600)
    started = time.monotonic()
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            # Preserve the real module entry point, but capture the child's stack
            # if startup crosses the old test's threshold. No product timeout changes.
            "import faulthandler, runpy; faulthandler.dump_traceback_later(15); "
            "runpy.run_module('amplifier_reach', run_name='__main__')",
            "--state-dir",
            str(state),
            "--device",
            "chosen",
            "mcp",
            "--http",
            "--port",
            "0",
            "--token-file",
            str(token_file),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    lines = queue.Queue(maxsize=64)
    captured = {"stdout": deque(maxlen=64), "stderr": deque(maxlen=64)}

    def drain(stream, name):
        try:
            for chunk in iter(lambda: stream.readline(4096), ""):
                captured[name].append(chunk)
                if name == "stdout":
                    try:
                        lines.put_nowait(chunk)
                    except queue.Full:
                        pass
        finally:
            if name == "stdout":
                try:
                    lines.put_nowait(None)
                except queue.Full:
                    pass

    readers = [
        threading.Thread(target=drain, args=(getattr(process, name), name), daemon=True) for name in captured
    ]
    for reader in readers:
        reader.start()

    def redacted(text):
        return text.replace(token, "<adapter-token>").replace(client.token, "<device-token>")

    ready_elapsed = None
    try:
        try:
            line = lines.get(timeout=60)
        except queue.Empty:
            pytest.fail(
                "HTTP MCP adapter did not announce readiness within 60s. "
                f"Child status: {process.poll()}; stderr:\n" + redacted("".join(captured["stderr"]))[-16000:]
            )
        assert line is not None, (
            "Adapter exited before readiness: " + redacted("".join(captured["stderr"]))[-16000:]
        )
        assert token not in line and client.token not in line
        ready = json.loads(line)
        ready_elapsed = time.monotonic() - started
        assert ready["device"] == client.device_id
        with httpx.Client(
            base_url=ready["mcp_url"].removesuffix("/mcp"),
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"},
            trust_env=False,
        ) as http:
            assert (
                value(
                    rpc(http, "tools/call", {"name": "amplifier_reach_call", "arguments": {"method": "system.info"}})
                )["device_id"]
                == client.device_id
            )
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)
        for reader in readers:
            reader.join(3)
            assert not reader.is_alive()
        for name, chunks in captured.items():
            text = "".join(chunks)
            (tmp_path / f"adapter-{name}.log").write_text(redacted(text))
            assert token not in text and client.token not in text
            getattr(process, name).close()
        diagnostic = {
            "readiness_seconds": ready_elapsed,
            "total_seconds": time.monotonic() - started,
            "startup_stack_captured": bool(captured["stderr"]),
            "child_returncode": process.returncode,
        }
        (tmp_path / "adapter-startup.json").write_text(json.dumps(diagnostic))
        reporter = request.config.pluginmanager.get_plugin("terminalreporter")
        if reporter:
            reporter.write_line("HTTP MCP adapter startup: " + json.dumps(diagnostic))
            if captured["stderr"]:
                reporter.write_line(
                    "HTTP MCP child stderr: " + redacted("".join(captured["stderr"]))[-16000:]
                )


@pytest.mark.parametrize("tls", [False, True])
def test_helper_and_adapter_bind_without_reverse_dns(tmp_path, monkeypatch, tls):
    def unexpected_lookup(*args, **kwargs):
        raise AssertionError("Listener startup must not reverse-resolve its address")

    monkeypatch.setattr("socket.getfqdn", unexpected_lookup)
    engine = Engine(tmp_path / "target")
    token_file = tmp_path / "adapter-token"
    token_file.write_text("test-adapter-" + "a" * 32)
    try:
        with running(make_server(engine, host="127.0.0.1", port=0, tls=tls)) as target:
            assert target.server_name == "127.0.0.1"
            assert target.server_port == target.socket.getsockname()[1] > 0
            client = AmplifierReach.pair(
                f"{'https' if tls else 'http'}://127.0.0.1:{target.server_port}",
                engine.store.new_pairing_code(),
                fingerprint=target.fingerprint,
                state_dir=tmp_path / "caller",
            )
            assert client.call("system.info")["device_id"] == client.device_id
            with running(make_http_server(client, token_file, port=0)) as adapter:
                assert adapter.server_name == "127.0.0.1"
                assert adapter.server_port == adapter.socket.getsockname()[1] > 0
                with httpx.Client(
                    base_url=f"http://127.0.0.1:{adapter.server_port}",
                    headers={
                        "Authorization": "Bearer " + token_file.read_text(),
                        "Accept": "application/json, text/event-stream",
                    },
                    trust_env=False,
                ) as http:
                    assert (
                        value(
                            rpc(
                                http,
                                "tools/call",
                                {"name": "amplifier_reach_call", "arguments": {"method": "system.info"}},
                            )
                        )["device_id"]
                        == client.device_id
                    )
    finally:
        engine.close()


def test_caller_adapter_uses_pinned_remote_connection_and_rotatable_auth(tmp_path):
    engine = Engine(tmp_path / "target")
    link = engine.store.pair(engine.store.new_pairing_code(), "adapter caller")
    token_file = tmp_path / "adapter-token"
    token_file.write_text("a" * 40)
    token_file.chmod(0o600)
    try:
        with running(make_server(engine, port=0, tls=True)) as target:
            client = AmplifierReach(
                f"https://127.0.0.1:{target.server_port}",
                token=link["token"],
                fingerprint=target.fingerprint,
                state_dir=tmp_path / "caller",
            )
            with pytest.raises(AmplifierReachError, match="Remote listening requires"):
                make_http_server(client, token_file, host="0.0.0.0", port=0)
            with running(make_http_server(client, token_file, port=0)) as adapter:
                with httpx.Client(
                    base_url=f"http://127.0.0.1:{adapter.server_port}",
                    headers={
                        "Authorization": "Bearer " + "a" * 40,
                        "Accept": "application/json, text/event-stream",
                    },
                    trust_env=False,
                ) as http:
                    assert (
                        value(
                            rpc(
                                http,
                                "tools/call",
                                {"name": "amplifier_reach_call", "arguments": {"method": "system.info"}},
                            )
                        )["device_id"]
                        == link["device_id"]
                    )
                    token_file.write_text("b" * 40)
                    assert rpc(http, "tools/list").status_code == 401
                    http.headers["Authorization"] = "Bearer " + "b" * 40
                    assert rpc(http, "tools/list").status_code == 200
                    engine.store.revoke(link["link_id"])
                    denied = rpc(
                        http, "tools/call", {"name": "amplifier_reach_call", "arguments": {"method": "system.info"}}
                    ).json()["result"]
                    assert (
                        denied["isError"]
                        and json.loads(denied["content"][0]["text"])["error"]["code"] == "unauthorized"
                    )
                    token_file.unlink()
                    assert rpc(http, "tools/list").status_code == 401
    finally:
        engine.close()


@pytest.mark.asyncio
async def test_official_sdk_http_client_initialize_list_call_and_image(endpoint):
    # Installed through the locked Agent dependency; use its actual HTTP client.
    import httpx2
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    _, link, _, url = endpoint
    # The SDK's own client waits 30 s, and 300 s on a read. A bare client gives up on a
    # read after 5 s, which a browser launch on a slow machine can exceed.
    async with httpx2.AsyncClient(
        headers={"Authorization": f"Bearer {link['token']}"},
        trust_env=False,
        timeout=httpx2.Timeout(30, read=300),
    ) as http:
        async with streamable_http_client(url + "/mcp", http_client=http) as transport:
            async with ClientSession(transport[0], transport[1]) as session:
                initialized = await asyncio.wait_for(session.initialize(), 10)
                assert initialized.server_info.name == "amplifier-reach"
                listed = await session.list_tools()
                assert {tool.name for tool in listed.tools} == {"amplifier_reach_call", "amplifier_reach_methods", "amplifier_reach_interrupt"}
                result = await session.call_tool("amplifier_reach_call", {"method": "system.info"})
                assert not result.is_error
                assert json.loads(result.content[0].text)["device_id"] == link["device_id"]

                async def call(method, params=None):
                    response = await session.call_tool(
                        "amplifier_reach_call", {"method": method, "params": params or {}}
                    )
                    assert not response.is_error, response
                    return json.loads(response.content[0].text), response

                opened, _ = await call("browser.open", {"headless": True})
                target = opened["result"]["target"]
                try:
                    await call(
                        "browser.action",
                        {
                            "target": target,
                            "action": "eval",
                            "params": {
                                "expression": "html => document.body.innerHTML=html",
                                "arg": "<input id=name><button onclick=\"document.title=document.querySelector('input').value\">Save</button>",
                            },
                        },
                    )
                    await call(
                        "browser.action",
                        {
                            "target": target,
                            "action": "type",
                            "params": {"selector": "#name", "text": "HTTP MCP verified"},
                        },
                    )
                    await call(
                        "browser.action",
                        {"target": target, "action": "click", "params": {"selector": "button"}},
                    )
                    observed, response = await call("browser.observe", {"target": target})
                    assert observed["title"] == "HTTP MCP verified"
                    image = next(x for x in response.content if x.type == "image")
                    assert image.mime_type == "image/png" and base64.b64decode(image.data).startswith(
                        b"\x89PNG"
                    )
                finally:
                    await call("browser.close", {"target": target})


def test_http_mutation_retry_keeps_request_identity(endpoint, tmp_path):
    _, _, http, _ = endpoint
    destination = tmp_path / "owned-output"
    arguments = {
        "method": "files.write",
        "params": {"path": str(destination), "base64": base64.b64encode(b"first").decode()},
        "request_id": "same-operation",
    }
    first = value(rpc(http, "tools/call", {"name": "amplifier_reach_call", "arguments": arguments}))
    destination.write_text("later state")
    repeated = value(rpc(http, "tools/call", {"name": "amplifier_reach_call", "arguments": arguments}))
    assert first == repeated and destination.read_text() == "later state"
    arguments["params"]["base64"] = base64.b64encode(b"different").decode()
    conflict = rpc(http, "tools/call", {"name": "amplifier_reach_call", "arguments": arguments}).json()["result"]
    assert conflict["isError"]
    assert json.loads(conflict["content"][0]["text"])["error"]["code"] == "request_conflict"
