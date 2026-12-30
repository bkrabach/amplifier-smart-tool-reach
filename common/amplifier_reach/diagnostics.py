"""Cross-OS structured diagnostics for Amplifier installations and Reach helpers.

All probes are read-only, silent (no console windows or focus theft), bounded,
and redact credentials before returning. Paths, users, and hostnames are
resolved dynamically per OS; nothing machine- or user-specific is hardcoded.
"""

from __future__ import annotations

import getpass
import inspect
import ipaddress
import json
import os
import platform as _platform
import plistlib
import re
import shutil
import socket
import ssl
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

import yaml

from amplifier_reach import __version__
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.state import state_directory

DEFAULT_HEALTH_URL = "https://127.0.0.1:8941/api/health"
DEFAULT_HEALTH_TIMEOUT = 3.0
DEFAULT_MAX_ERROR_LINES = 40
DEFAULT_LOG_TAIL_BYTES = 65536
MAX_SCANNED_LOG_FILES = 8
MAX_LINE_LENGTH = 500
MAX_REDACT_INPUT_LENGTH = 4096
MAX_COMMAND_LENGTH = 240
MAX_PROCESS_NAME_LENGTH = 128
MAX_PROCESS_ITEMS = 50
MAX_HEALTH_DETAIL_KEYS = 50
MAX_HEALTH_DETAIL_LIST_ITEMS = 50

_SAFE_VERSION_PROBE_BINARIES = frozenset({"amplifier-unified", "amplifier-unified.exe"})

_BENIGN_KEY_NAMES = frozenset({
    "max_tokens",
    "min_tokens",
    "tokens_used",
    "token_count",
    "prompt_tokens",
    "completion_tokens",
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "cached_tokens",
    "reasoning_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
    "token_usage",
    "tokens",
    "key_count",
    "key_type",
    "key_name",
    "hotkey",
    "keyboard",
    "keyboard_layout",
    "public_key_algorithm",
    "author",
    "authors",
    "authority",
    "auth_mode",
    "auth_type",
    "auth_method",
    "auth_provider",
    "auth_required",
    "auth_enabled",
    "authenticated",
    "access_mode",
})

_EXACT_SENSITIVE_KEYS = frozenset({
    "key",
    "pass",
    "pwd",
    "passwd",
    "dsn",
    "auth",
    "session_id",
    "sessionid",
    "jsessionid",
    "phpsessid",
    "access_key_id",
    "authorization",
    "proxy_authorization",
    "cookie",
    "cookies",
    "set_cookie",
    "x_api_key",
    "x_auth_token",
    "x_access_token",
    "x_amz_signature",
    "x_amz_security_token",
    "x_amz_credential",
})

_SENSITIVE_SUBSTRINGS = (
    "secret",
    "key",
    "token",
    "passw",
    "credential",
    "passphrase",
)

_SENSITIVE_QUERY_KEYS = frozenset({
    "token",
    "code",
    "sig",
    "signature",
    "sas",
    "key",
    "secret",
    "auth",
    "password",
    "passwd",
    "pwd",
    "pass",
    "session_id",
    "sessionid",
    "jsessionid",
    "phpsessid",
    "sid",
    "x_amz_signature",
    "x_amz_security_token",
    "x_amz_credential",
})

# Strictly single-pass linear URL character tables (scanned via str.find("://"), zero regex backtracking).
_URL_SCHEME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789+.-")
_URL_DELIM_CHARS = frozenset(" \t\r\n\v\f\"'<>")
_HOST_CHARS_RE = re.compile(r"^[A-Za-z0-9._:\[\]-]+$")

# Strictly linear-time quoted value scanners: every alternation branch has disjoint leading chars
# and handles truncated/unclosed quotes at EOL without backtracking.
_DOUBLE_QUOTED_VAL_RE = re.compile(r'"(?:[^"\\\r\n]|\\[^\r\n])*(?:"|\\?(?=\r|\n|$))')
_SINGLE_QUOTED_VAL_RE = re.compile(r"'(?:[^'\\\r\n]|\\[^\r\n])*(?:'|\\?(?=\r|\n|$))")
_ESCAPED_DOUBLE_QUOTED_VAL_RE = re.compile(r'\\"(?:[^\\\r\n]|\\\\|\\[^"\\\r\n])*(?:\\"|\\?(?=\r|\n|$))')
_ESCAPED_SINGLE_QUOTED_VAL_RE = re.compile(r"\\'(?:[^\\\r\n]|\\\\|\\[^'\\\r\n])*(?:\\'|\\?(?=\r|\n|$))")

_UNQUOTED_JSON_SCALAR_RE = re.compile(r"[^\s\"',}\]\[\r\n]+")
_ESCAPED_UNQUOTED_JSON_SCALAR_RE = re.compile(r"[^\s\"',}\]\[\r\n\\]+")
_UNQUOTED_KV_VAL_RE = re.compile(r"[^\s\"'&,;}{]+")
_UNQUOTED_HEADER_VAL_RE = re.compile(r"[^\r\n;\"',}{]+")

# Prefix-only key scanners: non-sensitive keys advance past the prefix without ever scanning values.
_QUOTED_KEY_PREFIX_RE = re.compile(
    r'(?:(?<!\\)"([A-Za-z0-9_.-]+)"|(?<!\\)\'([A-Za-z0-9_.-]+)\'|\\"([A-Za-z0-9_.-]+)\\"|\\\'([A-Za-z0-9_.-]+)\\\')[ \t]*:[ \t]*'
)
_COOKIE_HEADER_RE = re.compile(
    r"(?<![\w\"'\\])((?:Set[-_])?Cookies?[ \t]*[:=][ \t]*)([^\r\n]+)",
    re.IGNORECASE,
)
_AUTH_HEADER_RE = re.compile(
    r"(?<![\w\"'\\])((?:Proxy-)?Authorization[ \t]*[:=][ \t]*"
    r"(?:(?:Bearer|Basic|Token|ApiKey|Api-Key|Digest|OAuth|HMAC|Negotiate|NTLM|SharedKey|"
    r"SharedAccessSignature|AWS4-HMAC-SHA256)[ \t]+)?)([^\r\n]+)",
    re.IGNORECASE,
)
_SENSITIVE_HEADER_PREFIX_RE = re.compile(
    r"(?<![\w\"'\\])((?:X-API-Key|X-Auth-Token|X-Access-Token|X-Session-Token|X-Amz-Security-Token|X-Amz-Signature)[ \t]*[:=][ \t]*)",
    re.IGNORECASE,
)
_STANDALONE_SCHEME_RE = re.compile(
    r"\b(Bearer|Basic)[ \t]+([A-Za-z0-9._~+/=-]{8,})",
    re.IGNORECASE,
)
_KNOWN_TOKEN_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bsk-(?:ant-|proj-|live-|test-)?[A-Za-z0-9_-]{12,}\b"), "[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{16,}\b"), "[REDACTED]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "[REDACTED]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"), "[REDACTED]"),
    (re.compile(r"\bAIza[A-Za-z0-9_-]{20,}\b"), "[REDACTED]"),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED]"),
    (
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
        "[REDACTED_JWT]",
    ),
)
# Matches URL query (?k=v, &k=v), fragment (#k=v), and matrix (;k=v) parameters linearly.
_QUERY_PARAM_RE = re.compile(r"([?&#;]([A-Za-z0-9_.-]+)=)([^?&#;\s\"'<>]+)")
# Left-anchored on ASCII [A-Za-z0-9_.-] so non-matching runs never re-scan quadratically,
# while keys directly after non-ASCII text (e.g. "失败password=...") still redact cleanly.
_KV_PREFIX_RE = re.compile(r"(?<![A-Za-z0-9_.-])(?:--)?([A-Za-z0-9_.-]+)[ \t]*([=:])[ \t]*")
_CLI_FLAG_PREFIX_RE = re.compile(r"(?<![A-Za-z0-9_.-])--([A-Za-z0-9_-]+)[ \t]+")

_ERROR_LINE_RE = re.compile(
    r"(?:\b(?:ERROR|CRITICAL|FATAL|EXCEPTION|TRACEBACK|PANIC|UNHANDLED)\b|"
    r"Traceback \(most recent call last\):|\b[A-Za-z_]*Error:)",
    re.IGNORECASE,
)

_VERSION_TOKEN_RE = re.compile(r"\b(v?\d+\.\d+\.\d+(?:[-+][A-Za-z0-9._-]+)?)\b")

_CONFIG_FILENAMES = (
    "consumer-network.json",
    "consumer-installation.json",
    "consumer-install.json",
    "server.json",
    "runtime.json",
    "host.json",
    "connection.json",
    "settings.json",
    "config.json",
)


def _normalize_key_name(raw_key: str) -> str:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", raw_key.strip().lstrip("-"))
    return re.sub(r"[^a-z0-9]+", "_", spaced.lower()).strip("_")


def _is_sensitive_key(raw_key: str) -> bool:
    norm = _normalize_key_name(raw_key)
    if not norm or norm in _BENIGN_KEY_NAMES:
        return False
    if norm.endswith((
        "_tokens",
        "_token_count",
        "_tokens_used",
        "_token_limit",
        "_token_budget",
        "_error",
        "_exception",
    )):
        return False
    if norm in _EXACT_SENSITIVE_KEYS or norm.endswith("_pass"):
        return True
    if any(word in norm for word in ("hotkey", "keyboard", "monkey", "turkey", "donkey")):
        return False
    return any(word in norm for word in _SENSITIVE_SUBSTRINGS)


def _is_sensitive_query_key(raw_key: str) -> bool:
    norm = _normalize_key_name(raw_key)
    if not norm or norm in _BENIGN_KEY_NAMES:
        return False
    if norm in _SENSITIVE_QUERY_KEYS or norm.endswith(("_signature", "_sig", "_pass", "_session_id", "_sessionid")):
        return True
    return _is_sensitive_key(raw_key)


def _redact_url_userinfo_candidate(raw: str) -> str:
    scheme_end = raw.index("://") + 3
    prefix = raw[:scheme_end]
    rest = raw[scheme_end:]
    q_idx = rest.find("?")
    h_idx = rest.find("#")
    if q_idx == -1 and h_idx == -1:
        before_qf, qf = rest, ""
    elif q_idx == -1:
        before_qf, qf = rest[:h_idx], rest[h_idx:]
    elif h_idx == -1:
        before_qf, qf = rest[:q_idx], rest[q_idx:]
    else:
        cut = min(q_idx, h_idx)
        before_qf, qf = rest[:cut], rest[cut:]
    if "@" not in before_qf:
        # Handle RFC-invalid URLs with unencoded '?' or '#' inside user:pass (e.g., https://user:pa#S@host/x)
        # while leaving query/fragment emails like https://host?email=a@b.com untouched.
        if qf and ":" in before_qf and "/" not in before_qf:
            user_part, after_colon = before_qf.split(":", 1)
            is_host_port = ("." in user_part or user_part.lower() == "localhost") and after_colon.isdigit()
            if not is_host_port and "@" in qf:
                at_idx = rest.rfind("@")
                after_at = rest[at_idx + 1 :]
                cand_host = after_at.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0].rstrip(",);}]\\")
                if not after_at or (cand_host and _HOST_CHARS_RE.match(cand_host)):
                    return f"{prefix}[REDACTED]@{after_at}"
        return raw
    slash_idx = before_qf.find("/")
    if slash_idx == -1:
        _userinfo, host_tail = before_qf.rsplit("@", 1)
        return f"{prefix}[REDACTED]@{host_tail}{qf}"
    first_seg = before_qf[:slash_idx]
    last_at = before_qf.rfind("@")
    if last_at < slash_idx:
        _userinfo, host_part = first_seg.rsplit("@", 1)
        return f"{prefix}[REDACTED]@{host_part}{before_qf[slash_idx:]}{qf}"
    # last_at > slash_idx: detect user:pass containing '/' before the last @host (e.g. user:p@ss/w@rd@host/path)
    if ":" in first_seg:
        user_part, after_colon = first_seg.split(":", 1)
        is_host_port = ("." in user_part or user_part.lower() == "localhost") and after_colon.isdigit()
        if not is_host_port:
            after_at = before_qf[last_at + 1 :]
            candidate_host = after_at.split("/", 1)[0].rstrip(",);}]\\")
            if not after_at or (candidate_host and _HOST_CHARS_RE.match(candidate_host)):
                return f"{prefix}[REDACTED]@{after_at}{qf}"
    if "@" in first_seg:
        _userinfo, host_part = first_seg.rsplit("@", 1)
        return f"{prefix}[REDACTED]@{host_part}{before_qf[slash_idx:]}{qf}"
    return raw


