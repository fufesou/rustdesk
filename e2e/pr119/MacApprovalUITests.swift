import Vision
import XCTest

final class MacApprovalUITests: XCTestCase {
    func testApproveIncomingDesktop() throws {
        continueAfterFailure = false
        let environment = ProcessInfo.processInfo.environment
        let path = try XCTUnwrap(environment["RD119_BUNDLE"])
        let cm = XCUIApplication(url: URL(fileURLWithPath: path))
        cm.launchArguments = ["--cm"]
        cm.launchEnvironment["HOME"] = try XCTUnwrap(environment["RD119_HOME"])
        cm.launch()

        let window = cm.windows.firstMatch
        XCTAssertTrue(window.waitForExistence(timeout: 30), "The CM did not display its window")
        let deadline = Date().addingTimeInterval(40)
        repeat {
            let image = try XCTUnwrap(window.screenshot().image.cgImage(forProposedRect: nil, context: nil, hints: nil))
            if let label = try acceptLabel(in: image) {
                window.coordinate(withNormalizedOffset: CGVector(dx: label.midX, dy: 1 - label.midY)).click()
                return
            }
            RunLoop.current.run(until: Date().addingTimeInterval(0.5))
        } while Date() < deadline
        XCTFail("The CM window did not render the Accept and Cancel choices")
    }

    private func acceptLabel(in image: CGImage) throws -> CGRect? {
        let request = VNRecognizeTextRequest()
        request.recognitionLanguages = ["en-US"]
        try VNImageRequestHandler(cgImage: image).perform([request])
        let lines = (request.results ?? []).compactMap { $0.topCandidates(1).first }
        guard lines.contains(where: { $0.string.range(of: #"\bCancel\b"#, options: .regularExpression) != nil }) else {
            return nil
        }
        for line in lines {
            if let range = line.string.range(of: #"\bAccept\b"#, options: .regularExpression) {
                return try line.boundingBox(for: range)?.boundingBox
            }
        }
        return nil
    }
}
