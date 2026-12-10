"""TLS certificates and a tiny authenticated JSON connection."""

import hashlib
import json
import socket
import ssl
import sys
import time
from datetime import datetime, timedelta, timezone
from http.client import HTTPSConnection
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener

from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.state import write_durable

# How long each attempt to open a connection may wait for an answer. The first ones are short,
# the last is long enough for a slow route, and together they keep the ten seconds a caller
# has always allowed for reaching a helper. Windows reports a refused connection only after
# about two seconds, so an attempt from there has to outlast that.
CONNECT_ATTEMPT_SECONDS = (3.0, 3.0, 4.0) if sys.platform == "win32" else (1.5, 1.5, 2.0, 5.0)


def connect(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
    """Open a TCP connection, trying again on a new socket when an attempt gets no answer.

    A route can leave one connection unanswered for a minute while the next one gets through
    at once. Nothing has been sent when an attempt ends, so trying again cannot repeat a
    request. A refusal is reported at once. The connection returned has ``timeout`` set.
    """
    if timeout is socket._GLOBAL_DEFAULT_TIMEOUT:
        timeout = socket.getdefaulttimeout()
    budget = sum(CONNECT_ATTEMPT_SECONDS) if timeout is None else min(sum(CONNECT_ATTEMPT_SECONDS), timeout)
    deadline = time.monotonic() + budget
    unanswered = TimeoutError("timed out")
    for planned in CONNECT_ATTEMPT_SECONDS:
        limit = min(planned, deadline - time.monotonic())
        if limit <= 0:
            break
        try:
            connection = socket.create_connection(address, limit, source_address)
        except TimeoutError as error:
            unanswered = error
            continue
        connection.settimeout(timeout)
        return connection
    raise unanswered


class Connection(HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = connect  # http.client opens its socket through this


class Handler(HTTPSHandler):
    def https_open(self, req):
        return self.do_open(Connection, req, context=self._context)


def certificate(state_dir):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    root = Path(state_dir)
    cert, key = root / "certificate.pem", root / "private-key.pem"

    def usable():
        try:
            saved = x509.load_pem_x509_certificate(cert.read_bytes())
            private = serialization.load_pem_private_key(key.read_bytes(), None)
            return saved.public_key().public_numbers() == private.public_key().public_numbers()
        except (OSError, ValueError, TypeError):
            return False

    if not usable():
        if cert.exists() or key.exists():
            # A power loss can leave these empty. The old identity is gone either way; say so, then start.
            print(json.dumps({"tls_identity": "recreated", "message": "The saved certificate and key could not be used, so this device has a new TLS identity. Remote callers must pair with it again."}), file=sys.stderr)
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Amplifier Reach device")])
        now = datetime.now(timezone.utc)
        signed = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(private.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .sign(private, hashes.SHA256())
        )
        write_durable(
            key,
            private.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            ).decode(),
        )
        write_durable(cert, signed.public_bytes(serialization.Encoding.PEM).decode())
    raw = ssl.PEM_cert_to_DER_cert(cert.read_text())
    return cert, key, hashlib.sha256(raw).hexdigest()


def tls_context(url, fingerprint=None):
    parsed = urlsplit(url)
    if not parsed.hostname or parsed.username is not None or parsed.query or parsed.fragment:
        raise AmplifierReachError("invalid_url", "Use a helper URL without credentials, query or fragment.")
    if parsed.scheme == "http":
        if parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise AmplifierReachError(
                "insecure_route", "Remote helpers require HTTPS. Use the HTTPS pairing link shown by AmplifierReach."
            )
        return None
    if parsed.scheme != "https":
        raise AmplifierReachError("invalid_url", "Use an http://localhost or https:// device URL.")
    if not fingerprint:
        return ssl.create_default_context()
    # Unverified enrollment fetch is accepted only if its certificate matches the out-of-band pairing fingerprint.
    fetch = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    fetch.check_hostname = False
    fetch.verify_mode = ssl.CERT_NONE
    with connect((parsed.hostname, parsed.port or 443), 10) as raw:
        with fetch.wrap_socket(raw, server_hostname=parsed.hostname) as connection:
            der = connection.getpeercert(binary_form=True)
    actual = hashlib.sha256(der).hexdigest()
    if actual != fingerprint.lower().replace(":", ""):
        raise AmplifierReachError(
            "device_identity_changed",
            "This device's certificate does not match its saved pairing. Verify the target before linking again.",
        )
    context = ssl.create_default_context(cadata=ssl.DER_cert_to_PEM_cert(der))
    context.check_hostname = False  # Stable pinned identity, independent of LAN/Tailscale address changes.
    return context


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise AmplifierReachError(
            "redirect_rejected",
            "The helper redirected this request. Verify its endpoint before changing the saved connection.",
        )


def request(url, path, body=None, token=None, fingerprint=None, timeout=180):
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = Request(
        url.rstrip("/") + path, data=json.dumps(body).encode() if body is not None else None, headers=headers
    )
    try:
        handlers = [Handler(context=tls_context(url, fingerprint)), NoRedirect()]
        if fingerprint or urlsplit(url).hostname in {"localhost", "127.0.0.1", "::1"}:
            handlers.append(ProxyHandler({}))
        with build_opener(*handlers).open(req, timeout=timeout) as response:
            result = json.load(response)
    except HTTPError as error:
        try:
            result = json.load(error)
        except (ValueError, OSError):
            raise AmplifierReachError(
                "http_error", f"Amplifier Reach returned HTTP {error.code}. Check the helper URL and link."
            ) from error
    except (URLError, TimeoutError, OSError) as error:
        raise AmplifierReachError(
            "connection_failed",
            "Could not reach the helper through its saved route. Check that it is running, the route is reachable and its certificate is trusted.",
            details={"cause": str(error), "effect": "unknown" if body is not None else "none"},
        ) from error
    if isinstance(result, dict) and "error" in result:
        value = result["error"]
        raise AmplifierReachError(value.get("code", "remote_error"), value["message"], details=value.get("details"))
    return result
