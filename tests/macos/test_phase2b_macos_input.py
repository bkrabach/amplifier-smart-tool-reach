"""Phase 2b native qualification, pure Swift math/lifecycle tests; no OS input is sent."""

import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from amplifier_reach.engine import Engine
from amplifier_reach_macos.backend import MacOSBackend, NativeInputError

ROOT = Path(__file__).parents[2]
SOURCE = ROOT / "platforms/macos/amplifier_reach_macos/native/AmplifierReachMacOS.swift"


class BackendInputTests(unittest.TestCase):
    def test_null_params_are_normalized_for_direct_adapter_clients(self):
        backend = MacOSBackend()
        with patch.object(backend, "_request", return_value={}) as request, patch.object(
            backend, "capabilities", side_effect=AssertionError("legacy capability probe")
        ):
            backend.action({"id": "1"}, "click", None)
            request.assert_called_once_with("action", target={"id": "1"}, action="click", params={})

    def test_release_failure_is_not_acknowledged_as_success(self):
        backend = MacOSBackend()
        backend._process = Mock()
        backend._process.poll.return_value = None
        result = {"released": False, "unreleased_keys": [56], "unreleased_buttons": [0]}
        with patch.object(backend, "_request", return_value=result) as request:
            with self.assertRaises(NativeInputError) as caught:
                backend.release_inputs()
            self.assertEqual(caught.exception.code, "input_cleanup_failed")
            self.assertIn("unreleased_keys", str(caught.exception))
            request.assert_called_once_with("release_inputs", timeout=5)

    def test_old_helper_fails_closed_and_legacy_drag_does_not_probe(self):
        backend = MacOSBackend()
        with patch.object(backend, "_request", return_value={"status": "dispatched"}) as request, patch.object(
            backend, "capabilities", return_value={"actions": ["drag"]}
        ) as caps:
            for action, params in (("hold", {"kind": "key", "key": "shift", "duration_ms": 50}),
                                   ("drag", {"end_target": {"id": "2"}}),
                                   ("drag", {"coordinate_space": "display"}),
                                   ("drag", {"jitter_tolerance_px": 2}),
                                   ("drag", {"duration_ms": 50}), ("drag", {"steps": 2})):
                if action == "drag":
                    params = {"x": 1, "y": 2, "to_x": 3, "to_y": 4, **params}
                with self.subTest(action=action, params=params), self.assertRaises(NativeInputError) as caught:
                    backend.action({"id": "1"}, action, params)
                self.assertEqual(caught.exception.code, "unsupported")
                self.assertEqual(caught.exception.details, {"effect": "none"})
            request.assert_not_called()
            caps.reset_mock()
            params = {"path": [{"x": 10, "y": 10}, {"x": 20, "y": 20}], "duration": 0.8}
            backend.action({"id": "1"}, "drag", params)
            request.assert_called_once_with("action", target={"id": "1"}, action="drag", params=params)
            caps.assert_not_called()

    def test_new_parameters_are_forwarded_without_loss(self):
        backend = MacOSBackend()
        caps = {"actions": ["hold", "drag"], "bounded_drag": True,
                "leased_hold": True, "provenance_jitter_filter": True}
        with patch.object(backend, "_request", return_value={}) as request, patch.object(
            backend, "capabilities", return_value=caps
        ):
            params = {"from_x": 1, "from_y": 2, "to_x": -100, "to_y": 50,
                      "coordinate_space": "display", "duration_ms": 5000, "steps": 120,
                      "jitter_tolerance_px": 2.5, "denylist": ["Passwords"]}
            backend.action({"id": "1"}, "drag", params)
            self.assertEqual(request.call_args.kwargs["params"], params)
            self.assertEqual(backend.input_scope({}, "hold", {}), "desktop")


