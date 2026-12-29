"""Stdlib-only Playwright Node.js runtime verification and trusted host fallback.

Playwright launches its bundled ``driver/node(.exe)`` executable unless
``PLAYWRIGHT_NODEJS_PATH`` is set. On managed endpoints, compliance tooling may
remove an outdated bundled Node binary while leaving the rest of the package
intact. This module verifies the bundled runtime and, only when that binary is
genuinely absent, discovers a trusted compliant host Node.js runtime (22+ LTS)
and wires ``PLAYWRIGHT_NODEJS_PATH`` for Playwright.
"""

from __future__ import annotations

import inspect
import json
import logging
import ntpath
import os
import posixpath
import re
import stat
import subprocess
import sys
import tempfile
import threading
from collections import deque
from collections.abc import Callable, Collection, Mapping, MutableMapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

logger = logging.getLogger(__name__)

MIN_NODE_MAJOR = 22
PLAYWRIGHT_NODEJS_ENV = "PLAYWRIGHT_NODEJS_PATH"
PROBE_TIMEOUT_SECONDS = 5.0
_MAX_SYMLINK_HOPS = 40

_STRICT_NODE_VERSION_RE = re.compile(
    r"\Av(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\Z",
    re.ASCII,
)
_PROBE_SCRIPT = "JSON.stringify({v:process.version,e:process.execPath})"

_LOCK = threading.RLock()
_MANAGED_ENV_VALUE: str | None = None


class NodeRuntimeError(RuntimeError):
    """Structured error raised when no usable Playwright Node.js runtime is available."""

    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = dict(details) if details else {}


@dataclass(frozen=True)
class NodeCandidate:
    """Verified host Node.js executable discovered during fallback search."""

    path: Path
    version: tuple[int, int, int]
    version_text: str
    requested_path: Path | None = None


@dataclass(frozen=True)
class NodeSelection:
    """Selected Node.js runtime for Playwright driver execution."""

    source: str
    executable: Path
    cli: Path
    fallback: bool = False
    version: tuple[int, int, int] | None = None
    version_text: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


def parse_node_version(raw: str) -> tuple[int, int, int] | None:
    """Parse a strict Node.js release version string (``vMAJOR.MINOR.PATCH``)."""
    if not isinstance(raw, str):
        return None
    match = _STRICT_NODE_VERSION_RE.fullmatch(raw)
    if match is None:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def _effective_uid(euid: int | None) -> int | None:
    if euid is not None:
        return euid
    getter = getattr(os, "geteuid", None)
    return getter() if callable(getter) else None


def _default_trusted_group_ids() -> frozenset[int]:
    gids = {0}
    try:
        import grp
    except ImportError:
        return frozenset(gids)
    try:
        gids.add(grp.getgrnam("admin").gr_gid)
    except KeyError:
        pass
    return frozenset(gids)


def _get_env_ci(env: Mapping[str, str], name: str) -> str:
    if name in env:
        return env[name]
    target = name.lower()
    for key, value in env.items():
        if key.lower() == target:
            return value
    return ""


def _get_all_env_ci(env: Mapping[str, str], *names: str) -> list[str]:
    targets = {name.lower() for name in names}
    values: list[str] = []
    for key, value in env.items():
        if key.lower() in targets:
            stripped = value.strip()
            if stripped:
                values.append(stripped)
    return values


def _is_absolute_path(raw_text: str, plat: str) -> bool:
    if plat == "win32":
        return ntpath.isabs(raw_text) or Path(raw_text).is_absolute()
    return posixpath.isabs(raw_text)


def _join_win_subpath(base: str, *parts: str) -> str:
    if Path(base).is_absolute():
        return os.fspath(Path(base).joinpath(*parts))
    return ntpath.join(base, *parts)


def _is_filesystem_root(path: str | os.PathLike[str], *, plat: str) -> bool:
    text = os.fspath(path)
    if plat == "win32":
        pure = PureWindowsPath(ntpath.normpath(text))
        return pure == pure.parent
    return posixpath.normpath(text) == "/"


