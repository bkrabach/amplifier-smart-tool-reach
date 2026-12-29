"""Cross-OS structured diagnostics for Amplifier installations and Reach helpers.

All probes are read-only, silent (no console windows or focus theft), bounded,
and redact credentials before returning. Paths, users, and hostnames are
resolved dynamically per OS; nothing machine- or user-specific is hardcoded.
"""

from __future__ import annotations

import getpass
import inspect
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

from amplifier_reach import __version__
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.state import state_directory

DEFAULT_HEALTH_URL = "http://127.0.0.1:7777/api/health"
DEFAULT_HEALTH_TIMEOUT = 3.0
DEFAULT_MAX_ERROR_LINES = 40
DEFAULT_LOG_TAIL_BYTES = 65536
MAX_SCANNED_LOG_FILES = 8
MAX_LINE_LENGTH = 500
MAX_COMMAND_LENGTH = 240

_SENSITIVE_KEY_WORDS = (
    "token",
    "secret",
    "password",
    "passwd",
    "pwd",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "credential",
    "private_key",
)

_REDACTION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # URL embedded credentials: https://user:pass@host
    (re.compile(r"(https?://)([^:\s/@]+:[^@\s/]+)(@)", re.IGNORECASE), r"\1[REDACTED]\3"),
    # Authorization / sensitive HTTP headers
    (
        re.compile(
            r"((?:Proxy-)?Authorization\s*[:=]\s*(?:Bearer|Basic|Token)\s+)([^\s\"',;}{]+)",
            re.IGNORECASE,
        ),
        r"\1[REDACTED]",
    ),
    (
        re.compile(
            r"((?:X-API-Key|X-Auth-Token|Cookie|Set-Cookie)\s*[:=]\s*)([^\r\n;\"']+)",
            re.IGNORECASE,
        ),
        r"\1[REDACTED]",
    ),
    # Standalone Bearer / Basic schemes
    (re.compile(r"\b(Bearer|Basic)\s+([A-Za-z0-9._~+/=-]{8,})", re.IGNORECASE), r"\1 [REDACTED]"),
    # Well-known token / API key formats
    (re.compile(r"\bsk-(?:ant-|proj-|live-|test-)?[A-Za-z0-9_-]{12,}\b"), "[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{16,}\b"), "[REDACTED]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "[REDACTED]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"), "[REDACTED]"),
    (re.compile(r"\bAIza[A-Za-z0-9_-]{20,}\b"), "[REDACTED]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED]"),
    (
        re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
        "[REDACTED_JWT]",
    ),
    # Key=value / JSON / CLI flag style secrets
    (
        re.compile(
            r"((?:--)?(?:api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|"
            r"session[_-]?token|client[_-]?secret|secret[_-]?key|private[_-]?key|"
            r"password|passwd|pwd|token|secret)\s*(?:=|:|\s)\s*[\"']?)([^\s\"'&,;}{]+)",
            re.IGNORECASE,
        ),
        r"\1[REDACTED]",
    ),
)

_ERROR_LINE_RE = re.compile(
    r"(?:\b(?:ERROR|CRITICAL|FATAL|EXCEPTION|TRACEBACK|PANIC|UNHANDLED)\b|"
    r"Traceback \(most recent call last\):|\b[A-Za-z_]*Error:)",
    re.IGNORECASE,
)

_VERSION_TOKEN_RE = re.compile(r"\b(v?\d+\.\d+\.\d+(?:[-+][A-Za-z0-9._-]+)?)\b")

_CONFIG_FILENAMES = (
    "consumer-installation.json",
    "server.json",
    "runtime.json",
    "host.json",
    "connection.json",
    "settings.json",
    "config.json",
)


