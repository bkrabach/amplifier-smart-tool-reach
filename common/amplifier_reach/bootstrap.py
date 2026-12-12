"""Install a selected frozen Amplifier Reach caller without Python dependencies.

This stdlib-only public module can be selected verbatim by a host installer. It
never starts a helper, changes a pairing, updates another installation, or resolves
packages. The embedding distributor owns the immutable manifest it supplies.
"""

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
from urllib.request import urlopen


class BootstrapError(ValueError):
    pass


def platform_key():
    architecture = platform.machine().lower()
    arch = {"amd64": "x86_64", "x86_64": "x86_64", "arm64": "arm64", "aarch64": "arm64"}.get(architecture)
    system = {"darwin": "macos", "win32": "windows"}.get(sys.platform, "linux" if sys.platform.startswith("linux") else None)
    if not arch or not system:
        raise BootstrapError("No Amplifier Reach package is selected for this platform.")
    if system == "linux" and arch == "arm64":
        arch = "aarch64"
    return f"{system}-{arch}"


def cache_directory():
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "Amplifier Reach/callers"
    if sys.platform == "darwin":
        return Path.home() / "Library/Caches/Amplifier Reach/callers"
    return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "amplifier-reach/callers"


def _relative(value):
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise BootstrapError("Package paths must be relative POSIX paths.")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"..", ":"} or ":" in part for part in path.parts):
        raise BootstrapError("Package path escapes its installation.")
    return path


def selection(manifest, selected_platform=None):
    selected_platform = selected_platform or platform_key()
    if manifest.get("schema") != 1 or not re.fullmatch(r"\d+\.\d+\.\d+", manifest.get("version", "")):
        raise BootstrapError("Use a versioned Amplifier Reach package manifest.")
    if not re.fullmatch(r"[a-f0-9]{40}", manifest.get("source_revision", "")):
        raise BootstrapError("The selected release must identify its exact source.")
    row = manifest.get("platforms", {}).get(selected_platform)
    if not isinstance(row, dict):
        raise BootstrapError("No Amplifier Reach package is selected for this platform.")
    url = urlsplit(row.get("url", ""))
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.fragment:
        raise BootstrapError("The selected package must use an HTTPS release URL.")
    if not re.fullmatch(r"[a-f0-9]{64}", row.get("sha256", "")) or type(row.get("bytes")) is not int or row["bytes"] <= 0:
        raise BootstrapError("The selected package needs its published checksum and size.")
    _relative(row.get("executable"))
    if row.get("app"):
        _relative(row["app"])
    return selected_platform, row


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _destination(manifest, selected_platform, row, cache):
    return Path(cache or cache_directory()) / f"{manifest['version']}-{selected_platform}-{row['sha256'][:16]}"


def inspect(manifest, *, cache=None, selected_platform=None):
    """Read a previously installed caller; no network, activation or state changes."""
    selected_platform, row = selection(manifest, selected_platform)
    root = _destination(manifest, selected_platform, row, cache)
    if not root.exists():
        return None
    try:
        receipt = json.loads((root / "installation.json").read_text())
        executable = root.joinpath(*_relative(row["executable"]).parts)
        if receipt.get("asset_sha256") != row["sha256"] or receipt.get("source_revision") != manifest["source_revision"]:
            raise BootstrapError("The cached caller has a different identity; preserve it and choose a clean cache.")
        if not executable.is_file() or _digest(executable) != receipt.get("executable_sha256"):
            raise BootstrapError("The cached caller is incomplete or changed; preserve it before repair.")
        return {"status": "installed", "version": manifest["version"], "source_revision": manifest["source_revision"],
                "platform": selected_platform, "asset_sha256": row["sha256"], "executable": str(executable),
                "app": str(root / row["app"]) if row.get("app") else None, "directory": str(root)}
    except (OSError, ValueError) as error:
        if isinstance(error, BootstrapError):
            raise
        raise BootstrapError("The cached caller cannot be verified; preserve it before repair.") from error


def _contained(root, path):
    if not path.resolve().is_relative_to(root.resolve()):
        raise BootstrapError("An archive member escapes its installation.")


