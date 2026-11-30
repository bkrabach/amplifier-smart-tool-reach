import asyncio
import json
import threading
from dataclasses import dataclass
from types import SimpleNamespace

import pytest
from amplifier_reach import intelligence as intel
from amplifier_reach.caller import CallerOperations
from amplifier_reach.client import AmplifierReach
from amplifier_reach.mcp_server import caller_operations, dispatch
from test_caller_setup import endpoint


def call(name, arguments):
    return {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}


@pytest.mark.asyncio
async def test_standalone_decision_interrupt_needs_no_helper(tmp_path):
    client = AmplifierReach(state_dir=tmp_path)
    operations = caller_operations(client)
    started = asyncio.Event()
    async def decide(*, cancel_event, **kwargs):
        started.set()
        while not cancel_event.is_set():
            await asyncio.sleep(0.01)
        return {"status": "cancelled", "error": {"code": "human_requested"}}
    client.decide = decide
    task = asyncio.create_task(operations.execute("decide", {"request": {}}))
    await started.wait()
    reply = dispatch(client, call("amplifier_reach_interrupt", {}))["result"]
    assert not reply.get("isError"), reply
    receipt = json.loads(reply["content"][0]["text"])
    assert receipt["local_cancellation"]["requested"] == 1
    assert receipt["device_interruption"]["attempted"] is False
    assert (await asyncio.wait_for(task, 2))["status"] == "cancelled"


@pytest.mark.asyncio
async def test_separate_caller_interrupt_reaches_model_wait_and_fresh_attempt_runs(tmp_path):
    with endpoint(tmp_path) as (_, link, client):
        other = AmplifierReach(client.url, token=link["token"], state_dir=tmp_path)
        operations = CallerOperations(client)
        began = asyncio.Event()
        received = []
        async def perform(*, cancel_event, task_id, **kwargs):
            received.append(task_id)
            began.set()
            while not cancel_event.is_set():
                await asyncio.sleep(0.01)
            return {"status": "partial", "calls": [{"request_id": "already-delivered", "effect": "unknown"}],
                    "usage": {"tokens": 7}, "error": {"code": "human_requested"}}
        client.perform = perform
        arguments = {"instruction": "synthetic", "target": {"id": "owned"}, "task_id": "attempt"}
        waiting = asyncio.create_task(operations.execute("perform", arguments))
        await asyncio.wait_for(began.wait(), 2)
        await asyncio.to_thread(other.interrupt, "task:attempt")
        result = await asyncio.wait_for(waiting, 3)
        assert result["calls"][0]["request_id"] == "already-delivered" and result["usage"]["tokens"] == 7
        async def fresh(**kwargs):
            assert not kwargs["cancel_event"].is_set()
            return {"status": "completed"}
        client.perform = fresh
        assert (await operations.execute("perform", arguments))["status"] == "completed"
        assert received == ["attempt"]


@pytest.mark.asyncio
async def test_admitted_old_model_request_cannot_start_after_interrupt(tmp_path):
    client = AmplifierReach(state_dir=tmp_path)
    operations = CallerOperations(client)
    epoch = operations.epoch()
    operations.cancel_local()
    client.decide = lambda **kwargs: pytest.fail("stale request executed")
    result = await operations.execute("decide", {"request": {}}, admitted_epoch=epoch)
    assert result["status"] == "not_started" and result["effect"] == "none"


@pytest.mark.asyncio
async def test_decisions_api_wait_can_be_cancelled_without_device_or_fallback(tmp_path, monkeypatch):
    from amplifier_reach.providers import decisions

    started = asyncio.Event()
    settled = asyncio.Event()
    async def evaluate(*args, **kwargs):
        started.set()
        try:
            await asyncio.Future()
        finally:
            settled.set()
    monkeypatch.setattr(decisions, "evaluate", evaluate)
    event = threading.Event()
    pending = asyncio.create_task(intel.decide({"kind": "predicate", "question": "Synthetic?"},
        config={"provider": "openai", "model": "test", "backend": "openai-decisions"}, state_dir=tmp_path, cancel_event=event))
    await asyncio.wait_for(started.wait(), 2)
    event.set()
    result = await asyncio.wait_for(pending, 2)
    assert settled.is_set()
    assert result["status"] == "cancelled" and result["usage"] is None
    assert result["limits"]["max_seconds"] is None


