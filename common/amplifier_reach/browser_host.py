"""Browser native-messaging entrypoint: framed stdio to browser-only local API."""

from __future__ import annotations

import base64
import errno
import hashlib
import json
import os
import shutil
import struct
import sys
import threading
import time
import urllib.request
import uuid
from pathlib import Path

from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.state import write_durable

HOST_NAME = "com.amplifier.reach.browser"
ASSETS = Path(__file__).with_name("extension")
ASSET_FILES = ("manifest.json", "background.js", "page.js", "options.html", "options.js")
# The mark the browser shows for the extension. Pictures are staged with the text files and are
# not part of the build stamp, which the companion computes from text.
ICON_FILES = ("icon-16.png", "icon-32.png", "icon-48.png", "icon-128.png")
MACOS_EDGE_PERMISSION_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_FilesAndFolders"
EDGE_DATA_DENIAL_COOLDOWN_SECONDS = 60.0
LONG_POLL_WAIT_MS = 4000
EXCHANGE_HTTP_TIMEOUT_SECONDS = 12
_EDGE_DATA_ACCESS: dict[str, tuple[str, float]] = {}


def _default_edge_root(user_data_dir=None) -> Path:
    if user_data_dir is not None:
        return Path(user_data_dir).expanduser()
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "Microsoft/Edge/User Data"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/Microsoft Edge"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "microsoft-edge"


def _record_edge_data_access(root: Path | str, status: str) -> None:
    _EDGE_DATA_ACCESS[str(root)] = (status, time.monotonic())


def reset_edge_data_access_cache(user_data_dir=None) -> None:
    if user_data_dir is None:
        _EDGE_DATA_ACCESS.clear()
    else:
        _EDGE_DATA_ACCESS.pop(str(_default_edge_root(user_data_dir)), None)


def edge_data_access(user_data_dir=None) -> str:
    """Last observed OS data-access status for Microsoft Edge ('allowed', 'denied', 'not_installed', 'unknown')."""
    entry = _EDGE_DATA_ACCESS.get(str(_default_edge_root(user_data_dir)))
    return entry[0] if entry else "unknown"


def edge_permission_setup() -> dict:
    return {
        "kind": "files_and_folders",
        "settings_url": MACOS_EDGE_PERMISSION_URL,
        "message": (
            "Allow Amplifier Reach to access Microsoft Edge in macOS Privacy & Security → Files & Folders "
            "so your Edge profiles can connect."
        ),
    }


def _is_macos_tcc_denial(exc: BaseException) -> bool:
    return sys.platform == "darwin" and isinstance(exc, PermissionError) and exc.errno == errno.EPERM


def profile_holding(identity, profiles=None):
    """Which of the browser's profiles keeps this companion identity, or None.

    The companion stores its identity with chrome.storage.local. The browser keeps that as a
    small database in the profile, under "Local Extension Settings" and the extension's ID, and
    the identity, a random UUID, stands in it as plain text.
    """
    needle = str(identity or "").encode()
    if len(needle) < 16:
        return None
    for profile in discover_profiles() if profiles is None else profiles:
        folder = Path(profile["user_data_dir"]) / profile["profile_directory"] / "Local Extension Settings" / extension_id()
        try:
            files = [item for item in folder.iterdir() if item.suffix in {".log", ".ldb"}]
        except OSError as exc:
            if _is_macos_tcc_denial(exc):
                _record_edge_data_access(profile["user_data_dir"], "denied")
                return None
            continue
        for item in files:
            try:
                if item.stat().st_size <= 16 * 1024 * 1024 and needle in item.read_bytes():
                    return profile
            except OSError as exc:
                if _is_macos_tcc_denial(exc):
                    _record_edge_data_access(profile["user_data_dir"], "denied")
                    return None
                continue
    return None


def asset_stamp(folder=ASSETS):
    # The companion reports the SHA-256 of these files' UTF-8 text in its handshake.
    # Hash their bytes, so this value equals it whatever the platform's default
    # encoding and line-ending handling are.
    return hashlib.sha256(b"".join((Path(folder) / name).read_bytes() for name in ASSET_FILES)).hexdigest()


def extension_id():
    key = json.loads((ASSETS / "manifest.json").read_text())["key"]
    digest = hashlib.sha256(base64.b64decode(key)).hexdigest()[:32]
    return "".join(chr(ord("a") + int(n, 16)) for n in digest)


