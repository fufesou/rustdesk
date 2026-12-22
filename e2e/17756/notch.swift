import AppKit

let shiftKey: CGKeyCode = 56
let settle: TimeInterval = 0.75
let display = CGDisplayBounds(CGMainDisplayID())
let center = CGPoint(x: display.midX, y: display.midY)
guard CGPreflightPostEventAccess(), CGWarpMouseCursorPosition(center) == .success,
      let source = CGEventSource(stateID: .combinedSessionState) else {
    fputs("Native event posting unavailable\n", stderr)
    exit(1)
}

enum InputError: Error { case creation }

func shift(_ down: Bool) throws {
    guard let event = CGEvent(keyboardEventSource: source, virtualKey: shiftKey, keyDown: down) else {
        throw InputError.creation
    }
    event.flags = down ? .maskShift : []
    event.post(tap: .cghidEventTap)
    Thread.sleep(forTimeInterval: settle)
}

func notch(_ delta: Int32, shifted: Bool) throws {
    guard let event = CGEvent(scrollWheelEvent2Source: source, units: .line,
                              wheelCount: 1, wheel1: delta, wheel2: 0, wheel3: 0) else {
        throw InputError.creation
    }
    event.location = center
    event.flags = shifted ? .maskShift : []
    event.post(tap: .cghidEventTap)
    Thread.sleep(forTimeInterval: settle)
}

try notch(1, shifted: false)
if CommandLine.arguments.contains("--first") {
    exit(0)
}
try shift(true)
do {
    try notch(1, shifted: true)
    try notch(-1, shifted: true)
} catch {
    try shift(false)
    throw error
}
try shift(false)
try notch(-1, shifted: false)
