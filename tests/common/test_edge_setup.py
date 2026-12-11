"""Edge setup: the helper puts the companion into a chosen Edge profile with its own desktop operations.

The desktop here imitates Edge on Windows from what the real one showed: the same kinds of
control, the same identifiers and the same reactions. Its names can be replaced, to play a
display language other than English. Time is the flow's own, so waits pass at once.
"""

import asyncio
import uuid
from contextlib import contextmanager

import pytest
from amplifier_reach import edge_setup
from amplifier_reach.engine import Engine
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach_windows import edge_setup as windows_edge

INVOKE, VALUE, TOGGLE = (name + "PatternIdentifiers.Pattern" for name in ("Invoke", "Value", "Toggle"))
ENGLISH = {"switch": "Developer mode", "load": "Load unpacked", "pack": "Pack extension", "update": "Update"}
ENGLISH["page"] = "Extensions"
TRANSLATED = {"switch": "Entwicklermodus", "load": "Entpackte laden", "pack": "Packen", "update": "Aktualisieren",
              "page": "Erweiterungen"}
PROFILE = {
    "discovery_id": "d1",
    "label": "Work",
    "profile_directory": "Profile 1",
    "user_data_dir": "C:/Users/someone/AppData/Local/Microsoft/Edge/User Data",
    "status": "discovered",
    "connected": False,
}


class Active(RuntimeError):
    code = "activity_interrupted"


def control(identity, kind, name="", automation_id="", patterns=(), **more):
    return {"id": identity, "control_type": "ControlType." + kind, "name": name, "automation_id": automation_id,
            "patterns": list(patterns), "enabled": True, **more}


class Desk:
    """A native backend whose only application is an imitation of Edge."""

    edge_setup = windows_edge

    def __init__(self, *, developer_mode=True, names=ENGLISH, has_buttons=True, slow=0, ready=True, narrow=0):
        self.developer_mode, self.names, self.has_buttons, self.slow, self.ready = developer_mode, names, has_buttons, slow, ready
        # A narrow window folds the switch away until the page is shown this many steps smaller.
        self.narrow, self.zoom = narrow, 0
        self.windows = {"other": {"kind": "browser", "app": "msedge.exe", "title": "Somebody's tab", "page": "theirs",
                                  "address": "https://example.test/", "focus": "page", "loading": 0}}
        self.generation = 0
        self.launched, self.log, self.wrong, self.loaded = [], [], [], []
        self.before = self.on_loaded = None

    # -- what the engine asks of a backend
    def release_inputs(self):
        pass

    def capabilities(self):
        return {"platform": "windows", "native": True, "ready": self.ready}

    def input_scope(self, target, action, params):
        return "desktop"

    def activity(self, target):
        return {"idle_seconds": 60.0}

    def targets(self):
        return [{"id": identity, "kind": "window", "app": w["app"], "title": w["title"]} for identity, w in self.windows.items()]

    def observe(self, target, screenshot=True):
        window = self.windows.get(target["id"])
        if window is None:
            raise RuntimeError("The selected window is gone")
        return {"target": target, "accessibility": {"nodes": self.nodes(window)}}

    def action(self, target, action, params):
        window = self.windows.get(target["id"])
        if window is None:
            raise RuntimeError("The selected window is gone")
        chosen = (params.get("selector") or {}).get("id")
        self.log.append((window["kind"], action, params.get("value") or params.get("keys") or chosen))
        if self.before:
            self.before(window, action, params)
        if window["kind"] == "picker":
            if action == "ui.set_value" and chosen == "p-folder":
                window["folder"] = params["value"]
            elif action == "ui.invoke" and chosen == "p-confirm":
                del self.windows[target["id"]]
                self.loaded.append(window.get("folder"))
                if self.on_loaded:
                    self.on_loaded()
            else:
                self.wrong.append((action, chosen))
        elif action == "ui.set_value" and chosen == "w-address":
            window["address"] = params["value"]
        elif action == "ui.focus" and chosen == "w-address":
            window["focus"] = "address"
        elif action == "key" and params["keys"] == "enter":
            if window["focus"] == "address" and window["address"] == "edge://extensions":
                window.update(page="extensions", loading=self.slow)
            window["focus"] = "page"
        elif action == "ui.toggle" and chosen == "x-switch":
            self.developer_mode = not self.developer_mode
            self.generation += 1
        elif action == "ui.invoke" and chosen == f"x-load-{self.generation}":
            self.windows["picker"] = {"kind": "picker", "app": "msedge.exe", "title": "Select the extension directory."}
        elif action == "key" and params["keys"] == "ctrl+shift+w":
            del self.windows[target["id"]]
        elif action == "key" and params["keys"] == "ctrl+minus" and window["page"] == "extensions":
            self.zoom += 1  # Edge remembers this for the page, beyond this window
        elif action == "key" and params["keys"] == "ctrl+0" and window["page"] == "extensions":
            self.zoom = 0
        else:
            self.wrong.append((action, chosen))
        return {"status": "delivered", "effect_verified": False}

    # -- the imitation
    def launch(self, argv):
        self.launched.append(argv)
        self.windows["ours"] = {"kind": "browser", "app": "msedge.exe", "title": "Amplifier Reach is setting up Edge",
                                "page": "ours", "address": argv[-1], "focus": "page", "loading": 0}

    def nodes(self, window):
        if window["kind"] == "picker":
            return [control("p-folder", "Edit", "Folder:", "1152", [VALUE], value=window.get("folder", "")),
                    control("p-confirm", "Button", "Select Folder", "1", [INVOKE]),
                    control("p-cancel", "Button", "Cancel", "2", [INVOKE])]
        loading = window["page"] == "extensions" and window["loading"]
        shown = {"ours": edge_setup.PAGE_TITLE, "theirs": "Somebody's tab", "extensions": "" if loading else self.names["page"]}
        nodes = [control("w-close", "Button", "Close", "view_7", [INVOKE]),
                 control("w-address", "Edit", "Address and search bar", "view_1017", [VALUE], value=window["address"]),
                 control("w-page", "Document", shown[window["page"]], "RootWebArea", [VALUE])]
        if loading:
            window["loading"] -= 1
        elif window["page"] == "extensions" and self.zoom < self.narrow:
            nodes.append(control("x-menu", "Button", "Extensions menu", "", [INVOKE]))
        elif window["page"] == "extensions":
            nodes += [control("x-switch", "Button", self.names["switch"], "dev-switch", [VALUE, TOGGLE]),
                      control("x-heading", "Text", "Installed extensions")]
            if self.developer_mode and self.has_buttons:
                nodes += [control(f"x-{key}-{self.generation}", "Button", self.names[key], "", [INVOKE])
                          for key in ("load", "pack", "update")]
            nodes.append(control("x-store", "Button", "Get extensions for Microsoft Edge", "", [INVOKE]))
        return nodes


