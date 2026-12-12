import hashlib
import io
import json
import os
import stat
import tarfile
import zipfile
from pathlib import Path

import pytest
from amplifier_reach import bootstrap


def package(tmp_path, *, kind="tar", members=None):
    source = tmp_path / ("source.zip" if kind == "zip" else "source.tar.gz")
    if kind == "zip":
        with zipfile.ZipFile(source, "w") as archive:
            executable = zipfile.ZipInfo("Amplifier Reach.app/Contents/Resources/runner/amplifier-reach")
            executable.external_attr = (stat.S_IFREG | 0o755) << 16
            archive.writestr(executable, b"#!/bin/sh\nexit 0\n")
            library = zipfile.ZipInfo("Amplifier Reach.app/Contents/Resources/runner/library")
            library.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(library, "amplifier-reach")
        entry = "Amplifier Reach.app/Contents/Resources/runner/amplifier-reach"
    else:
        with tarfile.open(source, "w:gz") as archive:
            member = tarfile.TarInfo("amplifier-reach/amplifier-reach")
            body = b"#!/bin/sh\nexit 0\n"
            member.mode, member.size = 0o755, len(body)
            archive.addfile(member, io.BytesIO(body))
            for item in members or []:
                archive.addfile(item)
        entry = "amplifier-reach/amplifier-reach"
    manifest = {"schema": 1, "version": "0.3.0", "source_revision": "a" * 40,
                "platforms": {"test": {"url": "https://example.test/release/package", "bytes": source.stat().st_size,
                                       "sha256": hashlib.sha256(source.read_bytes()).hexdigest(), "executable": entry}}}
    return source, manifest


def test_offline_install_reuses_verified_caller_without_network(tmp_path, monkeypatch):
    source, manifest = package(tmp_path)
    monkeypatch.setattr(bootstrap, "urlopen", lambda *a, **k: pytest.fail("offline assembly made a network request"))
    first = bootstrap.install(manifest, cache=tmp_path / "cache", selected_platform="test", asset=source)
    assert first["reused"] is False
    assert Path(first["executable"]).is_file()
    assert list((tmp_path / "cache").glob(".amplifier-reach-stage-*")) == []
    source.unlink()
    second = bootstrap.install(manifest, cache=tmp_path / "cache", selected_platform="test")
    assert second["reused"] is True
    assert first["directory"] == second["directory"]


def test_changed_cache_is_preserved_and_never_overwritten(tmp_path):
    source, manifest = package(tmp_path)
    installed = bootstrap.install(manifest, cache=tmp_path / "cache", selected_platform="test", asset=source)
    executable = Path(installed["executable"])
    executable.write_text("modified by another owner")
    with pytest.raises(bootstrap.BootstrapError, match="changed"):
        bootstrap.install(manifest, cache=tmp_path / "cache", selected_platform="test", asset=source)
    assert executable.read_text() == "modified by another owner"


def test_wrong_checksum_does_not_publish_partial_install(tmp_path):
    source, manifest = package(tmp_path)
    manifest["platforms"]["test"]["sha256"] = "0" * 64
    with pytest.raises(bootstrap.BootstrapError, match="checksum"):
        bootstrap.install(manifest, cache=tmp_path / "cache", selected_platform="test", asset=source)
    assert list((tmp_path / "cache").iterdir()) == []


@pytest.mark.parametrize("escape", ["path", "symlink", "hardlink"])
def test_tar_cannot_escape_stage(tmp_path, escape):
    member = tarfile.TarInfo("../outside" if escape == "path" else "amplifier-reach/escape")
    if escape != "path":
        member.type = tarfile.SYMTYPE if escape == "symlink" else tarfile.LNKTYPE
        member.linkname = "../../outside"
    source, manifest = package(tmp_path, members=[member])
    with pytest.raises((bootstrap.BootstrapError, tarfile.FilterError)):
        bootstrap.install(manifest, cache=tmp_path / "cache", selected_platform="test", asset=source)
    assert not (tmp_path / "outside").exists()
    assert list((tmp_path / "cache").iterdir()) == []


@pytest.mark.skipif(os.name == "nt", reason="Mac bundle symlinks are assembled on Unix")
def test_zip_preserves_mac_bundle_links_and_executable_mode(tmp_path):
    source, manifest = package(tmp_path, kind="zip")
    installed = bootstrap.install(manifest, cache=tmp_path / "cache", selected_platform="test", asset=source)
    executable = Path(installed["executable"])
    link = executable.parent / "library"
    assert link.is_symlink() and link.resolve() == executable
    assert executable.stat().st_mode & stat.S_IXUSR


@pytest.mark.skipif(os.name == "nt", reason="Mac bundle symlinks are assembled on Unix")
def test_zip_leaves_out_entries_that_only_carry_mac_attributes(tmp_path):
    # `ditto -c -k` adds such an entry for each file with extended attributes. Written
    # into a signed application as files, they make macOS refuse it as damaged.
    source, manifest = package(tmp_path, kind="zip")
    apple_double = b"\x00\x05\x16\x07\x00\x02\x00\x00Mac OS X        " + b"\x00" * 32
    with zipfile.ZipFile(source, "a") as archive:
        for name in ("Amplifier Reach.app/._Contents",
                     "Amplifier Reach.app/Contents/Resources/runner/._amplifier-reach",
                     "__MACOSX/Amplifier Reach.app/._Contents"):
            archive.writestr(name, apple_double)
        archive.writestr("__MACOSX/Amplifier Reach.app/Contents/note", b"kept apart by the archiver")
        archive.writestr("Amplifier Reach.app/Contents/Resources/._notes", b"a file of the application itself")
    manifest["platforms"]["test"].update(bytes=source.stat().st_size, sha256=hashlib.sha256(source.read_bytes()).hexdigest())
    installed = bootstrap.install(manifest, cache=tmp_path / "cache", selected_platform="test", asset=source)
    root = Path(installed["directory"])
    assert sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if not path.is_dir()) == [
        "Amplifier Reach.app/Contents/Resources/._notes",
        "Amplifier Reach.app/Contents/Resources/runner/amplifier-reach",
        "Amplifier Reach.app/Contents/Resources/runner/library",
        "installation.json",
    ]


@pytest.mark.skipif(os.name == "nt", reason="Mac bundle symlinks are assembled on Unix")
def test_zip_rejects_link_escape_before_publish(tmp_path):
    source, manifest = package(tmp_path, kind="zip")
    with zipfile.ZipFile(source, "a") as archive:
        member = zipfile.ZipInfo("escape")
        member.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(member, "../outside")
    manifest["platforms"]["test"].update(bytes=source.stat().st_size, sha256=hashlib.sha256(source.read_bytes()).hexdigest())
    with pytest.raises(bootstrap.BootstrapError, match="escapes"):
        bootstrap.install(manifest, cache=tmp_path / "cache", selected_platform="test", asset=source)
    assert list((tmp_path / "cache").iterdir()) == []


def test_existing_manifest_identity_cannot_be_substituted(tmp_path):
    source, manifest = package(tmp_path)
    installed = bootstrap.install(manifest, cache=tmp_path / "cache", selected_platform="test", asset=source)
    receipt = Path(installed["directory"]) / "installation.json"
    value = json.loads(receipt.read_text())
    value["source_revision"] = "b" * 40
    receipt.write_text(json.dumps(value))
    with pytest.raises(bootstrap.BootstrapError, match="different identity"):
        bootstrap.inspect(manifest, cache=tmp_path / "cache", selected_platform="test")
