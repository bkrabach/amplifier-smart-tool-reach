"""The control panel: who is working, connecting an assistant here or elsewhere, and the Edge profiles found."""

import time

import pytest
from amplifier_reach.errors import AmplifierReachError
from playwright.async_api import expect
from test_dashboard_settings import dashboard


@pytest.mark.asyncio
async def test_interrupt_and_the_activity_line_appear_only_while_something_runs(tmp_path):
    async with dashboard(tmp_path) as (page, engine, _, link):
        await expect(page.locator("#stop")).to_be_hidden()
        await expect(page.locator("#controlCaption")).to_have_text("No assistant is working.")
        codex = engine.store.create_link("Codex CLI", mode="full-computer")
        engine._running["shown"] = {"operation": "shown", "method": "desktop.action", "target": {"id": "window-b"},
                                    "scopes": ["window-b"], "state": "working", "started": time.time() - 5,
                                    "link": {"id": codex["link_id"], "name": "Codex CLI"}}
        row = page.locator("#activityList li")
        await expect(row).to_contain_text("Codex CLI is working in Second document", timeout=10000)
        # Interrupt stands in the same bar as the line that says who works.
        await expect(page.locator("#controlBar #stop")).to_be_visible()
        await expect(page.locator("#controlCaption")).to_have_text("Your keyboard and mouse take priority.")
        # The line names who works and where, and offers nothing to press: Interrupt is the page's one control for it.
        await expect(row.get_by_role("button")).to_have_count(0)
        del engine._running["shown"]
        await expect(row).to_have_count(0, timeout=10000)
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
async def test_connect_an_assistant_on_another_computer_gives_one_message_that_works_once(tmp_path):
    import asyncio
    import re
    import shlex
    import socket
    from urllib.parse import urlsplit

    from amplifier_reach.cli import main

    async with dashboard(tmp_path) as (page, engine, _, _):
        await page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        await page.locator("#connectAssistant").click()
        await expect(page.locator("#remoteAccess")).to_be_hidden()
        # While this computer accepts no other computers, the choice says so, inside the dialog.
        await page.locator("#assistantElsewhere").check()
        await expect(page.locator("#assistantNote")).to_contain_text("not accepting connections from other computers")
        assert await page.locator("#assistantPrompt").input_value() == ""
        engine.store.set("connection", {"url": page.url.rstrip("/"), "fingerprint": None, "remote": True})
        await page.locator("#assistantHere").check()
        await expect(page.locator("#assistantPrompt")).to_have_value(re.compile("installed on this computer"))
        await page.locator("#assistantElsewhere").check()
        await expect(page.locator("#assistantPrompt")).to_have_value(re.compile("its browser\\."))
        await expect(page.locator("#assistantNote")).to_be_hidden()
        await expect(page.locator("#remoteAccess")).to_be_visible()
        await expect(page.locator("#assistantExpiry")).to_contain_text("Works once, for the next 15 minutes")
        narrow = await page.locator("#assistantPrompt").input_value()
        assert "releases/latest" in narrow and "--code" in narrow and "YOUR NAME" in narrow
        assert (await page.evaluate("navigator.clipboard.readText()")).replace("\r\n", "\n") == narrow
        await page.locator("#accessMode").select_option("observe-only")
        await expect(page.locator("#assistantPrompt")).to_have_value(re.compile("read-only observation"))
        # Asking for everything makes a new message with a new code.
        await page.locator("#accessMode").select_option("full-computer")
        await expect(page.locator("#assistantPrompt")).to_have_value(re.compile("apps, files and programs"))
        message = await page.locator("#assistantPrompt").input_value()
        code = lambda text: re.search(r"--code (\d{8})", text)[1]  # noqa: E731
        assert code(message) != code(narrow)
        # The bare details are there for a host that takes them as fields, such as Amplifier's Computers screen.
        await page.locator("#remoteDetails > summary").click()
        await expect(page.locator("#remoteCode")).to_have_text(code(message))
        await expect(page.locator("#remoteAddress")).to_contain_text("http")
        # An assistant on the other computer runs what the message says, under its own name.
        arguments = shlex.split(message.split("follow what it prints:\n\n")[1].split("\n\n")[0])
        port = urlsplit(page.url).port
        arguments = [f"http://127.0.0.1:{port}" if a.startswith("http") else a for a in arguments]
        arguments[arguments.index("YOUR NAME")] = "Codex CLI"
        assert await asyncio.to_thread(main, ["--state-dir", str(tmp_path / "elsewhere"), *arguments, "--json"]) == 0
        await page.locator("#closeAssistantDialog").click()
        row = page.locator("#links .link-row").filter(has_text=f"Codex CLI on {socket.gethostname()}")
        await expect(row).to_contain_text("Full access")