def _is_within(path: str | os.PathLike[str], root: str | os.PathLike[str], *, plat: str) -> bool:
    path_text = os.fspath(path)
    root_text = os.fspath(root)
    if plat == "win32":
        p_parts = tuple(part.lower() for part in PureWindowsPath(ntpath.normpath(path_text)).parts)
        r_parts = tuple(part.lower() for part in PureWindowsPath(ntpath.normpath(root_text)).parts)
        return bool(r_parts) and len(p_parts) >= len(r_parts) and p_parts[: len(r_parts)] == r_parts
    p_parts = PurePosixPath(posixpath.normpath(path_text)).parts
    r_parts = PurePosixPath(posixpath.normpath(root_text)).parts
    return bool(r_parts) and len(p_parts) >= len(r_parts) and p_parts[: len(r_parts)] == r_parts


def _normalize_dir(raw: str | os.PathLike[str], *, plat: str) -> list[str]:
    text = os.fspath(raw).strip()
    if not text:
        return []
    normalized = ntpath.normpath(text) if plat == "win32" else posixpath.normpath(text)
    results = [normalized]
    path = Path(text)
    if path.is_absolute():
        try:
            resolved = os.fspath(path.resolve())
            resolved_norm = ntpath.normpath(resolved) if plat == "win32" else posixpath.normpath(resolved)
            if resolved_norm != normalized:
                results.append(resolved_norm)
        except (OSError, RuntimeError, ValueError):
            pass
    return results


def _dedupe_dirs(raw_dirs: Sequence[str | os.PathLike[str] | None], *, plat: str) -> tuple[str, ...]:
    case_insensitive = plat == "win32"
    dirs: list[str] = []
    seen: set[str] = set()
    for raw in raw_dirs:
        if not raw:
            continue
        for item in _normalize_dir(raw, plat=plat):
            if _is_filesystem_root(item, plat=plat):
                continue
            key = item.lower() if case_insensitive else item
            if key not in seen:
                seen.add(key)
                dirs.append(item)
    return tuple(dirs)


def _windows_system_temp_dirs(env: Mapping[str, str]) -> list[str]:
    dirs = [_join_win_subpath(sys_root, "Temp") for sys_root in _get_all_env_ci(env, "SystemRoot", "WINDIR")]
    dirs.append(r"C:\Windows\Temp")
    return dirs


def _default_temp_dirs(plat: str, env: Mapping[str, str]) -> tuple[str, ...]:
    candidates: list[str | os.PathLike[str] | None] = [
        tempfile.gettempdir(),
        env.get("TMPDIR"),
    ]
    if plat == "win32":
        candidates.extend(_get_all_env_ci(env, "TEMP", "TMP"))
        for local_app in _get_all_env_ci(env, "LOCALAPPDATA"):
            candidates.append(_join_win_subpath(local_app, "Temp"))
        for user_profile in _get_all_env_ci(env, "USERPROFILE"):
            candidates.append(_join_win_subpath(user_profile, "AppData", "Local", "Temp"))
        candidates.extend(_windows_system_temp_dirs(env))
    else:
        candidates.extend((env.get("TEMP"), env.get("TMP"), "/tmp", "/var/tmp", "/private/tmp", "/private/var/tmp"))
    return _dedupe_dirs(candidates, plat=plat)


def _windows_allowed_roots(env: Mapping[str, str]) -> tuple[str, ...]:
    raw_roots = _get_all_env_ci(
        env,
        "ProgramFiles",
        "ProgramFiles(x86)",
        "SystemRoot",
        "WINDIR",
        "USERPROFILE",
    )
    return _dedupe_dirs(raw_roots, plat="win32")


def _is_executable_file(path: Path, plat: str) -> bool:
    raw = os.fspath(path)
    if not raw or "\x00" in raw:
        return False
    try:
        st = os.stat(path)
        if not stat.S_ISREG(st.st_mode):
            return False
        if plat == "win32":
            return raw.lower().endswith(".exe")
        return bool(st.st_mode & 0o111) and os.access(path, os.X_OK)
    except (OSError, ValueError):
        return False


def _is_in_forbidden_dirs(
    candidate_text: str,
    resolved_text: str,
    *,
    plat: str,
    env: Mapping[str, str],
    cwd: Path | None,
    temp_dirs: Sequence[Path] | None,
) -> bool:
    forbidden = list(
        _default_temp_dirs(plat, env)
        if temp_dirs is None
        else _dedupe_dirs(temp_dirs, plat=plat)
    )
    if plat == "win32":
        forbidden.extend(_dedupe_dirs(_windows_system_temp_dirs(env), plat="win32"))
    try:
        cwd_raw = os.fspath(Path.cwd()) if cwd is None else os.fspath(cwd)
    except OSError:
        cwd_raw = ""
    if cwd_raw:
        forbidden.extend(_dedupe_dirs((cwd_raw,), plat=plat))
    return any(
        _is_within(resolved_text, blocked, plat=plat) or _is_within(candidate_text, blocked, plat=plat)
        for blocked in forbidden
    )


