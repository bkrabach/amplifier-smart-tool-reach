"""How Edge's extensions page and Linux folder picker look to AT-SPI2 accessibility.

``amplifier_reach.edge_setup`` holds no Linux-specific detail; this module supplies
the exact platform adapter contract matching ``platforms/windows/amplifier_reach_windows/edge_setup.py``
so ``browser.extension.load`` works automatically on Ubuntu/Linux desktops.
"""

from __future__ import annotations

CLOSE_WINDOW = "Control_L+w"
ZOOM_OUT = "Control_L+minus"
ZOOM_RESET = "Control_L+0"

_EDGE_NAMES = ("msedge", "microsoft-edge", "microsoft edge", "edge")
_TEXT_ROLES = {"entry", "text", "combo box"}
_TOGGLE_ROLES = {"toggle button", "check box", "switch"}
_BUTTON_ROLES = {"push button", "button"}
_PICKER_ROLES = {"file chooser", "dialog"}
_CONFIRM_NAMES = {"open", "select", "select folder", "choose", "ok"}


def is_edge(target: dict) -> bool:
    app = str(target.get("app") or "").strip().lower()
    title = str(target.get("title") or "").strip().lower()
    return any(name in app for name in _EDGE_NAMES) or "microsoft edge" in title


def launch(program: str, profile_directory: str, url: str) -> list[str]:
    """Open one new Edge window for the selected profile."""
    return [program, f"--profile-directory={profile_directory}", "--new-window", url]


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
    """Return {'folder': entry_node, 'confirm': button_node} for a Linux file chooser, or None."""
    if not any(n.get("role") in _PICKER_ROLES for n in nodes):
        return None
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
        if str(btn.get("name") or "").strip().lower() in _CONFIRM_NAMES:
            confirm = btn
            break
    if folder is None or confirm is None:
        return None
    return {"folder": folder, "confirm": confirm}
