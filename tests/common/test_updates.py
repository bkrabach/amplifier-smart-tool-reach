"""Finding a newer release and installing it, against a local stand-in for the release address."""

import hashlib
import http.server
import io
import json
import os
import subprocess
import sys
import tarfile
import threading
import time
from contextlib import contextmanager

import pytest
from amplifier_reach import __version__, updates
from amplifier_reach.client import AmplifierReach
from amplifier_reach.errors import AmplifierReachError
from test_caller_setup import endpoint

NEXT = ".".join(str(n) for n in (*updates.numbers(__version__)[:2], updates.numbers(__version__)[2] + 1))


def sums(files, version=NEXT):
    """A release's checksum list: its files, and the wheel whose name carries the version."""
    lines = [f"{hashlib.sha256(data).hexdigest()}  {name}" for name, data in files.items()]
    lines.append(f"{'0' * 64}  amplifier_smart_tool_reach-{version}-py3-none-any.whl")
    return "\n".join(lines) + "\n"


@contextmanager
def releases(monkeypatch, files, version=NEXT, listed=None):
    """Serve a release the way the project's download address does: latest/download and download/vX."""
    served = {f"/latest/download/{updates.SUMS}": (listed or sums(files, version)).encode()}
    served.update({f"/download/v{version}/{name}": data for name, data in files.items()})
    asked = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append((self.path, self.headers.get("Authorization"), self.headers.get("User-Agent")))
            body = served.get(self.path)
            self.send_response(200 if body is not None else 404)
            self.end_headers()
            self.wfile.write(body or b"")

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("AMPLIFIER_REACH_RELEASES", f"http://127.0.0.1:{server.server_port}")
    try:
        yield asked
    finally:
        server.shutdown()
        server.server_close()


def test_a_release_is_read_from_its_public_checksum_list():
    listed = sums({"amplifier-reach-linux-x86_64.tar.gz": b"x"}, "1.4.2") + "not a checksum line\n"
    found = updates.read_sums(listed)
    assert found["version"] == "1.4.2" and len(found["sums"]["amplifier-reach-linux-x86_64.tar.gz"]) == 64
    with pytest.raises(AmplifierReachError, match="does not name a version"):
        updates.read_sums("abc  file.zip\n")
    assert updates.newer("1.4.2", "1.4.1") and updates.newer("1.10.0", "1.9.9")
    assert not updates.newer("1.4.1", "1.4.1") and not updates.newer("1.4.0", "1.4.1")
    # Only a plain release number is ever taken for an update.
    assert not updates.newer("1.5.0rc1", "1.4.1") and not updates.newer("latest", "1.4.1")
    assert updates.package_name("1.4.2", "Linux", "aarch64") == "amplifier-reach-linux-aarch64.tar.gz"
    assert updates.package_name("1.4.2", "Windows", "AMD64") == "amplifier-reach-windows-x86_64.zip"
    assert updates.package_name("1.4.2", "Darwin", "arm64") == "amplifier-reach-1.4.2-macos-arm64.zip"
    assert updates.package_name("1.4.2", "Linux", "riscv64") is None


def test_the_helper_checks_without_an_account_and_says_what_it_found(tmp_path, monkeypatch):
    with endpoint(tmp_path) as (engine, link, client):
        first = client.call("update.status")
        assert first["current"] == __version__ and first["latest"] is None and first["checked"] is None
        assert (first["automatic"], first["interval_minutes"]) == (True, 60)
        # A source installation says why it cannot replace itself.
        assert first["can_install"] is False and "source installation" in first["why_not"]
        with releases(monkeypatch, {}) as asked:
            status = client.call("update.check")
            assert status["latest"] == NEXT and status["available"] is True and status["problem"] is None
            assert time.time() - status["checked"] < 30 and status["source"].startswith("http://127.0.0.1")
            # One request for one small file, with no credential and nothing about the person.
            assert [path for path, _, _ in asked] == [f"/latest/download/{updates.SUMS}"]
            assert asked[0][1] is None and asked[0][2] == "amplifier-reach/" + __version__
        # The address no longer answers: the status keeps what was found and says what went wrong, with the cause.
        status = client.call("update.check")
        assert status["latest"] == NEXT and "did not answer (" in status["problem"]
        assert "refused" in status["problem"].lower() or "connect" in status["problem"].lower()
        # A failed check is tried again within five minutes, whatever the chosen interval; a good one waits it out.
        assert engine.updates().due() - time.time() <= 300
        with pytest.raises(AmplifierReachError) as refused:
            client.call("update.install")
        assert refused.value.code == "update_unavailable"
        # A release that is not newer is not an update.
        with releases(monkeypatch, {}, version=__version__):
            assert client.call("update.check")["available"] is False
            assert 3500 <= engine.updates().due() - time.time() <= 3600


def test_the_release_address_is_judged_by_certificates_a_packaged_program_has(monkeypatch):
    import ssl
    import sys

    # The system's own trust is used where Python can reach it.
    assert isinstance(updates.trust(), ssl.SSLContext) and updates.trust().verify_mode == ssl.CERT_REQUIRED
    # Without it, the list the package carries is loaded: a packaged Python on macOS has none of its own.
    monkeypatch.setitem(sys.modules, "truststore", None)
    carried = updates.trust()
    assert carried.verify_mode == ssl.CERT_REQUIRED and carried.check_hostname
    assert carried.cert_store_stats()["x509_ca"] > 50


def test_the_person_chooses_how_often_and_whether_by_itself(tmp_path):
    with endpoint(tmp_path) as (engine, link, client):
        chosen = client.call("update.settings", {"automatic": False, "interval_minutes": 15})
        assert (chosen["automatic"], chosen["interval_minutes"]) == (False, 15)
        assert client.call("update.settings", {"interval_minutes": 1440})["interval_minutes"] == 1440
        assert client.call("update.status")["automatic"] is False  # kept
        for wrong in ({"interval_minutes": 14}, {"interval_minutes": 1441}, {"interval_minutes": "60"},
                      {"interval_minutes": True}, {"automatic": "yes"}):
            with pytest.raises(AmplifierReachError) as refused:
                client.call("update.settings", wrong)
            assert refused.value.code == "invalid_request"
        narrow = AmplifierReach(client.url, token=client.enroll("narrow", access_mode="browser-only")["token"],
                                state_dir=tmp_path)
        for method in ("update.status", "update.check", "update.settings", "update.install"):
            with pytest.raises(AmplifierReachError) as denied:
                narrow.call(method)
            assert denied.value.code == "access_denied"


def found_a_release(engine, monkeypatch):
    """A helper that has found a newer release and is able to install it."""
    updater = engine.updates()
    monkeypatch.setattr(updater, "_why_not", lambda: None)
    engine.store.set("updates.last", {"checked": time.time(), "latest": NEXT, "problem": None})
    updater._serving = {"remote": False, "port": 7331, "shutdown": lambda: None}
    long_ago = time.monotonic() - 600
    updater._quiet_since, engine.worked = long_ago, long_ago
    return updater


def state_becomes(updater, state, seconds=10):
    until = time.monotonic() + seconds
    while updater._state != state and time.monotonic() < until:
        time.sleep(0.05)
    return updater._state == state


