"""Background jobs keep their output and result beyond a call, a caller and the helper."""

import json
import os
import subprocess
import sys
import time

import pytest
from amplifier_reach import jobs
from amplifier_reach.client import AmplifierReach
from amplifier_reach.engine import Engine
from amplifier_reach.errors import AmplifierReachError

PYTHON = sys.executable
# Appends one line per run, so a second run of the same job would be visible.
COUNTED = (
    "import sys,time\n"
    "open(sys.argv[1],'a').write('ran\\n')\n"
    "for i in range(int(sys.argv[2])):\n"
    "    print('out',i,flush=True)\n"
    "    print('err',i,file=sys.stderr,flush=True)\n"
    "    time.sleep(float(sys.argv[3]))\n"
)


@pytest.fixture
def engine(tmp_path):
    engine = Engine(tmp_path / "state")
    yield engine
    for job in engine.call("process.list"):
        engine.call("process.cancel", {"job": job["job"]})
    engine.close()


def ended(engine, job, timeout=20):
    state = engine.call("process.wait", {"job": job, "timeout": timeout})
    assert state["status"] in jobs.ENDED, state
    return state


def alive(pid):
    if os.name == "nt":
        listed = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True)
        return str(pid) in listed.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A finished child of this test process stays visible until it is reaped.
    try:
        return os.waitpid(pid, os.WNOHANG) == (0, 0)
    except ChildProcessError:
        return True


def test_job_output_arrives_in_pieces_and_its_result_is_kept(engine, tmp_path):
    marker = tmp_path / "runs"
    receipt = engine.call("process.start", {"argv": [PYTHON, "-c", COUNTED, str(marker), "4", "0.3"]})
    job = receipt["result"]["job"]
    assert job == receipt["request_id"] and receipt["result"]["status"] == "running"
    assert engine.call("control.status")["jobs"][0]["job"] == job
    pieces, offsets = [], {"stdout_offset": 0, "stderr_offset": 0}
    while True:
        state = engine.call("process.wait", {"job": job, "timeout": 0.4, **offsets})
        offsets = {key: state[key] for key in offsets}
        pieces.append(state["stdout"])
        if state["status"] != "running":
            break
    assert state["status"] == "completed" and state["returncode"] == 0
    assert "".join(pieces).split() == ["out", "0", "out", "1", "out", "2", "out", "3"]
    assert len([piece for piece in pieces if piece]) > 1, "output only arrived at the end"
    # Lines end differently on Windows, so the tail is compared by its words.
    kept = engine.call("process.output", {"job": job, "tail": True, "max_bytes": 8})
    assert kept["stdout"].split()[-2:] == ["out", "3"] and kept["stderr"].split()[-2:] == ["err", "3"]
    assert len(kept["stdout"]) <= 8 and kept["stdout_offset"] == kept["stdout_bytes"]
    assert open(kept["stderr_path"]).read().split() == ["err", "0", "err", "1", "err", "2", "err", "3"]
    assert engine.call("control.status")["jobs"] == []
    assert engine.call("operations.get", {"request_id": job})["result"]["result"]["job"] == job


def test_repeated_submission_returns_the_job_and_never_runs_it_again(engine, tmp_path):
    marker = tmp_path / "runs"
    work = {"argv": [PYTHON, "-c", COUNTED, str(marker), "2", "0.3"]}
    first = engine.call("process.start", work, request_id="build 1/α")
    again = engine.call("process.start", work, request_id="build 1/α")
    assert again["result"]["pid"] == first["result"]["pid"]
    assert ended(engine, "build 1/α")["status"] == "completed"
    assert engine.call("process.start", work, request_id="build 1/α")["result"]["status"] == "completed"
    assert marker.read_text() == "ran\n"
    with pytest.raises(AmplifierReachError) as conflict:
        engine.call("process.start", {"argv": [PYTHON, "-c", "pass"]}, request_id="build 1/α")
    assert conflict.value.code == "request_conflict"
    assert marker.read_text() == "ran\n"


