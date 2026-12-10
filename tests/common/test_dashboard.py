import asyncio
import base64
import io
import sys
import threading

import pytest
from amplifier_reach.browser import browser_selection
from amplifier_reach.engine import Engine
from amplifier_reach.server import make_server
from PIL import Image
from playwright.async_api import async_playwright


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
async def test_dashboard_maps_retina_coordinates_and_allows_fresh_input_after_interrupt(tmp_path):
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
            await page.locator("#watch > summary").click()  # the window viewer starts folded away
            await page.locator("#targets option").wait_for(state="attached")
            assert not await page.locator("#screen").is_visible()
            await page.locator("#view").click()
            await page.locator("#screen").wait_for(state="visible")
            await page.locator("#screen").click(position={"x": 40, "y": 20})
            await page.wait_for_function(
                "() => document.querySelector('#status').textContent.startsWith('Connected')"
            )
            await page.locator("#text").fill("Amplifier Reach")
            await page.locator("#type").click()
            # Wait for both real HTTP actions to finish, rather than asserting dispatch.
            for _ in range(500):
                if len(native.actions) >= 2:
                    break
                await page.wait_for_timeout(20)
            assert native.actions[0] == ("click", {"x": 20, "y": 10})
            # A slow machine can take seconds here; if the action never arrives, say what the page reported.
            assert native.actions[1:2] == [("type", {"text": "Amplifier Reach"})], await page.locator("#status").text_content()
            await page.locator("#stop").click()
            await page.get_by_role("status").filter(has_text="Current work interrupted").wait_for()
            assert not engine.store.status()["stopped"]
            assert await page.locator("#resume").count() == 0
            await page.locator("#screen").focus()
            await page.keyboard.press("Enter")
            for _ in range(500):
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
            await ui.locator("#watch > summary").click()  # the window viewer starts folded away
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
            await ui.locator("#text").fill("Amplifier Reach viewer")
            await ui.locator("#type").click()
            await wait_for_read(ui, "document.querySelector('#name').value", "Amplifier Reach viewer")
            # Keyboard characters and Enter must go through the actual screenshot viewer.
            await screen.focus()
            await ui.keyboard.press("End")
            await ui.keyboard.type("!")
            await ui.keyboard.press("Enter")
            await wait_for_read(ui, "document.querySelector('output').textContent", "Saved Amplifier Reach viewer!")
            assert read("document.querySelector('#name').value") == "Amplifier Reach viewer!"
            await ui.locator("#detach").click()
            assert read("document.querySelector('output').textContent") == "Saved Amplifier Reach viewer!"
            await viewer.close()
    finally:
        server.shutdown()
        server.server_close()
        engine.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["interrupt", "view", "detach"])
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
            await ui.locator("#watch > summary").click()  # the window viewer starts folded away
            await ui.locator('#targets option[value="window-a"]').wait_for(state="attached")
            await ui.locator("#targets").select_option("window-a")
            await ui.locator("#view").click()
            await ui.locator("#screen").wait_for(state="visible")
            await ui.locator("#text").fill("already-started")
            await ui.locator("#type").click()
            # The click reaches the native side through the page and the helper; a busy machine needs more than a moment.
            assert await asyncio.to_thread(native.entered.wait, 10)
            await ui.locator("#text").fill("discard-me")
            await ui.locator("#type").click()
            assert len(native.actions) == 1  # This second gesture is still queued in the viewer.

            if boundary == "interrupt":
                await ui.locator("#stop").click()
                await ui.get_by_role("status").filter(has_text="Current work interrupted").wait_for()
                assert not engine.store.status()["stopped"]
                assert await ui.locator("#resume").count() == 0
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
        async def acall(self, method, params=None, *, request_id=None, access_mode="full-computer"):
            result = await super().acall(method, params, request_id=request_id, access_mode=access_mode)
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
            await ui.locator("#watch > summary").click()  # the window viewer starts folded away
            await ui.locator("#permissions").wait_for(state="visible")
            assert "Accessibility" in await ui.locator("#permissionList").inner_text()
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


