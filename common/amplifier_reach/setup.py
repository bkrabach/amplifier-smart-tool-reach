"""Reusable model-free setup operations; adapters only choose arguments."""

import json
import subprocess
import sys
from pathlib import Path

from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.state import state_directory

DESKTOP_PACKAGES = (
    "xvfb", "xauth", "openbox", "xdotool", "xprintidle", "scrot", "xclip",
    "xterm", "xinput", "x11-utils", "x11-xserver-utils", "libgtk-3-0",
)


def _install(argv, **kwargs):
    result = subprocess.run(argv, stdout=sys.stderr, stderr=sys.stderr, **kwargs)
    if result.returncode:
        raise AmplifierReachError(
            "setup_failed",
            "Installation did not complete. Read the installer diagnostic above, correct its prerequisite and retry setup.",
            details={"exit_code": result.returncode, "effect": "partial"},
        )


def setup_browser():
    from amplifier_reach.browser import browser_selection, configure_browser_cache

    selection = browser_selection()
    if not selection["fallback"]:
        return {"status": "ready", "browser_selection": selection, "downloaded": False}
    from playwright._impl._driver import compute_driver_executable, get_driver_env

    from amplifier_reach.node_runtime import NodeRuntimeError, ensure_playwright_nodejs

    configure_browser_cache()
    try:
        ensure_playwright_nodejs(allow_path=False)
    except NodeRuntimeError as exc:
        raise AmplifierReachError(exc.code, exc.message, details=exc.details or None) from exc
    executable, driver = compute_driver_executable()
    env = get_driver_env()
    env.setdefault("PLAYWRIGHT_SKIP_BROWSER_GC", "1")
    _install([str(executable), str(driver), "install", "chromium"], env=env)
    return {"status": "ready", "browser_selection": selection, "downloaded": True}


def setup_linux_desktop():
    if not sys.platform.startswith("linux"):
        raise AmplifierReachError("unsupported", "Run Linux desktop setup on the selected Ubuntu/Linux target.")
    _install(["sudo", "apt-get", "install", "-y", *DESKTOP_PACKAGES])
    return {"status": "ready", "packages": list(DESKTOP_PACKAGES)}


def setup_extension(state_dir=None, *, executable=None):
    from amplifier_reach.browser_host import configure

    root = Path(state_dir or state_directory()).expanduser().resolve()
    try:
        connection = json.loads((root / "local-connection.json").read_text())
    except (OSError, ValueError):
        raise AmplifierReachError(
            "not_running", "Open Amplifier Reach on this device, then run setup extension again."
        ) from None
    return configure(root, connection["url"], executable or sys.executable)


def setup(component, *, state_dir=None, executable=None):
    if component == "browser":
        return setup_browser()
    if component == "linux-desktop":
        return setup_linux_desktop()
    if component == "extension":
        if executable is None and sys.platform == "darwin":
            # On macOS, run Edge manifest registration inside the running Amplifier Reach.app
            # helper so App Data TCC attributes to Amplifier Reach instead of a calling host.
            from amplifier_reach.installation import local_client

            root = Path(state_dir or state_directory()).expanduser().resolve()
            try:
                receipt = local_client(root).call("browser.extension.setup")
                return receipt.get("result", receipt) if isinstance(receipt, dict) else receipt
            except AmplifierReachError as exc:
                if exc.code in {"edge_permission_required", "registration_in_use", "registration_unavailable"}:
                    raise
        return setup_extension(state_dir, executable=executable)
    raise AmplifierReachError("invalid_request", "Choose browser, extension or linux-desktop setup.")
