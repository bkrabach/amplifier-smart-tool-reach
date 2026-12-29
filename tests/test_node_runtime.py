"""Hermetic tests for Playwright Node.js runtime verification and host fallback."""

from __future__ import annotations

import concurrent.futures
import json
import logging
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest
from amplifier_reach import node_runtime
from amplifier_reach.browser import BrowserError, BrowserManager
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.node_runtime import (
    MIN_NODE_MAJOR,
    PLAYWRIGHT_NODEJS_ENV,
    NodeRuntimeError,
    NodeSelection,
    discover_host_node,
    ensure_playwright_nodejs,
    is_trusted_node_path,
    parse_node_version,
    probe_node_executable,
)


@pytest.fixture(autouse=True)
def _reset_managed_env_state():
    previous = node_runtime._MANAGED_ENV_VALUE
    node_runtime._MANAGED_ENV_VALUE = None
    try:
        yield
    finally:
        node_runtime._MANAGED_ENV_VALUE = previous


def _make_executable(path: Path, content: str = "#!/bin/sh\nexit 0\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o755)
    return path


def _make_driver(base: Path, *, with_node: bool = True, node_executable: bool = True, with_cli: bool = True) -> Path:
    driver_dir = base / "driver"
    driver_dir.mkdir(parents=True, exist_ok=True)
    if with_node:
        node_name = "node.exe" if sys.platform == "win32" else "node"
        node_path = driver_dir / node_name
        node_path.write_text("stub", encoding="utf-8")
        if os.name != "nt":
            node_path.chmod(0o755 if node_executable else 0o644)
    if with_cli:
        cli = driver_dir / "package" / "cli.js"
        cli.parent.mkdir(parents=True, exist_ok=True)
        cli.write_text("// stub cli\n", encoding="utf-8")
    return driver_dir


def _has_world_writable_ancestor(path: Path) -> bool:
    for entry in (path, *path.parents):
        try:
            if entry.stat().st_mode & stat.S_IWOTH:
                return True
        except OSError:
            return True
    return False


@pytest.fixture
def posix_safe_root(tmp_path: Path):
    """Return a temp root without world-writable ancestors (needed on Linux where /tmp is 0o1777)."""
    if os.name == "nt" or not _has_world_writable_ancestor(tmp_path.resolve()):
        yield tmp_path.resolve()
        return
    base = Path.home()
    if not base.is_dir() or _has_world_writable_ancestor(base.resolve()):
        base = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="reach-node-test-", dir=base) as td:
        yield Path(td).resolve()


class TestVersionParsing:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("v0.0.0", (0, 0, 0)),
            ("v22.0.0", (22, 0, 0)),
            ("v24.13.1", (24, 13, 1)),
            ("v26.15.1", (26, 15, 1)),
            ("v999999999.0.0", (999999999, 0, 0)),
        ],
    )
    def test_accepts_strict_release_versions(self, raw: str, expected: tuple[int, int, int]):
        assert parse_node_version(raw) == expected

    @pytest.mark.parametrize(
        "raw",
        [
            "v24.0.0-nightly",
            "v24.0.0-nightly20260101",
            "v24.0.0-alpha.1",
            "v22.14.0-canary.0",
            "v22.14.0-rc.1",
            "v22.14.0+build.1",
            "22.14.0",
            "v22.14",
            "v22.14.0\n",
            "v22.14.0\r\n",
            "v22.14.0 ",
            " v22.14.0",
            "\tv22.14.0",
            "v022.0.0",
            "v22.01.0",
            "v22.0.00",
            "v00.0.0",
            "v２２.０.０",
            "v٢٢.٠.٠",
            "v२२.०.०",
            "v1000000000.0.0",
            f"v{'9' * 5000}.0.0",
            "",
            "not-a-version",
        ],
    )
    def test_rejects_prerelease_and_malformed_versions(self, raw: str):
        assert parse_node_version(raw) is None


