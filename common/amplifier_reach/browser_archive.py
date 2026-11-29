"""Model-free browser evidence archives and deterministic conversion/cataloging.

An archive records available evidence, not a restorable JavaScript session.
Large payloads remain in private state; callers get paths, hashes and statuses.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
from pathlib import Path

LEVELS = (
    (),
    ("read",),
    ("read", "page_state"),
    ("read", "page_state", "screenshot"),
    ("read", "page_state", "mhtml", "screenshot"),
    ("read", "page_state", "mhtml", "nav_history", "screenshot"),
)
PROFILE = ("history_list", "bookmarks_list", "sessions_list", "top_sites", "reading_list")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (
        data
        if isinstance(data, bytes)
        else data.encode()
        if isinstance(data, str)
        else json.dumps(data, ensure_ascii=False, indent=2).encode()
    )
    path.write_bytes(raw)
    path.chmod(0o600)
    return {"path": str(path), "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def _directory(state_dir, archive_id):
    if not isinstance(archive_id, str) or not re.fullmatch(r"[a-f0-9]{32}", archive_id):
        raise ValueError("Select an archive_id returned by archive.")
    return Path(state_dir).expanduser().resolve() / "browser-archives" / archive_id


async def run_archive(
    state_dir, command, target, *, depth=0, captures=None, include_cookies=False, tab_ids=None, wake=False
):
    if not isinstance(depth, int) or not 0 <= depth <= 5:
        raise ValueError("Archive depth must be 0 through 5.")
    requested = list(LEVELS[depth] if captures is None else captures)
    allowed = set(LEVELS[5]) | {
        "dom_snapshot",
        "accessibility",
        "resource_tree",
        "network",
        "errors",
        "console",
    }
    if any(c not in allowed for c in requested):
        raise ValueError("Unknown archive capture mechanism.")
    archive_id = uuid.uuid4().hex
    folder = _directory(state_dir, archive_id)
    folder.mkdir(parents=True, mode=0o700)
    manifest = {
        "archive_id": archive_id,
        "started_at": _now(),
        "target": target,
        "depth": depth,
        "wake_requested": wake,
        "requested_captures": requested,
        "inventory": {},
        "tabs": [],
        "profile": {},
        "provenance": "Current observations; no automatic reload, activation, refetch or retrospective recovery.",
    }

    async def capture(name, selected, path, args=None):
        try:
            result = await command(name, selected, args or {})
            if name == "screenshot" and result.get("base64"):
                file = _write(path.with_suffix(".png"), base64.b64decode(result["base64"]))
                meta = {k: v for k, v in result.items() if k != "base64"}
                file["sidecar"] = _write(path.with_suffix(".json"), meta)
            elif name == "mhtml":
                file = _write(path.with_suffix(".mhtml"), result["data"])
            else:
                file = _write(path.with_suffix(".json"), result)
            return {"status": "ok", "captured_at": _now(), **file}, result
        except Exception as exc:
            if getattr(exc, "code", None) in {"human_requested", "cancelled"}:
                manifest["status"] = "interrupted"
                recovery = {
                    "archive_id": archive_id,
                    "archive_root": str(folder),
                    "manifest": _write(folder / "manifest.json", manifest),
                }
                exc.details = {**getattr(exc, "details", {}), "recovery": recovery}
                exc.recovery = recovery
                raise
            return {
                "status": "unavailable",
                "code": getattr(exc, "code", type(exc).__name__),
                "error": str(exc),
                "outcome": getattr(exc, "outcome", "failed"),
            }, None

    tabs_status, tabs = await capture("tabs", target, folder / "tabs")
    windows_status, _ = await capture("windows", target, folder / "windows")
    manifest["inventory"] = {"tabs": tabs_status, "windows": windows_status}
    for tab in tabs or []:
        if tab_ids is not None and tab["tab_id"] not in tab_ids:
            continue
        item = {"tab_id": tab["tab_id"], "url": tab.get("url"), "title": tab.get("title"), "captures": {}}
        manifest["tabs"].append(item)
        if requested and (tab.get("asleep") or tab.get("discarded") or tab.get("frozen")) and not wake:
            item.update(status="skipped", reason="would_wake")
            continue
        selected = {**target, **tab, "route": "browser_extension"}
        for mechanism in requested:
            status, result = await capture(
                mechanism, selected, folder / str(tab["tab_id"]) / mechanism, {"wake": wake}
            )
            item["captures"][mechanism] = status
            # Every subsequent live capture remains bound to the observed document.
            if isinstance(result, dict) and result.get("document_id"):
                selected["document_id"] = result["document_id"]
        statuses = [v["status"] for v in item["captures"].values()]
        item["status"] = (
            "ok" if all(s == "ok" for s in statuses) else "partial" if "ok" in statuses else "unavailable"
        )
        _write(folder / "manifest.json", manifest)
    if depth == 5:
        for mechanism in PROFILE + (("cookies_list",) if include_cookies else ()):
            manifest["profile"][mechanism], _ = await capture(mechanism, target, folder / mechanism)
    failed = (
        any(v["status"] != "ok" for v in manifest["inventory"].values())
        or any(t["status"] in {"partial", "unavailable"} for t in manifest["tabs"])
        or any(v["status"] != "ok" for v in manifest["profile"].values())
    )
    manifest.update(status="partial" if failed else "completed", finished_at=_now())
    file = _write(folder / "manifest.json", manifest)
    return {
        "archive_id": archive_id,
        "archive_root": str(folder),
        "status": manifest["status"],
        "manifest": file,
        "tabs_inventoried": len(tabs) if tabs is not None else None,
        "tabs_selected": len(manifest["tabs"]),
        "tabs_skipped": sum(t["status"] == "skipped" for t in manifest["tabs"]),
        "captures_available": sum(
            c["status"] == "ok" for t in manifest["tabs"] for c in t["captures"].values()
        ),
    }


class _Markdown(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden += 1
        if self.hidden:
            return
        if tag in {"p", "div", "br", "tr", "section"}:
            self.parts.append("\n")
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self.parts.append("\n" + "#" * int(tag[1]) + " ")
        if tag == "li":
            self.parts.append("\n- ")

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.hidden = max(0, self.hidden - 1)
        elif tag in {"p", "div", "li", "tr"} or re.fullmatch("h[1-6]", tag):
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)

    def text(self):
        return re.sub(r"\n{3,}", "\n\n", "".join(self.parts)).strip()


def convert_mhtml(data, output_dir):
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    message = BytesParser(policy=policy.default).parsebytes(data)
    html_parts = []
    assets = []
    for part in message.walk():
        if part.is_multipart():
            continue
        raw = part.get_payload(decode=True) or b""
        if part.get_content_type() == "text/html":
            html_parts.append((part, raw))
        else:
            key = hashlib.sha256(raw).hexdigest()
            extension = {"image/png": ".png", "image/jpeg": ".jpg", "text/css": ".css"}.get(
                part.get_content_type(), ".bin"
            )
            assets.append(
                {
                    **_write(output_dir / "assets" / (key + extension), raw),
                    "content_location": part.get("Content-Location"),
                    "content_id": part.get("Content-ID"),
                    "media_type": part.get_content_type(),
                }
            )
    documents = []
    for index, (part, raw) in enumerate(html_parts):
        text = raw.decode(part.get_content_charset() or "utf-8", errors="replace")
        parser = _Markdown()
        parser.feed(text)
        documents.append(
            {
                "content_location": part.get("Content-Location"),
                "html": _write(output_dir / f"document-{index}.html", text),
                "markdown": _write(output_dir / f"document-{index}.md", parser.text()),
            }
        )
    return {
        "documents": documents,
        "assets": assets,
        "status": "completed" if documents else "unavailable",
        "limitations": [
            "Readable structural conversion; raw HTML/MHTML retained for fidelity. Canvas pixels, merged tables and interactive state are not recreated.",
            "Each HTML part remains separate; embedded frames are not silently merged.",
        ],
    }


def catalog(state_dir, archive_id):
    folder = _directory(state_dir, archive_id)
    manifest = json.loads((folder / "manifest.json").read_text())
    duplicates = {}
    for tab in manifest["tabs"]:
        if tab.get("url"):
            duplicates.setdefault(tab["url"], []).append(tab["tab_id"])
    return {
        "archive_id": archive_id,
        "tabs": [
            {
                "tab_id": t["tab_id"],
                "title": t.get("title"),
                "url": t.get("url"),
                "status": t["status"],
                "available_captures": [k for k, v in t["captures"].items() if v["status"] == "ok"],
            }
            for t in manifest["tabs"]
        ],
        "duplicate_urls": {k: v for k, v in duplicates.items() if len(v) > 1},
        "artifacts": [
            {"path": str(p.relative_to(folder)), "bytes": p.stat().st_size}
            for p in sorted(folder.rglob("*"))
            if p.is_file() and not p.is_symlink()
        ],
        "semantic_summary": False,
        "note": "Structural catalog uses no model. Optional language analysis consumes the retained artifacts explicitly.",
    }


def read_artifact(state_dir, archive_id, path="manifest.json", offset=0, max_bytes=262144):
    """Read only bytes inside a selected evidence archive; no general file access."""
    folder = _directory(state_dir, archive_id).resolve()
    relative = Path(path)
    candidate = (folder / relative).resolve()
    if relative.is_absolute() or not candidate.is_relative_to(folder):
        raise ValueError("Choose a relative artifact path inside this archive.")
    if (
        not isinstance(offset, int)
        or offset < 0
        or not isinstance(max_bytes, int)
        or not 1 <= max_bytes <= 1048576
    ):
        raise ValueError("Use a nonnegative offset and max_bytes from 1 through 1048576.")
    with candidate.open("rb") as stream:
        stream.seek(offset)
        data = stream.read(max_bytes)
    size = candidate.stat().st_size
    return {
        "archive_id": archive_id,
        "path": str(relative),
        "offset": offset,
        "next_offset": offset + len(data),
        "size": size,
        "eof": offset + len(data) >= size,
        "base64": base64.b64encode(data).decode(),
        "bytes": len(data),
        "chunk_sha256": hashlib.sha256(data).hexdigest(),
    }


async def archive_operation(state_dir, command, target, action, params):
    if action == "archive":
        return await run_archive(state_dir, command, target, **params)
    if action == "archive_catalog":
        return catalog(state_dir, params["archive_id"])
    if action == "archive_read":
        return read_artifact(state_dir, **params)
    folder = _directory(state_dir, params["archive_id"])
    converted = []
    for path in folder.glob("*/mhtml.mhtml"):
        converted.append(
            {"tab_id": path.parent.name, **convert_mhtml(path.read_bytes(), path.parent / "converted")}
        )
    return {"archive_id": params["archive_id"], "converted": converted}
