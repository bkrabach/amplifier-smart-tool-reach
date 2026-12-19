import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import amplifier_reach.browser as browser_module
import pytest
from amplifier_reach.browser import (
    PROXY_ENV_VAR,
    BrowserError,
    BrowserManager,
    browser_proxy_args,
    browser_selection,
    installed_edge,
)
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
    launcher = Mock(return_value=Mock(poll=Mock(return_value=None)))
    monkeypatch.setattr(browser_module.subprocess, "Popen", launcher)
    selected = Mock(return_value=SimpleNamespace(name="explicit-test-browser", args=["%s"]))
    monkeypatch.setattr(webbrowser, "get", selected)
    assert browser_module.open_dashboard_browser("http://127.0.0.1:7331/")
    assert launcher.call_args.args[0] == [
        "explicit-test-browser" if override else "/installed/edge",
        "http://127.0.0.1:7331/",
    ]
    assert launcher.call_args.kwargs["stdout"] == browser_module.subprocess.DEVNULL
    assert launcher.call_args.kwargs["stderr"] == browser_module.subprocess.DEVNULL
    if override:
        selected.assert_called_once_with(override)
    else:
        selected.assert_not_called()


async def test_failed_browser_launch_reclaims_only_its_new_profile(tmp_path, monkeypatch):
    manager = BrowserManager(tmp_path)
    existing = tmp_path / "browsers/retained/profile"
    existing.mkdir(parents=True)
    (existing / "keep").write_text("existing browser")

    class Chromium:
        async def launch_persistent_context(self, profile, **kwargs):
            from pathlib import Path

            (Path(profile) / "partial").write_text("owned failed launch")
            raise RuntimeError("Executable missing")

    class Driver:
        chromium = Chromium()

    async def start():
        return Driver()

    monkeypatch.setattr(manager, "_start", start)
    with pytest.raises(BrowserError, match="setup browser"):
        await manager.open(executable_path="/missing/browser")
    assert list((tmp_path / "browsers").iterdir()) == [existing.parent]
    assert (existing / "keep").read_text() == "existing browser"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="A browser is started for an X display on Linux only")
async def test_a_browser_for_an_x_display_is_started_for_x11_only(tmp_path, monkeypatch):
    # The helper's own session is a Wayland one. A browser that follows it would open there.
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    manager = BrowserManager(tmp_path)
    launches = []

    class Chromium:
        async def launch_persistent_context(self, profile, **kwargs):
            launches.append(kwargs)
            raise RuntimeError("Executable missing")

    class Driver:
        chromium = Chromium()

    async def start():
        return Driver()

    monkeypatch.setattr(manager, "_start", start)
    with pytest.raises(BrowserError):
        await manager.open(executable_path="/missing/browser", headless=False, display=":41", xauthority="/x/auth")
    with pytest.raises(BrowserError):
        await manager.open(executable_path="/missing/browser")
    for_display, without = launches
    env = for_display["env"]
    assert (env["DISPLAY"], env["XAUTHORITY"], env["XDG_SESSION_TYPE"]) == (":41", "/x/auth", "x11")
    assert "WAYLAND_DISPLAY" not in env
    assert "--ozone-platform=x11" in for_display["args"]
    # A browser without a display of its own is started as before.
    assert "env" not in without and "--ozone-platform=x11" not in without.get("args", [])


def test_dashboard_browser_override_keeps_output_out_of_caller_stream(tmp_path, monkeypatch, capfd):
    import os
    import shlex
    import sys
    import time

    if os.name == "nt":
        pytest.skip("POSIX BROWSER command fixture")
    script = tmp_path / "browser.py"
    received = tmp_path / "url.txt"
    script.write_text(
        'import sys\nfrom pathlib import Path\nprint("launcher stdout")\nprint("launcher stderr",file=sys.stderr)\nPath(sys.argv[1]).write_text(sys.argv[2])\n'
    )
    monkeypatch.setenv("BROWSER", shlex.join([sys.executable, str(script), str(received), "%s"]))
    monkeypatch.setattr(
        browser_module,
        "installed_edge",
        lambda: (_ for _ in ()).throw(AssertionError("Explicit browser wins")),
    )
    assert browser_module.open_dashboard_browser("http://localhost/#synthetic-token")
    # The launcher creates the file before it writes the address into it.
    deadline = time.monotonic() + 10
    while not (received.exists() and received.read_text()) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert received.read_text() == "http://localhost/#synthetic-token"
    output = capfd.readouterr()
    assert not output.out and not output.err


_AMBIENT_PROXY_ENV_VARS = (
    "HTTPS_PROXY",
    "https_proxy",
    "HTTP_PROXY",
    "http_proxy",
    "ALL_PROXY",
    "all_proxy",
)


def _clear_proxy_env(monkeypatch):
    for name in (PROXY_ENV_VAR, "AMPLIFIER_REACH_PROXY_RESOLVE", *_AMBIENT_PROXY_ENV_VARS):
        monkeypatch.delenv(name, raising=False)


def _mock_browser_manager(tmp_path):
    page = Mock(url="about:blank", evaluate=AsyncMock(), is_closed=Mock(return_value=False))
    context = Mock(pages=[page], add_init_script=AsyncMock())
    launch = AsyncMock(return_value=context)
    manager = BrowserManager(tmp_path)
    manager._start = AsyncMock(
        return_value=SimpleNamespace(chromium=SimpleNamespace(launch_persistent_context=launch))
    )
    return manager, launch


