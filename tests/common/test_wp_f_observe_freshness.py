"""Tests for WP-F1 + WP-F2: adaptive detail capture, settle_ms, receipt screenshot stripping,
monotonic timings, JPEG dimension parsing, and always-on macOS stale_observation recovery.
"""

from __future__ import annotations

import asyncio
import base64
import json
import struct
import threading
import time
from pathlib import Path

import pytest

from amplifier_reach.browser import _image_dimensions
from amplifier_reach.catalog import METHODS
from amplifier_reach.engine import Engine
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.mcp_server import content as mcp_content
from amplifier_reach.state import Store


def _make_png(width: int, height: int) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", len(ihdr)) + b"IHDR" + ihdr + b"\x00\x00\x00\x00"


def _make_jpeg_sof(width: int, height: int, *, marker: int = 0xC0) -> bytes:
    # Minimal valid SOI + APP0 + SOF0/SOF2 + EOI for header dimension parsing.
    app0 = b"\xff\xe0" + struct.pack(">H", 6) + b"JFIF"
    sof_body = struct.pack(">BHHB", 8, height, width, 3)
    sof = bytes([0xFF, marker]) + struct.pack(">H", len(sof_body) + 2) + sof_body
    return b"\xff\xd8" + app0 + sof + b"\xff\xd9"


class FakeNativeBackend:
    def __init__(self) -> None:
        self.observe_calls: list[dict] = []
        self.action_calls: list[dict] = []
        self.action_error: Exception | None = None
        self.observe_error: Exception | None = None
        self.window = {
            "id": "macos:window:42",
            "kind": "window",
            "window_id": 42,
            "pid": 1001,
            "app": "TextEdit",
            "title": "Notes",
            "geometry": {"x": 100.0, "y": 100.0, "width": 800.0, "height": 600.0},
        }

    def capabilities(self) -> dict:
        return {
            "native": True,
            "display_capture": True,
            "region_capture": True,
            "overlay_exclusion": True,
            "actions": ["click", "type", "keys", "scroll"],
        }

    def displays(self) -> list[dict]:
        return [{"display_id": 1, "frame": {"x": 0, "y": 0, "width": 1728, "height": 1117}, "scale": 2.0, "is_main": True}]

    def targets(self) -> list[dict]:
        return [dict(self.window)]

    def activity(self, target) -> dict:
        return {"idle_seconds": 10.0, "desktop_idle_seconds": 10.0, "target_idle_seconds": 10.0}

    def observe(
        self,
        target,
        screenshot: bool = True,
        *,
        accessibility: bool = True,
        detail: str | None = None,
        exclude_window_ids=None,
        denylist=None,
    ) -> dict:
        self.observe_calls.append(
            {
                "target": target,
                "screenshot": screenshot,
                "accessibility": accessibility,
                "detail": detail,
                "exclude_window_ids": exclude_window_ids,
                "denylist": denylist,
            }
        )
        if self.observe_error is not None:
            raise self.observe_error
        is_fast = detail == "fast"
        raw = _make_jpeg_sof(1440, 931) if is_fast else _make_png(3456, 2234)
        out = {
            "target": dict(self.window) if target.get("kind") == "window" else target,
            "observed_at": "2026-12-23T00:00:00Z",
            "cursor": {"x": 250.5, "y": 310.25, "display_id": 1},
            "timings": {"capture_ms": 12.5, "encode_ms": 2.1, "bytes": len(raw)},
        }
        if screenshot:
            out["screenshot"] = {
                "mime_type": "image/jpeg" if is_fast else "image/png",
                "base64": base64.b64encode(raw).decode(),
                "width": 1440 if is_fast else 3456,
                "height": 931 if is_fast else 2234,
                "scale_x": (1440 / 1728) if is_fast else 2.0,
                "scale_y": (931 / 1117) if is_fast else 2.0,
            }
        return out

    def action(self, target, action, params) -> dict:
        self.action_calls.append({"target": target, "action": action, "params": params})
        if self.action_error is not None:
            raise self.action_error
        return {"status": "dispatched", "delivery": "native-hid", "target": target}

    def release_inputs(self) -> None:
        return None


class LegacyNoDetailBackend(FakeNativeBackend):
    def observe(self, target, screenshot: bool = True):
        self.observe_calls.append({"target": target, "screenshot": screenshot})
        return {"target": target, "screenshot": {"mime_type": "image/png", "base64": base64.b64encode(_make_png(640, 480)).decode()}}


