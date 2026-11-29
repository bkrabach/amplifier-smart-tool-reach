import json

from amplifier_reach.cli import main


def test_help_selects_parsed_command_not_device_name(capsys):
    assert main(["--device", "open", "--help"]) == 0
    top = capsys.readouterr().out
    assert '<skill_content name="amplifier-reach">' in top
    assert main(["--device", "open", "call", "--help"]) == 0
    assert '# amplifier-reach call' in capsys.readouterr().out


def test_install_diagnostics_do_not_corrupt_result_json(monkeypatch, capsys):
    import amplifier_reach.setup as setup

    def install(*args, **kwargs):
        print("installer progress", file=kwargs["stdout"])
        return type("Result", (), {"returncode": 0})()

    monkeypatch.setattr(setup.subprocess, "run", install)
    monkeypatch.setattr(setup.sys, "platform", "linux")
    assert main(["setup", "linux-desktop"]) == 0
    output = capsys.readouterr()
    assert json.loads(output.out)["status"] == "ready"
    assert "installer progress" in output.err
