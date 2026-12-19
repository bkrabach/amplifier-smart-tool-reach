import asyncio
import base64
import os
import threading
import time
import warnings

import pytest
import pytest_asyncio
from amplifier_reach.browser import BrowserError, BrowserManager
from amplifier_reach.state import try_lock, unlock


@pytest_asyncio.fixture
async def browser(tmp_path):
    manager = BrowserManager(tmp_path)
    try:
        yield manager
    finally:
        await manager.close()


async def page(browser, html):
    result = await browser.open()
    target = result["target"]
    await browser.action(target, "eval", {"expression": "html => document.body.innerHTML=html", "arg": html})
    return target


@pytest.mark.asyncio
async def test_observation_and_input_are_bound_to_selected_page(browser):
    first = await page(
        browser,
        '<label>Name<input id="name"></label><button onclick="document.title=\'clicked\'">Save</button>',
    )
    second = await page(browser, '<input id="name" value="other page">')
    observed = await browser.observe(first)
    if "screenshot_error" in observed:
        # A slow machine's first picture of a new browser can be late. The observation says so; ask once more.
        warnings.warn(f"The first picture of a new browser was late: {observed['screenshot_error']}", stacklevel=1)
        observed = await browser.observe(first)
    assert observed["screenshot"]["width"] == 1280
    assert base64.b64decode(observed["screenshot"]["base64"]).startswith(b"\x89PNG")
    ref = next(e["ref"] for e in observed["elements"] if e["tag"] == "input")
    await browser.action(first, "type", {"ref": ref, "text": "Amplifier Reach"})
    await browser.action(first, "keys", {"selector": "#name", "keys": "End"})
    await browser.action(first, "type", {"selector": "#name", "text": "!", "append": True})
    await browser.action(first, "click", {"selector": "button"})
    assert (await browser.observe(first, screenshot=False))["title"] == "clicked"
    assert (await browser.action(first, "eval", {"expression": "document.querySelector('#name').value"}))[
        "result"
    ] == "Amplifier Reach!"
    assert (await browser.action(second, "eval", {"expression": "document.querySelector('#name').value"}))[
        "result"
    ] == "other page"


@pytest.mark.asyncio
async def test_stale_refs_and_native_routes_are_not_retargeted(browser):
    target = await page(browser, "<button>Old</button>")
    ref = (await browser.observe(target, screenshot=False))["elements"][0]["ref"]
    await browser.action(target, "navigate", {"url": "about:blank#new-document"})
    with pytest.raises(BrowserError, match="earlier observation"):
        await browser.action(target, "click", {"ref": ref})
    with pytest.raises(BrowserError) as error:
        await browser.action(target, "keys", {"keys": "Control++", "route": "native"})
    assert error.value.code == "unsupported_route"
    await browser.close(target)
    with pytest.raises(BrowserError) as error:
        await browser.observe(target)
    assert error.value.code == "target_unavailable"


@pytest.mark.asyncio
async def test_frames_and_ambiguous_selector(browser):
    target = await page(
        browser, '<button>A</button><button>B</button><iframe srcdoc="<input id=child>"></iframe>'
    )
    with pytest.raises(BrowserError) as error:
        await browser.action(target, "click", {"selector": "button"})
    assert error.value.code == "ambiguous_element"
    frames = (await browser.action(target, "frames", {}))["result"]
    child = next(f for f in frames if not f["main"])
    await browser.action(target, "type", {"selector": "#child", "frame_id": child["id"], "text": "inside"})
    result = await browser.action(
        target, "eval", {"frame_id": child["id"], "expression": "document.querySelector('input').value"}
    )
    assert result["result"] == "inside"


