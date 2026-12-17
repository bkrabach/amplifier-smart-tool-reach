"""Common Engine and catalog tests for clipboard image write and region/display/window capture."""

import tempfile
import unittest
from pathlib import Path

from amplifier_reach.catalog import METHODS
from amplifier_reach.engine import Engine
from amplifier_reach.errors import AmplifierReachError

WINDOW = {
    "id": "macos:window:10",
    "kind": "window",
    "window_id": 10,
    "pid": 100,
    "app": "Notes",
    "title": "Scratchpad",
}
DENIED_WINDOW = {
    "id": "macos:window:11",
    "kind": "window",
    "window_id": 11,
    "pid": 101,
    "app": "Passwords",
    "title": "Vault",
}
REGION = {"kind": "region", "display_id": 1, "rect": {"x": 100, "y": 100, "width": 200, "height": 120}}
DISPLAY = {"kind": "display", "display_id": 1}


class RecordingClipboardBackend:
    def __init__(self, *, capabilities=None, has_displays=True):
        self.calls = []
        self.observe_calls = []
        self.cap_calls = 0
        self.targets_calls = 0
        self._has_displays = has_displays
        self._capabilities = (
            dict(capabilities)
            if capabilities is not None
            else {
                "platform": "macos",
                "native": True,
                "display_capture": True,
                "region_capture": True,
                "overlay_exclusion": True,
                "clipboard_image": True,
                "actions": ["clipboard_read", "clipboard_write", "clipboard_capture"],
            }
        )
        if not has_displays:
            self.displays = None

    def capabilities(self):
        self.cap_calls += 1
        return dict(self._capabilities)

    def displays(self):
        return [
            {
                "display_id": 1,
                "frame": {"x": 0.0, "y": 0.0, "width": 1728.0, "height": 1117.0},
                "visible_frame": {"x": 0.0, "y": 0.0, "width": 1728.0, "height": 1117.0},
                "scale": 2.0,
                "is_main": True,
            }
        ]

    def targets(self):
        self.targets_calls += 1
        return [WINDOW, DENIED_WINDOW]

    def observe(self, target, screenshot=True, *, accessibility=True, exclude_window_ids=None, denylist=None):
        self.observe_calls.append(
            {
                "target": target,
                "screenshot": screenshot,
                "accessibility": accessibility,
                "exclude_window_ids": exclude_window_ids,
                "denylist": denylist,
            }
        )
        return {"target": target, "observation_id": f"obs-{len(self.observe_calls)}"}

    def input_scope(self, target, action, params):
        if action in {"clipboard_read", "clipboard_write", "clipboard_capture"}:
            return "none"
        return "desktop"

    def activity(self, target):
        return {"idle_seconds": 100, "desktop_idle_seconds": 100}

    def action(self, target, action, params):
        self.calls.append((target, action, params))
        return {"status": "completed", "delivery": "pasteboard"}

    def release_inputs(self):
        pass


class ClipboardImageEngineTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="reach-clipboard-image-test-")
        self.backend = RecordingClipboardBackend()
        self.engine = Engine(Path(self.directory.name), self.backend, idle_seconds=0)

    def tearDown(self):
        self.engine.close()
        self.engine._loop.close()
        self.directory.cleanup()

    def _call_action(self, target, action, params=None, *, extra=None, access_mode="full-computer"):
        payload = {"target": target, "action": action, "params": params if params is not None else {}}
        if extra:
            payload.update(extra)
        return self.engine.call("desktop.action", payload, access_mode=access_mode)

    def _assert_refused(self, target, action, params, code, *, extra=None, access_mode="full-computer"):
        before = len(self.backend.calls)
        with self.assertRaises(AmplifierReachError) as raised:
            self._call_action(target, action, params, extra=extra, access_mode=access_mode)
        self.assertEqual(raised.exception.code, code)
        self.assertEqual(raised.exception.details.get("effect"), "none")
        self.assertEqual(len(self.backend.calls), before)

    def test_region_and_display_capture_skip_window_target_resolution(self):
        self._call_action(
            REGION,
            "clipboard_capture",
            {"denylist": ["Passwords.app"]},
            extra={"exclude_window_ids": [42, 99]},
        )
        self.assertEqual(self.backend.targets_calls, 0)
        target, action, args = self.backend.calls[-1]
        self.assertEqual(target, REGION)
        self.assertEqual(action, "clipboard_capture")
        self.assertEqual(args["exclude_window_ids"], [42, 99])
        self.assertEqual(args["denylist"], ["passwords.app"])

        self._call_action(DISPLAY, "clipboard_capture", {"exclude_window_ids": [7]})
        self.assertEqual(self.backend.targets_calls, 0)
        target, action, args = self.backend.calls[-1]
        self.assertEqual(target, DISPLAY)
        self.assertEqual(args["exclude_window_ids"], [7])

    def test_window_target_capture_resolves_id_and_enforces_denylist(self):
        self._call_action("macos:window:10", "clipboard_capture", {"denylist": ["Passwords"]})
        self.assertEqual(self.backend.targets_calls, 1)
        target, action, args = self.backend.calls[-1]
        self.assertEqual(target, WINDOW)
        self.assertEqual(action, "clipboard_capture")
        self.assertEqual(args["denylist"], ["passwords"])

        self._assert_refused(
            "macos:window:11",
            "clipboard_capture",
            {"denylist": ["Passwords.app"]},
            "sensitive_target_redacted",
        )

    def test_include_overlays_omits_exclude_window_ids_but_preserves_denylist(self):
        self.backend._capabilities["overlay_exclusion"] = False
        self._call_action(
            REGION,
            "clipboard_capture",
            {"include_overlays": True, "exclude_window_ids": [12, 34], "denylist": ["1Password"]},
        )
        target, action, args = self.backend.calls[-1]
        self.assertEqual(target, REGION)
        self.assertEqual(action, "clipboard_capture")
        self.assertIs(args["include_overlays"], True)
        self.assertNotIn("exclude_window_ids", args)
        self.assertEqual(args["denylist"], ["1password"])

        # Top-level exclude_window_ids is also omitted when top-level include_overlays=True.
        self._call_action(
            REGION,
            "clipboard_capture",
            {},
            extra={"include_overlays": True, "exclude_window_ids": [55], "denylist": ["Keychain Access"]},
        )
        _, _, args = self.backend.calls[-1]
        self.assertIs(args["include_overlays"], True)
        self.assertNotIn("exclude_window_ids", args)
        self.assertEqual(args["denylist"], ["keychain access"])

        # Denylist still blocks sensitive windows even when include_overlays=True.
        self._assert_refused(
            DENIED_WINDOW,
            "clipboard_capture",
            {"include_overlays": True, "exclude_window_ids": [11], "denylist": ["Passwords"]},
            "sensitive_target_redacted",
        )

    def test_observe_only_and_browser_only_refuse_clipboard_capture_and_write(self):
        for mode in ("observe-only", "browser-only"):
            for target, action, params in (
                (REGION, "clipboard_capture", {}),
                (WINDOW, "clipboard_capture", {}),
                ({}, "clipboard_write", {"text": "secret"}),
                ({}, "clipboard_write", {"png_base64": "AAAA"}),
            ):
                with self.subTest(mode=mode, action=action, params=params):
                    before_caps = self.backend.cap_calls
                    with self.assertRaises(AmplifierReachError) as raised:
                        self._call_action(target, action, params, access_mode=mode)
                    self.assertEqual(raised.exception.code, "access_denied")
                    self.assertEqual(self.backend.cap_calls, before_caps)
                    self.assertEqual(len(self.backend.calls), 0)

    def test_unsupported_backends_fail_closed_without_affecting_text_clipboard(self):
        self.backend._capabilities = {"actions": ["clipboard_read", "clipboard_write"]}
        self._assert_refused(REGION, "clipboard_capture", {}, "unsupported")
        self._assert_refused(WINDOW, "clipboard_capture", {}, "unsupported")
        self._assert_refused({}, "clipboard_write", {"image_path": "/tmp/a.png"}, "unsupported")
        self._assert_refused({}, "clipboard_write", {"png_base64": "iVBORw0KGgo="}, "unsupported")

        # Text clipboard_write must remain legacy-compatible with zero capability probe.
        caps_before = self.backend.cap_calls
        self._call_action({}, "clipboard_write", {"text": "hello"})
        self.assertEqual(self.backend.cap_calls, caps_before)
        self.assertEqual(self.backend.calls[-1], ({}, "clipboard_write", {"text": "hello"}))

    def test_capture_capability_subflags_fail_closed(self):
        self.backend._capabilities["region_capture"] = False
        self._assert_refused(REGION, "clipboard_capture", {}, "unsupported")

        self.backend._capabilities["region_capture"] = True
        self.backend._capabilities["display_capture"] = False
        self._assert_refused(DISPLAY, "clipboard_capture", {}, "unsupported")

        self.backend._capabilities["display_capture"] = True
        self.backend._capabilities["overlay_exclusion"] = False
        self._assert_refused(REGION, "clipboard_capture", {"exclude_window_ids": [12]}, "unsupported")

        no_displays = RecordingClipboardBackend(has_displays=False)
        self.engine.backend = no_displays
        self.backend = no_displays
        self._assert_refused(REGION, "clipboard_capture", {}, "unsupported")

    def test_invalid_clipboard_capture_arguments_rejected_before_capabilities(self):
        invalid_cases = [
            ({"kind": "region"}, {}, None),
            ({"kind": "region", "rect": {"x": 0, "y": 0, "width": 0, "height": 10}}, {}, None),
            ({"kind": "region", "rect": {"x": float("nan"), "y": 0, "width": 10, "height": 10}}, {}, None),
            (REGION, {"include_overlays": "yes"}, None),
            (REGION, {"include_overlays": 1}, None),
            (REGION, {"exclude_window_ids": ["not-int"]}, None),
            (REGION, {"exclude_window_ids": [True]}, None),
            (REGION, {"denylist": "Passwords"}, None),
            (REGION, "not-a-dict", None),
        ]
        for target, params, extra in invalid_cases:
            with self.subTest(target=target, params=params):
                self._assert_refused(target, "clipboard_capture", params, "invalid_request", extra=extra)
        self.assertEqual(self.backend.cap_calls, 0)

    def test_reobserve_after_control_stop_preserves_denylist_and_exclusions(self):
        self.engine.call("control.stop", {"scope": "device"})

        # Region clipboard_capture after Stop enters reobserve_required and must NEVER
        # invoke observe() with unfiltered screenshot=True (denylist=None / exclude_window_ids=None).
        fenced = self._call_action(
            REGION,
            "clipboard_capture",
            {"denylist": ["Passwords"], "exclude_window_ids": [42]},
        )["result"]
        self.assertEqual(fenced["status"], "not_started")
        self.assertEqual(fenced["code"], "reobserve_required")
        self.assertEqual(fenced["effect"], "none")
        self.assertEqual(self.backend.calls, [])
        self.assertEqual(len(self.backend.observe_calls), 1)
        obs_call = self.backend.observe_calls[-1]
        self.assertEqual(obs_call["target"], REGION)
        self.assertEqual(obs_call["denylist"], ["passwords"])
        self.assertEqual(obs_call["exclude_window_ids"], [42])
        self.assertIs(obs_call["accessibility"], False)

        # When include_overlays=True, exclude_window_ids is stripped while denylist stays enforced.
        fenced_overlays = self._call_action(
            REGION,
            "clipboard_capture",
            {"include_overlays": True, "denylist": ["1Password"], "exclude_window_ids": [42]},
        )["result"]
        self.assertEqual(fenced_overlays["code"], "reobserve_required")
        self.assertEqual(self.backend.calls, [])
        obs_call = self.backend.observe_calls[-1]
        self.assertEqual(obs_call["denylist"], ["1password"])
        self.assertEqual(obs_call["exclude_window_ids"], [])

        # A backend whose observe() lacks filter parameters must fail closed rather than
        # leaking an unfiltered screenshot on reobserve_required.
        class LegacyObserveBackend(RecordingClipboardBackend):
            def observe(self, target, screenshot=True):
                self.observe_calls.append({"target": target, "screenshot": screenshot})
                return {"target": target}

        legacy = LegacyObserveBackend()
        self.engine.backend = legacy
        self.backend = legacy
        self._assert_refused(
            REGION,
            "clipboard_capture",
            {"denylist": ["Passwords"], "exclude_window_ids": [42]},
            "unsupported",
        )
        self.assertEqual(legacy.observe_calls, [])

        # Non-capture window actions on legacy-signature Linux/Windows backends retain their
        # original reobserve_required recovery path (never failing with unsupported on denylist).
        legacy_window = self._call_action(
            WINDOW,
            "click",
            {"x": 10, "y": 10, "denylist": ["Passwords"], "exclude_window_ids": 5},
        )["result"]
        self.assertEqual(legacy_window["status"], "not_started")
        self.assertEqual(legacy_window["code"], "reobserve_required")
        self.assertEqual(legacy_window["effect"], "none")
        self.assertEqual(len(legacy.observe_calls), 1)
        self.assertEqual(legacy.observe_calls[-1], {"target": WINDOW, "screenshot": True})

    def test_catalog_documents_clipboard_image_operations(self):
        desc, args = METHODS["desktop.action"]
        text = desc + " " + " ".join(f"{k}:{v}" for k, v in args.items())
        for token in (
            "clipboard_read",
            "has_image",
            "image_width",
            "clipboard_write",
            "image_path",
            "png_base64",
            "clipboard_capture",
            "include_overlays",
            "exclude_window_ids",
        ):
            self.assertIn(token, text)


if __name__ == "__main__":
    unittest.main()
