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
