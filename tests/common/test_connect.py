"""An assistant on the same computer connects itself with one command and gets its own named, revocable link."""

import io
import json
import os
import shlex
import sys

import pytest
from amplifier_reach.catalog import assistant_guide
from amplifier_reach.cli import main
from amplifier_reach.client import AmplifierReach
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.installation import assistant_prompt, connect, network_addresses
from test_caller_setup import endpoint


def running(tmp_path):
    """A real helper whose local connection file is where an installation keeps it."""
    context = endpoint(tmp_path)
    engine, link, client = context.__enter__()
    (tmp_path / "local-connection.json").write_text(json.dumps({**link, "url": client.url}))
    return context, engine, link, client


def test_observe_only_cli_local_installation_and_remote_connections(tmp_path, capsys, monkeypatch):
    context, engine, local, client = running(tmp_path / "target")
    try:
        state = ["--state-dir", str(tmp_path / "target")]
        assert main([*state, "connect", "--name", "Observer", "--access-mode", "observe-only", "--json"]) == 0
        connected = json.loads(capsys.readouterr().out)
        assert connected["access_mode"] == "observe-only"
        assert "read-only browser and desktop observation" in connected["guide"]
        assert "desktop.observe" in connected["guide"]
        assert "browser.open" not in connected["guide"]
        assert "control.stop" not in connected["guide"]
        assert engine.store.link_mode(connected["link_id"]) == "observe-only"
        assert main([
            *state, "installation", "link", "--name", "Observer integration",
            "--access-mode", "observe-only", "--output-file", str(tmp_path / "integration.json"),
        ]) == 0
        installed = json.loads(capsys.readouterr().out)
        assert installed["access_mode"] == "observe-only"

        engine.store.set("connection", {"url": client.url, "remote": True})
        monkeypatch.setattr("amplifier_reach.installation.network_addresses", lambda: ["127.0.0.1"])
        prompt = engine.call("system.remote_prompt", {"access_mode": "observe-only"})
        assert prompt["access_mode"] == "observe-only"
        assert "read-only observation" in prompt["prompt"]
        # Both remote CLI entry points accept and preserve the limited mode.
        assert main([
            "--state-dir", str(tmp_path / "remote"), "connect", "--name", "Remote Observer",
            "--to", client.url, "--code", prompt["code"], "--access-mode", "observe-only", "--json",
        ]) == 0
        assert json.loads(capsys.readouterr().out)["access_mode"] == "observe-only"
        code = engine.store.new_pairing_code(mode="observe-only")
        assert main([
            "--state-dir", str(tmp_path / "paired"), "pair", client.url,
            "--code", code, "--access-mode", "observe-only",
        ]) == 0
        assert json.loads(capsys.readouterr().out)["access_mode"] == "observe-only"
        assert engine.store.link_mode(local["link_id"]) == "full-computer"
    finally:
        context.__exit__(None, None, None)


def test_connect_gives_the_assistant_its_own_named_link_and_a_guide_it_can_follow(tmp_path, capsys):
    context, engine, local, client = running(tmp_path)
    try:
        assert main(["--state-dir", str(tmp_path), "connect", "--name", "  Codex   CLI "]) == 0
        guide = capsys.readouterr().out
        links = {link["name"]: link for link in engine.store.links()}
        assert links["Codex CLI"]["access_mode"] == "full-computer"
        saved = tmp_path / "assistants" / "codex-cli.json"
        credential = json.loads(saved.read_text())
        assert credential["link_id"] == links["Codex CLI"]["id"] != local["link_id"]
        # The guide names the assistant, never shows its credential, and carries the exact command to use.
        assert '"Codex CLI"' in guide and credential["token"] not in guide and local["token"] not in guide
        assert str(saved) in guide and "amplifier_reach_call" in guide and "--params -" in guide
        if os.name != "nt":
            assert saved.stat().st_mode & 0o777 == 0o600 and saved.parent.stat().st_mode & 0o777 == 0o700
        # What the guide tells the assistant to run works, with that link's own identity.
        assert main(["--connection-file", str(saved), "call", "system.info"]) == 0
        assert json.loads(capsys.readouterr().out)["device_id"] == local["device_id"]
        # Disconnecting that one assistant leaves this device's own link alone.
        engine.store.revoke(credential["link_id"])
        with pytest.raises(AmplifierReachError, match="revoked"):
            AmplifierReach.from_connection_file(saved, state_dir=tmp_path).call("system.info")
        assert client.call("system.info")["device_id"] == local["device_id"]
    finally:
        context.__exit__(None, None, None)