def test_failed_and_unstartable_programs_report_how_they_ended(engine, tmp_path):
    failed = engine.call("process.start", {"argv": [PYTHON, "-c", "import sys;print('partial');sys.exit(3)"]})
    state = ended(engine, failed["result"]["job"])
    assert (state["status"], state["returncode"], state["stdout"].strip()) == ("failed", 3, "partial")
    assert "exited with status 3" in state["message"]
    missing = engine.call("process.start", {"argv": [str(tmp_path / "no-such-program")]})["result"]
    assert missing["status"] == "failed" and "could not be started" in missing["message"]
    assert missing["pid"] is None and "returncode" not in missing
    for bad in ({}, {"argv": []}, {"argv": ["a", 1]}, {"argv": [""]}, {"argv": ["a"], "cwd": 5}):
        with pytest.raises(AmplifierReachError) as refused:
            engine.call("process.start", bad)
        assert refused.value.code == "invalid_request" and refused.value.details["effect"] == "none"
    with pytest.raises(AmplifierReachError) as absent:
        engine.call("process.status", {"job": "never-started"})
    assert absent.value.code == "not_found"


def test_cancel_ends_the_program_and_what_it_started(engine, tmp_path):
    pids = tmp_path / "pids"
    parent = (
        "import os,subprocess,sys,time\n"
        "child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'])\n"
        "open(sys.argv[1],'w').write(f'{os.getpid()} {child.pid}')\n"
        "time.sleep(60)\n"
    )
    job = engine.call("process.start", {"argv": [PYTHON, "-c", parent, str(pids)]})["result"]["job"]
    for _ in range(100):
        if pids.exists() and len(pids.read_text().split()) == 2:
            break
        time.sleep(0.05)
    program, started_by_it = map(int, pids.read_text().split())
    result = engine.call("process.cancel", {"job": job})
    assert result["cancellation"] == "requested" and result["state"]["status"] == "cancelled"
    assert result["state"]["returncode"] != 0
    for _ in range(100):
        if not alive(program) and not alive(started_by_it):
            break
        time.sleep(0.05)
    assert not alive(program) and not alive(started_by_it)
    assert engine.call("process.cancel", {"job": job})["cancellation"] == "not_needed"
    assert engine.call("process.status", {"job": job})["status"] == "cancelled"


def test_interrupt_cancels_jobs_in_its_scope_only(engine):
    sleeper = [PYTHON, "-c", "import time;time.sleep(60)"]
    plain = engine.call("process.start", {"argv": sleeper})["result"]["job"]
    tasked = engine.call("process.start", {"argv": sleeper, "task": "nightly"})["result"]["job"]
    assert [row["job"] for row in engine.call("control.status", {"scope": "task:nightly"})["jobs"]] == [tasked]
    assert engine.call("control.stop", {"scope": "task:nightly"})["jobs"] == [tasked]
    assert ended(engine, tasked)["status"] == "cancelled"
    assert engine.call("process.status", {"job": plain})["status"] == "running"
    assert engine.call("control.stop")["jobs"] == [plain]
    assert ended(engine, plain)["status"] == "cancelled"
    assert "jobs" not in engine.call("control.stop")
    # Interrupt leaves no lock behind: fresh work starts without any Resume.
    fresh = engine.call("process.start", {"argv": [PYTHON, "-c", "print('fresh')"]})["result"]["job"]
    assert ended(engine, fresh)["stdout"].strip() == "fresh"


def test_interrupt_arriving_while_a_job_starts_cancels_it(engine, monkeypatch):
    start = jobs.start

    def start_then_interrupt(root, job_id, params):
        state = start(root, job_id, params)
        engine.store.stop("device")
        return state

    monkeypatch.setattr(jobs, "start", start_then_interrupt)
    with pytest.raises(AmplifierReachError) as stopped:
        engine.call("process.start", {"argv": [PYTHON, "-c", "import time;time.sleep(60)"]}, request_id="late")
    assert stopped.value.code == "human_requested" and stopped.value.details["effect"] == "unknown"
    assert ended(engine, "late")["status"] == "cancelled"


def test_a_lost_runner_is_reported_as_unknown_or_interrupted_never_as_done(engine, tmp_path):
    job = engine.call("process.start", {"argv": [PYTHON, "-c", "import time;time.sleep(60)"]})["result"]
    folder = jobs._folder(engine.store.path, job["job"])
    runner = json.loads((folder / "started.json").read_text())["runner"]
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(runner), "/F"], capture_output=True, check=True)
    else:
        os.kill(runner, 9)
    for _ in range(100):
        state = engine.call("process.status", {"job": job["job"]})
        if state["status"] != "running":
            break
        time.sleep(0.05)
    assert state["status"] == "unknown" and str(job["pid"]) in state["message"]
    assert "returncode" not in state
    assert engine.call("process.cancel", {"job": job["job"]})["cancellation"] == "unavailable"
    # The same record read after a restart of the device: the program cannot have survived.
    record = json.loads((folder / "job.json").read_text())
    (folder / "job.json").write_text(json.dumps({**record, "boot": "an-earlier-boot"}))
    assert jobs.boot_identity()
    state = engine.call("process.wait", {"job": job["job"], "timeout": 5})
    assert state["status"] == "interrupted" and "restarted" in state["message"]
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(job["pid"]), "/T", "/F"], capture_output=True)
    else:
        os.killpg(job["pid"], 9)


