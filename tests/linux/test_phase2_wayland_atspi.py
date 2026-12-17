"""Unit and integration-contract tests for Phase 2 Linux Wayland portal, AT-SPI2, and Edge setup."""

from __future__ import annotations

import io
import os

import pytest
from amplifier_reach_linux import edge_setup as linux_edge_setup
from amplifier_reach_linux.atspi import AtSpiTree
from amplifier_reach_linux.backend import LinuxBackend
from amplifier_reach_linux.dbus_client import DBusMessage, ObjectPath, Variant, marshal, unmarshal
from amplifier_reach_linux.wayland import WaylandPortalSession, keysym_for_char, keysym_for_key
from PIL import Image


def _make_png(width: int = 200, height: int = 100, color: tuple[int, int, int] = (20, 40, 60)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="PNG")
    return buf.getvalue()


def test_dbus_marshal_and_unmarshal_roundtrip():
    """Verify pure-Python D-Bus marshaling for portal nested structs/variants/dicts."""
    sig = "a{sv}"
    payload = {
        "handle_token": Variant("s", "ar_tok_123"),
        "types": Variant("u", 3),
        "multiple": Variant("b", False),
    }
    raw = marshal(sig, (payload,))
    decoded = unmarshal(sig, raw)
    assert decoded == ({"handle_token": "ar_tok_123", "types": 3, "multiple": False},)

    # Complex ScreenCast streams signature: a(ua{sv})
    streams_raw = marshal(
        "a(ua{sv})",
        ([(42, {"size": Variant("(ii)", (1920, 1080)), "position": Variant("(ii)", (0, 0))})],),
    )
    streams_dec = unmarshal("a(ua{sv})", streams_raw)
    assert streams_dec == ([(42, {"size": (1920, 1080), "position": (0, 0)})],)


def test_wayland_keysym_mapping_preserves_whitespace_and_special_keys():
    """Space, tab, newline, ASCII, Unicode, and named keysyms must all map cleanly."""
    assert keysym_for_char(" ") == 0x20
    assert keysym_for_char("\n") == 0xFF0D
    assert keysym_for_char("\t") == 0xFF09
    assert keysym_for_key(" ") == 0x20
    assert keysym_for_key("\n") == 0xFF0D
    assert keysym_for_key("Return") == 0xFF0D
    assert keysym_for_key("Control_L") == 0xFFE3
    assert keysym_for_key("a") == ord("a")
    assert keysym_for_key("é") == (0x01000000 | ord("é"))
    with pytest.raises(ValueError):
        keysym_for_key("not_a_real_key_name")


