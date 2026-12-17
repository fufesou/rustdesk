import AppKit

enum ProbeError: Error {
    case noScreen, invalidCommand, invalidImage, eventUnavailable
}

func reportCursor() throws {
    guard let cursor = NSCursor.currentSystem else { return }
    let image = cursor.image
    guard let bytes = image.tiffRepresentation, let bitmap = NSBitmapImageRep(data: bytes),
          let color = bitmap.colorAt(x: bitmap.pixelsWide / 2, y: bitmap.pixelsHigh / 2)?
            .usingColorSpace(.sRGB) else {
        throw ProbeError.invalidImage
    }
    let rgb = [color.redComponent, color.greenComponent, color.blueComponent].map { Int(($0 * 255).rounded()) }
    print(image.size.width, image.size.height, cursor.hotSpot.x, cursor.hotSpot.y, rgb[0], rgb[1], rgb[2])
}

func post(_ kind: CGEventType, at point: CGPoint) throws {
    guard let event = CGEvent(mouseEventSource: nil, mouseType: kind,
                              mouseCursorPosition: point, mouseButton: .left) else {
        throw ProbeError.eventUnavailable
    }
    event.post(tap: .cghidEventTap)
}

func run(_ args: [String]) throws {
    _ = NSApplication.shared
    switch args.first {
    case "display":
        guard let screen = NSScreen.screens.first else { throw ProbeError.noScreen }
        print(screen.frame.width, screen.backingScaleFactor)
    case "cursor":
        try reportCursor()
    case "move":
        guard args.count == 3, let x = Int(args[1]), let y = Int(args[2]) else {
            throw ProbeError.invalidCommand
        }
        try post(.mouseMoved, at: CGPoint(x: x, y: y))
    case "click":
        guard let point = CGEvent(source: nil)?.location else { throw ProbeError.eventUnavailable }
        try post(.leftMouseDown, at: point)
        try post(.leftMouseUp, at: point)
    default:
        throw ProbeError.invalidCommand
    }
}

do {
    try run(Array(CommandLine.arguments.dropFirst()))
} catch {
    fputs("macOS cursor measurement failed: \(error)\n", stderr)
    exit(1)
}