def _find_scheme_start(text: str, sep: int, lower_bound: int) -> int:
    """Return start index of a valid RFC 3986 scheme immediately preceding `sep`, or `sep` if none."""
    scheme_start = sep
    while scheme_start > lower_bound and text[scheme_start - 1] in _URL_SCHEME_CHARS:
        scheme_start -= 1
    while scheme_start < sep and not (text[scheme_start].isascii() and text[scheme_start].isalpha()):
        scheme_start += 1
    return scheme_start


def _redact_url_userinfo(text: str) -> str:
    """Redact userinfo credentials in any scheme:// URL via strictly single-pass str.find('://') scanning."""
    if "://" not in text:
        return text
    out: list[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        sep = text.find("://", pos)
        if sep == -1:
            out.append(text[pos:])
            break
        scheme_start = _find_scheme_start(text, sep, pos)
        if scheme_start >= sep:
            out.append(text[pos : sep + 3])
            pos = sep + 3
            continue
        scan = sep + 3
        url_end = n
        while scan < n:
            next_sep = text.find("://", scan)
            limit = n if next_sep == -1 else next_sep
            idx = scan
            while idx < limit and text[idx] not in _URL_DELIM_CHARS:
                idx += 1
            if idx < limit:
                url_end = idx
                break
            if next_sep == -1:
                url_end = n
                break
            next_scheme_start = _find_scheme_start(text, next_sep, scan)
            if next_scheme_start < next_sep:
                url_end = next_scheme_start
                break
            scan = next_sep + 3
        if url_end > sep + 3:
            out.append(text[pos:scheme_start])
            out.append(_redact_url_userinfo_candidate(text[scheme_start:url_end]))
            pos = url_end
        else:
            out.append(text[pos : sep + 3])
            pos = sep + 3
    return "".join(out)


def _scan_balanced_container(text: str, start: int, *, escaped: bool = False) -> int:
    """Return end index of a balanced {...} or [...] container on the current line (strictly O(n))."""
    n = len(text)
    depth = 0
    in_quote: str | None = None
    i = start
    while i < n:
        ch = text[i]
        if ch in "\r\n":
            break
        if in_quote is not None:
            if ch == "\\":
                if escaped and i + 1 < n and text[i + 1] == in_quote:
                    in_quote = None
                    i += 2
                    continue
                i += 2
                continue
            if not escaped and ch == in_quote:
                in_quote = None
            i += 1
            continue
        if escaped and ch == "\\" and i + 1 < n and text[i + 1] in {'"', "'"}:
            in_quote = text[i + 1]
            i += 2
            continue
        if not escaped and ch in {'"', "'"}:
            in_quote = ch
            i += 1
            continue
        if ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
            if depth <= 0:
                return i + 1
        i += 1
    return i


def _redact_quoted_kv_pairs(text: str) -> str:
    """Redact sensitive JSON / quoted / escaped-JSON key values (strings, scalars, objects, arrays) in O(n)."""
    out: list[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        match = _QUOTED_KEY_PREFIX_RE.search(text, pos)
        if match is None:
            out.append(text[pos:])
            break
        key = match.group(1) or match.group(2) or match.group(3) or match.group(4) or ""
        is_escaped = bool(match.group(3) or match.group(4))
        val_start = match.end()
        if not _is_sensitive_key(key) or val_start >= n:
            out.append(text[pos:val_start])
            pos = val_start
            continue
        out.append(text[pos:val_start])
        if is_escaped:
            if text.startswith('\\"', val_start):
                val_m = _ESCAPED_DOUBLE_QUOTED_VAL_RE.match(text, val_start)
                if val_m:
                    out.append('\\"[REDACTED]\\"')
                    pos = val_m.end()
                    continue
            elif text.startswith("\\'", val_start):
                val_m = _ESCAPED_SINGLE_QUOTED_VAL_RE.match(text, val_start)
                if val_m:
                    out.append("\\'[REDACTED]\\'")
                    pos = val_m.end()
                    continue
            elif text[val_start] in "{[":
                val_end = _scan_balanced_container(text, val_start, escaped=True)
                out.append('\\"[REDACTED]\\"')
                pos = val_end
                continue
            else:
                val_m = _ESCAPED_UNQUOTED_JSON_SCALAR_RE.match(text, val_start)
                if val_m:
                    raw_val = val_m.group(0)
                    if raw_val.lower() not in {"null", "true", "false"} and not raw_val.startswith("[REDACTED"):
                        out.append("[REDACTED]")
                        pos = val_m.end()
                        continue
        else:
            if text[val_start] == '"':
                val_m = _DOUBLE_QUOTED_VAL_RE.match(text, val_start)
                if val_m:
                    out.append('"[REDACTED]"')
                    pos = val_m.end()
                    continue
            elif text[val_start] == "'":
                val_m = _SINGLE_QUOTED_VAL_RE.match(text, val_start)
                if val_m:
                    out.append("'[REDACTED]'")
                    pos = val_m.end()
                    continue
            elif text[val_start] in "{[":
                val_end = _scan_balanced_container(text, val_start, escaped=False)
                out.append('"[REDACTED]"')
                pos = val_end
                continue
            else:
                val_m = _UNQUOTED_JSON_SCALAR_RE.match(text, val_start)
                if val_m:
                    raw_val = val_m.group(0)
                    if raw_val.lower() not in {"null", "true", "false"} and not raw_val.startswith("[REDACTED"):
                        out.append("[REDACTED]")
                        pos = val_m.end()
                        continue
        pos = val_start
    return "".join(out)


def _match_quoted_value(text: str, val_start: int) -> tuple[str, int] | None:
    """Match an escaped or unescaped quoted value at `val_start` in O(n) and return (replacement, end_pos)."""
    if text.startswith('\\"', val_start):
        val_m = _ESCAPED_DOUBLE_QUOTED_VAL_RE.match(text, val_start)
        if val_m:
            return '\\"[REDACTED]\\"', val_m.end()
    elif text.startswith("\\'", val_start):
        val_m = _ESCAPED_SINGLE_QUOTED_VAL_RE.match(text, val_start)
        if val_m:
            return "\\'[REDACTED]\\'", val_m.end()
    elif text[val_start] == '"':
        val_m = _DOUBLE_QUOTED_VAL_RE.match(text, val_start)
        if val_m:
            return '"[REDACTED]"', val_m.end()
    elif text[val_start] == "'":
        val_m = _SINGLE_QUOTED_VAL_RE.match(text, val_start)
        if val_m:
            return "'[REDACTED]'", val_m.end()
    return None


def _redact_sensitive_headers(text: str) -> str:
    """Redact custom sensitive HTTP header values (quoted or unquoted) in strictly O(n)."""
    out: list[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        match = _SENSITIVE_HEADER_PREFIX_RE.search(text, pos)
        if match is None:
            out.append(text[pos:])
            break
        val_start = match.end()
        out.append(text[pos:val_start])
        if val_start >= n:
            pos = val_start
            break
        quoted = _match_quoted_value(text, val_start)
        if quoted is not None:
            out.append(quoted[0])
            pos = quoted[1]
            continue
        val_m = _UNQUOTED_HEADER_VAL_RE.match(text, val_start)
        if val_m:
            out.append("[REDACTED]")
            pos = val_m.end()
        else:
            pos = val_start
    return "".join(out)


def _redact_query_param(match: re.Match[str]) -> str:
    prefix, key, val = match.groups()
    if val.startswith("[REDACTED"):
        return match.group(0)
    if _is_sensitive_query_key(key):
        return f"{prefix}[REDACTED]"
    return match.group(0)


_AUTH_SCHEMES = frozenset({
    "bearer",
    "basic",
    "token",
    "apikey",
    "api-key",
    "digest",
    "oauth",
    "hmac",
    "negotiate",
    "ntlm",
    "sharedkey",
    "sharedaccesssignature",
    "aws4-hmac-sha256",
})


def _redact_kv_pairs(text: str) -> str:
    """Redact sensitive unquoted/quoted/escaped-quoted key=value and key:value pairs in O(n)."""
    out: list[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        match = _KV_PREFIX_RE.search(text, pos)
        if match is None:
            out.append(text[pos:])
            break
        key = match.group(1)
        val_start = match.end()
        out.append(text[pos:val_start])
        if not _is_sensitive_key(key) or val_start >= n:
            pos = val_start
            continue
        quoted = _match_quoted_value(text, val_start)
        if quoted is not None:
            out.append(quoted[0])
            pos = quoted[1]
            continue
        if text[val_start] in "{[":
            val_end = _scan_balanced_container(text, val_start, escaped=False)
            out.append('"[REDACTED]"')
            pos = val_end
            continue
        val_m = _UNQUOTED_KV_VAL_RE.match(text, val_start)
        if val_m:
            raw_val = val_m.group(0)
            if raw_val.startswith("[REDACTED") or raw_val.lower() in {"null", "true", "false"}:
                out.append(raw_val)
                pos = val_m.end()
                continue
            if _normalize_key_name(key) in {"authorization", "proxy_authorization"} and raw_val.lower() in _AUTH_SCHEMES:
                out.append(raw_val)
                pos = val_m.end()
                continue
            out.append("[REDACTED]")
            pos = val_m.end()
            continue
        pos = val_start
    return "".join(out)


def _redact_cli_flags(text: str) -> str:
    """Redact sensitive space-separated CLI --flag values (including escaped quotes) in O(n)."""
    out: list[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        match = _CLI_FLAG_PREFIX_RE.search(text, pos)
        if match is None:
            out.append(text[pos:])
            break
        key = match.group(1)
        val_start = match.end()
        out.append(text[pos:val_start])
        if not _is_sensitive_key(key) or val_start >= n:
            pos = val_start
            continue
        quoted = _match_quoted_value(text, val_start)
        if quoted is not None:
            out.append(quoted[0])
            pos = quoted[1]
            continue
        val_m = _UNQUOTED_KV_VAL_RE.match(text, val_start)
        if val_m:
            raw_val = val_m.group(0)
            if raw_val.startswith("[REDACTED") or raw_val.lower() in {"null", "true", "false"}:
                out.append(raw_val)
                pos = val_m.end()
                continue
            out.append("[REDACTED]")
            pos = val_m.end()
            continue
        pos = val_start
    return "".join(out)


def redact_text(value: str) -> str:
    """Redact tokens, auth headers, cookies, API keys, passwords, query secrets, and URL credentials."""
    text = str(value)
    was_truncated = len(text) > MAX_REDACT_INPUT_LENGTH
    if was_truncated:
        cut_next = text[MAX_REDACT_INPUT_LENGTH]
        text = text[:MAX_REDACT_INPUT_LENGTH]
        if text and not text[-1].isspace() and not cut_next.isspace():
            # Drop the final whitespace-delimited partial token straddling the cut so a
            # truncated URL credential, JWT, or key prefix can never leak in clear.
            last_ws = -1
            for idx in range(len(text) - 1, -1, -1):
                if text[idx].isspace():
                    last_ws = idx
                    break
            if last_ws >= 0:
                text = text[:last_ws].rstrip()
            else:
                text = "[TRUNCATED]"
    # 1. URL embedded credentials across any scheme (including bare TOKEN@host and passwords with @ or /)
    text = _redact_url_userinfo(text)
    # 2. JSON / quoted / escaped-JSON key-value pairs (including nested objects/arrays)
    text = _redact_quoted_kv_pairs(text)
    # 3. Full Cookie / Set-Cookie header values (every cookie after ';')
    text = _COOKIE_HEADER_RE.sub(r"\1[REDACTED]", text)
    # 4. Authorization / Proxy-Authorization headers through end-of-line (custom schemes, Digest, AWS4, ...)
    text = _AUTH_HEADER_RE.sub(r"\1[REDACTED]", text)
    # 5. Sensitive custom HTTP headers
    text = _redact_sensitive_headers(text)
    # 6. Standalone Bearer / Basic tokens
    text = _STANDALONE_SCHEME_RE.sub(r"\1 [REDACTED]", text)
    # 7. Well-known token / API key / JWT formats
    for pattern, replacement in _KNOWN_TOKEN_PATTERNS:
        text = pattern.sub(replacement, text)
    # 8. URL query (?/&), fragment (#), and matrix (;) parameter secrets
    text = _QUERY_PARAM_RE.sub(_redact_query_param, text)
    # 9. Unquoted/quoted key=value, key:value, and CLI --flag values
    text = _redact_cli_flags(text)
    text = _redact_kv_pairs(text)
    if was_truncated:
        text = f"{text}..."
    return text


def _redact_mapping_bounded(
    value: Any,
    *,
    depth: int = 0,
    max_keys: int = MAX_HEALTH_DETAIL_KEYS,
    max_items: int = MAX_HEALTH_DETAIL_LIST_ITEMS,
) -> tuple[Any, bool]:
    """Recursively redact sensitive keys/values with explicit depth, count, and length bounds."""
    if depth > 6:
        return "[TRUNCATED]", True
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        truncated = len(value) > max_keys
        for idx, (raw_key, item) in enumerate(value.items()):
            if idx >= max_keys:
                break
            key = str(raw_key)
            if _is_sensitive_key(key):
                sanitized[key] = "[REDACTED]"
            else:
                cleaned, child_trunc = _redact_mapping_bounded(
                    item,
                    depth=depth + 1,
                    max_keys=max_keys,
                    max_items=max_items,
                )
                sanitized[key] = cleaned
                truncated = truncated or child_trunc
        return sanitized, truncated
    if isinstance(value, list):
        truncated = len(value) > max_items
        out: list[Any] = []
        for item in value[:max_items]:
            cleaned, child_trunc = _redact_mapping_bounded(
                item,
                depth=depth + 1,
                max_keys=max_keys,
                max_items=max_items,
            )
            out.append(cleaned)
            truncated = truncated or child_trunc
        return out, truncated
    if isinstance(value, str):
        redacted = redact_text(value)
        if len(redacted) > MAX_LINE_LENGTH:
            return redacted[: MAX_LINE_LENGTH - 3] + "...", True
        return redacted, False
    return value, False


def _redact_mapping(value: Any, *, depth: int = 0) -> Any:
    """Recursively redact sensitive keys and token-like string values."""
    cleaned, _ = _redact_mapping_bounded(value, depth=depth)
    return cleaned


def _normalize_os(system_name: str | None) -> str:
    raw = (system_name or _platform.system()).strip().lower()
    if raw.startswith("win"):
        return "windows"
    if raw in {"darwin", "macos", "osx"}:
        return "macos"
    if raw.startswith("linux"):
        return "linux"
    return raw or "unknown"


def _resolve_user(environ: dict[str, str]) -> str | None:
    for key in ("USER", "USERNAME", "LOGNAME"):
        val = (environ.get(key) or "").strip()
        if val:
            return val
    try:
        user = getpass.getuser()
        return user.strip() or None
    except Exception:
        return None


def _resolve_home(home: str | Path | None, environ: dict[str, str]) -> Path:
    if home is not None:
        return Path(home)
    for key in ("HOME", "USERPROFILE"):
        val = (environ.get(key) or "").strip()
        if val:
            return Path(val)
    return Path.home()


def _default_run_command(argv: list[str], *, timeout: float = 5.0) -> tuple[int, str, str]:
    """Run a read-only probe command silently without opening console windows."""
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "capture_output": True,
        "text": True,
        "timeout": timeout,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        completed = subprocess.run(argv, **kwargs)
        return completed.returncode, completed.stdout or "", completed.stderr or ""
    except FileNotFoundError as error:
        return 127, "", str(error)
    except subprocess.TimeoutExpired:
        return 124, "", f"Command timed out after {timeout}s"
    except OSError as error:
        return 1, "", str(error)


def _extract_version(text: str) -> str | None:
    match = _VERSION_TOKEN_RE.search(text or "")
    return match.group(1) if match else None


def _normalize_health_url(raw_url: str, *, append_default_path: bool = True) -> str:
    parts = urlsplit(raw_url.strip())
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
        raise ValueError(f"Unsupported health URL: {raw_url!r}")
    path = parts.path
    if append_default_path and path in {"", "/"}:
        path = "/api/health"
    return urlunsplit((parts.scheme.lower(), parts.netloc, path, parts.query, ""))


def _is_loopback_host(url: str) -> bool:
    host = (urlsplit(url).hostname or "").strip().lower()
    if host in {"localhost", "127.0.0.1", "::1"}:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _read_json_file(path: Path, *, max_bytes: int = 262144) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        if path.stat().st_size > max_bytes:
            return None
        payload = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _read_yaml_file(path: Path, *, max_bytes: int = 262144) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        if path.stat().st_size > max_bytes:
            return None
        payload = yaml.safe_load(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


def _parse_server_yaml(payload: dict[str, Any]) -> tuple[str | None, int | None, bool | None, str | None]:
    """Extract (host, port, tls_enabled, ca_file) from an Amplifier config/server.yaml mapping."""
    server_sec = payload.get("server") if isinstance(payload.get("server"), dict) else {}
    raw_host = payload.get("host") if payload.get("host") is not None else server_sec.get("host")
    host = raw_host.strip() if isinstance(raw_host, str) and raw_host.strip() else None
    if host in {"0.0.0.0", "::"}:
        host = "127.0.0.1"

    raw_port = payload.get("port") if payload.get("port") is not None else server_sec.get("port")
    port = (
        raw_port
        if (not isinstance(raw_port, bool) and isinstance(raw_port, int) and 1 <= raw_port <= 65535)
        else None
    )

    tls_obj = payload.get("tls") if "tls" in payload else server_sec.get("tls")
    tls_enabled: bool | None = None
    ca_file: str | None = None
    if isinstance(tls_obj, bool):
        tls_enabled = tls_obj
    elif isinstance(tls_obj, str):
        low = tls_obj.strip().lower()
        if low in {"none", "off", "false", "disabled"}:
            tls_enabled = False
        elif low:
            tls_enabled = True
    elif isinstance(tls_obj, dict):
        enabled = tls_obj.get("enabled")
        method = tls_obj.get("method") if "method" in tls_obj else tls_obj.get("mode")
        if enabled is False:
            tls_enabled = False
        elif isinstance(method, str) and method.strip().lower() in {"none", "off", "false", "disabled"}:
            tls_enabled = False
        elif enabled is True or (isinstance(method, str) and method.strip()):
            tls_enabled = True
        ca_raw = tls_obj.get("ca_file") or tls_obj.get("ca_cert") or tls_obj.get("caCertificate")
        if isinstance(ca_raw, str) and ca_raw.strip():
            ca_file = ca_raw.strip()

    return host, port, tls_enabled, ca_file


def _find_local_ca_file(dirs: list[Path]) -> str | None:
    for folder in dirs:
        for rel in (Path("config") / "tls" / "ca.crt", Path("tls") / "ca.crt"):
            candidate = folder / rel
            if candidate.is_file():
                return str(candidate)
    return None


def _discover_configured_url_from_files(dirs: list[Path]) -> tuple[str | None, str | None]:
    """Inspect known host config files in discovered directories for a local server URL and CA cert."""
    seen: set[Path] = set()
    for folder in dirs:
        if not folder.is_dir():
            continue
        prioritized_dirs = [folder, *(d for d in dirs if d != folder)]
        for sub in (folder / "config", folder):
            if not sub.is_dir():
                continue

            # Pre-read server.yaml / server.yml in this config directory so tls.method=none overrides TLS defaults.
            yaml_host: str | None = None
            yaml_port: int | None = None
            yaml_tls: bool | None = None
            yaml_ca: str | None = None
            yaml_found = False
            for yaml_name in ("server.yaml", "server.yml"):
                yaml_candidate = sub / yaml_name
                if yaml_candidate in seen or not yaml_candidate.is_file():
                    continue
                seen.add(yaml_candidate)
                yaml_payload = _read_yaml_file(yaml_candidate)
                if yaml_payload is not None:
                    yaml_host, yaml_port, yaml_tls, yaml_ca = _parse_server_yaml(yaml_payload)
                    yaml_found = True
                    break

            for filename in _CONFIG_FILENAMES:
                candidate = sub / filename
                if candidate in seen or not candidate.is_file():
                    continue
                seen.add(candidate)
                payload = _read_json_file(candidate)
                if payload is None:
                    continue
                network = payload.get("network")
                if isinstance(network, dict):
                    origin = network.get("origin")
                    if isinstance(origin, str) and origin.strip().startswith(("http://", "https://")):
                        try:
                            ca_raw = network.get("caCertificate")
                            ca_file = ca_raw.strip() if isinstance(ca_raw, str) and ca_raw.strip() else None
                            url = _normalize_health_url(origin, append_default_path=True)
                            if url.startswith("https://") and ca_file is None:
                                ca_file = _find_local_ca_file(prioritized_dirs)
                            return url, ca_file
                        except ValueError:
                            pass
                # Top-level consumer-network.json schema: {"origin": ..., "caCertificate": ...}
                top_origin = payload.get("origin")
                if isinstance(top_origin, str) and top_origin.strip().startswith(("http://", "https://")):
                    try:
                        ca_raw = payload.get("caCertificate")
                        ca_file = ca_raw.strip() if isinstance(ca_raw, str) and ca_raw.strip() else None
                        url = _normalize_health_url(top_origin, append_default_path=True)
                        if url.startswith("https://") and ca_file is None:
                            ca_file = _find_local_ca_file(prioritized_dirs)
                        return url, ca_file
                    except ValueError:
                        pass
                for key in ("health_url", "server_url", "base_url", "url"):
                    raw = payload.get(key)
                    if isinstance(raw, str) and raw.strip().startswith(("http://", "https://")):
                        try:
                            url = _normalize_health_url(raw, append_default_path=True)
                            ca_file = _find_local_ca_file(prioritized_dirs) if url.startswith("https://") else None
                            return url, ca_file
                        except ValueError:
                            continue
                port = payload.get("port")
                if not isinstance(port, bool) and isinstance(port, int) and 1 <= port <= 65535:
                    host = payload.get("host")
                    if not isinstance(host, str) or not host.strip() or host.strip() in {"0.0.0.0", "::"}:
                        host = yaml_host or "127.0.0.1"
                    local_ca = _find_local_ca_file([folder])
                    if payload.get("tls") is False or payload.get("https") is False:
                        scheme = "http"
                    elif payload.get("tls") or payload.get("https"):
                        scheme = "https"
                    elif yaml_tls is False:
                        scheme = "http"
                    elif filename == "consumer-network.json" or local_ca is not None:
                        # Real consumer-network.json ({schemaVersion, installationId, stableName, port})
                        # serves HTTPS on 127.0.0.1:{port} backed by <home>/config/tls/ca.crt.
                        scheme = "https"
                    else:
                        scheme = "http"
                    url = f"{scheme}://{host.strip()}:{port}/api/health"
                    ca_file = (
                        (yaml_ca or local_ca or _find_local_ca_file(prioritized_dirs))
                        if scheme == "https"
                        else None
                    )
                    return url, ca_file

            # Dev/source config/server.yaml without a JSON network file (e.g. tls.method: none)
            if yaml_found and (yaml_port is not None or yaml_tls is not None or yaml_host is not None):
                host = yaml_host or "127.0.0.1"
                port = yaml_port or 8941
                local_ca = _find_local_ca_file([folder])
                if yaml_tls is False:
                    scheme = "http"
                elif yaml_tls is True or local_ca is not None:
                    scheme = "https"
                else:
                    scheme = "http"
                url = f"{scheme}://{host}:{port}/api/health"
                ca_file = (
                    (yaml_ca or local_ca or _find_local_ca_file(prioritized_dirs))
                    if scheme == "https"
                    else None
                )
                return url, ca_file
    return None, None


def _read_version_from_dir(folder: Path, os_name: str) -> tuple[str | None, str | None]:
    """Read static/baseline version metadata passively without launching executables."""
    if os_name == "macos" and folder.suffix == ".app":
        plist_path = folder / "Contents" / "Info.plist"
        if plist_path.is_file():
            try:
                with plist_path.open("rb") as handle:
                    info = plistlib.load(handle)
                for key in ("CFBundleShortVersionString", "CFBundleVersion"):
                    val = info.get(key)
                    if isinstance(val, str) and val.strip():
                        return val.strip(), "Info.plist"
            except Exception:
                pass
    for meta in (
        "consumer-installation.json",
        "consumer-install.json",
        "version.txt",
        "VERSION",
        "build-info.json",
        "package.json",
    ):
        candidate = folder / meta
        if not candidate.is_file():
            continue
        try:
            raw = candidate.read_text(encoding="utf-8", errors="replace").strip()
            if candidate.suffix == ".json":
                data = json.loads(raw)
                if isinstance(data, dict):
                    probe = data.get("probe")
                    if isinstance(probe, dict) and isinstance(probe.get("version"), str) and probe["version"].strip():
                        return probe["version"].strip(), meta
                    if isinstance(data.get("version"), str) and data["version"].strip():
                        return data["version"].strip(), meta
            else:
                ver = _extract_version(raw)
                if ver:
                    return ver, meta
        except (OSError, ValueError):
            continue
    return None, None


def _discover_amplifier_host(
    *,
    os_name: str,
    home: Path,
    environ: dict[str, str],
    run_command: Callable[..., tuple[int, str, str]],
    which: Callable[[str], str | None],
    system_root: Path | None = None,
) -> tuple[dict[str, Any], str | None, str | None]:
    candidates: list[tuple[Path, str]] = []

    for env_key in ("AMPLIFIER_WEB_HOME", "AMPLIFIER_UNIFIED_HOME", "AMPLIFIER_HOME"):
        val = (environ.get(env_key) or "").strip()
        if val:
            candidates.append((Path(val), "state"))

    if os_name == "windows":
        local_app_data = (
            Path(environ["LOCALAPPDATA"])
            if (environ.get("LOCALAPPDATA") or "").strip()
            else home / "AppData" / "Local"
        )
        app_data = (
            Path(environ["APPDATA"])
            if (environ.get("APPDATA") or "").strip()
            else home / "AppData" / "Roaming"
        )
        candidates.extend([
            (local_app_data / "Amplifier", "install"),
            (local_app_data / "amplifier-host", "install"),
            (local_app_data / "Programs" / "Amplifier", "install"),
            (home / ".amplifier-unified", "state"),
            (home / ".amplifier", "state"),
            (app_data / "Amplifier", "config"),
        ])
        program_files = (environ.get("PROGRAMFILES") or "").strip()
        if program_files:
            candidates.append((Path(program_files) / "Amplifier", "install"))
        binary_names = ("amplifier-unified.exe", "amplifier-host.exe", "amplifier.exe", "Amplifier.exe")
        path_binaries = ("amplifier-unified", "amplifier")
    elif os_name == "macos":
        apps_root = (system_root / "Applications") if system_root else Path("/Applications")
        candidates.extend([
            (apps_root / "Amplifier.app", "app_bundle"),
            (home / "Applications" / "Amplifier.app", "app_bundle"),
            (home / "Library" / "Application Support" / "amplifier-host", "install"),
            (home / "Library" / "Application Support" / "Amplifier", "install"),
            (home / "Library" / "Application Support" / "amplifier-unified", "state"),
            (home / ".amplifier-unified", "state"),
            (home / ".amplifier", "state"),
            (home / "Library" / "Logs" / "Amplifier", "logs"),
        ])
        binary_names = ("amplifier-unified", "amplifier")
        path_binaries = ("amplifier-unified", "amplifier")
    else:
        xdg_data = (
            Path(environ["XDG_DATA_HOME"])
            if (environ.get("XDG_DATA_HOME") or "").strip()
            else home / ".local" / "share"
        )
        xdg_config = (
            Path(environ["XDG_CONFIG_HOME"])
            if (environ.get("XDG_CONFIG_HOME") or "").strip()
            else home / ".config"
        )
        xdg_state = (
            Path(environ["XDG_STATE_HOME"])
            if (environ.get("XDG_STATE_HOME") or "").strip()
            else home / ".local" / "state"
        )
        opt_root = (system_root / "opt") if system_root else Path("/opt")
        candidates.extend([
            (xdg_data / "amplifier-host", "install"),
            (home / ".amplifier-unified", "state"),
            (home / ".amplifier", "state"),
            (xdg_data / "amplifier-unified", "install"),
            (xdg_data / "amplifier", "install"),
            (xdg_config / "amplifier-unified", "config"),
            (xdg_config / "amplifier", "config"),
            (xdg_state / "amplifier-unified", "state"),
            (xdg_state / "amplifier", "state"),
            (opt_root / "amplifier", "install"),
            (opt_root / "Amplifier", "install"),
        ])
        binary_names = ("amplifier-unified", "amplifier")
        path_binaries = ("amplifier-unified", "amplifier")

    seen_paths: set[str] = set()
    existing_dirs: list[dict[str, Any]] = []
    existing_path_objs: list[Path] = []
    state_dir_found: str | None = None
    log_dirs: list[str] = []
    seen_log_dirs: set[str] = set()
    install_evidence: list[str] = []

    def _add_evidence(tag: str) -> None:
        if tag not in install_evidence:
            install_evidence.append(tag)

    def _add_log_dir(folder: Path) -> None:
        key = str(folder)
        if key not in seen_log_dirs and folder.is_dir():
            seen_log_dirs.add(key)
            log_dirs.append(key)

    def _register_dir(folder: Path, kind: str) -> bool:
        nonlocal state_dir_found
        key = str(folder)
        if key in seen_paths or not (folder.exists() and folder.is_dir()):
            return False
        seen_paths.add(key)
        existing_dirs.append({"path": key, "kind": kind, "exists": True})
        existing_path_objs.append(folder)
        if kind == "state" and state_dir_found is None:
            state_dir_found = key
        if kind == "logs":
            _add_log_dir(folder)
        else:
            for sub in (
                folder / "logs",
                folder / "log",
                folder / "config" / "services",
                folder / "app" / "logs",
                folder / "app" / "config" / "services",
                folder,
            ):
                _add_log_dir(sub)
        return True

    # Initial pass + linked consumer installation discovery (<root>/app, paths.home, config/consumer-installation.json)
    queue: list[tuple[Path, str]] = list(candidates)
    idx = 0
    while idx < len(queue):
        folder, kind = queue[idx]
        idx += 1
        if not _register_dir(folder, kind):
            continue

        # Check packaged consumer receipts in install root
        for receipt_name in ("consumer-install.json", "consumer-installation.json"):
            receipt_path = folder / receipt_name
            if receipt_path.is_file():
                _add_evidence(receipt_name)
                receipt = _read_json_file(receipt_path)
                if receipt:
                    linked_home = None
                    paths_obj = receipt.get("paths")
                    if isinstance(paths_obj, dict) and isinstance(paths_obj.get("home"), str):
                        linked_home = paths_obj["home"].strip()
                    elif isinstance(receipt.get("home"), str):
                        linked_home = receipt["home"].strip()
                    if linked_home:
                        queue.append((Path(linked_home), "state"))
                if (folder / "app").is_dir():
                    queue.append((folder / "app", "state"))

        # Check consumer app-home layout (<root>/app) even without top-level receipt yet
        if kind == "install" and (folder / "app").is_dir():
            app_sub = folder / "app"
            if (app_sub / "config").is_dir() or (app_sub / "logs").is_dir():
                queue.append((app_sub, "state"))

        # Check binding file inside app/state home: <home>/config/consumer-installation.json
        binding_path = folder / "config" / "consumer-installation.json"
        if binding_path.is_file():
            _add_evidence("config/consumer-installation.json")
            binding = _read_json_file(binding_path)
            if binding and isinstance(binding.get("root"), str) and binding["root"].strip():
                queue.append((Path(binding["root"].strip()), "install"))

    binary_path: str | None = None
    binary_version: str | None = None
    baseline_version_source: str | None = None
    binary_source: str | None = None

    # 1. Check metadata inside discovered app bundles / install dirs first (silent, no spawn).
    for item, folder in zip(existing_dirs, existing_path_objs):
        if binary_version is None:
            meta_version, meta_source = _read_version_from_dir(folder, os_name)
            if meta_version:
                binary_version = meta_version
                baseline_version_source = meta_source
                if item["kind"] == "install" and meta_source in {"version.txt", "VERSION", "build-info.json"}:
                    _add_evidence("install_metadata")
        if os_name == "macos" and item["kind"] == "app_bundle":
            if (folder / "Contents" / "Info.plist").is_file() or (folder / "Contents" / "MacOS" / "Amplifier").is_file():
                _add_evidence("app_bundle")
            if binary_path is None:
                mac_exec = folder / "Contents" / "MacOS" / "Amplifier"
                if mac_exec.is_file():
                    binary_path = str(mac_exec)
                    binary_source = "discovered"
            continue
        if binary_path is None:
            for name in binary_names:
                for probe in (folder / name, folder / "bin" / name):
                    if probe.is_file():
                        binary_path = str(probe)
                        binary_source = "discovered"
                        break
                if binary_path:
                    break

    # 2. Fall back to PATH lookup for CLI/host binary.
    if binary_path is None:
        for name in path_binaries:
            found = which(name)
            if found:
                binary_path = found
                binary_source = "path"
                break

    if binary_path:
        _add_evidence("binary")

    # 3. Query --version ONLY for the explicit lowercase CLI allowlist (never GUI/launcher binaries).
    if binary_path and binary_version is None:
        is_mac_app_bundle = os_name == "macos" and ".app/Contents/MacOS/" in binary_path
        if not is_mac_app_bundle and Path(binary_path).name.lower() in _SAFE_VERSION_PROBE_BINARIES:
            rc, stdout, stderr = run_command([binary_path, "--version"], timeout=5.0)
            if rc == 0:
                extracted = _extract_version(stdout) or _extract_version(stderr)
                if extracted:
                    binary_version = extracted
                    baseline_version_source = "cli"

    raw_configured_url, configured_ca_file = _discover_configured_url_from_files(existing_path_objs)
    if configured_ca_file is None:
        configured_ca_file = _find_local_ca_file(existing_path_objs)
    installed = bool(install_evidence)
    has_state_only = (not installed) and bool(existing_dirs)

    host_info = {
        "installed": installed,
        "has_state_only": has_state_only,
        "install_evidence": install_evidence,
        "install_dirs": existing_dirs,
        "state_dir": state_dir_found,
        "binary": {
            "path": binary_path,
            "version": binary_version,
            "source": binary_source,
        },
        "baseline_version": binary_version,
        "baseline_version_source": baseline_version_source,
        "configured_url": redact_text(raw_configured_url) if raw_configured_url else None,
        "log_dirs": log_dirs,
    }
    return host_info, raw_configured_url, configured_ca_file


def _parse_json_list(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if isinstance(raw, dict):
        return [raw]
    if isinstance(raw, list):
        return [row for row in raw if isinstance(row, dict)]
    text = str(raw).strip()
    if not text:
        return []
    data = json.loads(text)
    if isinstance(data, dict):
        return [data]
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    return []


def _classify_service_role(name: str) -> str:
    """Distinguish Amplifier host services from helper/sibling services (Reach, Vigil, MCP, etc.)."""
    low = (name or "").strip().lower()
    if any(
        tok in low
        for tok in (
            "reach",
            "vigil",
            "mcp",
            "relay",
            "slack",
            "teams",
            "watch",
            "helper",
            "assistant",
            "constellation",
            "sandbox",
            "bridge",
            "adapter",
            "extra",
        )
    ):
        return "helper"
    if low in {
        "amplifier-unified.service",
        "amplifier-host.service",
        "com.microsoft.amplifier-unified",
        "amplifier",
        "amplifier.service",
    } or low.startswith((
        "amplifierunified",
        "amplifier-unified",
        "amplifier-host",
        "amplifierhost",
        "amplifiersvc",
        "com.microsoft.amplifier-unified",
        "com.microsoft.amplifier.host",
    )):
        return "host"
    return "helper"


def _summarize_service_status(
    items: list[dict[str, Any]],
    errors: list[str],
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """Compute overall host service status from host_items only so helpers never mask host failures."""
    host_items = [item for item in items if item.get("role") == "host"]
    helper_items = [item for item in items if item.get("role") != "host"]
    if any(item["status"] == "running" for item in host_items):
        overall = "running"
    elif any(item["status"] == "failed" for item in host_items):
        overall = "failed"
    elif host_items:
        overall = "stopped"
    elif errors:
        overall = "error"
    else:
        overall = "not_found"
    return overall, host_items, helper_items


def _normalize_windows_state(raw_state: Any) -> str:
    if isinstance(raw_state, int):
        # ScheduledTask state enum: 1=Disabled, 2=Queued, 3=Ready, 4=Running
        # ServiceControllerStatus enum: 1=Stopped, 4=Running
        return {1: "stopped", 2: "ready", 3: "ready", 4: "running"}.get(raw_state, "unknown")
    val = str(raw_state or "").strip().lower()
    if val in {"running", "4"}:
        return "running"
    if val in {"ready", "queued", "3"}:
        return "ready"
    if val in {"disabled"}:
        return "disabled"
    if val in {"stopped", "stoppending", "1"}:
        return "stopped"
    if val in {"failed", "error"}:
        return "failed"
    return "unknown"


def _windows_powershell_exe(environ: dict[str, str]) -> str:
    sys_root = (environ.get("SYSTEMROOT") or environ.get("WINDIR") or "").strip()
    if sys_root:
        sep = "\\" if "\\" in sys_root else "/"
        return f"{sys_root.rstrip('/\\\\')}{sep}System32{sep}WindowsPowerShell{sep}v1.0{sep}powershell.exe"
    return r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"


def _collect_windows_services_and_processes(
    *,
    environ: dict[str, str],
    run_command: Callable[..., tuple[int, str, str]],
    now: datetime,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Collect Windows scheduled tasks, services, and processes in a single UTF-8 PowerShell call."""
    script = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "$OutputEncoding = [System.Text.Encoding]::UTF8; "
        "$err = @{}; "
        "$tasks = @(); "
        "try { "
        "$tasks = @(Get-ScheduledTask -ErrorAction Stop | "
        "Where-Object { $_.TaskName -like '*Amplifier*' } | "
        "Select-Object TaskName, TaskPath, @{Name='State';Expression={$_.State.ToString()}}) "
        "} catch { $err.tasks = $_.Exception.Message }; "
        "$svcs = @(); "
        "try { "
        "$svcs = @(Get-Service -ErrorAction Stop | "
        "Where-Object { $_.Name -like '*Amplifier*' -or $_.DisplayName -like '*Amplifier*' } | "
        "Select-Object Name, DisplayName, @{Name='Status';Expression={$_.Status.ToString()}}) "
        "} catch { $err.services = $_.Exception.Message }; "
        "$procs = @(); "
        "try { "
        "$procs = @(Get-CimInstance Win32_Process -ErrorAction Stop | "
        "Where-Object { $_.Name -match 'amplifier' -or $_.CommandLine -match 'amplifier' } | "
        "Select-Object ProcessId, Name, CreationDate, CommandLine) "
        "} catch { $err.processes = $_.Exception.Message }; "
        "@{tasks=$tasks; services=$svcs; processes=$procs; errors=$err} | ConvertTo-Json -Depth 4 -Compress"
    )
    ps_exe = _windows_powershell_exe(environ)
    rc, stdout, stderr = run_command(
        [ps_exe, "-NoProfile", "-NonInteractive", "-Command", script],
        timeout=10.0,
    )
    if rc != 0:
        msg = redact_text(f"PowerShell probe failed (rc={rc}): {(stderr or stdout).strip()}")[:240]
        service_info = {
            "manager": "windows",
            "status": "error",
            "items": [],
            "host_items": [],
            "helper_items": [],
            "error": msg,
        }
        processes_info = {"status": "error", "items": [], "truncated": False, "error": msg}
        return service_info, processes_info

    payload: dict[str, Any] = {}
    if (stdout or "").strip():
        try:
            parsed = json.loads(stdout)
            if isinstance(parsed, dict):
                payload = parsed
        except ValueError as error:
            msg = redact_text(f"Windows probe parse error: {error}")
            service_info = {
                "manager": "windows",
                "status": "error",
                "items": [],
                "host_items": [],
                "helper_items": [],
                "error": msg,
            }
            processes_info = {"status": "error", "items": [], "truncated": False, "error": msg}
            return service_info, processes_info

    err_map = payload.get("errors") if isinstance(payload.get("errors"), dict) else {}
    svc_items: list[dict[str, Any]] = []
    svc_errors: list[str] = []
    if err_map.get("tasks"):
        svc_errors.append(f"Get-ScheduledTask: {err_map['tasks']}")
    if err_map.get("services"):
        svc_errors.append(f"Get-Service: {err_map['services']}")

    for row in _parse_json_list(payload.get("tasks")):
        name = str(row.get("TaskName") or "").strip()
        if not name:
            continue
        svc_items.append({
            "name": name,
            "kind": "scheduled_task",
            "role": _classify_service_role(name),
            "status": _normalize_windows_state(row.get("State")),
            "pid": None,
            "detail": str(row.get("TaskPath") or "").strip() or None,
        })

    for row in _parse_json_list(payload.get("services")):
        name = str(row.get("Name") or "").strip()
        if not name:
            continue
        svc_items.append({
            "name": name,
            "kind": "windows_service",
            "role": _classify_service_role(name),
            "status": _normalize_windows_state(row.get("Status")),
            "pid": None,
            "detail": str(row.get("DisplayName") or "").strip() or None,
        })

    overall, host_items, helper_items = _summarize_service_status(svc_items, svc_errors)
    service_info = {
        "manager": "windows",
        "status": overall,
        "items": svc_items,
        "host_items": host_items,
        "helper_items": helper_items,
        "error": redact_text("; ".join(svc_errors)) if svc_errors else None,
    }

    if err_map.get("processes"):
        processes_info = {
            "status": "error",
            "items": [],
            "truncated": False,
            "error": redact_text(f"Win32_Process: {err_map['processes']}"),
        }
        return service_info, processes_info

    proc_items: list[dict[str, Any]] = []
    for row in _parse_json_list(payload.get("processes")):
        pid = row.get("ProcessId")
        name = str(row.get("Name") or "").strip()
        command = str(row.get("CommandLine") or "").strip()
        if not isinstance(pid, int) or not _is_relevant_process(name, command):
            continue
        started_at, uptime_seconds = _parse_windows_creation_date(row.get("CreationDate"), now)
        redacted_cmd = redact_text(command)[:MAX_COMMAND_LENGTH] if command else None
        proc_items.append({
            "pid": pid,
            "name": name,
            "role": _classify_process_role(name, command),
            "started_at": started_at,
            "uptime_seconds": uptime_seconds,
            "command": redacted_cmd,
        })
    proc_items.sort(key=lambda entry: entry["pid"])
    proc_truncated = len(proc_items) > MAX_PROCESS_ITEMS
    if proc_truncated:
        proc_items = proc_items[:MAX_PROCESS_ITEMS]
    processes_info = {
        "status": "ok",
        "items": proc_items,
        "truncated": proc_truncated,
        "error": None,
    }
    return service_info, processes_info


def _collect_service_macos(
    home: Path,
    run_command: Callable[..., tuple[int, str, str]],
    *,
    system_root: Path | None = None,
) -> dict[str, Any]:
    items_by_name: dict[str, dict[str, Any]] = {}
    errors: list[str] = []

    agent_dirs = [
        home / "Library" / "LaunchAgents",
        (system_root / "Library" / "LaunchAgents") if system_root else Path("/Library/LaunchAgents"),
    ]
    for folder in agent_dirs:
        if not folder.is_dir():
            continue
        try:
            for plist in sorted(folder.glob("*.plist")):
                if "amplifier" not in plist.name.lower():
                    continue
                label = plist.stem
                try:
                    with plist.open("rb") as handle:
                        parsed = plistlib.load(handle)
                    if isinstance(parsed, dict) and isinstance(parsed.get("Label"), str):
                        label = parsed["Label"]
                except Exception:
                    pass
                items_by_name[label] = {
                    "name": label,
                    "kind": "launch_agent",
                    "role": _classify_service_role(label),
                    "status": "stopped",
                    "pid": None,
                    "detail": str(plist),
                }
        except OSError as error:
            errors.append(str(error))

    rc, stdout, stderr = run_command(["launchctl", "list"], timeout=5.0)
    if rc == 0:
        for line in stdout.splitlines():
            parts = line.split(None, 2)
            if len(parts) < 3:
                continue
            pid_raw, exit_raw, label = parts[0], parts[1], parts[2].strip()
            if "amplifier" not in label.lower():
                continue
            pid = int(pid_raw) if pid_raw.isdigit() else None
            status = "running" if pid is not None else ("failed" if exit_raw not in {"0", "-"} else "stopped")
            existing = items_by_name.get(label)
            detail = existing["detail"] if existing else f"last_exit={exit_raw}"
            items_by_name[label] = {
                "name": label,
                "kind": "launch_agent",
                "role": _classify_service_role(label),
                "status": status,
                "pid": pid,
                "detail": detail,
            }
    else:
        errors.append(f"launchctl list failed (rc={rc}): {(stderr or stdout).strip()[:200]}")

    items = list(items_by_name.values())
    overall, host_items, helper_items = _summarize_service_status(items, errors)
    return {
        "manager": "launchd",
        "status": overall,
        "items": items,
        "host_items": host_items,
        "helper_items": helper_items,
        "error": redact_text("; ".join(errors)) if errors else None,
    }


def _collect_service_linux(run_command: Callable[..., tuple[int, str, str]]) -> dict[str, Any]:
    items_by_name: dict[str, dict[str, Any]] = {}
    errors: list[str] = []

    rc, stdout, stderr = run_command(
        [
            "systemctl",
            "--user",
            "list-units",
            "--type=service",
            "--all",
            "--no-pager",
            "--no-legend",
            "*amplifier*",
        ],
        timeout=5.0,
    )
    if rc == 0:
        for raw_line in stdout.splitlines():
            line = raw_line.strip().lstrip("●* ")
            if not line:
                continue
            parts = line.split(None, 4)
            if len(parts) < 4:
                continue
            unit, load_state, active_state, sub_state = parts[0], parts[1], parts[2], parts[3]
            if "amplifier" not in unit.lower():
                continue
            status = (
                "running"
                if active_state == "active" and sub_state == "running"
                else "failed"
                if active_state == "failed"
                else "stopped"
            )
            items_by_name[unit] = {
                "name": unit,
                "kind": "systemd_user_unit",
                "role": _classify_service_role(unit),
                "status": status,
                "pid": None,
                "detail": f"{load_state}/{active_state}/{sub_state}",
            }
    else:
        errors.append(f"systemctl --user failed (rc={rc}): {(stderr or stdout).strip()[:200]}")

    if rc == 0:
        rc_files, out_files, _ = run_command(
            [
                "systemctl",
                "--user",
                "list-unit-files",
                "--type=service",
                "--no-pager",
                "--no-legend",
                "*amplifier*",
            ],
            timeout=5.0,
        )
        if rc_files == 0:
            for raw_line in out_files.splitlines():
                parts = raw_line.split()
                if len(parts) < 2:
                    continue
                unit, file_state = parts[0], parts[1]
                if "amplifier" not in unit.lower() or unit in items_by_name:
                    continue
                items_by_name[unit] = {
                    "name": unit,
                    "kind": "systemd_user_unit",
                    "role": _classify_service_role(unit),
                    "status": "disabled" if file_state == "disabled" else "stopped",
                    "pid": None,
                    "detail": f"unit_file={file_state}",
                }

    items = list(items_by_name.values())
    overall, host_items, helper_items = _summarize_service_status(items, errors)
    return {
        "manager": "systemd",
        "status": overall,
        "items": items,
        "host_items": host_items,
        "helper_items": helper_items,
        "error": redact_text("; ".join(errors)) if errors else None,
    }


def _resolve_health_target(
    *,
    health_url: str | None,
    environ: dict[str, str],
    configured_url: str | None,
) -> tuple[str, str]:
    if health_url is not None:
        return _normalize_health_url(health_url, append_default_path=True), "explicit"
    for key in ("AMPLIFIER_UNIFIED_URL", "AMPLIFIER_URL"):
        val = (environ.get(key) or "").strip()
        if val:
            return _normalize_health_url(val, append_default_path=True), "env"
    port_raw = (environ.get("AMPLIFIER_PORT") or "").strip()
    if port_raw.isdigit() and 1 <= int(port_raw) <= 65535:
        host = (environ.get("AMPLIFIER_HOST") or "127.0.0.1").strip()
        if host in {"0.0.0.0", "::", ""}:
            host = "127.0.0.1"
        return f"http://{host}:{int(port_raw)}/api/health", "env"
    if configured_url:
        return configured_url, "config"
    return DEFAULT_HEALTH_URL, "default"


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Prevent health probes from silently following redirects to unrelated pages or hosts."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _default_http_probe(
    url: str,
    *,
    timeout: float,
    verify_tls: bool,
    ca_file: str | None = None,
) -> dict[str, Any]:
    """Perform a bounded, proxy-free, redirect-disabled HTTP/HTTPS GET probe against a health endpoint."""
    started = time.monotonic()
    handlers: list[Any] = [urllib.request.ProxyHandler({}), _NoRedirectHandler()]
    is_https = urlsplit(url).scheme == "https"
    if is_https:
        if verify_tls:
            ca_path = ca_file if (ca_file and Path(ca_file).is_file()) else None
            ctx = ssl.create_default_context(cafile=ca_path)
        else:
            ctx = ssl._create_unverified_context()
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": f"amplifier-reach/{__version__}"},
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw_body = resp.read(65536).decode("utf-8", errors="replace")
            elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
            return {
                "reachable": True,
                "http_status": resp.status,
                "body": raw_body,
                "latency_ms": elapsed_ms,
                "tls_verified": verify_tls if is_https else None,
                "error": None,
            }
    except urllib.error.HTTPError as error:
        elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
        try:
            raw_body = error.read(65536).decode("utf-8", errors="replace")
        except Exception:
            raw_body = ""
        return {
            "reachable": True,
            "http_status": error.code,
            "body": raw_body,
            "latency_ms": elapsed_ms,
            "tls_verified": verify_tls if is_https else None,
            "error": redact_text(f"HTTP {error.code}: {error.reason}"),
        }
    except (urllib.error.URLError, TimeoutError, OSError, ssl.SSLError) as error:
        elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
        reason = getattr(error, "reason", error)
        return {
            "reachable": False,
            "http_status": None,
            "body": "",
            "latency_ms": elapsed_ms,
            "tls_verified": (
                False
                if (is_https and isinstance(reason, ssl.SSLError))
                else (verify_tls if is_https else None)
            ),
            "error": redact_text(str(reason)),
        }


def _evaluate_health_status(
    *,
    reachable: bool,
    http_status: Any,
    parsed_body: dict[str, Any] | None,
) -> str:
    """Separate HTTP reachability from confirmed application health."""
    if not reachable:
        return "unreachable"
    if http_status is None or not (200 <= int(http_status) < 300):
        return "unhealthy"
    if parsed_body is None:
        # 2xx with non-JSON / HTML / empty body cannot confirm application health.
        return "unknown"

    ok_flag = parsed_body.get("ok")
    raw_status = parsed_body.get("status")
    reported = raw_status.strip().lower() if isinstance(raw_status, str) else ""

    if ok_flag is False:
        return "unhealthy"
    if reported in {"unhealthy", "failed", "error", "down", "critical"}:
        return "unhealthy"
    if reported in {"degraded", "starting", "initializing", "warning"}:
        return "degraded"
    if reported in {"ok", "healthy"}:
        return "ok"
    if ok_flag is True and not reported:
        return "ok"
    return "unknown"


def _probe_health(
    *,
    health_url: str | None,
    health_timeout: float,
    verify_tls: bool,
    environ: dict[str, str],
    configured_url: str | None,
    configured_ca_file: str | None,
    http_probe: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    url, source = _resolve_health_target(
        health_url=health_url,
        environ=environ,
        configured_url=configured_url,
    )
    if not verify_tls and not _is_loopback_host(url):
        raise AmplifierReachError(
            "invalid_request",
            "verify_tls=False (--insecure) is only permitted for loopback health URLs.",
        )

    probe_kwargs: dict[str, Any] = {"timeout": health_timeout, "verify_tls": verify_tls}
    # Pass the discovered local CA ONLY for loopback config/default probes, never explicit/env/public URLs.
    if source in {"config", "default"} and configured_ca_file is not None and _is_loopback_host(url):
        try:
            params = inspect.signature(http_probe).parameters
            if "ca_file" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
                probe_kwargs["ca_file"] = configured_ca_file
        except (TypeError, ValueError):
            pass

    raw = http_probe(url, **probe_kwargs)
    if (
        source == "default"
        and not raw.get("reachable")
        and url.startswith("https://")
        and _is_loopback_host(url)
    ):
        err_lower = str(raw.get("error") or "").lower()
        if "wrong_version_number" in err_lower or "wrong version number" in err_lower:
            fallback_url = "http://" + url[len("https://") :]
            fallback_raw = http_probe(fallback_url, timeout=health_timeout, verify_tls=verify_tls)
            if fallback_raw.get("reachable"):
                url = fallback_url
                raw = fallback_raw
    reachable = bool(raw.get("reachable"))
    http_status = raw.get("http_status")
    body = raw.get("body") or ""
    parsed_body: dict[str, Any] | None = None
    details: dict[str, Any] | None = None
    details_truncated = False
    version: str | None = None

    if body:
        try:
            parsed = json.loads(body)
            if isinstance(parsed, dict):
                parsed_body = parsed
                details, details_truncated = _redact_mapping_bounded(parsed)
                for key in ("version", "app_version", "server_version"):
                    val = parsed.get(key)
                    if isinstance(val, str) and val.strip():
                        version = val.strip()
                        break
                if version is None and isinstance(parsed.get("build"), dict):
                    bver = parsed["build"].get("version")
                    if isinstance(bver, str) and bver.strip():
                        version = bver.strip()
        except ValueError:
            pass

    status = _evaluate_health_status(
        reachable=reachable,
        http_status=http_status,
        parsed_body=parsed_body,
    )

    return {
        "url": redact_text(url),
        "source": source,
        "reachable": reachable,
        "status": status,
        "http_status": http_status,
        "version": version,
        "latency_ms": raw.get("latency_ms"),
        "tls_verified": raw.get("tls_verified"),
        "details": details,
        "details_truncated": details_truncated,
        "error": redact_text(raw["error"]) if raw.get("error") else None,
    }


def _classify_process_role(name: str, command: str) -> str:
    combined = f"{name} {command}".lower()
    if "amplifier-reach" in combined or "amplifier_reach" in combined or "amplifier reach" in combined:
        return "reach_helper"
    if "tray" in combined:
        return "amplifier_tray"
    if (
        "amplifier-unified" in combined
        or "amplifier_web" in combined
        or "amplifier-host" in combined
        or "uvicorn" in combined
    ):
        return "amplifier_host"
    if (
        "amplifier.app" in combined
        or "amplifier.exe" in combined
        or "amplifier-client" in combined
        or "electron" in combined
    ):
        return "amplifier_desktop"
    return "other"


def _is_relevant_process(name: str, command: str) -> bool:
    combined = f"{name} {command}".lower()
    if "get-ciminstance" in combined or "ps -axo" in combined or "ps -axww" in combined:
        return False
    return "amplifier" in combined


def _derive_process_name(command: str) -> str:
    """Derive executable display name from a POSIX `ps args=` string in O(n), preserving spaces in macOS .app paths."""
    raw = command or ""
    if len(raw) > MAX_REDACT_INPUT_LENGTH:
        cut_next = raw[MAX_REDACT_INPUT_LENGTH]
        text = raw[:MAX_REDACT_INPUT_LENGTH]
        if text and not text[-1].isspace() and not cut_next.isspace():
            last_ws = -1
            for idx in range(len(text) - 1, -1, -1):
                if text[idx].isspace():
                    last_ws = idx
                    break
            text = text[:last_ws] if last_ws >= 0 else ""
        text = text.strip()
    else:
        text = raw.strip()
    if not text:
        return ""
    marker = "/Contents/MacOS/"
    if marker in text:
        after = text.split(marker, 1)[1]
        # Executable name ends before the first CLI flag (whitespace followed by "-") if present.
        cut = len(after)
        i = 0
        n = len(after)
        while i < n:
            if after[i].isspace():
                ws_start = i
                while i < n and after[i].isspace():
                    i += 1
                if i < n and after[i] == "-":
                    cut = ws_start
                    break
            else:
                i += 1
        exe_part = after[:cut].strip()
        if exe_part:
            return redact_text(exe_part).rsplit("/", 1)[-1][:MAX_PROCESS_NAME_LENGTH]
    first = text.split(None, 1)[0]
    return redact_text(first).rsplit("/", 1)[-1][:MAX_PROCESS_NAME_LENGTH]


def _parse_windows_creation_date(raw: Any, now: datetime) -> tuple[str | None, float | None]:
    if not raw:
        return None, None
    text = str(raw).strip()
    dt: datetime | None = None
    # PowerShell ConvertTo-Json formats DateTime as /Date(1700000000000)/ or ISO-8601
    ms_match = re.match(r"^/Date\((\d+)(?:[+-]\d+)?\)/$", text)
    if ms_match:
        dt = datetime.fromtimestamp(int(ms_match.group(1)) / 1000.0, tz=timezone.utc)
    else:
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            dt = parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            dt = None
    if dt is None:
        return None, None
    uptime = max(0.0, round((now - dt.astimezone(timezone.utc)).total_seconds(), 1))
    return dt.astimezone(timezone.utc).isoformat(), uptime


def _parse_ps_etime(raw: str) -> float | None:
    """Parse POSIX `ps` etime format: [[dd-]hh:]mm:ss into seconds."""
    text = (raw or "").strip()
    if not text:
        return None
    days = 0
    if "-" in text:
        day_part, text = text.split("-", 1)
        if not day_part.isdigit():
            return None
        days = int(day_part)
    pieces = text.split(":")
    if not all(p.isdigit() for p in pieces):
        return None
    if len(pieces) == 2:
        hours, minutes, seconds = 0, int(pieces[0]), int(pieces[1])
    elif len(pieces) == 3:
        hours, minutes, seconds = int(pieces[0]), int(pieces[1]), int(pieces[2])
    else:
        return None
    return float(days * 86400 + hours * 3600 + minutes * 60 + seconds)


def _collect_processes_posix(
    *,
    run_command: Callable[..., tuple[int, str, str]],
    now: datetime,
) -> dict[str, Any]:
    """Collect Amplifier processes on macOS/Linux without `comm=` so paths with spaces never mis-split."""
    items: list[dict[str, Any]] = []
    rc, stdout, stderr = run_command(["ps", "-axww", "-o", "pid=,etime=,args="], timeout=5.0)
    if rc != 0:
        return {
            "status": "error",
            "items": [],
            "truncated": False,
            "error": redact_text(f"ps probe failed (rc={rc}): {(stderr or stdout).strip()}")[:240],
        }
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split(None, 2)
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        pid = int(parts[0])
        etime_raw = parts[1]
        command = parts[2].strip()
        name = _derive_process_name(command)
        if not _is_relevant_process(name, command):
            continue
        uptime_seconds = _parse_ps_etime(etime_raw)
        started_at = (
            datetime.fromtimestamp(now.timestamp() - uptime_seconds, tz=timezone.utc).isoformat()
            if uptime_seconds is not None
            else None
        )
        items.append({
            "pid": pid,
            "name": name,
            "role": _classify_process_role(name, command),
            "started_at": started_at,
            "uptime_seconds": uptime_seconds,
            "command": redact_text(command)[:MAX_COMMAND_LENGTH],
        })
    items.sort(key=lambda entry: entry["pid"])
    truncated = len(items) > MAX_PROCESS_ITEMS
    if truncated:
        items = items[:MAX_PROCESS_ITEMS]
    return {"status": "ok", "items": items, "truncated": truncated, "error": None}


def _classify_error_level(line: str) -> str:
    upper = line.upper()
    if "CRITICAL" in upper or "FATAL" in upper or "PANIC" in upper:
        return "critical"
    if "TRACEBACK" in upper or "EXCEPTION" in upper:
        return "exception"
    if "WARN" in upper:
        return "warning"
    return "error"


def _read_tail_lines(path: Path, max_bytes: int) -> list[tuple[int | None, str]]:
    """Read up to the last `max_bytes` of a log file without loading whole large files."""
    size = path.stat().st_size
    with path.open("rb") as handle:
        partial = size > max_bytes
        if partial:
            handle.seek(size - max_bytes)
        raw = handle.read(max_bytes)
    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if partial and lines:
        # Drop the likely truncated first line when seeking mid-file.
        lines = lines[1:]
        return [(None, line) for line in lines]
    return [(idx + 1, line) for idx, line in enumerate(lines)]


def _collect_journalctl_errors(
    *,
    service_info: dict[str, Any] | None,
    max_error_lines: int,
    run_command: Callable[..., tuple[int, str, str]],
) -> dict[str, Any] | None:
    """Fall back to Linux user journald for discovered Amplifier host units when file logs are absent."""
    host_units = [
        item["name"]
        for item in (service_info or {}).get("host_items", [])
        if item.get("kind") == "systemd_user_unit" and item.get("name")
    ]
    if not host_units:
        return None

    scanned: list[str] = []
    all_entries: list[dict[str, Any]] = []
    errors: list[str] = []

    for unit in host_units[:2]:
        rc, stdout, stderr = run_command(
            [
                "journalctl",
                "--user",
                "-u",
                unit,
                "-p",
                "err",
                "-n",
                str(max_error_lines),
                "--no-pager",
            ],
            timeout=5.0,
        )
        if rc != 0:
            errors.append(redact_text(f"journalctl({unit}) failed (rc={rc}): {(stderr or stdout).strip()}")[:240])
            continue
        source_label = f"journald:{unit}"
        scanned.append(source_label)
        for raw_line in stdout.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("-- "):
                continue
            redacted = redact_text(line)
            if len(redacted) > MAX_LINE_LENGTH:
                redacted = redacted[: MAX_LINE_LENGTH - 3] + "..."
            all_entries.append({
                "file": source_label,
                "line_number": None,
                "level": _classify_error_level(line[:MAX_REDACT_INPUT_LENGTH]),
                "message": redacted,
            })

    if not scanned and not all_entries:
        return None

    truncated = len(all_entries) > max_error_lines
    entries = all_entries[-max_error_lines:] if truncated else all_entries
    return {
        "status": "ok" if entries else "no_logs",
        "source": "journald",
        "max_lines": max_error_lines,
        "truncated": truncated,
        "scanned_files": scanned,
        "entries": entries,
        "error": redact_text("; ".join(errors)) if errors else None,
    }


def _collect_recent_errors(
    *,
    log_dirs: list[str],
    max_error_lines: int,
    log_tail_bytes: int,
    os_name: str = "unknown",
    service_info: dict[str, Any] | None = None,
    run_command: Callable[..., tuple[int, str, str]] | None = None,
) -> dict[str, Any]:
    if max_error_lines == 0:
        return {
            "status": "ok",
            "source": "files",
            "max_lines": 0,
            "truncated": False,
            "scanned_files": [],
            "entries": [],
            "error": None,
        }

    candidates: list[Path] = []
    seen_files: set[Path] = set()
    for folder_raw in log_dirs:
        folder = Path(folder_raw)
        if not folder.is_dir():
            continue
        try:
            for child in folder.iterdir():
                if not child.is_file():
                    continue
                if child.suffix.lower() not in {".log", ".err", ".out"}:
                    continue
                resolved = child.resolve()
                if resolved not in seen_files:
                    seen_files.add(resolved)
                    candidates.append(child)
        except OSError:
            continue

    if not candidates:
        if os_name == "linux" and run_command is not None:
            journal_result = _collect_journalctl_errors(
                service_info=service_info,
                max_error_lines=max_error_lines,
                run_command=run_command,
            )
            if journal_result is not None:
                return journal_result
        return {
            "status": "no_logs",
            "source": "files",
            "max_lines": max_error_lines,
            "truncated": False,
            "scanned_files": [],
            "entries": [],
            "error": None,
        }

    def _safe_mtime(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0

    candidates.sort(key=_safe_mtime, reverse=True)
    selected = candidates[:MAX_SCANNED_LOG_FILES]
    all_entries: list[dict[str, Any]] = []
    scanned: list[str] = []
    errors: list[str] = []

    for log_file in selected:
        scanned.append(str(log_file))
        try:
            lines = _read_tail_lines(log_file, log_tail_bytes)
        except OSError as error:
            errors.append(f"{log_file.name}: {error}")
            continue
        for line_no, text in lines:
            snippet = text.strip()
            if not snippet:
                continue
            if not _ERROR_LINE_RE.search(snippet[:MAX_REDACT_INPUT_LENGTH]):
                continue
            redacted = redact_text(snippet)
            if len(redacted) > MAX_LINE_LENGTH:
                redacted = redacted[: MAX_LINE_LENGTH - 3] + "..."
            all_entries.append({
                "file": str(log_file),
                "line_number": line_no,
                "level": _classify_error_level(snippet[:MAX_REDACT_INPUT_LENGTH]),
                "message": redacted,
            })

    truncated = len(all_entries) > max_error_lines
    entries = all_entries[-max_error_lines:] if truncated else all_entries
    return {
        "status": "ok" if not errors or entries else "error",
        "source": "files",
        "max_lines": max_error_lines,
        "truncated": truncated,
        "scanned_files": scanned,
        "entries": entries,
        "error": redact_text("; ".join(errors)) if errors else None,
    }


def _collect_reach_status(
    *,
    state_dir: Path,
    reach_info: dict[str, Any] | None,
) -> dict[str, Any]:
    if reach_info is not None:
        raw_err = reach_info.get("error")
        return {
            "version": reach_info.get("version", __version__),
            "state_dir": str(reach_info.get("state_dir", state_dir)),
            "helper_running": bool(reach_info.get("helper_running", True)),
            "helper_reachable": reach_info.get("helper_reachable", True),
            "helper_version": reach_info.get("helper_version", __version__),
            "device_id": reach_info.get("device_id"),
            "access_mode": reach_info.get("access_mode"),
            "native_ready": reach_info.get("native_ready"),
            "native_platform": reach_info.get("native_platform"),
            "error": redact_text(str(raw_err)) if raw_err else None,
        }

    from amplifier_reach.installation import inspect_installation

    try:
        inspected = inspect_installation(state_dir)
    except Exception as error:
        return {
            "version": __version__,
            "state_dir": str(state_dir),
            "helper_running": False,
            "helper_reachable": False,
            "helper_version": None,
            "device_id": None,
            "access_mode": None,
            "native_ready": None,
            "native_platform": None,
            "error": redact_text(str(error)),
        }

    device = inspected.get("device") if isinstance(inspected.get("device"), dict) else {}
    install_meta = inspected.get("installation") if isinstance(inspected.get("installation"), dict) else {}
    raw_error = inspected.get("error")
    err_msg = (
        redact_text(str(raw_error.get("message")))
        if isinstance(raw_error, dict) and raw_error.get("message")
        else None
    )

    return {
        "version": __version__,
        "state_dir": str(install_meta.get("state_dir") or inspected.get("state_dir") or state_dir),
        "helper_running": bool(inspected.get("running")),
        "helper_reachable": bool(inspected.get("running")),
        "helper_version": device.get("version") or inspected.get("version"),
        "device_id": device.get("device_id") or inspected.get("device_id"),
        "access_mode": device.get("access_mode") or inspected.get("access_mode"),
        "native_ready": None,
        "native_platform": None,
        "error": err_msg,
    }


def _validate_options(
    *,
    health_url: str | None,
    health_timeout: float,
    verify_tls: bool,
    max_error_lines: int,
    log_tail_bytes: int,
) -> None:
    if health_url is not None and (not isinstance(health_url, str) or not health_url.strip()):
        raise AmplifierReachError("invalid_request", "health_url must be a non-empty HTTP or HTTPS URL.")
    if health_url is not None:
        try:
            normalized = _normalize_health_url(health_url)
        except ValueError as error:
            raise AmplifierReachError("invalid_request", str(error)) from None
        if verify_tls is False and not _is_loopback_host(normalized):
            raise AmplifierReachError(
                "invalid_request",
                "verify_tls=False (--insecure) is only permitted for loopback health URLs.",
            )
    if (
        isinstance(health_timeout, bool)
        or not isinstance(health_timeout, (int, float))
        or not (0.5 <= float(health_timeout) <= 30.0)
    ):
        raise AmplifierReachError("invalid_request", "health_timeout must be between 0.5 and 30 seconds.")
    if not isinstance(verify_tls, bool):
        raise AmplifierReachError("invalid_request", "verify_tls must be a boolean.")
    if (
        isinstance(max_error_lines, bool)
        or not isinstance(max_error_lines, int)
        or not (0 <= max_error_lines <= 200)
    ):
        raise AmplifierReachError("invalid_request", "max_error_lines must be an integer between 0 and 200.")
    if (
        isinstance(log_tail_bytes, bool)
        or not isinstance(log_tail_bytes, int)
        or not (1024 <= log_tail_bytes <= 524288)
    ):
        raise AmplifierReachError("invalid_request", "log_tail_bytes must be an integer between 1024 and 524288.")


def collect_diagnostics(
    *,
    health_url: str | None = None,
    health_timeout: float = DEFAULT_HEALTH_TIMEOUT,
    verify_tls: bool = True,
    max_error_lines: int = DEFAULT_MAX_ERROR_LINES,
    log_tail_bytes: int = DEFAULT_LOG_TAIL_BYTES,
    state_dir: str | Path | None = None,
    reach_info: dict[str, Any] | None = None,
    platform_name: str | None = None,
    environ: dict[str, str] | None = None,
    home: str | Path | None = None,
    system_root: str | Path | None = None,
    run_command: Callable[..., tuple[int, str, str]] | None = None,
    http_probe: Callable[..., dict[str, Any]] | None = None,
    which: Callable[[str], str | None] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Collect a single read-only, redacted diagnostics payload for an Amplifier host.

    Works locally or inside a paired Reach helper across Windows, macOS, and Linux.
    """
    _validate_options(
        health_url=health_url,
        health_timeout=health_timeout,
        verify_tls=verify_tls,
        max_error_lines=max_error_lines,
        log_tail_bytes=log_tail_bytes,
    )

    env = dict(os.environ) if environ is None else dict(environ)
    resolved_home = _resolve_home(home, env)
    resolved_system_root = Path(system_root) if system_root is not None else None
    cmd_runner = run_command or _default_run_command
    probe_fn = http_probe or _default_http_probe
    which_fn = which or shutil.which
    timestamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

    system_name = platform_name or _platform.system()
    os_name = _normalize_os(system_name)
    resolved_state_dir = Path(state_dir) if state_dir is not None else state_directory()

    platform_info = {
        "os": os_name,
        "system": system_name,
        "release": _platform.release(),
        "version": _platform.version(),
        "arch": _platform.machine(),
        "hostname": _platform.node() or socket.gethostname(),
        "user": _resolve_user(env),
        "python_version": _platform.python_version(),
    }

    host_info, raw_configured_url, configured_ca_file = _discover_amplifier_host(
        os_name=os_name,
        home=resolved_home,
        environ=env,
        run_command=cmd_runner,
        which=which_fn,
        system_root=resolved_system_root,
    )
    if os_name == "windows":
        service_info, processes_info = _collect_windows_services_and_processes(
            environ=env,
            run_command=cmd_runner,
            now=timestamp,
        )
    elif os_name == "macos":
        service_info = _collect_service_macos(resolved_home, cmd_runner, system_root=resolved_system_root)
        processes_info = _collect_processes_posix(run_command=cmd_runner, now=timestamp)
    elif os_name == "linux":
        service_info = _collect_service_linux(cmd_runner)
        processes_info = _collect_processes_posix(run_command=cmd_runner, now=timestamp)
    else:
        service_info = {
            "manager": "unknown",
            "status": "unsupported",
            "items": [],
            "host_items": [],
            "helper_items": [],
            "error": f"Unsupported OS: {os_name}",
        }
        processes_info = _collect_processes_posix(run_command=cmd_runner, now=timestamp)

    health_info = _probe_health(
        health_url=health_url,
        health_timeout=float(health_timeout),
        verify_tls=verify_tls,
        environ=env,
        configured_url=raw_configured_url,
        configured_ca_file=configured_ca_file,
        http_probe=probe_fn,
    )
    reach_status = _collect_reach_status(
        state_dir=resolved_state_dir,
        reach_info=reach_info,
    )
    recent_errors = _collect_recent_errors(
        log_dirs=host_info.get("log_dirs", []),
        max_error_lines=max_error_lines,
        log_tail_bytes=log_tail_bytes,
        os_name=os_name,
        service_info=service_info,
        run_command=cmd_runner,
    )

    return {
        "schema_version": 1,
        "collected_at": timestamp.isoformat(),
        "platform": platform_info,
        "amplifier_host": host_info,
        "service": service_info,
        "health": health_info,
        "processes": processes_info,
        "reach": reach_status,
        "recent_errors": recent_errors,
    }


def format_diagnostics_summary(report: dict[str, Any]) -> str:
    """Format a structured diagnostics payload as a concise human-readable summary."""
    plat = report.get("platform", {})
    host = report.get("amplifier_host", {})
    svc = report.get("service", {})
    health = report.get("health", {})
    procs = report.get("processes", {})
    reach = report.get("reach", {})
    errs = report.get("recent_errors", {})

    header = (
        f"Host Diagnostics ({plat.get('os', 'unknown')} / {plat.get('arch', '?')} / "
        f"{plat.get('hostname', '?')} / {plat.get('user') or 'unknown-user'})"
    )
    if report.get("collected_via"):
        header += f" [{report['collected_via']}]"
    lines = [header]

    binary = host.get("binary") or {}
    live_ver = str(health["version"]).lstrip("v") if health.get("version") else None
    baseline_raw = host.get("baseline_version") or binary.get("version")
    baseline_ver = str(baseline_raw).lstrip("v") if baseline_raw else None

    if host.get("installed"):
        install_state = "installed"
    elif host.get("has_state_only"):
        install_state = "state only (no installation)"
    else:
        install_state = "not found"

    ver_parts: list[str] = []
    if live_ver:
        ver_parts.append(f"running v{live_ver}")
        if baseline_ver and baseline_ver != live_ver:
            ver_parts.append(f"baseline v{baseline_ver}")
    elif baseline_ver:
        ver_parts.append(f"baseline v{baseline_ver}")
    ver_suffix = f" ({', '.join(ver_parts)})" if ver_parts else ""
    host_loc = (
        host.get("state_dir")
        or (host.get("install_dirs") or [{}])[0].get("path")
        or binary.get("path")
        or "not found"
    )
    lines.append(f"  Amplifier Host: {install_state}{ver_suffix} [{host_loc}]")

    svc_items = svc.get("items") or []
    host_items = svc.get("host_items")
    helper_items = svc.get("helper_items")
    if isinstance(host_items, list) and isinstance(helper_items, list):
        svc_detail = f"{svc.get('manager', 'unknown')}, {len(host_items)} host / {len(helper_items)} helper"
    else:
        svc_detail = f"{svc.get('manager', 'unknown')}, {len(svc_items)} item(s)"
    if svc.get("error"):
        svc_detail += f", error: {svc['error']}"
    lines.append(f"  Service:        {svc.get('status', 'unknown')} ({svc_detail})")

    health_bits = [str(health.get("url", ""))]
    if health.get("http_status") is not None:
        health_bits.append(f"HTTP {health['http_status']}")
    if health.get("latency_ms") is not None:
        health_bits.append(f"{health['latency_ms']} ms")
    if health.get("version"):
        health_bits.append(f"v{str(health['version']).lstrip('v')}")
    if health.get("error"):
        health_bits.append(str(health["error"]))
    lines.append(f"  Health:         {health.get('status', 'unknown')} ({', '.join(b for b in health_bits if b)})")

    proc_items = procs.get("items") or []
    if proc_items:
        preview = ", ".join(f"{item['role']}:{item['pid']}" for item in proc_items[:6])
        if len(proc_items) > 6:
            preview += f", +{len(proc_items) - 6} more"
        trunc = " (truncated)" if procs.get("truncated") else ""
        lines.append(f"  Processes:      {len(proc_items)} running ({preview}){trunc}")
    elif procs.get("error"):
        lines.append(f"  Processes:      error ({procs['error']})")
    else:
        lines.append("  Processes:      0 matching processes")

    reach_state = "running" if reach.get("helper_running") else "stopped"
    reach_extra = [f"v{reach.get('helper_version') or reach.get('version', '?')}"]
    if reach.get("native_ready") is not None:
        reach_extra.append(f"native_ready={str(reach['native_ready']).lower()}")
    if reach.get("error"):
        reach_extra.append(f"error: {reach['error']}")
    lines.append(f"  Reach:          {reach_state} ({', '.join(reach_extra)})")

    entries = errs.get("entries") or []
    scanned = errs.get("scanned_files") or []
    trunc = " (truncated)" if errs.get("truncated") else ""
    lines.append(f"  Recent Errors:  {len(entries)} line(s) across {len(scanned)} file(s){trunc}")
    for entry in entries[-5:]:
        fname = Path(entry["file"]).name if entry.get("file") else "log"
        loc = f"{fname}:{entry['line_number']}" if entry.get("line_number") else fname
        lines.append(f"    - [{loc}] {entry.get('message', '')}")

    return "\n".join(lines)
