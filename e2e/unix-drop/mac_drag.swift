import AppKit
import ApplicationServices

guard ProcessInfo.processInfo.environment["GITHUB_ACTIONS"] == "true" else { exit(2) }
setbuf(stdout, nil)
let app = NSApplication.shared
let base = URL(fileURLWithPath: FileManager.default.currentDirectoryPath, isDirectory: true)
let dest = base.appendingPathComponent("rd-mac-live-drop", isDirectory: true)
let finder = "com.apple.finder"
let rustdesk = "com.carriez.rustdesk"

enum Failure: Error { case access, window, placement, source, pointer, capture, video }

func attribute(_ element: AXUIElement, _ key: String) -> CFTypeRef? {
    var result: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, key as CFString, &result) == .success else { return nil }
    return result
}

func window(_ id: String, title: String) throws -> AXUIElement {
    let deadline = Date().addingTimeInterval(10)
    while Date() < deadline {
        for process in NSRunningApplication.runningApplications(withBundleIdentifier: id) {
            let app = AXUIElementCreateApplication(process.processIdentifier)
            guard let windows = attribute(app, kAXWindowsAttribute) as? [AXUIElement] else { continue }
            for win in windows {
                if let name = attribute(win, kAXTitleAttribute) as? String, name.contains(title) {
                    return win
                }
            }
        }
        RunLoop.current.run(until: Date().addingTimeInterval(0.1))
    }
    print("Window not found", id)
    throw Failure.window
}

func requireAX(_ result: AXError, _ step: String) throws {
    if result == .success { return }
    print("Window action failed", step, result.rawValue)
    throw Failure.placement
}

func place(_ win: AXUIElement, frame: CGRect) throws {
    try requireAX(AXUIElementSetMessagingTimeout(win, 12), "window response timeout")
    var origin = frame.origin, size = frame.size
    guard let dimensions = AXValueCreate(.cgSize, &size), let point = AXValueCreate(.cgPoint, &origin)
    else { throw Failure.placement }
    try requireAX(AXUIElementSetAttributeValue(win, kAXSizeAttribute as CFString, dimensions), "size")
    try requireAX(AXUIElementSetAttributeValue(win, kAXPositionAttribute as CFString, point), "position")
    try requireAX(AXUIElementPerformAction(win, kAXRaiseAction as CFString), "raise")
}

func bounds(_ win: AXUIElement) throws -> CGRect {
    var origin = CGPoint.zero, size = CGSize.zero
    guard let pos = attribute(win, kAXPositionAttribute), let dimensions = attribute(win, kAXSizeAttribute),
          AXValueGetValue(pos as! AXValue, .cgPoint, &origin),
          AXValueGetValue(dimensions as! AXValue, .cgSize, &size)
    else { throw Failure.placement }
    return CGRect(origin: origin, size: size)
}

func owner(_ point: CGPoint) -> String? {
    var result: AXUIElement?
    var pid: pid_t = 0
    let system = AXUIElementCreateSystemWide()
    guard AXUIElementCopyElementAtPosition(system, Float(point.x), Float(point.y), &result) == .success,
          let element = result, AXUIElementGetPid(element, &pid) == .success else { return nil }
    return NSRunningApplication(processIdentifier: pid)?.bundleIdentifier
}

func reportWindow(_ label: String, _ point: CGPoint) {
    var result: AXUIElement?
    let system = AXUIElementCreateSystemWide()
    let status = AXUIElementCopyElementAtPosition(system, Float(point.x), Float(point.y), &result)
    guard status == .success, let element = result else {
        print("Window at", label, "AX status", status.rawValue)
        return
    }
    let top = attribute(element, kAXWindowAttribute) ?? element
    let title = attribute(top as! AXUIElement, kAXTitleAttribute) as? String
    print("Window at", label, point, owner(point) as Any, "viewer", title?.contains("127.0.0.1") == true)
    print("Destination folder", title == dest.lastPathComponent)
    print("Main window", title == "RustDesk")
    if let rect = try? bounds(top as! AXUIElement) { print("Hit bounds", rect) }
}