class TestTrustPredicatePosix:
    pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX permission model tests")

    def test_rejects_relative_missing_directory_and_non_executable(self, posix_safe_root: Path):
        outside = posix_safe_root / "root"
        outside.mkdir()
        cwd = posix_safe_root / "work"
        cwd.mkdir()

        assert is_trusted_node_path("node", platform="linux", cwd=cwd, temp_dirs=()) is False
        assert is_trusted_node_path("./node", platform="linux", cwd=cwd, temp_dirs=()) is False
        assert is_trusted_node_path(outside / "missing", platform="linux", cwd=cwd, temp_dirs=()) is False
        assert is_trusted_node_path(outside, platform="linux", cwd=cwd, temp_dirs=()) is False

        non_exec = outside / "node"
        non_exec.write_text("#!/bin/sh\n", encoding="utf-8")
        non_exec.chmod(0o644)
        assert is_trusted_node_path(non_exec, platform="linux", cwd=cwd, temp_dirs=()) is False

        broken_link = outside / "broken-node"
        broken_link.symlink_to(outside / "does-not-exist")
        assert is_trusted_node_path(broken_link, platform="linux", cwd=cwd, temp_dirs=()) is False

    def test_rejects_temp_dirs_and_cwd_but_allows_root_cwd(self, posix_safe_root: Path):
        safe_bin = _make_executable(posix_safe_root / "trusted" / "bin" / "node")
        other_cwd = posix_safe_root / "project"
        other_cwd.mkdir()

        # Inside temp_dirs -> rejected.
        assert is_trusted_node_path(safe_bin, platform="linux", cwd=other_cwd, temp_dirs=(posix_safe_root,)) is False

        # Symlink inside temp_dir pointing outside -> rejected.
        temp_area = posix_safe_root / "tmp-area"
        temp_area.mkdir()
        link_in_temp = temp_area / "node"
        link_in_temp.symlink_to(safe_bin)
        assert is_trusted_node_path(link_in_temp, platform="linux", cwd=other_cwd, temp_dirs=(temp_area,)) is False

        # Symlink outside pointing into temp_dir -> rejected.
        evil_in_temp = _make_executable(temp_area / "evil-node")
        link_to_temp = posix_safe_root / "trusted" / "bin" / "evil-link"
        link_to_temp.symlink_to(evil_in_temp)
        assert is_trusted_node_path(link_to_temp, platform="linux", cwd=other_cwd, temp_dirs=(temp_area,)) is False

        # Inside CWD -> rejected.
        cwd_node = _make_executable(other_cwd / "node")
        assert is_trusted_node_path(cwd_node, platform="linux", cwd=other_cwd, temp_dirs=()) is False
        cwd_nested = _make_executable(other_cwd / "sub" / "node")
        assert is_trusted_node_path(cwd_nested, platform="linux", cwd=other_cwd, temp_dirs=()) is False

        # Safe path outside temp_dirs and CWD -> accepted.
        safe_gids = {0, safe_bin.stat().st_gid, posix_safe_root.stat().st_gid}
        assert (
            is_trusted_node_path(
                safe_bin,
                platform="linux",
                cwd=other_cwd,
                temp_dirs=(),
                trusted_group_ids=safe_gids,
            )
            is True
        )
        # Background daemon with CWD='/' must not reject valid paths.
        assert (
            is_trusted_node_path(
                safe_bin,
                platform="linux",
                cwd=Path("/"),
                temp_dirs=(),
                trusted_group_ids=safe_gids,
            )
            is True
        )

    def test_rejects_world_writable_and_untrusted_group_writable_but_allows_admin_group(self, posix_safe_root: Path):
        cwd = posix_safe_root / "cwd"
        cwd.mkdir()
        parent = posix_safe_root / "cellar" / "bin"
        parent.mkdir(parents=True)
        node = _make_executable(parent / "node")
        node_gid = parent.stat().st_gid
        root_gid = posix_safe_root.stat().st_gid

        # World-writable file -> rejected.
        node.chmod(0o777)
        try:
            assert (
                is_trusted_node_path(
                    node, platform="darwin", cwd=cwd, temp_dirs=(), trusted_group_ids={0, node_gid, root_gid}
                )
                is False
            )
        finally:
            node.chmod(0o755)

        # World-writable ancestor dir (even with sticky bit) -> rejected.
        parent.chmod(0o1777)
        try:
            assert (
                is_trusted_node_path(
                    node, platform="darwin", cwd=cwd, temp_dirs=(), trusted_group_ids={0, node_gid, root_gid}
                )
                is False
            )
        finally:
            parent.chmod(0o755)

        # Group-writable ancestor dir: rejected for untrusted group, allowed for trusted admin/root group.
        parent.chmod(0o775)
        try:
            assert (
                is_trusted_node_path(
                    node, platform="darwin", cwd=cwd, temp_dirs=(), trusted_group_ids={0}
                )
                is (node_gid == 0)
            )
            assert (
                is_trusted_node_path(
                    node, platform="darwin", cwd=cwd, temp_dirs=(), trusted_group_ids={0, node_gid, root_gid}
                )
                is True
            )
        finally:
            parent.chmod(0o755)

    def test_rejects_untrusted_owner_uid(self, posix_safe_root: Path):
        cwd = posix_safe_root / "cwd"
        cwd.mkdir()
        node = _make_executable(posix_safe_root / "opt" / "bin" / "node")
        different_euid = os.geteuid() + 12345
        assert (
            is_trusted_node_path(
                node,
                platform="linux",
                cwd=cwd,
                temp_dirs=(),
                euid=different_euid,
                trusted_group_ids={0, node.stat().st_gid},
            )
            is False
        )

    def test_walks_every_ancestor_of_original_path_even_when_leaf_is_not_symlink(self, posix_safe_root: Path):
        cwd = posix_safe_root / "cwd"
        cwd.mkdir()
        real_bin_dir = posix_safe_root / "real" / "bin"
        real_node = _make_executable(real_bin_dir / "node")
        safe_gids = {0, real_node.stat().st_gid, posix_safe_root.stat().st_gid}

        # Intermediate directory symlink inside a world-writable ancestor; leaf 'node' is a regular file.
        untrusted_parent = posix_safe_root / "untrusted"
        untrusted_parent.mkdir()
        link_dir = untrusted_parent / "bin-link"
        link_dir.symlink_to(real_bin_dir)
        via_intermediate_link = link_dir / "node"
        assert via_intermediate_link.is_symlink() is False

        # Safe when untrusted_parent has 0o755.
        assert (
            is_trusted_node_path(
                via_intermediate_link, platform="linux", cwd=cwd, temp_dirs=(), trusted_group_ids=safe_gids
            )
            is True
        )

        # World-writable ancestor of the original path must be rejected even though resolved path is clean.
        untrusted_parent.chmod(0o777)
        try:
            assert (
                is_trusted_node_path(
                    via_intermediate_link, platform="linux", cwd=cwd, temp_dirs=(), trusted_group_ids=safe_gids
                )
                is False
            )
        finally:
            untrusted_parent.chmod(0o755)

        # Multi-hop symlink passing through a world-writable intermediate directory must be rejected.
        hop_dir = posix_safe_root / "hop-evil"
        hop_dir.mkdir()
        hop_link = hop_dir / "link2"
        hop_link.symlink_to(real_node)
        outer_link = posix_safe_root / "real" / "link1"
        outer_link.symlink_to(hop_link)
        hop_dir.chmod(0o777)
        try:
            assert (
                is_trusted_node_path(
                    outer_link, platform="linux", cwd=cwd, temp_dirs=(), trusted_group_ids=safe_gids
                )
                is False
            )
        finally:
            hop_dir.chmod(0o755)

        # Dot-dot traversal through a world-writable directory must be rejected.
        traversal_dir = posix_safe_root / "evil-traverse"
        traversal_dir.mkdir()
        dotdot_path = f"{traversal_dir}/../real/bin/node"
        traversal_dir.chmod(0o777)
        try:
            assert (
                is_trusted_node_path(
                    dotdot_path, platform="linux", cwd=cwd, temp_dirs=(), trusted_group_ids=safe_gids
                )
                is False
            )
        finally:
            traversal_dir.chmod(0o755)


