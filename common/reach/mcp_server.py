"""MCP stdio and authenticated Streamable HTTP over the same ordinary operations."""

import json
import secrets
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlsplit

from reach import __version__
from reach.catalog import methods
from reach.errors import ReachError

# Explicit legacy negotiation: the sessionless 2026 revision is not advertised.
PROTOCOL_VERSIONS = ("2025-03-26", "2025-06-18", "2025-11-25")
STDIO_VERSIONS = ("2024-11-05", *PROTOCOL_VERSIONS)
MAX_BODY = 96 * 1024 * 1024

TOOLS = [
    {
        "name": "reach_call",
        "description": "Call an ordinary Reach operation. Use reach_methods to discover arguments. Human activity yields automatically; do not Resume an explicit Stop without the user's intent.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "method": {"type": "string"},
                "params": {"type": "object"},
                "request_id": {"type": "string"},
            },
            "required": ["method"],
        },
    },
    {
        "name": "reach_methods",
        "description": "Discover Reach methods, parameters and actual device capabilities.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "reach_stop",
        "description": "Persist an explicit Stop for the selected scope.",
        "inputSchema": {"type": "object", "properties": {"scope": {"type": "string"}}},
    },
    {
        "name": "reach_resume",
        "description": "Deliver the user's deliberate go-ahead/Resume to the selected scope. Reads its current Stop generation. Ordinary activity requires no approval or Resume.",
        "inputSchema": {"type": "object", "properties": {"scope": {"type": "string"}}},
    },
]


def content(value):
    images = []

    def walk(item):
        if isinstance(item, dict):
            if "base64" in item and ("mime_type" in item or "media_type" in item):
                images.append(
                    {
                        "type": "image",
                        "data": item["base64"],
                        "mimeType": item.get("mime_type", item.get("media_type")),
                    }
                )
                return {k: v for k, v in item.items() if k != "base64"}
            return {k: walk(v) for k, v in item.items()}
        if isinstance(item, list):
            return [walk(v) for v in item]
        return item

    compact = walk(value)
    return [{"type": "text", "text": json.dumps(compact, default=str)}, *images]