@pytest.mark.asyncio
async def test_upload_and_download(browser, tmp_path):
    target = await page(
        browser, '<input type=file id=file><a download="hello.txt" href="data:text/plain,hello">download</a>'
    )
    upload = tmp_path / "input.txt"
    upload.write_text("upload me")
    await browser.action(target, "upload", {"selector": "#file", "paths": [str(upload)]})
    assert (
        await browser.action(target, "eval", {"expression": "document.querySelector('input').files[0].name"})
    )["result"] == "input.txt"
    # Input completion precedes the asynchronous download event, especially in
    # Edge. Wait for the actual transfer instead of assuming it is immediate.
    async with browser._resolve(target).page.expect_download():
        await browser.action(target, "click", {"selector": "a"})
    downloads = (await browser.action(target, "downloads", {}))["result"]
    assert len(downloads) == 1
    dest = tmp_path / "received.txt"
    await browser.action(target, "save_download", {"download_id": downloads[0]["id"], "path": str(dest)})
    assert dest.read_text() == "hello"


@pytest.mark.asyncio
async def test_new_tab_and_close_preserve_selected_page(browser):
    # Edge exposes its real edge://downloads-hub/ page after a download. Test
    # explicit tab creation in a fresh browser, without hiding browser-owned UI.
    target = await page(browser, "<h1>Original page</h1>")
    new_target = (await browser.action(target, "new_tab", {}))["result"]
    assert new_target["browser_id"] == target["browser_id"]
    tabs = (await browser.action(target, "tabs", {}))["result"]
    assert {tab["id"] for tab in tabs} == {target["id"], new_target["id"]}, tabs
    await browser.close(new_target)
    tabs = (await browser.action(target, "tabs", {}))["result"]
    assert [tab["id"] for tab in tabs] == [target["id"]], tabs


def browser_folders(state):
    folder = state / "browsers"
    return {entry.name for entry in folder.iterdir()} if folder.is_dir() else set()


@pytest.mark.asyncio
async def test_closing_the_last_page_ends_that_browser_and_removes_its_profile(browser, tmp_path):
    first = (await browser.open())["target"]
    second = (await browser.open())["target"]
    extra = (await browser.action(first, "new_tab", {}))["result"]
    assert browser_folders(tmp_path) == {first["browser_id"], second["browser_id"]}
    ended = []
    browser._browsers[first["browser_id"]].context.on("close", lambda *_: ended.append("first"))
    browser._browsers[second["browser_id"]].context.on("close", lambda *_: ended.append("second"))

    # A browser with a page left keeps running, with its profile.
    await browser.close(extra)
    assert (await browser.action(first, "eval", {"expression": "1 + 1"}))["result"] == 2
    assert browser_folders(tmp_path) == {first["browser_id"], second["browser_id"]} and not ended

    # Its last page takes the browser and the profile folder with it; the other browser is untouched.
    assert (await browser.close(first))["closed"] == first["id"]
    assert ended == ["first"]
    assert browser_folders(tmp_path) == {second["browser_id"]}
    assert [target["browser_id"] for target in browser.targets()] == [second["browser_id"]]
    with pytest.raises(BrowserError) as refused:
        await browser.action(first, "tabs", {})
    assert refused.value.code == "target_unavailable"
    assert (await browser.action(second, "eval", {"expression": "1 + 1"}))["result"] == 2

    # The page action that closes a tab does the same.
    await browser.action(second, "close_tab", {})
    assert ended == ["first", "second"]
    assert browser_folders(tmp_path) == set() and browser.targets() == []


@pytest.mark.asyncio
async def test_a_browser_whose_window_was_closed_outside_reach_is_ended_too(browser, tmp_path):
    target = (await browser.open())["target"]
    kept = (await browser.open())["target"]
    # A person closing the window, or a page closing itself, reaches Amplifier Reach only as the page's close event.
    await browser._pages[target["id"]].page.close()
    for _ in range(100):
        if browser_folders(tmp_path) == {kept["browser_id"]}:
            break
        await asyncio.sleep(0.1)
    assert browser_folders(tmp_path) == {kept["browser_id"]}
    assert [entry["id"] for entry in browser.targets()] == [kept["id"]]
    assert (await browser.action(kept, "eval", {"expression": "1 + 1"}))["result"] == 2