class TestTrustPredicatePosixSimulatedCrossPlatform:
    """Runs on ALL platforms (including Windows CI) to verify posixpath helpers."""

    def test_simulated_posix_ancestry_checks_original_and_resolved_paths(self, monkeypatch):
        stat_map = {
            "/": SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0, st_gid=0),
            "/opt": SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0, st_gid=0),
            "/opt/homebrew": SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=501, st_gid=20),
            "/opt/homebrew/bin": SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=501, st_gid=20),
            "/opt/homebrew/bin/node": SimpleNamespace(st_mode=stat.S_IFREG | 0o755, st_uid=501, st_gid=20),
            "/untrusted": SimpleNamespace(st_mode=stat.S_IFDIR | 0o777, st_uid=501, st_gid=20),
            "/untrusted/link": SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_uid=501, st_gid=20),
            "/untrusted/link/node": SimpleNamespace(st_mode=stat.S_IFREG | 0o755, st_uid=501, st_gid=20),
        }
        target_map = {
            "/untrusted/link": "/opt/homebrew/bin",
        }

        real_lstat = os.lstat
        real_stat = os.stat
        real_readlink = os.readlink
        real_access = os.access
        real_resolve = Path.resolve

        def _norm(p) -> str:
            return os.fspath(p).replace("\\", "/")

        def fake_lstat(p):
            key = _norm(p)
            if key in stat_map:
                return stat_map[key]
            return real_lstat(p)

        def fake_stat(p, *, follow_symlinks=True):
            key = _norm(p)
            if not follow_symlinks and key in stat_map:
                return stat_map[key]
            if key in target_map:
                key = target_map[key]
            if key in stat_map:
                return stat_map[key]
            return real_stat(p, follow_symlinks=follow_symlinks)

        def fake_readlink(p):
            key = _norm(p)
            if key in target_map:
                return target_map[key]
            return real_readlink(p)

        def fake_access(p, mode):
            key = _norm(p)
            if key in stat_map:
                return True
            return real_access(p, mode)

        def fake_resolve(self, strict=False):
            key = _norm(self)
            if key in {"/opt/homebrew/bin/node", "/untrusted/link/node"}:
                return PurePosixPath("/opt/homebrew/bin/node")
            if key in target_map:
                return PurePosixPath(target_map[key])
            return real_resolve(self, strict=strict)

        monkeypatch.setattr(os, "lstat", fake_lstat)
        monkeypatch.setattr(os, "stat", fake_stat)
        monkeypatch.setattr(os, "readlink", fake_readlink)
        monkeypatch.setattr(os, "access", fake_access)
        monkeypatch.setattr(Path, "resolve", fake_resolve)

        # Clean POSIX path accepted via posixpath helpers.
        assert (
            is_trusted_node_path(
                PurePosixPath("/opt/homebrew/bin/node"),
                platform="linux",
                env={},
                cwd=PurePosixPath("/work"),
                temp_dirs=(),
                euid=501,
                trusted_group_ids={0, 20},
            )
            is True
        )
        # Original path with world-writable ancestor rejected even though resolved target is clean.
        assert (
            is_trusted_node_path(
                PurePosixPath("/untrusted/link/node"),
                platform="linux",
                env={},
                cwd=PurePosixPath("/work"),
                temp_dirs=(),
                euid=501,
                trusted_group_ids={0, 20},
            )
            is False
        )


class TestTrustPredicateWindows:
    def test_windows_allowed_roots_and_temp_rejection(self, tmp_path: Path):
        pf = tmp_path / "Program Files"
        pf86 = tmp_path / "Program Files (x86)"
        sys_root = tmp_path / "Windows"
        user_home = tmp_path / "Users" / "dev"
        other = tmp_path / "Untrusted"
        cwd = tmp_path / "work"
        cwd.mkdir()

        env = {
            "ProgramFiles": str(pf),
            "ProgramFiles(x86)": str(pf86),
            "SystemRoot": str(sys_root),
            "USERPROFILE": str(user_home),
            "TEMP": str(user_home / "AppData" / "Local" / "Temp"),
        }

        pf_node = _make_executable(pf / "nodejs" / "node.exe")
        user_node = _make_executable(user_home / "AppData" / "Local" / "Programs" / "nodejs" / "node.exe")
        temp_node = _make_executable(user_home / "AppData" / "Local" / "Temp" / "node.exe")
        sys_temp_node = _make_executable(sys_root / "Temp" / "node.exe")
        sys_temp_nested = _make_executable(sys_root / "TEMP" / "nested" / "node.exe")
        sys_safe_node = _make_executable(sys_root / "System32" / "node.exe")
        untrusted_node = _make_executable(other / "node.exe")
        cmd_shim = _make_executable(pf / "nodejs" / "node.cmd")
        cwd_node = _make_executable(cwd / "node.exe")

        assert is_trusted_node_path(pf_node, platform="win32", env=env, cwd=cwd, temp_dirs=(Path(env["TEMP"]),)) is True
        assert (
            is_trusted_node_path(user_node, platform="win32", env=env, cwd=cwd, temp_dirs=(Path(env["TEMP"]),)) is True
        )
        assert (
            is_trusted_node_path(sys_safe_node, platform="win32", env=env, cwd=cwd, temp_dirs=(Path(env["TEMP"]),))
            is True
        )
        # Temp under USERPROFILE must still be rejected.
        assert (
            is_trusted_node_path(temp_node, platform="win32", env=env, cwd=cwd, temp_dirs=(Path(env["TEMP"]),))
            is False
        )
        # SystemRoot\Temp MUST ALWAYS be rejected, even when temp_dirs omits it or is empty.
        assert (
            is_trusted_node_path(sys_temp_node, platform="win32", env=env, cwd=cwd, temp_dirs=(Path(env["TEMP"]),))
            is False
        )
        assert is_trusted_node_path(sys_temp_node, platform="win32", env=env, cwd=cwd, temp_dirs=()) is False
        assert is_trusted_node_path(sys_temp_nested, platform="win32", env=env, cwd=cwd, temp_dirs=()) is False
        # Case-insensitive SYSTEMROOT / windir env vars also reject SystemRoot\Temp.
        assert (
            is_trusted_node_path(
                sys_temp_node,
                platform="win32",
                env={"SYSTEMROOT": str(sys_root)},
                cwd=cwd,
                temp_dirs=(),
            )
            is False
        )
        assert (
            is_trusted_node_path(
                sys_temp_node,
                platform="win32",
                env={"windir": str(sys_root)},
                cwd=cwd,
                temp_dirs=(),
            )
            is False
        )
        # Literal C:\Windows\Temp is always rejected even without SystemRoot in env.
        assert (
            node_runtime._is_in_forbidden_dirs(
                r"C:\Windows\Temp\node.exe",
                r"C:\Windows\Temp\node.exe",
                plat="win32",
                env={},
                cwd=cwd,
                temp_dirs=(),
            )
            is True
        )
        assert (
            is_trusted_node_path(untrusted_node, platform="win32", env=env, cwd=cwd, temp_dirs=(Path(env["TEMP"]),))
            is False
        )
        assert (
            is_trusted_node_path(cmd_shim, platform="win32", env=env, cwd=cwd, temp_dirs=(Path(env["TEMP"]),))
            is False
        )
        assert (
            is_trusted_node_path(cwd_node, platform="win32", env=env, cwd=cwd, temp_dirs=(Path(env["TEMP"]),))
            is False
        )