def rpc_error(code, message, request_id=None, **data):
    error = {"code": code, "message": message}
    if data:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def dispatch(client, message, *, supported_versions=PROTOCOL_VERSIONS):
    """Handle one RPC message. Notifications never dispatch device operations."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return rpc_error(-32600, "Expected one JSON-RPC 2.0 object.")
    request_id = message.get("id")
    if "id" in message and (type(request_id) not in (str, int)):
        return rpc_error(-32600, "Request id must be a string or integer.")
    method = message.get("method")
    if not isinstance(method, str) or not method:
        return rpc_error(-32600, "A method is required.", request_id)
    params = message.get("params", {})
    if not isinstance(params, dict):
        return rpc_error(-32602, "Params must be an object.", request_id)
    if "id" not in message:
        if method.startswith("notifications/"):
            return None
        return rpc_error(-32600, "This method requires a request id.")
    if method == "initialize":
        requested = params.get("protocolVersion")
        if not isinstance(requested, str):
            return rpc_error(-32602, "initialize requires protocolVersion.", request_id)
        result = {
            "protocolVersion": requested if requested in supported_versions else supported_versions[-1],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "reach", "version": __version__},
        }
    elif method == "tools/list":
        if params.get("cursor"):
            return rpc_error(-32602, "Reach tools fit in one page; no cursor is available.", request_id)
        result = {"tools": TOOLS}
    elif method == "ping":
        result = {}
    elif method == "tools/call":
        name = params.get("name")
        tool = next((tool for tool in TOOLS if tool["name"] == name), None)
        if tool is None:
            return rpc_error(-32602, "Unknown Reach tool.", request_id)
        arguments = params.get("arguments", {})
        if not isinstance(arguments, dict):
            return rpc_error(-32602, "Tool arguments must be an object.", request_id)
        schema = tool["inputSchema"]
        if set(arguments) - schema["properties"].keys() or any(
            key not in arguments for key in schema.get("required", [])
        ):
            return rpc_error(-32602, "Tool arguments do not match its input schema.", request_id)
        for key, value in arguments.items():
            expected = schema["properties"][key]["type"]
            if (expected == "object" and not isinstance(value, dict)) or (
                expected == "string" and (not isinstance(value, str) or not value)
            ):
                return rpc_error(-32602, f"Invalid {key} argument.", request_id)
        try:
            if name == "reach_methods":
                value = {"methods": methods(), "capabilities": client.call("system.capabilities")}
            elif name == "reach_call":
                value = client.call(
                    arguments["method"], arguments.get("params"), request_id=arguments.get("request_id")
                )
            elif name == "reach_stop":
                value = client.call("control.stop", {"scope": arguments.get("scope", "device")})
            else:
                scope = arguments.get("scope", "device")
                state = client.call("control.status", {"scope": scope})
                value = client.call("control.resume", {"scope": scope, "generation": state["generation"]})
            result = {"content": content(value)}
        except Exception as error:
            details = (
                error.as_dict()
                if isinstance(error, ReachError)
                else {"code": getattr(error, "code", "failed"), "message": str(error)}
            )
            result = {"isError": True, "content": content({"error": details})}
    else:
        return rpc_error(-32601, "Unsupported MCP method.", request_id)
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def parse_message(raw):
    try:
        return json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise ReachError("parse_error", "Request body is not valid JSON.") from None


def run(client):
    for line in sys.stdin:
        try:
            reply = dispatch(client, parse_message(line), supported_versions=STDIO_VERSIONS)
        except ReachError as error:
            reply = rpc_error(-32700, str(error))
        if reply is not None:
            print(json.dumps(reply), flush=True)


def handle_http(handler, client, authenticate):
    """Stateless 2025 Streamable HTTP, JSON responses, no SSE or session IDs.

    Authentication is checked on every request, including discovery. A caller's
    device selection belongs to the adapter, never to a supplied HTTP session id.
    """
    origin = handler.headers.get("Origin")
    scheme = "https" if handler.server.fingerprint else "http"
    if origin:
        try:
            parsed = urlsplit(origin)
        except ValueError:
            handler.reply(403, rpc_error(-32000, "Invalid Origin header."))
            return
        if (
            parsed.scheme != scheme
            or parsed.netloc != handler.headers.get("Host")
            or parsed.username is not None
            or parsed.path
            or parsed.query
            or parsed.fragment
        ):
            handler.reply(403, rpc_error(-32000, "Origin is not this Reach endpoint."))
            return
    header = handler.headers.get("Authorization", "")
    token = header[7:] if header.startswith("Bearer ") else ""
    if not token or not authenticate(token):
        handler.reply(
            401,
            rpc_error(-32000, "Missing or revoked Reach authorization."),
            headers={"WWW-Authenticate": 'Bearer realm="Reach"'},
        )
        return
    if handler.headers.get("Mcp-Session-Id"):
        handler.reply(
            404, rpc_error(-32000, "No MCP sessions are retained. Initialize without a session id.")
        )
        return
    if handler.command != "POST":
        handler.reply(
            405,
            rpc_error(-32000, "Use POST; this endpoint has no SSE stream or session deletion."),
            headers={"Allow": "POST"},
        )
        return
    version = handler.headers.get("MCP-Protocol-Version")
    if version and version not in PROTOCOL_VERSIONS:
        handler.reply(
            400,
            rpc_error(
                -32600, "Unsupported MCP protocol version.", supported_versions=list(PROTOCOL_VERSIONS)
            ),
        )
        return
    accepted = {item.split(";", 1)[0].strip() for item in handler.headers.get("Accept", "").split(",")}
    if not {"application/json", "text/event-stream"} <= accepted:
        handler.reply(406, rpc_error(-32600, "Accept must include application/json and text/event-stream."))
        return
    if handler.headers.get_content_type() != "application/json":
        handler.reply(415, rpc_error(-32600, "Content-Type must be application/json."))
        return
    try:
        if handler.headers.get("Transfer-Encoding"):
            raise ValueError("Transfer-Encoding is unsupported; supply Content-Length.")
        length = int(handler.headers.get("Content-Length", "0"))
        if length <= 0 or length > MAX_BODY:
            raise ValueError("Request body must contain JSON smaller than 96 MiB.")
        message = parse_message(handler.rfile.read(length))
    except ReachError as error:
        handler.reply(400, rpc_error(-32700, str(error)))
        return
    except ValueError as error:
        handler.reply(400, rpc_error(-32600, str(error)))
        return
    reply = dispatch(client, message)
    if reply is None:
        handler.reply(202, None)
    else:
        # Protocol errors remain JSON-RPC responses; device errors are MCP tool results.
        handler.reply(400 if reply.get("error", {}).get("code") == -32600 else 200, reply)


def make_http_server(client, token_file, host="127.0.0.1", port=7333, *, tls=False):
    """Expose one saved Reach connection, retaining its pinned remote TLS route."""
    from reach.server import bind_server, json_reply

    path = Path(token_file).expanduser().resolve()

    def current_token():
        try:
            value = path.read_text().strip()
        except OSError:
            return ""
        return value if len(value) >= 32 and value.isascii() and not any(c.isspace() for c in value) else ""

    if not current_token():
        raise ReachError(
            "invalid_token_file",
            "Provide a private token file containing a random secret of at least 32 characters.",
        )
    if not client.token:
        raise ReachError("not_linked", "Pair the selected Reach device before starting its HTTP MCP adapter.")

    def authenticate(value):
        expected = current_token()
        return bool(expected) and value.isascii() and secrets.compare_digest(expected, value)

    class Handler(BaseHTTPRequestHandler):
        reply = json_reply

        def log_message(self, *args):
            pass

        def request(self):
            if self.path != "/mcp":
                self.reply(404, rpc_error(-32000, "Use the /mcp endpoint."))
                return
            handle_http(self, client, authenticate)

        do_POST = request
        do_GET = request
        do_DELETE = request

    return bind_server(Handler, host, port, tls=tls, state_dir=client.state_dir / "mcp-http")


def serve_http(client, token_file, host="127.0.0.1", port=7333, *, tls=False):
    server = make_http_server(client, token_file, host, port, tls=tls)
    print(
        json.dumps(
            {
                "mcp_url": f"{'https' if tls else 'http'}://{host}:{server.server_port}/mcp",
                "device": client.device_id,
                "fingerprint": server.fingerprint,
                "authentication": "Bearer token from the supplied private token file",
            }
        ),
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