def test_connecting_again_reuses_the_link_and_a_new_scope_updates_in_place_while_disconnect_makes_a_fresh_one(tmp_path):
    context, engine, _, _ = running(tmp_path)
    try:
        first = connect("Claude Desktop", state_dir=tmp_path)
        again = connect("claude desktop", state_dir=tmp_path)
        assert again["link_id"] == first["link_id"] and again["reused"] and not again["updated"] and not first["reused"]
        assert [link["name"] for link in engine.store.links()].count("Claude Desktop") == 1
        narrow = connect("Claude Desktop", state_dir=tmp_path, access_mode="browser-only")
        modes = {link["id"]: link["access_mode"] for link in engine.store.links()}
        assert narrow["link_id"] == first["link_id"] and narrow["reused"] and narrow["updated"]
        assert modes[narrow["link_id"]] == "browser-only"
        assert json.loads((tmp_path / "assistants" / "claude-desktop.json").read_text())["access_mode"] == "browser-only"
        assert "desktop.targets" not in narrow["guide"] and "browser only" in narrow["guide"]
        # Plain repeat connect (omitting --access-mode) preserves a dashboard-selected mode.
        engine.store.update_link(first["link_id"], mode="observe-only")
        preserved = connect("Claude Desktop", state_dir=tmp_path)
        assert preserved["link_id"] == first["link_id"] and preserved["reused"] and not preserved["updated"]
        assert preserved["access_mode"] == "observe-only"
        assert engine.store.link_mode(first["link_id"]) == "observe-only"
        # CLI `connect --name` without `--access-mode` also preserves the live mode.
        assert main(["--state-dir", str(tmp_path), "connect", "--name", "Claude Desktop", "--json"]) == 0
        # Re-expanding explicitly back to full-computer updates in place without breaking the existing credential.
        expanded = connect("Claude Desktop", state_dir=tmp_path, access_mode="full-computer")
        assert expanded["link_id"] == first["link_id"] and expanded["reused"] and expanded["updated"]
        assert engine.store.link_mode(first["link_id"]) == "full-computer"
        engine.store.revoke(expanded["link_id"])
        fresh = connect("Claude Desktop", state_dir=tmp_path, access_mode="browser-only")
        assert fresh["link_id"] != expanded["link_id"] and not fresh["reused"]
        assert "token" not in json.dumps({key: value for key, value in fresh.items() if key != "guide"})
    finally:
        context.__exit__(None, None, None)


def test_connect_falls_back_to_replace_link_against_older_helper_without_link_management(tmp_path, monkeypatch):
    context, engine, _, _ = running(tmp_path)
    try:
        first = connect("Claude Desktop", state_dir=tmp_path, access_mode="full-computer")
        original_acall = engine.acall

        async def legacy_acall(method, params=None, *, request_id=None, access_mode="full-computer"):
            result = await original_acall(method, params, request_id=request_id, access_mode=access_mode)
            if method == "system.info":
                result["protocol"]["features"] = [f for f in result["protocol"]["features"] if f != "link-management"]
            return result

        monkeypatch.setattr(engine, "acall", legacy_acall)
        replaced = connect("Claude Desktop", state_dir=tmp_path, access_mode="browser-only")
        assert replaced["link_id"] != first["link_id"] and not replaced["reused"]
        assert engine.store.link_mode(replaced["link_id"]) == "browser-only"
    finally:
        context.__exit__(None, None, None)


@pytest.mark.parametrize("name", [None, "", "   ", "YOUR NAME", "your name"])
def test_connect_asks_for_the_assistants_own_name(tmp_path, capsys, name):
    context, engine, _, _ = running(tmp_path)
    try:
        before = len(engine.store.links())
        argv = ["--state-dir", str(tmp_path), "connect"] + ([] if name is None else ["--name", name])
        assert main(argv) == 1
        error = json.loads(capsys.readouterr().err)["error"]
        assert error["code"] == "invalid_request" and "--name" in error["message"]
        assert len(engine.store.links()) == before and not (tmp_path / "assistants").exists()
    finally:
        context.__exit__(None, None, None)


