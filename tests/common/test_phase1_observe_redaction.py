import threading

import httpx
import pytest
from amplifier_reach import catalog
from amplifier_reach.engine import (
    DEFAULT_SENSITIVE_APPS,
    DEFAULT_SENSITIVE_TITLE_PATTERNS,
    OBSERVE_ONLY_METHODS,
    Engine,
)
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.server import make_server
from amplifier_reach.state import ACCESS_MODES, Store, access_mode


class RecordingNative:
    def __init__(self, windows=None):
        self.windows = list(
            windows
            if windows is not None
            else [
                {
                    "id": "macos:window:10",
                    "kind": "window",
                    "window_id": 10,
                    "pid": 100,
                    "app": "Notes",
                    "title": "Meeting Notes",
                    "display_id": 1,
                    "scale": 2.0,
                    "minimized": False,
                }
            ]
        )
        self.observe_calls = []
        self.targets_calls = 0
        self.action_calls = []

    def set_cancel_event(self, event):
        self.cancel = event

    def capabilities(self):
        return {
            "platform": "macos",
            "native": True,
            "display_capture": True,
            "region_capture": True,
            "overlay_exclusion": True,
            "secure_text_redaction": True,
            "actions": ["click", "type", "keys"],
            "background_actions": ["accessibility"],
        }

    def displays(self):
        return [
            {
                "display_id": 1,
                "frame": {"x": 0.0, "y": 0.0, "width": 1728.0, "height": 1117.0},
                "visible_frame": {"x": 0.0, "y": 33.0, "width": 1728.0, "height": 1084.0},
                "scale": 2.0,
                "is_main": True,
            }
        ]

    def targets(self):
        self.targets_calls += 1
        return list(self.windows)

    def foreground(self):
        return {"available": True, "target": self.windows[0]}

    def observe(
        self,
        target,
        screenshot=True,
        *,
        accessibility=True,
        exclude_window_ids=None,
        denylist=None,
    ):
        self.observe_calls.append(
            {
                "target": target,
                "screenshot": screenshot,
                "accessibility": accessibility,
                "exclude_window_ids": list(exclude_window_ids or []),
                "denylist": list(denylist or []),
            }
        )
        return {"target": target, "observed": True}

    def activity(self, target):
        return {"idle_seconds": 100, "desktop_idle_seconds": 100}

    def action(self, target, action, params):
        self.action_calls.append((target, action, params))
        return {"delivered": True}

    def release_inputs(self):
        pass


class RecordingBrowser:
    def __init__(self, tabs=None, observed_override=None):
        self.tabs = list(
            tabs
            if tabs is not None
            else [
                {
                    "id": "tab-1",
                    "kind": "browser",
                    "title": "Example Domain",
                    "url": "https://example.com/",
                    "incognito": False,
                }
            ]
        )
        self.observed_override = observed_override
        self.observe_calls = []
        self.action_calls = []
        self.extension = type(
            "Ext",
            (),
            {
                "profiles": lambda self, force_discovery=False: [],
                "configure_url": lambda self, url: None,
            },
        )()

    async def capabilities(self):
        return {"available": True, "actions": ["click", "type", "navigate"]}

    async def targets(self):
        return list(self.tabs)

    async def observe(self, target, screenshot=True):
        self.observe_calls.append({"target": target, "screenshot": screenshot})
        if self.observed_override is not None:
            return dict(self.observed_override)
        return {"target": target, "title": target.get("title", ""), "url": target.get("url", "")}

    async def action(self, target, action, params):
        self.action_calls.append((target, action, params))
        return {"status": "completed"}

    async def open(self, **kwargs):
        return {"target": {"id": "new-tab"}}

    async def close(self, target=None):
        pass


def test_access_mode_supports_observe_only_and_prevents_pairing_escalation(tmp_path):
    assert {"observe-only", "browser-only", "full-computer"} == ACCESS_MODES
    assert access_mode("observe-only") == "observe-only"
    with pytest.raises(AmplifierReachError) as invalid:
        access_mode("read-write")
    assert invalid.value.code == "invalid_access_mode"

    store = Store(tmp_path)
    code = store.new_pairing_code(mode="observe-only")
    for escalated in ("browser-only", "full-computer"):
        with pytest.raises(AmplifierReachError) as denied:
            store.pair(code, "caller", mode=escalated)
        assert denied.value.code == "access_denied"
    link = store.pair(code, "observer")
    assert link["access_mode"] == "observe-only"
    assert store.link_mode(link["link_id"]) == "observe-only"


