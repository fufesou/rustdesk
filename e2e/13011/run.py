"""Run only on a disposable macOS host. No desktop images or session logs leave it."""

import os
from contextlib import contextmanager
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
FLUTTER = ROOT / "app/flutter"
TEST = "issue13011_ipad_pointer_test.dart"
TARGET = r"""import AppKit

func record(_ event: String) {
    print(event)
    fflush(stdout)
}

final class Target: NSView {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override func mouseDown(with event: NSEvent) { record("down") }
    override func mouseUp(with event: NSEvent) { record("up") }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
guard let screen = NSScreen.main, CGPreflightPostEventAccess() else {
    fputs("A GUI session with event posting access is required\n", stderr)
    exit(1)
}
let window = NSWindow(contentRect: screen.visibleFrame, styleMask: [.borderless],
                      backing: .buffered, defer: false)
window.contentView = Target(frame: window.contentLayoutRect)
window.level = .floating
window.makeKeyAndOrderFront(nil)
app.activate(ignoringOtherApps: true)
let trace = CommandLine.arguments[1]
DispatchQueue.main.async {
    while !FileManager.default.fileExists(atPath: trace) {
        Thread.sleep(forTimeInterval: 0.05)
    }
    let control = CGPoint(x: screen.frame.maxX * 0.75, y: screen.frame.midY)
    guard CGWarpMouseCursorPosition(control) == .success else {
        fputs("Cannot move the local test cursor\n", stderr)
        exit(1)
    }
    record("ready")
}
app.run()
"""

SURFACE = """import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/common/widgets/remote_input.dart';
import 'package:flutter_hbb/consts.dart';
import 'package:flutter_hbb/models/input_model.dart';
import 'package:flutter_hbb/models/model.dart';
import 'package:get/get.dart';
import 'package:provider/provider.dart';

class ReplaySurface extends StatefulWidget {
  const ReplaySurface({super.key});
  @override
  State<ReplaySurface> createState() => _SurfaceState();
}

class _SurfaceState extends State<ReplaySurface> {
  InputModel get inputModel => gFFI.inputModel;
  final _physicalFocusNode = FocusNode();
  Orientation? _currentOrientation = Orientation.landscape;

  @override
  void dispose() {
    _physicalFocusNode.dispose();
    super.dispose();
  }

  Widget getBodyForDesktopWithListener() => throw StateError('Desktop route');
  Widget withKeyHelpTools(Widget body) => body;
  Widget getBodyForMobile() => ColoredBox(
    color: Colors.black,
    child: RawImage(image: gFFI.imageModel.image),
  );

  @override
  Widget build(BuildContext context) => Scaffold(
"""


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f"Expected one occurrence of {old!r}")
    return source.replace(old, new)


def surface(page):
    # Use the production Overlay and OrientationBuilder verbatim. Wrapping just
    # the mouse flag with another Obx would change when the detector disappears.
    body = page.index("          body: Obx(")
    end = page.index("\n    );", body)
    listener = page.index("  Widget getRawPointerAndKeyBody(")
    after = page.index("  Widget getBottomAppBar()", listener)
    return SURFACE + page[body:end].removesuffix(",") + ";\n" + page[listener:after] + "}\n"


def prepare():
    # Only the test checkout selects iOS branches. The host library remains macOS.
    native = FLUTTER / "lib/native/common.dart"
    flags = native.read_text()
    flags = replace_once(flags, "isIOS_ = Platform.isIOS;", "isIOS_ = true;")
    flags = replace_once(flags, "isMacOS_ = Platform.isMacOS;", "isMacOS_ = false;")
    flags = replace_once(flags, "isDesktop_ = Platform.isWindows || Platform.isMacOS || Platform.isLinux;",
                         "isDesktop_ = false;")
    native.write_text(flags)
    # Both processes share the runner's Mac preferences. The iOS receiver's
    # startup write would disable input on the separate Mac under test.
    server = FLUTTER / "lib/models/server_model.dart"
    write = "bind.mainSetOption(key: kOptionEnableKeyboard, value: 'N');"
    server.write_text(replace_once(server.read_text(), "if (isIOS) {\n      " + write,
                                   "if (isIOS && !isTest) {\n      " + write))
    page = (FLUTTER / "lib/mobile/pages/remote_page.dart").read_text()
    (FLUTTER / "test/runner_surface.dart").write_text(surface(page))
    test = (ROOT / "flutter/test" / TEST).read_text()
    test = replace_once(test, "package:flutter_hbb/mobile/pages/remote_page.dart", "runner_surface.dart")
    test = replace_once(test, "RemotePage(id: endpoint)", "const ReplaySurface()")
    (FLUTTER / "test" / TEST).write_text(test)


@contextmanager
def target(temp, trace):
    source = temp / "target.swift"
    binary = temp / "target"
    source.write_text(TARGET)
    subprocess.run(["xcrun", "swiftc", str(source), "-o", str(binary)], check=True)
    with (temp / "target.txt").open("wb") as output, subprocess.Popen([binary, trace], stdout=output) as app:
        try:
            yield
            if app.poll() is not None:
                raise RuntimeError(f"AppKit target exited with {app.returncode}")
        finally:
            app.terminate()
            app.wait(timeout=10)


def measure():
    sys.path.insert(0, str(ROOT / "fixture/e2e"))
    from desktop import ROOT as temp, TRACE, host, observe

    command = ["flutter", "--no-version-check", "test", "--no-pub", "--timeout", "60s",
               "-r", "expanded", f"test/{TEST}"]
    env = dict(os.environ, TRACE_DIR=str(TRACE), ISSUE13011="replay")
    log = temp / "controller.log"
    with host(), target(temp, TRACE / "mouse-order.txt"), log.open("wb") as output:
        with subprocess.Popen(command, cwd=FLUTTER, env=env, stdout=output, stderr=subprocess.STDOUT) as client:
            observe(client)
    events = (TRACE / "mouse-order.txt").read_text().splitlines()
    edges = [line.split()[0] for line in events if line.startswith(("down ", "up "))]
    clicks = (temp / "target.txt").read_text().splitlines()
    with Path(env["RESULTS"]).open("a") as output:
        print("Mac cursor x:", [line.split()[-1] for line in events if line.startswith("move ")], file=output)
        print(f"macOS CoreGraphics button transitions: {edges}", file=output)
        print(f"AppKit target: {clicks}", file=output)
    if client.returncode:
        for line in log.read_text(errors="replace").splitlines():
            if any(tag in line for tag in ("Error:", "Expected:", "Actual:", "Which:", "Exception:",
                                           "Bad state:", "MissingPlugin", "Failed to load", "Timeout",
                                           "assertion", "was thrown", "runner_surface.dart:", TEST + ":")):
                print(line[:300])
        raise RuntimeError(f"Flutter exited with {client.returncode}")
    # The Flutter test checks AppKit during the click. A successful pinch
    # also emits a standalone left-up in onTwoFingerScaleEnd.
    if clicks.count("down") != 1 or edges != ["down", "up"]:
        raise AssertionError("Expected one Mac button press and release")


if __name__ == "__main__":
    if os.environ.get("GITHUB_ACTIONS") != "true" or sys.platform != "darwin":
        raise RuntimeError("Requires a disposable GitHub macOS runner")
    prepare()
    measure()
