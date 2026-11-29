import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import amplifier_reach.browser as browser_module
import pytest
from amplifier_reach.browser import BrowserError, BrowserManager, browser_selection, installed_edge
from amplifier_reach.cli import main


@pytest.mark.parametrize(
    ("platform", "location"),
    [
        ("win32", "machine/Microsoft/Edge/Application/msedge.exe"),
        ("win32", "user/Microsoft/Edge/Application/msedge.exe"),
        ("darwin", "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
        ("linux", "/opt/microsoft/msedge/msedge"),
    ],
)
def test_edge_detection_uses_installed_platform_locations(monkeypatch, platform, location):
    monkeypatch.setattr(browser_module, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setenv("ProgramFiles(x86)", "machine")
    monkeypatch.setenv("ProgramFiles", "machine64")
    monkeypatch.setenv("LOCALAPPDATA", "user")
    expected = str(Path(location))
    monkeypatch.setattr(Path, "is_file", lambda self: str(self) == expected)
    monkeypatch.setattr(browser_module.shutil, "which", lambda name: None)
    assert installed_edge() == expected


def test_linux_edge_on_path_and_absent_edge(monkeypatch):
    monkeypatch.setattr(browser_module, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(Path, "is_file", lambda self: False)
    monkeypatch.setattr(
        browser_module.shutil,
        "which",
        lambda name: "/bin/microsoft-edge-stable" if name == "microsoft-edge-stable" else None,
    )
    assert installed_edge() == "/bin/microsoft-edge-stable"
    monkeypatch.setattr(browser_module.shutil, "which", lambda name: None)
    assert installed_edge() is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("edge", "explicit", "expected_options", "fallback"),
    [
        ("/installed/edge", {}, {"channel": "msedge", "executable_path": "/installed/edge"}, False),
        (None, {}, {}, True),
        ("/installed/edge", {"channel": "chromium"}, {"channel": "chromium"}, False),
        (
            "/installed/edge",
            {"executable_path": "/chosen/browser"},
            {"executable_path": "/chosen/browser"},
            False,
        ),
    ],
)
async def test_open_prefers_edge_but_preserves_explicit_choice(
    tmp_path, monkeypatch, edge, explicit, expected_options, fallback
):
    monkeypatch.setattr(browser_module, "installed_edge", lambda: edge)
    page = Mock(url="about:blank", evaluate=AsyncMock(), is_closed=Mock(return_value=False))
    context = Mock(pages=[page], add_init_script=AsyncMock())
    launch = AsyncMock(return_value=context)
    manager = BrowserManager(tmp_path)
    manager._start = AsyncMock(
        return_value=SimpleNamespace(chromium=SimpleNamespace(launch_persistent_context=launch))
    )
    opened = await manager.open(**explicit)
    options = launch.call_args.kwargs
    assert {key: options[key] for key in ("channel", "executable_path") if key in options} == expected_options
    selection = opened["target"]["browser_selection"]
    assert selection["fallback"] is fallback
    assert manager.targets()[0]["browser_selection"] == selection
    if fallback:
        assert selection["name"] == "Chromium"
        assert "not found" in selection["reason"]


@pytest.mark.asyncio
async def test_edge_launch_failure_is_not_silently_retried_with_chromium(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_module, "installed_edge", lambda: "/installed/edge")
    launch = AsyncMock(side_effect=RuntimeError("Browser policy prevented launch"))
    manager = BrowserManager(tmp_path)
    manager._start = AsyncMock(
        return_value=SimpleNamespace(chromium=SimpleNamespace(launch_persistent_context=launch))
    )
    with pytest.raises(BrowserError, match="Microsoft Edge launch failed"):
        await manager.open()
    assert launch.call_count == 1


def test_setup_reuses_edge_without_download(monkeypatch, capsys):
    monkeypatch.setattr(browser_module, "installed_edge", lambda: "/installed/edge")
    call = Mock(side_effect=AssertionError("setup must not download when Edge is installed"))
    monkeypatch.setattr("amplifier_reach.setup._install", call)
    assert main(["setup", "browser"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["browser_selection"] == browser_selection()
    assert result["downloaded"] is False
    call.assert_not_called()


def test_setup_downloads_only_chromium_when_edge_absent(monkeypatch, capsys):
    monkeypatch.setattr(browser_module, "installed_edge", lambda: None)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", "/preserved/cache")
    call = Mock(return_value=0)
    monkeypatch.setattr("amplifier_reach.setup._install", call)
    assert main(["setup", "browser"]) == 0
    assert call.call_args.args[0][-2:] == ["install", "chromium"]
    assert call.call_args.kwargs["env"]["PLAYWRIGHT_BROWSERS_PATH"] == "/preserved/cache"
    output = capsys.readouterr()
    assert "Microsoft Edge was not found" in json.loads(output.out)["browser_selection"]["reason"]


@pytest.mark.parametrize("override", [None, "explicit-test-browser %s"])
def test_dashboard_prefers_edge_but_respects_browser_environment(monkeypatch, override):
    import webbrowser

    monkeypatch.setattr(browser_module, "installed_edge", lambda: "/installed/edge")
    if override:
        monkeypatch.setenv("BROWSER", override)
    else:
        monkeypatch.delenv("BROWSER", raising=False)
    edge = Mock()
    factory = Mock(return_value=edge)
    default = Mock()
    monkeypatch.setattr(webbrowser, "BackgroundBrowser", factory)
    monkeypatch.setattr(webbrowser, "open", default)
    browser_module.open_dashboard_browser("http://127.0.0.1:7331/")
    if override:
        factory.assert_not_called()
        default.assert_called_once_with("http://127.0.0.1:7331/")
    else:
        factory.assert_called_once_with("/installed/edge")
        edge.open.assert_called_once_with("http://127.0.0.1:7331/")
        default.assert_not_called()
