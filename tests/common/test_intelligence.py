import asyncio
import base64
import io
import json
from types import SimpleNamespace

import pytest
from amplifier_reach import intelligence as intel
from amplifier_reach.errors import AmplifierReachError


def png_data():
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (10, 10), "red").save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "question,value",
    [
        ({"kind": "predicate", "question": "Is it ready?", "input": "ready"}, True),
        ({"kind": "choice", "question": "Which?", "choices": {"a": "first", "b": "second"}}, "b"),
        ({"kind": "score", "question": "How much?", "minimum": 1, "maximum": 5}, 3.5),
    ],
)
async def test_typed_decision_submits_validated_value_and_selected_role(monkeypatch, question, value):
    async def run(selection, tools, *_args):
        assert selection["model"] == "decision-model"
        await tools[0].handler({"status": "answered", "value": value, "reason": "supplied evidence"}, None)
        return {"state": "success", "selection": {"model": "decision-model"}, "usage": None}

    monkeypatch.setattr(intel, "_run_agent", run)
    result = await intel.decide(
        question,
        purpose="routing",
        config={"model": "task-model", "decisions": {"routing": {"model": "decision-model"}}},
    )
    assert result["status"] == "answered"
    assert result["answer"]["value"] == value
    assert result["usage"] is None


@pytest.mark.parametrize(
    "question,answer",
    [
        ({"kind": "predicate", "question": "Ready?"}, {"status": "answered", "value": "true"}),
        (
            {"kind": "choice", "question": "Which?", "choices": {"one": "first"}},
            {"status": "answered", "value": "invented"},
        ),
        (
            {"kind": "score", "question": "Score?", "minimum": 0, "maximum": 10},
            {"status": "answered", "value": 11},
        ),
        (
            {"kind": "score", "question": "Score?", "minimum": 0, "maximum": 10},
            {"status": "answered", "value": True},
        ),
    ],
)
def test_invalid_decision_is_never_coerced_to_valid(question, answer):
    with pytest.raises(intel.IntelligenceError) as error:
        intel._validate_decision(question, answer)
    assert error.value.code == "invalid_decision_result"


@pytest.mark.asyncio
async def test_agent_uses_selected_target_and_requires_readback(monkeypatch):
    calls = []

    async def executor(method, params):
        calls.append((method, params))
        return {"text": "done"}

    async def run(_selection, tools, *_args):
        indexed = {t.name: t for t in tools}
        await indexed["reach_action"].handler({"action": "click", "params": {"selector": "#go"}}, None)
        await indexed["reach_observe"].handler({}, None)
        await indexed["submit_result"].handler(
            {"status": "completed", "summary": "clicked", "evidence": "done text"}, None
        )
        return {"state": "success", "selection": {"provider": "configured", "model": "model"}, "usage": None}

    monkeypatch.setattr(intel, "_run_agent", run)
    target = {"kind": "browser", "id": "only-this-page"}
    result = await intel.perform("click go", target, executor)
    assert result["status"] == "completed"
    assert [c[0] for c in calls] == ["browser.action", "browser.observe"]
    assert all(c[1]["target"] == target for c in calls)
    assert result["verification"] == "model_assessed_after_observation"


@pytest.mark.asyncio
async def test_model_claim_without_readback_is_partial(monkeypatch):
    async def run(_selection, tools, *_args):
        submit = next(t for t in tools if t.name == "submit_result")
        await submit.handler({"status": "completed", "summary": "I did it", "evidence": "none"}, None)
        return {"state": "success", "usage": None}

    monkeypatch.setattr(intel, "_run_agent", run)
    result = await intel.perform("do it", {"id": "window"}, lambda *_: None)
    assert result["status"] == "partial"
    assert result["verification"] == "not_observed_after_last_action"


@pytest.mark.asyncio
async def test_explicit_stop_failure_does_not_auto_resume_or_fallback(monkeypatch):
    attempts = []
    calls = []

    async def executor(method, params):
        calls.append(method)
        error = RuntimeError("stopped")
        error.code = "target_stopped"
        raise error

    async def run(selection, tools, *_args):
        attempts.append(selection["model"])
        with pytest.raises(Exception, match="target_stopped"):
            await next(t for t in tools if t.name == "reach_action").handler(
                {"action": "click", "params": {}}, None
            )
        return {"state": "failure", "usage": None}

    monkeypatch.setattr(intel, "_run_agent", run)
    result = await intel.perform(
        "click",
        {"id": "window"},
        executor,
        config={"roles": {"planning": {"model": "first", "fallbacks": [{"model": "second"}]}}},
    )
    assert attempts == ["first"]
    assert calls == ["desktop.action"]
    assert result["status"] == "partial"


