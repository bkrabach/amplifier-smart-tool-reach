"""Task completion accepts an independent read, never mere input delivery."""

import asyncio
import json
from urllib.parse import quote

import pytest
from amplifier_reach import intelligence as intel
from amplifier_reach.engine import Engine


@pytest.mark.asyncio
async def test_real_browser_query_verifies_submitted_effect_without_extra_observe(tmp_path, monkeypatch):
    engine = Engine(tmp_path, idle_seconds=0)
    calls = []

    async def executor(method, params):
        calls.append((method, params.get("action")))
        return await asyncio.to_thread(engine.call, method, params)

    async def run(_selection, tools, *_args):
        indexed = {tool.name: tool for tool in tools}
        await indexed["reach_observe"].handler({}, None)
        await indexed["reach_action"].handler(
            {"action": "type", "params": {"selector": "input", "text": "9449"}}, None
        )
        await indexed["reach_action"].handler({"action": "click", "params": {"selector": "button"}}, None)
        parts = await indexed["reach_action"].handler(
            {"action": "query", "params": {"selector": "output"}}, None
        )
        receipt = json.loads(parts[0].text)
        observed_text = receipt["result"]["result"]["elements"][0]["text"]
        assert observed_text == "Submitted: 9449"
        await indexed["submit_result"].handler(
            {"status": "completed", "summary": "Submitted the code", "evidence": observed_text}, None
        )
        return {"state": "success", "usage": None}

    monkeypatch.setattr(intel, "_run_agent", run)
    try:
        html = "<input><button onclick=\"document.querySelector('output').textContent='Submitted: '+document.querySelector('input').value\">Submit</button><output></output>"
        opened = await asyncio.to_thread(
            engine.call, "browser.open", {"url": "data:text/html," + quote(html), "headless": True}
        )
        result = await intel.perform(
            "Submit 9449 and verify the result",
            opened["result"]["target"],
            executor,
            config={"images": False},
        )
        assert calls == [
            ("browser.observe", None),
            ("browser.action", "type"),
            ("browser.action", "click"),
            ("browser.action", "query"),
        ]
        assert result["status"] == "completed"
        assert result["verification"] == "model_assessed_after_observation"
        assert result["tool_calls"] == 4
    finally:
        await asyncio.to_thread(engine.close)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "action,operation,expected",
    [
        ("query", {"status": "completed", "effect": "read", "result": {"status": "partial"}}, "completed"),
        ("read", {"status": "completed", "effect": "read"}, "completed"),
        ("tabs", {"status": "completed", "effect": "read"}, "completed"),
        ("click", {"status": "completed", "effect": "delivered"}, "partial"),
        ("click", {"status": "completed", "effect": "read"}, "partial"),
        ("eval", {"status": "completed", "effect": "read"}, "partial"),
        ("query", {"status": "partial", "effect": "read"}, "partial"),
        ("query", {"status": "failed", "effect": "read"}, "partial"),
        ("query", {"status": "not_started", "effect": "none"}, "partial"),
        ("query", {"status": "completed", "effect": "unknown"}, "partial"),
        ("query", {"status": "completed", "effect": "read", "outcome": "unknown"}, "partial"),
        ("retained", {"status": "completed", "effect": "read"}, "partial"),
    ],
)
async def test_readback_requires_known_successful_current_state_read(
    monkeypatch, action, operation, expected
):
    async def executor(_method, _params):
        return operation

    async def run(_selection, tools, *_args):
        indexed = {tool.name: tool for tool in tools}
        try:
            await indexed["reach_action"].handler({"action": action, "params": {}}, None)
        except intel._runtime().ToolOutcomeUnknown:
            assert operation.get("outcome") == "unknown"
        await indexed["submit_result"].handler(
            {"status": "completed", "summary": "Model claims completion", "evidence": "tool response"}, None
        )
        return {"state": "success", "usage": None}

    monkeypatch.setattr(intel, "_run_agent", run)
    result = await intel.perform("Verify effect", {"id": "page", "kind": "browser"}, executor)
    assert result["status"] == expected


@pytest.mark.asyncio
async def test_a_later_mutation_invalidates_an_earlier_readback(monkeypatch):
    async def executor(_method, params):
        return {"status": "completed", "effect": "read" if params["action"] == "query" else "delivered"}

    async def run(_selection, tools, *_args):
        indexed = {tool.name: tool for tool in tools}
        for action in ("query", "click"):
            await indexed["reach_action"].handler({"action": action, "params": {}}, None)
        await indexed["submit_result"].handler(
            {"status": "completed", "summary": "Claim", "evidence": "earlier state"}, None
        )
        return {"state": "success", "usage": None}

    monkeypatch.setattr(intel, "_run_agent", run)
    result = await intel.perform("Change state", {"id": "page", "kind": "browser"}, executor)
    assert result["status"] == "partial"
    assert result["verification"] == "not_observed_after_last_action"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "observation",
    [
        {"status": "failed", "error": {"code": "capture_unavailable"}},
        {"error": {"code": "target_unavailable"}},
        {"request_id": "failed-observation", "result": {"status": "partial", "text": "incomplete"}},
    ],
)
async def test_failed_or_error_observation_cannot_verify_completion(monkeypatch, observation):
    async def executor(_method, _params):
        return observation

    async def run(_selection, tools, *_args):
        indexed = {tool.name: tool for tool in tools}
        await indexed["reach_observe"].handler({}, None)
        await indexed["submit_result"].handler(
            {"status": "completed", "summary": "Claim", "evidence": "failed observation"}, None
        )
        return {"state": "success", "usage": None}

    monkeypatch.setattr(intel, "_run_agent", run)
    result = await intel.perform("Verify effect", {"id": "page", "kind": "browser"}, executor)
    assert result["status"] == "partial"
    assert result["verification"] == "not_observed_after_last_action"
