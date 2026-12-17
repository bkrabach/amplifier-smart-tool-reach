"""How Edge's extensions page and Linux folder picker look to AT-SPI2 accessibility.

``amplifier_reach.edge_setup`` holds no Linux-specific detail; this module supplies
the exact platform adapter contract matching ``platforms/windows/amplifier_reach_windows/edge_setup.py``
so ``browser.extension.load`` works automatically on Ubuntu/Linux desktops.
"""

from __future__ import annotations

from amplifier_reach_linux.dbus_client import graphical_session_env

CLOSE_WINDOW = "Control_L+w"
ZOOM_OUT = "Control_L+minus"
ZOOM_RESET = "Control_L+0"

_EDGE_NAMES = ("msedge", "microsoft-edge", "microsoft edge", "edge")
_PICKER_APPS = ("nautilus", "xdg-desktop-portal", "zenity", "kdialog", "gtk")
_PICKER_TITLE_HINTS = ("extension directory", "extension folder", "select folder", "choose folder", "select the extension")
_TEXT_ROLES = {"entry", "text", "combo box"}
_TOGGLE_ROLES = {"toggle button", "check box", "switch"}
_BUTTON_ROLES = {"push button", "button"}
_PICKER_ROLES = {"file chooser", "dialog"}
_CONFIRM_NAMES = {"open", "select", "select folder", "choose", "ok"}


def is_edge(target: dict) -> bool:
    app = str(target.get("app") or "").strip().lower()
    title = str(target.get("title") or "").strip().lower()
    return any(name in app for name in _EDGE_NAMES) or "microsoft edge" in title


def is_picker_window(target: dict) -> bool:
    """True for Edge-owned or Linux desktop portal / Nautilus folder-chooser windows."""
    if is_edge(target):
        return True
    role = str(target.get("role") or "").strip().lower()
    app = str(target.get("app") or "").strip().lower()
    title = str(target.get("title") or "").strip().lower()
    if role in _PICKER_ROLES:
        return True
    if any(hint in app for hint in _PICKER_APPS) and any(h in title for h in _PICKER_TITLE_HINTS):
        return True
    return any(h in title for h in _PICKER_TITLE_HINTS)


def launch(program: str, profile_directory: str, url: str) -> list[str]:
    """Open one new Edge window for the selected profile with AT-SPI2 renderer accessibility enabled."""
    return [
        program,
        f"--profile-directory={profile_directory}",
        "--force-renderer-accessibility",
        "--new-window",
        url,
    ]


def launch_env() -> dict[str, str]:
    """Environment for launching Edge into the user's graphical Wayland/X11 session."""
    return graphical_session_env()


def selector(node: dict) -> dict:
    """Return the exact AT-SPI2 node reference accepted by LinuxBackend ui.* actions."""
    if node.get("bus") and node.get("path"):
        return {"bus": node["bus"], "path": node["path"]}
    return {"id": node["id"]}


def address_field(nodes: list[dict], marker: str) -> dict | None:
    """Find Edge's address bar matching the exact setup window marker (never an unrelated window)."""
    if not marker:
        return None
    for node in nodes:
        if node.get("role") not in _TEXT_ROLES:
            continue
        value = str(node.get("value") or "")
        if marker in value:
            return node
    return None


def page_name(nodes: list[dict]) -> str:
    """Read the active page title, preferring the web document over the browser frame."""
    for role in ("document web", "frame"):
        for node in nodes:
            if node.get("role") == role and node.get("name"):
                return str(node["name"])
    return ""


def developer_switch(nodes: list[dict]) -> dict | None:
    """Find the Developer mode toggle on edge://extensions (never an unrelated checkbox)."""
    for node in nodes:
        if node.get("role") in _TOGGLE_ROLES and "developer" in str(node.get("name") or "").lower():
            return node
    return None


def _plain_buttons(nodes: list[dict]) -> list[dict]:
    return [n for n in nodes if n.get("role") in _BUTTON_ROLES and n.get("enabled", True)]


def load_button(nodes: list[dict]) -> dict | None:
    """Find the 'Load unpacked' button on edge://extensions."""
    for node in _plain_buttons(nodes):
        if str(node.get("name") or "").strip().lower() == "load unpacked":
            return node
    return None


def added_buttons(before: list[dict], after: list[dict]) -> list[dict]:
    """Return buttons newly exposed after toggling Developer mode on (locale-independent)."""
    known = {n.get("id") for n in _plain_buttons(before)}
    return [n for n in _plain_buttons(after) if n.get("id") not in known]


def folder_picker(nodes: list[dict]) -> dict | None:
    """Return folder-picker controls: direct {'folder', 'confirm'} nodes or GNOME Ctrl+L keyboard descriptor."""
    has_dialog = any(n.get("role") in _PICKER_ROLES for n in nodes)
    if has_dialog:
        folder = None
        for node in nodes:
            if node.get("role") in _TEXT_ROLES and node.get("enabled", True):
                name = str(node.get("name") or "").lower()
                if any(hint in name for hint in ("location", "folder", "name", "path")):
                    folder = node
                    break
        if folder is None:
            folder = next((n for n in nodes if n.get("role") in _TEXT_ROLES and n.get("enabled", True)), None)
        confirm = None
        for btn in _plain_buttons(nodes):
            if str(btn.get("name") or "").strip().lower().lstrip("_") in _CONFIRM_NAMES:
                confirm = btn
                break
        if folder is not None and confirm is not None:
            return {"folder": folder, "confirm": confirm}

    # GNOME 50 / Nautilus XDG FileChooser portal opens as role='window' without exposing a path entry
    # until Ctrl+L is pressed.
    for node in nodes:
        role = str(node.get("role") or "").strip().lower()
        name = str(node.get("name") or "").strip().lower()
        if role in (_PICKER_ROLES | {"window", "frame"}) and any(h in name for h in _PICKER_TITLE_HINTS):
            return {"open_location": "Control_L+l", "confirm_key": "Return"}
    return None
