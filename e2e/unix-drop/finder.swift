import AppKit
import ApplicationServices

let mode = CommandLine.arguments[2]
let scratch = URL(fileURLWithPath: FileManager.default.currentDirectoryPath, isDirectory: true)
let dest = scratch.appendingPathComponent("rd-check-" + UUID().uuidString.prefix(8), isDirectory: true)
let old = CGEvent(source: nil)?.location
let initial = NSPasteboard.general.changeCount

func value(_ object: AXUIElement, _ key: String) -> CFTypeRef? {
    var result: CFTypeRef?
    guard AXUIElementCopyAttributeValue(object, key as CFString, &result) == .success else { return nil }
    return result
}

func window() -> AXUIElement? {
    guard let app = NSWorkspace.shared.frontmostApplication,
        app.bundleIdentifier == "com.apple.finder" else { return nil }
    let finder = AXUIElementCreateApplication(app.processIdentifier)
    guard let current = value(finder, kAXFocusedWindowAttribute) else { return nil }
    let win = current as! AXUIElement
    return (value(win, kAXTitleAttribute) as? String) == dest.lastPathComponent ? win : nil
}

func position() -> CGPoint? {
    guard let win = window(), let origin = value(win, kAXPositionAttribute),
        let size = value(win, kAXSizeAttribute) else { return nil }
    var o = CGPoint.zero, s = CGSize.zero
    guard AXValueGetValue(origin as! AXValue, .cgPoint, &o),
        AXValueGetValue(size as! AXValue, .cgSize, &s) else { return nil }
    return CGPoint(x: round(o.x + s.width * 0.74), y: round(o.y + s.height * 0.61))
}

func run() throws -> Int32 {
    var point = CGPoint(x: -30000, y: -30000)
    try FileManager.default.createDirectory(at: dest, withIntermediateDirectories: false)
    if mode != "reject" {
        guard AXIsProcessTrusted(), NSWorkspace.shared.open(dest) else { return 11 }
        let deadline = Date().addingTimeInterval(6)
        while position() == nil && Date() < deadline { Thread.sleep(forTimeInterval: 0.1) }
        guard let p = position(), NSEvent.pressedMouseButtons == 0 else { return 12 }
        point = p
    }
    defer {
        if let old = old, let current = CGEvent(source:nil)?.location,
           abs(current.x - point.x) < 2 && abs(current.y - point.y) < 2 {
            CGWarpMouseCursorPosition(old)
        }
        if let win = window(), let button = value(win, kAXCloseButtonAttribute) {
            AXUIElementPerformAction(button as! AXUIElement, kAXPressAction as CFString)
        }
    }
    let process = Process()
    process.executableURL = URL(fileURLWithPath: CommandLine.arguments[1])
    process.arguments = [String(Int(point.x)), String(Int(point.y)), dest.path, mode]
    try process.run()
    process.waitUntilExit()
    let unchanged = NSPasteboard.general.changeCount == initial
    FileHandle.standardError.write(Data("Finder test \(mode), clipboard unchanged=\(unchanged)\n".utf8))
    return unchanged ? process.terminationStatus : 13
}

exit(try run())
