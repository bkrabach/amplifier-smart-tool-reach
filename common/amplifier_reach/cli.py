"""Thin command-line adapter over Amplifier Reach's library."""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from amplifier_reach import __version__
from amplifier_reach.catalog import CAPABILITIES, manifest, methods, skill
from amplifier_reach.client import AmplifierReach
from amplifier_reach.errors import AmplifierReachError, incomplete_result


class LibraryHelp(argparse.Action):
    def __init__(self, option_strings, dest, *, capability=None, **kwargs):
        super().__init__(option_strings, dest, nargs=0, **kwargs)
        self.capability = capability

    def __call__(self, parser, namespace, values, option_string=None):
        print(skill(self.capability))
        parser.exit()


def _help(parser, capability=None):
    parser.add_argument("-h", action="help", help="Show concise command help")
    parser.add_argument("--help", action=LibraryHelp, capability=capability,
                        help="Show complete installed capability guidance")
    return parser


def _has_saved_connection(state_dir, device: str) -> bool:
    from amplifier_reach.state import state_directory

    root = Path(state_dir or state_directory())
    config_path = root / "connections.json"
    if not config_path.exists():
        return False
    try:
        data = json.loads(config_path.read_text())
        return isinstance(data, dict) and bool(data.get(device))
    except (OSError, ValueError):
        return True


def _run_diagnostics_command(args):
    from amplifier_reach.diagnostics import (
        DEFAULT_HEALTH_TIMEOUT,
        DEFAULT_MAX_ERROR_LINES,
        collect_diagnostics,
    )
    from amplifier_reach.installation import local_client

    diag_kwargs = {}
    if args.health_url is not None:
        diag_kwargs["health_url"] = args.health_url
    if args.health_timeout is not None:
        diag_kwargs["health_timeout"] = args.health_timeout
    if args.max_errors is not None:
        diag_kwargs["max_error_lines"] = args.max_errors
    if args.insecure:
        diag_kwargs["verify_tls"] = False

    has_saved_remote = (not args.local) and (
        bool(args.connection_file)
        or args.device != "default"
        or _has_saved_connection(args.state_dir, args.device)
    )
    try:
        client = (
            local_client(args.state_dir)
            if args.local
            else AmplifierReach.from_connection_file(args.connection_file, state_dir=args.state_dir)
            if args.connection_file
            else AmplifierReach(state_dir=args.state_dir, device=args.device)
        )
        return client.diagnostics(**diag_kwargs)
    except AmplifierReachError as error:
        allow_fallback = (
            args.local and error.code in {"not_running", "not_linked", "connection_failed"}
        ) or (
            not has_saved_remote and error.code in {"not_running", "not_linked"}
        )
        if not allow_fallback:
            raise
        report = collect_diagnostics(
            health_url=args.health_url,
            health_timeout=args.health_timeout if args.health_timeout is not None else DEFAULT_HEALTH_TIMEOUT,
            verify_tls=not args.insecure,
            max_error_lines=args.max_errors if args.max_errors is not None else DEFAULT_MAX_ERROR_LINES,
            state_dir=args.state_dir,
        )
        report["collected_via"] = "local_fallback"
        return report


