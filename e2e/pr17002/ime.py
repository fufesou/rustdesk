"""Tap the Android keyboard in RustDesk and read the real X11 editor buffer."""

import csv
from io import BytesIO, StringIO
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

from PIL import Image


TEMP = Path(os.environ["RUNNER_TEMP"])
EVIDENCE = TEMP / "ime-evidence"
HOST_LOG = EVIDENCE / "receiver-process.log"
BUFFER = EVIDENCE / "received.txt"
EDITOR = "RustDesk IME E2E editor"
APP = "com.carriez.flutter_hbb"
GBOARD = "com.google.android.inputmethod.latin/com.android.inputmethod.latin.LatinIME"
HOST = "10.0.2.2"
PORT = 21118
WIDTH, HEIGHT = 720, 1280
DENSITY = 240
UI_DUMP = "/data/local/tmp/pr17002.xml"
WAIT_SECONDS = 25
CONNECTION_WAIT_SECONDS = 60
POLL_SECONDS = 0.35
PASSWORD = secrets.token_hex(16)
OFFLINE_OPTIONS = "custom-rendezvous-server = '127.0.0.1'\nenable-lan-discovery = 'N'\n"
KEYBOARD_BUTTON = 2  # After Disconnect and Display settings.
TOOLBAR_START = HEIGHT * 0.85
# Row offsets in pixels at DENSITY. The touchable region also includes the navigation bar.
KEY_ROWS = [("qwertyuiop", .05, 113), ("asdfghjkl", .10, 200), ("zxcvbnm", .20, 288)]
KEY_SPACING = .10
ACTION_COLUMN = .92
ACTION_ROWS = {"Backspace": 288, "Return": 376}
SUGGESTION_STRIP_HEIGHT = 68


def command(*args):
    result = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=WAIT_SECONDS)
    if result.returncode:
        message = (result.stderr or result.stdout).strip().replace(PASSWORD, "<redacted>")
        raise RuntimeError(f"{args[0]} exited with {result.returncode}: {message}")
    return result.stdout.strip()


def adb(*args):
    return command("adb", *args)


def shell(*args):
    return adb("shell", *args)


def wait_for(description, probe, seconds=WAIT_SECONDS):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if value := probe():
            return value
        time.sleep(POLL_SECONDS)
    raise AssertionError(description)


def editor():
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    window = Gtk.Window(title=EDITOR)
    window.set_default_size(720, 420)
    view = Gtk.TextView()
    window.add(view)
    view.get_buffer().connect("changed", save_buffer)
    BUFFER.write_text("")
    window.connect("destroy", Gtk.main_quit)
    window.show_all()
    view.grab_focus()
    Gtk.main()


def save_buffer(buffer):
    current = BUFFER.with_suffix(".tmp")
    current.write_text(buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True))
    current.replace(BUFFER)


def configure_host():
    config = Path(os.environ["XDG_CONFIG_HOME"]) / "rustdesk"
    config.mkdir(parents=True)
    (config / "RustDesk.toml").write_text(f"password = '{PASSWORD}'\n")
    (config / "RustDesk2.toml").write_text(
        f"[options]\n{OFFLINE_OPTIONS}direct-server = 'Y'\napprove-mode = 'password'\n"
        "verification-method = 'use-permanent-password'\n"
    )
    (config / "RustDesk_local.toml").write_text(
        "[options]\nshow-scam-warning = 'N'\ndisable-floating-window = 'Y'\n"
    )


def listening():
    with socket.socket() as connection:
        connection.settimeout(POLL_SECONDS)
        return connection.connect_ex(("127.0.0.1", PORT)) == 0


