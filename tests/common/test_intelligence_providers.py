import json
from types import SimpleNamespace

import pytest
from amplifier_reach import intelligence as intel
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.providers.computer import Geometry, execute_provider_actions, normalize
from amplifier_reach.providers.decisions import DecisionCache
from amplifier_reach.providers.support import safe_error


def test_no_default_task_caps_and_explicit_optional_budgets():
    assert intel._limits(None) == {"max_seconds": None, "max_actions": None, "max_decisions": None}
    assert intel._limits({"max_seconds": None, "max_actions": 3})["max_actions"] == 3
    for limits in ({"max_actions": 0}, {"max_seconds": float("inf")}, {"max_actions": 1.5}):
        with pytest.raises(intel.IntelligenceError):
            intel._limits(limits)


@pytest.mark.asyncio
async def test_task_has_no_old_duration_or_action_limit(monkeypatch):
    elapsed = 0
    calls = []

    async def execute(method, params):
        calls.append(method)
        return {"text": "still valid"}

    async def run(_selection, tools, _prompt, _instructions, limit, _state):
        nonlocal elapsed
        assert limit is None
        by_name = {tool.name: tool for tool in tools}
        for _ in range(40):
            elapsed += 20
            await by_name["reach_observe"].handler({}, None)
        await by_name["submit_result"].handler(
            {"status": "completed", "summary": "read", "evidence": "still valid"}, None
        )
        return {"state": "success"}

    monkeypatch.setattr(intel, "time", SimpleNamespace(monotonic=lambda: elapsed))
    monkeypatch.setattr(intel, "_run_agent", run)
    result = await intel.perform("observe", {"id": "target"}, execute)
    assert result["status"] == "completed"
    assert result["tool_calls"] == 40
    assert result["elapsed_seconds"] == 800


@pytest.mark.asyncio
async def test_human_interrupt_fences_late_model_actions(monkeypatch):
    calls = []

    async def execute(method, params):
        calls.append(method)
        raise AmplifierReachError("human_requested", "Human interrupted this operation.")

    async def run(_selection, tools, *_args):
        action = next(t for t in tools if t.name == "reach_action")
        for _ in range(2):
            with pytest.raises(Exception, match="human_requested"):
                await action.handler({"action": "click", "params": {}}, None)
        return {"state": "failure"}

    monkeypatch.setattr(intel, "_run_agent", run)
    result = await intel.perform("click", {"id": "target"}, execute)
    assert calls == ["desktop.action"]
    assert result["error"]["code"] == "human_requested"


@pytest.mark.asyncio
async def test_work_fence_keeps_original_generation_even_after_new_observation(monkeypatch):
    calls = []

    async def execute(method, params):
        calls.append((method, params))
        return {"work": {"incarnation": "same", "generations": {"device": len(calls)}}}

    async def run(_selection, tools, *_args):
        by_name = {t.name: t for t in tools}
        await by_name["reach_observe"].handler({}, None)
        await by_name["reach_observe"].handler({}, None)
        await by_name["reach_action"].handler({"action": "type", "params": {"text": "x"}}, None)
        return {"state": "success"}

    monkeypatch.setattr(intel, "_run_agent", run)
    await intel.perform("type", {"id": "target"}, execute)
    assert calls[-1][1]["work"]["generations"]["device"] == 1


def test_provider_errors_keep_safe_remedy_and_redact_secrets(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "a-private-secret-token")
    error = RuntimeError("Set OPENAI_API_KEY; bad value a-private-secret-token Bearer abc123")
    result = safe_error(error, "openai")
    assert "OPENAI_API_KEY" in result["remedy"]
    assert "a-private-secret-token" not in json.dumps(result)
    assert "abc123" not in json.dumps(result)


def test_geometry_and_modifier_translation_are_explicit():
    geometry = Geometry(1000, 500, 500, 250)
    action, params = normalize(
        "openai", {"type": "click", "x": 400, "y": 100, "button": "left", "keys": ["CTRL", "SHIFT"]}, geometry
    )
    assert action == "click"
    assert params == {"x": 200, "y": 50, "button": "left", "count": 1, "modifiers": ["Control", "Shift"]}
    with pytest.raises(AmplifierReachError, match="outside"):
        normalize("openai", {"type": "move", "x": 1000, "y": 2}, geometry)
    with pytest.raises(AmplifierReachError, match="modifiers"):
        normalize("openai", {"type": "click", "x": 1, "y": 2, "keys": ["Enter"]}, geometry)