def _is_trusted_posix_stat(st: os.stat_result, allowed_uids: set[int], trusted_gids: Collection[int]) -> bool:
    if st.st_uid not in allowed_uids or (st.st_mode & stat.S_IWOTH):
        return False
    return not ((st.st_mode & stat.S_IWGRP) and st.st_gid not in trusted_gids)


def _is_trusted_posix_entry(entry: str, allowed_uids: set[int], trusted_gids: Collection[int]) -> bool:
    try:
        st = os.stat(entry)
    except (OSError, ValueError):
        return False
    return _is_trusted_posix_stat(st, allowed_uids, trusted_gids)


def _posix_ancestors(path_text: str) -> list[str]:
    """Return ``path_text`` and every POSIX ancestor up to ``/`` using ``posixpath``."""
    current = posixpath.normpath(path_text)
    ancestors: list[str] = []
    while True:
        ancestors.append(current)
        parent = posixpath.dirname(current)
        if not parent or parent == current:
            break
        current = parent
    return ancestors


def _posix_walk_entries(path_text: str) -> list[str]:
    """Return POSIX path entries to check, preserving ``..`` traversal prefixes when present."""
    parts = [part for part in path_text.split("/") if part and part != "."]
    if ".." in parts:
        entries = ["/"]
        prefix = ""
        for part in parts:
            prefix = f"{prefix}/{part}"
            entries.append(prefix)
        return list(dict.fromkeys(entries))
    return _posix_ancestors(path_text)


def _resolve_posix_symlink_target(entry: str) -> str | None:
    try:
        link_target = os.readlink(entry)
    except (OSError, ValueError):
        return None
    if posixpath.isabs(link_target):
        return link_target
    base_dir = posixpath.dirname(entry)
    if Path(base_dir).is_absolute():
        try:
            base_dir = os.fspath(Path(base_dir).resolve(strict=True))
        except (OSError, RuntimeError, ValueError):
            pass
    return posixpath.join(base_dir, link_target)


def _check_posix_ancestry(
    candidate_text: str,
    resolved_text: str,
    *,
    allowed_uids: set[int],
    trusted_gids: Collection[int],
) -> bool:
    queue: deque[str] = deque(_posix_walk_entries(candidate_text))
    queue.extend(_posix_walk_entries(resolved_text))
    visited: set[str] = set()
    symlink_hops = 0

    while queue:
        entry = queue.popleft()
        if entry in visited:
            continue
        visited.add(entry)
        try:
            lst = os.lstat(entry)
        except (OSError, ValueError):
            return False
        if not stat.S_ISLNK(lst.st_mode):
            if not _is_trusted_posix_stat(lst, allowed_uids, trusted_gids):
                return False
            continue
        symlink_hops += 1
        if symlink_hops > _MAX_SYMLINK_HOPS or lst.st_uid not in allowed_uids:
            return False
        # Validate symlink target ownership/permissions without checking symlink mode bits.
        if not _is_trusted_posix_entry(entry, allowed_uids, trusted_gids):
            return False
        next_target = _resolve_posix_symlink_target(entry)
        if next_target is None:
            return False
        queue.extend(t for t in _posix_walk_entries(next_target) if t not in visited)
    return True