def test_work_between_two_looks_still_counts_for_the_quiet_minute(tmp_path, monkeypatch):
    with endpoint(tmp_path) as (engine, link, client):
        updater = found_a_release(engine, monkeypatch)
        started = []
        monkeypatch.setattr(updater, "install", lambda **how: started.append(how))
        # Asking the helper about itself is not work: the panel and a watching caller do it all the time.
        for method in ("system.info", "control.status", "update.status", "links.list"):
            client.call(method)
        assert updater.quiet_for() > 500
        # A short piece of work begins and ends between two looks: nothing runs when the helper looks next.
        client.call("files.list", {"path": str(tmp_path)})
        assert not updater.busy() and updater.quiet_for() < 30
        updater.look()
        assert started == []
        # A minute after that work the update starts by itself.
        engine.worked = time.monotonic() - updates.QUIET_SECONDS - 1
        updater.look()
        assert started == [{"automatic": True}]


def handing_over(updater, engine, tmp_path, monkeypatch, *, work_begins):
    """Stand-ins for the download and for the start of the program that exchanges the folders."""
    import types

    started = threading.Event()

    def fetched(found):
        if work_begins:
            engine.worked = time.monotonic()  # an assistant begins to work while the package arrives
        return tmp_path / "unpacked"

    monkeypatch.setattr(updater, "check", lambda: {"version": NEXT, "sums": {}})
    monkeypatch.setattr(updater, "stage", fetched)
    monkeypatch.setattr(updater, "_leave", lambda pids: None)
    monkeypatch.setattr(updates, "program_in", lambda folder: folder / "amplifier-reach")
    monkeypatch.setattr(updates, "installed_folder", lambda: tmp_path / "apps/amplifier-reach")
    monkeypatch.setattr(updates, "subprocess", types.SimpleNamespace(
        DEVNULL=subprocess.DEVNULL, Popen=lambda *a, **k: started.set()))
    return started


def test_work_that_begins_during_the_download_is_not_cut_off(tmp_path, monkeypatch):
    with endpoint(tmp_path) as (engine, link, client):
        updater = found_a_release(engine, monkeypatch)
        started = handing_over(updater, engine, tmp_path, monkeypatch, work_begins=True)
        assert updater.install(automatic=True)["status"] == "installing"
        # The package is fetched and checked, and waits; the helper stays and says so.
        assert state_becomes(updater, "waiting") and not started.wait(3)
        assert client.call("update.status")["state"] == "waiting"
        # Once a minute has passed since that work, the exchange starts.
        engine.worked = time.monotonic() - updates.QUIET_SECONDS - 1
        assert started.wait(10) and updater._state == "installing"


def test_the_person_can_say_now_while_a_fetched_version_waits(tmp_path, monkeypatch):
    with endpoint(tmp_path) as (engine, link, client):
        updater = found_a_release(engine, monkeypatch)
        started = handing_over(updater, engine, tmp_path, monkeypatch, work_begins=True)
        updater.install(automatic=True)
        assert state_becomes(updater, "waiting")
        assert client.call("update.install") == {"status": "installing", "version": NEXT}
        assert started.wait(10) and updater._state == "installing"
        # An install that the person asks for does not wait for a quiet minute at all.
        updater._state = "idle"
        started.clear()
        assert client.call("update.install")["status"] == "installing" and started.wait(10)


def test_an_install_that_finds_nothing_newer_leaves_the_helper_ready_for_the_next(tmp_path, monkeypatch):
    with endpoint(tmp_path) as (engine, link, client):
        updater = found_a_release(engine, monkeypatch)
        monkeypatch.setattr(updater, "check", lambda: {"version": __version__, "sums": {}})
        assert updater.install()["status"] == "installing"
        assert state_becomes(updater, "idle")
        # Switched off while a fetched version waits: it is not installed, and the helper is ready again.
        started = handing_over(updater, engine, tmp_path, monkeypatch, work_begins=True)
        updater.install(automatic=True)
        assert state_becomes(updater, "waiting")
        client.call("update.settings", {"automatic": False})
        assert state_becomes(updater, "idle") and not started.is_set()


@pytest.mark.parametrize("failure_at", ["check", "stage"])
@pytest.mark.parametrize("interval_minutes", [15, 120])
def test_a_failed_install_waits_a_check_interval_before_trying_itself_again(
    tmp_path, monkeypatch, failure_at, interval_minutes
):
    with endpoint(tmp_path) as (engine, _link, _client):
        updater = found_a_release(engine, monkeypatch)
        updater.choose(interval_minutes=interval_minutes)
        now = [time.time()]
        monkeypatch.setattr(updates.time, "time", lambda: now[0])
        attempts = []
        install = updater._install

        def fail(*_args):
            raise AmplifierReachError("update_failed", "The release could not be checked or downloaded.")

        def installing(automatic=False):
            attempts.append(now[0])
            install(automatic)

        monkeypatch.setattr(updater, "_install", installing)
        if failure_at == "check":
            monkeypatch.setattr(updates, "latest", fail)
        else:
            monkeypatch.setattr(updater, "stage", fail)
            monkeypatch.setattr(updates, "latest", lambda: {"version": NEXT, "sums": {}})
        updater.look()
        assert state_becomes(updater, "idle")
        failed = engine.store.get("updates.install_failed")
        assert failed == {"version": NEXT, "at": now[0]}
        assert len(attempts) == 1
        assert updater.status()["install_problem"] == "The release could not be checked or downloaded."

        now[0] += 30
        updater.look()
        assert len(attempts) == 1
        now[0] = failed["at"] + interval_minutes * 60 - 1
        updater.look()
        assert len(attempts) == 1
        now[0] += 1
        updater.look()
        assert state_becomes(updater, "idle")
        assert len(attempts) == 2
        assert engine.store.get("updates.install_failed") == {"version": NEXT, "at": now[0]}


def test_checks_and_a_restart_keep_backoff_but_a_new_release_does_not_wait(tmp_path, monkeypatch):
    with endpoint(tmp_path) as (engine, _link, _client):
        updater = found_a_release(engine, monkeypatch)
        now = [time.time()]
        monkeypatch.setattr(updates.time, "time", lambda: now[0])
        published = [NEXT]
        monkeypatch.setattr(updates, "latest", lambda: {"version": published[0], "sums": {}})

        def fail(_found):
            raise AmplifierReachError("update_failed", "The package did not pass verification.")

        monkeypatch.setattr(updater, "stage", fail)
        updater.look()
        assert state_becomes(updater, "idle")
        failed = engine.store.get("updates.install_failed")
        now[0] += 30
        updater.check()  # A successful manual check does not forgive an install failure.
        assert engine.store.get("updates.install_failed") == failed
        # A fresh helper uses the saved failure, not an in-memory timer.
        restarted = updates.Updater(engine)
        monkeypatch.setattr(restarted, "_why_not", lambda: None)
        monkeypatch.setattr(restarted, "quiet_for", lambda: updates.QUIET_SECONDS)
        attempts = []
        monkeypatch.setattr(restarted, "install", lambda **how: attempts.append(how))
        restarted.look()
        assert attempts == []
        major, minor, patch = updates.numbers(NEXT)
        published[0] = f"{major}.{minor}.{patch + 1}"
        restarted.check()
        restarted.look()
        assert attempts == [{"automatic": True}]
        assert engine.store.get("updates.install_failed") == failed


