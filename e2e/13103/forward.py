"""Exercise the packaged GUI and a local RustDesk host on a fresh GitHub runner."""
import base64
import ctypes
from ctypes import wintypes
import io
import os
from pathlib import Path
import secrets
import struct
import subprocess
import sys
import time
import tomllib

from PIL import Image, ImageGrab


WINDOWS = sys.platform == "win32"
WINDOWS_ARM = WINDOWS and os.environ["RUNNER_ARCH"] == "ARM64"
MAC = sys.platform == "darwin"
BUNDLE = Path.cwd() / "RustDesk.app"
TEMP = Path(os.environ["RUNNER_TEMP"])
RESULT = Path("result")
COLD = "127.0.0.1"
SECOND = "127.0.0.1:21118" if MAC else "127.0.0.2:21118"
WAIT = 45
PROMPT_WAIT = 10
# Only the session tabs and viewport, excluding the runner's host details.
MAC_SESSION_BOUNDS = (320, 78, 1170, 560)
FRAME = "Received first video frame"
LOGIN = "peer info supported_encoding: "
ACCEPT = "direct access from "


def locations():
    home = Path.home()
    if WINDOWS:
        root = Path(os.environ["APPDATA"]) / "RustDesk"
        return BUNDLE / "rustdesk.exe", root / "config", root / "log"
    if MAC:
        return (BUNDLE / "Contents/MacOS/RustDesk", home / "Library/Preferences/com.carriez.RustDesk",
                home / "Library/Logs/RustDesk")
    return BUNDLE / "rustdesk", home / ".config/rustdesk", home / ".local/share/logs/RustDesk"


APP, CONFIG, LOG = locations()


def record(item):
    print(item, flush=True)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as out:
        print(f"- {item}", file=out)


def prepare(password):
    if os.environ.get("GITHUB_REPOSITORY") != "fufesou/rustdesk" or os.environ.get("GITHUB_ACTIONS") != "true":
        raise RuntimeError("Run only on a disposable fork runner")
    if not APP.is_file() or LOG.exists():
        raise RuntimeError("Expected a packaged binary and a fresh runner")
    CONFIG.mkdir(parents=True)
    RESULT.mkdir()
    (CONFIG / "RustDesk.toml").write_text(f"password = '{password}'\n", encoding="utf-8")
    (CONFIG / "RustDesk2.toml").write_text(
        "[options]\ndirect-server = 'Y'\ncustom-rendezvous-server = '127.0.0.1'\n"
        "enable-lan-discovery = 'N'\napprove-mode = 'password'\nverification-method = 'use-permanent-password'\n"
        "enable-clipboard = 'N'\nallow-auto-update = 'N'\n", encoding="utf-8")
    (CONFIG / "RustDesk_local.toml").write_text(
        "[options]\nshow-scam-warning = 'N'\ndisable-floating-window = 'Y'\n", encoding="utf-8")


def launch(*args):
    with (TEMP / "test-process.log").open("ab") as log:
        return subprocess.Popen([APP, *args], stdout=log, stderr=log)


def count(marker):
    root = LOG if marker == FRAME else LOG / "server"
    return sum(path.read_text(errors="replace").count(marker) for path in root.rglob("*.log"))


def peer_path(target):
    name = "base64_" + base64.b64encode(target.encode()).decode() if ":" in target else target
    return CONFIG / "peers" / (name + ".toml")


def has_peer(target):
    path = peer_path(target)
    if not path.exists():
        return False
    return bool(tomllib.loads(path.read_text(encoding="utf-8")).get("info", {}).get("platform"))


def wait_for(label, predicate, *running):
    deadline = time.monotonic() + WAIT
    while time.monotonic() < deadline:
        for app in running:
            if app.poll() is not None:
                raise AssertionError(f"{label} process exited with code {app.returncode}")
        if result := predicate():
            return result
        time.sleep(0.25)
    raise AssertionError(f"Timed out waiting for {label}")


