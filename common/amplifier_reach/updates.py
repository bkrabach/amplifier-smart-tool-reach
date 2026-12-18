"""Find a newer release of this program and install it.

Plain code. Nothing here calls a model, the GitHub API or anything that needs an account: the
check reads the checksum list that every release publishes at a public download address, and
an update is the release's own package for this system, checked against that list.

A packaged installation replaces itself. The new package is unpacked beside the state, and its
own program then does the exchange from there: it waits for the running helper to end, sets
the installed folder aside, puts the new one in its place and starts it. If the new helper
does not answer, the folder that was set aside goes back and is started again.
"""

import hashlib
import json
import math
import os
import platform
import re
import shutil
import ssl
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from pathlib import Path
from urllib.request import Request, urlopen

from amplifier_reach import __version__
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.state import write_durable

RELEASES = "https://github.com/bkrabach/amplifier-smart-tool-reach/releases"
SUMS = "SHA256SUMS.txt"
DEFAULTS = {"automatic": True, "interval_minutes": 60}
INTERVAL_MINUTES = (15, 24 * 60)  # daily is the longest a person can choose
PACKAGE_BYTES = 600 * 1024 * 1024
QUIET_SECONDS = 60  # no assistant work for this long before an update installs by itself
WHEEL = re.compile(r"^amplifier_smart_tool_reach-(\d+\.\d+\.\d+)-py3-none-any\.whl$")


def source():
    """Where releases are read from. Another address is for trying an update before it is published."""
    return (os.environ.get("AMPLIFIER_REACH_RELEASES") or RELEASES).rstrip("/")


def current():
    """The version an update is measured against. A trial can pose as an older one to update to itself."""
    return os.environ.get("AMPLIFIER_REACH_UPDATE_AS") or __version__


_DARWIN_STRIP_ENV = frozenset({
    "XPC_SERVICE_NAME",
    "XPC_FLAGS",
    "__CFBundleIdentifier",
    "AMPLIFIER_REACH_MACOS_HELPER",
})


def _plain_environment():
    """The environment for the version that takes over: without what only a trial sets for the old one."""
    drop = {"AMPLIFIER_REACH_UPDATE_AS"}
    if sys.platform == "darwin":
        drop |= _DARWIN_STRIP_ENV
    return {name: value for name, value in os.environ.items() if name not in drop}


def numbers(version):
    """A release version as numbers that compare, or None for anything that is not X.Y.Z."""
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", str(version or "").strip())
    return tuple(int(part) for part in match.groups()) if match else None


def newer(candidate, than=None):
    a, b = numbers(candidate), numbers(than or current())
    return bool(a and b and a > b)


def build():
    """What this package says it was built for, or None for a source installation."""
    try:
        return json.loads(Path(__file__).with_name("build-info.json").read_text())
    except (OSError, ValueError):
        return None


def package_name(version, system=None, architecture=None):
    """The release file that holds this program for this system, or None where there is none."""
    system = system or platform.system()
    machine = (architecture or (build() or {}).get("architecture") or platform.machine()).lower()
    arm = machine in {"arm64", "aarch64"}
    if machine not in {"arm64", "aarch64", "x86_64", "amd64"}:
        return None
    if system == "Linux":
        return f"amplifier-reach-linux-{'aarch64' if arm else 'x86_64'}.tar.gz"
    if system == "Windows":
        return f"amplifier-reach-windows-{'arm64' if arm else 'x86_64'}.zip"
    if system == "Darwin":
        return f"amplifier-reach-{version}-macos-{'arm64' if arm else 'x86_64'}.zip"
    return None


def installed_folder():
    """The folder a packaged installation runs from and an update replaces, or None.

    On macOS that is the application; elsewhere it is the folder that holds the program.
    """
    if not getattr(sys, "frozen", False):
        return None
    program = Path(sys.executable).absolute()
    if sys.platform == "darwin":
        bundles = [parent for parent in program.parents if parent.suffix == ".app"]
        return bundles[-1] if bundles else None
    return program.parent


def program_in(folder):
    """The command-line program inside an installed or unpacked folder."""
    folder = Path(folder)
    if folder.suffix == ".app":
        return folder / "Contents/Resources/runner/amplifier-reach"
    return folder / ("amplifier-reach.exe" if os.name == "nt" else "amplifier-reach")


def trust():
    """How the release address's certificate is judged.

    By the system's own trust where Python can use it, which also knows an organisation's
    certificates. Otherwise by the certificate list the package carries. A packaged Python on
    macOS has no usable list of its own, so the plain default fails there.
    """
    try:
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:  # noqa: BLE001 - any reason the system's trust cannot be used leads to the carried list
        context = ssl.create_default_context()
        try:
            import certifi

            context.load_verify_locations(certifi.where())
        except Exception:  # noqa: BLE001, S110 - then the default is all there is
            pass
        return context


