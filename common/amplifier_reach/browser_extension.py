"""Profile-scoped browser bridge over the existing local Amplifier Reach helper.

The native host carries a dedicated browser-only credential. Commands are never
replayed across a connection change. Browser pages cannot call native operations.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import inspect
import json
import math
import os
import secrets
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.state import write_durable

MAX_EXCHANGE_WAIT_MS = 5000


class ExtensionError(RuntimeError):
    def __init__(self, code, message, *, outcome="not_started"):
        super().__init__(message)
        self.code, self.outcome, self.remedy = code, outcome, message


@dataclass
class _Pending:
    envelope: dict
    event: threading.Event = field(default_factory=threading.Event)
    sent: bool = False
    result: dict | None = None
    _loop: asyncio.AbstractEventLoop | None = None
    _async_event: asyncio.Event | None = None

    def resolve(self, result: dict) -> None:
        self.result = result
        self.event.set()
        if self._loop is not None and self._async_event is not None:
            try:
                self._loop.call_soon_threadsafe(self._async_event.set)
            except RuntimeError:
                pass


class ExtensionBroker:
    def __init__(self, state_dir: Path):
        self.path = Path(state_dir) / "browser-extension"
        self.path.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conditions: dict[tuple[str, str], threading.Condition] = {}
        self._closed = False
        self._profiles = {}
        self._looked = {}  # when each companion identity was last looked for among Edge's profiles
        self._pending = {}
        self._cancels = {}
        self._retired = set()
        token_path = self.path / "host-token"
        try:
            self._token = token_path.read_text().strip()
        except FileNotFoundError:
            self._token = secrets.token_urlsafe(32)
            try:
                with token_path.open("x") as f:
                    f.write(self._token)
                    f.flush()
                    os.fsync(f.fileno())
                token_path.chmod(0o600)
            except FileExistsError:
                self._token = token_path.read_text().strip()
        if not self._token:
            # Emptied by a power loss. An empty token must never authorize anything, so make a new one.
            self._token = secrets.token_urlsafe(32)
            write_durable(token_path, self._token)

    def configure_url(self, url):
        from urllib.parse import urlsplit

        if urlsplit(url).hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Native host endpoint must be loopback")
        config = {
            "endpoint": url.rstrip("/") + "/browser-extension/exchange",
            "state_dir": str(self.path.parent),
        }
        write_durable(self.path / "host.json", json.dumps(config))

    def authorize(self, token):
        return isinstance(token, str) and bool(token) and hmac.compare_digest(token, self._token)

    def connections(self):
        """Each connected companion identity with its current connection."""
        with self._lock:
            return {
                p["profile_id"]: p["connection_id"]
                for p in self._profiles.values()
                if time.monotonic() - p["seen"] < 15
            }

    def _edge_profiles(self):
        try:
            known = json.loads((self.path / "edge-profiles.json").read_text())
        except (OSError, ValueError):
            return {}
        return known if isinstance(known, dict) else {}

    def associate(self, profile_id, discovered):
        """Remember which of Edge's profiles a companion identity lives in.

        The companion cannot tell which profile it is in. The helper's own setup knows, and
        otherwise the helper finds the identity in the profile's extension storage.
        """
        place = {key: discovered[key] for key in ("user_data_dir", "profile_directory", "label")}
        known = {
            identity: other
            for identity, other in self._edge_profiles().items()
            if (other.get("user_data_dir"), other.get("profile_directory"))
            != (place["user_data_dir"], place["profile_directory"])
        }
        write_durable(self.path / "edge-profiles.json", json.dumps(known | {profile_id: place}))

    @staticmethod
    def _name(row):
        """What a person calls this profile.

        A profile Edge lists goes by Edge's name for it. A connected one goes by the label the
        person gave it in the extension's options, else by Edge's name where the helper knows
        which profile holds it, else by the account its own browser reports.
        """
        if "profile_id" not in row:
            return row.get("label") or "Edge profile"
        if row.get("label") not in (None, "", "Edge profile"):
            return row["label"]
        return (row.get("edge_profile") or {}).get("label") or row.get("account") or "Edge profile"

    def _find_places(self, discovered):
        """Match connected companions that have no known profile yet to the profile that holds them."""
        from .browser_host import profile_holding

        known = self._edge_profiles()
        with self._lock:
            waiting = [p["profile_id"] for p in self._profiles.values()
                       if p["profile_id"] not in known and time.monotonic() - p["seen"] < 15
                       and time.monotonic() - self._looked.get(p["profile_id"], -60) >= 30]
        for identity in waiting:
            self._looked[identity] = time.monotonic()
            match = profile_holding(identity, discovered)
            if match:
                self.associate(identity, match)

    def profiles(self, *, discover=True, force_discovery=False):
        from .browser_host import discover_profiles, reset_edge_data_access_cache

        if discover and force_discovery:
            reset_edge_data_access_cache()
        discovered = discover_profiles() if discover else []
        if discovered:
            self._find_places(discovered)
        known = self._edge_profiles()
        with self._lock:
            connected = [
                {k: v for k, v in p.items() if k not in {"tabs", "seen"}}
                | ({"edge_profile": known[p["profile_id"]]} if p["profile_id"] in known else {})
                | {
                    "connected": time.monotonic() - p["seen"] < 15,
                    "status": "connected" if time.monotonic() - p["seen"] < 15 else "disconnected",
                    "tab_count": len(p.get("tabs", [])),
                    "target": {
                        "kind": "browser",
                        "route": "browser_extension",
                        "profile_id": p["profile_id"],
                        "connection_id": p["connection_id"],
                    },
                }
                for p in self._profiles.values()
            ]
        live = {row["profile_id"]: row["connected"] for row in connected}
        places = {(e.get("user_data_dir"), e.get("profile_directory")): identity for identity, e in known.items()}
        for row in discovered:
            identity = places.get((row["user_data_dir"], row["profile_directory"]))
            if identity in live:
                row["companion"] = {"profile_id": identity, "connected": live[identity]}
                row["association"] = "Its companion identity is in companion."
        rows = connected + discovered
        for row in rows:
            row["name"] = self._name(row)
        # Connected profiles that nothing tells apart are numbered, in a stable order.
        unnamed = sorted((row for row in connected if row["name"] == "Edge profile"), key=lambda row: row["profile_id"])
        if len(unnamed) > 1:
            for number, row in enumerate(unnamed, 1):
                row["name"] = f"Edge profile {number}"
        return rows

    def targets(self):
        with self._lock:
            return [
                self.target(p, tab)
                for p in self._profiles.values()
                if time.monotonic() - p["seen"] < 15
                for tab in p.get("tabs", [])
            ]

    @staticmethod
    def target(profile, tab):
        return {
            **tab,
            "kind": "browser",
            "route": "browser_extension",
            "profile_id": profile["profile_id"],
            "connection_id": profile["connection_id"],
            "browser_id": "extension_" + profile["profile_id"],
            "id": f"extension_{profile['profile_id']}_{tab['tab_id']}",
            "owned": False,
            "headless": False,
        }

    def _condition(self, profile_id: str, connection_id: str) -> threading.Condition:
        key = (profile_id, connection_id)
        cond = self._conditions.get(key)
        if cond is None:
            cond = threading.Condition(self._lock)
            self._conditions[key] = cond
        return cond

    def _notify(self, profile_id: str, connection_id: str | None = None) -> None:
        if connection_id is not None:
            cond = self._conditions.get((profile_id, connection_id))
            if cond is not None:
                cond.notify_all()
            return
        for (pid, _), cond in self._conditions.items():
            if pid == profile_id:
                cond.notify_all()

    def _notify_all(self) -> None:
        for cond in self._conditions.values():
            cond.notify_all()

    def _drain_outgoing(self, profile_id: str, connection_id: str) -> tuple[list[dict], list[str]]:
        commands = []
        for pending in self._pending.values():
            e = pending.envelope
            if (
                e["profile_id"] == profile_id
                and e["connection_id"] == connection_id
                and not pending.sent
                and not pending.event.is_set()
            ):
                pending.sent = True
                commands.append(e)
        return commands, self._cancels.pop(profile_id, [])

    def exchange(self, payload):
        """Authenticated local host poll; server must authorize before calling."""
        profile_id, connection_id = payload.get("profile_id"), payload.get("connection_id")
        for value in (profile_id, connection_id):
            if not isinstance(value, str) or len(value) > 100 or not value:
                raise ValueError("A profile and fresh connection identity are required.")
        raw_wait = payload.get("wait_ms", 0)
        if raw_wait is None:
            wait_ms = 0.0
        elif isinstance(raw_wait, bool) or not isinstance(raw_wait, (int, float)) or not math.isfinite(raw_wait):
            raise ValueError("wait_ms must be a finite number.")
        else:
            wait_ms = float(raw_wait)
            if wait_ms < 0:
                raise ValueError("wait_ms must be non-negative.")
            wait_ms = min(wait_ms, float(MAX_EXCHANGE_WAIT_MS))
        pull = payload.get("pull", True)
        if not isinstance(pull, bool):
            raise ValueError("pull must be a boolean.")
        with self._lock:
            if self._closed:
                return {"disconnect": True, "reason": "broker_closed"}
            if (profile_id, connection_id) in self._retired:
                return {"disconnect": True, "reason": "superseded_connection"}
            previous = self._profiles.get(profile_id)
            if previous and previous["connection_id"] != connection_id:
                old_key = (profile_id, previous["connection_id"])
                self._retired.add(old_key)
                for pending in self._pending.values():
                    if pending.envelope["profile_id"] == profile_id and not pending.event.is_set():
                        pending.resolve(
                            {
                                "ok": False,
                                "code": "connection_changed",
                                "error": "Browser connection changed; inspect current state before retrying.",
                                "outcome": "unknown" if pending.sent else "not_started",
                            }
                        )
                old_cond = self._conditions.pop(old_key, None)
                if old_cond is not None:
                    old_cond.notify_all()
            profile = (
                previous
                if previous and previous["connection_id"] == connection_id
                else {"profile_id": profile_id, "connection_id": connection_id, "tabs": []}
            )
            profile.update(seen=time.monotonic(), label=str(payload.get("label") or "Edge profile")[:120],
                           account=str(payload.get("account") or "")[:200])
            self._profiles[profile_id] = profile
            messages = payload.get("messages", [])
            if not isinstance(messages, list):
                raise ValueError("messages must be a list")
            for message in messages:
                kind = message.get("type")
                if kind == "inventory":
                    profile["tabs"] = message.get("tabs", [])
                    profile["windows"] = message.get("windows", [])
                    profile["build"] = message.get("build")
                elif kind == "result":
                    pending = self._pending.get(message.get("id"))
                    if (
                        pending
                        and not pending.event.is_set()
                        and pending.envelope["connection_id"] == connection_id
                    ):
                        pending.resolve(message)
                elif kind == "evidence":
                    self._persist(profile_id, message)
            acknowledgments = [
                m["id"] for m in messages if m.get("type") == "barrier" and isinstance(m.get("id"), str)
            ]
            if not pull:
                return {"commands": [], "cancel": [], "ack": acknowledgments}
            commands, cancels = self._drain_outgoing(profile_id, connection_id)
            if wait_ms > 0 and not commands and not cancels and not acknowledgments and not self._closed:
                deadline = time.monotonic() + (wait_ms / 1000.0)
                cond = self._condition(profile_id, connection_id)
                while not self._closed:
                    if (profile_id, connection_id) in self._retired:
                        return {"disconnect": True, "reason": "superseded_connection"}
                    commands, cancels = self._drain_outgoing(profile_id, connection_id)
                    if commands or cancels:
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    cond.wait(timeout=remaining)
                if self._closed:
                    return {"disconnect": True, "reason": "broker_closed"}
                if (profile_id, connection_id) in self._retired:
                    return {"disconnect": True, "reason": "superseded_connection"}
                profile["seen"] = time.monotonic()
            return {"commands": commands, "cancel": cancels, "ack": acknowledgments}

    def _persist(self, profile_id, message):
        # Opaque directory prevents profile-provided path traversal.
        folder = self.path / "retained" / hashlib.sha256(profile_id.encode()).hexdigest()
        folder.mkdir(parents=True, exist_ok=True)
        entry = {"received_at": time.time(), **message}
        with (folder / "events.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        (folder / "events.jsonl").chmod(0o600)

    def retained(self, profile_id, *, after=0, limit=100):
        path = self.path / "retained" / hashlib.sha256(profile_id.encode()).hexdigest() / "events.jsonl"
        if not path.exists():
            return {"events": [], "next": after, "coverage": "No retained evidence exists for this profile."}
        entries, position = [], 0
        with path.open() as f:
            for position, line in enumerate(f, 1):
                if position > after:
                    entries.append(json.loads(line))
                    if len(entries) >= min(int(limit), 1000):
                        break
        return {
            "events": entries,
            "next": max(position, after),
            "coverage": "Only explicitly captured or recorded evidence; not retrospective recovery.",
        }

    async def command(self, command, target, params=None, check_cancel=None):
        params = dict(params or {})
        profile_id = target.get("profile_id")
        with self._lock:
            if self._closed:
                raise AmplifierReachError(
                    "browser_disconnected",
                    "Browser extension bridge is closed.",
                    details={"effect": "none", "outcome": "not_started"},
                )
            profile = self._profiles.get(profile_id)
            if not profile or time.monotonic() - profile["seen"] >= 15:
                raise ExtensionError(
                    "profile_unavailable", "Connect this profile's Amplifier Reach extension."
                )
            if target.get("connection_id", profile["connection_id"]) != profile["connection_id"]:
                raise ExtensionError(
                    "stale_target", "Browser connection changed; select the current profile/page."
                )
            request_id = uuid.uuid4().hex
            timeout = float(params.pop("timeout_seconds", 30))
            if timeout <= 0:
                raise ValueError("timeout_seconds must be positive")
            envelope = {
                "id": request_id,
                "profile_id": profile_id,
                "connection_id": profile["connection_id"],
                "command": command,
                "target": target,
                "args": params,
                "expires_at": time.time() + timeout,
            }
            pending = _Pending(
                envelope,
                _loop=asyncio.get_running_loop(),
                _async_event=asyncio.Event(),
            )
            self._pending[request_id] = pending
            self._notify(profile_id, profile["connection_id"])
        try:
            deadline = time.monotonic() + timeout
            while not pending.event.is_set():
                if check_cancel:
                    checked = check_cancel(target)
                    if inspect.isawaitable(checked):
                        await checked
                if time.monotonic() >= deadline:
                    raise ExtensionError(
                        "browser_timeout",
                        "Browser reply did not arrive; inspect before retrying.",
                        outcome="unknown" if pending.sent else "not_started",
                    )
                remaining = min(0.025, max(0.0, deadline - time.monotonic()))
                if remaining > 0 and pending._async_event is not None:
                    try:
                        await asyncio.wait_for(pending._async_event.wait(), timeout=remaining)
                    except asyncio.TimeoutError:
                        pass
                else:
                    await asyncio.sleep(0)
            value = pending.result
            if not value.get("ok"):
                raise ExtensionError(
                    value.get("code", "browser_failed"),
                    value.get("error", "Browser operation failed"),
                    outcome=value.get("outcome", "unknown"),
                )
            return value.get("result")
        finally:
            with self._lock:
                if not pending.event.is_set():
                    self._cancels.setdefault(profile_id, []).append(request_id)
                    self._notify(profile_id)
                self._pending.pop(request_id, None)

    def cancel_all(self):
        with self._lock:
            for request_id, pending in self._pending.items():
                if not pending.event.is_set():
                    self._cancels.setdefault(pending.envelope["profile_id"], []).append(request_id)
                    pending.resolve(
                        {
                            "ok": False,
                            "code": "human_requested",
                            "error": "Current browser work was interrupted.",
                            "outcome": "unknown" if pending.sent else "not_started",
                        }
                    )
            self._notify_all()

    def close(self):
        with self._lock:
            self._closed = True
            self.cancel_all()
            self._notify_all()
