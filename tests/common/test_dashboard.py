import asyncio
import base64
import io
import threading

import pytest
from PIL import Image
from playwright.async_api import async_playwright
from reach.browser import browser_selection
from reach.engine import Engine
from reach.server import make_server


def browser_options():
    selection = browser_selection()
    return {key: selection[key] for key in ("channel", "executable_path") if selection[key]}


class HighDpiNative:
    def __init__(self):
        self.actions = []

    def targets(self):
        return [{"id": "window", "kind": "window", "title": "Test window"}]

    def capabilities(self):
        return {"permission_setup": {"missing": []}}

    def observe(self, target, screenshot=True):
        data = io.BytesIO()
        Image.new("RGB", (200, 100), "navy").save(data, format="PNG")
        return {
            "geometry": {"width": 100, "height": 50},
            "screenshot": {
                "mime_type": "image/png",
                "width": 200,
                "height": 100,
                "base64": base64.b64encode(data.getvalue()).decode(),
            },
        }

    def input_scope(self, *args):
        return "none"

    def action(self, target, action, params):
        self.actions.append((action, params))
        return {"delivered": True}

    def release_inputs(self):
        pass


@pytest.mark.asyncio
async def test_dashboard_maps_retina_coordinates_keyboard_and_keeps_stop(tmp_path):
    native = HighDpiNative()
    engine = Engine(tmp_path, native, idle_seconds=0.01)
    server = make_server(engine, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    token = engine.store.pair(engine.store.new_pairing_code(), "UI test")["token"]
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(**browser_options())
            page = await browser.new_page()
            await page.goto(f"http://127.0.0.1:{server.server_port}/#token={token}")
            await page.locator("#targets option").wait_for(state="attached")
            assert not await page.locator("#screen").is_visible()
            await page.locator("#view").click()
            await page.locator("#screen").wait_for(state="visible")
            await page.locator("#screen").click(position={"x": 40, "y": 20})
            await page.wait_for_function(
                "() => document.querySelector('#status').textContent.startsWith('Connected')"
            )
            await page.locator("#text").fill("Reach")
            await page.locator("#type").click()
            # Wait for both real HTTP actions to finish, rather than asserting dispatch.
            for _ in range(100):
                if len(native.actions) >= 2:
                    break
                await page.wait_for_timeout(20)
            assert native.actions[0] == ("click", {"x": 20, "y": 10})
            assert native.actions[1] == ("type", {"text": "Reach"})
            await page.locator("#stop").click()
            await page.get_by_text("Automation is stopped.", exact=True).wait_for()
            await page.locator("#type").click()
            await page.get_by_role("status").filter(has_text="stopped").wait_for()
            assert len(native.actions) == 2
            assert engine.store.status()["stopped"]
            await page.locator("#resume").click()
            await page.get_by_role("status").filter(has_text="Resumed.").wait_for()
            await page.locator("#screen").focus()
            await page.keyboard.press("Enter")
            for _ in range(100):
                if len(native.actions) >= 3:
                    break
                await page.wait_for_timeout(20)
            assert native.actions[-1][0] == "keys"
            assert native.actions[-1][1]["keys"] in {"Return", "Enter"}
            await browser.close()
    finally:
        server.shutdown()
        server.server_close()
        engine.close()


@pytest.mark.asyncio
async def test_real_browser_viewer_click_type_keys_and_observed_form_result(tmp_path):
    """Drive the screenshot UI; its target is a second real browser, not a stub."""
    engine = Engine(tmp_path, HighDpiNative(), idle_seconds=0.01)
    server = make_server(engine, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    token = engine.store.pair(engine.store.new_pairing_code(), "Browser viewer test")["token"]
    target = engine.call("browser.open")["result"]["target"]
    engine.call(
        "browser.action",
        {
            "target": target,
            "action": "eval",
            "params": {
                "expression": """() => {
                  document.body.innerHTML = '<form><input id="name" style="position:absolute;left:80px;top:80px;width:300px;height:40px"><button type="submit" style="position:absolute;left:80px;top:150px;width:120px;height:40px">Save</button><output style="position:absolute;top:220px"></output></form>';
                  document.querySelector('form').onsubmit = event => {
                    event.preventDefault();
                    document.querySelector('output').textContent = 'Saved ' + document.querySelector('#name').value;
                  };
                }"""
            },
        },
    )

    def read(expression):
        # Independent readback cannot reset the viewer's activity/observation state.
        target_page = engine.browsers()._resolve(target).page
        return asyncio.run_coroutine_threadsafe(target_page.evaluate(expression), engine._loop).result(
            timeout=10
        )

    async def wait_for_read(ui, expression, expected):
        for _ in range(100):
            if read(expression) == expected:
                return
            await ui.wait_for_timeout(30)
        assert read(expression) == expected

    try:
        async with async_playwright() as pw:
            viewer = await pw.chromium.launch(**browser_options())
            ui = await viewer.new_page()
            await ui.goto(f"http://127.0.0.1:{server.server_port}/#token={token}")
            await ui.locator(f'#targets option[value="{target["id"]}"]').wait_for(state="attached")
            await ui.locator("#targets").select_option(target["id"])
            await ui.locator("#view").click()
            screen = ui.locator("#screen")
            await screen.wait_for(state="visible")
            box = await screen.bounding_box()
            assert box is not None
            # The displayed screenshot is scaled; click the input's CSS viewport position.
            await screen.click(position={"x": 120 * box["width"] / 1280, "y": 100 * box["height"] / 800})
            await wait_for_read(ui, "document.activeElement.id", "name")
            await ui.locator("#text").fill("Reach viewer")
            await ui.locator("#type").click()
            await wait_for_read(ui, "document.querySelector('#name').value", "Reach viewer")
            # Keyboard characters and Enter must go through the actual screenshot viewer.
            await screen.focus()
            await ui.keyboard.press("End")
            await ui.keyboard.type("!")
            await ui.keyboard.press("Enter")
            await wait_for_read(ui, "document.querySelector('output').textContent", "Saved Reach viewer!")
            assert read("document.querySelector('#name').value") == "Reach viewer!"
            await ui.locator("#detach").click()
            assert read("document.querySelector('output').textContent") == "Saved Reach viewer!"
            await viewer.close()
    finally:
        server.shutdown()
        server.server_close()
        engine.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["stop_resume", "view", "detach"])
async def test_viewer_discards_old_queued_input_across_control_and_target_changes(tmp_path, boundary):
    class DelayedNative(HighDpiNative):
        def __init__(self):
            super().__init__()
            self.entered = threading.Event()
            self.release = threading.Event()

        def targets(self):
            return [{"id": name, "kind": "window", "title": name} for name in ("window-a", "window-b")]

        def action(self, target, action, params):
            self.actions.append((target["id"], action, params))
            if len(self.actions) == 1:
                self.entered.set()
                if not self.release.wait(timeout=10):
                    raise RuntimeError("Test did not release its in-flight action")
            return {"delivered": True}

    native = DelayedNative()
    engine = Engine(tmp_path, native, idle_seconds=0.01)
    server = make_server(engine, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    token = engine.store.pair(engine.store.new_pairing_code(), "Queued viewer test")["token"]
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(**browser_options())
            ui = await browser.new_page()
            await ui.goto(f"http://127.0.0.1:{server.server_port}/#token={token}")
            await ui.locator('#targets option[value="window-a"]').wait_for(state="attached")
            await ui.locator("#targets").select_option("window-a")
            await ui.locator("#view").click()
            await ui.locator("#screen").wait_for(state="visible")
            await ui.locator("#text").fill("already-started")
            await ui.locator("#type").click()
            assert await asyncio.to_thread(native.entered.wait, 3)
            await ui.locator("#text").fill("discard-me")
            await ui.locator("#type").click()
            assert len(native.actions) == 1  # This second gesture is still queued in the viewer.

            if boundary == "stop_resume":
                await ui.locator("#stop").click()
                await ui.get_by_text("Automation is stopped.", exact=True).wait_for()
                await ui.locator("#resume").click()
                await ui.get_by_role("status").filter(has_text="Resumed.").wait_for()
                assert not engine.store.status()["stopped"]
                expected_target = "window-a"
            elif boundary == "view":
                await ui.locator("#targets").select_option("window-b")
                await ui.locator("#view").click()
                await ui.locator("#screen").wait_for(state="visible")
                expected_target = "window-b"
            else:
                await ui.locator("#detach").click()
                assert not await ui.locator("#screen").is_visible()
                expected_target = None

            # Already-dispatched work may finish; its queued successor must not revive.
            native.release.set()
            await asyncio.wait_for(ui.evaluate("inputQueue"), timeout=10)
            assert native.actions == [("window-a", "type", {"text": "already-started"})]
            if expected_target is not None:
                await ui.locator("#text").fill("fresh-gesture")
                await ui.locator("#type").click()
                await asyncio.wait_for(ui.evaluate("inputQueue"), timeout=10)
                assert native.actions[-1] == (expected_target, "type", {"text": "fresh-gesture"})
                assert len(native.actions) == 2
            await browser.close()
    finally:
        native.release.set()
        server.shutdown()
        server.server_close()
        engine.close()


@pytest.mark.asyncio
async def test_mac_permission_card_updates_after_grant_without_check_again(tmp_path):
    class PermissionNative(HighDpiNative):
        granted = False
        capability_reads = 0

        def capabilities(self):
            self.capability_reads += 1
            return {
                "permission_setup": {"missing": [] if self.granted else ["Accessibility", "Screen Recording"]}
            }

    class MacHelper(Engine):
        async def acall(self, method, params=None, *, request_id=None):
            result = await super().acall(method, params, request_id=request_id)
            if method == "system.info":
                result["platform"] = "Darwin"
            return result

    native = PermissionNative()
    engine = MacHelper(tmp_path, native)
    server = make_server(engine, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    token = engine.store.pair(engine.store.new_pairing_code(), "Permission setup test")["token"]
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(**browser_options())
            ui = await browser.new_page()
            await ui.goto(f"http://127.0.0.1:{server.server_port}/#token={token}")
            await ui.locator("#permissions").wait_for(state="visible")
            assert "Accessibility" in await ui.locator("#permissionMessage").inner_text()
            initial_reads = native.capability_reads
            # Represent the person completing the OS grant, without another dashboard click.
            native.granted = True
            await ui.get_by_role("status").filter(has_text="Mac access is ready.").wait_for(timeout=8000)
            assert not await ui.locator("#permissions").is_visible()
            assert native.capability_reads > initial_reads
            await browser.close()
    finally:
        server.shutdown()
        server.server_close()
        engine.close()
