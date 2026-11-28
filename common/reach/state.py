"""Small durable store. No secrets or application state live in the checkout."""

import hashlib
import json
import os
import secrets
import sqlite3
import sys
import time
from pathlib import Path

from reach.errors import ReachError


def state_directory():
    if os.getenv("REACH_STATE_DIR"):
        return Path(os.environ["REACH_STATE_DIR"]).expanduser()
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "Reach"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/Reach"
    return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "reach"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class Store:
    def __init__(self, path=None):
        self.path = Path(path or state_directory())
        self.path.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = self.path / "reach.sqlite3"
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS stops (scope TEXT PRIMARY KEY, generation INTEGER, stopped INTEGER);
                CREATE TABLE IF NOT EXISTS operations (id TEXT PRIMARY KEY, digest TEXT, state TEXT, result TEXT, updated REAL);
                CREATE TABLE IF NOT EXISTS links (id TEXT PRIMARY KEY, name TEXT, token_hash TEXT, created REAL);
                CREATE TABLE IF NOT EXISTS pairing (id INTEGER PRIMARY KEY CHECK(id=1), code_hash TEXT, expires REAL, attempts INTEGER);
            """)
            db.execute(
                "INSERT OR IGNORE INTO settings VALUES (?, ?)",
                ("device_id", json.dumps(secrets.token_hex(16))),
            )
        if os.name != "nt":
            self.db.chmod(0o600)

    def connect(self):
        db = sqlite3.connect(self.db, timeout=15)
        db.row_factory = sqlite3.Row
        return db

    def get(self, key, default=None):
        with self.connect() as db:
            row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, json.dumps(value)))

    def status(self, scope="device"):
        with self.connect() as db:
            row = db.execute("SELECT * FROM stops WHERE scope=?", (scope,)).fetchone()
        return (
            {**dict(row), "stopped": bool(row["stopped"])}
            if row
            else {"scope": scope, "generation": 0, "stopped": False}
        )

    def stop(self, scope="device"):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO stops VALUES (?,1,1) ON CONFLICT(scope) DO UPDATE SET generation=generation+1,stopped=1",
                (scope,),
            )
        return self.status(scope)

    def resume(self, scope, generation):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM stops WHERE scope=?", (scope,)).fetchone()
            if row and row["stopped"]:
                if generation != row["generation"]:
                    raise ReachError(
                        "stale_resume",
                        "A newer Stop is in place. Read control.status and deliberately resume that generation.",
                        details={**dict(row), "stopped": True},
                    )
                db.execute("UPDATE stops SET stopped=0 WHERE scope=?", (scope,))
        return self.status(scope)

    def check_stopped(self, scopes):
        for scope in {"device", *scopes}:
            state = self.status(scope)
            if state["stopped"]:
                raise ReachError(
                    "stopped", "This scope is stopped. A deliberate scoped Resume is needed.", details=state
                )

    def begin_operation(self, request_id, method, params):
        fingerprint = digest([method, params])
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM operations WHERE id=?", (request_id,)).fetchone()
            if row:
                if row["digest"] != fingerprint:
                    raise ReachError("request_conflict", "Request ID was already used for different work.")
                if row["state"] == "complete":
                    return json.loads(row["result"])
                raise ReachError(
                    "outcome_unknown",
                    "This request was already started. Observe the target before submitting new work.",
                    details={"request_id": request_id, "state": row["state"]},
                )
            db.execute(
                "INSERT INTO operations VALUES (?,?,?,?,?)",
                (request_id, fingerprint, "started", None, time.time()),
            )
        return None

    def finish_operation(self, request_id, result, state="complete"):
        with self.connect() as db:
            db.execute(
                "UPDATE operations SET state=?,result=?,updated=? WHERE id=?",
                (state, json.dumps(result), time.time(), request_id),
            )

    def operation(self, request_id):
        with self.connect() as db:
            row = db.execute(
                "SELECT id,state,result,updated FROM operations WHERE id=?", (request_id,)
            ).fetchone()
        if not row:
            raise ReachError("not_found", "No operation with that request ID exists on this device.")
        item = dict(row)
        item["result"] = json.loads(item["result"]) if item["result"] else None
        return item

    def new_pairing_code(self, ttl=300):
        code = f"{secrets.randbelow(100000000):08d}"
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO pairing VALUES (1,?,?,0)", (digest(code), time.time() + ttl))
        return code

    def pair(self, code, name):
        failed = False
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM pairing WHERE id=1").fetchone()
            if not row or row["expires"] < time.time() or row["attempts"] >= 10:
                raise ReachError("pairing_expired", "Open a new pairing code on the target device.")
            if not secrets.compare_digest(row["code_hash"], digest(str(code))):
                db.execute("UPDATE pairing SET attempts=attempts+1 WHERE id=1")
                failed = True
            else:
                token = secrets.token_urlsafe(32)
                link_id = secrets.token_hex(8)
                db.execute(
                    "INSERT INTO links VALUES (?,?,?,?)",
                    (link_id, str(name)[:120], digest(token), time.time()),
                )
                db.execute("DELETE FROM pairing")
        if failed:
            raise ReachError(
                "pairing_rejected", "That code did not match. Check the target device's current pairing code."
            )
        return {"link_id": link_id, "token": token, "device_id": self.get("device_id")}

    def authenticate(self, token):
        with self.connect() as db:
            rows = db.execute("SELECT id,token_hash FROM links").fetchall()
        return next((r["id"] for r in rows if secrets.compare_digest(r["token_hash"], digest(token))), None)

    def links(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT id,name,created FROM links")]

    def revoke(self, link_id):
        with self.connect() as db:
            count = db.execute("DELETE FROM links WHERE id=?", (link_id,)).rowcount
        return {"revoked": bool(count), "link_id": link_id}
