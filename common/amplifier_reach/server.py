"""Device companion HTTP API. TLS for remote use; loopback for local use."""

import json
import socket
import ssl
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from urllib.parse import urlsplit

from amplifier_reach.engine import Engine
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.state import write_durable
from amplifier_reach.transport import certificate

MAX_BODY = 96 * 1024 * 1024
BODY_READ_SECONDS = 30.0
REJECT_DRAIN_SECONDS = 0.5
# Per read, for a remote connection to complete TLS and send its request line and headers.
CONNECTION_START_SECONDS = 10.0


def request_body_length(handler):
    lengths = handler.headers.get_all("Content-Length", [])
    if handler.headers.get("Transfer-Encoding") or len(lengths) != 1:
        raise AmplifierReachError("invalid_request", "Supply one Content-Length; chunked bodies are unsupported.")
    raw = lengths[0].strip()
    try:
        length = int(raw) if raw.isascii() and raw.isdecimal() else -1
    except ValueError:
        length = -1  # Includes Python's bound on excessively long integers.
    if not 0 < length <= MAX_BODY:
        raise AmplifierReachError("invalid_request", "Request body must contain JSON smaller than 96 MiB.")
    return length


def _consume_body(handler, *, retain, timeout):
    remaining = getattr(handler, "_request_body_remaining", None)
    if remaining is None:
        remaining = request_body_length(handler)
    handler._request_body_remaining = remaining
    chunks = []
    previous_timeout = handler.connection.gettimeout()
    deadline = time.monotonic() + timeout
    try:
        while handler._request_body_remaining:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("Request body deadline expired")
            handler.connection.settimeout(left)
            chunk = handler.rfile.read1(min(65536, handler._request_body_remaining))
            if not chunk:
                raise EOFError("Request body ended before Content-Length")
            handler._request_body_remaining -= len(chunk)
            if retain:
                chunks.append(chunk)
    finally:
        handler.connection.settimeout(previous_timeout)
    return b"".join(chunks) if retain else None


def read_request_body(handler):
    """Read one bounded body after endpoint preflight; track consumed bytes."""
    try:
        return _consume_body(handler, retain=True, timeout=BODY_READ_SECONDS)
    except (OSError, EOFError) as error:
        raise AmplifierReachError(
            "invalid_request", "Request body was incomplete or timed out; no operation was dispatched."
        ) from error


def discard_request_body(handler):
    """Avoid a TCP reset hiding a header rejection, without trusting its sender.

    Closing with unread POST bytes can discard the response on Windows. Drain
    only unambiguous bounded framing, in small chunks and under a short absolute
    deadline. No parsing, allocation of the complete body, or device dispatch.
    """
    try:
        _consume_body(handler, retain=False, timeout=REJECT_DRAIN_SECONDS)
    except (AmplifierReachError, OSError, EOFError):
        pass  # Invalid framing or an uncooperative sender is closed, never drained indefinitely.


def validate_request(handler):
    """Reject ambiguous authorities and cross-origin browser requests before auth."""
    hosts = handler.headers.get_all("Host", [])
    if len(hosts) != 1:
        raise AmplifierReachError("host_rejected", "Supply the Amplifier Reach endpoint's Host header.")
    scheme = "https" if handler.server.fingerprint else "http"
    try:
        parsed = urlsplit(f"{scheme}://{hosts[0]}")
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError:
        raise AmplifierReachError("host_rejected", "Invalid Amplifier Reach Host header.") from None
    if (
        not parsed.hostname
        or parsed.username is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
        or port != handler.server.server_port
    ):
        raise AmplifierReachError("host_rejected", "Host is not this Amplifier Reach endpoint.")
    if scheme == "http" and parsed.hostname.lower() not in {"localhost", "127.0.0.1", "::1"}:
        raise AmplifierReachError("host_rejected", "Local Amplifier Reach requests must use a loopback host.")
    origins = handler.headers.get_all("Origin", [])
    if len(origins) > 1:
        raise AmplifierReachError("origin_rejected", "Supply a single Origin header.")
    if origins:
        try:
            origin = urlsplit(origins[0])
            same = (
                origin.scheme,
                origin.hostname,
                origin.port or (443 if origin.scheme == "https" else 80),
            ) == (scheme, parsed.hostname, port)
        except ValueError:
            same = False
        if not same or origin.username is not None or origin.path or origin.query or origin.fragment:
            raise AmplifierReachError("origin_rejected", "Open the Amplifier Reach helper directly to send requests.")


