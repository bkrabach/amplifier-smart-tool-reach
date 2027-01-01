"""Public method descriptions, shared by help and agent adapters."""

import json
import shlex
import subprocess
from pathlib import Path

import yaml

METHODS = {
    "desktop.foreground": ("Read the exact current foreground target without activation, input or capture; returns available=false when it cannot be bound. Use desktop.observe on the returned target for an explicit capture.", {"display": "optional selected Linux X11 display; never inferred from private desktop ordering"}),
    "system.info": ("Installed version, device identity, boot_id (changes only when the device restarts) and helper_started (when this helper process began)", {}),
    "system.connection": ("Pairing route and public TLS fingerprint", {}),
    "system.assistant_prompt": ("The short message a person hands to an assistant on this computer so that it connects itself with the connect command: prompt, program and arguments for this installation", {}),
    "update.status": ("What this helper knows about updates: current and latest version, available, when the release address was last asked (checked) and what went wrong then (problem), automatic and interval_minutes as chosen, state (idle, checking, downloading, waiting for a quiet minute with the package fetched, or installing), can_install with why_not for an installation that cannot replace itself, what stopped the last attempt before anything was changed (install_problem), the outcome of the last installation (last_result) and source when releases are read from another address than the project's", {}),
    "update.check": ("Ask the release address now and return the status. It reads the checksum list that every release publishes at a public download address: no GitHub API and no account", {}),
    "update.settings": ("Choose how updates happen and return the status", {"automatic": "optional true or false: install a newer release by itself once no assistant has worked for a minute (default true)", "interval_minutes": "optional whole number from 15 to 1440: how often the release address is asked (default 60; a day is the longest)"}),
    "update.install": ("Install the newest release now. A packaged installation downloads its system's package, checks it against the release's checksum list (on macOS also that the application is signed by the installed one's developer and notarized), then ends; the new version exchanges the folders, starts, and reloads the companion in connected Edge profiles. State, links and settings stay. If the new version does not answer, the version before it is put back and started. Refused with update_busy while an assistant works, update_unavailable for a source installation or a folder this account cannot replace, update_in_progress while one runs. Returns status installing at once; update.status then says how far it is (state) and, if it stopped, why (install_problem)", {"force": "optional true: install although an assistant is working; its work ends with the helper"}),
    "system.remote_prompt": ("The message a person hands to an assistant on another computer so that it connects itself to this one: where to get the program, then one connect command with this computer's addresses, its certificate fingerprint and a new one-use code that is valid for fifteen minutes. The result also holds addresses, code and fingerprint by themselves, for a host that takes them as fields. Making a new message ends the code of the one before. Refused with remote_access_off while this computer accepts no connections from other computers", {"access_mode": "browser-only (default), observe-only or full-computer: what the assistant may use"}),
    "system.capabilities": ("Actual native and browser capabilities", {}),
    "system.diagnostics": (
        "Collect a single read-only, redacted structured diagnostics payload for the Amplifier installation on this device (platform, Amplifier host install/state/version, OS service status, /api/health probe, Amplifier/Reach processes, Reach status, and bounded redacted error log tail). Full-computer access required; silent and never steals focus",
        {
            "health_url": "optional HTTP/HTTPS URL for the Amplifier /api/health probe (auto-discovered from env/config when omitted)",
            "health_timeout": "optional probe timeout in seconds, 0.5 to 30 (default 3.0)",
            "verify_tls": "optional boolean (default true) for HTTPS health probes; false is permitted only for loopback hosts",
            "max_error_lines": "optional integer 0 to 200 (default 40): maximum redacted error log lines to return",
            "log_tail_bytes": "optional integer 1024 to 524288 (default 65536): tail bytes scanned per log file",
        },
    ),
    "native.request_permissions": (
        "Open native macOS capture/input/data-access setup or request persistent Linux Wayland portal (RemoteDesktop/ScreenCast) access for Amplifier Reach",
        {"kind": "all (default), accessibility, screen_capture, input_monitoring, files_and_folders (macOS) or wayland_portal (Linux)"},
    ),
    "desktop.displays": (
        "List connected displays with display_id, frame, visible_frame, scale, and is_main; macOS CLI visible_frame is full display bounds",
        {},
    ),
    "desktop.targets": ("List desktops and native windows; Linux discovery is best effort, with per-display discovery status and explicit omissions", {}),
    "desktop.observe": (
        "Capture the selected native window, display, or screen region; built-in sensitive-target filtering applies only to observe-only. Check native capabilities: display/region capture and overlay exclusion require macOS 14+; macOS 13 retains window screenshots. Returns refreshed target geometry, cursor position (when available), and monotonic timings",
        {
            "target": "window target object or ID, {kind: 'display', display_id?}, or {kind: 'region', display_id?, rect: {x, y, width, height}}",
            "screenshot": "boolean, default true",
            "accessibility": "boolean, default true (set false for fast visual-only capture)",
            "detail": "optional 'fast' (1x logical downscaled JPEG <=1440px when supported) or 'inspect' (default full-resolution PNG); always use returned width/height/scale_x/scale_y for coordinate mapping",
            "settle_ms": "optional integer 0..5000 (default 0): cancellable UI settle wait before capture, useful as the final step in operations.batch",
            "exclude_window_ids": "optional list of CGWindowID integers to exclude via ScreenCaptureKit SCContentFilter",
            "denylist": "optional list of exact app names (case-insensitive, optional .app suffix), exact window titles, or title:substring selectors; honored in every mode; built-in app/title defaults apply only to observe-only",
        },
    ),
    "desktop.action": (
        "Operate the selected native window, display, or region. Pass the target returned by the latest observation so window geometry changes or closed/occluded targets fail closed with stale_observation (effect: none) and a fresh view instead of acting on stale coordinates",
        {
            "target": "window target object or ID, or for clipboard_capture also {kind: 'display', display_id?} or {kind: 'region', display_id?, rect: {x, y, width, height}}",
            "action": "key, type, click, move, scroll, drag, hold, focus, open, close, clipboard_read, clipboard_write, clipboard_capture or platform UI action",
            "params": "action arguments; system.capabilities reports support. macOS 13+ bounded drag: {from_x,from_y,to_x,to_y,end_target?} in source/destination window-local points, OR coordinate_space:'display' for global top-left Quartz points (negative monitor origins allowed). Optional duration_ms integer 50..5000 (default 350), steps integer 2..120 (default 20), jitter_tolerance_px 0..8 display pixels (default 0). Uses endpoints only; omit all new parameters to preserve legacy x/y/origin/path/duration behavior. hold: {kind:'key',key,modifiers?,duration_ms} or {kind:'mouse',x,y,button?:'left'|'right',coordinate_space?:'window'|'display',duration_ms,jitter_tolerance_px?}; duration_ms required, max 5s. Holds always auto-release; no persistent key/button-down lease. Optional denylist in params refuses exact apps/titles or title:substring on both endpoints; unsupported primitives/filtering fail closed. Jitter uses an operation-wide cumulative physical-motion budget with display scaling; clicks, scroll and keyboard always interrupt. clipboard_read returns {status, delivery, text, change_count, types, has_image, image_width?, image_height?}. clipboard_write accepts one of {text}, {image_path}, or {png_base64}; image writes store both PNG and TIFF representations and return {status, delivery, change_count, has_image, image_width, image_height, bytes, sha256}. clipboard_capture captures a window, display, or region target onto the clipboard as PNG and TIFF; accepts optional include_overlays (boolean, default false; when true omits exclude_window_ids while still enforcing denylist), exclude_window_ids, and denylist",
            "denylist": "optional action-level alias of params.denylist for drag/hold/clipboard_capture; explicit filtering applies in every access mode",
            "exclude_window_ids": "optional list of CGWindowID integers to exclude during clipboard_capture unless include_overlays is true",
            "include_overlays": "optional boolean (default false) for clipboard_capture; when true omits exclude_window_ids while still enforcing denylist",
            "wait_seconds": "idle wait, default 10",
            "idle_seconds": "optional required target idle threshold in seconds (0 to 10; omitted uses helper default 2.0). Set 0 for user-requested foreground actions when an idle sensor is available; Stop, work fences and active viewer gestures still apply",
            "work": "work reference from the latest observation; needed once anything on this device has been interrupted",
            "viewer_activity": "optional activity value from control.activity for that direct viewer gesture; native activity and Stop still apply",
        },
    ),
    "browser.profiles": (
        "List connected Edge profiles and, separately, the profiles Edge itself lists (status discovered), without waking tabs. "
        "Every row has name, what a person calls the profile. A listed profile goes by Edge's name for it. A connected one goes by "
        "the label the person gave it in the extension's options, else by Edge's name, else by the account its own browser reports; "
        "connected profiles that nothing tells apart are numbered. Where the helper can read Edge's profile folders it finds which "
        "profile holds each connected companion, however it was loaded: that connected row carries edge_profile and the discovered "
        "row carries companion, with its identity and whether it is connected. Only a connected row can carry account; the accounts "
        "of profiles that are merely listed are not read",
        {"refresh": "optional true: re-check Edge's profile folder after a macOS Files & Folders permission change"},
    ),
    "browser.extension.setup": ("Stage the companion extension and register its native host for the current user", {}),
    "browser.extension.load": (
        "Put the companion into one of the person's Edge profiles for them, so that nobody has to click through Edge's "
        "Extensions page: stages it as browser.extension.setup does, opens one new Edge window in that profile, turns on "
        "Developer mode when needed, loads the staged folder, waits for the profile to connect and closes its window. "
        "When Edge is not yet running in that profile, starting it there makes Edge bring back the profile's previous "
        "windows, as it does whenever the profile starts; they stay open. "
        "It uses this device's screen with ordinary desktop operations and no model, yields to detected human activity and stops on "
        "Interrupt. Supported on Windows and Linux (via AT-SPI2 on an active X11 or Wayland desktop). The result has status connected, or not_finished with reason, message and next "
        "(the steps to finish by hand) plus extension_directory; on other systems reason is unsupported",
        {
            "profile_directory": "profile_directory of a discovered row from browser.profiles; optional when Edge has one profile",
            "wait_seconds": "time allowed for the clicks, 10 to 300, default 75",
        },
    ),
    "browser.targets": ("List connected browser pages", {}),
    "browser.open": (
        "Open a separate browser and page; prefer installed Microsoft Edge, otherwise Playwright Chromium",
        {
            "url": "URL, default about:blank",
            "headless": "boolean, default true",
            "channel": "optional explicit Playwright Chromium-family channel, e.g. msedge or chromium",
            "executable_path": "optional explicit browser executable; full-computer mode only",
            "viewport": "optional {width,height} in CSS pixels",
            "display": "optional X11 display; full-computer mode only",
            "xauthority": "optional X11 authentication file; full-computer mode only",
        },
    ),
    "browser.connect": (
        "Attach to an existing browser's enabled CDP endpoint",
        {"endpoint": "CDP HTTP/WebSocket URL"},
    ),
    "browser.observe": (
        "Read structured page state and optional screenshot. Pass the returned target to follow-up actions so document/activity fences stay bound. If the picture is not taken in time the rest is still returned, with screenshot_error in place of screenshot. Built-in sensitive-host and private/incognito refusal applies only to observe-only",
        {
            "target": "page target",
            "screenshot": "boolean, default true",
            "detail": "optional 'fast' (1x CSS / <=1440px JPEG when supported; visible-tab route uses JPEG without resizing) or 'inspect' (default PNG)",
            "settle_ms": "optional integer 0..5000 (default 0): cancellable UI settle wait before capture, useful as the final step in operations.batch",
            "denylist": "optional list of hostnames to refuse in every mode: exact host or subdomain suffix, never URL path/query or page title",
        },
    ),
    "browser.action": (
        "Run a browser operation",
        {
            "target": "page target",
            "action": "navigate, query, eval, click, type, keys, scroll, profile inventory, captures, archives and diagnostic operations advertised by system.capabilities",
            "params": "nested object of action arguments (do not pass action arguments at top level); examples: click {ref} or {selector} or {x,y}, type {text,ref|selector}, keys {keys}, eval {expression,arg}, query {selector}, screenshot {detail?: 'fast'|'inspect', full_page?: bool}",
            "idle_seconds": "optional required target idle threshold in seconds (0 to 10; omitted uses browser default 1.0). Set 0 for user-requested foreground actions; in-action human overlap, Stop, work fences and active viewer gestures still apply",
            "wait_seconds": "optional idle wait timeout in seconds before refusing a busy target (default 10)",
            "work": "work reference from the latest observation or reobserve_required result; needed once anything on this device has been interrupted",
            "task": "optional durable task identifier for cancellation scoping",
            "viewer_activity": "optional activity value from control.activity for that direct viewer gesture",
        },
    ),
    "browser.close": (
        "Close the selected page, including a tab attached through CDP; this is not a detach operation. "
        "A browser that browser.open started ends, and its profile is removed, when its last page closes",
        {"target": "page target"},
    ),
    "environment.create": (
        "Create or reconnect to a private Linux desktop",
        {
            "name": "stable desktop name",
            "width": "pixels, default 1440",
            "height": "pixels, default 900",
            "retained": "boolean, default true",
        },
    ),
    "environment.list": ("List private Linux desktops and their process state", {}),
    "environment.close": ("Close a selected private desktop and its apps", {"name": "desktop name"}),
    "control.status": ("Read activity and interruption status. Each running operation carries its method, target, when it started and, for a full-computer caller, the link that started it; each running job carries started_by", {"scope": "device, target ID or task:ID"}),
    "control.wait_ready": (
        "Wait without input, then return a fresh observation for replanning",
        {
            "target": "selected target object or ID",
            "route": "desktop or browser",
            "action": "intended action, used only to determine its activity scope",
            "params": "intended action arguments; never dispatched by this method",
            "wait_seconds": "bounded idle wait, 0 to 30 seconds; default 10",
            "generations": "cancellation generation snapshot from a known no-input yielded result",
            "screenshot": "boolean, default true",
        },
    ),
    "control.stop": ("Interrupt current work without blocking future attempts", {"scope": "default device"}),
    "control.resume": (
        "Compatibility no-op; fresh work never requires Resume",
        {"scope": "default device", "generation": "generation from control.status"},
    ),
    "control.begin": ("Observe and bind a new cancellable operation", {"route": "browser or desktop", "target": "selected target", "task": "optional caller task ID"}),
    "operations.batch": ("Run ordered steps and retain executed/skipped/uncertain results", {"steps": "array of {method, params}", "work": "optional work identity from observation", "task": "optional task ID"}),
    "control.activity": ("Mark human viewer interaction so automation yields", {"scope": "target ID"}),
    "operations.get": (
        "Inspect a request before retrying uncertain work",
        {"request_id": "original request ID"},
    ),
    "files.read": ("Read a task file as base64 (up to 64 MiB)", {"path": "path on target device"}),
    "files.write": ("Write a task file on the target", {"path": "path", "base64": "file content"}),
    "files.list": ("List a target directory", {"path": "directory"}),
    "process.run": (
        "Run an ordinary executable on the target and wait for it. At the timeout the program is ended and the error carries the last 64 KiB of stdout and stderr; use process.start for work that outlasts one call",
        {
            "argv": "array of program and arguments; no shell expansion",
            "cwd": "optional directory",
            "timeout": "seconds, default 60",
        },
    ),
    "process.start": (
        "Start a program as a background job that outlives this call, this caller and the helper. The request ID is the job ID: repeating it with the same arguments returns that job's current state and never runs the program again. Output goes straight to files kept with the job",
        {
            "argv": "array of program and arguments; no shell expansion",
            "cwd": "optional directory",
            "task": "optional caller task ID; an Interrupt of scope task:ID cancels this job",
        },
    ),
    "process.status": (
        "Read a job's state from its retained record: starting, running, completed, failed, cancelled, interrupted (the device restarted before it finished) or unknown (its runner ended without a result; the program may still be running). Includes exit status, process ID, and the size and path of each output file",
        {"job": "job ID from process.start"},
    ),
    "process.output": (
        "Read the next piece of a job's stdout and stderr as text, with the job's state. Pass each returned offset to the next call",
        {
            "job": "job ID from process.start",
            "stdout_offset": "byte offset from the previous call, default 0",
            "stderr_offset": "byte offset from the previous call, default 0",
            "max_bytes": "bytes of each stream per call, 4 to 1048576; default 65536",
            "tail": "boolean; read the last max_bytes of each stream instead of from the offsets",
        },
    ),
    "process.wait": (
        "Wait until a job ends or the timeout passes, then return its state and next output like process.output. A job still running at the timeout is not an error; call again with the returned offsets",
        {
            "job": "job ID from process.start",
            "timeout": "seconds, 0 to 120; default 30",
            "stdout_offset": "byte offset from the previous call, default 0",
            "stderr_offset": "byte offset from the previous call, default 0",
            "max_bytes": "bytes of each stream per call; default 65536",
        },
    ),
    "process.cancel": (
        "End a job's program and the processes in its group, then report the job's state under state. cancellation is requested, not_needed (the job had already ended) or unavailable (its status is unknown: no runner is left to end the program)",
        {"job": "job ID from process.start", "timeout": "seconds to wait for the program to end, 0 to 120; default 10"},
    ),
    "process.list": ("List the jobs kept on this device with their current state, oldest first", {}),
    "process.remove": (
        "Delete an ended job's record and output. Ended jobs are otherwise kept for seven days",
        {"job": "job ID from process.start"},
    ),
    "links.list": ("List linked callers without secrets, each with local (true for this device's own management link) and last_used (null when not yet used)", {}),
    "links.self": ("Inspect the calling link's own identity, name, access_mode, timestamps and whether assistant self-service is enabled on this device", {}),
    "links.create": (
        "Create a new separately revocable named link without a pairing code; requires full-computer access. Refused inside operations.batch so tokens are never persisted in operation receipts. For CLI/shell callers prefer `amplifier-reach links create --output-file PATH` so credentials stay in a 0600 file and off stdout",
        {
            "name": "display name for the new link (string; 'This device' is reserved)",
            "access_mode": "observe-only, browser-only (default) or full-computer",
        },
    ),
    "links.update": (
        "Update an assistant link's access_mode and/or name in place without replacing its credential; refused inside operations.batch and cannot modify this device's own management link. Full-computer callers may update any assistant link. When assistant self-service is off: browser-only callers may rename themselves or narrow to observe-only, while observe-only callers cannot mutate links. When assistant self-service is on: any connected assistant may change its own access_mode (including to full-computer) and name",
        {
            "link_id": "optional ID from links.list or links.self; omit to update the calling link",
            "access_mode": "optional observe-only, browser-only or full-computer",
            "name": "optional new display name (string; 'This device' is reserved)",
        },
    ),
    "links.settings": (
        "Read or update device-wide link management settings (requires full-computer access; refused inside operations.batch)",
        {
            "self_service": "optional true or false: allow any connected assistant to change its own access mode (including to full-computer) and name in place",
        },
    ),
    "links.revoke": ("Revoke an assistant link including existing connections; refuses revoking this device's own management link and is refused inside operations.batch", {"link_id": "ID from links.list"}),
}