def session_window(gui):
    user = ctypes.windll.user32
    matches = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def inspect(window, _):
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(window, ctypes.byref(pid))
        if pid.value == gui.pid and user.IsWindowVisible(window):
            title = ctypes.create_unicode_buffer(256)
            user.GetWindowTextW(window, title, len(title))
            if SECOND in title.value:
                matches.append(window)
        return True

    if not user.EnumWindows(inspect, 0) or len(matches) != 1:
        raise AssertionError(f"Expected one active second session window, got {len(matches)}")
    return matches[0]


def capture_window(window):
    # The Windows 11 runner has a first-run overlay. Request the app's own
    # window contents without changing the desktop or its privacy settings.
    user, gdi = ctypes.windll.user32, ctypes.windll.gdi32
    rect = wintypes.RECT()
    if not user.GetWindowRect(window, ctypes.byref(rect)):
        raise RuntimeError("Could not size the RustDesk window")
    width, height = rect.right - rect.left, rect.bottom - rect.top
    header = struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
    pixels = ctypes.c_void_p()
    dc = gdi.CreateCompatibleDC(0)
    bitmap = gdi.CreateDIBSection(dc, header, 0, ctypes.byref(pixels), None, 0)
    if not dc or not bitmap or not pixels.value:
        raise RuntimeError("Could not allocate the window capture")
    original = gdi.SelectObject(dc, bitmap)
    try:
        render_full = 2
        if not user.PrintWindow(window, dc, render_full) or not gdi.GdiFlush():
            raise RuntimeError("RustDesk window capture failed")
        data = ctypes.string_at(pixels, width * height * 4)
        image = Image.frombytes("RGB", (width, height), data, "raw", "BGRX")
        # The first print can be a black surface with a single border color.
        return image if image.getcolors(maxcolors=2) is None else None
    finally:
        gdi.SelectObject(dc, original)
        gdi.DeleteObject(bitmap)
        gdi.DeleteDC(dc)


