"""Real owned Xvfb sessions: capture, input, source attribution and cancellation."""

import base64
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from amplifier_reach_linux.backend import LinuxBackend
from amplifier_reach_linux.desktop import DesktopManager
from PIL import Image

pytestmark = pytest.mark.skipif(
    sys.platform != "linux"
    or not all(
        shutil.which(p)
        for p in (
            "Xvfb",
            "xauth",
            "openbox",
            "xterm",
            "xdotool",
            "xwininfo",
            "xprop",
            "scrot",
            "xprintidle",
            "xinput",
            "xmodmap",
        )
    ),
    reason="Requires the optional Linux private desktop prerequisites",
)


def wait_for(test, timeout=12):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = test()
        if result:
            return result
        time.sleep(0.03)
    raise AssertionError("Timed out waiting for the owned X11 session")


@pytest.fixture
def desktop(tmp_path):
    manager = DesktopManager(tmp_path)
    target = manager.create("linux-test", 1024, 768, retained=False)
    backend = LinuxBackend(tmp_path)
    yield backend, manager, target
    backend.close()
    manager.close("linux-test")


def terminal(backend, desktop):
    opened = backend.action(
        desktop,
        "open",
        {
            "argv": [
                "xterm",
                "-bg",
                "#123456",
                "-fg",
                "white",
                "-geometry",
                "60x12+150+100",
                "-title",
                "Amplifier Reach synthetic terminal",
                "-e",
                "/bin/sh",
            ]
        },
    )
    try:
        return wait_for(
            lambda: next(
                (t for t in backend.targets() if t.get("window_id") and t.get("pid") == opened["pid"]), None
            )
        )
    except AssertionError as error:
        session_log = Path(desktop["xauthority"]).with_name("session.log")
        tree = backend._run(desktop, ["xwininfo", "-root", "-tree"])
        raise AssertionError(
            f"Terminal PID {opened['pid']} did not become visible. "
            f"Session log: {session_log.read_text(errors='replace')[-2000:]}\nWindow tree: {tree}"
        ) from error


def test_private_desktop_waits_for_slow_window_manager(tmp_path, monkeypatch):
    """A socket and child PID are not enough to promise usable native input."""
    real_popen = subprocess.Popen
    inherited_session = []

    def delayed_wm(argv, **kwargs):
        if argv[0] == "openbox":
            inherited_session.append(kwargs["env"].get("SESSION_MANAGER"))
            argv = ["/bin/sh", "-c", 'sleep 0.4; exec "$@"', "reach-delayed-wm", *argv]
        return real_popen(argv, **kwargs)

    monkeypatch.setenv("SESSION_MANAGER", "local/unrelated-desktop")
    monkeypatch.setattr(subprocess, "Popen", delayed_wm)
    manager = DesktopManager(tmp_path)
    backend = LinuxBackend(tmp_path)
    try:
        root = manager.create("delayed-wm", retained=False)
        supported = backend._run(root, ["xprop", "-root", "_NET_SUPPORTED"])
        assert "_NET_ACTIVE_WINDOW" in supported
        target = terminal(backend, root)
        # This activation failed with _NET_ACTIVE_WINDOW absent in the old code.
        backend.action(target, "keys", {"keys": "Shift_L"})
        assert inherited_session == [None]
    finally:
        backend.close()
        manager.close("delayed-wm")


def test_failed_window_manager_reports_stderr_and_stops_its_xserver(tmp_path, monkeypatch):
    real_popen = subprocess.Popen
    children = []

    def failed_wm(argv, **kwargs):
        if argv[0] == "openbox":
            argv = ["/bin/sh", "-c", "echo reach-wm-startup-failed >&2; exit 42"]
        child = real_popen(argv, **kwargs)
        if argv[0] in ("Xvfb", "/bin/sh"):
            children.append(child)
        return child

    monkeypatch.setattr(subprocess, "Popen", failed_wm)
    manager = DesktopManager(tmp_path)
    try:
        with pytest.raises(RuntimeError, match="(?s)window manager.*reach-wm-startup-failed"):
            manager.create("failed-wm", retained=False)
        assert children and all(child.poll() is not None for child in children)
        assert not manager.list()
    finally:
        for child in children:
            DesktopManager._stop_started(child)


