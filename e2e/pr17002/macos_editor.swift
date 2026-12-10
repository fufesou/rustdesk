import AppKit

// The iOS smoke test reads this window's text changes and stops if it loses focus.
final class Editor: NSObject, NSTextViewDelegate, NSWindowDelegate {
    let view = NSTextView()

    private func record(_ event: String) {
        do {
            var line = try JSONEncoder().encode(["event": event, "text": view.string])
            line.append(0x0a)
            try FileHandle.standardOutput.write(contentsOf: line)
        } catch {
            FileHandle.standardError.write(Data("Cannot record editor event: \(error)\n".utf8))
            NSApp.terminate(nil)
        }
    }

    func textDidChange(_ notification: Notification) { record("edit") }
    func windowDidBecomeKey(_ notification: Notification) { record("focus") }
    func windowDidResignKey(_ notification: Notification) { record("blur") }
}

let app = NSApplication.shared
app.setActivationPolicy(.regular)
let editor = Editor()
let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 620, height: 300),
                      styleMask: [.titled, .closable], backing: .buffered, defer: false)
editor.view.isRichText = false
editor.view.delegate = editor
window.title = "RustDesk mobile IME test"
window.contentView = editor.view
window.delegate = editor
window.center()
window.makeKeyAndOrderFront(nil)
window.makeFirstResponder(editor.view)
app.activate(ignoringOtherApps: true)
app.run()
