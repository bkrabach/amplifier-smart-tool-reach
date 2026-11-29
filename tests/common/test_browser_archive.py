import json
from email.message import EmailMessage

import pytest
from amplifier_reach.browser_archive import catalog, convert_mhtml, run_archive


async def test_archive_keeps_dormant_inventory_without_wake_and_partial_live_results(tmp_path):
    calls = []

    async def command(name, target, args):
        calls.append((name, target, args))
        if name == "tabs":
            return [
                {"tab_id": 1, "title": "Saved", "url": "https://example.test", "asleep": True},
                {"tab_id": 2, "title": "Live", "url": "https://example.test", "document_id": "d"},
            ]
        if name == "windows":
            return {"windows": []}
        if name == "read":
            return {"text": "unsaved live text", "document_id": "d"}
        if name == "page_state":
            raise RuntimeError("frame became unavailable")
        raise AssertionError(name)

    result = await run_archive(tmp_path, command, {"profile_id": "p"}, depth=2)
    manifest = json.loads(open(result["manifest"]["path"]).read())
    assert result["status"] == "partial"
    assert result["tabs_skipped"] == 1
    assert [c[0] for c in calls] == ["tabs", "windows", "read", "page_state"]
    assert all(not c[2].get("wake") and not c[2].get("activate") for c in calls)
    assert manifest["tabs"][1]["captures"]["read"]["status"] == "ok"
    assert "unsaved live text" in open(manifest["tabs"][1]["captures"]["read"]["path"]).read()
    assert catalog(tmp_path, result["archive_id"])["duplicate_urls"]["https://example.test"] == [1, 2]


async def test_l5_profile_data_does_not_include_cookies_unless_selected(tmp_path):
    calls = []

    async def command(name, target, args):
        calls.append(name)
        return [] if name == "tabs" else {"entries": []}

    await run_archive(tmp_path, command, {"profile_id": "p"}, depth=5)
    assert "bookmarks_list" in calls and "sessions_list" in calls
    assert "cookies_list" not in calls
    await run_archive(tmp_path, command, {"profile_id": "p"}, depth=5, include_cookies=True)
    assert "cookies_list" in calls


def test_mhtml_preserves_separate_frames_and_omits_script_from_readable_text(tmp_path):
    message = EmailMessage()
    message.make_mixed()
    for title in ("First", "Frame"):
        child = EmailMessage()
        child.set_content(f"<h1>{title}</h1><script>secret_code()</script><p>Body</p>", subtype="html")
        message.attach(child)
    result = convert_mhtml(message.as_bytes(), tmp_path)
    assert len(result["documents"]) == 2
    text = open(result["documents"][0]["markdown"]["path"]).read()
    assert "# First" in text and "secret_code" not in text


def test_catalog_cannot_escape_owned_archive_directory(tmp_path):
    with pytest.raises(ValueError):
        catalog(tmp_path, "../../somewhere")


def test_archive_read_is_chunked_and_confined_to_archive(tmp_path):
    import base64
    import hashlib

    from amplifier_reach.browser_archive import read_artifact

    archive_id = "b" * 32
    folder = tmp_path / "browser-archives" / archive_id
    folder.mkdir(parents=True)
    data = b"known evidence bytes"
    (folder / "capture.png").write_bytes(data)
    first = read_artifact(tmp_path, archive_id, "capture.png", max_bytes=6)
    assert base64.b64decode(first["base64"]) == data[:6]
    assert first["chunk_sha256"] == hashlib.sha256(data[:6]).hexdigest()
    assert first["eof"] is False
    rest = read_artifact(tmp_path, archive_id, "capture.png", offset=first["next_offset"])
    assert base64.b64decode(first["base64"]) + base64.b64decode(rest["base64"]) == data
    assert rest["eof"] is True
    with pytest.raises(ValueError, match="relative artifact"):
        read_artifact(tmp_path, archive_id, "../outside")
    outside = tmp_path / "private"
    outside.write_text("not archive evidence")
    try:
        (folder / "link").symlink_to(outside)
    except OSError:
        return  # Windows without symlink privilege still exercises lexical confinement.
    with pytest.raises(ValueError, match="relative artifact"):
        read_artifact(tmp_path, archive_id, "link")


async def test_archive_names_absolute_sidecars_and_interruption_recovery(tmp_path, monkeypatch):
    import base64
    from pathlib import Path

    from amplifier_reach.browser import BrowserError, BrowserManager

    monkeypatch.chdir(tmp_path)
    interrupted = False

    async def command(name, target, args):
        if name == "tabs":
            return [{"tab_id": 1, "document_id": "d"}]
        if name == "windows":
            return {}
        if name == "screenshot":
            return {"base64": base64.b64encode(b"fixture-png").decode(), "geometry": {"x": 0}}
        if interrupted:
            raise BrowserError("human_requested", "Cancelled")
        return {"text": "retained"}

    result = await run_archive("relative-state", command, {"profile_id": "p"}, captures=["screenshot"])
    manifest = json.loads(Path(result["manifest"]["path"]).read_text())
    shot = manifest["tabs"][0]["captures"]["screenshot"]
    assert Path(result["archive_root"]).is_absolute()
    assert Path(shot["path"]).is_absolute() and Path(shot["path"]).exists()
    assert Path(shot["sidecar"]["path"]).is_absolute() and Path(shot["sidecar"]["path"]).exists()
    interrupted = True
    with pytest.raises(BrowserError) as failure:
        await run_archive("relative-state", command, {"profile_id": "p"}, depth=1)
    recovery = failure.value.details["recovery"]
    assert Path(recovery["manifest"]["path"]).exists()
    assert json.loads(Path(recovery["manifest"]["path"]).read_text())["status"] == "interrupted"
    manager = BrowserManager(tmp_path / "wrapper")

    async def partial(name, target, args):
        if name == "tabs":
            return [{"tab_id": 1}]
        if name == "windows":
            return {}
        raise BrowserError("document_unavailable", "Inspect the current document")

    manager._extension_command = partial
    wrapped = await manager.action({"profile_id": "p"}, "archive", {"depth": 1})
    assert wrapped["status"] == "partial"
    assert wrapped["result"]["status"] == "partial"