def inject_device_key(backend, target, event="both"):
    """Xvfb's non-XTEST source exercises real XI2 delivery, not physical hardware."""
    script = r"""
import ctypes, ctypes.util, subprocess, re, sys
x=ctypes.CDLL(ctypes.util.find_library('X11'))
i=ctypes.CDLL(ctypes.util.find_library('Xi'))
t=ctypes.CDLL(ctypes.util.find_library('Xtst'))
x.XOpenDisplay.argtypes=[ctypes.c_char_p];x.XOpenDisplay.restype=ctypes.c_void_p
x.XSync.argtypes=[ctypes.c_void_p,ctypes.c_int]
i.XOpenDevice.argtypes=[ctypes.c_void_p,ctypes.c_ulong];i.XOpenDevice.restype=ctypes.c_void_p
t.XTestFakeDeviceKeyEvent.argtypes=[ctypes.c_void_p,ctypes.c_void_p,ctypes.c_uint,ctypes.c_int,ctypes.c_void_p,ctypes.c_int,ctypes.c_ulong]
line=next(l for l in subprocess.check_output(['xinput','list','--short'],text=True).splitlines() if 'Xvfb keyboard' in l)
source=int(re.search(r'id=(\d+)',line)[1])
d=x.XOpenDisplay(None);v=i.XOpenDevice(d,source)
# Shift press/release has no printable side effect in the target.
if sys.argv[1] != 'release': t.XTestFakeDeviceKeyEvent(d,v,50,1,None,0,0)
if sys.argv[1] != 'press': t.XTestFakeDeviceKeyEvent(d,v,50,0,None,0,0)
x.XSync(d,0)
"""
    subprocess.run([sys.executable, "-c", script, event], env=backend._env(target), check=True)


def test_capture_absolute_geometry_and_real_typed_effect(desktop, tmp_path):
    backend, _, root = desktop
    target = terminal(backend, root)
    observation = backend.observe(target)
    g = observation["geometry"]
    assert g["x"] >= 100 and g["y"] >= 75  # Decorated/reparented window away from origin.
    image = Image.open(io.BytesIO(base64.b64decode(observation["screenshot"]["base64"]))).convert("RGB")
    assert image.size == (g["width"], g["height"])
    assert (
        sum(n for n, color in image.getcolors(image.width * image.height) if color == (18, 52, 86))
        / (image.width * image.height)
        > 0.8
    )
    proof = tmp_path / "typed-proof.txt"
    backend.action(target, "type", {"text": f"printf 'Amplifier Reach typed this' > {proof}"})
    backend.action(target, "keys", {"keys": "Return"})
    assert wait_for(lambda: proof.read_text() if proof.exists() else None) == "Amplifier Reach typed this"


def test_clipboard_write_returns_promptly_and_reads_back(desktop):
    backend, _, root = desktop
    text = "Amplifier Reach clipboard ✓ ä 日本"
    started = time.monotonic()
    # xclip stays behind to serve the selection; the write must not wait for it.
    assert backend.action(root, "clipboard.write", {"text": text}) == {"written": True, "route": "x11_clipboard"}
    assert time.monotonic() - started < 5
    assert backend.action(root, "clipboard.read", {}) == {"text": text, "route": "x11_clipboard"}
    backend.action(root, "clipboard.write", {"text": "second"})
    assert backend.action(root, "clipboard.read", {})["text"] == "second"


def test_own_xtest_is_ignored_but_non_xtest_xi2_event_is_seen(desktop):
    backend, _, root = desktop
    target = terminal(backend, root)
    monitor = backend._monitor(target)
    before = monitor.last_activity
    time.sleep(0.1)
    backend.action(target, "keys", {"keys": "Shift_L"})
    time.sleep(0.1)
    assert monitor.last_activity == before
    inject_device_key(backend, target)
    wait_for(lambda: monitor.last_activity > before)
    activity = backend.activity(target)
    assert activity["physical_input_attribution"] == "xi2_raw_excluding_xtest"
    assert activity["idle_seconds"] < 0.5


def test_typing_cancels_on_real_xi2_event_and_can_retry(desktop):
    backend, _, root = desktop
    target = terminal(backend, root)
    errors = []

    def typing():
        try:
            backend.action(target, "type", {"text": "x" * 10000})
        except RuntimeError as error:
            errors.append(str(error))

    worker = threading.Thread(target=typing)
    worker.start()
    time.sleep(0.15)
    started = time.monotonic()
    inject_device_key(backend, target)
    worker.join(timeout=2)
    assert not worker.is_alive()
    assert errors and "yielded" in errors[0]
    assert time.monotonic() - started < 1
    backend.cancel.clear()  # Engine clears temporary cancellation after its idle gate.
    backend.action(target, "keys", {"keys": "ctrl+u"})


