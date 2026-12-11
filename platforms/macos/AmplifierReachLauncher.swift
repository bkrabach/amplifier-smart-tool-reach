import Cocoa
import ApplicationServices
import ScreenCaptureKit

// Finder launches this small native app. The bundled runner owns the server;
// the launcher only starts/stops its own child and opens its local interface.
final class AmplifierReachLauncher: NSObject, NSApplicationDelegate, NSMenuDelegate {
    var server: Process?
    var status: NSStatusItem?
    var closing = false
    var accessTimer: Timer?
    var requestedPermission: String?
    var setupLog: FileHandle?
    var lastPermissionState = ""
    var runnerURL: URL?
    var stateArguments: [String] = []
    var dashboardOpener: Process?
    var activityTimer: Timer?
    var activityItem: NSMenuItem?
    var interruptItem: NSMenuItem?
    var accessItem: NSMenuItem?
    var interruptProcess: Process?
    var shownState: String?
    let port = 7331
    func applicationDidFinishLaunching(_ notification: Notification) {
        let menu = NSMenu()
        // Open and Quit are always there. The rest appears only while it applies: what an assistant is
        // doing and Interrupt while one works, and Mac access while a permission is still missing.
        menu.addItem(withTitle:"Open Amplifier Reach",action:#selector(openReach),keyEquivalent:"")
        accessItem = menu.addItem(withTitle:"Set Up Mac Access…",action:#selector(setUpAccess),keyEquivalent:"")
        activityItem = menu.addItem(withTitle:"Ready",action:nil,keyEquivalent:"")
        activityItem?.isEnabled = false
        activityItem?.isHidden = true
        interruptItem = menu.addItem(withTitle:"Interrupt",action:#selector(interruptWork),keyEquivalent:"")
        interruptItem?.isHidden = true
        menu.addItem(NSMenuItem.separator())
        menu.addItem(withTitle:"Quit Amplifier Reach",action:#selector(quitReach),keyEquivalent:"q")
        for item in menu.items { item.target = self }
        menu.delegate = self
        status = NSStatusBar.system.statusItem(withLength:NSStatusItem.squareLength)
        showMark(state:"idle",description:"Ready")
        status?.menu = menu
        do {
            let contents = Bundle.main.bundleURL.appendingPathComponent("Contents")
            let runner = contents.appendingPathComponent("Resources/runner/amplifier-reach")
            let helper = contents.appendingPathComponent("Helpers/Amplifier Reach Control.app/Contents/MacOS/amplifier-reach-macos-helper")
            guard FileManager.default.isExecutableFile(atPath:runner.path), FileManager.default.isExecutableFile(atPath:helper.path) else {
                throw NSError(domain:"Amplifier Reach",code:1,userInfo:[NSLocalizedDescriptionKey:"The Amplifier Reach app is incomplete. Download it again."])
            }
            let logs = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/Amplifier Reach")
            try FileManager.default.createDirectory(at:logs,withIntermediateDirectories:true,attributes:[.posixPermissions:0o700])
            let log = logs.appendingPathComponent("companion.log")
            if !FileManager.default.fileExists(atPath:log.path) { FileManager.default.createFile(atPath:log.path,contents:nil,attributes:[.posixPermissions:0o600]) }
            let handle = try FileHandle(forWritingTo:log);handle.seekToEndOfFile()
            setupLog = handle
            let process = Process()
            process.executableURL = runner
            var arguments: [String] = []
            // Optional isolated state for installed qualification or an explicit
            // separate installation. Ordinary Finder launch needs no arguments.
            let launchArguments = ProcessInfo.processInfo.arguments
            if let index = launchArguments.firstIndex(of:"--state-dir"), index+1 < launchArguments.count {
                arguments += ["--state-dir",launchArguments[index+1]]
            }
            runnerURL = runner
            stateArguments = arguments
            let quiet = launchArguments.contains("--quiet")
            arguments += ["serve","--host","127.0.0.1","--port",String(port)]
            if !quiet { arguments += ["--open"] }
            if !quiet || launchArguments.contains("--remote") { arguments += ["--remote"] }
            process.arguments = arguments
            var environment = ProcessInfo.processInfo.environment
            environment["AMPLIFIER_REACH_MACOS_HELPER"] = helper.path
            process.environment = environment
            process.standardOutput = handle;process.standardError = handle
            process.terminationHandler = { [weak self] child in
                DispatchQueue.main.async {
                    guard let self, !self.closing else { return }
                    self.showError("Amplifier Reach stopped (\(child.terminationStatus)). Its diagnostics are in Library/Logs/Amplifier Reach/companion.log. Quit and reopen Amplifier Reach to try again.")
                }
            }
            try process.run();server = process
            activityTimer = Timer.scheduledTimer(withTimeInterval:0.5,repeats:true) { [weak self] _ in
                self?.showActivity()
            }
            // Guide first launch through the OS grants automatically. Only the
            // person confirms them; a pending pane is never repeatedly opened.
            if !quiet {
                accessTimer = Timer.scheduledTimer(withTimeInterval:2,repeats:true) { [weak self] _ in
                    self?.advanceAccessSetup()
                }
            }
        } catch { showError(error.localizedDescription) }
    }
    func applicationShouldHandleReopen(_ sender:NSApplication,hasVisibleWindows:Bool)->Bool { openReach();return true }
    @objc func openReach() {
        guard let runner = runnerURL, dashboardOpener?.isRunning != true else { return }
        let process = Process()
        process.executableURL = runner
        process.arguments = stateArguments + ["open"]
        process.standardOutput = FileHandle.nullDevice
        process.standardError = setupLog ?? FileHandle.nullDevice
        process.terminationHandler = { [weak self] child in
            DispatchQueue.main.async {
                self?.dashboardOpener = nil
                if child.terminationStatus != 0 {
                    self?.showError("Try Open Amplifier Reach again; if it keeps failing, quit and reopen Amplifier Reach.",title:"Amplifier Reach couldn't open")
                }
            }
        }
        do { try process.run();dashboardOpener = process }
        catch { showError("Quit and reopen Amplifier Reach to try again.",title:"Amplifier Reach couldn't open") }
    }
    func nextMissingPermission() -> String? {
        let accessibility = AXIsProcessTrusted()
        let screen = CGPreflightScreenCaptureAccess()
        let input = inputMonitorAvailable()
        let state = "accessibility=\(accessibility) screen_capture=\(screen) input_monitoring=\(input)"
        if state != lastPermissionState { logSetup(state);lastPermissionState = state }
        if !accessibility { return "Privacy_Accessibility" }
        if !screen { return "Privacy_ScreenCapture" }
        if !input { return "Privacy_ListenEvent" }
        return nil
    }
    func logSetup(_ message: String) {
        if let bytes = ("Amplifier Reach permission setup: " + message + "\n").data(using:.utf8) {
            try? setupLog?.write(contentsOf:bytes)
        }
    }
    func inputMonitorAvailable() -> Bool {
        if CGPreflightListenEventAccess() { return true }
        guard AXIsProcessTrusted() else { return false }
        // Accessibility can already enable the helper's listen-only tap.
        // Probe that capability instead of requesting a redundant OS grant.
        let mask = CGEventMask(1) << CGEventType.keyDown.rawValue
        guard let tap = CGEvent.tapCreate(tap:.cgSessionEventTap,place:.headInsertEventTap,options:.listenOnly,
            eventsOfInterest:mask,callback:{ _,_,event,_ in Unmanaged.passUnretained(event) },userInfo:nil) else { return false }
        CFMachPortInvalidate(tap)
        return true
    }
    func advanceAccessSetup() {
        guard !closing else { return }
        guard let pane = nextMissingPermission() else {
            accessTimer?.invalidate();accessTimer = nil;requestedPermission = nil
            return
        }
        guard pane != requestedPermission else { return }
        requestAccess(pane)
    }
    func requestAccess(_ pane: String) {
        requestedPermission = pane
        logSetup("request=\(pane)")
        NSApplication.shared.activate(ignoringOtherApps:true)
        switch pane {
        case "Privacy_Accessibility":
            _ = AXIsProcessTrustedWithOptions([kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String:true] as CFDictionary)
        case "Privacy_ScreenCapture":
            // Ask the capture framework to register this app and present the
            // system's authorization. No screen pixels are captured here.
            SCShareableContent.getExcludingDesktopWindows(true,onScreenWindowsOnly:true) { [weak self] _, error in
                DispatchQueue.main.async {
                    let nativeError = error as NSError?
                    self?.logSetup("screen_request_complete granted=\(CGPreflightScreenCaptureAccess()) error_domain=\(nativeError?.domain ?? "none") error_code=\(nativeError?.code ?? 0)")
                    if error != nil {
                        NSWorkspace.shared.open(URL(string:"x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture")!)
                    } else { self?.advanceAccessSetup() }
                }
            }
            return
        case "Privacy_ListenEvent":
            _ = CGRequestListenEventAccess()
        default: return
        }
        NSWorkspace.shared.open(URL(string:"x-apple.systempreferences:com.apple.preference.security?\(pane)")!)
    }
    func showActivity() {
        let root: URL
        if stateArguments.count >= 2 { root = URL(fileURLWithPath:stateArguments[1]) }
        else {
            let base = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support")
            let current = base.appendingPathComponent("Amplifier Reach")
            let legacy = base.appendingPathComponent("Reach")
            root = !FileManager.default.fileExists(atPath:current.appendingPathComponent("reach.sqlite3").path) && FileManager.default.fileExists(atPath:legacy.appendingPathComponent("reach.sqlite3").path) ? legacy : current
        }
        var state = "idle"
        if server?.isRunning == true,
           let data = try? Data(contentsOf:root.appendingPathComponent("activity.json")),
           let object = (try? JSONSerialization.jsonObject(with:data)) as? [String:Any],
           let current = object["state"] as? String { state = current }
        let descriptions = ["working":"An assistant is working", "waiting":"An assistant is waiting while you use this Mac", "cancelling":"Interrupting current work…", "idle":"Ready"]
        activityItem?.title = descriptions[state] ?? "Ready"
        activityItem?.isHidden = state == "idle"
        interruptItem?.isHidden = state == "idle"
        // A menu-bar indicator cannot cover the selected window's captured content.
        showMark(state:state,description:descriptions[state] ?? "Ready")
    }
    // The menu-bar item is the mark alone; the name is in the tooltip, in what VoiceOver reads and in the menu.
    func showMark(state:String,description:String) {
        guard state != shownState, let button = status?.button else { return }
        shownState = state
        button.image = AmplifierReachLauncher.mark(working:state != "idle")
        button.toolTip = "Amplifier Reach — " + description
        button.setAccessibilityLabel("Amplifier Reach, " + description)
    }
    // The mark is the R of the project's site, one stroke in a 64-unit box, cut out of a filled square. While an
    // agent has work on this Mac a dot sits on the square's top right corner, set off from it by a gap, so the two
    // states differ in shape and not only in colour, and the mark itself stays where it is. A template image takes
    // the menu bar's own colour in light and dark appearance.
    static func mark(working:Bool) -> NSImage {
        let image = NSImage(size:NSSize(width:18,height:18),flipped:true) { _ in
            // Stroke centres sit a quarter point off the half-point grid, so a 1.5 point stroke has sharp edges
            // on a display with two pixels to the point.
            func stroke(left:CGFloat,top:CGFloat,bowl:CGFloat) {
                let path = NSBezierPath(), scale = bowl/18
                func at(_ x:CGFloat,_ y:CGFloat) -> NSPoint { NSPoint(x:left+(x-18)*scale,y:top+(y-18)*scale) }
                path.move(to:at(18,46));path.line(to:at(18,18));path.line(to:at(31,18))
                path.curve(to:at(31,36),controlPoint1:at(46,18),controlPoint2:at(46,36))
                path.line(to:at(18,36));path.move(to:at(32,36));path.line(to:at(45,46))
                path.lineWidth = 1.5;path.lineJoinStyle = .round;path.lineCapStyle = .round
                path.stroke()
            }
            func disc(radius:CGFloat) { NSBezierPath(ovalIn:NSRect(x:15-radius,y:3-radius,width:2*radius,height:2*radius)).fill() }
            NSColor.black.set()
            guard let context = NSGraphicsContext.current?.cgContext else { return false }
            // Inside its own layer a cut-out removes only the square's pixels, never what lies under the image.
            context.saveGState()
            context.beginTransparencyLayer(auxiliaryInfo:nil)
            NSBezierPath(roundedRect:NSRect(x:1,y:1,width:16,height:16),xRadius:4,yRadius:4).fill()
            context.setBlendMode(.destinationOut)
            stroke(left:5.25,top:5.25,bowl:5)
            if working {
                // The dot keeps within the square's own box: a 4 point disc with a 1 point gap around it.
                disc(radius:3)
                context.setBlendMode(.normal)
                disc(radius:2)
            }
            context.endTransparencyLayer()
            context.restoreGState()
            return true
        }
        image.isTemplate = true
        return image
    }
    @objc func interruptWork() {
        guard let runner = runnerURL, interruptProcess?.isRunning != true else { return }
        let process = Process()
        process.executableURL = runner
        process.arguments = stateArguments + ["interrupt"]
        process.standardOutput = FileHandle.nullDevice
        process.standardError = setupLog ?? FileHandle.nullDevice
        process.terminationHandler = { [weak self] child in
            DispatchQueue.main.async {
                self?.interruptProcess = nil
                if child.terminationStatus != 0 {
                    self?.showError("Open Amplifier Reach to check its connection and interrupt current work.",title:"Interruption could not be delivered")
                }
            }
        }
        do { try process.run(); interruptProcess = process }
        catch { showError(error.localizedDescription,title:"Interruption could not be delivered") }
    }
    @objc func setUpAccess() {
        guard let pane = nextMissingPermission() else { openReach(); return }
        requestAccess(pane)
        if accessTimer == nil {
            accessTimer = Timer.scheduledTimer(withTimeInterval:2,repeats:true) { [weak self] _ in
                self?.advanceAccessSetup()
            }
        }
    }
    // Asked each time the menu opens, so the entry goes away once access is complete.
    func menuNeedsUpdate(_ menu: NSMenu) { accessItem?.isHidden = nextMissingPermission() == nil }
    @objc func quitReach() { NSApplication.shared.terminate(nil) }
    func applicationWillTerminate(_ notification:Notification) {
        closing = true
        accessTimer?.invalidate()
        activityTimer?.invalidate()
        if server?.isRunning == true { server?.terminate() }
    }
    func showError(_ message:String,title:String="Amplifier Reach couldn't start") {
        let alert=NSAlert();alert.messageText=title;alert.informativeText=message
        alert.addButton(withTitle:"OK");alert.runModal()
    }
}
let app=NSApplication.shared
let delegate=AmplifierReachLauncher();app.delegate=delegate
app.setActivationPolicy(.accessory)
app.run()