class _FakePortalBus:
    """Strict mock modeling real xdg-desktop-portal 1.21+ behavior (rejects persist_mode on SelectSources)."""

    def __init__(
        self,
        *,
        restore_token="tok_persisted_1",
        pipewire_fds: list[int] | None = None,
        fail_second_key: bool = False,
    ):
        self.unique_name = ":1.99"
        self.restore_token = restore_token
        self.pipewire_fds = list(pipewire_fds) if pipewire_fds is not None else []
        self.fail_second_key = fail_second_key
        self.calls: list[tuple[str, str, tuple]] = []
        self.matches: list[str] = []
        self._pending_responses: list[tuple[str, tuple]] = []
        self._queued_signals: list[DBusMessage] = []
        self._keys_pressed = 0
        self.closed = False

    def get_all_properties(self, dest, path, iface, timeout=None):
        if iface == "org.freedesktop.portal.RemoteDesktop":
            return {"version": 2, "AvailableDeviceTypes": 3}
        if iface == "org.freedesktop.portal.ScreenCast":
            return {"version": 5, "AvailableSourceTypes": 1, "AvailableCursorModes": 7}
        return {}

    def add_match(self, rule: str):
        self.matches.append(rule)

    def poll_signals(self):
        return list(self._queued_signals)

    def call(self, dest, path, iface, method, sig="", args=(), timeout=None):
        self.calls.append((iface, method, args))
        if method == "CreateSession":
            opts = args[0]
            tok = opts["handle_token"].value
            req_path = f"/org/freedesktop/portal/desktop/request/1_99/{tok}"
            self._pending_responses.append(
                (req_path, (0, {"session_handle": "/org/freedesktop/portal/desktop/session/1_99/s1"}))
            )
            return (ObjectPath(req_path),), []
        if method == "SelectDevices":
            opts = args[1]
            tok = opts["handle_token"].value
            req_path = f"/org/freedesktop/portal/desktop/request/1_99/{tok}"
            self._pending_responses.append((req_path, (0, {})))
            return (ObjectPath(req_path),), []
        if method == "SelectSources":
            opts = args[1]
            # Real xdg-desktop-portal rejects persist_mode / restore_token on combined RemoteDesktop+ScreenCast!
            if "persist_mode" in opts or "restore_token" in opts:
                raise RuntimeError("org.freedesktop.DBus.Error.InvalidArgs: Remote desktop sessions cannot persist")
            tok = opts["handle_token"].value
            req_path = f"/org/freedesktop/portal/desktop/request/1_99/{tok}"
            self._pending_responses.append((req_path, (0, {})))
            return (ObjectPath(req_path),), []
        if method == "Start":
            opts = args[2]
            tok = opts["handle_token"].value
            req_path = f"/org/freedesktop/portal/desktop/request/1_99/{tok}"
            self._pending_responses.append(
                (
                    req_path,
                    (
                        0,
                        {
                            "devices": 3,
                            "streams": [(77, {"size": (1920, 1080), "position": (100, 50)})],
                            "restore_token": self.restore_token,
                        },
                    ),
                )
            )
            return (ObjectPath(req_path),), []
        if method == "OpenPipeWireRemote":
            if self.pipewire_fds:
                fd = self.pipewire_fds.pop(0)
                return (0,), [fd]
            r_fd, w_fd = os.pipe()
            os.close(w_fd)
            return (0,), [r_fd]
        if method == "NotifyKeyboardKeysym":
            if self.fail_second_key and args[3] == 1:
                self._keys_pressed += 1
                if self._keys_pressed == 2:
                    raise RuntimeError("injected failure on second key press")
            return (), []
        return (), []

    def wait_signal(self, *, interface, member, path=None, timeout=30.0):
        req_path, body = self._pending_responses.pop(0)
        assert path == req_path
        return DBusMessage(msg_type=4, serial=1, headers={1: req_path, 2: interface, 3: member}, body=body, fds=[])

    def close(self):
        self.closed = True


def test_wayland_portal_spec_persist_only_on_select_devices_and_whitespace_typing(tmp_path, monkeypatch):
    """Verify XDG portal spec compliance, restore_token persistence, whitespace typing, and Session.Closed."""
    monkeypatch.setattr("amplifier_reach_linux.wayland._gstreamer_elements_ready", lambda: True)
    bus = _FakePortalBus(restore_token="tok_saved_ubuntu_2604")
    session = WaylandPortalSession(tmp_path, bus_factory=lambda timeout=15.0: bus)

    # Passive start(interactive=False) must NOT start a portal session.
    denied = session.start(interactive=False)
    assert denied["granted"] is False
    assert denied["status"] == "consent_required"

    # Interactive start succeeds against strict SelectSources guard and saves restore token.
    res = session.start(interactive=True)
    assert res["granted"] is True
    assert res["status"] == "ready"
    assert res["streams"] == [{"node_id": 77, "width": 1920, "height": 1080, "x": 100, "y": 50}]
    assert session.saved_restore_token() == "tok_saved_ubuntu_2604"

    # Verify SelectDevices received persist_mode=2 and SelectSources did NOT.
    dev_call = next(c for c in bus.calls if c[1] == "SelectDevices")
    src_call = next(c for c in bus.calls if c[1] == "SelectSources")
    assert dev_call[2][1]["persist_mode"].value == 2
    assert "persist_mode" not in src_call[2][1]
    assert "restore_token" not in src_call[2][1]
    assert src_call[2][1]["cursor_mode"].value == 2

    # Move translates logical desktop coords (250, 120) relative to stream origin (100, 50) -> (150, 70).
    session.move_absolute(250, 120)
    move_call = [c for c in bus.calls if c[1] == "NotifyPointerMotionAbsolute"][-1]
    assert move_call[2][3] == 150.0
    assert move_call[2][4] == 70.0

    # Typing text containing space, tab, and newline works cleanly without stripping!
    session.type_text("hi there\t1\n")
    key_events = [(c[2][2], c[2][3]) for c in bus.calls if c[1] == "NotifyKeyboardKeysym"]
    assert (0x20, 1) in key_events and (0x20, 0) in key_events
    assert (0xFF09, 1) in key_events and (0xFF09, 0) in key_events
    assert (0xFF0D, 1) in key_events and (0xFF0D, 0) in key_events

    # External Session.Closed signal immediately marks the session inactive.
    bus._queued_signals.append(
        DBusMessage(
            msg_type=4,
            serial=99,
            headers={
                1: "/org/freedesktop/portal/desktop/session/1_99/s1",
                2: "org.freedesktop.portal.Session",
                3: "Closed",
            },
            body=(),
            fds=[],
        )
    )
    assert session.active is False
    assert bus.closed is True