def test_held_physical_modifier_does_not_become_idle(desktop):
    backend, _, root = desktop
    monitor = backend._monitor(root)
    try:
        inject_device_key(backend, root, "press")
        wait_for(lambda: bool(monitor.held))
        monitor.last_activity -= 60  # Quiet time does not make a still-held key safe.
        assert backend.activity(root)["idle_seconds"] == 0
    finally:
        inject_device_key(backend, root, "release")
    wait_for(lambda: not monitor.held)
    assert not backend.activity(root)["physical_input_held"]


def test_stop_release_does_not_touch_other_desktops(desktop, monkeypatch):
    backend, _, target = desktop
    calls = []
    monkeypatch.setattr(backend, "_run", lambda t, args, **kw: calls.append((t, args)))
    # Active targets can be a shared physical display too; do not enumerate desktops.
    backend._active_target = {"display": ":901", "private": False}
    backend._held_buttons = {1}
    backend.release_inputs()
    assert calls == [({"display": ":901", "private": False}, ["xdotool", "mouseup", "1"])]
    assert backend.cancel.is_set()
    assert not backend._held_buttons
    backend._active_target = None


def test_private_session_survives_backend_reconnect(desktop, tmp_path):
    backend, manager, root = desktop
    target = terminal(backend, root)
    backend.close()
    replacement = LinuxBackend(tmp_path)
    try:
        assert manager.create("linux-test")["pid"] == root["pid"]
        assert any(t.get("window_id") == target["window_id"] for t in replacement.targets())
        assert replacement.observe(target)["screenshot"]["width"] > 0
    finally:
        replacement.close()


def test_other_private_display_activity_does_not_cancel_active_target(desktop):
    backend, manager, first = desktop
    second = manager.create("other-test", retained=False)
    try:
        monitor = backend._monitor(second)
        before = monitor.last_activity
        backend._active_target = first
        inject_device_key(backend, second)
        wait_for(lambda: monitor.last_activity > before)
        assert not backend.cancel.is_set()
    finally:
        backend._active_target = None
        manager.close("other-test")


def test_stale_private_session_does_not_control_replacement(desktop):
    backend, manager, old = desktop
    manager.close("linux-test")
    replacement = manager.create("linux-test", retained=False)
    assert replacement["session_id"] != old["session_id"]
    with pytest.raises(RuntimeError, match="replaced"):
        backend.observe(old)


def test_interrupted_drag_releases_its_button(desktop, monkeypatch):
    backend, _, root = desktop
    target = terminal(backend, root)
    run = backend._run

    def slow_motion(t, argv, **kw):
        result = run(t, argv, **kw)
        if "mousemove" in argv:
            time.sleep(0.03)
        return result

    monkeypatch.setattr(backend, "_run", slow_motion)
    errors = []

    def drag():
        try:
            backend.action(target, "drag", {"x": 10, "y": 10, "to_x": 100, "to_y": 100})
        except RuntimeError as error:
            errors.append(error)

    thread = threading.Thread(target=drag)
    thread.start()
    wait_for(lambda: bool(backend._held_buttons))
    inject_device_key(backend, target)
    thread.join(timeout=2)
    assert not thread.is_alive() and errors
    assert errors[0].code == "activity_interrupted"
    assert not backend._held_buttons
    state = run(target, ["xinput", "query-state", "Virtual core XTEST pointer"])
    assert "button[1]=up" in state


