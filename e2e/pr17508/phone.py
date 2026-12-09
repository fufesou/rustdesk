"""Drive only the named app, the foreground clipboard probe and emulator consent UI."""
import json
import re
import secrets
import subprocess
import time
import xml.etree.ElementTree as ET

from common import APP, HELPER, PASSWORD, PHONE_CONTROLLER_TARGET, PORT, TEMP, cmd, host_configs, peer_name, wait_for

CONFIG = f"/data/user/0/{APP}/app_flutter"
CONFIG_TRANSFER = "/data/local/tmp/rd-clipboard-test.toml"
CAPTURE_WARNING = 'Turning on "Screen capture" will automatically start the service, allowing other devices to request a connection to your device.'
CLOSE_MESSAGES = {"Are you sure you want to close the connection?", "Are you sure to close the connection?"}


def shell(*args):
    return cmd(["adb", "shell", *args])


def resume():
    shell("am", "start", "-W", "-a", "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER",
          "-n", APP + "/.MainActivity")


def stop():
    shell("am", "force-stop", APP)


def write_config(name, content):
    uid = shell("stat", "-c", "%u", f"/data/user/0/{APP}")
    if not uid.isdigit():
        raise RuntimeError("Missing Android package owner")
    local = TEMP / "android-fixture.toml"
    local.write_text(content)
    cmd(["adb", "push", str(local), CONFIG_TRANSFER])
    dest = CONFIG + "/" + name
    shell("cp", CONFIG_TRANSFER, dest)
    shell("chown", f"{uid}:{uid}", dest)
    shell("chmod", "600", dest)
    shell("restorecon", dest)
    shell("rm", CONFIG_TRANSFER)
    local.unlink()


def configure():
    uid = shell("stat", "-c", "%u", f"/data/user/0/{APP}")
    if not uid.isdigit():
        raise RuntimeError("Missing Android package owner")
    shell("mkdir", "-p", CONFIG + "/peers")
    shell("chown", f"{uid}:{uid}", CONFIG, CONFIG + "/peers")
    shell("restorecon", "-R", CONFIG)
    for name, content in host_configs().items():
        write_config(name, content)


def probe(op, marker=""):
    nonce = secrets.token_hex(6)
    shell("am", "start", "-W", "-n", HELPER + "/.Probe", "--es", "run", nonce,
          "--es", "op", op, "--es", "marker", marker or "RD-QA-NO-MARKER")
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        result = subprocess.run(["adb", "shell", "run-as", HELPER, "cat", "files/result"],
                                capture_output=True, text=True, timeout=6)
        if result.returncode == 0 and result.stdout.strip():
            try:
                flags = json.loads(result.stdout)
            except json.JSONDecodeError:
                time.sleep(.15)
                continue
            if flags.get("run") == nonce:
                return flags
        elif result.returncode != 0 and "No such file" not in result.stderr + result.stdout:
            raise RuntimeError("Cannot read the clipboard probe result")
        time.sleep(.15)
    window = shell("dumpsys", "window")
    focus = next((line for line in window.splitlines() if "mCurrentFocus=" in line), "")
    component = re.search(r"\bu\d+ ([A-Za-z_][A-Za-z_./]+)", focus)
    crashes = shell("logcat", "-d", "-b", "crash", "-s", "AndroidRuntime:E")
    helper_crashed = f"Process: {HELPER}," in crashes
    raise AssertionError(
        f"The Android probe did not complete {op}: "
        f"focused component={component.group(1) if component else 'none'}, crashed={helper_crashed}")


def screen():
    component = HELPER + "/.Probe$Inspect"
    raw = cmd(["adb", "exec-out", "am", "instrument", "-w", component])
    start, end = raw.find("<hierarchy>"), raw.rfind("</hierarchy>")
    if start < 0 or end < 0 or "INSTRUMENTATION_CODE: -1" not in raw:
        error = re.search(r"inspection_error=([A-Za-z]+)", raw)
        raise RuntimeError(f"The Android inspector failed: {error.group(1) if error else 'missing result'}")
    return ET.fromstring(raw[start:end+len("</hierarchy>")])