def fetch(url, limit, *, to=None):
    """Read a public file. With ``to`` it is written there and its SHA-256 is returned."""
    request = Request(url, headers={"User-Agent": "amplifier-reach/" + __version__, "Accept": "*/*"})
    digest, size = hashlib.sha256(), 0
    try:
        with urlopen(request, timeout=60, context=trust()) as response:  # noqa: S310 - the address is this project's releases
            sink = open(to, "wb") if to else None
            chunks = []
            try:
                while block := response.read(1024 * 1024):
                    size += len(block)
                    if size > limit:
                        raise AmplifierReachError("update_failed", "The download is larger than a release file can be.")
                    digest.update(block)
                    (sink.write(block) if sink else chunks.append(block))
            finally:
                if sink:
                    sink.close()
    except AmplifierReachError:
        raise
    except Exception as error:  # noqa: BLE001 - every network failure reads the same to a person
        # What went wrong is part of what the person reads: "offline" is only the commonest reason.
        cause = " ".join(str(getattr(error, "reason", None) or error).split())[:160] or type(error).__name__
        raise AmplifierReachError(
            "update_unreachable",
            f"The release address did not answer ({cause}). The next check tries again soon.",
            details={"cause": cause},
        ) from error
    return digest.hexdigest() if to else b"".join(chunks)


def read_sums(text):
    """The names and SHA-256 values of a release's checksum list, and the version it belongs to."""
    sums = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            sums[parts[1].lstrip("*")] = parts[0]
    version = next((m.group(1) for name in sums if (m := WHEEL.match(name))), None)
    if not version:
        raise AmplifierReachError("update_failed", "The release's checksum list does not name a version.")
    return {"version": version, "sums": sums}


def latest():
    """The newest published release: its version and checksums. One request, no account."""
    return read_sums(fetch(f"{source()}/latest/download/{SUMS}", 1024 * 1024).decode("utf-8", "replace"))


def _safe_members(names, folder):
    root = Path(folder).resolve()
    for name in names:
        target = (root / name).resolve()
        if target != root and root not in target.parents:
            raise AmplifierReachError("update_failed", "The release package holds a path outside its own folder.")


def unpack(archive, folder):
    """Unpack a release package into an empty folder and return the installable folder inside it."""
    archive, folder = Path(archive), Path(folder)
    folder.mkdir(parents=True, exist_ok=False)
    if archive.name.endswith(".tar.gz"):
        with tarfile.open(archive) as bundle:
            bundle.extractall(folder, filter="data")
    elif sys.platform == "darwin":
        # ditto keeps what an application needs to stay validly signed.
        done = subprocess.run(
            ["/usr/bin/ditto", "-x", "-k", str(archive), str(folder)],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            env=_plain_environment(),
        )
        if done.returncode:
            raise AmplifierReachError("update_failed", "The release package could not be unpacked.",
                                      details={"cause": _excerpt(done.stderr, paths=(archive, folder))})
    else:
        with zipfile.ZipFile(archive) as bundle:
            _safe_members(bundle.namelist(), folder)
            bundle.extractall(folder)
    found = [item for item in folder.iterdir() if item.is_dir() and program_in(item).is_file()]
    if len(found) != 1:
        raise AmplifierReachError("update_failed", "The release package does not hold the program where it is expected.")
    return found[0]


_TEAM_ID_RE = re.compile(r"^[A-Za-z0-9]{1,32}$")
_PATH_SUFFIX = r"(?:(?:/[^:'\",;)]*?\.app)+(?:/[^\s:'\",;)]+)*|(?:/[^\s:'\",;)]+)*)"
_PRIVATE_PATH_RE = re.compile(
    r"(?:/private)?(?:/Users/[^/\s:'\",;)]+|/var/folders/[^\s:'\",;)]+|/tmp/[^\s:'\",;)]+)"
    + _PATH_SUFFIX
)


def _as_text(value):
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _excerpt(text, limit=140, *, paths=()):
    raw = _as_text(text)
    explicit = [str(item) for item in paths if item is not None]
    for item in sorted(explicit, key=len, reverse=True):
        if item:
            raw = raw.replace(item, "<path>")
    cleaned = " ".join(raw.split())
    for item in sorted((" ".join(p.split()) for p in explicit), key=len, reverse=True):
        if item:
            cleaned = cleaned.replace(item, "<path>")
    try:
        home = str(Path.home())
    except RuntimeError:
        home = ""
    if len(home) > 1:
        cleaned = re.sub(re.escape(home) + _PATH_SUFFIX, "<path>", cleaned)
    cleaned = _PRIVATE_PATH_RE.sub("<path>", cleaned)
    return cleaned[-limit:]


def _run_darwin_check(command, *, timeout):
    try:
        done = subprocess.run(
            command,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            env=_plain_environment(),
        )
    except subprocess.TimeoutExpired as error:
        stderr = _as_text(error.stderr) or f"timed out after {timeout}s"
        return {"ok": False, "returncode": None, "stdout": "", "stderr": stderr}
    except OSError as error:
        return {"ok": False, "returncode": None, "stdout": "", "stderr": str(error)}
    return {
        "ok": done.returncode == 0,
        "returncode": done.returncode,
        "stdout": _as_text(done.stdout),
        "stderr": _as_text(done.stderr),
    }