def _run_links_command(client, args):
    if args.action == "list":
        return client.call("links.list")
    if args.action == "self":
        return client.links_self()
    if args.action == "update":
        if args.access_mode is None and args.name is None:
            raise AmplifierReachError("invalid_options", "Pass --access-mode and/or --name to update a link.")
        return client.update_link(args.link_id, access_mode=args.access_mode, name=args.name)
    if args.action == "revoke":
        if not args.link_id:
            raise AmplifierReachError("invalid_options", "Pass --link-id to revoke a link.")
        return client.call("links.revoke", {"link_id": args.link_id})
    if args.action == "settings":
        setting = True if args.self_service else False if args.no_self_service else None
        return client.link_settings(self_service=setting)
    if args.action == "create":
        if not args.name:
            raise AmplifierReachError("invalid_options", "Pass --name for the new link.")
        if not args.output_file:
            raise AmplifierReachError("invalid_options", "Use --output-file for the private connection credential.")
        descriptor = os.open(args.output_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(descriptor, "w") as output:
                created = client.call(
                    "links.create",
                    {"name": args.name, "access_mode": args.access_mode or "full-computer"},
                )
                saved = {
                    **created,
                    "url": client.url,
                    "fingerprint": client.fingerprint,
                    **({"target_port": client.target_port} if client.target_port is not None else {}),
                }
                json.dump(saved, output)
        except BaseException:
            args.output_file.unlink(missing_ok=True)
            raise
        return {
            "status": "linked",
            "link_id": created["link_id"],
            "name": created["name"],
            "device_id": created["device_id"],
            "access_mode": created["access_mode"],
            "connection_file": str(args.output_file),
        }
    raise AmplifierReachError("invalid_options", f"Unknown links action {args.action!r}.")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        argv = ["serve", "--open", "--remote"]
    if argv and argv[0].startswith("chrome-extension://"):
        from amplifier_reach.browser_host import main as browser_host_main
        return browser_host_main()
    if argv[0] == "update-apply":
        # Started by the helper that is being replaced, from the unpacked new version. Not for a person to run.
        import argparse as _argparse

        from amplifier_reach.updates import apply

        exchange = _argparse.ArgumentParser(prog="amplifier-reach update-apply", add_help=False)
        for name in ("--state-dir", "--installed", "--staged", "--from-version", "--to-version"):
            exchange.add_argument(name, required=True)
        exchange.add_argument("--port", type=int, default=7331)
        exchange.add_argument("--remote", action="store_true")
        exchange.add_argument("--old-pid", type=int, action="append", default=[])
        chosen = exchange.parse_args(argv[1:])
        outcome = apply(installed=chosen.installed, staged=chosen.staged, state_dir=chosen.state_dir,
                        old_pids=chosen.old_pid, from_version=chosen.from_version, to_version=chosen.to_version,
                        remote=chosen.remote, port=chosen.port)
        return 0 if outcome["status"] == "installed" else 1
    if argv[0] == "run-job":
        # Internal: the helper starts this once for each background job (process.start).
        from amplifier_reach.jobs import run_job
        return run_job(argv[1:])
    parser = _help(argparse.ArgumentParser(
        prog="amplifier-reach", description="Use local and remote browsers and computers.", add_help=False
    ))
    parser.add_argument("-V", "--version", action="version", version=__version__)
    parser.add_argument("--state-dir")
    destination = parser.add_mutually_exclusive_group()
    destination.add_argument("--device", default=os.getenv("AMPLIFIER_REACH_DEVICE", os.getenv("REACH_DEVICE", "default")))
    destination.add_argument("--connection-file", type=Path, help="Use a private public enrollment file, without reading saved connection state")
    destination.add_argument("--local", action="store_true", help="Use only this installation's authenticated local helper, ignoring saved remote destinations")
    sub = parser.add_subparsers(dest="command", required=True)
    def command_parser(name, **kwargs):
        return _help(sub.add_parser(name, add_help=False, **kwargs), name)
    connect = command_parser("connect", help=CAPABILITIES["connect"].split(".")[0])
    connect.add_argument("--name")
    connect.add_argument("--access-mode", choices=["observe-only", "browser-only", "full-computer"])
    connect.add_argument("--json", action="store_true")
    connect.add_argument("--prompt", action="store_true")
    connect.add_argument("--to", nargs="+", metavar="ADDRESS")
    connect.add_argument("--code")
    connect.add_argument("--fingerprint")
    for name in ["manifest", "methods", "open", "connections", "readiness"]:
        command_parser(name, help=CAPABILITIES[name].split(".")[0])
    command_parser("diagnose", help=CAPABILITIES["diagnose"].split(".")[0])
    diagnostics = command_parser("diagnostics", help=CAPABILITIES["diagnostics"].split(".")[0])
    diagnostics.add_argument("--json", action="store_true", help="Print the full structured JSON diagnostics payload")
    diagnostics.add_argument("--health-url", help="Override the Amplifier /api/health probe URL")
    diagnostics.add_argument("--health-timeout", type=float, help="Timeout in seconds for the /api/health probe")
    diagnostics.add_argument("--max-errors", type=int, help="Maximum recent redacted error lines to include")
    diagnostics.add_argument(
        "--insecure",
        action="store_true",
        help="Skip TLS certificate verification for loopback self-signed HTTPS health probes",
    )
    wait = command_parser("wait")
    wait.add_argument("--timeout", type=float, default=60)
    wait.add_argument("--since")
    wait.add_argument("--require-native", action="store_true")
    manage = command_parser("manage")
    manage.add_argument("--section", default="workspace", choices=["workspace", "profiles", "access", "connections", "settings"])
    links_cmd = command_parser("links", help=CAPABILITIES["links"].split(".")[0])
    links_cmd.add_argument("action", choices=["list", "self", "update", "create", "revoke", "settings"])
    links_cmd.add_argument("--link-id")
    links_cmd.add_argument("--name")
    links_cmd.add_argument("--access-mode", choices=["observe-only", "browser-only", "full-computer"])
    links_cmd.add_argument("--output-file", type=Path)
    self_service_group = links_cmd.add_mutually_exclusive_group()
    self_service_group.add_argument("--self-service", action="store_true")
    self_service_group.add_argument("--no-self-service", action="store_true")
    installation = command_parser("installation")
    installation.add_argument("action", choices=["inspect", "ensure", "link", "autostart"])
    switch = installation.add_mutually_exclusive_group()
    switch.add_argument("--enable", action="store_true")
    switch.add_argument("--disable", action="store_true")
    installation.add_argument("--executable")
    installation.add_argument("--remote", action="store_true")
    installation.add_argument("--timeout", type=float, default=30)
    installation.add_argument("--port", type=int, default=7331)
    installation.add_argument("--name", default="Integration")
    installation.add_argument("--access-mode", choices=["observe-only", "browser-only", "full-computer"], default="browser-only")
    installation.add_argument("--output-file", type=Path)
    mcp = command_parser("mcp")
    mcp.add_argument("--http", action="store_true")
    mcp.add_argument("--host", default="127.0.0.1")
    mcp.add_argument("--port", type=int, default=7333)
    mcp.add_argument("--tls", action="store_true")
    mcp.add_argument("--token-file")
    server = command_parser("serve")
    server.add_argument("--host", default="127.0.0.1")
    server.add_argument("--port", type=int, default=7331)
    server.add_argument("--tls", action="store_true")
    server.add_argument("--open", action="store_true")
    server.add_argument(
        "--remote",
        action="store_true",
        help="Add encrypted remote access on port+1 while keeping the local dashboard on loopback",
    )
    pairing = command_parser("pair")
    pairing.add_argument("url")
    pairing.add_argument("--code", required=True)
    pairing.add_argument("--fingerprint")
    pairing.add_argument("--name", default="Amplifier Reach caller")
    pairing.add_argument("--access-mode", choices=["observe-only", "browser-only", "full-computer"])
    call = command_parser("call")
    call.add_argument("method")
    call.add_argument("--params", default="{}")
    call.add_argument("--request-id")
    for name in ["interrupt", "stop", "resume"]:
        command = command_parser(name)
        command.add_argument("--scope", default="device")
    perform = command_parser("perform")
    perform.add_argument("instruction")
    perform.add_argument("--target", required=True)
    perform.add_argument("--context", default="null")
    perform.add_argument("--config", default="null")
    decide = command_parser("decide")
    decide.add_argument("request")
    decide.add_argument("--config", default="null")
    setup = command_parser("setup")
    setup.add_argument("component", choices=["browser", "extension", "linux-desktop"])
    try:
        args = parser.parse_args(argv)
    except SystemExit as error:
        return error.code
    try:
        if args.command == "manifest":
            result = manifest()
        elif args.command == "methods":
            result = methods()
        elif args.command == "serve":
            from amplifier_reach.server import serve

            serve(args.host, args.port, args.state_dir, args.tls, args.open, args.remote)
            return 0
        elif args.command == "open":
            from amplifier_reach.dashboard import open_local_dashboard

            result = open_local_dashboard(args.state_dir)
        elif args.command == "pair":
            client = AmplifierReach.pair(
                args.url,
                args.code,
                fingerprint=args.fingerprint,
                name=args.name,
                device=args.device,
                state_dir=args.state_dir,
                access_mode=args.access_mode,
            )
            result = client.call("system.info")
        elif args.command == "connect":
            from amplifier_reach.installation import assistant_prompt, connect, connect_remote

            if args.prompt:
                result = assistant_prompt(args.state_dir)
            elif args.to or args.code or args.fingerprint:
                result = connect_remote(args.name, args.to, args.code, fingerprint=args.fingerprint,
                                        state_dir=args.state_dir, access_mode=args.access_mode)
            else:
                result = connect(args.name, state_dir=args.state_dir, access_mode=args.access_mode or "full-computer")
            if not args.json:
                # This command's reader is an assistant or a person, so it prints prose. --json is for programs.
                print(result["prompt" if args.prompt else "guide"])
                return 0
        elif args.command == "installation":
            from amplifier_reach.installation import (
                autostart,
                ensure_running,
                inspect_installation,
                local_client,
            )

            if (args.enable or args.disable) and args.action != "autostart":
                raise AmplifierReachError("invalid_options", "--enable and --disable belong to installation autostart.")
            if args.action == "inspect":
                result = inspect_installation(args.state_dir, executable=args.executable)
            elif args.action == "autostart":
                if args.port != 7331 or (args.remote and not args.enable):
                    raise AmplifierReachError("invalid_options", "Sign-in starts the helper on its default port; --remote belongs "
                                              "to autostart --enable.")
                result = autostart(args.state_dir, enable=True if args.enable else False if args.disable else None,
                                   remote=args.remote, executable=args.executable)
            elif args.action == "ensure":
                result = ensure_running(args.state_dir, executable=args.executable, remote=args.remote,
                                        timeout=args.timeout, port=args.port)
            else:
                if not args.output_file:
                    raise AmplifierReachError("invalid_options", "Use --output-file for the private integration credential.")
                # Refuse replacement before creating a new separately revocable link.
                descriptor = os.open(args.output_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                try:
                    with os.fdopen(descriptor, "w") as output:
                        connection = local_client(args.state_dir).enroll(args.name, access_mode=args.access_mode)
                        json.dump(connection, output)
                except BaseException:
                    args.output_file.unlink(missing_ok=True)
                    raise
                result = {"status": "linked", **{key: connection[key] for key in ("device_id", "link_id", "access_mode")}}
        elif args.command == "diagnose":
            from amplifier_reach.installation import diagnose, local_client

            client = selection_error = None
            try:
                client = (local_client(args.state_dir) if args.local else
                          AmplifierReach.from_connection_file(args.connection_file, state_dir=args.state_dir) if args.connection_file else
                          AmplifierReach(state_dir=args.state_dir, device=args.device))
            except AmplifierReachError as error:
                selection_error = None if error.code == "not_running" else error
            result = diagnose(client, state_dir=args.state_dir, selection_error=selection_error)
        elif args.command == "diagnostics":
            result = _run_diagnostics_command(args)
            if not args.json:
                from amplifier_reach.diagnostics import format_diagnostics_summary

                print(format_diagnostics_summary(result))
                return 0
        elif args.command == "setup":
            from amplifier_reach.setup import setup

            result = setup(args.component, state_dir=args.state_dir)
        elif args.command == "mcp":
            from amplifier_reach.installation import local_client
            from amplifier_reach.mcp_server import run, serve_http
            client = (local_client(args.state_dir) if args.local else
                      AmplifierReach.from_connection_file(args.connection_file, state_dir=args.state_dir) if args.connection_file else
                      AmplifierReach(state_dir=args.state_dir, device=args.device))
            if args.http:
                if not args.token_file:
                    raise AmplifierReachError(
                        "invalid_options",
                        "HTTP MCP requires --token-file with a private random Bearer secret.",
                    )
                serve_http(client, args.token_file, args.host, args.port, tls=args.tls)
            else:
                if args.token_file or args.tls or args.host != "127.0.0.1" or args.port != 7333:
                    raise AmplifierReachError("invalid_options", "HTTP listener options require --http.")
                run(client)
            return 0
        else:
            from amplifier_reach.installation import local_client
            client = (local_client(args.state_dir) if args.local else
                      AmplifierReach.from_connection_file(args.connection_file, state_dir=args.state_dir) if args.connection_file else
                      AmplifierReach(state_dir=args.state_dir, device=args.device))
            if args.command == "call":
                # "-" reads the parameters from standard input, so a shell's quoting rules cannot damage the JSON.
                params = sys.stdin.buffer.read().decode("utf-8-sig") if args.params == "-" else args.params
                result = client.call(args.method, json.loads(params), request_id=args.request_id)
            elif args.command == "connections":
                result = client.connections()
            elif args.command == "readiness":
                result = client.readiness()
            elif args.command == "wait":
                result = client.wait(timeout=args.timeout, since=args.since, require_native=args.require_native)
            elif args.command == "manage":
                result = client.handoff(args.section)
            elif args.command == "links":
                result = _run_links_command(client, args)
            elif args.command in {"interrupt", "stop"}:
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
        failure = incomplete_result(result)
        if (args.command in {"installation", "readiness"} and isinstance(result, dict) and result.get("ready") is False
                and getattr(args, "action", None) != "autostart"):
            failure = result.get("error") or {"code": "needs_setup", "message": "The requested setup is not ready; inspect its issues before continuing."}
        if args.command == "wait" and not result["ready"]:
            failure = {"code": result["status"], "message": result["message"]}
        if args.command == "diagnose" and not result["ready"]:
            failure = {"code": "attention", "message": "; ".join(
                row["message"] for row in result["findings"] if row["severity"] == "problem")}
        if args.command in {"perform", "decide"} and result.get("status") not in {"completed", "answered"}:
            failure = failure or result.get("error") or {
                "code": result.get("status", "incomplete"),
                "message": "The requested work is incomplete; inspect the partial result on stdout before retrying.",
            }
        if failure:
            print(json.dumps({"error": failure}), file=sys.stderr)
            return 1
        return 0
    except Exception as error:
        details = (
            error.as_dict()
            if isinstance(error, AmplifierReachError)
            else {"code": getattr(error, "code", "failed"), "message": str(error)}
        )
        print(json.dumps({"error": details}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
