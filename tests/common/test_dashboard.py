import base64
import io
import threading

import pytest
from PIL import Image
from playwright.async_api import async_playwright
from reach.engine import Engine
from reach.server import make_server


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
            browser = await pw.chromium.launch()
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
