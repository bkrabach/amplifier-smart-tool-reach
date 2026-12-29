"""Model-free browser control, with explicit page/frame identity.

Playwright is imported only when a browser is requested. All mutable state belongs
to one asyncio loop (normally the companion engine's persistent loop).
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import inspect
import ipaddress
import math
import os
import shutil
import struct
import subprocess
import sys
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .node_runtime import NodeRuntimeError, ensure_playwright_nodejs


def _image_dimensions(data: bytes) -> tuple[int, int] | None:
    """Return (width, height) for PNG or JPEG bytes using stdlib only."""
    if len(data) >= 24 and data.startswith(b"\x89PNG\r\n\x1a\n"):
        return struct.unpack(">II", data[16:24])
    if len(data) >= 4 and data[:2] == b"\xff\xd8":
        i = 2
        n = len(data)
        while i + 1 < n:
            if data[i] != 0xFF:
                i += 1
                continue
            while i < n and data[i] == 0xFF:
                i += 1
            if i >= n:
                break
            marker = data[i]
            i += 1
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if i + 2 > n:
                break
            seg_len = struct.unpack(">H", data[i : i + 2])[0]
            if seg_len < 2 or i + seg_len > n:
                break
            if marker in {
                0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
            } and seg_len >= 7:
                height, width = struct.unpack(">HH", data[i + 3 : i + 7])
                return (width, height)
            i += seg_len
    return None



def installed_edge() -> str | None:
    """Find installed stable Edge without downloading a browser or changing it."""
    if sys.platform == "win32":
        candidates = [
            Path(root) / "Microsoft/Edge/Application/msedge.exe"
            for name in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")
            if (root := os.environ.get(name))
        ]
        commands = ("msedge",)
    elif sys.platform == "darwin":
        candidates = [
            root / "Microsoft Edge.app/Contents/MacOS/Microsoft Edge"
            for root in (Path("/Applications"), Path.home() / "Applications")
        ]
        commands = ("microsoft-edge", "msedge")
    else:
        candidates = [Path("/opt/microsoft/msedge/msedge")]
        commands = ("microsoft-edge", "microsoft-edge-stable", "msedge")
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return next((path for name in commands if (path := shutil.which(name))), None)


def browser_selection(channel: str | None = None, executable_path: str | None = None) -> dict:
    """Describe the actual launch choice; an explicit choice always wins."""
    if executable_path or channel:
        return {
            "name": "custom" if executable_path else channel,
            "channel": channel,
            "executable_path": executable_path,
            "fallback": False,
            "reason": "Caller selected the browser explicitly.",
        }
    edge = installed_edge()
    return {
        "name": "Microsoft Edge" if edge else "Chromium",
        "channel": "msedge" if edge else None,
        "executable_path": edge,
        "fallback": edge is None,
        "reason": (
            "Installed Microsoft Edge is the default."
            if edge
            else "Microsoft Edge was not found; using Playwright Chromium."
        ),
    }


def open_dashboard_browser(url: str) -> bool:
    """Prefer Edge; browser child output must never mix with CLI JSON."""
    import webbrowser

    override = os.environ.get("BROWSER")
    commands = []
    if override:
        for choice in override.split(os.pathsep):
            try:
                controller = webbrowser.get(choice)
            except webbrowser.Error:
                continue
            if getattr(controller, "name", None) and hasattr(controller, "args"):
                commands.append([controller.name, *[arg.replace("%s", url) for arg in controller.args]])
            elif sys.platform == "darwin":
                name = getattr(controller, "name", "default")
                commands.append(["/usr/bin/open", *([] if name == "default" else ["-a", name]), url])
    elif edge := installed_edge():
        commands.append([edge, url])
    elif sys.platform == "darwin":
        commands.append(["/usr/bin/open", url])
    elif sys.platform == "win32":
        os.startfile(url)
        return True
    elif opener := shutil.which("xdg-open"):
        commands.append([opener, url])
    for command in commands:
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=sys.platform != "win32",
            )
            if process.poll() in {None, 0}:
                return True
        except OSError:
            continue
    return False


def configure_browser_cache() -> str:
    """Use the same per-user browser cache for source, installer and frozen app.

    Playwright's frozen transport otherwise defaults to a bundle-local cache,
    while its CLI installer uses the user's cache. Preserve an explicit override.
    """
    if "PLAYWRIGHT_BROWSERS_PATH" not in os.environ:
        if sys.platform == "darwin":
            root = Path.home() / "Library" / "Caches"
        elif sys.platform == "win32":
            root = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        else:
            root = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(root.expanduser().resolve() / "ms-playwright")
    return os.environ["PLAYWRIGHT_BROWSERS_PATH"]


def existing_edge_endpoint(user_data_dir=None):
    """Use browser-enabled remote debugging; never restart/copy a user profile."""
    if user_data_dir is None:
        if sys.platform == "win32":
            root = (
                Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
                / "Microsoft/Edge/User Data"
            )
        elif sys.platform == "darwin":
            root = Path.home() / "Library/Application Support/Microsoft Edge"
        else:
            root = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "microsoft-edge"
    else:
        root = Path(user_data_dir).expanduser()
    try:
        lines = (root / "DevToolsActivePort").read_text().splitlines()
        port = int(lines[0])
        path = lines[1]
        if not 1 <= port <= 65535 or not path.startswith("/devtools/browser/"):
            raise ValueError("Invalid endpoint")
    except (OSError, ValueError, IndexError) as exc:
        raise BrowserError(
            "browser_debugging_unavailable",
            "In the running Edge profile open edge://inspect, choose Remote debugging and allow debugging for this browser instance. Or connect its Amplifier Reach extension. No browser was restarted.",
        ) from exc
    return f"ws://127.0.0.1:{port}{path}"


class BrowserError(RuntimeError):
    def __init__(self, code: str, message: str, *, outcome: str = "not_started", details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.outcome = outcome
        self.remedy = message
        if details is not None:
            self.details = dict(details)


PROXY_ENV_VAR = "AMPLIFIER_REACH_PROXY"
_PROXY_SCHEMES = {"http", "https", "socks", "socks4", "socks5", "socks5h"}


def _host_resolver_rules(proxy_host: str | None) -> str:
    rules = "MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"
    if not proxy_host or proxy_host == "127.0.0.1":
        return rules
    try:
        ipaddress.ip_address(proxy_host)
        return rules
    except ValueError:
        return f"{rules} , EXCLUDE {proxy_host}"


def browser_proxy_args(env: Mapping[str, str] | None = None) -> list[str]:
    """Return Chromium proxy flags when AMPLIFIER_REACH_PROXY is explicitly set.

    Ambient process proxy variables (HTTP_PROXY, HTTPS_PROXY, ALL_PROXY and
    lowercase equivalents) are intentionally ignored so host launches are never
    altered unexpectedly. Credentials embedded in the proxy URL are rejected so
    secrets can never appear in Chromium command-line arguments.
    """
    source = os.environ if env is None else env
    raw_proxy = source.get(PROXY_ENV_VAR, "").strip()
    if not raw_proxy:
        return []
    if any(ch.isspace() or ord(ch) < 32 for ch in raw_proxy):
        raise BrowserError("invalid_proxy", "Proxy URL must not contain whitespace or control characters.")
    parsed = urlsplit(raw_proxy)
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise BrowserError("invalid_proxy", "Proxy URL must not contain embedded credentials.")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise BrowserError("invalid_proxy", "Proxy URL has an invalid port.") from exc
    if parsed.scheme not in _PROXY_SCHEMES or not parsed.hostname or any(ch in parsed.hostname for ch in (",", ";")):
        raise BrowserError(
            "invalid_proxy",
            "Proxy URL must use http://, https://, socks://, socks4://, socks5:// or socks5h:// with a host.",
        )
    is_socks5h = parsed.scheme == "socks5h"
    chromium_proxy = "socks5://" + raw_proxy.split("://", 1)[1] if is_socks5h else raw_proxy
    args = [f"--proxy-server={chromium_proxy}"]
    resolve_mode = source.get("AMPLIFIER_REACH_PROXY_RESOLVE", "").strip().lower()
    if is_socks5h or resolve_mode == "remote":
        args.append(f"--host-resolver-rules={_host_resolver_rules(parsed.hostname)}")
    return args


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _remove_folder(path: Path, tries: int = 10) -> None:
    """Remove an ended browser's folder. Its processes can hold files for a moment after it ends."""
    for attempt in range(tries):
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists() or attempt == tries - 1:
            return
        time.sleep(0.2)


