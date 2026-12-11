"""How Edge's extensions page and the Windows folder picker look to UI Automation.

Pure functions over the nodes of a ``desktop.observe`` result, so the shared flow in
``amplifier_reach.edge_setup`` holds no Windows detail. A control is recognised by something
that does not change with the display language wherever Windows or Edge offers that; an
English name is only a second way to the same control.
"""

BUTTON = "ControlType.Button"
DOCUMENT = "ControlType.Document"
EDIT = "ControlType.Edit"

# Edge's own shortcuts, the same in every display language: close the window that has the
# keyboard, show the page smaller, and show it at its normal size again.
CLOSE_WINDOW = "ctrl+shift+w"
ZOOM_OUT = "ctrl+minus"
ZOOM_RESET = "ctrl+0"


def is_edge(target):
    return str(target.get("app") or "").lower() == "msedge.exe"


def launch(program, profile_directory, url):
    """Open one new window of that profile on a page. Edge refuses its own edge:// pages here."""
    return [program, f"--profile-directory={profile_directory}", "--new-window", url]


def selector(node):
    return {"id": node["id"]}


def address_field(nodes, marker):
    """The address field, known by the address this flow itself opened."""
    return next(
        (n for n in nodes if n.get("control_type") == EDIT and marker in str(n.get("value") or "")), None
    )


def page_name(nodes):
    """The name of the page the window shows, which for a page of ours is the title we gave it."""
    document = next(
        (n for n in nodes if n.get("control_type") == DOCUMENT and n.get("automation_id") == "RootWebArea"), None
    )
    return str(document.get("name") or "") if document else ""


def developer_switch(nodes):
    # The page gives its switch this identifier; its label is translated.
    return next((n for n in nodes if n.get("automation_id") == "dev-switch"), None)


def _plain_buttons(nodes):
    """Buttons of the page itself: pressable, and without an identifier of their own."""
    return [
        n
        for n in nodes
        if n.get("control_type") == BUTTON
        and not n.get("automation_id")
        and any(str(p).startswith("InvokePattern") for p in n.get("patterns") or [])
    ]


def load_button(nodes):
    return next((n for n in _plain_buttons(nodes) if n.get("name") == "Load unpacked"), None)


def added_buttons(before, after):
    """Buttons the page shows now and did not show before, in the page's order.

    Developer mode adds its buttons with "Load unpacked" first, whatever they are called in
    the display language. The folder picker that then opens confirms the choice.
    """
    known = {n.get("id") for n in before}
    return [n for n in _plain_buttons(after) if n.get("id") not in known]


def folder_picker(nodes):
    """The folder field and the confirming button of the system's folder picker, or None.

    Both carry the picker's fixed control numbers: 1152 for the field, 1 for the button.
    """
    folder = next((n for n in nodes if n.get("control_type") == EDIT and n.get("automation_id") == "1152"), None)
    confirm = next((n for n in nodes if n.get("control_type") == BUTTON and n.get("automation_id") == "1"), None)
    return {"folder": folder, "confirm": confirm} if folder and confirm else None
