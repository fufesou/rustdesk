"""Run the released RustDesk app on a separate, disposable Android emulator."""

import os
from pathlib import Path
import re
import subprocess
import xml.etree.ElementTree as ET

import ime
from ime import APP, TEMP, wait_for

SERIAL = os.environ["RECEIVER_SERIAL"]
TARGET = "org.rustdesk.test/.TouchTarget"
SCREEN = "/data/local/tmp/trackpad-ui.xml"
BOOT_SECONDS = 300
UI_SECONDS = 60
ALLOWED = ("Share Screen", "Start Service", "Enable service", "OK", "Start now", "Cancel", "Warning",
           "Stop Service", "Input Control", "Allow", "Connection", "Permissions",
           "Choose folder", "Skip")


def adb(*args, timeout=30):
    return ime.command("adb", "-s", SERIAL, *args, timeout=timeout)


def shell(*args):
    return adb("shell", *args)


def boot(resources):
    if SERIAL != "emulator-5556" or os.environ["ANDROID_SERIAL"] != "emulator-5554":
        raise RuntimeError("Expected the disposable controller and receiver emulators")
    sdk = Path(os.environ["ANDROID_HOME"])
    manager = sdk / "cmdline-tools/latest/bin/avdmanager"
    subprocess.run([str(manager), "create", "avd", "--name", "peer", "--device", "pixel_4",
                    "-k", "system-images;android-31;google_apis;x86_64"],
                   input="no\n", text=True, timeout=120, check=True)
    binary = sdk / "emulator/emulator"
    log = resources.enter_context((TEMP / "peer-emulator.log").open("w"))
    process = resources.enter_context(subprocess.Popen([
        str(binary), "-avd", "peer", "-port", "5556", "-no-window", "-no-snapshot",
        "-no-boot-anim", "-no-audio", "-gpu", "swiftshader_indirect", "-camera-back",
        "none", "-memory", "2304", "-cores", "2", "-partition-size", "3072",
    ], stdout=log, stderr=log))
    resources.callback(process.terminate)
    adb("wait-for-device", timeout=BOOT_SECONDS)
    wait_for("Receiver boot timed out",
             lambda: shell("getprop", "sys.boot_completed") == "1", BOOT_SECONDS)
    if shell("getprop", "ro.boot.qemu.avd_name") != "peer":
        raise RuntimeError("Receiver emulator mismatch")
    if shell("getprop", "ro.build.version.sdk") != "31":
        raise RuntimeError("Wrong Android receiver version")
    print("Receiver ABIs", shell("getprop", "ro.product.cpu.abilist"), flush=True)


def prepare_receiver(version):
    shell("wm", "size", f"{ime.WIDTH}x{ime.HEIGHT}")
    shell("wm", "density", str(ime.DENSITY))
    shell("input", "keyevent", "KEYCODE_WAKEUP")
    shell("wm", "dismiss-keyguard")
    shell("settings", "put", "secure", "immersive_mode_confirmations", "confirmed")
    adb("install", "--no-incremental", "-t", str(TEMP / "target/target.apk"), timeout=120)
    adb("install", "--no-incremental", "-t", "-g", str(TEMP / "receiver.apk"), timeout=120)
    if f"versionName={version}" not in shell("dumpsys", "package", APP):
        raise RuntimeError("Installed peer version mismatch")
    # The 1.3.x service setup asks for file access even in a screen-only session.
    if version.startswith("1.3."):
        shell("appops", "set", APP, "MANAGE_EXTERNAL_STORAGE", "allow")
    ime.configure_host()
    fixture = Path(os.environ["XDG_CONFIG_HOME"]) / "rustdesk"
    app_dir = f"/data/user/0/{APP}"
    config = f"{app_dir}/app_flutter"
    uid = int(shell("su", "0", "stat", "-c", "%u", app_dir))
    shell("su", "0", "mkdir", "-p", config)
    for filename in ("RustDesk.toml", "RustDesk2.toml", "RustDesk_local.toml"):
        staged = "/data/local/tmp/" + filename
        adb("push", str(fixture / filename), staged)
        shell("su", "0", "cp", staged, f"{config}/{filename}")
    shell("su", "0", "chown", "-R", f"{uid}:{uid}", config)
    shell("su", "0", "restorecon", "-R", config)
    shell("am", "force-stop", "com.google.android.apps.nexuslauncher")
    shell("am", "start", "-W", "-n", APP + "/.MainActivity")


def labels():
    report = shell(f": > {SCREEN} && uiautomator dump {SCREEN}")
    if not report.endswith(f"dumped to: {SCREEN}"):
        raise ime.UiDumpError("No receiver UI hierarchy")
    try:
        nodes = ET.fromstring(adb("exec-out", "cat", SCREEN)).iter("node")
    except ET.ParseError as error:
        raise ime.UiDumpError("Incomplete receiver UI hierarchy") from error
    for node in nodes:
        if node.get("package") not in (APP, "com.android.systemui"):
            continue
        strings = [node.get(attr, "") for attr in ("content-desc", "text")]
        lines = [line.strip().lower() for value in strings for line in value.splitlines()]
        for label in ALLOWED:
            if label.lower() in lines:
                yield label, node.get("bounds", "")


def tap_label(label):
    def locate():
        visible = dict(labels())
        if label not in visible:
            return None
        x, y, right, bottom = map(int, re.findall(r"-?\d+", visible[label]))
        if right > x and bottom > y:
            return (x + right) // 2, (y + bottom) // 2
        return None

    print("Receiver UI", label, flush=True)
    point = wait_for("Missing receiver control " + label, locate, UI_SECONDS)
    shell("input", "tap", *map(str, point))


def listening():
    tables = shell("su", "0", "cat", "/proc/net/tcp", "/proc/net/tcp6")
    port = f":{ime.PORT:04X}"
    return any(row[1].endswith(port) and row[3] == "0A"
               for row in map(str.split, tables.splitlines()) if len(row) > 3)


def share(version):
    tap_label("Share Screen")
    service = APP + "/.InputService"
    shell("settings", "put", "secure", "enabled_accessibility_services", service)
    shell("settings", "put", "secure", "accessibility_enabled", "1")
    wait_for("Input service did not bind",
             lambda: "InputService" in shell("dumpsys", "accessibility"), UI_SECONDS)
    tap_label("Enable service" if version == "1.2.3" else "Start Service")
    if version == "1.5.5":
        wait_for("No log directory prompt", lambda: "Choose folder" in dict(labels()), UI_SECONDS)
        shell("input", "keyevent", "KEYCODE_BACK")
        tap_label("Skip")
    tap_label("OK")
    tap_label("Start now")
    wait_for("Receiver did not start listening", listening, UI_SECONDS)
    return int(adb("forward", "tcp:0", f"tcp:{ime.PORT}"))


def target_focused():
    return any("mCurrentFocus=" in line and "org.rustdesk.test" in line
               for line in shell("dumpsys", "window").splitlines())


def open_target():
    shell("am", "start", "-W", "-n", TARGET)
    wait_for("The receiver target did not gain focus", target_focused)


def events():
    entries = shell("logcat", "-d", "-v", "raw", "-s", "TrackpadTarget:I").splitlines()
    return [line for line in entries if re.fullmatch(
        r"(?:(?:DOWN|UP) \d+ \d+|CLICK|LONG_PRESS|CANCEL|BACK)", line)]
