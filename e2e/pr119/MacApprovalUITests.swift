import AppKit
import ScreenCaptureKit
import Vision

private struct TestFailure: Error {
    let message: String
    init(_ message: String) { self.message = message }
}

@main
private enum MacApproval {
    static func main() async {
        do {
            guard CommandLine.arguments.count == 2, let pid = Int32(CommandLine.arguments[1]) else {
                throw TestFailure("Expected the PID of the host-launched CM")
            }
            try await approve(pid)
        } catch {
            let message = (error as? TestFailure)?.message ?? error.localizedDescription
            FileHandle.standardError.write(Data("CM approval: \(message)\n".utf8))
            exit(1)
        }
    }

    @MainActor
    static func approve(_ pid: pid_t) async throws {
        guard AXIsProcessTrusted(), CGPreflightScreenCaptureAccess(), CGPreflightPostEventAccess() else {
            throw TestFailure("The runner needs accessibility, screen-recording and event-posting permission")
        }
        guard let app = NSRunningApplication(processIdentifier: pid) else {
            throw TestFailure("The pending CM is no longer running")
        }
        _ = app.activate()
        let deadline = Date().addingTimeInterval(30)
        repeat {
            let content = try await SCShareableContent.excludingDesktopWindows(true, onScreenWindowsOnly: true)
            for window in content.windows where window.owningApplication?.processID == pid {
                if let point = try await acceptPoint(in: window) {
                    guard app.isActive else { throw TestFailure("The CM lost focus before the click") }
                    let owner = ownerAt(point)
                    guard owner == pid else {
                        let other = owner.flatMap { NSRunningApplication(processIdentifier: $0)?.bundleIdentifier } ?? ""
                        let description = other.hasPrefix("com.apple.") ? other : "another or unknown application"
                        throw TestFailure("Accept at \(point) is covered by \(description)")
                    }
                    try await click(point)
                    print("Sent a mouse click to the rendered Accept control at \(Int(point.x)),\(Int(point.y))")
                    return
                }
            }
            try await Task.sleep(for: .milliseconds(300))
        } while Date() < deadline
        throw TestFailure("No visible CM window rendered both Accept and Cancel")
    }

    static func acceptPoint(in window: SCWindow) async throws -> CGPoint? {
        let filter = SCContentFilter(desktopIndependentWindow: window)
        let config = SCStreamConfiguration()
        let scale = CGFloat(filter.pointPixelScale)
        config.width = Int((window.frame.width * scale).rounded())
        config.height = Int((window.frame.height * scale).rounded())
        config.showsCursor = false
        config.ignoreShadowsSingleWindow = true
        let image = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: config)
        let request = VNRecognizeTextRequest()
        request.recognitionLanguages = ["en-US"]
        try VNImageRequestHandler(cgImage: image).perform([request])
        let lines = (request.results ?? []).compactMap { $0.topCandidates(1).first }
        guard lines.contains(where: { $0.string.range(of: #"\bCancel\b"#, options: .regularExpression) != nil }) else {
            return nil
        }
        for line in lines {
            if let range = line.string.range(of: #"\bAccept\b"#, options: .regularExpression),
               let label = try line.boundingBox(for: range)?.boundingBox {
                let windows = CGWindowListCopyWindowInfo(.optionIncludingWindow, window.windowID) as? [[String: Any]]
                guard let bounds = windows?.first?[kCGWindowBounds as String] as? [String: Any],
                      let frame = CGRect(dictionaryRepresentation: bounds as CFDictionary)
                else { throw TestFailure("WindowServer no longer lists the rendered CM") }
                print("CM screen frame \(frame), captured frame \(window.frame), normalized Accept label \(label)")
                // Vision uses a bottom-left origin; Quartz display coordinates start at the top.
                return CGPoint(x: frame.minX + label.midX * frame.width,
                               y: frame.minY + (1 - label.midY) * frame.height)
            }
        }
        return nil
    }

    static func ownerAt(_ point: CGPoint) -> pid_t? {
        var element: AXUIElement?
        let result = AXUIElementCopyElementAtPosition(AXUIElementCreateSystemWide(), Float(point.x), Float(point.y), &element)
        guard result == .success, let element else { return nil }
        var pid: pid_t = 0
        return AXUIElementGetPid(element, &pid) == .success ? pid : nil
    }

    static func click(_ point: CGPoint) async throws {
        let source = CGEventSource(stateID: .hidSystemState)
        for type in [CGEventType.mouseMoved, .leftMouseDown, .leftMouseUp] {
            guard let event = CGEvent(mouseEventSource: source, mouseType: type,
                                      mouseCursorPosition: point, mouseButton: .left) else {
                throw TestFailure("Quartz could not create the test mouse event")
            }
            event.setIntegerValueField(.mouseEventClickState, value: 1)
            event.post(tap: .cghidEventTap)
            try await Task.sleep(for: .milliseconds(80))
        }
    }
}
