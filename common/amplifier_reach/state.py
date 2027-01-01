"""Small durable store. No secrets or application state live in the checkout."""

import hashlib
import json
import os
import secrets
import sqlite3
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from amplifier_reach.errors import AmplifierReachError

ACCESS_MODES = {"observe-only", "browser-only", "full-computer"}
ACCESS_MODE_ORDER = {"observe-only": 0, "browser-only": 1, "full-computer": 2}


def validate_link_name(name, *, allow_reserved=False):
    if not isinstance(name, str):
        raise AmplifierReachError("invalid_request", "name must be a non-empty string.")
    cleaned = " ".join(name.split())[:120]
    if not cleaned:
        raise AmplifierReachError("invalid_request", "Give a non-empty name for the link.")
    if not allow_reserved and cleaned.lower() == "this device":
        raise AmplifierReachError("invalid_request", '"This device" is reserved for this computer\'s own link.')
    return cleaned


def access_mode(value):
    if not isinstance(value, str) or value not in ACCESS_MODES:
        raise AmplifierReachError(
            "invalid_access_mode", "Choose observe-only, browser-only or full-computer access."
        )
    return value


def default_state_directories():
    """This user's state folder under the current name and under the earlier one."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
        return base / "Amplifier Reach", base / "Reach"
    if sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
        return base / "Amplifier Reach", base / "Reach"
    base = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    return base / "amplifier-reach", base / "reach"


def state_directory():
    explicit = os.getenv("AMPLIFIER_REACH_STATE_DIR") or os.getenv("REACH_STATE_DIR")
    if explicit:
        return Path(explicit).expanduser()
    current, legacy = default_state_directories()
    # Keep identity, pairings and certificates where an existing installation
    # wrote them. Do not copy a live database or create two authorities.
    return legacy if not (current / "reach.sqlite3").exists() and (legacy / "reach.sqlite3").exists() else current


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def sync_directory(directory):
    """Make a folder's new entries survive a power loss. Windows offers no such flush for a folder."""
    if os.name != "nt":
        descriptor = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def write_durable(path, text):
    """Replace a private state file so a power loss leaves its old or its new content, never an empty file."""
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())
    for attempt in range(20):
        try:
            temporary.replace(path)
            break
        except PermissionError:  # Windows refuses while another process has the file open.
            if attempt == 19:
                raise
            time.sleep(0.05)
    sync_directory(path.parent)


