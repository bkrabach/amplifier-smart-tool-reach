"""MCP stdio and authenticated Streamable HTTP over the same ordinary operations."""

import json
import secrets
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from amplifier_reach import __version__
from amplifier_reach.catalog import methods
from amplifier_reach.errors import AmplifierReachError, incomplete_result

# Explicit legacy negotiation: the sessionless 2026 revision is not advertised.
PROTOCOL_VERSIONS = ("2025-03-26", "2025-06-18", "2025-11-25")
STDIO_VERSIONS = ("2024-11-05", *PROTOCOL_VERSIONS)
MAX_BODY = 96 * 1024 * 1024

TOOLS = [
    {
        "name": "amplifier_reach_call",
        "description": "Call an ordinary Amplifier Reach operation. Human activity yields automatically. Stop cancels current work; fresh work can proceed after idle and observation without Resume.",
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
        "name": "amplifier_reach_methods",
        "description": "Discover Amplifier Reach methods, parameters and actual device capabilities.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "amplifier_reach_interrupt",
        "description": "Cancel current work in the selected scope and release held input. Reports human_requested; future work is not locked out.",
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
            "serverInfo": {"name": "amplifier-reach", "version": __version__},
        }
    elif method == "tools/list":
        if params.get("cursor"):
            return rpc_error(-32602, "Amplifier Reach tools fit in one page; no cursor is available.", request_id)
        result = {"tools": TOOLS}
    elif method == "ping":
        result = {}
    elif method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str):
            return rpc_error(-32602, "Tool name must be a string.", request_id)
        # Existing saved callers keep working; discovery promotes one current interface.
        aliases = {"reach_call": "amplifier_reach_call", "reach_methods": "amplifier_reach_methods",
                   "reach_stop": "amplifier_reach_interrupt", "amplifier_reach_stop": "amplifier_reach_interrupt"}
        legacy_resume = name in {"reach_resume", "amplifier_reach_resume"}
        name = "amplifier_reach_interrupt" if legacy_resume else aliases.get(name, name) if isinstance(name, str) else name
        tool = next((tool for tool in TOOLS if tool["name"] == name), None)
        if tool is None:
            return rpc_error(-32602, "Unknown Amplifier Reach tool.", request_id)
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
            if name == "amplifier_reach_methods":
                value = {"methods": methods(), "capabilities": client.call("system.capabilities")}
            elif name == "amplifier_reach_call":
                value = client.call(
                    arguments["method"], arguments.get("params"), request_id=arguments.get("request_id")
                )
            elif name == "amplifier_reach_interrupt" and not legacy_resume:
                value = client.call("control.stop", {"scope": arguments.get("scope", "device")})
            else:
                scope = arguments.get("scope", "device")
                state = client.call("control.status", {"scope": scope})
                value = client.call("control.resume", {"scope": scope, "generation": state["generation"]})
            result = {"content": content(value)}
            if incomplete_result(value):
                result["isError"] = True
        except Exception as error:
            details = (
                error.as_dict()
                if isinstance(error, AmplifierReachError)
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
        raise AmplifierReachError("parse_error", "Request body is not valid JSON.") from None


def run(client):
    for line in sys.stdin:
        try:
            reply = dispatch(client, parse_message(line), supported_versions=STDIO_VERSIONS)
        except AmplifierReachError as error:
            reply = rpc_error(-32700, str(error))
        if reply is not None:
            print(json.dumps(reply), flush=True)


def handle_http(handler, client, authenticate):
    """Stateless 2025 Streamable HTTP, JSON responses, no SSE or session IDs.

    Authentication is checked on every request, including discovery. A caller's
    device selection belongs to the adapter, never to a supplied HTTP session id.
    """
    from amplifier_reach.server import validate_request

    try:
        validate_request(handler)
    except AmplifierReachError as error:
        handler.reply(403, rpc_error(-32000, str(error)))
        return
    header = handler.headers.get("Authorization", "")
    token = header[7:] if header.startswith("Bearer ") else ""
    if not token or not authenticate(token):
        handler.reply(
            401,
            rpc_error(-32000, "Missing or revoked Amplifier Reach authorization."),
            headers={"WWW-Authenticate": 'Bearer realm="Amplifier Reach"'},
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
    except AmplifierReachError as error:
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
    """Expose one saved Amplifier Reach connection, retaining its pinned remote TLS route."""
    from amplifier_reach.server import bind_server, json_reply

    path = Path(token_file).expanduser().resolve()

    def current_token():
        try:
            value = path.read_text().strip()
        except OSError:
            return ""
        return value if len(value) >= 32 and value.isascii() and not any(c.isspace() for c in value) else ""

    if not current_token():
        raise AmplifierReachError(
            "invalid_token_file",
            "Provide a private token file containing a random secret of at least 32 characters.",
        )
    if not client.token:
        raise AmplifierReachError("not_linked", "Pair the selected Amplifier Reach device before starting its HTTP MCP adapter.")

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