def redact_text(value: str) -> str:
    """Redact tokens, auth headers, API keys, passwords, and embedded credentials."""
    text = str(value)
    for pattern, replacement in _REDACTION_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def _redact_mapping(value: Any, *, depth: int = 0) -> Any:
    """Recursively redact sensitive keys and token-like string values."""
    if depth > 6:
        return "[TRUNCATED]"
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for raw_key, item in value.items():
            key = str(raw_key)
            lowered = key.lower().replace("-", "_")
            if any(word in lowered for word in _SENSITIVE_KEY_WORDS):
                sanitized[key] = "[REDACTED]"
            else:
                sanitized[key] = _redact_mapping(item, depth=depth + 1)
        return sanitized
    if isinstance(value, list):
        return [_redact_mapping(item, depth=depth + 1) for item in value[:50]]
    if isinstance(value, str):
        return redact_text(value)
    return value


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


def _discover_configured_url_from_files(dirs: list[Path]) -> tuple[str | None, str | None]:
    """Inspect known host config files in discovered directories for a local server URL and CA cert."""
    seen: set[Path] = set()
    for folder in dirs:
        if not folder.is_dir():
            continue
        for filename in _CONFIG_FILENAMES:
            candidate = folder / filename
            if candidate in seen or not candidate.is_file():
                continue
            seen.add(candidate)
            try:
                if candidate.stat().st_size > 262144:
                    continue
                payload = json.loads(candidate.read_text(encoding="utf-8", errors="replace"))
            except (OSError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            network = payload.get("network")
            if isinstance(network, dict):
                origin = network.get("origin")
                if isinstance(origin, str) and origin.strip().startswith(("http://", "https://")):
                    try:
                        ca_raw = network.get("caCertificate")
                        ca_file = ca_raw.strip() if isinstance(ca_raw, str) and ca_raw.strip() else None
                        return _normalize_health_url(origin, append_default_path=True), ca_file
                    except ValueError:
                        pass
            for key in ("health_url", "server_url", "base_url", "url"):
                raw = payload.get(key)
                if isinstance(raw, str) and raw.strip().startswith(("http://", "https://")):
                    try:
                        return _normalize_health_url(raw, append_default_path=True), None
                    except ValueError:
                        continue
            port = payload.get("port")
            if isinstance(port, int) and 1 <= port <= 65535:
                host = payload.get("host")
                if not isinstance(host, str) or not host.strip() or host.strip() in {"0.0.0.0", "::"}:
                    host = "127.0.0.1"
                scheme = "https" if payload.get("tls") or payload.get("https") else "http"
                return f"{scheme}://{host.strip()}:{port}/api/health", None
    return None, None


def _read_version_from_dir(folder: Path, os_name: str) -> str | None:
    """Read version metadata passively without launching GUI executables."""
    if os_name == "macos" and folder.suffix == ".app":
        plist_path = folder / "Contents" / "Info.plist"
        if plist_path.is_file():
            try:
                with plist_path.open("rb") as handle:
                    info = plistlib.load(handle)
                for key in ("CFBundleShortVersionString", "CFBundleVersion"):
                    val = info.get(key)
                    if isinstance(val, str) and val.strip():
                        return val.strip()
            except Exception:
                pass
    for meta in ("consumer-installation.json", "version.txt", "VERSION", "build-info.json", "package.json"):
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
                        return probe["version"].strip()
                    if isinstance(data.get("version"), str) and data["version"].strip():
                        return data["version"].strip()
            else:
                ver = _extract_version(raw)
                if ver:
                    return ver
        except (OSError, ValueError):
            continue
    return None


def _discover_amplifier_host(
    *,
    os_name: str,
    home: Path,
    environ: dict[str, str],
    run_command: Callable[..., tuple[int, str, str]],
    which: Callable[[str], str | None],
    system_root: Path | None = None,
) -> tuple[dict[str, Any], str | None]:
    candidates: list[tuple[Path, str]] = []

    for env_key in ("AMPLIFIER_UNIFIED_HOME", "AMPLIFIER_HOME"):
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
            (local_app_data / "amplifier-host", "install"),
            (local_app_data / "Programs" / "Amplifier", "install"),
            (local_app_data / "Amplifier", "install"),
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
            (home / ".amplifier-unified", "state"),
            (home / ".amplifier", "state"),
            (home / "Library" / "Application Support" / "Amplifier", "state"),
            (home / "Library" / "Application Support" / "amplifier-unified", "state"),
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

    def _add_log_dir(folder: Path) -> None:
        key = str(folder)
        if key not in seen_log_dirs and folder.is_dir():
            seen_log_dirs.add(key)
            log_dirs.append(key)

    for folder, kind in candidates:
        key = str(folder)
        if key in seen_paths:
            continue
        seen_paths.add(key)
        if folder.exists() and folder.is_dir():
            existing_dirs.append({"path": key, "kind": kind, "exists": True})
            existing_path_objs.append(folder)
            if kind == "state" and state_dir_found is None:
                state_dir_found = key
            if kind == "logs":
                _add_log_dir(folder)
            else:
                for sub in ("logs", "log"):
                    _add_log_dir(folder / sub)
                _add_log_dir(folder)

    binary_path: str | None = None
    binary_version: str | None = None
    binary_source: str | None = None

    # 1. Check metadata inside discovered app bundles / install dirs first (silent, no spawn).
    for item, folder in zip(existing_dirs, existing_path_objs):
        if binary_version is None:
            meta_version = _read_version_from_dir(folder, os_name)
            if meta_version:
                binary_version = meta_version
        if binary_path is None:
            if os_name == "macos" and item["kind"] == "app_bundle":
                mac_exec = folder / "Contents" / "MacOS" / "Amplifier"
                if mac_exec.is_file():
                    binary_path = str(mac_exec)
                    binary_source = "discovered"
                    continue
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

    # 3. Query --version only for CLI-style binaries (never launch a macOS .app GUI executable).
    if binary_path and binary_version is None:
        is_gui_binary = (
            (os_name == "macos" and ".app/Contents/MacOS/" in binary_path)
            or Path(binary_path).name == "Amplifier.exe"
        )
        if not is_gui_binary:
            rc, stdout, stderr = run_command([binary_path, "--version"], timeout=5.0)
            if rc == 0:
                binary_version = _extract_version(stdout) or _extract_version(stderr)

    configured_url, configured_ca_file = _discover_configured_url_from_files(existing_path_objs)

    return {
        "installed": bool(existing_dirs or binary_path),
        "install_dirs": existing_dirs,
        "state_dir": state_dir_found,
        "binary": {
            "path": binary_path,
            "version": binary_version,
            "source": binary_source,
        },
        "configured_url": configured_url,
        "log_dirs": log_dirs,
    }, configured_ca_file


def _parse_json_list(raw: str) -> list[dict[str, Any]]:
    text = (raw or "").strip()
    if not text:
        return []
    data = json.loads(text)
    if isinstance(data, dict):
        return [data]
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    return []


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
    return "unknown"


def _collect_service_windows(run_command: Callable[..., tuple[int, str, str]]) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    errors: list[str] = []

    task_script = (
        "$tasks = @(Get-ScheduledTask -ErrorAction SilentlyContinue | "
        "Where-Object { $_.TaskName -like '*Amplifier*' } | "
        "Select-Object TaskName, TaskPath, @{Name='State';Expression={$_.State.ToString()}}); "
        "if ($tasks.Count -gt 0) { $tasks | ConvertTo-Json -Compress }"
    )
    rc, stdout, stderr = run_command(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", task_script],
        timeout=8.0,
    )
    if rc == 0:
        try:
            for row in _parse_json_list(stdout):
                name = str(row.get("TaskName") or "").strip()
                if not name:
                    continue
                items.append({
                    "name": name,
                    "kind": "scheduled_task",
                    "status": _normalize_windows_state(row.get("State")),
                    "pid": None,
                    "detail": str(row.get("TaskPath") or "").strip() or None,
                })
        except ValueError as error:
            errors.append(f"scheduled_task parse error: {error}")
    else:
        errors.append(f"Get-ScheduledTask failed (rc={rc}): {(stderr or stdout).strip()[:200]}")

    svc_script = (
        "$svcs = @(Get-Service -ErrorAction SilentlyContinue | "
        "Where-Object { $_.Name -like '*Amplifier*' -or $_.DisplayName -like '*Amplifier*' } | "
        "Select-Object Name, DisplayName, @{Name='Status';Expression={$_.Status.ToString()}}); "
        "if ($svcs.Count -gt 0) { $svcs | ConvertTo-Json -Compress }"
    )
    rc, stdout, stderr = run_command(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", svc_script],
        timeout=8.0,
    )
    if rc == 0:
        try:
            for row in _parse_json_list(stdout):
                name = str(row.get("Name") or "").strip()
                if not name:
                    continue
                items.append({
                    "name": name,
                    "kind": "windows_service",
                    "status": _normalize_windows_state(row.get("Status")),
                    "pid": None,
                    "detail": str(row.get("DisplayName") or "").strip() or None,
                })
        except ValueError as error:
            errors.append(f"windows_service parse error: {error}")
    else:
        errors.append(f"Get-Service failed (rc={rc}): {(stderr or stdout).strip()[:200]}")

    if any(item["status"] == "running" for item in items):
        overall = "running"
    elif items:
        overall = "stopped"
    elif errors:
        overall = "error"
    else:
        overall = "not_found"

    return {
        "manager": "windows",
        "status": overall,
        "items": items,
        "error": "; ".join(errors) if errors else None,
    }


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
                "status": status,
                "pid": pid,
                "detail": detail,
            }
    else:
        errors.append(f"launchctl list failed (rc={rc}): {(stderr or stdout).strip()[:200]}")

    items = list(items_by_name.values())
    if any(item["status"] == "running" for item in items):
        overall = "running"
    elif items:
        overall = "stopped"
    elif errors:
        overall = "error"
    else:
        overall = "not_found"

    return {
        "manager": "launchd",
        "status": overall,
        "items": items,
        "error": "; ".join(errors) if errors else None,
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
                    "status": "disabled" if file_state == "disabled" else "stopped",
                    "pid": None,
                    "detail": f"unit_file={file_state}",
                }

    items = list(items_by_name.values())
    if any(item["status"] == "running" for item in items):
        overall = "running"
    elif items:
        overall = "stopped"
    elif errors:
        overall = "error"
    else:
        overall = "not_found"

    return {
        "manager": "systemd",
        "status": overall,
        "items": items,
        "error": "; ".join(errors) if errors else None,
    }


