import asyncio
import io
import json
import threading
from pathlib import Path

import pytest
from amplifier_reach.browser_extension import ExtensionBroker, ExtensionError
from amplifier_reach.browser_host import (
    ASSET_FILES,
    ASSETS,
    asset_stamp,
    chunks,
    configure,
    extension_id,
    read_frame,
    write_frame,
)


def hello(broker, connection="one", messages=()):
    return broker.exchange({"profile_id": "profile", "connection_id": connection, "messages": list(messages)})


async def test_native_commands_use_profile_connection_and_are_not_replayed(tmp_path):
    broker = ExtensionBroker(tmp_path)
    hello(
        broker,
        messages=[{"type": "inventory", "tabs": [{"tab_id": 7, "window_id": 3, "document_id": "doc"}]}],
    )
    target = broker.targets()[0]
    task = asyncio.create_task(broker.command("click", target, {"ref": "x"}))
    await asyncio.sleep(0.01)
    sent = hello(broker)["commands"]
    assert len(sent) == 1
    assert hello(broker)["commands"] == []
    hello(broker, "two")
    with pytest.raises(ExtensionError) as error:
        await task
    assert error.value.code == "connection_changed"
    assert error.value.outcome == "unknown"
    assert hello(broker, "one")["disconnect"] is True
    assert hello(broker, "two")["commands"] == []


async def test_cancellation_fences_old_reply_but_new_work_is_allowed(tmp_path):
    broker = ExtensionBroker(tmp_path)
    hello(broker)
    target = {"profile_id": "profile", "connection_id": "one"}
    cancelled = threading.Event()

    def check(_):
        if cancelled.is_set():
            raise ExtensionError("human_requested", "Interrupted")

    task = asyncio.create_task(broker.command("click", target, check_cancel=check))
    await asyncio.sleep(0.01)
    request = hello(broker)["commands"][0]
    cancelled.set()
    with pytest.raises(ExtensionError):
        await task
    assert hello(broker)["cancel"] == [request["id"]]
    hello(broker, messages=[{"type": "result", "id": request["id"], "ok": True, "result": {"late": True}}])
    new = asyncio.create_task(broker.command("tabs", target))
    await asyncio.sleep(0.01)
    request2 = hello(broker)["commands"][0]
    hello(broker, messages=[{"type": "result", "id": request2["id"], "ok": True, "result": []}])
    assert await new == []


def test_retained_evidence_persists_outside_extension_worker(tmp_path):
    broker = ExtensionBroker(tmp_path)
    hello(broker, messages=[{"type": "evidence", "kind": "snapshot", "data": {"unsaved": "original"}}])
    fresh = ExtensionBroker(tmp_path)
    assert fresh.retained("profile")["events"][0]["data"] == {"unsaved": "original"}
    assert not fresh.retained("different")["events"]
    assert fresh.authorize((tmp_path / "browser-extension/host-token").read_text())
    assert not fresh.authorize("wrong")


def test_native_framing_and_large_artifacts_roundtrip():
    value = {"capture": "🦉" * 300000}
    data = chunks(value)
    assert len(data) > 1
    decoded = []
    for part in data:
        stream = io.BytesIO()
        write_frame(stream, part)
        assert len(stream.getvalue()) < 1024 * 1024
        stream.seek(0)
        decoded.append(read_frame(stream))
    assert json.loads("".join(part["data"] for part in decoded)) == value
    with pytest.raises(ValueError):
        read_frame(io.BytesIO(b"\x08\x00"))


def test_setup_stages_same_fixed_identity_and_does_not_register_when_requested(tmp_path):
    result = configure(tmp_path, "http://127.0.0.1:7331", "/tmp/reach-fixture", register=False)
    assert len(extension_id()) == 32
    assert result["extension_id"] == extension_id()
    assert result["registered"] is False
    assert "Load unpacked" in result["next"]
    assert json.loads((tmp_path / "browser-extension/extension/manifest.json").read_text())["key"]


