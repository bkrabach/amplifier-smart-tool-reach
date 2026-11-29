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