def configure_phone():
    adb("root")
    adb("wait-for-device")
    adb("install", "--no-incremental", "-g", str(TEMP / "rustdesk.apk"))
    app_data = f"/data/user/0/{APP}"
    config = f"{app_data}/app_flutter"
    uid = int(shell("stat", "-c", "%u", app_data))
    fixture = TEMP / "RustDesk2.toml"
    fixture.write_text(f"[options]\n{OFFLINE_OPTIONS}")
    shell("mkdir", "-p", config)
    adb("push", str(fixture), config + "/RustDesk2.toml")
    shell("chown", "-R", f"{uid}:{uid}", config)
    shell("restorecon", "-R", config)
    shell("wm", "size", f"{WIDTH}x{HEIGHT}")
    shell("wm", "density", str(DENSITY))
    shell("settings", "put", "secure", "immersive_mode_confirmations", "confirmed")
    shell("settings", "put", "secure", "show_ime_with_hard_keyboard", "1")
    shell("ime", "set", GBOARD)
    if shell("settings", "get", "secure", "default_input_method") != GBOARD:
        raise RuntimeError("The Google APIs emulator did not activate Gboard")
    shell("input", "keyevent", "KEYCODE_WAKEUP")
    shell("wm", "dismiss-keyguard")
    shell("am", "start", "-W", "-a", "android.intent.action.MAIN", "-n", f"{APP}/.MainActivity")


def screen():
    shell("uiautomator", "dump", UI_DUMP)
    return ET.fromstring(adb("exec-out", "cat", UI_DUMP))


def ready_to_connect():
    return any(
        "Connection" in (node.get("text", "") + "\n" + node.get("content-desc", "")).splitlines()
        for node in screen().iter("node")
        if node.get("package") == APP
    )


def connect():
    wait_for("RustDesk's Connection page did not open", ready_to_connect)
    uri = f"rustdesk://connection/new/{HOST}?password={PASSWORD}"
    shell("am", "start", "-W", "-a", "android.intent.action.VIEW", "-d", uri, "-n", f"{APP}/.MainActivity")


def screenshot(label):
    output = subprocess.check_output(["adb", "exec-out", "screencap", "-p"], timeout=WAIT_SECONDS)
    (EVIDENCE / f"{label}.png").write_bytes(output)
    return output


def tap(x, y):
    shell("input", "tap", str(round(x)), str(round(y)))