def test_wayland_send_key_combo_releases_first_key_when_second_fails(tmp_path, monkeypatch):
    """If a modifier is pressed and the second key raises, the modifier MUST still be released."""
    monkeypatch.setattr("amplifier_reach_linux.wayland._gstreamer_elements_ready", lambda: True)
    bus = _FakePortalBus(fail_second_key=True)
    session = WaylandPortalSession(tmp_path, bus_factory=lambda timeout=15.0: bus)
    assert session.start(interactive=True)["granted"] is True

    with pytest.raises(RuntimeError, match="injected failure"):
        session.send_key_combo("Control_L+w")

    key_events = [(c[2][2], c[2][3]) for c in bus.calls if c[1] == "NotifyKeyboardKeysym"]
    assert (0xFFE3, 1) in key_events
    assert (0xFFE3, 0) in key_events


class _FakeAtSpiBus:
    """Mock AT-SPI2 bus using exact upstream atspi-constants.h bit indices and Text.CharacterCount property."""

    def __init__(self, tree: dict[tuple[str, str], dict]):
        self.tree = tree
        self.actions_called: list[tuple] = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def get_property(self, dest, path, iface, prop, timeout=None):
        node = self.tree[(dest, path)]
        if iface == "org.a11y.atspi.Text" and prop == "CharacterCount":
            return len(node.get("text", ""))
        if prop == "Name":
            return node.get("name", "")
        return None

    def call(self, dest, path, iface, method, sig="", args=(), timeout=None):
        node = self.tree[(dest, path)]
        if method == "GetChildren":
            return (node.get("children", []),), []
        if method == "GetRoleName":
            return (node.get("role", ""),), []
        if method == "GetState":
            return (node.get("states", [0, 0]),), []
        if method == "GetExtents":
            return (node.get("extents", (0, 0, 100, 40)),), []
        if method == "GetText":
            start, end = args
            return (node.get("text", "")[start:end],), []
        if method == "DoAction":
            self.actions_called.append(("DoAction", dest, path, args))
            return (node.get("action_ok", True),), []
        if method == "SetTextContents":
            self.actions_called.append(("SetTextContents", dest, path, args))
            node["text"] = args[0]
            return (node.get("set_ok", True),), []
        if method == "GrabFocus":
            self.actions_called.append(("GrabFocus", dest, path))
            return (node.get("focus_ok", True),), []
        raise AssertionError(f"Unexpected AT-SPI2 method: {iface}.{method}")


def _state_bits(*bits: int) -> list[int]:
    word0 = 0
    for b in bits:
        word0 |= 1 << b
    return [word0, 0]


