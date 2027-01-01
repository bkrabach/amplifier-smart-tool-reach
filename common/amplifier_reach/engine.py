"""One execution path for local, remote, scripted and agent-driven operations."""

import asyncio
import base64
import inspect
import json
import math
import platform
import tempfile
import threading
import time
import uuid
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import urlparse

from amplifier_reach import __version__, jobs
from amplifier_reach.errors import AmplifierReachError, incomplete_result
from amplifier_reach.native_input import INPUT_PROTOCOL_FEATURES
from amplifier_reach.native_input import input_requirements as _input_requirements
from amplifier_reach.state import ACCESS_MODE_ORDER, Store, digest
from amplifier_reach.state import access_mode as validate_access_mode

READ_ACTIONS = {"clipboard.read", "query", "evaluate", "eval", "read", "text", "screenshot", "get_zoom"}

OBSERVE_ONLY_METHODS = frozenset({
    "system.info",
    "system.capabilities",
    "system.connection",
    "control.status",
    "operations.get",
    "links.self",
    "desktop.displays",
    "desktop.targets",
    "desktop.foreground",
    "desktop.observe",
    "browser.profiles",
    "browser.targets",
    "browser.observe",
})

DEFAULT_SENSITIVE_APPS = frozenset({
    "passwords",
    "1password",
    "1password 7",
    "bitwarden",
    "keychain access",
    "lastpass",
    "dashlane",
    "keepassxc",
    "authy",
})

DEFAULT_SENSITIVE_TITLE_PATTERNS = (
    "privacy & security",
    "amplifier approval",
    "private browsing",
    "inprivate",
    "incognito",
)

DEFAULT_SENSITIVE_HOSTS = (
    "1password.com",
    "bitwarden.com",
    "lastpass.com",
    "dashlane.com",
    "keepass.info",
    "authy.com",
    "password-manager",
    "wallet",
    "login.microsoftonline.com",
    "accounts.google.com",
    "appleid.apple.com",
    "login.live.com",
)


def _normalize_denylist(extra):
    if extra is None:
        return []
    if not isinstance(extra, (list, tuple, set)) or not all(isinstance(item, str) for item in extra):
        raise AmplifierReachError(
            "invalid_request",
            "denylist must be a list of strings.",
            details={"effect": "none"},
        )
    seen = set()
    normalized = []
    for item in extra:
        cleaned = item.strip().lower()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            normalized.append(cleaned)
    return normalized


def _combined_denylist(extra_denylist, *, defaults=False):
    combined = (
        list(sorted(DEFAULT_SENSITIVE_APPS))
        + ["title:" + pattern for pattern in DEFAULT_SENSITIVE_TITLE_PATTERNS]
        if defaults else []
    )
    seen = set(combined)
    for item in extra_denylist:
        if item not in seen:
            seen.add(item)
            combined.append(item)
    return combined


def _app_name(value):
    return str(value or "").strip().lower().removesuffix(".app")


def _check_sensitive_desktop_target(target, extra_denylist, *, defaults=False):
    app = _app_name(target.get("app"))
    title = str(target.get("title") or "").strip().lower()
    for sensitive in _combined_denylist(extra_denylist, defaults=defaults):
        if app and app == _app_name(sensitive):
            raise AmplifierReachError(
                "sensitive_target_redacted",
                f"Observation of sensitive application '{target.get('app')}' was refused.",
                details={"effect": "none", "reason": "denylist", "matched": sensitive},
            )
    for pattern in DEFAULT_SENSITIVE_TITLE_PATTERNS if defaults else ():
        if title and pattern in title:
            raise AmplifierReachError(
                "sensitive_target_redacted",
                "Observation of sensitive window title was refused.",
                details={"effect": "none", "reason": "denylist", "matched": pattern},
            )
    for pattern in extra_denylist:
        if title and (
            title == pattern or (pattern.startswith("title:") and pattern[6:] and pattern[6:] in title)
        ):
            raise AmplifierReachError(
                "sensitive_target_redacted",
                "Observation of denylisted target was refused.",
                details={"effect": "none", "reason": "denylist", "matched": pattern},
            )