def _hold(folder: Path):
    """Mark a browser's folder as in use by this process for as long as the returned file stays open."""
    from .state import try_lock

    stream = open(folder / "owner.lock", "a+b")
    try_lock(stream)
    return stream


def _remove_abandoned_folders(root: Path, in_use: set[str]) -> None:
    """Remove the folders of separate browsers whose process ended without closing them.

    Their owner held a lock on owner.lock, and that lock ends with the process. A
    folder without the file comes from an older version and is left alone. So is
    one made within the last minute, whose owner may not hold its lock yet.
    """
    from .state import try_lock, unlock

    try:
        folders = [entry for entry in root.iterdir() if entry.name not in in_use]
    except OSError:
        return
    for folder in folders:
        marker = folder / "owner.lock"
        try:
            if time.time() - marker.stat().st_mtime < 60:
                continue
            with open(marker, "r+b") as stream:
                if not try_lock(stream):
                    continue
                unlock(stream)
        except OSError:
            continue
        _remove_folder(folder, tries=1)


def _console_entry(message) -> dict:
    entry: dict[str, Any] = {
        "type": message.type,
        "text": str(message.text)[:8192],
        "timestamp": time.time(),
    }
    location = getattr(message, "location", None)
    if isinstance(location, dict):
        url = location.get("url")
        if isinstance(url, str) and url:
            entry["url"] = url[:2048]
    return entry


def _pageerror_entry(error) -> dict:
    name = getattr(error, "name", None)
    message = getattr(error, "message", None)
    text = str(message) if message else str(error)
    if isinstance(name, str) and name and text and not text.startswith(f"{name}:"):
        text = f"{name}: {text}"
    elif isinstance(name, str) and name and not text:
        text = name
    return {
        "type": "pageerror",
        "text": text[:8192],
        "timestamp": time.time(),
    }


@dataclass
class _Page:
    page: Any
    browser_id: str
    page_id: str = field(default_factory=lambda: _id("page"))
    epoch: int = 0
    refs: dict = field(default_factory=dict)
    frames: dict = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    downloads: list = field(default_factory=list)
    console: list = field(default_factory=list)
    errors_dropped: int = 0
    owned: bool = True
    last_activity: float = 0.0
    last_observed_activity: float = 0.0
    observed_epoch: int = -1
    browser: Any = None  # kept so that a closed page can still be described after its browser ended


_ACTIVITY_SCRIPT = """(() => {
  if (globalThis.__reachActivity) return;
  const state = {last: 0, agent: false};
  Object.defineProperty(globalThis, '__reachActivity', {value:state, configurable:false});
  for (const name of ['pointerdown','keydown','wheel','input']) {
    addEventListener(name, event => {
      if (!event.isTrusted) return;
      // A wheel this tool sent can reach a busy page after its action has ended. The next wheel
      // within a few seconds of sending one is that wheel, and no later one.
      if (name === 'wheel' && state.ownWheel > Date.now()) { state.ownWheel = 0; return; }
      if (!state.agent) state.last = Date.now();
    }, {capture:true, passive:true});
  }
})()"""

# Announces one wheel of this tool's own to a document, and resolves when the document sees its next
# wheel, or after half a second when the wheel went to another document or nowhere.
_WHEEL_SEEN = """() => {
  const state = globalThis.__reachActivity;
  if (!state) return;
  state.ownWheel = Date.now() + 5000;
  state.wheel = new Promise(done => {
    const timer = setTimeout(done, 500, false);
    addEventListener('wheel', () => { clearTimeout(timer); done(true); }, {capture:true, once:true, passive:true});
  });
}"""


@dataclass
class _Browser:
    context: Any
    browser: Any
    browser_id: str
    owned: bool
    headless: bool | None
    display: str | None = None
    selection: dict | None = None
    held: Any = None  # the open owner.lock of a browser this helper started


EXTENSION_READ = frozenset(
    "snapshot query read describe page_state activity tabs windows frames history_list bookmarks_list sessions_list top_sites reading_list cookies_list downloads_list wait_download wait_for wait_text screenshot mhtml nav_history dom_snapshot accessibility resource_tree resource_content cache_names cache_entries cache_response network errors console retained archive_catalog archive_read".split()
)
EXTENSION_ACTIONS = tuple(
    sorted(
        EXTENSION_READ
        | set(
            "click type key keys hover drag select check scroll back forward reload navigate tab_open tab_close tab_activate attach detach extension_reload fetch_bytes grab_image download investigation_start investigation_stop response_body eval retain_snapshot archive archive_convert profiles new_tab close_tab cookies downloads reload_extension tab_move tab_update tab_duplicate tab_group tab_ungroup group_update window_create window_update window_close bookmark_create bookmark_update bookmark_remove session_restore reading_list_add reading_list_remove download_cancel download_pause download_resume download_erase".split()
        )
    )
)


def _validate_action_params(action: str, params: dict, *, extension: bool) -> None:
    """Normalize aliases and validate required parameters before browser dispatch."""
    if action == "eval":
        if "expression" in params and "script" in params and params["expression"] != params["script"]:
            raise BrowserError(
                "invalid_arguments",
                "Pass expression or script, not conflicting values.",
                details={"effect": "none"},
            )
        if "expression" not in params and "script" in params:
            params["expression"] = params.pop("script")
        else:
            params.pop("script", None)
        expression = params.get("expression")
        if not isinstance(expression, str) or not expression:
            raise BrowserError(
                "invalid_arguments",
                "eval requires a non-empty string expression (or script) parameter.",
                details={"effect": "none"},
            )
        return
    if action == "type":
        if not isinstance(params.get("text"), str):
            raise BrowserError(
                "invalid_arguments",
                "type requires a string text parameter.",
                details={"effect": "none"},
            )
        return
    if action == "navigate":
        url = params.get("url")
        if not isinstance(url, str) or not url:
            raise BrowserError(
                "invalid_arguments",
                "navigate requires a non-empty string url parameter.",
                details={"effect": "none"},
            )
        return
    if action == "select":
        if "values" not in params:
            raise BrowserError(
                "invalid_arguments",
                "Missing parameters for select: values",
                details={"effect": "none"},
            )
        return
    if action in {"keys", "key"}:
        if extension:
            raw = params.get("keys") if "keys" in params else params.get("key")
            if raw is None or raw == "" or raw == []:
                raise BrowserError(
                    "invalid_arguments",
                    f"Missing parameters for {action}: keys",
                    details={"effect": "none"},
                )
        elif "keys" not in params:
            raise BrowserError(
                "invalid_arguments",
                "Missing parameters for keys: keys",
                details={"effect": "none"},
            )
        return
    if not extension:
        required = {
            "drag": [] if params.get("path") else ["source", "destination"],
            "set_cookies": ["cookies"],
            "upload": ["paths"],
            "save_download": ["download_id", "path"],
        }
        missing = [name for name in required.get(action, []) if name not in params]
        if missing:
            raise BrowserError(
                "invalid_arguments",
                f"Missing parameters for {action}: {', '.join(missing)}",
                details={"effect": "none"},
            )