@pytest.mark.asyncio
async def test_open_leaves_default_launch_args_untouched_without_proxy(tmp_path, monkeypatch):
    _clear_proxy_env(monkeypatch)
    monkeypatch.setattr(browser_module, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(browser_module, "installed_edge", lambda: None)

    manager, launch = _mock_browser_manager(tmp_path / "plain")
    await manager.open()
    assert "args" not in launch.call_args.kwargs

    # Remote DNS flag alone without an explicit AMPLIFIER_REACH_PROXY must never alter launches.
    monkeypatch.setenv("AMPLIFIER_REACH_PROXY_RESOLVE", "remote")
    assert browser_proxy_args() == []
    manager2, launch2 = _mock_browser_manager(tmp_path / "resolve-only")
    await manager2.open()
    assert "args" not in launch2.call_args.kwargs


@pytest.mark.asyncio
async def test_open_completely_ignores_ambient_proxy_env_vars(tmp_path, monkeypatch):
    _clear_proxy_env(monkeypatch)
    monkeypatch.setattr(browser_module, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(browser_module, "installed_edge", lambda: None)
    monkeypatch.setenv("HTTP_PROXY", "proxy.corp.example:8080")
    monkeypatch.setenv("http_proxy", "http://corp.example:8080")
    monkeypatch.setenv("HTTPS_PROXY", "http://alice:s3cret@proxy:8080")
    monkeypatch.setenv("https_proxy", "http://alice:s3cret@proxy:8443")
    monkeypatch.setenv("ALL_PROXY", "socks5h://127.0.0.1:1080")
    monkeypatch.setenv("all_proxy", "socks5h://127.0.0.1:1081")
    monkeypatch.setenv("AMPLIFIER_REACH_PROXY_RESOLVE", "remote")

    assert browser_proxy_args() == []
    manager, launch = _mock_browser_manager(tmp_path)
    await manager.open()
    assert "args" not in launch.call_args.kwargs


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("env", "expected_args"),
    [
        (
            {"AMPLIFIER_REACH_PROXY": "http://127.0.0.1:1080"},
            ["--proxy-server=http://127.0.0.1:1080"],
        ),
        (
            {"AMPLIFIER_REACH_PROXY": "http://127.0.0.1:1080", "AMPLIFIER_REACH_PROXY_RESOLVE": "remote"},
            [
                "--proxy-server=http://127.0.0.1:1080",
                "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
            ],
        ),
        (
            {"AMPLIFIER_REACH_PROXY": "socks5h://127.0.0.1:1080"},
            [
                "--proxy-server=socks5://127.0.0.1:1080",
                "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
            ],
        ),
        (
            {
                "AMPLIFIER_REACH_PROXY": "http://127.0.0.1:9000",
                "HTTPS_PROXY": "http://alice:s3cret@proxy:8080",
                "HTTP_PROXY": "proxy.corp.example:8080",
                "ALL_PROXY": "socks5h://127.0.0.1:1080",
            },
            ["--proxy-server=http://127.0.0.1:9000"],
        ),
        (
            {"AMPLIFIER_REACH_PROXY": "http://127.0.0.1:8443", "AMPLIFIER_REACH_PROXY_RESOLVE": "REMOTE"},
            [
                "--proxy-server=http://127.0.0.1:8443",
                "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
            ],
        ),
        (
            {"AMPLIFIER_REACH_PROXY": "socks5h://localhost:1080"},
            [
                "--proxy-server=socks5://localhost:1080",
                "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1 , EXCLUDE localhost",
            ],
        ),
    ],
)
async def test_open_passes_proxy_server_and_remote_dns_rules_from_env(tmp_path, monkeypatch, env, expected_args):
    _clear_proxy_env(monkeypatch)
    monkeypatch.setattr(browser_module, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(browser_module, "installed_edge", lambda: None)
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    manager, launch = _mock_browser_manager(tmp_path)
    await manager.open()
    assert launch.call_args.kwargs["args"] == expected_args


@pytest.mark.asyncio
async def test_open_preserves_macos_launch_args_when_proxy_is_configured(tmp_path, monkeypatch):
    _clear_proxy_env(monkeypatch)
    monkeypatch.setattr(browser_module, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(browser_module, "installed_edge", lambda: None)
    monkeypatch.setenv("AMPLIFIER_REACH_PROXY", "socks5h://127.0.0.1:1080")

    manager, launch = _mock_browser_manager(tmp_path)
    await manager.open()
    args = launch.call_args.kwargs["args"]
    assert "--proxy-server=socks5://127.0.0.1:1080" in args
    assert "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1" in args
    assert any(arg.startswith("--disable-features=") for arg in args)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_proxy",
    [
        "file:///tmp/proxy",
        "http://127.0.0.1:1080 --no-sandbox",
        "http://127.0.0.1:badport",
        "http://proxy,evil:1080",
        "http://alice:s3cret@127.0.0.1:1080",
        "http://alice@127.0.0.1:1080",
        "socks5h://:s3cret@127.0.0.1:1080",
    ],
)
async def test_open_rejects_invalid_proxy_without_creating_profile(tmp_path, monkeypatch, bad_proxy):
    _clear_proxy_env(monkeypatch)
    monkeypatch.setenv("AMPLIFIER_REACH_PROXY", bad_proxy)
    manager = BrowserManager(tmp_path)
    start = AsyncMock(side_effect=AssertionError("Invalid proxy must fail before launching Playwright"))
    manager._start = start
    with pytest.raises(BrowserError) as exc:
        await manager.open()
    assert exc.value.code == "invalid_proxy"
    assert "s3cret" not in str(exc.value)
    start.assert_not_awaited()
    assert not (tmp_path / "browsers").exists()