def test_system_info_and_catalog_advertise_phase1_features(tmp_path):
    engine = Engine(tmp_path, RecordingNative())
    try:
        info = engine.call("system.info", access_mode="observe-only")
        assert info["access_mode"] == "observe-only"
        features = set(info["protocol"]["features"])
        assert {"observe-only-mode", "display-region-capture", "sensitive-redaction"} <= features
    finally:
        engine.close()

    assert "desktop.displays" in catalog.METHODS
    observe_desc, observe_args = catalog.METHODS["desktop.observe"]
    assert "display" in observe_desc and "region" in observe_desc
    assert {"target", "screenshot", "accessibility", "exclude_window_ids", "denylist"} <= set(observe_args)


@pytest.mark.parametrize("modern_capture", [True, False])
def test_protocol_features_follow_backend_capabilities(tmp_path, modern_capture):
    cap_calls = 0

    class VersionedNative(RecordingNative):
        def capabilities(self):
            nonlocal cap_calls
            cap_calls += 1
            return {
                **super().capabilities(),
                "display_capture": modern_capture,
                "region_capture": modern_capture,
                "overlay_exclusion": modern_capture,
            }

    engine = Engine(tmp_path, VersionedNative())
    try:
        # system.info must stay lightweight and never probe live native capabilities.
        features = engine.call("system.info")["protocol"]["features"]
        assert cap_calls == 0
        assert "display-region-capture" in features
        assert "overlay-exclusion" in features
        # Live runtime capabilities remain authoritative in system.capabilities and desktop.observe.
        live_caps = engine.call("system.capabilities")["native"]
        assert live_caps["display_capture"] is modern_capture
        assert live_caps["overlay_exclusion"] is modern_capture
        if not modern_capture:
            for params in [
                {"target": {"kind": "display"}},
                {"target": {"kind": "region"}},
                {"target": {"id": "macos:window:10"}, "exclude_window_ids": [10]},
            ]:
                with pytest.raises(AmplifierReachError) as unsupported:
                    engine.call("desktop.observe", params)
                assert unsupported.value.code == "unsupported"
    finally:
        engine.close()


def test_system_info_never_initializes_native_backend(tmp_path, monkeypatch):
    engine = Engine(tmp_path)

    def _boom():
        raise AssertionError("system.info must not initialize the native backend")

    monkeypatch.setattr(engine, "native", _boom)
    try:
        info = engine.call("system.info")
        assert info["name"] == "Amplifier Reach"
        assert "observe-only-mode" in info["protocol"]["features"]
        assert engine.backend is None
    finally:
        engine.close()


def test_browser_observe_resolves_incognito_for_minimal_tab_dict(tmp_path):
    class PrivateTabBrowser(RecordingBrowser):
        def targets(self):
            return [
                {"id": "incog-1", "title": "Private", "url": "https://example.com", "incognito": True},
                {"id": "pub-1", "title": "Docs", "url": "https://example.com", "incognito": False},
            ]

    engine = Engine(tmp_path, RecordingNative())
    engine.browser = PrivateTabBrowser()
    try:
        with pytest.raises(AmplifierReachError) as exc:
            engine.call("browser.observe", {"target": {"id": "incog-1"}}, access_mode="observe-only")
        assert exc.value.code == "sensitive_target_redacted"
        assert exc.value.details["effect"] == "none"

        ok = engine.call("browser.observe", {"target": {"id": "pub-1"}}, access_mode="observe-only")
        assert ok["target"]["id"] == "pub-1"
    finally:
        engine.close()