def _inspect_codesign(application):
    if application is None:
        return {
            "ok": False,
            "returncode": None,
            "stderr": "application path is unavailable",
            "team": None,
        }
    done = _run_darwin_check(["/usr/bin/codesign", "-dv", "--verbose=4", str(application)], timeout=30)
    stderr = done["stderr"]
    # Take the last TeamIdentifier line because Executable=<path> precedes metadata
    # and a path containing a newline could otherwise inject an earlier line.
    matches = re.findall(r"^TeamIdentifier=[ \t]*(.*?)[ \t]*$", stderr, re.M)
    raw_team = matches[-1] if done["ok"] and matches else None
    team = (
        raw_team
        if raw_team and raw_team.lower() != "not" and _TEAM_ID_RE.fullmatch(raw_team)
        else None
    )
    return {
        "ok": done["ok"],
        "returncode": done["returncode"],
        "stderr": stderr,
        "team": team,
    }


def _team(application):
    return _inspect_codesign(application)["team"]


def verify_maker(new, installed):
    """On macOS: verify the new application is validly signed by the installed developer and notarized."""
    if sys.platform != "darwin":
        return True, None, {}
    if new is None:
        return (
            False,
            "The downloaded application path is unavailable. Nothing was changed.",
            {"step": "codesign_verify", "returncode": None, "stderr": "application path is unavailable"},
        )
    paths = (new, installed)
    valid = _run_darwin_check(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(new)], timeout=60)
    if not valid["ok"]:
        stderr_excerpt = _excerpt(valid["stderr"], paths=paths)
        cause = _excerpt(valid["stderr"] or valid["stdout"], paths=paths) or f"exit {valid['returncode']}"
        return (
            False,
            f"The downloaded application failed macOS code-signature verification ({cause}). Nothing was changed.",
            {"step": "codesign_verify", "returncode": valid["returncode"], "stderr": stderr_excerpt},
        )
    ours = _inspect_codesign(installed)
    if not ours["team"]:
        stderr_excerpt = _excerpt(ours["stderr"], paths=paths)
        cause = "no TeamIdentifier" if ours["ok"] else (stderr_excerpt or f"exit {ours['returncode']}")
        return (
            False,
            f"Could not read the installed application's signing team ({cause}). Nothing was changed.",
            {"step": "installed_team", "returncode": ours["returncode"], "stderr": stderr_excerpt},
        )
    theirs = _inspect_codesign(new)
    if not theirs["team"]:
        stderr_excerpt = _excerpt(theirs["stderr"], paths=paths)
        cause = "no TeamIdentifier" if theirs["ok"] else (stderr_excerpt or f"exit {theirs['returncode']}")
        return (
            False,
            f"Could not read the downloaded application's signing team ({cause}). Nothing was changed.",
            {"step": "new_team", "returncode": theirs["returncode"], "stderr": stderr_excerpt},
        )
    if ours["team"] != theirs["team"]:
        return (
            False,
            "The downloaded application is signed by a different developer than the installed one. Nothing was changed.",
            {"step": "team_mismatch", "installed_team": ours["team"], "new_team": theirs["team"]},
        )
    requirement = f'=anchor apple generic and certificate leaf[subject.OU] = "{ours["team"]}"'
    matched = _run_darwin_check(
        ["/usr/bin/codesign", "--verify", "--deep", "--strict", "-R", requirement, str(new)],
        timeout=60,
    )
    if not matched["ok"]:
        stderr_excerpt = _excerpt(matched["stderr"], paths=paths)
        if matched["returncode"] == 3:
            return (
                False,
                "The downloaded application is signed by a different developer than the installed one. Nothing was changed.",
                {"step": "team_requirement", "returncode": 3, "stderr": stderr_excerpt},
            )
        cause = _excerpt(matched["stderr"] or matched["stdout"], paths=paths) or f"exit {matched['returncode']}"
        return (
            False,
            f"The downloaded application failed macOS developer requirement verification ({cause}). Nothing was changed.",
            {"step": "team_requirement", "returncode": matched["returncode"], "stderr": stderr_excerpt},
        )
    accepted = _run_darwin_check(["/usr/sbin/spctl", "--assess", "--type", "execute", str(new)], timeout=60)
    if accepted["ok"]:
        return True, None, {"team": theirs["team"], "notarization": "spctl"}
    spctl_stderr = _excerpt(accepted["stderr"], paths=paths)
    spctl_detail = _excerpt(accepted["stderr"] or accepted["stdout"], paths=paths)
    if accepted["returncode"] == 3:
        return (
            False,
            "The downloaded application was rejected by macOS Gatekeeper. Nothing was changed.",
            {"step": "notarization", "spctl_returncode": 3, "spctl_stderr": spctl_stderr},
        )
    if accepted["returncode"] is not None:
        cause = f"exit {accepted['returncode']}: {spctl_detail}" if spctl_detail else f"exit {accepted['returncode']}"
    else:
        cause = spctl_detail or "failed to run"
    return (
        False,
        f"macOS Gatekeeper could not verify the downloaded application ({cause}). Quit and reopen Amplifier Reach to retry. Nothing was changed.",
        {
            "step": "notarization",
            "spctl_returncode": accepted["returncode"],
            "spctl_stderr": spctl_stderr,
        },
    )