def manifest():
    raw = (Path(__file__).parent / "SMART_TOOL.md").read_text()
    _, frontmatter, body = raw.split("---", 2)
    return {**yaml.safe_load(frontmatter), "body": body.strip()}


def methods():
    return [
        {"method": name, "description": desc, "arguments": arguments, "model_backed": False}
        for name, (desc, arguments) in METHODS.items()
    ]


def assistant_guide(*, name, access_mode, program, connection_file, device, windows, here=True):
    """What an assistant needs to start using a computer through its own link: `connect` prints this.

    ``here`` is false when the assistant runs on another computer than the one it uses.
    """
    that = "this computer" if here else "that computer"
    base = [*program, "--connection-file", str(connection_file)]

    def shell(*arguments):
        if windows:
            return "& " + subprocess.list2cmdline([*base, *arguments])
        return shlex.join([*base, *arguments])

    observer = access_mode == "observe-only"
    example = '{}' if observer else '{"url": "https://example.com"}'
    example_method = "browser.targets" if observer else "browser.open"
    piped = (f"'{example}' | {shell('call', example_method, '--params', '-')}" if windows
             else f"echo '{example}' | {shell('call', example_method, '--params', '-')}")
    entry = json.dumps({"amplifier-reach": {"command": base[0], "args": [*base[1:], "mcp"]}}, indent=2)
    launch = (subprocess.list2cmdline if windows else shlex.join)([*base, "mcp"])
    full = access_mode == "full-computer"
    look = ("browser.targets lists the browser pages you can use, desktop.targets the app windows" if full or observer
            else "browser.targets lists the browser pages you can use")
    scope = "read-only browser and desktop observation" if observer else (
        "its browser, apps, files and programs" if full else "its browser only"
    )
    return "\n".join([
        f'Amplifier Reach: you are connected to {device} as "{name}" '
        f'({scope}).',
        f"The person at {that} sees that name beside what you do and can disconnect it at any time.",
        "",
        "Your connection is this program with these leading arguments. The file is your credential: keep it private.",
        "  " + json.dumps(base),
        "",
        "1. Check that it works",
        "   " + shell("call", "system.info"),
        f"   It answers with {that}'s hostname, platform and the Amplifier Reach version.",
        "",
        "2. Choose how you call it",
        "   As an MCP server over stdio, if you can register one:",
        *("   " + line for line in entry.splitlines()),
        "   If you are one of these, your own command registers it for the person, for all their projects:",
        "     Claude Code:        claude mcp add --scope user amplifier-reach -- " + launch,
        "     Codex:              codex mcp add amplifier-reach -- " + launch,
        "     GitHub Copilot CLI: copilot mcp add amplifier-reach -- " + launch,
        "   Codex's entry also serves the ChatGPT desktop app, and Copilot CLI's the GitHub Copilot app.",
        "   A server added this way is usually there from your next session; tell the person if you must be restarted.",
        "   With any other host, give its own way of adding a server that command and those arguments.",
        ("   Use amplifier_reach_methods (discovery) and amplifier_reach_call (read-only calls)."
         if observer else "   You get three tools: amplifier_reach_methods (what you can do), amplifier_reach_call (do one thing)"),
        ("   Observe-only allows only discovery, observation and status reads; input and administration are refused."
         if observer else "   and amplifier_reach_interrupt (stop your work)."),
        "   Or from a shell, with nothing to register. --params - reads the JSON parameters from standard input,",
        "   which avoids quoting trouble" + (". These lines are for PowerShell; in cmd.exe leave out the leading &:" if windows else ":"),
        "   " + shell("methods"),
        "   " + piped,
        "",
        "3. How to work",
        f"   - Look first: {look}; system.capabilities says what {that} can do.",
        "   - browser.targets holds the browsers you opened and the tabs of the person's connected Edge profiles.",
        "     An empty list means there are none of either yet; it says nothing about other browsers they have open.",
        *(["   - Read existing targets with browser.observe or desktop.observe; desktop.displays lists display geometry.",
           "   - Built-in sensitive-app/host and private-tab filtering is active. Unsupported capture/filtering is refused."]
          if observer else [
              "   - For web work open your own browser with browser.open, unless the person asked for their own signed-in",
              "     Edge. browser.profiles lists their Edge profiles and says which are connected; only those can be used."
              + (" On Windows browser.extension.load connects one for them." if full else ""),
              "   - Observe, act, observe again" + (" (browser.observe, desktop.observe)." if full else " (browser.observe).")
              + " An action reported as dispatched is not yet a result.",
              "   - The person's keyboard and mouse come first. When an action is refused because they are active, wait,",
              "     observe again and continue. Do not ask them to approve it again.",
              "   - control.stop cancels your own running work."
              + (" process.start runs a long program in the background; process.run waits for a short one." if full else ""),
          ]),
        *([] if full or observer else ["   - This connection is browser only: desktop, file and program operations are refused."]),
        "   - Self-service: call links.self to inspect your link and whether assistant self-service is enabled; call links.update (without link_id) to adjust your own access mode or name when allowed.",
        "   - The complete reference: " + (subprocess.list2cmdline if windows else shlex.join)([*program, "--help"]),
        "",
        f"4. Then tell the person, in one sentence, that you are connected to Amplifier Reach on {device}.",
    ])