def toolbar():
    buttons = []
    for node in screen().iter("node"):
        if node.get("package") != APP or node.get("class") != "android.widget.Button":
            continue
        x, y, right, bottom = map(int, re.findall(r"\d+", node.get("bounds", "")))
        if y > TOOLBAR_START and right > x and bottom > y and "\nTab " not in node.get("content-desc", ""):
            buttons.append(((x + right) // 2, (y + bottom) // 2))
    buttons = sorted(set(buttons))
    return buttons if len(buttons) > KEYBOARD_BUTTON else None


def keyboard_is_visible():
    status = shell("dumpsys", "input_method")
    if not (match := re.search(r"\bmInputShown=(true|false)\b", status)):
        raise RuntimeError("Android did not report the IME visibility state")
    return match[1] == "true"


def open_keyboard():
    buttons = wait_for("The remote toolbar did not expose its buttons", toolbar, CONNECTION_WAIT_SECONDS)
    tap(*buttons[KEYBOARD_BUTTON])
    wait_for("A single tap on RustDesk's keyboard button did not show Gboard", keyboard_is_visible)


def keyboard_bounds():
    windows = shell("dumpsys", "window", "windows")
    window = re.search(r"Window #\d+ Window\{[^}]+ InputMethod\}:([\s\S]+?)(?=\n  Window #|\Z)", windows)
    region = re.search(r"touchable region=SkRegion\(\((\d+),(\d+),(\d+),(\d+)\)\)", window[1]) if window else None
    if not region:
        raise RuntimeError("Gboard did not expose a single touchable keyboard rectangle")
    return tuple(map(int, region.groups()[:3]))


def key(letter):
    left, top, right = keyboard_bounds()
    for row, start, offset in KEY_ROWS:
        if letter in row:
            tap(left + (start + KEY_SPACING * row.index(letter)) * (right - left), top + offset)
            return
    tap(left + ACTION_COLUMN * (right - left), top + ACTION_ROWS[letter])


def choose_hello():
    x, y, right = keyboard_bounds()
    with Image.open(BytesIO(screenshot("candidates"))) as image:
        strip = image.crop((x, y, right, y + SUGGESTION_STRIP_HEIGHT))
        strip.save(EVIDENCE / "candidate-strip.png")
    tsv = command("tesseract", str(EVIDENCE / "candidate-strip.png"), "stdout", "--psm", "7", "tsv")
    for word in csv.DictReader(StringIO(tsv), delimiter="\t"):
        if word["text"].strip().lower() == "hello":
            tap(x + int(word["left"]) + int(word["width"]) / 2, y + int(word["top"]) + int(word["height"]) / 2)
            return
    raise AssertionError("Gboard did not offer the visible ‘hello’ completion for ‘hell’")


def expect_text(expected, case):
    try:
        wait_for(case, lambda: BUFFER.read_text() == expected)
    except AssertionError as error:
        raise AssertionError(f"{case}: expected {expected!r}, got {BUFFER.read_text()!r}") from error
    print(f"PASS {case}: {expected!r}", flush=True)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        summary.write(f"- PASS {case}.\n")


def exercise():
    open_keyboard()
    command("wmctrl", "-a", EDITOR)
    screenshot("keyboard-open")
    for letter in "desk":
        key(letter)
    expect_text("desk", "Native keyboard text reached the X11 editor")
    key("Backspace")
    expect_text("des", "Native Backspace deleted the last character")
    key("Return")
    expect_text("des\n", "Native Return inserted a line break")
    shell("input", "keyevent", "KEYCODE_BACK")
    wait_for("System Back did not dismiss Gboard", lambda: not keyboard_is_visible())
    shell("input", "keyevent", "KEYCODE_A")
    expect_text("des\na", "A physical key still reached the editor after dismissal")
    if keyboard_is_visible():
        raise AssertionError("A physical key reopened the dismissed Android IME")
    open_keyboard()
    for letter in "hell":
        key(letter)
    expect_text("des\nahell", "A single tap reopened Gboard and fresh input reached the editor")
    choose_hello()
    expect_text("des\nahello", "Selecting a native Gboard completion replaced its composing text")


def run():
    print(f"::add-mask::{PASSWORD}", flush=True)
    os.environ.update(
        XDG_CONFIG_HOME=str(TEMP / "ime-config"), XDG_RUNTIME_DIR=str(TEMP / "ime-runtime"),
        XDG_SESSION_TYPE="x11", GDK_BACKEND="x11", RUSTDESK_FORCED_DISPLAY_SERVER="x11",
        NO_AT_BRIDGE="1", LIBGL_ALWAYS_SOFTWARE="1",
    )
    Path(os.environ["XDG_RUNTIME_DIR"]).mkdir(mode=0o700)
    configure_host()
    configure_phone()
    binary = TEMP / "desktop/usr/share/rustdesk/rustdesk"
    with HOST_LOG.open("w") as log, subprocess.Popen(["openbox"], stdout=log, stderr=log) as wm:
        with subprocess.Popen([binary, "--server"], stdout=log, stderr=log) as server:
            with subprocess.Popen([sys.executable, __file__, "editor"], stdout=log, stderr=log) as view:
                try:
                    wait_for("The packaged receiver did not listen on its direct access port", listening)
                    connect()
                    exercise()
                finally:
                    for process in (view, server, wm):
                        process.terminate()


def capture_results():
    if HOST_LOG.exists():
        HOST_LOG.write_text(HOST_LOG.read_text(errors="replace").replace(PASSWORD, "<redacted>"))
    screenshot("android-final")
    windows = shell("dumpsys", "window", "windows").replace(PASSWORD, "<redacted>")
    (EVIDENCE / "android-windows.txt").write_text(windows)
    (EVIDENCE / "android-ui.xml").write_text(ET.tostring(screen(), encoding="unicode").replace(PASSWORD, "<redacted>"))


if __name__ == "__main__":
    if sys.argv[1:] == ["editor"]:
        editor()
    else:
        try:
            run()
        finally:
            try:
                capture_results()
            except (ET.ParseError, OSError, RuntimeError, subprocess.SubprocessError) as error:
                print(f"::warning::Could not collect the Android diagnostics: {error}", file=sys.stderr)