def json_reply(handler, status, body, content_type="application/json", *, headers=None):
    discard_request_body(handler)
    handler.close_connection = True
    data = b"" if body is None else json.dumps(body).encode() if content_type == "application/json" else body
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Connection", "close")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Referrer-Policy", "no-referrer")
    handler.send_header("X-Content-Type-Options", "nosniff")
    for name, value in (headers or {}).items():
        handler.send_header(name, value)
    try:
        handler.end_headers()
        handler.wfile.write(data)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        pass  # Disconnected callers inspect mutation receipts before retrying.


def make_server(engine, host="127.0.0.1", port=7331, *, tls=False):
    from amplifier_reach.handoff import Handoffs
    from amplifier_reach.mcp_server import handle_http

    if not hasattr(engine, "handoffs"):
        engine.handoffs = Handoffs(engine.store)

    def authenticate(token):
        return engine.store.authenticate(token) or engine.handoffs.authenticate(token)

    class Handler(BaseHTTPRequestHandler):
        def handle(self):
            try:
                super().handle()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass  # A TLS identity probe can disconnect before sending HTTP.

        def parse_request(self):
            try:
                return super().parse_request()
            finally:
                # The head has been read. The body has its own deadline, and a reply may
                # take as long as the work it reports.
                self.connection.settimeout(None)

        def log_message(self, *args):
            pass  # Never log pairing material, tokens or task content.

        reply = json_reply

        def boundary(self):
            try:
                validate_request(self)
                return True
            except AmplifierReachError as error:
                self.reply(403, {"error": error.as_dict()})
                return False

        def mcp(self):
            header = self.headers.get("Authorization", "")
            link_id = authenticate(header[7:]) if header.startswith("Bearer ") else None
            handle_http(self, engine.for_link(link_id), authenticate)

        def do_GET(self):
            if not self.boundary():
                return
            if self.path == "/mcp":
                self.mcp()
                return
            if self.path == "/health":
                self.reply(200, engine.call("system.info"))
            elif self.path == "/":
                self.reply(
                    200, (Path(__file__).parent / "dashboard.html").read_bytes(), "text/html; charset=utf-8"
                )
            else:
                self.reply(404, {"error": {"code": "not_found", "message": "Unknown Amplifier Reach endpoint."}})

        def do_DELETE(self):
            if not self.boundary():
                return
            if self.path == "/mcp":
                self.mcp()
            else:
                self.reply(404, {"error": {"code": "not_found", "message": "Unknown Amplifier Reach endpoint."}})

        def do_POST(self):
            if not self.boundary():
                return
            if self.path == "/mcp":
                self.mcp()
                return
            try:
                if self.headers.get_content_type() != "application/json":
                    raise AmplifierReachError("invalid_request", "Send an application/json request body.")
                body = json.loads(read_request_body(self))
                if self.path == "/pair":
                    result = engine.store.pair(
                        body["code"], body.get("name", "Amplifier Reach caller"), mode=body.get("access_mode")
                    )
                elif self.path == "/handoff/claim":
                    result = engine.handoffs.claim(body.get("handoff"))
                elif self.path == "/browser-extension/exchange":
                    if tls or self.client_address[0] not in {"127.0.0.1", "::1"}:
                        raise AmplifierReachError(
                            "access_denied", "The browser companion connects through the local helper only."
                        )
                    broker = engine.browsers().extension
                    header = self.headers.get("Authorization", "")
                    if not header.startswith("Bearer ") or not broker.authorize(header[7:]):
                        raise AmplifierReachError(
                            "unauthorized", "The browser companion connection is not authorized."
                        )
                    result = broker.exchange(body)
                else:
                    header = self.headers.get("Authorization", "")
                    token = header.removeprefix("Bearer ") if header.startswith("Bearer ") else ""
                    link_id = authenticate(token) if token else None
                    if not link_id:
                        raise AmplifierReachError(
                            "unauthorized", "This link is missing or revoked. Pair with the target again."
                        )
                    if self.path == "/handoff":
                        result = engine.handoffs.create(link_id, body.get("section", "workspace"))
                    elif self.path == "/links":
                        if engine.store.link_mode(link_id) != "full-computer":
                            raise AmplifierReachError("access_denied", "Creating an integration link requires full-computer access.")
                        result = engine.store.create_link(body.get("name", "Integration"), mode=body.get("access_mode", "browser-only"))
                    elif self.path == "/pairing":
                        caller_mode = engine.store.link_mode(link_id)
                        mode = body.get("access_mode", caller_mode)
                        if caller_mode == "observe-only":
                            raise AmplifierReachError(
                                "access_denied", "Observe-only connections cannot create pairing codes."
                            )
                        if caller_mode == "browser-only" and mode != "browser-only":
                            raise AmplifierReachError(
                                "access_denied", "This connection can create only browser-only pairings."
                            )
                        result = {
                            "code": engine.store.new_pairing_code(mode=mode),
                            "expires_in": 300,
                            "access_mode": mode,
                        }
                    elif self.path == "/call":
                        result = engine.for_link(link_id).call(
                            body["method"], body.get("params"), request_id=body.get("request_id")
                        )
                    else:
                        raise AmplifierReachError("not_found", "Unknown Amplifier Reach endpoint.")
                self.reply(200, result)
            except AmplifierReachError as error:
                self.reply(
                    403
                    if error.code in {"unauthorized", "origin_rejected", "host_rejected", "access_denied"}
                    else 409,
                    {"error": error.as_dict()},
                )
            except (KeyError, TypeError, ValueError) as error:
                self.reply(400, {"error": {"code": "invalid_request", "message": str(error)}})
            except Exception as error:
                self.reply(
                    500,
                    {"error": {"code": getattr(error, "code", "operation_failed"), "message": str(error)}},
                )

    server = bind_server(Handler, host, port, tls=tls, state_dir=engine.store.path)
    if not tls and host in {"127.0.0.1", "localhost", "::1"}:
        browser = engine.browsers()
        if hasattr(browser, "extension"):
            address = "[::1]" if host == "::1" else "127.0.0.1"
            browser.extension.configure_url(f"http://{address}:{server.server_port}")
    return server