class TestHostDiscovery:
    def test_selects_highest_compliant_version_and_rejects_eol_and_prerelease(self, tmp_path: Path):
        r20 = tmp_path / "r20"
        r22 = tmp_path / "r22"
        r24_nightly = tmp_path / "r24-nightly"
        r24 = tmp_path / "r24"
        r26 = tmp_path / "r26"

        n20 = _make_executable(r20 / "node")
        n22 = _make_executable(r22 / "node")
        n24_nightly = _make_executable(r24_nightly / "node")
        n24 = _make_executable(r24 / "node")
        n26 = _make_executable(r26 / "node")

        versions = {
            n20: ("v20.19.0", str(n20)),
            n22: ("v22.14.0", str(n22)),
            n24_nightly: ("v24.0.0-nightly", str(n24_nightly)),
            n24: ("v24.3.0", str(n24)),
            n26: ("v26.15.1", str(n26)),
        }

        selected = discover_host_node(
            allow_path=False,
            min_major=MIN_NODE_MAJOR,
            trusted_roots=(r20, r22, r24_nightly, r24, r26),
            platform="linux",
            trust_check=lambda p: p.is_file(),
            probe=lambda p: versions.get(p),
        )
        assert selected is not None
        assert selected.version == (26, 15, 1)
        assert selected.version_text == "v26.15.1"
        assert selected.path == n26.resolve()

    def test_rejects_node_20_and_prerelease_only(self, tmp_path: Path):
        r20 = tmp_path / "r20"
        r_pre = tmp_path / "r-pre"
        n20 = _make_executable(r20 / "node")
        n_pre = _make_executable(r_pre / "node")

        versions = {
            n20: ("v20.19.2", str(n20)),
            n_pre: ("v24.0.0-nightly", str(n_pre)),
        }
        selected = discover_host_node(
            trusted_roots=(r20, r_pre),
            platform="linux",
            trust_check=lambda p: p.is_file(),
            probe=lambda p: versions.get(p),
        )
        assert selected is None

    def test_pre_execution_trust_prevents_probing_untrusted_candidate(self, tmp_path: Path):
        evil_root = tmp_path / "evil"
        evil_node = _make_executable(evil_root / "node")
        probed: list[Path] = []

        selected = discover_host_node(
            trusted_roots=(evil_root,),
            platform="linux",
            trust_check=lambda p: False,
            probe=lambda p: (probed.append(p), ("v24.0.0", str(p)))[1],
        )
        assert selected is None
        assert probed == []
        assert evil_node.exists()

    def test_shim_execpath_revalidation(self, tmp_path: Path):
        shim_root = tmp_path / "shims"
        shim_node = _make_executable(shim_root / "node")
        untrusted_real = _make_executable(tmp_path / "untrusted" / "node")
        trusted_real = _make_executable(tmp_path / "trusted" / "node")

        # Shim trusted, but real execPath untrusted -> rejected.
        rejected = discover_host_node(
            trusted_roots=(shim_root,),
            platform="linux",
            trust_check=lambda p: p != untrusted_real,
            probe=lambda _p: ("v24.1.0", str(untrusted_real)),
        )
        assert rejected is None

        # Shim trusted AND real execPath trusted -> accepted with resolved execPath.
        accepted = discover_host_node(
            trusted_roots=(shim_root,),
            platform="linux",
            trust_check=lambda p: p in {shim_node, trusted_real},
            probe=lambda _p: ("v24.1.0", str(trusted_real)),
        )
        assert accepted is not None
        assert accepted.path == trusted_real.resolve()
        assert accepted.requested_path == shim_node

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX path test")
    def test_allow_path_profile_and_root_disabling(self, tmp_path: Path):
        empty_root = tmp_path / "fixed"
        empty_root.mkdir()
        path_root = tmp_path / "from-path"
        path_node = _make_executable(path_root / "node")
        env = {"PATH": str(path_root)}

        # allow_path=False ignores PATH.
        assert (
            discover_host_node(
                allow_path=False,
                trusted_roots=(empty_root,),
                env=env,
                platform="linux",
                euid=1000,
                trust_check=lambda p: p.is_file(),
                probe=lambda p: ("v22.14.0", str(p)),
            )
            is None
        )

        # allow_path=True finds PATH node for non-root user.
        found = discover_host_node(
            allow_path=True,
            trusted_roots=(empty_root,),
            env=env,
            platform="linux",
            euid=1000,
            trust_check=lambda p: p.is_file(),
            probe=lambda p: ("v22.14.0", str(p)),
        )
        assert found is not None and found.path == path_node.resolve()

        # allow_path=True automatically disabled when uid == 0.
        assert (
            discover_host_node(
                allow_path=True,
                trusted_roots=(empty_root,),
                env=env,
                platform="linux",
                euid=0,
                trust_check=lambda p: p.is_file(),
                probe=lambda p: ("v22.14.0", str(p)),
            )
            is None
        )

    @pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
    def test_discovery_executes_exact_validated_resolved_path_and_rechecks_execpath(self, tmp_path: Path):
        bin_root = tmp_path / "bin"
        bin_root.mkdir()
        cellar_node = _make_executable(tmp_path / "cellar" / "node")
        symlink_node = bin_root / "node"
        symlink_node.symlink_to(cellar_node)
        probed_paths: list[Path] = []
        checked_paths: list[Path] = []

        def fake_trust(p: Path) -> bool:
            checked_paths.append(p)
            return p.is_file()

        selected = discover_host_node(
            trusted_roots=(bin_root,),
            platform="linux",
            trust_check=fake_trust,
            probe=lambda p: (probed_paths.append(p), ("v24.2.0", str(p)))[1],
        )
        assert selected is not None
        # Must probe the exact validated resolved binary (never re-resolving an unvalidated symlink).
        assert probed_paths == [cellar_node.resolve()]
        assert symlink_node in checked_paths
        assert cellar_node.resolve() in checked_paths
        assert selected.path == cellar_node.resolve()
        assert selected.requested_path == symlink_node

        # Missing / unresolvable execPath returned by probe must be rejected.
        rejected = discover_host_node(
            trusted_roots=(bin_root,),
            platform="linux",
            trust_check=lambda _p: True,
            probe=lambda _p: ("v24.2.0", str(tmp_path / "nonexistent-execpath")),
        )
        assert rejected is None

    def test_discovery_continues_after_probe_errors_and_malformed_output(self, monkeypatch, tmp_path: Path):
        r_bad_bytes = tmp_path / "bad-bytes"
        r_perm = tmp_path / "perm-err"
        r_val = tmp_path / "val-err"
        r_good = tmp_path / "good"

        n_bad_bytes = _make_executable(r_bad_bytes / "node")
        n_perm = _make_executable(r_perm / "node")
        n_val = _make_executable(r_val / "node")
        n_good = _make_executable(r_good / "node")

        def fake_run(argv, **_kwargs):
            target = Path(argv[0])
            if target == n_bad_bytes.resolve():
                return SimpleNamespace(returncode=0, stdout=b"\xff\xfe\x80\x00", stderr=b"")
            if target == n_perm.resolve():
                raise PermissionError("blocked by endpoint security")
            if target == n_val.resolve():
                raise ValueError("corrupted probe state")
            if target == n_good.resolve():
                payload = json.dumps({"v": "v24.6.0", "e": str(n_good.resolve())}).encode("utf-8")
                return SimpleNamespace(returncode=0, stdout=payload, stderr=b"")
            raise AssertionError(f"unexpected target {target}")

        monkeypatch.setattr(node_runtime.subprocess, "run", fake_run)
        selected = discover_host_node(
            trusted_roots=(r_bad_bytes, r_perm, r_val, r_good),
            platform="linux",
            trust_check=lambda p: p.is_file(),
        )
        assert selected is not None
        assert selected.path == n_good.resolve()
        assert selected.version == (24, 6, 0)

    def test_allow_path_windows_profile(self, tmp_path: Path):
        empty_root = tmp_path / "fixed"
        empty_root.mkdir()
        path_root = tmp_path / "from-path"
        path_node = _make_executable(path_root / "node.exe")
        env = {"PATH": str(path_root)}

        assert (
            discover_host_node(
                allow_path=False,
                trusted_roots=(empty_root,),
                env=env,
                platform="win32",
                trust_check=lambda p: p.is_file(),
                probe=lambda p: ("v22.14.0", str(p)),
            )
            is None
        )
        found = discover_host_node(
            allow_path=True,
            trusted_roots=(empty_root,),
            env=env,
            platform="win32",
            trust_check=lambda p: p.is_file(),
            probe=lambda p: ("v22.14.0", str(p)),
        )
        assert found is not None and found.path == path_node.resolve()

    @pytest.mark.skipif(os.name == "nt", reason="POSIX symlink loop test")
    def test_symlink_loop_is_untrusted_and_discovery_falls_through(
        self, monkeypatch, posix_safe_root: Path
    ):
        cwd = posix_safe_root / "cwd"
        cwd.mkdir()
        self_loop_dir = posix_safe_root / "loop-self"
        self_loop_dir.mkdir()
        self_loop = self_loop_dir / "node"
        self_loop.symlink_to(self_loop)

        mutual_loop_dir = posix_safe_root / "loop-mutual"
        mutual_loop_dir.mkdir()
        loop_a = mutual_loop_dir / "node"
        loop_b = mutual_loop_dir / "node-b"
        loop_a.symlink_to(loop_b)
        loop_b.symlink_to(loop_a)

        good_dir = posix_safe_root / "good"
        good_node = _make_executable(good_dir / "node")

        assert is_trusted_node_path(self_loop, platform="linux", cwd=cwd, temp_dirs=()) is False
        assert is_trusted_node_path(loop_a, platform="linux", cwd=cwd, temp_dirs=()) is False

        # With default trust predicate (_validate_and_resolve_node_path).
        safe_gids = frozenset({0, good_node.stat().st_gid, posix_safe_root.stat().st_gid})
        monkeypatch.setattr(node_runtime, "_default_temp_dirs", lambda *_args, **_kwargs: ())
        monkeypatch.setattr(node_runtime, "_default_trusted_group_ids", lambda: safe_gids)
        selected_default = discover_host_node(
            trusted_roots=(self_loop_dir, mutual_loop_dir, good_dir),
            platform="linux",
            env={},
            probe=lambda p: ("v24.8.0", str(p)),
        )
        assert selected_default is not None
        assert selected_default.path == good_node.resolve()

        # With custom trust_check (_resolve_trusted_candidate resolve(strict=True) path).
        selected_custom = discover_host_node(
            trusted_roots=(self_loop_dir, mutual_loop_dir, good_dir),
            platform="linux",
            env={},
            trust_check=lambda _p: True,
            probe=lambda p: ("v24.8.0", str(p)),
        )
        assert selected_custom is not None
        assert selected_custom.path == good_node.resolve()

    def test_discovery_contains_unicode_surrogates_and_candidate_exceptions(self, tmp_path: Path):
        r_surrogate_probe = tmp_path / "surrogate-probe"
        r_surrogate_exec = tmp_path / "surrogate-exec"
        r_runtime_err = tmp_path / "runtime-err"
        r_recursion_err = tmp_path / "recursion-err"
        r_subprocess_err = tmp_path / "subprocess-err"
        r_type_err = tmp_path / "type-err"
        r_good = tmp_path / "good"

        n_surrogate_probe = _make_executable(r_surrogate_probe / "node")
        n_surrogate_exec = _make_executable(r_surrogate_exec / "node")
        n_runtime_err = _make_executable(r_runtime_err / "node")
        n_recursion_err = _make_executable(r_recursion_err / "node")
        n_subprocess_err = _make_executable(r_subprocess_err / "node")
        n_type_err = _make_executable(r_type_err / "node")
        n_good = _make_executable(r_good / "node")

        def flaky_trust(path: Path) -> bool:
            if path == n_runtime_err or path == n_runtime_err.resolve():
                raise RuntimeError("Symlink loop encountered in trust check")
            return path.is_file()

        def flaky_probe(path: Path) -> tuple[str, str] | None:
            if path == n_surrogate_probe.resolve():
                raise UnicodeEncodeError("utf-8", "\ud800", 0, 1, "surrogates not allowed")
            if path == n_surrogate_exec.resolve():
                return ("v24.5.0", f"{tmp_path}/\ud800/node")
            if path == n_recursion_err.resolve():
                raise RecursionError("maximum recursion depth exceeded")
            if path == n_subprocess_err.resolve():
                raise subprocess.SubprocessError("driver crashed")
            if path == n_type_err.resolve():
                return ("v24.5.0", None)  # type: ignore[return-value]
            if path == n_good.resolve():
                return ("v24.9.0", str(n_good.resolve()))
            raise AssertionError(f"unexpected candidate {path}")

        selected = discover_host_node(
            trusted_roots=(
                r_surrogate_probe,
                r_surrogate_exec,
                r_runtime_err,
                r_recursion_err,
                r_subprocess_err,
                r_type_err,
                r_good,
            ),
            platform="linux",
            trust_check=flaky_trust,
            probe=flaky_probe,
        )
        assert selected is not None
        assert selected.path == n_good.resolve()
        assert selected.version == (24, 9, 0)