def _attributes_only(package, member, relative):
    """Whether a zip entry holds a Mac file's extended attributes instead of content.

    `ditto -c -k` stores them as AppleDouble companions (`._name` beside `name`) or
    under `__MACOSX`. ditto and Archive Utility fold them back into the file. Written
    out as files they sit inside a signed application, which then fails its
    signature check and is refused by macOS as damaged.
    """
    if relative.parts[0] == "__MACOSX":
        return True
    if member.is_dir() or not relative.name.startswith("._") or stat.S_ISLNK(member.external_attr >> 16):
        return False
    with package.open(member) as source:
        return source.read(4) == b"\x00\x05\x16\x07"


def _extract(archive, directory):
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as package:
            links = []
            for member in package.infolist():
                relative = _relative(member.filename)
                if _attributes_only(package, member, relative):
                    continue
                target = directory.joinpath(*relative.parts)
                _contained(directory, target)
                mode = member.external_attr >> 16
                if stat.S_ISLNK(mode):
                    links.append((target, package.read(member).decode("utf-8")))
                elif member.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    if mode and stat.S_IFMT(mode) not in {0, stat.S_IFREG}:
                        raise BootstrapError("Unsupported special file in package.")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with package.open(member) as source, target.open("xb") as destination:
                        shutil.copyfileobj(source, destination)
                    if mode:
                        target.chmod(mode & 0o777)
            # Extract regular files before creating links, so no later write can
            # follow an archive-supplied link outside the stage.
            for target, link in links:
                if Path(link).is_absolute() or "\\" in link:
                    raise BootstrapError("Package symlinks must stay inside their installation.")
                target.parent.mkdir(parents=True, exist_ok=True)
                _contained(directory, target.parent / link)
                target.symlink_to(link)
            for target, _ in links:
                _contained(directory, target)
    else:
        with tarfile.open(archive, "r:*") as package:
            for member in package.getmembers():
                _relative(member.name)
            package.extractall(directory, filter="data")


def install(manifest, *, cache=None, selected_platform=None, asset=None):
    """Verify/extract one immutable asset. `asset` supports offline native assembly."""
    selected_platform, row = selection(manifest, selected_platform)
    existing = inspect(manifest, cache=cache, selected_platform=selected_platform)
    if existing:
        return {**existing, "reused": True}
    target = _destination(manifest, selected_platform, row, cache)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix=".amplifier-reach-stage-", dir=target.parent) as temporary:
        stage = Path(temporary)
        archive = Path(asset) if asset is not None else stage / "package"
        if asset is None:
            with urlopen(row["url"], timeout=60) as response, archive.open("xb") as output:
                if urlsplit(response.url).scheme != "https":
                    raise BootstrapError("The package download left HTTPS.")
                total = 0
                while chunk := response.read(1024 * 1024):
                    total += len(chunk)
                    if total > row["bytes"]:
                        raise BootstrapError("The package download exceeds its selected size.")
                    output.write(chunk)
        if archive.stat().st_size != row["bytes"] or _digest(archive) != row["sha256"]:
            raise BootstrapError("The downloaded Amplifier Reach package does not match its release checksum.")
        payload = stage / "payload"
        payload.mkdir(mode=0o700)
        _extract(archive, payload)
        executable = payload.joinpath(*_relative(row["executable"]).parts)
        _contained(payload, executable)
        if not executable.is_file() or (os.name != "nt" and not os.access(executable, os.X_OK)):
            raise BootstrapError("The selected package does not contain its executable.")
        receipt = {"source_revision": manifest["source_revision"], "asset_sha256": row["sha256"],
                   "executable_sha256": _digest(executable)}
        (payload / "installation.json").write_text(json.dumps(receipt) + "\n")
        try:
            payload.rename(target)
        except OSError:
            # Another installer may have atomically selected the same immutable
            # package. Accept only a fully verified winner; never replace it.
            existing = inspect(manifest, cache=cache, selected_platform=selected_platform)
            if existing is None:
                raise
            return {**existing, "reused": True}
    return {**inspect(manifest, cache=cache, selected_platform=selected_platform), "reused": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--asset", type=Path, help="Already downloaded exact archive for offline assembly")
    parser.add_argument("--inspect", action="store_true")
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text())
    result = inspect(manifest, cache=args.cache) if args.inspect else install(manifest, cache=args.cache, asset=args.asset)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