def _host_match(url, hosts):
    try:
        hostname = (urlparse(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return None
    if not hostname:
        return None
    return next((host for host in hosts if hostname == host or hostname.endswith("." + host)), None)


def _check_sensitive_browser_target(target, extra_denylist, *, defaults=False):
    if not isinstance(target, dict):
        return
    if defaults and target.get("incognito") is True:
        raise AmplifierReachError(
            "sensitive_target_redacted",
            "Observation of private or incognito browser tab was refused.",
            details={"effect": "none", "reason": "incognito"},
        )
    url = str(target.get("url") or "").strip().lower()
    hosts = list(DEFAULT_SENSITIVE_HOSTS) if defaults else []
    hosts.extend(extra_denylist)
    matched = _host_match(url, hosts)
    if defaults and url.rstrip("/") == "edge://settings/passwords":
        matched = "edge://settings/passwords"
    if matched is not None:
        raise AmplifierReachError(
            "sensitive_target_redacted",
            "Observation of sensitive browser target was refused.",
            details={"effect": "none", "reason": "denylist", "matched": matched},
        )


def _validate_exclude_window_ids(value):
    if value is None:
        return []
    if not isinstance(value, list) or any(isinstance(v, bool) or not isinstance(v, int) for v in value):
        raise AmplifierReachError(
            "invalid_request",
            "exclude_window_ids must be a list of integer CGWindowIDs.",
            details={"effect": "none"},
        )
    return list(value)


def _validate_idle_seconds(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise AmplifierReachError(
            "invalid_request",
            "idle_seconds must be a finite number between 0 and 10.",
            details={"effect": "none"},
        )
    seconds = float(value)
    if not 0.0 <= seconds <= 10.0:
        raise AmplifierReachError(
            "invalid_request",
            "idle_seconds must be between 0 and 10.",
            details={"effect": "none"},
        )
    return seconds


def _validate_detail(value):
    if value is None:
        return None
    if not isinstance(value, str) or value not in {"fast", "inspect"}:
        raise AmplifierReachError(
            "invalid_request",
            "detail must be 'fast' or 'inspect'.",
            details={"effect": "none"},
        )
    return value


def _validate_settle_ms(value) -> int:
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 5000:
        raise AmplifierReachError(
            "invalid_request",
            "settle_ms must be an integer between 0 and 5000.",
            details={"effect": "none"},
        )
    return value


def _activity_sensor_unavailable(activity, field: str) -> bool:
    if not isinstance(activity, dict):
        return True
    if activity.get("available") is False or activity.get("idle_available") is False:
        return True
    for key in ("physical_input_attribution", "source", "sensor", "attribution"):
        value = activity.get(key)
        if isinstance(value, str) and "unavailable" in value.lower():
            return True
    if activity.get("reason"):
        return True
    raw = activity.get(field, activity.get("idle_seconds"))
    if raw is None or isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
        return True
    return False


def _validate_region_target(target):
    rect = target.get("rect")
    if not isinstance(rect, dict):
        raise AmplifierReachError(
            "invalid_request",
            "Region observe target requires rect {x, y, width, height}.",
            details={"effect": "none"},
        )
    for key in ("x", "y", "width", "height"):
        val = rect.get(key)
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
            raise AmplifierReachError(
                "invalid_request",
                f"Region rect.{key} must be a finite number.",
                details={"effect": "none"},
            )
    if rect["width"] <= 0 or rect["height"] <= 0:
        raise AmplifierReachError(
            "invalid_request",
            "Region rect width and height must be positive.",
            details={"effect": "none"},
        )


def _observe_kwargs(
    observe_fn,
    *,
    screenshot,
    accessibility,
    detail=None,
    exclude_window_ids,
    denylist,
    required=(),
):
    kwargs = {"screenshot": screenshot}
    try:
        sig = inspect.signature(observe_fn)
    except (TypeError, ValueError):
        sig = None
    accepts_var = sig is not None and any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())

    def supported(name):
        return accepts_var or (sig is not None and name in sig.parameters)

    for name in set(required):
        if not supported(name):
            raise AmplifierReachError(
                "unsupported", f"This platform backend does not support {name} filtering.",
                details={"effect": "none"},
            )
    if detail is not None and supported("detail"):
        kwargs["detail"] = detail
    if supported("accessibility"):
        kwargs["accessibility"] = accessibility
    if supported("exclude_window_ids"):
        kwargs["exclude_window_ids"] = exclude_window_ids
    if supported("denylist"):
        kwargs["denylist"] = denylist
    return kwargs


# Browser targets that are valid to act on but have no page to observe.
NO_PAGE_TO_VIEW = {"tab_required", "would_wake", "document_unavailable"}

# Asking the helper about itself, or steering it, is not work on the computer. Every other call looks at
# or changes something there, and an update waits for a quiet minute after the last of them.
NOT_WORK = frozenset({
    "system.info", "system.connection", "system.assistant_prompt", "system.remote_prompt",
    "system.capabilities",
    "update.status", "update.check", "update.settings", "update.install",
    "control.status", "control.stop", "control.resume", "control.activity",
    "operations.get", "process.status", "process.output", "process.list",
    "links.list", "links.self", "links.create", "links.update", "links.settings", "links.revoke",
    "browser.profiles", "environment.list",
})


class Engine:
    def __init__(self, state_dir=None, backend=None, *, idle_seconds=2.0):
        self.store = Store(state_dir)
        self.idle_seconds = idle_seconds
        self.backend = backend
        self.browser = None
        self._updates = None
        self.environments = None
        self._locks = {}
        self._activity = {}
        self._cancel = threading.Event()
        self._release_lock = asyncio.Lock()
        self._input_cleanup_needed = False
        self._native_scopes = set()
        self._browser_stop_snapshot = ContextVar("reach_browser_stop_snapshot", default=None)
        # Which link a request came through, so that activity and jobs can say who started them.
        self._caller = ContextVar("reach_caller", default=None)
        # The operation whose own steps are running, so that status lists it once, not step by step.
        self._part_of = ContextVar("reach_part_of", default=None)
        seen = self.store.get("link_seen", {})
        self._link_seen = dict(seen) if isinstance(seen, dict) else {}
        self._link_seen_saved = 0.0
        self._incarnation = uuid.uuid4().hex
        self._started = time.time()
        self._running = {}
        # When a call last looked at or changed something on this computer (time.monotonic), begun or ended.
        self.worked = 0.0
        self.indicator = None
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="reach-control", daemon=True)
        self._thread.start()

    def native(self):
        if self.backend is None:
            if platform.system() == "Darwin":
                from amplifier_reach_macos.backend import MacOSBackend as Backend
            elif platform.system() == "Windows":
                from amplifier_reach_windows.backend import WindowsBackend as Backend
            else:
                from amplifier_reach_linux.backend import LinuxBackend as Backend
            self.backend = Backend(state_dir=self.store.path)
        if hasattr(self.backend, "set_cancel_event"):
            self.backend.set_cancel_event(self._cancel)
        return self.backend

    def _static_capture_features(self, access_mode: str) -> list[str]:
        """Return statically supported capture features without starting the native backend.

        `system.info` backs liveness/health probes (`GET /health`, `inspect_installation`)
        and must remain lightweight and side-effect-free. Live runtime capability and
        permission truth is reported by `system.capabilities` and enforced in `desktop.observe`.
        """
        if access_mode == "browser-only":
            return []
        if self.backend is not None:
            features: list[str] = list(getattr(self.backend, "input_protocol_features", ()))
            if callable(getattr(self.backend, "displays", None)):
                features.append("display-region-capture")
            observe_fn = getattr(self.backend, "observe", None)
            if callable(observe_fn):
                try:
                    sig = inspect.signature(observe_fn)
                except (TypeError, ValueError):
                    sig = None
                if sig is not None and (
                    "exclude_window_ids" in sig.parameters
                    or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
                ):
                    features.append("overlay-exclusion")
            return features
        if platform.system() == "Darwin":
            try:
                major = int((platform.mac_ver()[0] or "0").split(".")[0])
            except ValueError:
                major = 0
            features = list(INPUT_PROTOCOL_FEATURES) if major >= 13 else []
            if major >= 14:
                features += ["display-region-capture", "overlay-exclusion"]
            return features
        return []

    async def _native_capabilities(self):
        # Discovery remains usable when an optional native helper is unavailable.
        # Missing/failed capability evidence must never advertise advanced capture.
        try:
            backend = self.native()
            capabilities = await self._invoke(backend.capabilities)
            return capabilities if isinstance(capabilities, dict) else {}
        except Exception:
            return {}

    def updates(self):
        if self._updates is None:
            from amplifier_reach.updates import Updater

            self._updates = Updater(self)
        return self._updates

    def browsers(self):
        if self.browser is None:
            from amplifier_reach.browser import BrowserManager

            self.browser = BrowserManager(self.store.path)
            if hasattr(self.browser, "set_stop_checker"):
                self.browser.set_stop_checker(
                    lambda target: self._check_control(
                        [str(target.get("id", "device"))], self._browser_stop_snapshot.get()
                    )
                )
            if hasattr(self.browser, "set_activity_sensor"):
                self.browser.set_activity_sensor(self._browser_physical_activity)
        return self.browser

    async def _browser_physical_activity(self, target):
        """Read existing OS activity sensing without granting native input access.

        BrowserManager calls this only for a freshly verified focused-tab CDP
        input burst. Background page work never waits on unrelated OS activity.
        The platform method must neither request permission nor deliver input.
        """
        unavailable = {
            "available": False,
            "source": "native_activity",
            "reason": "Native physical activity sensing is unavailable; no permission was requested.",
        }
        try:
            backend = self.native()
            sensor = getattr(backend, "physical_activity", None)
            if sensor is None:
                return unavailable
            value = await self._invoke(sensor, target)
            if not isinstance(value, dict) or value.get("available") is not True:
                return unavailable
            idle = value.get("idle_seconds")
            if isinstance(idle, bool) or not isinstance(idle, (int, float)) or not math.isfinite(idle):
                return unavailable
            result = {
                "available": True,
                "idle_seconds": max(0.0, float(idle)),
                "source": str(value.get("source", "native_activity")),
            }
            marker = value.get("activity_marker")
            if isinstance(marker, (str, int, float)) and not isinstance(marker, bool):
                result["activity_marker"] = marker
            return result
        except (ImportError, OSError, RuntimeError, TypeError, ValueError):
            return unavailable

    def desktops(self):
        if platform.system() != "Linux":
            raise AmplifierReachError(
                "unsupported", "Private desktop creation runs on a Linux target. Connect to a Linux helper."
            )
        if self.environments is None:
            from amplifier_reach_linux.desktop import DesktopManager

            self.environments = DesktopManager(self.store.path)
        return self.environments

    def call(self, method, params=None, *, request_id=None, access_mode="full-computer"):
        return asyncio.run_coroutine_threadsafe(
            self.acall(method, params, request_id=request_id, access_mode=access_mode), self._loop
        ).result()

    def for_link(self, link_id):
        return LinkedEngine(self, link_id)

    def touch(self, link_id):
        """Note that a link was just used. Saved at most once a minute: it is for display, not for control."""
        now = time.time()
        self._link_seen[link_id] = now
        if now - self._link_seen_saved > 60:
            self._link_seen_saved = now
            current = {link["id"] for link in self.store.links()}
            self._link_seen = {key: value for key, value in self._link_seen.items() if key in current}
            self.store.set("link_seen", self._link_seen)

    def _indicate(self, method, *args):
        try:
            if self.indicator is None:
                from amplifier_reach.indicator import Indicator

                self.indicator = Indicator(self.store.path)
            getattr(self.indicator, method)(*args)
        except Exception:
            pass  # A display failure cannot change the truth of an input receipt.

    def _work(self, scopes):
        return {
            "incarnation": self._incarnation,
            "generations": {scope: self.store.status(scope)["generation"] for scope in {"device", *scopes}},
        }

    def _snapshot(self, scopes, work=None):
        if work is None:
            return self._work(scopes)["generations"]
        if not isinstance(work, dict) or not isinstance(work.get("generations"), dict):
            raise AmplifierReachError(
                "invalid_request", "Use the work reference returned by a fresh observation."
            )
        if work.get("incarnation") != self._incarnation:
            raise AmplifierReachError(
                "human_requested",
                "The earlier work is no longer active. Observe again before new work.",
                details={"effect": "none", "reobserve": True},
            )
        snapshot = work["generations"]
        if not {"device", *scopes} <= snapshot.keys() or any(type(v) is not int for v in snapshot.values()):
            raise AmplifierReachError(
                "invalid_request", "The observation does not cover the selected target. Observe it again."
            )
        self._check_control(scopes, snapshot)
        return snapshot

    def _authorize(self, method, params, mode):
        validate_access_mode(mode)
        if mode == "full-computer":
            return
        if method == "links.update":
            caller = self._caller.get()
            caller_id = caller.get("id") if isinstance(caller, dict) else None
            requested_id = params.get("link_id") if isinstance(params, dict) else None
            if not caller_id or (requested_id is not None and requested_id != caller_id):
                raise AmplifierReachError(
                    "access_denied",
                    "Updating another link requires full-computer access.",
                    details={"effect": "none"},
                )
            new_mode = params.get("access_mode") if isinstance(params, dict) else None
            if new_mode is not None:
                validate_access_mode(new_mode)
            if self.store.self_service_access():
                return
            if mode == "observe-only":
                raise AmplifierReachError(
                    "access_denied",
                    "This connection has observe-only access and assistant self-service is off. Enable assistant self-service in the Amplifier Reach dashboard or update this link's access mode there.",
                    details={"effect": "none"},
                )
            if new_mode is not None and ACCESS_MODE_ORDER[new_mode] > ACCESS_MODE_ORDER[mode]:
                raise AmplifierReachError(
                    "access_denied",
                    "This connection has browser-only access and cannot raise its own access mode while assistant self-service is off. Enable assistant self-service in the Amplifier Reach dashboard or update this link's access mode there.",
                    details={"effect": "none"},
                )
            return
        if mode == "observe-only":
            if method not in OBSERVE_ONLY_METHODS:
                raise AmplifierReachError(
                    "access_denied",
                    "This connection has observe-only access. Mutations and non-observation operations are refused.",
                    details={"effect": "none"},
                )
            return
        allowed = (
            method.startswith("browser.") and method not in {"browser.extension.setup", "browser.extension.load"}
        ) or method in {
            "system.info",
            "system.capabilities",
            "system.connection",
            "control.status",
            "control.stop",
            "control.resume",
            "control.activity",
            "control.wait_ready",
            "control.begin",
            "operations.get",
            "operations.batch",
            "links.self",
        }
        if not allowed or (
            method in {"control.wait_ready", "control.begin"} and params.get("route") != "browser"
        ):
            raise AmplifierReachError(
                "access_denied",
                "This connection has browser-only access. Full-computer access is required for this operation.",
            )
        if method == "browser.open":
            options = {"url", "headless", "channel", "viewport", "work", "task"}
            channels = {
                None,
                "chromium",
                "chrome",
                "chrome-beta",
                "chrome-dev",
                "chrome-canary",
                "msedge",
                "msedge-beta",
                "msedge-dev",
                "msedge-canary",
            }
            if (
                set(params) - options
                or not isinstance(params.get("channel"), (str, type(None)))
                or params.get("channel") not in channels
            ):
                raise AmplifierReachError(
                    "access_denied",
                    "Browser-only access can launch a supported browser channel in an isolated profile. Custom executables, profiles and launch options require full-computer access.",
                )

    async def _invoke(self, function, *args, **kwargs):
        if inspect.iscoroutinefunction(function):
            return await function(*args, **kwargs)
        return await asyncio.to_thread(function, *args, **kwargs)

    async def _release_inputs(self):
        async with self._release_lock:
            self._input_cleanup_needed = True
            try:
                await self._invoke(self.native().release_inputs)
            except Exception as error:
                raise AmplifierReachError(
                    "input_cleanup_failed",
                    "Held input could not be released. Retry cleanup before sending more native input.",
                    details={"effect": "unknown"},
                ) from error
            self._input_cleanup_needed = False

    async def _target(self, target, native=False):
        if isinstance(target, dict):
            return target
        if not target:
            return {}
        backend = self.native() if native else self.browsers()
        targets = await self._invoke(backend.targets)
        match = next((t for t in targets if str(t.get("id")) == str(target)), None)
        if not match:
            raise AmplifierReachError(
                "target_missing",
                "The selected target no longer exists. List targets and select the intended one again.",
            )
        return match

    def _check_control(self, scopes, snapshot=None):
        if snapshot and any(
            self.store.status(scope)["generation"] != generation for scope, generation in snapshot.items()
        ):
            raise AmplifierReachError(
                "human_requested",
                "This request was cancelled by a Stop. Observe current state before submitting new work.",
                details={"effect": "none", "reobserve": True},
            )

    async def _wait_ready(
        self,
        target,
        scopes,
        native,
        action,
        arguments,
        wait_seconds,
        snapshot=None,
        viewer_activity=None,
        browser_activity=False,
        idle_seconds=None,
    ):
        required_idle = self.idle_seconds if idle_seconds is None else idle_seconds
        viewer_idle = max(self.idle_seconds, required_idle)
        start = time.monotonic()
        waited = False
        while True:
            self._check_control(scopes, snapshot)
            scope = scopes[0]
            reported = self._activity.get(scope, 0)
            # A direct viewer gesture reports activity to pause automation. It
            # must not pause itself on that same report. Actual OS activity and
            # any later viewer report still apply, as does every explicit Stop.
            if viewer_activity is not None and viewer_activity == reported:
                reported = 0
            activity_age = time.monotonic() - max(reported, self._activity.get("device", 0))
            if not native:
                activity_age = min(activity_age, time.monotonic() - self._activity.get("browser", 0))
            viewer_ready = activity_age >= viewer_idle
            target_ready = True
            effective_target_idle = required_idle
            if native:
                backend = self.native()
                required = (
                    backend.input_scope(target, action, arguments)
                    if hasattr(backend, "input_scope")
                    else "desktop"
                )
                if required != "none":
                    activity = await self._invoke(backend.activity, target)
                    field = "desktop_idle_seconds" if required == "desktop" else "target_idle_seconds"
                    if _activity_sensor_unavailable(activity, field):
                        # Never let a missing/unavailable idle sensor pass an opt-in
                        # lower idle threshold (e.g. idle_seconds=0.0): fail closed
                        # by enforcing the helper's default idle threshold.
                        effective_target_idle = max(required_idle, self.idle_seconds)
                        target_ready = effective_target_idle <= 0.0
                    else:
                        target_ready = float(activity.get(field, activity.get("idle_seconds", 0))) >= required_idle
            elif browser_activity:
                page_idle = await self._invoke(self.browsers().target_idle_seconds, target)
                if page_idle is not None:
                    target_ready = page_idle >= required_idle
            if viewer_ready and target_ready:
                return waited
            waited = True
            self._indicate("update", "waiting")
            retry_after = viewer_idle if not viewer_ready else effective_target_idle
            if time.monotonic() - start >= wait_seconds:
                raise AmplifierReachError(
                    "yielded",
                    "The target is being used. Retry automatically after idle; no new approval is needed.",
                    details={
                        "scope": scope,
                        "retry_after": retry_after,
                        "reobserve": True,
                        "effect": "none",
                        "generations": snapshot,
                    },
                )
            sleep_for = min(0.2, retry_after) if retry_after > 0 else 0.05
            await asyncio.sleep(sleep_for)

    @staticmethod
    def _action_observe_filters(target, native: bool, arguments) -> tuple[list, list, set[str]]:
        if not native or not isinstance(arguments, dict):
            return [], [], set()
        is_display_or_region = isinstance(target, dict) and target.get("kind") in {"display", "region"}
        raw_denylist = arguments.get("denylist")
        denylist = list(raw_denylist) if isinstance(raw_denylist, (list, tuple, set)) else []
        raw_exclude = arguments.get("exclude_window_ids") if is_display_or_region else None
        exclude = list(raw_exclude) if isinstance(raw_exclude, (list, tuple, set)) else []
        required = set()
        if denylist and is_display_or_region:
            required.add("denylist")
        if exclude:
            required.add("exclude_window_ids")
        return denylist, exclude, required

    async def _settle_sleep(self, settle_ms: int, snapshot) -> float:
        if settle_ms <= 0:
            return 0.0
        t0 = time.monotonic()
        deadline = t0 + (settle_ms / 1000.0)
        while True:
            self._check_control((), snapshot)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            await asyncio.sleep(min(0.05, remaining))
        self._check_control((), snapshot)
        return round((time.monotonic() - t0) * 1000.0, 2)

    async def _observe_target(
        self,
        raw_target,
        *,
        native: bool,
        access_mode: str,
        screenshot: bool = True,
        accessibility: bool = True,
        detail: str | None = None,
        exclude_window_ids=None,
        denylist=None,
        required_filters=(),
        settle_ms: int = 0,
        snapshot=None,
    ) -> dict:
        """Single policy-checked observation path for observe, wait_ready, reobserve_required, and stale_observation."""
        t0 = time.monotonic()
        detail = _validate_detail(detail)
        settle_ms = _validate_settle_ms(settle_ms)
        extra_denylist = _normalize_denylist(denylist)
        sensitive_defaults = access_mode == "observe-only"
        backend = self.native() if native else self.browsers()
        if native:
            is_display_or_region = isinstance(raw_target, dict) and raw_target.get("kind") in {"display", "region"}
            validated_exclude = _validate_exclude_window_ids(exclude_window_ids)
            if not isinstance(accessibility, bool):
                raise AmplifierReachError(
                    "invalid_request",
                    "accessibility must be a boolean.",
                    details={"effect": "none"},
                )
            if is_display_or_region or "exclude_window_ids" in required_filters or validated_exclude:
                native_caps = await self._native_capabilities()
                kind = raw_target.get("kind") if is_display_or_region else "window"
                capability = {"display": "display_capture", "region": "region_capture"}.get(kind)
                if (
                    (capability and (
                        native_caps.get(capability) is not True
                        or not callable(getattr(backend, "displays", None))
                    ))
                    or (("exclude_window_ids" in required_filters or validated_exclude) and native_caps.get("overlay_exclusion") is not True)
                ):
                    raise AmplifierReachError(
                        "unsupported", "This platform backend does not support the requested capture/filtering.",
                        details={"effect": "none"},
                    )
            if is_display_or_region and raw_target.get("kind") == "region":
                _validate_region_target(raw_target)
            combined_denylist = _combined_denylist(extra_denylist, defaults=sensitive_defaults)
            effective_required = set(required_filters)
            if combined_denylist and (is_display_or_region or sensitive_defaults):
                effective_required.add("denylist")
            observe_kwargs = _observe_kwargs(
                backend.observe,
                screenshot=screenshot,
                accessibility=accessibility,
                detail=detail,
                exclude_window_ids=validated_exclude,
                denylist=combined_denylist,
                required=effective_required,
            )
            settled_ms = await self._settle_sleep(settle_ms, snapshot)
            if is_display_or_region:
                target = dict(raw_target)
            else:
                target = await self._target(raw_target, True)
                resolved_target = dict(target) if isinstance(target, dict) else {}
                if (sensitive_defaults or extra_denylist) and resolved_target.get("id"):
                    targets_fn = getattr(backend, "targets", None)
                    if callable(targets_fn):
                        try:
                            live_windows = await self._invoke(targets_fn)
                        except Exception:
                            live_windows = []
                        for win in live_windows if isinstance(live_windows, list) else []:
                            if isinstance(win, dict) and str(win.get("id")) == str(resolved_target.get("id")):
                                resolved_target = {**resolved_target, **win}
                                break
                _check_sensitive_desktop_target(resolved_target, extra_denylist, defaults=sensitive_defaults)
            result = await self._invoke(backend.observe, target, **observe_kwargs)
            if not is_display_or_region and isinstance(result, dict) and isinstance(result.get("target"), dict):
                _check_sensitive_desktop_target(result["target"], extra_denylist, defaults=sensitive_defaults)
        else:
            settled_ms = await self._settle_sleep(settle_ms, snapshot)
            target = await self._target(raw_target, False)
            resolved_tab = dict(target) if isinstance(target, dict) else {}
            if (sensitive_defaults or extra_denylist) and resolved_tab.get("id") and (
                "incognito" not in resolved_tab or "url" not in resolved_tab
            ):
                targets_fn = getattr(backend, "targets", None)
                if callable(targets_fn):
                    try:
                        live_tabs = await self._invoke(targets_fn)
                    except Exception:
                        live_tabs = []
                    for tab in live_tabs if isinstance(live_tabs, list) else []:
                        if isinstance(tab, dict) and tab.get("id") == resolved_tab.get("id"):
                            resolved_tab = {**tab, **resolved_tab}
                            if tab.get("incognito") is True:
                                resolved_tab["incognito"] = True
                            break
            _check_sensitive_browser_target(resolved_tab, extra_denylist, defaults=sensitive_defaults)
            browser_kwargs = {"screenshot": screenshot}
            if detail is not None:
                browser_kwargs["detail"] = detail
            result = await self._invoke(backend.observe, target, **browser_kwargs)
            if isinstance(result, dict):
                browser_target = result.get("target")
                browser_target = browser_target if isinstance(browser_target, dict) else {}
                _check_sensitive_browser_target(
                    {
                        **browser_target,
                        "title": result.get("title", browser_target.get("title")),
                        "url": result.get("url", browser_target.get("url")),
                        "incognito": result.get("incognito", browser_target.get("incognito")),
                    },
                    extra_denylist,
                    defaults=sensitive_defaults,
                )
        if isinstance(result, dict):
            existing_timings = result.get("timings") if isinstance(result.get("timings"), dict) else {}
            timings = {**existing_timings, "total_ms": round((time.monotonic() - t0) * 1000.0, 2)}
            if settled_ms > 0:
                timings["settle_ms"] = settled_ms
            result = {**result, "timings": timings}
        return result

    def _recovery_result(
        self,
        *,
        code: str,
        target,
        observation,
        snapshot,
        message: str,
        reason: str | None = None,
        unavailable: dict | None = None,
    ) -> dict:
        refreshed_target = (
            observation.get("target", target)
            if isinstance(observation, dict) and isinstance(observation.get("target"), dict)
            else target
        )
        result = {
            "status": "not_started",
            "code": code,
            "effect": "none",
            "target": refreshed_target,
            "observation": observation,
            "work": {"incarnation": self._incarnation, "generations": snapshot},
            "message": message,
        }
        if reason is not None:
            result["reason"] = reason
        if unavailable:
            result["observation_error"] = unavailable
        return result

    async def acall(self, method, params=None, *, request_id=None, access_mode="full-computer"):
        link = self._caller.get()  # set by the link boundary; a call's own steps (a batch) run in the same context
        if not isinstance(method, str) or not method or (params is not None and not isinstance(params, dict)):
            raise AmplifierReachError("invalid_request", "Supply a method name and an object of parameters.")
        if request_id is not None and (not isinstance(request_id, str) or not request_id):
            raise AmplifierReachError("invalid_request", "A request ID must be a nonempty string.")
        params = dict(params or {})
        self._authorize(method, params, access_mode)
        request_id = request_id or uuid.uuid4().hex
        works = method not in NOT_WORK
        if works:
            self.worked = time.monotonic()
        active = method.endswith(".action") or method in {
            "process.run", "control.wait_ready", "browser.open", "browser.extension.load"}
        if active:
            target = {"title": "Edge setup"} if method == "browser.extension.load" else params.get("target", {})
            target = target if isinstance(target, dict) else {"id": target}
            scopes = [str(target.get("id", "device"))]
            if method.startswith("browser.") or params.get("route") == "browser":
                scopes.append("browser")
            if params.get("task"):
                scopes.append("task:" + str(params["task"]))
            self._running[request_id] = {
                "operation": request_id,
                "method": method,
                "target": target,
                "scopes": scopes,
                "state": "waiting",
                "started": time.time(),
                "link": link,
            }
            if self._part_of.get():
                self._running[request_id]["part_of"] = self._part_of.get()
            self._indicate("begin", target, request_id)
        try:
            return await self._execute(method, params, request_id=request_id, access_mode=access_mode)
        except AmplifierReachError:
            raise
        except (FileNotFoundError, PermissionError, IsADirectoryError, NotADirectoryError) as error:
            raise AmplifierReachError(
                "filesystem_error",
                f"{error}. Check the path and the helper account's access.",
                details={"effect": "none" if method in {"files.read", "files.list"} else "unknown"},
            ) from error
        except (KeyError, TypeError, ValueError) as error:
            raise AmplifierReachError("invalid_request", f"Invalid {method} arguments: {error}") from error
        except Exception as error:
            # Backend errors may carry a recoverable archive or partial-result
            # pointer. Preserve that ordinary error contract across REST/MCP.
            code = getattr(error, "code", None)
            details = getattr(error, "details", None)
            if code or isinstance(details, dict):
                raise AmplifierReachError(code or "operation_failed", str(error), details=details) from error
            raise
        finally:
            if works:
                self.worked = time.monotonic()
            if active:
                self._running.pop(request_id, None)
                self._indicate("end")

    async def _execute(self, method, params=None, *, request_id=None, access_mode="full-computer"):
        """Execute a documented method; failed calls raise AmplifierReachError with a remedy."""
        params = dict(params or {})
        request_id = request_id or uuid.uuid4().hex
        if access_mode == "browser-only" and method in {
            "control.stop",
            "control.status",
            "control.activity",
            "control.resume",
        }:
            scope = params.get("scope", "device")
            if scope in {"device", "browser"}:
                params["scope"] = "browser"
            else:
                targets = await self._invoke(self.browsers().targets)
                if not any(str(t.get("id")) == scope for t in targets):
                    raise AmplifierReachError(
                        "access_denied", "This connection can interrupt or inspect browser targets only."
                    )
        raw_target = params.get("target", {})
        raw_scope = (
            str(raw_target.get("id", params.get("scope", "device")))
            if isinstance(raw_target, dict)
            else str(raw_target)
        )
        entry_scopes = [raw_scope]
        if params.get("task"):
            entry_scopes.append("task:" + str(params["task"]))
        browser_route = method.startswith("browser.") or (
            method in {"control.begin", "control.wait_ready"} and params.get("route") == "browser"
        )
        if browser_route:
            entry_scopes.append("browser")
        entry_snapshot = (
            self._snapshot(entry_scopes, params.get("work"))
            if method not in {"control.stop", "control.resume"}
            else None
        )
        if method == "system.info":
            identity = Path(__file__).parent / "build-info.json"
            boot = jobs.boot_identity()
            capture_features = self._static_capture_features(access_mode)
            return {
                "name": "Amplifier Reach",
                "access_mode": access_mode,
                "version": __version__,
                "protocol": {
                    "name": "amplifier-reach",
                    "version": 1,
                    "features": [
                        "scoped-links",
                        "work-interruption",
                        "browser-profiles",
                        "ui-handoff",
                        "desktop-foreground",
                        "background-jobs",
                        "boot-identity",
                        "observe-only-mode",
                        "sensitive-redaction",
                        "host-diagnostics",
                        "link-management",
                        *capture_features,
                    ],
                },
                "device_id": self.store.get("device_id"),
                # Changes when the device restarts, never while it keeps running. It is derived,
                # so the operating system's own boot identifier is not handed out.
                "boot_id": digest([self.store.get("device_id"), boot])[:32] if boot else None,
                "helper_started": self._started,
                "platform": platform.system(),
                "architecture": platform.machine(),
                "hostname": platform.node(),
                "build": json.loads(identity.read_text()) if identity.exists() else {"source_install": True},
            }
        if method == "system.capabilities":
            if access_mode == "full-computer":
                native_caps = await self._invoke(self.native().capabilities)
            elif access_mode == "observe-only":
                raw_native = await self._invoke(self.native().capabilities)
                native_caps = (
                    {**raw_native, "actions": [], "background_actions": [], "mutations_allowed": False}
                    if isinstance(raw_native, dict)
                    else raw_native
                )
            else:
                native_caps = {"available": False, "reason": "browser-only access"}
            browser_caps = await self._invoke(self.browsers().capabilities)
            if access_mode == "observe-only" and isinstance(browser_caps, dict):
                browser_caps = {**browser_caps, "mutations_allowed": False}
            return {
                "access_mode": access_mode,
                "mutations_allowed": access_mode != "observe-only",
                "native": native_caps,
                "browser": browser_caps,
                "private_desktops": access_mode == "full-computer" and platform.system() == "Linux",
                "model_required": False,
            }
        if method == "system.diagnostics":
            from amplifier_reach.diagnostics import (
                DEFAULT_HEALTH_TIMEOUT,
                DEFAULT_LOG_TAIL_BYTES,
                DEFAULT_MAX_ERROR_LINES,
                collect_diagnostics,
            )

            allowed_keys = {
                "health_url",
                "health_timeout",
                "verify_tls",
                "max_error_lines",
                "log_tail_bytes",
            }
            unknown = set(params) - allowed_keys
            if unknown:
                raise AmplifierReachError(
                    "invalid_request",
                    f"Unknown system.diagnostics arguments: {', '.join(sorted(unknown))}.",
                )
            native_ready = None
            native_platform = None
            try:
                native_caps = await self._invoke(self.native().capabilities)
                if isinstance(native_caps, dict):
                    native_ready = native_caps.get("ready")
                    native_platform = native_caps.get("platform")
            except Exception:
                pass
            reach_info = {
                "version": __version__,
                "state_dir": str(self.store.path),
                "helper_running": True,
                "helper_reachable": True,
                "helper_version": __version__,
                "device_id": self.store.get("device_id"),
                "access_mode": access_mode,
                "native_ready": native_ready,
                "native_platform": native_platform,
                "error": None,
            }
            return await self._invoke(
                collect_diagnostics,
                health_url=params.get("health_url"),
                health_timeout=params.get("health_timeout", DEFAULT_HEALTH_TIMEOUT),
                verify_tls=params.get("verify_tls", True),
                max_error_lines=params.get("max_error_lines", DEFAULT_MAX_ERROR_LINES),
                log_tail_bytes=params.get("log_tail_bytes", DEFAULT_LOG_TAIL_BYTES),
                state_dir=self.store.path,
                reach_info=reach_info,
            )
        if method == "system.connection":
            return self.store.get("connection", {})
        if method == "system.assistant_prompt":
            from amplifier_reach.installation import assistant_prompt

            return assistant_prompt(self.store.path)
        if method == "update.status":
            return self.updates().status()
        if method == "update.check":
            try:
                await self._invoke(self.updates().check)  # a network request: beside the helper's other work
            except AmplifierReachError:
                pass  # why it failed is in the status, beside when it was last tried
            return self.updates().status()
        if method == "update.settings":
            return self.updates().choose(params.get("automatic"), params.get("interval_minutes"))
        if method == "update.install":
            return self.updates().install(force=params.get("force") is True)
        if method == "system.remote_prompt":
            from amplifier_reach.installation import remote_prompt

            return remote_prompt(self.store, params.get("access_mode", "browser-only"))
        if method == "control.status":
            scope = params.get("scope", "device")
            status = {
                **self.store.status(scope),
                # Who started each piece of work is for a full-computer caller, as the link list is.
                "activity": [
                    {key: item for key, item in value.items() if key != "link" or access_mode == "full-computer"}
                    for value in self._running.values()
                    # A step of a listed operation is not listed beside it.
                    if (scope == "device" and not value.get("part_of")) or scope in value["scopes"]
                ],
            }
            if access_mode == "full-computer":
                status["jobs"] = [
                    {key: job[key] for key in ("job", "status", "task", "pid", "started", "started_by")}
                    for job in await self._invoke(jobs.retained, self.store.path)
                    if job["status"] not in jobs.ENDED
                    and (scope == "device" or (job["task"] is not None and scope == "task:" + job["task"]))
                ]
            return status
        if method == "control.begin":
            route = params.get("route")
            if route not in {"desktop", "browser"}:
                raise AmplifierReachError("invalid_request", "Select route desktop or browser.")
            return await self.acall(route + ".observe", params, access_mode=access_mode)
        if method == "operations.batch":
            return await self._batch(params, request_id, access_mode, entry_snapshot)
        if method == "browser.extension.load":
            return await self._load_extension(params, request_id, access_mode)
        if method == "control.wait_ready":
            route = params.get("route")
            if route not in {"desktop", "browser"}:
                raise AmplifierReachError(
                    "invalid_request", "Select route desktop or browser for the idle wait."
                )
            native = route == "desktop"
            target = await self._target(params.get("target"), native)
            if not target.get("id"):
                raise AmplifierReachError(
                    "target_required", "Select a concrete target before waiting for idle."
                )
            scopes = [str(target["id"])]
            wait_seconds = float(params.get("wait_seconds", 10))
            if not math.isfinite(wait_seconds) or not 0 <= wait_seconds <= 30:
                raise AmplifierReachError(
                    "invalid_request", "An idle readiness wait must be between 0 and 30 seconds."
                )
            current = {scope: self.store.status(scope)["generation"] for scope in {"device", *scopes}}
            snapshot = params.get("generations") or entry_snapshot or current
            if (
                not isinstance(snapshot, dict)
                or not current.keys() <= snapshot.keys()
                or any(isinstance(value, bool) or not isinstance(value, int) for value in snapshot.values())
            ):
                raise AmplifierReachError(
                    "invalid_request", "Use the Stop generations from the yielded result."
                )
            await self._wait_ready(
                target,
                scopes,
                native,
                params.get("action", ""),
                params.get("params", {}),
                wait_seconds,
                snapshot,
                browser_activity=not native,
            )
            observation = await self._observe_target(
                target,
                native=native,
                access_mode=access_mode,
                screenshot=params.get("screenshot", True),
                detail=params.get("detail"),
                denylist=params.get("denylist"),
                exclude_window_ids=params.get("exclude_window_ids"),
                required_filters=set(params) & {"exclude_window_ids", "denylist"},
                snapshot=snapshot,
            )
            self._check_control(scopes, snapshot)
            return self._recovery_result(
                code="reobserve_required",
                target=target,
                observation=observation,
                snapshot=self._work(scopes)["generations"],
                message="The target is idle. Choose a new action from this fresh observation; the earlier action was not replayed.",
            )
        if method == "control.stop":
            scope = params.get("scope", "device")
            result = {**self.store.stop(scope), "reason": "human_requested"}
            self._activity[scope] = time.monotonic()
            for value in self._running.values():
                if scope == "device" or scope in value["scopes"]:
                    value["state"] = "cancelling"
                    value["reason"] = "human_requested"
            self._indicate("update", "cancelling")
            if scope == "device" or scope in self._native_scopes:
                self._cancel.set()
            if self.backend is not None and (scope == "device" or scope in self._native_scopes):
                await self._release_inputs()
            cancelled = await self._invoke(jobs.cancel_scope, self.store.path, scope)
            if cancelled:
                result["jobs"] = cancelled
            return result
        if method == "control.resume":
            result = self.store.resume(params.get("scope", "device"), params.get("generation"))
            return result
        if method == "control.activity":
            scope = params.get("scope", "device")
            self._activity[scope] = time.monotonic()
            if scope == "device" or scope in self._native_scopes:
                self._cancel.set()
            if self.backend is not None and (scope == "device" or scope in self._native_scopes):
                await self._release_inputs()
            return {"yielding": scope, "activity": self._activity[scope]}
        if method == "operations.get":
            return self.store.operation(params["request_id"], access_mode)
        if method in {"process.status", "process.output", "process.wait", "process.cancel",
                      "process.list", "process.remove"}:
            return await self._job(method, params)
        if method == "links.list":
            return [{**link, "last_used": self._link_seen.get(link["id"])} for link in self.store.links()]
        if method == "links.self":
            caller = self._caller.get()
            self_service = self.store.self_service_access()
            if isinstance(caller, dict) and caller.get("id"):
                item = self.store.get_link(caller["id"])
                return {**item, "last_used": self._link_seen.get(item["id"]), "self_service": self_service}
            return {
                "id": None,
                "name": "Direct engine",
                "created": None,
                "access_mode": access_mode,
                "last_used": None,
                "self_service": self_service,
            }
        if method == "links.create":
            raw_name = params.get("name")
            if not isinstance(raw_name, str):
                raise AmplifierReachError("invalid_request", "name must be a non-empty string.")
            name = " ".join(raw_name.split())[:120]
            if not name:
                raise AmplifierReachError("invalid_request", "Give a non-empty name for the new link.")
            if name.lower() == "this device":
                raise AmplifierReachError("invalid_request", '"This device" is reserved for this computer\'s own link.')
            mode = params.get("access_mode", "browser-only")
            created = self.store.create_link(name, mode=mode)
            return {**created, "name": name}
        if method == "links.update":
            caller = self._caller.get()
            link_id = params.get("link_id") or (caller["id"] if isinstance(caller, dict) else None)
            if not isinstance(link_id, str) or not link_id:
                raise AmplifierReachError("invalid_request", "Specify link_id to update.")
            updated = self.store.update_link(
                link_id,
                mode=params.get("access_mode"),
                name=params.get("name"),
                enforce_self_policy=(access_mode != "full-computer"),
            )
            return {**updated, "last_used": self._link_seen.get(updated["id"])}
        if method == "links.settings":
            if "self_service" in params and params["self_service"] is not None:
                self.store.set_self_service_access(params["self_service"])
            return {"self_service": self.store.self_service_access()}
        if method == "links.revoke":
            link_id = params.get("link_id")
            if not isinstance(link_id, str) or not link_id:
                raise AmplifierReachError("invalid_request", "Specify link_id to revoke.")
            local_id = self.store.local_link_id()
            if local_id and link_id == local_id:
                raise AmplifierReachError(
                    "access_denied",
                    "This device's own management link cannot be revoked.",
                    details={"effect": "none"},
                )
            return self.store.revoke(link_id)
        if method == "browser.profiles":
            return self.browsers().extension.profiles(force_discovery=bool(params.get("refresh")))
        if method == "desktop.displays":
            backend = self.native()
            if not hasattr(backend, "displays"):
                raise AmplifierReachError(
                    "unsupported",
                    "This platform backend does not support display enumeration.",
                    details={"effect": "none"},
                )
            return await self._invoke(backend.displays)
        if method == "desktop.foreground":
            backend = self.native()
            if not hasattr(backend, "foreground"):
                return {"available": False, "reason": "This backend does not expose an exact foreground target."}
            if params.get("display") is not None and platform.system() != "Linux":
                raise AmplifierReachError("unsupported", "An explicit display is supported only by the X11 backend.")
            arguments = {"display": params["display"]} if params.get("display") is not None else {}
            return await self._invoke(backend.foreground, **arguments)
        if method in {"desktop.targets", "desktop.observe", "browser.targets", "browser.observe"}:
            native = method.startswith("desktop")
            backend = self.native() if native else self.browsers()
            if method.endswith("targets"):
                return await self._invoke(backend.targets)
            snapshot = entry_snapshot
            result = await self._observe_target(
                params.get("target"),
                native=native,
                access_mode=access_mode,
                screenshot=params.get("screenshot", True),
                accessibility=params.get("accessibility", True),
                detail=params.get("detail"),
                exclude_window_ids=params.get("exclude_window_ids"),
                denylist=params.get("denylist"),
                required_filters=set(params) & {"exclude_window_ids", "denylist"},
                settle_ms=params.get("settle_ms"),
                snapshot=snapshot,
            )
            self._check_control((), snapshot)
            return {**result, "work": {"incarnation": self._incarnation, "generations": snapshot}}
        if method == "environment.list":
            return await self._invoke(self.desktops().list)
        if method == "files.read":
            path = Path(params["path"]).expanduser()
            if path.stat().st_size > 64 * 1024 * 1024:
                raise AmplifierReachError(
                    "too_large",
                    "Read files up to 64 MiB per call, or transfer this file through your existing route.",
                )
            return {"path": str(path), "base64": base64.b64encode(path.read_bytes()).decode()}
        if method == "files.list":
            return [
                {"name": p.name, "directory": p.is_dir()} for p in Path(params["path"]).expanduser().iterdir()
            ]

        from amplifier_reach.catalog import METHODS

        if method not in METHODS and method != "browser.extension.setup":
            raise AmplifierReachError(
                "unknown_method",
                f"Unknown method {method!r}. Run amplifier-reach methods for the supported interface.",
            )
        native = method == "desktop.action"
        action = params.get("action", "")
        arguments = params.get("params", {})
        idle_seconds = _validate_idle_seconds(params.get("idle_seconds")) if method.endswith("action") else None
        if method == "browser.action":
            allowed_top_level = {
                "target",
                "action",
                "params",
                "idle_seconds",
                "wait_seconds",
                "work",
                "viewer_activity",
                "task",
                "scope",
            }
            unexpected_keys = sorted(set(params) - allowed_top_level)
            if unexpected_keys:
                raise AmplifierReachError(
                    "invalid_request",
                    "Pass browser action arguments inside 'params' "
                    f"(unexpected top-level keys: {', '.join(unexpected_keys)}). "
                    'Example: {"target": ..., "action": "click", "params": {"ref": ...}}.',
                    details={"effect": "none"},
                )
            arguments = {} if arguments is None else arguments
            if not isinstance(arguments, dict):
                raise AmplifierReachError(
                    "invalid_request", "params must be an object.", details={"effect": "none"},
                )
            if action == "screenshot" and "detail" in arguments:
                _validate_detail(arguments.get("detail"))
            if "idle_seconds" in arguments:
                nested_idle = _validate_idle_seconds(arguments["idle_seconds"])
                if idle_seconds is None:
                    idle_seconds = nested_idle
            extra_browser_args = {}
            if idle_seconds is not None:
                extra_browser_args["idle_seconds"] = idle_seconds
            if "wait_seconds" in params and "wait_seconds" not in arguments:
                extra_browser_args["wait_seconds"] = params["wait_seconds"]
            if extra_browser_args:
                arguments = {**arguments, **extra_browser_args}
        clipboard_capture_display_or_region = False
        if native:
            arguments = {} if arguments is None else arguments
            if (
                action in {"clipboard_capture", "clipboard_write"}
                or any(k in params for k in ("denylist", "exclude_window_ids", "include_overlays"))
            ) and not isinstance(arguments, dict):
                raise AmplifierReachError(
                    "invalid_request", "params must be an object.", details={"effect": "none"},
                )
            if "denylist" in params:
                arguments = {**arguments, "denylist": params["denylist"]}
            if action == "clipboard_capture":
                if "denylist" in arguments:
                    arguments = {**arguments, "denylist": _normalize_denylist(arguments["denylist"])}
                has_include = "include_overlays" in arguments or "include_overlays" in params
                include_overlays = (
                    arguments["include_overlays"]
                    if "include_overlays" in arguments
                    else params.get("include_overlays", False)
                )
                if not isinstance(include_overlays, bool):
                    raise AmplifierReachError(
                        "invalid_request",
                        "include_overlays must be a boolean.",
                        details={"effect": "none"},
                    )
                if has_include:
                    arguments = {**arguments, "include_overlays": include_overlays}
                has_exclude = "exclude_window_ids" in arguments or "exclude_window_ids" in params
                raw_exclude = (
                    arguments["exclude_window_ids"]
                    if "exclude_window_ids" in arguments
                    else params.get("exclude_window_ids")
                )
                exclude_window_ids = _validate_exclude_window_ids(raw_exclude) if has_exclude else []
                if include_overlays:
                    arguments = {k: v for k, v in arguments.items() if k != "exclude_window_ids"}
                    effective_exclude = []
                else:
                    effective_exclude = exclude_window_ids
                    if has_exclude:
                        arguments = {**arguments, "exclude_window_ids": effective_exclude}
                raw_target = params.get("target")
                clipboard_capture_display_or_region = (
                    isinstance(raw_target, dict) and raw_target.get("kind") in {"display", "region"}
                )
                if clipboard_capture_display_or_region and raw_target.get("kind") == "region":
                    _validate_region_target(raw_target)
                capabilities = await self._native_capabilities()
                kind = raw_target.get("kind") if clipboard_capture_display_or_region else "window"
                capture_cap = {"display": "display_capture", "region": "region_capture"}.get(kind)
                if (
                    capabilities.get("clipboard_image") is not True
                    or "clipboard_capture" not in capabilities.get("actions", [])
                    or (
                        capture_cap
                        and (
                            capabilities.get(capture_cap) is not True
                            or not callable(getattr(self.native(), "displays", None))
                        )
                    )
                    or (bool(effective_exclude) and capabilities.get("overlay_exclusion") is not True)
                ):
                    raise AmplifierReachError(
                        "unsupported",
                        "This platform backend does not support the requested clipboard capture.",
                        details={"effect": "none"},
                    )
            elif action == "clipboard_write" and any(
                arguments.get(key) is not None for key in ("image_path", "png_base64")
            ):
                capabilities = await self._native_capabilities()
                if capabilities.get("clipboard_image") is not True:
                    raise AmplifierReachError(
                        "unsupported",
                        "This platform backend does not support clipboard image writes.",
                        details={"effect": "none"},
                    )
            requirements = _input_requirements(action, arguments)
            if requirements:
                capabilities = await self._native_capabilities()
                if (any(capabilities.get(name) is not True for name in requirements)
                        or (action == "hold" and "hold" not in capabilities.get("actions", []))):
                    raise AmplifierReachError(
                        "unsupported", "This backend does not support the requested bounded input primitive.",
                        details={"effect": "none"},
                    )
        target = (
            dict(params.get("target"))
            if clipboard_capture_display_or_region
            else (
                await self._target(params.get("target"), native)
                if method.endswith("action")
                else params.get("target", {})
            )
        )
        if not isinstance(target, dict):
            target = {"id": target}
        if native and "denylist" in arguments:
            denylist = _normalize_denylist(arguments["denylist"])
            arguments = {**arguments, "denylist": denylist}
            _check_sensitive_desktop_target(target, denylist)
            if arguments.get("end_target"):
                _check_sensitive_desktop_target(arguments["end_target"], denylist)
        scope = str(target.get("id", params.get("scope", "device")))
        scopes = [scope]
        if params.get("task"):
            scopes.append("task:" + str(params["task"]))
        snapshot = entry_snapshot
        lock_scope = "native-input" if native else scope
        lock = self._locks.setdefault(lock_scope, asyncio.Lock())
        waited = False
        action_t0 = time.monotonic()
        wait_ms = 0.0
        if method.endswith("action"):
            # A busy shared desktop must not occupy the input lock while an
            # unrelated private desktop is ready to work.
            wait_t0 = time.monotonic()
            waited = await self._wait_ready(
                target,
                scopes,
                native,
                action,
                arguments,
                float(params.get("wait_seconds", 10)),
                snapshot,
                params.get("viewer_activity"),
                idle_seconds=idle_seconds,
            )
            wait_ms = round((time.monotonic() - wait_t0) * 1000.0, 2)
        async with lock:
            cleanup = method in {"browser.close", "environment.close"}
            if not cleanup:
                self._check_control(scopes, snapshot)
            if method.endswith("action"):
                await self._wait_ready(
                    target,
                    scopes,
                    native,
                    action,
                    arguments,
                    0,
                    snapshot,
                    params.get("viewer_activity"),
                    idle_seconds=idle_seconds,
                )
            if method == "process.start":
                # A repeated submission reads the job it already started; it never runs twice.
                known = await self._invoke(jobs.existing, self.store.path, request_id, params)
                if known is not None:
                    return {"request_id": request_id, "device_id": self.store.get("device_id"), "result": known}
            replay = self.store.begin_operation(request_id, method, params, access_mode)
            if replay is not None:
                return replay
            try:
                execute_t0 = time.monotonic()
                if method.endswith("action") and (
                    waited or (not params.get("work") and any(snapshot.values()))
                ):
                    observation = unavailable = None
                    reobserve_denylist, reobserve_exclude, required_filters = self._action_observe_filters(target, native, arguments)
                    try:
                        observation = await self._observe_target(
                            target,
                            native=native,
                            access_mode=access_mode,
                            screenshot=True,
                            accessibility=False if (native and isinstance(target, dict) and target.get("kind") in {"display", "region"}) else True,
                            exclude_window_ids=reobserve_exclude,
                            denylist=reobserve_denylist,
                            required_filters=required_filters,
                            snapshot=snapshot,
                        )
                    except Exception as error:
                        # A browser profile, or a tab that is asleep or between documents,
                        # has no page to view. Listing that profile or closing that tab
                        # needs none, so still hand back the current work reference.
                        if native or getattr(error, "code", None) not in NO_PAGE_TO_VIEW:
                            raise
                        unavailable = {"code": getattr(error, "code", None) or "observation_failed", "message": str(error)}
                    self._check_control(scopes, snapshot)
                    message = (
                        "Activity interrupted this action; no input was sent and no approval is needed. "
                        "This target has no page to view. Repeat an action that needs no view with this "
                        "work reference, or observe a live page first."
                        if unavailable
                        else "Activity interrupted this action. Use this fresh view and returned target to choose the next action; no input was sent and no approval is needed."
                    )
                    result = self._recovery_result(
                        code="reobserve_required",
                        target=target,
                        observation=observation,
                        snapshot=snapshot,
                        message=message,
                        unavailable=unavailable,
                    )
                elif method == "desktop.action":
                    self._native_scopes = set(scopes)
                    self._running[request_id]["state"] = "working"
                    self._indicate("update", "working")
                    # An interruption release can run independently of the
                    # action lock. Wait for its acknowledgement before clearing
                    # cancellation or admitting fresh input.
                    async with self._release_lock:
                        pass
                    if self._input_cleanup_needed:
                        await self._release_inputs()
                    self._check_control(scopes, snapshot)
                    self._cancel.clear()
                    try:
                        result = await self._invoke(self.native().action, target, action, arguments)
                    except Exception as stale_err:
                        stale_details = getattr(stale_err, "details", None)
                        if (
                            getattr(stale_err, "code", None) == "stale_observation"
                            and isinstance(stale_details, dict)
                            and stale_details.get("effect") == "none"
                        ):
                            # Preserve Stop / human_requested precedence over stale_observation.
                            self._check_control(scopes, snapshot)
                            reason = stale_details.get("reason") or "stale_observation"
                            observation = unavailable = None
                            reobserve_denylist, reobserve_exclude, required_filters = self._action_observe_filters(target, True, arguments)
                            try:
                                observation = await self._observe_target(
                                    target,
                                    native=True,
                                    access_mode=access_mode,
                                    screenshot=True,
                                    accessibility=False,
                                    exclude_window_ids=reobserve_exclude,
                                    denylist=reobserve_denylist,
                                    required_filters=required_filters,
                                    snapshot=snapshot,
                                )
                            except Exception as obs_err:
                                unavailable = {
                                    "code": getattr(obs_err, "code", None) or "observation_failed",
                                    "message": str(obs_err),
                                }
                            self._check_control(scopes, snapshot)
                            summary = str(stale_err).rstrip(".")
                            if unavailable:
                                message = (
                                    f"{summary}. No input was sent; fresh observation failed "
                                    f"({unavailable['code']}). Refresh targets or select another target."
                                )
                            else:
                                message = (
                                    f"{summary}. No input was sent; use the returned observation "
                                    "and target for the next action."
                                )
                            result = self._recovery_result(
                                code="stale_observation",
                                target=target,
                                observation=observation,
                                snapshot=snapshot,
                                message=message,
                                reason=reason,
                                unavailable=unavailable,
                            )
                        else:
                            raise
                elif method == "browser.action":
                    self._running[request_id]["state"] = "working"
                    self._indicate("update", "working")
                    token = self._browser_stop_snapshot.set(snapshot)
                    try:
                        result = await self._invoke(self.browsers().action, target, action, arguments)
                    finally:
                        self._browser_stop_snapshot.reset(token)
                elif method == "browser.open":
                    result = await self._invoke(
                        self.browsers().open, **{k: v for k, v in params.items() if k not in {"work", "task"}}
                    )
                elif method == "browser.connect":
                    result = await self._invoke(self.browsers().connect, params["endpoint"])
                elif method == "browser.extension.setup":
                    from amplifier_reach.setup import setup_extension

                    result = await self._invoke(setup_extension, self.store.path)
                elif method == "browser.close":
                    target = await self._target(params.get("target"))
                    result = await self._invoke(self.browsers().close, target)
                elif method == "environment.create":
                    result = await self._invoke(
                        self.desktops().create,
                        **{k: v for k, v in params.items() if k not in {"work", "task"}},
                    )
                elif method == "native.request_permissions":
                    backend = self.native()
                    if not hasattr(backend, "request_permissions"):
                        raise AmplifierReachError(
                            "unsupported", "This platform does not use macOS permission setup."
                        )
                    result = await self._invoke(backend.request_permissions, kind=params.get("kind", "all"))
                elif method == "environment.close":
                    result = await self._invoke(self.desktops().close, params["name"])
                elif method == "files.write":
                    path = Path(params["path"]).expanduser().resolve()
                    data = base64.b64decode(params["base64"], validate=True)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
                    result = {"path": str(path), "bytes": len(data)}
                elif method == "process.run":
                    result = await self._run_process(params, snapshot, request_id)
                elif method == "process.start":
                    starter = (self._caller.get() or {}).get("name")
                    result = await self._invoke(jobs.start, self.store.path, request_id, params,
                                                **({"started_by": starter} if starter else {}))
                else:
                    raise AmplifierReachError(
                        "unknown_method",
                        f"Unknown method {method!r}. Run amplifier-reach methods for the supported interface.",
                    )
                receipt = {
                    "request_id": request_id,
                    "device_id": self.store.get("device_id"),
                    "result": result,
                }
                if method.endswith("action"):
                    execute_ms = round((time.monotonic() - execute_t0) * 1000.0, 2)
                    action_timings = {
                        "execute_ms": execute_ms,
                        "total_ms": round((time.monotonic() - action_t0) * 1000.0, 2),
                    }
                    if wait_ms > 0:
                        action_timings["wait_ms"] = wait_ms
                    receipt["timings"] = action_timings
                try:
                    self._check_control(scopes, snapshot)
                except AmplifierReachError as error:
                    if method == "process.start":
                        # An Interrupt that arrived while the job was starting covers it as well.
                        await self._invoke(jobs.cancel, self.store.path, request_id)
                    error.details.update(effect="unknown", request_id=request_id, partial_result=result)
                    raise
                self.store.finish_operation(request_id, receipt)
                return receipt
            except BaseException as error:
                normalized = error
                if any(self.store.status(s)["generation"] != n for s, n in snapshot.items()):
                    details = {
                        **getattr(error, "details", {}),
                        "effect": "unknown",
                        "request_id": request_id,
                        "reobserve": True,
                    }
                    normalized = AmplifierReachError(
                        "human_requested",
                        "The person cancelled this work. Already delivered input may have taken effect; observe before a fresh attempt.",
                        details=details,
                    )
                elif getattr(error, "code", None) == "activity_interrupted":
                    # Only a backend's positive activity signal qualifies.
                    # Cancellation flags and exception text can also represent
                    # timeouts or transport failure and cannot establish this.
                    normalized = AmplifierReachError(
                        "activity_interrupted",
                        "Human activity interrupted input. Some input may have arrived. Wait for idle, observe the result, and choose the next action; do not replay the interrupted input.",
                        details={
                            **getattr(error, "details", {}),
                            "effect": "unknown",
                            "scope": scope,
                            "request_id": request_id,
                            "reobserve": True,
                            "generations": snapshot,
                            "work": {"incarnation": self._incarnation, "generations": snapshot},
                        },
                    )
                elif (
                    getattr(error, "code", None) == "user_active"
                    and getattr(error, "outcome", None) == "not_started"
                ):
                    normalized = AmplifierReachError(
                        "user_active",
                        str(error),
                        details={
                            "scope": scope,
                            "effect": "none",
                            "reobserve": True,
                            "generations": snapshot,
                        },
                    )
                failure = (
                    normalized.as_dict()
                    if isinstance(normalized, AmplifierReachError)
                    else {
                        "code": getattr(normalized, "code", "operation_failed"),
                        "message": str(normalized),
                        "details": getattr(normalized, "details", {}),
                    }
                )
                self.store.finish_operation(request_id, {"error": failure}, "uncertain")
                if normalized is not error:
                    raise normalized from error
                raise
            finally:
                if native:
                    try:
                        await self._release_inputs()
                    except AmplifierReachError as error:
                        self.store.finish_operation(request_id, error.as_dict(), "uncertain")
                        raise
                    finally:
                        self._native_scopes.clear()

    async def _run_process(self, params, snapshot, request_id):
        argv = params.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(x, str) for x in argv):
            raise AmplifierReachError(
                "invalid_request", "Supply argv as a nonempty list of strings.", details={"effect": "none"}
            )
        timeout = float(params.get("timeout", 60))
        if not math.isfinite(timeout) or timeout <= 0:
            raise AmplifierReachError(
                "invalid_request", "Process timeout must be positive and finite.", details={"effect": "none"}
            )
        self._check_control([], snapshot)
        # Output goes to files, not pipes: a call ends when its program ends, even
        # if something the program started still holds its output open.
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:

            def text(stream, limit=None):
                size = stream.seek(0, 2)
                stream.seek(0 if limit is None else max(0, size - limit))
                return stream.read().decode(errors="replace")

            process = await asyncio.create_subprocess_exec(*argv, cwd=params.get("cwd"), stdout=out, stderr=err)
            self._running[request_id].update(state="working", pid=process.pid)
            self._indicate("update", "working")
            ended = asyncio.create_task(process.wait())
            start = time.monotonic()
            try:
                while not ended.done():
                    self._check_control([], snapshot)
                    if time.monotonic() - start >= timeout:
                        raise AmplifierReachError(
                            "process_timeout",
                            "The process exceeded its timeout and was ended. Inspect its partial output and "
                            "effects before retrying; use process.start for work that outlasts one call.",
                            details={
                                "effect": "unknown",
                                "pid": process.pid,
                                "stdout": text(out, 65536),
                                "stderr": text(err, 65536),
                            },
                        )
                    await asyncio.wait({ended}, timeout=0.05)
                result = {
                    "status": "completed" if process.returncode == 0 else "failed",
                    "returncode": process.returncode,
                    "stdout": text(out),
                    "stderr": text(err),
                }
                if process.returncode:
                    result["error"] = {
                        "code": "process_failed",
                        "message": (
                            f"The program exited with status {process.returncode}. Inspect stdout, stderr "
                            "and any partial effects before correcting the command or starting dependent work."
                        ),
                    }
                return result
            finally:
                if not ended.done():
                    for end in (process.terminate, process.kill):
                        try:
                            end()
                        except ProcessLookupError:
                            pass
                        try:
                            await asyncio.wait_for(asyncio.shield(ended), timeout=1)
                            break
                        except asyncio.TimeoutError:
                            pass
                    else:
                        ended.cancel()
                        await asyncio.gather(ended, return_exceptions=True)

    async def _job(self, method, params):
        """Read or end a background job. Answers come from its folder, so they survive this helper."""
        root, job = self.store.path, params.get("job")
        if method == "process.list":
            return await self._invoke(jobs.retained, root)
        if method == "process.remove":
            return await self._invoke(jobs.remove, root, job)
        if method == "process.status":
            return await self._invoke(jobs.status, root, job)
        reading = {
            key: params[key] for key in ("stdout_offset", "stderr_offset", "max_bytes", "tail") if key in params
        }
        if method == "process.output":
            return await self._invoke(jobs.output, root, job, **reading)
        seconds = float(params.get("timeout", 30 if method == "process.wait" else 10))
        if not 0 <= seconds <= 120:  # Also refuses NaN.
            raise AmplifierReachError(
                "invalid_request",
                "Wait between 0 and 120 seconds per call; call again to keep waiting.",
                details={"effect": "none"},
            )
        requested = method == "process.cancel" and await self._invoke(jobs.cancel, root, job)
        deadline = time.monotonic() + seconds
        while (state := await self._invoke(jobs.status, root, job))["status"] not in jobs.ENDED:
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.1)
        if method == "process.cancel":
            # The job's own status sits one level down: a cancellation that worked is not a failed call.
            outcome = "requested" if requested else "unavailable" if state["status"] == "unknown" else "not_needed"
            return {"job": state["job"], "cancellation": outcome, "state": state}
        return await self._invoke(jobs.output, root, job, **reading)

    async def _batch(self, params, request_id, mode, snapshot):
        steps = params.get("steps")
        if not isinstance(steps, list) or not steps:
            raise AmplifierReachError("invalid_request", "Supply a nonempty list of ordered steps.")
        for step in steps:
            if (
                not isinstance(step, dict)
                or not isinstance(step.get("method"), str)
                or step["method"] == "operations.batch"
            ):
                raise AmplifierReachError(
                    "invalid_request", "Each step needs a method and params; nested batches are unsupported."
                )
            if step["method"] in {"links.create", "links.update", "links.settings", "links.revoke"}:
                raise AmplifierReachError(
                    "invalid_request",
                    "Link management mutations must be called directly, not inside operations.batch.",
                    details={"effect": "none"},
                )
            self._authorize(step["method"], step.get("params", {}), mode)
        # Include every affected target before executing the first step.
        for step in steps:
            target = step.get("params", {}).get("target", {})
            scope = str(target.get("id", "device")) if isinstance(target, dict) else str(target)
            if params.get("work") and scope not in snapshot:
                raise AmplifierReachError(
                    "invalid_request",
                    "Observe every batch target before using its work reference.",
                    details={"effect": "none"},
                )
            snapshot.setdefault(scope, self.store.status(scope)["generation"])
            if step["method"].startswith("browser."):
                snapshot.setdefault("browser", self.store.status("browser")["generation"])
        if not params.get("work") and any(snapshot.values()):
            raise AmplifierReachError(
                "reobserve_required",
                "Observe the target before starting a fresh batch after interruption.",
                details={"effect": "none", "reobserve": True},
            )
        work = {"incarnation": self._incarnation, "generations": snapshot}
        replay = self.store.begin_operation(request_id, "operations.batch", params, mode)
        if replay is not None:
            return replay
        batch_t0 = time.monotonic()
        results, halted = [], False
        for index, step in enumerate(steps):
            if halted:
                results.append({"index": index, "status": "not_started", "effect": "none"})
                continue
            try:
                self._check_control([], snapshot)
                result = await self.acall(
                    step["method"],
                    {**step.get("params", {}), "work": work},
                    request_id=f"{request_id}:{index}",
                    access_mode=mode,
                )
                incomplete = incomplete_result(result)
                halted = incomplete is not None
                item = {"index": index, "status": "complete", "result": result}
                if halted:
                    # Inspect the operation envelope only. A successful eval
                    # may legitimately return page data containing status/error.
                    operation = result.get("result", result) if "request_id" in result else result
                    status = operation.get("status")
                    if status in {"not_started", "partial"}:
                        item["status"] = status
                    elif status in {"unknown", "uncertain"} or operation.get("effect") in {
                        "unknown",
                        "uncertain",
                    }:
                        item["status"] = "uncertain"
                    else:
                        item["status"] = "failed"
                    item["error"] = incomplete
                results.append(item)
            except Exception as error:
                details = getattr(error, "details", {})
                if details.get("effect") == "none":
                    status = (
                        "not_started"
                        if getattr(error, "code", None)
                        in {"human_requested", "yielded", "user_active", "reobserve_required", "stale_observation"}
                        else "failed"
                    )
                else:
                    status = "uncertain"
                results.append(
                    {
                        "index": index,
                        "status": status,
                        "error": error.as_dict()
                        if isinstance(error, AmplifierReachError)
                        else {"code": "operation_failed", "message": str(error)},
                    }
                )
                halted = True
        receipt = {
            "request_id": request_id,
            "device_id": self.store.get("device_id"),
            "status": "partial" if halted else "complete",
            "steps": results,
            "timings": {"total_ms": round((time.monotonic() - batch_t0) * 1000.0, 2)},
        }
        self.store.finish_operation(request_id, receipt)
        return receipt

    async def _load_extension(self, params, request_id, mode):
        """Stage the companion, then put it into one Edge profile with this helper's own desktop operations."""
        from amplifier_reach import edge_setup
        from amplifier_reach.browser import installed_edge
        from amplifier_reach.browser_host import discover_profiles
        from amplifier_reach.setup import setup_extension

        budget = params.get("wait_seconds", 75)
        if isinstance(budget, bool) or not isinstance(budget, (int, float)) or not 10 <= budget <= 300:
            raise AmplifierReachError(
                "invalid_request", "wait_seconds is a number from 10 to 300.", details={"effect": "none"}
            )
        replay = self.store.begin_operation(request_id, "browser.extension.load", params, mode)
        if replay is not None:
            return replay
        part = self._part_of.set(request_id)
        try:
            staged = await self._invoke(setup_extension, self.store.path)
            folder = Path(staged["extension_directory"])
            try:
                backend = self.native()
            except Exception:  # no native control on this system
                backend = None
            look = getattr(backend, "edge_setup", None)
            program = installed_edge()
            found = [item for item in discover_profiles() if item.get("browser", "Microsoft Edge") == "Microsoft Edge"]
            wanted = params.get("profile_directory", found[0]["profile_directory"] if len(found) == 1 else None)
            profile = next((item for item in found if item["profile_directory"] == wanted), None)
            if look is None:
                result = edge_setup.not_finished("unsupported")
            elif program is None:
                result = edge_setup.not_finished("edge_missing")
            elif profile is None:
                raise AmplifierReachError(
                    "invalid_request",
                    "Name one Edge profile by the profile_directory that browser.profiles lists for it.",
                    details={"effect": "none", "profile_directories": [item["profile_directory"] for item in found]},
                )
            elif not (await self._invoke(backend.capabilities)).get("ready", True):
                result = edge_setup.not_finished("screen_locked")
            else:
                broker = self.browsers().extension
                self._running[request_id]["state"] = "working"

                async def call(method, arguments):
                    return await self.acall(method, arguments, access_mode=mode)

                result = await edge_setup.load(
                    call,
                    look,
                    profile_directory=profile["profile_directory"],
                    folder=folder,
                    program=program,
                    page=folder.parent / "edge-setup.html",
                    connected=broker.connections,
                    budget=float(budget),
                )
                if len(result.get("profile_ids") or []) == 1:
                    # Which of Edge's profiles this companion identity lives in is known from here on.
                    broker.associate(result["profile_ids"][0], profile)
            if profile is not None:
                result |= {"profile_directory": profile["profile_directory"], "label": profile["label"]}
            receipt = {
                "request_id": request_id,
                "device_id": self.store.get("device_id"),
                "result": result | {"extension_directory": str(folder)},
            }
            self.store.finish_operation(request_id, receipt)
            return receipt
        except BaseException as error:
            failure = (
                error.as_dict()
                if isinstance(error, AmplifierReachError)
                else {"code": "operation_failed", "message": str(error)}
            )
            self.store.finish_operation(request_id, {"error": failure}, "uncertain")
            raise
        finally:
            self._part_of.reset(part)

    def close(self):
        """Close the caller loop. Retained desktop processes remain available."""
        if self._updates is not None:
            self._updates.stop()
        if self.backend:
            self.backend.release_inputs()
            if hasattr(self.backend, "close"):
                self.backend.close()
        if self.browser and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(self.browser.close(), self._loop).result(timeout=15)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=3)


