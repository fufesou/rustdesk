"""Tap the Android keyboard in RustDesk and read the real X11 editor buffer."""

from contextlib import ExitStack
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

from report import report_pass

TEMP = Path(os.environ["RUNNER_TEMP"])
EVIDENCE = TEMP / "ime-evidence"
HOST_LOG = EVIDENCE / "receiver-process.log"
RAW_HOST_LOG = TEMP / HOST_LOG.name
BUFFER = EVIDENCE / "received.txt"
TAB_EVENTS = EVIDENCE / "tab-events.txt"
LEFT_ARROW_EVENTS = EVIDENCE / "left-arrow-events.txt"
EDITOR = "RustDesk IME E2E editor"
APP = "com.carriez.flutter_hbb"
GBOARD = "com.google.android.inputmethod.latin/com.android.inputmethod.latin.LatinIME"
HOST = "127.0.0.1"
PORT = 21118
WIDTH, HEIGHT = 720, 1280
DENSITY = 240
UI_DUMP = "/data/local/tmp/pr17002.xml"
WAIT_SECONDS = 25
APK_INSTALL_TIMEOUT_SECONDS = 120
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
BOTTOM_ROW = 376
ACTION_ROWS = {"Backspace": 288, "Return": BOTTOM_ROW}
BOTTOM_COLUMNS = {" ": .5, ".": .80}
SUGGESTION_ROW = 34
SPACE_LONG_PRESS_MS = 650


def command(*args, timeout=WAIT_SECONDS):
    result = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=timeout)
    if result.returncode:
        message = (result.stderr or result.stdout).strip().replace(PASSWORD, "<redacted>")
        raise RuntimeError(f"{args[0]} exited with {result.returncode}: {message}")
    return result.stdout.strip()


def adb(*args, timeout=WAIT_SECONDS):
    return command("adb", *args, timeout=timeout)


def shell(*args):
    return adb("shell", *args)


class UiDumpError(RuntimeError):
    pass


def wait_for(description, probe, seconds=WAIT_SECONDS):
    deadline = time.monotonic() + seconds
    last_dump_error = None
    while time.monotonic() < deadline:
        try:
            if value := probe():
                return value
        except UiDumpError as error:
            last_dump_error = error
        time.sleep(POLL_SECONDS)
    if last_dump_error is not None:
        raise AssertionError(f"{description}. Last UI dump failure: {last_dump_error}") from last_dump_error
    raise AssertionError(description)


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


def write_phone_options(filename, options):
    app_data = f"/data/user/0/{APP}"
    config = f"{app_data}/app_flutter"
    uid = int(shell("su", "0", "stat", "-c", "%u", app_data))
    fixture = TEMP / filename
    fixture.write_text(f"[options]\n{options}")
    staged = f"/data/local/tmp/pr17002-{filename}"
    adb("push", str(fixture), staged)
    shell("su", "0", "mkdir", "-p", config)
    shell("su", "0", "cp", staged, f"{config}/{filename}")
    shell("su", "0", "chown", "-R", f"{uid}:{uid}", config)
    shell("su", "0", "restorecon", "-R", config)


def configure_phone(setup_keyboard):
    adb("wait-for-device")
    adb("install", "--no-incremental", "-g", str(TEMP / "rustdesk.apk"), timeout=APK_INSTALL_TIMEOUT_SECONDS)
    write_phone_options("RustDesk2.toml", OFFLINE_OPTIONS)
    shell("wm", "size", f"{WIDTH}x{HEIGHT}")
    shell("wm", "density", str(DENSITY))
    shell("settings", "put", "secure", "immersive_mode_confirmations", "confirmed")
    shell("settings", "put", "secure", "show_ime_with_hard_keyboard", "1")
    shell("ime", "set", GBOARD)
    if shell("settings", "get", "secure", "default_input_method") != GBOARD:
        raise RuntimeError("The Google APIs emulator did not activate Gboard")
    shell("input", "keyevent", "KEYCODE_WAKEUP")
    shell("wm", "dismiss-keyguard")
    if setup_keyboard is not None or os.environ.get("PR17002_COMMANDS"):
        shell("am", "force-stop", "com.google.android.apps.nexuslauncher")  # Its cold-boot ANR can cover the test UI.
    if setup_keyboard is not None:
        setup_keyboard()
    shell("am", "start", "-W", "-a", "android.intent.action.MAIN", "-n", f"{APP}/.MainActivity")


def screen():
    # uiautomator can exit successfully without writing a hierarchy when the UI is busy.
    report = shell(f": > {UI_DUMP} && uiautomator dump {UI_DUMP}")
    if not report.endswith(f"dumped to: {UI_DUMP}"):
        raise UiDumpError(f"uiautomator did not finish the dump: {report!r}")
    try:
        root = ET.fromstring(adb("exec-out", "cat", UI_DUMP))
    except ET.ParseError as error:
        raise UiDumpError(f"Invalid UI hierarchy XML: {error}") from error
    if root.tag != "hierarchy":
        raise UiDumpError(f"Unexpected UI hierarchy root: {root.tag!r}")
    return root


def ready_to_connect():
    return any(
        "Connection" in (node.get("text", "") + "\n" + node.get("content-desc", "")).splitlines()
        for node in screen().iter("node")
        if node.get("package") == APP
    )


