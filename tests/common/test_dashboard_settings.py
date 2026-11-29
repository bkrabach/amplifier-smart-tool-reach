"""User-visible setup/navigation behavior against an isolated real Reach server."""

import threading
from contextlib import asynccontextmanager

import pytest
from playwright.async_api import async_playwright, expect
from reach.engine import Engine
from reach.server import make_server
from test_dashboard import HighDpiNative, browser_options


class MutableWindows(HighDpiNative):
    def __init__(self):
        super().__init__()
        self.windows = [
            {"id": "window-a", "kind": "window", "title": "First document"},
            {"id": "window-b", "kind": "window", "title": "Second document"},
        ]

    def targets(self):
        return list(self.windows)

    def action(self, target, action, params):
        self.actions.append((target["id"], action, params))
        return {"delivered": True}


@asynccontextmanager
async def dashboard(tmp_path, platform="Linux"):
    class PlatformEngine(Engine):
        async def acall(self, method, params=None, *, request_id=None):
            result = await super().acall(method, params, request_id=request_id)
            if method == "system.info":
                result["platform"] = platform
            return result

    native = MutableWindows()
    engine = PlatformEngine(tmp_path, native, idle_seconds=0.01)
    server = make_server(engine, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    link = engine.store.pair(engine.store.new_pairing_code(), "Settings behavior test")
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(**browser_options())
            page = await browser.new_page()
            try:
                await page.goto(f"http://127.0.0.1:{server.server_port}/#token={link['token']}")
                await page.locator('#targets option[value="window-b"]').wait_for(state="attached")
                await expect(page.locator("#work")).to_be_visible()
                yield page, engine, native, link
            finally:
                await browser.close()
    finally:
        server.shutdown()
        server.server_close()
        engine.close()


def called(method):
    def matches(response):
        return response.url.endswith("/call") and response.request.post_data_json.get("method") == method

    return matches


async def view(page, target="window-b"):
    await page.locator("#targets").select_option(target)
    await page.locator("#view").click()
    await expect(page.locator("#screen")).to_be_visible()


async def type_text(page, text):
    await page.locator("#text").fill(text)
    async with page.expect_response(called("desktop.action")) as response:
        await page.locator("#type").click()
    assert (await response.value).ok


@pytest.mark.asyncio
async def test_settings_navigation_preserves_selected_view_and_device_stop(tmp_path):
    async with dashboard(tmp_path) as (page, engine, native, _):
        await expect(page.locator("#resume")).to_be_hidden()
        await view(page)
        await type_text(page, "before settings")
        assert native.actions == [("window-b", "type", {"text": "before settings"})]

        await page.locator("#settingsTab").click()
        await expect(page.locator("#settings")).to_be_visible()
        await expect(page.locator("#work")).to_be_hidden()
        await expect(page.locator("#stop")).to_be_visible()
        await page.locator("#stop").click()
        await expect(page.locator("#resume")).to_be_visible()
        assert engine.store.status("device")["stopped"]

        await page.locator("#workTab").click()
        await expect(page.locator("#work")).to_be_visible()
        await expect(page.locator("#targets")).to_have_value("window-b")
        await expect(page.locator("#screen")).to_be_visible()
        await expect(page.locator("#resume")).to_be_visible()
        assert engine.store.status("device")["stopped"]
        assert len(native.actions) == 1

        await page.locator("#resume").click()
        await expect(page.locator("#resume")).to_be_hidden()
        assert not engine.store.status("device")["stopped"]
        await type_text(page, "after settings")
        assert native.actions[-1] == ("window-b", "type", {"text": "after settings"})


@pytest.mark.asyncio
async def test_refresh_preserves_selection_then_disables_a_vanished_view(tmp_path):
    async with dashboard(tmp_path) as (page, _, native, _):
        await view(page)
        native.windows = [
            {"id": "window-c", "kind": "window", "title": "New first document"},
            *reversed(native.windows),
        ]
        await page.locator("#refresh").click()
        await page.locator('#targets option[value="window-c"]').wait_for(state="attached")
        await expect(page.locator("#targets")).to_have_value("window-b")
        await expect(page.locator("#screen")).to_be_visible()
        await type_text(page, "still second")
        assert native.actions == [("window-b", "type", {"text": "still second"})]

        native.windows = [window for window in native.windows if window["id"] != "window-b"]
        await page.locator("#refresh").click()
        await page.locator('#targets option[value="window-b"]').wait_for(state="detached")
        await expect(page.locator("#screen")).to_be_hidden()
        for control in ("#type", "#text"):
            assert not await page.locator(control).is_visible() or await page.locator(control).is_disabled()
        assert len(native.actions) == 1
        # Another window remains available, but receives no input until deliberately viewed.
        await view(page, "window-c")
        await type_text(page, "fresh selection")
        assert native.actions[-1] == ("window-c", "type", {"text": "fresh selection"})


@pytest.mark.asyncio
async def test_create_browser_opens_returned_target_without_manual_selection(tmp_path):
    async with dashboard(tmp_path) as (page, engine, native, _):
        await page.locator("#url").fill("about:blank")
        async with page.expect_response(called("browser.open")) as response:
            await page.locator("#browser").click()
        opened = await (await response.value).json()
        target = opened["result"]["target"]
        await expect(page.locator("#work")).to_be_visible()
        await expect(page.locator("#targets")).to_have_value(target["id"])
        await expect(page.locator("#screen")).to_be_visible()
        assert target["id"] in {item["id"] for item in engine.call("browser.targets")}
        assert not native.actions


@pytest.mark.asyncio
async def test_revoked_dashboard_clears_view_and_can_pair_again(tmp_path):
    async with dashboard(tmp_path) as (page, engine, native, link):
        await view(page)
        engine.store.revoke(link["link_id"])
        await page.locator("#refresh").click()
        await expect(page.locator("#pairForm")).to_be_visible()
        await expect(page.locator("#screen")).to_be_hidden()
        assert await page.evaluate("sessionStorage.getItem('reachToken')") is None
        assert not native.actions

        await page.locator("#code").fill(engine.store.new_pairing_code())
        await page.locator("#pairForm").get_by_role("button").click()
        await expect(page.locator("#work")).to_be_visible()
        await expect(page.locator("#pairForm")).to_be_hidden()
        await expect(page.locator("#screen")).to_be_hidden()
        await view(page)
        await type_text(page, "new link")
        assert native.actions == [("window-b", "type", {"text": "new link"})]


@pytest.mark.asyncio
async def test_mac_does_not_offer_linux_desktop_creation(tmp_path):
    async with dashboard(tmp_path, platform="Darwin") as (page, _, _, _):
        await expect(page.locator("#desktop")).to_be_hidden()
        await expect(page.locator("#browser")).to_be_visible()
        await page.locator("#settingsTab").click()
        await expect(page.locator("#settings")).to_be_visible()
        await expect(page.locator("#desktop")).to_be_hidden()


@pytest.mark.asyncio
async def test_window_resume_clears_only_the_selected_window_stop(tmp_path):
    async with dashboard(tmp_path) as (page, engine, native, _):
        engine.store.stop("window-a")
        engine.store.stop("window-b")
        await view(page)
        await expect(page.locator("#windowResume")).to_be_visible()
        await expect(page.locator("#resume")).to_be_hidden()
        await page.locator("#windowResume").click()
        await expect(page.locator("#windowResume")).to_be_hidden()
        assert not engine.store.status("window-b")["stopped"]
        assert engine.store.status("window-a")["stopped"]
        assert not engine.store.status("device")["stopped"]
        await type_text(page, "selected resume")
        assert native.actions == [("window-b", "type", {"text": "selected resume"})]