def test_the_extension_carries_the_project_mark_as_its_icon_and_setup_stages_it(tmp_path):
    from amplifier_reach.browser_host import ASSETS, ICON_FILES, asset_stamp
    from PIL import Image

    manifest = json.loads((ASSETS / "manifest.json").read_text())
    assert set(manifest["icons"].values()) == set(ICON_FILES)
    assert set(manifest["action"]["default_icon"].values()) <= set(ICON_FILES)
    for size, name in manifest["icons"].items():
        with Image.open(ASSETS / name) as picture:
            assert picture.size == (int(size), int(size)) and picture.format == "PNG"
            # The dark square of the mark fills the middle; its corners are cut away.
            assert picture.convert("RGBA").getpixel((0, 0))[3] == 0
            below = picture.convert("RGBA").getpixel((int(size) // 2, int(size) * 7 // 8))
            assert below[3] == 255 and all(abs(a - b) <= 12 for a, b in zip(below[:3], (0x21, 0x3E, 0x36)))
    staged = Path(configure(tmp_path, "http://127.0.0.1:7331", "/tmp/reach-fixture", register=False)["extension_directory"])
    assert all((staged / name).read_bytes() == (ASSETS / name).read_bytes() for name in ICON_FILES)
    # A staged folder without its pictures, as an earlier version left it, is staged again.
    stamp = asset_stamp(staged)
    (staged / ICON_FILES[0]).unlink()
    again = configure(tmp_path, "http://127.0.0.1:7331", "/tmp/reach-fixture", register=False)
    assert (staged / ICON_FILES[0]).is_file() and asset_stamp(staged) == stamp == again["build_stamp"]


def test_a_connected_companion_is_named_after_the_edge_profile_that_holds_it(tmp_path, monkeypatch):
    from amplifier_reach import browser_host
    from amplifier_reach.browser_host import discover_profiles, profile_holding

    edge = tmp_path / "edge"
    (edge / "Default").mkdir(parents=True)
    (edge / "Profile 1").mkdir()
    (edge / "Local State").write_text(json.dumps({"profile": {"info_cache": {
        "Default": {"name": "Work", "user_name": "ada@contoso.example"},
        "Profile 1": {"name": "Personal"},
    }}}))
    # The companion keeps its identity with chrome.storage.local; the browser writes that into the profile.
    here, elsewhere = "0f8fad5b-d9cb-469f-a165-70867728950e", "11111111-2222-4333-8444-555555555555"
    store = edge / "Profile 1" / "Local Extension Settings" / extension_id()
    store.mkdir(parents=True)
    (store / "000003.log").write_bytes(b"\x00\x0aprofile_id\x26\"" + here.encode() + b"\"\x00")
    (store / "LOCK").write_bytes(b"")
    found = discover_profiles(edge)
    assert [p["label"] for p in found] == ["Work", "Personal"]
    assert profile_holding(here, found)["profile_directory"] == "Profile 1"
    assert profile_holding(elsewhere, found) is None and profile_holding("short", found) is None

    monkeypatch.setattr(browser_host, "discover_profiles", lambda user_data_dir=None: discover_profiles(edge))
    broker = ExtensionBroker(tmp_path / "state")
    broker.exchange({"profile_id": here, "connection_id": "c1", "label": "Edge profile"})
    broker.exchange({"profile_id": elsewhere, "connection_id": "c2", "label": "Edge profile",
                     "account": "kim@example.org"})
    rows = {row.get("profile_id") or row["profile_directory"]: row for row in broker.profiles()}
    # Loaded by hand, and still known by Edge's own name for the profile that holds it.
    assert rows[here]["name"] == "Personal"
    assert rows[here]["edge_profile"]["profile_directory"] == "Profile 1"
    assert rows["Profile 1"]["companion"] == {"profile_id": here, "connected": True}
    # Held by no profile this helper can read: the account its browser reports names it.
    assert rows[elsewhere]["name"] == "kim@example.org" and "edge_profile" not in rows[elsewhere]
    # A profile Edge lists goes by Edge's name. Its account is not read: it is connected to nothing.
    assert rows["Default"]["name"] == "Work" and "companion" not in rows["Default"]
    assert "ada@contoso.example" not in json.dumps(list(rows.values()))
    # The match is remembered, and a companion that was not found is not searched for at every question.
    assert json.loads((tmp_path / "state/browser-extension/edge-profiles.json").read_text())[here]["label"] == "Personal"
    looked = []
    monkeypatch.setattr(browser_host, "profile_holding", lambda identity, profiles=None: looked.append(identity))
    broker.profiles()
    assert looked == []
    # A label the person gave in the extension's options comes first.
    broker.exchange({"profile_id": here, "connection_id": "c1", "label": "Home banking"})
    assert next(row for row in broker.profiles() if row.get("profile_id") == here)["name"] == "Home banking"


def test_connected_profiles_that_nothing_tells_apart_are_numbered(tmp_path, monkeypatch):
    from amplifier_reach import browser_host

    # As on a computer where the helper cannot read Edge's folders and the browser reports no account.
    monkeypatch.setattr(browser_host, "discover_profiles", lambda user_data_dir=None: [])
    broker = ExtensionBroker(tmp_path)
    for identity, connection in (("bbbbbbbb-0000-4000-8000-000000000002", "c2"), ("aaaaaaaa-0000-4000-8000-000000000001", "c1")):
        broker.exchange({"profile_id": identity, "connection_id": connection, "label": "Edge profile"})
    names = {row["profile_id"][:1]: row["name"] for row in broker.profiles()}
    assert names == {"a": "Edge profile 1", "b": "Edge profile 2"}
    broker.exchange({"profile_id": "cccccccc-0000-4000-8000-000000000003", "connection_id": "c3", "label": "Edge profile",
                     "account": "ada@contoso.example"})
    assert sorted(row["name"] for row in broker.profiles()) == ["Edge profile 1", "Edge profile 2", "ada@contoso.example"]


def test_configure_rejects_nonlocal_endpoint(tmp_path):
    broker = ExtensionBroker(tmp_path)
    with pytest.raises(ValueError):
        broker.configure_url("https://remote.invalid")
    broker.configure_url("http://127.0.0.1:8471")
    assert json.loads((tmp_path / "browser-extension/host.json").read_text())["endpoint"].endswith(
        "/browser-extension/exchange"
    )


def test_source_launcher_binds_exact_state_without_interpreter_args(tmp_path):
    import os
    import subprocess
    import sys

    from amplifier_reach.browser_host import host_launcher

    if sys.platform == "win32":
        pytest.skip("POSIX source shim; Windows uses packaged console executable")
    launcher = host_launcher(tmp_path, sys.executable, tmp_path / "isolated state")
    content = launcher.read_text()
    assert str(tmp_path / "isolated state") in content
    assert os.access(launcher, os.X_OK)
    # Invalid origin is rejected before any helper connection or state access.
    result = subprocess.run([str(launcher), "chrome-extension://wrong/"], capture_output=True, text=True)
    assert result.returncode != 0
    assert not result.stdout
    assert "only the Amplifier Reach extension" in result.stderr


async def test_real_native_host_process_exchanges_scoped_messages(tmp_path):
    import http.server
    import subprocess
    import sys

    from amplifier_reach.browser_host import host_launcher

    if sys.platform == "win32":
        pytest.skip("POSIX shim qualification; Windows console launcher qualified in package tests")
    broker = ExtensionBroker(tmp_path)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            token = self.headers.get("Authorization", "").removeprefix("Bearer ")
            if not broker.authorize(token):
                self.send_error(401)
                return
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            result = broker.exchange(data)
            body = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    broker.configure_url(f"http://127.0.0.1:{server.server_port}")
    launcher = host_launcher(tmp_path, sys.executable, tmp_path)
    process = subprocess.Popen(
        [str(launcher), f"chrome-extension://{extension_id()}/"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        write_frame(process.stdin, {"type": "hello", "profile_id": "profile", "connection_id": "one"})
        write_frame(process.stdin, {"type": "inventory", "tabs": [{"tab_id": 9, "window_id": 2}]})
        for _ in range(100):
            if broker.targets():
                break
            await asyncio.sleep(0.02)
        assert broker.targets()
        task = asyncio.create_task(broker.command("tabs", broker.targets()[0]))
        command = None
        for _ in range(10):
            reply = await asyncio.wait_for(asyncio.to_thread(read_frame, process.stdout), 3)
            if reply["commands"]:
                command = reply["commands"][0]
                break
        assert command is not None
        write_frame(
            process.stdin, {"type": "result", "id": command["id"], "ok": True, "result": [{"tab_id": 9}]}
        )
        assert await asyncio.wait_for(task, 3) == [{"tab_id": 9}]
    finally:
        process.terminate()
        process.communicate(timeout=5)
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_profile_discovery_is_metadata_not_runtime_connection(tmp_path):
    from amplifier_reach.browser_host import discover_profiles

    (tmp_path / "Local State").write_text(
        json.dumps(
            {
                "profile": {
                    "info_cache": {
                        "Default": {"name": "Work", "user_name": "private@example.test"},
                        "Profile 1": {"name": "Personal"},
                        "../escape": {},
                    }
                }
            }
        )
    )
    profiles = discover_profiles(tmp_path)
    assert len(profiles) == 2
    assert all(p["runtime_state"] == "unknown" and not p["connected"] for p in profiles)
    assert "private@example.test" not in json.dumps(profiles)


def test_a_profile_name_outside_ascii_is_read_as_the_browser_wrote_it(tmp_path):
    from amplifier_reach.browser_host import discover_profiles

    names = {"Default": "Ángel", "Profile 1": "仕事 😁", "Profile 2": "Persönlich"}
    # The browser writes the file as UTF-8, with such characters as they are and not escaped.
    listed = {"profile": {"info_cache": {directory: {"name": name} for directory, name in names.items()}}}
    (tmp_path / "Local State").write_bytes(json.dumps(listed, ensure_ascii=False).encode("utf-8"))
    assert {p["profile_directory"]: p["label"] for p in discover_profiles(tmp_path)} == names


def test_a_profile_list_that_the_browser_is_just_replacing_is_read_again(tmp_path, monkeypatch):
    import time
    from pathlib import Path

    from amplifier_reach.browser_host import discover_profiles

    (tmp_path / "Local State").write_text(json.dumps({"profile": {"info_cache": {"Default": {"name": "Work"}}}}))
    real, refusals = Path.read_bytes, [PermissionError("in use"), PermissionError("in use")]

    def read(self):
        if self.name == "Local State" and refusals:
            raise refusals.pop()
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read)
    assert [p["label"] for p in discover_profiles(tmp_path)] == ["Work"] and not refusals
    # A browser that has never run for this user has no such file: that is an answer, not a reason to wait.
    began = time.monotonic()
    assert discover_profiles(tmp_path / "never-run") == [] and time.monotonic() - began < 0.09
    # A file that stays refused ends as no profiles, after a short while.
    refusals.extend(PermissionError("in use") for _ in range(9))
    assert discover_profiles(tmp_path) == [] and len(refusals) == 4


def test_native_host_registers_supported_browser_user_data_paths(tmp_path, monkeypatch):
    import sys

    from amplifier_reach.browser_host import manifest_paths

    if sys.platform != "linux":
        pytest.skip("Linux registry path matrix")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    paths = manifest_paths()
    assert {p.parent.parent.name for p in paths} == {
        "microsoft-edge",
        "google-chrome",
        "google-chrome-for-testing",
        "chromium",
    }
    result = configure(
        tmp_path / "state",
        "http://127.0.0.1:12345",
        sys.executable,
        user_data_dir=tmp_path / "custom-profile",
    )
    assert result["native_host_manifests"] == [
        str(tmp_path / "custom-profile/NativeMessagingHosts/com.amplifier.reach.browser.json")
    ]
    manifest = json.loads(Path(result["native_host_manifest"]).read_text())
    assert manifest["allowed_origins"] == [f"chrome-extension://{extension_id()}/"]
    assert not any(p.exists() for p in paths)


async def test_focused_protocol_input_uses_read_only_presence_and_background_does_not(tmp_path):
    from amplifier_reach.browser import BrowserError, BrowserManager

    manager = BrowserManager(tmp_path)
    target = {"profile_id": "p", "connection_id": "c", "tab_id": 1, "route": "browser_extension"}
    focused = False
    probes = []

    async def sensor(_):
        probes.append("read-only")
        return {"available": True, "idle_seconds": 5 if len(probes) == 1 else 0, "source": "fixture-physical"}

    async def command(name, selected, args, check_cancel):
        if name == "activity":
            return {"tab_active": focused, "window_focused": focused}
        await check_cancel(selected)
        return {"delivery": "cdp"}

    manager.set_activity_sensor(sensor)
    manager.extension.command = command
    result = await manager.action(target, "click", {"x": 1, "y": 1})
    assert result["result"]["physical_activity_sensor"]["used"] is False
    assert probes == []
    focused = True
    with pytest.raises(BrowserError) as error:
        await manager.action(target, "click", {"x": 1, "y": 1})
    assert error.value.code == "activity_interrupted"
    assert error.value.outcome == "unknown"
    assert len(probes) == 2


async def test_browser_caller_cannot_set_internal_activity_expectations(tmp_path):
    from amplifier_reach.browser import BrowserError, BrowserManager

    manager = BrowserManager(tmp_path)
    with pytest.raises(BrowserError) as error:
        await manager.action({"profile_id": "p"}, "expect_input", {"events": []})
    assert error.value.code == "unsupported_action"


async def test_observing_a_profile_asks_for_a_tab_without_reaching_the_browser(tmp_path):
    from amplifier_reach.browser import BrowserError, BrowserManager

    manager = BrowserManager(tmp_path)

    async def unreachable(*_):
        pytest.fail("Observing a profile must not send a browser command")

    manager._extension_command = unreachable
    profile = {"kind": "browser", "route": "browser_extension", "profile_id": "p", "connection_id": "c"}
    with pytest.raises(BrowserError) as error:
        await manager.observe(profile)
    assert error.value.code == "tab_required"
    await manager.close()


def test_build_stamp_is_the_hash_the_companion_reports_whatever_the_platform(tmp_path):
    # The companion hashes the UTF-8 text of its files as the browser serves them:
    # nothing is decoded with a local encoding, and line endings are kept.
    import hashlib

    text = ""
    for index, name in enumerate(ASSET_FILES):
        content = f"// {name} \u2713 \u2026 line {index}\r\nsecond line\n"
        (tmp_path / name).write_bytes(content.encode("utf-8"))
        text += content
    assert asset_stamp(tmp_path) == hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_companion_files_have_the_same_bytes_on_every_platform():
    # A checkout that rewrites line endings would change the stamp a package reports.
    for name in ASSET_FILES:
        data = (ASSETS / name).read_bytes()
        assert b"\r" not in data, name
        assert not data.startswith(b"\xef\xbb\xbf"), name
        data.decode("utf-8")


def test_macos_eperm_fails_fast_caches_denial_and_surfaces_recovery(tmp_path, monkeypatch):
    import errno

    from amplifier_reach import browser_host
    from amplifier_reach.browser import BrowserManager

    browser_host.reset_edge_data_access_cache()
    monkeypatch.setattr(browser_host.sys, "platform", "darwin")
    edge_root = tmp_path / "Microsoft Edge"
    edge_root.mkdir()
    monkeypatch.setattr(browser_host, "_default_edge_root", lambda user_data_dir=None: edge_root if user_data_dir is None else Path(user_data_dir))
    calls = []

    def blocked_read(self):
        if self.name == "Local State":
            calls.append(self)
            raise PermissionError(errno.EPERM, "Operation not permitted")
        return Path.read_bytes.__wrapped__(self) if hasattr(Path.read_bytes, "__wrapped__") else b""

    monkeypatch.setattr(Path, "read_bytes", blocked_read)
    # Attempt 1 fails immediately without retrying 5 times.
    assert browser_host.discover_profiles() == []
    assert len(calls) == 1
    assert browser_host.edge_data_access() == "denied"
    # Passive polls during cooldown do not touch Local State again.
    assert browser_host.discover_profiles() == []
    assert len(calls) == 1
    # Capabilities reports denied data_access with Privacy_FilesAndFolders guidance without probing disk.
    manager = BrowserManager(tmp_path / "state")
    ext_caps = manager.capabilities()["extension"]
    assert ext_caps["data_access"] == "denied"
    assert "Privacy_FilesAndFolders" in ext_caps["permission_setup"]["settings_url"]
    assert len(calls) == 1
    # Explicit refresh re-checks once.
    assert browser_host.discover_profiles(force=True) == []
    assert len(calls) == 2
    browser_host.reset_edge_data_access_cache()


def test_macos_configure_reports_edge_permission_and_skips_missing_secondary_browsers(tmp_path, monkeypatch):
    import errno

    from amplifier_reach import browser_host
    from amplifier_reach.errors import AmplifierReachError

    browser_host.reset_edge_data_access_cache()
    monkeypatch.setattr(browser_host.sys, "platform", "darwin")
    monkeypatch.setattr(browser_host, "registration_pointer", lambda: tmp_path / "reg.json")
    edge_dir = tmp_path / "Library/Application Support/Microsoft Edge"
    chrome_dir = tmp_path / "Library/Application Support/Google/Chrome"
    edge_dir.mkdir(parents=True)
    monkeypatch.setattr(
        browser_host,
        "manifest_paths",
        lambda user_data_dir=None: [
            edge_dir / "NativeMessagingHosts" / f"{browser_host.HOST_NAME}.json",
            chrome_dir / "NativeMessagingHosts" / f"{browser_host.HOST_NAME}.json",
        ],
    )
    # Edge exists, Chrome does not: Edge is registered and Chrome folder is not spuriously created.
    result = configure(tmp_path / "state", "http://127.0.0.1:7331", "/tmp/reach-fixture", register=True)
    assert result["registered"] is True
    assert result["native_host_manifests"] == [str(edge_dir / "NativeMessagingHosts" / f"{browser_host.HOST_NAME}.json")]
    assert not chrome_dir.exists()

    # When Edge write hits PermissionError on macOS, raise a structured edge_permission_required error.
    real_write = browser_host.write_durable

    def deny_edge(path, text):
        if "Microsoft Edge" in str(path):
            raise PermissionError(errno.EPERM, "Operation not permitted")
        return real_write(path, text)

    monkeypatch.setattr(browser_host, "write_durable", deny_edge)
    with pytest.raises(AmplifierReachError) as error:
        configure(tmp_path / "state", "http://127.0.0.1:7331", "/tmp/reach-fixture", register=True)
    assert error.value.code == "edge_permission_required"
    assert "Privacy_FilesAndFolders" in error.value.details["settings_url"]
    browser_host.reset_edge_data_access_cache()


def test_macos_cli_setup_extension_routes_through_running_helper(tmp_path, monkeypatch):
    from amplifier_reach import installation, setup

    monkeypatch.setattr(setup.sys, "platform", "darwin")
    routed = []

    class FakeClient:
        def call(self, method, params=None):
            routed.append((method, params))
            return {"result": {"extension_directory": str(tmp_path / "ext"), "registered": True}}

    monkeypatch.setattr(installation, "local_client", lambda root: FakeClient())
    result = setup.setup("extension", state_dir=tmp_path)
    assert routed == [("browser.extension.setup", None)]
    assert result == {"extension_directory": str(tmp_path / "ext"), "registered": True}


async def test_exchange_long_poll_wakes_immediately_and_preserves_default_and_timeout(tmp_path):
    import time

    broker = ExtensionBroker(tmp_path)
    target = {"profile_id": "profile", "connection_id": "one"}
    # Default wait_ms=0 returns immediately when idle.
    t0 = time.monotonic()
    assert hello(broker) == {"commands": [], "cancel": [], "ack": []}
    assert time.monotonic() - t0 < 0.05

    # Explicit short wait_ms returns empty after timeout when no command arrives.
    t0 = time.monotonic()
    timed_out = await asyncio.to_thread(
        broker.exchange,
        {"profile_id": "profile", "connection_id": "one", "messages": [], "wait_ms": 80},
    )
    elapsed = time.monotonic() - t0
    assert timed_out == {"commands": [], "cancel": [], "ack": []}
    assert 0.05 <= elapsed < 0.5

    # Long-poll wakes immediately (<50ms) when a command is enqueued.
    poll_future = asyncio.create_task(
        asyncio.to_thread(
            broker.exchange,
            {"profile_id": "profile", "connection_id": "one", "messages": [], "wait_ms": 4000},
        )
    )
    await asyncio.sleep(0.03)
    enqueue_at = time.monotonic()
    cmd_task = asyncio.create_task(broker.command("tabs", target))
    reply = await asyncio.wait_for(poll_future, timeout=1.0)
    wake_latency = time.monotonic() - enqueue_at
    assert wake_latency < 0.05
    assert len(reply["commands"]) == 1
    assert reply["commands"][0]["command"] == "tabs"

    # Resolve the command and confirm immediate wakeup on reply too.
    cmd_id = reply["commands"][0]["id"]
    hello(broker, messages=[{"type": "result", "id": cmd_id, "ok": True, "result": ["ok"]}])
    assert await asyncio.wait_for(cmd_task, timeout=0.5) == ["ok"]

    # Validation of wait_ms and pull.
    for bad_wait in (True, False, -1, -0.01, float("nan"), float("inf"), "100"):
        with pytest.raises(ValueError):
            broker.exchange({"profile_id": "profile", "connection_id": "one", "wait_ms": bad_wait})
    with pytest.raises(ValueError):
        broker.exchange({"profile_id": "profile", "connection_id": "one", "pull": "no"})
    broker.close()


async def test_exchange_long_poll_concurrent_push_never_drops_or_duplicates_commands(tmp_path):
    broker = ExtensionBroker(tmp_path)
    hello(broker)
    target = {"profile_id": "profile", "connection_id": "one"}

    # Start a long-poll receiver while pushing messages concurrently.
    delivered_ids: list[str] = []

    poll_task = asyncio.create_task(
        asyncio.to_thread(
            broker.exchange,
            {"profile_id": "profile", "connection_id": "one", "messages": [], "wait_ms": 4000},
        )
    )
    await asyncio.sleep(0.02)

    # Push-only POST (pull=False) must return barrier ack immediately without consuming commands.
    push_reply = broker.exchange(
        {
            "profile_id": "profile",
            "connection_id": "one",
            "messages": [{"type": "barrier", "id": "b1"}],
            "wait_ms": 0,
            "pull": False,
        }
    )
    assert push_reply == {"commands": [], "cancel": [], "ack": ["b1"]}

    # Enqueue 3 commands and also race a concurrent pull=True, wait_ms=0 call.
    cmd_tasks = [asyncio.create_task(broker.command(f"op_{i}", target)) for i in range(3)]
    concurrent_pull = broker.exchange(
        {"profile_id": "profile", "connection_id": "one", "messages": [], "wait_ms": 0}
    )
    poll_reply = await asyncio.wait_for(poll_task, timeout=1.0)

    for batch in (concurrent_pull["commands"], poll_reply["commands"]):
        delivered_ids.extend(c["id"] for c in batch)

    # Drain any remaining command (if one arrived right after poll_reply woke).
    tail = hello(broker)
    delivered_ids.extend(c["id"] for c in tail["commands"])

    # Every command must be delivered exactly once (no drops, no duplicates).
    assert len(delivered_ids) == 3
    assert len(set(delivered_ids)) == 3

    for cid in delivered_ids:
        broker.exchange(
            {
                "profile_id": "profile",
                "connection_id": "one",
                "messages": [{"type": "result", "id": cid, "ok": True, "result": cid}],
                "wait_ms": 0,
                "pull": False,
            }
        )
    results = await asyncio.wait_for(asyncio.gather(*cmd_tasks), timeout=1.0)
    assert set(results) == set(delivered_ids)
    broker.close()


async def test_exchange_long_poll_wakes_immediately_on_supersede_and_close(tmp_path):
    import time

    broker = ExtensionBroker(tmp_path)
    hello(broker, "one")

    # Superseding connection wakes the waiting old connection immediately with disconnect.
    old_poll = asyncio.create_task(
        asyncio.to_thread(
            broker.exchange,
            {"profile_id": "profile", "connection_id": "one", "messages": [], "wait_ms": 4000},
        )
    )
    await asyncio.sleep(0.02)
    t0 = time.monotonic()
    hello(broker, "two")
    old_reply = await asyncio.wait_for(old_poll, timeout=1.0)
    assert time.monotonic() - t0 < 0.05
    assert old_reply == {"disconnect": True, "reason": "superseded_connection"}

    # Closing the broker wakes the waiting current connection immediately with terminal disconnect.
    cur_poll = asyncio.create_task(
        asyncio.to_thread(
            broker.exchange,
            {"profile_id": "profile", "connection_id": "two", "messages": [], "wait_ms": 4000},
        )
    )
    await asyncio.sleep(0.02)
    t0 = time.monotonic()
    broker.close()
    cur_reply = await asyncio.wait_for(cur_poll, timeout=1.0)
    assert time.monotonic() - t0 < 0.05
    assert cur_reply == {"disconnect": True, "reason": "broker_closed"}


async def test_broker_close_is_terminal_for_command_and_exchange(tmp_path):
    import time

    from amplifier_reach.errors import AmplifierReachError

    broker = ExtensionBroker(tmp_path)
    hello(broker, "one")
    target = {"profile_id": "profile", "connection_id": "one"}

    # Queue an outgoing command and then close before it is drained.
    pending_cmd = asyncio.create_task(broker.command("tabs", target))
    await asyncio.sleep(0.01)
    broker.close()

    with pytest.raises(ExtensionError) as cancelled:
        await pending_cmd
    assert cancelled.value.code == "human_requested"

    # exchange() after close immediately returns terminal disconnect without draining commands/cancels.
    t0 = time.monotonic()
    reply_pull = broker.exchange(
        {"profile_id": "profile", "connection_id": "one", "messages": [], "wait_ms": 4000, "pull": True}
    )
    assert time.monotonic() - t0 < 0.05
    assert reply_pull == {"disconnect": True, "reason": "broker_closed"}

    reply_push = broker.exchange(
        {
            "profile_id": "profile",
            "connection_id": "one",
            "messages": [{"type": "barrier", "id": "b1"}],
            "wait_ms": 0,
            "pull": False,
        }
    )
    assert reply_push == {"disconnect": True, "reason": "broker_closed"}

    # command() after close immediately raises AmplifierReachError("browser_disconnected", ...).
    with pytest.raises(AmplifierReachError) as closed_err:
        await broker.command("tabs", target)
    assert closed_err.value.code == "browser_disconnected"


def test_browser_host_eof_drains_queued_messages_before_clean_exit(tmp_path):
    import http.server
    import subprocess
    import sys

    from amplifier_reach.browser_host import host_launcher

    if sys.platform == "win32":
        pytest.skip("POSIX shim qualification; Windows console launcher qualified in package tests")

    broker = ExtensionBroker(tmp_path)
    recorded_payloads: list[dict] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            token = self.headers.get("Authorization", "").removeprefix("Bearer ")
            if not broker.authorize(token):
                self.send_error(401)
                return
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            recorded_payloads.append(data)
            result = broker.exchange(data)
            body = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    broker.configure_url(f"http://127.0.0.1:{server.server_port}")
    launcher = host_launcher(tmp_path, sys.executable, tmp_path)

    # Pre-pack hello + inventory + evidence frames and close stdin immediately (EOF).
    stdin_buf = io.BytesIO()
    write_frame(stdin_buf, {"type": "hello", "profile_id": "profile", "connection_id": "eof-drain"})
    write_frame(stdin_buf, {"type": "inventory", "tabs": [{"tab_id": 42, "window_id": 1}]})
    write_frame(stdin_buf, {"type": "evidence", "kind": "snapshot", "data": {"final": True}})
    try:
        completed = subprocess.run(
            [str(launcher), f"chrome-extension://{extension_id()}/"],
            input=stdin_buf.getvalue(),
            capture_output=True,
            timeout=5,
        )
        assert completed.returncode == 0
        # All queued messages must have been drained via push (wait_ms=0, pull=False) before exit.
        assert any(t["tab_id"] == 42 for t in broker.targets())
        retained = broker.retained("profile")["events"]
        assert len(retained) == 1
        assert retained[0]["data"] == {"final": True}
        pushes = [p for p in recorded_payloads if p.get("messages")]
        assert pushes
        assert all(p.get("wait_ms") == 0 and p.get("pull") is False for p in pushes)
    finally:
        broker.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_browser_host_failed_stdout_write_terminates_cleanly_without_hanging(tmp_path, monkeypatch):
    import http.server
    import sys

    from amplifier_reach import browser_host

    broker = ExtensionBroker(tmp_path)
    polled = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if data.get("pull", True):
                polled.set()
                body = json.dumps({"commands": [{"id": "cmd1", "command": "tabs"}], "cancel": [], "ack": []}).encode()
            else:
                body = json.dumps({"commands": [], "cancel": [], "ack": []}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    broker.configure_url(f"http://127.0.0.1:{server.server_port}")

    # Keep stdin open after hello so main() only exits if poller's write failure wakes it.
    hello_buf = io.BytesIO()
    write_frame(hello_buf, {"type": "hello", "profile_id": "profile", "connection_id": "broken-stdout"})
    hello_bytes = hello_buf.getvalue()
    release_stdin = threading.Event()

    class BlockingStdinBuffer:
        def __init__(self):
            self._pos = 0

        def read(self, n):
            if self._pos < len(hello_bytes):
                chunk = hello_bytes[self._pos : self._pos + n]
                self._pos += len(chunk)
                return chunk
            release_stdin.wait(timeout=3.0)
            return b""

    class BrokenStdoutBuffer:
        def write(self, _data):
            raise BrokenPipeError("stdout closed")

        def flush(self):
            raise BrokenPipeError("stdout closed")

    class FakeStream:
        def __init__(self, buf):
            self.buffer = buf

    monkeypatch.setattr(sys, "stdin", FakeStream(BlockingStdinBuffer()))
    monkeypatch.setattr(sys, "stdout", FakeStream(BrokenStdoutBuffer()))

    result_box: list[int] = []
    host_thread = threading.Thread(
        target=lambda: result_box.append(
            browser_host.main(state_dir=tmp_path, origin=f"chrome-extension://{extension_id()}/")
        ),
        daemon=True,
    )
    try:
        host_thread.start()
        host_thread.join(timeout=2.0)
        assert polled.is_set()
        assert not host_thread.is_alive(), "browser_host.main hung after poller stdout write failure"
        assert result_box == [1]
    finally:
        release_stdin.set()
        host_thread.join(timeout=2.0)
        broker.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_browser_host_instant_empty_replies_do_not_spin_and_disconnect_exits_cleanly(tmp_path):
    import http.server
    import subprocess
    import sys
    import time

    from amplifier_reach.browser_host import host_launcher

    if sys.platform == "win32":
        pytest.skip("POSIX shim qualification; Windows console launcher qualified in package tests")

    broker = ExtensionBroker(tmp_path)
    poll_count = 0
    first_poll = threading.Event()
    disconnect_now = threading.Event()
    count_lock = threading.Lock()

    class FastEmptyHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            nonlocal poll_count
            _ = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if disconnect_now.is_set():
                result = {"disconnect": True, "reason": "broker_closed"}
            else:
                with count_lock:
                    poll_count += 1
                first_poll.set()
                # Simulate an older helper that ignores wait_ms and returns empty immediately.
                result = {"commands": [], "cancel": [], "ack": []}
            body = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FastEmptyHandler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    broker.configure_url(f"http://127.0.0.1:{server.server_port}")
    launcher = host_launcher(tmp_path, sys.executable, tmp_path)
    process = subprocess.Popen(
        [str(launcher), f"chrome-extension://{extension_id()}/"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        write_frame(process.stdin, {"type": "hello", "profile_id": "profile", "connection_id": "spin-test"})
        assert first_poll.wait(timeout=5.0), "browser host did not issue an initial poll in time"
        with count_lock:
            start_polls = poll_count
        time.sleep(0.25)
        with count_lock:
            observed_polls = poll_count
        delta_polls = observed_polls - start_polls
        # With the 0.05s spin guard, 0.25s produces at most ~6-8 additional polls (not hundreds/thousands).
        assert 1 <= observed_polls and delta_polls <= 10, (
            f"expected bounded polls under spin guard, got total={observed_polls}, delta={delta_polls}"
        )

        # Broker-initiated disconnect emits one disconnect frame and stops cleanly (exit code 0).
        disconnect_now.set()
        frame = read_frame(process.stdout)
        assert frame == {"disconnect": True, "reason": "broker_closed"}
        assert read_frame(process.stdout) is None
        assert process.wait(timeout=3) == 0
    finally:
        if process.poll() is None:
            process.terminate()
            process.communicate(timeout=5)
        broker.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


async def test_browser_host_pushes_incoming_messages_immediately_without_poll_delay(tmp_path):
    import http.server
    import subprocess
    import sys
    import time

    from amplifier_reach.browser_host import host_launcher

    if sys.platform == "win32":
        pytest.skip("POSIX shim qualification; Windows console launcher qualified in package tests")
    broker = ExtensionBroker(tmp_path)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            token = self.headers.get("Authorization", "").removeprefix("Bearer ")
            if not broker.authorize(token):
                self.send_error(401)
                return
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            result = broker.exchange(data)
            body = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    broker.configure_url(f"http://127.0.0.1:{server.server_port}")
    launcher = host_launcher(tmp_path, sys.executable, tmp_path)
    process = subprocess.Popen(
        [str(launcher), f"chrome-extension://{extension_id()}/"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        write_frame(process.stdin, {"type": "hello", "profile_id": "profile", "connection_id": "fast"})
        write_frame(process.stdin, {"type": "inventory", "tabs": [{"tab_id": 11, "window_id": 1}]})
        for _ in range(100):
            if broker.targets():
                break
            await asyncio.sleep(0.01)
        assert broker.targets()

        # Run 3 back-to-back round-trips; with 200ms polling sleep each would take >=200-400ms.
        # With long-poll + immediate push, all 3 combined must finish well under 300ms.
        t0 = time.monotonic()
        for seq in range(3):
            task = asyncio.create_task(broker.command("tabs", broker.targets()[0]))
            reply = await asyncio.wait_for(asyncio.to_thread(read_frame, process.stdout), 2)
            assert len(reply["commands"]) == 1
            cmd = reply["commands"][0]
            write_frame(
                process.stdin,
                {"type": "result", "id": cmd["id"], "ok": True, "result": [{"seq": seq}]},
            )
            assert await asyncio.wait_for(task, 2) == [{"seq": seq}]
        total_elapsed = time.monotonic() - t0
        assert total_elapsed < 0.3, f"3 round-trips took {total_elapsed:.3f}s; expected <0.3s without 200ms sleep"
    finally:
        broker.close()
        process.terminate()
        process.communicate(timeout=5)
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


async def test_browser_action_validates_type_and_eval_params_on_extension_and_protocol_routes(tmp_path):
    from amplifier_reach.browser import BrowserError, BrowserManager, _Page

    manager = BrowserManager(tmp_path)
    ext_target = {"profile_id": "p", "connection_id": "c", "tab_id": 1, "route": "browser_extension"}
    ext_calls = []

    async def fake_ext(command, target, params, *, idle_seconds=None):
        ext_calls.append((command, dict(params)))
        return {"ok": True}

    manager._extension_command = fake_ext

    # Extension route: type requires string text ("" is allowed, missing/None/int rejected).
    for bad in ({}, {"text": None}, {"text": 123}):
        with pytest.raises(BrowserError) as err:
            await manager.action(ext_target, "type", bad)
        assert err.value.code == "invalid_arguments"
        assert err.value.details == {"effect": "none"}
    await manager.action(ext_target, "type", {"ref": "r1", "text": ""})
    assert ext_calls[-1] == ("type", {"ref": "r1", "text": ""})

    # Extension route: eval maps script -> expression, accepts identical pair, rejects missing/conflicting.
    await manager.action(ext_target, "eval", {"script": "1+1"})
    assert ext_calls[-1] == ("eval", {"expression": "1+1"})
    await manager.action(ext_target, "eval", {"expression": "2+2", "script": "2+2"})
    assert ext_calls[-1] == ("eval", {"expression": "2+2"})
    for bad in ({}, {"expression": ""}, {"script": ""}, {"expression": "1", "script": "2"}, {"expression": 9}):
        with pytest.raises(BrowserError) as err:
            await manager.action(ext_target, "eval", bad)
        assert err.value.code == "invalid_arguments"
        assert err.value.details == {"effect": "none"}

    # Extension route: navigate, select, keys required checks.
    for action_name, bad in (("navigate", {}), ("navigate", {"url": ""}), ("select", {}), ("keys", {}), ("key", {"key": ""})):
        with pytest.raises(BrowserError) as err:
            await manager.action(ext_target, action_name, bad)
        assert err.value.code == "invalid_arguments"
        assert err.value.details == {"effect": "none"}

    # Protocol route parity: script alias and type string validation.
    class FakePage:
        url = "https://example.test"
        frames = ()

        def is_closed(self):
            return False

    class FakeBrowser:
        headless = True
        display = None
        selection = None

    record = _Page(page=FakePage(), browser_id="b1", page_id="p1", browser=FakeBrowser())
    manager._pages["p1"] = record
    proto_target = {"id": "p1", "page_id": "p1", "browser_id": "b1", "route": "browser_protocol"}
    proto_calls = []

    async def fake_proto_action(_record, act, p):
        proto_calls.append((act, dict(p)))
        return {"ok": True}

    async def fake_idle(*_args, **_kwargs):
        return None

    async def fake_mark(*_args, **_kwargs):
        return None

    manager._action = fake_proto_action
    manager._idle = fake_idle
    manager._mark_input = fake_mark

    for bad in ({}, {"text": None}, {"text": 42}):
        with pytest.raises(BrowserError) as err:
            await manager.action(proto_target, "type", bad)
        assert err.value.code == "invalid_arguments"
        assert err.value.details == {"effect": "none"}
    await manager.action(proto_target, "type", {"selector": "#a", "text": ""})
    assert proto_calls[-1] == ("type", {"selector": "#a", "text": ""})

    await manager.action(proto_target, "eval", {"script": "3+3"})
    assert proto_calls[-1] == ("eval", {"expression": "3+3"})
    with pytest.raises(BrowserError) as err:
        await manager.action(proto_target, "eval", {"expression": "1", "script": "2"})
    assert err.value.code == "invalid_arguments"
    assert err.value.details == {"effect": "none"}
    await manager.close()
