import Cocoa

final class Pad: NSView {
    var label: NSTextField!
    var drags = 0
    var scrolls = 0
    override var acceptsFirstResponder: Bool { true }
    override func draw(_ rect: NSRect) { NSColor.controlBackgroundColor.setFill(); bounds.fill() }
    override func mouseDown(with event: NSEvent) {
        label.stringValue = "pointer down"
        if let marker = ProcessInfo.processInfo.environment["AMPLIFIER_REACH_NATIVE_INTERRUPT_MARKER"],
           let mode = try? String(contentsOfFile:marker+".armed",encoding:.utf8) {
            try? FileManager.default.removeItem(atPath:marker+".armed")
            try? Data("mouse down\n".utf8).write(to:URL(fileURLWithPath:marker+".started"))
            if mode == "block" { Thread.sleep(forTimeInterval:2) }
            try? Data("ready\n".utf8).write(to:URL(fileURLWithPath:marker+".finished"))
        }
    }
    override func mouseDragged(with event: NSEvent) { drags += 1; label.stringValue = "drag \(drags)" }
    override func mouseUp(with event: NSEvent) { label.stringValue = "pointer up \(drags)" }
    override func scrollWheel(with event: NSEvent) { scrolls += 1; label.stringValue = "scroll \(scrolls)" }
}
// Like a browser window, its Accessibility title is not the name the window server reports.
final class TwinWindow: NSWindow {
    override func accessibilityTitle() -> String? { "Shared accessibility title" }
}
final class Fixture: NSObject, NSApplicationDelegate {
    var windows: [NSWindow] = []
    var counters: [ObjectIdentifier:Int] = [:]
    func applicationDidFinishLaunching(_ note: Notification) {
        let menu=NSMenu()
        let editItem=NSMenuItem();menu.addItem(editItem)
        let edit=NSMenu(title:"Edit");editItem.submenu=edit
        edit.addItem(withTitle:"Select All",action:#selector(NSText.selectAll(_:)),keyEquivalent:"a")
        NSApplication.shared.mainMenu=menu
        // Twins occupy identical bounds, as maximized or tiled windows do.
        let twins=ProcessInfo.processInfo.environment["AMPLIFIER_REACH_NATIVE_FIXTURE_TWINS"] != nil
        for (index,name) in ["A","B"].enumerated() {
            let offset=twins ? 0 : index*80
            let window=(twins ? TwinWindow.self : NSWindow.self).init(contentRect:NSRect(x:100+offset,y:150+offset,width:560,height:360),styleMask:[.titled,.closable,.miniaturizable,.resizable],backing:.buffered,defer:false)
            let prefix=ProcessInfo.processInfo.environment["AMPLIFIER_REACH_NATIVE_FIXTURE_PREFIX"] ?? ""
            window.title="\(prefix)Amplifier Reach Native Test \(name)"; window.isReleasedWhenClosed=false
            let content=window.contentView!
            let field=NSTextField(frame:NSRect(x:30,y:275,width:490,height:30))
            field.identifier=NSUserInterfaceItemIdentifier("reach-entry-\(name)")
            field.setAccessibilityIdentifier("reach-entry-\(name)")
            field.stringValue="original \(name)";content.addSubview(field)
            let status=NSTextField(labelWithString:"count 0")
            status.frame=NSRect(x:230,y:220,width:270,height:30)
            status.setAccessibilityIdentifier("reach-status-\(name)");content.addSubview(status)
            let button=NSButton(title:"Increment \(name)",target:self,action:#selector(increment(_:)))
            button.frame=NSRect(x:30,y:220,width:180,height:35);button.tag=index
            content.addSubview(button)
            let pad=Pad(frame:NSRect(x:30,y:30,width:490,height:160));pad.label=status
            pad.setAccessibilityElement(true);pad.setAccessibilityRole(.group)
            pad.setAccessibilityIdentifier("reach-pad-\(name)");pad.setAccessibilityLabel("Pointer test \(name)")
            content.addSubview(pad)
            window.makeKeyAndOrderFront(nil);windows.append(window)
        }
    }
    @objc func increment(_ sender:NSButton) {
        let key=ObjectIdentifier(sender);let value=(counters[key] ?? 0)+1;counters[key]=value
        let status=windows[sender.tag].contentView!.subviews.compactMap{$0 as? NSTextField}.last!
        status.stringValue="count \(value)"
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender:NSApplication)->Bool { true }
}
let app=NSApplication.shared
let delegate=Fixture();app.delegate=delegate
app.setActivationPolicy(.regular)
app.run()
