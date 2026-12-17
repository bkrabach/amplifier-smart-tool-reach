"""Linux AT-SPI2 accessibility tree inspection and UI actions over D-Bus.

Uses exact upstream AT-SPI2 state bit indices (atspi-constants.h) and D-Bus
properties (Text.CharacterCount) with strict per-call deadline propagation.
"""

from __future__ import annotations

import time
from typing import Any

from amplifier_reach_linux.dbus_client import DBusConnection, DBusError, Variant, session_bus_address

A11Y_BUS = "org.a11y.Bus"
A11Y_PATH = "/org/a11y/bus"
A11Y_STATUS_IFACE = "org.a11y.Status"
ATSPI_ROOT_BUS = "org.a11y.atspi.Registry"
ATSPI_ROOT_PATH = "/org/a11y/atspi/accessible/root"
ATSPI_ACCESSIBLE = "org.a11y.atspi.Accessible"
ATSPI_COMPONENT = "org.a11y.atspi.Component"
ATSPI_ACTION = "org.a11y.atspi.Action"
ATSPI_TEXT = "org.a11y.atspi.Text"
ATSPI_EDITABLE_TEXT = "org.a11y.atspi.EditableText"

# Upstream GNOME atspi-constants.h AtspiStateType enum values.
_STATE_ACTIVE = 1
_STATE_CHECKED = 4
_STATE_ENABLED = 8
_STATE_FOCUSED = 12
_STATE_SHOWING = 25
_STATE_VISIBLE = 30


def _has_state(state_words: list[int], bit: int) -> bool:
    word = bit // 32
    if word >= len(state_words):
        return False
    return bool(int(state_words[word]) & (1 << (bit % 32)))


def _remaining(deadline: float, cap: float = 1.5) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("AT-SPI2 inspection deadline reached.")
    return min(cap, left)


def discover_atspi_address(session_address: str | None = None, *, enable: bool = False) -> str | None:
    """Resolve the user's AT-SPI2 D-Bus address (and optionally enable org.a11y.Status.IsEnabled)."""
    bus_addr = session_address or session_bus_address()
    if not bus_addr:
        return None
    try:
        with DBusConnection(bus_addr, timeout=3.0) as bus:
            if enable:
                try:
                    enabled = bus.get_property(A11Y_BUS, A11Y_PATH, A11Y_STATUS_IFACE, "IsEnabled", timeout=2.0)
                    if not enabled:
                        bus.set_property(
                            A11Y_BUS, A11Y_PATH, A11Y_STATUS_IFACE, "IsEnabled", Variant("b", True), timeout=2.0
                        )
                except DBusError:
                    pass
            vals, _ = bus.call(A11Y_BUS, A11Y_PATH, A11Y_BUS, "GetAddress", timeout=3.0)
            addr = str(vals[0]).strip() if vals else ""
            return addr or None
    except (DBusError, TimeoutError, OSError):
        return None


def probe_atspi(session_address: str | None = None) -> dict[str, Any]:
    """Read-only probe of AT-SPI2 availability without mutating system accessibility settings."""
    bus_addr = session_address or session_bus_address()
    if not bus_addr:
        return {"available": False, "reason": "no_session_bus"}
    try:
        with DBusConnection(bus_addr, timeout=3.0) as bus:
            vals, _ = bus.call(A11Y_BUS, A11Y_PATH, A11Y_BUS, "GetAddress", timeout=3.0)
            addr = str(vals[0]).strip() if vals else ""
            enabled = None
            try:
                enabled = bool(bus.get_property(A11Y_BUS, A11Y_PATH, A11Y_STATUS_IFACE, "IsEnabled", timeout=2.0))
            except DBusError:
                pass
            return {"available": bool(addr), "address": addr or None, "enabled": enabled}
    except (DBusError, TimeoutError, OSError) as exc:
        return {"available": False, "reason": str(exc)}


