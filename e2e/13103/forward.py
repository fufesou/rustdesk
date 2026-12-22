"""Exercise the packaged GUI and a local RustDesk host on a fresh GitHub runner."""
import base64
import ctypes
from ctypes import wintypes
import hashlib
import io
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
import tomllib

from PIL import ImageGrab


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
        if predicate():
            return
        time.sleep(0.25)
    raise AssertionError(f"Timed out waiting for {label}")


def snapshot(name, bounds=None):
    if WINDOWS_ARM and name != "failure" and privacy_screen_visible():
        raise AssertionError("The first-run privacy screen obscures the RustDesk window")
    if WINDOWS and name in ("prompt", "connected"):
        # Keep the active tab and dialog, excluding the host's connection manager.
        user = ctypes.windll.user32
        width, height = user.GetSystemMetrics(0), user.GetSystemMetrics(1)
        bounds = (0, 15, width // 2 + 165, height // 2 + 165)
    data = io.BytesIO()
    ImageGrab.grab(bbox=bounds).save(data, "PNG")
    subprocess.run(["openssl", "cms", "-encrypt", "-binary", "-aes-256-cbc", "-outform", "DER",
                    "-out", str(RESULT / f"{name}.p7m"), "recipient.pem"], input=data.getvalue(), check=True)


def click(x, y):
    user = ctypes.windll.user32
    if not user.SetCursorPos(x, y):
        raise RuntimeError("Could not move the cursor to the selected control")
    left_down, left_up = 2, 4
    user.mouse_event(left_down, 0, 0, 0, 0)
    user.mouse_event(left_up, 0, 0, 0, 0)


def decline_firewall_prompt():
    # Only click Cancel if both the RustDesk-specific text and button match
    # the Windows 11 runner captures from runs 51098499845 and 51100061296.
    prompt_text = (306, 269, 720, 321)
    cancel = (562, 513, 662, 542)
    expected = "453a54603b2a8ca91ebd8d8c493c19708e0721b58a4c420c45a98b2c2e1b62a7"

    def is_prompt():
        pixels = b"".join(ImageGrab.grab(bbox=box).tobytes() for box in (prompt_text, cancel))
        return hashlib.sha256(pixels).hexdigest() == expected

    wait_for("RustDesk firewall prompt and Cancel button", is_prompt)
    message = ImageGrab.grab(bbox=prompt_text).tobytes()
    click((cancel[0] + cancel[2]) // 2, (cancel[1] + cancel[3]) // 2)
    wait_for("firewall prompt dismissal", lambda: ImageGrab.grab(bbox=prompt_text).tobytes() != message)
    record("Clicked Cancel on the Windows 11 firewall prompt. Loopback needs no exception.")


def privacy_screen_visible():
    # The first-run heading is black on a translucent background.
    heading = ImageGrab.grab(bbox=(533, 98, 926, 165))
    text = bytes(red == 0 for red in heading.tobytes()[::3])
    return hashlib.sha256(text).hexdigest() == "a1547ac026b7f42506d9a258f84f0ba1c6a3fb5b6247253ed7d95241b485f316"


def minimize_privacy_screen():
    time.sleep(2)
    if not privacy_screen_visible():
        record("No first-run privacy screen in front of the test desktop.")
        return
    user = ctypes.windll.user32
    window = user.GetForegroundWindow()
    minimize = 6
    if not window or not user.ShowWindowAsync(window, minimize):
        raise RuntimeError("Could not minimize the first-run privacy screen")
    wait_for("unobscured desktop", lambda: not privacy_screen_visible())
    record("Minimized the first-run screen without selecting any privacy options.")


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
    user.SetForegroundWindow(window)
    if user.GetForegroundWindow() != window:
        raise RuntimeError("The main window is not in the foreground")
    # The Settings action precedes the three 27-dip window controls.
    size = 27 * user.GetDpiForWindow(window) / 96
    click(rect.right - round(3.5 * size), rect.top + round(size / 2))
    time.sleep(2)
    border = 10
    snapshot("settings", (rect.left + border, rect.top + 1, rect.right - border, rect.bottom - border))
    record("Clicked Settings on the existing GUI and captured the active tab for inspection.")


def connect(target, password):
    if peer_path(target).exists():
        raise AssertionError("Target already has a peer profile")
    return launch("--connect", target, "--password", password)


def authenticated(host, gui, *, target, previous):
    wait_for("server login", lambda: count(LOGIN) > previous, host, gui)
    wait_for("new peer profile", lambda: has_peer(target), host, gui)
    record("Host accepted the password and the client saved the new peer's platform.")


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
    if WINDOWS_ARM:
        decline_firewall_prompt()
        minimize_privacy_screen()
    gui = first_window(host, password, case)
    try:
        previous = count(LOGIN)
        forward(host, gui, password)
        if revision == "master" and case != "plain":
            time.sleep(PROMPT_WAIT)
            snapshot("prompt")
            if count(LOGIN) != previous or has_peer(SECOND) or gui.poll() is not None or host.poll() is not None:
                raise AssertionError("Expected a pending login in the original GUI")
            record("No login after forwarding. Inspect the encrypted capture for the password dialog.")
        else:
            authenticated(host, gui, target=SECOND, previous=previous)
            time.sleep(3)
            snapshot("connected")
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
