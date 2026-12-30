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

func focusViewer(_ viewer: AXUIElement) throws -> NSRunningApplication {
    var pid: pid_t = 0
    guard AXUIElementGetPid(viewer, &pid) == .success,
          let controller = NSRunningApplication(processIdentifier: pid) else { throw Failure.window }
    let app = AXUIElementCreateApplication(pid)
    guard let windows = attribute(app, kAXWindowsAttribute) as? [AXUIElement] else { throw Failure.window }
    // Activating the viewer raises all of its application's windows above Finder.
    for win in windows where attribute(win, kAXTitleAttribute) as? String == "RustDesk" {
        try place(win, frame: CGRect(x: 0, y: 40, width: 780, height: 500))
        print("Home bounds", try bounds(win))
    }
    try requireAX(AXUIElementSetAttributeValue(app, kAXFrontmostAttribute as CFString, kCFBooleanTrue), "activate")
    return controller
}

func layout(_ size: CGSize) throws -> CGPoint {
    guard AXIsProcessTrusted(), NSWorkspace.shared.open(dest) else { throw Failure.access }
    let folder = try window(finder, title: dest.lastPathComponent)
    let viewer = try window(rustdesk, title: "127.0.0.1")
    let half = floor(size.width / 2)
    let frame = CGRect(x: 0, y: 50, width: half, height: size.height - 130)
    try place(folder, frame: frame)
    let controller = try focusViewer(viewer)
    try place(viewer, frame: frame.offsetBy(dx: half, dy: 0))
    let target = CGPoint(x: size.width * 0.34, y: size.height * 0.72)
    let deadline = Date().addingTimeInterval(8)
    var source = CGPoint.zero
    repeat {
        let rect = try bounds(viewer)
        let scale = rect.width / size.width
        source = CGPoint(x: rect.minX + target.x * scale, y: rect.midY + (target.y - size.height / 2) * scale)
        if controller.isActive && owner(source) == rustdesk && owner(target) == finder {
            print("Display", size, "Finder", try bounds(folder), "Flutter", rect)
            try verifyVideo(source, target: target, height: size.height)
            return source
        }
        RunLoop.current.run(until: Date().addingTimeInterval(0.1))
    } while Date() < deadline
    print("Owners", source, owner(source) as Any, target, owner(target) as Any)
    reportWindow("missed target", target)
    print("Final bounds", try bounds(viewer), try bounds(folder))
    throw Failure.placement
}

final class FileSource: NSView, NSDraggingSource {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override func mouseDown(with event: NSEvent) { print("Source received mouse down") }

    override func mouseDragged(with event: NSEvent) {
        print("Source started dragging")
        let items = ["bundle", "blank file.txt"].map { name -> NSDraggingItem in
            let url = base.appendingPathComponent("files").appendingPathComponent(name)
            let item = NSDraggingItem(pasteboardWriter: url as NSURL)
            item.setDraggingFrame(bounds, contents: NSImage(size: bounds.size))
            return item
        }
        let session = beginDraggingSession(with: items, event: event, source: self)
        session.animatesToStartingPositionsOnCancelOrFail = false
    }

    func draggingSession(_ session: NSDraggingSession,
                         sourceOperationMaskFor context: NSDraggingContext) -> NSDragOperation { .copy }

    func draggingSession(_ session: NSDraggingSession, endedAt point: NSPoint, operation: NSDragOperation) {
        print("AppKit drag completed", point, "copy", operation.contains(.copy))
        if let mouse = CGEvent(source: nil)?.location { reportWindow("end", mouse) }
        exit(operation.contains(.copy) ? 0 : 3)
    }
}

func post(_ type: CGEventType, _ point: CGPoint) throws {
    guard let event = CGEvent(mouseEventSource: nil, mouseType: type, mouseCursorPosition: point,
                              mouseButton: .left) else { throw Failure.pointer }
    event.post(tap: .cghidEventTap)
}

func gesture(from origin: CGPoint, to drop: CGPoint) throws {
    guard CGWarpMouseCursorPosition(origin) == .success else { throw Failure.pointer }
    try post(.leftMouseDown, origin)
    let steps = 16
    for i in 1...steps {
        Thread.sleep(forTimeInterval: 0.05)
        let x = origin.x + (drop.x - origin.x) * CGFloat(i) / CGFloat(steps)
        try post(.leftMouseDragged, CGPoint(x: x, y: drop.y))
    }
    Thread.sleep(forTimeInterval: 0.25)
    reportWindow("release", drop)
    try post(.leftMouseUp, drop)
}

let panel = NSWindow(contentRect: .zero, styleMask: .titled, backing: .buffered, defer: false)

func start() throws {
    guard let screen = NSScreen.screens.first else { throw Failure.source }
    let drop = try layout(screen.frame.size)
    reportWindow("start", drop)
    // Start outside the viewer so the loopback client cannot forward the initial pointer move.
    let origin = CGPoint(x: screen.frame.width * 0.4, y: drop.y)
    let frame = CGRect(x: origin.x - 50, y: screen.frame.height - origin.y - 30, width: 100, height: 60)
    panel.setFrame(panel.frameRect(forContentRect: frame), display: true)
    panel.contentView = FileSource(frame: NSRect(origin: .zero, size: frame.size))
    panel.level = .floating
    panel.backgroundColor = .blue
    panel.makeKeyAndOrderFront(nil)
    app.activate()
    let deadline = Date().addingTimeInterval(6)
    repeat {
        RunLoop.current.run(until: Date().addingTimeInterval(0.1))
        let color = try sample(origin)
        if panel.isKeyWindow && color.blueComponent > 0.9 && color.redComponent < 0.1 { break }
        if Date() >= deadline { throw Failure.source }
    } while true
    print("Verified active drag source", origin)
    DispatchQueue.global().async {
        do { try gesture(from: origin, to: drop) }
        catch { print("Pointer gesture failed", error); exit(1) }
    }
}

app.setActivationPolicy(.accessory)
DispatchQueue.main.async {
    do { try start() }
    catch { print("Mac drop failed", error); exit(1) }
}
app.run()