class AtSpiTree:
    """Bounded AT-SPI2 inspector and UI action executor."""

    def __init__(self, *, address: str | None = None, bus_factory=DBusConnection):
        self._explicit_address = address
        self._bus_factory = bus_factory

    def _connect(self, *, enable: bool = False, timeout: float = 4.0) -> DBusConnection:
        addr = self._explicit_address or discover_atspi_address(enable=enable)
        if not addr:
            raise RuntimeError("AT-SPI2 accessibility bus is unavailable.")
        return self._bus_factory(addr, timeout=timeout)

    @staticmethod
    def _get_children(bus: DBusConnection, dest: str, path: str, deadline: float) -> list[tuple[str, str]]:
        vals, _ = bus.call(dest, path, ATSPI_ACCESSIBLE, "GetChildren", timeout=_remaining(deadline, 1.5))
        if not vals or not isinstance(vals[0], list):
            return []
        result = []
        for entry in vals[0]:
            if isinstance(entry, (tuple, list)) and len(entry) == 2 and entry[0] and entry[1]:
                result.append((str(entry[0]), str(entry[1])))
        return result

    @staticmethod
    def _read_node(bus: DBusConnection, dest: str, path: str, deadline: float) -> dict[str, Any]:
        name = ""
        role = ""
        states: list[int] = []
        try:
            name = str(bus.get_property(dest, path, ATSPI_ACCESSIBLE, "Name", timeout=_remaining(deadline, 1.0)) or "")
        except DBusError:
            pass
        try:
            vals, _ = bus.call(dest, path, ATSPI_ACCESSIBLE, "GetRoleName", timeout=_remaining(deadline, 1.0))
            role = str(vals[0]) if vals else ""
        except DBusError:
            pass
        try:
            vals, _ = bus.call(dest, path, ATSPI_ACCESSIBLE, "GetState", timeout=_remaining(deadline, 1.0))
            if vals and isinstance(vals[0], list):
                states = [int(w) for w in vals[0]]
        except DBusError:
            pass

        bounds = None
        try:
            vals, _ = bus.call(dest, path, ATSPI_COMPONENT, "GetExtents", "u", (0,), timeout=_remaining(deadline, 1.0))
            if vals and isinstance(vals[0], (tuple, list)) and len(vals[0]) == 4:
                x, y, w, h = (int(v) for v in vals[0])
                bounds = {"x": x, "y": y, "width": w, "height": h}
        except DBusError:
            pass

        value = None
        if role in {"entry", "text", "password text", "combo box", "spin button"}:
            try:
                # Upstream org.a11y.atspi.Text defines CharacterCount as a D-Bus property.
                char_count = int(
                    bus.get_property(dest, path, ATSPI_TEXT, "CharacterCount", timeout=_remaining(deadline, 0.8)) or 0
                )
                if 0 <= char_count <= 4096:
                    txt_vals, _ = bus.call(
                        dest, path, ATSPI_TEXT, "GetText", "ii", (0, char_count), timeout=_remaining(deadline, 0.8)
                    )
                    if txt_vals:
                        value = str(txt_vals[0])
            except (DBusError, ValueError, TypeError):
                pass

        return {
            "id": f"{dest}|{path}",
            "bus": dest,
            "path": path,
            "name": name,
            "role": role,
            "value": value,
            "active": _has_state(states, _STATE_ACTIVE),
            "checked": _has_state(states, _STATE_CHECKED)
            if role in {"check box", "toggle button", "radio button", "switch"}
            else None,
            "enabled": _has_state(states, _STATE_ENABLED),
            "focused": _has_state(states, _STATE_FOCUSED),
            "showing": _has_state(states, _STATE_SHOWING),
            "visible": _has_state(states, _STATE_VISIBLE),
            "bounds": bounds,
        }

    def windows(self, *, max_apps: int = 64, timeout: float = 4.0) -> list[dict[str, Any]]:
        """List accessible top-level application windows within a strict total deadline."""
        deadline = time.monotonic() + timeout
        found: list[dict[str, Any]] = []
        with self._connect(enable=False, timeout=timeout) as bus:
            try:
                apps = self._get_children(bus, ATSPI_ROOT_BUS, ATSPI_ROOT_PATH, deadline)[:max_apps]
            except (DBusError, TimeoutError, OSError):
                return []
            for app_bus, app_path in apps:
                if time.monotonic() >= deadline:
                    break
                try:
                    app_name = str(
                        bus.get_property(app_bus, app_path, ATSPI_ACCESSIBLE, "Name", timeout=_remaining(deadline, 1.0))
                        or ""
                    )
                    children = self._get_children(bus, app_bus, app_path, deadline)
                except (DBusError, TimeoutError, OSError):
                    continue
                for win_bus, win_path in children:
                    if time.monotonic() >= deadline:
                        break
                    try:
                        node = self._read_node(bus, win_bus, win_path, deadline)
                    except (DBusError, TimeoutError, OSError):
                        continue
                    if node["role"] not in {"frame", "dialog", "file chooser", "window", "alert", "panel"}:
                        continue
                    bounds = node["bounds"] or {"x": 0, "y": 0, "width": 0, "height": 0}
                    found.append(
                        {
                            "id": f"atspi:{win_bus}:{win_path}",
                            "kind": "window",
                            "app": app_name,
                            "title": node["name"],
                            "role": node["role"],
                            "bus": win_bus,
                            "path": win_path,
                            "focused": bool(node["active"] or node["focused"]),
                            "onscreen": bool(node["showing"] or node["visible"]),
                            "geometry": bounds,
                        }
                    )
        return found

    def foreground(self, *, timeout: float = 4.0) -> dict[str, Any] | None:
        """Return the active accessible window, if one can be unambiguously bound."""
        wins = self.windows(timeout=timeout)
        active = [w for w in wins if w.get("focused") and w.get("onscreen")]
        return active[0] if active else None

    def nodes(
        self, dest: str, path: str, *, max_depth: int = 16, max_nodes: int = 800, timeout: float = 4.0
    ) -> list[dict[str, Any]]:
        """Bounded traversal of accessible UI nodes within one window, prioritizing document web content."""
        deadline = time.monotonic() + timeout
        results: list[dict[str, Any]] = []
        queue: list[tuple[str, str, int]] = [(dest, path, 0)]
        seen: set[tuple[str, str]] = set()
        with self._connect(enable=False, timeout=timeout) as bus:
            while queue and len(results) < max_nodes and time.monotonic() < deadline:
                cur_bus, cur_path, depth = queue.pop(0)
                if (cur_bus, cur_path) in seen:
                    continue
                seen.add((cur_bus, cur_path))
                try:
                    node = self._read_node(bus, cur_bus, cur_path, deadline)
                except (DBusError, TimeoutError, OSError):
                    continue
                results.append(node)
                if depth >= max_depth or time.monotonic() >= deadline:
                    continue
                try:
                    children = [
                        (ch_bus, ch_path, depth + 1)
                        for ch_bus, ch_path in self._get_children(bus, cur_bus, cur_path, deadline)
                        if (ch_bus, ch_path) not in seen
                    ]
                    if node.get("role") == "document web":
                        # Walk page content immediately before trailing hidden browser toolbar chrome.
                        queue = children + queue
                    else:
                        queue.extend(children)
                except (DBusError, TimeoutError, OSError):
                    continue
        return results

    def invoke(self, dest: str, path: str, action_index: int = 0) -> bool:
        """Invoke an AT-SPI2 Action on the exact node."""
        with self._connect(enable=False) as bus:
            vals, _ = bus.call(dest, path, ATSPI_ACTION, "DoAction", "i", (int(action_index),), timeout=3.0)
            return bool(vals[0]) if vals else False

    def set_value(self, dest: str, path: str, value: str) -> bool:
        """Set text on an AT-SPI2 EditableText control."""
        with self._connect(enable=False) as bus:
            vals, _ = bus.call(dest, path, ATSPI_EDITABLE_TEXT, "SetTextContents", "s", (str(value),), timeout=3.0)
            return bool(vals[0]) if vals else False

    def focus(self, dest: str, path: str) -> bool:
        """Focus an AT-SPI2 Component control."""
        with self._connect(enable=False) as bus:
            vals, _ = bus.call(dest, path, ATSPI_COMPONENT, "GrabFocus", timeout=3.0)
            return bool(vals[0]) if vals else False

    def is_focused(self, dest: str, path: str) -> bool:
        """Read current ACTIVE/FOCUSED state bits for an AT-SPI2 window or node."""
        with self._connect(enable=False) as bus:
            vals, _ = bus.call(dest, path, ATSPI_ACCESSIBLE, "GetState", timeout=2.0)
            if vals and isinstance(vals[0], list):
                states = [int(w) for w in vals[0]]
                return _has_state(states, _STATE_ACTIVE) or _has_state(states, _STATE_FOCUSED)
            return False
