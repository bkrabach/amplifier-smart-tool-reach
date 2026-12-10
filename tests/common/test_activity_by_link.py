"""Running work, background jobs and the link list say which link is behind them."""

import json
import sys
import threading
import time

from amplifier_reach.client import AmplifierReach
from amplifier_reach.engine import Engine
from amplifier_reach.errors import AmplifierReachError
from test_caller_setup import Native, endpoint

WAIT = [sys.executable, "-c", "import time; time.sleep(30)"]


def linked(client, engine, name, mode="full-computer"):
    link = engine.store.create_link(name, mode=mode)
    return AmplifierReach(client.url, token=link["token"], device_id=link["device_id"], state_dir=engine.store.path), link


def test_running_work_names_the_link_that_started_it(tmp_path):
    with endpoint(tmp_path) as (engine, _, owner):
        codex, link = linked(owner, engine, "Codex CLI")
        outcome = []

        def run():
            try:
                codex.call("process.run", {"argv": WAIT, "timeout": 40}, timeout=60)
            except AmplifierReachError as error:
                outcome.append(error.code)

        worker = threading.Thread(target=run, daemon=True)
        before = time.time()
        worker.start()
        try:
            deadline = time.time() + 15
            while not (activity := owner.call("control.status")["activity"]) and time.time() < deadline:
                time.sleep(0.05)
            assert len(activity) == 1
            entry = activity[0]
            assert entry["link"] == {"id": link["link_id"], "name": "Codex CLI"}
            assert entry["method"] == "process.run" and before <= entry["started"] <= time.time()
            # A browser-only caller reads activity in its own scope and never learns who else is linked.
            engine._running["page-work"] = {"operation": "page-work", "method": "browser.action", "target": {"id": "page"},
                                             "scopes": ["page", "browser"], "state": "working", "started": time.time(),
                                             "link": {"id": link["link_id"], "name": "Codex CLI"}}
            narrow, _ = linked(owner, engine, "Narrow", mode="browser-only")
            seen = narrow.call("control.status")["activity"]
            assert [item["operation"] for item in seen] == ["page-work"] and "link" not in seen[0]
            del engine._running["page-work"]
        finally:
            owner.call("control.stop")
            worker.join(20)
        assert outcome == ["human_requested"] and owner.call("control.status")["activity"] == []


def test_a_background_job_keeps_the_name_of_the_link_that_started_it(tmp_path):
    with endpoint(tmp_path) as (engine, _, owner):
        claude, _ = linked(owner, engine, "Claude Desktop")
        started = claude.call("process.start", {"argv": WAIT}, request_id="named-job")["result"]
        try:
            assert started["started_by"] == "Claude Desktop"
            assert [(job["job"], job["started_by"]) for job in owner.call("control.status")["jobs"]] == [("named-job", "Claude Desktop")]
            # Asking again with the same request reads the same job, whoever asks.
            assert owner.call("process.start", {"argv": WAIT}, request_id="named-job")["result"]["started_by"] == "Claude Desktop"
            assert owner.call("process.status", {"job": "named-job"})["started_by"] == "Claude Desktop"
        finally:
            owner.call("process.cancel", {"job": "named-job"})


def test_the_link_list_says_when_each_link_was_last_used_and_keeps_it_across_a_restart(tmp_path):
    with endpoint(tmp_path) as (engine, _, owner):
        codex, link = linked(owner, engine, "Codex CLI")
        _, idle = linked(owner, engine, "Never used")
        before = time.time()
        codex.call("system.info")
        used = {row["id"]: row["last_used"] for row in owner.call("links.list")}
        assert before <= used[link["link_id"]] <= time.time() and used[idle["link_id"]] is None
        assert "token" not in json.dumps(owner.call("links.list"))
    again = Engine(tmp_path, Native())
    try:
        kept = {row["id"]: row["last_used"] for row in again.call("links.list")}
        assert kept[link["link_id"]] >= before and kept[idle["link_id"]] is None
        # A link that was removed does not stay in what is saved.
        again.store.revoke(link["link_id"])
        again._link_seen_saved = 0.0
        again.for_link(idle["link_id"]).call("system.info")
        assert link["link_id"] not in again.store.get("link_seen")
    finally:
        again.close()
