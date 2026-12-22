import AppKit

final class Ruler: NSView {
    override func draw(_ dirtyRect: NSRect) {
        NSColor.white.setFill()
        dirtyRect.fill()
        let spacing: CGFloat = 10
        let major: CGFloat = spacing * 5
        for x in stride(from: 0 as CGFloat, to: bounds.width, by: spacing) {
            let labeled = x.truncatingRemainder(dividingBy: major) == 0
            (labeled ? NSColor.systemBlue : NSColor.lightGray).setFill()
            NSRect(x: x, y: 0, width: labeled ? 2 : 1, height: bounds.height).fill()
            if labeled {
                let attributes: [NSAttributedString.Key: Any] = [
                    .font: NSFont.monospacedDigitSystemFont(ofSize: 14, weight: .medium),
                    .foregroundColor: NSColor.black, .backgroundColor: NSColor.white
                ]
                for y in stride(from: major, to: bounds.height, by: major) {
                    ("\(Int(x))" as NSString).draw(at: CGPoint(x: x + 3, y: y), withAttributes: attributes)
                }
            }
        }
    }
}

final class Target: NSScrollView {
    private var count = 0

    override func scrollWheel(with event: NSEvent) {
        count += 1
        print("wheel \(event.scrollingDeltaX) \(event.scrollingDeltaY) \(event.modifierFlags.contains(.shift))")
        super.scrollWheel(with: event)
        fflush(stdout)
    }

    func showPosition() {
        let origin = contentView.bounds.origin
        window?.title = "RustDesk #17756    ·    \(count) wheel events    ·    X \(origin.x)    Y \(origin.y)"
        print("offset \(origin.x) \(origin.y)")
        fflush(stdout)
    }
}

let application = NSApplication.shared
application.setActivationPolicy(.accessory)
let wheelMonitor = NSEvent.addLocalMonitorForEvents(matching: .scrollWheel) { event in
    print("received \(event.scrollingDeltaX) \(event.scrollingDeltaY) precise=\(event.hasPreciseScrollingDeltas)")
    fflush(stdout)
    return event
}
guard let screen = NSScreen.main, CGPreflightPostEventAccess() else {
    fputs("A GUI session with event posting access is required\n", stderr)
    exit(1)
}

let frame = screen.frame.insetBy(dx: screen.frame.width / 4, dy: screen.frame.height / 4)
let window = NSWindow(contentRect: frame, styleMask: [.titled], backing: .buffered, defer: false)
let view = Target(frame: NSRect(origin: .zero, size: frame.size))
view.hasHorizontalScroller = true
view.hasVerticalScroller = true
view.documentView = Ruler(frame: NSRect(origin: .zero, size: screen.frame.size))
window.contentView = view
window.level = .floating
window.makeKeyAndOrderFront(nil)
application.activate(ignoringOtherApps: true)
let center = CGPoint(x: screen.frame.midX, y: screen.frame.midY)
guard CGWarpMouseCursorPosition(center) == .success else {
    fputs("Unable to position the cursor over the target\n", stderr)
    exit(1)
}
view.contentView.scroll(to: CGPoint(x: frame.width / 2, y: frame.height / 2))
view.contentView.postsBoundsChangedNotifications = true
let observation = NotificationCenter.default.addObserver(
    forName: NSView.boundsDidChangeNotification, object: view.contentView, queue: .main
) { _ in
    view.showPosition()
}
let launched = NotificationCenter.default.addObserver(
    forName: NSApplication.didFinishLaunchingNotification, object: application, queue: .main
) { _ in
    DispatchQueue.main.async {
        print("window \(window.windowNumber)")
        view.showPosition()
        print("ready")
        fflush(stdout)
    }
}
application.run()