def test_the_message_for_any_assistant_names_this_installations_program(capsys):
    prompt = assistant_prompt()
    assert prompt["program"] == os.path.abspath(sys.executable)
    assert prompt["arguments"][-3:] == ["connect", "--name", "YOUR NAME"]
    assert prompt["program"] in prompt["prompt"] and 'connect --name "YOUR NAME"' in prompt["prompt"]
    assert main(["connect", "--prompt"]) == 0
    assert capsys.readouterr().out.strip() == prompt["prompt"]


def test_the_message_carries_a_state_folder_that_is_not_the_usual_one(tmp_path, capsys):
    assert main(["--state-dir", str(tmp_path), "connect", "--prompt", "--json"]) == 0
    arguments = json.loads(capsys.readouterr().out)["arguments"]
    assert arguments[-5:] == ["--state-dir", str(tmp_path.resolve()), "connect", "--name", "YOUR NAME"]
    assert "--state-dir" not in assistant_prompt()["arguments"]


def test_call_reads_its_parameters_from_standard_input(tmp_path, capsys, monkeypatch):
    context, _, local, _ = running(tmp_path)
    try:
        class Stdin:
            buffer = io.BytesIO("\ufeff{\"scope\": \"device\"}\n".encode())

        monkeypatch.setattr(sys, "stdin", Stdin)
        assert main(["--state-dir", str(tmp_path), "--local", "call", "control.status", "--params", "-"]) == 0
        assert json.loads(capsys.readouterr().out)["scope"] == "device"
    finally:
        context.__exit__(None, None, None)


def test_the_guide_writes_commands_for_the_shell_of_its_system():
    common = dict(name="Codex CLI", access_mode="full-computer", device="Office PC")
    windows = assistant_guide(program=[r"C:\Program Files\Amplifier Reach\amplifier-reach.exe"],
                              connection_file=r"C:\Users\someone\AppData\Local\Amplifier Reach\assistants\codex-cli.json",
                              windows=True, **common)
    assert '& "C:\\Program Files\\Amplifier Reach\\amplifier-reach.exe" --connection-file' in windows
    assert "cmd.exe" in windows and "' | & " in windows
    unix = assistant_guide(program=["/Applications/Amplifier Reach.app/Contents/Resources/runner/amplifier-reach"],
                           connection_file="/Users/someone/Library/Application Support/Amplifier Reach/assistants/codex-cli.json",
                           windows=False, **common)
    assert "'/Applications/Amplifier Reach.app/Contents/Resources/runner/amplifier-reach' --connection-file" in unix
    assert "cmd.exe" not in unix and "echo '" in unix
    # The assistants that have their own command for adding a server are given it, quoted for the system's shell.
    lines = {line.split(":")[0].strip(): line.split(": ", 1)[1].strip() for line in unix.splitlines()
             if line.strip().startswith(("Claude Code:", "Codex:", "GitHub Copilot CLI:"))}
    launch = ["/Applications/Amplifier Reach.app/Contents/Resources/runner/amplifier-reach", "--connection-file",
              "/Users/someone/Library/Application Support/Amplifier Reach/assistants/codex-cli.json", "mcp"]
    assert shlex.split(lines["Claude Code"]) == ["claude", "mcp", "add", "--scope", "user", "amplifier-reach", "--", *launch]
    assert shlex.split(lines["Codex"]) == ["codex", "mcp", "add", "amplifier-reach", "--", *launch]
    assert shlex.split(lines["GitHub Copilot CLI"]) == ["copilot", "mcp", "add", "amplifier-reach", "--", *launch]
    assert ('codex mcp add amplifier-reach -- "C:\\Program Files\\Amplifier Reach\\amplifier-reach.exe" --connection-file '
            'C:\\Users\\someone\\AppData\\Local\\Amplifier') not in windows  # a path with a space is quoted whole
    assert 'codex mcp add amplifier-reach -- "C:\\Program Files\\Amplifier Reach\\amplifier-reach.exe" --connection-file "C:\\Users' in windows
    for guide in (windows, unix):
        entry = json.loads(guide[guide.index('   {\n'):guide.index("   If you are one of these")])
        assert entry["amplifier-reach"]["args"][-1] == "mcp" and entry["amplifier-reach"]["args"][0] == "--connection-file"
        assert "Office PC" in guide and "desktop.targets" in guide