def _validate_and_resolve_node_path(
    path: str | os.PathLike[str],
    *,
    platform: str,
    env: Mapping[str, str],
    cwd: Path | None = None,
    temp_dirs: Sequence[Path] | None = None,
    euid: int | None = None,
    trusted_group_ids: Collection[int] | None = None,
) -> Path | None:
    raw_text = os.fspath(path)
    if not raw_text or "\x00" in raw_text or not _is_absolute_path(raw_text, platform):
        return None
    candidate = Path(raw_text)
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, ValueError, RuntimeError):
        return None

    if not _is_executable_file(resolved, platform):
        return None
    resolved_text = os.fspath(resolved)
    if _is_in_forbidden_dirs(
        raw_text,
        resolved_text,
        plat=platform,
        env=env,
        cwd=cwd,
        temp_dirs=temp_dirs,
    ):
        return None

    if platform == "win32":
        allowed_roots = _windows_allowed_roots(env)
        if not (bool(allowed_roots) and any(_is_within(resolved_text, root, plat="win32") for root in allowed_roots)):
            return None
        return resolved

    current_euid = _effective_uid(euid)
    allowed_uids = {0} if current_euid is None else {0, current_euid}
    trusted_gids = _default_trusted_group_ids() if trusted_group_ids is None else frozenset(trusted_group_ids)
    if not _check_posix_ancestry(raw_text, resolved_text, allowed_uids=allowed_uids, trusted_gids=trusted_gids):
        return None
    return resolved


def is_trusted_node_path(
    path: str | os.PathLike[str],
    *,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    temp_dirs: Sequence[Path] | None = None,
    euid: int | None = None,
    trusted_group_ids: Collection[int] | None = None,
) -> bool:
    """Return True only if ``path`` is a safe, trusted Node.js executable location.

    This predicate MUST run before spawning any candidate binary.
    """
    plat = sys.platform if platform is None else platform
    source_env = os.environ if env is None else env
    return (
        _validate_and_resolve_node_path(
            path,
            platform=plat,
            env=source_env,
            cwd=cwd,
            temp_dirs=temp_dirs,
            euid=euid,
            trusted_group_ids=trusted_group_ids,
        )
        is not None
    )


def _darwin_trusted_roots() -> list[Path]:
    roots = [Path("/opt/homebrew/bin"), Path("/usr/local/bin"), Path("/usr/bin")]
    for opt_root in (Path("/opt/homebrew/opt"), Path("/usr/local/opt")):
        roots.append(opt_root / "node" / "bin")
        try:
            if opt_root.is_dir():
                roots.extend(keg / "bin" for keg in sorted(opt_root.glob("node@*"), reverse=True))
        except OSError:
            pass
    return roots