def _linux_browser_roots() -> tuple[tuple[str, Path], ...]:
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return (
        ("Microsoft Edge", base / "microsoft-edge"),
        ("Google Chrome", base / "google-chrome"),
        ("Google Chrome for Testing", base / "google-chrome-for-testing"),
        ("Chromium", base / "chromium"),
        ("Chromium", Path.home() / "snap" / "chromium" / "common" / "chromium"),
    )


def _discover_root_profiles(root: Path, *, force=False, record_edge_access=False, browser_name=None):
    if sys.platform == "darwin" and not force and record_edge_access:
        cached = _EDGE_DATA_ACCESS.get(str(root))
        if cached and cached[0] == "denied" and time.monotonic() - cached[1] < EDGE_DATA_DENIAL_COOLDOWN_SECONDS:
            return []
    cache = None
    for attempt in range(5):
        try:
            # The browser writes this file as UTF-8. Read as bytes: the system's own text encoding
            # would garble a name outside ASCII, or fail on it, and then no profile would be listed.
            cache = json.loads((root / "Local State").read_bytes())["profile"]["info_cache"]
            if record_edge_access:
                _record_edge_data_access(root, "allowed")
            break
        except FileNotFoundError:
            if record_edge_access:
                _record_edge_data_access(root, "not_installed")
            return []  # this browser has not run for this user
        except PermissionError as exc:
            if _is_macos_tcc_denial(exc):
                # macOS App Data TCC denial (EPERM) is not a transient file-replace race;
                # stop immediately instead of spamming repeated blocked-access prompts.
                if record_edge_access:
                    _record_edge_data_access(root, "denied")
                return []
            if attempt < 4:
                time.sleep(0.1)
        except (OSError, ValueError):
            # The browser replaces the file whenever it saves, and a read at that moment can be refused.
            if attempt < 4:
                time.sleep(0.1)
        except (KeyError, TypeError):
            if record_edge_access:
                _record_edge_data_access(root, "allowed")
            return []
    if not isinstance(cache, dict):
        return []
    profiles = []
    for directory, metadata in cache.items():
        if not isinstance(directory, str) or Path(directory).name != directory or directory in {".", ".."}:
            continue
        row = {
            "discovery_id": hashlib.sha256(str(root / directory).encode()).hexdigest(),
            "label": metadata.get("name", directory) if isinstance(metadata, dict) else directory,
            "profile_directory": directory,
            "user_data_dir": str(root),
            "status": "discovered",
            "connected": False,
            "runtime_state": "unknown",
            "association": "Not automatically associated with a connected extension identity.",
        }
        if browser_name:
            row["browser"] = browser_name
        profiles.append(row)
    return profiles


def discover_profiles(user_data_dir=None, *, force=False):
    """Read browser-published Local State metadata; never start or copy a profile."""
    if user_data_dir is not None or not sys.platform.startswith("linux"):
        root = _default_edge_root(user_data_dir)
        return _discover_root_profiles(root, force=force, record_edge_access=True)
    profiles = []
    for index, (browser_name, root) in enumerate(_linux_browser_roots()):
        if index > 0 and not (root / "Local State").is_file():
            continue
        profiles.extend(
            _discover_root_profiles(
                root,
                force=force,
                record_edge_access=(index == 0),
                browser_name=browser_name,
            )
        )
    return profiles


def registration_pointer():
    # Registration is per OS user and browser, independent of the helper state.
    if sys.platform == "win32":
        root = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    elif sys.platform == "darwin":
        root = Path.home() / "Library/Application Support"
    else:
        root = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return root / "Amplifier Reach" / "browser-host-registration.json"


def host_launcher(folder, executable, state_dir):
    executable = Path(executable).resolve()
    if not getattr(sys, "frozen", False) and executable == Path(sys.executable).resolve():
        if sys.platform == "win32":
            candidate = executable.parent / "Scripts" / "amplifier-reach-browser-host.exe"
            if not candidate.is_file():
                candidate = executable.parent / "amplifier-reach-browser-host.exe"
            if not candidate.is_file():
                raise RuntimeError(
                    "Install the Amplifier Reach package with its amplifier-reach-browser-host console entrypoint, or use the packaged Windows app; Python itself cannot serve as a native host."
                )
            return candidate
        shim = folder / "amplifier-reach-browser-host"
        # Explicit source path also supports a checked-out source environment.
        package_root = str(Path(__file__).resolve().parent.parent)
        shim.write_text(
            f"#!{executable}\nimport sys\nsys.path.insert(0, {package_root!r})\nfrom amplifier_reach.browser_host import main\nraise SystemExit(main(state_dir={str(state_dir)!r}))\n"
        )
        shim.chmod(0o700)
        return shim
    return executable