class ReachHTTPServer(ThreadingHTTPServer):
    tls_context = None

    def server_bind(self):
        # HTTPServer otherwise reverse-resolves this address for display metadata.
        # Binding and authenticated device identity do not need a DNS lookup.
        TCPServer.server_bind(self)
        self.server_name = self.server_address[0]
        self.server_port = self.server_address[1]

    def process_request_thread(self, request, client_address):
        # TLS is completed here, in the connection's own thread, so the accept loop only
        # accepts. The time limit stays in force until the handler has read the request's
        # head (Handler.parse_request).
        if self.tls_context is not None:
            try:
                request.settimeout(CONNECTION_START_SECONDS)
                request = self.tls_context.wrap_socket(request, server_side=True)
            except OSError:  # a failed or abandoned handshake, or one that ran out of time
                self.shutdown_request(request)
                return
        super().process_request_thread(request, client_address)


def bind_server(handler, host, port, *, tls=False, state_dir=None):
    if host not in {"127.0.0.1", "localhost", "::1"} and not tls:
        raise AmplifierReachError("tls_required", "Remote listening requires --tls. Local use can bind to 127.0.0.1.")
    server = ReachHTTPServer((host, port), handler)
    server.daemon_threads = True
    server.fingerprint = None
    if tls:
        cert, key, fingerprint = certificate(state_dir)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert, key)
        server.tls_context = context
        server.fingerprint = fingerprint
    return server