class FakeStaleError(RuntimeError):
    def __init__(self, message: str, *, code: str = "stale_observation", details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


def test_image_dimensions_parses_png_and_jpeg_sof0_and_sof2() -> None:
    assert _image_dimensions(_make_png(1728, 1117)) == (1728, 1117)
    assert _image_dimensions(_make_jpeg_sof(1440, 931, marker=0xC0)) == (1440, 931)
    assert _image_dimensions(_make_jpeg_sof(1280, 720, marker=0xC2)) == (1280, 720)
    assert _image_dimensions(b"not-an-image") is None


def test_detail_fast_inspect_validation_and_legacy_backend_fallback(tmp_path: Path) -> None:
    backend = FakeNativeBackend()
    engine = Engine(tmp_path, backend=backend)
    try:
        fast = engine.call(
            "desktop.observe",
            {"target": {"kind": "display"}, "accessibility": False, "detail": "fast"},
        )
        assert fast["screenshot"]["mime_type"] == "image/jpeg"
        assert fast["screenshot"]["width"] == 1440
        assert fast["screenshot"]["height"] == 931
        assert abs(fast["screenshot"]["scale_x"] - (1440 / 1728)) < 1e-9
        assert fast["cursor"] == {"x": 250.5, "y": 310.25, "display_id": 1}
        assert fast["timings"]["capture_ms"] == 12.5
        assert fast["timings"]["encode_ms"] == 2.1
        assert "total_ms" in fast["timings"]

        inspect_res = engine.call("desktop.observe", {"target": {"kind": "display"}, "accessibility": False})
        assert inspect_res["screenshot"]["mime_type"] == "image/png"
        assert backend.observe_calls[-1]["detail"] is None

        with pytest.raises(AmplifierReachError) as exc:
            engine.call("desktop.observe", {"target": {"kind": "display"}, "detail": "super"})
        assert exc.value.code == "invalid_request"
        assert exc.value.details.get("effect") == "none"

        # Legacy backend lacking a 'detail' parameter silently drops the hint rather than failing.
        legacy = LegacyNoDetailBackend()
        engine.backend = legacy
        out = engine.call("desktop.observe", {"target": backend.window, "detail": "fast"})
        assert out["screenshot"]["mime_type"] == "image/png"
        assert len(legacy.observe_calls) == 1
    finally:
        engine.close()


def test_settle_ms_validation_batch_roundtrip_and_stop_cancellation(tmp_path: Path) -> None:
    backend = FakeNativeBackend()
    engine = Engine(tmp_path, backend=backend)
    try:
        for bad in (-1, 5001, True, 1.5, "200"):
            with pytest.raises(AmplifierReachError) as exc:
                engine.call("desktop.observe", {"target": backend.window, "settle_ms": bad})
            assert exc.value.code == "invalid_request"

        # Batch [action, observe(settle_ms=60, detail='fast')] completes in one round trip with timings.
        batch = engine.call(
            "operations.batch",
            {
                "steps": [
                    {"method": "desktop.action", "params": {"target": backend.window, "action": "click", "params": {"x": 10, "y": 10}}},
                    {"method": "desktop.observe", "params": {"target": backend.window, "accessibility": False, "detail": "fast", "settle_ms": 60}},
                ],
            },
            request_id="batch-fast-1",
        )
        assert batch["status"] == "complete"
        assert batch["timings"]["total_ms"] >= 50.0
        step0 = batch["steps"][0]["result"]
        assert "timings" in step0
        assert "execute_ms" in step0["timings"]
        step1 = batch["steps"][1]["result"]
        assert step1["screenshot"]["mime_type"] == "image/jpeg"
        assert step1["screenshot"]["base64"]  # Live response keeps image pixels.
        assert step1["timings"]["settle_ms"] >= 50.0

        # Stop during settle_ms cancels BEFORE calling backend.observe.
        before_count = len(backend.observe_calls)
        def trigger_stop() -> None:
            time.sleep(0.06)
            engine.call("control.stop", {"scope": "device"})

        stopper = threading.Thread(target=trigger_stop)
        stopper.start()
        try:
            with pytest.raises(AmplifierReachError) as exc:
                engine.call("desktop.observe", {"target": backend.window, "settle_ms": 2000})
            assert exc.value.code == "human_requested"
        finally:
            stopper.join(timeout=2)
        assert len(backend.observe_calls) == before_count
    finally:
        engine.close()


def test_store_strips_screenshot_base64_in_sqlite_but_keeps_live_pixels_and_files_read(tmp_path: Path) -> None:
    backend = FakeNativeBackend()
    engine = Engine(tmp_path, backend=backend)
    sample_file = tmp_path / "sample.bin"
    sample_file.write_bytes(b"hello-reach")
    try:
        batch = engine.call(
            "operations.batch",
            {
                "steps": [
                    {"method": "files.read", "params": {"path": str(sample_file)}},
                    {"method": "desktop.observe", "params": {"target": backend.window, "detail": "fast"}},
                ],
            },
            request_id="batch-strip-1",
        )
        # Live response still has both screenshot pixels and file bytes.
        live_shot = batch["steps"][1]["result"]["screenshot"]
        assert "base64" in live_shot and len(live_shot["base64"]) > 20
        assert batch["steps"][0]["result"]["base64"] == base64.b64encode(b"hello-reach").decode()

        # Persisted SQLite receipt strips ONLY screenshot.base64 and leaves files.read intact.
        stored = engine.call("operations.get", {"request_id": "batch-strip-1"})["result"]
        persisted_shot = stored["steps"][1]["result"]["screenshot"]
        assert "base64" not in persisted_shot
        assert persisted_shot["omitted"] == "not_persisted"
        assert persisted_shot["mime_type"] == "image/jpeg"
        assert persisted_shot["width"] == 1440
        assert stored["steps"][0]["result"]["base64"] == base64.b64encode(b"hello-reach").decode()

        # Duplicate request_id replay returns the stripped receipt without breaking MCP image extraction.
        replayed = engine.call(
            "operations.batch",
            {
                "steps": [
                    {"method": "files.read", "params": {"path": str(sample_file)}},
                    {"method": "desktop.observe", "params": {"target": backend.window, "detail": "fast"}},
                ],
            },
            request_id="batch-strip-1",
        )
        assert "base64" not in replayed["steps"][1]["result"]["screenshot"]
        blocks = mcp_content(replayed)
        assert len(blocks) == 1 and blocks[0]["type"] == "text"
        assert json.loads(blocks[0]["text"])["steps"][1]["result"]["screenshot"]["omitted"] == "not_persisted"
    finally:
        engine.close()


def test_stale_observation_returns_fresh_view_and_handles_closed_window_and_stop_precedence(tmp_path: Path) -> None:
    backend = FakeNativeBackend()
    engine = Engine(tmp_path, backend=backend)
    try:
        # 1. Window resized before any input emitted -> stale_observation (effect: none) + fresh observation.
        backend.action_error = FakeStaleError(
            "Selected window resized",
            code="stale_observation",
            details={"effect": "none", "reason": "window_resized"},
        )
        obs0 = engine.call("desktop.observe", {"target": backend.window, "accessibility": False})
        res = engine.call(
            "desktop.action",
            {"target": obs0["target"], "action": "click", "params": {"x": 20, "y": 20}, "work": obs0["work"]},
            request_id="stale-resize-1",
        )
        body = res["result"]
        assert body["status"] == "not_started"
        assert body["code"] == "stale_observation"
        assert body["effect"] == "none"
        assert body["reason"] == "window_resized"
        assert body["observation"]["screenshot"]["base64"]
        assert body["work"]["generations"] == obs0["work"]["generations"]
        # Persisted copy strips screenshot base64.
        stored = engine.call("operations.get", {"request_id": "stale-resize-1"})["result"]
        assert "base64" not in stored["result"]["observation"]["screenshot"]

        # 2. Closed window -> fresh observe fails, still returns stale_observation + observation_error (no crash).
        backend.action_error = FakeStaleError(
            "Selected macOS window no longer exists",
            code="stale_observation",
            details={"effect": "none", "reason": "window_closed"},
        )
        backend.observe_error = RuntimeError("Window gone")
        res_closed = engine.call(
            "desktop.action",
            {"target": obs0["target"], "action": "click", "params": {"x": 20, "y": 20}, "work": obs0["work"]},
            request_id="stale-closed-1",
        )["result"]
        assert res_closed["code"] == "stale_observation"
        assert res_closed["effect"] == "none"
        assert res_closed["reason"] == "window_closed"
        assert res_closed["observation"] is None
        assert "Window gone" in res_closed["observation_error"]["message"]

        # 3. Mid-sequence failure without effect=='none' stays uncertain (never downgraded to stale_observation).
        backend.observe_error = None
        backend.action_error = FakeStaleError("mid-type failure", code="operation_failed", details={})
        with pytest.raises(AmplifierReachError) as mid_exc:
            engine.call(
                "desktop.action",
                {"target": obs0["target"], "action": "type", "params": {"text": "abc"}, "work": obs0["work"]},
                request_id="mid-seq-1",
            )
        assert mid_exc.value.code == "operation_failed"
        op_mid = engine.call("operations.get", {"request_id": "mid-seq-1"})
        assert op_mid["state"] == "uncertain"

        # 4. Stop takes precedence over stale_observation.
        def stop_and_raise(target, action, params):
            engine.store.stop("device")
            raise FakeStaleError("occluded", code="stale_observation", details={"effect": "none", "reason": "target_occluded"})

        backend.action = stop_and_raise
        with pytest.raises(AmplifierReachError) as exc:
            engine.call(
                "desktop.action",
                {"target": obs0["target"], "action": "click", "params": {"x": 20, "y": 20}, "work": obs0["work"]},
                request_id="stale-stop-1",
            )
        assert exc.value.code == "human_requested"
    finally:
        engine.close()


def test_catalog_advertises_detail_settle_ms_and_stale_observation() -> None:
    assert "detail" in METHODS["desktop.observe"][1]
    assert "settle_ms" in METHODS["desktop.observe"][1]
    assert "detail" in METHODS["browser.observe"][1]
    assert "settle_ms" in METHODS["browser.observe"][1]
    assert "stale_observation" in METHODS["desktop.action"][0]