def same_maker(new, installed):
    """On macOS: the new application is validly signed by the developer of the installed one and notarized."""
    return verify_maker(new, installed)[0]


_DEFAULT_SAME_MAKER = same_maker


def copy_folder(source_folder, destination):
    if sys.platform == "darwin":
        subprocess.run(
            ["/usr/bin/ditto", str(source_folder), str(destination)],
            stdin=subprocess.DEVNULL,
            env=_plain_environment(),
            check=True,
        )
    else:
        shutil.copytree(source_folder, destination, symlinks=True)


def move_folder(source, target, seconds, between=None):
    """Give a folder another name, trying again while something still holds its files.

    Windows refuses to rename a folder while a file in it is open. A virus scanner and the search
    index open files that were just copied or moved, and a program's files stay held for a moment
    after it ends, so a refusal usually passes within seconds. `between` runs before each further
    try; the exchange uses it to end a connector that a connected browser started in the meantime.
    """
    until = time.monotonic() + seconds
    while True:
        try:
            source.rename(target)
            return
        except OSError:
            if time.monotonic() >= until:
                raise
            if between:
                between()
            time.sleep(0.5)


def put_back(aside, installed, seconds):
    """The version that ran must stand under its name again, whatever holds its folder.

    It is renamed back. If that stays refused it is copied back, which needs only to read it, and
    the folder set aside stays where it is. Returns how it was done.
    """
    try:
        move_folder(aside, installed, seconds)
        return "renamed"
    except OSError:
        shutil.rmtree(installed, ignore_errors=True)  # what an earlier try may have left under the name
        copy_folder(aside, installed)
        return "copied"


def _alive(pid):
    if not pid:
        return False
    if os.name == "nt":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))  # query limited information
        if not handle:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return code.value == 259  # still active
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A finished child that nobody collected still answers; its state says it has ended.
    try:
        return Path(f"/proc/{int(pid)}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return True


def _start(folder, state_dir, *, remote, port):
    """Start the helper of an installed folder the way a quiet start does."""
    if Path(folder).suffix == ".app":
        arguments = ["--quiet", *(["--remote"] if remote else []), "--state-dir", str(state_dir)]
        subprocess.run(["/usr/bin/open", "-g", str(folder), "--args", *arguments],
                       stdin=subprocess.DEVNULL, check=False, env=_plain_environment())
        return
    command = [str(program_in(folder)), "--state-dir", str(state_dir), "installation", "ensure",
               *(["--remote"] if remote else []), "--port", str(port)]
    subprocess.run(command, cwd=str(Path.home()), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, check=False, timeout=150, env=_plain_environment())


def _answers(folder, state_dir, version, seconds=90):
    """Whether the helper on this state answers as ``version`` within the time."""
    until = time.monotonic() + seconds
    command = [str(program_in(folder)), "--state-dir", str(state_dir), "--local", "call", "system.info"]
    while time.monotonic() < until:
        try:
            done = subprocess.run(command, capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
                                  cwd=str(Path.home()))
            if done.returncode == 0 and json.loads(done.stdout).get("version") == version:
                return True
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        time.sleep(1)
    return False


def running_from(folder):
    """The processes whose program lives in this folder, other than this one."""
    root = str(Path(folder).resolve())
    found = []
    try:
        if os.name == "nt":
            script = ("Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and "
                      "$_.ExecutablePath.StartsWith($env:AMPLIFIER_REACH_FOLDER + '\\', [StringComparison]::OrdinalIgnoreCase) } "
                      "| ForEach-Object { $_.ProcessId }")
            done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                                  capture_output=True, text=True, timeout=90, stdin=subprocess.DEVNULL,
                                  env={**os.environ, "AMPLIFIER_REACH_FOLDER": root})
            found = [int(word) for word in done.stdout.split() if word.isdigit()]
        elif sys.platform == "darwin":
            done = subprocess.run(["/bin/ps", "-axo", "pid=,comm="], capture_output=True, text=True, timeout=30)
            for line in done.stdout.splitlines():
                pid, _, program = line.strip().partition(" ")
                if pid.isdigit() and program.strip().startswith(root + "/"):
                    found.append(int(pid))
        else:
            for entry in Path("/proc").iterdir():
                if entry.name.isdigit():
                    try:
                        if os.readlink(entry / "exe").startswith(root + "/"):
                            found.append(int(entry.name))
                    except OSError:
                        continue
    except (OSError, subprocess.SubprocessError):
        pass
    return [pid for pid in found if pid != os.getpid()]


