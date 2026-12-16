"""Additive Phase 2b contracts; runnable with unittest or pytest, without OS input."""

import http.client
import io
import json
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from amplifier_reach.catalog import METHODS
from amplifier_reach.engine import Engine, _input_requirements
from amplifier_reach.errors import AmplifierReachError

SOURCE = {"id": "window:1", "kind": "window", "pid": 101, "app": "Notes"}
DESTINATION = {"id": "window:2", "kind": "window", "pid": 102, "app": "Passwords"}
DRAG = {"from_x": 10, "from_y": 20, "to_x": 30, "to_y": 40, "end_target": DESTINATION}
HOLD = {"kind": "key", "key": "shift", "duration_ms": 50}
FEATURES = {"bounded-cross-window-drag", "leased-input-holds", "provenance-jitter-filter"}


class RecordingBackend:
    def __init__(self, modern=True):
        self.calls = []
        self.cap_calls = 0
        self.modern = modern

    def capabilities(self):
        self.cap_calls += 1
        if not self.modern:
            return {"actions": ["drag", "keys"]}
        return {"actions": ["drag", "hold"], "bounded_drag": True,
                "leased_hold": True, "provenance_jitter_filter": True}

    def targets(self):
        return [SOURCE, DESTINATION]

    def activity(self, target):
        return {"idle_seconds": 100, "desktop_idle_seconds": 100}

    def action(self, target, action, params):
        self.calls.append((target, action, params))
        return {"status": "dispatched"}

    def release_inputs(self):
        pass


class WindowsLikeBackend(RecordingBackend):
    """Legacy Windows coordinate spaces, without any Phase 2b capabilities."""

    def __init__(self):
        super().__init__(modern=False)

    def action(self, target, action, params):
        if action not in {"click", "move", "scroll", "drag"}:
            raise AssertionError("Unexpected Windows pointer action")
        if params.get("coordinate_space", "window") not in {"window", "screen"}:
            raise AssertionError("Not a legacy Windows coordinate space")
        return super().action(target, action, params)


