import Cocoa

// Synthetic native modal windows only; never uses a person's documents.
final class ModalFixture: NSObject, NSApplicationDelegate {
    var panel: NSPanel!
    var sheet: NSPanel!
    @objc func openSheet() {
        guard sheet == nil else { return }
        sheet = NSPanel(contentRect:NSRect(x:0,y:0,width:360,height:150),styleMask:[.titled],backing:.buffered,defer:false)
        sheet.title = "Reach Modal Sheet"
        let field = NSTextField(frame:NSRect(x:20,y:60,width:320,height:26))
        field.setAccessibilityIdentifier("reach-sheet-input")
        sheet.contentView!.addSubview(field)
        panel.beginSheet(sheet)
        sheet.makeFirstResponder(field)
    }
    func applicationDidFinishLaunching(_ notification: Notification) {
        panel = NSPanel(contentRect:NSRect(x:180,y:230,width:420,height:230),styleMask:[.titled,.closable],backing:.buffered,defer:false)
        panel.title = "Reach Modal Fixture"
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
    }
}
let application = NSApplication.shared
// Match an ordinary app that owns a modal dialog. Accessory-only applications
// do not necessarily become NSWorkspace's frontmost application on activation.
application.setActivationPolicy(.regular)
let fixture = ModalFixture()
application.delegate = fixture
application.run()
