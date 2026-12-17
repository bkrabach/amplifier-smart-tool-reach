"""Phase 1 Linux/Ubuntu readiness, symlink refresh, multi-browser discovery, and autostart diagnostics."""

import json
import os
import sys

import pytest
from amplifier_reach import browser_host, installation, updates
from amplifier_reach.client import AmplifierReach
from amplifier_reach_linux.backend import LinuxBackend

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux-only behavior")


def test_refresh_linux_bin_links_updates_stale_sibling_and_preserves_unrelated(tmp_path, monkeypatch):
    install_root = tmp_path / "share" / "amplifier-reach"
    old_bin = install_root / "0.6.2" / "amplifier-reach" / "amplifier-reach"
    new_dir = install_root / "amplifier-reach"
    new_bin = new_dir / "amplifier-reach"
    for binary in (old_bin, new_bin):
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_text("#!/bin/sh\n")
        binary.chmod(0o755)

    home = tmp_path / "home"
    local_bin = home / ".local" / "bin"
    local_bin.mkdir(parents=True)
    stale_link = local_bin / "amplifier-reach"
    stale_link.symlink_to(old_bin)

    xdg_bin = tmp_path / "xdg-bin"
    xdg_bin.mkdir()
    unrelated_target = tmp_path / "other-tool" / "amplifier-reach"
    unrelated_target.parent.mkdir()
    unrelated_target.write_text("#!/bin/sh\n")
    unrelated_link = xdg_bin / "amplifier-reach"
    unrelated_link.symlink_to(unrelated_target)

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_BIN_HOME", str(xdg_bin))

    refreshed = updates._refresh_linux_bin_links(new_dir, log=lambda *_: None)
    assert refreshed == [str(stale_link)]
    assert stale_link.is_symlink() and stale_link.resolve() == new_bin.resolve()
    assert unrelated_link.is_symlink() and unrelated_link.resolve() == unrelated_target.resolve()

    # Regular file in ~/.local/bin must never be replaced.
    stale_link.unlink()
    stale_link.write_text("custom wrapper")
    assert updates._refresh_linux_bin_links(new_dir, log=lambda *_: None) == []
    assert not stale_link.is_symlink() and stale_link.read_text() == "custom wrapper"

    # Dev checkout binary under the same install root must NOT be repointed.
    dev_bin = install_root / "dev-checkout" / "amplifier-reach"
    dev_bin.parent.mkdir(parents=True)
    dev_bin.write_text("#!/bin/sh\n")
    dev_bin.chmod(0o755)
    stale_link.unlink()
    stale_link.symlink_to(dev_bin)
    assert updates._refresh_linux_bin_links(new_dir, log=lambda *_: None) == []
    assert stale_link.resolve() == dev_bin.resolve()

    # Recognized rollback directory binary IS refreshed.
    rb_bin = install_root / "amplifier-reach.rollback-0.6.3" / "amplifier-reach"
    rb_bin.parent.mkdir(parents=True)
    rb_bin.write_text("#!/bin/sh\n")
    rb_bin.chmod(0o755)
    stale_link.unlink()
    stale_link.symlink_to(rb_bin)
    assert updates._refresh_linux_bin_links(new_dir, log=lambda *_: None) == [str(stale_link)]
    assert stale_link.resolve() == new_bin.resolve()


def test_linux_discover_profiles_scans_edge_chrome_and_chromium_in_order(tmp_path, monkeypatch):
    config_root = tmp_path / "config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_root))
    browser_host.reset_edge_data_access_cache()

    def write_local_state(folder_name, profiles):
        root = config_root / folder_name
        root.mkdir(parents=True)
        (root / "Local State").write_text(
            json.dumps({"profile": {"info_cache": {d: {"name": label} for d, label in profiles.items()}}}),
            encoding="utf-8",
        )
        return root

    edge_root = write_local_state("microsoft-edge", {"Default": "Edge Personal"})
    chrome_root = write_local_state("google-chrome", {"Profile 1": "Chrome Work"})
    # Chromium intentionally absent -> skipped quietly.

    found = browser_host.discover_profiles()
    assert [(row["browser"], row["label"], row["profile_directory"]) for row in found] == [
        ("Microsoft Edge", "Edge Personal", "Default"),
        ("Google Chrome", "Chrome Work", "Profile 1"),
    ]
    assert found[0]["user_data_dir"] == str(edge_root)
    assert found[1]["user_data_dir"] == str(chrome_root)

    # Companion storage inside Chrome is associated automatically by profile_holding().
    ext_storage = chrome_root / "Profile 1" / "Local Extension Settings" / browser_host.extension_id()
    ext_storage.mkdir(parents=True)
    identity = "12345678-1234-5678-1234-567812345678"
    (ext_storage / "000001.log").write_bytes(b"prefix-" + identity.encode() + b"-suffix")
    matched = browser_host.profile_holding(identity)
    assert matched is not None and matched["browser"] == "Google Chrome" and matched["label"] == "Chrome Work"

    # Explicit user_data_dir scans only that directory.
    explicit = browser_host.discover_profiles(edge_root)
    assert [row["label"] for row in explicit] == ["Edge Personal"]


def test_linux_wayland_session_detection_and_readiness_remedy(monkeypatch, tmp_path):
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.delenv("DISPLAY", raising=False)
    backend = LinuxBackend(tmp_path)
    caps = backend.capabilities()
    assert caps["wayland_session"] is True
    assert caps["wayland_native"] is False

    client = AmplifierReach("http://127.0.0.1:1", token="tok")

    def fake_call(method, params=None):
        if method == "system.info":
            return {"version": "0.6.4", "access_mode": "full-computer", "protocol": {"name": "amplifier-reach", "version": 1}}
        if method == "system.capabilities":
            return {"native": {**caps, "native_input": True, "capture": True}}
        if method == "browser.profiles":
            return []
        if method == "desktop.targets":
            return []
        raise AssertionError(f"unexpected method {method}")

    monkeypatch.setattr(client, "call", fake_call)
    state = client.readiness(require_native=True)
    assert state["ready"] is False
    assert state["status"] == "needs_setup"
    issue = state["issues"][0]
    assert issue["code"] == "native_readiness_unknown"
    assert issue["wayland_session"] is True
    assert "private desktop" in issue["remedy"].lower()


def test_diagnose_flags_systemd_autostart_on_graphical_linux_desktop(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    for var in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_CURRENT_DESKTOP"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(installation, "_desktop_session", lambda: bool(os.environ.get("WAYLAND_DISPLAY")))

    state_dir = tmp_path / "state"
    # Enable systemd autostart while headless.
    enabled = installation.autostart(state_dir, enable=True, executable=sys.executable)
    assert enabled["mechanism"] == "linux-systemd-user"

    # Headless: no systemd_desktop_autostart note.
    headless_report = installation.diagnose(state_dir=state_dir, executable=sys.executable)
    assert "systemd_desktop_autostart" not in {f["code"] for f in headless_report["findings"]}

    # On a graphical desktop session: note advises switching to desktop autostart.
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    desktop_report = installation.diagnose(state_dir=state_dir, executable=sys.executable)
    notes = [f for f in desktop_report["findings"] if f["code"] == "systemd_desktop_autostart"]
    assert len(notes) == 1 and notes[0]["severity"] == "note"
    assert "--disable" in notes[0]["repair"] and "--enable" in notes[0]["repair"]