class Phase2bInputTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="reach-phase2b-test-")
        self.backend = RecordingBackend()
        self.engine = Engine(Path(self.directory.name), self.backend, idle_seconds=0)

    def tearDown(self):
        self.engine.close()
        self.engine._loop.close()
        self.directory.cleanup()

    def call(self, action, params, **kwargs):
        return self.engine.call("desktop.action", {"target": SOURCE, "action": action,
                                                   "params": params, "wait_seconds": 0}, **kwargs)

    def refused(self, action, params, code, **kwargs):
        before = len(self.backend.calls)
        with self.assertRaises(AmplifierReachError) as raised:
            self.call(action, params, **kwargs)
        self.assertEqual(raised.exception.code, code)
        self.assertEqual(raised.exception.details.get("effect"), "none")
        self.assertEqual(len(self.backend.calls), before)

    def test_observe_only_refuses_before_native_capability_probe(self):
        for action, params in (("drag", DRAG), ("hold", HOLD), ("hold", {"duration_ms": -1})):
            with self.subTest(action=action, params=params):
                self.refused(action, params, "access_denied", access_mode="observe-only")
        self.assertEqual(self.backend.cap_calls, 0)

    def test_duration_steps_and_jitter_validation(self):
        for key, values in {
            "duration_ms": [0, -1, 49, 5001, True, 50.0, "350", None],
            "steps": [0, 1, 121, True, 20.0, None],
            "jitter_tolerance_px": [-1, 9.0, float("nan"), float("inf"), True, "2", None],
        }.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    self.refused("drag", {**DRAG, key: value}, "invalid_request")
                    if key != "steps":
                        self.refused("hold", {"kind": "mouse", "x": 10, "y": 20,
                                              "duration_ms": 50, key: value}, "invalid_request")
        self.assertEqual(self.backend.cap_calls, 0)

    def test_required_hold_fields_and_finite_coordinates(self):
        invalid = [{}, {"kind": "key", "key": "shift"}, {"kind": "key", "duration_ms": 50},
                   {"kind": "key", "key": "", "duration_ms": 50},
                   {"kind": "mouse", "x": 1, "duration_ms": 50},
                   {"kind": "mouse", "y": 1, "duration_ms": 50},
                   {"kind": "mouse", "x": float("inf"), "y": 1, "duration_ms": 50},
                   {"kind": "mouse", "x": 1, "y": True, "duration_ms": 50},
                   {"kind": "mouse", "x": 1, "y": 2, "button": "middle", "duration_ms": 50},
                   {**HOLD, "coordinate_space": "display"}, {**HOLD, "steps": 5},
                   {**HOLD, "jitter_tolerance_px": 0}]
        for params in invalid:
            with self.subTest(params=params):
                self.refused("hold", params, "invalid_request")
        for params in ({**DRAG, "coordinate_space": "display"}, {**DRAG, "end_target": "window:2"},
                       {**DRAG, "coordinate_space": "pixels"}, {**DRAG, "path": []},
                       {**DRAG, "to_x": float("nan")}, {**DRAG, "duration": 1},
                       {**DRAG, "denylist": "Passwords"}):
            with self.subTest(params=params):
                self.refused("drag", params, "invalid_request")

    def test_boundary_values_and_wire_parameters_are_preserved(self):
        for duration, steps, jitter in ((50, 2, 0), (5000, 120, 8.0), (350, 20, 2.5)):
            params = {**DRAG, "duration_ms": duration, "steps": steps, "jitter_tolerance_px": jitter}
            self.assertEqual(self.call("drag", params)["result"]["status"], "dispatched")
            self.assertEqual(self.backend.calls[-1], (SOURCE, "drag", params))
        for params in (HOLD, {"kind": "key", "key": "space", "modifiers": ["option"], "duration_ms": 5000},
                       {"kind": "mouse", "x": -100, "y": 50, "coordinate_space": "display",
                        "duration_ms": 50, "jitter_tolerance_px": 8}):
            self.call("hold", params)
            self.assertEqual(self.backend.calls[-1][2], params)

    def test_explicit_denylist_blocks_both_endpoints_in_full_computer(self):
        for params in ({**DRAG, "denylist": ["passwords.app"]},
                       {**DRAG, "denylist": ["Notes"]},
                       {**DRAG, "end_target": {**DESTINATION, "title": "Private Session"},
                        "denylist": ["title:private"]}):
            with self.subTest(params=params):
                self.refused("drag", params, "sensitive_target_redacted")
        # No implicit sign-in/password-manager blocking for existing full-computer callers.
        self.call("drag", DRAG)

    def test_legacy_windows_linux_fail_closed_only_for_new_primitives(self):
        self.backend.modern = False
        for action, params in (("hold", HOLD), ("drag", DRAG),
                               ("drag", {"x": 1, "y": 2, "to_x": 3, "to_y": 4,
                                         "coordinate_space": "display"}),
                               ("drag", {"x": 1, "y": 2, "to_x": 3, "to_y": 4,
                                         "jitter_tolerance_px": 2}),
                               ("drag", {"x": 1, "y": 2, "to_x": 3, "to_y": 4,
                                         "jitter_tolerance_px": 0}),
                               ("drag", {"x": 1, "y": 2, "to_x": 3, "to_y": 4, "steps": 20})):
            with self.subTest(action=action, params=params):
                self.refused(action, params, "unsupported")
        cap_calls = self.backend.cap_calls
        for legacy in ({"x": 1, "y": 2, "to_x": 3, "to_y": 4},
                       {"path": [{"x": 1, "y": 2}, {"x": 3, "y": 4}], "duration": 10}):
            self.call("drag", legacy)
            self.assertEqual(self.backend.calls[-1][2], legacy)
        self.assertEqual(self.backend.cap_calls, cap_calls)

    def test_windows_screen_and_window_actions_pass_through_engine_unchanged(self):
        self.backend = self.engine.backend = WindowsLikeBackend()
        for space in ("screen", "window"):
            for action in ("click", "move", "scroll", "drag"):
                params = {"coordinate_space": space, "x": 10, "y": 20}
                if action == "drag":
                    params.update(to_x=30, to_y=40, duration=0.1)
                if action == "scroll":
                    params["delta_y"] = 5
                with self.subTest(space=space, action=action):
                    self.assertEqual(self.call(action, params)["result"]["status"], "dispatched")
                    self.assertEqual(self.backend.calls[-1], (SOURCE, action, params))
        self.assertEqual(len(self.backend.calls), 8)
        self.assertEqual(self.backend.cap_calls, 0)

    def test_windows_null_params_pass_through_engine_as_empty_objects(self):
        self.backend = self.engine.backend = WindowsLikeBackend()
        for action in ("click", "move", "scroll", "drag"):
            with self.subTest(action=action):
                self.assertEqual(self.call(action, None)["result"]["status"], "dispatched")
                self.assertEqual(self.backend.calls[-1], (SOURCE, action, {}))
                self.assertEqual(_input_requirements(action, None), set())
        self.assertEqual(self.backend.cap_calls, 0)

    def test_non_drag_extensions_remain_owned_by_the_backend(self):
        for action in ("click", "move", "scroll", "keys", "accessibility"):
            params = {"coordinate_space": "screen", "duration_ms": 0, "steps": -1,
                      "jitter_tolerance_px": 999, "end_target": "backend-owned"}
            with self.subTest(action=action):
                self.call(action, params)
                self.assertEqual(self.backend.calls[-1], (SOURCE, action, params))
        self.assertEqual(self.backend.cap_calls, 0)

    def test_hold_requires_action_and_feature_not_one_or_the_other(self):
        for caps in ({"leased_hold": True, "actions": []}, {"actions": ["hold"]}):
            with patch.object(self.backend, "capabilities", return_value=caps):
                self.refused("hold", HOLD, "unsupported")

    def test_static_features_are_fast_and_never_probe_native(self):
        self.backend.input_protocol_features = tuple(FEATURES)
        with patch.object(self.backend, "capabilities", side_effect=AssertionError("native probe")):
            began = time.monotonic()
            info = self.engine.call("system.info")
            self.assertLess(time.monotonic()-began, 1)
            self.assertTrue(FEATURES <= set(info["protocol"]["features"]))
            self.assertTrue(FEATURES.isdisjoint(self.engine.call("system.info", access_mode="browser-only")["protocol"]["features"]))
        self.engine.backend = None
        with patch.object(self.engine, "native", side_effect=AssertionError("native init")):
            for system, version in (("Darwin", "13.0"), ("Darwin", "14.0"), ("Windows", ""), ("Linux", "")):
                with patch("amplifier_reach.engine.platform.system", return_value=system), patch(
                    "amplifier_reach.engine.platform.mac_ver", return_value=(version, (), "")
                ):
                    features = set(self.engine.call("system.info")["protocol"]["features"])
                    self.assertEqual(FEATURES <= features, system == "Darwin")
        self.engine.backend = self.backend

    def test_catalog_exposes_bounds_and_required_hold_duration(self):
        help_text = str(METHODS["desktop.action"])
        for word in ("hold", "end_target", "duration_ms", "steps", "jitter_tolerance_px", "50..5000", "denylist"):
            self.assertIn(word, help_text)
        self.assertEqual(_input_requirements("drag", {"x": 0, "y": 0}), set())

    def test_http_mcp_and_cli_keep_authorization_errors_and_legacy_dispatch(self):
        from amplifier_reach import cli
        from amplifier_reach.server import make_server

        class NoBrowser:
            async def close(self):
                pass

        self.engine.browser = NoBrowser()
        observer = self.engine.store.create_link("phase2b observer", mode="observe-only")
        full = self.engine.store.create_link("phase2b controller", mode="full-computer")
        self.backend.modern = False
        server = make_server(self.engine, host="127.0.0.1", port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def post(path, body, link):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                connection.request("POST", path, json.dumps(body), {
                    "Authorization": "Bearer " + link["token"], "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                })
                reply = connection.getresponse()
                return json.loads(reply.read())
            finally:
                connection.close()

        try:
            legacy = {"x": 1, "y": 2, "to_x": 3, "to_y": 4}
            for route in ("http", "mcp", "cli"):
                for link, action, args, expected in (
                    (observer, "hold", HOLD, "access_denied"),
                    (full, "hold", HOLD, "unsupported"),
                    (full, "drag", legacy, None),
                ):
                    with self.subTest(route=route, code=expected):
                        params = {"target": SOURCE, "action": action, "params": args, "wait_seconds": 0}
                        call = {"method": "desktop.action", "params": params}
                        if route == "http":
                            result = post("/call", call, link)
                        elif route == "mcp":
                            reply = post("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                 "params": {"name": "amplifier_reach_call", "arguments": call}}, link)
                            result = json.loads(reply["result"]["content"][0]["text"])
                            self.assertEqual(bool(reply["result"].get("isError")), expected is not None)
                        else:
                            out, err = io.StringIO(), io.StringIO()
                            with patch.object(cli, "AmplifierReach", return_value=self.engine.for_link(link["link_id"])):
                                with redirect_stdout(out), redirect_stderr(err):
                                    status = cli.main(["call", "desktop.action", "--params", json.dumps(params)])
                            self.assertEqual(status, 1 if expected else 0)
                            result = json.loads(err.getvalue() if expected else out.getvalue())
                        if expected:
                            self.assertEqual(result["error"]["code"], expected)
                            self.assertEqual(result["error"]["details"]["effect"], "none")
                        else:
                            self.assertEqual(result["result"]["status"], "dispatched")
            self.assertEqual(len(self.backend.calls), 3)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)
            self.assertFalse(thread.is_alive())


if __name__ == "__main__":
    unittest.main()