def test_an_assistant_on_another_computer_connects_itself_with_the_message_that_computer_gives(
    tmp_path, capsys, monkeypatch
):
    import socket
    from urllib.parse import urlsplit

    context, engine, local, client = running(tmp_path / "target")
    try:
        # The computer to be used accepts other computers; one of its addresses does not answer from here.
        port = urlsplit(client.url).port
        engine.store.set("connection", {"url": client.url, "fingerprint": None, "remote": True})
        monkeypatch.setattr("amplifier_reach.installation.network_addresses", lambda: ["127.0.0.1"])
        message = engine.call("system.remote_prompt", {"access_mode": "full-computer"})
        assert message["expires_in"] == 900 and message["addresses"] == [f"http://127.0.0.1:{port}"]
        arguments = message["arguments"]
        code = arguments[arguments.index("--code") + 1]
        # The message says where to get the program, carries the whole command and no credential.
        assert "releases/latest" in message["prompt"] and "YOUR NAME" in message["prompt"]
        assert " ".join(arguments[3:]) in message["prompt"] and local["token"] not in message["prompt"]
        # The other computer has its own installation and no helper running.
        caller = tmp_path / "caller"
        dead = "http://127.0.0.1:9"  # nothing listens there: the next address is tried
        run = ["--state-dir", str(caller), "connect", "--name", "Codex CLI", "--to", dead, *message["addresses"],
               "--code", code]
        assert main(run) == 0
        guide = capsys.readouterr().out
        shown = f"Codex CLI on {socket.gethostname()}"
        links = {link["name"]: link for link in engine.store.links()}
        assert links[shown]["access_mode"] == "full-computer"
        saved = next((caller / "assistants").glob("codex-cli-at-*.json"))
        credential = json.loads(saved.read_text())
        assert credential["link_id"] == links[shown]["id"] and credential["url"] == message["addresses"][0]
        assert credential["token"] not in guide and str(saved) in guide and "that computer" in guide
        if os.name != "nt":
            assert saved.stat().st_mode & 0o777 == 0o600
        # What the guide tells it to run reaches the other computer through its own link.
        assert main(["--connection-file", str(saved), "call", "system.info"]) == 0
        assert json.loads(capsys.readouterr().out)["device_id"] == local["device_id"]
        # The code worked once.
        assert main(run) != 0
        assert "pairing_expired" in capsys.readouterr().err
        # A browser-only message gives a browser-only link, and a new message ends the code before it.
        first = engine.call("system.remote_prompt")
        second = engine.call("system.remote_prompt")
        old, new = (m["arguments"][m["arguments"].index("--code") + 1] for m in (first, second))
        assert second["access_mode"] == "browser-only"
        assert main(["--state-dir", str(caller), "connect", "--name", "Other", "--to", *second["addresses"],
                     "--code", old]) != 0
        capsys.readouterr()
        assert main(["--state-dir", str(caller), "connect", "--name", "Other", "--to", *second["addresses"],
                     "--code", new, "--json"]) == 0
        assert json.loads(capsys.readouterr().out)["access_mode"] == "browser-only"
        # When no address answers, the assistant is told so and nothing is saved for that name.
        third = engine.call("system.remote_prompt")
        assert main(["--state-dir", str(caller), "connect", "--name", "Nobody", "--to", dead,
                     "--code", third["arguments"][third["arguments"].index("--code") + 1]]) != 0
        assert "None of the addresses answered" in capsys.readouterr().err
        assert not list((caller / "assistants").glob("nobody-*"))
    finally:
        context.__exit__(None, None, None)


def test_the_message_for_another_computer_needs_remote_access_and_full_authority(tmp_path):
    context, engine, local, client = running(tmp_path)
    try:
        engine.store.set("connection", {"url": client.url, "fingerprint": None, "remote": False})
        with pytest.raises(AmplifierReachError) as refused:
            engine.call("system.remote_prompt")
        assert refused.value.code == "remote_access_off"
        narrow = AmplifierReach(client.url, token=client.enroll("narrow", access_mode="browser-only")["token"],
                                state_dir=tmp_path)
        with pytest.raises(AmplifierReachError) as denied:
            narrow.call("system.remote_prompt")
        assert denied.value.code == "access_denied"
    finally:
        context.__exit__(None, None, None)


def test_this_computers_addresses_end_with_its_name_and_hold_no_loopback():
    found = network_addresses()
    import socket

    assert found and found[-1] == socket.gethostname()
    assert not any(address.startswith("127.") or address == "0.0.0.0" for address in found)
    assert len(found) == len(set(found))