class TestProbeExecution:
    def test_probe_uses_safe_subprocess_options_without_reresolving(self, monkeypatch, tmp_path: Path):
        captured: dict = {}

        def fake_run(argv, **kwargs):
            captured["argv"] = argv
            captured["kwargs"] = kwargs
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"v": "v24.5.0", "e": str(tmp_path / "real-node")}).encode("utf-8"),
                stderr=b"",
            )

        monkeypatch.setattr(node_runtime.subprocess, "run", fake_run)
        monkeypatch.setattr(
            node_runtime.Path,
            "resolve",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("probe must not re-resolve")),
        )
        result = probe_node_executable(
            tmp_path / "node",
            platform="linux",
            env={"NODE_OPTIONS": "--require /evil.js", "LD_PRELOAD": "/evil.so", "PATH": "/evil"},
        )
        assert result == ("v24.5.0", str(tmp_path / "real-node"))
        assert captured["argv"] == [str(tmp_path / "node"), "-p", "JSON.stringify({v:process.version,e:process.execPath})"]
        assert captured["kwargs"]["text"] is False
        assert captured["kwargs"]["timeout"] == 5.0
        assert captured["kwargs"]["shell"] is False
        assert captured["kwargs"]["cwd"] == "/"
        assert "NODE_OPTIONS" not in captured["kwargs"]["env"]
        assert "LD_PRELOAD" not in captured["kwargs"]["env"]

    def test_probe_handles_timeout_and_windows_no_window_flag(self, monkeypatch, tmp_path: Path):
        seen_flags: list[int] = []

        def fake_run(argv, **kwargs):
            seen_flags.append(kwargs.get("creationflags", 0))
            raise subprocess.TimeoutExpired(argv, 5.0)

        monkeypatch.setattr(node_runtime.subprocess, "run", fake_run)
        monkeypatch.setattr(node_runtime.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
        assert probe_node_executable(tmp_path / "node.exe", platform="win32", env={}) is None
        assert seen_flags == [0x08000000]

    @pytest.mark.parametrize(
        "outcome",
        [
            SimpleNamespace(returncode=0, stdout=b"\xff\xfe\x00\x80", stderr=b""),
            SimpleNamespace(returncode=0, stdout=b"{not-json", stderr=b""),
            SimpleNamespace(returncode=0, stdout=b"[" * 2000 + b"]" * 2000, stderr=b""),
            UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
            UnicodeEncodeError("utf-8", "\ud800", 0, 1, "surrogates not allowed"),
            ValueError("bad value"),
            PermissionError("permission denied"),
            OSError("exec format error"),
        ],
    )
    def test_probe_rejects_malformed_bytes_and_exceptions_cleanly(self, monkeypatch, tmp_path: Path, outcome):
        def fake_run(_argv, **_kwargs):
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        monkeypatch.setattr(node_runtime.subprocess, "run", fake_run)
        assert probe_node_executable(tmp_path / "node", platform="linux", env={}) is None


class TestEnsurePlaywrightNodejs:
    def test_healthy_bundled_node_returns_without_probing(self, tmp_path: Path):
        driver_dir = _make_driver(tmp_path, with_node=True, with_cli=True)
        env: dict[str, str] = {}
        probed: list[Path] = []

        selection = ensure_playwright_nodejs(
            driver_dir=driver_dir,
            env=env,
            probe=lambda p: (probed.append(p), ("v26.15.1", str(p)))[1],
        )
        assert selection.source == "bundled"
        assert selection.fallback is False
        assert PLAYWRIGHT_NODEJS_ENV not in env
        assert probed == []

    @pytest.mark.parametrize("empty_value", ["", "   ", "\t\n"])
    def test_empty_or_whitespace_user_override_raises_node_override_invalid(self, tmp_path: Path, empty_value: str):
        driver_dir = _make_driver(tmp_path, with_node=True, with_cli=True)
        env = {PLAYWRIGHT_NODEJS_ENV: empty_value}

        with pytest.raises(NodeRuntimeError) as exc_info:
            ensure_playwright_nodejs(driver_dir=driver_dir, env=env)

        assert exc_info.value.code == "node_override_invalid"
        assert PLAYWRIGHT_NODEJS_ENV in exc_info.value.message
        # Must NOT silently discard or rewrite the user's explicit env var.
        assert env[PLAYWRIGHT_NODEJS_ENV] == empty_value

    def test_missing_bundled_falls_back_to_trusted_host_and_logs_warning(self, tmp_path: Path, caplog):
        driver_dir = _make_driver(tmp_path, with_node=False, with_cli=True)
        host_root = tmp_path / "host-bin"
        host_node = _make_executable(host_root / ("node.exe" if sys.platform == "win32" else "node"))
        env: dict[str, str] = {}

        with caplog.at_level(logging.WARNING, logger="amplifier_reach.node_runtime"):
            selection = ensure_playwright_nodejs(
                driver_dir=driver_dir,
                env=env,
                trusted_roots=(host_root,),
                trust_check=lambda p: p.is_file(),
                probe=lambda p: ("v24.4.0", str(p)),
            )

        assert selection.source == "host_fallback"
        assert selection.fallback is True
        assert selection.version == (24, 4, 0)
        assert selection.executable == host_node.resolve()
        assert env[PLAYWRIGHT_NODEJS_ENV] == str(host_node.resolve())
        assert node_runtime._MANAGED_ENV_VALUE == str(host_node.resolve())
        assert any("falling back to trusted host Node.js" in rec.message for rec in caplog.records)

    def test_missing_bundled_and_no_host_raises_actionable_node_missing(self, tmp_path: Path):
        driver_dir = _make_driver(tmp_path, with_node=False, with_cli=True)
        empty_root = tmp_path / "empty"
        empty_root.mkdir()
        env: dict[str, str] = {}

        with pytest.raises(NodeRuntimeError) as exc_info:
            ensure_playwright_nodejs(
                driver_dir=driver_dir,
                env=env,
                trusted_roots=(empty_root,),
                trust_check=lambda p: p.is_file(),
                probe=lambda _p: None,
            )

        assert exc_info.value.code == "node_missing"
        msg = exc_info.value.message
        assert "compliance" in msg.lower()
        assert "22+" in msg
        assert PLAYWRIGHT_NODEJS_ENV in msg
        assert "Amplifier Reach" in msg

    def test_stale_user_override_raises_and_is_never_discarded(self, tmp_path: Path):
        driver_dir = _make_driver(tmp_path, with_node=True, with_cli=True)
        stale_path = str(tmp_path / "deleted-user-node")
        env = {PLAYWRIGHT_NODEJS_ENV: stale_path}

        with pytest.raises(NodeRuntimeError) as exc_info:
            ensure_playwright_nodejs(driver_dir=driver_dir, env=env)

        assert exc_info.value.code == "node_override_invalid"
        assert PLAYWRIGHT_NODEJS_ENV in exc_info.value.message
        # Must NOT silently discard the user's explicit env var.
        assert env[PLAYWRIGHT_NODEJS_ENV] == stale_path

    def test_user_override_with_eol_node_raises_node_override_invalid(self, tmp_path: Path):
        driver_dir = _make_driver(tmp_path, with_node=True, with_cli=True)
        old_node = _make_executable(tmp_path / "old" / ("node.exe" if sys.platform == "win32" else "node"))
        env = {PLAYWRIGHT_NODEJS_ENV: str(old_node)}

        with pytest.raises(NodeRuntimeError) as exc_info:
            ensure_playwright_nodejs(
                driver_dir=driver_dir,
                env=env,
                probe=lambda p: ("v20.18.0", str(p)),
            )
        assert exc_info.value.code == "node_override_invalid"
        assert env[PLAYWRIGHT_NODEJS_ENV] == str(old_node)

    def test_valid_user_override_is_respected(self, tmp_path: Path):
        driver_dir = _make_driver(tmp_path, with_node=True, with_cli=True)
        custom_node = _make_executable(tmp_path / "custom" / ("node.exe" if sys.platform == "win32" else "node"))
        env = {PLAYWRIGHT_NODEJS_ENV: str(custom_node)}

        selection = ensure_playwright_nodejs(
            driver_dir=driver_dir,
            env=env,
            probe=lambda p: ("v24.1.0", str(p)),
        )
        assert selection.source == "user_override"
        assert selection.fallback is False
        assert selection.executable == custom_node.resolve()

    def test_stale_managed_fallback_recovers_and_clears_when_bundled_returns(self, tmp_path: Path):
        driver_dir = _make_driver(tmp_path, with_node=False, with_cli=True)
        root_a = tmp_path / "host-a"
        root_b = tmp_path / "host-b"
        node_name = "node.exe" if sys.platform == "win32" else "node"
        host_a = _make_executable(root_a / node_name)
        host_b = _make_executable(root_b / node_name)
        env: dict[str, str] = {}

        # 1. Bundled missing -> app sets managed fallback to host_a (higher version).
        first = ensure_playwright_nodejs(
            driver_dir=driver_dir,
            env=env,
            trusted_roots=(root_a, root_b),
            trust_check=lambda p: p.is_file(),
            probe=lambda p: ("v24.0.0", str(p)) if p == host_a else ("v22.14.0", str(p)),
        )
        assert first.source == "host_fallback"
        assert env[PLAYWRIGHT_NODEJS_ENV] == str(host_a.resolve())

        # 2. Managed fallback binary disappears -> recovers to host_b instead of raising node_override_invalid.
        host_a.unlink()
        second = ensure_playwright_nodejs(
            driver_dir=driver_dir,
            env=env,
            trusted_roots=(root_a, root_b),
            trust_check=lambda p: p.is_file(),
            probe=lambda p: ("v22.14.0", str(p)),
        )
        assert second.source == "host_fallback"
        assert env[PLAYWRIGHT_NODEJS_ENV] == str(host_b.resolve())

        # 3. Remaining host binary also disappears -> clears managed env var and raises node_missing.
        host_b.unlink()
        with pytest.raises(NodeRuntimeError) as exc_info:
            ensure_playwright_nodejs(
                driver_dir=driver_dir,
                env=env,
                trusted_roots=(root_a, root_b),
                trust_check=lambda p: p.is_file(),
                probe=lambda p: ("v22.14.0", str(p)),
            )
        assert exc_info.value.code == "node_missing"
        assert PLAYWRIGHT_NODEJS_ENV not in env
        assert node_runtime._MANAGED_ENV_VALUE is None

        # 4. Re-establish managed fallback, then restore bundled node -> managed env var cleared.
        host_b = _make_executable(root_b / node_name)
        ensure_playwright_nodejs(
            driver_dir=driver_dir,
            env=env,
            trusted_roots=(root_b,),
            trust_check=lambda p: p.is_file(),
            probe=lambda p: ("v22.14.0", str(p)),
        )
        assert PLAYWRIGHT_NODEJS_ENV in env
        _make_executable(driver_dir / node_name)
        restored = ensure_playwright_nodejs(driver_dir=driver_dir, env=env)
        assert restored.source == "bundled"
        assert PLAYWRIGHT_NODEJS_ENV not in env
        assert node_runtime._MANAGED_ENV_VALUE is None

    @pytest.mark.skipif(os.name == "nt", reason="POSIX execute bit check")
    def test_present_non_executable_bundled_node_raises_node_broken_without_fallback(self, tmp_path: Path):
        driver_dir = _make_driver(tmp_path, with_node=True, node_executable=False, with_cli=True)
        host_root = tmp_path / "host"
        _make_executable(host_root / "node")
        env: dict[str, str] = {}

        with pytest.raises(NodeRuntimeError) as exc_info:
            ensure_playwright_nodejs(
                driver_dir=driver_dir,
                env=env,
                trusted_roots=(host_root,),
                trust_check=lambda p: p.is_file(),
                probe=lambda p: ("v24.0.0", str(p)),
            )

        assert exc_info.value.code == "node_broken"
        assert PLAYWRIGHT_NODEJS_ENV not in env

    def test_missing_cli_js_raises_playwright_incomplete(self, tmp_path: Path):
        # Present bundled node + missing cli.js -> playwright_incomplete.
        driver_with_node = _make_driver(tmp_path / "a", with_node=True, with_cli=False)
        with pytest.raises(NodeRuntimeError) as exc_a:
            ensure_playwright_nodejs(driver_dir=driver_with_node, env={})
        assert exc_a.value.code == "playwright_incomplete"

        # Missing bundled node + missing cli.js -> playwright_incomplete (without probing).
        driver_without_node = _make_driver(tmp_path / "b", with_node=False, with_cli=False)
        probed: list[Path] = []
        with pytest.raises(NodeRuntimeError) as exc_b:
            ensure_playwright_nodejs(
                driver_dir=driver_without_node,
                env={},
                probe=lambda p: (probed.append(p), ("v24.0.0", str(p)))[1],
            )
        assert exc_b.value.code == "playwright_incomplete"
        assert probed == []

    def test_concurrent_calls_are_thread_safe(self, tmp_path: Path):
        driver_dir = _make_driver(tmp_path, with_node=False, with_cli=True)
        host_root = tmp_path / "host"
        host_node = _make_executable(host_root / ("node.exe" if sys.platform == "win32" else "node"))
        env: dict[str, str] = {}

        def worker():
            return ensure_playwright_nodejs(
                driver_dir=driver_dir,
                env=env,
                trusted_roots=(host_root,),
                trust_check=lambda p: p.is_file(),
                probe=lambda p: ("v24.2.0", str(p)),
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: worker(), range(16)))
        assert all(r.source == "host_fallback" and r.executable == host_node.resolve() for r in results)
        assert env[PLAYWRIGHT_NODEJS_ENV] == str(host_node.resolve())


