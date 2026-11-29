"""Device companion HTTP API. TLS for remote use; loopback for local use."""

import json
import socket
import ssl
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from urllib.parse import urlsplit

from reach.engine import Engine
from reach.errors import ReachError
from reach.transport import certificate


def json_reply(handler, status, body, content_type="application/json", *, headers=None):
    data = b"" if body is None else json.dumps(body).encode() if content_type == "application/json" else body
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    for name, value in (headers or {}).items():
        handler.send_header(name, value)
    try:
        handler.end_headers()
        handler.wfile.write(data)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        pass  # Disconnected callers inspect mutation receipts before retrying.


def make_server(engine, host="127.0.0.1", port=7331, *, tls=False):
    from reach.mcp_server import handle_http

    class Handler(BaseHTTPRequestHandler):
        def handle(self):
            try:
                super().handle()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass  # A TLS identity probe can disconnect before sending HTTP.

        def log_message(self, *args):
            pass  # Never log pairing material, tokens or task content.

        reply = json_reply

        def do_GET(self):
            if self.path == "/mcp":
                handle_http(self, engine, engine.store.authenticate)
                return
            if self.path == "/health":
                self.reply(200, engine.call("system.info"))
            elif self.path == "/":
                self.reply(
                    200, (Path(__file__).parent / "dashboard.html").read_bytes(), "text/html; charset=utf-8"
                )
            else:
                self.reply(404, {"error": {"code": "not_found", "message": "Unknown Reach endpoint."}})

        def do_DELETE(self):
            if self.path == "/mcp":
                handle_http(self, engine, engine.store.authenticate)
            else:
                self.reply(404, {"error": {"code": "not_found", "message": "Unknown Reach endpoint."}})

        def do_POST(self):
            if self.path == "/mcp":
                handle_http(self, engine, engine.store.authenticate)
                return
            try:
                origin = self.headers.get("Origin")
                if origin and urlsplit(origin).netloc != self.headers.get("Host"):
                    raise ReachError("origin_rejected", "Open the Reach helper directly to send requests.")
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 96 * 1024 * 1024:
                    raise ReachError("invalid_request", "Request body must contain JSON smaller than 96 MiB.")
                body = json.loads(self.rfile.read(length))
                if self.path == "/pair":
                    result = engine.store.pair(body["code"], body.get("name", "Reach caller"))
                else:
                    header = self.headers.get("Authorization", "")
                    token = header.removeprefix("Bearer ") if header.startswith("Bearer ") else ""
                    if not token or not engine.store.authenticate(token):
                        raise ReachError(
                            "unauthorized", "This link is missing or revoked. Pair with the target again."
                        )
                    if self.path == "/pairing":
                        result = {"code": engine.store.new_pairing_code(), "expires_in": 300}
                    elif self.path == "/call":
                        result = engine.call(
                            body["method"], body.get("params"), request_id=body.get("request_id")
                        )
                    else:
                        raise ReachError("not_found", "Unknown Reach endpoint.")
                self.reply(200, result)
            except ReachError as error:
                self.reply(
                    403 if error.code in {"unauthorized", "origin_rejected"} else 409,
                    {"error": error.as_dict()},
                )
            except (KeyError, TypeError, ValueError) as error:
                self.reply(400, {"error": {"code": "invalid_request", "message": str(error)}})
            except Exception as error:
                self.reply(
                    500,
                    {"error": {"code": getattr(error, "code", "operation_failed"), "message": str(error)}},
                )

    return bind_server(Handler, host, port, tls=tls, state_dir=engine.store.path)


class ReachHTTPServer(ThreadingHTTPServer):
    def server_bind(self):
        # HTTPServer otherwise reverse-resolves this address for display metadata.
        # Binding and authenticated device identity do not need a DNS lookup.
        TCPServer.server_bind(self)
        self.server_name = self.server_address[0]
        self.server_port = self.server_address[1]


def bind_server(handler, host, port, *, tls=False, state_dir=None):
    if host not in {"127.0.0.1", "localhost", "::1"} and not tls:
        raise ReachError("tls_required", "Remote listening requires --tls. Local use can bind to 127.0.0.1.")
    server = ReachHTTPServer((host, port), handler)
    server.daemon_threads = True
    server.fingerprint = None
    if tls:
        cert, key, fingerprint = certificate(state_dir)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        server.fingerprint = fingerprint
    return server


def serve(host="127.0.0.1", port=7331, state_dir=None, tls=False, open_browser=False, remote=False):
    engine = Engine(state_dir)
    server = make_server(engine, host, port, tls=tls)
    secondary = None
    if remote:
        if tls or host != "127.0.0.1":
            raise ReachError(
                "invalid_options",
                "--remote adds a TLS listener to the local dashboard. Use the default local host without --tls.",
            )
        secondary = make_server(engine, "0.0.0.0", port + 1, tls=True)
        threading.Thread(target=secondary.serve_forever, daemon=True).start()
    scheme = "https" if tls else "http"
    local_path = engine.store.path / "local-connection.json"
    local = json.loads(local_path.read_text()) if local_path.exists() else {}
    if not local.get("token") or not engine.store.authenticate(local["token"]):
        local = engine.store.pair(engine.store.new_pairing_code(), "This device")
    local.update(url=f"{scheme}://127.0.0.1:{server.server_port}", fingerprint=server.fingerprint)
    local_path.write_text(json.dumps(local))
    local_path.chmod(0o600)
    code = engine.store.new_pairing_code()
    endpoint = secondary or server
    remote_scheme = "https" if (tls or remote) else "http"
    route = f"{remote_scheme}://{socket.gethostname()}:{endpoint.server_port}"
    engine.store.set(
        "connection", {"url": route, "fingerprint": endpoint.fingerprint, "remote": bool(tls or remote)}
    )
    print(
        json.dumps(
            {
                "listening": f"{scheme}://{host}:{server.server_port}",
                "pairing_code": code,
                "remote_url": route,
                "fingerprint": endpoint.fingerprint,
                "expires_in": 300,
            }
        ),
        flush=True,
    )
    if open_browser:
        from reach.dashboard import open_dashboard

        try:
            open_dashboard(local)
        except ReachError as error:
            # A browser launch failure must not take down the usable helper.
            print(json.dumps({"dashboard_error": error.as_dict()}), file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if secondary:
            secondary.shutdown()
            secondary.server_close()
        server.server_close()
        engine.close()