async def test_native_keyboard_changes_real_browser_zoom_to_200(desktop, tmp_path):
    import asyncio
    import warnings

    from amplifier_reach.browser import BrowserError, BrowserManager

    backend, _, root = desktop
    browser = BrowserManager(tmp_path)
    try:
        try:
            opened = await browser.open(
                "data:text/html,<title>Amplifier Reach native zoom proof</title><h1>Amplifier Reach 200 percent</h1>",
                headless=False,
                display=root["display"],
                xauthority=root["xauthority"],
                viewport={"width": 800, "height": 500},
            )
        except Exception as error:
            if "Executable doesn't exist" in str(error):
                pytest.skip("Requires amplifier-reach setup browser")
            raise
        page = opened["target"]
        await browser.action(page, "eval", {"expression": "() => {const input=document.createElement('input');input.id='key-proof';document.body.append(input);}"})
        native = await asyncio.to_thread(
            wait_for,
            lambda: next(
                (
                    t
                    for t in backend.targets()
                    if t.get("kind") == "window" and t.get("display") == root["display"]
                    and "Amplifier Reach native zoom proof" in t.get("title", "")
                ),
                None,
            ),
        )
        # Establish both the native window and its input before sending text.
        # DOM focus while a new browser is still acquiring OS focus is not a
        # guarantee that its content (rather than browser chrome) owns typing.
        await asyncio.to_thread(backend.action, native, "focus", {})
        # On a slow machine the click has timed out right after the window came forward. Try it
        # again, and leave what the page reported in the test output either way.
        for attempt in range(3):
            try:
                await browser.action(page, "click", {"selector": "#key-proof"})
                break
            except BrowserError as error:
                seen = await browser.action(page, "eval", {"expression": "({visibility:document.visibilityState,focused:document.hasFocus(),active:document.activeElement.id})"})
                assert attempt < 2, {"click": str(error), "page": seen["result"]}
                warnings.warn(f"The native zoom test repeated its click: {error} Page: {seen['result']}", stacklevel=1)

        async def readback(expected, action):
            until = time.monotonic() + 3
            while True:
                result = await browser.action(page, "eval", {"expression": "({value:document.getElementById('key-proof').value,active:document.activeElement.id,focused:document.hasFocus()})"})
                observed = result["result"]
                if observed == {"value": expected, "active": "key-proof", "focused": True}:
                    break
                assert time.monotonic() < until, {"action": action, "expected": expected, "observed": observed}
                await asyncio.sleep(0.03)

        await readback("", "focus input")
        # Characters outside the keymap must arrive exactly. Typed through xdotool's own
        # one-keystroke rebinding, this text loses or changes several of them.
        outside = "Nätive ✓ Ünïcødé 日本 😀"
        await asyncio.to_thread(backend.action, native, "type", {"text": outside})
        await readback(outside, "native type outside the keymap")
        # The packaged helper gets no UTF-8 locale from Python; neither does this one now.
        await browser.action(page, "eval", {"expression": "() => { document.getElementById('key-proof').value = ''; }"})
        with patch.dict(os.environ, {"LC_ALL": "C"}):
            await asyncio.to_thread(backend.action, native, "type", {"text": outside})
        await readback(outside, "native type outside the keymap in a C locale")
        await browser.action(page, "eval", {"expression": "() => { document.getElementById('key-proof').value = ''; }"})
        await asyncio.to_thread(backend.action, native, "type", {"text": "abc"})
        await readback("abc", "native type")
        for keys, expected in [("BackSpace", "ab"), ("Backspace", "a"), ("Space", "a ")]:
            await asyncio.to_thread(backend.action, native, "keys", {"keys": keys})
            # Read renderer consumption; never repeat a dispatched key.
            await readback(expected, keys)
        await asyncio.to_thread(backend.action, native, "keys", {"keys": ["ctrl+0"] + ["ctrl+plus"] * 5})
        await asyncio.sleep(0.2)
        observed = await browser.action(
            page, "eval", {"expression": "({ratio:devicePixelRatio,width:innerWidth})"}
        )
        assert observed["result"]["ratio"] == 2
        assert backend.observe(native)["screenshot"]["width"] > 0
    finally:
        await browser.close()


def test_a_program_opened_in_a_private_desktop_is_kept_out_of_the_helpers_wayland_session(
    desktop, tmp_path, monkeypatch
):
    backend, manager, root = desktop
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    seen = tmp_path / "environment.txt"
    backend.action(root, "open", {"argv": ["/bin/sh", "-c", f'env > "{seen}.part" && mv "{seen}.part" "{seen}"']})
    wait_for(seen.exists)
    env = dict(line.split("=", 1) for line in seen.read_text().splitlines() if "=" in line)
    assert env["DISPLAY"] == root["display"]
    assert "WAYLAND_DISPLAY" not in env
    assert (env["XDG_SESSION_TYPE"], env["GDK_BACKEND"]) == ("x11", "x11")
    # A second private desktop's window manager is started the same way.
    other = manager.create("linux-test-other", 640, 480, retained=False)
    try:
        wm = Path(f"/proc/{other['wm_pid']}/environ").read_bytes().split(b"\0")
        assert f"DISPLAY={other['display']}".encode() in wm
        assert not any(item.startswith(b"WAYLAND_DISPLAY=") for item in wm)
    finally:
        manager.close("linux-test-other")
    # Closing it leaves no finished display server or window manager in the process table.
    for pid in (other["pid"], other["wm_pid"]):
        assert not Path(f"/proc/{pid}").exists()


