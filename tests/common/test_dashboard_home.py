"""The first screen: who is working, connecting an assistant, the Edge profiles found, and the viewer out of the way."""

import time

import pytest
from amplifier_reach.errors import AmplifierReachError
from playwright.async_api import expect
from test_dashboard_settings import dashboard


@pytest.mark.asyncio
async def test_interrupt_and_the_activity_line_appear_only_while_something_runs(tmp_path):
    async with dashboard(tmp_path) as (page, engine, _, link):
        # A freshly opened screen keeps the window viewer folded away. (The shared setup above opens it.)
        fresh = await page.context.browser.new_page()
        await fresh.goto(page.url.split("#")[0] + "#token=" + link["token"])
        await expect(fresh.locator("#links .link-row").first).to_be_visible()
        assert await fresh.locator("#watch").get_attribute("open") is None
        await expect(fresh.locator("#view")).to_be_hidden()
        await expect(fresh.locator("#stop")).to_be_hidden()
        await fresh.close()
        await expect(page.locator("#stop")).to_be_hidden()
        await expect(page.locator("#controlCaption")).to_contain_text("No assistant is working right now")
        codex = engine.store.create_link("Codex CLI", mode="full-computer")
        engine._running["shown"] = {"operation": "shown", "method": "desktop.action", "target": {"id": "window-b"},
                                    "scopes": ["window-b"], "state": "working", "started": time.time() - 5,
                                    "link": {"id": codex["link_id"], "name": "Codex CLI"}}
        row = page.locator("#activityList li")
        await expect(row).to_contain_text("Codex CLI is working in Second document", timeout=10000)
        await expect(page.locator("#stop")).to_be_visible()
        # Watch opens the folded viewer on that very window.
        await row.get_by_role("button", name="Watch Second document").click()
        await expect(page.locator("#viewer")).to_be_visible()
        assert await page.locator("#targets").input_value() == "window-b"
        del engine._running["shown"]
        await expect(row).to_have_count(0, timeout=10000)
        # The person still has a window open from here, so Interrupt stays until that view is closed.
        await expect(page.locator("#stop")).to_be_visible()
        await page.locator("#detach").click()
        await expect(page.locator("#stop")).to_be_hidden()


@pytest.mark.asyncio
async def test_connect_an_assistant_shows_the_message_copies_it_and_selects_it(tmp_path):
    async with dashboard(tmp_path) as (page, engine, _, _):
        await page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        expected = engine.call("system.assistant_prompt")["prompt"]
        assert str(tmp_path) in expected and 'connect --name "YOUR NAME"' in expected
        await expect(page.locator("#assistantDialog")).to_be_hidden()
        await page.locator("#connectAssistant").click()
        await expect(page.locator("#assistantDialog")).to_be_visible()
        assert await page.locator("#assistantPrompt").input_value() == expected
        await expect(page.locator("#assistantCopyState")).to_have_text("Copied. Paste it to your assistant.")
        # Windows hands the clipboard's text back with its own line endings.
        assert (await page.evaluate("navigator.clipboard.readText()")).replace("\r\n", "\n") == expected
        selected = "(() => { const b = document.getElementById('assistantPrompt'); return [b.selectionStart, b.selectionEnd, b.value.length]; })()"
        start, end, length = await page.evaluate(selected)
        assert (start, end) == (0, length)
        # Where the browser will not copy for the page, the text is still selected and the person is told the keys.
        await page.evaluate("(() => { navigator.clipboard.writeText = () => Promise.reject(new Error('denied')); })()")
        await page.locator("#assistantPrompt").evaluate("b => b.setSelectionRange(0, 0)")
        await page.locator("#copyAssistantPrompt").click()
        await expect(page.locator("#assistantCopyState")).to_contain_text("Press Ctrl+C")
        start, end, length = await page.evaluate(selected)
        assert (start, end) == (0, length)
        await page.locator("#closeAssistantDialog").click()
        await expect(page.locator("#assistantDialog")).to_be_hidden()