class Time:
    def __init__(self):
        self.at = 0.0

    def now(self):
        return self.at

    async def pause(self, seconds):
        self.at += seconds
        await asyncio.sleep(0)


@contextmanager
def helper(tmp_path, monkeypatch, desk, *, profiles=(PROFILE,), edge="C:/Program Files/Edge/msedge.exe", connects=True):
    folder = tmp_path / "browser-extension" / "extension"
    folder.mkdir(parents=True)
    clock = Time()
    monkeypatch.setattr(edge_setup, "now", clock.now)
    monkeypatch.setattr(edge_setup, "pause", clock.pause)
    monkeypatch.setattr(edge_setup, "start_program", desk.launch if hasattr(desk, "launch") else lambda argv: None)
    monkeypatch.setattr("amplifier_reach.setup.setup_extension", lambda root: {"extension_directory": str(folder)})
    monkeypatch.setattr("amplifier_reach.browser.installed_edge", lambda: edge)
    monkeypatch.setattr("amplifier_reach.browser_host.discover_profiles", lambda user_data_dir=None: [dict(p) for p in profiles])
    engine = Engine(tmp_path, desk)
    if connects and hasattr(desk, "on_loaded"):
        desk.on_loaded = lambda: engine.browsers().extension.exchange(
            {"profile_id": "companion-1", "connection_id": uuid.uuid4().hex, "label": "Edge profile"})
    try:
        yield engine, folder
    finally:
        engine.close()


def load(engine, **params):
    return engine.call("browser.extension.load", {"profile_directory": "Profile 1", **params})["result"]


def test_a_profile_is_set_up_without_the_person_clicking(tmp_path, monkeypatch):
    desk = Desk()
    with helper(tmp_path, monkeypatch, desk) as (engine, folder):
        result = load(engine)
        assert result == {"status": "connected", "profile_ids": ["companion-1"], "window_closed": True,
                          "profile_directory": "Profile 1", "label": "Work", "extension_directory": str(folder)}
        # One new window of that profile, on Amplifier Reach's own page, which says what is happening.
        (argv,) = desk.launched
        assert argv[:3] == ["C:/Program Files/Edge/msedge.exe", "--profile-directory=Profile 1", "--new-window"]
        page = folder.parent / "edge-setup.html"
        assert argv[3].startswith(page.as_uri() + "#amplifier-reach-setup-") and "closes by itself" in page.read_text()
        # Exactly the clicks a person would make, in their order, and nothing else.
        assert [step[:2] for step in desk.log] == [
            ("browser", "ui.set_value"), ("browser", "ui.focus"), ("browser", "key"), ("browser", "ui.invoke"),
            ("picker", "ui.set_value"), ("picker", "ui.invoke"), ("browser", "key")]
        assert desk.loaded == [str(folder)] and not desk.wrong
        assert list(desk.windows) == ["other"] and desk.windows["other"]["address"] == "https://example.test/"
        # From now on the profile list says which of Edge's profiles that companion is in.
        rows = engine.call("browser.profiles")
        connected = next(row for row in rows if row["connected"])
        assert connected["edge_profile"] == {key: PROFILE[key] for key in ("user_data_dir", "profile_directory", "label")}
        found = next(row for row in rows if row["status"] == "discovered")
        assert found["companion"] == {"profile_id": "companion-1", "connected": True}