def test_observe_only_allows_all_read_methods_and_reports_capabilities(tmp_path):
    native = RecordingNative()
    browser = RecordingBrowser()
    engine = Engine(tmp_path, native)
    engine.browser = browser
    try:
        info = engine.call("system.info", access_mode="observe-only")
        assert info["access_mode"] == "observe-only"

        caps = engine.call("system.capabilities", access_mode="observe-only")
        assert caps["access_mode"] == "observe-only"
        assert caps["mutations_allowed"] is False
        assert caps["native"]["actions"] == []
        assert caps["native"]["background_actions"] == []
        assert caps["native"]["mutations_allowed"] is False
        assert caps["browser"]["mutations_allowed"] is False

        assert engine.call("system.connection", access_mode="observe-only") == {}
        assert "generation" in engine.call("control.status", access_mode="observe-only")
        with pytest.raises(AmplifierReachError) as links:
            engine.call("links.list", access_mode="observe-only")
        assert links.value.code == "access_denied"
        assert "links.list" not in OBSERVE_ONLY_METHODS
        assert len(engine.call("desktop.displays", access_mode="observe-only")) == 1
        assert len(engine.call("desktop.targets", access_mode="observe-only")) == 1
        assert engine.call("desktop.foreground", access_mode="observe-only")["available"] is True
        assert engine.call("desktop.observe", {"target": "macos:window:10"}, access_mode="observe-only")["observed"]
        assert engine.call("browser.profiles", access_mode="observe-only") == []
        assert len(engine.call("browser.targets", access_mode="observe-only")) == 1
        assert engine.call("browser.observe", {"target": "tab-1"}, access_mode="observe-only")["title"] == "Example Domain"

        with pytest.raises(AmplifierReachError) as missing:
            engine.call("operations.get", {"request_id": "nonexistent"}, access_mode="observe-only")
        assert missing.value.code == "not_found"
    finally:
        engine.close()


@pytest.mark.parametrize(
    "method,params",
    [
        ("desktop.action", {"target": {"id": "macos:window:10"}, "action": "click", "params": {"x": 1, "y": 1}}),
        ("browser.action", {"target": {"id": "tab-1"}, "action": "click", "params": {"selector": "a"}}),
        ("browser.open", {"url": "https://example.com"}),
        ("browser.close", {"target": {"id": "tab-1"}}),
        ("browser.connect", {"endpoint": "http://127.0.0.1:9222"}),
        ("browser.extension.setup", {}),
        ("browser.extension.load", {"profile_directory": "Default"}),
        ("files.read", {"path": "/etc/hosts"}),
        ("files.write", {"path": "/tmp/should-not-write", "base64": "eA=="}),
        ("files.list", {"path": "/tmp"}),
        ("process.run", {"argv": ["echo", "hi"]}),
        ("process.start", {"argv": ["echo", "hi"]}),
        ("process.status", {"job": "job-1"}),
        ("process.output", {"job": "job-1"}),
        ("process.wait", {"job": "job-1"}),
        ("process.cancel", {"job": "job-1"}),
        ("process.list", {}),
        ("process.remove", {"job": "job-1"}),
        ("environment.create", {"name": "priv"}),
        ("environment.list", {}),
        ("environment.close", {"name": "priv"}),
        ("operations.batch", {"steps": [{"method": "system.info", "params": {}}]}),
        ("control.stop", {"scope": "device"}),
        ("control.resume", {"scope": "device", "generation": 0}),
        ("control.activity", {"scope": "device"}),
        ("control.begin", {"route": "desktop", "target": {"id": "macos:window:10"}}),
        ("control.wait_ready", {"route": "desktop", "target": {"id": "macos:window:10"}}),
        ("update.install", {}),
        ("update.settings", {"automatic": False}),
        ("links.revoke", {"link_id": "abc"}),
        ("native.request_permissions", {"kind": "all"}),
    ],
)
def test_observe_only_refuses_every_mutation_with_effect_none(tmp_path, method, params):
    assert method not in OBSERVE_ONLY_METHODS
    native = RecordingNative()
    browser = RecordingBrowser()
    engine = Engine(tmp_path, native)
    engine.browser = browser
    try:
        with pytest.raises(AmplifierReachError) as denied:
            engine.call(method, params, access_mode="observe-only")
        assert denied.value.code == "access_denied"
        assert denied.value.details.get("effect") == "none"
        assert native.action_calls == []
        assert browser.action_calls == []
    finally:
        engine.close()


