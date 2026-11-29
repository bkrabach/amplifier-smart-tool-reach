"""Thin command-line adapter over Reach's library."""

import argparse
import asyncio
import json
import os
import subprocess
import sys

from reach import __version__
from reach.catalog import CAPABILITIES, manifest, methods, skill
from reach.client import Reach
from reach.errors import ReachError


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        argv = ["serve", "--open", "--remote"]
    if "--help" in argv:
        selected = next((x for x in argv if x in CAPABILITIES), None)
        print(skill(selected))
        return 0
    parser = argparse.ArgumentParser(prog="reach", description="Use local and remote browsers and desktops.")
    parser.add_argument("-V", "--version", action="version", version=__version__)
    parser.add_argument("--state-dir")
    parser.add_argument("--device", default=os.getenv("REACH_DEVICE", "default"))
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ["manifest", "methods", "open"]:
        sub.add_parser(name, help=CAPABILITIES[name].split(".")[0])
    mcp = sub.add_parser("mcp")
    mcp.add_argument("--http", action="store_true")
    mcp.add_argument("--host", default="127.0.0.1")
    mcp.add_argument("--port", type=int, default=7333)
    mcp.add_argument("--tls", action="store_true")
    mcp.add_argument("--token-file")
    server = sub.add_parser("serve")
    server.add_argument("--host", default="127.0.0.1")
    server.add_argument("--port", type=int, default=7331)
    server.add_argument("--tls", action="store_true")
    server.add_argument("--open", action="store_true")
    server.add_argument(
        "--remote",
        action="store_true",
        help="Add encrypted remote access on port+1 while keeping the local dashboard on loopback",
    )
    pairing = sub.add_parser("pair")
    pairing.add_argument("url")
    pairing.add_argument("--code", required=True)
    pairing.add_argument("--fingerprint")
    pairing.add_argument("--name", default="Reach caller")
    call = sub.add_parser("call")
    call.add_argument("method")
    call.add_argument("--params", default="{}")
    call.add_argument("--request-id")
    for name in ["stop", "resume"]:
        command = sub.add_parser(name)
        command.add_argument("--scope", default="device")
    perform = sub.add_parser("perform")
    perform.add_argument("instruction")
    perform.add_argument("--target", required=True)
    perform.add_argument("--context", default="null")
    perform.add_argument("--config", default="null")
    decide = sub.add_parser("decide")
    decide.add_argument("request")
    decide.add_argument("--config", default="null")
    setup = sub.add_parser("setup")
    setup.add_argument("component", choices=["browser", "linux-desktop"])
    args = parser.parse_args(argv)
    try:
        if args.command == "manifest":
            result = manifest()
        elif args.command == "methods":
            result = methods()
        elif args.command == "serve":
            from reach.server import serve

            serve(args.host, args.port, args.state_dir, args.tls, args.open, args.remote)
            return 0
        elif args.command == "open":
            from reach.dashboard import open_local_dashboard

            result = open_local_dashboard(args.state_dir)
        elif args.command == "pair":
            client = Reach.pair(
                args.url,
                args.code,
                fingerprint=args.fingerprint,
                name=args.name,
                device=args.device,
                state_dir=args.state_dir,
            )
            result = client.call("system.info")
        elif args.command == "setup":
            if args.component == "browser":
                from reach.browser import browser_selection, configure_browser_cache

                selection = browser_selection()
                if not selection["fallback"]:
                    print(
                        json.dumps({"status": "ready", "browser_selection": selection, "downloaded": False})
                    )
                    return 0
                print(selection["reason"] + " Installing the optional Chromium fallback.", file=sys.stderr)
                from playwright._impl._driver import compute_driver_executable, get_driver_env

                configure_browser_cache()
                executable, driver = compute_driver_executable()
                env = get_driver_env()
                env.setdefault("PLAYWRIGHT_SKIP_BROWSER_GC", "1")
                return subprocess.call([str(executable), str(driver), "install", "chromium"], env=env)
            if not sys.platform.startswith("linux"):
                raise ReachError("unsupported", "Run Linux desktop setup on the selected Linux target.")
            return subprocess.call(
                [
                    "sudo",
                    "apt-get",
                    "install",
                    "-y",
                    "xvfb",
                    "xauth",
                    "openbox",
                    "xdotool",
                    "xprintidle",
                    "scrot",
                    "xclip",
                    "xterm",
                    "xinput",
                    "x11-utils",
                ]
            )
        elif args.command == "mcp":
            from reach.mcp_server import run, serve_http

            client = Reach(state_dir=args.state_dir, device=args.device)
            if args.http:
                if not args.token_file:
                    raise ReachError(
                        "invalid_options",
                        "HTTP MCP requires --token-file with a private random Bearer secret.",
                    )
                serve_http(client, args.token_file, args.host, args.port, tls=args.tls)
            else:
                if args.token_file or args.tls or args.host != "127.0.0.1" or args.port != 7333:
                    raise ReachError("invalid_options", "HTTP listener options require --http.")
                run(client)
            return 0
        else:
            client = Reach(state_dir=args.state_dir, device=args.device)
            if args.command == "call":
                result = client.call(args.method, json.loads(args.params), request_id=args.request_id)
            elif args.command == "stop":
                result = client.stop(args.scope)
            elif args.command == "resume":
                result = client.resume(args.scope)
            elif args.command == "perform":
                result = asyncio.run(
                    client.perform(
                        args.instruction,
                        json.loads(args.target),
                        context=json.loads(args.context),
                        config=json.loads(args.config),
                    )
                )
            elif args.command == "decide":
                result = asyncio.run(client.decide(json.loads(args.request), config=json.loads(args.config)))
        # JSON escapes preserve Unicode titles through redirected Windows code pages.
        print(json.dumps(result, default=str))
        if args.command in {"perform", "decide"}:
            return 0 if result.get("status") in {"completed", "answered"} else 1
        return 0
    except Exception as error:
        details = (
            error.as_dict()
            if isinstance(error, ReachError)
            else {"code": getattr(error, "code", "failed"), "message": str(error)}
        )
        print(json.dumps({"error": details}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
