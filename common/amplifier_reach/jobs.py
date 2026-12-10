"""Background jobs: programs that outlive one call, one caller and the helper.

A job is a folder in the helper's state. A runner process that belongs to that one
job starts the program with its output going straight to files, waits for it and
records how it ended. Nothing supervises jobs: every answer is read from the folder.
"""

import functools
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.state import digest, sync_directory, try_lock, unlock, write_durable

ENDED = {"completed", "failed", "cancelled", "interrupted", "unknown"}
RETAIN_SECONDS = 7 * 24 * 3600
START_SECONDS = 15
OUTPUT_LIMIT = 1024 * 1024


@functools.cache
def boot_identity():
    """A value that changes when this machine restarts; None when it cannot be read."""
    try:
        if sys.platform == "win32":
            import ctypes

            class TimeOfDay(ctypes.Structure):
                _fields_ = [
                    ("boot", ctypes.c_int64),
                    ("current", ctypes.c_int64),
                    ("zone_bias", ctypes.c_int64),
                    ("zone_id", ctypes.c_uint32),
                    ("reserved", ctypes.c_uint32),
                    ("boot_bias", ctypes.c_int64),
                    ("sleep_bias", ctypes.c_int64),
                ]

            info = TimeOfDay()
            if ctypes.windll.ntdll.NtQuerySystemInformation(3, ctypes.byref(info), ctypes.sizeof(info), None):
                return None
            # Setting the clock moves the boot time and its bias together. Their difference
            # stays put; it is the time Windows itself reports as the last boot.
            return f"windows-{info.boot - info.boot_bias}"
        if sys.platform == "darwin":
            value = subprocess.run(
                ["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"], capture_output=True, text=True, timeout=5
            ).stdout
        else:
            value = Path("/proc/sys/kernel/random/boot_id").read_text()
        return value.strip() or None
    except (OSError, subprocess.SubprocessError, AttributeError, ValueError):
        return None


def _refuse(code, message):
    return AmplifierReachError(code, message, details={"effect": "none"})


def _folder(root, job_id):
    if not isinstance(job_id, str) or not job_id:
        raise _refuse("invalid_request", "Name the job with the ID that process.start returned.")
    # A request ID is any text; its hash is a safe folder name on every platform.
    return Path(root) / "jobs" / hashlib.sha256(job_id.encode()).hexdigest()[:32]


def _read(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _write(path, value):
    # A record has to survive a power loss, not only a clean restart.
    write_durable(path, json.dumps(value))


def _record(folder):
    """A job's record, or None when there is no such job. A damaged record is not an absent one."""
    job = _read(folder / "job.json")
    if job is None and folder.exists():
        raise AmplifierReachError(
            "outcome_unknown",
            "This job's record cannot be read, so whether its program ran cannot be established. "
            "Inspect its effects, then use a new request ID for a fresh attempt.",
            details={"effect": "unknown"},
        )
    return job


def _work(params):
    argv, cwd, task = params.get("argv"), params.get("cwd"), params.get("task")
    if not isinstance(argv, list) or not argv or not all(isinstance(x, str) and x for x in argv):
        raise _refuse("invalid_request", "Supply argv as a nonempty list of nonempty strings.")
    if cwd is not None and (not isinstance(cwd, str) or not cwd):
        raise _refuse("invalid_request", "Supply cwd as a folder path, or leave it out.")
    return {"argv": argv, "cwd": cwd, "task": None if task is None else str(task)}


def _runner_alive(folder):
    try:
        with open(folder / "runner.lock", "r+b") as stream:
            if not try_lock(stream):
                return True
            unlock(stream)
    except OSError:
        pass
    return False


def status(root, job_id):
    """Report what the job's folder shows now, including when its outcome cannot be known."""
    folder = _folder(root, job_id)
    job = _record(folder)
    if job is None:
        raise _refuse("not_found", "No job with that ID is kept on this device. List jobs with process.list.")
    started = _read(folder / "started.json") or {}
    ended = _read(folder / "exit.json")
    if ended is None and not _runner_alive(folder):
        ended = _read(folder / "exit.json")  # It may have finished between the two looks.
        if ended is None and None not in (job["boot"], boot_identity()) and job["boot"] != boot_identity():
            ended = {
                "status": "interrupted",
                "message": "The device restarted before this job finished. Output saved before the "
                "restart is kept. Inspect what the program had done before starting it again.",
            }
        elif ended is None and (started or time.time() - job["created"] > 2 * START_SECONDS):
            ended = {
                "status": "unknown",
                "message": "This job's runner ended without recording a result"
                + (f"; the program may still be running as process {started['pid']}" if started else "")
                + ". Inspect what the program did before starting it again.",
            }
    result = {
        "job": job["id"],
        "status": "running" if started else "starting",
        **(ended or {}),
        "argv": job["argv"],
        "cwd": job["cwd"],
        "task": job["task"],
        "created": job["created"],
        "pid": started.get("pid"),
        "started": started.get("started"),
        "started_by": job.get("started_by"),
    }
    if ended is None and (folder / "cancel").exists():
        result["cancel_requested"] = True
    for name in ("stdout", "stderr"):
        path = folder / name
        result[name + "_path"] = str(path)
        result[name + "_bytes"] = path.stat().st_size if path.exists() else 0
    return result


def existing(root, job_id, params):
    """The current state of the job this request already started, or None for new work."""
    job = _record(_folder(root, job_id))
    if job is None:
        return None
    if job["digest"] != digest(_work(params)):
        raise _refuse("request_conflict", "Request ID was already used for different work.")
    return status(root, job_id)


def retained(root):
    states = []
    for path in (Path(root) / "jobs").glob("*/job.json"):
        job = _read(path)
        if job and "." not in path.parent.name:
            try:
                states.append(status(root, job["id"]))
            except AmplifierReachError:
                pass  # Removed since the folder was listed.
    return sorted(states, key=lambda state: state["created"])


def _delete(folder):
    # A program that still holds an output file open keeps its folder, whole, for a later attempt.
    doomed = folder.with_name(folder.name + ".removing")
    shutil.rmtree(doomed, ignore_errors=True)
    folder.rename(doomed)
    shutil.rmtree(doomed, ignore_errors=True)


def _prune(root):
    for state in retained(root):
        folder = _folder(root, state["job"])
        try:
            newest = max(path.stat().st_mtime for path in folder.iterdir())
            if state["status"] in ENDED and time.time() - newest > RETAIN_SECONDS:
                _delete(folder)
        except (OSError, ValueError):
            pass


def _spawn(folder):
    command = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "amplifier_reach"]
    command += ["run-job", str(folder)]
    with open(folder / "runner.log", "ab") as log:
        streams = {"stdin": subprocess.DEVNULL, "stdout": log, "stderr": log}
        if os.name != "nt":
            return subprocess.Popen(command, start_new_session=True, **streams)
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        try:
            # Leave a job object that would end the runner together with the helper.
            return subprocess.Popen(
                command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **streams
            )
        except OSError:
            return subprocess.Popen(command, creationflags=flags, **streams)