def skill(capability=None):
    data = manifest()
    body = data["body"]
    if capability:
        body = f"# amplifier-reach {capability}\n\n" + CAPABILITIES[capability]
    return (
        f'<skill_content name="amplifier-reach{("-" + capability) if capability else ""}">\n'
        f"Skill directory: {Path(__file__).parent}\n"
        "Repository: https://github.com/bkrabach/amplifier-smart-tool-reach\n"
        f"Version: {data['version']}\n\n{body}\n\n"
        "Global options go before the capability: --state-dir PATH selects private state; "
        "--device NAME selects a saved connection (default: AMPLIFIER_REACH_DEVICE, legacy REACH_DEVICE, then default). "
        "--local selects only this installation’s authenticated local helper, ignoring saved remote defaults; --connection-file PATH uses a private enrollment result. "
        "-V/--version prints the installed version; -h is the concise summary.\n\n"
        "Each capability has its own skill: amplifier-reach <capability> --help.\n"
        + "\n".join(
            f"- {name} [{'model-backed' if name in {'perform', 'decide'} else 'deterministic'}] — {desc.splitlines()[0]}"
            for name, desc in CAPABILITIES.items()
        )
        + "\n</skill_content>"
    )


CAPABILITIES = {
    "connect": "Connect an assistant, on this computer or with --to on another one. Give it its own named link, which the person can see and disconnect, start the helper quietly if it is not running, and print what the assistant needs to begin: the exact command for this installation, how to register it as an MCP server or call it from a shell, and how to work. --name is the assistant's own name, as the person should see it (required). --access-mode is observe-only, browser-only or full-computer (default full-computer for a new local link; when omitted for an existing local link, preserves its current mode; when specified for an existing local link, updates its mode in place without replacing its credential). Use `links update --name` to rename a link. --json prints the same facts as JSON, with the guide under guide; the credential itself is only ever written to a private file. --prompt prints the short message a person can hand to any assistant so that it runs this command itself. To use another computer, run it where the assistant is with what that computer's Connect an assistant message gives: --to with one or more addresses (the first that answers is used), --code with its one-use code and --fingerprint with its certificate fingerprint; --access-mode may narrow what the code allows, the name gains \"on <this computer>\", and no helper needs to run here. Example: amplifier-reach connect --name \"Codex CLI\".",
    "links": "Inspect, create, update or revoke assistant links and device link settings without re-pairing. Subcommands: self (inspect this caller's own link and self-service status), list (list all links without secrets), update (--link-id ID to target another assistant when full-computer, or omit --link-id to target this caller's own link; --access-mode observe-only|browser-only|full-computer, --name NAME; updates in place without replacing credentials), create (--name NAME --output-file PRIVATE [--access-mode browser-only|observe-only|full-computer]; writes credential exclusively to a 0600 file and prints only identity), revoke (--link-id ID), settings (read or set --self-service / --no-self-service to allow connected assistants to change their own access). Example: amplifier-reach links update --link-id LINK_ID --access-mode full-computer.",
    "connections": "List saved caller device names, identities and access modes without credentials or network requests. Example: amplifier-reach connections. This does not select another device or assert readiness.",
    "readiness": "Authenticate and inspect the selected helper, capabilities and connected profiles without input or permission prompts. Example: amplifier-reach --device laptop readiness. Returns status, ready, device, capabilities, profiles, issues and target_verified=false; a connection check is not an observed application result.",
    "diagnose": "Report in one place which program this is, what else on PATH answers to its name, and what it reaches. No arguments; global --device, --local, --connection-file and --state-dir select the connection. Example: amplifier-reach diagnose. Returns status (ok or attention), ready, caller {version, command, state_dir}, commands (every amplifier-reach and legacy reach on PATH with path, version and first_on_path), installation (the local helper as installation inspect sees it), autostart (the sign-in entry as installation autostart reports it), helper, boot, desktop and route as wait reports them, and findings. Each finding has code, severity (problem or note), message and a repair that leaves pairings and settings in place: stale_command or newer_command for a program of another version on PATH, two_state_folders, not_linked, unreachable, version_mismatch between caller and helper, other_autostart (a note: sign-in starts a helper with another program or state folder), and native readiness issues. Asking each program on PATH for its version runs it with --version; nothing else is started, changed or sent to a desktop. Exits nonzero when a finding is a problem.",
    "diagnostics": "Collect structured cross-OS diagnostics for the Amplifier host on this computer or a paired remote device. Global --device, --local, --connection-file and --state-dir select the target device. Prints a concise human summary by default; pass --json for the full structured JSON payload (platform, amplifier_host, service, health, processes, reach, recent_errors). Optional flags: --health-url URL, --health-timeout SECONDS, --max-errors N, --insecure (skip TLS verification for loopback HTTPS health probes only). Read-only, silent, and redacts tokens/secrets from log tails, URLs, and command lines. Falls back to direct local collection (stamped with collected_via=local_fallback) only with --local or when no saved remote connection exists and the local helper is not running/linked; saved remote/tunneled/unix connections never silently fall back to local. Example: amplifier-reach --device laptop diagnostics --json.",
    "wait": "Wait, within a time limit, for the selected helper to answer, and report each fact separately. --timeout is 0 to 3600 seconds (default 60). --since BOOT_ID is the boot_id from a system.info taken before a restart was requested; the wait then lasts until the helper answers from a different boot. --require-native also waits for a ready native desktop. Example: amplifier-reach --device laptop call system.info (keep boot_id), request the restart however that device is restarted, then amplifier-reach --device laptop wait --since BOOT_ID --timeout 600. Returns status, ready, message, waited_seconds, helper {reachable, authenticated, version, started}, boot {changed, before, now}, desktop {ready, issues} and route {answered, detail}. An accepted restart request is not a restart: boot.changed is true only when the helper itself answers from a new boot. Status is ready, unreachable, not_restarted, restart_unknown, desktop_not_ready, or the error code of a helper that refused this caller. When the helper does not answer, Amplifier Reach cannot tell a device that is off or still starting from one waiting for sign-in or one without its helper, and says so; route.detail refused means the route's last hop is up with nothing listening. Exits nonzero unless ready. No input is sent and no permission prompt is raised.",
    "manage": "Create a one-use authenticated link to the selected helper. --section is workspace (default), profiles, access, connections or settings. Example: amplifier-reach --device laptop manage --section profiles. Returns url, expires_in, device_id, section and local_only. The ticket expires after 60 seconds; its same-mode browser session expires after 30 minutes or source-link revocation. Treat the URL as a temporary secret. Loopback URLs open only on that computer; remote browsers need normal HTTPS trust. No durable bearer is placed in the URL.",
    "installation": "Inspect or quietly reuse/start the installed local helper; never install, update, stop or replace it. Example: amplifier-reach installation inspect; amplifier-reach installation ensure. Honors --state-dir; --executable selects an installed executable or Mac app; ensure accepts --remote (new listener only), --port (7331 default), --timeout (startup readiness only, 30 seconds default). Uncertain/revoked identity is preserved. installation link --name NAME --access-mode observe-only|browser-only|full-computer --output-file PRIVATE creates a separately revocable link using existing full local authority, refuses overwriting the output file, and prints only its identity. Its default stays browser-only. Inspect links before retrying a lost enrollment response. installation autostart reads whether this user's sign-in starts the helper; --enable turns that on and --disable turns it off (add --remote to --enable for a remote listener). It is off unless enabled. The entry runs the same quiet start as ensure, on its default port and on the same state folder, so the device identity, pairings and settings are kept; nothing is started at the time of the command. A user has one entry: --enable points it at this program and state folder, and --disable removes it whichever installation wrote it, also after that program is gone. Windows uses this user's Run key, macOS a per-user launch agent, Linux the desktop session's autostart folder or, when the user has no desktop session, a systemd user unit; an entry that exists keeps its place until disabled. Returns status, enabled, mechanism, location, state_dir and, when enabled, current (false when the entry is for another program or state folder), remote (whether it also opens the remote listener) and message. Refuses with unsupported_path a path the entry cannot carry: on Linux one with a line break or, in a desktop session, a backslash, dollar sign or backtick; on Windows a command longer than 260 characters. Windows Startup apps and macOS Login Items each have their own switch that can turn the entry off; this command does not read those switches. Example: amplifier-reach installation autostart --enable --remote. Signing in remains the person's step; nothing unlocks or signs in the device.",
    "manifest": "Print installed Smart Tool metadata as JSON. No arguments. Example: amplifier-reach manifest.",
    "methods": "Print ordinary methods, arguments and descriptions as JSON. No arguments. Example: amplifier-reach methods.",
    "open": "Open this device's running Amplifier Reach dashboard in Microsoft Edge when installed, using its existing local connection. No arguments. Honors --state-dir and BROWSER; does not start another helper or pair again. Example: amplifier-reach open. Returns {status: opened}; unavailable helpers or browser launch failures exit nonzero.",
    "serve": "Start the persistent device helper. --host defaults to 127.0.0.1; --port to 7331. --tls is required for a remote listening address. --open opens the local dashboard. --remote adds a TLS listener on port+1 while keeping the default loopback dashboard; use it without --tls or a different --host. Example: amplifier-reach serve --open --remote. Prints connection and temporary pairing details, then runs until interrupted.",
    "pair": "Link this caller to a helper. --access-mode selects observe-only, browser-only or full-computer, within the code issuer's scope. Positional URL; --code required; --fingerprint is the device SHA256 fingerprint for self-signed TLS; --name labels this caller (default Amplifier Reach caller); omitted --access-mode inherits the code scope. --device selects the saved connection using the global default. Example: amplifier-reach --device laptop pair https://device:7332 --code 12345678 --fingerprint SHA256. Saves credentials in private per-user state, returns device identity without the token.",
    "call": "Call any ordinary method. Positional METHOD; --params is a JSON object (default {}), or - to read that object from standard input when a shell's quoting would damage it; --request-id optionally reuses a known request ID. Example: amplifier-reach call desktop.targets. Results are JSON; mutation responses contain request_id, device_id and result. Errors, not_started and partial/uncertain receipts exit nonzero while preserving JSON on stdout; inspect the receipt and observed effect before retrying. Read amplifier-reach methods for method arguments and system.capabilities for the target's supported actions. For a program that may outlast one call, start a background job and follow it: amplifier-reach call process.start --request-id build-1 --params '{\"argv\":[\"make\",\"all\"]}', then amplifier-reach call process.wait --params '{\"job\":\"build-1\"}'. The job keeps running if this caller disconnects or the helper restarts; repeating the request ID returns it and never runs it again.",
    "interrupt": "Interrupt active and queued work in --scope (default device), including background jobs: a device Interrupt cancels every running job, scope task:ID those started with that task. Example: amplifier-reach interrupt --scope TARGET_ID. Releases held input, lists cancelled jobs under jobs and reports any uncertain effects. Returns the cancellation generation and affected scope; stopped is false. No persistent stopped lock: a fresh attempt may proceed after idle and observation without human Resume.",
    "stop": "Compatibility spelling for interrupt. Cancels current work; no persistent stopped lock or Resume requirement. --scope defaults to device. Example: amplifier-reach stop; returns the same cancellation receipt as interrupt.",
    "resume": "Compatibility command for older callers. Fresh work already proceeds after idle and observation; this command grants no additional authority and cannot revive cancelled input. --scope defaults to device. Example: amplifier-reach resume; returns current generation and stopped: false.",
    "perform": 'Use Amplifier Agent on the caller to perform an instruction on one selected target. Positional INSTRUCTION; --target required JSON target returned by Amplifier Reach; --context optional JSON data (default null); --config optional JSON provider/model configuration (default null). Example (replace the target with its returned object): amplifier-reach perform \'Read this page title\' --target \'{"kind":"browser","id":"PAGE_ID"}\' --config \'{"provider":"openai","model":"YOUR_MODEL"}\'. CLI selects roles.planning; Python callers can select role, task_id and optional limits, and visual=False to omit images or visual=True to require them. Images are attached by default. No default total time/action/decision cap. Returns task outcome, calls and available usage; incomplete outcomes exit nonzero. Provider/model setup is required.',
    "decide": 'Ask a typed decision using Amplifier Agent or the configured native fast-decision backend on supplied data; no helper connection or device action is required. Positional REQUEST is JSON with kind, question and optional input. A choice requires choices, a name-to-description object; a score requires finite minimum and maximum; a predicate returns a boolean. --config is optional provider/model JSON. Example: amplifier-reach decide \'{"kind":"choice","question":"Which action saves?","choices":{"save":"Save changes","cancel":"Discard changes"}}\'. CLI selects decisions.default; Python callers can select purpose, optional limits, evidence={target_id,revision}, and an explicit DecisionCache. Exact cached evidence may reuse a prior model answer, reported with cache_hit, without another provider call. A decision row can use backend openai-decisions with an explicitly selected native model. No hidden fallback to a different backend. Returns status and answer with value/reason, or explicit failure/inconclusive result. Provider credentials are required for the selected model.',
    "setup": "Prepare optional capabilities through the shared library. COMPONENT is browser, extension or linux-desktop. Browser reuses Microsoft Edge, otherwise installs the stated Chromium fallback. Extension stages the fixed-ID companion and registers its per-user native messaging host; open Amplifier Reach first, then use the returned folder in the selected Edge profile's Load unpacked flow. An authorized native agent can operate those visible controls. Linux desktop installs the documented Ubuntu packages. Installer progress goes to stderr; stdout returns JSON status and details. A failed install exits nonzero and may have made partial progress. Example: amplifier-reach setup extension. Python setup(component, state_dir=None, executable=None) also accepts the installed helper executable for native-host registration; omission uses this Python/runtime executable.",
    "mcp": 'Expose amplifier_reach_call, amplifier_reach_methods and amplifier_reach_interrupt over MCP. Defaults to stdio; stdout contains protocol messages. Global --device and --state-dir select one saved caller connection. For HTTP-only hosts: amplifier-reach --device laptop mcp --http --token-file /absolute/private/token. --host defaults to 127.0.0.1, --port to 7333; remote binding requires --tls. The token file must contain a random secret of at least 32 characters; on macOS/Linux create one with (umask 077; openssl rand -hex 32 > "$HOME/.reach-mcp-token"). Register http://127.0.0.1:7333/mcp with a secret-backed Authorization: Bearer header matching that file. HTTP prints endpoint/device details without the secret, then serves until interrupted. Invalid token files and unpaired connections fail before listening. HTTP uses 2025 Streamable HTTP with JSON responses and no persistent sessions/SSE; auth is checked each request. The existing helper also serves /mcp with paired credentials. Caller adapters additionally expose paid amplifier_reach_perform and amplifier_reach_decide over the existing library; their config/context/limits follow the public library, with no default total task cap. Caller-only caller.connections, caller.readiness and caller.handoff also work through amplifier_reach_call. The direct helper endpoint remains model-free. Stdio accepts concurrent calls so a scoped Interrupt can reach pending work. MCP perform and decide accept task_id; send Interrupt with scope task:ID on the same caller connection, especially for device-free decisions. Caller model cancellation preserves settled receipts and usage. Listing tools alone does not verify the device connection. See docs/AGENT_SETUP.md for executable paths, Windows token setup and TLS.',
}