def stop_programs(folder, seconds=15):
    """End what still runs from a folder: the browser's connectors, the native helper, a helper that hangs.

    A folder cannot be set aside on Windows while a program runs from it, and what ran from the
    old version should not go on beside the new one. Connected browsers start their connector again.
    """
    pids = running_from(folder)
    for pid in pids:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
        else:
            try:
                os.kill(pid, 15)
            except OSError:
                pass
    until = time.monotonic() + seconds
    while time.monotonic() < until and any(_alive(pid) for pid in pids):
        time.sleep(0.25)
    for pid in pids:
        if os.name != "nt" and _alive(pid):
            try:
                os.kill(pid, 9)
            except OSError:
                pass
    return len(pids)


def _is_recognized_sibling_binary(resolved_target: Path, installed: Path) -> bool:
    """True only for an older versioned or rollback amplifier-reach binary beside installed."""
    install_root = installed.parent.resolve()
    if resolved_target.name != installed.name or not resolved_target.is_relative_to(install_root):
        return False
    try:
        rel = resolved_target.relative_to(install_root).parts
    except ValueError:
        return False
    # Recognized layouts:
    # 1) <install_root>/<version>/amplifier-reach/amplifier-reach (e.g. 0.6.2/amplifier-reach/amplifier-reach)
    if len(rel) == 3 and rel[1] == installed.name and rel[2] == installed.name and numbers(rel[0]) is not None:
        return True
    # 2) <install_root>/amplifier-reach.rollback-<version>/amplifier-reach
    if len(rel) == 2 and rel[0].startswith(installed.name + ".rollback-") and rel[1] == installed.name:
        return True
    return False


def _refresh_linux_bin_links(installed: Path, *, log=print):
    """Repoint existing user-bin symlinks that target a recognized older version/rollback sibling."""
    if not sys.platform.startswith("linux"):
        return []
    target = program_in(installed)
    if not target.is_file():
        return []
    candidates = []
    xdg_bin = os.environ.get("XDG_BIN_HOME")
    if xdg_bin:
        candidates.append(Path(xdg_bin).expanduser() / "amplifier-reach")
    candidates.append(Path.home() / ".local" / "bin" / "amplifier-reach")
    seen = set()
    refreshed = []
    for link in candidates:
        key = os.path.abspath(str(link))
        if key in seen:
            continue
        seen.add(key)
        try:
            if not link.is_symlink():
                continue
            raw = os.readlink(link)
            resolved_target = (link.parent / raw).resolve()
            if resolved_target == target.resolve():
                continue
            if not _is_recognized_sibling_binary(resolved_target, installed):
                continue
            tmp = link.with_name(f".{link.name}.new-{os.getpid()}")
            tmp.unlink(missing_ok=True)
            os.symlink(str(target), str(tmp))
            os.replace(str(tmp), str(link))
            refreshed.append(str(link))
            log(f"updated symlink {link} -> {target}")
        except OSError as error:
            log(f"could not refresh symlink {link}: {error}")
    return refreshed


def apply(*, installed, staged, state_dir, old_pids, from_version, to_version, remote, port, log=print, patience=90):
    """Exchange the installed folder for the staged one. Runs in the staged program, not in the old helper.

    Returns what happened as a dictionary and writes the same to the state's ``updates/result.json``,
    where the helper that runs afterwards finds it.
    """
    installed, staged, state_dir = Path(installed), Path(staged), Path(state_dir)
    result = {"from": from_version, "to": to_version, "at": time.time()}
    arriving = installed.with_name(installed.name + f".new-{to_version}")
    aside = installed.with_name(installed.name + f".rollback-{from_version}")

    def finish(status, **more):
        result.update(status=status, **more)
        folder = state_dir / "updates"
        folder.mkdir(parents=True, exist_ok=True)
        write_durable(folder / "result.json", json.dumps(result))
        log(f"update {from_version} -> {to_version}: {status} {more.get('reason', '')}".strip())
        return result

    until = time.monotonic() + patience
    while any(_alive(pid) for pid in old_pids) and time.monotonic() < until:
        time.sleep(0.25)
    if any(_alive(pid) for pid in old_pids):
        return finish("not_installed", reason="The running helper did not end, so nothing was changed.")
    stop_programs(installed)
    hold = max(20, patience)  # how long a folder that something still holds is waited for

    def moved(source, target, seconds, between=None):
        began = time.monotonic()
        move_folder(source, target, seconds, between)
        if time.monotonic() - began >= 1:  # worth knowing afterwards: how long something held it
            log(f"waited {time.monotonic() - began:.0f} s until {source.name} could be renamed")

    try:
        if arriving.exists():
            shutil.rmtree(arriving)
        copy_folder(staged, arriving)
        for older in installed.parent.glob(installed.name + ".rollback-*"):
            shutil.rmtree(older, ignore_errors=True)
        # A connected browser starts its connector again as soon as it ends; it is ended again between tries.
        moved(installed, aside, 20, between=lambda: stop_programs(installed, seconds=5))
        # The copy is new to a virus scanner and the search index. They let go of it within seconds.
        moved(arriving, installed, hold)
    except Exception as error:  # noqa: BLE001 - whatever stopped the exchange, the old folder must run again
        log(f"the new files could not be put in place: {error}")
        try:
            if not installed.exists() and aside.exists():
                log(f"the version before is back under its name: {put_back(aside, installed, hold)}")
        except Exception as second:  # noqa: BLE001 - nothing more can be done from here; say what is where
            return finish("failed", reason=f"The new files could not be put in place ({error}), and the version before "
                                           f"could not be put back ({second}). It is in {aside.name}, beside where the program was.")
        shutil.rmtree(arriving, ignore_errors=True)
        _start(installed, state_dir, remote=remote, port=port)
        return finish("not_installed", reason=f"The new files could not be put in place: {error}")
    _start(installed, state_dir, remote=remote, port=port)
    if _answers(installed, state_dir, to_version, seconds=patience):
        _refresh_linux_bin_links(installed, log=log)
        return finish("installed")
    # The new helper did not come up: back to the one that worked.
    stop_programs(installed)
    failed = installed.with_name(installed.name + f".failed-{to_version}")
    shutil.rmtree(failed, ignore_errors=True)
    try:
        move_folder(installed, failed, hold, between=lambda: stop_programs(installed, seconds=5))
        log(f"the version before is back under its name: {put_back(aside, installed, hold)}")
        shutil.rmtree(failed, ignore_errors=True)
    except Exception as error:  # noqa: BLE001 - said in the result; the next helper start reads it
        return finish("failed", reason=f"The new version did not start and the old one could not be put back: {error}")
    _start(installed, state_dir, remote=remote, port=port)
    return finish("rolled_back", reason="The new version did not start; the version before it runs again.",
                  runs=_answers(installed, state_dir, from_version, seconds=min(60, patience)))


