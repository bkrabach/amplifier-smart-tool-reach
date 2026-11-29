"""Open the existing local dashboard without creating another connection."""

import json
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from amplifier_reach.browser import open_dashboard_browser
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.state import state_directory
from amplifier_reach.transport import request


def _local_url(connection):
    try:
        if not isinstance(connection, dict) or not isinstance(connection.get("url"), str):
            raise ValueError("Invalid local connection")
        url = connection["url"]
        parsed = urlsplit(url)
        valid = (
            parsed.scheme in {"http", "https"}
            and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
            and parsed.username is None
            and parsed.password is None
            and parsed.path in {"", "/"}
            and not parsed.query
            and not parsed.fragment
            and isinstance(connection["token"], str)
            and bool(connection["token"])
        )
        _ = parsed.port
    except (KeyError, TypeError, ValueError):
        valid = False
    if not valid:
        raise AmplifierReachError("invalid_local_connection", "Quit and reopen Amplifier Reach to restore its local connection.")
    return url.rstrip("/")


def open_dashboard(connection):
    """Use the same authenticated, Edge-preferred route at startup and reopen."""
    url = _local_url(connection)
    try:
        opened = open_dashboard_browser(url + "/#" + urlencode({"token": connection["token"]}))
    except Exception:
        raise AmplifierReachError(
            "browser_open_failed", "Amplifier Reach could not open its browser. Try opening Amplifier Reach again."
        ) from None
    if not opened:
        raise AmplifierReachError("browser_open_failed", "Amplifier Reach could not open its browser. Try opening Amplifier Reach again.")
    return {"status": "opened"}


def open_local_dashboard(state_dir=None):
    """Reuse this installation's credential; never pair, resume, or start a server."""
    root = Path(state_dir or state_directory()).expanduser()
    try:
        connection = json.loads((root / "local-connection.json").read_text())
    except (OSError, ValueError):
        raise AmplifierReachError("not_running", "Open Amplifier Reach on this device first, then try again.") from None
    url = _local_url(connection)
    try:
        info = request(
            url,
            "/call",
            {"method": "system.info"},
            token=connection["token"],
            fingerprint=connection.get("fingerprint"),
            timeout=5,
        )
    except AmplifierReachError:
        raise AmplifierReachError(
            "local_connection_unavailable", "Quit and reopen Amplifier Reach to restore its local connection."
        ) from None
    except OSError:
        raise AmplifierReachError("not_running", "Amplifier Reach is not running yet. Open Amplifier Reach and try again.") from None
    if (
        not isinstance(info, dict)
        or not connection.get("device_id")
        or connection["device_id"] != info.get("device_id")
    ):
        raise AmplifierReachError(
            "device_identity_changed", "The local Amplifier Reach connection changed. Quit and reopen Amplifier Reach."
        )
    return open_dashboard(connection)