def test_the_failure_belongs_to_the_version_actually_downloaded(tmp_path, monkeypatch):
    with endpoint(tmp_path) as (engine, _link, _client):
        updater = found_a_release(engine, monkeypatch)
        major, minor, patch = updates.numbers(NEXT)
        arriving = f"{major}.{minor}.{patch + 1}"
        monkeypatch.setattr(updates, "latest", lambda: {"version": arriving, "sums": {}})

        def fail(_found):
            raise AmplifierReachError("update_failed", "The checksum did not match.")

        monkeypatch.setattr(updater, "stage", fail)
        updater.look()
        assert state_becomes(updater, "idle")
        assert engine.store.get("updates.install_failed")["version"] == arriving
        attempts = []
        monkeypatch.setattr(updater, "install", lambda **how: attempts.append(how))
        updater.look()
        assert attempts == []


@pytest.mark.parametrize("previous_result", [None, "failed", "rolled_back", "not_installed"])
def test_a_manual_install_ignores_backoff_and_clears_the_previous_problem(tmp_path, monkeypatch, previous_result):
    with endpoint(tmp_path) as (engine, _link, client):
        updater = found_a_release(engine, monkeypatch)
        now = time.time()
        engine.store.set("updates.install_failed", {"version": NEXT, "at": now})
        engine.store.set("updates.install_problem", "An earlier install failed.")
        if previous_result:
            updater.folder.mkdir()
            (updater.folder / "result.json").write_text(json.dumps({"status": previous_result, "to": NEXT, "at": now}))
        assert not updater._retry_due(NEXT)
        started = handing_over(updater, engine, tmp_path, monkeypatch, work_begins=False)
        stage = updater.stage

        def fetched(found):
            assert engine.store.get("updates.install_failed") is None
            assert updater.status()["install_problem"] is None
            return stage(found)

        monkeypatch.setattr(updater, "stage", fetched)
        assert client.call("update.install") == {"status": "installing", "version": NEXT}
        assert started.wait(10) and updater._state == "installing"


def test_a_failed_manual_retry_restarts_the_automatic_wait(tmp_path, monkeypatch):
    with endpoint(tmp_path) as (engine, _link, client):
        updater = found_a_release(engine, monkeypatch)
        now = [time.time()]
        monkeypatch.setattr(updates.time, "time", lambda: now[0])
        updater.folder.mkdir()
        (updater.folder / "result.json").write_text(json.dumps({"status": "rolled_back", "to": NEXT, "at": now[0] - 300}))
        monkeypatch.setattr(updates, "latest", lambda: {"version": NEXT, "sums": {}})
        attempts = []

        def fail(_found):
            assert engine.store.get("updates.install_failed") is None
            assert updater.status()["install_problem"] is None
            attempts.append(now[0])
            raise AmplifierReachError("update_failed", "Still unable to install.")

        monkeypatch.setattr(updater, "stage", fail)
        assert client.call("update.install")["status"] == "installing"
        assert state_becomes(updater, "idle")
        failed_at = now[0]
        assert engine.store.get("updates.install_failed") == {"version": NEXT, "at": failed_at}
        now[0] = failed_at + 30
        updater.look()
        assert len(attempts) == 1
        # Expiry of the older rollback is not enough; the latest attempt failed more recently.
        now[0] = failed_at - 300 + updater.settings()["interval_minutes"] * 60
        updater.look()
        assert len(attempts) == 1
        now[0] = failed_at + updater.settings()["interval_minutes"] * 60
        updater.look()
        assert state_becomes(updater, "idle")
        assert len(attempts) == 2


@pytest.mark.parametrize("outcome", ["failed", "rolled_back", "not_installed"])
def test_an_unsuccessful_exchange_waits_before_automatic_retry(tmp_path, monkeypatch, outcome):
    with endpoint(tmp_path) as (engine, _link, _client):
        updater = found_a_release(engine, monkeypatch)
        updater.choose(interval_minutes=15)
        now = [time.time()]
        monkeypatch.setattr(updates.time, "time", lambda: now[0])
        updater.folder.mkdir()
        result = {"status": outcome, "to": NEXT, "at": now[0]}
        (updater.folder / "result.json").write_text(json.dumps(result))
        attempts = []
        monkeypatch.setattr(updater, "install", lambda **how: attempts.append(how))
        monkeypatch.setattr(updates, "latest", lambda: {"version": NEXT, "sums": {}})
        now[0] += 30
        updater.look()
        assert attempts == []
        updater.check()
        updater.look()
        assert attempts == []  # Checking again does not reset the exchange's retry time.
        now[0] = result["at"] + 15 * 60 - 1
        updater.look()
        assert attempts == []
        now[0] += 1
        updater.look()
        assert attempts == [{"automatic": True}]


@pytest.mark.parametrize(
    ("outcome", "target"),
    [("installed", NEXT), ("failed", __version__), ("rolled_back", __version__), ("not_installed", __version__)],
)
def test_an_exchange_result_does_not_delay_an_unrelated_release(tmp_path, monkeypatch, outcome, target):
    with endpoint(tmp_path) as (engine, _link, _client):
        updater = found_a_release(engine, monkeypatch)
        updater.folder.mkdir()
        (updater.folder / "result.json").write_text(json.dumps({"status": outcome, "to": target, "at": time.time()}))
        attempts = []
        monkeypatch.setattr(updater, "install", lambda **how: attempts.append(how))
        updater.look()
        assert attempts == [{"automatic": True}]


@pytest.mark.parametrize(
    "bad_record",
    [
        ["not", "a", "dict"],
        "corrupt",
        {"version": NEXT, "at": "not-a-number"},
        {"version": NEXT, "at": True},
        {"version": NEXT, "at": float("nan")},
        {"version": NEXT, "at": float("inf")},
        {"version": NEXT, "at": 10**400},
    ],
)
def test_malformed_install_failure_record_does_not_block_automatic_updates(tmp_path, monkeypatch, bad_record):
    with endpoint(tmp_path) as (engine, _link, _client):
        updater = found_a_release(engine, monkeypatch)
        engine.store.set("updates.install_failed", bad_record)
        updater.folder.mkdir()
        (updater.folder / "result.json").write_text(json.dumps({"status": [], "to": NEXT, "at": 10**400}))
        attempts = []
        monkeypatch.setattr(updater, "install", lambda **how: attempts.append(how))
        updater.look()
        assert attempts == [{"automatic": True}]


def test_future_failure_timestamp_ignored_while_valid_record_still_delays(tmp_path, monkeypatch):
    with endpoint(tmp_path) as (engine, _link, _client):
        updater = found_a_release(engine, monkeypatch)
        updater.choose(interval_minutes=15)
        now = [time.time()]
        monkeypatch.setattr(updates.time, "time", lambda: now[0])
        # Future store timestamp alone must not wedge automatic installs forever.
        engine.store.set("updates.install_failed", {"version": NEXT, "at": now[0] + 3600})
        assert updater._retry_due(NEXT) is True
        # A malformed/future store record must not mask a valid failure in result.json.
        updater.folder.mkdir()
        (updater.folder / "result.json").write_text(json.dumps({"status": "rolled_back", "to": NEXT, "at": now[0] - 30}))
        assert updater._retry_due(NEXT) is False
        engine.store.set("updates.install_failed", ["corrupt"])
        assert updater._retry_due(NEXT) is False