class BrowserManager:
    ACTIONS = (
        "navigate",
        "query",
        "eval",
        "click",
        "type",
        "keys",
        "scroll",
        "hover",
        "drag",
        "select",
        "check",
        "wait",
        "screenshot",
        "tabs",
        "new_tab",
        "close_tab",
        "frames",
        "cookies",
        "set_cookies",
        "clear_cookies",
        "storage_state",
        "upload",
        "downloads",
        "save_download",
        "console",
        "back",
        "forward",
        "reload",
    )

    def __init__(self, state_dir: Path):
        self.state_dir = Path(state_dir)
        self._playwright = None
        self._browsers: dict[str, _Browser] = {}
        self._pages: dict[str, _Page] = {}
        self._start_lock = asyncio.Lock()
        self._ending: dict[str, asyncio.Future] = {}
        self._cancel_event = None
        self._stop_checker = None
        self._activity_sensor = None
        from .browser_extension import ExtensionBroker

        self.extension = ExtensionBroker(self.state_dir)

    def set_cancel_event(self, event):
        self._cancel_event = event

    def set_activity_sensor(self, callback):
        """Internal read-only physical presence; this never grants native input."""
        self._activity_sensor = callback

    def set_stop_checker(self, callback):
        self._stop_checker = callback

    def _check_cancel(self, target=None):
        if self._stop_checker is not None and target is not None:
            self._stop_checker(target)
        if self._cancel_event is not None and self._cancel_event.is_set():
            raise BrowserError(
                "cancelled",
                "This work was cancelled; observe current state before starting new work.",
            )

    def capabilities(self) -> dict:
        from .browser_host import edge_data_access, edge_permission_setup

        installed = importlib.util.find_spec("playwright") is not None
        data_access = edge_data_access()
        extension_capabilities = {
            "available": True,
            "profiles": self.extension.profiles(discover=False),
            "route": "browser_extension",
            "setup": "amplifier-reach setup extension",
            "data_access": data_access,
            "actions": list(EXTENSION_ACTIONS),
        }
        if data_access == "denied":
            extension_capabilities["permission_setup"] = edge_permission_setup()
        return {
            "available": installed,
            "reason": None if installed else "Install Amplifier Reach's browser extra (playwright).",
            "backend": "playwright",
            "default_browser": browser_selection(),
            "route": "browser_protocol",
            "actions": list(self.ACTIONS),
            "headless": True,
            "cdp_attach": True,
            "native_keyboard": False,
            "input_features": {
                "click_count": True,
                "modifiers": True,
                "drag_path": True,
                "scroll_origin": True,
                "hover": True,
                "key_repeat": False,
                "scroll_units": ["pixels"],
            },
            "physical_input_attribution": {
                "extension_dom": "Trusted page events; silent operations do not reserve the desktop.",
                "extension_cdp": "Exact expected events are matched once; unmatched input interrupts between dispatch steps. Identical simultaneous events and browser chrome require an OS sensor.",
                "os_sensor": "Read-only native presence when already available; checked per focused-tab CDP burst.",
                "playwright": "Best-effort trusted DOM events; not proof of concurrent physical-input attribution.",
            },
            "background": "page-bound protocol operations; native dialogs unsupported",
            "extension": extension_capabilities,
        }

    async def _start(self):
        async with self._start_lock:
            if self._playwright is None:
                configure_browser_cache()
                try:
                    from playwright.async_api import async_playwright
                except ImportError as exc:
                    raise BrowserError(
                        "browser_dependency_missing", "Install Amplifier Reach with its browser dependencies."
                    ) from exc
                try:
                    await asyncio.to_thread(ensure_playwright_nodejs, allow_path=False)
                except NodeRuntimeError as exc:
                    raise BrowserError(exc.code, exc.message, details=exc.details or None) from exc
                self._playwright = await async_playwright().start()
                await asyncio.to_thread(_remove_abandoned_folders, self.state_dir / "browsers", set(self._browsers))
        return self._playwright

    def _register(self, page, browser_id: str, owned: bool) -> _Page:
        for record in self._pages.values():
            if record.page is page:
                return record
        record = _Page(page=page, browser_id=browser_id, owned=owned, browser=self._browsers.get(browser_id))
        if record.browser is None:
            return record  # its browser has ended; nothing can select this page
        self._pages[record.page_id] = record
        page.set_default_timeout(10_000)

        def navigated(_frame):
            record.epoch += 1
            record.refs.clear()

        def download(item):
            record.downloads.append({"id": _id("download"), "item": item})

        def append_console(entry: dict) -> None:
            record.console.append(entry)
            if len(record.console) > 100:
                for dropped in record.console[:-100]:
                    if dropped.get("type") in {"error", "pageerror"}:
                        record.errors_dropped += 1
                del record.console[:-100]

        def console(message):
            append_console(_console_entry(message))

        def pageerror(error):
            append_console(_pageerror_entry(error))

        def closed(_page):
            # Also reached when the page closes itself or a person closes its window.
            self._begin_end_if_empty(browser_id)

        page.on("framenavigated", navigated)
        page.on("download", download)
        page.on("console", console)
        page.on("pageerror", pageerror)
        if owned:
            page.on("close", closed)
        return record

    def _begin_end_if_empty(self, browser_id: str) -> asyncio.Future | None:
        """Start ending a browser this helper started once its last page has closed.

        Nothing can select a browser without a page, so it would otherwise run, and
        keep its profile folder, until the helper stops. Returns the ending in
        progress, or None while the browser has a page or is not this helper's.
        """
        ending = self._ending.get(browser_id)
        if ending is not None:
            return ending
        browser = self._browsers.get(browser_id)
        if browser is None or not browser.owned:
            return None
        try:
            if any(not page.is_closed() for page in browser.context.pages):
                return None
        except Exception:
            pass  # the browser is already gone
        del self._browsers[browser_id]
        ending = self._ending[browser_id] = asyncio.ensure_future(self._end(browser))
        ending.add_done_callback(lambda _task: self._ending.pop(browser_id, None))
        return ending

    async def _end_if_empty(self, browser_id: str) -> None:
        """Return once a browser left without a page has ended; a request that is cancelled does not stop that."""
        ending = self._begin_end_if_empty(browser_id)
        if ending is not None:
            await asyncio.shield(ending)

    async def _end(self, browser: _Browser) -> None:
        """Close one owned browser, forget its pages and remove its profile folder."""
        for page_id in [key for key, record in self._pages.items() if record.browser_id == browser.browser_id]:
            del self._pages[page_id]
        try:
            await browser.context.close()
        except Exception:
            pass  # it ended by itself, for example because a person quit it
        if browser.held is not None:
            browser.held.close()
        await asyncio.to_thread(_remove_folder, self.state_dir / "browsers" / browser.browser_id)

    def _target(self, record: _Page) -> dict:
        browser = self._browsers.get(record.browser_id) or record.browser
        return {
            "kind": "browser",
            "id": record.page_id,
            "page_id": record.page_id,
            "browser_id": record.browser_id,
            "url": record.page.url,
            "owned": record.owned,
            "headless": browser.headless,
            "display": browser.display,
            "route": "browser_protocol",
            "generation": record.epoch,
            "browser_selection": browser.selection,
        }

    def targets(self) -> list[dict]:
        return [
            self._target(p) for p in self._pages.values() if not p.page.is_closed()
        ] + self.extension.targets()

    def _resolve(self, target: dict) -> _Page:
        if not isinstance(target, dict):
            raise BrowserError("invalid_target", "Select a browser target returned by AmplifierReach.")
        page_id = target.get("page_id") or target.get("id")
        record = self._pages.get(page_id)
        if record is None or record.page.is_closed():
            raise BrowserError(
                "target_unavailable", "The selected page is closed or unknown; select an existing page."
            )
        if target.get("browser_id", record.browser_id) != record.browser_id:
            raise BrowserError("target_mismatch", "Page and browser identities do not match.")
        return record

    async def open(
        self,
        url: str = "about:blank",
        headless: bool = True,
        *,
        channel: str | None = None,
        executable_path: str | None = None,
        viewport: dict | None = None,
        display: str | None = None,
        xauthority: str | None = None,
        **kwargs,
    ) -> dict:
        if kwargs:
            raise BrowserError("invalid_arguments", f"Unknown browser options: {', '.join(kwargs)}")
        proxy_args = browser_proxy_args()
        pw = await self._start()
        browser_id = _id("browser")
        profile = self.state_dir / "browsers" / browser_id / "profile"
        profile.mkdir(parents=True, exist_ok=True)
        held = _hold(profile.parent)
        options = {
            "headless": headless,
            "accept_downloads": True,
            "viewport": viewport or {"width": 1280, "height": 800},
        }
        selection = browser_selection(channel, executable_path)
        if selection["channel"]:
            options["channel"] = selection["channel"]
        if selection["executable_path"]:
            options["executable_path"] = selection["executable_path"]
        if sys.platform == "darwin":
            from amplifier_reach_macos.browser_launch import owned_browser_launch_args

            options["args"] = owned_browser_launch_args()
        if (display or xauthority) and sys.platform.startswith("linux"):
            from amplifier_reach_linux.desktop import X11_BROWSER_ARGS, x11_env

            # A window for one X display. Without this a browser that prefers Wayland opens in
            # the desktop session the helper was started in instead.
            options["env"] = x11_env(display, xauthority)
            options["args"] = [*options.get("args", []), *X11_BROWSER_ARGS]
        elif display or xauthority:
            launch_env = dict(os.environ)
            if display:
                launch_env["DISPLAY"] = display
            if xauthority:
                launch_env["XAUTHORITY"] = xauthority
            options["env"] = launch_env
        if proxy_args:
            options["args"] = [*options.get("args", []), *proxy_args]
        try:
            context = await pw.chromium.launch_persistent_context(str(profile), **options)
        except Exception as exc:
            # Playwright closes failed launches before rejecting. Remove only
            # this newly allocated profile, never another browser's state.
            cleanup_error = None
            held.close()
            try:
                shutil.rmtree(profile.parent)
            except OSError as error:
                cleanup_error = str(error)
            detail = str(exc).split("Call log:", 1)[0].strip()[:2000]
            if cleanup_error:
                detail += f" Owned failed profile retained at {profile.resolve()}: {cleanup_error}. Close its process before removing it."
            raise BrowserError(
                "browser_launch_failed",
                f"{selection['name']} launch failed. Run `amplifier-reach setup browser`, or select an installed "
                "browser with channel or executable_path. No alternative browser was launched. " + detail,
            ) from exc
        self._browsers[browser_id] = _Browser(
            context, context.browser, browser_id, True, headless, display, selection, held
        )
        await context.add_init_script(_ACTIVITY_SCRIPT)
        context.on("page", lambda p: self._register(p, browser_id, True))
        page = context.pages[0] if context.pages else await context.new_page()
        record = self._register(page, browser_id, True)
        await page.evaluate(_ACTIVITY_SCRIPT)
        try:
            if url != "about:blank":
                await page.goto(url, wait_until="domcontentloaded")
        except Exception as exc:
            # Retain the launched target so callers can inspect a failed navigation.
            err = BrowserError(
                "navigation_failed",
                f"Browser opened but navigation did not finish: {type(exc).__name__}. Inspect targets before retrying.",
                outcome="unknown",
            )
            err.target = self._target(record)
            raise err from exc
        return {"status": "completed", "target": self._target(record), "route": "browser_protocol"}

    async def connect(self, endpoint: str | None = None, *, user_data_dir: str | None = None) -> dict:
        if endpoint is None:
            endpoint = existing_edge_endpoint(user_data_dir)
        if urlsplit(endpoint).scheme not in {"http", "https", "ws", "wss"}:
            raise BrowserError("invalid_endpoint", "Supply an HTTP(S) or WS(S) Chromium debugging endpoint.")
        pw = await self._start()
        try:
            browser = await pw.chromium.connect_over_cdp(endpoint)
        except Exception as exc:
            raise BrowserError(
                "browser_connection_failed",
                "Cannot connect to that Chromium debugging endpoint; check the address and browser debugging configuration.",
            ) from exc
        selected = []
        for context in browser.contexts:
            browser_id = _id("browser")
            self._browsers[browser_id] = _Browser(context, browser, browser_id, False, None)
            await context.add_init_script(_ACTIVITY_SCRIPT)
            context.on("page", lambda p, bid=browser_id: self._register(p, bid, False))
            for page in context.pages:
                # Inventory never evaluates every existing page or wakes its renderer.
                selected.append(self._target(self._register(page, browser_id, False)))
        return {
            "status": "completed",
            "targets": selected,
            "route": "browser_protocol",
            "note": "Attached existing sessions; no profile copied or new page selected.",
        }

    async def activity(self, target: dict) -> dict:
        """Page-local activity signal. Native browser chrome needs the OS sensor."""
        if target.get("route") == "browser_extension" or target.get("profile_id"):
            return await self._extension_command("activity", target, {})
        record = self._resolve(target)
        latest = 0.0
        for frame in record.page.frames:
            try:
                latest = max(latest, await frame.evaluate("() => globalThis.__reachActivity?.last || 0"))
            except Exception:
                continue  # A navigating frame is independently invalidated.
        if latest > record.last_activity:
            record.last_activity = latest
            record.epoch += 1
            record.refs.clear()
        return {
            "scope": "page",
            "idle_seconds": max(0, time.time() - latest / 1000) if latest else None,
            "generation": record.epoch,
            "attribution": "trusted DOM input outside Amplifier Reach input; best effort",
        }

    async def _idle(self, record: _Page, wait_seconds: float, idle_seconds: float = 1.0):
        deadline = time.monotonic() + wait_seconds
        while True:
            self._check_cancel(self._target(record))
            activity = await self.activity(self._target(record))
            if activity["idle_seconds"] is None or activity["idle_seconds"] >= idle_seconds:
                return
            if time.monotonic() >= deadline:
                raise BrowserError(
                    "user_active", "Waiting while you use this page; retry automatically once it is idle."
                )
            await asyncio.sleep(min(0.1, max(0, deadline - time.monotonic())))

    async def target_idle_seconds(self, target: dict) -> float | None:
        return (await self.activity(target))["idle_seconds"]

    async def _mark_input(self, record: _Page, active: bool):
        for frame in record.page.frames:
            try:
                await frame.evaluate(
                    "value => {if(globalThis.__reachActivity) globalThis.__reachActivity.agent=value}", active
                )
            except Exception:
                continue

    def _frame(self, record: _Page, frame_id: str | None):
        if frame_id is None:
            return record.page.main_frame
        frame = record.frames.get(frame_id)
        if frame is None or frame.is_detached():
            raise BrowserError("stale_frame", "The selected frame is unavailable; list frames again.")
        return frame

    async def _element(self, record: _Page, params: dict):
        ref = params.get("ref")
        if ref:
            stored = record.refs.get(ref)
            if stored is None or stored[0] != record.epoch:
                raise BrowserError(
                    "stale_reference",
                    "This element belongs to an earlier observation; observe the page again.",
                )
            element = stored[1]
            if not await element.evaluate("e => e.isConnected"):
                raise BrowserError(
                    "stale_reference", "The selected element was removed; observe the page again."
                )
            return element
        selector = params.get("selector")
        if not isinstance(selector, str) or not selector:
            raise BrowserError("element_required", "Supply an observation ref or an explicit selector.")
        frame = self._frame(record, params.get("frame_id"))
        locator = frame.locator(selector)
        count = await locator.count()
        if count != 1:
            raise BrowserError(
                "ambiguous_element" if count else "element_not_found",
                f"Selector matched {count} elements; choose exactly one.",
            )
        return locator

    async def _query(self, record: _Page, params: dict) -> dict:
        frame = self._frame(record, params.get("frame_id"))
        selector = params.get("selector", "button,a,input,textarea,select,[role],[contenteditable=true]")
        limit = int(params.get("limit", 100))
        if not 1 <= limit <= 2000:
            raise BrowserError("invalid_limit", "Element limit must be between 1 and 2000.")
        handles = await frame.query_selector_all(selector)
        result = []
        for element in handles[:limit]:
            info = await element.evaluate("""e => ({tag:e.tagName.toLowerCase(),role:e.getAttribute('role'),
                text:(e.innerText || e.getAttribute('aria-label') || e.getAttribute('placeholder') || '').slice(0,1000),
                type:e.getAttribute('type'),name:e.getAttribute('name'),disabled:!!e.disabled,
                checked:('checked' in e)?e.checked:null})""")
            info["bounds"] = await element.bounding_box()
            ref = _id("element")
            record.refs[ref] = (record.epoch, element)
            info["ref"] = ref
            result.append(info)
        for element in handles[limit:]:
            await element.dispose()
        return {
            "elements": result,
            "total": len(handles),
            "truncated": len(handles) > limit,
            "generation": record.epoch,
        }

    @staticmethod
    def _normalize_detail(value) -> str:
        if value is None:
            return "inspect"
        if not isinstance(value, str) or value not in {"fast", "inspect"}:
            raise BrowserError("invalid_request", "detail must be 'fast' or 'inspect'.", outcome="not_started")
        return value

    async def _screenshot(self, record: _Page, *, full_page: bool = False, detail: str = "inspect") -> dict:
        fast = detail == "fast"
        t0 = time.monotonic()
        if fast:
            data = await record.page.screenshot(type="jpeg", quality=80, scale="css", full_page=full_page)
            media_type = "image/jpeg"
        else:
            data = await record.page.screenshot(type="png", full_page=full_page)
            media_type = "image/png"
        capture_ms = round((time.monotonic() - t0) * 1000.0, 2)
        dims = _image_dimensions(data)
        if dims is None:
            raise BrowserError("screenshot_failed", "Could not decode screenshot dimensions.")
        width, height = dims
        geometry = await record.page.evaluate("""() => ({viewport_width:innerWidth,viewport_height:innerHeight,
            device_scale_factor:devicePixelRatio,scroll_x:scrollX,scroll_y:scrollY,
            document_width:Math.max(document.documentElement.scrollWidth,innerWidth),
            document_height:Math.max(document.documentElement.scrollHeight,innerHeight)})""")
        rect = {
            "x": -geometry["scroll_x"] if full_page else 0,
            "y": -geometry["scroll_y"] if full_page else 0,
            "width": geometry["document_width"] if full_page else geometry["viewport_width"],
            "height": geometry["document_height"] if full_page else geometry["viewport_height"],
        }
        geometry.update(
            pixel_width=width,
            pixel_height=height,
            target_rect=rect,
            screenshot_scale_x=width / rect["width"],
            screenshot_scale_y=height / rect["height"],
        )
        return {
            "media_type": media_type,
            "base64": base64.b64encode(data).decode(),
            "width": width,
            "height": height,
            "bytes": len(data),
            "captured_at": _now(),
            "coordinate_space": "CSS viewport pixels",
            "full_page": full_page,
            "geometry": geometry,
            "timings": {"capture_ms": capture_ms, "bytes": len(data)},
        }

    async def observe(self, target: dict, screenshot: bool = True, *, detail: str | None = None, **params) -> dict:
        effective_detail = self._normalize_detail(detail)
        if target.get("route") == "browser_extension" or target.get("profile_id"):
            if target.get("tab_id") is None:
                raise BrowserError(
                    "tab_required",
                    "A browser profile has no page to observe. Select one of its tabs from browser.targets.",
                )
            current = {k: v for k, v in target.items() if k != "document_id"}
            result = await self._extension_command("snapshot", current, params)
            updated = {
                **target,
                "document_id": result["document_id"],
                "observed_activity": result.get("observed_activity"),
                "page_document": result.get("page_document"),
            }
            observed = {"status": "completed", "route": "browser_extension", "target": updated, **result}
            if screenshot:
                try:
                    t0 = time.monotonic()
                    shot_params = {"detail": effective_detail} if effective_detail != "inspect" else {}
                    shot = await self._extension_command("screenshot", updated, shot_params)
                    capture_ms = round((time.monotonic() - t0) * 1000.0, 2)
                    observed["screenshot"] = shot
                    shot_b64 = shot.get("base64") if isinstance(shot, dict) else None
                    shot_bytes = (len(shot_b64) * 3) // 4 if isinstance(shot_b64, str) else None
                    timings = {"capture_ms": capture_ms}
                    if shot_bytes is not None:
                        timings["bytes"] = shot_bytes
                    observed["timings"] = timings
                except BrowserError as exc:
                    observed["screenshot_error"] = {"code": exc.code, "message": str(exc)}
            return observed
        record = self._resolve(target)
        async with record.lock:
            return await self._observe(record, screenshot, params, detail=effective_detail)

    async def _observe(self, record: _Page, screenshot: bool, params: dict, *, detail: str = "inspect") -> dict:
        """Capture under the caller's page lock, including refresh-before-replan."""
        await self.activity(self._target(record))
        observed_activity, observed_epoch = record.last_activity, record.epoch
        query = await self._query(record, params)
        frame = self._frame(record, params.get("frame_id"))
        text = await frame.locator("body").inner_text() if await frame.locator("body").count() else ""
        result = {
            "status": "completed",
            "target": self._target(record),
            "route": "browser_protocol",
            "observed_at": _now(),
            "title": await record.page.title(),
            "text": text[:30000],
            "text_truncated": len(text) > 30000,
            **query,
        }
        result["focus"] = await frame.evaluate(
            "() => ({tag:document.activeElement?.tagName,id:document.activeElement?.id,"
            "name:document.activeElement?.getAttribute('name')})"
        )
        try:
            result["accessibility"] = await frame.locator("body").aria_snapshot(timeout=2000)
        except Exception:
            result["accessibility"] = None
            result["accessibility_reason"] = "This page did not provide an accessibility snapshot."
        if screenshot:
            from playwright.async_api import TimeoutError as PictureLate

            try:
                shot = await self._screenshot(record, detail=detail)
                shot_timings = shot.pop("timings", None)
                result["screenshot"] = shot
                if isinstance(shot_timings, dict):
                    result["timings"] = shot_timings
            except (PictureLate, TimeoutError):
                # The text and elements already read are worth having when the picture is late.
                # Any other failure, such as a page that closed meanwhile, is the observation's own.
                result["screenshot_error"] = {
                    "code": "screenshot_failed",
                    "message": "The page's picture was not taken in time. "
                    "The rest of this observation is complete; observe again for the picture.",
                }
        record.last_observed_activity = observed_activity
        record.observed_epoch = observed_epoch
        return result

    async def action(
        self,
        target: dict,
        action: str,
        params: dict | None = None,
        *,
        idle_seconds: float | None = None,
    ) -> dict:
        params = dict(params or {})
        raw_idle = params.pop("idle_seconds", None)
        if idle_seconds is None:
            idle_seconds = raw_idle
        if idle_seconds is not None:
            if (
                isinstance(idle_seconds, bool)
                or not isinstance(idle_seconds, (int, float))
                or not math.isfinite(idle_seconds)
                or not 0.0 <= float(idle_seconds) <= 10.0
            ):
                raise BrowserError("invalid_request", "idle_seconds must be a finite number between 0 and 10.")
            idle_seconds = float(idle_seconds)
        wait_seconds = params.pop("wait_seconds", 10)
        if action == "scroll" and params.get("units", params.get("scroll_units", "pixels")) != "pixels":
            raise BrowserError(
                "unsupported_scroll_units",
                "Browser scrolling uses CSS pixels; wheel-click units are not silently converted.",
            )
        if action in {"keys", "key"} and params.get("repeat", 1) != 1:
            raise BrowserError(
                "unsupported_action",
                "This browser route does not support key repeat; send explicit atomic chords.",
            )
        if target.get("route") == "browser_extension" or target.get("profile_id"):
            if action not in EXTENSION_ACTIONS:
                raise BrowserError(
                    "unsupported_action", f"Browser extension action {action!r} is unsupported."
                )
            if params.get("route") == "native":
                raise BrowserError(
                    "unsupported_route",
                    "Select an exact native window for real OS input; this route is browser-only.",
                )
            if params.get("route") == "browser_protocol":
                params["trusted"] = True
            _validate_action_params(action, params, extension=True)
            if action == "profiles":
                return {"status": "completed", "result": self.extension.profiles()}
            if action == "retained":
                value = self.extension.retained(target["profile_id"], **params)
            elif action in {"archive", "archive_catalog", "archive_convert", "archive_read"}:
                from .browser_archive import archive_operation

                value = await archive_operation(
                    self.state_dir, self._extension_command, target, action, params
                )
            else:
                if action == "screenshot" and "detail" in params:
                    self._normalize_detail(params.get("detail"))
                params = {
                    **{k: target[k] for k in ("observed_activity", "page_document") if k in target},
                    **params,
                }
                if idle_seconds is not None and "idle_ms" not in params:
                    params["idle_ms"] = int(round(idle_seconds * 1000))
                value = await self._extension_command(action, target, params, idle_seconds=idle_seconds)
            return {
                "status": value.get("status", "completed")
                if isinstance(value, dict) and action in {"archive", "archive_convert"}
                else "completed",
                "route": "browser_extension",
                "target": target,
                "action": action,
                "result": value,
                "effect": "read" if action in EXTENSION_READ else "delivered",
            }
        if action not in self.ACTIONS:
            raise BrowserError("unsupported_action", f"Browser action {action!r} is unsupported.")
        if params.get("route") not in {None, "browser_protocol"}:
            raise BrowserError(
                "unsupported_route",
                "This backend delivers browser protocol input, not native keyboard or pointer input.",
            )
        record = self._resolve(target)
        _validate_action_params(action, params, extension=False)
        read_only = action in {
            "query",
            "screenshot",
            "tabs",
            "frames",
            "cookies",
            "storage_state",
            "downloads",
            "console",
            "wait",
        }
        own_input = action in {
            "click",
            "type",
            "keys",
            "scroll",
            "hover",
            "drag",
            "select",
            "check",
            "upload",
        }
        async with record.lock:
            if not read_only:
                await self._idle(
                    record,
                    max(0, float(wait_seconds)),
                    1.0 if idle_seconds is None else idle_seconds,
                )
                changed_activity = record.last_activity > record.last_observed_activity
                changed_page = record.observed_epoch >= 0 and record.epoch != record.observed_epoch
                coordinates = action in {"click", "hover"} and ("x" in params or "y" in params)
                focused_input = action in {"keys", "type"} and not (
                    params.get("selector") or params.get("ref")
                )
                if ((coordinates or focused_input) and (changed_activity or changed_page)) or (
                    params.get("ref") and changed_activity
                ):
                    observation = await self._observe(record, True, {})
                    self._check_cancel(self._target(record))
                    return {
                        "status": "not_started",
                        "code": "reobserve_required",
                        "effect": "none",
                        "target": self._target(record),
                        "route": "browser_protocol",
                        "observation": observation,
                        "message": "The page changed while you were using it. Use this fresh observation to choose the next action; no input was sent.",
                    }
            if own_input:
                await self._mark_input(record, True)
            try:
                if not read_only:
                    self._check_cancel(self._target(record))
                value = await self._action(record, action, params)
            except BrowserError:
                raise
            except Exception as exc:
                raise BrowserError(
                    "browser_action_failed" if read_only else "action_outcome_unknown",
                    f"Browser {action} did not finish: {type(exc).__name__}. Inspect the selected page before retrying.",
                    outcome="failed" if read_only else "unknown",
                ) from exc
            finally:
                if own_input:
                    await self._mark_input(record, False)
            response = {
                "status": "completed",
                "target": self._target(record),
                "action": action,
                "route": "browser_protocol",
                "effect": "read"
                if action
                in {
                    "query",
                    "screenshot",
                    "tabs",
                    "frames",
                    "cookies",
                    "storage_state",
                    "downloads",
                    "console",
                }
                else "delivered",
                "result": value,
            }
            if action == "console":
                response["pageerror_captured"] = True
                response["errors_dropped"] = record.errors_dropped
            return response

    async def _action(self, record: _Page, action: str, p: dict):
        page = record.page
        frame = self._frame(record, p.get("frame_id"))
        if action == "navigate":
            response = await frame.goto(p["url"], wait_until="domcontentloaded")
            return {"url": frame.url, "http_status": response.status if response else None}
        if action in {"back", "forward", "reload"}:
            method = {"back": page.go_back, "forward": page.go_forward, "reload": page.reload}[action]
            response = await method(wait_until="domcontentloaded")
            return {"url": page.url, "http_status": response.status if response else None}
        if action == "query":
            return await self._query(record, p)
        if action == "eval":
            timeout = float(p.get("timeout_seconds", 30))
            if timeout <= 0:
                raise BrowserError("invalid_timeout", "Script timeout must be positive.")
            return await asyncio.wait_for(frame.evaluate(p["expression"], p.get("arg")), timeout)
        if action in {"click", "hover"} and ("x" in p or "y" in p):
            if p.get("selector") or p.get("ref") or p.get("frame_id"):
                raise BrowserError(
                    "invalid_arguments",
                    "Use page viewport coordinates or an element selector/reference, not both.",
                )
            if any(
                isinstance(p.get(key), bool)
                or not isinstance(p.get(key), (int, float))
                or not math.isfinite(p[key])
                for key in ("x", "y")
            ):
                raise BrowserError("invalid_arguments", "Coordinate input requires finite numeric x and y.")
            viewport = await page.evaluate("() => ({width:innerWidth,height:innerHeight})")
            if not (0 <= p["x"] < viewport["width"] and 0 <= p["y"] < viewport["height"]):
                raise BrowserError(
                    "invalid_arguments", "Coordinates must lie inside the selected page viewport."
                )
            if action == "click":
                await self._pointer_input(record, "click", p)
            else:
                await page.mouse.move(p["x"], p["y"])
            return {"x": p["x"], "y": p["y"], "coordinate_space": "CSS viewport pixels"}
        if action == "type" and not (p.get("selector") or p.get("ref")):
            for offset in range(0, len(p["text"]), 16):
                try:
                    self._check_cancel(self._target(record))
                except BrowserError as exc:
                    if offset:
                        exc.outcome = "unknown"
                    raise
                await page.keyboard.insert_text(p["text"][offset : offset + 16])
            return {"input_semantics": "browser_protocol", "destination": "focused_element"}
        if action in {"click", "type", "hover", "select", "check"}:
            element = await self._element(record, p)
            if action == "click":
                await element.click(
                    button=p.get("button", "left"),
                    click_count=int(p.get("count", 1)),
                    modifiers=p.get("modifiers"),
                )
            elif action == "type":
                if p.get("append", False):
                    for offset in range(0, len(p["text"]), 16):
                        try:
                            self._check_cancel(self._target(record))
                        except BrowserError as exc:
                            if offset:
                                exc.outcome = "unknown"
                            raise
                        chunk = p["text"][offset : offset + 16]
                        if hasattr(element, "press_sequentially"):
                            await element.press_sequentially(chunk)
                        else:
                            await element.type(chunk)
                else:
                    await element.fill(p["text"])
            elif action == "hover":
                await element.hover()
            elif action == "select":
                return await element.select_option(p["values"])
            else:
                await element.set_checked(bool(p.get("checked", True)))
            return None
        if action == "keys":
            keys = p["keys"]
            if isinstance(keys, list):
                keys = "+".join(keys)
            if p.get("selector") or p.get("ref"):
                element = await self._element(record, p)
                await element.press(keys)
            else:
                await page.keyboard.press(keys)
            return {"keys": keys, "input_semantics": "browser_protocol"}
        if action == "scroll":
            if p.get("origin"):
                await page.mouse.move(float(p["origin"]["x"]), float(p["origin"]["y"]))
                # The browser confirms a wheel before the page has seen it. Wait until the page has,
                # or the wheel arrives after this action and counts as a person's input.
                for each in page.frames:
                    try:
                        await each.evaluate(_WHEEL_SEEN)  # The wheel goes to whichever document is under the point.
                    except Exception:
                        continue  # A navigating frame is independently invalidated.
                await page.mouse.wheel(float(p.get("delta_x", 0)), float(p.get("delta_y", 500)))
                try:
                    # The wheel is delivered. A page can replace its timers, and a wheel can make it
                    # navigate, so the wait is limited here too and its failure is not the action's.
                    await asyncio.wait_for(page.evaluate("() => globalThis.__reachActivity?.wheel"), 1)
                except Exception:
                    pass
                return {"delivery": "browser_protocol", "origin": p["origin"]}
            x, y = float(p.get("delta_x", p.get("x", 0))), float(p.get("delta_y", p.get("y", 500)))
            if p.get("selector") or p.get("ref"):
                element = await self._element(record, p)
                await element.evaluate("(e,d) => e.scrollBy(d.x,d.y)", {"x": x, "y": y})
            else:
                await frame.evaluate("d => scrollBy(d.x,d.y)", {"x": x, "y": y})
            return None
        if action == "drag" and p.get("path"):
            return await self._pointer_input(record, "drag", p)
        if action == "drag":
            source = await self._element(record, {"selector": p["source"], "frame_id": p.get("frame_id")})
            destination = await self._element(
                record, {"selector": p["destination"], "frame_id": p.get("frame_id")}
            )
            if not hasattr(source, "drag_to"):
                raise BrowserError("unsupported_action", "Drag requires selectors for its two endpoints.")
            await source.drag_to(destination)
            return None
        if action == "wait":
            timeout = int(p.get("timeout_ms", 10_000))
            if not 1 <= timeout <= 120_000:
                raise BrowserError("invalid_timeout", "Wait timeout must be 1 to 120000 milliseconds.")
            if p.get("selector"):
                await frame.locator(p["selector"]).wait_for(state=p.get("state", "visible"), timeout=timeout)
            else:
                await asyncio.sleep(min(timeout, 1000) / 1000)
            return None
        if action == "screenshot":
            shot_detail = self._normalize_detail(p.get("detail") if "detail" in p else None)
            return await self._screenshot(record, full_page=bool(p.get("full_page", False)), detail=shot_detail)
        if action == "tabs":
            return [t for t in self.targets() if t["browser_id"] == record.browser_id]
        if action == "new_tab":
            new_page = await page.context.new_page()
            new_record = self._register(new_page, record.browser_id, record.owned)
            if p.get("url"):
                await new_page.goto(p["url"], wait_until="domcontentloaded")
            return self._target(new_record)
        if action == "close_tab":
            await page.close()
            await self._end_if_empty(record.browser_id)
            return {"closed": record.page_id}
        if action == "frames":
            result = []
            for child in page.frames:
                frame_id = next((key for key, value in record.frames.items() if value is child), None)
                if frame_id is None:
                    frame_id = _id("frame")
                    record.frames[frame_id] = child
                result.append(
                    {"id": frame_id, "url": child.url, "name": child.name, "main": child is page.main_frame}
                )
            return result
        if action == "cookies":
            return await page.context.cookies(p.get("urls"))
        if action == "set_cookies":
            await page.context.add_cookies(p["cookies"])
            return None
        if action == "clear_cookies":
            await page.context.clear_cookies()
            return None
        if action == "storage_state":
            return await page.context.storage_state()
        if action == "upload":
            element = await self._element(record, p)
            paths = p["paths"]
            if not isinstance(paths, list) or not paths:
                raise BrowserError("invalid_files", "Supply a nonempty list of files on the target device.")
            await element.set_input_files(
                [str(Path(path).expanduser().resolve(strict=True)) for path in paths]
            )
            return {"count": len(paths)}
        if action == "downloads":
            return [
                {"id": d["id"], "filename": d["item"].suggested_filename, "url": d["item"].url}
                for d in record.downloads
            ]
        if action == "save_download":
            item = next((d["item"] for d in record.downloads if d["id"] == p["download_id"]), None)
            if item is None:
                raise BrowserError(
                    "download_not_found", "List this page's downloads and select an existing download ID."
                )
            path = Path(p["path"]).expanduser().resolve()
            path.parent.mkdir(parents=True, exist_ok=True)
            await item.save_as(str(path))
            return {"path": str(path), "bytes": path.stat().st_size}
        if action == "console":
            return list(record.console)
        raise BrowserError("unsupported_action", f"Unsupported action: {action}")

    async def _pointer_input(self, record, action, params):
        page, held, pointer_down = record.page, [], False
        points = params.get("path") if action == "drag" else [{"x": params["x"], "y": params["y"]}]
        view = await page.evaluate("() => ({width:innerWidth,height:innerHeight})")
        if (
            not isinstance(points, list)
            or not points
            or any(
                not isinstance(p, dict)
                or any(
                    isinstance(p.get(k), bool)
                    or not isinstance(p.get(k), (int, float))
                    or not math.isfinite(p[k])
                    for k in ("x", "y")
                )
                or not (0 <= p["x"] < view["width"] and 0 <= p["y"] < view["height"])
                for p in points
            )
        ):
            raise BrowserError("invalid_coordinates", "Pointer path must stay inside this page viewport.")
        try:
            for modifier in params.get("modifiers", []):
                if modifier not in {"Alt", "Control", "Meta", "Shift"}:
                    raise BrowserError("invalid_modifier", "Use Alt, Control, Meta or Shift.")
                self._check_cancel(self._target(record))
                await page.keyboard.down(modifier)
                held.append(modifier)
            self._check_cancel(self._target(record))
            await page.mouse.move(points[0]["x"], points[0]["y"])
            if action == "click":
                await page.mouse.click(
                    points[0]["x"],
                    points[0]["y"],
                    button=params.get("button", "left"),
                    click_count=int(params.get("count", 1)),
                )
            else:
                await page.mouse.down(button=params.get("button", "left"))
                pointer_down = True
                for point in points[1:]:
                    self._check_cancel(self._target(record))
                    await page.mouse.move(point["x"], point["y"])
            return {"delivery": "browser_protocol", "coordinate_space": "CSS viewport pixels"}
        finally:
            if pointer_down:
                await page.mouse.up(button=params.get("button", "left"))
            for modifier in reversed(held):
                await page.keyboard.up(modifier)

    async def _extension_command(self, command, target, params, *, idle_seconds: float | None = None):
        from .browser_extension import ExtensionError

        required_idle = 1.0 if idle_seconds is None else idle_seconds

        async def sample():
            value = self._activity_sensor(target)
            return await value if inspect.isawaitable(value) else value

        protocol_input = command in {"click", "type", "key", "keys", "hover", "scroll", "drag"} and (
            params.get("trusted")
            or params.get("modifiers")
            or params.get("count", 1) > 1
            or params.get("button", "left") != "left"
            or command == "drag"
            or command in {"click", "hover"}
            and params.get("x") is not None
            or command == "scroll"
            and params.get("origin")
        )
        sensor = None
        next_sample = 0.0

        async def check(current, force=False):
            nonlocal next_sample
            self._check_cancel(current)
            if sensor is not None and (force or time.monotonic() >= next_sample):
                next_sample = time.monotonic() + 0.1
                now = await sample()
                if not now.get("available"):
                    raise BrowserError(
                        "activity_monitor_unavailable",
                        "Physical activity monitoring was lost during browser input; observe before choosing new work.",
                        outcome="unknown",
                    )
                now_idle = float(now["idle_seconds"])
                changed = (
                    sensor.get("activity_marker") is not None
                    and now.get("activity_marker") != sensor["activity_marker"]
                ) or (
                    sensor.get("activity_marker") is None
                    and now_idle < float(sensor["idle_seconds"])
                )
                if changed or now_idle < required_idle:
                    raise BrowserError(
                        "activity_interrupted",
                        "Human input overlapped browser protocol input. Wait for idle and observe; do not replay this input.",
                        outcome="unknown",
                    )

        try:
            self._check_cancel(target)
            if protocol_input and self._activity_sensor is not None:
                activity = await self.extension.command("activity", target, {}, self._check_cancel)
                if activity.get("tab_active") and activity.get("window_focused"):
                    probe = await sample()
                    if probe.get("available"):
                        if float(probe["idle_seconds"]) < required_idle:
                            raise BrowserError(
                                "user_active",
                                "You are using this browser window. Retry after idle and a fresh observation.",
                            )
                        sensor = probe
                    elif idle_seconds is not None and required_idle < 1.0:
                        raise BrowserError(
                            "activity_monitor_unavailable",
                            "Physical activity monitoring is unavailable for focused browser input; cannot lower idle_seconds.",
                            outcome="none",
                        )
            result = await self.extension.command(command, target, params, check)
            await check(target, force=True)
            if protocol_input and isinstance(result, dict):
                result["physical_activity_sensor"] = {
                    "used": sensor is not None,
                    "source": sensor.get("source") if sensor else None,
                }
            if command == "screenshot" and result.get("base64"):
                data = base64.b64decode(result["base64"])
                dims = _image_dimensions(data)
                if dims is not None:
                    result["width"], result["height"] = dims
                result["coordinate_space"] = "CSS viewport pixels"
                geometry = result.setdefault("geometry", {})
                rect = geometry.get("target_rect")
                if rect and result.get("width"):
                    geometry.update(
                        pixel_width=result["width"],
                        pixel_height=result["height"],
                        screenshot_scale_x=result["width"] / rect["width"],
                        screenshot_scale_y=result["height"] / rect["height"],
                    )
            return result
        except ExtensionError as exc:
            raise BrowserError(
                exc.code,
                str(exc),
                outcome=exc.outcome,
                details={"effect": "none"} if exc.outcome == "not_started" else None,
            ) from exc

    async def close(self, target: dict | None = None) -> dict:
        """Close a selected page, or shut down owned browsers and disconnect attachments."""
        if target is not None:
            if target.get("route") == "browser_extension" or target.get("profile_id"):
                return await self.action(target, "tab_close", {})
            record = self._resolve(target)
            async with record.lock:
                await record.page.close()
            await self._end_if_empty(record.browser_id)
            return {"status": "completed", "closed": record.page_id}
        self.extension.close()
        for browser_id, browser in list(self._browsers.items()):
            if browser.owned:
                del self._browsers[browser_id]
                await self._end(browser)
        if self._ending:
            await asyncio.gather(*list(self._ending.values()), return_exceptions=True)
        if self._playwright is not None:
            await self._playwright.stop()
        self._playwright = None
        self._pages.clear()
        self._browsers.clear()
        return {"status": "completed", "closed": "owned browsers", "attachments": "disconnected"}
