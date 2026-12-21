"""Drive both builds through the same direct RustDesk session on an isolated AVD."""

from contextlib import ExitStack
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import ime
from reference.e2e.pr17002.cases import LEGACY_KEYBOARD_CENTER, legacy_toolbar_visible
from bounds import boundaries
from cases import Comparison, EVENTS, broadcast, stroke, measure, matches
from followup import controller_checks
from ime import APP, TEMP, adb, shell, wait_for
from mixed import mixed_inputs
from receiver import has_shade, split_receiver_checks

PAIR = TEMP / "pair"
DEVICE = "/data/local/tmp/rd-pad"
SERVICE = f"{APP}/.InputService"
BUILDS = ("master", "candidate")
READY_SECONDS = 60
DISPATCH_SECONDS = 0.6
LEGACY_ANDROID = 29
LEGACY_ICON_WIDTH = 72
ANDROID_7_MAX_API = 25


def process(resources, command, log, **options):
    proc = resources.enter_context(subprocess.Popen(command, stdout=log, stderr=log, **options))
    resources.callback(proc.terminate)
    return proc


def start_host(resources, peer):
    os.environ.update(XDG_CONFIG_HOME=str(TEMP / "config"), XDG_RUNTIME_DIR=str(TEMP / "runtime"),
                      XDG_SESSION_TYPE="x11", GDK_BACKEND="x11", RUSTDESK_FORCED_DISPLAY_SERVER="x11",
                      NO_AT_BRIDGE="1", LIBGL_ALWAYS_SOFTWARE="1")
    Path(os.environ["XDG_RUNTIME_DIR"]).mkdir(mode=0o700)
    if peer == "1.2.3":
        # 1.2.3 consults XDG_SESSION_TYPE only with a nonempty session ID.
        os.environ["XDG_SESSION_ID"] = str(os.getsid(0))
    ime.configure_host()
    folder = "lib" if peer == "1.2.3" else "share"
    binary = TEMP / "desktop/usr" / folder / "rustdesk/rustdesk"
    log = resources.enter_context((TEMP / "private-host.log").open("w"))
    process(resources, ["openbox"], log)
    server = process(resources, [binary, "--server"], log)
    wait_for("RustDesk server not listening", ime.listening, READY_SECONDS)
    capture = resources.enter_context(EVENTS.open("w"))
    observer = process(resources, ["stdbuf", "-oL", "xinput", "test-xi2", "--root"], capture)
    return server, observer


def setup_device(resources, suite):
    adb("wait-for-device")
    actual = int(shell("getprop", "ro.build.version.sdk"))
    if actual != suite.api:
        raise RuntimeError(f"Unexpected emulator API {actual}")
    shell("wm", "size", f"{ime.WIDTH}x{ime.HEIGHT}")
    shell("wm", "density", str(suite.density))
    shell("settings", "put", "secure", "immersive_mode_confirmations", "confirmed")
    shell("input", "keyevent", "KEYCODE_WAKEUP")
    if suite.api <= ANDROID_7_MAX_API:
        shell("input", "keyevent", "KEYCODE_MENU")
    else:
        shell("wm", "dismiss-keyguard")
    if suite.pr == "17745":
        return None
    adb("push", str(PAIR / "device"), DEVICE)
    shell("chmod", "755", DEVICE)
    pad = process(resources, ["adb", "shell", "-T", "su", "0", DEVICE], None, stdin=subprocess.PIPE)
    resources.callback(pad.stdin.close)
    wait_for("Android did not register the virtual pad",
             lambda: "RustDesk test touchpad" in shell("dumpsys", "input"))
    return pad