def test_automatic_install_rechecks_backoff_under_lock_after_concurrent_manual_failure(tmp_path, monkeypatch):
    with endpoint(tmp_path) as (engine, _link, _client):
        updater = found_a_release(engine, monkeypatch)
        updater.choose(interval_minutes=60)
        now = [time.time()]
        monkeypatch.setattr(updates.time, "time", lambda: now[0])
        # Simulate a manual install failing and recording a fresh backoff stamp just before automatic install acquires _lock.
        engine.store.set("updates.install_failed", {"version": NEXT, "at": now[0]})
        engine.store.set("updates.install_problem", "signature failed")
        started = []
        monkeypatch.setattr(updater, "_install", lambda automatic=False: started.append(automatic))
        outcome = updater.install(automatic=True)
        assert outcome["status"] == "deferred"
        assert started == []
        # Fresh failure record and problem must remain intact.
        assert engine.store.get("updates.install_failed")["version"] == NEXT
        assert engine.store.get("updates.install_problem") == "signature failed"


PROGRAM = """#!/bin/sh
# Stands in for the packaged program: it knows its version and whether it is able to start.
here=$(dirname "$0")
case "$*" in
  --version) cat "$here/VERSION" ;;
  *"installation ensure"*) [ -e "$here/BROKEN" ] || echo started >> "$here/../starts-$(cat "$here/VERSION")" ;;
  *"installation inspect"*) echo '{}' ;;
  *"system.info"*) [ -e "$here/BROKEN" ] && exit 1; printf '{"version": "%s"}' "$(cat "$here/VERSION")" ;;
esac
"""


def package(folder, version, broken=False):
    folder.mkdir(parents=True)
    (folder / "VERSION").write_text(version)
    (folder / "amplifier-reach").write_text(PROGRAM)
    (folder / "amplifier-reach").chmod(0o755)
    if broken:
        (folder / "BROKEN").write_text("")
    return folder


@pytest.mark.skipif(os.name == "nt", reason="The stand-in program is a shell script")
def test_the_new_folder_takes_the_place_of_the_installed_one_and_the_old_one_is_kept(tmp_path):
    installed = package(tmp_path / "apps/amplifier-reach", "1.0.0")
    (installed.parent / "amplifier-reach.rollback-0.9.0").mkdir()  # the way back of the update before
    staged = package(tmp_path / "state/updates/1.1.0/unpacked/amplifier-reach", "1.1.0")
    ended = subprocess.Popen([sys.executable, "-c", "pass"])
    ended.wait()
    outcome = updates.apply(installed=installed, staged=staged, state_dir=tmp_path / "state", old_pids=[ended.pid],
                            from_version="1.0.0", to_version="1.1.0", remote=True, port=7331, log=lambda *a: None,
                            patience=20)
    assert outcome["status"] == "installed"
    assert (installed / "VERSION").read_text() == "1.1.0"
    assert (installed.parent / "starts-1.1.0").read_text() == "started\n"
    # One way back is kept: the version that just ran.
    kept = sorted(p.name for p in installed.parent.iterdir() if "rollback" in p.name)
    assert kept == ["amplifier-reach.rollback-1.0.0"]
    assert (installed.parent / kept[0] / "VERSION").read_text() == "1.0.0"
    assert json.loads((tmp_path / "state/updates/result.json").read_text())["status"] == "installed"
    assert staged.exists()  # the exchange runs from there, so it is left for the new helper to clear


@pytest.mark.skipif(os.name == "nt", reason="The stand-in program is a shell script")
def test_a_new_version_that_does_not_start_is_taken_back_out(tmp_path):
    installed = package(tmp_path / "apps/amplifier-reach", "1.0.0")
    staged = package(tmp_path / "state/updates/1.1.0/unpacked/amplifier-reach", "1.1.0", broken=True)
    outcome = updates.apply(installed=installed, staged=staged, state_dir=tmp_path / "state", old_pids=[],
                            from_version="1.0.0", to_version="1.1.0", remote=False, port=7331, log=lambda *a: None,
                            patience=4)
    assert outcome["status"] == "rolled_back" and outcome["runs"] is True
    assert (installed / "VERSION").read_text() == "1.0.0"
    assert (installed.parent / "starts-1.0.0").read_text() == "started\n"  # the old version was started again
    assert sorted(p.name for p in installed.parent.iterdir() if p.is_dir()) == ["amplifier-reach"]


def held(monkeypatch, refuse):
    """Folders that Windows will not rename for a while: `refuse(name)` says how often a folder of that name is refused."""
    from pathlib import Path

    real, refused = Path.rename, {}

    def rename(self, target):
        refused[self.name] = refused.get(self.name, 0) + 1
        if refused[self.name] <= refuse(self.name):
            raise PermissionError(5, "Access is denied", str(self))
        return real(self, target)

    monkeypatch.setattr(Path, "rename", rename)
    return refused


@pytest.mark.skipif(os.name == "nt", reason="The stand-in program is a shell script")
def test_a_folder_that_something_still_holds_is_waited_for(tmp_path, monkeypatch):
    installed = package(tmp_path / "apps/amplifier-reach", "1.0.0")
    staged = package(tmp_path / "state/updates/1.1.0/unpacked/amplifier-reach", "1.1.0")
    # As on Windows right after the copy: a scanner has the new files open, and a connector has the old ones.
    refused, said = held(monkeypatch, lambda name: 3 if name.endswith(".new-1.1.0") else 2 if name == "amplifier-reach" else 0), []
    outcome = updates.apply(installed=installed, staged=staged, state_dir=tmp_path / "state", old_pids=[],
                            from_version="1.0.0", to_version="1.1.0", remote=False, port=7331, log=said.append, patience=20)
    assert outcome["status"] == "installed" and (installed / "VERSION").read_text() == "1.1.0"
    assert refused == {"amplifier-reach": 3, "amplifier-reach.new-1.1.0": 4}
    # The log says how long each folder was held, for whoever looks into a slow update afterwards.
    assert [line.split(" s until ")[1] for line in said if line.startswith("waited ")] == [
        "amplifier-reach could be renamed", "amplifier-reach.new-1.1.0 could be renamed"]
    assert (installed.parent / "amplifier-reach.rollback-1.0.0" / "VERSION").read_text() == "1.0.0"


