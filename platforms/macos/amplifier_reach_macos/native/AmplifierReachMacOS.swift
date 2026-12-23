import Foundation
import AppKit
import ApplicationServices
import Carbon
import CoreGraphics
import CryptoKit
import ImageIO
import ScreenCaptureKit

// A small, model-free JSON-lines helper. Native events are tagged so its own
// input never masquerades as a person. No browser automation dependency.
let ownTag: Int64 = 0x5245414348
let stateLock = NSRecursiveLock()
let inputLock = NSLock()
let outputLock = NSLock()
private let clipboardLock = NSLock()
var generation: UInt64 = 0
var lastHuman = ProcessInfo.processInfo.systemUptime
var appHuman: [pid_t: Double] = [:]
var eventTap: CFMachPort?
var heldKeys: Set<CGKeyCode> = []
var heldButtons: Set<Int> = []
var activeInputLease: UUID?
// Pure geometry, deliberately independent of CGEvent so tests exercise the real
// filter without posting OS input. The cumulative budget never resets on a
// synthetic move: repeated sub-threshold hardware movement cannot drift forever.
struct PointerJitter {
    var anchor: CGPoint
    let tolerance: Double
    var scale: Double = 1
    var cumulative: Double = 0
    var lastPhysical: CGPoint?
    mutating func synthetic(at point: CGPoint, scale: Double? = nil) {
        anchor = point
        lastPhysical = nil
        if let scale { self.scale = scale }
    }
    mutating func ignores(tagged: Bool, movement: Bool, at point: CGPoint, delta: CGPoint) -> Bool {
        if tagged { return true }
        guard tolerance > 0, movement, point.x.isFinite, point.y.isFinite,
              delta.x.isFinite, delta.y.isFinite else { return false }
        let previous = lastPhysical ?? anchor
        cumulative += max(hypot(delta.x, delta.y), hypot(point.x-previous.x, point.y-previous.y)*scale)
        lastPhysical = point
        return hypot(point.x-anchor.x, point.y-anchor.y)*scale <= tolerance && cumulative <= tolerance
    }
}
var pointerJitter: PointerJitter?
// Separate physical state from input emitted by this helper. A quiet held key
// or button is still a person using the desktop, regardless of elapsed time.
var physicalKeys: Set<CGKeyCode> = []
var physicalButtons: Set<Int> = []
var references: [String: (AXUIElement, String)] = [:]

