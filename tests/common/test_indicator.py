import os
import time
from pathlib import Path

from amplifier_reach.indicator import Indicator, read_activity


def test_interrupt_after_completion_cannot_leave_working_indicator(tmp_path):
    status = Indicator(tmp_path)
    status.begin({"id": "selected-window"}, "desktop.action")
    status.update("cancelling")
    assert read_activity(tmp_path)["state"] == "cancelling"
    status.end()
    status.update("cancelling")
    observed = read_activity(tmp_path)
    assert observed["state"] == "idle"
    assert observed["active_operations"] == 0


def test_an_update_that_cannot_be_put_in_place_leaves_no_file_behind(tmp_path, monkeypatch):
    status = Indicator(tmp_path)
    status.begin({"id": "selected-window"}, "desktop.action")

    def refused(self, target):
        raise PermissionError("the file is open in another program")

    monkeypatch.setattr(Path, "replace", refused)
    status.update("cancelling")
    status.end()
    monkeypatch.undo()
    assert list(tmp_path.glob(".activity-*.tmp")) == []
    assert read_activity(tmp_path)["state"] == "working"  # the last update that could be written
    status.update("idle")
    assert read_activity(tmp_path)["state"] == "idle"


def test_update_files_left_by_an_earlier_helper_are_removed_at_start(tmp_path):
    old = tmp_path / ".activity-0123456789abcdef.tmp"
    old.write_text("{}")
    os.utime(old, (time.time() - 3600, time.time() - 3600))
    recent = tmp_path / ".activity-fedcba9876543210.tmp"
    recent.write_text("{}")
    Indicator(tmp_path)
    assert not old.exists()
    assert recent.exists()  # possibly another program's update in progress