def start(root, job_id, params, *, started_by=None):
    """Start a new job and return once its program is running or has failed to start.

    started_by names the link that asked, for display. It is not part of the work a repeated request is compared by.
    """
    work = _work(params)
    folder = _folder(root, job_id)
    folder.parent.mkdir(mode=0o700, exist_ok=True)
    _prune(root)
    # The folder appears under its own name only once its record is complete and on disk.
    draft = folder.with_name(folder.name + ".starting")
    shutil.rmtree(draft, ignore_errors=True)
    draft.mkdir(mode=0o700)
    for name in ("stdout", "stderr"):
        (draft / name).touch(mode=0o600)
    _write(
        draft / "job.json",
        {"id": job_id, **work, "digest": digest(work), "created": time.time(), "boot": boot_identity(),
         "started_by": started_by},
    )
    draft.rename(folder)
    sync_directory(folder.parent)
    runner = _spawn(folder)
    deadline = time.monotonic() + START_SECONDS
    while (state := status(root, job_id))["status"] == "starting" and time.monotonic() < deadline:
        if runner.poll() is not None and not (folder / "exit.json").exists():
            _write(
                folder / "exit.json",
                {
                    "status": "failed",
                    "finished": time.time(),
                    "message": "The job's runner ended before it started the program; nothing ran. "
                    f"Its diagnostics are in {folder / 'runner.log'}.",
                },
            )
        time.sleep(0.02)
    # Reap the runner when it ends, without keeping anything else about it.
    threading.Thread(target=runner.wait, daemon=True).start()
    return state


def cancel(root, job_id):
    """Ask a job's runner to end its program; True when there was something to cancel."""
    if status(root, job_id)["status"] in ENDED:
        return False
    (_folder(root, job_id) / "cancel").touch()
    return True


def cancel_scope(root, scope):
    """Cancel every unfinished job that an Interrupt of this scope covers; return their IDs."""
    cancelled = []
    try:
        for state in retained(root):
            covered = scope == "device" or (state["task"] is not None and scope == "task:" + state["task"])
            if covered and cancel(root, state["job"]):
                cancelled.append(state["job"])
    except OSError:
        pass  # An unreadable job folder must not keep an Interrupt from ending other work.
    return cancelled


def remove(root, job_id):
    state = status(root, job_id)
    if state["status"] not in ENDED:
        raise _refuse("job_active", "This job has not ended. Cancel it with process.cancel before removing it.")
    try:
        _delete(_folder(root, job_id))
    except OSError as error:
        raise _refuse(
            "filesystem_error",
            f"The job's files are still in use ({error}). Nothing was removed; try again once its program has ended.",
        ) from error
    return {"job": job_id, "removed": True}


