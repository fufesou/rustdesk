import AppKit

final class Target: NSScrollView {
    override func scrollWheel(with event: NSEvent) {
        print("wheel \(event.scrollingDeltaX) \(event.scrollingDeltaY) \(event.modifierFlags.contains(.shift))")
        super.scrollWheel(with: event)
        fflush(stdout)
    }
}

let application = NSApplication.shared
application.setActivationPolicy(.regular)
guard let screen = NSScreen.main, CGPreflightPostEventAccess() else {
    fputs("A GUI session with event posting access is required\n", stderr)
    exit(1)
}

let frame = screen.frame.insetBy(dx: screen.frame.width / 4, dy: screen.frame.height / 4)
let window = NSWindow(contentRect: frame, styleMask: [.titled], backing: .buffered, defer: false)
let view = Target(frame: NSRect(origin: .zero, size: frame.size))
view.hasHorizontalScroller = true
view.hasVerticalScroller = true
view.documentView = NSView(frame: NSRect(origin: .zero, size: screen.frame.size))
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
    let origin = view.contentView.bounds.origin
    print("offset \(origin.x) \(origin.y)")
    fflush(stdout)
}
print("offset \(view.contentView.bounds.origin.x) \(view.contentView.bounds.origin.y)")
fflush(stdout)
application.run()
