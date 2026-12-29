import Cocoa
import FlutterMacOS
import desktop_drop
import desktop_multi_window

class MainFlutterWindow: NSWindow {
    override func awakeFromNib() {
        let main = FlutterViewController()
        contentViewController = main
        RegisterGeneratedPlugins(registry: main)
        super.awakeFromNib()

        func fileTargets(_ controller: FlutterViewController) -> Int {
            controller.view.subviews.filter { $0.registeredDraggedTypes.contains(.fileURL) }.count
        }

        let originalCount = fileTargets(main)
        var children: [FlutterViewController] = []
        FlutterMultiWindowPlugin.setOnWindowCreatedCallback { controller in
            // REGISTER_DROP
            children.append(controller)
            let counts = children.map(fileTargets)
            let restored = (NSApp.delegate as? FlutterAppDelegate)?.mainFlutterWindow === self
            NSLog("File receivers before=%d main=%d children=%@ restored=%d",
                  originalCount, fileTargets(main), String(describing: counts), restored ? 1 : 0)
            if children.count == 3 {
                let valid = originalCount == 1 && fileTargets(main) == originalCount &&
                    counts == [1, 0, 1] && restored
                exit(valid ? 0 : 1)
            }
        }
    }
}
