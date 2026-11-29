"""Check macOS launch compatibility against the installed Playwright driver.

The capture executable only writes argv and exits. No browser or native desktop
is started; signed macOS browser qualification remains a separate check.
"""

import asyncio
import json
import os
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import amplifier_reach.browser as browser_module
import pytest
from amplifier_reach.browser import BrowserError, BrowserManager
from playwright._impl._driver import compute_driver_executable
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright


def disabled_features(arguments):
    values = [
        argument.split("=", 1)[1] for argument in arguments if argument.startswith("--disable-features=")
    ]
    assert values, "The installed driver no longer supplies its expected feature defaults"
    return set(values[-1].split(","))


def without_profile(arguments):
    return [argument for argument in arguments if not argument.startswith("--user-data-dir=")]


@pytest.mark.skipif(os.name == "nt", reason="The argv-capture executable uses a POSIX shebang")
@pytest.mark.asyncio
async def test_owned_browser_args_preserve_actual_driver_defaults(tmp_path, monkeypatch):
    # This compatibility snapshot must be reviewed with a dependency upgrade.
    assert version("playwright") == "1.65.2"
    _, driver = compute_driver_executable()
    assert json.loads((Path(driver).parent / "package.json").read_text())["version"] == "1.65.1"
    captured = tmp_path / "argv.json"
    executable = tmp_path / "capture-browser"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "from pathlib import Path\n"
        f"Path({str(captured)!r}).write_text(json.dumps(sys.argv[1:]))\n"
    )
    executable.chmod(0o755)

    async with async_playwright() as playwright:
        with pytest.raises(PlaywrightError):
            await playwright.chromium.launch_persistent_context(
                str(tmp_path / "baseline"), executable_path=str(executable), headless=False, timeout=5000
            )
        baseline = json.loads(captured.read_text())
        expected_features = disabled_features(baseline) | {"MacAppCodeSignClone"}
        for platform in ("darwin", "linux", "win32"):
            captured.unlink()
            # Replace only Amplifier Reach's sys reference, not the real driver platform.
            monkeypatch.setattr(browser_module, "sys", SimpleNamespace(platform=platform))
            manager = BrowserManager(tmp_path / platform)
            manager._start = AsyncMock(return_value=playwright)
            with pytest.raises(BrowserError, match="launch failed"):
                await asyncio.wait_for(
                    manager.open(executable_path=str(executable), headless=False), timeout=10
                )
            arguments = json.loads(captured.read_text())
            if platform == "darwin":
                assert disabled_features(arguments) == expected_features
                assert "--disable-edgeupdater" in arguments
                assert "--disable-updater-scheduler" in arguments
                # Only the final, complete feature override is added. All other
                # driver defaults, including the updater switches, stay intact.
                added = [
                    arg for arg in arguments if arg not in baseline and not arg.startswith("--user-data-dir=")
                ]
                assert len(added) == 1 and added[0].startswith("--disable-features=")
                assert without_profile([arg for arg in arguments if arg not in added]) == without_profile(
                    baseline
                )
            else:
                assert without_profile(arguments) == without_profile(baseline)


@pytest.mark.asyncio
async def test_connect_does_not_apply_owned_browser_launch_options(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_module, "sys", SimpleNamespace(platform="darwin"))
    page = Mock(url="about:blank", evaluate=AsyncMock(), is_closed=Mock(return_value=False))
    context = Mock(pages=[page], add_init_script=AsyncMock())
    borrowed = Mock(contexts=[context])
    connect = AsyncMock(return_value=borrowed)
    launch = AsyncMock(side_effect=AssertionError("CDP attachment must not launch a browser"))
    manager = BrowserManager(tmp_path)
    manager._start = AsyncMock(
        return_value=SimpleNamespace(
            chromium=SimpleNamespace(connect_over_cdp=connect, launch_persistent_context=launch)
        )
    )
    result = await manager.connect("http://127.0.0.1:9222")
    connect.assert_awaited_once_with("http://127.0.0.1:9222")
    launch.assert_not_awaited()
    assert result["targets"] and all(not target["owned"] for target in result["targets"])