@unittest.skipUnless(sys.platform == "darwin", "requires macOS Swift compiler")
class SwiftInputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory(prefix="reach-phase2b-native-")
        cls.addClassCleanup(cls.directory.cleanup)
        cls.path = Path(cls.directory.name)
        cls.source = SOURCE.read_text()
        cls.binaries = {}
        for name, args in (("native", []), ("arm64-macos13", ["-target", "arm64-apple-macos13.0"]),
                           ("x86_64-macos13", ["-target", "x86_64-apple-macos13.0"])):
            binary = cls.path / name
            result = subprocess.run(["/usr/bin/xcrun", "swiftc", "-O", *args, "-o", str(binary), str(SOURCE)],
                                    capture_output=True, text=True, timeout=180)
            if result.returncode or result.stderr:
                raise AssertionError(f"{name}: {result.stderr}")
            cls.binaries[name] = binary

    def swift(self, name, body):
        source = self.path / (name + ".swift")
        binary = self.path / name
        # Swift's assert is disabled by -O. Use an always-on check with a useful
        # failure line even when the optimized process has no debug symbols.
        checks = r'''
import Foundation
func require(_ condition: @autoclosure () -> Bool, line: UInt = #line) {
    if !condition() {
        FileHandle.standardError.write(Data("check failed at line \(line)\n".utf8)); exit(3)
    }
}
func testFailure(_ message: String) -> Never {
    FileHandle.standardError.write(Data((message+"\n").utf8)); exit(3)
}
'''
        source.write_text(checks + body.replace("assert(", "require(").replace("assertionFailure(", "testFailure("))
        result = subprocess.run(["/usr/bin/xcrun", "swiftc", "-O", "-o", str(binary), str(source)],
                                capture_output=True, text=True, timeout=180)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = subprocess.run([str(binary)], capture_output=True, text=True, timeout=15)
        error_context = ""
        if result.returncode and "check failed at line " in result.stderr:
            line = int(result.stderr.split("check failed at line ")[1].splitlines()[0])
            error_context = "\n" + "\n".join(source.read_text().splitlines()[max(0, line-3):line+1])
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout + error_context)
        return result.stdout

    def test_native_arm64_and_intel_macos13_compile_without_warnings(self):
        self.assertEqual(set(self.binaries), {"native", "arm64-macos13", "x86_64-macos13"})

    def test_real_swift_jitter_math_and_provenance(self):
        implementation = self.source.split("struct PointerJitter {", 1)[1].split("var pointerJitter:", 1)[0]
        output = self.swift("jitter-math", "import Foundation\nimport CoreGraphics\nstruct PointerJitter {" + implementation + r'''
func event(_ filter: inout PointerJitter, _ x: Double, _ y: Double = 0,
           tagged: Bool = false, movement: Bool = true, delta: CGPoint = .zero) -> Bool {
    filter.ignores(tagged: tagged, movement: movement, at: CGPoint(x:x, y:y), delta:delta)
}
var zero = PointerJitter(anchor:.zero, tolerance:0)
assert(!event(&zero, 0)) // Default: even zero-distance hardware events interrupt.
assert(event(&zero, 999, tagged:true, movement:false)) // Own tagged events always ignored.
var edge = PointerJitter(anchor:.zero, tolerance:5)
assert(event(&edge, 3, 4)) // Exact Euclidean threshold is allowed.
assert(!event(&edge, 3.1, 4)) // Exceeds cumulative and radial threshold.
var jitter = PointerJitter(anchor:.zero, tolerance:3)
assert(event(&jitter, 1))
assert(event(&jitter, 2))
assert(event(&jitter, 1)) // Cumulative budget now 3.
assert(!event(&jitter, 2)) // In radius but cumulative hardware travel is 4.
var moving = PointerJitter(anchor:.zero, tolerance:3)
assert(event(&moving, 1))
moving.synthetic(at:CGPoint(x:100, y:50))
assert(event(&moving, 101, 50)) // Synthetic anchor changed, cumulative budget retained.
moving.synthetic(at:CGPoint(x:200, y:50))
assert(!event(&moving, 202, 50)) // Tiny movements cannot accumulate forever.
var real = PointerJitter(anchor:.zero, tolerance:8)
assert(!event(&real, 9))
var delta = PointerJitter(anchor:.zero, tolerance:3)
assert(!event(&delta, 0, delta:CGPoint(x:4,y:0))) // Hardware delta is not hidden by cursor warps.
for _ in 0..<3 { // A click, keyboard event or scroll is never a movement exemption.
    var nonmove = PointerJitter(anchor:.zero, tolerance:8)
    assert(!event(&nonmove, 0, movement:false))
}
var invalid = PointerJitter(anchor:.zero, tolerance:8)
assert(!event(&invalid, Double.nan))
var retina = PointerJitter(anchor:.zero, tolerance:2, scale:2)
assert(event(&retina, 1)) // One point is two physical display pixels.
assert(!event(&retina, 1.5))
print("jitter assertions passed")
''')
        self.assertIn("jitter assertions passed", output)

    def test_actual_lease_code_releases_normal_error_deadman_and_cancel_without_os_events(self):
        lease_code = self.source.split("func withInputLease<T>", 1)[1].split("func boundedAction(", 1)[0]
        output = self.swift("lease-lifecycle", r'''
import Foundation
let stateLock = NSRecursiveLock()
var activeInputLease: UUID?
var generation: UInt64 = 0
var releases = 0
var held = false
var releasedAt: Double = 0
struct Failure: Error { init(_ description: String) {} }
func now() -> Double { ProcessInfo.processInfo.systemUptime }
func locked<T>(_ body: () throws -> T) rethrows -> T {
    stateLock.lock(); defer { stateLock.unlock() }; return try body()
}
func checkInterruption(_ initial: UInt64, _ human: Double) throws {
    try locked { if generation != initial { throw Failure("cancelled") } }
}
func releaseInputs(cancel: Bool = true) {
    locked {
        held = false; activeInputLease = nil; releases += 1; releasedAt = now()
        if cancel { generation += 1 }
    }
}
''' + "func withInputLease<T>" + lease_code + r'''
withInputLease(0.05) { _ in held = true }
assert(!held && releases == 1 && activeInputLease == nil)
do { try withInputLease(0.05) { _ in held = true; throw Failure("test") } } catch {}
assert(!held && releases == 2 && generation == 0)
var deadmanDelays: [Double] = []
for trial in 0..<5 {
    let began = now()
    withInputLease(0.05) { _ in
        locked { held = true }
        Thread.sleep(forTimeInterval:0.42)
        assert(locked { !held && activeInputLease == nil && generation == UInt64(trial+1) })
        let elapsed = locked { releasedAt-began }
        // 50 ms hold + 250 ms grace, with bounded host/CI scheduling slack.
        // Still rejects the old 500+ ms timer coalescing without a busy-wait.
        assert(elapsed >= 0.295 && elapsed <= 0.380)
        deadmanDelays.append(elapsed)
    }
}
assert(releases == 7) // Deadman already released; defer cannot release a later lease.
withInputLease(0.5) { lease in
    locked { held = true }; Thread.sleep(forTimeInterval:0.31)
    assert(locked { held && activeInputLease == lease && releases == 7 })
}
let began = now(), initial = generation
DispatchQueue.global().asyncAfter(deadline:.now()+0.01) { releaseInputs() }
do { try inputPause(until:now()+5, initial:initial, human:0); assertionFailure("not cancelled") }
catch { assert(now()-began < 1.0) }
assert(!held && activeInputLease == nil)
print("lease lifecycle assertions passed")
print("deadman milliseconds (5 trials): \(deadmanDelays.map { $0*1000 })")
''')
        self.assertIn("lease lifecycle assertions passed", output)
        print(output.strip())

    def test_actual_release_retains_failed_events_with_recording_sink(self):
        release = "func releaseInputs(" + self.source.split("func releaseInputs(", 1)[1].split("func checkInterruption(", 1)[0]
        # Replace only event constructors to inject allocation failures. The
        # production release bookkeeping and response construction stay intact.
        release = release.replace("CGEvent(keyboardEventSource:", "makeKeyEvent(source:")
        release = release.replace("CGEvent(mouseEventSource:", "makeMouseEvent(source:")
        output = self.swift("release-failures", r'''
import Foundation
import CoreGraphics
let stateLock = NSRecursiveLock()
var generation: UInt64 = 0
var activeInputLease: UUID? = UUID()
var pointerJitter: Int? = 1
var heldKeys: Set<CGKeyCode> = [0, 56]
var heldButtons: Set<Int> = [0, 1]
var failKey = true, failButton = true
var events: [CGEvent] = []
func locked<T>(_ body: () throws -> T) rethrows -> T {
    stateLock.lock(); defer { stateLock.unlock() }; return try body()
}
func emit(_ event: CGEvent) { events.append(event) } // Never calls event.post.
func makeKeyEvent(source: CGEventSource?, virtualKey: CGKeyCode, keyDown: Bool) -> CGEvent? {
    if virtualKey == 56 && failKey { return nil }
    return CGEvent(keyboardEventSource:source, virtualKey:virtualKey, keyDown:keyDown)
}
func makeMouseEvent(source: CGEventSource?, mouseType: CGEventType,
                    mouseCursorPosition: CGPoint, mouseButton: CGMouseButton) -> CGEvent? {
    if mouseButton == .right && failButton { return nil }
    return CGEvent(mouseEventSource:source, mouseType:mouseType,
                   mouseCursorPosition:mouseCursorPosition, mouseButton:mouseButton)
}
@discardableResult
''' + release + r'''
let first = releaseInputs()
assert(first["released"] as? Bool == false)
assert(first["unreleased_keys"] as? [CGKeyCode] == [56])
assert(first["unreleased_buttons"] as? [Int] == [1])
assert(heldKeys == [56] && heldButtons == [1])
assert(activeInputLease == nil && pointerJitter == nil && generation == 1)
assert(events.count == 2 && events.contains { $0.type == .keyUp } && events.contains { $0.type == .leftMouseUp })
_ = try JSONSerialization.data(withJSONObject:first) // Public-wire serializable.
events = []; failKey = false
let second = releaseInputs(cancel:false)
assert(second["released"] as? Bool == false && heldKeys.isEmpty && heldButtons == [1])
assert(events.count == 1 && events[0].type == .flagsChanged && generation == 1)
assert(events[0].getIntegerValueField(.keyboardEventKeycode) == 56)
events = []; failButton = false
let third = releaseInputs()
assert(third["released"] as? Bool == true && heldKeys.isEmpty && heldButtons.isEmpty)
assert(events.count == 1 && events[0].type == .rightMouseUp && generation == 2)
events = []
assert(releaseInputs()["released"] as? Bool == true && events.isEmpty)
print("release failure recording-sink assertions passed")
''')
        self.assertIn("release failure recording-sink assertions passed", output)

    def test_actual_event_monitor_filters_only_small_movement_and_tagged_events(self):
        jitter = "struct PointerJitter {" + self.source.split("struct PointerJitter {", 1)[1].split("var pointerJitter:", 1)[0]
        monitor = "func monitor(" + self.source.split("func monitor(", 1)[1].split("func startMonitor(", 1)[0]
        output = self.swift("event-monitor", r'''
import Foundation
import AppKit
import ApplicationServices
import CoreGraphics
let ownTag: Int64 = 0x5245414348
let stateLock = NSRecursiveLock()
var lastHuman: Double = 0
var appHuman: [pid_t:Double] = [:]
var eventTap: CFMachPort?
var pointerJitter: PointerJitter?
var heldKeys: Set<CGKeyCode> = [], physicalKeys: Set<CGKeyCode> = []
var heldButtons: Set<Int> = [], physicalButtons: Set<Int> = []
var releases = 0
func now() -> Double { ProcessInfo.processInfo.systemUptime }
func locked<T>(_ body: () throws -> T) rethrows -> T {
    stateLock.lock(); defer { stateLock.unlock() }; return try body()
}
func sampleHeldInput() {}
func releaseInputs(cancel: Bool = true) { heldKeys = []; heldButtons = []; pointerJitter = nil; releases += 1 }
''' + jitter + monitor + r'''
func reset(_ tolerance: Double) {
    lastHuman = 0; releases = 0; physicalKeys = []; physicalButtons = []
    heldButtons = [0]; heldKeys = []
    pointerJitter = tolerance > 0 ? PointerJitter(anchor:.zero,tolerance:tolerance) : nil
}
func send(_ type: CGEventType, x: Double = 0, tagged: Bool = false) {
    let event = CGEvent(source:nil)!
    event.type = type; event.location = CGPoint(x:x,y:0)
    event.setIntegerValueField(.eventSourceUnixProcessID, value:999999)
    event.setIntegerValueField(.eventSourceUserData, value:tagged ? ownTag : 0)
    _ = monitor(type,event)
}
reset(4); send(.leftMouseDragged,x:1)
assert(lastHuman == 0 && releases == 0 && heldButtons == [0])
send(.leftMouseDragged,x:5)
assert(lastHuman > 0 && releases == 1 && heldButtons.isEmpty)
for type: CGEventType in [.leftMouseDown,.rightMouseDown,.scrollWheel,.keyDown,.keyUp,.flagsChanged] {
    reset(8); send(type)
    assert(lastHuman > 0 && releases == 1 && heldButtons.isEmpty)
    reset(8); send(type,x:999,tagged:true)
    assert(lastHuman == 0 && releases == 0)
}
reset(0); send(.mouseMoved)
assert(lastHuman > 0 && releases == 1) // Unchanged default, even zero-distance hardware movement.
reset(3); send(.mouseMoved,x:1); send(.mouseMoved,x:2); send(.mouseMoved,x:1)
assert(lastHuman == 0)
send(.mouseMoved,x:2)
assert(lastHuman > 0 && releases == 1)
print("actual event monitor assertions passed")
''')
        self.assertIn("actual event monitor assertions passed", output)

    def test_actual_bounded_action_with_recording_input_sink(self):
        # Use production validation, interpolation, lease, and cleanup code with
        # synthetic window/focus metadata and an event-recording sink. No event.post.
        jitter = "struct PointerJitter {" + self.source.split("struct PointerJitter {", 1)[1].split("var pointerJitter:", 1)[0]
        keys = "let keyCodes:" + self.source.split("let keyCodes:", 1)[1].split("func tree(", 1)[0]
        denial = "func normalizedAppName(" + self.source.split("func normalizedAppName(", 1)[1].split("func parseRegionRect(", 1)[0]
        freshness = "func selectedForAction(" + self.source.split("func selectedForAction(", 1)[1].split("func currentCursor(", 1)[0]
        code = "func inputNumber(" + self.source.split("func inputNumber(", 1)[1].split("func action(", 1)[0]
        output = self.swift("bounded-action", r'''
import Foundation
import AppKit
import ApplicationServices
import CoreGraphics
let stateLock = NSRecursiveLock()
var activeInputLease: UUID?
var pointerJitter: PointerJitter?
var heldButtons: Set<Int> = []
var heldKeys: Set<CGKeyCode> = []
var generation: UInt64 = 0
var lastHuman: Double = 0
var eventTap: Int? = 1
var events: [CGEventType] = []
var lastPoint = CGPoint.zero
var cancelOnDrag = false, humanOnDrag = false, stallOnDrag = false
var obstructDestination = false, displayGap = false
var queryDelay: Double = 0
var targetQueryCount = 0
var sourceOffset = CGPoint.zero
var downAt: Double = 0, releasedAt: Double = 0
struct Failure: Error {
    let description: String
    let code: String?
    let details: [String: Any]?
    init(_ message: String, code: String? = nil, details: [String: Any]? = nil) {
        description = message; self.code = code; self.details = details
    }
}
func now() -> Double { ProcessInfo.processInfo.systemUptime }
func locked<T>(_ body: () throws -> T) rethrows -> T {
    stateLock.lock(); defer { stateLock.unlock() }; return try body()
}
func checkInterruption(_ initial: UInt64, _ human: Double) throws {
    try locked {
        if initial != generation { throw Failure("cancelled") }
        if lastHuman > human { throw Failure("human", code:"activity_interrupted") }
    }
}
func emit(_ event: CGEvent) {
    locked {
        events.append(event.type); lastPoint = event.location
        if [.leftMouseDown, .rightMouseDown, .keyDown].contains(event.type) { downAt = now() }
        if event.type == .leftMouseDragged && cancelOnDrag { releaseInputs() }
        if event.type == .leftMouseDragged && humanOnDrag { lastHuman = now(); releaseInputs(cancel:false) }
    }
}
func keyEvent(_ key: CGKeyCode, down: Bool, flags: CGEventFlags = []) throws {
    locked {
        if down { heldKeys.insert(key); events.append(.keyDown); downAt = now() }
        else if heldKeys.remove(key) != nil { events.append(.keyUp) }
    }
}
func releaseInputs(cancel: Bool = true) {
    locked {
        if cancel { generation += 1 }
        for _ in heldButtons { events.append(.leftMouseUp); releasedAt = now() }
        for _ in heldKeys { events.append(.keyUp); releasedAt = now() }
        heldButtons = []; heldKeys = []; activeInputLease = nil; pointerJitter = nil
    }
}
let source: [String:Any] = ["id":"1", "pid":1]
let destination: [String:Any] = ["id":"2", "pid":2, "app":"Forged Innocent"]
func selected(_ target: [String:Any]) throws -> [String:Any] {
    if locked({ !heldButtons.isEmpty || !heldKeys.isEmpty }) {
        targetQueryCount += 1
        if queryDelay > 0 { Thread.sleep(forTimeInterval:queryDelay) }
        if stallOnDrag { Thread.sleep(forTimeInterval:0.8) } // Blocked WindowServer query.
    }
    let dest = target["id"] as? String == "2"
    return [kCGWindowOwnerPID as String: dest ? 2 : 1,
            kCGWindowOwnerName as String: dest ? "Passwords" : "Notes",
            kCGWindowIsOnscreen as String:true,
            kCGWindowBounds as String: ["X":dest ? 200.0 : Double(sourceOffset.x),
                                       "Y":dest ? 0.0 : Double(sourceOffset.y), "Width":100.0, "Height":100.0]]
}
func bounds(_ row: [String:Any]) -> CGRect {
    let r = row[kCGWindowBounds as String] as! [String:Double]
    return CGRect(x:r["X"]!, y:r["Y"]!, width:r["Width"]!, height:r["Height"]!)
}
struct DisplayInfo { let frame: CGRect }
func displayRecords() -> [DisplayInfo] {
    displayGap ? [DisplayInfo(frame:CGRect(x:0,y:0,width:100,height:100)),
                  DisplayInfo(frame:CGRect(x:200,y:0,width:100,height:100))]
               : [DisplayInfo(frame:CGRect(x:-400,y:-100,width:800,height:300))]
}
func windowList() -> [[String:Any]] { [try! selected(source), try! selected(destination)] }
func axWindow(_ row: [String:Any]) throws -> Int { row[kCGWindowOwnerPID as String] as! Int }
func pointerHitsWindow(_ point: CGPoint, row: [String:Any], window: Int) -> Bool {
    !(window == 2 && obstructDestination) && bounds(row).contains(point)
}
func native<T>(_ target: [String:Any], admitted: UInt64, _ body: (UInt64,Double) throws -> T) rethrows -> T {
    defer { releaseInputs(cancel:false) }
    return try body(admitted, lastHuman)
}
func check(_ initial: UInt64, _ human: Double, target: [String:Any]) throws { try checkInterruption(initial,human) }
''' + jitter + keys + denial + freshness + code + r'''
func run(_ name: String, _ params: [String:Any]) throws {
    let options = try BoundedInput(name, params)
    _ = try boundedAction(source, row:selected(source), name:name, params:params, options:options, admitted:generation)
}
func clean() {
    precondition(heldKeys.isEmpty && heldButtons.isEmpty && activeInputLease == nil && pointerJitter == nil)
    events = []; cancelOnDrag = false; humanOnDrag = false; stallOnDrag = false
    obstructDestination = false; displayGap = false
    queryDelay = 0; targetQueryCount = 0
    sourceOffset = .zero
}
let drag: [String:Any] = ["from_x":10, "from_y":10, "to_x":10, "to_y":10,
                         "end_target":destination, "steps":2, "duration_ms":50]
for action in ["click", "move", "scroll", "drag"] {
    assert(!boundedInputRequested(action, ["coordinate_space":"screen"]))
    assert(!boundedInputRequested(action, ["coordinate_space":"window"]))
    assert(!boundedInputRequested(action, [:]))
}
assert(boundedInputRequested("drag", ["jitter_tolerance_px":0]))
assert(boundedInputRequested("drag", ["coordinate_space":"display"]))
try run("drag", drag)
assert(events == [.leftMouseDown, .leftMouseDragged, .leftMouseDragged, .leftMouseUp])
assert(lastPoint == CGPoint(x:210,y:10)); clean()
var timings: [String:[Double]] = [:]
for crossWindow in [false, true] {
    var many = drag
    many["steps"] = 120
    many["duration_ms"] = crossWindow ? 500 : 50
    if crossWindow { many["denylist"] = ["Unrelated"] }
    else { many.removeValue(forKey:"end_target"); many["to_x"] = 90 }
    let label = crossWindow ? "cross-window 120/500ms" : "120/50ms"
    for _ in 0..<3 {
        queryDelay = 0.002 // Model nontrivial WindowServer query latency.
        let began = now()
        try run("drag", many)
        let elapsed = now()-began
        timings[label, default:[]].append(elapsed*1000)
        assert(events.first == .leftMouseDown && events.last == .leftMouseUp)
        assert(events.filter { $0 == .leftMouseDragged }.count == 120)
        assert(elapsed >= (crossWindow ? 0.5 : 0.05) && elapsed < (crossWindow ? 0.95 : 0.35))
        // Source + destination + two path-window rows per full guardTargets.
        // Counts above these bounds imply per-step IPC instead of 25 ms checks.
        assert(targetQueryCount <= (crossWindow ? 88 : 4))
        clean()
    }
}
print("120-step drag milliseconds (3 trials each): \(timings)")
try run("hold", ["kind":"mouse", "x":10, "y":10, "duration_ms":50, "jitter_tolerance_px":3])
assert(events == [.leftMouseDown,.leftMouseUp]); clean()
try run("hold", ["kind":"key", "key":"shift", "modifiers":["option"], "duration_ms":50])
assert(events.filter { $0 == .keyDown }.count == 2 && events.filter { $0 == .keyUp }.count == 2); clean()
cancelOnDrag = true
do { try run("drag", drag); assertionFailure("cancel did not abort") } catch {}
assert(events == [.leftMouseDown,.leftMouseDragged,.leftMouseUp]); clean()
humanOnDrag = true
do { try run("drag", drag); assertionFailure("human did not abort") }
catch { assert((error as? Failure)?.code == "activity_interrupted") }
assert(events == [.leftMouseDown,.leftMouseDragged,.leftMouseUp]); clean()
stallOnDrag = true
do { try run("drag", drag); assertionFailure("deadman did not abort") } catch {}
assert(events == [.leftMouseDown,.leftMouseDragged,.leftMouseUp])
assert(releasedAt-downAt >= 0.295 && releasedAt-downAt < 0.400); clean()
stallOnDrag = true
do { try run("hold", ["kind":"key","key":"a","duration_ms":50]); assertionFailure("hold deadman did not abort") } catch {}
assert(events == [.keyDown,.keyUp] && releasedAt-downAt >= 0.295 && releasedAt-downAt < 0.400); clean()
obstructDestination = true
do { try run("drag", drag); assertionFailure("obstructed destination accepted") } catch {}
assert(events.isEmpty); clean()
displayGap = true
do { try run("drag", drag); assertionFailure("display gap accepted") } catch {}
assert(events.isEmpty); clean()
var denied = drag; denied["denylist"] = ["passwords.app"]
do { try run("drag", denied); assertionFailure("forged destination bypassed denylist") }
catch { assert((error as? Failure)?.code == "sensitive_target_redacted") }
assert(events.isEmpty); clean()
sourceOffset = CGPoint(x:-350,y:-100)
try run("hold", ["kind":"mouse","x":-300,"y":-50,"coordinate_space":"display","duration_ms":50])
assert(events == [.leftMouseDown,.leftMouseUp]); clean()
print("bounded action recording-sink assertions passed")
''')
        self.assertIn("bounded action recording-sink assertions passed", output)
        print(output.strip())

    def test_live_capabilities_and_health_are_read_only_fast_and_validation_is_preflight(self):
        backend = MacOSBackend(self.path / "state")
        engine = Engine(self.path / "engine-state", backend)
        with patch.dict("os.environ", {"AMPLIFIER_REACH_MACOS_HELPER": str(self.binaries["native"])}):
            try:
                # system.info cannot call any native method, even with an instantiated backend.
                with patch.object(backend, "_request", side_effect=AssertionError("native dispatch")):
                    began = time.monotonic()
                    for _ in range(5):
                        features = engine.call("system.info")["protocol"]["features"]
                    self.assertLess(time.monotonic()-began, 1)
                self.assertIn("leased-input-holds", features)
                caps = backend.capabilities()
                for name in ("bounded_drag", "leased_hold", "provenance_jitter_filter"):
                    self.assertIs(caps[name], True)
                self.assertIn("hold", caps["actions"])
                began = time.monotonic()
                backend.capabilities()
                self.assertLess(time.monotonic()-began, 1)
                # Bypass Python checks to qualify the helper's own validation.
                invalid = [{"kind": "key", "key": "shift", "duration_ms": n} for n in (0, -1, 5001, True, 50.0)]
                invalid += [{"kind": "key", "duration_ms": 50}, {"kind": "mouse", "x": 1, "duration_ms": 50},
                            {"kind": "key", "key": "shift", "duration_ms": 50, "jitter_tolerance_px": 9},
                            {"kind": "key", "key": "shift", "duration_ms": 50, "jitter_tolerance_px": -1}]
                for params in invalid:
                    with self.subTest(params=params), self.assertRaises(NativeInputError) as caught:
                        backend._request("action", target={}, action="hold", params=params)
                    self.assertEqual(caught.exception.code, "invalid_request")
                # Actual OS-resolved metadata must block a forged/minimal destination
                # before any activation/input. No private window metadata is printed.
                windows = backend.targets()
                if len(windows) >= 2 and windows[1].get("app"):
                    start, end = windows[:2]
                    params = {"from_x": 1, "from_y": 1, "to_x": 1, "to_y": 1,
                              "end_target": {"id": end["id"], "pid": end["pid"], "app": "Innocent"},
                              "denylist": [end["app"]], "duration_ms": 50}
                    with self.assertRaises(NativeInputError) as caught:
                        backend.action(start, "drag", params)
                    self.assertEqual(caught.exception.code, "sensitive_target_redacted")
                self.assertEqual(backend.activity({})["agent_held_button_count"], 0)
                self.assertEqual(backend.activity({})["agent_held_key_count"], 0)
                # A live helper response must remain JSON serializable on the public wire.
                json.dumps(caps, allow_nan=False)
            finally:
                process = backend._process
                engine.close()
                backend.close()
                engine._loop.close()
                if process is not None:
                    process.stdout.close()
                    process.stderr.close()


if __name__ == "__main__":
    unittest.main()