async def test_dashboard_lists_background_programs_and_stops_only_the_one_asked(tmp_path):
    engine = Engine(tmp_path, HighDpiNative(), idle_seconds=0.01)
    server = make_server(engine, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    token = engine.store.pair(engine.store.new_pairing_code(), "UI test")["token"]
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(**browser_options())
            page = await browser.new_page()
            await page.goto(f"http://127.0.0.1:{server.server_port}/#token={token}")
            await page.locator("#watch > summary").click()  # the window viewer starts folded away
            await page.locator("#targets option").wait_for(state="attached")
            assert not await page.locator("#jobs").is_visible()
            sleeper = [sys.executable, "-c", "import time; time.sleep(120)"]
            for name, extra in (("first job", ["# <b>nightly</b>"]), ("second job", ["x" * 5000])):
                started = await asyncio.to_thread(
                    engine.call, "process.start", {"argv": [*sleeper, *extra]}, request_id=name
                )
                # A job that has just been started reports `starting` until its runner has the program up.
                assert started["result"]["status"] in ("starting", "running")
            rows = page.locator("#jobList li")
            first = rows.filter(has_text="nightly")
            await first.wait_for(state="visible", timeout=10_000)
            # The command is shown as text, never as markup.
            assert "time.sleep(120) # <b>nightly</b>" in await first.locator("code").text_content()
            assert await page.locator("#jobList b").count() == 0
            # A very long command is shortened where it is shown and spoken, and its row stays a row.
            second = rows.filter(has_text="xxxx")
            await second.wait_for(state="visible")
            assert len(await second.locator("code").text_content()) == 300
            assert len(await second.get_by_role("button").get_attribute("aria-label")) < 140
            assert (await second.bounding_box())["height"] < 200
            # A row is left alone from one poll to the next: the focused button keeps the focus.
            stop = first.get_by_role("button", name="Stop")
            # Its spoken name begins with the program it stops, however long that program's path is.
            assert (await stop.get_attribute("aria-label")).startswith("Stop " + sys.executable[:60])
            await stop.focus()
            await page.wait_for_timeout(3500)
            assert await stop.evaluate("button => document.activeElement === button")
            await stop.click()
            await first.wait_for(state="detached", timeout=15_000)
            # Only that one was stopped; Interrupt would have ended both.
            assert (await asyncio.to_thread(engine.call, "process.status", {"job": "first job"}))["status"] == "cancelled"
            assert (await asyncio.to_thread(engine.call, "process.status", {"job": "second job"}))["status"] == "running"
            assert await second.is_visible() and await rows.count() == 1
            await browser.close()
    finally:
        for job in engine.call("process.list"):
            engine.call("process.cancel", {"job": job["job"]})
        server.shutdown()
        server.server_close()
        engine.close()


async def test_dashboard_keeps_working_when_a_job_cannot_be_described(tmp_path):
    engine = Engine(tmp_path, HighDpiNative(), idle_seconds=0.01)
    server = make_server(engine, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    token = engine.store.pair(engine.store.new_pairing_code(), "UI test")["token"]
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(**browser_options())
            page = await browser.new_page()

            async def refuse_descriptions(route):
                if (route.request.post_data_json or {}).get("method") == "process.status":
                    await route.fulfill(status=500, content_type="application/json",
                                        body='{"error": {"code": "not_found", "message": "No job with that ID is kept."}}')
                else:
                    await route.continue_()

            await page.route("**/call", refuse_descriptions)
            await page.goto(f"http://127.0.0.1:{server.server_port}/#token={token}")
            await page.locator("#watch > summary").click()  # the window viewer starts folded away
            await page.locator("#targets option").wait_for(state="attached")
            work = {"argv": [sys.executable, "-c", "import time; time.sleep(120)"]}
            await asyncio.to_thread(engine.call, "process.start", work, request_id="unnamed job")
            row = page.locator("#jobList li")
            await row.wait_for(state="visible", timeout=10_000)
            # The job's own name stands in for the command line, and the rest of the page carries on.
            assert await row.locator("code").text_content() == "unnamed job"
            assert await page.locator("#control").text_content() == "Ready"
            assert "No job with that ID" not in await page.locator("#status").text_content()
            await row.get_by_role("button", name="Stop").click()
            await page.locator("#jobs").wait_for(state="hidden", timeout=15_000)
            await browser.close()
    finally:
        for job in engine.call("process.list"):
            engine.call("process.cancel", {"job": job["job"]})
        server.shutdown()
        server.server_close()
        engine.close()


async def test_dashboard_goes_on_polling_after_a_request_that_never_answers(tmp_path):
    engine = Engine(tmp_path, HighDpiNative(), idle_seconds=0.01)
    server = make_server(engine, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    token = engine.store.pair(engine.store.new_pairing_code(), "UI test")["token"]
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(**browser_options())
            page = await browser.new_page()
            held, polls = [], []

            async def hold_one_status(route):
                if (route.request.post_data_json or {}).get("method") == "control.status":
                    polls.append(route)
                    if len(polls) == 2:  # The first one belongs to loading the page.
                        held.append(route)  # Never answered.
                        return
                await route.continue_()

            await page.route("**/call", hold_one_status)
            # The page's clock runs fast, so that fifteen seconds of waiting take one.
            await page.add_init_script("{ const now = Date.now.bind(Date), from = now(); Date.now = () => from + (now() - from) * 15; }")
            await page.goto(f"http://127.0.0.1:{server.server_port}/#token={token}")
            await page.locator("#watch > summary").click()  # the window viewer starts folded away
            await page.locator("#targets option").wait_for(state="attached")
            work = {"argv": [sys.executable, "-c", "import time; time.sleep(120)"]}
            await asyncio.to_thread(engine.call, "process.start", work, request_id="late job")
            # One poll hangs for good; a later one still shows the job.
            await page.locator("#jobList li").wait_for(state="visible", timeout=20_000)
            assert len(held) == 1 and len(polls) >= 3
            await browser.close()
    finally:
        for job in engine.call("process.list"):
            engine.call("process.cancel", {"job": job["job"]})
        server.shutdown()
        server.server_close()
        engine.close()




async def test_dashboard_says_when_the_picture_was_not_taken(tmp_path):
    class Late(HighDpiNative):
        def observe(self, target, screenshot=True):
            return {"geometry": {"width": 100, "height": 50},
                    "screenshot_error": {"code": "screenshot_failed", "message": "The picture was not taken in time."}}

    engine = Engine(tmp_path, Late(), idle_seconds=0.01)
    server = make_server(engine, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    token = engine.store.pair(engine.store.new_pairing_code(), "UI test")["token"]
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(**browser_options())
            page = await browser.new_page()
            await page.goto(f"http://127.0.0.1:{server.server_port}/#token={token}")
            await page.locator("#watch > summary").click()  # the window viewer starts folded away
            await page.locator("#targets option").wait_for(state="attached")
            await page.locator("#view").click()
            await page.get_by_role("status").filter(has_text="The picture was not taken in time.").wait_for()
            assert not await page.locator("#screen").is_visible()
            await browser.close()
    finally:
        server.shutdown()
        server.server_close()
        engine.close()