def _collect_service_status(
    *,
    os_name: str,
    home: Path,
    run_command: Callable[..., tuple[int, str, str]],
    system_root: Path | None = None,
) -> dict[str, Any]:
    if os_name == "windows":
        return _collect_service_windows(run_command)
    if os_name == "macos":
        return _collect_service_macos(home, run_command, system_root=system_root)
    if os_name == "linux":
        return _collect_service_linux(run_command)
    return {"manager": "unknown", "status": "unsupported", "items": [], "error": f"Unsupported OS: {os_name}"}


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


def _default_http_probe(
    url: str,
    *,
    timeout: float,
    verify_tls: bool,
    ca_file: str | None = None,
) -> dict[str, Any]:
    """Perform a bounded, proxy-free HTTP/HTTPS GET probe against a health endpoint."""
    started = time.monotonic()
    handlers: list[Any] = [urllib.request.ProxyHandler({})]
    is_https = urlsplit(url).scheme == "https"
    if is_https:
        if verify_tls:
            ca_path = ca_file if (ca_file and Path(ca_file).is_file()) else None
            ctx = ssl.create_default_context(cafile=ca_path)
        else:
            ctx = ssl._create_unverified_context()
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": f"amplifier-reach/{__version__}"})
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
            "error": f"HTTP {error.code}: {error.reason}",
        }
    except (urllib.error.URLError, TimeoutError, OSError, ssl.SSLError) as error:
        elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
        reason = getattr(error, "reason", error)
        return {
            "reachable": False,
            "http_status": None,
            "body": "",
            "latency_ms": elapsed_ms,
            "tls_verified": False if (is_https and isinstance(reason, ssl.SSLError)) else (verify_tls if is_https else None),
            "error": redact_text(str(reason)),
        }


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
    probe_kwargs: dict[str, Any] = {"timeout": health_timeout, "verify_tls": verify_tls}
    if configured_ca_file is not None:
        try:
            params = inspect.signature(http_probe).parameters
            if "ca_file" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
                probe_kwargs["ca_file"] = configured_ca_file
        except (TypeError, ValueError):
            pass
    raw = http_probe(url, **probe_kwargs)
    reachable = bool(raw.get("reachable"))
    http_status = raw.get("http_status")
    body = raw.get("body") or ""
    details: dict[str, Any] | None = None
    version: str | None = None

    if body:
        try:
            parsed = json.loads(body)
            if isinstance(parsed, dict):
                details = _redact_mapping(parsed)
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

    if not reachable:
        status = "unreachable"
    elif http_status is not None and 200 <= int(http_status) < 300:
        reported = str((details or {}).get("status", "")).strip().lower()
        status = reported if reported in {"ok", "healthy", "degraded", "unhealthy"} else "ok"
        if status == "healthy":
            status = "ok"
    else:
        status = "unhealthy"

    return {
        "url": url,
        "source": source,
        "reachable": reachable,
        "status": status,
        "http_status": http_status,
        "version": version,
        "latency_ms": raw.get("latency_ms"),
        "tls_verified": raw.get("tls_verified"),
        "details": details,
        "error": redact_text(raw["error"]) if raw.get("error") else None,
    }