@pytest.mark.asyncio
async def test_connected_links_show_on_the_first_screen_with_when_each_was_last_used(tmp_path):
    async with dashboard(tmp_path) as (page, engine, _, _):
        claude = engine.store.create_link("Claude Desktop", mode="full-computer")
        engine.store.create_link("Idle helper", mode="browser-only")
        engine._link_seen[claude["link_id"]] = time.time() - 60
        await page.locator("#settingsTab").click()
        await page.locator("#workTab").click()
        rows = page.locator("#links .link-row")
        await expect(rows.filter(has_text="Claude Desktop")).to_contain_text("Full computer use · used ")
        await expect(rows.filter(has_text="Idle helper")).to_contain_text("Browser only · not used yet")
        await rows.filter(has_text="Idle helper").get_by_role("button", name="Disconnect Idle helper").click()
        await expect(rows.filter(has_text="Idle helper")).to_have_count(0)
        assert "Idle helper" not in [link["name"] for link in engine.store.links()]


@pytest.mark.asyncio
async def test_set_up_on_an_edge_profile_does_it_for_the_person_or_shows_the_steps(tmp_path, monkeypatch):
    import asyncio
    import threading

    from amplifier_reach import edge_setup

    profile = {"discovery_id": "d1", "label": "Work", "profile_directory": "Profile 1", "user_data_dir": "/edge",
               "status": "discovered", "connected": False}
    monkeypatch.setattr("amplifier_reach.browser_host.discover_profiles", lambda user_data_dir=None: [dict(profile)])
    async with dashboard(tmp_path) as (page, engine, _, _):
        asked, gate = [], threading.Event()

        async def load(params, request_id, mode):
            asked.append(params)
            if len(asked) == 1:  # a system where Amplifier Reach cannot make the clicks
                return {"result": edge_setup.not_finished("unsupported") | {"extension_directory": "/state/extension"}}
            await asyncio.to_thread(gate.wait, 20)
            broker = engine.browsers().extension
            broker.exchange({"profile_id": "companion-1", "connection_id": "c1", "label": "Edge profile"})
            broker.associate("companion-1", profile)
            return {"result": {"status": "connected", "profile_ids": ["companion-1"], "window_closed": True}}

        engine._load_extension = load
        row = page.locator("#profileList .link-row").filter(has_text="Work")
        button = row.get_by_role("button", name="Set up Work")
        await expect(page.locator("#profileSetup")).to_be_hidden()
        await button.click()
        await expect(page.locator("#profileSetupWhy")).to_have_text(edge_setup.MESSAGES["unsupported"])
        await expect(page.locator("#profileSetup")).to_contain_text("Load unpacked")
        await expect(page.locator("#extensionFolder")).to_have_text("/state/extension")
        await page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        await page.locator("#copyExtensionFolder").click()
        await expect(page.locator("#status")).to_contain_text("Folder copied")
        assert await page.evaluate("navigator.clipboard.readText()") == "/state/extension"
        # Where it can, the person is told to keep their hands off, and the profile ends up connected under Edge's name.
        await button.click()
        await expect(row).to_contain_text("setting up. Please leave the mouse and keyboard alone")
        await expect(page.locator("#profileSetup")).to_be_hidden()
        gate.set()
        await expect(row).to_have_text("Work · connected", timeout=10000)
        await expect(page.locator("#status")).to_have_text("Work is connected.")
        assert asked == [{"profile_directory": "Profile 1"}] * 2


def test_the_message_for_an_assistant_needs_full_computer_access(tmp_path):
    from amplifier_reach.engine import Engine
    from test_caller_setup import Native

    engine = Engine(tmp_path, Native())
    try:
        narrow = engine.for_link(engine.store.create_link("narrow", mode="browser-only")["link_id"])
        with pytest.raises(AmplifierReachError, match="browser-only"):
            narrow.call("system.assistant_prompt")
        assert engine.call("system.assistant_prompt")["arguments"][-3:] == ["connect", "--name", "YOUR NAME"]
    finally:
        engine.close()