class Updater:
    """One helper's view of updates: what it found, what the person chose, and the installing."""

    def __init__(self, engine):
        self.engine = engine
        self.folder = Path(engine.store.path) / "updates"
        self._lock = threading.Lock()
        self._state = "idle"
        self._quiet_since = time.monotonic()
        self._serving = None  # how this helper was started, when it serves: {"remote", "port", "shutdown"}
        self._reloaded = set()  # companions reloaded after the update that installed this version
        self._stop = threading.Event()
        self._now = threading.Event()  # the person said "now" while a fetched version waited for a quiet minute

    # What the person chose.
    def settings(self):
        saved = self.engine.store.get("updates.settings", {}) or {}
        chosen = {**DEFAULTS, **{key: saved[key] for key in DEFAULTS if key in saved}}
        low, high = INTERVAL_MINUTES
        chosen["interval_minutes"] = min(high, max(low, int(chosen["interval_minutes"])))
        chosen["automatic"] = bool(chosen["automatic"])
        return chosen

    def choose(self, automatic=None, interval_minutes=None):
        chosen = self.settings()
        if automatic is not None:
            if not isinstance(automatic, bool):
                raise AmplifierReachError("invalid_request", "automatic is true or false.")
            chosen["automatic"] = automatic
        if interval_minutes is not None:
            low, high = INTERVAL_MINUTES
            if isinstance(interval_minutes, bool) or not isinstance(interval_minutes, int) or not low <= interval_minutes <= high:
                raise AmplifierReachError(
                    "invalid_request", f"interval_minutes is a whole number from {low} to {high}: a day is the longest.")
            chosen["interval_minutes"] = interval_minutes
        self.engine.store.set("updates.settings", chosen)
        return self.status()

    # What is known.
    def _why_not(self):
        if not getattr(sys, "frozen", False):
            return "This is a source installation. Update it the way it was installed."
        if installed_folder() is None or package_name(__version__) is None:
            return "No release package exists for this system."
        if not os.access(installed_folder().parent, os.W_OK):
            return "This account cannot replace the installed folder. Update by hand, or install it in your own folder."
        return None

    def result(self):
        try:
            return json.loads((self.folder / "result.json").read_text())
        except (OSError, ValueError):
            return None

    def status(self):
        last = self.engine.store.get("updates.last", {}) or {}
        why_not = self._why_not()
        latest_version = last.get("latest")
        return {
            **self.settings(),
            "current": current(),
            "latest": latest_version,
            "available": newer(latest_version),
            "checked": last.get("checked"),
            "problem": last.get("problem"),  # not "error": a result with that name reads as a refusal
            "state": self._state,
            "can_install": why_not is None,
            "why_not": why_not,
            "install_problem": self.engine.store.get("updates.install_problem"),
            "last_result": self.result(),
            "source": source() if source() != RELEASES else None,
        }

    def due(self):
        """When the release address is next asked. A check that failed is tried again within five minutes."""
        last = self.engine.store.get("updates.last", {}) or {}
        wait = self.settings()["interval_minutes"] * 60
        return (last.get("checked") or 0) + (min(wait, 300) if last.get("problem") else wait)

    def _retry_due(self, version):
        """Wait a check interval after a failed install of this version. Manual installs do not wait."""
        now = time.time()
        wait = self.settings()["interval_minutes"] * 60
        failed = self.engine.store.get("updates.install_failed")
        outcome = self.result()
        stamps = []
        if isinstance(failed, dict) and failed.get("version") == version:
            stamps.append(failed.get("at"))
        if (isinstance(outcome, dict) and outcome.get("to") == version
                and outcome.get("status") in ("failed", "rolled_back", "not_installed")):
            stamps.append(outcome.get("at"))
        valid = [
            at for at in stamps
            if ((isinstance(at, int) and not isinstance(at, bool))
                or (isinstance(at, float) and math.isfinite(at)))
            and at <= now
        ]
        return not valid or now >= max(valid) + wait

    def check(self):
        """Ask the release address once and remember the answer."""
        self._state = "checking" if self._state == "idle" else self._state
        try:
            found = latest()
            self.engine.store.set("updates.last", {"checked": time.time(), "latest": found["version"], "problem": None})
            return found
        except AmplifierReachError as error:
            last = self.engine.store.get("updates.last", {}) or {}
            self.engine.store.set("updates.last", {**last, "checked": time.time(), "problem": str(error)})
            raise
        finally:
            if self._state == "checking":
                self._state = "idle"

    # Installing.
    def busy(self):
        """Whether an assistant has work or a background program running on this computer."""
        from amplifier_reach import jobs

        if self.engine._running:
            return True
        return any(job["status"] not in jobs.ENDED for job in jobs.retained(self.engine.store.path))

    def quiet_for(self):
        """For how many seconds no assistant has worked on this computer; 0 while something runs.

        Work that began and ended between two looks counts as well: the engine notes the moment of
        every call that looks at or changes something here.
        """
        now = time.monotonic()
        if self.busy():
            self._quiet_since = now
        return now - max(self._quiet_since, self.engine.worked)

    def stage(self, found):
        """Download this system's package of a release, check it and unpack it. Returns the unpacked folder."""
        version, name = found["version"], package_name(found["version"])
        expected = found["sums"].get(name)
        if not expected:
            raise AmplifierReachError("update_failed", f"Release {version} has no package for this system.")
        place = self.folder / version
        shutil.rmtree(place, ignore_errors=True)
        place.mkdir(parents=True, mode=0o700)
        archive = place / name
        got = fetch(f"{source()}/download/v{version}/{name}", PACKAGE_BYTES, to=archive)
        if got != expected:
            shutil.rmtree(place, ignore_errors=True)
            raise AmplifierReachError("update_failed", "The downloaded package does not match the release's checksum. Nothing was changed.")
        unpacked = unpack(archive, place / "unpacked")
        archive.unlink()
        installed = installed_folder()
        if same_maker is _DEFAULT_SAME_MAKER:
            ok, reason, details = verify_maker(unpacked, installed)
        else:
            ok = bool(same_maker(unpacked, installed))
            reason, details = None, None
        if not ok:
            shutil.rmtree(place, ignore_errors=True)
            message = reason or "The downloaded application is not signed by the developer of the installed one. Nothing was changed."
            if "Nothing was changed." not in message:
                message = f"{message} Nothing was changed."
            raise AmplifierReachError("update_failed", message, details=details or None)
        try:
            says = subprocess.run([str(program_in(unpacked)), "--version"], capture_output=True, text=True, timeout=120,
                                  stdin=subprocess.DEVNULL, env=_plain_environment()).stdout.strip().splitlines()[-1:]
        except (OSError, subprocess.SubprocessError):
            says = []
        if says != [version]:
            shutil.rmtree(place, ignore_errors=True)
            raise AmplifierReachError("update_failed", "The downloaded program does not run as the version it is published as. Nothing was changed.")
        return unpacked

    def install(self, *, force=False, automatic=False):
        """Install the newest release now. The helper ends in the course of it and the new one takes over.

        What can be refused is refused at once. The download, the checks and the exchange then run
        beside the helper's other work; ``status`` says how far they are and what stopped them.
        An install that the helper starts by itself (``automatic``) waits again for a quiet minute
        once the package is fetched; asking for an install in that time is the person's "now".
        """
        why_not = self._why_not()
        if why_not:
            raise AmplifierReachError("update_unavailable", why_not)
        if self._serving is None:
            raise AmplifierReachError("update_unavailable", "Only a running helper installs an update.")
        if not force and self.busy():
            raise AmplifierReachError("update_busy", "An assistant is working on this computer. The update installs when it has finished; Interrupt ends its work now.")
        with self._lock:
            version = (self.engine.store.get("updates.last", {}) or {}).get("latest")
            if automatic and (
                not self.settings()["automatic"]
                or not newer(version)
                or not self._retry_due(version)
            ):
                return {"status": "deferred", "version": version}
            if self._state == "waiting":
                self._now.set()
                return {"status": "installing", "version": version}
            if self._state in {"downloading", "installing"}:
                raise AmplifierReachError("update_in_progress", "An update is already being installed.")
            self._state = "downloading"
            self._now.clear()
            self.engine.store.set("updates.install_failed", None)
            self.engine.store.set("updates.install_problem", None)
        threading.Thread(target=self._install, args=(automatic,), daemon=True).start()
        return {"status": "installing", "version": version}

    def _install(self, automatic=False):
        version = (self.engine.store.get("updates.last", {}) or {}).get("latest")
        failed_error = None
        try:
            found = self.check()
            version = found["version"]
            if not newer(found["version"]):
                return
            unpacked = self.stage(found)
            if automatic:
                # An assistant that began to work while the package was fetched is not cut off.
                self._state = "waiting"
                while self.quiet_for() < QUIET_SECONDS and not self._now.wait(2):
                    if self._stop.is_set() or not self.settings()["automatic"]:
                        return
            self._state = "installing"
            pids = [os.getpid()]
            if sys.platform == "darwin" and os.getppid() > 1:
                pids.append(os.getppid())  # the application that keeps this helper and sits in the menu bar
            command = [str(program_in(unpacked)), "update-apply", "--state-dir", str(self.engine.store.path),
                       "--installed", str(installed_folder()), "--staged", str(unpacked),
                       "--from-version", current(), "--to-version", found["version"],
                       "--port", str(self._serving["port"]), *(["--remote"] if self._serving["remote"] else []),
                       *sum((["--old-pid", str(pid)] for pid in pids), [])]
            self.folder.mkdir(parents=True, exist_ok=True)
            log = open(self.folder / "update.log", "ab")
            options = {"stdin": subprocess.DEVNULL, "stdout": log, "stderr": log, "cwd": str(Path.home()),
                       "env": _plain_environment()}
            if os.name == "nt":
                options["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # detached, own group, no window
            else:
                options["start_new_session"] = True
            subprocess.Popen(command, **options)  # noqa: S603 - the program just checked against its release
            self._leave(pids)
        except Exception as error:  # noqa: BLE001 - said in the status; the installed version keeps running
            failed_error = error
        finally:
            with self._lock:
                if failed_error is not None:
                    self.engine.store.set("updates.install_failed", {"version": version, "at": time.time()})
                    self.engine.store.set("updates.install_problem", str(failed_error)[:500])
                    self._state = "idle"
                elif self._state in {"downloading", "waiting"}:
                    self._state = "idle"  # nothing newer after all, or no longer wanted by itself

    def _leave(self, pids):
        """End this helper so that the exchange can happen."""
        time.sleep(1)
        if len(pids) > 1:
            try:
                os.kill(pids[1], 15)  # the Mac application ends its helper with it
            except OSError:
                pass
        self._serving["shutdown"]()

    # After an update: the companions in connected profiles take the new files too.
    async def refresh_companions(self):
        from amplifier_reach.browser_host import asset_stamp
        from amplifier_reach.setup import setup_extension

        setup_extension(self.engine.store.path)
        want, broker = asset_stamp(), self.engine.browsers().extension
        reloaded = []
        for row in broker.profiles():
            if row.get("connected") and (row.get("build") or {}).get("sha256") not in (None, want):
                try:
                    await broker.command("extension_reload", row["target"])
                except Exception:  # noqa: BLE001, S110 - the reload itself ends the connection it was sent on
                    pass
                reloaded.append(row["profile_id"])
        return reloaded

    def _settle(self):
        """As the version that an update installed: clear the download and bring the companions along.

        The program that did the exchange writes its result once this helper has answered, so the
        result appears a moment after this helper starts. It is looked for at every round until the
        update is three minutes old; a browser that opens in that time still gets its companion reloaded.
        """
        import asyncio

        outcome = self.result()
        if (not outcome or outcome.get("settled") or outcome.get("status") != "installed"
                or outcome.get("to") != __version__):
            return
        age = time.time() - outcome.get("at", 0)
        if age > 10 and self.folder.is_dir():  # the program that did the exchange has ended by now
            for item in self.folder.iterdir():
                if item.is_dir():
                    shutil.rmtree(item, ignore_errors=True)
        try:
            self._reloaded.update(asyncio.run(self.refresh_companions()))
        except Exception:  # noqa: BLE001, S110 - a browser that is not running has nothing to reload
            pass
        if age > 180:
            write_durable(self.folder / "result.json",
                          json.dumps({**outcome, "settled": True, "companions_reloaded": len(self._reloaded)}))

    def serve(self, *, remote, port, shutdown):
        """Start looking for updates on the helper's schedule. ``shutdown`` ends the helper's serving."""
        self._serving = {"remote": bool(remote), "port": int(port), "shutdown": shutdown}
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self._stop.set()

    def _run(self):
        self._stop.wait(20)  # let the helper finish starting
        while not self._stop.is_set():
            self.look()
            self._stop.wait(30)

    def look(self):
        """One round of the helper's own schedule: tidy after an update, ask when due, install when quiet."""
        try:
            self._settle()
        except Exception:  # noqa: BLE001, S110 - tidying after an update must not stop the checks
            pass
        if time.time() >= self.due():
            try:
                self.check()
            except Exception:  # noqa: BLE001, S110 - said in the status; the next check tries again
                pass
        try:
            quiet = self.quiet_for()
            status = self.status()
            if (status["available"] and status["automatic"] and status["can_install"] and self._state == "idle"
                    and quiet >= QUIET_SECONDS and self._retry_due(status["latest"])):
                self.install(automatic=True)
        except Exception:  # noqa: BLE001, S110 - the next round tries again
            pass
