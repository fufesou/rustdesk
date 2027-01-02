"""Check native Explorer clipboard transfers and a Flutter drop on a disposable runner."""
import ctypes as ct
from ctypes import wintypes as wt
import hashlib
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "inbound-drop"))
import session as s

user = s.USER
kernel = ct.windll.kernel32
CF_HDROP = 15
VK_CONTROL = 0x11
KEYUP = 2
SW_MAXIMIZE = 3
GA_PARENT = 1
LEFT_DOWN, LEFT_UP = 2, 4
QUERY_IMAGE = 0x1000
user.GetClipboardOwner.restype = wt.HWND
user.GetForegroundWindow.restype = wt.HWND
user.GetAncestor.argtypes = [wt.HWND, wt.UINT]
user.GetAncestor.restype = wt.HWND
kernel.OpenProcess.restype = wt.HANDLE
kernel.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ct.POINTER(wt.DWORD)]
kernel.CloseHandle.argtypes = [wt.HANDLE]
FORMATS = [user.RegisterClipboardFormatW(name) for name in ("FileGroupDescriptorW", "FileContents")]
assert all(FORMATS)


def sample(name):
    # Distinct contents avoid accepting an earlier selection or the dropped file.
    return hashlib.shake_256(name.encode()).digest(2 * 1024 * 1024 + len(name))


def shortcut(key):
    for code, flags in ((VK_CONTROL, 0), (ord(key), 0), (ord(key), KEYUP), (VK_CONTROL, KEYUP)):
        user.keybd_event(code, 0, flags, 0)