@pytest.mark.skipif(os.name == "nt", reason="The stand-in program is a shell script")
def test_when_the_new_folder_stays_held_the_old_one_is_put_back_and_started(tmp_path, monkeypatch):
    installed = package(tmp_path / "apps/amplifier-reach", "1.0.0")
    staged = package(tmp_path / "state/updates/1.1.0/unpacked/amplifier-reach", "1.1.0")
    said = []
    # The new folder is never let go of; the folder set aside is held for a moment too.
    held(monkeypatch, lambda name: 10**6 if name.endswith(".new-1.1.0") else 3 if name.endswith(".rollback-1.0.0") else 0)
    monkeypatch.setattr(updates, "move_folder", lambda source, target, seconds, between=None, real=updates.move_folder:
                        real(source, target, min(seconds, 3), between))
    outcome = updates.apply(installed=installed, staged=staged, state_dir=tmp_path / "state", old_pids=[],
                            from_version="1.0.0", to_version="1.1.0", remote=False, port=7331, log=said.append, patience=4)
    assert outcome["status"] == "not_installed" and "could not be put in place" in outcome["reason"]
    assert (installed / "VERSION").read_text() == "1.0.0"
    assert (installed.parent / "starts-1.0.0").read_text() == "started\n"  # the version before runs again
    assert sorted(p.name for p in installed.parent.iterdir() if p.is_dir()) == ["amplifier-reach"]
    assert "the version before is back under its name: renamed" in said
    assert json.loads((tmp_path / "state/updates/result.json").read_text())["status"] == "not_installed"


@pytest.mark.skipif(os.name == "nt", reason="The stand-in program is a shell script")
def test_an_old_folder_that_cannot_be_renamed_back_is_copied_back(tmp_path, monkeypatch):
    installed = package(tmp_path / "apps/amplifier-reach", "1.0.0")
    staged = package(tmp_path / "state/updates/1.1.0/unpacked/amplifier-reach", "1.1.0")
    said = []
    held(monkeypatch, lambda name: 10**6 if name.endswith((".new-1.1.0", ".rollback-1.0.0")) else 0)
    monkeypatch.setattr(updates, "move_folder", lambda source, target, seconds, between=None, real=updates.move_folder:
                        real(source, target, min(seconds, 2), between))
    outcome = updates.apply(installed=installed, staged=staged, state_dir=tmp_path / "state", old_pids=[],
                            from_version="1.0.0", to_version="1.1.0", remote=False, port=7331, log=said.append, patience=4)
    assert outcome["status"] == "not_installed"
    # Nothing could be renamed any more, so the program was copied back to where it runs from, and started.
    assert (installed / "VERSION").read_text() == "1.0.0" and (installed / "amplifier-reach").is_file()
    assert (installed.parent / "starts-1.0.0").read_text() == "started\n"
    assert "the version before is back under its name: copied" in said
    assert (installed.parent / "amplifier-reach.rollback-1.0.0" / "VERSION").read_text() == "1.0.0"


@pytest.mark.skipif(os.name == "nt", reason="The stand-in program is a shell script")
def test_nothing_is_changed_while_the_old_helper_still_runs(tmp_path):
    installed = package(tmp_path / "apps/amplifier-reach", "1.0.0")
    staged = package(tmp_path / "state/updates/1.1.0/unpacked/amplifier-reach", "1.1.0")
    running = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        outcome = updates.apply(installed=installed, staged=staged, state_dir=tmp_path / "state",
                                old_pids=[running.pid], from_version="1.0.0", to_version="1.1.0", remote=False,
                                port=7331, log=lambda *a: None, patience=2)
    finally:
        running.kill()
        running.wait()
    assert outcome["status"] == "not_installed" and "did not end" in outcome["reason"]
    assert (installed / "VERSION").read_text() == "1.0.0" and not list(installed.parent.glob("*rollback*"))


def archive_of(folder):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as bundle:
        bundle.add(folder, arcname="amplifier-reach")
    return data.getvalue()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Uses the Linux package's file name and form")
def test_a_download_is_installed_only_when_it_matches_the_release_and_runs_as_its_version(tmp_path, monkeypatch):
    name = "amplifier-reach-linux-x86_64.tar.gz"
    monkeypatch.setattr(updates, "package_name", lambda version, system=None, architecture=None: name)
    monkeypatch.setattr(updates, "installed_folder", lambda: tmp_path / "apps/amplifier-reach")
    good = archive_of(package(tmp_path / "build/good", NEXT))
    with endpoint(tmp_path / "state") as (engine, link, client):
        updater = engine.updates()
        with releases(monkeypatch, {name: good}):
            unpacked = updater.stage(updates.latest())
            assert (unpacked / "VERSION").read_text() == NEXT and unpacked.parent.parent.name == NEXT
            assert not list(unpacked.parent.parent.glob("*.tar.gz"))  # the archive is not kept
        # Not the bytes the release lists.
        with releases(monkeypatch, {name: good}, listed=sums({name: b"something else"})):
            with pytest.raises(AmplifierReachError, match="does not match the release's checksum"):
                updater.stage(updates.latest())
            assert not (updater.folder / NEXT).exists()
        # Published as one version, runs as another.
        other = archive_of(package(tmp_path / "build/other", "0.0.1"))
        with releases(monkeypatch, {name: other}):
            with pytest.raises(AmplifierReachError, match="does not run as the version"):
                updater.stage(updates.latest())
            assert not (updater.folder / NEXT).exists()
        # A release without a package for this system.
        with releases(monkeypatch, {}):
            with pytest.raises(AmplifierReachError, match="no package for this system"):
                updater.stage(updates.latest())


def test_a_package_cannot_write_outside_its_own_folder(tmp_path):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as bundle:
        entry = tarfile.TarInfo("../outside.txt")
        entry.size = 1
        bundle.addfile(entry, io.BytesIO(b"x"))
    (tmp_path / "bad.tar.gz").write_bytes(data.getvalue())
    with pytest.raises(Exception):  # noqa: B017, PT011 - the tar library names its own error
        updates.unpack(tmp_path / "bad.tar.gz", tmp_path / "out")
    assert not (tmp_path / "outside.txt").exists()


def test_plain_environment_strips_stale_darwin_xpc_and_helper_vars(monkeypatch):
    for key, value in (
        ("AMPLIFIER_REACH_UPDATE_AS", "0.6.7"),
        ("XPC_SERVICE_NAME", "application.com.example.reach.1234"),
        ("XPC_FLAGS", "0x0"),
        ("__CFBundleIdentifier", "com.example.reach"),
        ("AMPLIFIER_REACH_MACOS_HELPER", "/old/helper"),
        ("AMPLIFIER_REACH_KEEP_ME", "kept"),
    ):
        monkeypatch.setenv(key, value)

    monkeypatch.setattr(updates.sys, "platform", "darwin")
    darwin_env = updates._plain_environment()
    for stripped in (
        "AMPLIFIER_REACH_UPDATE_AS",
        "XPC_SERVICE_NAME",
        "XPC_FLAGS",
        "__CFBundleIdentifier",
        "AMPLIFIER_REACH_MACOS_HELPER",
    ):
        assert stripped not in darwin_env
    assert darwin_env["AMPLIFIER_REACH_KEEP_ME"] == "kept"

    monkeypatch.setattr(updates.sys, "platform", "linux")
    linux_env = updates._plain_environment()
    assert "AMPLIFIER_REACH_UPDATE_AS" not in linux_env
    assert linux_env["XPC_SERVICE_NAME"] == "application.com.example.reach.1234"
    assert linux_env["AMPLIFIER_REACH_KEEP_ME"] == "kept"


