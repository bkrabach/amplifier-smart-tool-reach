"""Starting the helper at sign-in is off until asked for, and keeps the installation's state."""

import json
import re
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from amplifier_reach import installation
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.installation import autostart, diagnose

PROGRAM = sys.executable  # Selecting the program by hand keeps the test off any installed app.


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A user whose sign-in list is empty and belongs to this test alone."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_CURRENT_DESKTOP"):
        monkeypatch.delenv(name, raising=False)
    value = f"Amplifier Reach test {uuid.uuid4().hex}"
    monkeypatch.setattr(installation, "RUN_VALUE", value)
    yield tmp_path
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, installation.RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, value)
        except OSError:
            pass  # The test already removed it.


def recorded(result):
    if sys.platform == "win32":
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, installation.RUN_KEY) as key:
            return winreg.QueryValueEx(key, installation.RUN_VALUE)[0]
    return Path(result["location"]).read_text()


def test_sign_in_start_is_off_until_enabled_and_off_again_when_disabled(home):
    state = home / "state with space"
    assert autostart(state, executable=PROGRAM) == {
        "status": "disabled", "enabled": False, "mechanism": autostart(state, executable=PROGRAM)["mechanism"],
        "location": autostart(state, executable=PROGRAM)["location"], "state_dir": str(state.resolve())}
    enabled = autostart(state, enable=True, remote=True, executable=PROGRAM)
    assert enabled["status"] == "enabled" and enabled["current"] is True and "pairings" in enabled["message"]
    text = recorded(enabled)
    for part in (PROGRAM, str(state.resolve()), "installation", "ensure", "--remote"):
        assert part in text or part.replace("\\", "\\\\") in text
    assert not state.exists(), "enabling must not create state or start anything"
    # Asked again without the option, the entry is still this installation's and says what it starts.
    again = autostart(state, executable=PROGRAM)
    assert again["current"] is True and again["remote"] is True and again == enabled
    local = autostart(state, enable=True, executable=PROGRAM)
    assert local["current"] is True and local["remote"] is False and "--remote" not in recorded(local)
    elsewhere = autostart(home / "another state", executable=PROGRAM)
    assert elsewhere["enabled"] and elsewhere["current"] is False and "Enable again" in elsewhere["message"]
    disabled = autostart(state, enable=False, executable=PROGRAM)
    assert disabled["status"] == "disabled" and "current" not in disabled
    if sys.platform != "win32":
        assert not Path(enabled["location"]).exists()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux keeps two kinds of sign-in entry")
def test_linux_uses_the_desktop_session_when_there_is_one_and_systemd_otherwise(home, monkeypatch):
    state = home / "state"
    headless = autostart(state, enable=True, executable=PROGRAM)
    unit = Path(headless["location"])
    assert headless["mechanism"] == "linux-systemd-user" and unit.name == "amplifier-reach.service"
    assert "KillMode=process" in unit.read_text() and "WantedBy=default.target" in unit.read_text()
    wanted = unit.parent / "default.target.wants" / unit.name
    assert wanted.is_symlink() and wanted.resolve() == unit
    monkeypatch.setenv("DISPLAY", ":0")
    # Asked from a desktop session, the headless entry is still found.
    assert autostart(state, executable=PROGRAM)["mechanism"] == "linux-systemd-user"
    desktop = autostart(state, enable=True, executable=PROGRAM)
    entry = Path(desktop["location"])
    assert desktop["mechanism"] == "linux-desktop-autostart" and entry.parent.name == "autostart"
    assert entry.read_text().startswith("[Desktop Entry]") and 'Exec="' in entry.read_text()
    assert not unit.exists() and not wanted.is_symlink()
    monkeypatch.delenv("DISPLAY")
    assert autostart(state, enable=False, executable=PROGRAM)["enabled"] is False and not entry.exists()


def quoted_words(line):
    """The double-quoted words of a command line, each backslash pair read as its second character."""
    return [re.sub(r"\\(.)", r"\1", word) for word in re.findall(r'"((?:[^"\\]|\\.)*)"', line)]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux sign-in entries")