@pytest.mark.asyncio
async def test_stopping_removes_the_profiles_of_browsers_that_still_had_pages(tmp_path):
    manager = BrowserManager(tmp_path)
    try:
        await manager.open()
        await manager.open()
        assert len(browser_folders(tmp_path)) == 2
    finally:
        await manager.close()
    assert browser_folders(tmp_path) == set()


@pytest.mark.asyncio
async def test_folders_of_browsers_whose_process_ended_are_removed_at_the_next_start(browser, tmp_path):
    root = tmp_path / "browsers"

    def left_behind(name, marker=True, age=3600):
        (root / name / "profile").mkdir(parents=True)
        if marker:
            (root / name / "owner.lock").write_bytes(b"\0")
            os.utime(root / name / "owner.lock", (time.time() - age,) * 2)
        return root / name

    left_behind("abandoned")  # its owner is gone: nothing holds the lock
    left_behind("older-version", marker=False)  # no lock file: cannot tell, so it stays
    left_behind("just-made", age=0)  # its owner may not hold the lock yet
    running = left_behind("running-elsewhere")
    with open(running / "owner.lock", "r+b") as owner:
        assert try_lock(owner)
        try:
            target = (await browser.open())["target"]
            assert browser_folders(tmp_path) == {"older-version", "just-made", "running-elsewhere", target["browser_id"]}
            # While this browser runs, its own folder shows as held to anyone else who looks.
            with open(root / target["browser_id"] / "owner.lock", "r+b") as other:
                assert not try_lock(other)
        finally:
            unlock(owner)


@pytest.mark.asyncio
async def test_browser_state_roundtrip_and_console(browser):
    target = await browser.open()
    target = target["target"]
    await browser.action(
        target,
        "set_cookies",
        {"cookies": [{"name": "test", "value": "value", "domain": "example.test", "path": "/"}]},
    )
    assert (await browser.action(target, "cookies", {}))["result"][0]["value"] == "value"
    assert (await browser.action(target, "storage_state", {}))["result"]["cookies"]
    await browser.action(target, "eval", {"expression": "console.log('reach-ready')"})
    assert (await browser.action(target, "console", {}))["result"][-1]["text"] == "reach-ready"
    await browser.action(target, "clear_cookies", {})
    assert not (await browser.action(target, "cookies", {}))["result"]


@pytest.mark.asyncio
async def test_browser_console_captures_real_pageerror(browser):
    opened = await browser.open(url="data:text/html,<script>throw new Error('boom')</script>")
    target = opened["target"]
    response = await browser.action(target, "console", {})
    assert response["pageerror_captured"] is True
    assert response["errors_dropped"] == 0
    pageerrors = [entry for entry in response["result"] if entry["type"] == "pageerror"]
    assert pageerrors and any("boom" in entry["text"] for entry in pageerrors), response["result"]


def test_capabilities_do_not_require_model_configuration(tmp_path):
    caps = BrowserManager(tmp_path).capabilities()
    assert caps["available"]
    assert caps["native_keyboard"] is False
    assert "eval" in caps["actions"]


@pytest.mark.asyncio
async def test_observation_is_kept_when_its_picture_cannot_be_taken(browser, monkeypatch):
    target = await page(browser, "<button onclick=\"document.title='saved'\">Save</button>")

    async def late(record, **options):
        raise TimeoutError("Page.screenshot: Timeout 10000ms exceeded.")

    monkeypatch.setattr(browser, "_screenshot", late)
    observed = await browser.observe(target)
    assert "screenshot" not in observed and observed["screenshot_error"]["code"] == "screenshot_failed"
    assert "observe again" in observed["screenshot_error"]["message"] and "Save" in observed["text"]
    # What was read can be acted on, and an observation without a picture is unchanged.
    ref = next(e["ref"] for e in observed["elements"] if e["tag"] == "button")
    await browser.action(target, "click", {"ref": ref})
    assert (await browser.observe(target, screenshot=False))["title"] == "saved"

    # Any other failure of the picture is the observation's own failure, as before.
    async def closed(record, **options):
        raise RuntimeError("Target page, context or browser has been closed")

    monkeypatch.setattr(browser, "_screenshot", closed)
    with pytest.raises(RuntimeError, match="closed"):
        await browser.observe(target)


