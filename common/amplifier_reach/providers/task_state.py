"""Durable task identity beside Agent sessions, never inside installed code."""

import json
import os
import re
from pathlib import Path


def _identity(target):
    # Window titles and geometry are observations, not durable target identities.
    names = {
        "id",
        "kind",
        "page_id",
        "browser_id",
        "window_id",
        "pid",
        "process_start_time",
        "process_start",
        "session_id",
        "display",
        "device_id",
    }
    return {key: value for key, value in target.items() if key in names}


class TaskState:
    def __init__(self, state_dir, task_id, target):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", task_id):
            raise ValueError("task_id must contain 1–120 letters, digits, underscores or hyphens.")
        self.root = Path(state_dir) / "intelligence" / "tasks"
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.root / f"{task_id}.json"
        self.lock = self.root / f"{task_id}.lock"
        self.data = {"task_id": task_id, "target": target, "session_id": None, "status": "new"}
        if self.path.exists():
            self.data = json.loads(self.path.read_text())
            if _identity(self.data["target"]) != _identity(target):
                raise ValueError("task_id belongs to a different target; select a new task_id.")
        try:
            fd = os.open(self.lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError as exc:
            raise ValueError(
                "This task is already running or its prior process did not settle. Inspect its receipt and process before removing the task lock; do not replay pending actions."
            ) from exc
        with os.fdopen(fd, "w") as stream:
            json.dump({"pid": os.getpid()}, stream)

    def save(self, **values):
        self.data.update(values)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.data, ensure_ascii=True, default=str))
        temporary.chmod(0o600)
        temporary.replace(self.path)

    def close(self):
        self.lock.unlink(missing_ok=True)