def test_a_damaged_record_is_an_unknown_outcome_not_a_missing_job_or_a_second_run(engine, tmp_path):
    marker = tmp_path / "runs"
    work = {"argv": [PYTHON, "-c", COUNTED, str(marker), "1", "0"]}
    engine.call("process.start", work, request_id="lost-record")
    assert ended(engine, "lost-record")["status"] == "completed"
    (jobs._folder(engine.store.path, "lost-record") / "job.json").write_text("")
    for method, params in (("process.status", {"job": "lost-record"}), ("process.start", work)):
        with pytest.raises(AmplifierReachError) as unknown:
            engine.call(method, params, request_id="lost-record")
        assert unknown.value.code == "outcome_unknown" and unknown.value.details["effect"] == "unknown"
    assert marker.read_text() == "ran\n"
    assert engine.call("process.list") == []


def test_remove_and_seven_day_retention(engine):
    running = engine.call("process.start", {"argv": [PYTHON, "-c", "import time;time.sleep(60)"]})["result"]
    old = engine.call("process.start", {"argv": [PYTHON, "-c", "print('old')"]})["result"]["job"]
    recent = engine.call("process.start", {"argv": [PYTHON, "-c", "print('recent')"]})["result"]["job"]
    assert ended(engine, old)["status"] == ended(engine, recent)["status"] == "completed"
    with pytest.raises(AmplifierReachError) as active:
        engine.call("process.remove", {"job": running["job"]})
    assert active.value.code == "job_active"
    eight_days_ago = time.time() - 8 * 24 * 3600
    for folder in (jobs._folder(engine.store.path, old), jobs._folder(engine.store.path, running["job"])):
        for path in folder.iterdir():
            os.utime(path, (eight_days_ago, eight_days_ago))
    engine.call("process.start", {"argv": [PYTHON, "-c", "pass"]}, request_id="next")
    kept = {row["job"] for row in engine.call("process.list")}
    assert old not in kept and {running["job"], recent, "next"} <= kept
    assert engine.call("process.remove", {"job": recent}) == {"job": recent, "removed": True}
    assert recent not in {row["job"] for row in engine.call("process.list")}
    assert not jobs._folder(engine.store.path, recent).exists()


def test_output_never_splits_a_character_that_is_still_arriving(engine, tmp_path):
    job = engine.call("process.start", {"argv": [PYTHON, "-c", "import time;time.sleep(60)"]})["result"]["job"]
    stdout = jobs._folder(engine.store.path, job) / "stdout"
    stdout.write_bytes("añ€😀".encode()[:-2])
    piece = engine.call("process.output", {"job": job})
    assert piece["stdout"] == "añ€" and piece["stdout_offset"] == 6
    stdout.write_bytes("añ€😀!".encode())
    piece = engine.call("process.output", {"job": job, "stdout_offset": piece["stdout_offset"]})
    assert piece["stdout"] == "😀!" and piece["stdout_offset"] == piece["stdout_bytes"] == 11
    assert engine.call("process.output", {"job": job, "max_bytes": 4})["stdout"] == "añ"
    for bad in ({"stdout_offset": -1}, {"stderr_offset": "0"}, {"max_bytes": 3}, {"max_bytes": 2**21}):
        with pytest.raises(AmplifierReachError) as refused:
            engine.call("process.output", {"job": job, **bad})
        assert refused.value.code == "invalid_request"
    with pytest.raises(AmplifierReachError):
        engine.call("process.wait", {"job": job, "timeout": 121})


def test_browser_only_connections_cannot_see_or_run_jobs(engine):
    job = engine.call("process.start", {"argv": [PYTHON, "-c", "import time;time.sleep(60)"]})["result"]["job"]
    for method in ("process.start", "process.status", "process.output", "process.wait", "process.cancel",
                   "process.list", "process.remove"):
        with pytest.raises(AmplifierReachError) as denied:
            engine.call(method, {"job": job, "argv": ["x"]}, access_mode="browser-only")
        assert denied.value.code == "access_denied"
    assert "jobs" not in engine.call("control.status", access_mode="browser-only")
    engine.call("control.stop", access_mode="browser-only")
    assert engine.call("process.status", {"job": job})["status"] == "running"