class TestReachIntegration:
    async def test_browser_start_calls_ensure_playwright_nodejs_and_translates_error(self, monkeypatch, tmp_path: Path):
        import amplifier_reach.browser as browser_mod

        calls: list[dict] = []

        def failing_ensure(*, allow_path=False, **_kwargs):
            calls.append({"allow_path": allow_path})
            raise NodeRuntimeError("node_missing", "No compliant Node.js runtime found.")

        monkeypatch.setattr(browser_mod, "ensure_playwright_nodejs", failing_ensure)
        manager = BrowserManager(tmp_path)

        with pytest.raises(BrowserError) as exc_info:
            await manager._start()

        assert calls == [{"allow_path": False}]
        assert exc_info.value.code == "node_missing"
        assert "No compliant Node.js runtime found." in str(exc_info.value)

    def test_browser_capabilities_does_not_probe_node(self, monkeypatch, tmp_path: Path):
        import amplifier_reach.browser as browser_mod

        def forbidden(*_args, **_kwargs):
            raise AssertionError("capabilities() must stay probe-free")

        monkeypatch.setattr(browser_mod, "ensure_playwright_nodejs", forbidden)
        manager = BrowserManager(tmp_path)
        caps = manager.capabilities()
        assert caps["backend"] == "playwright"

    def test_setup_browser_invokes_ensure_playwright_nodejs_before_driver(self, monkeypatch, tmp_path: Path):
        import amplifier_reach.browser as browser_mod
        import amplifier_reach.setup as setup_mod

        order: list[str] = []

        monkeypatch.setattr(
            browser_mod,
            "browser_selection",
            lambda: {"name": "Chromium", "channel": None, "executable_path": None, "fallback": True},
        )
        monkeypatch.setattr(browser_mod, "configure_browser_cache", lambda: (order.append("cache"), "/cache")[1])

        def fake_ensure(*, allow_path=False, **_kwargs):
            assert allow_path is False
            order.append("ensure_node")
            return NodeSelection(source="host_fallback", executable=tmp_path / "node", cli=tmp_path / "cli.js", fallback=True)

        monkeypatch.setattr(node_runtime, "ensure_playwright_nodejs", fake_ensure)

        import playwright._impl._driver as pw_driver

        monkeypatch.setattr(
            pw_driver,
            "compute_driver_executable",
            lambda: (order.append("compute_driver"), (str(tmp_path / "node"), str(tmp_path / "cli.js")))[1],
        )
        monkeypatch.setattr(pw_driver, "get_driver_env", lambda: {"TEST": "1"})
        monkeypatch.setattr(setup_mod, "_install", lambda argv, env=None: order.append(f"install:{argv[0]}"))

        receipt = setup_mod.setup_browser()
        assert receipt["status"] == "ready"
        assert receipt["downloaded"] is True
        assert order == ["cache", "ensure_node", "compute_driver", f"install:{tmp_path / 'node'}"]

    def test_setup_browser_translates_node_runtime_error_to_amplifier_reach_error(self, monkeypatch):
        import amplifier_reach.browser as browser_mod
        import amplifier_reach.setup as setup_mod

        monkeypatch.setattr(
            browser_mod,
            "browser_selection",
            lambda: {"name": "Chromium", "channel": None, "executable_path": None, "fallback": True},
        )
        monkeypatch.setattr(browser_mod, "configure_browser_cache", lambda: "/cache")

        def failing_ensure(*, allow_path=False, **_kwargs):
            raise NodeRuntimeError("node_missing", "Install Node.js 22+ LTS.")

        monkeypatch.setattr(node_runtime, "ensure_playwright_nodejs", failing_ensure)

        with pytest.raises(AmplifierReachError) as exc_info:
            setup_mod.setup_browser()

        assert exc_info.value.code == "node_missing"
        assert "Install Node.js 22+ LTS." in str(exc_info.value)


