"""Actual unpacked-extension behavior in an owned browser/profile, no user device."""

from pathlib import Path

import pytest
from amplifier_reach.browser import configure_browser_cache
from playwright.async_api import async_playwright


@pytest.fixture
async def extension_browser(tmp_path):
    configure_browser_cache()
    assets = Path(__file__).resolve().parents[2] / "common/amplifier_reach/extension"
    async with async_playwright() as pw:
        context = await pw.chromium.launch_persistent_context(
            str(tmp_path / "profile"),
            channel="chromium",
            headless=True,
            args=[f"--disable-extensions-except={assets}", f"--load-extension={assets}"],
        )
        try:
            worker = (
                context.service_workers[0]
                if context.service_workers
                else await context.wait_for_event("serviceworker")
            )

            driver = await context.new_page()
            await driver.goto("chrome-extension://" + worker.url.split("/")[2] + "/options.html")
            await driver.evaluate("globalThis.__REACH_EXTENSION_TEST__=true")

            async def call(command, target=None, args=None):
                return await driver.evaluate(
                    """async ({command,target,args}) => {
                    const m=await import(chrome.runtime.getURL('background.js'));
                    m.setConnection('fixture');
                    if(!globalThis.reachRecorderAttached){chrome.debugger.onEvent.addListener(m.recordEvent);globalThis.reachRecorderAttached=true;}
                    return m.execute({id:crypto.randomUUID(),connection_id:'fixture',command,target:target||{},args:args||{},expires_at:Date.now()/1000+30});
                }""",
                    {"command": command, "target": target, "args": args},
                )

            yield context, call
        finally:
            await context.close()


async def test_real_extension_observes_without_refresh_preserves_other_tab_and_rejects_stale_ref(
    extension_browser,
):
    context, call = extension_browser
    first = await context.new_page()
    second = await context.new_page()
    # A real origin is needed for extension host permissions; fulfill locally.
    await context.route(
        "https://fixture.test/**",
        lambda route: route.fulfill(
            body="<title>Preservation fixture</title><input id=name><button onclick=\"document.title='done'\">Save</button>",
            content_type="text/html",
        ),
    )
    await first.goto("https://fixture.test/one")
    await second.goto("https://fixture.test/two")
    await first.evaluate("window.unsaved='original'; document.querySelector('input').value='draft'")
    tabs = await call("tabs")
    target = next(t for t in tabs if t["url"].endswith("/one"))
    observation = await call("snapshot", target)
    assert observation["text"] == "Save"
    assert await first.evaluate("window.unsaved") == "original"
    field = next(e for e in observation["elements"] if e["tag"] == "input")
    args = {"ref": field["ref"], "text": "agent", "observed_activity": observation["observed_activity"]}
    await call("type", target, args)
    assert await first.locator("input").input_value() == "agent"
    assert await second.locator("input").input_value() == ""
    await call("snapshot", target)
    with pytest.raises(Exception, match="Element changed"):
        await call("type", target, args)
    state = await call("page_state", target)
    assert state["forms"] == []
    assert await first.evaluate("window.unsaved") == "original"
    # Metadata does not alter discardability or select the first tab.
    after = next(t for t in await call("tabs") if t["tab_id"] == target["tab_id"])
    assert after["auto_discardable"] == target["auto_discardable"]
    assert after["active"] == target["active"]


async def test_real_extension_lazy_cdp_mhtml_and_capture_preserve_document(extension_browser):
    context, call = extension_browser
    await context.route(
        "https://capture.test/**",
        lambda route: route.fulfill(
            body='<title>Capture fixture</title><h1>Retain this exact document</h1><script>window.volatile="present"</script>',
            content_type="text/html",
        ),
    )
    page = await context.new_page()
    await page.goto("https://capture.test/one")
    target = next(t for t in await call("tabs") if t["url"].startswith("https://capture.test"))
    mhtml = await call("mhtml", target)
    from email import policy
    from email.parser import BytesParser

    message = BytesParser(policy=policy.default).parsebytes(mhtml["data"].encode())
    assert any(
        "Retain this exact document" in part.get_content()
        for part in message.walk()
        if part.get_content_type() == "text/html"
    )
    screenshot = await call("screenshot", target)
    assert screenshot["base64"].startswith("iVBOR")
    assert screenshot["scroll_unchanged"]
    assert await page.evaluate("window.volatile") == "present"
    await call("detach", target)


async def test_real_extension_frames_and_network_have_explicit_provenance(extension_browser):
    context, call = extension_browser
    requests = []

    async def route(r):
        requests.append(r.request.url)
        if r.request.url.endswith("/api"):
            await r.fulfill(body="original-response", content_type="text/plain")
        elif r.request.url.endswith("/frame"):
            await r.fulfill(body="<input id=child><p>Frame content</p>", content_type="text/html")
        else:
            await r.fulfill(body='<h1>Main</h1><iframe src="/frame"></iframe>', content_type="text/html")

    await context.route("https://frames.test/**", route)
    page = await context.new_page()
    await page.goto("https://frames.test/main")
    await page.frame_locator("iframe").locator("input").wait_for()
    target = next(t for t in await call("tabs") if t["url"] == "https://frames.test/main")
    view = await call("snapshot", target, {"all_frames": True})
    child = next(e for e in view["elements"] if e["tag"] == "input")
    await call("type", target, {"ref": child["ref"], "text": "inside child"})
    assert await page.frame_locator("iframe").locator("input").input_value() == "inside child"
    recording = await call("investigation_start", target)
    assert recording["retrospective"] is False
    assert await page.evaluate("fetch('/api').then(r=>r.text())") == "original-response"
    network = await call("network", target)
    response = next(
        e
        for e in network["events"]
        if e["method"] == "Network.responseReceived" and e["params"]["response"]["url"].endswith("/api")
    )
    body = await call("response_body", target, {"request_id": response["params"]["requestId"]})
    assert body["body"] == "original-response"
    assert requests.count("https://frames.test/api") == 1
    await call("investigation_stop", target)
    await call("detach", target)