async def test_a_browser_window_opens_in_the_private_desktop_although_the_helpers_session_is_wayland(
    desktop, tmp_path, monkeypatch
):
    import asyncio

    from amplifier_reach.browser import BrowserManager

    backend, _, root = desktop
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    browser = BrowserManager(tmp_path)
    try:
        try:
            await browser.open(
                "data:text/html,<title>Amplifier Reach private window</title><h1>Here</h1>",
                headless=False,
                display=root["display"],
                xauthority=root["xauthority"],
                viewport={"width": 800, "height": 500},
            )
        except Exception as error:
            if "Executable doesn't exist" in str(error):
                pytest.skip("Requires amplifier-reach setup browser")
            raise
        window = await asyncio.to_thread(
            wait_for,
            lambda: next(
                (
                    t
                    for t in backend.targets()
                    if t.get("kind") == "window" and t.get("display") == root["display"]
                    and "Amplifier Reach private window" in t.get("title", "")
                ),
                None,
            ),
        )
        assert window["display"] == root["display"]
    finally:
        await browser.close()


async def test_native_pointer_modifiers_counts_path_and_wheel_origin(desktop, tmp_path):
    import asyncio

    from amplifier_reach.browser import BrowserManager

    backend, _, root = desktop
    browser = BrowserManager(tmp_path)
    try:
        opened = await browser.open(
            "data:text/html,<title>Amplifier Reach pointer protocol fixture</title><body style='height:3000px;background:skyblue'><h1>Pointer fixture</h1><script>window.recorded=[]; for(const type of ['click','dblclick','mousemove','mousedown','mouseup','wheel']) document.addEventListener(type,e=>recorded.push({type,ctrl:e.ctrlKey,shift:e.shiftKey,buttons:e.buttons,x:e.clientX,y:e.clientY,dy:e.deltaY}));</script>",
            headless=False,
            display=root["display"],
            xauthority=root["xauthority"],
            viewport={"width": 800, "height": 500},
        )
        page = opened["target"]
        target = await asyncio.to_thread(
            wait_for,
            lambda: next(
                (
                    t
                    for t in backend.targets()
                    if t.get("kind") == "window"
                    and "Amplifier Reach pointer protocol fixture" in t.get("title", "")
                ),
                None,
            ),
        )
        page_state = "({title:document.title,ready:document.readyState,focus:document.hasFocus(),visibility:document.visibilityState,ratio:devicePixelRatio,innerWidth,innerHeight,outerWidth,outerHeight,screenX,screenY,recording:Array.isArray(window.recorded),agent:navigator.userAgent})"
        before = (await browser.action(page, "eval", {"expression": page_state}))["result"]
        assert before["recording"] is True
        # DOM readiness can precede a usable native browser surface: hosted CI
        # returned a completely white window while readyState was complete.
        # Observe the known synthetic canvas at every intended input point
        # before delivering any pointer input. Readback after lost input cannot
        # repair that admission error, and we never replay the gesture sequence.
        first_native = await asyncio.to_thread(backend.observe, target)
        native_before = first_native
        paint_deadline = time.monotonic() + 10
        while True:
            painted = Image.open(io.BytesIO(base64.b64decode(native_before["screenshot"]["base64"]))).convert(
                "RGB"
            )
            ready = all(
                painted.getpixel(point) == (135, 206, 235)
                for point in [(220, 250), (200, 250), (250, 290), (300, 250), (330, 300)]
            )
            if ready:
                break
            if time.monotonic() >= paint_deadline:
                for name, captured in [("before", first_native), ("failure", native_before)]:
                    (tmp_path / f"owned-pointer-{name}.png").write_bytes(
                        base64.b64decode(captured["screenshot"]["base64"])
                    )
                (tmp_path / "owned-pointer-metadata.json").write_text(
                    json.dumps(
                        {
                            "phase": "native-paint-readiness",
                            "input_delivered": False,
                            "target": target,
                            "browser_selection": page.get("browser_selection"),
                            "page": before,
                            "geometry": native_before["geometry"],
                        },
                        indent=2,
                    )
                )
                pytest.fail("The owned browser canvas never painted; no pointer input was sent")
            await asyncio.sleep(0.1)
            native_before = await asyncio.to_thread(backend.observe, target)
        receipts = []

        async def native_action(name, params):
            receipt = await asyncio.to_thread(backend.action, target, name, params)
            receipts.append(receipt)
            assert receipt.get("delivered") is True, receipt
            return receipt

        await native_action(
            "click",
            {"x": 220, "y": 250, "button": "left", "count": 2, "modifiers": ["Control", "Shift"]},
        )
        await native_action(
            "drag",
            {
                "path": [{"x": 200, "y": 250}, {"x": 250, "y": 290}, {"x": 300, "y": 250}],
                "modifiers": ["Shift"],
            },
        )
        await native_action("hover", {"x": 330, "y": 300})
        await native_action(
            "scroll",
            {"unit": "wheel_clicks", "direction": "down", "amount": 2, "origin": {"x": 330, "y": 300}},
        )
        # X11 dispatch completion does not mean Chromium's renderer has consumed
        # every event, especially on shared ARM CI runners. Wait for independent
        # readback; never repeat the input sequence to make the assertion pass.
        deadline = time.monotonic() + 5
        while True:
            events = (await browser.action(page, "eval", {"expression": "recorded"}))["result"]
            complete = (
                any(e["type"] == "dblclick" and e["ctrl"] and e["shift"] for e in events)
                and any(e["type"] == "mousemove" and e["buttons"] == 1 and e["shift"] for e in events)
                and any(
                    e["type"] == "wheel" and e["dy"] > 0 and not e["ctrl"] and not e["shift"] for e in events
                )
            )
            if complete or time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.05)
        if not complete:
            capture = await asyncio.to_thread(backend.observe, target)
            (tmp_path / "owned-pointer-failure.png").write_bytes(
                base64.b64decode(capture["screenshot"]["base64"])
            )
            (tmp_path / "owned-pointer-before.png").write_bytes(
                base64.b64decode(native_before["screenshot"]["base64"])
            )
            (tmp_path / "owned-pointer-events.json").write_text(json.dumps(events))
            after = (await browser.action(page, "eval", {"expression": page_state}))["result"]
            diagnostics = {
                "target": target,
                "browser_selection": page.get("browser_selection"),
                "before": before,
                "after": after,
                "geometry_before": native_before["geometry"],
                "geometry_after": capture["geometry"],
                "receipts": receipts,
                "pointer": backend._run(target, ["xdotool", "getmouselocation", "--shell"]),
                "active_window": backend._run(target, ["xdotool", "getactivewindow"]),
            }
            (tmp_path / "owned-pointer-metadata.json").write_text(json.dumps(diagnostics, indent=2))
            print("Owned pointer diagnostic:", json.dumps(diagnostics))
        assert any(e["type"] == "dblclick" and e["ctrl"] and e["shift"] for e in events), events
        assert any(e["type"] == "mousemove" and e["buttons"] == 1 and e["shift"] for e in events), events
        assert any(
            e["type"] == "wheel" and e["dy"] > 0 and not e["ctrl"] and not e["shift"] for e in events
        ), events
        assert not backend._held_buttons and not backend._held_keys
        with pytest.raises(ValueError, match="not pixel"):
            await asyncio.to_thread(
                backend.action,
                target,
                "scroll",
                {"unit": "pixels", "delta_y": 100, "origin": {"x": 330, "y": 300}},
            )
    finally:
        await browser.close()


def test_physical_sensor_has_stable_display_marker_and_excludes_own_input(desktop):
    backend, _, root = desktop
    before = backend.physical_activity(root)
    assert before["available"]
    target = terminal(backend, root)
    backend.action(target, "keys", {"keys": "Return"})
    assert backend.physical_activity(root)["activity_marker"] == before["activity_marker"]
    inject_device_key(backend, root)
    after = wait_for(
        lambda: (
            value
            if (value := backend.physical_activity(root))["activity_marker"] > before["activity_marker"]
            else None
        )
    )
    assert after["source"] == "xi2_raw_excluding_xtest"


def test_foreground_returns_current_owned_window_without_activation(desktop, monkeypatch):
    backend, _manager, target = desktop
    window = terminal(backend, target)
    backend.action(window, "focus", {})
    expected = wait_for(lambda: backend.foreground(target["display"]))
    assert expected["available"] and expected["target"]["window_id"] == window["window_id"]
    assert expected["target"]["display"] == target["display"]
    monkeypatch.delenv("DISPLAY", raising=False)
    assert backend.foreground()["available"] is False
    assert backend.foreground(target["display"])["target"]["window_id"] == window["window_id"]