def test_linux_entries_deliver_awkward_paths_as_written(home, monkeypatch, tmp_path):
    # The systemd unit: a dollar sign and a percent sign are each written twice, and none stands alone.
    awkward = home / 'state $dir ${HOME} 100% %h "q" `tick` $$ back\\slash'
    unit = autostart(awkward, enable=True, executable=PROGRAM)
    line = next(row for row in recorded(unit).splitlines() if row.startswith("ExecStart="))
    assert "$" not in line.replace("$$", "") and "%" not in line.replace("%%", "")
    assert ([word.replace("$$", "$").replace("%%", "%") for word in quoted_words(line)]
            == installation._sign_in_command(awkward.resolve(), False, PROGRAM))
    # The desktop entry, read as the Desktop Entry Specification says: first the string escapes,
    # of which only these exist, then the quoted words, then the doubled percent sign.
    monkeypatch.setenv("DISPLAY", ":0")
    awkward = home / 'state 100% %h "q" it\'s'
    entry = autostart(awkward, enable=True, executable=PROGRAM)
    line = next(row for row in recorded(entry).splitlines() if row.startswith("Exec="))
    string = re.sub(r"\\(.)", lambda found: {"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}[found.group(1)], line)
    assert [word.replace("%%", "%") for word in quoted_words(string)] == installation._sign_in_command(awkward.resolve(), False, PROGRAM)
    generator = Path("/usr/lib/systemd/user-generators/systemd-xdg-autostart-generator")
    if generator.exists():
        # The reader that systemd-managed desktop sessions use must accept the entry and make a unit of it.
        (tmp_path / "units").mkdir()
        made = subprocess.run([str(generator), *[str(tmp_path / "units")] * 3], capture_output=True, text=True, timeout=30,
                              env={"XDG_CONFIG_HOME": str(home / "config"), "XDG_CONFIG_DIRS": str(home / "none"), "HOME": str(home)})
        assert "Failed to parse" not in made.stderr and list((tmp_path / "units").glob("app-amplifier*autostart.service")), made.stderr
    # Desktop sessions do not read a backslash, dollar sign or backtick alike; refusing changes nothing.
    for mark in ("\\", "$", "`"):
        with pytest.raises(AmplifierReachError) as refused:
            autostart(home / f"state {mark}", enable=True, executable=PROGRAM)
        assert refused.value.code == "unsupported_path"
    assert autostart(awkward, executable=PROGRAM)["current"] is True


def test_a_sign_in_entry_for_another_program_is_a_finding(home, monkeypatch):
    monkeypatch.setenv("PATH", str(home / "empty"))
    autostart(home / "elsewhere", enable=True, executable=PROGRAM)
    report = diagnose(state_dir=home / "state", executable=PROGRAM)
    assert report["autostart"]["enabled"] and report["autostart"]["current"] is False
    stale = [row for row in report["findings"] if row["code"] == "stale_autostart"]
    assert stale and stale[0]["severity"] == "problem" and "autostart --enable" in stale[0]["repair"]
    autostart(home / "state", enable=True, remote=True, executable=PROGRAM)
    assert "stale_autostart" not in {row["code"] for row in diagnose(state_dir=home / "state", executable=PROGRAM)["findings"]}


def test_cli_reads_and_changes_the_sign_in_entry(home):
    base = [sys.executable, "-m", "amplifier_reach", "--state-dir", str(home / "state"), "installation", "autostart",
            "--executable", PROGRAM]
    if sys.platform == "win32":
        pytest.skip("The command line always uses the real sign-in value; the library test covers the registry.")

    def run(*options):
        done = subprocess.run([*base, *options], capture_output=True, text=True, timeout=60)
        return done.returncode, json.loads(done.stdout)

    assert run() == (0, autostart(home / "state", executable=PROGRAM))
    code, enabled = run("--enable")
    assert code == 0 and enabled["status"] == "enabled" and enabled["current"]
    assert run("--disable")[1]["status"] == "disabled"
    refused = subprocess.run([*base[:-3], "inspect", "--enable"], capture_output=True, text=True, timeout=60)
    assert refused.returncode == 1 and json.loads(refused.stderr)["error"]["code"] == "invalid_options"


def test_no_installed_program_is_said_plainly(home, monkeypatch):
    monkeypatch.setattr(installation, "_launcher", lambda executable=None: None)
    with pytest.raises(AmplifierReachError) as missing:
        autostart(home / "state", enable=True)
    assert missing.value.code == "installation_required"