def test_anthropic_dispatch_checks_toolset_and_preserves_wheel_units():
    geometry = Geometry(100, 100, 100, 100)
    item = {
        "type": "tool_use",
        "toolset_name": "computer",
        "name": "scroll",
        "input": {"coordinate": [10, 20], "scroll_direction": "down", "scroll_amount": 3, "text": "shift"},
    }
    action, params = normalize("anthropic", item, geometry)
    assert action == "scroll" and params["unit"] == "wheel_clicks" and params["amount"] == 3
    assert params["modifiers"] == ["Shift"]
    item["toolset_name"] = "custom"
    with pytest.raises(AmplifierReachError, match="Only computer"):
        normalize("anthropic", item, geometry)


@pytest.mark.asyncio
async def test_a_picture_that_was_not_taken_fails_the_actions_that_are_the_picture():
    late = {"work": {"incarnation": "a", "generations": {"device": 0}},
            "screenshot_error": {"code": "screenshot_failed", "message": "The page's picture was not taken in time."}}

    async def execute(method, params):
        assert method in {"system.capabilities", "browser.observe"}
        return late if method.endswith("observe") else {}

    target, geometry = {"id": "target", "kind": "browser"}, Geometry(100, 100, 100, 100)
    for name, arguments in (("zoom", {"region": [0, 0, 50, 50]}), ("screenshot", {})):
        item = {"type": "tool_use", "toolset_name": "computer", "name": name, "input": arguments}
        result = await execute_provider_actions("anthropic", [item], target, execute, geometry=geometry)
        # Neither a missing-key failure nor a screenshot reported as done without an image.
        assert result["status"] == "partial" and result["results"][0]["status"] == "failed"
        assert result["results"][0]["error"]["code"] == "screenshot_failed"
    # A provider's wait ends in a picture of the result; without it the wait is not done and nothing follows.
    async def waiting(method, params):
        if method == "control.wait_ready":
            return {"status": "not_started", "code": "reobserve_required",
                    "observation": {"screenshot_error": late["screenshot_error"]} if params["screenshot"] else {}}
        return late if method.endswith("observe") else {}

    result = await execute_provider_actions(
        "openai", [{"type": "wait", "duration": 0}, {"type": "type", "text": "not sent"}], target, waiting, geometry=geometry
    )
    assert result["status"] == "partial" and result["results"][0]["error"]["code"] == "screenshot_failed"
    assert result["results"][1]["error"]["code"] == "prior_action_failed"
    # Without given geometry the picture is where the coordinates come from, so nothing starts.
    with pytest.raises(AmplifierReachError) as missing:
        await execute_provider_actions("openai", [{"type": "screenshot"}], target, execute)
    assert missing.value.code == "screenshot_failed"


@pytest.mark.asyncio
async def test_batch_stops_after_partial_and_accounts_skipped_actions():
    calls = []

    async def execute(method, params):
        calls.append(method)
        if method.endswith("observe"):
            return {"work": {"incarnation": "a", "generations": {"device": 0}}}
        return {"result": {"status": "not_started", "effect": "none", "code": "reobserve_required"}}

    result = await execute_provider_actions(
        "openai",
        [{"type": "click", "x": 1, "y": 2}, {"type": "type", "text": "must not type"}],
        {"id": "target", "kind": "browser"},
        execute,
        geometry=Geometry(100, 100, 100, 100),
    )
    assert result["status"] == "partial"
    assert calls == ["system.capabilities", "browser.observe", "browser.action"]
    assert result["results"][1]["effect"] == "none"
    assert result["results"][1]["error"]["code"] == "prior_action_failed"