def try_lock(stream):
    """Take an exclusive lock on an open file without waiting; False when another process holds it.

    The lock belongs to the process and ends with it, so it also shows whether its holder is alive.
    """
    try:
        if os.name == "nt":
            import msvcrt

            if stream.seek(0, 2) == 0:
                stream.write(b"\0")
                stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def unlock(stream):
    if os.name == "nt":
        import msvcrt

        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(stream, fcntl.LOCK_UN)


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
            for table in ("links", "pairing", "operations"):
                if "access_mode" not in {r[1] for r in db.execute(f"PRAGMA table_info({table})")}:
                    db.execute(
                        f"ALTER TABLE {table} ADD COLUMN access_mode TEXT NOT NULL DEFAULT 'full-computer'"
                    )
            # Older installs persisted Stop. Preserve the epoch/audit identity,
            # but a past interruption never locks out new work.
            db.execute("UPDATE stops SET stopped=0 WHERE stopped != 0")
        if os.name != "nt":
            self.db.chmod(0o600)

    @contextmanager
    def connect(self):
        """A connection for one unit of work: committed, or rolled back after an error, and then closed."""
        db = sqlite3.connect(self.db, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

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
        return {**dict(row), "stopped": False} if row else {"scope": scope, "generation": 0, "stopped": False}

    def stop(self, scope="device"):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO stops VALUES (?,1,0) ON CONFLICT(scope) DO UPDATE SET generation=generation+1,stopped=0",
                (scope,),
            )
        return self.status(scope)

    def resume(self, scope, generation):
        return {
            **self.status(scope),
            "deprecated": True,
            "message": "New work can proceed after idle and a fresh observation. Resume is unnecessary.",
        }

    def check_stopped(self, scopes):
        pass  # Compatibility: admission is fenced by epochs, never a stopped latch.

    def begin_operation(self, request_id, method, params, mode="full-computer"):
        fingerprint = digest([method, params])
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM operations WHERE id=?", (request_id,)).fetchone()
            if row:
                if mode != "full-computer" and row["access_mode"] != mode:
                    raise AmplifierReachError("access_denied", "This operation receipt requires full-computer access.")
                if row["digest"] != fingerprint:
                    raise AmplifierReachError("request_conflict", "Request ID was already used for different work.")
                if row["state"] == "complete":
                    return json.loads(row["result"])
                raise AmplifierReachError(
                    "outcome_unknown",
                    "This request was already started. Observe the target before submitting new work.",
                    details={"request_id": request_id, "state": row["state"]},
                )
            db.execute(
                "INSERT INTO operations VALUES (?,?,?,?,?,?)",
                (request_id, fingerprint, "started", None, time.time(), access_mode(mode)),
            )
        return None

    @staticmethod
    def _strip_persisted_screenshots(value):
        """Strip raw screenshot base64 pixels before persisting receipts in SQLite.

        Covers both ``screenshot`` sub-objects and direct ``browser.action``
        ``screenshot`` image payloads (dicts carrying ``base64`` alongside an
        ``image/*`` ``mime_type``/``media_type``). Preserves live responses and
        leaves non-image base64 payloads (e.g. ``files.read``) intact. Deleting
        ``base64`` avoids empty/non-string image blocks on replay in MCP extractors.
        """
        if isinstance(value, dict):
            mime = value.get("mime_type") or value.get("media_type")
            if "base64" in value and isinstance(mime, str) and mime.startswith("image/"):
                return {
                    **{sk: Store._strip_persisted_screenshots(sv) for sk, sv in value.items() if sk != "base64"},
                    "omitted": "not_persisted",
                }
            out = {}
            for k, v in value.items():
                if k == "screenshot" and isinstance(v, dict) and "base64" in v:
                    out[k] = {
                        **{sk: Store._strip_persisted_screenshots(sv) for sk, sv in v.items() if sk != "base64"},
                        "omitted": "not_persisted",
                    }
                else:
                    out[k] = Store._strip_persisted_screenshots(v)
            return out
        if isinstance(value, list):
            return [Store._strip_persisted_screenshots(item) for item in value]
        return value

    def finish_operation(self, request_id, result, state="complete"):
        persisted = self._strip_persisted_screenshots(result)
        with self.connect() as db:
            db.execute(
                "UPDATE operations SET state=?,result=?,updated=? WHERE id=?",
                (state, json.dumps(persisted), time.time(), request_id),
            )

    def operation(self, request_id, mode="full-computer"):
        with self.connect() as db:
            row = db.execute(
                "SELECT id,state,result,updated,access_mode FROM operations WHERE id=?", (request_id,)
            ).fetchone()
        if not row:
            raise AmplifierReachError("not_found", "No operation with that request ID exists on this device.")
        if mode != "full-computer" and row["access_mode"] != mode:
            raise AmplifierReachError("access_denied", "This receipt requires full-computer access.")
        item = dict(row)
        item["result"] = json.loads(item["result"]) if item["result"] else None
        return item

    def new_pairing_code(self, ttl=300, *, mode="full-computer"):
        code = f"{secrets.randbelow(100000000):08d}"
        with self.connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO pairing VALUES (1,?,?,0,?)",
                (digest(code), time.time() + ttl, access_mode(mode)),
            )
        return code

    def _new_link(self, db, name, mode, *, allow_reserved=False):
        cleaned = validate_link_name(name, allow_reserved=allow_reserved)
        token = secrets.token_urlsafe(32)
        link_id = secrets.token_hex(8)
        db.execute(
            "INSERT INTO links VALUES (?,?,?,?,?)",
            (link_id, cleaned, digest(token), time.time(), access_mode(mode)),
        )
        return {"link_id": link_id, "token": token, "device_id": self.get("device_id"), "access_mode": mode}

    def create_local_link(self):
        """Create this device's own management link with full-computer authority."""
        with self.connect() as db:
            link = self._new_link(db, "This device", "full-computer", allow_reserved=True)
        self.set_local_link_id(link["link_id"])
        return link

    def create_link(self, name, *, mode="browser-only"):
        """Trusted setup delegation; callers must already hold full-computer authority."""
        with self.connect() as db:
            return self._new_link(db, name, mode)

    def pair(self, code, name, *, mode=None):
        failed = False
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM pairing WHERE id=1").fetchone()
            if not row or row["expires"] < time.time() or row["attempts"] >= 10:
                raise AmplifierReachError("pairing_expired", "Open a new pairing code on the target device.")
            if not secrets.compare_digest(row["code_hash"], digest(str(code))):
                db.execute("UPDATE pairing SET attempts=attempts+1 WHERE id=1")
                failed = True
            else:
                selected_mode = access_mode(mode or row["access_mode"])
                if row["access_mode"] != "full-computer" and selected_mode != row["access_mode"]:
                    raise AmplifierReachError(
                        "access_denied", f"This pairing code grants {row['access_mode']} access."
                    )
                link = self._new_link(db, name, selected_mode)
                db.execute("DELETE FROM pairing")
        if failed:
            raise AmplifierReachError(
                "pairing_rejected", "That code did not match. Check the target device's current pairing code."
            )
        return link

    def link(self, link_id):
        """A link's access mode and name, read at each use so that a revoked link stops at once."""
        with self.connect() as db:
            row = db.execute("SELECT access_mode,name FROM links WHERE id=?", (link_id,)).fetchone()
        if not row:
            raise AmplifierReachError("unauthorized", "This link is missing or revoked. Pair with the target again.")
        return access_mode(row["access_mode"]), row["name"]

    def link_mode(self, link_id):
        return self.link(link_id)[0]

    def authenticate(self, token):
        with self.connect() as db:
            rows = db.execute("SELECT id,token_hash FROM links").fetchall()
        return next((r["id"] for r in rows if secrets.compare_digest(r["token_hash"], digest(token))), None)

    def local_link_id(self):
        value = self.get("local_link_id")
        return value if isinstance(value, str) and value else None

    def set_local_link_id(self, link_id):
        if not isinstance(link_id, str) or not link_id:
            raise AmplifierReachError("invalid_request", "local_link_id must be a non-empty string.")
        self.set("local_link_id", link_id)
        return link_id

    def links(self):
        local_id = self.local_link_id()
        with self.connect() as db:
            return [
                {**dict(r), "local": r["id"] == local_id}
                for r in db.execute("SELECT id,name,created,access_mode FROM links")
            ]

    def get_link(self, link_id):
        local_id = self.local_link_id()
        with self.connect() as db:
            row = db.execute("SELECT id,name,created,access_mode FROM links WHERE id=?", (link_id,)).fetchone()
        if not row:
            raise AmplifierReachError("not_found", "No link with that ID exists on this device.")
        return {**dict(row), "local": row["id"] == local_id}

    def update_link(
        self,
        link_id,
        *,
        mode=None,
        name=None,
        enforce_self_policy=False,
        protect_local=True,
    ):
        """Update an existing link's access mode and/or name without replacing its token."""
        if not isinstance(link_id, str) or not link_id:
            raise AmplifierReachError("invalid_request", "Specify link_id as a non-empty string.")
        if mode is None and name is None:
            raise AmplifierReachError("invalid_request", "Specify access_mode or name to update.")
        validated_mode = access_mode(mode) if mode is not None else None
        cleaned_name = validate_link_name(name) if name is not None else None
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            local_row = db.execute("SELECT value FROM settings WHERE key='local_link_id'").fetchone()
            local_id = json.loads(local_row[0]) if local_row else None
            if protect_local and local_id and link_id == local_id:
                raise AmplifierReachError(
                    "access_denied",
                    "This device's own management link cannot be modified.",
                    details={"effect": "none"},
                )
            row = db.execute("SELECT id,name,created,access_mode FROM links WHERE id=?", (link_id,)).fetchone()
            if not row:
                raise AmplifierReachError("not_found", "No link with that ID exists on this device.")
            current_mode = access_mode(row["access_mode"])
            if enforce_self_policy:
                ss_row = db.execute("SELECT value FROM settings WHERE key='agent_self_service'").fetchone()
                self_service = bool(json.loads(ss_row[0])) if ss_row else False
                if not self_service:
                    if current_mode == "observe-only":
                        raise AmplifierReachError(
                            "access_denied",
                            "This connection has observe-only access and assistant self-service is off. Enable assistant self-service in the Amplifier Reach dashboard or update this link's access mode there.",
                            details={"effect": "none"},
                        )
                    if validated_mode is not None and ACCESS_MODE_ORDER[validated_mode] > ACCESS_MODE_ORDER[current_mode]:
                        raise AmplifierReachError(
                            "access_denied",
                            f"This connection has {current_mode} access and cannot raise its own access mode while assistant self-service is off. Enable assistant self-service in the Amplifier Reach dashboard or update this link's access mode there.",
                            details={"effect": "none"},
                        )
            next_mode = validated_mode if validated_mode is not None else current_mode
            next_name = cleaned_name if cleaned_name is not None else row["name"]
            db.execute("UPDATE links SET access_mode=?, name=? WHERE id=?", (next_mode, next_name, link_id))
            updated = db.execute("SELECT id,name,created,access_mode FROM links WHERE id=?", (link_id,)).fetchone()
        return {**dict(updated), "local": updated["id"] == local_id}

    def self_service_access(self):
        return bool(self.get("agent_self_service", False))

    def set_self_service_access(self, enabled):
        if type(enabled) is not bool:
            raise AmplifierReachError("invalid_request", "self_service must be true or false.")
        self.set("agent_self_service", enabled)
        return enabled

    def revoke(self, link_id):
        with self.connect() as db:
            count = db.execute("DELETE FROM links WHERE id=?", (link_id,)).rowcount
        return {"revoked": bool(count), "link_id": link_id}