def manifest_paths(user_data_dir=None):
    """Supported per-user locations, including an explicitly selected custom profile.

    Chromium resolves user-level hosts under its user-data directory. This also
    allows owned test profiles without replacing a normal user's registration.
    """
    if user_data_dir is not None:
        return [Path(user_data_dir).expanduser().resolve() / "NativeMessagingHosts" / (HOST_NAME + ".json")]
    if sys.platform == "win32":
        return []  # The manifest is registered by absolute path in HKCU.
    if sys.platform == "darwin":
        root = Path.home() / "Library/Application Support"
        browsers = ("Microsoft Edge", "Google/Chrome", "Google/ChromeForTesting", "Chromium")
    else:
        root = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        browsers = ("microsoft-edge", "google-chrome", "google-chrome-for-testing", "chromium")
    return [root / browser / "NativeMessagingHosts" / (HOST_NAME + ".json") for browser in browsers]


def configure(state_dir, endpoint, executable, *, register=True, user_data_dir=None):
    """Stage supported per-user registration; loading each profile remains browser UI."""
    state_dir = Path(state_dir).expanduser().resolve()
    pointer = registration_pointer()
    if register and pointer.exists():
        try:
            existing = json.loads(pointer.read_text())
            selected = Path(existing["state_dir"]).expanduser().resolve()
        except (OSError, ValueError, TypeError, KeyError):
            raise AmplifierReachError("registration_unavailable", "The existing browser registration could not be verified. Preserve it and repair its owning installation.") from None
        if selected != state_dir:
            raise AmplifierReachError("registration_in_use", "A different Amplifier Reach installation owns browser integration. Reuse that helper; its registration was preserved.")
    folder = state_dir / "browser-extension"
    assets = folder / "extension"
    folder.mkdir(parents=True, exist_ok=True)
    candidate = folder / ("extension-candidate-" + uuid.uuid4().hex)
    candidate.mkdir()
    before = (
        asset_stamp(assets)
        if assets.exists() and all((assets / name).is_file() for name in (*ASSET_FILES, *ICON_FILES))
        else None
    )
    try:
        for name in (*ASSET_FILES, *ICON_FILES):
            shutil.copy2(ASSETS / name, candidate / name)
        manifest_data = json.loads((candidate / "manifest.json").read_text())
        for name in (
            manifest_data["background"]["service_worker"],
            manifest_data["options_ui"]["page"],
            "page.js",
            *manifest_data["icons"].values(),
        ):
            if not (candidate / name).is_file():
                raise ValueError("Incomplete browser extension bundle")
        after = asset_stamp(candidate)
        if before != after:
            previous = folder / "extension-previous"
            if previous.exists():
                shutil.rmtree(previous)
            if assets.exists():
                assets.rename(previous)
            try:
                candidate.rename(assets)
            except Exception:
                if previous.exists() and not assets.exists():
                    previous.rename(assets)
                raise
    finally:
        if candidate.exists():
            shutil.rmtree(candidate)
    config = {"endpoint": endpoint.rstrip("/") + "/browser-extension/exchange", "state_dir": str(state_dir)}
    write_durable(folder / "host.json", json.dumps(config))
    launcher = host_launcher(folder, executable, state_dir)
    manifest = {
        "name": HOST_NAME,
        "description": "Amplifier Reach browser connection",
        "path": str(launcher),
        "type": "stdio",
        "allowed_origins": [f"chrome-extension://{extension_id()}/"],
    }
    locations = manifest_paths(user_data_dir)
    if sys.platform == "win32":
        locations = [folder / "native-host.json"]
    manifest_path = locations[0]
    if register:
        reset_edge_data_access_cache(user_data_dir)
        pointer = registration_pointer()
        pointer.parent.mkdir(parents=True, exist_ok=True)
        write_durable(pointer, json.dumps({"state_dir": str(state_dir), "extension_id": extension_id()}))
        written = []
        for index, destination in enumerate(locations):
            # On macOS, avoid creating empty App Data directories for browsers that are not installed
            # and never let a secondary browser's TCC denial abort Microsoft Edge setup.
            secondary_macos = sys.platform == "darwin" and user_data_dir is None and index > 0
            if secondary_macos and not destination.parent.parent.exists():
                continue
            try:
                destination.parent.mkdir(parents=True, exist_ok=True)
                write_durable(destination, json.dumps(manifest, indent=2))
                written.append(destination)
                if sys.platform == "darwin" and index == 0:
                    _record_edge_data_access(destination.parent.parent, "allowed")
            except PermissionError as exc:
                if secondary_macos:
                    continue
                if sys.platform == "darwin":
                    _record_edge_data_access(destination.parent.parent, "denied")
                    raise AmplifierReachError(
                        "edge_permission_required",
                        "macOS blocked access to Microsoft Edge's settings folder. Open System Settings → Privacy & Security → Files & Folders, enable Microsoft Edge for Amplifier Reach, then try again.",
                        details={
                            "permission": "files_and_folders",
                            "settings_url": MACOS_EDGE_PERMISSION_URL,
                            "path": str(destination),
                        },
                    ) from exc
                raise
        if written:
            locations = written
            manifest_path = locations[0]
        if sys.platform == "win32":
            import winreg

            for browser in ("Microsoft\\Edge", "Google\\Chrome"):
                with winreg.CreateKey(
                    winreg.HKEY_CURRENT_USER, "Software\\" + browser + "\\NativeMessagingHosts\\" + HOST_NAME
                ) as key:
                    winreg.SetValueEx(key, "", 0, winreg.REG_SZ, str(manifest_path))
    return {
        "extension_directory": str(assets),
        "extension_id": extension_id(),
        "build_stamp": after,
        "extension_reload_required": before is not None and before != after,
        "native_host_manifest": str(manifest_path),
        "native_host_manifests": [str(path) for path in locations],
        "registered": register,
        "next": "On Windows and Linux desktops call browser.extension.load for each chosen Edge profile. Elsewhere open edge://extensions in the profile, enable Developer mode, and Load unpacked using the extension directory. Existing pages do not need reloading.",
    }