def default_trusted_roots(
    *,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[Path, ...]:
    """Return fixed OS / Homebrew trusted directories for Node.js discovery."""
    plat = sys.platform if platform is None else platform
    source_env = os.environ if env is None else env
    if plat == "win32":
        raw: list[Path] = []
        for var in ("ProgramFiles", "ProgramFiles(x86)"):
            if base := _get_env_ci(source_env, var).strip():
                raw.append(Path(base) / "nodejs")
        if local_app := _get_env_ci(source_env, "LOCALAPPDATA").strip():
            raw.append(Path(local_app) / "Programs" / "nodejs")
    elif plat == "darwin":
        raw = _darwin_trusted_roots()
    else:
        raw = [Path("/usr/local/bin"), Path("/usr/bin"), Path("/snap/bin")]

    deduped: list[Path] = []
    seen: set[str] = set()
    for path in raw:
        key = str(path).lower() if plat == "win32" else str(path)
        if key not in seen:
            seen.add(key)
            deduped.append(path)
    return tuple(deduped)


def _minimal_probe_env(plat: str, env: Mapping[str, str]) -> dict[str, str]:
    if plat == "win32":
        return {k: v for k in ("SystemRoot", "WINDIR", "COMSPEC", "PATHEXT") if (v := _get_env_ci(env, k))}
    return {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}


def _neutral_probe_cwd(path: Path, plat: str, env: Mapping[str, str]) -> str:
    if plat == "win32":
        sys_root = _get_env_ci(env, "SystemRoot") or _get_env_ci(env, "WINDIR")
        if sys_root:
            try:
                if Path(sys_root).is_dir():
                    return sys_root
            except OSError:
                pass
        return str(path.parent)
    return "/"


def _decode_probe_stdout(raw_stdout: bytes | str | None) -> str | None:
    if isinstance(raw_stdout, bytes):
        try:
            return raw_stdout.decode("utf-8").strip()
        except UnicodeDecodeError:
            return None
    if isinstance(raw_stdout, str):
        return raw_stdout.strip()
    return None


def probe_node_executable(
    path: Path,
    *,
    timeout: float = PROBE_TIMEOUT_SECONDS,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[str, str] | None:
    """Safely probe a validated Node.js executable for ``(process.version, process.execPath)``.

    Executes ``path`` verbatim without re-resolving symlinks; callers MUST validate
    the exact resolved path beforehand.
    """
    plat = sys.platform if platform is None else platform
    source_env = os.environ if env is None else env
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "capture_output": True,
        "text": False,
        "timeout": timeout,
        "cwd": _neutral_probe_cwd(path, plat, source_env),
        "env": _minimal_probe_env(plat, source_env),
        "shell": False,
    }
    if plat == "win32":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if creationflags:
            kwargs["creationflags"] = creationflags
    try:
        result = subprocess.run([os.fspath(path), "-p", _PROBE_SCRIPT], **kwargs)
    except (PermissionError, OSError, subprocess.SubprocessError, UnicodeDecodeError, ValueError):
        return None
    if result.returncode != 0:
        return None
    output = _decode_probe_stdout(result.stdout)
    if not output:
        return None
    try:
        payload = json.loads(output)
    except (json.JSONDecodeError, ValueError, TypeError, RecursionError):
        return None
    if not isinstance(payload, dict):
        return None
    version_text = payload.get("v")
    exec_path = payload.get("e")
    if not isinstance(version_text, str) or not isinstance(exec_path, str) or not exec_path:
        return None
    return (version_text, exec_path)


def _collect_search_dirs(
    *,
    plat: str,
    env: Mapping[str, str],
    trusted_roots: Sequence[Path] | None,
    allow_path: bool,
    euid: int | None,
) -> list[Path]:
    dirs = list(default_trusted_roots(platform=plat, env=env) if trusted_roots is None else trusted_roots)
    effective_allow_path = allow_path and not (plat != "win32" and euid == 0)
    if effective_allow_path:
        path_sep = ";" if plat == "win32" else ":"
        path_env = _get_env_ci(env, "PATH") if plat == "win32" else env.get("PATH", "")
        for entry in path_env.split(path_sep):
            entry = entry.strip()
            if entry and _is_absolute_path(entry, plat):
                dirs.append(Path(entry))
    deduped: list[Path] = []
    seen: set[str] = set()
    for directory in dirs:
        key = str(directory).lower() if plat == "win32" else str(directory)
        if key not in seen:
            seen.add(key)
            deduped.append(directory)
    return deduped


def _resolve_trusted_candidate(
    candidate: Path,
    *,
    trust_check: Callable[[Path], bool] | None,
    plat: str,
    env: Mapping[str, str],
    euid: int | None,
) -> Path | None:
    if "\x00" in os.fspath(candidate):
        return None
    if trust_check is None:
        return _validate_and_resolve_node_path(candidate, platform=plat, env=env, euid=euid)
    if not trust_check(candidate):
        return None
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, ValueError, RuntimeError):
        return None
    if resolved != candidate and not trust_check(resolved):
        return None
    return resolved


def discover_host_node(
    *,
    allow_path: bool = False,
    min_major: int = MIN_NODE_MAJOR,
    trusted_roots: Sequence[Path] | None = None,
    env: Mapping[str, str] | None = None,
    probe: Callable[[Path], tuple[str, str] | None] | None = None,
    trust_check: Callable[[Path], bool] | None = None,
    platform: str | None = None,
    euid: int | None = None,
) -> NodeCandidate | None:
    """Discover the highest compliant trusted host Node.js executable.

    - ``allow_path=False`` searches only fixed OS / Homebrew trusted roots.
    - ``allow_path=True`` also inspects absolute directories in ``PATH``,
      automatically disabled when running as ``uid == 0``.
    - Every candidate is validated and resolved BEFORE probing, the exact
      validated resolved path is executed, and the returned ``process.execPath``
      is re-validated to see through shims (such as Volta, asdf, or mise).
    """
    plat = sys.platform if platform is None else platform
    source_env = os.environ if env is None else env
    current_euid = _effective_uid(euid)
    search_dirs = _collect_search_dirs(
        plat=plat,
        env=source_env,
        trusted_roots=trusted_roots,
        allow_path=allow_path,
        euid=current_euid,
    )
    binary_name = "node.exe" if plat == "win32" else "node"
    run_probe = probe if probe is not None else lambda p: probe_node_executable(p, platform=plat, env=source_env)

    seen_targets: set[str] = set()
    valid_candidates: list[NodeCandidate] = []
    for directory in search_dirs:
        try:
            candidate = directory / binary_name
            resolved_candidate = _resolve_trusted_candidate(
                candidate,
                trust_check=trust_check,
                plat=plat,
                env=source_env,
                euid=current_euid,
            )
            if resolved_candidate is None:
                continue
            target_key = str(resolved_candidate).lower() if plat == "win32" else str(resolved_candidate)
            if target_key in seen_targets:
                continue
            seen_targets.add(target_key)

            probed = run_probe(resolved_candidate)
            if probed is None:
                continue
            version_text, exec_path_raw = probed
            version = parse_node_version(version_text)
            if version is None or version[0] < min_major:
                continue
            resolved_exec = _resolve_trusted_candidate(
                Path(exec_path_raw),
                trust_check=trust_check,
                plat=plat,
                env=source_env,
                euid=current_euid,
            )
            if resolved_exec is None:
                continue
            valid_candidates.append(
                NodeCandidate(path=resolved_exec, version=version, version_text=version_text, requested_path=candidate)
            )
        except (OSError, ValueError, RuntimeError, RecursionError, TypeError, subprocess.SubprocessError):
            continue

    return max(valid_candidates, key=lambda item: item.version) if valid_candidates else None