@pytest.mark.asyncio
async def test_trusted_external_input_yields_only_affected_page(browser):
    target = await page(browser, "<input><button onclick=\"document.title='saved'\">Save</button>")
    other = await page(browser, "<button>Other</button>")
    external = browser._resolve(target).page
    # A second actor's protocol events are trusted DOM events, unlike dispatchEvent.
    await external.locator("input").click()
    await external.keyboard.type("person typing")
    with pytest.raises(BrowserError) as error:
        await browser.action(target, "click", {"selector": "button", "wait_seconds": 0})
    assert error.value.code == "user_active"
    await browser.action(other, "click", {"selector": "button", "wait_seconds": 0})
    await browser.action(target, "click", {"selector": "button", "wait_seconds": 2})
    assert (await browser.observe(target, screenshot=False))["title"] == "saved"
    # Amplifier Reach's own input is excluded and does not create a new human pause.
    await browser.action(target, "type", {"selector": "input", "text": "agent", "wait_seconds": 0})


@pytest.mark.asyncio
async def test_own_wheel_scroll_is_not_taken_for_a_person(browser):
    target = await page(browser, "<div style=\"height:3000px\"><button onclick=\"document.title='saved'\">Save</button></div>")
    await browser.action(target, "scroll", {"origin": {"x": 150.5, "y": 200.5}, "delta_y": 120})
    # The browser confirms a wheel before the page has seen it; it is this tool's own all the same.
    await asyncio.sleep(0.3)
    # The page may still be gliding to its place: wait for the scrolling instead of reading it once.
    await browser._resolve(target).page.wait_for_function("scrollY >= 120")
    await browser.action(target, "click", {"selector": "button", "wait_seconds": 0})
    assert (await browser.observe(target, screenshot=False))["title"] == "saved"


@pytest.mark.asyncio
async def test_own_wheel_that_reaches_a_busy_page_late_is_still_its_own(browser):
    target = await page(
        browser, "<div style='height:5000px'>tall</div><button onclick=\"document.title='saved'\">Save</button>"
    )
    owned = browser._resolve(target).page
    observed = await browser.observe(target, screenshot=False)
    ref = next(e["ref"] for e in observed["elements"] if e["tag"] == "button")
    # The page becomes busy for longer than the scroll waits, just before the wheel is sent.
    await owned.evaluate(
        """() => { const timer = setInterval(() => { if (globalThis.__reachActivity?.wheel) {
             clearInterval(timer); const end = Date.now() + 1800; while (Date.now() < end); } }, 1); }"""
    )
    await browser.action(target, "scroll", {"origin": {"x": 150, "y": 200}, "delta_y": 120})
    await owned.wait_for_function("scrollY >= 120")
    await asyncio.sleep(0.3)
    # The wheel arrived after the action ended. It is not a person's: the earlier reference still holds.
    await browser.action(target, "click", {"ref": ref, "wait_seconds": 0})
    assert (await browser.observe(target, screenshot=False))["title"] == "saved"
    # A wheel that follows is a person's, as before.
    await owned.mouse.wheel(0, 120)
    await asyncio.sleep(0.3)
    with pytest.raises(BrowserError) as error:
        await browser.action(target, "click", {"selector": "button", "wait_seconds": 0})
    assert error.value.code == "user_active"