def folder_point(handle):
    if user.GetForegroundWindow() != handle or not user.IsZoomed(handle):
        return None
    x, y, w, h = s.bounds(handle)
    point = wt.POINT(x + w // 2, y + h * 2 // 3)
    child = user.WindowFromPoint(point)
    in_view = False
    while child and child != handle:
        in_view |= s.text(child) == "SHELLDLL_DefView"
        child = user.GetAncestor(child, GA_PARENT)
    return point if in_view and child == handle else None


def explorer(folder):
    def find_window():
        return next((w for w in s.windows()
                     if s.text(w) == "CabinetWClass" and folder.name in s.text(w, True)), None)

    if not find_window():
        subprocess.Popen(["explorer.exe", "/n," + str(folder)])
    handle = s.wait_for("Explorer window", find_window)
    user.ShowWindow(handle, SW_MAXIMIZE)
    user.SetForegroundWindow(handle)
    point = s.wait_for("Visible Explorer folder view", lambda: folder_point(handle))
    assert user.SetCursorPos(point.x, point.y)
    user.mouse_event(LEFT_DOWN, 0, 0, 0, 0)
    user.mouse_event(LEFT_UP, 0, 0, 0, 0)
    assert folder_point(handle), "Explorer lost the folder view"
    return handle


def clipboard_owner():
    pid = wt.DWORD()
    assert user.GetWindowThreadProcessId(user.GetClipboardOwner(), ct.byref(pid))
    process = kernel.OpenProcess(QUERY_IMAGE, False, pid)
    assert process, "Cannot verify clipboard owner"
    try:
        image = ct.create_unicode_buffer(1024)
        size = wt.DWORD(len(image))
        assert kernel.QueryFullProcessImageNameW(process, 0, image, ct.byref(size))
        return Path(image.value)
    finally:
        kernel.CloseHandle(process)


def copy_in_explorer(source):
    source.parent.mkdir(parents=True)
    source.write_bytes(sample(source.name))
    explorer(source.parent)
    before = user.GetClipboardSequenceNumber()
    shortcut("A")
    shortcut("C")
    s.wait_for("Explorer Ctrl+C", lambda: user.GetClipboardSequenceNumber() != before
               and user.IsClipboardFormatAvailable(CF_HDROP))
    assert clipboard_owner().name.lower() == "explorer.exe"
    print("Explorer Ctrl+C offered CF_HDROP", source.name, flush=True)


def remote_offer(previous):
    return (previous != user.GetClipboardSequenceNumber()
            and all(user.IsClipboardFormatAvailable(fmt) for fmt in FORMATS)
            and not user.IsClipboardFormatAvailable(CF_HDROP))


def verify_bytes(path):
    expected = sample(path.name)
    s.wait_for("Expected bytes for " + path.name, lambda: s.copied(path, expected))
    print("Verified", path.name, len(expected), "bytes, SHA-256", hashlib.sha256(expected).hexdigest(),
          flush=True)


def paste_in_explorer(path):
    assert not path.exists()
    folder = explorer(path.parent)
    assert remote_offer(None), "Expected virtual file formats, not local paths"
    assert clipboard_owner().samefile(s.APP), "RustDesk must own the receiving clipboard"
    print("RustDesk OLE file offer, no CF_HDROP. Pressing Explorer Ctrl+V", flush=True)
    assert folder_point(folder)
    shortcut("V")
    verify_bytes(path)


def capture_selection(source):
    copy_in_explorer(source)
    s.wait_for("Open Explorer selection", lambda: user.OpenClipboard(None))
    try:
        user.GetClipboardData.restype = wt.HANDLE
        kernel.GlobalLock.restype = ct.c_void_p
        kernel.GlobalLock.argtypes = kernel.GlobalUnlock.argtypes = [wt.HANDLE]
        kernel.GlobalSize.argtypes = [wt.HANDLE]
        data = user.GetClipboardData(CF_HDROP)
        size = kernel.GlobalSize(data)
        assert 20 <= size < 4096
        pointer = kernel.GlobalLock(data)
        assert pointer
        try:
            selection = ct.string_at(pointer, size)
        finally:
            kernel.GlobalUnlock(data)
        assert str(source).encode("utf-16-le") in selection
        (s.ROOT / "selection.bin").write_bytes(selection)
    finally:
        assert user.CloseClipboard()


def command(peer, action):
    assert peer.poll() is None
    peer.stdin.write((action + "\n").encode())
    peer.stdin.flush()


def active(peer):
    assert peer.poll() is None, "Clipboard controller exited early"
    return True


def check_paste(peer, name):
    source = s.ROOT / ("source-" + name) / name
    capture_selection(source)
    before = user.GetClipboardSequenceNumber()
    command(peer, "copy")
    s.wait_for("RustDesk file clipboard", lambda: active(peer) and remote_offer(before))
    paste_in_explorer(s.TARGET / name)
    assert source.read_bytes() == sample(name)


def trial(peer):
    s.wait_for("Authenticated clipboard connection", lambda: active(peer) and (s.ROOT / "ready").is_file())
    check_paste(peer, "before.bin")
    before = user.GetClipboardSequenceNumber()
    command(peer, "drop")
    s.wait_for("RustDesk drop response", lambda: active(peer) and (s.ROOT / "done").is_file())
    verify_bytes(s.TARGET / "drag.bin")
    assert user.GetClipboardSequenceNumber() == before, "Drop replaced the OLE clipboard"
    print("Original OLE clipboard preserved through the drop", flush=True)
    second = s.ROOT / "rd-repeat-paste"
    second.mkdir()
    paste_in_explorer(second / "before.bin")
    check_paste(peer, "after.bin")
    assert {p.name for p in s.TARGET.iterdir()} == {"before.bin", "drag.bin", "after.bin"}
    command(peer, "end")
    assert peer.wait(timeout=10) == 0


def main():
    s.TARGET.mkdir(parents=True)
    (s.ROOT / "drag.bin").write_bytes(sample("drag.bin"))
    password = secrets.token_hex(16)
    s.configure(password)
    width, height = user.GetSystemMetrics(0), user.GetSystemMetrics(1)
    sizes = sum(len(sample(name)) for name in ("before.bin", "before.bin", "after.bin"))
    env = dict(os.environ, DROP_PASSWORD=password, MIN_PASTE_BYTES=str(sizes),
               DROP_X=str(width // 2), DROP_Y=str(height * 2 // 3))
    server = s.start(s.APP, "--server")
    try:
        time.sleep(4)
        assert server.poll() is None
        with subprocess.Popen([sys.argv[1]], env=env, stdin=subprocess.PIPE,
                              creationflags=subprocess.CREATE_NO_WINDOW) as peer:
            try:
                trial(peer)
                print("PASS clipboard, drop, paste retained offer, fresh clipboard")
            finally:
                if peer.poll() is None:
                    peer.terminate()
    finally:
        if server.poll() is None:
            server.terminate()


if __name__ == "__main__":
    main()