def test_atspi_uses_upstream_state_bits_and_character_count_property():
    """Verify exact upstream atspi-constants.h bits (4,8,12,25,30) and Text.CharacterCount property."""
    tree_data = {
        ("org.a11y.atspi.Registry", "/org/a11y/atspi/accessible/root"): {
            "children": [(":1.50", "/app/edge")],
        },
        (":1.50", "/app/edge"): {
            "name": "msedge",
            "role": "application",
            "children": [(":1.50", "/win/1")],
        },
        (":1.50", "/win/1"): {
            "name": "Extensions - Microsoft Edge",
            "role": "frame",
            "states": _state_bits(1, 8, 12, 25, 30),  # ACTIVE, ENABLED, FOCUSED, SHOWING, VISIBLE
            "extents": (10, 20, 1200, 800),
            "children": [(":1.50", "/ctrl/addr"), (":1.50", "/ctrl/dev"), (":1.50", "/ctrl/load")],
        },
        (":1.50", "/ctrl/addr"): {
            "name": "Address and search bar",
            "role": "entry",
            "text": "edge://extensions/?setup=marker123",
            "states": _state_bits(8, 25, 30),
        },
        (":1.50", "/ctrl/dev"): {
            "name": "Developer mode",
            "role": "toggle button",
            "states": _state_bits(4, 8, 25, 30),  # CHECKED=4, ENABLED=8
        },
        (":1.50", "/ctrl/load"): {
            "name": "Load unpacked",
            "role": "push button",
            "states": _state_bits(8, 25, 30),
        },
    }
    fake_bus = _FakeAtSpiBus(tree_data)
    atspi = AtSpiTree(address="unix:path=/tmp/fake", bus_factory=lambda addr, timeout=4.0: fake_bus)

    wins = atspi.windows()
    assert len(wins) == 1
    assert wins[0]["focused"] is True
    assert wins[0]["onscreen"] is True

    nodes = atspi.nodes(":1.50", "/win/1")
    addr = linux_edge_setup.address_field(nodes, "marker123")
    assert addr is not None and addr["value"] == "edge://extensions/?setup=marker123"
    # Unrelated marker MUST return None (never bind a random address bar).
    assert linux_edge_setup.address_field(nodes, "other-marker") is None

    dev = linux_edge_setup.developer_switch(nodes)
    assert dev is not None and dev["checked"] is True and dev["enabled"] is True

    load = linux_edge_setup.load_button(nodes)
    assert load is not None and load["path"] == "/ctrl/load"


def test_linux_edge_setup_matches_common_edge_setup_contract(tmp_path):
    """Linux edge_setup + LinuxBackend._ui_action must match common/amplifier_reach/edge_setup.py."""
    picker_nodes = [
        {
            "id": ":1.50|/dlg",
            "bus": ":1.50",
            "path": "/dlg",
            "role": "file chooser",
            "name": "Select extension folder",
            "enabled": True,
        },
        {
            "id": ":1.50|/loc",
            "bus": ":1.50",
            "path": "/loc",
            "role": "entry",
            "name": "Location",
            "enabled": True,
        },
        {
            "id": ":1.50|/ok",
            "bus": ":1.50",
            "path": "/ok",
            "role": "push button",
            "name": "Open",
            "enabled": True,
        },
    ]
    picker = linux_edge_setup.folder_picker(picker_nodes)
    assert picker is not None
    assert set(picker.keys()) == {"folder", "confirm"}
    assert picker["folder"]["path"] == "/loc"
    assert picker["confirm"]["path"] == "/ok"

    # Unrelated toggle button on a non-extensions page must NOT match developer_switch.
    non_ext = [{"id": ":1.50|/t1", "role": "toggle button", "name": "Dark theme", "enabled": True}]
    assert linux_edge_setup.developer_switch(non_ext) is None

    # Verify backend._ui_action unwraps params["selector"], supports ui.toggle, and raises on ok=False.
    backend = LinuxBackend(state_dir=tmp_path)
    called = []

    class _StubAtSpi:
        def invoke(self, bus, path, idx=0):
            called.append(("invoke", bus, path, idx))
            return path != "/fail"

        def set_value(self, bus, path, val):
            called.append(("set_value", bus, path, val))
            return True

        def focus(self, bus, path):
            called.append(("focus", bus, path))
            return True

    backend._atspi = _StubAtSpi()
    win_target = {"id": "atspi::1.50:/win/1", "kind": "window", "bus": ":1.50", "path": "/win/1"}
    res = backend._ui_action(win_target, "ui.toggle", {"selector": {"bus": ":1.50", "path": "/ctrl/dev"}})
    assert res["ok"] is True
    assert called[-1] == ("invoke", ":1.50", "/ctrl/dev", 0)

    with pytest.raises(RuntimeError, match="did not succeed"):
        backend._ui_action(win_target, "ui.invoke", {"selector": {"bus": ":1.50", "path": "/fail"}})

    # Confirm LinuxBackend registers our Linux edge_setup adapter on its edge_setup attribute.
    assert backend.edge_setup is linux_edge_setup