@pytest.mark.asyncio
async def test_action_budget_stops_dispatch(monkeypatch):
    calls = []

    async def executor(method, params):
        calls.append(method)
        return {}

    async def run(_selection, tools, *_args):
        observe = next(t for t in tools if t.name == "reach_observe")
        await observe.handler({}, None)
        with pytest.raises(Exception, match="limit reached"):
            await observe.handler({}, None)
        return {"state": "failure", "usage": None}

    monkeypatch.setattr(intel, "_run_agent", run)
    result = await intel.perform("observe", {"id": "window"}, executor, limits={"max_actions": 1})
    assert len(calls) == 1
    assert result["limit_reached"] is True


@pytest.mark.asyncio
async def test_unsupported_limits_fail_before_runtime(monkeypatch):
    monkeypatch.setattr(intel, "_runtime", lambda: pytest.fail("must not initialize runtime"))
    with pytest.raises(intel.IntelligenceError) as error:
        await intel.decide({"kind": "predicate", "question": "Ready?"}, limits={"max_tokens": 100})
    assert error.value.code == "unsupported_limit"


def test_model_config_precedence_is_explicit_then_environment_then_file(tmp_path, monkeypatch):
    (tmp_path / "models.json").write_text('{"provider":"openai","model":"file-model"}')
    monkeypatch.setenv("AMPLIFIER_REACH_MODEL", "environment-model")
    assert intel.load_config(state_dir=tmp_path)["model"] == "environment-model"
    assert intel.load_config({"model": "explicit-model"}, tmp_path)["model"] == "explicit-model"


@pytest.mark.asyncio
async def test_nested_screenshot_becomes_native_image_part(monkeypatch):
    async def executor(*_args):
        return {"result": {"result": {"mime_type": "image/png", "base64": png_data(), "width": 10}}}

    async def run(_selection, tools, *_args):
        action = next(t for t in tools if t.name == "reach_action")
        parts = await action.handler({"action": "screenshot", "params": {}}, None)
        assert [p.type for p in parts] == ["text", "image"]
        assert png_data() not in parts[0].text
        assert parts[1].data == png_data()
        return {"state": "success", "usage": None}

    monkeypatch.setattr(intel, "_run_agent", run)
    await intel.perform("observe", {"id": "page", "kind": "browser"}, executor, config={"images": True})


@pytest.mark.asyncio
async def test_activity_refresh_replans_without_resume_or_replaying_old_coordinates(monkeypatch):
    calls = []

    async def executor(method, params):
        calls.append((method, params))
        if len(calls) == 1:
            return {
                "result": {
                    "status": "not_started",
                    "code": "reobserve_required",
                    "effect": "none",
                    "observation": {
                        "button": {"x": 80, "y": 90},
                        "screenshot": {"mime_type": "image/png", "base64": png_data()},
                    },
                }
            }
        return {"text": "saved"}

    async def run(_selection, tools, *_args):
        indexed = {t.name: t for t in tools}
        action = indexed["reach_action"]
        parts = await action.handler({"action": "click", "params": {"x": 10, "y": 20}}, None)
        assert "reobserve_required" in parts[0].text
        assert parts[1].type == "image"
        await action.handler({"action": "click", "params": {"x": 80, "y": 90}}, None)
        await indexed["reach_observe"].handler({}, None)
        await indexed["submit_result"].handler(
            {"status": "completed", "summary": "saved", "evidence": "saved text"}, None
        )
        return {"state": "success", "usage": None}

    monkeypatch.setattr(intel, "_run_agent", run)
    result = await intel.perform("save", {"id": "window"}, executor, config={"images": True})
    assert result["status"] == "completed"
    assert [c[0] for c in calls] == ["desktop.action", "desktop.action", "desktop.observe"]
    assert result["receipts"][0]["status"] == "not_started"