def _locate_playwright_driver_dir() -> Path:
    try:
        import playwright
    except ImportError as exc:
        raise NodeRuntimeError(
            "playwright_incomplete",
            "Playwright is not installed. Reinstall or update Amplifier Reach with its browser dependencies.",
        ) from exc
    return Path(inspect.getfile(playwright)).parent / "driver"


def _clear_managed_env(target_env: MutableMapping[str, str]) -> None:
    global _MANAGED_ENV_VALUE
    if _MANAGED_ENV_VALUE is not None and target_env.get(PLAYWRIGHT_NODEJS_ENV) == _MANAGED_ENV_VALUE:
        target_env.pop(PLAYWRIGHT_NODEJS_ENV, None)
    _MANAGED_ENV_VALUE = None


def _require_cli_script(cli_path: Path) -> None:
    if not cli_path.is_file():
        raise NodeRuntimeError(
            "playwright_incomplete",
            f"Playwright driver script is missing at {cli_path}. Reinstall or update Amplifier Reach "
            "to restore its browser runtime.",
            details={"cli_path": str(cli_path)},
        )


def _validate_user_override(
    current_override: str,
    *,
    cli_path: Path,
    min_major: int,
    plat: str,
    target_env: Mapping[str, str],
    probe: Callable[[Path], tuple[str, str] | None] | None,
) -> NodeSelection:
    override_path = Path(current_override) if current_override else None
    if (
        not current_override
        or not current_override.strip()
        or "\x00" in current_override
        or override_path is None
        or not _is_absolute_path(current_override, plat)
        or not _is_executable_file(override_path, plat)
    ):
        raise NodeRuntimeError(
            "node_override_invalid",
            f"{PLAYWRIGHT_NODEJS_ENV} is set to {current_override!r}, which is not an absolute "
            f"executable Node.js path. Point {PLAYWRIGHT_NODEJS_ENV} to a valid Node.js "
            f"{min_major}+ executable, or unset it to use the bundled or trusted host runtime.",
            details={"env_var": PLAYWRIGHT_NODEJS_ENV, "value": current_override},
        )
    run_probe = probe if probe is not None else lambda p: probe_node_executable(p, platform=plat, env=target_env)
    probed = run_probe(override_path)
    if probed is None:
        raise NodeRuntimeError(
            "node_override_invalid",
            f"{PLAYWRIGHT_NODEJS_ENV} is set to {current_override!r}, which failed to run as "
            f"Node.js. Point {PLAYWRIGHT_NODEJS_ENV} to a working Node.js {min_major}+ executable, or unset it.",
            details={"env_var": PLAYWRIGHT_NODEJS_ENV, "value": current_override},
        )
    version_text, _exec_path = probed
    version = parse_node_version(version_text)
    if version is None or version[0] < min_major:
        raise NodeRuntimeError(
            "node_override_invalid",
            f"{PLAYWRIGHT_NODEJS_ENV} is set to {current_override!r} ({version_text}), which does "
            f"not meet the required Node.js {min_major}+ release version. Point "
            f"{PLAYWRIGHT_NODEJS_ENV} to a compliant Node.js {min_major}+ LTS executable, or unset it.",
            details={
                "env_var": PLAYWRIGHT_NODEJS_ENV,
                "value": current_override,
                "version": version_text,
                "min_major": min_major,
            },
        )
    _require_cli_script(cli_path)
    try:
        resolved_override = override_path.resolve(strict=True)
    except (OSError, ValueError, RuntimeError):
        resolved_override = override_path
    return NodeSelection(
        source="user_override",
        executable=resolved_override,
        cli=cli_path,
        fallback=False,
        version=version,
        version_text=version_text,
    )