def test_wayland_activity_crop_and_focus_guards(tmp_path, monkeypatch):
    """Verify Mutter idle reporting + fail-closed fallback, HiDPI crop with stream offset, and focus guard."""
    backend = LinuxBackend(state_dir=tmp_path)
    wl_target = {"id": "wayland:portal", "kind": "desktop", "backend": "wayland"}

    # Real idle monitor returns real seconds.
    monkeypatch.setattr("amplifier_reach_linux.backend.read_wayland_idle_seconds", lambda: 12.5)
    act = backend.activity(wl_target)
    assert act["idle_seconds"] == 12.5
    assert act["physical_input_attribution"] == "mutter_idle_monitor"

    # Unavailable idle monitor fails closed with idle_seconds=0 (never fakes 999999).
    monkeypatch.setattr("amplifier_reach_linux.backend.read_wayland_idle_seconds", lambda: None)
    act_closed = backend.activity(wl_target)
    assert act_closed["idle_seconds"] == 0

    # Window focus failure blocks close/key/type on Wayland window targets.
    backend._wayland._active = True
    backend._wayland._streams = [{"node_id": 77, "width": 1000, "height": 500, "x": 100, "y": 50}]
    backend._wayland._bus = _FakePortalBus()
    backend._wayland._session_handle = "/sess/1"
    monkeypatch.setattr(backend._atspi, "focus", lambda b, p: False)
    win_target = {
        "id": "atspi::1.50:/win/1",
        "kind": "window",
        "backend": "wayland",
        "bus": ":1.50",
        "path": "/win/1",
        "geometry": {"x": 200, "y": 150, "width": 200, "height": 100},
    }
    with pytest.raises(RuntimeError, match="Could not focus"):
        backend._wayland_action(win_target, "close", {})
    with pytest.raises(RuntimeError, match="Could not focus"):
        backend._wayland_action(win_target, "type", {"text": "hello"})

    # HiDPI 2x PipeWire capture (2000x1000 pixels for 1000x500 logical stream at offset 100,50) crops to 400x200!
    png_2x = _make_png(2000, 1000)
    monkeypatch.setattr(
        backend._wayland,
        "capture_png",
        lambda stream_index=0, timeout=10.0: (
            png_2x,
            1000,
            500,
            {"node_id": 77, "width": 1000, "height": 500, "x": 100, "y": 50},
        ),
    )
    monkeypatch.setattr(backend._atspi, "nodes", lambda b, p: [])
    obs = backend._observe_wayland(win_target, screenshot=True)
    assert obs["screenshot"]["width"] == 400
    assert obs["screenshot"]["height"] == 200

    # Window completely outside stream raises instead of returning an uncropped full-screen frame.
    offscreen_target = dict(win_target, geometry={"x": 5000, "y": 5000, "width": 200, "height": 100})
    with pytest.raises(RuntimeError, match="do not intersect"):
        backend._observe_wayland(offscreen_target, screenshot=True)

    # Out-of-stream pointer coordinates raise ValueError instead of silently clamping to primary monitor.
    with pytest.raises(ValueError, match="outside all granted"):
        backend._wayland.move_absolute(9999, 9999)

    # Unresolvable explicit selector raises ValueError instead of falling back to window frame.
    with pytest.raises(ValueError, match="UI"):
        backend._resolve_ui_node(win_target, {"selector": {"bogus": "nope"}})

    # page_name prefers web document title over browser frame suffix.
    assert (
        linux_edge_setup.page_name(
            [
                {"role": "frame", "name": "Amplifier Reach is setting up Edge - Microsoft Edge"},
                {"role": "document web", "name": "Amplifier Reach is setting up Edge"},
            ]
        )
        == "Amplifier Reach is setting up Edge"
    )

    # Mixed held inputs on live release_inputs(): first failure still attempts remaining releases and raises!
    partial_bus = _FakePortalBus()
    attempted_releases = []

    def fail_button_only(dest, path, iface, method, sig="", args=(), timeout=None):
        attempted_releases.append((method, args[2] if len(args) > 2 else None))
        if method == "NotifyPointerButton":
            raise RuntimeError("button release failed")
        return (), []

    partial_bus.call = fail_button_only
    live_session = WaylandPortalSession(tmp_path)
    live_session._active = True
    live_session._bus = partial_bus
    live_session._session_handle = "/sess/live"
    live_session._held_buttons = ["left"]
    live_session._held_keysyms = [0xFFE3, 0xFFE1]
    with pytest.raises(RuntimeError, match="Incomplete Wayland input release"):
        live_session.release_inputs()
    # Both keysyms were STILL attempted even though NotifyPointerButton failed first, and only the failed button stays tracked.
    assert ("NotifyKeyboardKeysym", 0xFFE1) in attempted_releases
    assert ("NotifyKeyboardKeysym", 0xFFE3) in attempted_releases
    assert live_session._held_buttons == ["left"]
    assert live_session._held_keysyms == []

    # Persistent failure during close() with held key does NOT recurse into close()!
    failing_bus = _FakePortalBus()
    failing_bus_calls = []

    def always_fail(dest, path, iface, method, sig="", args=(), timeout=None):
        failing_bus_calls.append(method)
        raise RuntimeError("portal dead")

    failing_bus.call = always_fail
    session = WaylandPortalSession(tmp_path)
    session._active = True
    session._bus = failing_bus
    session._session_handle = "/sess/dead"
    session._held_keysyms = [0xFFE3]
    session.close()
    assert session.active is False
    assert session._held_keysyms == []
    assert len(failing_bus_calls) <= 2


