import base64
import ctypes as ct
from ctypes import wintypes as wt
import hashlib
import os
from pathlib import Path
import secrets
import subprocess
import time


assert os.environ["GITHUB_ACTIONS"] == "true"
APP = Path(os.environ["RUNNER_TEMP"]) / "drop-app" / "rustdesk.exe"
MODE = os.environ["DROP_TARGET"]
DROP_NOT_COMPLETED = 6
LEGACY = MODE in {"1.2.3", "1.4.6"}
HOST = APP if not LEGACY else Path(os.environ["RUNNER_TEMP"]) / "legacy.exe"
CONFIG = Path(os.environ["APPDATA"]) / "RustDesk" / "config"
ROOT = Path(os.environ["RUNNER_TEMP"]) / "rd-drop-fixture"
TARGET = ROOT / "rd-target-explorer"
USER = ct.windll.user32
USER.SetProcessDPIAware()
CALLBACK = ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
USER.WindowFromPoint.argtypes = [wt.POINT]
USER.WindowFromPoint.restype = wt.HWND


def wait_for(label, check, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(0.2)
    raise TimeoutError(label)


def configure(password):
    (CONFIG / "peers").mkdir(parents=True, exist_ok=True)
    options = """[options]
direct-server = 'Y'
custom-rendezvous-server = '127.0.0.1'
enable-lan-discovery = 'N'
approve-mode = 'password'
verification-method = 'use-permanent-password'
enable-file-transfer = 'Y'
enable-keyboard = 'Y'
"""
    local = """[options]
show-scam-warning = 'N'
disable-floating-window = 'Y'
enable-open-new-connections-in-tabs = 'N'
"""
    profile = """enable-file-copy-paste = true
view_style = 'adaptive'
disable_audio = true
[info]
platform = 'Windows'
"""
    default = "[options]\nenable-file-copy-paste = 'Y'\nview_style = 'adaptive'\n"
    if MODE == "no-file-permission":
        options = options.replace("enable-file-transfer = 'Y'", "enable-file-transfer = 'N'")
    if MODE == "no-keyboard":
        options = options.replace("enable-keyboard = 'Y'", "enable-keyboard = 'N'")
    if MODE == "view-only":
        profile = "view_only = true\n" + profile
        default += "view_only = 'Y'\n"
    if MODE == "disabled":
        profile = profile.replace("enable-file-copy-paste = true", "enable-file-copy-paste = false")
        default = default.replace("enable-file-copy-paste = 'Y'", "enable-file-copy-paste = 'N'")
    files = {"RustDesk.toml": f"password = '{password}'\n", "RustDesk2.toml": options,
             "RustDesk_local.toml": local, "RustDesk_default.toml": default}
    for name, content in files.items():
        (CONFIG / name).write_text(content, encoding="utf-8")
    port_name = base64.b64encode(b"127.0.0.1:21118").decode()
    for name in ["127.0.0.1", "base64_" + port_name]:
        (CONFIG / "peers" / (name + ".toml")).write_text(profile, encoding="utf-8")


def text(hwnd, title=False):
    buf = ct.create_unicode_buffer(512)
    getter = USER.GetWindowTextW if title else USER.GetClassNameW
    getter(hwnd, buf, len(buf))
    return buf.value


def bounds(hwnd):
    rect = wt.RECT()
    assert USER.GetWindowRect(hwnd, ct.byref(rect))
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


def windows():
    matches = []

    @CALLBACK
    def collect(hwnd, _):
        if USER.IsWindowVisible(hwnd):
            matches.append(hwnd)
        return True

    USER.EnumWindows(collect, 0)
    return matches


def remote():
    candidates = [hwnd for hwnd in windows()
                  if text(hwnd) in ("RustdeskMultiWindow", "FLUTTER_RUNNER_WIN32_WINDOW")
                  and bounds(hwnd)[2] > 400]
    for hwnd in candidates:
        if "127.0.0.1" in text(hwnd, True):
            return hwnd
    return next((w for w in candidates if text(w) == "RustdeskMultiWindow"), None)


def logs():
    folder = CONFIG.parent / "log"
    return "\n".join(f.read_text(encoding="utf-8", errors="replace")
                     for f in folder.rglob("*.log"))


def report_pointer(label):
    point = wt.POINT()
    assert USER.GetCursorPos(ct.byref(point))
    print(label, point.x, point.y, text(USER.WindowFromPoint(point)))


def diagnostics():
    data = logs()
    report_pointer("Last pointer position")
    for marker in ("handle_peer_info :", "Received first video frame", "has_file_drop", "Permission denied",
                   "Clipboard is enabled from client peer: type 1", "Clipboard is enabled",
                   "Change permission File", "Change permission Keyboard", "conn_id: ",
                   "Login error", "Wrong Password", "file drop", "IPC failed",
                   "Connection refused", "start --server", "Peer exits", "Timeout"):
        print(marker, data.lower().count(marker.lower()))
    for hwnd in windows():
        if text(hwnd) in ("RustdeskMultiWindow", "FLUTTER_RUNNER_WIN32_WINDOW", "CabinetWClass"):
            print("Window", text(hwnd), bounds(hwnd), "loopback title", "127.0.0.1" in text(hwnd, True))


def layout(view):
    width, height = USER.GetSystemMetrics(0), USER.GetSystemMetrics(1)
    layout = [(view, width // 2)]
    if MODE == "desktop":
        print("Manager before positioning", "conn_id: " in logs())
        for window in windows():
            if text(window) == "ConsoleWindowClass":
                USER.ShowWindow(window, 6)
    else:
        subprocess.Popen(["explorer.exe", "/n," + str(TARGET)])
        explorer = wait_for("Explorer", lambda: next((w for w in windows()
                            if text(w) == "CabinetWClass" and TARGET.name in text(w, True)), None))
        layout.insert(0, (explorer, 0))
    for hwnd, x in layout:
        USER.ShowWindow(hwnd, 9)
        assert USER.SetWindowPos(hwnd, 0, x, 0, width // 2, height - 50, 0x40)
    time.sleep(2)
    x, y, w, h = bounds(view)
    print("Screen", width, height, "Viewer", text(view), (x, y, w, h))
    if MODE == "file-manager":
        return x + w // 2, y + h // 2
    if MODE == "edge":
        # Put the upper left corner of the captured display in a folder view.
        top = y + (h + 20 - (w - 16) * height // width) // 2
        assert USER.SetWindowPos(explorer, 0, -220, -220, width // 2, height, 0x14)
        return x + 8, top - 1
    print("Manager before drag", "conn_id: " in logs())
    return x + w * 35 // 100, y + h * (45 if os.environ["DROP_POSITION"] == "upper" else 55) // 100


def replace_after_wait():
    wait_for("Explorer Copy File dialog", lambda: any(
        text(w) == "#32770" and text(w, True) == "Copy File" for w in windows()))
    script = """
    $ErrorActionPreference = 'Stop'
    Add-Type -AssemblyName UIAutomationClient
    $desktop = [System.Windows.Automation.AutomationElement]::RootElement
    $all = [System.Windows.Automation.Condition]::TrueCondition
    $children = [System.Windows.Automation.TreeScope]::Children
    $descendants = [System.Windows.Automation.TreeScope]::Descendants
    $dialogs = $desktop.FindAll($children, $all) | Where-Object {
        $_.Current.Name -eq 'Copy File' -and
        (Get-Process -Id $_.Current.ProcessId).ProcessName -eq 'explorer'
    }
    foreach ($dialog in $dialogs) {
        Write-Host "Explorer dialog" $dialog.Current.Name
        $buttons = $dialog.FindAll($descendants, $all) | Where-Object {
            $_.Current.ControlType -eq [System.Windows.Automation.ControlType]::Button
        }
        $button = $buttons | Where-Object {
            $_.Current.Name -eq 'Copy and Replace'
        } | Select-Object -First 1
        if ($button) { break }
    }
    if (!$button) { throw 'Replace button missing' }
    Start-Sleep -Seconds 33
    Write-Host "Accepting Explorer conflict after 33 seconds"
    $button.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
    """
    subprocess.run(["powershell", "-NoProfile", "-Command", script], timeout=50, check=True)


def copied(destination, data):
    if not destination.exists() or destination.stat().st_size != len(data):
        return False
    if destination.read_bytes() == data:
        return True
    print("Explorer destination has full length but the bytes still differ")
    return False


def run_drag(view):
    source = ROOT / "source" / "résumé 测试.bin"
    source.parent.mkdir()
    data = bytes(range(251)) * 5003
    source.write_bytes(data)
    folder = Path.home() / "Desktop" if MODE == "desktop" else TARGET
    offered = source
    if MODE == "directory":
        offered = source.parent
        for index in range(256):
            (offered / f"empty-{index}.txt").touch()
        folder = folder / offered.name
    destination = folder / source.name
    assert not destination.exists()
    if MODE == "conflict":
        destination.write_bytes(b"existing")
    point = layout(view)
    before = USER.GetClipboardSequenceNumber()
    reject = MODE not in ("current", "desktop", "directory", "edge", "conflict")
    driver = ["drag.exe", str(offered), *map(str, point), "reject" if reject else "copy"]
    subprocess.run([*driver, str(view)], timeout=12, check=True)
    report_pointer("Pointer after controller drop")
    if reject:
        if MODE == "disabled":
            # A cancelled drag over the wrong viewer must not count as a rejection.
            cancelled = subprocess.run([*driver, "0"], timeout=12)
            assert cancelled.returncode == DROP_NOT_COMPLETED, "Missed viewer accepted as a valid drop"
        time.sleep(5)
        if MODE == "file-manager":
            assert not any("New job" in line and source.name in line for line in logs().splitlines()), \
                "File manager requested a download using the local source path"
        assert not list(TARGET.iterdir()), "Unexpected copy to a restricted target"
        assert source.read_bytes() == data
        assert before == USER.GetClipboardSequenceNumber()
        assert USER.IsWindow(view)
        print("Rejected drop with no new files or clipboard change, viewer still open", MODE)
        return
    if MODE == "conflict":
        replace_after_wait()
    wait_for("Explorer did not write the expected file contents", lambda: copied(destination, data))
    assert source.read_bytes() == data
    if MODE == "directory":
        wait_for("Directory incomplete", lambda: len(list(folder.iterdir())) == 257)
        assert sorted(p.name for p in offered.iterdir()) == sorted(p.name for p in folder.iterdir())
    assert before == USER.GetClipboardSequenceNumber()
    print("Flutter loopback verified", len(data), "bytes, SHA-256", hashlib.sha256(data).hexdigest())
    print("Local file preserved and system clipboard unchanged")


def start(binary, *args):
    return subprocess.Popen([binary, *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main():
    TARGET.mkdir(parents=True)
    password = secrets.token_hex(12)
    configure(password)
    server = start(HOST, "--server")
    time.sleep(10 if LEGACY else 4)
    assert LEGACY or server.poll() is None, "Server quit before login"
    action = "--file-transfer" if MODE == "file-manager" else "--connect"
    client = start(APP, action, "127.0.0.1:21118", "--password", password)
    try:
        wait_for("Login did not finish", lambda: "handle_peer_info :" in logs(), timeout=50)
        data = logs()
        assert ("has_file_drop" in data) == (not LEGACY and MODE != "file-manager"), \
            "Unexpected peer capability"
        if LEGACY:
            assert any(MODE in line for line in data.splitlines() if "handle_peer_info :" in line)
        print("Loopback session authenticated", MODE)
        view = wait_for("Remote viewer", remote)
        if os.environ["DROP_POSITION"] == "manager": wait_for("Manager login", lambda: "conn_id: " in logs())
        if MODE != "file-manager":
            wait_for("Viewer did not receive video", lambda: "Received first video frame" in logs())
            print("First video frame received before dragging", MODE)
        run_drag(view)
    except Exception:
        subprocess.run(["pwsh", "-File", "e2e/inbound-drop/snapshot.ps1"], check=True)
        raise
    finally:
        diagnostics()
        for process in [client, server]:
            if process.poll() is None:
                process.terminate()


if __name__ == "__main__":
    main()