def test_observe_only_http_pairing_is_refused(tmp_path):
    engine = Engine(tmp_path, RecordingNative())
    engine.browser = RecordingBrowser()
    server = make_server(engine, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    link = engine.store.pair(engine.store.new_pairing_code(mode="observe-only"), "observer")
    try:
        with httpx.Client(
            base_url=f"http://127.0.0.1:{server.server_port}",
            headers={"Authorization": "Bearer " + link["token"]},
            trust_env=False,
        ) as client:
            assert client.post("/pairing", json={"access_mode": "observe-only"}).status_code == 403
            assert client.post("/pairing", json={"access_mode": "full-computer"}).status_code == 403
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        engine.close()


@pytest.mark.parametrize(
    "window,extra_denylist",
    [
        ({"id": "w1", "app": "Passwords", "title": "All Passwords"}, None),
        ({"id": "w2", "app": "1Password 7", "title": "Personal Vault"}, None),
        ({"id": "w3", "app": "Bitwarden", "title": "Vault"}, None),
        ({"id": "w4", "app": "Keychain Access", "title": "login"}, None),
        ({"id": "w5", "app": "System Settings", "title": "Privacy & Security"}, None),
        ({"id": "w6", "app": "Amplifier", "title": "Amplifier Approval Required"}, None),
        ({"id": "w7", "app": "Safari", "title": "Private Browsing — Docs"}, None),
        ({"id": "w8", "app": "Microsoft Edge", "title": "Work — InPrivate"}, None),
        ({"id": "w9", "app": "Google Chrome", "title": "Incognito Tab"}, None),
        ({"id": "w10", "app": "CorporateBank", "title": "Dashboard"}, ["corporatebank"]),
        ({"id": "w11", "app": "Notes", "title": "Top Secret Project X"}, ["title:project x"]),
    ],
)
def test_desktop_observe_refuses_sensitive_and_denylisted_windows_before_backend(tmp_path, window, extra_denylist):
    native = RecordingNative(windows=[window])
    engine = Engine(tmp_path, native)
    try:
        params = {"target": window["id"]}
        if extra_denylist is not None:
            params["denylist"] = extra_denylist
        with pytest.raises(AmplifierReachError) as redacted:
            engine.call("desktop.observe", params, access_mode="observe-only")
        assert redacted.value.code == "sensitive_target_redacted"
        assert redacted.value.details["effect"] == "none"
        assert redacted.value.details["reason"] == "denylist"
        assert native.observe_calls == []
    finally:
        engine.close()


@pytest.mark.parametrize(
    "tab,extra_denylist,expected_reason",
    [
        ({"id": "t1", "title": "Docs", "url": "https://example.com", "incognito": True}, None, "incognito"),
        ({"id": "t2", "title": "1Password", "url": "https://my.1password.com/vaults"}, None, "denylist"),
        ({"id": "t3", "title": "Sign in", "url": "https://login.microsoftonline.com/common/oauth2"}, None, "denylist"),
        ({"id": "t4", "title": "InPrivate Window", "url": "https://example.com", "incognito": True}, None, "incognito"),
        ({"id": "t6", "title": "Vault", "url": "https://vault.bitwarden.com"}, None, "denylist"),
        ({"id": "t5", "title": "Payroll", "url": "https://payroll.internal.example/me"}, ["payroll.internal.example"], "denylist"),
    ],
)
def test_browser_observe_refuses_sensitive_and_incognito_tabs(tmp_path, tab, extra_denylist, expected_reason):
    browser = RecordingBrowser(tabs=[tab])
    engine = Engine(tmp_path, RecordingNative())
    engine.browser = browser
    try:
        params = {"target": tab["id"]}
        if extra_denylist is not None:
            params["denylist"] = extra_denylist
        with pytest.raises(AmplifierReachError) as redacted:
            engine.call("browser.observe", params, access_mode="observe-only")
        assert redacted.value.code == "sensitive_target_redacted"
        assert redacted.value.details["effect"] == "none"
        assert redacted.value.details["reason"] == expected_reason
        assert browser.observe_calls == []
    finally:
        engine.close()


def test_browser_observe_redacts_post_navigation_sensitive_result(tmp_path):
    browser = RecordingBrowser(
        tabs=[{"id": "t1", "title": "Start", "url": "https://example.com"}],
        observed_override={
            "target": {"id": "t1", "url": "https://accounts.google.com/v3/signin"},
            "title": "Sign in - Google Accounts",
            "url": "https://accounts.google.com/v3/signin",
        },
    )
    engine = Engine(tmp_path, RecordingNative())
    engine.browser = browser
    try:
        with pytest.raises(AmplifierReachError) as redacted:
            engine.call("browser.observe", {"target": "t1"}, access_mode="observe-only")
        assert redacted.value.code == "sensitive_target_redacted"
        assert redacted.value.details["effect"] == "none"
    finally:
        engine.close()


def test_display_and_region_observe_forwards_exclusions_accessibility_and_combined_denylist(tmp_path):
    native = RecordingNative()
    engine = Engine(tmp_path, native)
    try:
        disp_result = engine.call(
            "desktop.observe",
            {
                "target": {"kind": "display", "display_id": 1},
                "accessibility": False,
                "exclude_window_ids": [101, 202],
                "denylist": ["CustomSecretApp", "payroll.example"],
            },
            access_mode="observe-only",
        )
        assert disp_result["observed"] is True
        assert native.targets_calls == 0  # must NOT call self._target() window lookup!
        call = native.observe_calls[-1]
        assert call["target"] == {"kind": "display", "display_id": 1}
        assert call["screenshot"] is True
        assert call["accessibility"] is False
        assert call["exclude_window_ids"] == [101, 202]
        for app in DEFAULT_SENSITIVE_APPS:
            assert app in call["denylist"]
        for pattern in DEFAULT_SENSITIVE_TITLE_PATTERNS:
            assert "title:" + pattern in call["denylist"]
        assert "customsecretapp" in call["denylist"]
        assert "payroll.example" in call["denylist"]

        region_target = {"kind": "region", "display_id": 1, "rect": {"x": 10, "y": 20, "width": 300, "height": 200}}
        reg_result = engine.call(
            "desktop.observe",
            {"target": region_target, "screenshot": True, "accessibility": False, "exclude_window_ids": [55]},
        )
        assert reg_result["observed"] is True
        assert native.targets_calls == 0
        assert native.observe_calls[-1]["target"] == region_target
        assert native.observe_calls[-1]["exclude_window_ids"] == [55]

        # Malformed region fails fast before backend call
        with pytest.raises(AmplifierReachError) as bad_region:
            engine.call("desktop.observe", {"target": {"kind": "region", "rect": {"x": 0, "y": 0, "width": 0, "height": 10}}})
        assert bad_region.value.code == "invalid_request"
        assert len(native.observe_calls) == 2

        with pytest.raises(AmplifierReachError) as bad_exclude:
            engine.call("desktop.observe", {"target": {"kind": "display"}, "exclude_window_ids": [True]})
        assert bad_exclude.value.code == "invalid_request"
    finally:
        engine.close()


@pytest.mark.parametrize("mode", ["full-computer", "browser-only", "observe-only"])
@pytest.mark.parametrize("url", [
    "https://docs.example.com/search?q=bitwarden",
    "https://docs.example.com/bitwarden.com/vault",
    "https://notbitwarden.com/",
    "https://bitwarden.com.example.com/",
])
def test_browser_observe_does_not_match_query_path_page_title_or_unrelated_host(tmp_path, mode, url):
    tab = {"id": "docs", "title": "How to choose strong passwords", "url": url}
    engine = Engine(tmp_path, RecordingNative())
    engine.browser = RecordingBrowser([tab])
    try:
        assert engine.call("browser.observe", {"target": "docs"}, access_mode=mode)["title"] == tab["title"]
    finally:
        engine.close()


@pytest.mark.parametrize("mode", ["full-computer", "browser-only"])
@pytest.mark.parametrize("url", [
    "https://login.microsoftonline.com/common/oauth2",
    "https://accounts.google.com/v3/signin",
    "https://vault.bitwarden.com/",
])
def test_existing_browser_modes_have_no_new_builtin_refusals(tmp_path, mode, url):
    tab = {"id": "signin", "title": "How to choose strong passwords", "url": url, "incognito": True}
    engine = Engine(tmp_path, RecordingNative())
    engine.browser = RecordingBrowser([tab])
    try:
        assert engine.call("browser.observe", {"target": "signin"}, access_mode=mode)["url"] == url
    finally:
        engine.close()


@pytest.mark.parametrize("mode", ["full-computer", "browser-only", "observe-only"])
def test_explicit_browser_host_denylist_applies_in_every_mode(tmp_path, mode):
    tab = {"id": "payroll", "title": "Payroll", "url": "https://team.payroll.example.com/"}
    engine = Engine(tmp_path, RecordingNative())
    engine.browser = RecordingBrowser([tab])
    try:
        with pytest.raises(AmplifierReachError) as denied:
            engine.call("browser.observe", {"target": "payroll", "denylist": ["PAYROLL.EXAMPLE.COM"]}, access_mode=mode)
        assert denied.value.code == "sensitive_target_redacted"
        assert engine.browser.observe_calls == []
    finally:
        engine.close()


@pytest.mark.parametrize("mode", ["full-computer", "observe-only"])
def test_explicit_desktop_app_denylist_is_exact_case_insensitive_and_app_suffix_normalized(tmp_path, mode):
    native = RecordingNative()
    engine = Engine(tmp_path, native)
    try:
        with pytest.raises(AmplifierReachError) as denied:
            engine.call("desktop.observe", {"target": native.windows[0], "denylist": ["NOTES.APP"]}, access_mode=mode)
        assert denied.value.code == "sensitive_target_redacted"
        engine.call("desktop.observe", {"target": native.windows[0], "denylist": ["note"]}, access_mode=mode)
        assert len(native.observe_calls) == 1
    finally:
        engine.close()


def test_full_computer_desktop_has_no_new_default_denylist(tmp_path):
    native = RecordingNative([{"id": "w1", "app": "Passwords.app", "title": "Privacy & Security"}])
    engine = Engine(tmp_path, native)
    try:
        assert engine.call("desktop.observe", {"target": "w1"})["observed"]
        assert native.observe_calls[-1]["denylist"] == []
    finally:
        engine.close()


@pytest.mark.parametrize("app", ["Passwords", "1Password.app", "1Password 7", "Bitwarden"])
def test_observe_only_sensitive_apps_are_exact_matches(tmp_path, app):
    native = RecordingNative([{"id": "w1", "app": app, "title": "Vault"}])
    engine = Engine(tmp_path, native)
    try:
        with pytest.raises(AmplifierReachError) as denied:
            engine.call("desktop.observe", {"target": "w1"}, access_mode="observe-only")
        assert denied.value.code == "sensitive_target_redacted"
        # An unrelated app with a similar name/window title is not a vault.
        engine.call("desktop.observe", {"target": {
            "id": "w2", "app": app + " Documentation", "title": "How to choose strong passwords",
        }}, access_mode="observe-only")
    finally:
        engine.close()


@pytest.mark.parametrize("browser_target", ["tab-1", None, ["tab-1"]])
def test_browser_observe_defensively_handles_non_dict_result_target(tmp_path, browser_target):
    engine = Engine(tmp_path, RecordingNative())
    engine.browser = RecordingBrowser(observed_override={"target": browser_target, "url": "https://docs.example.com"})
    try:
        assert engine.call("browser.observe", {"target": "tab-1"}, access_mode="observe-only")["url"] == "https://docs.example.com"
    finally:
        engine.close()


@pytest.mark.parametrize("backend_platform", ["legacy", "windows", "linux"])
def test_unsupported_capture_options_fail_closed_and_are_not_advertised(tmp_path, backend_platform):
    class LegacyBackend:
        def capabilities(self):
            return {"platform": backend_platform}

        def observe(self, target, screenshot=True):
            return {"target": target, "legacy": True}

        def release_inputs(self):
            pass

    engine = Engine(tmp_path, LegacyBackend())
    window = {"id": "win-1", "app": "Notes"}
    try:
        features = engine.call("system.info")["protocol"]["features"]
        assert "display-region-capture" not in features
        assert "overlay-exclusion" not in features
        assert engine.call("desktop.observe", {"target": window})["legacy"]
        for params in [
            {"target": {"kind": "display"}},
            {"target": {"kind": "region", "rect": {"x": 0, "y": 0, "width": 10, "height": 10}}},
            {"target": window, "exclude_window_ids": [123]},
            {"target": window, "exclude_window_ids": []},
            {"target": window, "denylist": ["Passwords"]},
            {"target": window, "denylist": []},
        ]:
            with pytest.raises(AmplifierReachError) as unsupported:
                engine.call("desktop.observe", params)
            assert unsupported.value.code == "unsupported"
            assert unsupported.value.details["effect"] == "none"
    finally:
        engine.close()


def test_desktop_displays_returns_unsupported_for_backend_without_displays(tmp_path):
    class LegacyBackend:
        def observe(self, target, screenshot=True):
            return {"target": target, "legacy": True}

        def release_inputs(self):
            pass

    engine = Engine(tmp_path, LegacyBackend())
    try:
        with pytest.raises(AmplifierReachError) as unsupported:
            engine.call("desktop.displays")
        assert unsupported.value.code == "unsupported"
        assert unsupported.value.details.get("effect") == "none"

        # Legacy observe(target, screenshot=True) still works without extra kwargs TypeError
        observed = engine.call(
            "desktop.observe",
            {"target": {"id": "win-1", "app": "Terminal", "title": "zsh"}, "accessibility": False},
        )
        assert observed["legacy"] is True
    finally:
        engine.close()
