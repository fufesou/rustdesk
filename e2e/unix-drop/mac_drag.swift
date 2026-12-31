import AppKit
import ApplicationServices

guard ProcessInfo.processInfo.environment["GITHUB_ACTIONS"] == "true" else { exit(2) }
if CommandLine.arguments.contains("--clipboard-count") {
    print(NSPasteboard.general.changeCount)
    exit(0)
}
setbuf(stdout, nil)
let app = NSApplication.shared
let base = URL(fileURLWithPath: FileManager.default.currentDirectoryPath, isDirectory: true)
let dest = base.appendingPathComponent("rd-mac-live-drop", isDirectory: true)
let second = CommandLine.arguments.contains("--second")
let selection = second || CommandLine.arguments.contains("--folder") ? ["second"] : ["bundle", "blank file.txt"]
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
}

func capture(_ region: String) throws -> NSBitmapImageRep {
    let capture = Process()
    let image = base.appendingPathComponent("point.png")
    capture.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
    capture.arguments = ["-x", region, image.path]
    try capture.run()
    capture.waitUntilExit()
    guard capture.terminationStatus == 0, let data = NSBitmapImageRep(data: try Data(contentsOf: image))
    else { throw Failure.capture }
    return data
}

func sample(_ point: CGPoint) throws -> NSColor {
    let data = try capture("-R\(Int(point.x) - 4),\(Int(point.y) - 4),8,8")
    guard let color = data.colorAt(x: data.pixelsWide / 2, y: data.pixelsHigh / 2)?.usingColorSpace(.sRGB)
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
    }
}

func layout(_ size: CGSize) throws -> CGPoint {
    guard AXIsProcessTrusted(), second || NSWorkspace.shared.open(dest) else { throw Failure.access }
    let folder = try window(finder, title: dest.lastPathComponent)
    let viewer = try window(rustdesk, title: "127.0.0.1")
    if !second {
        let frame = CGRect(x: 0, y: 50, width: floor(size.width / 2), height: size.height - 130)
        try placeHome(viewer)
        try place(folder, frame: frame)
        try place(viewer, frame: frame.offsetBy(dx: frame.width, dy: 0))
    }
    let target = CGPoint(x: floor(size.width * (second ? 0.21 : 0.34)), y: floor(size.height * 0.695))
    let deadline = Date().addingTimeInterval(8)
    repeat {
        let rect = try bounds(viewer)
        let scale = rect.width / size.width
        let tabHeight: CGFloat = 28
        let source = CGPoint(x: rect.minX + target.x * scale, y: rect.midY + tabHeight / 2 + (target.y - size.height / 2) * scale)
        if owner(source) == rustdesk && owner(target) == finder {
            print("Display", size, "Finder", try bounds(folder), "Flutter", rect)
            try verifyVideo(source, target: target, height: size.height)
            return source
        }
        RunLoop.current.run(until: Date().addingTimeInterval(0.1))
    } while Date() < deadline
    throw Failure.placement
}

let started = DispatchSemaphore(value: 0)
final class FileSource: NSView, NSDraggingSource {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override func mouseDown(with event: NSEvent) {
        let items = selection.map { name -> NSDraggingItem in
            let url = base.appendingPathComponent("rd-mac-source").appendingPathComponent(name)
            let item = NSDraggingItem(pasteboardWriter: url as NSURL)
            item.setDraggingFrame(bounds, contents: NSImage(size: bounds.size))
            return item
        }
        let session = beginDraggingSession(with: items, event: event, source: self)
        session.animatesToStartingPositionsOnCancelOrFail = false
    }

    func draggingSession(_ session: NSDraggingSession, willBeginAt point: NSPoint) {
        started.signal()
    }

    func draggingSession(_ session: NSDraggingSession, sourceOperationMaskFor context: NSDraggingContext) -> NSDragOperation { .copy }

    func draggingSession(_ session: NSDraggingSession, endedAt point: NSPoint, operation: NSDragOperation) {
        print("AppKit drag completed", point, "copy", operation.contains(.copy))
        exit(operation.contains(.copy) ? 0 : 3)
    }
}

func post(_ type: CGEventType, _ point: CGPoint) throws {
    guard let event = CGEvent(mouseEventSource: nil, mouseType: type, mouseCursorPosition: point,
                              mouseButton: .left) else { throw Failure.pointer }
    event.setIntegerValueField(.mouseEventClickState, value: 1)
    event.post(tap: .cghidEventTap)
}