@pytest.mark.asyncio
async def test_decision_cache_requires_evidence_revision_and_invalidates(monkeypatch):
    calls = []

    async def run(_selection, tools, *_args):
        calls.append(1)
        await tools[0].handler({"status": "answered", "value": True, "reason": "given input"}, None)
        return {"state": "success", "selection": {"model": "test"}}

    monkeypatch.setattr(intel, "_run_agent", run)
    cache = DecisionCache()
    request = {"kind": "predicate", "question": "Ready?", "input": "ready"}
    evidence = {"target_id": "one", "revision": "observed-a"}
    first = await intel.decide(request, evidence=evidence, cache=cache)
    second = await intel.decide(request, evidence=evidence, cache=cache)
    assert first["fresh_model_call"] is True and second["fresh_model_call"] is False
    assert len(calls) == 1
    await intel.decide(request, evidence={**evidence, "revision": "observed-b"}, cache=cache)
    cache.invalidate()
    await intel.decide(request, evidence=evidence, cache=cache)
    await intel.decide(request, evidence=None, cache=cache)
    await intel.decide(request, evidence=None, cache=cache)
    assert len(calls) == 5


@pytest.mark.asyncio
async def test_durable_task_bound_to_target_and_resumes_known_session(tmp_path, monkeypatch):
    selections = []

    async def run(selection, _tools, *_args):
        selections.append(selection.get("_session_id"))
        selection["_session_ready"]("agent-session")
        return {"state": "success", "session_id": "agent-session"}

    monkeypatch.setattr(intel, "_run_agent", run)

    async def execute(*_):
        return {}

    for _ in range(2):
        await intel.perform("observe", {"id": "a"}, execute, state_dir=tmp_path, task_id="same-task")
    assert selections == [None, "agent-session"]
    with pytest.raises(intel.IntelligenceError, match="different target"):
        await intel.perform("observe", {"id": "b"}, execute, state_dir=tmp_path, task_id="same-task")
    assert not list((tmp_path / "intelligence/tasks").glob("*.lock"))


def test_keypress_is_a_chord_not_mouse_modifiers():
    geometry = Geometry(100, 100, 100, 100)
    assert normalize("openai", {"type": "keypress", "keys": ["CTRL", "A"]}, geometry) == (
        "keys",
        {"keys": "Control+A", "repeat": 1},
    )
    assert normalize("openai", {"type": "keypress", "keys": ["ENTER"]}, geometry)[1]["keys"] == "Enter"


@pytest.mark.asyncio
async def test_older_helper_cannot_silently_ignore_modifiers():
    calls = []

    async def execute(method, params):
        calls.append(method)
        return {}

    result = await execute_provider_actions(
        "openai",
        [{"type": "click", "x": 1, "y": 2, "keys": ["CTRL"]}],
        {"id": "old"},
        execute,
        geometry=Geometry(10, 10, 10, 10),
    )
    assert result["results"][0]["error"]["code"] == "unsupported_input_features"
    assert calls == ["system.capabilities", "desktop.observe"]


@pytest.mark.asyncio
async def test_wait_checks_same_fence_and_stops_promptly(monkeypatch):
    from amplifier_reach.providers import computer

    pauses = []
    calls = []

    async def sleep(seconds):
        pauses.append(seconds)

    async def execute(method, params):
        calls.append((method, params))
        if method.endswith("observe"):
            return {"work": {"incarnation": "one", "generations": {"device": 1}}}
        if method == "control.wait_ready" and pauses:
            raise AmplifierReachError("human_requested", "Stopped this task")
        return {}

    monkeypatch.setattr(computer.asyncio, "sleep", sleep)
    result = await execute_provider_actions(
        "openai",
        [{"type": "wait", "duration": 300}, {"type": "type", "text": "not sent"}],
        {"id": "one"},
        execute,
        geometry=Geometry(10, 10, 10, 10),
    )
    assert pauses == [0.2]
    assert result["results"][0]["error"]["code"] == "human_requested"
    assert result["results"][1]["status"] == "not_started"
    assert all(p["work"]["generations"]["device"] == 1 for m, p in calls if m == "control.wait_ready")