def test_start_passes_clean_environment_to_open_on_darwin(tmp_path, monkeypatch):
    monkeypatch.setattr(updates.sys, "platform", "darwin")
    for key, value in (
        ("AMPLIFIER_REACH_UPDATE_AS", "0.6.7"),
        ("XPC_SERVICE_NAME", "stale.xpc"),
        ("XPC_FLAGS", "0x1"),
        ("__CFBundleIdentifier", "com.example.reach"),
        ("AMPLIFIER_REACH_MACOS_HELPER", "/stale/helper"),
        ("AMPLIFIER_REACH_KEEP_ME", "yes"),
    ):
        monkeypatch.setenv(key, value)

    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(updates.subprocess, "run", fake_run)
    app = tmp_path / "Amplifier Reach.app"
    state = tmp_path / "state"
    updates._start(app, state, remote=True, port=7331)

    assert len(calls) == 1
    command, kwargs = calls[0]
    assert command == ["/usr/bin/open", "-g", str(app), "--args", "--quiet", "--remote", "--state-dir", str(state)]
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["check"] is False
    env = kwargs["env"]
    for stripped in (
        "AMPLIFIER_REACH_UPDATE_AS",
        "XPC_SERVICE_NAME",
        "XPC_FLAGS",
        "__CFBundleIdentifier",
        "AMPLIFIER_REACH_MACOS_HELPER",
    ):
        assert stripped not in env
    assert env["AMPLIFIER_REACH_KEEP_ME"] == "yes"


def _codesign_info(team=None, *, stapled=True):
    lines = ["Executable=/Applications/Amplifier Reach.app/Contents/MacOS/Amplifier Reach"]
    if stapled:
        lines.append("Notarization Ticket=stapled")
    if team is not None:
        lines.append(f"TeamIdentifier={team}")
    return "\n".join(lines) + "\n"


def _mock_darwin_tools(monkeypatch, handlers):
    """Stub subprocess.run on darwin and record every invocation."""
    monkeypatch.setattr(updates.sys, "platform", "darwin")
    calls = []

    def fake_run(command, **kwargs):
        calls.append((list(command), kwargs))
        for prefix, responder in handlers:
            if list(command[:len(prefix)]) == list(prefix):
                result = responder(command, kwargs) if callable(responder) else responder
                if isinstance(result, BaseException):
                    raise result
                return result
        raise AssertionError(f"Unexpected command: {command}")

    monkeypatch.setattr(updates.subprocess, "run", fake_run)
    return calls


def test_verify_maker_passes_when_codesign_team_and_spctl_succeed(tmp_path, monkeypatch):
    monkeypatch.setenv("XPC_SERVICE_NAME", "stale.xpc")
    monkeypatch.setenv("AMPLIFIER_REACH_MACOS_HELPER", "/stale/helper")
    installed = tmp_path / "old/Amplifier Reach.app"
    new = tmp_path / "new/Amplifier Reach.app"
    calls = _mock_darwin_tools(
        monkeypatch,
        [
            (["/usr/bin/codesign", "--verify"], subprocess.CompletedProcess([], 0, "", "")),
            (
                ["/usr/bin/codesign", "-dv"],
                lambda cmd, kw: subprocess.CompletedProcess(cmd, 0, "", _codesign_info("TEAMID1234", stapled=True)),
            ),
            (["/usr/sbin/spctl", "--assess"], subprocess.CompletedProcess([], 0, "", "")),
        ],
    )

    ok, reason, details = updates.verify_maker(new, installed)
    assert ok is True
    assert reason is None
    assert details == {"team": "TEAMID1234", "notarization": "spctl"}
    assert updates.same_maker(new, installed) is True
    assert updates._team(new) == "TEAMID1234"
    req_calls = [cmd for cmd, _ in calls if "-R" in cmd]
    assert len(req_calls) == 2  # once for verify_maker, once for same_maker
    expected_req = '=anchor apple generic and certificate leaf[subject.OU] = "TEAMID1234"'
    assert req_calls[0] == ["/usr/bin/codesign", "--verify", "--deep", "--strict", "-R", expected_req, str(new)]
    assert not any(cmd[0].endswith("xcrun") for cmd, _ in calls)
    for cmd, kwargs in calls:
        assert kwargs["stdin"] is subprocess.DEVNULL
        assert "XPC_SERVICE_NAME" not in kwargs["env"]
        assert "AMPLIFIER_REACH_MACOS_HELPER" not in kwargs["env"]
        assert kwargs["timeout"] in {30, 60}


def test_verify_maker_non_darwin_returns_true(tmp_path, monkeypatch):
    monkeypatch.setattr(updates.sys, "platform", "linux")
    assert updates.verify_maker(tmp_path / "new", tmp_path / "old") == (True, None, {})


def test_verify_maker_fails_closed_on_codesign_verify_failure(tmp_path, monkeypatch):
    calls = _mock_darwin_tools(
        monkeypatch,
        [
            (
                ["/usr/bin/codesign", "--verify"],
                subprocess.CompletedProcess([], 1, "", "a sealed resource is missing or invalid"),
            ),
        ],
    )
    ok, reason, details = updates.verify_maker(tmp_path / "new.app", tmp_path / "old.app")
    assert ok is False
    assert "code-signature verification" in reason
    assert "sealed resource is missing or invalid" in reason
    assert reason.endswith("Nothing was changed.")
    assert len(reason) < 350
    assert details["step"] == "codesign_verify"
    assert details["returncode"] == 1
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("exc", "expected_phrase"),
    [
        (subprocess.TimeoutExpired(["/usr/bin/codesign"], 60), "timed out after 60s"),
        (OSError("Permission denied"), "Permission denied"),
    ],
)
def test_verify_maker_fails_closed_on_codesign_timeout_or_oserror(tmp_path, monkeypatch, exc, expected_phrase):
    calls = _mock_darwin_tools(
        monkeypatch,
        [(["/usr/bin/codesign", "--verify"], exc)],
    )
    ok, reason, details = updates.verify_maker(tmp_path / "new.app", tmp_path / "old.app")
    assert ok is False
    assert "code-signature verification" in reason
    assert expected_phrase in reason
    assert reason.endswith("Nothing was changed.")
    assert len(reason) < 350
    assert details["step"] == "codesign_verify"
    assert details["returncode"] is None
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("exc", "expected_phrase"),
    [
        (subprocess.TimeoutExpired(["/usr/bin/codesign"], 30), "timed out after 30s"),
        (OSError("codesign missing"), "codesign missing"),
    ],
)
def test_verify_maker_fails_closed_on_codesign_dv_timeout_or_oserror(tmp_path, monkeypatch, exc, expected_phrase):
    calls = _mock_darwin_tools(
        monkeypatch,
        [
            (["/usr/bin/codesign", "--verify"], subprocess.CompletedProcess([], 0, "", "")),
            (["/usr/bin/codesign", "-dv"], exc),
        ],
    )
    ok, reason, details = updates.verify_maker(tmp_path / "new.app", tmp_path / "old.app")
    assert ok is False
    assert "installed application's signing team" in reason
    assert expected_phrase in reason
    assert reason.endswith("Nothing was changed.")
    assert len(reason) < 350
    assert details["step"] == "installed_team"
    assert details["returncode"] is None
    assert not any(cmd[0].endswith("spctl") for cmd, _ in calls)