@pytest.mark.asyncio
async def test_wheel_scroll_ends_when_the_page_never_reports_its_wheel(browser):
    frame = (
        "<iframe style='position:fixed;left:0;top:0;width:600px;height:400px' "
        "srcdoc=\"<div style='height:5000px'>tall</div>\"></iframe>"
    )
    target = await page(browser, frame)
    owned = browser._resolve(target).page
    await owned.frame_locator("iframe").locator("div").wait_for()
    # The wheel goes to the frame, and this page has replaced the timer the wait would fall back on.
    await owned.evaluate("() => { window.setTimeout = () => 0; }")
    started = time.monotonic()
    # Limited here as well, so that a wait without an end fails this test and does not hang the run.
    await asyncio.wait_for(browser.action(target, "scroll", {"origin": {"x": 150, "y": 200}, "delta_y": 120}), 20)
    assert time.monotonic() - started < 3
    await owned.frames[1].wait_for_function("scrollY >= 120")


@pytest.mark.asyncio
async def test_wheel_scroll_is_delivered_when_the_page_leaves_during_the_wait(browser):
    target = await page(browser, "<p>start</p>")
    owned = browser._resolve(target).page
    frame = (
        "<iframe style='position:fixed;left:0;top:0;width:600px;height:400px' "
        "srcdoc=\"<div style='height:5000px'>tall</div>\"></iframe>"
    )

    async def fulfil(route):
        leaving = "leaving" in route.request.url
        script = "<script>window.leave=()=>setTimeout(()=>{location.href='https://nav.test/arrived'},250)</script>"
        await route.fulfill(
            body=f"<title>{'leaving' if leaving else 'arrived'}</title>{frame + script if leaving else '<p>arrived</p>'}",
            content_type="text/html",
        )

    await owned.context.route("https://nav.test/**", fulfil)
    for _ in range(2):
        await browser.action(target, "navigate", {"url": "https://nav.test/leaving"})
        await owned.frame_locator("iframe").locator("div").wait_for()
        # The wheel goes to the frame, so this page waits for one that never comes, and leaves meanwhile.
        await owned.evaluate("leave()")
        await browser.action(target, "scroll", {"origin": {"x": 150, "y": 200}, "delta_y": 120})
        await owned.wait_for_url("https://nav.test/arrived")


@pytest.mark.asyncio
async def test_browser_viewer_coordinates_and_focused_text_work_on_selected_page(browser):
    first = await page(
        browser,
        '<input id="name" style="position:absolute;left:40px;top:40px;width:200px;height:40px">'
        '<button style="position:absolute;left:40px;top:100px;width:100px;height:40px" '
        "onmouseenter=\"document.title='hovered'\" onclick=\"document.title='saved'\">Save</button>",
    )
    second = await page(browser, '<input id="name" value="untouched">')
    await browser.observe(first)
    clicked = await browser.action(first, "click", {"x": 70, "y": 60})
    assert clicked["result"]["coordinate_space"] == "CSS viewport pixels"
    await browser.action(first, "type", {"text": "Amplifier Reach viewer"})
    await browser.action(first, "hover", {"x": 70, "y": 120})
    assert await browser._resolve(first).page.title() == "hovered"
    await browser.action(first, "click", {"x": 70, "y": 120})
    assert await browser._resolve(first).page.title() == "saved"
    assert await browser._resolve(first).page.locator("input").input_value() == "Amplifier Reach viewer"
    assert await browser._resolve(second).page.locator("input").input_value() == "untouched"


