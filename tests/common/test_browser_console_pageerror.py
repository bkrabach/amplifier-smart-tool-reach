"""Tests for browser console URL metadata, pageerror capture, and release version consistency."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from types import SimpleNamespace

import amplifier_reach
import pytest
from amplifier_reach.browser import BrowserManager, _Browser

ROOT = Path(__file__).resolve().parents[2]


class _FakePage:
    def __init__(self, url: str = "http://127.0.0.1:8080/app") -> None:
        self.url = url
        self._closed = False
        self._handlers: dict[str, list] = {}
        self.timeout_ms: int | None = None
        self.main_frame = SimpleNamespace(url=url, name="")
        self.frames = [self.main_frame]

    def set_default_timeout(self, timeout_ms: int) -> None:
        self.timeout_ms = timeout_ms

    def on(self, event: str, callback) -> None:
        self._handlers.setdefault(event, []).append(callback)

    def emit(self, event: str, payload) -> None:
        for callback in self._handlers.get(event, ()):
            callback(payload)

    def is_closed(self) -> bool:
        return self._closed


def _register_fake_page(tmp_path: Path) -> tuple[BrowserManager, _FakePage, dict]:
    manager = BrowserManager(tmp_path)
    page = _FakePage()
    browser_id = "browser-test-1"
    manager._browsers[browser_id] = _Browser(
        context=SimpleNamespace(pages=[page]),
        browser=None,
        browser_id=browser_id,
        owned=True,
        headless=True,
    )
    record = manager._register(page, browser_id, owned=True)
    return manager, page, manager._target(record)


@pytest.mark.asyncio
async def test_console_captures_pageerror_and_location_url(tmp_path):
    manager, page, target = _register_fake_page(tmp_path)

    page.emit(
        "console",
        SimpleNamespace(
            type="error",
            text="Failed to load resource: the server responded with a status of 404 (Not Found)",
            location={"url": "http://127.0.0.1:8080/favicon.ico", "lineNumber": 0, "columnNumber": 0},
        ),
    )
    page.emit(
        "console",
        SimpleNamespace(
            type="log",
            text="reach-ready",
            location={"url": "", "lineNumber": 0, "columnNumber": 0},
        ),
    )
    page.emit(
        "pageerror",
        SimpleNamespace(name="TypeError", message="Cannot read properties of undefined (reading 'click')"),
    )
    page.emit(
        "pageerror",
        RuntimeError("ReferenceError: missingFn is not defined"),
    )

    response = await manager.action(target, "console", {})

    assert response["status"] == "completed"
    assert response["action"] == "console"
    assert response["pageerror_captured"] is True
    assert response["errors_dropped"] == 0

    entries = response["result"]
    assert isinstance(entries, list)
    assert len(entries) == 4

    assert entries[0]["type"] == "error"
    assert "404" in entries[0]["text"]
    assert entries[0]["url"] == "http://127.0.0.1:8080/favicon.ico"
    assert isinstance(entries[0]["timestamp"], float)

    assert entries[1]["type"] == "log"
    assert entries[1]["text"] == "reach-ready"
    assert "url" not in entries[1]
    assert isinstance(entries[1]["timestamp"], float)

    assert entries[2]["type"] == "pageerror"
    assert entries[2]["text"] == "TypeError: Cannot read properties of undefined (reading 'click')"
    assert isinstance(entries[2]["timestamp"], float)

    assert entries[3]["type"] == "pageerror"
    assert entries[3]["text"] == "ReferenceError: missingFn is not defined"
    assert isinstance(entries[3]["timestamp"], float)

    frames_response = await manager.action(target, "frames", {})
    assert "pageerror_captured" not in frames_response
    assert "errors_dropped" not in frames_response


@pytest.mark.asyncio
async def test_pageerror_does_not_double_prefix_error_name(tmp_path):
    manager, page, target = _register_fake_page(tmp_path)

    page.emit(
        "pageerror",
        SimpleNamespace(name="SyntaxError", message="SyntaxError: Unexpected token '<'"),
    )
    page.emit(
        "console",
        SimpleNamespace(type="warning", text="no location attribute"),
    )

    response = await manager.action(target, "console", {})
    assert response["pageerror_captured"] is True
    assert response["errors_dropped"] == 0
    assert response["result"][0]["text"] == "SyntaxError: Unexpected token '<'"
    assert response["result"][1]["type"] == "warning"
    assert "url" not in response["result"][1]


@pytest.mark.asyncio
async def test_console_and_pageerror_buffer_is_bounded_to_100_entries(tmp_path):
    manager, page, target = _register_fake_page(tmp_path)

    for idx in range(70):
        page.emit("console", SimpleNamespace(type="log", text=f"msg-{idx}", location={}))
    for idx in range(50):
        page.emit("pageerror", RuntimeError(f"err-{idx}"))

    response = await manager.action(target, "console", {})
    entries = response["result"]

    assert response["pageerror_captured"] is True
    assert response["errors_dropped"] == 0
    assert len(entries) == 100
    assert entries[0]["type"] == "log"
    assert entries[0]["text"] == "msg-20"
    assert entries[-1]["type"] == "pageerror"
    assert entries[-1]["text"] == "err-49"


@pytest.mark.asyncio
async def test_console_ring_buffer_tracks_dropped_errors(tmp_path):
    manager, page, target = _register_fake_page(tmp_path)

    page.emit("pageerror", RuntimeError("early uncaught boom"))
    for idx in range(100):
        page.emit("console", SimpleNamespace(type="log", text=f"log-{idx}", location={}))

    response = await manager.action(target, "console", {})
    assert response["pageerror_captured"] is True
    assert response["errors_dropped"] == 1
    assert len(response["result"]) == 100
    assert all(entry["type"] == "log" for entry in response["result"])

    # Evicting a console.error entry also increments errors_dropped.
    page.emit("console", SimpleNamespace(type="error", text="early console error", location={}))
    for idx in range(100):
        page.emit("console", SimpleNamespace(type="log", text=f"later-{idx}", location={}))

    response_after_console_error = await manager.action(target, "console", {})
    assert response_after_console_error["errors_dropped"] == 2

    # Evicting only non-error console logs leaves errors_dropped at 0.
    clean_manager, clean_page, clean_target = _register_fake_page(tmp_path / "clean")
    for idx in range(120):
        clean_page.emit("console", SimpleNamespace(type="log", text=f"clean-{idx}", location={}))

    clean_response = await clean_manager.action(clean_target, "console", {})
    assert clean_response["pageerror_captured"] is True
    assert clean_response["errors_dropped"] == 0
    assert len(clean_response["result"]) == 100


@pytest.mark.asyncio
async def test_console_entry_truncates_oversized_text_and_url(tmp_path):
    manager, page, target = _register_fake_page(tmp_path)

    page.emit(
        "console",
        SimpleNamespace(
            type="error",
            text="x" * 10_000,
            location={"url": "https://example.test/" + ("a" * 3_000)},
        ),
    )
    page.emit("pageerror", RuntimeError("y" * 10_000))

    entries = (await manager.action(target, "console", {}))["result"]
    assert len(entries[0]["text"]) == 8192
    assert len(entries[0]["url"]) == 2048
    assert len(entries[1]["text"]) == 8192


def test_release_version_consistency():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = pyproject["project"]["version"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", version), f"Expected X.Y.Z semver, got {version!r}"
    assert amplifier_reach.__version__ == version

    manifest = json.loads((ROOT / "common/amplifier_reach/extension/manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == version

    smart_tool = (ROOT / "common/amplifier_reach/SMART_TOOL.md").read_text(encoding="utf-8")
    assert re.search(rf"^version:\s*{re.escape(version)}\s*$", smart_tool, re.MULTILINE)

    build_helper = (ROOT / "platforms/macos/amplifier_reach_macos/build_helper.py").read_text(encoding="utf-8")
    assert f'"CFBundleShortVersionString": "{version}"' in build_helper
    assert f'"CFBundleVersion": "{version}"' in build_helper

    package_app = (ROOT / "platforms/macos/package_app.py").read_text(encoding="utf-8")
    assert f'parser.add_argument("--version", default="{version}")' in package_app

    uv_lock = (ROOT / "uv.lock").read_text(encoding="utf-8")
    assert f'name = "amplifier-smart-tool-reach"\nversion = "{version}"' in uv_lock
