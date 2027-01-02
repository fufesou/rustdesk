"""Exercise the two Windows Flutter processes and their separate Explorer clipboards."""
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parents[2]
SYNC = ROOT / "exchange"
ROLE = sys.argv[1]
assert ROLE in ("viewer", "target")
assert (SYNC / "github-actions").read_text().strip() == "true"
os.environ.update(GITHUB_ACTIONS="true", RUNNER_TEMP=str(ROOT), DROP_TARGET="current")
sys.path.insert(0, str(ROOT / "e2e" / "windows-paste"))
import paste as p

s = p.s
user = p.user
HOME = Path.home() / "rd-session-files"
FIRST, DROPPED, LAST = "before.bin", "drag.bin", "after.bin"
GA_ROOT = 2
SW_MINIMIZE = 6
MAPVK_VK_TO_VSC = 0
KEY_PRESSED = 0x8000
user.GetClipboardSequenceNumber.restype = p.wt.DWORD


def signal(event):
    (SYNC / event).touch(exist_ok=False)


def wait(event):
    def ready():
        assert not (SYNC / "failed").exists(), "Other desktop stopped"
        return (SYNC / event).exists()
    s.wait_for(event, ready, timeout=65)


def independent_clipboards():
    if ROLE == "viewer":
        p.copy_in_explorer(HOME / "preflight" / "isolated.bin")
        signal("local-selection")
        wait("no-redirection")
        assert user.IsClipboardFormatAvailable(p.CF_HDROP)
        s.wait_for("Open preflight selection", lambda: user.OpenClipboard(None))
        try:
            assert user.EmptyClipboard()
        finally:
            assert user.CloseClipboard()
        signal("selection-cleared")
    else:
        wait("local-selection")
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            assert not user.IsClipboardFormatAvailable(p.CF_HDROP), "Unexpected file redirection"
            time.sleep(0.1)
        signal("no-redirection")
        wait("selection-cleared")
        print("No file selection reached the other session before RustDesk started")


def target_paste(name, stage, previous):
    if stage != "retained":
        wait("copied-" + stage)
        s.wait_for("Incoming virtual file", lambda: p.remote_offer(previous))
    folder = HOME / ("destination-" + stage)
    folder.mkdir()
    window = p.explorer(folder)
    assert p.remote_offer(None), "Expected virtual file formats without CF_HDROP"
    assert p.clipboard_owner().samefile(s.APP), "Receiving clipboard is not owned by RustDesk"
    assert p.folder_point(window)
    print("Verified RustDesk file object and no CF_HDROP for", stage)
    signal("paste-" + stage)
    s.wait_for("Remote Ctrl in Explorer", lambda: user.GetAsyncKeyState(p.VK_CONTROL) & KEY_PRESSED, timeout=12)
    assert p.folder_point(window), "Explorer lost focus before paste"
    signal("ctrl-" + stage)
    p.verify_bytes(folder / name)
    assert {f.name for f in folder.iterdir()} == {name}
    print("Ctrl+V delivered", stage)
    return folder


def target():
    previous = user.GetClipboardSequenceNumber()
    secret = secrets.token_hex(16)
    s.configure(secret)
    (SYNC / "session").write_text(secret)
    host = s.start(s.APP, "--server")
    try:
        time.sleep(4)
        assert host.poll() is None
        signal("host-ready")
        folder = target_paste(FIRST, "first", previous)
        before = user.GetClipboardSequenceNumber()
        signal("drop-ready")
        p.verify_bytes(folder / DROPPED)
        assert before == user.GetClipboardSequenceNumber()
        assert {f.name for f in folder.iterdir()} == {FIRST, DROPPED}
        print("Drop reached the intended Explorer window, target clipboard unchanged")
        signal("drop-verified")
        target_paste(FIRST, "retained", None)
        previous = user.GetClipboardSequenceNumber()
        signal("new-selection")
        target_paste(LAST, "last", previous)
        assert host.poll() is None
        signal("received")
        wait("viewer-complete")
    finally:
        if host.poll() is None:
            host.terminate()