@pytest.mark.asyncio
async def test_activity_moving_a_button_returns_fresh_observation_without_old_coordinate_click(browser):
    target = await page(
        browser,
        "<style>button{position:absolute;top:20px;width:120px;height:40px}"
        "#wanted{left:20px}#other{left:200px}input{position:absolute;top:100px}</style>"
        "<button id=wanted onclick=\"document.title='wanted'\">Wanted</button>"
        "<button id=other onclick=\"document.title='other'\">Other</button><input>",
    )
    external = browser._resolve(target).page
    await browser.observe(target)
    await external.locator("input").click()
    waiting = asyncio.create_task(browser.action(target, "click", {"x": 60, "y": 40, "wait_seconds": 2}))
    await asyncio.sleep(0.05)
    await external.evaluate(
        "() => {document.querySelector('#wanted').style.left='200px';"
        "document.querySelector('#other').style.left='20px'}"
    )
    result = await waiting
    assert result["status"] == "not_started" and result["code"] == "reobserve_required"
    assert result["effect"] == "none" and result["observation"]["screenshot"]["base64"]
    assert await external.title() not in {"wanted", "other"}
    # Replan from the returned observation, without asking a person or restarting.
    wanted = next(e for e in result["observation"]["elements"] if e["text"] == "Wanted")
    bounds = wanted["bounds"]
    result = await browser.action(
        target, "click", {"x": bounds["x"] + bounds["width"] / 2, "y": bounds["y"] + bounds["height"] / 2}
    )
    assert result["status"] == "completed" and await external.title() == "wanted"


@pytest.mark.asyncio
async def test_changed_focus_does_not_receive_stale_keys_or_text(browser):
    target = await page(browser, '<input id=wanted value="wanted"><input id=other value="other">')
    external = browser._resolve(target).page
    for action, params in [("keys", {"keys": "Backspace"}), ("type", {"text": "stale"})]:
        await external.locator("#wanted").focus()
        await browser.observe(target, screenshot=False)
        await external.locator("#other").click()
        result = await browser.action(target, action, params)
        assert result["status"] == "not_started" and result["code"] == "reobserve_required"
        assert result["observation"]["focus"]["id"] == "other"
        assert await external.locator("#wanted").input_value() == "wanted"
        assert await external.locator("#other").input_value() == "other"
    # A fresh explicit selector keeps its meaning after activity and does not need a pause/approval loop.
    result = await browser.action(target, "type", {"selector": "#wanted", "text": "replanned"})
    assert result["status"] == "completed"
    assert await external.locator("#wanted").input_value() == "replanned"
    assert await external.locator("#other").input_value() == "other"


@pytest.mark.asyncio
async def test_activity_invalidates_element_ref_with_a_fresh_replanning_observation(browser):
    target = await page(browser, "<input><button onclick=\"document.title='clicked'\">Go</button>")
    observed = await browser.observe(target, screenshot=False)
    ref = next(e["ref"] for e in observed["elements"] if e["tag"] == "button")
    await browser._resolve(target).page.locator("input").click()
    result = await browser.action(target, "click", {"ref": ref})
    assert result["code"] == "reobserve_required"
    assert all(e["ref"] != ref for e in result["observation"]["elements"])
    assert await browser._resolve(target).page.title() != "clicked"


@pytest.mark.asyncio
async def test_stop_during_idle_wait_prevents_delayed_dispatch(browser):
    target = await page(browser, "<input><button onclick=\"document.title='clicked'\">Go</button>")
    event = threading.Event()
    browser.set_cancel_event(event)
    await browser._resolve(target).page.locator("input").click()
    pending = asyncio.create_task(browser.action(target, "click", {"selector": "button", "wait_seconds": 3}))
    await asyncio.sleep(0.05)
    event.set()
    with pytest.raises(BrowserError) as error:
        await pending
    assert error.value.code == "cancelled"
    assert await browser._resolve(target).page.title() != "clicked"


@pytest.mark.asyncio
async def test_scoped_stop_leaves_an_independent_page_available(browser):
    first = await page(browser, "<button>First</button>")
    second = await page(browser, "<button>Second</button>")

    def stopped(target):
        if target["id"] == first["id"]:
            raise BrowserError("stopped", "Selected page stopped")

    browser.set_stop_checker(stopped)
    with pytest.raises(BrowserError) as error:
        await browser.action(first, "click", {"selector": "button"})
    assert error.value.code == "stopped"
    await browser.action(second, "click", {"selector": "button"})
    assert (await browser.observe(first, screenshot=False))["text"] == "First"
