import CoreGraphics
import Foundation

// Untagged test events simulate another input source. They are not evidence of
// a person physically using the device. Compile before timing an interruption.
let args = CommandLine.arguments
guard args.count == 4, let x = Double(args[2]), let y = Double(args[3]) else { exit(2) }
let types: [String: CGEventType] = ["move":.mouseMoved,"down":.leftMouseDown,"up":.leftMouseUp]
guard let type = types[args[1]], let event = CGEvent(mouseEventSource:nil,mouseType:type,mouseCursorPosition:CGPoint(x:x,y:y),mouseButton:.left) else { exit(2) }
event.post(tap:.cghidEventTap)