def canvas(view):
    user.ShowWindow(view, p.SW_MAXIMIZE)
    user.SetForegroundWindow(view)

    def ready():
        x, y, w, h = s.bounds(view)
        point = p.wt.POINT(x + w // 2, y + h * 3 // 5)
        child = user.WindowFromPoint(point)
        if (user.GetForegroundWindow() == view and user.GetAncestor(child, GA_ROOT) == view
                and s.text(child) == "FLUTTERVIEW"):
            return point
    return s.wait_for("Visible Flutter desktop", ready)


def send_key(key, flags=0):
    # RustDesk's Windows map mode transmits the physical scan code.
    scan = user.MapVirtualKeyW(key, MAPVK_VK_TO_VSC)
    assert scan
    user.keybd_event(key, scan, flags, 0)


def viewer_paste(view, stage):
    wait("paste-" + stage)
    point = canvas(view)
    assert user.SetCursorPos(point.x, point.y)
    user.mouse_event(p.LEFT_DOWN, 0, 0, 0, 0)
    user.mouse_event(p.LEFT_UP, 0, 0, 0, 0)
    assert user.GetForegroundWindow() == view
    send_key(p.VK_CONTROL)
    try:
        wait("ctrl-" + stage)
        send_key(ord("V"))
        send_key(ord("V"), p.KEYUP)
    finally:
        send_key(p.VK_CONTROL, p.KEYUP)
    print("Sent Ctrl+V through Flutter", stage)


def viewer_copy(name, stage):
    p.copy_in_explorer(HOME / ("source-" + stage) / name)
    user.ShowWindow(user.GetForegroundWindow(), SW_MINIMIZE)
    signal("copied-" + stage)


def viewer_drop(view):
    wait("drop-ready")
    point = canvas(view)
    path = HOME / DROPPED
    path.write_bytes(p.sample(DROPPED))
    assert user.IsClipboardFormatAvailable(p.CF_HDROP)
    before = user.GetClipboardSequenceNumber()
    subprocess.run([ROOT / "drag.exe", path, str(point.x), str(point.y), "copy", str(view)],
                   timeout=15, check=True)
    wait("drop-verified")
    assert user.GetClipboardSequenceNumber() == before and user.IsClipboardFormatAvailable(p.CF_HDROP)
    assert path.read_bytes() == p.sample(DROPPED)
    print("Viewer clipboard and local drop source unchanged")


def viewer():
    wait("host-ready")
    secret = (SYNC / "session").read_text()
    s.configure(secret)
    app = s.start(s.APP, "--connect", "127.0.0.1:21118", "--password", secret)
    try:
        view = s.wait_for("Remote viewer", s.remote, timeout=45)
        s.wait_for("First video frame", lambda: "Received first video frame" in s.logs())
        assert "has_file_drop" in s.logs() and "has_file_clipboard" in s.logs()
        print("Flutter direct login and live video confirmed")
        viewer_copy(FIRST, "first")
        viewer_paste(view, "first")
        viewer_drop(view)
        viewer_paste(view, "retained")
        wait("new-selection")
        viewer_copy(LAST, "last")
        viewer_paste(view, "last")
        wait("received")
        assert user.IsWindow(view) and s.logs().count("handle_peer_info :") == 1
        for stage, name in (("first", FIRST), ("last", LAST)):
            assert (HOME / ("source-" + stage) / name).read_bytes() == p.sample(name)
        print("PASS two Explorer selections, three pastes and one drop in one Flutter login")
        signal("viewer-complete")
    finally:
        if app.poll() is None:
            app.terminate()


if __name__ == "__main__":
    with (SYNC / (ROLE + ".log")).open("w", buffering=1, encoding="utf8") as log:
        sys.stdout = sys.stderr = log
        try:
            print("Starting", ROLE, "screen", user.GetSystemMetrics(0), user.GetSystemMetrics(1))
            HOME.mkdir()
            independent_clipboards()
            (viewer if ROLE == "viewer" else target)()
            signal(ROLE + "-passed")
        except Exception as error:
            (SYNC / "failed").touch()
            print("Stopped", type(error).__name__, [(f.name, f.lineno) for f in traceback.extract_tb(error.__traceback__)])
            if isinstance(error, (TimeoutError, AssertionError)):
                print(str(error))
            if getattr(error, "winerror", None):
                print("Windows error", error.winerror)
            print("Foreground class", s.text(user.GetForegroundWindow()))
            for marker in ("[grab] Run", "handling cliprdr msg", "file_transfer_enabled: true"):
                print(marker, s.logs().count(marker))
            s.diagnostics()
            raise SystemExit(1)