def connect():
    wait_for("RustDesk's Connection page did not open", ready_to_connect)
    endpoint = f"tcp:{PORT}"
    adb("reverse", endpoint, endpoint)
    uri = f"rustdesk://connection/new/{HOST}?password={PASSWORD}"
    shell("am", "start", "-W", "-a", "android.intent.action.VIEW", "-d", uri, "-n", f"{APP}/.MainActivity")


def screenshot(label):
    output = subprocess.check_output(["adb", "exec-out", "screencap", "-p"], timeout=WAIT_SECONDS)
    (EVIDENCE / f"{label}.png").write_bytes(output)


def tap(x, y):
    point = round(x), round(y)
    shell("input", "tap", *map(str, point))
    return point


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


def remote_keybar_is_visible():
    return any(
        (node.get("text") or node.get("content-desc", "")).strip() == "Ctrl"
        for node in screen().iter("node")
        if node.get("package") == APP
    )


def open_keyboard():
    buttons = wait_for("The remote toolbar did not expose its buttons", toolbar, CONNECTION_WAIT_SECONDS)
    tap(*buttons[KEYBOARD_BUTTON])
    wait_for("A single tap on RustDesk's keyboard button did not show Gboard", keyboard_is_visible)
    wait_for("RustDesk did not finish showing the remote keyboard tools", remote_keybar_is_visible)


def keyboard_bounds():
    windows = shell("dumpsys", "window", "windows")
    window = re.search(r"Window #\d+ Window\{[^}]+ InputMethod\}:([\s\S]+?)(?=\n  Window #|\Z)", windows)
    region = re.search(r"touchable region=SkRegion\(\((\d+),(\d+),(\d+),(\d+)\)\)", window[1]) if window else None
    if not region:
        raise RuntimeError("Gboard did not expose a single touchable keyboard rectangle")
    return tuple(map(int, region.groups()[:3]))


def key(letter, bounds=None):
    left, top, right = keyboard_bounds() if bounds is None else bounds
    if letter in BOTTOM_COLUMNS:
        return tap(left + BOTTOM_COLUMNS[letter] * (right - left), top + BOTTOM_ROW)
    for row, start, offset in KEY_ROWS:
        if letter in row:
            return tap(left + (start + KEY_SPACING * row.index(letter)) * (right - left), top + offset)
    return tap(left + ACTION_COLUMN * (right - left), top + ACTION_ROWS[letter])


def choose_tomorrow(label="candidates"):
    left, top, right = keyboard_bounds()
    screenshot(label)
    # The English Gboard offers "tomorrow" in the middle slot for "tomorow".
    tap((left + right) / 2, top + SUGGESTION_ROW)


def long_press_space():
    left, top, right = keyboard_bounds()
    x = str((left + right) // 2)
    y = str(top + BOTTOM_ROW)
    shell("input", "swipe", x, y, x, y, str(SPACE_LONG_PRESS_MS))


def expect_text(expected, case):
    accepted = (expected,) if isinstance(expected, str) else expected
    try:
        wait_for(case, lambda: BUFFER.read_text() in accepted)
    except AssertionError as error:
        raise AssertionError(f"{case}: expected {expected!r}, got {BUFFER.read_text()!r}") from error
    report_pass(case, text=BUFFER.read_text())


def run(exercise, setup_keyboard, resources):
    print(f"::add-mask::{PASSWORD}", flush=True)
    os.environ.update(
        XDG_CONFIG_HOME=str(TEMP / "ime-config"), XDG_RUNTIME_DIR=str(TEMP / "ime-runtime"),
        XDG_SESSION_TYPE="x11", GDK_BACKEND="x11", RUSTDESK_FORCED_DISPLAY_SERVER="x11",
        NO_AT_BRIDGE="1", LIBGL_ALWAYS_SOFTWARE="1",
    )
    Path(os.environ["XDG_RUNTIME_DIR"]).mkdir(mode=0o700)
    configure_host()
    configure_phone(setup_keyboard)
    binary = TEMP / "desktop/usr/share/rustdesk/rustdesk"
    log = resources.enter_context(RAW_HOST_LOG.open("w"))
    for args in (["openbox"], [binary, "--server"], [sys.executable, Path(__file__).with_name("editor.py")]):
        process = resources.enter_context(subprocess.Popen(args, stdout=log, stderr=log))
        resources.callback(process.terminate)
    wait_for("The packaged receiver did not listen on its direct access port", listening)
    connect()
    exercise()


def capture_results():
    try:
        screenshot("android-final")
        for name, args in (("windows", ("window", "windows")), ("ime", ("input_method",))):
            data = shell("dumpsys", *args).replace(PASSWORD, "<redacted>")
            (EVIDENCE / f"android-{name}.txt").write_text(data)
        ui = ET.tostring(screen(), encoding="unicode").replace(PASSWORD, "<redacted>")
        (EVIDENCE / "android-ui.xml").write_text(ui)
    except (ET.ParseError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"::warning::Could not collect the Android diagnostics: {error}", file=sys.stderr)


def save_receiver_log():
    if RAW_HOST_LOG.exists():
        try:
            HOST_LOG.write_text(RAW_HOST_LOG.read_text(errors="replace").replace(PASSWORD, "<redacted>"))
        except OSError as error:
            print(f"::warning::Could not collect the receiver log: {error}", file=sys.stderr)


def run_test(exercise, setup_keyboard=None):
    with ExitStack() as resources:
        resources.callback(save_receiver_log)
        try:
            run(exercise, setup_keyboard, resources)
        finally:
            capture_results()