def start_app(resources, suite, mode):
    apk = PAIR / f"{suite.label}.apk"
    if shell("pm", "list", "packages", APP) and shell("pm", "clear", APP) != "Success":
        raise RuntimeError("Cannot clear disposable test app data")
    adb("install", "--no-incremental", "-t", "-r", "-g", str(apk), timeout=120)
    shell("am", "force-stop", "com.google.android.apps.nexuslauncher")
    ime.write_phone_options("RustDesk2.toml", ime.OFFLINE_OPTIONS)
    ime.write_phone_options("RustDesk_local.toml", f"touch-mode = '{mode}'\n")
    log = resources.enter_context((TEMP / f"{suite.label}-instrument.log").open("w"))
    proc = process(resources, ["adb", "shell", "am", "instrument", "-w", APP + "/.Replay"], log)
    resources.callback(ime.shell, "am", "force-stop", APP)

    def ready():
        if proc.poll() is not None:
            raise RuntimeError("Instrumentation ended before the replay was ready")
        return broadcast("ready")

    capability = wait_for("Activity not ready", ready, READY_SECONDS)
    if suite.pr == "17745":
        return
    if capability != "touchpad" and suite.api >= 34:
        raise RuntimeError("InputDevice does not advertise SOURCE_TOUCHPAD")
    print(f"{suite.label} API {suite.api}, device={capability}, touch-mode={mode}", flush=True)
    wait_for("Connection page unavailable", ime.ready_to_connect, READY_SECONDS)


def describe_state():
    # Only report known states. Never print UI text, login details or the raw log.
    packages = [APP, "permissioncontroller", "nexuslauncher", "systemui", "android"]
    states = ["Connection", "Connecting", "Failed", "Retry", "Password", "Wrong Password",
              "Continue", "Insecure", "Allow", "Permissions", "not ready", "not allowed",
              "waiting", "Accept", "declined", "Reset", "Close", "Update", "OK", "Cancel",
              "not responding", "Accessibility", "Allow RustDesk", "timeout", "No Display",
              "unsupported display", "wayland", "x11", "desktop", "offline", "rejected",
              "not supported", "login", "error", "closed", "disconnected", "version"]
    ui = ime.screen()
    nodes = list(ui.iter("node"))
    labels = " ".join((n.get("text", "") + " " + n.get("content-desc", "")) for n in nodes)
    names = {n.get("package", "") for n in nodes}
    print("Visible packages", [p for p in packages if any(p in name for name in names)])
    print("Visible states", [s for s in states if s.lower() in labels.lower()])
    print("Button bounds", [n.get("bounds") for n in nodes if n.get("class") == "android.widget.Button"])
    print("Service enabled", SERVICE in shell("settings", "get", "secure", "enabled_accessibility_services"))
    print("Session connected", bool(ime.command("ss", "-tnH", "sport", "=", ":21118")))


def disconnect_point(api):
    if api == LEGACY_ANDROID:
        # Flutter's toolbar has zero accessibility bounds on API 29.
        wait_for("Android 10 toolbar did not render", legacy_toolbar_visible, READY_SECONDS)
        keyboard_x, y = LEGACY_KEYBOARD_CENTER
        return keyboard_x - ime.KEYBOARD_BUTTON * LEGACY_ICON_WIDTH, y
    return wait_for("No remote toolbar", ime.toolbar, READY_SECONDS)[0]


def connect(api):
    ime.connect()
    disconnect_point(api)


def confirm_close():
    for node in ime.screen().iter("node"):
        if node.get("package") != APP:
            continue
        if "OK" in (node.get("text"), node.get("content-desc")):
            x, y, right, bottom = map(int, re.findall(r"\d+", node.get("bounds")))
            return (x + right) // 2, (y + bottom) // 2
    return None


def reconnect(suite):
    disconnect = disconnect_point(suite.api)
    if suite.pr == "15650" and suite.label == "candidate":
        opening = measure(stroke("unclassified", "up", suite.density, interrupt=True))
        suite.record("interrupt during scroll", "PASS" if matches("move up", opening) else "FAIL", opening)
    ime.tap(*disconnect)
    ime.tap(*wait_for("No disconnect confirmation", confirm_close))
    connect(suite.api)
    suite.after_reconnect()


def reconnect_buttonless(suite):
    disconnect = disconnect_point(suite.api)
    if suite.label == "candidate":
        event = measure(stroke("finger", "up", suite.density, interrupt=True))
        suite.record("buttonless scroll interrupted", "PASS" if matches("up", event) else "FAIL", event)
    ime.tap(*disconnect)
    ime.tap(*wait_for("No disconnect confirmation", confirm_close))
    connect(suite.api)
    suite.check("buttonless scroll after reconnect", stroke("finger", "right", suite.density),
                "right", target=suite.pr)


