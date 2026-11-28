"""Exercise the package smoke's cleanup race with real owned directories."""

import errno
import importlib.util
from pathlib import Path

import pytest


@pytest.fixture
def smoke():
    path = Path(__file__).resolve().parents[2] / "scripts" / "smoke_binary.py"
    spec = importlib.util.spec_from_file_location("reach_smoke_cleanup", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_disappearing_child_retries_until_fixture_is_gone(tmp_path, monkeypatch, smoke):
    state = tmp_path / "fixture"
    state.mkdir()
    lock = state / "lockfile"
    lock.touch()
    (state / "remaining").touch()
    remove = smoke.shutil.rmtree
    calls = []

    def racing_remove(path):
        calls.append(path)
        if len(calls) == 1:
            lock.unlink()
            raise FileNotFoundError(errno.ENOENT, "removed concurrently", str(lock))
        remove(path)

    monkeypatch.setattr(smoke.shutil, "rmtree", racing_remove)
    monkeypatch.setattr(smoke.time, "sleep", lambda _: None)
    smoke.remove_fixture(state)
    assert len(calls) == 2
    assert not state.exists()


def test_already_absent_fixture_is_success(tmp_path, smoke):
    smoke.remove_fixture(tmp_path / "absent")


def test_unrelated_failure_is_not_suppressed(tmp_path, monkeypatch, smoke):
    state = tmp_path / "fixture"
    state.mkdir()

    def fail(_):
        raise OSError(errno.EIO, "unrelated disk error")

    monkeypatch.setattr(smoke.shutil, "rmtree", fail)
    with pytest.raises(OSError, match="unrelated disk error"):
        smoke.remove_fixture(state)
    assert state.exists()


def test_missing_child_retry_is_bounded(tmp_path, monkeypatch, smoke):
    state = tmp_path / "fixture"
    state.mkdir()
    calls = []

    def fail(path):
        calls.append(path)
        raise FileNotFoundError(errno.ENOENT, "child keeps disappearing", str(path / "child"))

    monkeypatch.setattr(smoke.shutil, "rmtree", fail)
    monkeypatch.setattr(smoke.time, "sleep", lambda _: None)
    with pytest.raises(FileNotFoundError, match="child keeps disappearing"):
        smoke.remove_fixture(state)
    assert len(calls) == 50
    assert state.exists()
