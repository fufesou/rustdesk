"""Drive the real RustDesk APK on a fresh Android 14 emulator. Never log the UI or IDs."""

import os
from pathlib import Path
import re
import select
import subprocess
import time
import tomllib
import xml.etree.ElementTree as ET


APP = "com.carriez.flutter_hbb"
APP_DATA = f"/data/user/0/{APP}"
CONFIG = f"{APP_DATA}/app_flutter"
CACHE = f"{CONFIG}/RustDesk_lan_peers.toml"
TEMP = Path(os.environ["RUNNER_TEMP"])
PEER = "/data/local/tmp/pr122-peer"
DUMP = "/data/local/tmp/pr122-ui.xml"
WAIT = 30
UI_POLL = 0.5
SCREEN_DENSITY = 240
TAB_SIZE = 32 * SCREEN_DENSITY // 160
TAB_COUNT = 5
DISCOVERED = 2
RECENT = 0
RESCAN_WAIT = 4
PEER_ID = "123456789"
MAC = "02:00:00:00:00:42"


def record(text):
    print(text, flush=True)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        summary.write(f"- {text}\n")


def adb(*args, timeout=WAIT):
    result = subprocess.run(["adb", *args], timeout=timeout, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f"adb {' '.join(args[:2])} failed: {result.stderr[:200]}")
    return result.stdout.strip()


def shell(*args):
    return adb("shell", *args)


def install():
    if shell("getprop", "ro.kernel.qemu") != "1" or shell("getprop", "ro.build.version.sdk") != "34":
        raise RuntimeError("This job requires the isolated API 34 emulator")
    adb("install", "--no-incremental", "-g", str(TEMP / "rustdesk.apk"), timeout=120)
    adb("push", str(TEMP / "lan-peer"), PEER)
    shell("chmod", "755", PEER)
    uid = int(shell("su", "0", "stat", "-c", "%u", APP_DATA))
    shell("su", "0", "mkdir", "-p", CONFIG)
    fixture = TEMP / "RustDesk2.toml"
    fixture.write_text("[options]\ncustom-rendezvous-server = '127.0.0.1'\nenable-lan-discovery = 'N'\n")
    staged = "/data/local/tmp/pr122-options.toml"
    adb("push", str(fixture), staged)
    shell("su", "0", "cp", staged, f"{CONFIG}/{fixture.name}")
    shell("su", "0", "chown", "-R", f"{uid}:{uid}", CONFIG)
    shell("su", "0", "restorecon", "-R", CONFIG)
    shell("wm", "size", "720x1280")
    shell("wm", "density", str(SCREEN_DENSITY))
    shell("input", "keyevent", "KEYCODE_WAKEUP")
    shell("wm", "dismiss-keyguard")
    # A cold-boot launcher ANR can cover the activity on the Google APIs image.
    shell("am", "force-stop", "com.google.android.apps.nexuslauncher")
    shell("settings", "put", "secure", "immersive_mode_confirmations", "confirmed")


def launch():
    result = shell("am", "start", "-W", "-a", "android.intent.action.MAIN", "-n", f"{APP}/.MainActivity")
    if "Status: ok" not in result:
        raise AssertionError("MainActivity did not start successfully")


def screen():
    status = shell(f": > {DUMP} && uiautomator dump {DUMP}")
    if not status.endswith(f"dumped to: {DUMP}"):
        print("UI hierarchy unavailable while waiting for the app", flush=True)
        return []
    tree = ET.fromstring(adb("exec-out", "cat", DUMP))
    return [n for n in tree.iter("node") if n.get("package") == APP]


def wait_for_label(label):
    end = time.monotonic() + WAIT
    while time.monotonic() < end:
        nodes = screen()
        if any(label in n.get("content-desc", "") + n.get("text", "") for n in nodes):
            return nodes
        time.sleep(UI_POLL)
    raise AssertionError(f"Missing {label} ({len(nodes)} app nodes)")