def local_connection(engine, url, fingerprint):
    """This device's own link, made again when its file is missing, unreadable or no longer valid."""
    path = engine.store.path / "local-connection.json"
    try:
        local = json.loads(path.read_text())
    except (OSError, ValueError):
        local = None  # A power loss can leave this file empty. That must not keep the helper from starting.
    link_id = engine.store.authenticate(local["token"]) if isinstance(local, dict) and local.get("token") else None
    if not link_id:
        local = engine.store.pair(engine.store.new_pairing_code(), "This device")
        link_id = local["link_id"]
    else:
        # Ensure this device's management link retains full-computer authority across restarts.
        if engine.store.link_mode(link_id) != "full-computer":
            engine.store.update_link(link_id, mode="full-computer", protect_local=False)
        local["link_id"] = link_id
        local["access_mode"] = "full-computer"
    engine.store.set_local_link_id(link_id)
    local.update(url=url, fingerprint=fingerprint)
    write_durable(path, json.dumps(local))
    return local


def serve(host="127.0.0.1", port=7331, state_dir=None, tls=False, open_browser=False, remote=False):
    engine = Engine(state_dir)
    server = make_server(engine, host, port, tls=tls)
    secondary = None
    if remote:
        if tls or host != "127.0.0.1":
            raise AmplifierReachError(
                "invalid_options",
                "--remote adds a TLS listener to the local dashboard. Use the default local host without --tls.",
            )
        secondary = make_server(engine, "0.0.0.0", port + 1, tls=True)
        threading.Thread(target=secondary.serve_forever, daemon=True).start()
    scheme = "https" if tls else "http"
    local = local_connection(engine, f"{scheme}://127.0.0.1:{server.server_port}", server.fingerprint)
    from amplifier_reach.indicator import start_native_indicator

    indicator_process = start_native_indicator(engine.store.path)
    code = engine.store.new_pairing_code()
    endpoint = secondary or server
    remote_scheme = "https" if (tls or remote) else "http"
    route = f"{remote_scheme}://{socket.gethostname()}:{endpoint.server_port}"
    engine.store.set(
        "connection", {"url": route, "fingerprint": endpoint.fingerprint, "remote": bool(tls or remote)}
    )
    from amplifier_reach.installation import running_notice, this_command_text

    print(
        json.dumps(
            {
                "running": True,
                "dashboard_command": this_command_text() + " open",
                "listening": f"{scheme}://{host}:{server.server_port}",
                "pairing_code": code,
                "remote_url": route,
                "fingerprint": endpoint.fingerprint,
                "expires_in": 300,
            }
        ),
        flush=True,
    )
    # The line above is for programs. This one is for the person looking at the window.
    print(running_notice(), file=sys.stderr, flush=True)
    if open_browser:
        from amplifier_reach.dashboard import open_dashboard

        try:
            open_dashboard(local)
        except AmplifierReachError as error:
            # A browser launch failure must not take down the usable helper.
            print(json.dumps({"dashboard_error": error.as_dict()}), file=sys.stderr)
    # A newer release is looked for, and by default installed, while the helper serves. Ending
    # the serving is how an update lets the new version take over.
    engine.updates().serve(remote=bool(tls or remote), port=server.server_port,
                           shutdown=lambda: threading.Thread(target=server.shutdown, daemon=True).start())
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if (
            indicator_process is not None
            and hasattr(indicator_process, "poll")
            and indicator_process.poll() is None
        ):
            indicator_process.terminate()
        if engine.browser is not None and hasattr(engine.browser, "extension"):
            engine.browser.extension.close()
        if secondary:
            secondary.shutdown()
            secondary.server_close()
        server.server_close()
        engine.close()