func gesture(from origin: CGPoint, to drop: CGPoint) throws {
    try post(.mouseMoved, origin)
    try post(.leftMouseDown, origin)
    guard started.wait(timeout: .now() + 10) == .success else { throw Failure.source }
    let steps = 24
    for i in 1...steps {
        Thread.sleep(forTimeInterval: 0.05)
        let fraction = CGFloat(i) / CGFloat(steps)
        let point = CGPoint(x: origin.x + (drop.x - origin.x) * fraction,
                            y: origin.y + (drop.y - origin.y) * fraction)
        try post(.leftMouseDragged, point)
    }
    Thread.sleep(forTimeInterval: 0.25)
    let count = NSPasteboard(name: .drag).pasteboardItems?.filter { $0.types.contains(.fileURL) }.count
    reportWindow("release", drop)
    let placed = owner(drop) == rustdesk
    try post(.leftMouseUp, drop)
    guard count == selection.count && placed else { throw Failure.source }
}

func closeButton(_ viewer: CGRect) throws -> CGPoint {
    // The toolbar's red close button is 32 points wide and to the right of the center.
    let x = Int(viewer.midX), y = Int(viewer.minY) + 20
    let image = try capture("-R\(x),\(y),360,130")
    let scale = CGFloat(image.pixelsWide) / 360
    var rect = CGRect.null
    for row in 0..<image.pixelsHigh {
        for col in 0..<image.pixelsWide {
            guard let pixel = image.colorAt(x: col, y: row)?.usingColorSpace(.sRGB),
                  pixel.redComponent > 0.82 && pixel.greenComponent < 0.49 && pixel.blueComponent < 0.5 else { continue }
            rect = rect.union(CGRect(x: CGFloat(col) / scale, y: CGFloat(row) / scale, width: 1, height: 1))
        }
    }
    print("Toolbar red bounds", rect)
    guard (27...36).contains(rect.width), (27...36).contains(rect.height) else { throw Failure.capture }
    return CGPoint(x: CGFloat(x) + rect.midX, y: CGFloat(y) + rect.midY)
}

func clickClose() throws {
    let viewer = try window(rustdesk, title: "127.0.0.1")
    let frame = try bounds(viewer)
    let point = try closeButton(frame)
    func visible() throws -> Bool {
        guard let windows = CGWindowListCopyWindowInfo(.optionOnScreenOnly, kCGNullWindowID) as? [[String: Any]]
        else { throw Failure.window }
        return windows.contains { ($0[kCGWindowName as String] as? String)?.contains("127.0.0.1") == true }
    }
    guard try visible() else { throw Failure.window }
    try post(.mouseMoved, point)
    RunLoop.current.run(until: Date().addingTimeInterval(0.5))
    reportWindow("toolbar", point)
    guard owner(point) == rustdesk else { throw Failure.placement }
    try post(.leftMouseDown, point)
    Thread.sleep(forTimeInterval: 0.12)
    try post(.leftMouseUp, point)
    print("Clicked toolbar close", point)
    let deadline = Date().addingTimeInterval(15)
    while Date() < deadline {
        if try !visible() { print("Verified viewer closed"); return }
        RunLoop.current.run(until: Date().addingTimeInterval(0.2))
    }
    reportWindow("after click", point)
    throw Failure.window
}

let panel = NSPanel(contentRect: .zero, styleMask: .nonactivatingPanel, backing: .buffered, defer: false)

func start() throws {
    if CommandLine.arguments.contains("--close") { try clickClose(); exit(0) }
    guard let screen = NSScreen.screens.first else { throw Failure.source }
    let drop = try layout(screen.frame.size)
    // Start outside the viewer so the loopback client cannot forward the initial pointer move.
    let origin = CGPoint(x: screen.frame.width * 0.28, y: screen.frame.height * 0.25)
    let frame = CGRect(x: origin.x - 50, y: screen.frame.height - origin.y - 30, width: 100, height: 60)
    panel.setFrame(panel.frameRect(forContentRect: frame), display: true)
    panel.contentView = FileSource(frame: NSRect(origin: .zero, size: frame.size))
    panel.level = .floating
    panel.backgroundColor = .blue
    panel.orderFrontRegardless()
    let deadline = Date().addingTimeInterval(6)
    repeat {
        RunLoop.current.run(until: Date().addingTimeInterval(0.1))
        let color = try sample(origin)
        if color.blueComponent > 0.9 && color.redComponent < 0.1 { break }
        if Date() >= deadline { throw Failure.source }
    } while true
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