def test_task_identity_ignores_observed_geometry_but_not_process(tmp_path):
    from amplifier_reach.providers.task_state import TaskState

    first = TaskState(tmp_path, "same", {"id": "w", "pid": 1, "title": "before"})
    first.save()
    first.close()
    second = TaskState(tmp_path, "same", {"id": "w", "pid": 1, "title": "after", "geometry": {"x": 2}})
    second.close()
    with pytest.raises(ValueError, match="different target"):
        TaskState(tmp_path, "same", {"id": "w", "pid": 2})


@pytest.mark.asyncio
async def test_partial_physical_activity_waits_then_replans_without_replaying(monkeypatch):
    calls = []
    old_work = {"incarnation": "same", "generations": {"device": 0, "one": 0}}

    async def execute(method, params):
        calls.append((method, params))
        if method.endswith("observe"):
            return {"work": old_work, "text": "fresh"}
        if method.endswith("action") and params["params"]["text"] == "whole original text":
            raise AmplifierReachError(
                "activity_interrupted",
                "Physical input interrupted typing",
                details={"effect": "unknown", "generations": old_work["generations"], "work": old_work},
            )
        if method == "control.wait_ready":
            assert params["work"] == old_work
            return {
                "status": "not_started",
                "code": "reobserve_required",
                "effect": "none",
                "observation": {"text": "whole "},
                "work": old_work,
            }
        return {"delivered": True}

    async def run(_selection, tools, *_args):
        by_name = {tool.name: tool for tool in tools}
        await by_name["reach_observe"].handler({}, None)
        result = await by_name["reach_action"].handler(
            {"action": "type", "params": {"text": "whole original text"}}, None
        )
        payload = json.loads(result[0].text)
        assert payload["prior_action"]["code"] == "activity_interrupted"
        assert payload["observation"]["text"] == "whole "
        await by_name["reach_action"].handler(
            {"action": "type", "params": {"text": "replacement chosen from fresh view"}}, None
        )
        await by_name["reach_observe"].handler({}, None)
        await by_name["submit_result"].handler(
            {"status": "completed", "summary": "replanned", "evidence": "fresh"}, None
        )
        return {"state": "success"}

    monkeypatch.setattr(intel, "_run_agent", run)
    result = await intel.perform("finish typing", {"id": "one"}, execute)
    assert result["status"] == "completed"
    assert result["error"] is None
    assert [p["params"]["text"] for m, p in calls if m.endswith("action")] == [
        "whole original text",
        "replacement chosen from fresh view",
    ]
    assert result["receipts"][1]["effect"] == "unknown"


def test_observation_mapping_preserves_crop_and_full_page_origin():
    from amplifier_reach.providers.computer import observation_geometry

    observation = {
        "target": {"kind": "browser"},
        "screenshot": {"width": 400, "height": 200},
        "geometry": {"target_rect": {"x": 75, "y": 40, "width": 200, "height": 100}},
    }
    cropped = observation_geometry(observation)
    assert cropped.point([100, 50]) == {"x": 125, "y": 65}
    observation["geometry"]["target_rect"].update(x=-20, y=-300, width=800, height=1000)
    observation["screenshot"].update(width=1600, height=2000)
    full_page = observation_geometry(observation)
    assert full_page.point([400, 800]) == {"x": 180, "y": 100}
    # Native monitor/window origins are not offsets inside the bound window.
    native = observation_geometry(
        {
            "target": {"kind": "window"},
            "screenshot": {"width": 400, "height": 200},
            "geometry": {"x": 1000, "y": 300, "width": 200, "height": 100},
        }
    )
    assert native.point([100, 50]) == {"x": 50, "y": 25}


@pytest.mark.asyncio
async def test_missing_report_preserves_receipts_and_names_recovery(monkeypatch):
    async def run(_selection, tools, *_args):
        await next(t for t in tools if t.name == "reach_observe").handler({}, None)
        return {"state": "success"}

    async def execute(*args):
        return {"text": "partial work visible"}

    monkeypatch.setattr(intel, "_run_agent", run)
    result = await intel.perform("inspect", {"id": "one"}, execute)
    assert result["status"] == "partial"
    assert result["receipts"]
    assert "observe" in result["error"]["remedy"]
    assert "task_id" in result["error"]["remedy"]
