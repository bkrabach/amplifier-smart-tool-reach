"""User-visible setup/navigation behavior against an isolated real Amplifier Reach server."""

import threading
from contextlib import asynccontextmanager

import pytest
from amplifier_reach.engine import Engine
from amplifier_reach.server import make_server
from playwright.async_api import async_playwright, expect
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
        async def acall(self, method, params=None, *, request_id=None, access_mode="full-computer"):
            result = await super().acall(method, params, request_id=request_id, access_mode=access_mode)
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
                await expect(page.locator("#control")).to_have_text("Ready")
                await expect(page.locator("#main")).to_be_visible()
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


@pytest.mark.asyncio
async def test_a_disconnected_page_returns_to_the_pairing_form_and_can_pair_again(tmp_path):
    async with dashboard(tmp_path) as (page, engine, native, link):
        engine.store.revoke(link["link_id"])
        # The page's own poll notices the ended link, says so where it stays in view, and asks for a code.
        await expect(page.locator("#pairForm")).to_be_visible(timeout=10000)
        await expect(page.locator("#main")).to_be_hidden()
        await expect(page.locator("#status")).to_contain_text("This connection has ended")
        assert await page.evaluate("sessionStorage.getItem('reachToken')") is None
        assert not native.actions

        await page.locator("#code").fill(engine.store.new_pairing_code())
        await page.locator("#pairForm").get_by_role("button").click()
        await expect(page.locator("#main")).to_be_visible()
        await expect(page.locator("#pairForm")).to_be_hidden()
        await expect(page.locator("#status")).to_be_hidden()


@pytest.mark.asyncio
async def test_the_page_is_one_panel_that_names_the_computer_and_the_version(tmp_path):
    from amplifier_reach import __version__

    async with dashboard(tmp_path) as (page, engine, native, link):
        # No tabs, no window viewer and no card for starting a browser: assistants do that through their own calls.
        for gone in ("nav", "#settingsTab", "#watch", "#viewer", "#browserForm", "#newCode"):
            await expect(page.locator(gone)).to_have_count(0)
        await expect(page.locator("#device")).to_contain_text("Linux · version " + __version__)
        await expect(page.locator("#version")).to_contain_text("Amplifier Reach " + __version__)
        for part in ("#assistants", "#edge", "#about"):
            await expect(page.locator(part)).to_be_visible()
        # Once connected there is no line that only says so.
        await expect(page.locator("#status")).to_be_hidden()