func sample(_ point: CGPoint) throws -> NSColor {
    let capture = Process()
    let image = base.appendingPathComponent("point.png")
    let region = "-R\(Int(point.x) - 4),\(Int(point.y) - 4),8,8"
    capture.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
    capture.arguments = ["-x", region, image.path]
    try capture.run()
    capture.waitUntilExit()
    guard capture.terminationStatus == 0,
          let data = NSBitmapImageRep(data: try Data(contentsOf: image)),
          let color = data.colorAt(x: data.pixelsWide / 2, y: data.pixelsHigh / 2)?.usingColorSpace(.sRGB)
    else { throw Failure.capture }
    return color
}

// Verify the target is really visible through the remote canvas after resizing the viewer.
func verifyVideo(_ source: CGPoint, target: CGPoint, height: CGFloat) throws {
    let frame = NSRect(x: target.x - 100, y: height - target.y - 100, width: 200, height: 200)
    let marker = NSPanel(contentRect: frame, styleMask: .nonactivatingPanel, backing: .buffered, defer: false)
    marker.backgroundColor = .magenta
    marker.level = .floating
    marker.ignoresMouseEvents = true
    marker.orderFrontRegardless()
    defer { marker.orderOut(nil) }
    let deadline = Date().addingTimeInterval(12)
    while Date() < deadline {
        RunLoop.current.run(until: Date().addingTimeInterval(0.1))
        let color = try sample(source)
        if color.redComponent > 0.75 && color.blueComponent > 0.75 && color.greenComponent < 0.3 {
            print("Verified the live Finder position in the Flutter canvas")
            return
        }
    }
    throw Failure.video
}

func placeHome(_ viewer: AXUIElement) throws {
    var pid: pid_t = 0
    guard AXUIElementGetPid(viewer, &pid) == .success else { throw Failure.window }
    let app = AXUIElementCreateApplication(pid)
    guard let windows = attribute(app, kAXWindowsAttribute) as? [AXUIElement] else { throw Failure.window }
    // Activating the viewer raises all of its application's windows above Finder.
    for win in windows where attribute(win, kAXTitleAttribute) as? String == "RustDesk" {
        try place(win, frame: CGRect(x: 0, y: 40, width: 780, height: 500))
        print("Home bounds", try bounds(win))
    }
}

func layout(_ size: CGSize) throws -> (drop: CGPoint, target: CGPoint) {
    guard AXIsProcessTrusted(), NSWorkspace.shared.open(dest) else { throw Failure.access }
    let folder = try window(finder, title: dest.lastPathComponent)
    let viewer = try window(rustdesk, title: "127.0.0.1")
    let half = floor(size.width / 2)
    let frame = CGRect(x: 0, y: 50, width: half, height: size.height - 130)
    try placeHome(viewer)
    try place(folder, frame: frame)
    try place(viewer, frame: frame.offsetBy(dx: half, dy: 0))
    let target = CGPoint(x: size.width * 0.34, y: size.height * 0.72)
    let deadline = Date().addingTimeInterval(8)
    var source = CGPoint.zero
    repeat {
        let rect = try bounds(viewer)
        let scale = rect.width / size.width
        source = CGPoint(x: rect.minX + target.x * scale, y: rect.midY + (target.y - size.height / 2) * scale)
        if owner(source) == rustdesk && owner(target) == finder {
            print("Display", size, "Finder", try bounds(folder), "Flutter", rect)
            try verifyVideo(source, target: target, height: size.height)
            return (source, target)
        }
        RunLoop.current.run(until: Date().addingTimeInterval(0.1))
    } while Date() < deadline
    print("Owners", source, owner(source) as Any, target, owner(target) as Any)
    reportWindow("missed target", target)
    print("Final bounds", try bounds(viewer), try bounds(folder))
    throw Failure.placement
}

