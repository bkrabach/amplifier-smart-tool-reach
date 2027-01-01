"""Inspect/reuse an installed local helper. This module never installs or updates it."""

import json
import os
import platform
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from amplifier_reach import __version__
from amplifier_reach.client import AmplifierReach
from amplifier_reach.dashboard import _local_url
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.state import default_state_directories, state_directory, try_lock, unlock, write_durable

RUN_KEY, RUN_VALUE = r"Software\Microsoft\Windows\CurrentVersion\Run", "Amplifier Reach"
LAUNCH_AGENT = "io.github.bkrabach.amplifier-reach"


def _launcher(executable=None):
    if executable:
        path = Path(executable).expanduser().absolute()
    elif sys.platform == "darwin":
        candidates = [p for p in Path(sys.executable).parents if p.suffix == ".app"]
        if not candidates:
            candidates = [p for p in (Path.home() / "Applications/Amplifier Reach.app",
                                      Path("/Applications/Amplifier Reach.app")) if p.is_dir()]
        if len(candidates) != 1:
            return None
        path = candidates[0]
    else:
        path = Path(sys.executable).absolute()
    if sys.platform == "darwin" and path.suffix == ".app" and path.is_dir():
        try:
            quiet = json.loads((path / "Contents/Resources/integration.json").read_text()).get("quiet_start") is True
        except (OSError, ValueError, AttributeError):
            quiet = False
        return {"kind": "mac-app", "quiet_start": quiet,
                "command": ["/usr/bin/open", "-g", "-a", str(path), "--args", "--quiet"]}
    if not path.is_file():
        return None
    command = [str(path)]
    if not getattr(sys, "frozen", False) and path == Path(sys.executable).absolute():
        command += ["-m", "amplifier_reach"]
    return {"kind": "executable", "command": command}


def local_client(state_dir=None, *, timeout=None):
    root = Path(state_dir or state_directory()).expanduser().resolve()
    try:
        text = (root / "local-connection.json").read_text()
        # A power loss can leave the file empty. It then holds nothing to preserve, and starting the helper writes it again.
        connection = json.loads(text) if text.strip() else None
    except FileNotFoundError:
        connection = None
    except (OSError, ValueError):
        raise AmplifierReachError("invalid_local_connection", "Preserve and repair this installation's local connection file.") from None
    if connection is None:
        raise AmplifierReachError("not_running", "Start this installed Amplifier Reach helper.")
    url = _local_url(connection)
    if not connection.get("device_id"):
        raise AmplifierReachError("invalid_local_connection", "This local connection is missing its device identity. Reopen its owning application.")
    client = AmplifierReach(url, token=connection["token"], fingerprint=connection.get("fingerprint"),
                            state_dir=root, device_id=connection["device_id"])
    if timeout is not None:
        client.timeout = timeout
    return client


def inspect_installation(state_dir=None, *, executable=None, timeout=3):
    """Read existing configuration and authenticate; never create state or start a process."""
    root = Path(state_dir or state_directory()).expanduser().resolve()
    launcher = _launcher(executable)
    result = {"status": "not_running", "ready": False, "running": False,
              "installation": {"state_dir": str(root), "launcher": launcher}}
    try:
        info = local_client(root, timeout=timeout).call("system.info")
        protocol = info.get("protocol", {})
        if protocol and (protocol.get("name") != "amplifier-reach" or protocol.get("version") != 1):
            raise AmplifierReachError("incompatible_helper", "Select a compatible helper or update its caller.")
        return {**result, "status": "ready", "ready": True, "running": True, "device": info}
    except AmplifierReachError as error:
        # A revoked/mismatched identity must never trigger replacement or a new link.
        return {**result, "status": "not_running" if error.code in {"not_running", "connection_failed"} else "unavailable",
                "error": error.as_dict()}


