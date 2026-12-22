import AppKit

let shiftKey: CGKeyCode = 56
// NX_DEVICELSHIFTKEYMASK, also set by FlutterViewControllerTest for left Shift.
let leftShift = CGEventFlags(rawValue: 0x2)
let held: CGEventFlags = [.maskShift, leftShift]
let settle: TimeInterval = 0.75
let display = CGDisplayBounds(CGMainDisplayID())
let center = CGPoint(x: display.midX, y: display.midY)
guard CGPreflightPostEventAccess(), CGWarpMouseCursorPosition(center) == .success,
      let source = CGEventSource(stateID: .combinedSessionState) else {
    fputs("Native event posting unavailable\n", stderr)
    exit(1)
}

enum InputError: Error { case creation, delivery(Int) }
let deliveryLimit: TimeInterval = 12
let poll: TimeInterval = 0.05

func awaitWheel(_ count: Int) throws {
    let until = Date().addingTimeInterval(deliveryLimit)
    let path = CommandLine.arguments[1]
    while Date() < until {
        let lines = try String(contentsOfFile: path, encoding: .utf8).split(separator: "\n")
        if lines.count(where: { $0.hasPrefix("wheel ") || $0.hasPrefix("probe wheel ") }) >= count {
            return
        }
        Thread.sleep(forTimeInterval: poll)
    }
    throw InputError.delivery(count)
}

func shift(_ down: Bool) throws {
    guard let event = CGEvent(keyboardEventSource: source, virtualKey: shiftKey, keyDown: down) else {
        throw InputError.creation
    }
    event.type = .flagsChanged
    event.flags = down ? held : []
    event.post(tap: .cghidEventTap)
    Thread.sleep(forTimeInterval: settle)
}

func notch(_ delta: Int32, shifted: Bool) throws {
    guard let event = CGEvent(scrollWheelEvent2Source: source, units: .line,
                              wheelCount: 1, wheel1: delta, wheel2: 0, wheel3: 0) else {
        throw InputError.creation
    }
    event.location = center
    event.flags = shifted ? held : []
    event.post(tap: .cghidEventTap)
    Thread.sleep(forTimeInterval: settle)
}

try notch(1, shifted: false)
if CommandLine.arguments.contains("--first") {
    exit(0)
}
try awaitWheel(1)
try shift(true)
do {
    try notch(1, shifted: true)
    try awaitWheel(2)
    try notch(-1, shifted: true)
    try awaitWheel(3)
} catch {
    try shift(false)
    throw error
}
try shift(false)
try notch(-1, shifted: false)
try awaitWheel(4)