def words(node):
    return [s.strip() for s in (node.get("text", "") + "\n" + node.get("content-desc", "")).splitlines()]


def rect(node):
    return tuple(map(int, re.findall(r"\d+", node.get("bounds", ""))))


def row(root, label, package=APP):
    return next((n for n in root.iter("node") if n.get("package") == package and label in words(n)), None)


def tap(node):
    if node is None or node.get("enabled") != "true":
        raise AssertionError("Expected UI control unavailable")
    x, y, right, bottom = rect(node)
    shell("input", "tap", str((x + right)//2), str((y + bottom)//2))


def connect(profile):
    stop()
    write_config("peers/" + peer_name(PHONE_CONTROLLER_TARGET), profile)
    resume()
    wait_for("Android connection screen did not open", lambda: row(screen(), "Connection") is not None, 45)
    uri = f"rustdesk://connection/new/{PHONE_CONTROLLER_TARGET}?password={PASSWORD}"
    shell("am", "start", "-W", "-a", "android.intent.action.VIEW", "-d", uri, "-n", APP + "/.MainActivity")


def close():
    resume()
    shell("input", "keyevent", "KEYCODE_BACK")
    wait_for("Android close confirmation missing", confirm_close)


def confirm_close():
    root = screen()
    if not any(row(root, msg) is not None for msg in CLOSE_MESSAGES):
        return False
    tap(row(root, "OK"))
    return True


def input_bound():
    services = shell("dumpsys", "accessibility").splitlines()
    return any(line.lstrip().startswith(("Bound services:", "services:{"))
               and "label=RustDesk Input" in line for line in services)


def grant_input():
    if input_bound():
        return
    component = APP + "/" + APP + ".InputService"
    if shell("settings", "get", "secure", "enabled_accessibility_services") == component:
        print("Rebinding the emulator's RustDesk Input grant", flush=True)
        shell("settings", "delete", "secure", "enabled_accessibility_services")
    shell("settings", "put", "secure", "enabled_accessibility_services", component)
    shell("settings", "put", "secure", "accessibility_enabled", "1")
    wait_for("Input accessibility service did not bind after granting emulator access", input_bound)


def share_tab():
    root = screen()
    buttons = [n for n in root.iter("node") if n.get("package") == APP and n.get("class") == "android.widget.Button"
               and "Share screen" in words(n)]
    if not buttons:
        return False
    tap(buttons[-1])
    return True


def start_host():
    stop()
    resume()
    grant_input()
    wait_for("Android Share screen tab unavailable after restart", share_tab, 45)
    wait_for("Android system did not grant RustDesk screen capture", consent, 75)
    grant_input()
    wait_for("Android RustDesk did not open its direct server port", direct_server_listening)
    print("Android test host has a system projection and bound RustDesk Input", flush=True)


def direct_server_listening():
    return any(line.split()[3].endswith(f":{PORT}") for line in shell("ss", "-ltn").splitlines()[1:])


def consent():
    if APP in shell("dumpsys", "media_projection"):
        return True
    root = screen()
    if row(root, CAPTURE_WARNING) is not None:
        tap(row(root, "OK"))
    elif row(root, "Choose folder") is not None:
        shell("input", "keyevent", "KEYCODE_BACK")
    elif row(root, "Skip") is not None:
        tap(row(root, "Skip"))
    elif row(root, "Cancel") is not None and any("log" in s.lower() for n in root.iter("node") for s in words(n)):
        tap(row(root, "Cancel"))
    elif row(root, "Start service") is not None:
        tap(row(root, "Start service"))
    else:
        for package in ("com.android.systemui", "com.google.android.permissioncontroller",
                        "com.android.permissioncontroller"):
            for label in ("Start now", "Allow"):
                button = row(root, label, package)
                if button is not None:
                    tap(button)
                    return False
    return False