def test_graphical_session_env_discovers_wayland_and_dbus(tmp_path):
    """graphical_session_env populates missing Wayland/D-Bus vars from XDG_RUNTIME_DIR while respecting existing ones."""
    from amplifier_reach_linux.dbus_client import graphical_session_env

    runtime = tmp_path / "run_user"
    runtime.mkdir()
    (runtime / "bus").write_text("", encoding="utf-8")
    (runtime / "wayland-0.lock").write_text("", encoding="utf-8")
    (runtime / "wayland-1").write_text("", encoding="utf-8")
    (runtime / "wayland-0").write_text("", encoding="utf-8")

    env = graphical_session_env({"XDG_RUNTIME_DIR": str(runtime)})
    assert env["DBUS_SESSION_BUS_ADDRESS"] == f"unix:path={runtime / 'bus'}"
    assert env["WAYLAND_DISPLAY"] == "wayland-0"

    # Existing values are preserved untouched.
    custom = graphical_session_env({"XDG_RUNTIME_DIR": str(runtime), "WAYLAND_DISPLAY": "wayland-9", "DISPLAY": ":42"})
    assert custom["WAYLAND_DISPLAY"] == "wayland-9"
    assert custom["DISPLAY"] == ":42"


def test_atspi_nodes_prioritizes_document_web_before_chrome(monkeypatch):
    """AtSpiTree.nodes() explores document web content ahead of hundreds of trailing toolbar chrome buttons."""
    from amplifier_reach_linux.atspi import AtSpiTree

    tree = AtSpiTree()

    class _FakeBus:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(tree, "_connect", lambda **kw: _FakeBus())

    # Root has a document web node followed by 200 toolbar buttons; document web contains Developer mode.
    children_map = {
        "/root": [(":1.1", "/doc")] + [(":1.1", f"/chrome/{i}") for i in range(200)],
        "/doc": [(":1.1", "/doc/dev-mode"), (":1.1", "/doc/load-unpacked")],
    }
    roles = {
        "/root": ("frame", "Extensions - Microsoft Edge"),
        "/doc": ("document web", "Extensions"),
        "/doc/dev-mode": ("toggle button", "Developer mode"),
        "/doc/load-unpacked": ("button", "Load unpacked"),
    }

    monkeypatch.setattr(tree, "_get_children", lambda bus, d, p, dl: children_map.get(p, []))
    monkeypatch.setattr(
        tree,
        "_read_node",
        lambda bus, d, p, dl: {
            "id": f"atspi:{d}:{p}",
            "bus": d,
            "path": p,
            "role": roles.get(p, ("push button", f"Chrome {p}"))[0],
            "name": roles.get(p, ("push button", f"Chrome {p}"))[1],
            "enabled": True,
        },
    )

    nodes = tree.nodes(":1.1", "/root", max_nodes=30)
    names = [n["name"] for n in nodes]
    assert "Developer mode" in names
    assert "Load unpacked" in names