def test_developer_mode_is_turned_on_when_it_is_off(tmp_path, monkeypatch):
    desk = Desk(developer_mode=False, slow=2)
    with helper(tmp_path, monkeypatch, desk) as (engine, folder):
        assert load(engine)["status"] == "connected"
        assert [step[1] for step in desk.log].count("ui.toggle") == 1 and desk.developer_mode
        assert desk.loaded == [str(folder)] and not desk.wrong


@pytest.mark.parametrize("developer_mode", [True, False])
def test_the_buttons_are_found_in_another_display_language(tmp_path, monkeypatch, developer_mode):
    desk = Desk(developer_mode=developer_mode, names=TRANSLATED)
    with helper(tmp_path, monkeypatch, desk) as (engine, folder):
        assert load(engine)["status"] == "connected"
        # Switching developer mode shows which buttons it adds; it is left on, and no other button is pressed.
        assert [step[1] for step in desk.log].count("ui.toggle") == (2 if developer_mode else 1)
        assert desk.developer_mode and desk.loaded == [str(folder)] and not desk.wrong


def test_an_interruption_by_the_person_costs_a_round_not_a_wrong_input(tmp_path, monkeypatch):
    desk = Desk()
    pending = ["key", "ui.invoke"]  # the person moves once before Enter and once before the first button press

    def person(window, action, params):
        if action in pending:
            pending.remove(action)
            raise Active("Windows input yielded to human activity")

    desk.before = person
    with helper(tmp_path, monkeypatch, desk) as (engine, folder):
        assert load(engine)["status"] == "connected"
        assert desk.loaded == [str(folder)] and not desk.wrong and not pending
        assert [step for step in desk.log if step[1] == "key"] == [
            ("browser", "key", "enter"), ("browser", "key", "enter"), ("browser", "key", "ctrl+shift+w")]


def test_interrupt_stops_setup_and_loads_nothing(tmp_path, monkeypatch):
    desk = Desk()
    with helper(tmp_path, monkeypatch, desk) as (engine, _):
        seen = []

        def interrupt(window, action, params):
            if action == "ui.invoke" and window["kind"] == "browser":
                seen.append(engine.call("control.status")["activity"])
                engine.call("control.stop")

        desk.before = interrupt
        with pytest.raises(AmplifierReachError) as stopped:
            load(engine)
        assert stopped.value.code == "human_requested" and not desk.loaded
        # While it ran, status listed the setup once, not step by step.
        (activity,) = seen
        assert [(item["method"], item["target"], item["state"]) for item in activity] == [
            ("browser.extension.load", {"title": "Edge setup"}, "working")]
        assert engine.call("control.status")["activity"] == []


def test_the_person_gets_the_steps_when_edge_looks_different(tmp_path, monkeypatch):
    desk = Desk(has_buttons=False)
    with helper(tmp_path, monkeypatch, desk) as (engine, folder):
        result = load(engine)
        assert result["status"] == "not_finished" and result["reason"] == "control_not_found"
        assert "Load unpacked" in result["next"] and result["extension_directory"] == str(folder)
        # The window stays on the Extensions page for the person; developer mode was switched twice at most.
        assert result["window_open"] and desk.windows["ours"]["page"] == "extensions"
        assert [step[1] for step in desk.log].count("ui.toggle") == 2 and not desk.wrong and not desk.loaded


def test_a_narrow_window_is_handled_by_showing_the_page_smaller_for_a_moment(tmp_path, monkeypatch):
    desk = Desk(narrow=2, developer_mode=False)
    with helper(tmp_path, monkeypatch, desk) as (engine, folder):
        assert load(engine)["status"] == "connected"
        keys = [step[2] for step in desk.log if step[1] == "key"]
        assert keys == ["enter", "ctrl+minus", "ctrl+minus", "ctrl+0", "ctrl+shift+w"]
        # Edge remembers a page's size, so it is back to normal before the window closes.
        assert desk.zoom == 0 and desk.loaded == [str(folder)] and not desk.wrong