struct Failure: Error, CustomStringConvertible {
    let description: String
    let code: String?
    let details: [String: Any]?
    init(_ message: String, code: String? = nil, details: [String: Any]? = nil) {
        description = message
        self.code = code
        self.details = details
    }
}
func locked<T>(_ body: () throws -> T) rethrows -> T {
    stateLock.lock(); defer { stateLock.unlock() }; return try body()
}
func now() -> Double { ProcessInfo.processInfo.systemUptime }
func attr(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
    var value: CFTypeRef?
    return AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success ? value : nil
}
func textAttr(_ element: AXUIElement, _ name: String) -> String? { attr(element, name) as? String }
func children(_ element: AXUIElement) -> [AXUIElement] { attr(element, kAXChildrenAttribute) as? [AXUIElement] ?? [] }
func position(_ element: AXUIElement) -> CGPoint? {
    guard let raw = attr(element, kAXPositionAttribute), CFGetTypeID(raw) == AXValueGetTypeID() else { return nil }
    var value = CGPoint.zero
    return AXValueGetValue(raw as! AXValue, .cgPoint, &value) ? value : nil
}
func size(_ element: AXUIElement) -> CGSize? {
    guard let raw = attr(element, kAXSizeAttribute), CFGetTypeID(raw) == AXValueGetTypeID() else { return nil }
    var value = CGSize.zero
    return AXValueGetValue(raw as! AXValue, .cgSize, &value) ? value : nil
}
func windowList() -> [[String: Any]] {
    // An app's modal dialog can move from the normal level to the modal-panel
    // level when activated without changing its window or process identity.
    let levels = [Int(CGWindowLevelForKey(.normalWindow)), Int(CGWindowLevelForKey(.modalPanelWindow))]
    return (CGWindowListCopyWindowInfo([.optionAll, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] ?? [])
        .filter { levels.contains($0[kCGWindowLayer as String] as? Int ?? -1) && ($0[kCGWindowOwnerPID as String] as? Int ?? 0) > 0 }
}
func bounds(_ row: [String: Any]) -> CGRect {
    guard let raw = row[kCGWindowBounds as String] as? [String: Any] else { return .zero }
    return CGRect(x: raw["X"] as? Double ?? 0, y: raw["Y"] as? Double ?? 0,
                  width: raw["Width"] as? Double ?? 0, height: raw["Height"] as? Double ?? 0)
}
func rectJSON(_ r: CGRect) -> [String: Any] { ["x": r.minX, "y": r.minY, "width": r.width, "height": r.height] }
func targetID(_ target: [String: Any]) -> String { String(describing: target["id"] ?? "") }
func selected(_ target: [String: Any]) throws -> [String: Any] {
    let id = target["window_id"] as? Int ?? Int(targetID(target).replacingOccurrences(of: "macos:window:", with: ""))
    guard let id, let row = windowList().first(where: { ($0[kCGWindowNumber as String] as? Int) == id }) else {
        throw Failure("Selected macOS window no longer exists; select a current target")
    }
    let pid = row[kCGWindowOwnerPID as String] as? Int ?? 0
    guard let expected = target["pid"] as? Int, expected == pid else {
        throw Failure("Selected window's process identity changed; refresh targets")
    }
    if let expectedStart = target["process_started"] as? Double {
        guard NSRunningApplication(processIdentifier: pid_t(pid))?.launchDate?.timeIntervalSince1970 == expectedStart else {
            throw Failure("Selected process restarted; refresh targets")
        }
    }
    return row
}
func selectedForAction(_ target: [String: Any]) throws -> [String: Any] {
    do {
        return try selected(target)
    } catch let failure as Failure where failure.code == nil {
        throw Failure(failure.description, code: "stale_observation", details: ["effect": "none", "reason": "window_closed"])
    }
}
func checkWindowSizeMatches(_ row: [String: Any], target: [String: Any]) throws {
    guard let geom = target["geometry"] as? [String: Any],
          let expectedWidth = (geom["width"] as? NSNumber)?.doubleValue,
          let expectedHeight = (geom["height"] as? NSNumber)?.doubleValue,
          expectedWidth.isFinite, expectedHeight.isFinite, expectedWidth > 0, expectedHeight > 0 else {
        return
    }
    let current = bounds(row)
    if abs(Double(current.width) - expectedWidth) > 2.0 || abs(Double(current.height) - expectedHeight) > 2.0 {
        throw Failure(
            "Selected window resized since last observation; re-observe before continuing",
            code: "stale_observation",
            details: ["effect": "none", "reason": "window_resized"]
        )
    }
}
func currentCursor() -> [String: Any]? {
    guard let point = CGEvent(source: nil)?.location, point.x.isFinite, point.y.isFinite else { return nil }
    var cursor: [String: Any] = ["x": Double(point.x), "y": Double(point.y)]
    let displays = displayRecords()
    if let display = displays.first(where: { $0.frame.contains(point) }) {
        cursor["display_id"] = Int(display.displayID)
    }
    return cursor
}
func fastPixelDimensions(logicalSize: CGSize, maxEdge: Double = 1440.0) -> (width: Int, height: Int) {
    let w = max(1.0, Double(logicalSize.width))
    let h = max(1.0, Double(logicalSize.height))
    let longest = max(w, h)
    let ratio = longest > maxEdge ? (maxEdge / longest) : 1.0
    return (max(1, Int((w * ratio).rounded())), max(1, Int((h * ratio).rounded())))
}
func configureCaptureSize(_ cfg: SCStreamConfiguration, logicalSize: CGSize, scale: Double, fast: Bool) {
    if fast {
        let dims = fastPixelDimensions(logicalSize: logicalSize)
        cfg.width = dims.width
        cfg.height = dims.height
        cfg.scalesToFit = true
        return
    }
    cfg.width = max(1, Int((logicalSize.width * CGFloat(scale)).rounded()))
    cfg.height = max(1, Int((logicalSize.height * CGFloat(scale)).rounded()))
    cfg.scalesToFit = false
}
func msElapsed(since start: Double) -> Double {
    return ((now() - start) * 1000.0 * 100.0).rounded() / 100.0
}
// The window server's number for an Accessibility window: the one exact tie between
// the two views of a window. Apple does not publish this call. It is looked up at
// run time, so a system without it still launches this helper, and every caller
// treats "unknown" as a reason to fall back to public attributes.
typealias AXWindowNumber = @convention(c) (AXUIElement, UnsafeMutablePointer<CGWindowID>) -> AXError
let axWindowNumber: AXWindowNumber? = dlsym(UnsafeMutableRawPointer(bitPattern: -2), "_AXUIElementGetWindow")
    .map { unsafeBitCast($0, to: AXWindowNumber.self) }
func windowNumber(_ element: AXUIElement) -> Int? {
    guard let axWindowNumber else { return nil }
    var id: CGWindowID = 0
    return axWindowNumber(element, &id) == .success && id != 0 ? Int(id) : nil
}
func axWindow(_ row: [String: Any]) throws -> AXUIElement {
    guard AXIsProcessTrusted() else { throw Failure("Accessibility access is missing. Enable Amplifier Reach in System Settings > Privacy & Security > Accessibility") }
    let app = AXUIElementCreateApplication(pid_t(row[kCGWindowOwnerPID as String] as? Int ?? 0))
    AXUIElementSetMessagingTimeout(app, 2)
    var windows = attr(app, kAXWindowsAttribute) as? [AXUIElement] ?? []
    // Attached sheets have their own CG window number and can own keyboard
    // focus, but are children of an AX window rather than entries in AXWindows.
    // Bind the selected sheet itself; never redirect its parent's input to it.
    var pending = windows
    for _ in 0..<4 {
        var next: [AXUIElement] = []
        for window in pending {
            for child in attr(window, kAXChildrenAttribute) as? [AXUIElement] ?? []
                where textAttr(child,kAXRoleAttribute) == kAXSheetRole {
                if !windows.contains(where:{ CFEqual($0,child) }) { windows.append(child);next.append(child) }
            }
        }
        pending = next
        if pending.isEmpty { break }
    }
    // Several windows can share exact bounds (maximized, tiled, tabbed), and a browser's
    // Accessibility title need not contain the name the window server reports.
    if let number = row[kCGWindowNumber as String] as? Int,
       let exact = windows.first(where: { windowNumber($0) == number }) { return exact }
    let expected = bounds(row)
    let matches = windows.filter {
        guard let p = position($0), let s = size($0) else { return false }
        return abs(p.x - expected.minX) < 2 && abs(p.y - expected.minY) < 2 && abs(s.width - expected.width) < 2 && abs(s.height - expected.height) < 2
    }
    if matches.count == 1 { return matches[0] }
    let title = row[kCGWindowName as String] as? String ?? ""
    let named = matches.filter { textAttr($0, kAXTitleAttribute) == title }
    guard named.count == 1 else { throw Failure("Cannot uniquely bind this native window to Accessibility; window input was not sent") }
    return named[0]
}
func sameWindow(_ ax: AXUIElement, _ row: [String: Any]) -> Bool {
    guard let p = position(ax), let s = size(ax) else { return false }
    let r = bounds(row)
    return abs(p.x-r.minX)<2 && abs(p.y-r.minY)<2 && abs(s.width-r.width)<2 && abs(s.height-r.height)<2
}
// Keyboard focus does not establish which window receives pointer events.
// Ask Accessibility to hit-test the actual screen position, including overlays.
func pointerHitsWindow(_ point: CGPoint, row: [String:Any], window: AXUIElement) -> Bool {
    let system = AXUIElementCreateSystemWide()
    var hit: AXUIElement?
    guard AXUIElementCopyElementAtPosition(system,Float(point.x),Float(point.y),&hit) == .success,
          var element = hit else { return false }
    var pid:pid_t = 0
    guard AXUIElementGetPid(element,&pid) == .success,
          pid == pid_t(row[kCGWindowOwnerPID as String] as? Int ?? 0) else { return false }
    // A sheet is a separate selected target. Walk its actual parent chain;
    // accepting only the containing app or parent window would redirect input.
    for _ in 0..<24 {
        if CFEqual(element,window) { return true }
        let role=textAttr(element,kAXRoleAttribute)
        if role == kAXWindowRole || role == kAXSheetRole { return false }
        guard let parent = attr(element,kAXParentAttribute), CFGetTypeID(parent) == AXUIElementGetTypeID(),
              !CFEqual(parent,element) else { return false }
        element = parent as! AXUIElement
    }
    return false
}
struct DisplayInfo {
    let displayID: CGDirectDisplayID
    let frame: CGRect
    let visibleFrame: CGRect
    let scale: Double
    let isMain: Bool
}
func displayRecords() -> [DisplayInfo] {
    var count: UInt32 = 0
    guard CGGetActiveDisplayList(0, nil, &count) == .success, count > 0 else { return [] }
    var ids = [CGDirectDisplayID](repeating: 0, count: Int(count))
    guard CGGetActiveDisplayList(count, &ids, &count) == .success else { return [] }
    return ids.prefix(Int(count)).map { id in
        let frame = CGDisplayBounds(id)
        let mode = CGDisplayCopyDisplayMode(id)
        let scale = mode.map { Double($0.pixelWidth) / Double(max(1, $0.width)) } ?? 1.0
        // CoreGraphics has no Dock/menu-bar work-area API. Use current display
        // bounds rather than stale NSScreen data in this non-NSApplication helper.
        return DisplayInfo(
            displayID: id, frame: frame, visibleFrame: frame,
            scale: scale, isMain: id == CGMainDisplayID()
        )
    }
}
func displays() -> [[String: Any]] {
    displayRecords().map { d in
        ["display_id": Int(d.displayID), "frame": rectJSON(d.frame), "visible_frame": rectJSON(d.visibleFrame),
         "scale": d.scale, "is_main": d.isMain]
    }
}
func displayForRect(_ rect: CGRect, in list: [DisplayInfo]) -> DisplayInfo? {
    let center = CGPoint(x: rect.midX, y: rect.midY)
    if let containing = list.first(where: { $0.frame.contains(center) }) { return containing }
    var best: DisplayInfo?
    var bestArea: CGFloat = 0
    for d in list {
        let overlap = rect.intersection(d.frame)
        if !overlap.isNull && overlap.width > 0 && overlap.height > 0 {
            let area = overlap.width * overlap.height
            if area > bestArea { bestArea = area; best = d }
        }
    }
    return best ?? list.first(where: { $0.isMain }) ?? list.first
}
struct MinimizedInfo {
    let windowIDs: Set<Int>
    let fallback: [(bounds: CGRect?, title: String)]
}
func isMinimizedWindow(_ row: [String: Any], cache: inout [pid_t: MinimizedInfo]) -> Bool {
    guard AXIsProcessTrusted(), let pidInt = row[kCGWindowOwnerPID as String] as? Int, pidInt > 0 else { return false }
    let pid = pid_t(pidInt)
    let info: MinimizedInfo
    if let cached = cache[pid] {
        info = cached
    } else {
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, 0.25)
        let windows = attr(app, kAXWindowsAttribute) as? [AXUIElement] ?? []
        var ids = Set<Int>()
        var fb: [(bounds: CGRect?, title: String)] = []
        for w in windows where (attr(w, kAXMinimizedAttribute) as? Bool) == true {
            if let wid = windowNumber(w) {
                ids.insert(wid)
            } else {
                let rect = (position(w).flatMap { p in size(w).map { CGRect(origin: p, size: $0) } })
                fb.append((bounds: rect, title: textAttr(w, kAXTitleAttribute) ?? ""))
            }
        }
        info = MinimizedInfo(windowIDs: ids, fallback: fb)
        cache[pid] = info
    }
    if let wid = row[kCGWindowNumber as String] as? Int, info.windowIDs.contains(wid) { return true }
    if info.fallback.isEmpty { return false }
    let expected = bounds(row)
    let title = row[kCGWindowName as String] as? String ?? ""
    for entry in info.fallback {
        if let r = entry.bounds,
           abs(r.minX - expected.minX) < 2 && abs(r.minY - expected.minY) < 2 &&
           abs(r.width - expected.width) < 2 && abs(r.height - expected.height) < 2 {
            return true
        }
        if !title.isEmpty && entry.title == title { return true }
    }
    return false
}
func targets() -> [[String: Any]] {
    let allDisplays = displayRecords()
    var minimizedCache: [pid_t: MinimizedInfo] = [:]
    return windowList().compactMap { row in
        guard let id = row[kCGWindowNumber as String] as? Int, let pid = row[kCGWindowOwnerPID as String] as? Int else { return nil }
        let r = bounds(row)
        guard r.width > 1 && r.height > 1 else { return nil }
        let onscreen = row[kCGWindowIsOnscreen as String] as? Bool ?? false
        let minimized = onscreen ? false : isMinimizedWindow(row, cache: &minimizedCache)
        let display = displayForRect(r, in: allDisplays)
        var result: [String: Any] = ["kind":"window", "id":"macos:window:\(id)", "window_id":id,
            "pid":pid, "title":row[kCGWindowName as String] as? String ?? "",
            "app":row[kCGWindowOwnerName as String] as? String ?? "", "geometry":rectJSON(r),
            "onscreen":onscreen, "minimized":minimized]
        if let display { result["display_id"] = Int(display.displayID); result["scale"] = display.scale }
        if let start = NSRunningApplication(processIdentifier: pid_t(pid))?.launchDate { result["process_started"] = start.timeIntervalSince1970 }
        return result
    }
}
func foreground() -> [String: Any] {
    // Workspace's cached frontmost app can remain on the previous application
    // after native activation. Use the same live AX state as input admission.
    guard AXIsProcessTrusted() else {
        return ["available":false,"reason":"Accessibility access is required to identify the foreground window."]
    }
    let visible = windowList().filter { $0[kCGWindowIsOnscreen as String] as? Bool == true }
    let pids = Set(visible.compactMap { $0[kCGWindowOwnerPID as String] as? Int })
    let active = pids.filter { applicationFrontmost(pid_t($0)).0 == true }
    guard active.count == 1, let pid = active.first else {
        return ["available":false,"reason":"The foreground application is unavailable or ambiguous. Observe again."]
    }
    let app = AXUIElementCreateApplication(pid_t(pid))
    AXUIElementSetMessagingTimeout(app, 2)
    guard let focused = attr(app, kAXFocusedWindowAttribute),
          CFGetTypeID(focused) == AXUIElementGetTypeID() else {
        return ["available":false,"reason":"The current foreground window is unavailable. Accessibility access and a logged-in session are required."]
    }
    let matches = visible.filter {
        ($0[kCGWindowOwnerPID as String] as? Int) == pid
        && sameWindow(focused as! AXUIElement, $0)
    }
    guard matches.count == 1, let id = matches[0][kCGWindowNumber as String] as? Int,
          let target = targets().first(where: { ($0["window_id"] as? Int) == id }),
          applicationFrontmost(pid_t(pid)).0 == true,
          let current = attr(app, kAXFocusedWindowAttribute),
          CFEqual(current,focused) else {
        return ["available":false,"reason":"The foreground window changed or could not be uniquely bound. Observe again."]
    }
    return ["available":true,"target":target,"route":"macos.accessibility.focusedWindow"]
}
func sampleHeldInput() {
    locked {
        physicalKeys = Set((0..<128).map { CGKeyCode($0) }.filter {
            !heldKeys.contains($0) && CGEventSource.keyState(.hidSystemState, key: $0)
        })
        physicalButtons = Set((0..<32).filter {
            !heldButtons.contains($0) && CGEventSource.buttonState(.hidSystemState, button: CGMouseButton(rawValue: UInt32($0))!)
        })
    }
}
func monitor(_ type: CGEventType, _ event: CGEvent) -> Unmanaged<CGEvent>? {
    if type == .tapDisabledByTimeout || type == .tapDisabledByUserInput {
        sampleHeldInput()
        if let tap = eventTap { CGEvent.tapEnable(tap: tap, enable: true) }
        return Unmanaged.passUnretained(event)
    }
    if event.getIntegerValueField(.eventSourceUserData) != ownTag && event.getIntegerValueField(.eventSourceUnixProcessID) != Int64(getpid()) {
        locked {
            if var filter = pointerJitter {
                let movement = [.mouseMoved, .leftMouseDragged, .rightMouseDragged, .otherMouseDragged].contains(type)
                let ignored = filter.ignores(
                    tagged: false, movement: movement, at: event.location,
                    delta: CGPoint(x: Double(event.getIntegerValueField(.mouseEventDeltaX)),
                                   y: Double(event.getIntegerValueField(.mouseEventDeltaY)))
                )
                pointerJitter = filter
                if ignored { return }
            }
            lastHuman = now()
            if let app = NSWorkspace.shared.frontmostApplication { appHuman[app.processIdentifier] = lastHuman }
            let key = CGKeyCode(event.getIntegerValueField(.keyboardEventKeycode))
            switch type {
            case .keyDown: physicalKeys.insert(key)
            case .keyUp: physicalKeys.remove(key)
            case .flagsChanged:
                // Query the changed hardware key, not aggregate event flags:
                // those flags can also contain one of our synthetic modifiers.
                if CGEventSource.keyState(.hidSystemState, key: key) { physicalKeys.insert(key) }
                else { physicalKeys.remove(key) }
            case .leftMouseDown, .rightMouseDown, .otherMouseDown:
                physicalButtons.insert(Int(event.getIntegerValueField(.mouseEventButtonNumber)))
            case .leftMouseUp, .rightMouseUp, .otherMouseUp:
                physicalButtons.remove(Int(event.getIntegerValueField(.mouseEventButtonNumber)))
            default: break
            }
            // Release our own held input immediately, even if an action's AX
            // query is still waiting on another application's event loop.
            if !heldKeys.isEmpty || !heldButtons.isEmpty { releaseInputs(cancel:false) }
        }
    }
    return Unmanaged.passUnretained(event)
}
func startMonitor() {
    let types: [CGEventType] = [.keyDown, .keyUp, .flagsChanged, .leftMouseDown, .rightMouseDown, .otherMouseDown, .leftMouseUp, .rightMouseUp, .otherMouseUp, .mouseMoved, .leftMouseDragged, .rightMouseDragged, .otherMouseDragged, .scrollWheel]
    let mask = types.reduce(CGEventMask(0)) { $0 | (1 << $1.rawValue) }
    eventTap = CGEvent.tapCreate(tap: .cgSessionEventTap, place: .headInsertEventTap, options: .listenOnly,
        eventsOfInterest: mask, callback: { _, type, event, _ in monitor(type, event) }, userInfo: nil)
    if let tap = eventTap {
        let source = CFMachPortCreateRunLoopSource(kCFAllocatorDefault, tap, 0)
        CFRunLoopAddSource(CFRunLoopGetMain(), source, .commonModes)
        CGEvent.tapEnable(tap: tap, enable: true)
    }
    // Before the tap starts, the OS idle clock is the only available evidence.
    let idle = CGEventSource.secondsSinceLastEventType(.combinedSessionState, eventType: CGEventType(rawValue: UInt32.max)!)
    locked { lastHuman = now() - max(0, idle.isFinite ? idle : 0) }
    sampleHeldInput()
}
// Read the selected application's current activation state directly. The
// system-wide AXFocusedApplication can report noValue for a freshly opened
// Chromium app even while that app's AXFrontmost and exact focused window are
// available. Cached NSWorkspace state can also lag an activation.
func applicationFrontmost(_ pid: pid_t) -> (Bool?,AXError) {
    guard AXIsProcessTrusted(), pid > 0 else { return (nil,.invalidUIElement) }
    let application=AXUIElementCreateApplication(pid)
    var value:CFTypeRef?
    let status=AXUIElementCopyAttributeValue(application,kAXFrontmostAttribute as CFString,&value)
    return (status == .success ? value as? Bool : nil,status)
}
func activity(_ target: [String: Any]) -> [String: Any] {
    if eventTap == nil { sampleHeldInput() }
    // Status must stay responsive while a target is processing held input.
    // Focus is only best-effort metadata in that interval; native admission
    // always performs its independent authoritative AX checks outside this lock.
    let inputInFlight = locked { !heldKeys.isEmpty || !heldButtons.isEmpty }
    let pid = pid_t(target["pid"] as? Int ?? 0)
    let authoritativeFocus = AXIsProcessTrusted() && !inputInFlight
    let frontmost = authoritativeFocus ? applicationFrontmost(pid).0 : NSWorkspace.shared.frontmostApplication.map { $0.processIdentifier == pid }
    return locked {
        let isFront = frontmost == true
        let desktopIdle: Double
        let inputHeld = !physicalKeys.isEmpty || !physicalButtons.isEmpty
        if inputHeld { desktopIdle = 0 }
        else if eventTap != nil { desktopIdle = max(0, now() - lastHuman) }
        else { desktopIdle = max(0, CGEventSource.secondsSinceLastEventType(.combinedSessionState, eventType: CGEventType(rawValue: UInt32.max)!)) }
        let local = appHuman[pid]
        let appIdle = isFront && inputHeld ? 0 : (local.map { max(0, now() - $0) } ?? (isFront ? desktopIdle : 86400))
        return ["idle_seconds":appIdle, "desktop_idle_seconds":desktopIdle,
                "scope":"app", "frontmost":isFront, "frontmost_known":frontmost != nil,
                "frontmost_source":authoritativeFocus ? "accessibility" : "workspace-cache",
                "input_monitoring":eventTap != nil,"activity_marker":lastHuman,
                "held_input":inputHeld, "held_key_count":physicalKeys.count, "held_button_count":physicalButtons.count,
                "agent_held_key_count":heldKeys.count,"agent_held_button_count":heldButtons.count,
                "attribution":eventTap != nil ? "tagged-native-events" : "foreground-idle-fallback"]
    }
}
func emit(_ event: CGEvent) {
    locked {
        if [.mouseMoved, .leftMouseDragged, .rightMouseDragged, .otherMouseDragged,
            .leftMouseDown, .rightMouseDown].contains(event.type), pointerJitter != nil {
            let scale = displayRecords().first { $0.frame.contains(event.location) }?.scale ?? 1
            pointerJitter?.synthetic(at: event.location, scale: scale)
        }
    }
    event.setIntegerValueField(.eventSourceUserData, value: ownTag)
    event.post(tap: .cghidEventTap)
}
@discardableResult
func releaseInputs(cancel: Bool = true) -> [String: Any] {
    locked {
        if cancel { generation &+= 1 }
        for key in heldKeys {
            if let e = CGEvent(keyboardEventSource: nil, virtualKey: key, keyDown: false) {
                emit(e)
                heldKeys.remove(key)
            }
        }
        let p = CGEvent(source:nil)?.location ?? .zero
        for button in heldButtons {
            let b: CGMouseButton = button == 1 ? .right : (button == 2 ? .center : .left)
            let type: CGEventType = button == 1 ? .rightMouseUp : (button == 2 ? .otherMouseUp : .leftMouseUp)
            if let e = CGEvent(mouseEventSource:nil, mouseType:type, mouseCursorPosition:p, mouseButton:b) {
                emit(e)
                heldButtons.remove(button)
            }
        }
        activeInputLease = nil
        pointerJitter = nil
        return ["released":heldKeys.isEmpty && heldButtons.isEmpty,
                "unreleased_keys":heldKeys.sorted(), "unreleased_buttons":heldButtons.sorted()]
    }
}
func checkInterruption(_ initial: UInt64, _ human: Double) throws {
    try locked {
        if generation != initial { throw Failure("Native action cancelled; any already-delivered input may have taken effect") }
        if lastHuman > human || !physicalKeys.isEmpty || !physicalButtons.isEmpty { throw Failure("Yielded to physical user input; re-observe after idle before continuing", code:"activity_interrupted") }
    }
}
func inputApplicationFrontmost(_ pid: pid_t, _ initial: UInt64, _ human: Double) throws -> Bool {
    try checkInterruption(initial,human)
    let (frontmost,status)=applicationFrontmost(pid)
    try checkInterruption(initial,human)
    guard let frontmost else {
        throw Failure("Selected app's activation state is unknown (AX status \(status.rawValue)); input was stopped")
    }
    return frontmost
}
func check(_ initial: UInt64, _ human: Double, target: [String: Any], foreground: Bool = true, staleOnMissing: Bool = false) throws {
    try checkInterruption(initial,human)
    // AX messaging can wait on the target application. Do not hold the input
    // state lock: a person or Stop must still be able to release held input.
    let row = staleOnMissing ? try selectedForAction(target) : try selected(target)
    if foreground {
        let pid = pid_t(row[kCGWindowOwnerPID as String] as? Int ?? 0)
        let app = AXUIElementCreateApplication(pid)
        guard try inputApplicationFrontmost(pid,initial,human) else {
            throw Failure("Selected app does not own foreground focus; input was stopped")
        }
        var focusedValue: CFTypeRef?
        let focusStarted = now()
        let focusStatus = AXUIElementCopyAttributeValue(app, kAXFocusedWindowAttribute as CFString, &focusedValue)
        try checkInterruption(initial,human)
        guard focusStatus == .success, let focused = focusedValue, CFGetTypeID(focused) == AXUIElementGetTypeID() else {
            let elapsedMS = Int((now()-focusStarted)*1000)
            let keys = locked { heldKeys.sorted() }
            throw Failure("Selected app exposes no focused Accessibility window (AX status \(focusStatus.rawValue), \(elapsedMS)ms, held keys \(keys)); input was stopped")
        }
        guard sameWindow(focused as! AXUIElement, row) else {
            throw Failure("Selected window lost keyboard focus; input was stopped")
        }
    }
    try checkInterruption(initial,human)
}
func native<T>(_ target: [String: Any], admitted: UInt64, _ body: (UInt64, Double) throws -> T) throws -> T {
    inputLock.lock(); defer { inputLock.unlock() }
    guard locked({ generation == admitted }) else { throw Failure("Action cancelled while queued") }
    let initial=admitted; let human=locked { lastHuman }
    let row = try selectedForAction(target)
    let ax = try axWindow(row)
    let currentActivity = activity(target)
    guard (currentActivity["desktop_idle_seconds"] as? Double ?? 0) >= 1 else {
        throw Failure("Yielded: the desktop is in use; retry automatically after idle and a fresh observation", code:"activity_interrupted")
    }
    try checkInterruption(initial,human)
    guard let app = NSRunningApplication(processIdentifier: pid_t(row[kCGWindowOwnerPID as String] as? Int ?? 0)) else { throw Failure("Target app exited") }
    // Release held input on every exit. Foreground remains on the selected
    // window; callers can explicitly focus another target when their work ends.
    defer { releaseInputs(cancel:false) }
    // App activation is asynchronous. Let it finish before choosing a window,
    // otherwise activation can replace that choice during the first key event.
    // Leave an already focused target alone rather than starting another focus
    // transition for every action.
    if try !inputApplicationFrontmost(app.processIdentifier,initial,human) {
        guard app.activate(options:[]) else { throw Failure("macOS could not activate the selected process; input was not sent") }
        for _ in 0..<100 {
            try check(initial,human,target:target,foreground:false,staleOnMissing:true)
            if try inputApplicationFrontmost(app.processIdentifier,initial,human) { break }
            Thread.sleep(forTimeInterval:0.01)
        }
        guard try inputApplicationFrontmost(app.processIdentifier,initial,human) else {
            throw Failure("Selected app did not acquire foreground focus; input was not sent")
        }
    }
    try check(initial,human,target:target,foreground:false)
    let focused = attr(AXUIElementCreateApplication(app.processIdentifier), kAXFocusedWindowAttribute)
    try checkInterruption(initial,human)
    let alreadyFocused: Bool
    if let focused, CFGetTypeID(focused) == AXUIElementGetTypeID() { alreadyFocused = sameWindow(focused as! AXUIElement,row) }
    else { alreadyFocused = false }
    if !alreadyFocused {
        AXUIElementPerformAction(ax, kAXRaiseAction as CFString)
        try checkInterruption(initial,human)
        AXUIElementSetAttributeValue(ax, kAXMainAttribute as CFString, kCFBooleanTrue)
        try checkInterruption(initial,human)
        AXUIElementSetAttributeValue(ax, kAXFocusedAttribute as CFString, kCFBooleanTrue)
    }
    var ready = false
    var focusFailure: Error?
    for _ in 0..<30 {
        if locked({ generation != initial || lastHuman > human }) { break }
        do { try check(initial,human,target:target);ready = true;break }
        catch { focusFailure = error }
        Thread.sleep(forTimeInterval:0.01)
    }
    try checkInterruption(initial,human)
    guard ready else {
        let reason = focusFailure.map { String(describing:$0) } ?? "The person intervened or the action was cancelled"
        throw Failure("Selected window did not acquire focus; input was not sent. \(reason)")
    }
    return try body(initial, human)
}
func keyEvent(_ key: CGKeyCode, down: Bool, flags: CGEventFlags = []) throws {
    guard let event = CGEvent(keyboardEventSource: nil, virtualKey:key, keyDown:down) else { throw Failure("Cannot create native keyboard event") }
    event.flags = flags
    locked {
        if down { heldKeys.insert(key); emit(event) }
        else if heldKeys.remove(key) != nil { emit(event) }
    }
}
let keyCodes: [String: CGKeyCode] = ["a":0,"s":1,"d":2,"f":3,"h":4,"g":5,"z":6,"x":7,"c":8,"v":9,"b":11,"q":12,"w":13,"e":14,"r":15,"y":16,"t":17,"1":18,"2":19,"3":20,"4":21,"6":22,"5":23,"=":24,"equal":24,"plus":24,"9":25,"7":26,"-":27,"8":28,"0":29,"]":30,"o":31,"u":32,"[":33,"i":34,"p":35,"enter":36,"return":36,"l":37,"j":38,"'":39,"k":40,";":41,"\\":42,",":43,"/":44,"n":45,"m":46,".":47,"tab":48,"space":49,"`":50,"backspace":51,"escape":53,"esc":53,"delete":117,"home":115,"end":119,"pageup":116,"pagedown":121,"left":123,"right":124,"down":125,"up":126,"arrowleft":123,"arrowright":124,"arrowdown":125,"arrowup":126,"f1":122,"f2":120,"f3":99,"f4":118,"f5":96,"f6":97,"f7":98,"f8":100,"f9":101,"f10":109,"f11":103,"f12":111]
func parseKeys(_ value: String) throws -> (CGKeyCode, CGEventFlags, [CGKeyCode]) {
    let parts = value.lowercased().split(separator:"+").map(String.init)
    guard let last = parts.last, let code = keyCodes[last] else { throw Failure("Unsupported key name. Use cmd+= for zoom in, cmd+- for zoom out, or a named key such as enter") }
    var flags: CGEventFlags = []; var modifiers: [CGKeyCode] = []
    for part in parts.dropLast() {
        switch part {
        case "cmd", "command", "meta": flags.insert(.maskCommand); modifiers.append(55)
        case "ctrl", "control": flags.insert(.maskControl); modifiers.append(59)
        case "alt", "option": flags.insert(.maskAlternate); modifiers.append(58)
        case "shift": flags.insert(.maskShift); modifiers.append(56)
        default: throw Failure("Unsupported modifier: \(part)")
        }
    }
    return (code,flags,modifiers)
}
func tree(_ element: AXUIElement, target: String, depth: Int, count: inout Int) -> [String: Any] {
    guard count < 500 else { return ["truncated":true] }
    count += 1
    let ref = UUID().uuidString
    locked { references[ref] = (element,target) }
    var node: [String: Any] = ["ref":ref]
    let role = textAttr(element, kAXRoleAttribute)
    let subrole = textAttr(element, kAXSubroleAttribute)
    let isSecureTextField = (role == "AXSecureTextField" || subrole == "AXSecureTextField")
    if let role { node["role"] = String(role.prefix(4000)) }
    if let subrole { node["subrole"] = String(subrole.prefix(4000)) }
    for (key,name) in [("title",kAXTitleAttribute),("description",kAXDescriptionAttribute),("identifier",kAXIdentifierAttribute)] {
        if let v = textAttr(element,name) { node[key] = String(v.prefix(4000)) }
        else if let v = attr(element,name) as? NSNumber { node[key] = v }
    }
    if isSecureTextField {
        node["value"] = NSNull()
        node["redacted"] = "secure_text_field"
    } else {
        if let v = textAttr(element, kAXValueAttribute) { node["value"] = String(v.prefix(4000)) }
        else if let v = attr(element, kAXValueAttribute) as? NSNumber { node["value"] = v }
    }
    if let p = position(element), let s = size(element) { node["geometry"] = rectJSON(CGRect(origin:p,size:s)) }
    var actions: CFArray?
    if AXUIElementCopyActionNames(element,&actions) == .success { node["actions"] = actions as? [String] ?? [] }
    if depth < 20 && count < 500 { node["children"] = children(element).prefix(80).map { tree($0,target:target,depth:depth+1,count:&count) } }
    else { node["truncated"] = !children(element).isEmpty }
    return node
}
final class AsyncBox<T>: @unchecked Sendable {
    var result: Result<T, Error>?
}
func encodePNG(_ image: CGImage) throws -> Data {
    let data = NSMutableData()
    guard let destination = CGImageDestinationCreateWithData(data as CFMutableData, "public.png" as CFString, 1, nil) else {
        throw Failure("Cannot create in-memory PNG encoder")
    }
    CGImageDestinationAddImage(destination, image, nil)
    guard CGImageDestinationFinalize(destination) else {
        throw Failure("In-memory PNG encoding failed")
    }
    return data as Data
}
func encodeJPEG(_ image: CGImage, quality: Double = 0.80, flattenOpaque: Bool = false) throws -> Data {
    var source = image
    if flattenOpaque {
        let colorSpace = image.colorSpace ?? CGColorSpaceCreateDeviceRGB()
        if let ctx = CGContext(
            data: nil,
            width: image.width,
            height: image.height,
            bitsPerComponent: 8,
            bytesPerRow: 0,
            space: colorSpace,
            bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue
        ) {
            ctx.setFillColor(CGColor(red: 0, green: 0, blue: 0, alpha: 1))
            ctx.fill(CGRect(x: 0, y: 0, width: image.width, height: image.height))
            ctx.draw(image, in: CGRect(x: 0, y: 0, width: image.width, height: image.height))
            if let flattened = ctx.makeImage() {
                source = flattened
            }
        }
    }
    let data = NSMutableData()
    guard let destination = CGImageDestinationCreateWithData(data as CFMutableData, "public.jpeg" as CFString, 1, nil) else {
        throw Failure("Cannot create in-memory JPEG encoder")
    }
    let options = [kCGImageDestinationLossyCompressionQuality: quality] as CFDictionary
    CGImageDestinationAddImage(destination, source, options)
    guard CGImageDestinationFinalize(destination) else {
        throw Failure("In-memory JPEG encoding failed")
    }
    return data as Data
}
func encodeTIFF(_ image: CGImage) throws -> Data {
    let rep = NSBitmapImageRep(cgImage: image)
    guard let data = rep.tiffRepresentation(using: .lzw, factor: 0.0), !data.isEmpty else {
        throw Failure("In-memory TIFF encoding failed")
    }
    return data
}
func sha256Hex(_ data: Data) -> String {
    SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
}
func optionalBool(_ params: [String: Any], _ name: String, default fallback: Bool) throws -> Bool {
    guard let raw = params[name] else { return fallback }
    guard let number = raw as? NSNumber, CFGetTypeID(number) == CFBooleanGetTypeID() else {
        throw Failure("\(name) must be a boolean", code: "invalid_request")
    }
    return number.boolValue
}
let maxImageDimension = 16384
let maxImagePixels = 64_000_000
func imageDimensionsWithinLimit(width: Int, height: Int) -> Bool {
    guard width > 0, height > 0,
          width <= maxImageDimension, height <= maxImageDimension else {
        return false
    }
    let (pixels, overflow) = width.multipliedReportingOverflow(by: height)
    return !overflow && pixels <= maxImagePixels
}
func decodeImageData(_ data: Data) -> (image: CGImage, isPNG: Bool)? {
    guard !data.isEmpty,
          let source = CGImageSourceCreateWithData(data as CFData, nil) else {
        return nil
    }
    if let props = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
       let pw = (props[kCGImagePropertyPixelWidth] as? NSNumber)?.intValue,
       let ph = (props[kCGImagePropertyPixelHeight] as? NSNumber)?.intValue {
        guard imageDimensionsWithinLimit(width: pw, height: ph) else {
            return nil
        }
    }
    guard let image = CGImageSourceCreateImageAtIndex(source, 0, nil),
          imageDimensionsWithinLimit(width: image.width, height: image.height) else {
        return nil
    }
    let isPNG = (CGImageSourceGetType(source) as String?) == "public.png"
    return (image, isPNG)
}
func pasteboardImageDimensions(_ pb: NSPasteboard) -> (width: Int, height: Int)? {
    for type in [NSPasteboard.PasteboardType.png, NSPasteboard.PasteboardType.tiff] {
        if let data = pb.data(forType: type), let decoded = decodeImageData(data) {
            return (decoded.image.width, decoded.image.height)
        }
    }
    if let nsImage = NSImage(pasteboard: pb) {
        for rep in nsImage.representations {
            if let bitmap = rep as? NSBitmapImageRep, bitmap.pixelsWide > 0, bitmap.pixelsHigh > 0 {
                return (bitmap.pixelsWide, bitmap.pixelsHigh)
            }
        }
        if let cgImage = nsImage.cgImage(forProposedRect: nil, context: nil, hints: nil),
           cgImage.width > 0, cgImage.height > 0 {
            return (cgImage.width, cgImage.height)
        }
    }
    return nil
}
func withClipboardLock<T>(_ body: () throws -> T) rethrows -> T {
    clipboardLock.lock()
    defer { clipboardLock.unlock() }
    return try body()
}
private let testPasteboardPrefix = "com.amplifier.reach.test."
func testPasteboardName() -> NSPasteboard.Name? {
    if let raw = ProcessInfo.processInfo.environment["AMPLIFIER_REACH_TEST_PASTEBOARD"]?
        .trimmingCharacters(in: .whitespacesAndNewlines),
       raw.hasPrefix(testPasteboardPrefix),
       raw.count > testPasteboardPrefix.count {
        return NSPasteboard.Name(rawValue: raw)
    }
    return nil
}
func activePasteboard() -> NSPasteboard {
    if let name = testPasteboardName() {
        return NSPasteboard(name: name)
    }
    return NSPasteboard.general
}
func releaseTestPasteboardIfConfigured() {
    guard let name = testPasteboardName() else { return }
    withClipboardLock {
        NSPasteboard(name: name).releaseGlobally()
    }
}
func writeImageToPasteboard(_ image: CGImage, pngData: Data, admitted: UInt64) throws -> (changeCount: Int, sha256: String) {
    guard imageDimensionsWithinLimit(width: image.width, height: image.height) else {
        throw Failure("Image dimensions exceed safety limits (\(maxImageDimension)px max side, \(maxImagePixels) max pixels)", code: "invalid_request")
    }
    let tiffData = try encodeTIFF(image)
    let digest = sha256Hex(pngData)
    let item = NSPasteboardItem()
    guard item.setData(pngData, forType: .png) && item.setData(tiffData, forType: .tiff) else {
        throw Failure("Clipboard image write failed")
    }
    let changeCount = try withClipboardLock { () -> Int in
        guard locked({ generation == admitted }) else {
            throw Failure("Action cancelled before clipboard write", code: "interrupted")
        }
        let pb = activePasteboard()
        let afterClear = pb.clearContents()
        guard pb.writeObjects([item]) else {
            throw Failure("Clipboard image write failed")
        }
        let finalCount = pb.changeCount
        guard finalCount == afterClear else {
            throw Failure("Clipboard changed concurrently during write; retry clipboard write", code: "clipboard_changed")
        }
        return finalCount
    }
    return (changeCount, digest)
}
func clipboardRead() throws -> [String: Any] {
    try withClipboardLock {
        let pb = activePasteboard()
        for _ in 0..<3 {
            let startCount = pb.changeCount
            let rawTypes = (pb.types ?? []).map { $0.rawValue }
            let sortedTypes = Array(Set(rawTypes).sorted().prefix(32))
            let text = pb.string(forType: .string) ?? ""
            let imageSize = pasteboardImageDimensions(pb)
            let endCount = pb.changeCount
            if endCount == startCount {
                var result: [String: Any] = [
                    "status": "completed",
                    "delivery": "pasteboard",
                    "text": text,
                    "change_count": endCount,
                    "types": sortedTypes,
                    "has_image": imageSize != nil,
                ]
                if let imageSize {
                    result["image_width"] = imageSize.width
                    result["image_height"] = imageSize.height
                }
                return result
            }
        }
        throw Failure("Clipboard changed concurrently while reading; retry clipboard_read", code: "clipboard_changed")
    }
}
func clipboardWrite(_ params: [String: Any], admitted: UInt64) throws -> [String: Any] {
    let hasText = params["text"] != nil
    let hasPath = params["image_path"] != nil
    let hasPNG = params["png_base64"] != nil
    let providedCount = (hasText ? 1 : 0) + (hasPath ? 1 : 0) + (hasPNG ? 1 : 0)
    guard providedCount == 1 else {
        throw Failure("clipboard_write requires exactly one of text, image_path, or png_base64", code: "invalid_request")
    }
    if hasText {
        guard let text = params["text"] as? String else {
            throw Failure("clipboard_write requires text", code: "invalid_request")
        }
        let changeCount = try withClipboardLock { () -> Int in
            guard locked({ generation == admitted }) else {
                throw Failure("Action cancelled before clipboard write", code: "interrupted")
            }
            let pb = activePasteboard()
            let afterClear = pb.clearContents()
            guard pb.setString(text, forType: .string) else {
                throw Failure("Clipboard write failed")
            }
            let finalCount = pb.changeCount
            guard finalCount == afterClear else {
                throw Failure("Clipboard changed concurrently during write; retry clipboard write", code: "clipboard_changed")
            }
            return finalCount
        }
        return ["status": "completed", "delivery": "pasteboard", "change_count": changeCount]
    }
    let maxImageBytes = 64 * 1024 * 1024
    let cgImage: CGImage
    let pngData: Data
    if hasPath {
        guard let rawPath = params["image_path"] as? String,
              !rawPath.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            throw Failure("clipboard_write image_path must be a non-empty file path", code: "invalid_request")
        }
        let expanded = (rawPath as NSString).expandingTildeInPath
        let url = URL(fileURLWithPath: expanded).resolvingSymlinksInPath()
        guard let values = try? url.resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey]),
              values.isRegularFile == true else {
            throw Failure("clipboard_write image_path must refer to an existing regular file", code: "invalid_request")
        }
        let size = values.fileSize ?? 0
        guard size > 0 && size <= maxImageBytes else {
            throw Failure("clipboard_write image_path file must be between 1 byte and 64 MiB", code: "invalid_request")
        }
        guard let fileData = try? Data(contentsOf: url),
              let decoded = decodeImageData(fileData) else {
            throw Failure("clipboard_write image_path is not a valid image file", code: "invalid_request")
        }
        cgImage = decoded.image
        pngData = decoded.isPNG ? fileData : try encodePNG(decoded.image)
    } else {
        guard let rawB64 = params["png_base64"] as? String else {
            throw Failure("clipboard_write png_base64 must be a base64-encoded PNG string", code: "invalid_request")
        }
        let trimmed = rawB64.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty,
              let rawData = Data(base64Encoded: trimmed),
              !rawData.isEmpty, rawData.count <= maxImageBytes,
              let decoded = decodeImageData(rawData),
              decoded.isPNG else {
            throw Failure("clipboard_write png_base64 is not a valid PNG image", code: "invalid_request")
        }
        cgImage = decoded.image
        pngData = rawData
    }
    let written = try writeImageToPasteboard(cgImage, pngData: pngData, admitted: admitted)
    return [
        "status": "completed",
        "delivery": "pasteboard",
        "change_count": written.changeCount,
        "has_image": true,
        "image_width": cgImage.width,
        "image_height": cgImage.height,
        "bytes": pngData.count,
        "sha256": written.sha256,
    ]
}
@available(macOS 14.0, *)
func captureWithScreenCaptureKit<T>(_ operation: @escaping @Sendable () async throws -> T) throws -> T {
    let semaphore = DispatchSemaphore(value: 0)
    let box = AsyncBox<T>()
    let task = Task.detached(priority: .userInitiated) {
        do { box.result = .success(try await operation()) }
        catch { box.result = .failure(error) }
        semaphore.signal()
    }
    guard semaphore.wait(timeout: .now() + .seconds(30)) == .success else {
        task.cancel()
        throw Failure("ScreenCaptureKit capture timed out after 30 seconds", code: "timeout")
    }
    switch box.result! {
    case .success(let value): return value
    case .failure(let error): throw error
    }
}
func parseExcludeWindowIDs(_ params: [String: Any]) -> Set<Int> {
    guard let raw = params["exclude_window_ids"] as? [Any] else { return [] }
    return Set(raw.compactMap { ($0 as? NSNumber)?.intValue })
}
func parseDenylist(_ params: [String: Any]) -> [String] {
    guard let raw = params["denylist"] as? [Any] else { return [] }
    return raw.compactMap { ($0 as? String)?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() }
        .filter { !$0.isEmpty }
}
func normalizedAppName(_ value: String) -> String {
    let name = value.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    return name.hasSuffix(".app") ? String(name.dropLast(4)) : name
}
func isDeniedWindow(ownerName: String, windowTitle: String, denylist: [String]) -> Bool {
    let appName = normalizedAppName(ownerName)
    let title = windowTitle.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    return denylist.contains { pattern in
        if pattern.hasPrefix("title:") {
            let substring = String(pattern.dropFirst(6))
            return !substring.isEmpty && title.contains(substring)
        }
        return (!appName.isEmpty && appName == normalizedAppName(pattern)) || (!title.isEmpty && title == pattern)
    }
}
func parseRegionRect(_ target: [String: Any]) throws -> CGRect {
    guard let raw = target["rect"] as? [String: Any],
          let x = (raw["x"] as? NSNumber)?.doubleValue,
          let y = (raw["y"] as? NSNumber)?.doubleValue,
          let w = (raw["width"] as? NSNumber)?.doubleValue,
          let h = (raw["height"] as? NSNumber)?.doubleValue,
          x.isFinite, y.isFinite, w.isFinite, h.isFinite, w > 0, h > 0 else {
        throw Failure("Region target requires finite positive rect {x, y, width, height}")
    }
    return CGRect(x: x, y: y, width: w, height: h)
}
func parseOptionalDisplayID(_ target: [String: Any]) throws -> CGDirectDisplayID {
    guard let raw = target["display_id"], !(raw is NSNull) else {
        return CGMainDisplayID()
    }
    guard let number = raw as? NSNumber,
          CFGetTypeID(number) != CFBooleanGetTypeID(),
          !["d", "f"].contains(String(cString: number.objCType)) else {
        throw Failure("display_id must be a non-negative integer", code: "invalid_request")
    }
    let value = number.int64Value
    guard value >= 0, value <= Int64(UInt32.max) else {
        throw Failure("display_id must be a valid unsigned 32-bit integer", code: "invalid_request")
    }
    return CGDirectDisplayID(value)
}
func resolveDisplayOrRegion(_ target: [String: Any], kind: String) throws -> (displayInfo: DisplayInfo, captureOrigin: CGRect) {
    guard #available(macOS 14.0, *) else {
        throw Failure("ScreenCaptureKit display/region capture requires macOS 14.0 or newer", code: "unsupported")
    }
    let allDisplays = displayRecords()
    let requestedID = try parseOptionalDisplayID(target)
    guard let displayInfo = allDisplays.first(where: { $0.displayID == requestedID }) else {
        throw Failure("Selected macOS display_id \(requestedID) was not found; refresh displays with desktop.displays")
    }
    let captureOrigin: CGRect
    if kind == "region" {
        let regionRect = try parseRegionRect(target)
        let eps: CGFloat = 0.5
        guard regionRect.minX >= displayInfo.frame.minX - eps,
              regionRect.minY >= displayInfo.frame.minY - eps,
              regionRect.maxX <= displayInfo.frame.maxX + eps,
              regionRect.maxY <= displayInfo.frame.maxY + eps else {
            throw Failure("Region rect is outside the selected display bounds")
        }
        captureOrigin = regionRect
    } else {
        captureOrigin = displayInfo.frame
    }
    return (displayInfo, captureOrigin)
}
func captureDisplayOrRegionImage(
    displayInfo: DisplayInfo,
    captureOrigin: CGRect,
    isRegion: Bool,
    excludeWindowIDs: Set<Int>,
    denylist: [String],
    fast: Bool = false
) throws -> (image: CGImage, excludedIDs: [Int], denylistExcludedCount: Int) {
    guard #available(macOS 14.0, *) else {
        throw Failure("ScreenCaptureKit display/region capture requires macOS 14.0 or newer", code: "unsupported")
    }
    guard CGPreflightScreenCaptureAccess() else {
        throw Failure("Screen Recording access is missing. Enable Amplifier Reach in System Settings > Privacy & Security > Screen Recording")
    }
    let targetDisplayID = displayInfo.displayID
    let displayFrame = displayInfo.frame
    let displayScale = displayInfo.scale
    return try captureWithScreenCaptureKit {
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
        guard let scDisplay = content.displays.first(where: { $0.displayID == targetDisplayID }) else {
            throw Failure("Selected macOS display is unavailable for ScreenCaptureKit capture")
        }
        var excludedWindows: [SCWindow] = []
        var excludedNumbers: [Int] = []
        var deniedCount = 0
        for scWin in content.windows {
            let wid = Int(scWin.windowID)
            let isExplicit = excludeWindowIDs.contains(wid)
            let isDenied = isDeniedWindow(
                ownerName: scWin.owningApplication?.applicationName ?? "",
                windowTitle: scWin.title ?? "", denylist: denylist
            )
            if isExplicit || isDenied {
                excludedWindows.append(scWin)
                excludedNumbers.append(wid)
                if isDenied { deniedCount += 1 }
            }
        }
        let filter = SCContentFilter(display: scDisplay, excludingWindows: excludedWindows)
        let cfg = SCStreamConfiguration()
        if isRegion {
            cfg.sourceRect = CGRect(
                x: captureOrigin.minX - displayFrame.minX,
                y: captureOrigin.minY - displayFrame.minY,
                width: captureOrigin.width,
                height: captureOrigin.height
            )
        }
        configureCaptureSize(cfg, logicalSize: captureOrigin.size, scale: displayScale, fast: fast)
        cfg.showsCursor = false
        let cgImage = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: cfg)
        return (cgImage, excludedNumbers, deniedCount)
    }
}
func observeDisplayOrRegion(_ target: [String: Any], kind: String, screenshot: Bool, detail: String, excludeWindowIDs: Set<Int>, denylist: [String]) throws -> [String: Any] {
    let t0 = now()
    let (displayInfo, captureOrigin) = try resolveDisplayOrRegion(target, kind: kind)
    var result: [String: Any] = [
        "target": target,
        "observed_at": ISO8601DateFormatter().string(from: Date()),
        "observation_id": UUID().uuidString,
        "coordinate_space": "global-screen-points",
        "geometry": rectJSON(captureOrigin),
        "display_id": Int(displayInfo.displayID),
        "scale": displayInfo.scale,
        "secure_input_active": IsSecureEventInputEnabled(),
    ]
    if let cursor = currentCursor() {
        result["cursor"] = cursor
    }
    if !screenshot {
        result["excluded_window_ids"] = Array(excludeWindowIDs).sorted()
        result["denylist_excluded_count"] = 0
        result["timings"] = ["total_ms": msElapsed(since: t0)]
        return result
    }
    let fast = (detail == "fast")
    let displayScale = displayInfo.scale
    let tCap = now()
    let (image, excludedIDs, denylistExcludedCount) = try captureDisplayOrRegionImage(
        displayInfo: displayInfo,
        captureOrigin: captureOrigin,
        isRegion: kind == "region",
        excludeWindowIDs: excludeWindowIDs,
        denylist: denylist,
        fast: fast
    )
    let captureMs = msElapsed(since: tCap)
    let tEnc = now()
    let bytes = fast ? try encodeJPEG(image, quality: 0.80, flattenOpaque: false) : try encodePNG(image)
    let encodeMs = msElapsed(since: tEnc)
    result["excluded_window_ids"] = excludedIDs
    result["denylist_excluded_count"] = denylistExcludedCount
    result["screenshot"] = [
        "mime_type": fast ? "image/jpeg" : "image/png",
        "base64": bytes.base64EncodedString(),
        "width": image.width,
        "height": image.height,
        "scale": displayScale,
        "scale_x": Double(image.width) / Double(captureOrigin.width),
        "scale_y": Double(image.height) / Double(captureOrigin.height),
        "origin": rectJSON(captureOrigin),
        "display_id": Int(displayInfo.displayID),
        "excluded_window_ids": excludedIDs,
        "denylist_excluded_count": denylistExcludedCount,
    ]
    result["timings"] = [
        "capture_ms": captureMs,
        "encode_ms": encodeMs,
        "bytes": bytes.count,
        "total_ms": msElapsed(since: t0),
    ]
    return result
}
func captureWindow(_ windowNumberInt: Int, rowBounds: CGRect, scale: Double, fast: Bool = false) throws -> (image: CGImage, usedScreenCaptureKit: Bool) {
    if #available(macOS 14.0, *) {
        let image: CGImage = try captureWithScreenCaptureKit {
            let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
            guard let scWin = content.windows.first(where: { Int($0.windowID) == windowNumberInt }) else {
                throw Failure("Window capture failed; the window may be minimized, protected, or unavailable")
            }
            let filter = SCContentFilter(desktopIndependentWindow: scWin)
            let cfg = SCStreamConfiguration()
            let rect = filter.contentRect.width > 0 && filter.contentRect.height > 0 ? filter.contentRect : rowBounds
            let pixelScale = max(1.0, Double(filter.pointPixelScale))
            let effectiveScale = pixelScale > 1.0 ? pixelScale : scale
            configureCaptureSize(cfg, logicalSize: rect.size, scale: effectiveScale, fast: fast)
            cfg.showsCursor = false
            return try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: cfg)
        }
        return (image, true)
    } else {
        // macOS 13 predates SCScreenshotManager. Preserve its existing window
        // capture route and never leave the private temporary PNG behind.
        let path = FileManager.default.temporaryDirectory.appendingPathComponent("amplifier-reach-\(UUID().uuidString).png")
        defer { try? FileManager.default.removeItem(at: path) }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
        process.arguments = ["-x", "-o", "-l", String(windowNumberInt), path.path]
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        try process.run()
        process.waitUntilExit()
        guard process.terminationStatus == 0,
              let data = try? Data(contentsOf: path),
              let source = CGImageSourceCreateWithData(data as CFData, nil),
              let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
            throw Failure("Window capture failed; check Screen Recording permission and window availability")
        }
        return (image, false)
    }
}
func observe(_ target: [String: Any], params: [String: Any]) throws -> [String: Any] {
    let t0 = now()
    let screenshot = params["screenshot"] as? Bool ?? true
    let wantAccessibility = params["accessibility"] as? Bool ?? true
    let detail = params["detail"] as? String ?? "inspect"
    guard detail == "fast" || detail == "inspect" else {
        throw Failure("detail must be 'fast' or 'inspect'", code: "invalid_request", details: ["effect": "none"])
    }
    let excludeWindowIDs = parseExcludeWindowIDs(params)
    let denylist = parseDenylist(params)
    let kind = target["kind"] as? String ?? "window"
    if kind == "display" || kind == "region" {
        return try observeDisplayOrRegion(target, kind: kind, screenshot: screenshot, detail: detail, excludeWindowIDs: excludeWindowIDs, denylist: denylist)
    }
    let row = try selected(target)
    let ownerName = row[kCGWindowOwnerName as String] as? String ?? ""
    let windowTitle = row[kCGWindowName as String] as? String ?? ""
    if isDeniedWindow(ownerName: ownerName, windowTitle: windowTitle, denylist: denylist) {
        throw Failure("Observation of denylisted window refused", code: "sensitive_target_redacted")
    }
    let windowNumberInt = row[kCGWindowNumber as String] as? Int ?? 0
    if excludeWindowIDs.contains(windowNumberInt) {
        throw Failure("Selected window is excluded by exclude_window_ids", code: "sensitive_target_redacted")
    }
    let id = targetID(target)
    locked { references = references.filter { $0.value.1 != id } }
    let rowBounds = bounds(row)
    let displayInfo = displayForRect(rowBounds, in: displayRecords())
    var refreshedTarget = target
    refreshedTarget["geometry"] = rectJSON(rowBounds)
    var result: [String: Any] = [
        "target": refreshedTarget,
        "observed_at": ISO8601DateFormatter().string(from: Date()),
        "geometry": rectJSON(rowBounds),
        "coordinate_space": "global-screen-points",
        "observation_id": UUID().uuidString,
        "secure_input_active": IsSecureEventInputEnabled(),
    ]
    if let displayInfo {
        result["display_id"] = Int(displayInfo.displayID)
        result["scale"] = displayInfo.scale
    }
    if let cursor = currentCursor() {
        result["cursor"] = cursor
    }
    if wantAccessibility {
        var count = 0
        do { result["accessibility"] = tree(try axWindow(row), target: id, depth: 0, count: &count) }
        catch { result["accessibility_error"] = String(describing: error) }
    }
    var timings: [String: Any] = [:]
    if screenshot {
        guard CGPreflightScreenCaptureAccess() else {
            throw Failure("Screen Recording access is missing. Enable Amplifier Reach in System Settings > Privacy & Security > Screen Recording")
        }
        let scale = displayInfo?.scale ?? 1.0
        let wantFast = (detail == "fast")
        let tCap = now()
        let (image, usedSCK) = try captureWindow(windowNumberInt, rowBounds: rowBounds, scale: scale, fast: wantFast)
        let captureMs = msElapsed(since: tCap)
        let useJPEG = wantFast && usedSCK
        let tEnc = now()
        let bytes = useJPEG ? try encodeJPEG(image, quality: 0.80, flattenOpaque: true) : try encodePNG(image)
        let encodeMs = msElapsed(since: tEnc)
        let current = try selected(target)
        guard bounds(current) == rowBounds else { throw Failure("Window moved during capture; observe again") }
        result["screenshot"] = [
            "mime_type": useJPEG ? "image/jpeg" : "image/png",
            "base64": bytes.base64EncodedString(),
            "width": image.width,
            "height": image.height,
            "scale_x": Double(image.width) / Double(rowBounds.width),
            "scale_y": Double(image.height) / Double(rowBounds.height),
            "origin": rectJSON(rowBounds),
        ]
        timings["capture_ms"] = captureMs
        timings["encode_ms"] = encodeMs
        timings["bytes"] = bytes.count
    }
    timings["total_ms"] = msElapsed(since: t0)
    result["timings"] = timings
    return result
}
func clipboardCapture(_ target: [String: Any], params: [String: Any], admitted: UInt64) throws -> [String: Any] {
    let includeOverlays = try optionalBool(params, "include_overlays", default: false)
    let excludeWindowIDs: Set<Int> = includeOverlays ? [] : parseExcludeWindowIDs(params)
    let denylist = parseDenylist(params)
    let kind = target["kind"] as? String ?? "window"
    if kind == "display" || kind == "region" {
        let (displayInfo, captureOrigin) = try resolveDisplayOrRegion(target, kind: kind)
        guard locked({ generation == admitted }) else {
            throw Failure("Action cancelled before clipboard capture", code: "interrupted")
        }
        let (image, excludedIDs, denylistExcludedCount) = try captureDisplayOrRegionImage(
            displayInfo: displayInfo,
            captureOrigin: captureOrigin,
            isRegion: kind == "region",
            excludeWindowIDs: excludeWindowIDs,
            denylist: denylist
        )
        let pngData = try encodePNG(image)
        let written = try writeImageToPasteboard(image, pngData: pngData, admitted: admitted)
        return [
            "status": "completed",
            "delivery": "pasteboard",
            "target": target,
            "geometry": rectJSON(captureOrigin),
            "display_id": Int(displayInfo.displayID),
            "scale": displayInfo.scale,
            "width": image.width,
            "height": image.height,
            "bytes": pngData.count,
            "sha256": written.sha256,
            "change_count": written.changeCount,
            "excluded_window_ids": excludedIDs,
            "denylist_excluded_count": denylistExcludedCount,
        ]
    }
    let row = try selected(target)
    let ownerName = row[kCGWindowOwnerName as String] as? String ?? ""
    let windowTitle = row[kCGWindowName as String] as? String ?? ""
    if isDeniedWindow(ownerName: ownerName, windowTitle: windowTitle, denylist: denylist) {
        throw Failure("Capture of denylisted window refused", code: "sensitive_target_redacted")
    }
    let windowNumberInt = row[kCGWindowNumber as String] as? Int ?? 0
    if excludeWindowIDs.contains(windowNumberInt) {
        throw Failure("Selected window is excluded by exclude_window_ids", code: "sensitive_target_redacted")
    }
    guard CGPreflightScreenCaptureAccess() else {
        throw Failure("Screen Recording access is missing. Enable Amplifier Reach in System Settings > Privacy & Security > Screen Recording")
    }
    guard locked({ generation == admitted }) else {
        throw Failure("Action cancelled before clipboard capture", code: "interrupted")
    }
    let rowBounds = bounds(row)
    let displayInfo = displayForRect(rowBounds, in: displayRecords())
    let scale = displayInfo?.scale ?? 1.0
    let (image, _) = try captureWindow(windowNumberInt, rowBounds: rowBounds, scale: scale)
    let current = try selected(target)
    guard bounds(current) == rowBounds else {
        throw Failure("Window moved during capture; observe and retry")
    }
    let pngData = try encodePNG(image)
    let written = try writeImageToPasteboard(image, pngData: pngData, admitted: admitted)
    return [
        "status": "completed",
        "delivery": "pasteboard",
        "target": target,
        "geometry": rectJSON(rowBounds),
        "display_id": displayInfo.map { Int($0.displayID) } ?? Int(CGMainDisplayID()),
        "scale": scale,
        "width": image.width,
        "height": image.height,
        "bytes": pngData.count,
        "sha256": written.sha256,
        "change_count": written.changeCount,
        "excluded_window_ids": [Int](),
        "denylist_excluded_count": 0,
    ]
}
func point(_ params: [String: Any], _ row: [String: Any], x: String = "x", y: String = "y") throws -> CGPoint {
    guard let px = params[x] as? Double, let py = params[y] as? Double, px.isFinite, py.isFinite else { throw Failure("Pointer coordinates must be finite numbers in window-local points") }
    let r = bounds(row); let p = CGPoint(x:r.minX+px,y:r.minY+py)
    guard r.contains(p) else { throw Failure("Pointer coordinate is outside the selected window") }
    return p
}
func inputNumber(_ params: [String: Any], _ name: String, default fallback: Double? = nil) throws -> Double {
    if params[name] == nil, let fallback { return fallback }
    guard let number = params[name] as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID(),
          number.doubleValue.isFinite else {
        throw Failure("\(name) must be a finite number", code: "invalid_request")
    }
    return number.doubleValue
}
func inputInteger(_ params: [String: Any], _ name: String, default fallback: Int? = nil, range: ClosedRange<Int>) throws -> Int {
    if params[name] == nil, let fallback { return fallback }
    let value = try inputNumber(params, name)
    guard let number = params[name] as? NSNumber, !["d", "f"].contains(String(cString: number.objCType)),
          value >= Double(range.lowerBound), value <= Double(range.upperBound) else {
        throw Failure("\(name) must be an integer in \(range)", code: "invalid_request")
    }
    return Int(value)
}
func boundedInputRequested(_ name: String, _ params: [String: Any]) -> Bool {
    name == "hold" || (name == "drag" && (
        ["end_target", "duration_ms", "steps", "jitter_tolerance_px", "denylist"].contains { params[$0] != nil }
        || params["coordinate_space"] as? String == "display"))
}
struct BoundedInput {
    let duration: Double
    let steps: Int
    let tolerance: Double
    let displaySpace: Bool
    let denylist: [String]
    init(_ name: String, _ params: [String: Any]) throws {
        duration = Double(try inputInteger(params, "duration_ms", default: name == "hold" ? nil : 350, range: 50...5000)) / 1000
        steps = try inputInteger(params, "steps", default: 20, range: 2...120)
        tolerance = try inputNumber(params, "jitter_tolerance_px", default: 0)
        guard (0...8).contains(tolerance) else {
            throw Failure("jitter_tolerance_px must be 0 to 8", code: "invalid_request")
        }
        let space = params["coordinate_space"] as? String ?? "window"
        guard ["window", "display"].contains(space) else {
            throw Failure("coordinate_space must be window or display", code: "invalid_request")
        }
        displaySpace = space == "display"
        if params["denylist"] != nil && !(params["denylist"] is [String]) {
            throw Failure("denylist must be an array of strings", code: "invalid_request")
        }
        denylist = (params["denylist"] as? [String] ?? []).map {
            $0.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        }.filter { !$0.isEmpty }
        if params["end_target"] != nil {
            guard name == "drag", !displaySpace, let end = params["end_target"] as? [String: Any],
                  end["kind"] as? String ?? "window" == "window",
                  end["id"] != nil || end["window_id"] != nil else {
                throw Failure("end_target requires a desktop window target and window coordinates", code: "invalid_request")
            }
        }
        if name == "drag" && (params["path"] != nil || params["duration"] != nil) {
            throw Failure("Bounded drag uses endpoints/duration_ms, not legacy path/duration", code: "invalid_request")
        }
        if name == "hold" {
            guard params["steps"] == nil, params["end_target"] == nil,
                  ["key", "mouse"].contains(params["kind"] as? String ?? "") else {
                throw Failure("hold requires kind key or mouse; steps/end_target are drag-only", code: "invalid_request")
            }
            if params["kind"] as? String == "key" && (params["coordinate_space"] != nil || params["jitter_tolerance_px"] != nil) {
                throw Failure("Key holds do not accept pointer parameters", code: "invalid_request")
            }
            if params["kind"] as? String == "key" {
                guard let key = params["key"] as? String, !key.isEmpty else {
                    throw Failure("Key hold requires key", code: "invalid_request")
                }
            } else {
                _ = try inputNumber(params, "x"); _ = try inputNumber(params, "y")
            }
        }
    }
}
func onActiveDisplay(_ p: CGPoint) throws {
    guard p.x.isFinite, p.y.isFinite, displayRecords().contains(where: { $0.frame.contains(p) }) else {
        throw Failure("Pointer coordinate is outside active CGDisplayBounds", code: "invalid_request")
    }
}
func boundedPoint(_ params: [String: Any], row: [String: Any], display: Bool, x: String, y: String) throws -> CGPoint {
    let px = try inputNumber(params, x), py = try inputNumber(params, y)
    let r = bounds(row)
    let p = CGPoint(x: px + (display ? 0 : r.minX), y: py + (display ? 0 : r.minY))
    guard display || r.contains(p) else {
        throw Failure("Pointer coordinate is outside the selected window", code: "invalid_request")
    }
    try onActiveDisplay(p)
    return p
}
func guardDeniedInput(_ row: [String: Any], _ denylist: [String]) throws {
    if isDeniedWindow(ownerName: row[kCGWindowOwnerName as String] as? String ?? "",
                      windowTitle: row[kCGWindowName as String] as? String ?? "", denylist: denylist) {
        throw Failure("Input into or out of a denylisted window was refused", code: "sensitive_target_redacted")
    }
}
// The lease token fences late timer callbacks from a subsequent operation.
// It also makes down events atomic with cancellation and the physical-input tap.
func withInputLease<T>(_ duration: Double, _ body: (UUID) throws -> T) rethrows -> T {
    let lease = UUID()
    locked { activeInputLease = lease }
    let deadman = DispatchSource.makeTimerSource(flags: .strict, queue: .global(qos: .userInteractive))
    deadman.schedule(deadline: .now() + duration + 0.25, leeway: .milliseconds(5))
    deadman.setEventHandler {
        locked { if activeInputLease == lease { releaseInputs() } }
    }
    deadman.resume()
    defer {
        locked { if activeInputLease == lease { releaseInputs(cancel: false) } }
        deadman.cancel()
    }
    return try body(lease)
}
func checkLease(_ lease: UUID, _ initial: UInt64, _ human: Double) throws {
    try checkInterruption(initial, human)
    guard activeInputLease == lease else { throw Failure("Input lease ended; observe before retrying") }
}
func inputPause(until deadline: Double, initial: UInt64, human: Double) throws {
    while now() < deadline {
        try checkInterruption(initial, human)
        Thread.sleep(forTimeInterval: min(0.025, max(0, deadline-now())))
    }
    try checkInterruption(initial, human)
}
func boundedAction(_ target: [String: Any], row: [String: Any], name: String,
                   params: [String: Any], options: BoundedInput, admitted: UInt64) throws -> [String: Any] {
    let endTarget = params["end_target"] as? [String: Any]
    let endRow = try endTarget.map { try selectedForAction($0) } ?? row
    let mouse = name == "drag" || params["kind"] as? String == "mouse"
    if mouse, let endTarget {
        try checkWindowSizeMatches(endRow, target: endTarget)
    }
    try guardDeniedInput(row, options.denylist)
    try guardDeniedInput(endRow, options.denylist)
    let origin = params["origin"] as? [String: Any] ?? params
    let start = try mouse ? boundedPoint(
        origin, row: row, display: options.displaySpace,
        x: name == "drag" && origin["from_x"] != nil ? "from_x" : "x",
        y: name == "drag" && origin["from_y"] != nil ? "from_y" : "y") : CGPoint.zero
    let end = try name == "drag" ? boundedPoint(params, row: endRow, display: options.displaySpace, x: "to_x", y: "to_y") : start
    let path: [CGPoint] = name == "drag" ? (0...options.steps).map {
        let f = Double($0)/Double(options.steps)
        return CGPoint(x: start.x+(end.x-start.x)*f, y: start.y+(end.y-start.y)*f)
    } : (mouse ? [start] : [])
    // Validate every interpolation point before any focus, modifier, or button
    // effect. Disconnected display layouts may contain non-display gaps.
    for p in path { try onActiveDisplay(p) }
    func guardPathDenylist() throws {
        if !options.denylist.isEmpty {
            for window in windowList() where window[kCGWindowIsOnscreen as String] as? Bool == true {
                if path.contains(where: { bounds(window).contains($0) }) { try guardDeniedInput(window, options.denylist) }
            }
        }
    }
    try guardPathDenylist()
    let modifiers = params["modifiers"] as? [String] ?? []
    if params["modifiers"] != nil && !(params["modifiers"] is [String]) {
        throw Failure("modifiers must be an array of key names", code: "invalid_request")
    }
    let modifierCodes: [String: CGKeyCode] = ["shift":56, "control":59, "ctrl":59, "alt":58, "option":58,
                                             "command":55, "cmd":55, "meta":55]
    let (_, modifierFlags, codes) = try parseKeys((modifiers + ["a"]).joined(separator: "+"))
    guard Set(codes).count == codes.count else {
        throw Failure("modifiers must be distinct", code: "invalid_request")
    }
    let keyName = (params["key"] as? String ?? "").lowercased()
    let heldKey = modifierCodes[keyName] ?? keyCodes[keyName]
    if !mouse && heldKey == nil { throw Failure("Key hold requires a supported key name", code: "invalid_request") }
    var flags = modifierFlags
    if !mouse, let heldKey, let flag = [CGKeyCode(55):CGEventFlags.maskCommand, 56:.maskShift, 58:.maskAlternate, 59:.maskControl][heldKey] {
        flags.insert(flag)
    }
    let buttonName = params["button"] as? String ?? "left"
    guard !mouse || ["left", "right"].contains(buttonName) else {
        throw Failure("Bounded mouse button must be left or right", code: "invalid_request")
    }
    let button: CGMouseButton = buttonName == "right" ? .right : .left
    let number = buttonName == "right" ? 1 : 0
    guard eventTap != nil else {
        throw Failure("Bounded input requires physical-input monitoring; no input sent", code: "unsupported")
    }
    return try native(target, admitted: admitted) { initial, human in
        var inputEmitted = false
        func guardTargets() throws {
            try checkInterruption(initial, human)
            let current = inputEmitted ? try selected(target) : try selectedForAction(target)
            if bounds(current) != bounds(row) {
                if !inputEmitted {
                    let resized = abs(Double(bounds(current).width - bounds(row).width)) > 2.0
                        || abs(Double(bounds(current).height - bounds(row).height)) > 2.0
                    throw Failure(
                        "Source window changed geometry; re-observe",
                        code: "stale_observation",
                        details: ["effect": "none", "reason": resized ? "window_resized" : "window_moved"]
                    )
                }
                throw Failure("Source window moved; re-observe")
            }
            try guardDeniedInput(current, options.denylist)
            if let endTarget {
                let currentEnd = inputEmitted ? try selected(endTarget) : try selectedForAction(endTarget)
                if bounds(currentEnd) != bounds(endRow) {
                    if !inputEmitted {
                        let resized = abs(Double(bounds(currentEnd).width - bounds(endRow).width)) > 2.0
                            || abs(Double(bounds(currentEnd).height - bounds(endRow).height)) > 2.0
                        throw Failure(
                            "Destination window changed geometry; re-observe",
                            code: "stale_observation",
                            details: ["effect": "none", "reason": resized ? "window_resized" : "window_moved"]
                        )
                    }
                    throw Failure("Destination window moved; re-observe")
                }
                try guardDeniedInput(currentEnd, options.denylist)
            }
            try guardPathDenylist()
            try checkInterruption(initial, human)
        }
        try guardTargets()
        if mouse {
            guard pointerHitsWindow(start, row: row, window: try axWindow(row)) else {
                throw Failure(
                    "Source window is not the pointer recipient; no input sent",
                    code: "stale_observation",
                    details: ["effect": "none", "reason": "target_occluded"]
                )
            }
            if endTarget != nil {
                guard pointerHitsWindow(end, row: endRow, window: try axWindow(endRow)) else {
                    throw Failure(
                        "Destination window is covered; no input sent",
                        code: "stale_observation",
                        details: ["effect": "none", "reason": "target_occluded"]
                    )
                }
            }
        }
        try checkInterruption(initial, human)
        try withInputLease(options.duration) { lease in
            let began = now()
            var lastTargetCheckTime = began
            try locked {
                try checkLease(lease, initial, human)
                if mouse && options.tolerance > 0 { pointerJitter = PointerJitter(anchor: start, tolerance: options.tolerance) }
                for code in codes { inputEmitted = true; try keyEvent(code, down: true, flags: flags) }
                if mouse {
                    guard let down = CGEvent(mouseEventSource: nil, mouseType: number == 1 ? .rightMouseDown : .leftMouseDown,
                                             mouseCursorPosition: start, mouseButton: button) else { throw Failure("Cannot create pointer event") }
                    down.flags = flags
                    inputEmitted = true
                    heldButtons.insert(number); emit(down)
                } else if !codes.contains(heldKey!) { inputEmitted = true; try keyEvent(heldKey!, down: true, flags: flags) }
            }
            if name == "drag" {
                for index in 1..<path.count {
                    // WindowServer queries are much slower than interpolation.
                    // Keep cancellation per-event but limit target/denylist IPC.
                    if now() - lastTargetCheckTime >= 0.025 {
                        try guardTargets()
                        lastTargetCheckTime = now()
                    }
                    try onActiveDisplay(path[index])
                    try locked {
                        try checkLease(lease, initial, human)
                        guard let drag = CGEvent(mouseEventSource: nil, mouseType: number == 1 ? .rightMouseDragged : .leftMouseDragged,
                                                 mouseCursorPosition: path[index], mouseButton: button) else { throw Failure("Cannot create drag event") }
                        drag.flags = flags; emit(drag)
                    }
                    try inputPause(until: began+options.duration*Double(index)/Double(options.steps), initial: initial, human: human)
                }
                try guardTargets() // Final identity/denylist check before release.
            } else {
                while now() < began+options.duration {
                    try guardTargets()
                    if !mouse { try check(initial, human, target: target) }
                    try inputPause(until: min(began+options.duration, now()+0.025), initial: initial, human: human)
                }
            }
        }
        try checkInterruption(initial, human)
        guard locked({ heldKeys.isEmpty && heldButtons.isEmpty }) else {
            throw Failure("Could not release all held input; retry cleanup before sending more input", code: "input_cleanup_failed")
        }
        return ["status":"dispatched", "delivery":"native-hid", "target":target, "input_scope":"desktop"]
    }
}
func action(_ target: [String: Any], name: String, params: [String: Any], admitted: UInt64) throws -> [String: Any] {
    guard locked({ generation == admitted }) else { throw Failure("Action cancelled before dispatch") }
    // Validate only new primitives, before resolving a target or activating an
    // app. All legacy calls retain their owning backend's original semantics.
    if boundedInputRequested(name, params) {
        let options = try BoundedInput(name, params)
        let row = try selectedForAction(target)
        let isMouseBounded = name == "drag" || params["kind"] as? String == "mouse"
        if isMouseBounded {
            try checkWindowSizeMatches(row, target: target)
        }
        return try boundedAction(target, row: row, name: name, params: params, options: options, admitted: admitted)
    }
    if name == "clipboard_read" {
        return try clipboardRead()
    }
    if name == "clipboard_write" {
        return try clipboardWrite(params, admitted: admitted)
    }
    if name == "clipboard_capture" {
        return try clipboardCapture(target, params: params, admitted: admitted)
    }
    if name == "app_open" {
        guard let path = params["path"] as? String, path.hasSuffix(".app"), FileManager.default.fileExists(atPath:path) else { throw Failure("app_open requires the installed .app path") }
        let process = Process(); process.executableURL = URL(fileURLWithPath:"/usr/bin/open"); process.arguments = ["-g","-a",path]
        try process.run(); process.waitUntilExit()
        guard process.terminationStatus == 0 else { throw Failure("App could not be opened") }
        return ["status":"dispatched","delivery":"launch-services"]
    }
    let row = try selectedForAction(target)
    let isPointerAction = ["click", "double_click", "right_click", "move", "hover", "drag", "scroll"].contains(name)
    if isPointerAction {
        try checkWindowSizeMatches(row, target: target)
    }
    if name == "accessibility" || name == "set_value" {
        guard let ref = params["ref"] as? String, let entry = locked({ references[ref] }), entry.1 == targetID(target) else { throw Failure("Stale Accessibility reference; observe the selected window again") }
        var pid: pid_t = 0
        guard AXUIElementGetPid(entry.0,&pid) == .success, Int(pid) == target["pid"] as? Int else { throw Failure("Accessibility target is no longer valid") }
        let result: AXError
        if name == "set_value" {
            guard let text = params["text"] as? String else { throw Failure("set_value requires text") }
            result = AXUIElementSetAttributeValue(entry.0,kAXValueAttribute as CFString,text as CFString)
        } else {
            let requested = params["action"] as? String ?? "AXPress"
            var available: CFArray?
            AXUIElementCopyActionNames(entry.0,&available)
            guard (available as? [String] ?? []).contains(requested) else { throw Failure("Accessibility action is not supported by this element") }
            result = AXUIElementPerformAction(entry.0,requested as CFString)
        }
        guard result == .success else { throw Failure("Accessibility operation failed (\(result.rawValue)); observe before retrying") }
        return ["status":"dispatched","delivery":"accessibility","target":target]
    }
    if name == "window_close" || name == "window_minimize" {
        let window = try axWindow(row)
        let result: AXError
        if name == "window_minimize" { result = AXUIElementSetAttributeValue(window,kAXMinimizedAttribute as CFString,kCFBooleanTrue) }
        else {
            guard let raw = attr(window,kAXCloseButtonAttribute), CFGetTypeID(raw) == AXUIElementGetTypeID() else { throw Failure("This window exposes no close button") }
            result = AXUIElementPerformAction(raw as! AXUIElement,kAXPressAction as CFString)
        }
        guard result == .success else { throw Failure("Window operation failed; observe before retrying") }
        return ["status":"dispatched","delivery":"accessibility","target":target]
    }
    return try native(target, admitted: admitted) { initial,human in
        var inputEmitted = false
        func guardInput(_ phase: String = "native input") throws {
            do { try check(initial,human,target:target,staleOnMissing:!inputEmitted) }
            catch let failure as Failure {
                if failure.code != nil { throw failure }
                throw Failure("\(phase): \(failure)")
            } catch {
                throw Failure("\(phase): \(error)")
            }
            let currentRow = inputEmitted ? try selected(target) : try selectedForAction(target)
            if bounds(currentRow) != bounds(row) {
                if !inputEmitted {
                    let resized = abs(Double(bounds(currentRow).width - bounds(row).width)) > 2.0
                        || abs(Double(bounds(currentRow).height - bounds(row).height)) > 2.0
                    throw Failure(
                        "Selected window changed geometry; re-observe before continuing",
                        code: "stale_observation",
                        details: ["effect": "none", "reason": resized ? "window_resized" : "window_moved"]
                    )
                }
                throw Failure("Selected window moved; re-observe before continuing")
            }
        }
        if name == "keys" || name == "key" {
            let chord = params["keys"] as? String ?? (params["keys"] as? [String])?.joined(separator:"+") ?? params["key"] as? String ?? ""
            let (code,flags,modifiers) = try parseKeys(chord)
            let repetitions = params["repeat"] as? Int ?? 1
            guard (1...100).contains(repetitions) else { throw Failure("repeat must be between 1 and 100") }
            for _ in 0..<repetitions {
                try guardInput("before key chord")
                for modifier in modifiers { try guardInput("before modifier down"); inputEmitted = true; try keyEvent(modifier,down:true,flags:flags) }
                try guardInput("before key down"); inputEmitted = true; try keyEvent(code,down:true,flags:flags)
                Thread.sleep(forTimeInterval:0.02)
                // Mandatory release cannot wait for an AX query on the receiving app.
                try keyEvent(code,down:false,flags:flags)
                for modifier in modifiers.reversed() { try keyEvent(modifier,down:false) }
            }
        } else if name == "type" || name == "type_text" {
            guard let text = params["text"] as? String, text.utf16.count <= 100000 else { throw Failure("type requires text of at most 100000 UTF-16 units") }
            // Unicode key events avoid changing the person's clipboard.
            for character in text {
                try guardInput()
                var units = Array(String(character).utf16)
                guard let down = CGEvent(keyboardEventSource:nil,virtualKey:0,keyDown:true), let up = CGEvent(keyboardEventSource:nil,virtualKey:0,keyDown:false) else { throw Failure("Cannot create native text events") }
                down.keyboardSetUnicodeString(stringLength:units.count,unicodeString:&units)
                up.keyboardSetUnicodeString(stringLength:units.count,unicodeString:&units)
                inputEmitted = true
                locked { heldKeys.insert(0); emit(down) }
                locked { if heldKeys.remove(0) != nil { emit(up) } }
            }
        } else if ["click","drag","scroll","hover","move"].contains(name) {
            let path = params["path"] as? [[String:Any]]
            if name == "drag", let path { guard path.count >= 2 else { throw Failure("drag requires at least two path points") } }
            let origin = params["origin"] as? [String:Any] ?? path?.first ?? params
            let p = try point(origin,row)
            // Validate every path point before any modifier or mouse button is held.
            let dragPoints: [CGPoint]
            if name == "drag" {
                dragPoints = try path?.map { try point($0,row) } ?? [p,point(params,row,x:"to_x",y:"to_y")]
            } else { dragPoints=[] }
            let names = params["modifiers"] as? [String] ?? []
            guard Set(names).count == names.count, names.allSatisfy({ ["Control","Alt","Shift","Meta"].contains($0) }) else { throw Failure("modifiers must be distinct Control, Alt, Shift or Meta names") }
            let (_,mouseFlags,mouseModifiers) = try parseKeys((names + ["a"]).joined(separator:"+"))
            let selectedWindow = try axWindow(row)
            func pointerMatches(_ at: CGPoint) throws -> Bool {
                try guardInput()
                let matches=pointerHitsWindow(at,row:row,window:selectedWindow)
                try checkInterruption(initial,human)
                return matches
            }
            func guardPointer(_ at: CGPoint) throws {
                guard try pointerMatches(at) else {
                    if !inputEmitted {
                        throw Failure(
                            "Selected window is not the pointer recipient at this position; pointer input was not sent",
                            code: "stale_observation",
                            details: ["effect": "none", "reason": "target_occluded"]
                        )
                    }
                    throw Failure("Selected window is not the pointer recipient at this position; input was stopped")
                }
            }
            if try !pointerMatches(p) {
                try checkInterruption(initial,human)
                guard AXUIElementPerformAction(selectedWindow,kAXRaiseAction as CFString) == .success else {
                    throw Failure("Selected window could not be raised; pointer input was not sent", code: "stale_observation", details: ["effect": "none", "reason": "target_occluded"])
                }
                var ready=false
                let deadline=now()+1
                while now()<deadline {
                    try guardInput()
                    if try pointerMatches(p) { ready=true;break }
                    Thread.sleep(forTimeInterval:0.01)
                }
                guard ready else { throw Failure("Selected window is covered at the requested point; pointer input was not sent", code: "stale_observation", details: ["effect": "none", "reason": "target_occluded"]) }
            }
            try guardPointer(p)
            for modifier in mouseModifiers { try guardInput(); inputEmitted = true; try keyEvent(modifier,down:true,flags:mouseFlags) }
            defer { for modifier in mouseModifiers.reversed() { try? keyEvent(modifier,down:false) } }
            if name == "hover" || name == "move" {
                guard let event=CGEvent(mouseEventSource:nil,mouseType:.mouseMoved,mouseCursorPosition:p,mouseButton:.left) else { throw Failure("Cannot create native pointer event") }
                inputEmitted = true
                event.flags=mouseFlags; emit(event)
            } else if name == "scroll" {
                let unit = params["unit"] as? String ?? "pixels"
                var dy = (params["delta_y"] as? NSNumber)?.doubleValue ?? 0
                var dx = (params["delta_x"] as? NSNumber)?.doubleValue ?? 0
                if unit == "wheel_clicks" || unit == "lines" {
                    let amount = (params["amount"] as? NSNumber)?.doubleValue ?? 1
                    guard amount.isFinite && amount >= 0 else { throw Failure("Scroll amount must be nonnegative and finite") }
                    switch params["direction"] as? String {
                    case "down": dy=amount; dx=0
                    case "up": dy = -amount; dx=0
                    case "right": dx=amount; dy=0
                    case "left": dx = -amount; dy=0
                    default: throw Failure("Line scroll requires up, down, left or right direction")
                    }
                } else if unit != "pixels" { throw Failure("Scroll units must be pixels, lines, or wheel_clicks (one Quartz line event per click)") }
                // Public deltas follow document directions: positive y scrolls down.
                guard dy.isFinite && dx.isFinite && abs(dy) <= 100000 && abs(dx) <= 100000,
                      let event = CGEvent(scrollWheelEvent2Source:nil,units:unit == "pixels" ? .pixel : .line,wheelCount:2,wheel1:Int32(-dy.rounded()),wheel2:Int32(-dx.rounded()),wheel3:0) else { throw Failure("Invalid scroll delta") }
                // Establish the hover recipient before posting a wheel event.
                guard let move=CGEvent(mouseEventSource:nil,mouseType:.mouseMoved,mouseCursorPosition:p,mouseButton:.left) else { throw Failure("Cannot create native pointer event") }
                inputEmitted = true
                move.flags=mouseFlags; emit(move)
                try guardPointer(p)
                event.location=p; event.flags=mouseFlags; emit(event)
            } else {
                let buttonName = params["button"] as? String ?? "left"
                guard ["left","right","middle"].contains(buttonName) else { throw Failure("button must be left, right, or middle") }
                let number = buttonName == "right" ? 1 : (buttonName == "middle" ? 2 : 0)
                let button: CGMouseButton = number == 1 ? .right : (number == 2 ? .center : .left)
                let downType: CGEventType = number == 1 ? .rightMouseDown : (number == 2 ? .otherMouseDown : .leftMouseDown)
                let upType: CGEventType = number == 1 ? .rightMouseUp : (number == 2 ? .otherMouseUp : .leftMouseUp)
                let repetitions = name == "click" ? (params["count"] as? Int ?? 1) : 1
                guard (1...3).contains(repetitions) else { throw Failure("click count must be between 1 and 3") }
                for n in 1...repetitions {
                    try guardPointer(p)
                    guard let down=CGEvent(mouseEventSource:nil,mouseType:downType,mouseCursorPosition:p,mouseButton:button) else { throw Failure("Cannot create pointer event") }
                    down.flags=mouseFlags
                    down.setIntegerValueField(.mouseEventClickState,value:Int64(n))
                    inputEmitted = true
                    locked { heldButtons.insert(number); emit(down) }
                    var destination=p
                    if name == "drag" {
                        let duration=params["duration"] as? Double ?? 0.3
                        guard duration.isFinite && duration >= 0 && duration <= 10 else { throw Failure("drag duration must be 0–10 seconds") }
                        let segmentDuration=duration/Double(dragPoints.count-1)
                        for index in 1..<dragPoints.count {
                            let from=dragPoints[index-1]; destination=dragPoints[index]
                            let steps=max(1,Int(segmentDuration/0.01))
                            for step in 1...steps {
                                try guardInput()
                                let fraction=Double(step)/Double(steps)
                                let at=CGPoint(x:from.x+(destination.x-from.x)*fraction,y:from.y+(destination.y-from.y)*fraction)
                                try guardPointer(at)
                                let type: CGEventType = number == 1 ? .rightMouseDragged : (number == 2 ? .otherMouseDragged : .leftMouseDragged)
                                if let drag=CGEvent(mouseEventSource:nil,mouseType:type,mouseCursorPosition:at,mouseButton:button) { drag.flags=mouseFlags; emit(drag) }
                                Thread.sleep(forTimeInterval:segmentDuration/Double(steps))
                            }
                        }
                    }
                    if let up=CGEvent(mouseEventSource:nil,mouseType:upType,mouseCursorPosition:destination,mouseButton:button) {
                        up.flags=mouseFlags
                        up.setIntegerValueField(.mouseEventClickState,value:Int64(n))
                        locked { if heldButtons.remove(number) != nil { emit(up) } }
                    }
                }
            }
        } else if name == "window_focus" { try guardInput() }
        else { throw Failure("Unsupported native macOS action: \(name)") }
        // Allow the target to process queued native input before reporting dispatch.
        Thread.sleep(forTimeInterval:0.08)
        // Focus or window lifetime can legitimately change because of the
        // delivered action (for example Cmd+W). There is no new input to
        // admit here; callers observe effects separately from dispatch.
        try checkInterruption(initial,human)
        return ["status":"dispatched","delivery":"native-hid","target":target,"input_scope":"desktop"]
    }
}
let permissionSettings = [
    "accessibility":"x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "screen_capture":"x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
    "input_monitoring":"x-apple.systempreferences:com.apple.preference.security?Privacy_ListenEvent",
    "files_and_folders":"x-apple.systempreferences:com.apple.preference.security?Privacy_FilesAndFolders"
]
func refreshMonitorAfterGrant() {
    guard eventTap == nil && (AXIsProcessTrusted() || CGPreflightListenEventAccess()) else { return }
    let refresh = { if eventTap == nil { startMonitor() } }
    if Thread.isMainThread { refresh() }
    else { DispatchQueue.main.sync(execute:refresh) }
}
func permissionSetup() -> [String: Any] {
    refreshMonitorAfterGrant()
    var missing: [String] = []
    if !AXIsProcessTrusted() { missing.append("accessibility") }
    if !CGPreflightScreenCaptureAccess() { missing.append("screen_capture") }
    if eventTap == nil { missing.append("input_monitoring") }
    return ["missing":missing,"settings":permissionSettings,
            "message":"Enable Amplifier Reach in macOS Privacy & Security. Set up Mac access opens the next missing permission. Reopen Amplifier Reach if macOS asks; existing grants are kept."]
}
func requestPermissions(_ kind: String) throws -> [String: Any] {
    guard kind == "all" || permissionSettings[kind] != nil else { throw Failure("Unknown macOS permission kind") }
    let missing = permissionSetup()["missing"] as? [String] ?? []
    // One native panel at a time, so a second request doesn't hide the first.
    let requested = kind == "all" ? missing.first : kind
    if let requested {
        DispatchQueue.main.async {
            refreshMonitorAfterGrant()
            switch requested {
            case "accessibility": _ = AXIsProcessTrustedWithOptions([kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String:true] as CFDictionary)
            case "screen_capture":
                // Registration/authorization only. Enumerating shareable
                // content here does not capture any screen pixels.
                SCShareableContent.getExcludingDesktopWindows(true,onScreenWindowsOnly:true) { _, error in
                    if error != nil {
                        DispatchQueue.main.async {
                            if let url = permissionSettings[requested].flatMap(URL.init(string:)) { NSWorkspace.shared.open(url) }
                        }
                    }
                }
                return
            case "input_monitoring": _ = CGRequestListenEventAccess()
            default: break
            }
            if let url = permissionSettings[requested].flatMap(URL.init(string:)) { NSWorkspace.shared.open(url) }
            if eventTap == nil { startMonitor() }
        }
    }
    return ["requested":requested.map { [$0] } ?? [],"permission_setup":permissionSetup(),"grant_requires_os_confirmation":true]
}
func handle(_ request: [String: Any], admitted: UInt64) throws -> Any {
    let target=request["target"] as? [String:Any] ?? [:]
    let params=request["params"] as? [String:Any] ?? [:]
    switch request["method"] as? String {
    case "capabilities":
        refreshMonitorAfterGrant()
        let modernCapture: Bool
        if #available(macOS 14.0, *) { modernCapture = true } else { modernCapture = false }
        return ["platform":"macos","native":true,"model_required":false,"accessibility":AXIsProcessTrusted(),
                "screen_capture":CGPreflightScreenCaptureAccess(),"input_monitoring":eventTap != nil,
                "secure_input_active":IsSecureEventInputEnabled(),
                "display_capture":modernCapture,"region_capture":modernCapture,"overlay_exclusion":modernCapture,"secure_text_redaction":true,
                "clipboard_image":true,
                "bounded_drag":true,"leased_hold":true,"provenance_jitter_filter":true,
                "actions":["keys","type","click","hover","move","scroll","drag","hold","accessibility","set_value","app_open","window_focus","window_close","window_minimize","clipboard_read","clipboard_write","clipboard_capture"],
                "input_features":["click_count":true,"key_repeat":true,"modifiers":true,"drag_path":true,"scroll_origin":true,"scroll_units":["pixels","lines","wheel_clicks"],"wheel_click_definition":"one Quartz line unit per click","hover":true],
                "background_actions":["accessibility","set_value","window_close","window_minimize"],
                "native_input_scope":"desktop","pointer_coordinates":"window-local-points",
                "permission_setup":permissionSetup()] as [String:Any]
    case "request_permissions": return try requestPermissions(params["kind"] as? String ?? "all")
    case "displays": return displays()
    case "targets": return targets()
    case "foreground": return foreground()
    case "observe": return try observe(target,params:params)
    case "action": return try action(target,name:request["action"] as? String ?? "",params:params,admitted:admitted)
    case "activity": return activity(target)
    case "release_inputs": return releaseInputs()
    default: throw Failure("Unknown native helper method")
    }
}
func reply(_ value: [String: Any]) {
    outputLock.lock(); defer { outputLock.unlock() }
    if let data=try? JSONSerialization.data(withJSONObject:value,options:[.sortedKeys]) {
        FileHandle.standardOutput.write(data); FileHandle.standardOutput.write(Data([10]))
    }
}
// Normal exit, transport EOF and catchable termination all release input.
// SIGKILL / host power loss cannot execute cleanup code.
atexit { releaseInputs(); releaseTestPasteboardIfConfigured() }
let terminationSignals = [SIGTERM, SIGINT, SIGHUP].map { signum -> DispatchSourceSignal in
    signal(signum, SIG_IGN)
    let source = DispatchSource.makeSignalSource(signal: signum, queue: .global(qos: .userInteractive))
    source.setEventHandler { releaseInputs(); exit(0) }
    source.resume()
    return source
}
startMonitor()
DispatchQueue.global(qos:.userInitiated).async {
    while let line=readLine() {
        guard let data=line.data(using:.utf8), let request=(try? JSONSerialization.jsonObject(with:data)) as? [String:Any], let id=request["id"] as? String else { continue }
        let admitted = locked { generation }
        DispatchQueue.global(qos:.userInitiated).async {
            do { reply(["id":id,"result":try handle(request,admitted:admitted)]) }
            catch {
                var failure: [String:Any] = ["id":id,"error":String(describing:error)]
                if let typed = error as? Failure {
                    if let code = typed.code { failure["error_code"] = code }
                    if let details = typed.details { failure["error_details"] = details }
                }
                reply(failure)
            }
        }
    }
    releaseInputs(); exit(0)
}
CFRunLoopRun()
