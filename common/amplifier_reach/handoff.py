"""Short-lived browser navigation, bound to an existing authenticated link.

No durable caller credential enters a URL. Both the one-use ticket and the
resulting browser session die on helper restart or revocation of their link.
"""

import secrets
import threading
import time

from amplifier_reach.errors import AmplifierReachError

SECTIONS = ("workspace", "profiles", "access", "connections", "settings")
TICKET_SECONDS = 60
SESSION_SECONDS = 1800


class Handoffs:
    def __init__(self, store):
        self.store = store
        self._lock = threading.Lock()
        self._tickets = {}
        self._sessions = {}

    def _prune(self):
        now = time.monotonic()
        for values in (self._tickets, self._sessions):
            for key in list(values):
                if values[key]["expires"] <= now:
                    del values[key]

    def create(self, link_id, section="workspace"):
        mode = self.store.link_mode(link_id)
        if section not in SECTIONS:
            raise AmplifierReachError("invalid_request", "Choose workspace, profiles, access, connections or settings.")
        if mode == "browser-only" and section in {"access", "connections"}:
            raise AmplifierReachError("access_denied", "This connection has browser-only access.")
        with self._lock:
            self._prune()
            if len(self._tickets) + len(self._sessions) >= 128:
                raise AmplifierReachError("handoff_busy", "Close an earlier setup session or wait for it to expire.")
            ticket = secrets.token_urlsafe(32)
            self._tickets[ticket] = {"link_id": link_id, "section": section, "expires": time.monotonic() + TICKET_SECONDS}
        return {"handoff": ticket, "expires_in": TICKET_SECONDS, "section": section,
                "device_id": self.store.get("device_id")}

    def claim(self, ticket):
        if not isinstance(ticket, str):
            raise AmplifierReachError("invalid_request", "Supply the one-use handoff from Amplifier Reach.")
        with self._lock:
            self._prune()
            selected = self._tickets.pop(ticket, None)
            if selected is None:
                raise AmplifierReachError("handoff_expired", "This setup link expired or was already used. Open Manage again.")
            mode = self.store.link_mode(selected["link_id"])
            token = secrets.token_urlsafe(32)
            self._sessions[token] = {**selected, "expires": time.monotonic() + SESSION_SECONDS}
        return {"token": token, "expires_in": SESSION_SECONDS, "section": selected["section"],
                "access_mode": mode, "device_id": self.store.get("device_id")}

    def authenticate(self, token):
        with self._lock:
            self._prune()
            selected = self._sessions.get(token)
            if selected is None:
                return None
            try:
                self.store.link_mode(selected["link_id"])
            except AmplifierReachError:
                del self._sessions[token]
                return None
            return selected["link_id"]