@pytest.mark.asyncio
async def test_connected_links_show_on_the_first_screen_with_when_each_was_last_used(tmp_path):
    async with dashboard(tmp_path) as (page, engine, _, _):
        claude = engine.store.create_link("Claude Desktop", mode="full-computer")
        engine.store.create_link("Idle helper", mode="browser-only")
        engine.store.create_link("Observer", mode="observe-only")
        engine._link_seen[claude["link_id"]] = time.time() - 60
        await page.reload()
        rows = page.locator("#links .link-row")
        await expect(rows.filter(has_text="Claude Desktop").locator("small")).to_contain_text("Full access · used ")
        await expect(rows.filter(has_text="Idle helper")).to_contain_text("Browser only · not used yet")
        await expect(rows.filter(has_text="Observer")).to_contain_text("Observe only · not used yet")
        await expect(rows.filter(has_text="Observer")).not_to_contain_text("Full access")
        # This computer's own connection, which the page uses, is not listed among the assistants.
        engine.store.create_link("This device", mode="full-computer")
        await page.reload()
        await expect(rows.filter(has_text="Claude Desktop")).to_have_count(1)
        await expect(rows.filter(has_text="This device")).to_have_count(0)
        await rows.filter(has_text="Idle helper").get_by_role("button", name="Disconnect Idle helper").click()
        await expect(rows.filter(has_text="Idle helper")).to_have_count(0)
        # What happened is said in the same card.
        await expect(page.locator("#assistantsNote")).to_have_text("Idle helper disconnected.")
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
        await expect(page.locator("#folderNote")).to_contain_text("Folder copied")
        assert await page.evaluate("navigator.clipboard.readText()") == "/state/extension"
        # Where it can, the person is told to keep their hands off, and the profile ends up connected under Edge's name.
        await button.click()
        await expect(row).to_contain_text("Setting up. Please leave the mouse and keyboard alone")
        await expect(page.locator("#profileSetup")).to_be_hidden()
        gate.set()
        await expect(row.locator("b")).to_have_text("Work", timeout=10000)
        await expect(row.locator("small")).to_have_text("Connected", timeout=10000)
        await expect(row.get_by_role("button")).to_have_count(0)
        await expect(page.locator("#edgeNote")).to_have_text("Work is connected.")
        assert asked == [{"profile_directory": "Profile 1"}] * 2


@pytest.mark.asyncio
async def test_a_connected_profile_shows_its_account_under_its_name(tmp_path, monkeypatch):
    profile = {"discovery_id": "d1", "label": "Work", "profile_directory": "Profile 1", "user_data_dir": "/edge",
               "status": "discovered", "connected": False}
    monkeypatch.setattr("amplifier_reach.browser_host.discover_profiles", lambda user_data_dir=None: [dict(profile)])
    async with dashboard(tmp_path) as (page, engine, _, _):
        broker = engine.browsers().extension
        broker.exchange({"profile_id": "companion-1", "connection_id": "c1", "label": "Edge profile", "account": "alex@example.com"})
        broker.associate("companion-1", profile)
        # Named as Edge names it, with the account as the detail.
        row = page.locator("#profileList .link-row").filter(has_text="Work")
        await expect(row.locator("b")).to_have_text("Work", timeout=10000)
        await expect(row.locator("small")).to_have_text("Connected · alex@example.com")
        # One that goes by its account does not say the account twice.
        broker.exchange({"profile_id": "companion-2", "connection_id": "c2", "label": "Edge profile", "account": "sam@example.com"})
        other = page.locator("#profileList .link-row").filter(has_text="sam@example.com")
        await expect(other.locator("b")).to_have_text("sam@example.com", timeout=10000)
        await expect(other.locator("small")).to_have_text("Connected")
        await expect(page.locator("#connectProfile")).to_have_text("Connect another Edge profile")


@pytest.mark.asyncio
async def test_the_steps_by_hand_fit_the_system_and_go_away_once_a_profile_connects(tmp_path, monkeypatch):
    monkeypatch.setattr("amplifier_reach.browser_host.discover_profiles", lambda user_data_dir=None: [])
    # Staging the companion registers it with the browsers of the account that runs the tests; a stand-in does not.
    monkeypatch.setattr("amplifier_reach.setup.setup_extension", lambda state_dir: {"extension_directory": "/state/extension"})
    async with dashboard(tmp_path, platform="Darwin") as (page, engine, _, _):
        await expect(page.locator("#connectProfile")).to_have_text("Connect an Edge profile")
        await page.locator("#connectProfile").click()
        await expect(page.locator("#profileSetup")).to_be_visible()
        await expect(page.locator("#profileSetup li")).to_have_count(3)
        # A Mac's folder window does not show how to type a folder; the step says the keys.
        await expect(page.locator("#folderStep")).to_contain_text("press ⌘⇧G, paste this folder")
        await expect(page.locator("#extensionFolder")).to_have_text("/state/extension")
        await expect(page.locator("#profileState")).to_have_text("Waiting for the profile to connect…")
        engine.browsers().extension.exchange({"profile_id": "companion-1", "connection_id": "c1", "label": "Edge profile", "account": "alex@example.com"})
        await expect(page.locator("#profileSetup")).to_be_hidden(timeout=10000)
        await expect(page.locator("#edgeNote")).to_have_text("Connected.")
        await expect(page.locator("#profileList .link-row")).to_have_count(1)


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
