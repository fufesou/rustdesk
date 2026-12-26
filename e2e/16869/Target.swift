import AppKit
import Carbon.HIToolbox

let modifiers: [(String, CGKeyCode, CGEventFlags)] = [
    ("Cmd", CGKeyCode(kVK_Command), .maskCommand),
    ("Shift", CGKeyCode(kVK_Shift), .maskShift),
    ("Ctrl", CGKeyCode(kVK_Control), .maskControl),
    ("Option", CGKeyCode(kVK_Option), .maskAlternate),
]

let modifierKeys = modifiers.map { ($0.0, $0.1) } + [
    ("Right Cmd", CGKeyCode(kVK_RightCommand)),
    ("Right Shift", CGKeyCode(kVK_RightShift)),
    ("Right Ctrl", CGKeyCode(kVK_RightControl)),
    ("Right Option", CGKeyCode(kVK_RightOption)),
]

func flags(_ value: CGEventFlags) -> String {
    modifiers.compactMap { value.contains($0.2) ? $0.0 : nil }.joined(separator: "+")
}

func keys(_ source: CGEventSourceStateID) -> String {
    modifierKeys.compactMap {
        CGEventSource.keyState(source, key: $0.1) ? $0.0 : nil
    }.joined(separator: "+")
}

func display(_ value: String) -> String {
    value.isEmpty ? "released" : value
}

final class Target {
    private let window: NSWindow
    private let label = NSTextField(wrappingLabelWithString: "")
    private var deliveries: [String]?
    private var includeModifiers = false
    private var modifierEvents: [String] = []
    private var monitor: Any?

    init(screen: NSScreen) {
        let frame = NSRect(x: 0, y: 0, width: 660, height: 250)
        window = NSWindow(contentRect: frame, styleMask: [.titled], backing: .buffered, defer: false)
        window.title = "RustDesk #16869  •  " + CommandLine.arguments[1]
        window.level = .floating
        window.setFrameOrigin(NSPoint(x: screen.frame.midX - frame.midX, y: screen.frame.midY - frame.midY))
        label.frame = frame.insetBy(dx: 24, dy: 20)
        label.font = .monospacedSystemFont(ofSize: 16, weight: .medium)
        label.isSelectable = false
        window.contentView?.addSubview(label)
        monitor = NSEvent.addLocalMonitorForEvents(matching: [.keyDown, .keyUp, .leftMouseDown, .leftMouseUp, .flagsChanged]) {
            [weak self] event in
            self?.observe(event)
            return event
        }
        focus()
    }

    private func observe(_ event: NSEvent) {
        guard deliveries != nil, event.window == window else { return }
        let held = flags(CGEventFlags(rawValue: UInt64(event.modifierFlags.rawValue)))
        let action: String
        switch event.type {
        case .flagsChanged:
            if let key = modifierKeys.first(where: { $0.1 == event.keyCode }) {
                modifierEvents.append(key.0)
                if includeModifiers {
                    deliveries?.append("\(key.0) -> \(display(held))")
                }
            }
            return
        case .keyDown where event.characters == "g" && held.isEmpty: action = "g"
        case .keyDown where event.keyCode == kVK_ANSI_G: action = "G"
        case .keyUp where event.keyCode == kVK_ANSI_G: action = "G up"
        case .leftMouseDown: action = "left down"
        case .leftMouseUp: action = "left up"
        default: return
        }
        deliveries?.append(held.isEmpty ? action : "\(held)+\(action)")
    }

    private func focus() {
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    private func sendLocalShift(_ down: Bool) throws {
        guard let source = CGEventSource(stateID: .hidSystemState),
              let event = CGEvent(keyboardEventSource: source,
                                  virtualKey: CGKeyCode(kVK_Shift), keyDown: down) else {
            throw CocoaError(.featureUnsupported)
        }
        event.post(tap: .cghidEventTap)
    }

    func sample(_ step: String) throws {
        if step == "focus" { focus() }
        if step == "observe" || step == "observe-keys" {
            includeModifiers = step == "observe-keys"
            deliveries = []
            modifierEvents = []
        }
        if step == "local-down" || step == "local-up" {
            try sendLocalShift(step == "local-down")
        }
        let hid: CGEventSourceStateID = .hidSystemState
        let session: CGEventSourceStateID = .combinedSessionState
        let hidFlags = flags(CGEventSource.flagsState(hid))
        let sessionFlags = flags(CGEventSource.flagsState(session))
        let hidKeys = keys(hid)
        let sessionKeys = keys(session)
        let moves = CGEventSource.counterForEventType(hid, eventType: .mouseMoved)
        let state: [String: Any] = [
            "hid": hidFlags, "hidKeys": hidKeys,
            "session": sessionFlags, "sessionKeys": sessionKeys,
            "window": window.windowNumber, "focused": NSApp.isActive && window.isKeyWindow,
            "deliveries": deliveries ?? [],
            "modifierEvents": modifierEvents,
            "overTarget": window.frame.contains(NSEvent.mouseLocation),
            "x": Int(NSEvent.mouseLocation.x),
            "y": Int(NSEvent.mouseLocation.y),
            "moves": moves,
            "downs": CGEventSource.counterForEventType(session, eventType: .keyDown),
            "ups": CGEventSource.counterForEventType(session, eventType: .keyUp),
            "g": CGEventSource.keyState(session, key: CGKeyCode(kVK_ANSI_G)),
            "tab": CGEventSource.keyState(session, key: CGKeyCode(kVK_Tab)),
            "caps": CGEventSource.flagsState(session).contains(.maskAlphaShift),
            "leftDown": CGEventSource.buttonState(hid, button: .left),
        ]
        label.stringValue = """
        \(step)

        HID       flags    \(display(hidFlags))
                  keys     \(display(hidKeys))
        Session   flags    \(display(sessionFlags))
                  keys     \(display(sessionKeys))

        System pointer moves            \(moves)
        """
        window.displayIfNeeded()
        var data = try JSONSerialization.data(withJSONObject: state, options: [.sortedKeys])
        data.append(0x0a)
        FileHandle.standardOutput.write(data)
    }
}

guard ProcessInfo.processInfo.environment["RUNNER_ENVIRONMENT"] == "github-hosted",
      let screen = NSScreen.main, CGPreflightPostEventAccess() else {
    fputs("Expected a hosted Mac with a GUI and event posting permission\n", stderr)
    exit(1)
}
let app = NSApplication.shared
app.setActivationPolicy(.regular)
let target = Target(screen: screen)
DispatchQueue.global().async {
    while let command = readLine() {
        DispatchQueue.main.async {
            do {
                try target.sample(command)
            } catch {
                fputs("Cannot measure CoreGraphics state: \(error)\n", stderr)
                exit(1)
            }
        }
    }
    DispatchQueue.main.async { app.terminate(nil) }
}
app.run()