@pytest.mark.parametrize(
    ("installed_out", "new_out", "expected_step", "expected_phrase"),
    [
        (
            _codesign_info("TEAMID1234"),
            _codesign_info("OTHERTEAM9"),
            "team_mismatch",
            "signed by a different developer",
        ),
        (
            _codesign_info("TEAMID1234"),
            _codesign_info("not"),
            "new_team",
            "downloaded application's signing team",
        ),
        (
            _codesign_info("TEAMID1234"),
            _codesign_info("not set"),
            "new_team",
            "downloaded application's signing team",
        ),
        (
            _codesign_info("not set"),
            _codesign_info("TEAMID1234"),
            "installed_team",
            "installed application's signing team",
        ),
        (
            None,
            _codesign_info("TEAMID1234"),
            "installed_team",
            "installed application's signing team",
        ),
        (
            _codesign_info('TEAM"INJECT'),
            _codesign_info("TEAMID1234"),
            "installed_team",
            "installed application's signing team",
        ),
        (
            _codesign_info("TEAMID1234"),
            "Executable=/tmp/foo\nTeamIdentifier=TEAMID1234\n/Evil.app/Contents/MacOS/Evil\nTeamIdentifier=not set\n",
            "new_team",
            "downloaded application's signing team",
        ),
        (
            _codesign_info("TEAMID1234"),
            "Executable=/tmp/foo\nTeamIdentifier=TEAMID1234\n/Evil.app/Contents/MacOS/Evil\nTeamIdentifier=OTHERTEAM9\n",
            "team_mismatch",
            "signed by a different developer",
        ),
    ],
)
def test_verify_maker_fails_closed_on_team_mismatch_adhoc_or_path_spoof(
    tmp_path, monkeypatch, installed_out, new_out, expected_step, expected_phrase
):
    installed = tmp_path / "old.app"
    new = tmp_path / "new.app"

    def dv_handler(cmd, _kw):
        target = cmd[-1]
        if target == str(installed):
            if installed_out is None:
                return subprocess.CompletedProcess(cmd, 1, "", "code object is not signed at all")
            return subprocess.CompletedProcess(cmd, 0, "", installed_out)
        return subprocess.CompletedProcess(cmd, 0, "", new_out)

    calls = _mock_darwin_tools(
        monkeypatch,
        [
            (["/usr/bin/codesign", "--verify"], subprocess.CompletedProcess([], 0, "", "")),
            (["/usr/bin/codesign", "-dv"], dv_handler),
        ],
    )
    ok, reason, details = updates.verify_maker(new, installed)
    assert ok is False
    assert expected_phrase in reason
    assert reason.endswith("Nothing was changed.")
    assert len(reason) < 350
    assert details["step"] == expected_step
    assert not any(cmd[0].endswith("spctl") for cmd, _ in calls)


@pytest.mark.parametrize(
    ("req_result", "expected_phrase"),
    [
        (
            subprocess.CompletedProcess([], 3, "", "test-requirement: code failed to satisfy specified code requirement(s)"),
            "signed by a different developer",
        ),
        (
            subprocess.CompletedProcess([], 1, "", "internal security error"),
            "developer requirement verification",
        ),
        (
            subprocess.TimeoutExpired(["/usr/bin/codesign"], 60),
            "timed out after 60s",
        ),
        (
            OSError("exec failed"),
            "exec failed",
        ),
    ],
)
def test_verify_maker_enforces_codesign_leaf_ou_requirement(tmp_path, monkeypatch, req_result, expected_phrase):
    installed = tmp_path / "old.app"
    new = tmp_path / "new.app"
    calls = _mock_darwin_tools(
        monkeypatch,
        [
            (["/usr/bin/codesign", "--verify", "--deep", "--strict", "-R"], req_result),
            (["/usr/bin/codesign", "--verify"], subprocess.CompletedProcess([], 0, "", "")),
            (
                ["/usr/bin/codesign", "-dv"],
                lambda cmd, _kw: subprocess.CompletedProcess(cmd, 0, "", _codesign_info("TEAMID1234", stapled=True)),
            ),
        ],
    )
    ok, reason, details = updates.verify_maker(new, installed)
    assert ok is False
    assert expected_phrase in reason
    assert reason.endswith("Nothing was changed.")
    assert len(reason) < 350
    assert details["step"] == "team_requirement"
    assert not any(cmd[0].endswith("spctl") for cmd, _ in calls)


def test_verify_maker_fails_closed_on_gatekeeper_rejection_even_when_stapled(tmp_path, monkeypatch):
    installed = tmp_path / "old.app"
    new = tmp_path / "new.app"
    calls = _mock_darwin_tools(
        monkeypatch,
        [
            (["/usr/bin/codesign", "--verify"], subprocess.CompletedProcess([], 0, "", "")),
            (
                ["/usr/bin/codesign", "-dv"],
                lambda cmd, _kw: subprocess.CompletedProcess(cmd, 0, "", _codesign_info("TEAMID1234", stapled=True)),
            ),
            (
                ["/usr/sbin/spctl", "--assess"],
                subprocess.CompletedProcess([], 3, "", f"{new}: rejected (Unnotarized Developer ID)"),
            ),
        ],
    )
    ok, reason, details = updates.verify_maker(new, installed)
    assert ok is False
    assert reason == "The downloaded application was rejected by macOS Gatekeeper. Nothing was changed."
    assert details["step"] == "notarization"
    assert details["spctl_returncode"] == 3
    assert str(new) not in details["spctl_stderr"]
    assert "<path>" in details["spctl_stderr"]
    assert "Unnotarized Developer ID" in details["spctl_stderr"]
    assert not any(cmd[0].endswith("xcrun") for cmd, _ in calls)


@pytest.mark.parametrize(
    ("spctl_result", "expected_rc", "expected_phrase"),
    [
        (subprocess.CompletedProcess([], 1, "", "xpc error 0x8d"), 1, "exit 1: xpc error 0x8d"),
        (subprocess.CompletedProcess([], 1, "", ""), 1, "(exit 1)"),
        (subprocess.TimeoutExpired(["/usr/sbin/spctl"], 60), None, "timed out after 60s"),
        (OSError("spctl unavailable"), None, "spctl unavailable"),
    ],
)
def test_verify_maker_fails_closed_on_spctl_operational_error_timeout_or_oserror(
    tmp_path, monkeypatch, spctl_result, expected_rc, expected_phrase
):
    installed = tmp_path / "old.app"
    new = tmp_path / "new.app"
    calls = _mock_darwin_tools(
        monkeypatch,
        [
            (["/usr/bin/codesign", "--verify"], subprocess.CompletedProcess([], 0, "", "")),
            (
                ["/usr/bin/codesign", "-dv"],
                lambda cmd, _kw: subprocess.CompletedProcess(cmd, 0, "", _codesign_info("TEAMID1234", stapled=True)),
            ),
            (["/usr/sbin/spctl", "--assess"], spctl_result),
        ],
    )
    ok, reason, details = updates.verify_maker(new, installed)
    assert ok is False
    assert "macOS Gatekeeper could not verify the downloaded application" in reason
    assert expected_phrase in reason
    assert "Quit and reopen Amplifier Reach to retry." in reason
    assert reason.endswith("Nothing was changed.")
    assert len(reason) < 350
    assert details["step"] == "notarization"
    assert details["spctl_returncode"] == expected_rc
    assert not any(cmd[0].endswith("xcrun") for cmd, _ in calls)