# A helper in its own process, so that it can be killed while its job runs.
HELPER = (
    "import json,sys\n"
    "from amplifier_reach.engine import Engine\n"
    "from amplifier_reach.server import make_server\n"
    "engine = Engine(sys.argv[1])\n"
    "link = engine.store.create_link('jobs-test', mode='full-computer')\n"
    "server = make_server(engine, port=0)\n"
    "print(json.dumps({'url': f'http://127.0.0.1:{server.server_port}', **link}), flush=True)\n"
    "server.serve_forever()\n"
)


def helper(state):
    process = subprocess.Popen([PYTHON, "-c", HELPER, str(state)], stdout=subprocess.PIPE, text=True)
    link = json.loads(process.stdout.readline())
    return process, AmplifierReach(link["url"], token=link["token"], device_id=link["device_id"], state_dir=state)


def test_job_outlives_its_caller_and_a_killed_helper_and_is_not_run_twice(tmp_path):
    state, marker = tmp_path / "state", tmp_path / "runs"
    work = [PYTHON, "-c", COUNTED, str(marker), "8", "0.4"]
    first, caller = helper(state)
    second = None
    try:
        receipt = caller.start_job(work, request_id="long-build")
        seen = caller.call("process.wait", {"job": "long-build", "timeout": 1})
        assert seen["status"] == "running" and seen["stdout"].startswith("out 0")
        first.kill()  # The helper is gone without any chance to hand the job over.
        first.wait(timeout=10)
        with pytest.raises(AmplifierReachError) as gone:
            caller.call("process.status", {"job": "long-build"}, timeout=2)
        assert gone.value.code == "connection_failed"
        second, caller = helper(state)
        again = caller.start_job(work, request_id="long-build")
        assert again["result"]["pid"] == receipt["result"]["pid"]
        pieces = list(caller.follow_job("long-build", stdout_offset=seen["stdout_offset"], wait=5))
        assert pieces[-1]["status"] == "completed" and pieces[-1]["returncode"] == 0
        recovered = seen["stdout"] + "".join(piece["stdout"] for piece in pieces)
        assert recovered.split() == [word for i in range(8) for word in ("out", str(i))]
        assert marker.read_text() == "ran\n"
        # A job that failed is still an answered question: its state arrives, not a refused call.
        caller.start_job([PYTHON, "-c", "import sys;sys.exit(4)"], request_id="fails")
        failed = caller.call("process.wait", {"job": "fails", "timeout": 20})
        assert (failed["status"], failed["returncode"]) == ("failed", 4)
        cancelled = caller.start_job([PYTHON, "-c", "import time;time.sleep(60)"], request_id="stopped")
        assert cancelled["result"]["status"] == "running"
        assert caller.interrupt()["jobs"] == ["stopped"]
        assert caller.call("process.wait", {"job": "stopped", "timeout": 20})["status"] == "cancelled"
    finally:
        for process in (first, second):
            if process and process.poll() is None:
                process.kill()
                process.wait(timeout=10)


def test_run_returns_when_its_program_ends_even_if_a_started_process_holds_the_output(engine):
    leaves_one_behind = (
        "import subprocess,sys\n"
        "subprocess.Popen([sys.executable,'-c','import time;time.sleep(8)'],stdout=sys.stdout,stderr=sys.stderr)\n"
        "print('done')\n"
    )
    began = time.monotonic()
    result = engine.call("process.run", {"argv": [PYTHON, "-c", leaves_one_behind], "timeout": 30})["result"]
    assert result["status"] == "completed" and result["stdout"].strip() == "done"
    assert time.monotonic() - began < 6


def test_run_timeout_keeps_the_output_written_so_far(engine):
    slow = "import time\nprint('before the hang',flush=True)\ntime.sleep(60)\n"
    with pytest.raises(AmplifierReachError) as timeout:
        engine.call("process.run", {"argv": [PYTHON, "-c", slow], "timeout": 2})
    assert timeout.value.code == "process_timeout"
    assert timeout.value.details["stdout"].strip() == "before the hang"
    assert timeout.value.details["effect"] == "unknown" and timeout.value.details["pid"]