class TestSmokeBinaryNodeChecks:
    def test_clean_env_unsets_playwright_nodejs_path(self, monkeypatch):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "smoke_binary_mod", Path(__file__).resolve().parent.parent / "scripts" / "smoke_binary.py"
        )
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        monkeypatch.setenv(PLAYWRIGHT_NODEJS_ENV, "/some/override/node")
        cleaned = mod._clean_env({"EXTRA": "1"})
        assert PLAYWRIGHT_NODEJS_ENV not in cleaned
        assert cleaned["EXTRA"] == "1"

    def test_bundled_node_version_check_floor(self, monkeypatch, tmp_path: Path):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "smoke_binary_mod", Path(__file__).resolve().parent.parent / "scripts" / "smoke_binary.py"
        )
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        dist = tmp_path / "amplifier-reach"
        binary = _make_executable(dist / ("amplifier-reach.exe" if os.name == "nt" else "amplifier-reach"))
        node_name = "node.exe" if os.name == "nt" else "node"
        bundled = _make_executable(dist / "_internal" / "playwright" / "driver" / node_name)

        monkeypatch.setattr(
            mod.subprocess,
            "run",
            lambda argv, **kwargs: SimpleNamespace(returncode=0, stdout="v26.15.1\n", stderr=""),
        )
        found, ver = mod._verify_bundled_node(binary)
        assert found == bundled
        assert ver == "v26.15.1"

        # Floor below 26.15.1 must fail release qualification.
        monkeypatch.setattr(
            mod.subprocess,
            "run",
            lambda argv, **kwargs: SimpleNamespace(returncode=0, stdout="v24.14.0\n", stderr=""),
        )
        with pytest.raises(AssertionError, match="expected >= v26.15.1"):
            mod._verify_bundled_node(binary)

        # Non-ASCII digits must also be rejected via shared strict ASCII parse_node_version.
        monkeypatch.setattr(
            mod.subprocess,
            "run",
            lambda argv, **kwargs: SimpleNamespace(returncode=0, stdout="v\uff12\uff16.\uff11\uff15.\uff11\n", stderr=""),
        )
        with pytest.raises(AssertionError, match="expected >= v26.15.1"):
            mod._verify_bundled_node(binary)

    def test_smoke_binary_uses_production_node_runtime_policy(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "smoke_binary_mod", Path(__file__).resolve().parent.parent / "scripts" / "smoke_binary.py"
        )
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        assert mod.discover_host_node is discover_host_node
        assert mod.parse_node_version is parse_node_version
        assert not hasattr(mod, "_is_trusted_runner_node")
        assert not hasattr(mod, "_find_trusted_host_node")

    @pytest.mark.skipif(os.name == "nt", reason="POSIX directory symlink test")
    def test_sweep_simulation_refuses_to_unlink_through_escaping_parent_symlink(self, tmp_path: Path):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "smoke_binary_mod", Path(__file__).resolve().parent.parent / "scripts" / "smoke_binary.py"
        )
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        orig_dist = tmp_path / "orig-dist"
        binary = _make_executable(orig_dist / "amplifier-reach")
        real_driver = orig_dist / "real-driver"
        orig_node = _make_executable(real_driver / "node", content="#!/bin/sh\necho original-node\n")

        playwright_dir = orig_dist / "_internal" / "playwright"
        playwright_dir.mkdir(parents=True)
        # Directory symlink pointing back into the original distribution.
        (playwright_dir / "driver").symlink_to(real_driver.resolve())

        bundled_node = orig_dist / "_internal" / "playwright" / "driver" / "node"
        assert mod._find_bundled_node(binary) == bundled_node

        workspace = tmp_path / "workspace"
        workspace.mkdir()
        with pytest.raises(RuntimeError, match="escapes sweep copy root"):
            mod._run_sweep_simulation(binary, bundled_node, workspace)

        # Original distribution's Node binary must remain completely intact.
        assert orig_node.is_file()
        assert orig_node.read_text(encoding="utf-8") == "#!/bin/sh\necho original-node\n"
