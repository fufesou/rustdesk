import AppKit
import XCTest

final class MacApprovalUITests: XCTestCase {
    func testApproveIncomingDesktop() throws {
        continueAfterFailure = false
        let path = try XCTUnwrap(ProcessInfo.processInfo.environment["RD119_CASE"])
        let state = URL(fileURLWithPath: path, isDirectory: true)
        try Data().write(to: state.appendingPathComponent("driver-ready"))

        let cmFile = state.appendingPathComponent("cm-pid")
        let ready = XCTNSPredicateExpectation(
            predicate: NSPredicate { _, _ in FileManager.default.fileExists(atPath: cmFile.path) },
            object: nil
        )
        XCTAssertEqual(XCTWaiter.wait(for: [ready], timeout: 60), .completed)
        let pid = try XCTUnwrap(Int32(try String(contentsOf: cmFile, encoding: .utf8)))
        let running = try XCTUnwrap(NSRunningApplication(processIdentifier: pid))
        let cm = XCUIApplication(bundleIdentifier: try XCTUnwrap(running.bundleIdentifier))
        cm.activate()

        let accept = cm.descendants(matching: .any).matching(
            NSPredicate(format: "label == %@ OR title == %@ OR value == %@", "Accept", "Accept", "Accept")
        ).firstMatch
        XCTAssertTrue(accept.waitForExistence(timeout: 20), "The CM did not display Accept")
        XCTAssertEqual(NSWorkspace.shared.frontmostApplication, running, "The actual --cm must be frontmost")
        XCTAssertTrue(accept.isHittable, "The displayed Accept control cannot be clicked")
        accept.click()
    }
}