def test_excerpt_redacts_local_paths_and_install_problem_preserves_suffix(tmp_path, monkeypatch):
    from pathlib import Path

    home = str(Path.home())
    raw = (
        f"{home}/Library/Application Support/amplifier-reach/updates/0.6.8/unpacked/Amplifier Reach.app: "
        "rejected (bad signature)"
    )
    redacted = updates._excerpt(raw)
    assert home not in redacted
    assert "/Users/" not in redacted
    assert "<path>: rejected (bad signature)" == redacted

    raw_other_user = "/Users/alice/Downloads/Amplifier Reach.app: rejected; /private/var/folders/aa/bb/T/x.app: missing"
    redacted_other = updates._excerpt(raw_other_user)
    assert "alice" not in redacted_other
    assert "/Users/" not in redacted_other
    assert "/var/folders/" not in redacted_other
    assert redacted_other == "<path>: rejected; <path>: missing"

    # Very long stderr is capped so persisted updates.install_problem stays under 500 chars
    # and never truncates "Nothing was changed.".
    installed = tmp_path / "old.app"
    new = tmp_path / "new.app"
    noisy_stderr = f"{home}/secret/dir/Amplifier Reach.app: " + ("detail " * 120) + "final-marker"
    _mock_darwin_tools(
        monkeypatch,
        [
            (["/usr/bin/codesign", "--verify"], subprocess.CompletedProcess([], 0, "", "")),
            (
                ["/usr/bin/codesign", "-dv"],
                lambda cmd, _kw: subprocess.CompletedProcess(cmd, 0, "", _codesign_info("TEAMID1234")),
            ),
            (["/usr/sbin/spctl", "--assess"], subprocess.CompletedProcess([], 1, "", noisy_stderr)),
        ],
    )
    ok, reason, details = updates.verify_maker(new, installed)
    assert ok is False
    assert home not in reason
    assert "final-marker" in reason
    assert reason.endswith("Nothing was changed.")
    assert len(reason) < 350
    assert len(details["spctl_stderr"]) <= 140

    with endpoint(tmp_path / "state") as (engine, _link, _client):
        updater = found_a_release(engine, monkeypatch)
        monkeypatch.setattr(updater, "check", lambda: {"version": NEXT, "sums": {}})

        def fail_stage(_found):
            raise AmplifierReachError("update_failed", reason, details=details)

        monkeypatch.setattr(updater, "stage", fail_stage)
        updater._install(automatic=False)
        stored = engine.store.get("updates.install_problem")
        assert stored == reason
        assert len(stored) < 500
        assert stored.endswith("Nothing was changed.")


def test_ditto_in_unpack_and_copy_folder_receives_plain_environment(tmp_path, monkeypatch):
    monkeypatch.setattr(updates.sys, "platform", "darwin")
    for key, value in (
        ("AMPLIFIER_REACH_UPDATE_AS", "0.6.7"),
        ("XPC_SERVICE_NAME", "stale.xpc"),
        ("XPC_FLAGS", "0x1"),
        ("__CFBundleIdentifier", "com.example.reach"),
        ("AMPLIFIER_REACH_MACOS_HELPER", "/stale/helper"),
        ("AMPLIFIER_REACH_KEEP_ME", "yes"),
    ):
        monkeypatch.setenv(key, value)

    calls = []

    def fake_run(command, **kwargs):
        calls.append((list(command), kwargs))
        if command[:3] == ["/usr/bin/ditto", "-x", "-k"]:
            out_dir = tmp_path / "unpacked/Amplifier Reach.app/Contents/Resources/runner"
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "amplifier-reach").write_text("#!/bin/sh\n")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(updates.subprocess, "run", fake_run)
    archive = tmp_path / "release.zip"
    archive.write_bytes(b"zip")
    found = updates.unpack(archive, tmp_path / "unpacked")
    assert found.name == "Amplifier Reach.app"

    updates.copy_folder(found, tmp_path / "copied.app")

    assert len(calls) == 2
    assert calls[0][0] == ["/usr/bin/ditto", "-x", "-k", str(archive), str(tmp_path / "unpacked")]
    assert calls[1][0] == ["/usr/bin/ditto", str(found), str(tmp_path / "copied.app")]
    for _cmd, kwargs in calls:
        assert kwargs["stdin"] is subprocess.DEVNULL
        env = kwargs["env"]
        for stripped in (
            "AMPLIFIER_REACH_UPDATE_AS",
            "XPC_SERVICE_NAME",
            "XPC_FLAGS",
            "__CFBundleIdentifier",
            "AMPLIFIER_REACH_MACOS_HELPER",
        ):
            assert stripped not in env
        assert env["AMPLIFIER_REACH_KEEP_ME"] == "yes"


def test_stage_surfaces_verification_diagnostics_and_honors_same_maker_monkeypatch(tmp_path, monkeypatch):
    name = "amplifier-reach-test.tar.gz"
    monkeypatch.setattr(updates, "package_name", lambda version, system=None, architecture=None: name)
    monkeypatch.setattr(updates, "installed_folder", lambda: tmp_path / "apps/Amplifier Reach.app")
    staged_src = tmp_path / "build/amplifier-reach"
    staged_src.mkdir(parents=True)
    binary_name = updates.program_in(staged_src).name
    (staged_src / binary_name).write_text("stub")
    (staged_src / binary_name).chmod(0o755)
    archive = archive_of(staged_src)

    with endpoint(tmp_path / "state") as (engine, _link, _client):
        updater = engine.updates()
        with releases(monkeypatch, {name: archive}):
            found = updates.latest()

            # 1. Default path uses verify_maker and propagates reason + structured details.
            monkeypatch.setattr(
                updates,
                "verify_maker",
                lambda new, installed: (
                    False,
                    "macOS Gatekeeper could not verify the downloaded application (exit 1: xpc 0x8d). Quit and reopen Amplifier Reach to retry. Nothing was changed.",
                    {"step": "notarization", "spctl_returncode": 1, "spctl_stderr": "xpc 0x8d"},
                ),
            )
            with pytest.raises(AmplifierReachError) as failed:
                updater.stage(found)
            assert failed.value.code == "update_failed"
            assert "xpc 0x8d" in str(failed.value)
            assert str(failed.value).endswith("Nothing was changed.")
            assert failed.value.details == {"step": "notarization", "spctl_returncode": 1, "spctl_stderr": "xpc 0x8d"}
            assert not (updater.folder / NEXT).exists()

            # 2. Monkeypatching same_maker to False still fails closed cleanly.
            monkeypatch.setattr(updates, "same_maker", lambda new, installed: False)
            with pytest.raises(AmplifierReachError) as patched_false:
                updater.stage(found)
            assert patched_false.value.code == "update_failed"
            assert str(patched_false.value).endswith("Nothing was changed.")
            assert not (updater.folder / NEXT).exists()

            # 3. Monkeypatching same_maker to True bypasses verify_maker as before.
            monkeypatch.setattr(updates, "same_maker", lambda new, installed: True)
            monkeypatch.setattr(
                updates.subprocess,
                "run",
                lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, f"{NEXT}\n", ""),
            )
            unpacked = updater.stage(found)
            assert unpacked.is_dir()