def _read_exact(stream, size: int) -> bytes:
    buf = bytearray()
    while len(buf) < size:
        chunk = stream.read(size - len(buf))
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


def read_frame(stream):
    header = _read_exact(stream, 4)
    if not header:
        return None
    if len(header) != 4:
        raise ValueError("Incomplete native message header")
    length = struct.unpack("=I", header)[0]
    if length > 16 * 1024 * 1024:
        raise ValueError("Native message exceeds transport limit")
    data = _read_exact(stream, length)
    if len(data) != length:
        raise ValueError("Incomplete native message")
    return json.loads(data)


def write_frame(stream, value):
    data = json.dumps(value, ensure_ascii=True).encode()
    stream.write(struct.pack("=I", len(data)) + data)
    stream.flush()


def chunks(value):
    text = json.dumps(value, ensure_ascii=True)
    if len(text) < 512000:
        return [value]
    tag = hashlib.sha256(text.encode()).hexdigest()
    pieces = [text[i : i + 256000] for i in range(0, len(text), 256000)]
    return [{"chunk": tag, "index": i, "total": len(pieces), "data": s} for i, s in enumerate(pieces)]


def main(state_dir=None, origin=None):
    """No shell/program endpoints. stdout is reserved exclusively for native frames."""
    if sys.platform == "win32":
        import msvcrt

        for stream in (sys.stdin, sys.stdout):
            if hasattr(stream, "fileno"):
                try:
                    msvcrt.setmode(stream.fileno(), os.O_BINARY)
                except (OSError, ValueError):
                    pass
    if state_dir is None:
        from .state import state_directory

        pointer = registration_pointer()
        if pointer.exists():
            registration = json.loads(pointer.read_text())
            if registration.get("extension_id") != extension_id():
                raise ValueError("Browser registration belongs to a different extension identity.")
            state_dir = Path(registration["state_dir"])
        else:
            state_dir = state_directory()
    folder = Path(state_dir) / "browser-extension"
    expected = f"chrome-extension://{extension_id()}/"
    origin = origin or next((a for a in sys.argv[1:] if a.startswith("chrome-extension://")), None)
    if origin != expected:
        raise ValueError("This native host accepts only the Amplifier Reach extension.")
    config = json.loads((folder / "host.json").read_text())
    from urllib.parse import urlsplit

    if urlsplit(config["endpoint"]).hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("Browser host must connect to the local helper.")
    token = (folder / "host-token").read_text().strip()
    incoming: list[dict] = []
    lock = threading.Lock()
    has_work = threading.Condition(lock)
    stdout_lock = threading.Lock()
    stopped = threading.Event()
    stdin_eof = threading.Event()
    stop_poll = threading.Event()
    failed = threading.Event()
    disconnected = False
    identity: dict = {}
    fragments: dict = {}

    def emit_frame(value: dict) -> None:
        with stdout_lock:
            if disconnected:
                return
            for piece in chunks(value):
                write_frame(sys.stdout.buffer, piece)

    def disconnect_once(reason: str, *, is_error: bool) -> None:
        nonlocal disconnected
        if is_error:
            failed.set()
        with stdout_lock:
            if not disconnected:
                disconnected = True
                try:
                    for piece in chunks({"disconnect": True, "reason": reason}):
                        write_frame(sys.stdout.buffer, piece)
                except Exception:
                    pass
        with has_work:
            stopped.set()
            stop_poll.set()
            has_work.notify_all()

    def handle_reply(reply: dict) -> bool:
        if not isinstance(reply, dict):
            return True
        if reply.get("disconnect"):
            disconnect_once(str(reply.get("reason") or "disconnected"), is_error=False)
            return False
        if reply.get("commands") or reply.get("cancel") or reply.get("ack"):
            emit_frame(reply)
        return True

    def post_exchange(opener, payload: dict) -> dict:
        req = urllib.request.Request(
            config["endpoint"],
            data=json.dumps(payload).encode(),
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )
        with opener.open(req, timeout=EXCHANGE_HTTP_TIMEOUT_SECONDS) as response:
            return json.load(response)

    def reader():
        # Use raw unbuffered stdin when available so a blocked daemon reader does not
        # hold BufferedReader's C lock during interpreter shutdown on broker disconnect.
        stdin_stream = getattr(sys.stdin.buffer, "raw", sys.stdin.buffer)
        try:
            while (message := read_frame(stdin_stream)) is not None:
                if "chunk" in message:
                    key = message["chunk"]
                    parts = fragments.setdefault(key, {})
                    parts[message["index"]] = message["data"]
                    if len(parts) != message["total"]:
                        continue
                    message = json.loads("".join(parts[i] for i in range(len(parts))))
                    del fragments[key]
                with has_work:
                    if message.get("type") == "hello":
                        identity.update(
                            profile_id=message["profile_id"],
                            connection_id=message["connection_id"],
                            label=message.get("label"),
                            account=message.get("account"),
                        )
                    else:
                        incoming.append(message)
                    has_work.notify_all()
        except Exception:
            failed.set()
        finally:
            with has_work:
                stdin_eof.set()
                stop_poll.set()
                has_work.notify_all()

    def poller():
        poll_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        while True:
            with has_work:
                while not identity and not stopped.is_set() and not stdin_eof.is_set():
                    has_work.wait()
                if stopped.is_set() or stdin_eof.is_set():
                    return
                payload = {**identity, "messages": [], "wait_ms": LONG_POLL_WAIT_MS}
            started = time.monotonic()
            try:
                reply = post_exchange(poll_opener, payload)
            except Exception:
                if stopped.is_set() or stdin_eof.is_set():
                    return
                # Never replay result/command messages after a lost HTTP reply. Reconnect
                # starts a new browser generation and old work becomes uncertain.
                disconnect_once("local_helper_unavailable", is_error=True)
                return
            try:
                if not handle_reply(reply):
                    return
            except Exception:
                if stopped.is_set() or stdin_eof.is_set():
                    return
                disconnect_once("stdout_write_failed", is_error=True)
                return
            empty = not isinstance(reply, dict) or not (
                reply.get("commands") or reply.get("cancel") or reply.get("ack")
            )
            if empty and (time.monotonic() - started) < 0.05:
                if stop_poll.wait(0.05):
                    return

    threading.Thread(target=reader, daemon=True).start()
    threading.Thread(target=poller, daemon=True).start()
    push_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    while True:
        with has_work:
            while not stopped.is_set() and not stdin_eof.is_set() and (not identity or not incoming):
                has_work.wait()
            if stopped.is_set():
                break
            if not identity or not incoming:
                stopped.set()
                stop_poll.set()
                has_work.notify_all()
                break
            messages = list(incoming)
            incoming.clear()
            payload = {**identity, "messages": messages, "wait_ms": 0, "pull": False}
        try:
            reply = post_exchange(push_opener, payload)
        except Exception:
            if stopped.is_set():
                break
            # Never replay result/command messages after a lost HTTP reply. Reconnect
            # starts a new browser generation and old work becomes uncertain.
            disconnect_once("local_helper_unavailable", is_error=True)
            return 1
        try:
            if not handle_reply(reply):
                break
        except Exception:
            if stopped.is_set():
                break
            disconnect_once("stdout_write_failed", is_error=not stdin_eof.is_set())
            break
    return 1 if failed.is_set() else 0