def tab_centers(nodes):
    # Flutter tooltips need not be present in the Android accessibility tree.
    rows = {}
    for node in nodes:
        if node.get("clickable") != "true":
            continue
        x, y, right, bottom = map(int, re.findall(r"\d+", node.get("bounds")))
        if abs(right - x - TAB_SIZE) <= 2 and abs(bottom - y - TAB_SIZE) <= 2:
            rows.setdefault((y + bottom) // 2, set()).add((x + right) // 2)
    matches = [sorted((x, y) for x in xs) for y, xs in rows.items() if len(xs) == TAB_COUNT]
    if len(matches) != 1:
        bounds = [n.get("bounds") for n in nodes if n.get("clickable") == "true"]
        raise AssertionError(f"Missing five-tab switch bar. Clickable bounds {bounds}")
    return matches[0]


def select_tabs(centers, sequence):
    for index in sequence:
        x, y = centers[index]
        shell("input", "tap", str(x), str(y))
        time.sleep(0.3)
    local = tomllib.loads(adb("exec-out", "su", "0", "cat", f"{CONFIG}/RustDesk_local.toml"))
    if local["ui_flutter"]["peer-tab-index"] != str(DISCOVERED):
        raise AssertionError("The app did not select the Discovered tab")
    print("Confirmed the Discovered tab selection", flush=True)


def exercise(case, action):
    with subprocess.Popen(["adb", "shell", PEER, case], stdout=subprocess.PIPE, text=True) as peer:
        try:
            ready, _, _ = select.select([peer.stdout], [], [], WAIT)
            if not ready or peer.stdout.readline().strip() != "READY":
                raise RuntimeError("Android peer did not bind the discovery port")
            action()
            output, _ = peer.communicate(timeout=WAIT)
            if peer.returncode or output.strip() != "DONE":
                raise RuntimeError(f"Android peer did not complete {case}")
        finally:
            if peer.poll() is None:
                peer.terminate()


def check_cache(hostname, online):
    data = tomllib.loads(adb("exec-out", "su", "0", "cat", CACHE))
    peers = data["peers"]
    if len(peers) != 1 or peers[0]["id"] != PEER_ID or peers[0]["hostname"] != hostname:
        raise AssertionError(f"Expected only {hostname} in the saved list, found {len(peers)} peers")
    if peers[0]["online"] != online or set(peers[0]["ip_mac"].values()) != {MAC}:
        raise AssertionError("Unexpected saved online state or wake address")


def diagnostics():
    # Restrict public diagnostics to window ownership, fixed labels and error types.
    focus = shell("dumpsys", "window", "windows")
    for line in focus.splitlines():
        if "mCurrentFocus=" in line:
            print("Focused package:", re.findall(r"[a-z]+(?:\.[a-z_]+){2,}", line))
    files = shell("su", "0", "ls", CONFIG).splitlines()
    print("LAN cache created:", "RustDesk_lan_peers.toml" in files)
    print("App process running:", APP in shell("ps", "-A", "-o", "NAME").split())
    logs = shell("logcat", "-d", "-t", "2500", "-v", "brief", "AndroidRuntime:E", "flutter:E", "libc:F", "*:S")
    causes = re.findall(r"[\w.]+(?:Exception|Error)\b|SIG[A-Z]+|lib[\w.]+\.so\b", logs)
    print("Error types and library names:", sorted(set(causes))[:24])
    if shell(f"test -s {DUMP} && echo yes || echo no") == "yes":
        root = ET.fromstring(adb("exec-out", "cat", DUMP))
        print("UI packages:", sorted({node.get("package", "") for node in root.iter("node")}))


def main():
    install()
    launch()
    centers = tab_centers(wait_for_label("Connection"))
    exercise("deadline", lambda: select_tabs(centers, [DISCOVERED]))
    wait_for_label("lan-ready")
    check_cache("lan-ready", True)
    record("PASS Android discovery sent a mobile ID and displayed the responding peer")
    record("PASS The 1.5 s update persisted and the 3.7 s update was excluded")
    exercise("reenter", lambda: select_tabs(centers, [RECENT, DISCOVERED] * 2))
    time.sleep(RESCAN_WAIT)
    wait_for_label("lan-repeat")
    check_cache("lan-repeat", True)
    record("PASS Rapid tab re-entry started new scans and refreshed one device")
    shell("am", "force-stop", APP)
    launch()
    wait_for_label("lan-repeat")
    time.sleep(RESCAN_WAIT)
    check_cache("lan-repeat", False)
    record("PASS Restart without the responder preserved the offline device and wake address")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        diagnostics()
        raise
