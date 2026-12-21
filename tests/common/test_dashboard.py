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


@pytest.mark.asyncio
async def test_mac_permission_grant_shows_accessibility_hint_only_when_accessibility_requested(tmp_path):
    class PermissionNative(HighDpiNative):
        next_requested = "accessibility"

        def capabilities(self):
            return {"permission_setup": {"missing": ["accessibility", "screen_capture"]}}

        def request_permissions(self, kind="all"):
            assert kind == "all"
            return {
                "requested": [self.next_requested],
                "permission_setup": self.capabilities()["permission_setup"],
                "grant_requires_os_confirmation": True,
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
    token = engine.store.pair(engine.store.new_pairing_code(), "Permission note test")["token"]
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(**browser_options())
            ui = await browser.new_page()
            await ui.goto(f"http://127.0.0.1:{server.server_port}/#token={token}")
            await ui.locator("#permissions").wait_for(state="visible")
            await ui.locator("#grant").click()
            note = ui.locator("#permissionNote")
            await note.wait_for(state="visible")
            accessibility_text = await note.inner_text()
            assert "System & App Protection Override" in accessibility_text
            assert "add it with +" in accessibility_text

            native.next_requested = "screen_capture"
            await ui.locator("#grant").click()
            await ui.wait_for_function(
                "() => document.getElementById('permissionNote')?.textContent === "
                "'Allow Amplifier Reach access in the macOS window that opened.'"
            )
            screen_text = await note.inner_text()
            assert "add it with +" not in screen_text
            assert "System & App Protection Override" not in screen_text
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
            await page.locator("#control", has_text="Ready").wait_for(state="visible")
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
            await page.locator("#control", has_text="Ready").wait_for(state="visible")
            work = {"argv": [sys.executable, "-c", "import time; time.sleep(120)"]}
            await asyncio.to_thread(engine.call, "process.start", work, request_id="unnamed job")
            row = page.locator("#jobList li")
            await row.wait_for(state="visible", timeout=10_000)
            # The job's own name stands in for the command line, and the rest of the page carries on.
            assert await row.locator("code").text_content() == "unnamed job"
            assert await page.locator("#control").text_content() == "Ready"
            assert "No job with that ID" not in await page.locator("body").inner_text()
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
            await page.locator("#control", has_text="Ready").wait_for(state="visible")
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