def test_a_page_that_never_shows_its_switch_is_left_at_its_normal_size(tmp_path, monkeypatch):
    desk = Desk(narrow=99)
    with helper(tmp_path, monkeypatch, desk) as (engine, _):
        result = load(engine)
        assert (result["status"], result["reason"], result["window_open"]) == ("not_finished", "control_not_found", True)
        assert [step[2] for step in desk.log if step[1] == "key"].count("ctrl+minus") == 5
        assert desk.zoom == 0 and not desk.wrong and not desk.loaded


def test_a_profile_that_does_not_connect_is_not_called_connected(tmp_path, monkeypatch):
    desk = Desk()
    with helper(tmp_path, monkeypatch, desk, connects=False) as (engine, folder):
        result = load(engine)
        assert (result["status"], result["reason"], result["window_open"]) == ("not_finished", "not_confirmed", True)
        assert desk.loaded == [str(folder)] and "ours" in desk.windows


def test_a_computer_in_use_is_left_alone(tmp_path, monkeypatch):
    desk = Desk()

    def person(window, action, params):
        raise Active("Windows input yielded to human activity")

    desk.before = person
    with helper(tmp_path, monkeypatch, desk) as (engine, _):
        result = load(engine, wait_seconds=20)
        assert (result["status"], result["reason"]) == ("not_finished", "computer_in_use")
        assert "try again" in result["message"] and not desk.loaded


def test_a_locked_screen_is_said_plainly_and_edge_is_not_started(tmp_path, monkeypatch):
    desk = Desk(ready=False)
    with helper(tmp_path, monkeypatch, desk) as (engine, _):
        result = load(engine)
        assert (result["status"], result["reason"]) == ("not_finished", "screen_locked")
        assert not desk.launched and not desk.log


def test_a_system_without_this_ability_gets_the_steps_by_hand(tmp_path, monkeypatch):
    class Plain:
        def release_inputs(self):
            pass

    with helper(tmp_path, monkeypatch, Plain(), profiles=()) as (engine, folder):
        result = engine.call("browser.extension.load")["result"]
        assert (result["status"], result["reason"]) == ("not_finished", "unsupported")
        assert "edge://extensions" in result["next"] and result["extension_directory"] == str(folder)


def test_the_profile_must_be_one_that_edge_lists(tmp_path, monkeypatch):
    desk = Desk()
    with helper(tmp_path, monkeypatch, desk) as (engine, _):
        with pytest.raises(AmplifierReachError) as refused:
            engine.call("browser.extension.load", {"profile_directory": "..\\Somewhere"})
        assert refused.value.code == "invalid_request" and refused.value.details["profile_directories"] == ["Profile 1"]
        with pytest.raises(AmplifierReachError, match="10 to 300"):
            load(engine, wait_seconds=100000)
        assert not desk.launched
        # With one profile it need not be named.
        assert engine.call("browser.extension.load")["result"]["status"] == "connected"


def test_a_browser_only_link_cannot_start_it(tmp_path, monkeypatch):
    desk = Desk()
    with helper(tmp_path, monkeypatch, desk) as (engine, _):
        narrow = engine.for_link(engine.store.create_link("Browser helper", mode="browser-only")["link_id"])
        with pytest.raises(AmplifierReachError) as refused:
            narrow.call("browser.extension.load", {"profile_directory": "Profile 1"})
        assert refused.value.code == "access_denied" and not desk.launched


def test_the_windows_controls_are_known_without_their_names():
    desk = Desk(names=TRANSLATED)
    desk.launch(["edge", "--profile-directory=Default", "--new-window", "file:///c/edge-setup.html#mark-1"])
    ours = desk.windows["ours"]
    assert windows_edge.address_field(desk.nodes(ours), "mark-1")["id"] == "w-address"
    assert windows_edge.address_field(desk.nodes(desk.windows["other"]), "mark-1") is None
    assert windows_edge.page_name(desk.nodes(ours)) == edge_setup.PAGE_TITLE
    ours["page"] = "extensions"
    on = desk.nodes(ours)
    assert windows_edge.page_name(on) == "Erweiterungen"
    assert windows_edge.developer_switch(on)["id"] == "x-switch" and windows_edge.load_button(on) is None
    desk.developer_mode = False
    off = desk.nodes(ours)
    assert [n["id"] for n in windows_edge.added_buttons(off, on)] == ["x-load-0", "x-pack-0", "x-update-0"]
    assert windows_edge.added_buttons(on, off) == []
    desk.windows["picker"] = {"kind": "picker"}
    picker = windows_edge.folder_picker(desk.nodes(desk.windows["picker"]))
    assert (picker["folder"]["id"], picker["confirm"]["id"]) == ("p-folder", "p-confirm")
    assert windows_edge.folder_picker(on) is None
    assert windows_edge.is_edge({"app": "MSEdge.exe"}) and not windows_edge.is_edge({"app": "notepad.exe"})