def shade_open():
    window = shell("dumpsys", "window")
    focused = [line for line in window.splitlines() if "mCurrentFocus=" in line]
    if not focused:
        raise RuntimeError("Android window focus was unavailable")
    return has_shade(focused)


def receiver_checks(suite):
    shell("settings", "put", "secure", "enabled_accessibility_services", SERVICE)
    shell("settings", "put", "secure", "accessibility_enabled", "1")
    wait_for("AccessibilityService not bound", lambda: broadcast("receiver-init") == "listening")
    time.sleep(DISPATCH_SECONDS)
    for name in ("valid", "interrupt", "restart", "orphan"):
        if broadcast("receiver-" + name) != "sent":
            raise RuntimeError(f"Receiver did not handle {name}")
        time.sleep(DISPATCH_SECONDS)
        observed = broadcast("receiver-read")
        if not observed.startswith("touches-"):
            raise RuntimeError(f"Receiver observation unavailable ({observed})")
        events = observed.removeprefix("touches-").strip(",").split(",") if observed != "touches-" else []
        ok = "0" in events and "2" in events and events[-1] == "1"
        panel = shade_open()
        if name == "orphan":
            ok = not events and not panel
        if name == "interrupt":
            ok = "0" in events and "1" not in events
        outcome = "PASS" if ok else "FAIL"
        if suite.label == "master":
            suite.baseline[name] = ok
        if name in ("orphan", "restart") and not ok and not suite.baseline[name]:
            if suite.label == "master":
                outcome = "REPRODUCED"
            elif suite.pr in ("15650", "17431"):
                # Both controller builds use master's InputService. The
                # receiver job independently requires the fixes from #17745.
                outcome = "GAP"
        suite.record("Android service " + name, outcome, {"events": events, "shade": panel})
        if panel:
            shell("cmd", "statusbar", "collapse")
            wait_for("Notification panel stayed open", lambda: not shade_open())
    shell("settings", "put", "secure", "enabled_accessibility_services", '""')


def exercise(suite, peer):
    with ExitStack() as resources:
        try:
            start_app(resources, suite, "N")
            if peer == "receiver":
                split_receiver_checks(suite, SERVICE, shade_open)
                return
            if peer == "android":
                receiver_checks(suite)
                return
            connect(suite.api)
            suite.exercise()
            reconnect(suite)
            suite.deferred_presses("mouse")
            suite.cover_gestures("mouse")
            controller_checks(suite, "mouse")
            if suite.pr == "15650":
                reconnect_buttonless(suite)
        except (AssertionError, RuntimeError):
            describe_state()
            raise
    with ExitStack() as resources:
        try:
            start_app(resources, suite, "Y")
            connect(suite.api)
            suite.check("touch mode drag", stroke("touch", "left", suite.density), "drag")
            suite.deferred_presses("touch")
            suite.cover_gestures("touch")
            controller_checks(suite, "touch")
            if suite.pr == "15650":
                boundaries(suite, peer)
                mixed_inputs(suite, peer)
        except (AssertionError, RuntimeError):
            describe_state()
            raise


def main():
    api, density, peer = sys.argv[1:]
    pr = os.environ["GITHUB_REF_NAME"].split("/pr")[1].split("-")[0]
    if peer == "receiver":
        pr = "17745"
    suite = Comparison(pr, int(api), int(density))
    print(f"::add-mask::{ime.PASSWORD}", flush=True)
    with ExitStack() as resources:
        pad = setup_device(resources, suite)
        monitors = [] if peer in ("android", "receiver") else start_host(resources, peer)
        for label in (("master", "receiver") if peer == "receiver" else BUILDS):
            suite.label = label
            exercise(suite, peer)
            if any(proc.poll() is not None for proc in [pad, *monitors] if proc is not None):
                raise RuntimeError("An input device, server or event observer stopped")
    if suite.failures:
        raise AssertionError("\n".join(suite.failures))


if __name__ == "__main__":
    main()
