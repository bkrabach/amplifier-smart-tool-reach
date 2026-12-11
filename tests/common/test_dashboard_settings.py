"""User-visible setup/navigation behavior against an isolated real Amplifier Reach server."""

import asyncio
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
async def test_the_reason_is_shown_whichever_request_notices_the_ended_connection(tmp_path):
    async with dashboard(tmp_path) as (page, engine, native, link):
        # The regular polls are stopped, so that the request below is the first to meet the ended link.
        await page.evaluate("clearInterval(controlTimer); controlTimer = null; clearInterval(updateTimer); updateTimer = null")
        await page.wait_for_timeout(300)
        engine.store.revoke(link["link_id"])
        # A request whose failure its caller looks past, as the profile list inside a poll is.
        await page.evaluate("profiles().catch(() => {})")
        await expect(page.locator("#pairForm")).to_be_visible()
        await expect(page.locator("#main")).to_be_hidden()
        await expect(page.locator("#status")).to_contain_text("This connection has ended")


@pytest.mark.asyncio
async def test_the_page_is_one_panel_that_names_the_computer_and_the_version(tmp_path):
    from amplifier_reach import __version__

    async with dashboard(tmp_path) as (page, engine, native, link):
        # No tabs, no window viewer and no card for starting a browser: assistants do that through their own calls.
        for gone in ("nav", "#settingsTab", "#watch", "#viewer", "#browserForm", "#newCode", "#deviceDetails"):
            await expect(page.locator(gone)).to_have_count(0)
        await expect(page.locator("#device")).to_contain_text("Linux · version " + __version__)
        # The computer is named once, at the top; the version and build stand at the foot of the page.
        await expect(page.locator("footer #version")).to_contain_text("Amplifier Reach " + __version__)
        await expect(page.get_by_text("Linux · version " + __version__)).to_have_count(1)
        for part in ("#assistants", "#edge", "#about"):
            await expect(page.locator(part)).to_be_visible()
        # Once connected there is no line that only says so.
        await expect(page.locator("#status")).to_be_hidden()


@pytest.mark.asyncio
async def test_the_panel_shows_updates_and_lets_the_person_choose(tmp_path, monkeypatch):
    from amplifier_reach import __version__, updates
    from test_updates import NEXT, releases

    async with dashboard(tmp_path) as (page, engine, native, link):
        await expect(page.locator("#updates")).to_be_visible()
        await expect(page.locator("#updateLine")).to_have_text("Not checked yet.")
        await expect(page.locator("#updateNow")).to_be_hidden()
        assert await page.locator("#updateAutomatic").is_checked()
        assert await page.locator("#updateEvery").input_value() == "60"
        # Up to date.
        with releases(monkeypatch, {}, version=__version__):
            await page.locator("#updateCheck").click()
            await expect(page.locator("#updateLine")).to_contain_text("Up to date · checked ")
        # A newer release: said in the card and in the header. This test's helper runs from source,
        # so the card says why it cannot replace itself and offers no button that would fail.
        with releases(monkeypatch, {}):
            await page.locator("#updateCheck").click()
            await expect(page.locator("#updateLine")).to_contain_text(f"Version {NEXT} is available. This is a source installation")
            await expect(page.locator("#updateLine")).to_contain_text("Releases are read from http://127.0.0.1")
            await expect(page.locator("#updateNow")).to_be_hidden()
            assert "has-update" in await page.locator("#device").get_attribute("class")
        # A packaged installation gets the button; what stops an installation is said beside it.
        monkeypatch.setattr(updates.Updater, "_why_not", lambda self: None)
        await page.reload()
        await expect(page.locator("#updateNow")).to_be_visible()
        await expect(page.locator("#updateLine")).to_contain_text("It installs by itself when no assistant is working.")
        await page.locator("#updateNow").click()
        await expect(page.locator("#updateNote")).to_contain_text("Only a running helper installs an update")
        # The address stops answering: the card says so, with what was tried.
        await page.locator("#updateCheck").click()
        await expect(page.locator("#updateLine")).to_contain_text(f"Version {NEXT} is available")
        # The person's choices are kept by the helper.
        await page.locator("#updateAutomatic").uncheck()
        await expect(page.locator("#updateNote")).to_contain_text("waits for you to press Update now")
        await page.locator("#updateEvery").select_option("1440")
        # The page sends the choice; wait until the helper has it.
        for _ in range(100):
            if engine.call("update.status")["interval_minutes"] == 1440:
                break
            await asyncio.sleep(0.1)
        assert engine.call("update.status")["automatic"] is False
        assert engine.call("update.status")["interval_minutes"] == 1440
        await page.reload()
        await expect(page.locator("#updateEvery")).to_have_value("1440")
        assert not await page.locator("#updateAutomatic").is_checked()