def _whole_characters(data):
    """Leave out a trailing UTF-8 character whose remaining bytes are not written yet."""
    for back in range(1, min(4, len(data)) + 1):
        byte = data[-back]
        if byte & 0xC0 != 0x80:  # Not a continuation byte: the last character starts here.
            needed = 1 if byte < 0xC0 else 2 if byte < 0xE0 else 3 if byte < 0xF0 else 4
            return data[:-back] if needed > back else data
    return data


def output(root, job_id, *, stdout_offset=0, stderr_offset=0, max_bytes=65536, tail=False):
    """Return the job's state with the next piece of each output stream."""
    offsets = {"stdout": stdout_offset, "stderr": stderr_offset}
    if any(type(value) is not int or value < 0 for value in offsets.values()):
        raise _refuse("invalid_request", "Use the byte offsets returned by the previous output call.")
    if type(max_bytes) is not int or not 4 <= max_bytes <= OUTPUT_LIMIT:
        raise _refuse("invalid_request", f"Read between 4 and {OUTPUT_LIMIT} bytes of each stream per call.")
    state = status(root, job_id)
    for name, offset in offsets.items():
        path = Path(state[name + "_path"])
        size = path.stat().st_size if path.exists() else 0
        offset = max(0, size - max_bytes) if tail else min(offset, size)
        data = b""
        if size > offset:
            with open(path, "rb") as stream:
                stream.seek(offset)
                data = stream.read(max_bytes)
        if state["status"] not in ENDED or offset + len(data) < size:
            data = _whole_characters(data)
        state[name] = data.decode(errors="replace")
        state[name + "_offset"] = offset + len(data)
        state[name + "_bytes"] = max(size, offset + len(data))
    return state


def _end(child, force):
    """End the program and what it started in its own group, and nothing outside that group."""
    try:
        if os.name == "nt":
            taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
            ended = subprocess.run(
                [str(taskkill), "/PID", str(child.pid), "/T", "/F"], stdin=subprocess.DEVNULL, capture_output=True
            )
            if ended.returncode:
                child.kill()
        else:
            os.killpg(child.pid, signal.SIGKILL if force else signal.SIGTERM)
    except (OSError, subprocess.SubprocessError):
        pass  # It ended by itself first.


def _run(folder, job):
    cancelled = {"status": "cancelled", "message": "This job was cancelled. Inspect what it had done before starting it again."}
    if (folder / "cancel").exists():
        return cancelled
    group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    with open(folder / "stdout", "ab") as out, open(folder / "stderr", "ab") as err:

        def save():
            # The program writes its output itself. Flushing it here bounds what a power loss can take.
            for stream in (out, err):
                try:
                    os.fsync(stream.fileno())
                except OSError:
                    pass

        try:
            child = subprocess.Popen(
                job["argv"], cwd=job["cwd"], stdin=subprocess.DEVNULL, stdout=out, stderr=err, **group
            )
        except OSError as error:
            # A job's state is returned as it is, so it never carries the "error" key of a refused call.
            return {
                "status": "failed",
                "message": f"The program could not be started: {error}. Nothing ran. "
                "Correct the command or folder and start a new job.",
            }
        _write(folder / "started.json", {"pid": child.pid, "runner": os.getpid(), "started": time.time()})
        asked, saved = None, time.monotonic()
        while True:
            try:
                code = child.wait(0.2)
                break
            except subprocess.TimeoutExpired:
                if asked is None and (folder / "cancel").exists():
                    asked = time.monotonic()
                    _end(child, force=False)
                elif asked is not None and time.monotonic() - asked > 5:
                    asked = float("inf")
                    _end(child, force=True)
                if time.monotonic() - saved > 5:
                    saved = time.monotonic()
                    save()
        save()
    if asked is not None:
        return {**cancelled, "returncode": code}
    if code:
        return {
            "status": "failed",
            "returncode": code,
            "message": f"The program exited with status {code}. Inspect its output and any partial "
            "effects before correcting the command or starting dependent work.",
        }
    return {"status": "completed", "returncode": 0}


def run_job(argv):
    """The runner: start one job's program, wait for it and record how it ended."""
    folder = Path(argv[0])
    job = json.loads((folder / "job.json").read_text())
    with open(folder / "runner.lock", "a+b") as lock:
        deadline = time.monotonic() + 10
        while not try_lock(lock):  # A status check holds it for an instant.
            if time.monotonic() > deadline:
                raise RuntimeError("Another process holds this job's runner lock.")
            time.sleep(0.01)
        # The result is written before the lock is released: a free lock without
        # a result always means the runner ended without learning the outcome.
        _write(folder / "exit.json", {**_run(folder, job), "finished": time.time()})
    return 0