def snapshot(name, gui=None, bounds=None):
    if WINDOWS_ARM and gui:
        window = settings_window(gui) if name == "settings" else session_window(gui)
        screen = wait_for(f"rendered {name} window", lambda: capture_window(window), gui)
    else:
        if WINDOWS and name in ("prompt", "connected"):
            # Exclude the host's connection manager.
            user = ctypes.windll.user32
            width, height = user.GetSystemMetrics(0), user.GetSystemMetrics(1)
            bounds = (0, 15, width // 2 + 165, height // 2 + 165)
        elif MAC and name == "connected":
            bounds = MAC_SESSION_BOUNDS
        screen = ImageGrab.grab(bbox=bounds)
    if all(low == high for low, high in screen.getextrema()):
        raise AssertionError(f"Blank capture of {name}")
    data = io.BytesIO()
    screen.save(data, "PNG")
    subprocess.run(["openssl", "cms", "-encrypt", "-binary", "-aes-256-cbc", "-outform", "DER",
                    "-out", str(RESULT / f"{name}.p7m"), "recipient.pem"], input=data.getvalue(), check=True)


def click_settings(window, rect):
    user = ctypes.windll.user32
    size = 27 * user.GetDpiForWindow(window) / 96
    offset, top = round(3.5 * size), round(size / 2)
    if WINDOWS_ARM:
        child = user.FindWindowExW(window, None, None, None)
        client = wintypes.RECT()
        if not child or not user.GetClientRect(child, ctypes.byref(client)):
            raise RuntimeError("Could not locate the Flutter view")
        move, down, up = 0x200, 0x201, 0x202
        point = (top << 16) | (client.right - offset)
        for message in (move, down, up):
            if not user.PostMessageW(child, message, int(message == down), point):
                raise RuntimeError("Could not click the Flutter Settings action")
        return
    user.SetForegroundWindow(window)
    if user.GetForegroundWindow() != window or not user.SetCursorPos(rect.right - offset, rect.top + top):
        raise RuntimeError("Could not target the Settings action")
    left_down, left_up = 2, 4
    user.mouse_event(left_down, 0, 0, 0, 0)
    user.mouse_event(left_up, 0, 0, 0, 0)


def settings_window(gui):
    user = ctypes.windll.user32
    window = user.FindWindowW("FLUTTER_RUNNER_WIN32_WINDOW", "RustDesk")
    pid = wintypes.DWORD()
    user.GetWindowThreadProcessId(window, ctypes.byref(pid))
    if pid.value == gui.pid and user.IsWindowVisible(window):
        return window


def open_settings(gui):
    user = ctypes.windll.user32
    wait_for("main window", lambda: settings_window(gui), gui)
    time.sleep(2)
    window = settings_window(gui)
    rect = wintypes.RECT()
    if not window or not user.GetWindowRect(window, ctypes.byref(rect)):
        raise RuntimeError("Could not locate the main window")
    click_settings(window, rect)
    time.sleep(2)
    border = 10
    snapshot("settings", gui, (rect.left + border, rect.top + 1, rect.right - border, rect.bottom - border))
    record("Clicked Settings on the existing GUI and captured the active tab for inspection.")


def connect(target, password):
    if peer_path(target).exists():
        raise AssertionError("Target already has a peer profile")
    return launch("--connect", target, "--password", password)


def authenticated(host, gui, *, target, previous):
    wait_for("server login", lambda: count(LOGIN) > previous, host, gui)
    wait_for("new peer profile", lambda: has_peer(target), host, gui)
    record("Host accepted the password and the client saved the new peer's platform.")
    wait_for("first video frame", lambda: count(FRAME) > previous, host, gui)


def first_window(host, password, case):
    if case == "settings":
        gui = launch()
        open_settings(gui)
        return gui
    gui = connect(COLD, password)
    authenticated(host, gui, target=COLD, previous=0)
    record("Cold launch with the same password succeeded.")
    return gui


def forward(host, gui, password):
    accepted = count(ACCEPT)
    forwarder = connect(SECOND, password)
    wait_for("forwarding process to exit", lambda: forwarder.poll() is not None, host, gui)
    if forwarder.returncode != 0:
        raise AssertionError(f"Forwarder returned {forwarder.returncode}")
    wait_for("new direct connection", lambda: count(ACCEPT) > accepted, host, gui)
    record("The second launcher exited successfully, the first GUI stayed open and the host saw a new connection.")


def run(host, password, *, revision, case):
    wait_for("direct listener", lambda: count("Direct server listening on:") > 0, host)
    gui = first_window(host, password, case)
    try:
        previous = count(LOGIN)
        forward(host, gui, password)
        if revision == "master" and case != "plain":
            time.sleep(PROMPT_WAIT)
            snapshot("prompt", gui)
            if count(LOGIN) != previous or has_peer(SECOND) or gui.poll() is not None or host.poll() is not None:
                raise AssertionError("Expected a pending login in the original GUI")
            record("No login after forwarding. Inspect the encrypted capture for the password dialog.")
        else:
            authenticated(host, gui, target=SECOND, previous=previous)
            time.sleep(3)
            snapshot("connected", gui)
            record(f"First video frame events across both windows = {count(FRAME)}.")
    finally:
        gui.terminate()


def main(revision, case):
    prefix = "Plain" if case == "plain" else "#a+b&%20 §"
    password = prefix + secrets.token_hex(10)
    prepare(password)
    if WINDOWS:
        ctypes.windll.user32.SetProcessDPIAware()
    host = launch("--server")
    try:
        run(host, password, revision=revision, case=case)
    except Exception:
        record(f"Diagnostics include {count(ACCEPT)} direct connections, {count(LOGIN)} host logins and {count(FRAME)} first frames.")
        snapshot("failure")
        raise
    finally:
        host.terminate()


if __name__ == "__main__":
    main(*sys.argv[1:])