@pytest.mark.asyncio
async def test_sustained_activity_waits_without_model_polling_or_stale_action_replay(tmp_path, monkeypatch):
    from amplifier_reach.engine import Engine

    class Native:
        busy = True
        focused = "old field"
        effects = []

        def input_scope(self, *_):
            return "desktop"

        def activity(self, _target):
            return {"desktop_idle_seconds": 0 if self.busy else 100}

        def observe(self, target, screenshot=True):
            return {"target": target, "focused": self.focused}

        def action(self, _target, _action, params):
            self.effects.append(params)
            return {"saved": self.focused}

        def release_inputs(self):
            pass

    native = Native()
    engine = Engine(tmp_path, native, idle_seconds=0.01)
    monkeypatch.setattr(intel, "_IDLE_WAIT_SECONDS", 0.02)
    calls = []
    turns = []

    async def executor(method, params):
        calls.append((method, params))
        return await asyncio.to_thread(engine.call, method, params)

    async def stop_using():
        # The person stops only once a readiness wait has ended with the device still in use: the second wait is
        # asked for after the first has failed. A fixed delay here can end before a slow machine gets that far.
        while sum(method == "control.wait_ready" for method, _ in calls) < 2:
            await asyncio.sleep(0.005)
        native.focused = "field selected by the human"
        native.busy = False

    async def run(_selection, tools, *_args):
        turns.append("one model turn")
        indexed = {tool.name: tool for tool in tools}
        idle = asyncio.create_task(stop_using())
        parts = await indexed["reach_action"].handler({"action": "click", "params": {"x": 10}}, None)
        await idle
        refreshed = json.loads(parts[0].text)
        assert refreshed["code"] == "reobserve_required"
        assert refreshed["effect"] == "none"
        assert refreshed["observation"]["focused"] == native.focused
        assert native.effects == []
        await indexed["reach_action"].handler({"action": "click", "params": {"x": 80}}, None)
        await indexed["reach_observe"].handler({}, None)
        await indexed["submit_result"].handler(
            {"status": "completed", "summary": "saved", "evidence": native.focused}, None
        )
        return {"state": "success", "usage": None}

    monkeypatch.setattr(intel, "_run_agent", run)
    try:
        result = await intel.perform("save", {"id": "window"}, executor, limits={"max_seconds": 2})
        assert result["status"] == "completed"
        assert turns == ["one model turn"]
        assert native.effects == [{"x": 80}]
        assert [params["params"] for method, params in calls if method == "desktop.action"] == [
            {"x": 10},
            {"x": 80},
        ]
        assert sum(receipt.get("code") == "yielded" for receipt in result["receipts"]) >= 2
        assert any(method == "control.wait_ready" for method, _ in calls)
        assert not any(method == "control.resume" for method, _ in calls)
    finally:
        engine.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["target_stopped", "action_outcome_unknown"])
async def test_waiting_task_never_recovers_stop_or_unknown_effect(monkeypatch, failure):
    calls = []

    async def executor(method, params):
        calls.append(method)
        if method == "desktop.action":
            raise AmplifierReachError(
                "yielded", "busy", details={"effect": "none", "generations": {"device": 0, "window": 0}}
            )
        raise AmplifierReachError(failure, "do not retry")

    async def run(_selection, tools, *_args):
        action = next(tool for tool in tools if tool.name == "reach_action")
        with pytest.raises(Exception, match="target_stopped|outcome is unknown"):
            await action.handler({"action": "click", "params": {}}, None)
        return {"state": "failure", "usage": None}

    monkeypatch.setattr(intel, "_run_agent", run)
    result = await intel.perform("save", {"id": "window"}, executor)
    assert result["status"] == "partial"
    assert calls == ["desktop.action", "control.wait_ready"]


@pytest.mark.asyncio
@pytest.mark.parametrize("details", [{}, {"effect": "none"}, {"generations": {"device": 0, "window": 0}}])
async def test_activity_error_without_no_input_and_original_stop_evidence_is_terminal(monkeypatch, details):
    calls = []

    async def executor(method, params):
        calls.append(method)
        raise AmplifierReachError(
            "user_active", "activity needs its original no-input and Stop evidence", details=details
        )

    async def run(_selection, tools, *_args):
        action = next(tool for tool in tools if tool.name == "reach_action")
        with pytest.raises(Exception, match="user_active"):
            await action.handler({"action": "click", "params": {}}, None)
        return {"state": "failure", "usage": None}

    monkeypatch.setattr(intel, "_run_agent", run)
    result = await intel.perform("save", {"id": "window"}, executor)
    assert result["status"] == "partial"
    assert calls == ["desktop.action"]


@pytest.mark.asyncio
@pytest.mark.parametrize("limits", [{"max_actions": 2}, {"max_seconds": 0.04}])
async def test_activity_wait_obeys_action_and_elapsed_limits(monkeypatch, limits):
    calls = []
    elapsed = 0.0

    async def sleep(seconds):
        nonlocal elapsed
        elapsed += seconds

    # Windows timers can wake just before a deadline. Exercise the budget
    # boundary directly instead of depending on a real 40 ms sleep.
    monkeypatch.setattr(intel, "time", SimpleNamespace(monotonic=lambda: elapsed))
    monkeypatch.setattr(intel, "asyncio", SimpleNamespace(sleep=sleep))

    async def executor(method, params):
        calls.append((method, params))
        raise AmplifierReachError(
            "yielded", "still busy", details={"effect": "none", "generations": {"device": 0, "window": 0}}
        )

    async def run(_selection, tools, *_args):
        with pytest.raises(Exception, match="limit reached"):
            await next(tool for tool in tools if tool.name == "reach_action").handler(
                {"action": "click", "params": {}}, None
            )
        return {"state": "failure", "usage": None}

    monkeypatch.setattr(intel, "_run_agent", run)
    result = await intel.perform("save", {"id": "window"}, executor, limits=limits)
    assert result["limit_reached"] is True
    assert result["status"] == "partial"
    assert [method for method, _ in calls] == ["desktop.action", "control.wait_ready"]
    if "max_seconds" in limits:
        assert elapsed == limits["max_seconds"]
    assert all(params.get("wait_seconds", 0) <= limits.get("max_seconds", 120) for _, params in calls)