@contextmanager
def startup_lock(root, timeout):
    """Serialize independent setup callers without retaining a service supervisor."""
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(root / "startup.lock", os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(descriptor, "r+b") as stream:
        deadline = time.monotonic() + timeout
        while not try_lock(stream):
            if time.monotonic() >= deadline:
                raise AmplifierReachError("startup_busy", "Another setup operation is starting this helper. Inspect its readiness before retrying.")
            time.sleep(0.05)
        try:
            yield
        finally:
            unlock(stream)


def ensure_running(state_dir=None, *, executable=None, remote=False, timeout=30, port=7331):
    """Quietly reuse/start an installed helper; never stop, update or reconfigure a borrowed one."""
    if not 0 < timeout <= 120 or type(port) is not int or not 0 < port < 65535:
        raise AmplifierReachError("invalid_request", "Use a startup timeout of 1–120 seconds and a valid port.")
    root = Path(state_dir or state_directory()).expanduser().resolve()
    with startup_lock(root, timeout):
        observed = inspect_installation(root, executable=executable)
        if observed["ready"]:
            return {**observed, "reused": True, "started": False, "message": running_notice()}
        if observed["status"] != "not_running":
            return {**observed, "reused": False, "started": False}
        launcher = observed["installation"]["launcher"]
        if launcher is None:
            return {**observed, "status": "not_installed", "error": {
                "code": "installation_required", "message": "Install or select the packaged Amplifier Reach application, then check setup again."}}
        if launcher["kind"] == "mac-app" and not launcher["quiet_start"]:
            return {**observed, "status": "needs_update", "error": {
                "code": "quiet_start_unavailable", "message": "This installed Mac app predates quiet setup. Update through its installation owner; it was not launched or replaced."}}
        command = [*launcher["command"], "--state-dir", str(root)]
        if launcher["kind"] != "mac-app":
            command += ["serve", "--port", str(port)]
        elif port != 7331:
            raise AmplifierReachError("invalid_request", "The installed Mac application owns port 7331.")
        if remote:
            command += ["--remote"]
        log_path = root / "startup.log"
        with os.fdopen(os.open(log_path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600), "ab") as log:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                       start_new_session=os.name != "nt",
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            observed = inspect_installation(root, executable=executable, timeout=min(1, timeout))
            if observed["ready"]:
                return {**observed, "reused": False, "started": True, "message": running_notice()}
            if observed["status"] == "unavailable" or (process.poll() is not None and (launcher["kind"] != "mac-app" or process.returncode != 0)):
                break
            time.sleep(0.1)
        return {**observed, "status": "startup_unconfirmed", "ready": False, "started": True,
                "error": {"code": "startup_unconfirmed", "message": "Startup did not confirm readiness. Inspect this installation before retrying; its process and state were preserved.",
                          "diagnostic_path": str(log_path), "effect": "unknown"}}


def running_notice():
    return ("Amplifier Reach is running on this device. If no dashboard appeared, open it with: "
            f"{this_command_text()} open")


def _sign_in_command(root, remote, executable):
    """What sign-in runs: the same quiet start that installation ensure performs."""
    launcher = _launcher(executable)
    if launcher is None:
        raise AmplifierReachError("installation_required", "Install or select the packaged Amplifier Reach application first.")
    if launcher["kind"] == "mac-app":
        if not launcher["quiet_start"]:
            raise AmplifierReachError("quiet_start_unavailable", "This installed Mac app predates quiet start. Update it first.")
        command = [*launcher["command"], "--state-dir", str(root)]
    else:
        command = [*launcher["command"], "--state-dir", str(root), "installation", "ensure"]
    return command + (["--remote"] if remote else [])


def _run_arguments(text):
    """A Windows command line as the arguments its program receives, so two ways of writing it compare equal."""
    import ctypes

    split = ctypes.windll.shell32.CommandLineToArgvW
    split.restype, count = ctypes.POINTER(ctypes.c_wchar_p), ctypes.c_int()
    parts = split(text, ctypes.byref(count))
    try:
        # Windows file names do not distinguish case.
        return [os.path.normcase(parts[index]) for index in range(count.value)]
    finally:
        ctypes.windll.kernel32.LocalFree(parts)


def _desktop_session():
    """Whether this user has a desktop session on this device, also when asked from a shell outside it."""
    if any(os.environ.get(name) for name in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_CURRENT_DESKTOP")):
        return True
    try:
        # logind names the user's graphical session, if there is one.
        answer = subprocess.run(["loginctl", "show-user", str(os.getuid()), "--value", "-p", "Display"],
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5)
        return answer.returncode == 0 and bool(answer.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return False


def _sign_in_entries(command):
    """Where this user's sign-in keeps its list of programs, the fitting place first.

    Without a command only the places are named, which is enough to read or remove an entry.
    """
    if sys.platform == "win32":
        # conhost --headless runs a console program without showing a window at every sign-in.
        text = command and "conhost.exe --headless " + subprocess.list2cmdline(command)
        return [{"mechanism": "windows-run-key", "location": f"HKCU\\{RUN_KEY}\\{RUN_VALUE}", "text": text}]
    if sys.platform == "darwin":
        import plistlib

        path = Path.home() / "Library/LaunchAgents" / f"{LAUNCH_AGENT}.plist"
        text = command and plistlib.dumps({"Label": LAUNCH_AGENT, "ProgramArguments": command, "RunAtLoad": True,
                                           "LimitLoadToSessionType": "Aqua"}).decode()
        return [{"mechanism": "macos-launch-agent", "location": str(path), "text": text}]
    config = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    # A desktop entry is read twice: as a string, where a backslash is written twice, and then as a
    # command line of quoted words, where a quotation mark takes a backslash and a percent sign is doubled.
    quoted = " ".join('"' + part.replace('"', '\\\\"').replace("%", "%%") + '"' for part in command or [])
    desktop = {"mechanism": "linux-desktop-autostart", "location": str(config / "autostart/amplifier-reach.desktop"),
               "text": command and ("[Desktop Entry]\nType=Application\nName=Amplifier Reach\n"
                                    f"Comment=Start the Amplifier Reach helper at sign-in\nExec={quoted}\nNoDisplay=true\n")}
    # In a unit a dollar sign starts a variable and a percent sign a specifier; each is written twice.
    quoted = " ".join('"' + part.replace("%", "%%").replace("$", "$$").replace("\\", "\\\\").replace('"', '\\"') + '"'
                      for part in command or [])
    service = {"mechanism": "linux-systemd-user", "location": str(config / "systemd/user/amplifier-reach.service"),
               "text": command and ("[Unit]\nDescription=Amplifier Reach helper\n\n[Service]\nType=oneshot\nRemainAfterExit=yes\n"
                                    f"ExecStart={quoted}\n# The helper and its background jobs stay when this unit stops.\n"
                                    "KillMode=process\n\n[Install]\nWantedBy=default.target\n")}
    # A desktop sign-in starts the helper inside that session, so it sees the display. Without a
    # desktop, this user's systemd instance starts it at the first sign-in of any kind.
    return [desktop, service] if _desktop_session() else [service, desktop]


def autostart(state_dir=None, *, enable=None, remote=False, executable=None):
    """Read or change whether this user's sign-in starts the installed helper. Off unless enabled.

    The entry runs the same quiet start as installation ensure, on its default
    port and on the same state folder, so the device identity, pairings and
    settings stay as they are. Nothing is started now. A user has one entry:
    enabling points it at this program and state folder, and disabling removes
    it whichever installation wrote it, also after that program is gone.
    """
    root = Path(state_dir or state_directory()).expanduser().resolve()

    def texts(flag):
        """The entry for this program and state folder in each place, or nothing when no program is installed."""
        try:
            return {row["mechanism"]: row["text"] for row in _sign_in_entries(_sign_in_command(root, flag, executable))}
        except AmplifierReachError:
            if enable:
                raise
            return {}

    wanted_text = texts(remote)
    entries = _sign_in_entries(None)
    if sys.platform == "win32":
        import winreg

        def read(entry):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
                    return str(winreg.QueryValueEx(key, RUN_VALUE)[0])
            except OSError:
                return None

        def write(entry, text):
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
                winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, text)

        def remove(entry):
            if read(entry) is not None:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, RUN_VALUE)
    else:
        def wanted(entry):
            location = Path(entry["location"])
            return location.parent / "default.target.wants" / location.name

        def read(entry):
            location = Path(entry["location"])
            # A unit that nothing wants any more is not started at sign-in.
            if not location.is_file() or (entry["mechanism"] == "linux-systemd-user" and not wanted(entry).is_symlink()):
                return None
            return location.read_text(errors="replace")

        def write(entry, text):
            location = Path(entry["location"])
            location.parent.mkdir(parents=True, exist_ok=True)
            write_durable(location, text)
            if entry["mechanism"] == "linux-systemd-user":
                wanted(entry).parent.mkdir(parents=True, exist_ok=True)
                if not wanted(entry).is_symlink():
                    wanted(entry).symlink_to(location)

        def remove(entry):
            for path in (Path(entry["location"]), wanted(entry)):
                path.unlink(missing_ok=True)

    if enable:
        # An entry that is already there keeps its place: asking again from another shell must not move it.
        entries.sort(key=lambda row: read(row) is None)
        text, command = wanted_text[entries[0]["mechanism"]], _sign_in_command(root, remote, executable)
        refused = {"linux-desktop-autostart": "\n\r\\$`", "linux-systemd-user": "\n\r"}.get(entries[0]["mechanism"], "")
        if any(mark in part for part in command for mark in refused):
            # No Linux sign-in list carries a line break, and desktop sessions do not read \ $ and ` alike.
            raise AmplifierReachError("unsupported_path", "This sign-in entry cannot carry a path with a line break or, in a desktop "
                                      "session, a backslash, dollar sign or backtick. Use a program and state folder without them.")
        if sys.platform == "win32" and len(text) > 260:
            raise AmplifierReachError("unsupported_path", f"Windows runs a sign-in command of at most 260 characters; this one has "
                                      f"{len(text)}. Use a shorter program or state folder path.")
    if enable is not None:
        for entry in entries[0 if enable is False else 1:]:
            remove(entry)
        if enable:
            write(entries[0], text)
    entry = next((row for row in entries if read(row) is not None), entries[0])
    present = read(entry)
    result = {"status": "enabled" if present else "disabled", "enabled": bool(present),
              "mechanism": entry["mechanism"], "location": entry["location"], "state_dir": str(root)}
    if present:
        # An entry written by another installation, or for another state folder, is there but is not this one.
        # Whether it also opens the remote listener is the entry's own option: either form is this installation's.
        forms = {flag: texts(flag).get(entry["mechanism"]) for flag in (False, True)}
        if sys.platform == "win32":
            # Another tool or a person may have written the same command with other quotation marks.
            present, forms = _run_arguments(present), {flag: text and _run_arguments(text) for flag, text in forms.items()}
        result["current"] = present in forms.values()
        if result["current"]:
            result["remote"] = present == forms[True]
        result["message"] = ("The next sign-in of this user starts the helper quietly with its existing identity and pairings."
                             if result["current"] else
                             "Sign-in starts a helper, but not with this program and state folder. Enable to point it here, "
                             "or disable to remove it.")
    return result


def assistant_prompt(state_dir=None):
    """The short message a person hands to any assistant on this computer, so that it connects itself."""
    program = this_command()
    arguments = [*program[1:]]
    if state_dir and Path(state_dir).expanduser().resolve() != Path(state_directory()).expanduser().resolve():
        arguments += ["--state-dir", str(Path(state_dir).expanduser().resolve())]  # an installation that keeps its state elsewhere
    arguments += ["connect", "--name", "YOUR NAME"]
    quoted = " ".join(f'"{value}"' if " " in value else value for value in arguments)
    return {
        "program": program[0],
        "arguments": arguments,
        "prompt": (
            "Amplifier Reach is installed on this computer and lets you use its browser and apps for me. "
            "Run the program below with these arguments, replacing YOUR NAME with the name of the assistant "
            "you are, and follow what it prints.\n\n"
            f"Program: {program[0]}\nArguments: {quoted}"
        ),
    }


RELEASES = "https://github.com/bkrabach/amplifier-smart-tool-reach/releases/latest"
REMOTE_CONNECT_SINCE = "0.6.0"  # the first version whose connect command takes --to
REMOTE_CODE_SECONDS = 900  # long enough for an assistant that must first get the program


def _assistant_name(name):
    name = " ".join(str(name or "").split())[:60]
    if not name or name.upper() == "YOUR NAME":
        raise AmplifierReachError("invalid_request", "Give the name of the assistant you are with --name, for example "
                                  '--name "Codex CLI". The person sees this name beside what you do.')
    return name


def network_addresses():
    """This computer's own addresses as another computer could use them: private networks first, then its name.

    Nothing is sent. A datagram socket is only asked which of this computer's addresses it would use
    towards the range Tailscale uses and towards an address that stands for anywhere else.
    """
    found = []
    for towards in ("100.100.100.100", "192.0.2.1"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect((towards, 9))
                address = probe.getsockname()[0]
        except OSError:
            continue
        if address and not address.startswith("127.") and address != "0.0.0.0" and address not in found:
            found.append(address)
    name = socket.gethostname()
    if name and name not in found:
        found.append(name)
    return found


def remote_prompt(store, access_mode="browser-only"):
    """The message a person hands to an assistant on another computer, so that it connects itself to this one.

    It carries a new one-use code. Whoever runs the command in it while the code is valid gets a link with
    that access, so the message is for the person to hand over and for nobody else.
    """
    if access_mode not in {"observe-only", "browser-only", "full-computer"}:
        raise AmplifierReachError("invalid_request", "Choose observe-only, browser-only or full-computer access.")
    connection = store.get("connection", {}) or {}
    if not connection.get("remote") or not connection.get("url"):
        raise AmplifierReachError(
            "remote_access_off",
            "This computer is not accepting connections from other computers right now. Open Amplifier Reach "
            "from its application, or start it with --remote, and try again.")
    route = urlsplit(connection["url"])
    addresses = [f"{route.scheme}://{host}:{route.port}" for host in network_addresses()]
    code = store.new_pairing_code(REMOTE_CODE_SECONDS, mode=access_mode)
    arguments = ["connect", "--name", "YOUR NAME", "--to", *addresses, "--code", code]
    if connection.get("fingerprint"):
        arguments += ["--fingerprint", connection["fingerprint"]]
    quoted = " ".join(f'"{value}"' if " " in value else value for value in arguments)
    kind = {"Darwin": "a Mac", "Windows": "a Windows PC", "Linux": "a Linux computer"}.get(platform.system(), "a computer")
    scope = "its browser, apps, files and programs" if access_mode == "full-computer" else "its browser"
    if access_mode == "observe-only":
        scope = "read-only observation of its browser and desktop, without computer input, file or program access"
    return {
        "arguments": arguments, "addresses": addresses, "code": code,
        "fingerprint": connection.get("fingerprint"), "access_mode": access_mode,
        "expires_in": REMOTE_CODE_SECONDS,
        "prompt": (
            f'Amplifier Reach lets you use my computer "{socket.gethostname()}" ({kind}) for me from where you run: '
            f"{scope}.\n\n"
            "If the amplifier-reach program is not installed where you run, get it first. Download the package for "
            f"your system from {RELEASES} (Windows: amplifier-reach-windows-x86_64.zip or -arm64.zip. Linux: "
            "amplifier-reach-linux-x86_64.tar.gz or -aarch64.tar.gz. macOS: the .dmg for Apple silicon or Intel.) "
            "Unpack all of it and use the amplifier-reach program inside; in the Mac application it is at "
            f"Contents/Resources/runner/amplifier-reach. It needs version {REMOTE_CONNECT_SINCE} or newer.\n\n"
            "Run amplifier-reach with these arguments, replacing YOUR NAME with the name of the assistant you "
            "are, and follow what it prints:\n\n"
            f"{quoted}\n\n"
            f"The code in it works once, for the next {REMOTE_CODE_SECONDS // 60} minutes. If none of the addresses "
            "answers from where you run, tell me."
        ),
    }


def connect_remote(name, addresses, code, *, fingerprint=None, state_dir=None, access_mode=None):
    """Give one assistant its own named link to another computer, with the one-use code that computer made.

    The credential is written only to a private file in this installation's state, and the guide that comes
    back is the one a local assistant gets. No helper needs to run on this computer.
    """
    from amplifier_reach.catalog import assistant_guide
    from amplifier_reach.transport import request

    name = _assistant_name(name)
    addresses = [str(address).rstrip("/") for address in addresses or [] if str(address).strip()]
    code = re.sub(r"\s", "", str(code or ""))
    if not addresses or not code:
        raise AmplifierReachError("invalid_request", "Give the addresses after --to and the code after --code, "
                                  "as the message from the other computer has them.")
    if access_mode not in {None, "observe-only", "browser-only", "full-computer"}:
        raise AmplifierReachError("invalid_request", "Use --access-mode observe-only, browser-only or full-computer.")
    for address in addresses:
        if urlsplit(address).scheme == "unix":
            raise AmplifierReachError(
                "invalid_url",
                "Remote connect --to accepts http://localhost or https:// addresses, not unix:/// socket paths.",
            )
    # The person at the other computer sees this name, so it also says where this assistant runs.
    here = socket.gethostname()
    shown = name if not here or here.lower() in name.lower() else f"{name} on {here}"
    body = {"code": code, "name": shown, **({"access_mode": access_mode} if access_mode else {})}
    answer = reached = None
    for address in addresses:
        try:
            # Only an address that does not answer leads to the next one. A refusal is final: the code
            # allows a few attempts, and a second address would spend another on the same mistake.
            answer = request(address, "/pair", body, fingerprint=fingerprint, timeout=20)
        except AmplifierReachError as error:
            if error.code != "connection_failed":
                raise
            continue
        reached = address
        break
    if answer is None:
        raise AmplifierReachError(
            "connection_failed",
            "None of the addresses answered from this computer: " + ", ".join(addresses) + ". Both computers "
            "need a network that connects them, such as the same network or Tailscale. Tell the person.")
    saved = {"url": reached, "fingerprint": fingerprint, "token": answer["token"], "device_id": answer["device_id"],
             "link_id": answer["link_id"], "access_mode": answer.get("access_mode", "full-computer")}
    info = request(reached, "/call", {"method": "system.info", "params": {}}, token=saved["token"],
                   fingerprint=fingerprint, timeout=20)
    device = info.get("hostname") or "the other computer"
    root = Path(state_dir or state_directory()).expanduser().resolve()
    slug = lambda text: re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")  # noqa: E731
    path = root / "assistants" / f"{slug(name) or 'assistant'}-at-{slug(device) or saved['device_id'][:8]}.json"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_durable(path, json.dumps(saved))
    program = this_command()
    command = [*program, "--connection-file", str(path)]
    return {
        "status": "connected", "name": shown, "access_mode": saved["access_mode"], "device": device,
        "link_id": saved["link_id"], "reused": False, "started": False, "address": reached,
        "connection_file": str(path), "command": command,
        "mcp": {"command": command[0], "args": [*command[1:], "mcp"]},
        "guide": assistant_guide(name=shown, access_mode=saved["access_mode"], program=program,
                                 connection_file=path, device=device, windows=os.name == "nt", here=False),
    }


def connect(name, *, state_dir=None, access_mode=None, executable=None, timeout=30):
    """Give one assistant on this computer its own named link and the guide to use it; start the helper if needed.

    The link is separately revocable and its credential is written only to a private file in this installation's
    state. Asking again for the same name reuses that link; omitting access_mode preserves its current mode
    (or defaults to full-computer for a new link), while passing an explicit access_mode updates it in place.
    """
    from amplifier_reach.catalog import assistant_guide

    name = _assistant_name(name)
    if access_mode not in {None, "observe-only", "browser-only", "full-computer"}:
        raise AmplifierReachError("invalid_request", "Use --access-mode observe-only, browser-only or full-computer.")
    root = Path(state_dir or state_directory()).expanduser().resolve()
    observed = ensure_running(root, executable=executable, timeout=timeout)
    if not observed.get("ready"):
        error = observed.get("error") or {}
        raise AmplifierReachError(error.get("code") or observed.get("status") or "not_running",
                                  error.get("message") or "Open Amplifier Reach on this computer, then connect again.")
    client = local_client(root)
    info = client.call("system.info")
    features = set((info.get("protocol") or {}).get("features") or [])
    path = root / "assistants" / ((re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "assistant") + ".json")
    path.parent.mkdir(mode=0o700, exist_ok=True)
    try:
        saved = json.loads(path.read_text())
    except (OSError, ValueError):
        saved = None
    saved = saved if isinstance(saved, dict) and saved.get("token") and saved.get("link_id") else None
    live = {link["id"]: link for link in client.call("links.list")}
    live_link = live.get(saved["link_id"]) if saved else None
    reused = bool(live_link and saved.get("device_id") == info["device_id"])
    updated = False
    if reused:
        target_mode = live_link["access_mode"] if access_mode is None else access_mode
        if live_link["access_mode"] != target_mode:
            if "link-management" in features:
                client.call("links.update", {"link_id": saved["link_id"], "access_mode": target_mode})
                updated = True
            else:
                # Older helper without links.update: replace the link to apply the requested scope.
                client.call("links.revoke", {"link_id": saved["link_id"]})
                saved = client.enroll(name, access_mode=target_mode)
                reused = False
    else:
        target_mode = access_mode or "full-computer"
        saved = client.enroll(name, access_mode=target_mode)
    if (
        not reused
        or updated
        or saved.get("access_mode") != target_mode
        or saved.get("url") != client.url
        or saved.get("fingerprint") != client.fingerprint
    ):
        saved = {**saved, "access_mode": target_mode, "url": client.url, "fingerprint": client.fingerprint}
        write_durable(path, json.dumps(saved))
    program = this_command()
    command = [*program, "--connection-file", str(path)]
    return {
        "status": "connected", "name": name, "access_mode": target_mode, "device": info.get("hostname"),
        "link_id": saved["link_id"], "reused": reused, "updated": updated, "started": bool(observed.get("started")),
        "connection_file": str(path), "command": command,
        "mcp": {"command": command[0], "args": [*command[1:], "mcp"]},
        "guide": assistant_guide(name=name, access_mode=target_mode, program=program, connection_file=path,
                                 device=info.get("hostname") or "this computer", windows=os.name == "nt"),
    }


def this_command():
    """The command line that runs this program again, whatever the name it was started under."""
    if getattr(sys, "frozen", False):
        return [str(Path(sys.executable).absolute())]
    return [str(Path(sys.executable).absolute()), "-m", "amplifier_reach"]


def this_command_text():
    command = this_command()
    return subprocess.list2cmdline(command) if os.name == "nt" else shlex.join(command)


def _as_listed(path):
    """The file under the name its folder lists: on Windows shutil.which spells the extension as PATHEXT does."""
    folder, name = os.path.split(os.path.abspath(path))
    try:
        listed = next(entry for entry in os.listdir(folder) if os.path.normcase(entry) == os.path.normcase(name))
    except (OSError, StopIteration):
        listed = name
    return os.path.join(folder, listed)


def _commands_on_path():
    """Every program on PATH named amplifier-reach, or reach as this tool was once called."""
    found, seen = [], set()
    for name in ("amplifier-reach", "reach"):
        first = True
        for folder in os.environ.get("PATH", "").split(os.pathsep):
            path = shutil.which(name, path=folder) if folder else None
            if not path or os.path.normcase(os.path.abspath(path)) in seen:
                continue
            seen.add(os.path.normcase(os.path.abspath(path)))
            row = {"name": name, "path": _as_listed(path), "first_on_path": first, "version": None}
            first = False
            try:
                # Asking a program of this name for its version runs it; nothing else is asked of it.
                answer = subprocess.run([path, "--version"], stdin=subprocess.DEVNULL, capture_output=True,
                                        text=True, timeout=10)
                match = re.fullmatch(r"\d+\.\d+\.\d+\S*", answer.stdout.strip())
                row["version"] = match.group(0) if match and answer.returncode == 0 else None
            except (OSError, subprocess.SubprocessError):
                pass
            found.append(row)
    return found


def _number(version):
    return tuple(int(part) for part in re.findall(r"\d+", version or "")[:3])


def diagnose(client=None, *, state_dir=None, executable=None, selection_error=None):
    """One report: which program this is, what else answers to its name, and what it reaches.

    Nothing is changed, started or sent to a desktop. Each finding names a
    repair that leaves pairings and settings where they are.
    """
    root = Path(state_dir or state_directory()).expanduser().resolve()
    here, typed = this_command(), this_command_text()
    commands = _commands_on_path()
    findings = []

    def finding(code, problem, message, repair):
        findings.append({"code": code, "severity": "problem" if problem else "note", "message": message, "repair": repair})

    for row in commands:
        row["this_program"] = bool(getattr(sys, "frozen", False)) and os.path.samefile(row["path"], here[0])
        if row["version"] is None:
            if row["name"] == "amplifier-reach":
                finding("command_unreadable", False, f"{row['path']} did not report a version.",
                        f"Run it by hand to see why, or remove it if it is a leftover. This program is `{typed}`.")
        elif _number(row["version"]) != _number(__version__):
            older = _number(row["version"]) < _number(__version__)
            finding("stale_command" if older else "newer_command", older and row["first_on_path"],
                    f"`{row['name']}` on PATH is version {row['version']} at {row['path']}; this program is {__version__}. "
                    + ("Typing that name runs the other program." if row["first_on_path"] else "It is not the first of its name on PATH."),
                    f"Remove {row['path']} or point it at `{typed}`. Pairings and settings are kept in {root} "
                    "and are not touched by removing a command.")
    current, legacy = default_state_directories()
    if (current / "reach.sqlite3").exists() and (legacy / "reach.sqlite3").exists():
        finding("two_state_folders", False,
                f"Two state folders hold a device identity: {current} and {legacy}. Only {state_directory()} is used by default.",
                "Keep both until you are sure which callers are paired with which. Select one explicitly with --state-dir.")
    installation = inspect_installation(root, executable=executable)
    report = {"caller": {"version": __version__, "command": here, "state_dir": str(root)},
              "commands": commands, "installation": installation}
    try:
        report["autostart"] = autostart(root, executable=executable)
        if report["autostart"].get("current") is False:
            # It may be another installation's own entry, so this is pointed out and not called a fault.
            finding("other_autostart", False, report["autostart"]["message"],
                    f"If sign-in should start this program on {root}, run `{typed} installation autostart --enable`; "
                    "if the entry is a leftover, `--disable` removes it. Pairings stay as they are either way.")
        elif (sys.platform.startswith("linux")
              and report["autostart"].get("enabled") is True
              and report["autostart"].get("mechanism") == "linux-systemd-user"
              and _desktop_session()):
            finding("systemd_desktop_autostart", False,
                    "Sign-in uses a systemd user service on a graphical Linux desktop, which may not inherit desktop session environment variables.",
                    f"Run `{typed} installation autostart --disable` then `{typed} installation autostart --enable` from your desktop session "
                    "to switch to desktop autostart if the helper cannot see your display session. Pairings stay as they are.")
    except (AmplifierReachError, OSError, ValueError) as error:
        report["autostart"] = {"status": "unavailable", "enabled": None,
                               "error": error.as_dict() if isinstance(error, AmplifierReachError) else {"code": "unreadable", "message": str(error)}}
    if client is None and selection_error is None:
        try:
            client = local_client(root, timeout=5)
        except AmplifierReachError:
            client = None
    if selection_error is not None:
        report.update(helper={"reachable": False}, boot=None, desktop={"ready": None}, route=None)
        finding(selection_error.code, True, str(selection_error),
                "Repair the selected connection as that message says; other saved connections are unaffected.")
    elif client is None or not client.token:
        report.update(helper={"reachable": False, "linked": False}, boot=None, desktop={"ready": None}, route=None)
        finding("not_linked", True, "This caller has no link to a helper in this state folder.",
                f"On the device itself run `{typed} installation ensure`; for another device pair with `{typed} pair`.")
    else:
        observed = client.wait(timeout=0)
        report.update({key: observed[key] for key in ("helper", "boot", "desktop", "route")})
        if observed["status"] != "ready":
            repair = (f"On that device run `{typed} installation ensure`, or open Amplifier Reach there. Nothing was started or changed."
                      if observed["status"] == "unreachable" else "Pair this caller with the device again; other links are unaffected.")
            finding(observed["status"], True, observed["message"], repair)
        else:
            helper_version = observed["helper"]["version"]
            if _number(helper_version) != _number(__version__):
                finding("version_mismatch", False,
                        f"The helper is version {helper_version}; this caller is {__version__}.",
                        "Both keep working together. Update the older one to use what the newer one added; an update keeps pairings.")
            for issue in observed["desktop"].get("issues", []):
                finding(issue["code"], False, issue["message"],
                        "Native desktop control needs this; browser work does not. See `setup --help` on the device.")
    problems = [row for row in findings if row["severity"] == "problem"]
    return {"status": "attention" if problems else "ok", "ready": not problems, **report, "findings": findings,
            "target_verified": False}


# Short public spelling used by native setup adapters.
inspect = inspect_installation
