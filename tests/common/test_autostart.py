"""Starting the helper at sign-in is off until asked for, and keeps the installation's state."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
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
    if sys.platform == "win32":
        # Windows allows a sign-in command 260 characters; pytest's own long folder names would use them up.
        tmp_path = Path(tempfile.mkdtemp(prefix="ar")).resolve()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_CURRENT_DESKTOP"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(installation, "_desktop_session", lambda: bool(os.environ.get("DISPLAY")))
    value = f"Amplifier Reach test {uuid.uuid4().hex}"
    monkeypatch.setattr(installation, "RUN_VALUE", value)
    yield tmp_path
    if sys.platform == "win32":
        import winreg

        shutil.rmtree(tmp_path, ignore_errors=True)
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
    assert elsewhere["enabled"] and elsewhere["current"] is False and "disable to remove it" in elsewhere["message"]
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
    # Asked or enabled again from a desktop shell, the entry stays where it is.
    assert autostart(state, executable=PROGRAM)["mechanism"] == "linux-systemd-user"
    assert autostart(state, enable=True, remote=True, executable=PROGRAM)["mechanism"] == "linux-systemd-user"
    assert unit.exists() and not (home / "config/autostart/amplifier-reach.desktop").exists()
    # A unit that nothing wants any more (systemctl --user disable) is not an enabled sign-in start.
    wanted.unlink()
    assert autostart(state, executable=PROGRAM)["status"] == "disabled"
    # Disabled and enabled again, it goes where this session is, and the old unit is gone.
    desktop = autostart(state, enable=True, executable=PROGRAM)
    entry = Path(desktop["location"])
    assert desktop["mechanism"] == "linux-desktop-autostart" and entry.parent.name == "autostart"
    assert entry.read_text().startswith("[Desktop Entry]") and 'Exec="' in entry.read_text()
    assert not unit.exists() and not wanted.is_symlink()
    monkeypatch.delenv("DISPLAY")
    # From a shell outside the desktop session the entry is still found, kept on enable, and removed on disable.
    assert autostart(state, enable=True, executable=PROGRAM)["mechanism"] == "linux-desktop-autostart"
    assert autostart(state, enable=False, executable=PROGRAM)["enabled"] is False and not entry.exists()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="logind")
def test_linux_asks_logind_for_a_desktop_session_when_the_shell_has_no_display(home, monkeypatch, tmp_path):
    monkeypatch.undo()  # The real question, with a stand-in loginctl first on PATH.
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_CURRENT_DESKTOP"):
        monkeypatch.delenv(name, raising=False)
    program = tmp_path / "loginctl"
    monkeypatch.setenv("PATH", str(tmp_path))
    for answer, expected in (("4551", True), ("", False)):
        program.write_text(f"#!/bin/sh\n[ \"$1 $2 $4 $5\" = \"show-user {os.getuid()} -p Display\" ] && echo '{answer}'\n")
        program.chmod(0o755)
        assert installation._desktop_session() is expected
    program.unlink()
    assert installation._desktop_session() is False  # No logind: the shell's own environment decides.
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    assert installation._desktop_session() is True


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
    autostart(awkward, enable=False, executable=PROGRAM)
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


def test_a_sign_in_entry_for_another_state_folder_is_pointed_out_not_called_a_fault(home, monkeypatch):
    monkeypatch.setenv("PATH", str(home / "empty"))
    autostart(home / "elsewhere", enable=True, executable=PROGRAM)
    report = diagnose(state_dir=home / "state", executable=PROGRAM)
    assert report["autostart"]["enabled"] and report["autostart"]["current"] is False
    other = [row for row in report["findings"] if row["code"] == "other_autostart"]
    assert other and other[0]["severity"] == "note"
    assert "autostart --enable" in other[0]["repair"] and "--disable" in other[0]["repair"]
    autostart(home / "state", enable=True, remote=True, executable=PROGRAM)
    assert "other_autostart" not in {row["code"] for row in diagnose(state_dir=home / "state", executable=PROGRAM)["findings"]}


@pytest.mark.skipif(sys.platform == "win32", reason="The entry is a file on these platforms")
def test_an_entry_that_is_not_text_is_reported_and_does_not_end_the_report(home, monkeypatch):
    monkeypatch.setenv("PATH", str(home / "empty"))
    entry = Path(autostart(home / "state", enable=True, executable=PROGRAM)["location"])
    entry.write_bytes(b"bplist00\xff\xfe\x00")
    seen = autostart(home / "state", executable=PROGRAM)
    assert seen["enabled"] and seen["current"] is False
    report = diagnose(state_dir=home / "state", executable=PROGRAM)
    assert report["autostart"]["current"] is False and "caller" in report
    assert autostart(home / "state", enable=False, executable=PROGRAM)["enabled"] is False and not entry.exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="The launch agent is written on macOS")
def test_mac_launch_agent_opens_the_installed_app_quietly(home):
    import plistlib

    app = home / "Applications/Amplifier Reach.app"
    (app / "Contents/Resources").mkdir(parents=True)
    (app / "Contents/Resources/integration.json").write_text(json.dumps({"quiet_start": True}))
    state = home / "state folder"
    enabled = autostart(state, enable=True, remote=True, executable=app)
    agent = Path(enabled["location"])
    assert enabled["mechanism"] == "macos-launch-agent" and agent.parent == home / "Library/LaunchAgents"
    assert plistlib.loads(agent.read_bytes()) == {
        "Label": installation.LAUNCH_AGENT, "RunAtLoad": True, "LimitLoadToSessionType": "Aqua",
        "ProgramArguments": ["/usr/bin/open", "-g", "-a", str(app), "--args", "--quiet", "--state-dir", str(state.resolve()), "--remote"]}
    assert subprocess.run(["plutil", "-lint", str(agent)], capture_output=True).returncode == 0
    assert agent.stat().st_mode & 0o777 == 0o600 and enabled["current"] and enabled["remote"]
    # An app that predates quiet start is refused, and the entry already there can still be read and removed.
    (app / "Contents/Resources/integration.json").write_text("{}")
    with pytest.raises(AmplifierReachError) as old:
        autostart(state, enable=True, executable=app)
    assert old.value.code == "quiet_start_unavailable"
    assert autostart(state, executable=app)["current"] is False
    assert autostart(state, enable=False, executable=app)["enabled"] is False and not agent.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="The Run value is one line of text that others can rewrite")
def test_windows_reads_the_same_command_written_with_other_quotes_as_its_own(home):
    import winreg

    state = home / "state"
    text = recorded(autostart(state, enable=True, remote=True, executable=PROGRAM))

    def rewrite(value):
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, installation.RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, installation.RUN_VALUE, 0, winreg.REG_SZ, value)

    # Every argument in quotation marks, and the drive letter in the other case: the same command.
    words = installation._sign_in_command(state.resolve(), True, PROGRAM)
    rewrite("conhost.exe --headless " + " ".join(f'"{word.swapcase() if word == words[0] else word}"' for word in words))
    assert recorded({}) != text
    same = autostart(state, executable=PROGRAM)
    assert same["current"] is True and same["remote"] is True
    # One more argument, or another state folder, is another command.
    rewrite(text + " --port 9000")
    assert autostart(state, executable=PROGRAM)["current"] is False
    rewrite(text.replace(str(state.resolve()), str((home / "other").resolve())))
    assert autostart(state, executable=PROGRAM)["current"] is False
    assert autostart(state, enable=False, executable=PROGRAM)["enabled"] is False


@pytest.mark.skipif(sys.platform != "win32", reason="The Run value has a documented length limit")
def test_windows_refuses_a_sign_in_command_longer_than_the_run_value_allows(home):
    with pytest.raises(AmplifierReachError) as long:
        autostart(home / ("s" * 200), enable=True, executable=PROGRAM)
    assert long.value.code == "unsupported_path" and "260" in str(long.value)
    assert autostart(home / "state", executable=PROGRAM)["enabled"] is False


def test_cli_reads_and_changes_the_sign_in_entry(home):
    base = [sys.executable, "-m", "amplifier_reach", "--state-dir", str(home / "state"), "installation", "autostart",
            "--executable", PROGRAM]
    if sys.platform == "win32":
        pytest.skip("The command line always uses the real sign-in value; the library test covers the registry.")

    def run(*options):
        # No loginctl on PATH: like the fixture, the command decides from its environment alone.
        done = subprocess.run([*base, *options], capture_output=True, text=True, timeout=60,
                              env={**os.environ, "PATH": str(home / "empty")})
        return done.returncode, json.loads(done.stdout)

    assert run() == (0, autostart(home / "state", executable=PROGRAM))
    code, enabled = run("--enable")
    assert code == 0 and enabled["status"] == "enabled" and enabled["current"]
    assert run("--disable")[1]["status"] == "disabled"
    for options in ([*base[:-3], "inspect", "--enable"], [*base, "--enable", "--port", "9000"], [*base, "--remote"]):
        refused = subprocess.run(options, capture_output=True, text=True, timeout=60, env={**os.environ, "PATH": str(home / "empty")})
        assert refused.returncode == 1 and json.loads(refused.stderr)["error"]["code"] == "invalid_options"
    assert run()[1]["status"] == "disabled"


def test_without_the_program_enabling_is_refused_but_the_entry_can_be_read_and_removed(home, monkeypatch):
    autostart(home / "state", enable=True, executable=PROGRAM)
    monkeypatch.setattr(installation, "_launcher", lambda executable=None: None)
    with pytest.raises(AmplifierReachError) as missing:
        autostart(home / "state", enable=True)
    assert missing.value.code == "installation_required"
    left = autostart(home / "state")
    assert left["enabled"] and left["current"] is False and "disable" in left["message"]
    assert diagnose(state_dir=home / "state")["autostart"]["enabled"] is True
    assert autostart(home / "state", enable=False) == {
        "status": "disabled", "enabled": False, "mechanism": left["mechanism"], "location": left["location"],
        "state_dir": left["state_dir"]}
