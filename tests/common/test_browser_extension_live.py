"""Actual unpacked-extension behavior in an owned browser/profile, no user device."""

import json
import time
from pathlib import Path

import pytest
from amplifier_reach.browser import configure_browser_cache
from playwright.async_api import async_playwright


@pytest.fixture
async def extension_browser(tmp_path):
    configure_browser_cache()
    assets = Path(__file__).resolve().parents[2] / "common/amplifier_reach/extension"
    # A second, unrelated extension that puts its own frame into one fixture origin,
    # as a password manager does with its inline menu.
    other = tmp_path / "other-extension"
    other.mkdir()
    (other / "manifest.json").write_text(
        json.dumps(
            {
                "manifest_version": 3,
                "name": "Frame fixture",
                "version": "1",
                "content_scripts": [{"matches": ["https://blocked.test/*"], "js": ["inject.js"]}],
                "web_accessible_resources": [{"resources": ["frame.html"], "matches": ["<all_urls>"]}],
            }
        )
    )
    (other / "inject.js").write_text(
        "const f=document.createElement('iframe');f.src=chrome.runtime.getURL('frame.html');document.documentElement.append(f);"
    )
    (other / "frame.html").write_text("<p>Another extension</p>")
    async with async_playwright() as pw:
        context = await pw.chromium.launch_persistent_context(
            str(tmp_path / "profile"),
            channel="chromium",
            headless=True,
            ignore_default_args=["--disable-extensions"],
            args=[f"--disable-extensions-except={assets},{other}", f"--load-extension={assets},{other}"],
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
    assert target["debugger_attached"] is False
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
    assert after["debugger_attached"] is False


async def test_real_extension_groups_a_tab_in_its_own_window(extension_browser):
    context, call = extension_browser
    await context.route(
        "https://group.test/**",
        lambda route: route.fulfill(body="<title>Group fixture</title>", content_type="text/html"),
    )
    # The fixture's own page is in the browser's current window; this tab is not.
    async with context.expect_page() as opened:
        window = await call("window_create", args={"url": "https://group.test/other"})
    await (await opened.value).wait_for_url("https://group.test/**")
    tab = next(t for t in await call("tabs") if t["url"].startswith("https://group.test"))
    assert tab["window_id"] == window["id"]
    group = await call("tab_group", tab)
    after = next(t for t in await call("tabs") if t["tab_id"] == tab["tab_id"])
    assert after["group_id"] == group["group_id"]
    assert after["window_id"] == window["id"]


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
    import base64
    import struct

    await page.evaluate("document.body.style.minHeight='1800px';scrollTo(0,100)")
    crop = await call("screenshot", target, {"clip": {"x": 20, "y": 160, "width": 100, "height": 70}})
    assert struct.unpack(">II", base64.b64decode(crop["base64"])[16:24]) == (100, 70)
    assert crop["geometry"]["target_rect"] == {"x": 20, "y": 60, "width": 100, "height": 70}
    full = await call("screenshot", target, {"full_page": True})
    assert full["geometry"]["target_rect"]["y"] == -100
    assert full["geometry"]["target_rect"]["height"] >= 1800
    assert full["scroll_unchanged"] is True
    assert next(t for t in await call("tabs") if t["tab_id"] == target["tab_id"])["debugger_attached"] is True
    await call("detach", target)
    assert (
        next(t for t in await call("tabs") if t["tab_id"] == target["tab_id"])["debugger_attached"] is False
    )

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


@pytest.mark.parametrize("reload_extension", [False, True])
async def test_real_extension_native_host_broker_roundtrip_and_reconnect(
    tmp_path, monkeypatch, reload_extension
):
    import asyncio
    import base64
    import json
    import os
    import sys
    import threading

    from amplifier_reach.browser_host import configure
    from amplifier_reach.engine import Engine
    from amplifier_reach.server import make_server

    if sys.platform != "linux":
        pytest.skip("Owned Linux profile registration; installed Edge follows in platform qualification")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    engine = Engine(tmp_path / "state", idle_seconds=0)
    server = make_server(engine, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    profile = tmp_path / "profile"
    setup = configure(
        engine.store.path, f"http://127.0.0.1:{server.server_port}", sys.executable, user_data_dir=profile
    )
    assets = setup["extension_directory"]
    configure_browser_cache()
    try:
        async with async_playwright() as pw:
            context = await pw.chromium.launch_persistent_context(
                str(profile),
                channel="chromium",
                headless=True,
                ignore_default_args=["--disable-extensions"],
                env=dict(os.environ),
                args=[f"--disable-extensions-except={assets}", f"--load-extension={assets}"],
            )
            try:
                await context.route(
                    "https://wire.test/**",
                    lambda route: route.fulfill(
                        body="<title>Native host fixture</title><input id=draft><p>Exact retained text</p>",
                        content_type="text/html",
                    ),
                )
                page = await context.new_page()
                await page.goto("https://wire.test/original")
                await page.evaluate("window.volatile='keep';document.querySelector('input').value='unsaved'")
                broker = engine.browsers().extension
                for _ in range(100):
                    targets = [t for t in broker.targets() if t.get("url") == page.url]
                    if targets:
                        break
                    await asyncio.sleep(0.1)
                assert targets, "The actual extension native host did not connect to the helper"
                target = targets[0]
                # The identity the real companion made for itself stands in this real profile's
                # extension storage, which is how the helper learns which profile a companion is in.
                from amplifier_reach.browser_host import profile_holding

                place = {"user_data_dir": str(profile), "profile_directory": "Default"}
                for _ in range(50):
                    if profile_holding(target["profile_id"], [place]):
                        break
                    await asyncio.sleep(0.1)
                assert profile_holding(target["profile_id"], [place]) == place
                assert profile_holding(target["profile_id"], [{**place, "profile_directory": "Profile 9"}]) is None
                # The browser was asked for the profile's account; this profile is signed in to none.
                connected = next(row for row in broker.profiles() if row.get("profile_id") == target["profile_id"])
                assert connected["account"] == "" and connected["name"] == "Edge profile"
                observed = await asyncio.to_thread(
                    engine.call,
                    "browser.observe",
                    {"target": target, "screenshot": False},
                    access_mode="browser-only",
                )
                assert observed["text"] == "Exact retained text"
                target = observed["target"]

                async def action(name, params=None):
                    receipt = await asyncio.to_thread(
                        engine.call,
                        "browser.action",
                        {"target": target, "action": name, "params": params or {}, "work": observed["work"]},
                        access_mode="browser-only",
                    )
                    return receipt["result"]

                field = next(e for e in observed["elements"] if e["tag"] == "input")
                result = await action("type", {"ref": field["ref"], "text": "changed only here"})
                assert result["status"] == "completed", result
                assert await page.locator("input").input_value() == "changed only here"
                retained = await action("retain_snapshot")
                assert retained["result"]["retained"] is True
                saved = broker.retained(target["profile_id"])
                assert any(e["kind"] == "snapshot" for e in saved["events"])
                archived = await action("archive", {"depth": 1, "tab_ids": [target["tab_id"]]})
                archive_id = archived["result"]["archive_id"]
                artifact = await action(
                    "archive_read", {"archive_id": archive_id, "path": str(target["tab_id"]) + "/read.json"}
                )
                assert "Exact retained text" in base64.b64decode(artifact["result"]["base64"]).decode()
                if not reload_extension:
                    assert await page.evaluate("window.volatile") == "keep"
                    return
                old_connection = target["connection_id"]
                await action("extension_reload")
                for _ in range(150):
                    current = [
                        t
                        for t in broker.targets()
                        if t.get("url") == page.url and t["connection_id"] != old_connection
                    ]
                    if current:
                        break
                    await asyncio.sleep(0.1)
                if not current:
                    status_page = await context.new_page()
                    try:
                        await status_page.goto(
                            "chrome-extension://" + setup["extension_id"] + "/options.html"
                        )
                        status = await status_page.evaluate("chrome.runtime.sendMessage({type:'status'})")
                    except Exception as error:
                        status = str(error)
                    preferences = (
                        json.loads((profile / "Default/Preferences").read_text())
                        .get("extensions", {})
                        .get("settings", {})
                        .get(setup["extension_id"], {})
                    )
                    if preferences.get("disable_reasons") == [1 << 24] and not context.service_workers:
                        # Chromium's DISABLE_UNSUPPORTED_DEVELOPER_EXTENSION. A
                        # command-line load is not a persistent UI sideload.
                        # The separate parameter above proves native messaging;
                        # actual Edge Load unpacked/reload is a platform check.
                        pytest.xfail(
                            "Command-line loaded Chromium extension lacks persistent developer-mode installation; actual UI sideload reload requires platform qualification"
                        )
                    raise AssertionError(
                        {
                            "message": "Extension reload did not establish a fresh native connection",
                            "status": status,
                            "profiles": broker.profiles(),
                            "workers": [w.url for w in context.service_workers],
                            "extension_preferences": json.loads((profile / "Default/Preferences").read_text())
                            .get("extensions", {})
                            .get("settings", {})
                            .get(setup["extension_id"]),
                        }
                    )
                assert await page.evaluate("window.volatile") == "keep"
                assert await page.locator("input").input_value() == "changed only here"
                assert current[0]["document_id"] == target["document_id"]
                assert broker.retained(target["profile_id"])["events"]
            finally:
                await context.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        engine.close()


async def test_extension_protocol_input_matches_only_own_events_and_releases_on_other_input(
    extension_browser,
):
    context, call = extension_browser
    await context.route(
        "https://presence.test/**",
        lambda route: route.fulfill(
            body='<title>Presence fixture</title><input id=text><div id=pad style="margin:30px;width:500px;height:200px;background:skyblue">Pad</div><script>window.events=[];for(const kind of ["pointerdown","pointerup"])addEventListener(kind,e=>events.push({type:e.type,buttons:e.buttons}));</script>',
            content_type="text/html",
        ),
    )
    page = await context.new_page()
    await page.goto("https://presence.test/one")
    target = next(t for t in await call("tabs") if t["url"] == page.url)
    await call("type", target, {"selector": "#text", "text": "protocol text", "trusted": True})
    assert await page.locator("input").input_value() == "protocol text"
    driver = next(p for p in context.pages if p.url.startswith("chrome-extension://"))
    await driver.evaluate("""() => {
      const original=chrome.debugger.sendCommand.bind(chrome.debugger);
      let injected=false;
      chrome.debugger.sendCommand=async(target,method,args)=>{
        const result=await original(target,method,args);
        if(!injected&&method==='Input.dispatchMouseEvent'&&args.type==='mousePressed'){
          injected=true;
          await original(target,'Input.dispatchKeyEvent',{type:'keyDown',key:'x',text:'x'});
          await original(target,'Input.dispatchKeyEvent',{type:'keyUp',key:'x'});
        }
        return result;
      };
    }""")
    with pytest.raises(Exception, match="Human input overlapped"):
        await call(
            "drag", target, {"path": [{"x": 100, "y": 100}, {"x": 120, "y": 120}, {"x": 140, "y": 140}]}
        )
    events = await page.evaluate("events")
    assert any(e["type"] == "pointerdown" for e in events)
    assert events[-1] == {"type": "pointerup", "buttons": 0}
    # The second controller sent real trusted protocol events. This is a
    # deterministic overlap regression, not a claimed physical-human test.


async def test_real_extension_protocol_pointer_matches_its_own_events_at_fractional_coordinates(
    extension_browser,
):
    context, call = extension_browser
    await context.route(
        "https://fraction.test/**",
        lambda route: route.fulfill(
            body='<title>Fraction fixture</title><body style="height:3000px">'
            '<textarea id=field style="position:absolute;left:100.3px;top:120.7px;width:201px;height:51px"></textarea>',
            content_type="text/html",
        ),
    )
    page = await context.new_page()
    await page.goto("https://fraction.test/one")
    target = next(t for t in await call("tabs") if t["url"] == page.url)
    # The browser reports these positions back as 32-bit floats, a few millionths away.
    await call("click", target, {"selector": "#field", "trusted": True})
    assert await page.evaluate("document.activeElement.id") == "field"
    await call("click", target, {"x": 333.3333333333333, "y": 251.5})
    assert await page.evaluate("document.activeElement.id") != "field"
    await call("scroll", target, {"origin": {"x": 100.3, "y": 120.7}, "delta_y": 120})
    await page.wait_for_function("scrollY > 0")


async def test_real_extension_own_wheel_is_not_taken_for_a_person(extension_browser):
    context, call = extension_browser
    await context.route(
        "https://wheel.test/**",
        lambda route: route.fulfill(
            body='<title>Wheel fixture</title><body style="height:3000px"><p>Tall page</p>', content_type="text/html"
        ),
    )
    page = await context.new_page()
    await page.goto("https://wheel.test/one")
    target = next(t for t in await call("tabs") if t["url"] == page.url)
    # The browser confirms a wheel before the page has seen it, and reports its position in whole pixels.
    for origin in ({"x": 150, "y": 200}, {"x": 100.3, "y": 120.7}):
        before = (await call("snapshot", target))["observed_activity"]
        await call("scroll", target, {"origin": origin, "delta_y": 120})
        # The next input follows at once and is not refused as overlapped by a person.
        await call("hover", target, {"x": 400, "y": 300})
        await page.wait_for_timeout(300)
        assert (await call("snapshot", target))["observed_activity"] == before
    # The page may still be gliding to its place: wait for the scrolling instead of reading it once.
    await page.wait_for_function("scrollY >= 240")


async def test_real_extension_own_wheel_is_its_own_under_page_zoom(extension_browser):
    context, call = extension_browser
    await context.route(
        "https://wheel.test/**",
        lambda route: route.fulfill(
            body='<title>Wheel fixture</title><body style="height:3000px"><p>Tall page</p>', content_type="text/html"
        ),
    )
    page = await context.new_page()
    await page.goto("https://wheel.test/zoomed")
    target = next(t for t in await call("tabs") if t["url"] == page.url)
    options = next(p for p in context.pages if p.url.endswith("/options.html"))
    await options.evaluate("([tab, factor]) => chrome.tabs.setZoom(tab, factor)", [target["tab_id"], 1.1])
    await page.wait_for_function("devicePixelRatio > 1.05")
    # At 110% the browser reports this wheel one pixel short of the requested position.
    for origin in ({"x": 13, "y": 91}, {"x": 19, "y": 133}):
        before = (await call("snapshot", target))["observed_activity"]
        await call("scroll", target, {"origin": origin, "delta_y": 120})
        await call("hover", target, {"x": 300, "y": 200})
        await page.wait_for_timeout(300)
        assert (await call("snapshot", target))["observed_activity"] == before
    await page.wait_for_function("scrollY > 0")


async def test_real_extension_scroll_that_makes_the_page_navigate_is_delivered(extension_browser):
    context, call = extension_browser

    async def fulfil(route):
        leaving = "leaving" in route.request.url
        script = "<script>addEventListener('wheel',()=>{location.href='https://wheel.test/arrived'},{passive:true})</script>"
        await route.fulfill(
            body=f'<title>{"leaving" if leaving else "arrived"}</title><body style="height:3000px">x{script if leaving else ""}',
            content_type="text/html",
        )

    await context.route("https://wheel.test/**", fulfil)
    page = await context.new_page()
    for _ in range(3):
        await page.goto("https://wheel.test/leaving")
        target = next(t for t in await call("tabs") if t["url"] == page.url)
        # The wheel arrives and the page leaves: there is no document left to confirm it, and that is no failure.
        assert (await call("scroll", target, {"origin": {"x": 150, "y": 200}, "delta_y": 120}))["delivery"] == "cdp"
        await page.wait_for_url("https://wheel.test/arrived")


async def test_real_extension_drag_longer_than_two_seconds_still_owns_its_release(extension_browser):
    context, call = extension_browser
    # Each move keeps the page busy, so the release arrives well after the press.
    await context.route(
        "https://slowdrag.test/**",
        lambda route: route.fulfill(
            body='<title>Slow drag fixture</title><body style="margin:0;height:600px"><script>'
            "window.seen={down:0,up:0,move:0};"
            "addEventListener('pointerdown',()=>seen.down++);addEventListener('pointerup',()=>seen.up++);"
            "addEventListener('pointermove',()=>{seen.move++;const end=performance.now()+45;while(performance.now()<end);})"
            "</script>",
            content_type="text/html",
        ),
    )
    page = await context.new_page()
    await page.goto("https://slowdrag.test/one")
    target = next(t for t in await call("tabs") if t["url"] == page.url)
    path = [{"x": 40 + index * 8, "y": 100} for index in range(60)]
    started = time.monotonic()
    await call("drag", target, {"path": path})
    assert time.monotonic() - started > 2
    assert await page.evaluate("seen") == {"down": 1, "up": 1, "move": 60}


async def test_real_extension_names_a_debugger_refusal_caused_by_another_extensions_frame(extension_browser):
    context, call = extension_browser
    await context.route(
        "https://blocked.test/**",
        lambda route: route.fulfill(
            body="<title>Blocked fixture</title><button id=go onclick=\"document.title='clicked'\">Go</button>",
            content_type="text/html",
        ),
    )
    page = await context.new_page()
    await page.goto("https://blocked.test/one")
    await page.wait_for_function("document.querySelector('iframe')")
    target = next(t for t in await call("tabs") if t["url"] == page.url)
    with pytest.raises(Exception, match="Another extension placed its own frame"):
        await call("mhtml", target)
    # Injected-script actions need no debugger and keep working on that page.
    assert "Go" in (await call("read", target))["text"]
    await call("click", target, {"selector": "#go"})
    assert await page.title() == "clicked"


async def test_real_extension_type_preserves_dom_enforces_editability_and_eval_maps_script(extension_browser):
    context, call = extension_browser
    await context.route(
        "https://form.test/**",
        lambda route: route.fulfill(
            body="""
            <title>Form fixture</title>
            <form onsubmit="event.preventDefault(); document.title='submitted:' + document.getElementById('full-name').value">
              <input id="full-name" type="text" placeholder="Full name">
              <textarea id="bio"></textarea>
              <div id="rich" contenteditable="true">seed</div>
              <input id="check" type="checkbox">
              <input id="file" type="file">
              <input id="num-in" type="number" value="10">
              <input id="date-in" type="date" value="2025-01-01">
              <input id="dt-in" type="datetime-local" value="2025-01-01T00:00">
              <input id="disabled-in" type="text" disabled value="keep-disabled">
              <input id="readonly-in" type="text" readonly value="keep-readonly">
              <fieldset disabled><input id="fs-in" type="text" value="keep-fs"></fieldset>
              <input id="redirect-a" type="text" onfocus="setTimeout(() => document.getElementById('redirect-b').focus(), 0)">
              <input id="redirect-b" type="text">
              <input id="mut-focus" type="text" onfocus="document.title='mutated'; this.readOnly=true">
              <div id="plain">Plain text</div>
              <div id="shadow-host"></div>
              <button id="continue" type="submit">Continue</button>
            </form>
            <script>
              const host = document.getElementById('shadow-host');
              const root = host.attachShadow({ mode: 'open' });
              const inner = document.createElement('input');
              inner.id = 'shadow-input';
              root.appendChild(inner);
            </script>
            """,
            content_type="text/html",
        ),
    )
    page = await context.new_page()
    await page.goto("https://form.test/join")
    tab = next(t for t in await call("tabs") if t["url"] == page.url)

    # 1. Snapshot, then valid-text type with no ref/selector and nothing focused must NOT wipe document.body.
    snap1 = await call("snapshot", tab)
    target = {**tab, "document_id": snap1["document_id"]}
    assert snap1["total"] >= 5
    with pytest.raises(Exception, match="no editable focused element"):
        await call("type", target, {"text": "x"})
    with pytest.raises(Exception, match="string text"):
        await call("type", target, {})
    assert await page.locator("#full-name").count() == 1
    assert await page.locator("#continue").count() == 1

    # Even with body contenteditable, implicit-focus type must not wipe document.body.
    await page.evaluate("document.body.contentEditable = 'true'; document.body.focus()")
    with pytest.raises(Exception, match="no editable focused element"):
        await call("type", target, {"text": "wipe"})
    await page.evaluate("document.body.contentEditable = 'inherit'")
    assert await page.locator("#full-name").count() == 1

    # 2. Successful snapshot -> type by ref -> snapshot -> click by fresh ref.
    snap2 = await call("snapshot", tab)
    assert snap2["total"] == snap1["total"]
    assert "Continue" in snap2["text"]
    name_el = next(e for e in snap2["elements"] if e["tag"] == "input" and e["text"] == "Full name")
    await call("type", target, {"ref": name_el["ref"], "text": "Charlie"})
    assert await page.locator("#full-name").input_value() == "Charlie"
    # Append and empty-string clear both work.
    await call("type", target, {"ref": name_el["ref"], "text": " K", "append": True})
    assert await page.locator("#full-name").input_value() == "Charlie K"
    await call("type", target, {"ref": name_el["ref"], "text": ""})
    assert await page.locator("#full-name").input_value() == ""
    await call("type", target, {"ref": name_el["ref"], "text": "Charlie"})

    snap3 = await call("snapshot", tab)
    btn_el = next(e for e in snap3["elements"] if e["tag"] == "button" and "Continue" in e["text"])
    await call("click", target, {"ref": btn_el["ref"]})
    assert await page.title() == "submitted:Charlie"

    # 3. Textarea, contenteditable (with append), focused input, and shadow-DOM focused input.
    await call("type", target, {"selector": "#bio", "text": "hello"})
    assert await page.locator("#bio").input_value() == "hello"
    await call("type", target, {"selector": "#rich", "text": " more", "append": True})
    assert await page.locator("#rich").text_content() == "seed more"
    await page.evaluate("document.getElementById('full-name').focus()")
    await call("type", target, {"text": "Focused"})
    assert await page.locator("#full-name").input_value() == "Focused"
    await page.evaluate("document.getElementById('shadow-host').shadowRoot.getElementById('shadow-input').focus()")
    await call("type", target, {"text": "ShadowVal"})
    assert await page.evaluate("document.getElementById('shadow-host').shadowRoot.getElementById('shadow-input').value") == "ShadowVal"

    # 4. Non-editable, non-text, disabled, readonly, and disabled-fieldset inputs are rejected.
    for selector in ("#check", "#file", "#disabled-in", "#readonly-in", "#fs-in", "#plain", "#continue"):
        with pytest.raises(Exception, match="not editable|disabled or read-only"):
            await call("type", target, {"selector": selector, "text": "nope"})
    assert await page.locator("#plain").text_content() == "Plain text"
    assert await page.locator("#disabled-in").input_value() == "keep-disabled"
    assert await page.locator("#readonly-in").input_value() == "keep-readonly"
    assert await page.locator("#fs-in").input_value() == "keep-fs"

    # Constrained number, date, and datetime-local inputs accept valid (including browser-normalized) values
    # and reject invalid values without touching the control or its dirty-value flag.
    with pytest.raises(Exception, match="not valid for input type"):
        await call("type", target, {"selector": "#num-in", "text": "abc"})
    assert await page.locator("#num-in").input_value() == "10"
    # Verify dirty-value flag was NOT set on rejection: changing defaultValue still updates displayed value.
    assert await page.evaluate("(() => { const e = document.getElementById('num-in'); e.defaultValue = '11'; return e.value; })()") == "11"
    await call("type", target, {"selector": "#num-in", "text": "42"})
    assert await page.locator("#num-in").input_value() == "42"
    await call("type", target, {"selector": "#num-in", "text": "7", "trusted": True})
    assert "7" in await page.locator("#num-in").input_value()

    await call("type", target, {"selector": "#date-in", "text": "2026-02-03"})
    assert await page.locator("#date-in").input_value() == "2026-02-03"
    with pytest.raises(Exception, match="not valid for input type"):
        await call("type", target, {"selector": "#date-in", "text": "nope"})
    assert await page.locator("#date-in").input_value() == "2026-02-03"
    with pytest.raises(Exception, match="without trusted"):
        await call("type", target, {"selector": "#date-in", "text": "2026-02-04", "trusted": True})
    assert await page.locator("#date-in").input_value() == "2026-02-03"

    # Normalized datetime-local value with :00 seconds is accepted.
    await call("type", target, {"selector": "#dt-in", "text": "2026-02-03T04:05:00"})
    assert await page.locator("#dt-in").input_value() == "2026-02-03T04:05"

    # 5. Trusted type targeting a disabled, async focus-redirecting, or focus-mutating input must NOT insert text.
    await page.evaluate("document.getElementById('full-name').value = 'original'; document.getElementById('full-name').focus()")
    with pytest.raises(Exception, match="disabled or read-only|did not retain focus"):
        await call("type", target, {"selector": "#disabled-in", "text": "leaked", "trusted": True})
    assert await page.locator("#full-name").input_value() == "original"
    assert await page.locator("#disabled-in").input_value() == "keep-disabled"

    with pytest.raises(Exception, match="did not retain focus"):
        await call("type", target, {"selector": "#redirect-a", "text": "leaked", "trusted": True})
    assert await page.locator("#redirect-a").input_value() == ""
    assert await page.locator("#redirect-b").input_value() == ""

    with pytest.raises(Exception, match="disabled or read-only"):
        await call("type", target, {"selector": "#mut-focus", "text": "leaked", "trusted": True})
    assert await page.locator("#mut-focus").input_value() == ""
    assert await page.title() == "mutated"

    # Trusted type into a contenteditable element succeeds.
    await call("type", target, {"selector": "#rich", "text": "!", "trusted": True})
    assert "!" in (await page.locator("#rich").text_content() or "")

    # 6. Live eval supports both expression and script.
    res_expr = await call("eval", target, {"expression": "1 + 2"})
    assert res_expr["result"]["value"] == 3
    res_script = await call("eval", target, {"script": "document.title"})
    assert res_script["result"]["value"] == "mutated"


async def test_real_extension_type_works_on_xhtml_documents(extension_browser):
    context, call = extension_browser
    await context.route(
        "https://xhtml.test/**",
        lambda route: route.fulfill(
            body=(
                '<html xmlns="http://www.w3.org/1999/xhtml">'
                "<head><title>XHTML fixture</title></head>"
                "<body>"
                '<input id="x-in" type="text" />'
                '<textarea id="x-ta"></textarea>'
                '<input id="x-cb" type="checkbox" />'
                "</body></html>"
            ),
            content_type="application/xhtml+xml",
        ),
    )
    page = await context.new_page()
    await page.goto("https://xhtml.test/doc")
    tab = next(t for t in await call("tabs") if t["url"] == page.url)
    snap = await call("snapshot", tab)
    target = {**tab, "document_id": snap["document_id"]}

    await call("type", target, {"selector": "#x-in", "text": "dom"})
    assert await page.evaluate("document.getElementById('x-in').value") == "dom"
    await call("type", target, {"selector": "#x-ta", "text": "area"})
    assert await page.evaluate("document.getElementById('x-ta').value") == "area"
    await call("type", target, {"selector": "#x-in", "text": "!", "trusted": True})
    assert "!" in await page.evaluate("document.getElementById('x-in').value")
    await call("type", target, {"selector": "#x-ta", "text": "!", "trusted": True})
    assert "!" in await page.evaluate("document.getElementById('x-ta').value")
    with pytest.raises(Exception, match="not editable"):
        await call("type", target, {"selector": "#x-cb", "text": "nope"})
