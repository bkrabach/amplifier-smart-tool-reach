import Cocoa

// Synthetic native modal windows only; never uses a person's documents.
final class ModalFixture: NSObject, NSApplicationDelegate {
    var owner: NSWindow!
    var panel: NSPanel!
    var sheet: NSPanel!
    @objc func openSheet() {
        guard sheet == nil else { return }
        sheet = NSPanel(contentRect:NSRect(x:0,y:0,width:360,height:150),styleMask:[.titled],backing:.buffered,defer:false)
        sheet.title = "Amplifier Reach Modal Sheet"
        let field = NSTextField(frame:NSRect(x:20,y:60,width:320,height:26))
        field.setAccessibilityIdentifier("reach-sheet-input")
        sheet.contentView!.addSubview(field)
        panel.beginSheet(sheet)
        sheet.makeFirstResponder(field)
    }
    func applicationDidFinishLaunching(_ notification: Notification) {
        // NSPanel cannot be the application's main window by default. Model a
        // normal app's dialog instead of leaving the fixture without any
        // eligible main window (unlike the real System Settings Open dialog).
        owner = NSWindow(contentRect:NSRect(x:100,y:140,width:600,height:400),styleMask:[.titled,.closable],backing:.buffered,defer:false)
        owner.title = "Amplifier Reach Modal Owner"
        owner.makeKeyAndOrderFront(nil)
        owner.makeMain()
        NSApplication.shared.activate(ignoringOtherApps:true)
        panel = NSPanel(contentRect:NSRect(x:180,y:230,width:420,height:230),styleMask:[.titled,.closable],backing:.buffered,defer:false)
        panel.title = "Amplifier Reach Modal Fixture"
        panel.level = .modalPanel
        panel.hidesOnDeactivate = false
        let field = NSTextField(frame:NSRect(x:20,y:140,width:380,height:26))
        field.setAccessibilityIdentifier("reach-modal-input")
        panel.contentView!.addSubview(field)
        let button = NSButton(title:"Open test sheet",target:self,action:#selector(openSheet))
        button.frame = NSRect(x:20,y:70,width:180,height:32)
        button.setAccessibilityIdentifier("reach-open-sheet")
        panel.contentView!.addSubview(button)
        panel.makeKeyAndOrderFront(nil)
        panel.makeFirstResponder(field)
        DispatchQueue.main.asyncAfter(deadline:.now()+1) {
            let state: [String:Any] = ["fixture_active":NSApp.isActive,
                "main_window":NSApp.mainWindow?.title ?? "none", "key_window":NSApp.keyWindow?.title ?? "none",
                "panel_can_become_key":self.panel.canBecomeKey, "panel_can_become_main":self.panel.canBecomeMain]
            if let data=try? JSONSerialization.data(withJSONObject:state,options:[.sortedKeys]) {
                FileHandle.standardError.write(data);FileHandle.standardError.write(Data([10]))
            }
        }
    }
}
let application = NSApplication.shared
// Match an ordinary app that owns a modal dialog. Accessory-only applications
// do not necessarily become NSWorkspace's frontmost application on activation.
application.setActivationPolicy(.regular)
let fixture = ModalFixture()
application.delegate = fixture
application.run()