def _classify_process_role(name: str, command: str) -> str:
    combined = f"{name} {command}".lower()
    if "amplifier-reach" in combined or "amplifier_reach" in combined:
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
    if "get-ciminstance" in combined or "ps -axo" in combined:
        return False
    return "amplifier" in combined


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


def _collect_processes(
    *,
    os_name: str,
    run_command: Callable[..., tuple[int, str, str]],
    now: datetime,
) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    if os_name == "windows":
        script = (
            "$procs = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | "
            "Where-Object { $_.Name -match 'amplifier' -or $_.CommandLine -match 'amplifier' } | "
            "Select-Object ProcessId, Name, CreationDate, CommandLine); "
            "if ($procs.Count -gt 0) { $procs | ConvertTo-Json -Compress }"
        )
        rc, stdout, stderr = run_command(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            timeout=8.0,
        )
        if rc != 0:
            return {
                "status": "error",
                "items": [],
                "error": redact_text(f"Process probe failed (rc={rc}): {(stderr or stdout).strip()[:200]}"),
            }
        try:
            rows = _parse_json_list(stdout)
        except ValueError as error:
            return {"status": "error", "items": [], "error": f"Process parse error: {error}"}
        for row in rows:
            pid = row.get("ProcessId")
            name = str(row.get("Name") or "").strip()
            command = str(row.get("CommandLine") or "").strip()
            if not isinstance(pid, int) or not _is_relevant_process(name, command):
                continue
            started_at, uptime_seconds = _parse_windows_creation_date(row.get("CreationDate"), now)
            redacted_cmd = redact_text(command)[:MAX_COMMAND_LENGTH] if command else None
            items.append({
                "pid": pid,
                "name": name,
                "role": _classify_process_role(name, command),
                "started_at": started_at,
                "uptime_seconds": uptime_seconds,
                "command": redacted_cmd,
            })
        items.sort(key=lambda entry: entry["pid"])
        return {"status": "ok", "items": items, "error": None}

    rc, stdout, stderr = run_command(["ps", "-axo", "pid=,etime=,comm=,args="], timeout=5.0)
    if rc != 0:
        return {
            "status": "error",
            "items": [],
            "error": redact_text(f"ps probe failed (rc={rc}): {(stderr or stdout).strip()[:200]}"),
        }
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split(None, 3)
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        pid = int(parts[0])
        etime_raw = parts[1]
        name = parts[2]
        command = parts[3] if len(parts) > 3 else name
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
    return {"status": "ok", "items": items, "error": None}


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