@pytest.mark.asyncio
async def test_agent_cancellation_preserves_observed_usage_and_terminal_receipt(monkeypatch):
    started = asyncio.Event()
    stop = asyncio.Event()
    @dataclass
    class Terminal:
        state: str = "cancelled"
        usage: object = None
    class Turn:
        async def events(self):
            yield SimpleNamespace(type="usage", payload={"input_tokens": 9})
            started.set()
            await stop.wait()
            yield SimpleNamespace(type="terminal", payload=Terminal())
        async def cancel(self):
            stop.set()
    class Session:
        info = SimpleNamespace(session_id="owned-session")
        async def start_turn(self, value):
            return Turn()
    class Agent:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def create_session(self, value):
            return Session()
    async def create_agent(options):
        return Agent()
    api = SimpleNamespace(create_agent=create_agent, AgentOptions=lambda **kwargs: kwargs,
        SessionOptions=lambda **kwargs: kwargs, TurnInput=lambda **kwargs: kwargs, TextPart=lambda text: text)
    monkeypatch.setattr(intel, "_runtime", lambda: api)
    event = threading.Event()
    pending = asyncio.create_task(intel._run_agent({"provider": "test", "model": "test"}, [], "synthetic", "test", None, None, cancel_event=event))
    await asyncio.wait_for(started.wait(), 2)
    event.set()
    result = await asyncio.wait_for(pending, 2)
    assert result["state"] == "cancelled"
    assert result["usage"] == {"input_tokens": 9}
    assert result["error"]["code"] == "human_requested"
    assert result["session_id"] == "owned-session"


@pytest.mark.parametrize("interrupt_name", ["amplifier_reach_interrupt", "amplifier_reach_call"])
def test_stdio_interrupt_bypasses_busy_model_workers_and_has_no_hidden_queue(monkeypatch, interrupt_name):
    import io
    import queue
    import time

    from amplifier_reach.mcp_server import run

    messages = queue.Queue()
    output = io.StringIO()
    all_started = threading.Event()
    lock = threading.Lock()
    count = 0
    class Client:
        caller_side = True
        async def decide(self, *, cancel_event, **kwargs):
            nonlocal count
            with lock:
                count += 1
                if count == 8:
                    all_started.set()
            while not cancel_event.is_set():
                await asyncio.sleep(0.01)
            return {"status": "cancelled", "error": {"code": "human_requested"}}
        def call(self, *args, **kwargs):
            pytest.fail("standalone decision must not require helper")
    monkeypatch.setattr("sys.stdin", iter(messages.get, None))
    monkeypatch.setattr("sys.stdout", output)
    worker = threading.Thread(target=run, args=(Client(),), daemon=True)
    worker.start()
    try:
        for identifier in range(8):
            message = call("amplifier_reach_decide", {"request": {}})
            message["id"] = identifier
            messages.put(json.dumps(message) + "\n")
        assert all_started.wait(3)
        overflow = call("amplifier_reach_decide", {"request": {}})
        overflow["id"] = "overflow"
        messages.put(json.dumps(overflow) + "\n")
        stop = call(interrupt_name, {"method": "control.stop"} if interrupt_name.endswith("call") else {})
        stop["id"] = "interrupt"
        messages.put(json.dumps(stop) + "\n")
        end = time.monotonic() + 3
        while len(output.getvalue().splitlines()) < 10 and time.monotonic() < end:
            time.sleep(0.01)
        replies = {row["id"]: row for row in map(json.loads, output.getvalue().splitlines())}
        assert len(replies) == 10
        assert replies["overflow"]["result"]["isError"]
        assert "caller_busy" in replies["overflow"]["result"]["content"][0]["text"]
        assert not replies["interrupt"]["result"].get("isError")
        assert count == 8
    finally:
        messages.put(None)
        worker.join(3)
    assert not worker.is_alive()
