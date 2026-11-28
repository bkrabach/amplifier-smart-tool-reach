"""Small MCP stdio surface; all device work stays in the ordinary library."""

import json
import sys

from reach import __version__
from reach.catalog import methods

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


def run(client):
    for line in sys.stdin:
        try:
            message = json.loads(line)
            if "id" not in message:
                continue
            method = message.get("method")
            if method == "initialize":
                result = {
                    "protocolVersion": message.get("params", {}).get("protocolVersion", "2024-11-05"),
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "reach", "version": __version__},
                }
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "ping":
                result = {}
            elif method == "tools/call":
                params = message["params"]
                arguments = params.get("arguments", {})
                name = params["name"]
                try:
                    if name == "reach_methods":
                        value = {"methods": methods(), "capabilities": client.call("system.capabilities")}
                    elif name == "reach_call":
                        value = client.call(
                            arguments["method"],
                            arguments.get("params"),
                            request_id=arguments.get("request_id"),
                        )
                    elif name == "reach_stop":
                        value = client.stop(arguments.get("scope", "device"))
                    elif name == "reach_resume":
                        value = client.resume(arguments.get("scope", "device"))
                    else:
                        raise ValueError("Unknown Reach tool")
                    result = {"content": content(value)}
                except Exception as error:
                    result = {
                        "isError": True,
                        "content": content(
                            {"error": {"code": getattr(error, "code", "failed"), "message": str(error)}}
                        ),
                    }
            else:
                raise ValueError("Unsupported MCP request")
            reply = {"jsonrpc": "2.0", "id": message["id"], "result": result}
        except Exception as error:
            reply = {
                "jsonrpc": "2.0",
                "id": locals().get("message", {}).get("id"),
                "error": {"code": -32600, "message": str(error)},
            }
        print(json.dumps(reply), flush=True)