func findItem(_ element: AXUIElement) -> CGRect? {
    for key in [kAXFilenameAttribute, kAXTitleAttribute, kAXValueAttribute, kAXDescriptionAttribute] {
        if let name = attribute(element, key) as? String, name == "bundle" || name.hasPrefix("bundle,") {
            return try? bounds(element)
        }
    }
    for child in attribute(element, kAXChildrenAttribute) as? [AXUIElement] ?? [] {
        if let rect = findItem(child) { return rect }
    }
    return nil
}

func selectFiles() throws -> CGPoint {
    let dir = base.appendingPathComponent("rd-mac-source", isDirectory: true)
    let files = ["bundle", "blank file.txt"].map { dir.appendingPathComponent($0) }
    NSWorkspace.shared.activateFileViewerSelecting(files)
    let win = try window(finder, title: dir.lastPathComponent)
    try place(win, frame: CGRect(x: 0, y: 40, width: 840, height: 500))
    let deadline = Date().addingTimeInterval(8)
    while Date() < deadline {
        RunLoop.current.run(until: Date().addingTimeInterval(0.1))
        if let rect = findItem(win), !rect.isEmpty {
            let point = CGPoint(x: rect.midX, y: rect.midY)
            if owner(point) == finder, try bounds(win).contains(point) {
                print("Finder selection bounds", rect)
                return point
            }
        }
    }
    throw Failure.source
}

func post(_ type: CGEventType, _ point: CGPoint) throws {
    guard let event = CGEvent(mouseEventSource: nil, mouseType: type, mouseCursorPosition: point,
                              mouseButton: .left) else { throw Failure.pointer }
    event.setIntegerValueField(.mouseEventClickState, value: 1)
    event.post(tap: .cghidEventTap)
}

func gesture(from origin: CGPoint, to drop: CGPoint) throws {
    let board = NSPasteboard(name: .drag)
    let initial = board.changeCount
    try post(.mouseMoved, origin)
    try post(.leftMouseDown, origin)
    let steps = 24
    for i in 1...steps {
        Thread.sleep(forTimeInterval: 0.05)
        let fraction = CGFloat(i) / CGFloat(steps)
        let point = CGPoint(x: origin.x + (drop.x - origin.x) * fraction,
                            y: origin.y + (drop.y - origin.y) * fraction)
        try post(.leftMouseDragged, point)
    }
    Thread.sleep(forTimeInterval: 0.25)
    print("Finder drag pasteboard changed", initial != board.changeCount)
    print("Finder file URL count", board.pasteboardItems?.filter { $0.types.contains(.fileURL) }.count ?? 0)
    reportWindow("release", drop)
    let sent = board.changeCount
    try post(.leftMouseUp, drop)
    let deadline = Date().addingTimeInterval(6)
    while Date() < deadline && board.changeCount == sent {
        RunLoop.current.run(until: Date().addingTimeInterval(0.1))
    }
    print("Drag board after release", board.changeCount - sent,
          "promises", board.availableType(from: NSFilePromiseReceiver.readableDraggedTypes.map { .init($0) }) != nil)
    if let point = CGEvent(source: nil)?.location { reportWindow("cursor", point) }
}

func start() throws {
    guard let screen = NSScreen.screens.first else { throw Failure.source }
    let (drop, target) = try layout(screen.frame.size)
    let origin = try selectFiles()
    reportWindow("origin", origin)
    reportWindow("start", drop)
    reportWindow("target", target)
    guard owner(drop) == rustdesk else { throw Failure.placement }
    try gesture(from: origin, to: drop)
    reportWindow("target after drag", target)
}

DispatchQueue.main.async {
    do { try start(); exit(0) }
    catch { print("Mac drop failed", error); exit(1) }
}
app.run()