def test_wayland_window_focus_allows_already_focused_gtk4_window(tmp_path):
    """An already-focused GTK4 window (e.g. Nautilus) is allowed even when GrabFocus returns False; unfocused still fails."""
    from amplifier_reach_linux.backend import LinuxBackend

    backend = LinuxBackend(state_dir=tmp_path)

    class _Gtk4AtSpi:
        def __init__(self, focused):
            self._focused = focused
            self.focus_called = False

        def is_focused(self, bus, path):
            return self._focused

        def focus(self, bus, path):
            self.focus_called = True
            return False

    win = {"id": "atspi::1.9:/nautilus", "kind": "window", "backend": "wayland", "bus": ":1.9", "path": "/nautilus"}

    # Already active/focused: succeeds without failing on GTK4 GrabFocus NOT_SUPPORTED.
    atspi_focused = _Gtk4AtSpi(focused=True)
    backend._atspi = atspi_focused
    backend._require_wayland_window_focus(win)
    assert atspi_focused.focus_called is False

    # Not focused and GrabFocus fails: still raises to prevent sending input to the wrong window.
    atspi_unfocused = _Gtk4AtSpi(focused=False)
    backend._atspi = atspi_unfocused
    with pytest.raises(RuntimeError, match="Could not focus"):
        backend._require_wayland_window_focus(win)
    assert atspi_unfocused.focus_called is True