def _collect_recent_errors(
    *,
    log_dirs: list[str],
    max_error_lines: int,
    log_tail_bytes: int,
) -> dict[str, Any]:
    if max_error_lines == 0:
        return {
            "status": "ok",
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
        return {
            "status": "no_logs",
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
            if not _ERROR_LINE_RE.search(text):
                continue
            redacted = redact_text(text.strip())
            if len(redacted) > MAX_LINE_LENGTH:
                redacted = redacted[: MAX_LINE_LENGTH - 3] + "..."
            all_entries.append({
                "file": str(log_file),
                "line_number": line_no,
                "level": _classify_error_level(redacted),
                "message": redacted,
            })

    truncated = len(all_entries) > max_error_lines
    entries = all_entries[-max_error_lines:] if truncated else all_entries
    return {
        "status": "ok" if not errors or entries else "error",
        "max_lines": max_error_lines,
        "truncated": truncated,
        "scanned_files": scanned,
        "entries": entries,
        "error": "; ".join(errors) if errors else None,
    }


def _collect_reach_status(
    *,
    state_dir: Path,
    reach_info: dict[str, Any] | None,
) -> dict[str, Any]:
    if reach_info is not None:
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
            "error": reach_info.get("error"),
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

    return {
        "version": __version__,
        "state_dir": str(inspected.get("state_dir", state_dir)),
        "helper_running": bool(inspected.get("running")),
        "helper_reachable": bool(inspected.get("running")),
        "helper_version": inspected.get("version"),
        "device_id": inspected.get("device_id"),
        "access_mode": inspected.get("access_mode"),
        "native_ready": None,
        "native_platform": None,
        "error": (inspected.get("error") or {}).get("message") if isinstance(inspected.get("error"), dict) else None,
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
            _normalize_health_url(health_url)
        except ValueError as error:
            raise AmplifierReachError("invalid_request", str(error)) from None
    if isinstance(health_timeout, bool) or not isinstance(health_timeout, (int, float)) or not (0.5 <= float(health_timeout) <= 30.0):
        raise AmplifierReachError("invalid_request", "health_timeout must be between 0.5 and 30 seconds.")
    if not isinstance(verify_tls, bool):
        raise AmplifierReachError("invalid_request", "verify_tls must be a boolean.")
    if isinstance(max_error_lines, bool) or not isinstance(max_error_lines, int) or not (0 <= max_error_lines <= 200):
        raise AmplifierReachError("invalid_request", "max_error_lines must be an integer between 0 and 200.")
    if isinstance(log_tail_bytes, bool) or not isinstance(log_tail_bytes, int) or not (1024 <= log_tail_bytes <= 524288):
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

    host_info, configured_ca_file = _discover_amplifier_host(
        os_name=os_name,
        home=resolved_home,
        environ=env,
        run_command=cmd_runner,
        which=which_fn,
        system_root=resolved_system_root,
    )
    service_info = _collect_service_status(
        os_name=os_name,
        home=resolved_home,
        run_command=cmd_runner,
        system_root=resolved_system_root,
    )
    health_info = _probe_health(
        health_url=health_url,
        health_timeout=float(health_timeout),
        verify_tls=verify_tls,
        environ=env,
        configured_url=host_info.get("configured_url"),
        configured_ca_file=configured_ca_file,
        http_probe=probe_fn,
    )
    processes_info = _collect_processes(
        os_name=os_name,
        run_command=cmd_runner,
        now=timestamp,
    )
    reach_status = _collect_reach_status(
        state_dir=resolved_state_dir,
        reach_info=reach_info,
    )
    recent_errors = _collect_recent_errors(
        log_dirs=host_info.get("log_dirs", []),
        max_error_lines=max_error_lines,
        log_tail_bytes=log_tail_bytes,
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
    lines = [header]

    binary = host.get("binary") or {}
    host_ver = f" v{binary['version'].lstrip('v')}" if binary.get("version") else ""
    host_loc = host.get("state_dir") or (host.get("install_dirs") or [{}])[0].get("path") or binary.get("path") or "not found"
    lines.append(f"  Amplifier Host: {'installed' if host.get('installed') else 'not found'}{host_ver} ({host_loc})")

    svc_items = svc.get("items") or []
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
        lines.append(f"  Processes:      {len(proc_items)} running ({preview})")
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