class LinkedEngine:
    """A connection boundary whose mode is re-read, never accepted from callers."""

    def __init__(self, engine, link_id):
        self.engine, self.link_id = engine, link_id
        self.state_dir = engine.store.path

    def _link(self):
        mode, name = self.engine.store.link(self.link_id)
        self.engine.touch(self.link_id)
        return mode, {"id": self.link_id, "name": name}

    def call(self, method, params=None, *, request_id=None):
        mode, link = self._link()
        token = self.engine._caller.set(link)  # the engine's task starts in a copy of this context
        try:
            return self.engine.call(method, params, request_id=request_id, access_mode=mode)
        finally:
            self.engine._caller.reset(token)

    async def acall(self, method, params=None, *, request_id=None):
        mode, link = self._link()
        token = self.engine._caller.set(link)
        try:
            return await self.engine.acall(method, params, request_id=request_id, access_mode=mode)
        finally:
            self.engine._caller.reset(token)

    async def perform(self, instruction, target, **kwargs):
        from amplifier_reach.intelligence import perform

        return await perform(instruction, target, self.acall, state_dir=self.state_dir, **kwargs)

    async def decide(self, request, **kwargs):
        from amplifier_reach.intelligence import decide

        return await decide(request, state_dir=self.state_dir, **kwargs)