def test_linux_unattended_edge_setup_with_gnome50_nautilus_picker(tmp_path, monkeypatch):
    """End-to-end common/edge_setup.load() works unattended with Linux adapter + GNOME 50 Nautilus folder picker."""
    import asyncio

    from amplifier_reach import edge_setup as common_edge
    from amplifier_reach_linux import edge_setup as linux_edge

    launched = []
    monkeypatch.setattr(common_edge, "pause", lambda _s: asyncio.sleep(0))

    state = {
        "edge_open": False,
        "url": "",
        "dev_mode": False,
        "picker_open": False,
        "location_bar": False,
        "typed_path": "",
        "connected": {},
    }

    def fake_start(argv, *, env=None):
        launched.append((list(argv), env))
        state["edge_open"] = True
        state["url"] = argv[-1]

    monkeypatch.setattr(common_edge, "start_program", fake_start)

    async def fake_call(method, params):
        if method == "desktop.targets":
            targets = [{"id": "wayland:portal", "kind": "desktop", "backend": "wayland"}]
            if state["edge_open"]:
                targets.append(
                    {
                        "id": "atspi::1.354:/edge",
                        "kind": "window",
                        "app": "Microsoft Edge",
                        "title": "Extensions - Microsoft Edge" if state["url"] == "edge://extensions" else "Amplifier Reach",
                        "role": "frame",
                    }
                )
            if state["picker_open"]:
                targets.append(
                    {
                        "id": "atspi::1.368:/nautilus",
                        "kind": "window",
                        "app": "org.gnome.Nautilus",
                        "title": "Select the extension directory.",
                        "role": "window",
                    }
                )
            return targets

        if method == "desktop.observe":
            tid = params["target"]["id"]
            if tid == "atspi::1.354:/edge" and state["edge_open"]:
                nodes = [
                    {"id": "addr", "bus": ":1.354", "path": "/addr", "role": "entry", "name": "Address and search bar", "value": state["url"], "enabled": True},
                ]
                if state["url"] == "edge://extensions":
                    nodes.append({"id": "doc", "bus": ":1.354", "path": "/doc", "role": "document web", "name": "Extensions"})
                    nodes.append({"id": "dev", "bus": ":1.354", "path": "/dev", "role": "toggle button", "name": "Developer mode", "checked": state["dev_mode"], "enabled": True})
                    if state["dev_mode"]:
                        nodes.append({"id": "load", "bus": ":1.354", "path": "/load", "role": "button", "name": "Load unpacked", "enabled": True})
                else:
                    nodes.append({"id": "doc", "bus": ":1.354", "path": "/doc", "role": "document web", "name": common_edge.PAGE_TITLE})
                return {"work": "w-edge", "accessibility": {"nodes": nodes}}
            if tid == "atspi::1.368:/nautilus" and state["picker_open"]:
                return {
                    "work": "w-picker",
                    "accessibility": {
                        "nodes": [
                            {"id": "naut", "bus": ":1.368", "path": "/nautilus", "role": "window", "name": "Select the extension directory.", "enabled": True}
                        ]
                    },
                }
            raise RuntimeError("window closed")

        if method == "desktop.action":
            tid = params["target"]["id"]
            action = params["action"]
            ap = params.get("params") or {}
            sel = (ap.get("selector") or {}).get("path")
            if tid == "atspi::1.354:/edge":
                if action == "ui.set_value" and sel == "/addr":
                    state["url"] = ap["value"]
                elif action == "ui.toggle" and sel == "/dev":
                    state["dev_mode"] = not state["dev_mode"]
                elif action == "ui.invoke" and sel == "/load":
                    state["picker_open"] = True
                elif action == "key" and ap.get("keys") == linux_edge.CLOSE_WINDOW:
                    state["edge_open"] = False
            elif tid == "atspi::1.368:/nautilus":
                if action == "key" and ap.get("keys") == "Control_L+l":
                    state["location_bar"] = True
                elif action == "type" and state["location_bar"]:
                    state["typed_path"] = ap.get("text", "").strip()
                elif action == "key" and ap.get("keys") == "Return" and state["typed_path"]:
                    state["picker_open"] = False
                    state["connected"]["profile-1"] = "conn-1"
            return {"result": {"ok": True}}

        raise AssertionError(f"Unexpected call {method}")

    folder = tmp_path / "extension"
    folder.mkdir()
    page = tmp_path / "setup.html"
    outcome = asyncio.run(
        common_edge.load(
            fake_call,
            linux_edge,
            profile_directory="Default",
            folder=folder,
            program="/opt/microsoft/msedge/msedge",
            page=page,
            connected=lambda: state["connected"],
            budget=30.0,
        )
    )
    assert outcome == {"status": "connected", "profile_ids": ["profile-1"], "window_closed": True}
    assert launched and "--force-renderer-accessibility" in launched[0][0]
    assert isinstance(launched[0][1], dict)
    assert state["typed_path"] == str(folder)
