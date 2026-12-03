"""One report names this program, others of its name on PATH, and what it reaches."""

import json
import os
import subprocess
import sys
import threading
from contextlib import contextmanager

from amplifier_reach import __version__, installation
from amplifier_reach.client import AmplifierReach
from amplifier_reach.engine import Engine
from amplifier_reach.installation import diagnose, ensure_running, running_notice
from amplifier_reach.server import make_server


class Native:
    def capabilities(self):
        return {"platform": "windows", "native": True, "ready": True}

    def release_inputs(self):
        pass


@contextmanager
def helper(root):
    engine = Engine(root, Native())
    link = engine.store.create_link("diagnose-test", mode="full-computer")
    server = make_server(engine, port=0)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    url = f"http://127.0.0.1:{server.server_port}"
    (root / "local-connection.json").write_text(json.dumps({**link, "url": url}))
    try:
        yield engine, AmplifierReach(url, token=link["token"], device_id=link["device_id"], state_dir=root)
    finally:
        server.shutdown()
        server.server_close()
        worker.join(2)
        engine.close()


def command(folder, name, version):
    """A program on PATH that answers --version, as an installed launcher does."""
    folder.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        path = folder / f"{name}.cmd"
        path.write_text(f"@echo {version}\r\n")
    else:
        path = folder / name
        path.write_text(f"#!/bin/sh\necho {version}\n")
        path.chmod(0o755)
    return path


def codes(report):
    return {(row["code"], row["severity"]) for row in report["findings"]}


def test_report_names_this_program_and_flags_other_versions_on_path(tmp_path, monkeypatch):
    stale = command(tmp_path / "first", "reach", "0.1.1")
    shadowed = command(tmp_path / "second", "amplifier-reach", "0.2.0")
    same = command(tmp_path / "first", "amplifier-reach", __version__)
    command(tmp_path / "second", "reach", "not a version")
    monkeypatch.setenv("PATH", os.pathsep.join([str(tmp_path / "first"), str(tmp_path / "second"), str(tmp_path / "first")]))
    with helper(tmp_path / "state") as (engine, client):
        report = diagnose(client, state_dir=tmp_path / "state")
    assert report["caller"] == {"version": __version__, "command": installation.this_command(),
                                "state_dir": str((tmp_path / "state").resolve())}
    found = {(row["name"], row["version"], row["first_on_path"]) for row in report["commands"]}
    assert found == {("amplifier-reach", __version__, True), ("amplifier-reach", "0.2.0", False),
                     ("reach", "0.1.1", True), ("reach", None, False)}
    # The old program a typed name would run is a problem; an old one further down PATH is a note.
    assert codes(report) == {("stale_command", "problem"), ("stale_command", "note")}
    problem = next(row for row in report["findings"] if row["severity"] == "problem")
    assert str(stale) in problem["message"] and "0.1.1" in problem["message"]
    assert str((tmp_path / "state").resolve()) in problem["repair"] and "not touched" in problem["repair"]
    assert str(shadowed) in next(row for row in report["findings"] if row["severity"] == "note")["message"]
    assert str(same) not in json.dumps(report["findings"])
    assert report["status"] == "attention" and report["ready"] is False
    assert report["helper"]["reachable"] and report["helper"]["version"] == __version__
    assert report["desktop"]["ready"] is True and report["boot"]["now"] and report["target_verified"] is False


def test_clean_installation_is_ok_and_a_missing_helper_is_a_problem_with_a_repair(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    with helper(tmp_path) as (engine, client):
        ready = diagnose(state_dir=tmp_path)
        assert ready["status"] == "ok" and ready["ready"] and ready["findings"] == []
        assert ready["installation"]["running"] and ready["commands"] == []
        assert client.call("caller.diagnose")["status"] == "ok"
    stopped = diagnose(state_dir=tmp_path)
    assert codes(stopped) == {("unreachable", "problem")}
    assert "installation ensure" in stopped["findings"][0]["repair"]
    assert stopped["route"]["detail"] == "refused" and stopped["helper"] == {"reachable": False}
    unlinked = diagnose(state_dir=tmp_path / "never-used")
    assert codes(unlinked) == {("not_linked", "problem")} and not (tmp_path / "never-used").exists()


def test_two_state_folders_with_an_identity_are_pointed_out(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    current, legacy = tmp_path / "current", tmp_path / "legacy"
    for folder in (current, legacy):
        Engine(folder).close()
    monkeypatch.setattr(installation, "default_state_directories", lambda: (current, legacy))
    with helper(tmp_path / "state") as (engine, client):
        report = diagnose(client, state_dir=tmp_path / "state")
    assert codes(report) == {("two_state_folders", "note")} and report["status"] == "ok"
    assert str(legacy) in report["findings"][0]["message"]


def test_cli_diagnose_prints_the_report_and_exits_nonzero_on_a_problem(tmp_path):
    base = [sys.executable, "-m", "amplifier_reach", "--state-dir", str(tmp_path), "--local", "diagnose"]
    environment = {**os.environ, "PATH": str(tmp_path / "empty")}
    with helper(tmp_path):
        ok = subprocess.run(base, capture_output=True, text=True, timeout=60, env=environment)
        assert ok.returncode == 0 and json.loads(ok.stdout)["status"] == "ok"
    stopped = subprocess.run(base, capture_output=True, text=True, timeout=60, env=environment)
    assert stopped.returncode == 1 and json.loads(stopped.stdout)["findings"][0]["code"] == "unreachable"
    assert json.loads(stopped.stderr)["error"]["code"] == "attention"


def test_starting_or_reusing_a_helper_says_that_it_runs_and_how_to_open_its_dashboard(tmp_path):
    notice = running_notice()
    assert "is running" in notice and notice.endswith(" open") and installation.this_command_text() in notice
    with helper(tmp_path):
        assert ensure_running(tmp_path)["message"] == notice
