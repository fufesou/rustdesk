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
        var ready = 0
        FlutterMultiWindowPlugin.setOnWindowCreatedCallback { controller in
            children.append(controller)
            let registrar = controller.registrar(forPlugin: "RustDeskPlugin")
            let channel = FlutterMethodChannel(name: "org.rustdesk.rustdesk/host", binaryMessenger: registrar.messenger)
            channel.setMethodCallHandler { call, result in
                switch call.method {
                // REGISTER_DROP
                case "probeReady":
                    ready += 1
                    NSLog("Subwindows ready=%d", ready)
                    result(nil)
                    guard ready == 3 else { return }
                    let counts = children.map(fileTargets)
                    let restored = (NSApp.delegate as? FlutterAppDelegate)?.mainFlutterWindow === self
                    NSLog("File receivers before=%d main=%d children=%@ restored=%d",
                          originalCount, fileTargets(main), String(describing: counts), restored ? 1 : 0)
                    let valid = originalCount == 1 && fileTargets(main) == originalCount &&
                        counts == [1, 0, 1] && restored
                    exit(valid ? 0 : 1)
                default:
                    result(FlutterMethodNotImplemented)
                }
            }
        }
    }
}