def ensure_playwright_nodejs(
    *,
    allow_path: bool = False,
    min_major: int = MIN_NODE_MAJOR,
    driver_dir: Path | None = None,
    env: MutableMapping[str, str] | None = None,
    trusted_roots: Sequence[Path] | None = None,
    probe: Callable[[Path], tuple[str, str] | None] | None = None,
    trust_check: Callable[[Path], bool] | None = None,
    platform: str | None = None,
    euid: int | None = None,
) -> NodeSelection:
    """Ensure Playwright has a working Node.js runtime and driver CLI script."""
    global _MANAGED_ENV_VALUE

    plat = sys.platform if platform is None else platform
    target_env: MutableMapping[str, str] = os.environ if env is None else env
    resolved_driver_dir = _locate_playwright_driver_dir() if driver_dir is None else Path(driver_dir)
    cli_path = resolved_driver_dir / "package" / "cli.js"
    bundled_node = resolved_driver_dir / ("node.exe" if plat == "win32" else "node")

    with _LOCK:
        has_override = PLAYWRIGHT_NODEJS_ENV in target_env
        current_override = target_env.get(PLAYWRIGHT_NODEJS_ENV, "") if has_override else ""
        is_managed = has_override and _MANAGED_ENV_VALUE is not None and (
            current_override == _MANAGED_ENV_VALUE
        )
        if has_override and not is_managed:
            return _validate_user_override(
                current_override,
                cli_path=cli_path,
                min_major=min_major,
                plat=plat,
                target_env=target_env,
                probe=probe,
            )

        if os.path.lexists(bundled_node):
            _clear_managed_env(target_env)
            if not _is_executable_file(bundled_node, plat):
                raise NodeRuntimeError(
                    "node_broken",
                    f"Bundled Playwright Node.js runtime at {bundled_node} is present but not executable. "
                    "Repair permissions, reinstall/update Amplifier Reach, or set "
                    f"{PLAYWRIGHT_NODEJS_ENV} to a compliant Node.js {min_major}+ executable.",
                    details={"bundled_node": str(bundled_node)},
                )
            _require_cli_script(cli_path)
            return NodeSelection(source="bundled", executable=bundled_node, cli=cli_path, fallback=False)

        if not cli_path.is_file():
            _clear_managed_env(target_env)
            _require_cli_script(cli_path)

        selected = discover_host_node(
            allow_path=allow_path,
            min_major=min_major,
            trusted_roots=trusted_roots,
            env=target_env,
            probe=probe,
            trust_check=trust_check,
            platform=plat,
            euid=euid,
        )
        if selected is None:
            _clear_managed_env(target_env)
            raise NodeRuntimeError(
                "node_missing",
                f"Bundled Playwright Node.js runtime is missing at {bundled_node} (enterprise endpoint "
                "security or Node.js compliance tooling may have removed it), and no trusted host "
                f"Node.js {min_major}+ LTS runtime was found. To fix this: install or upgrade Node.js "
                f"{min_major}+ LTS in a standard system location, set {PLAYWRIGHT_NODEJS_ENV} to a "
                f"compliant Node.js {min_major}+ executable, or update Amplifier Reach.",
                details={"bundled_node": str(bundled_node), "min_major": min_major, "allow_path": allow_path},
            )

        selected_str = str(selected.path)
        target_env[PLAYWRIGHT_NODEJS_ENV] = selected_str
        _MANAGED_ENV_VALUE = selected_str
        logger.warning(
            "Bundled Playwright Node.js runtime is missing at %s; falling back to trusted host Node.js %s at %s.",
            bundled_node,
            selected.version_text,
            selected_str,
        )
        return NodeSelection(
            source="host_fallback",
            executable=selected.path,
            cli=cli_path,
            fallback=True,
            version=selected.version,
            version_text=selected.version_text,
        )
