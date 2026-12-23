"""Confirm the synthetic path lies on the runner's test window before sending input."""
import ctypes as c
from ctypes import wintypes as w
import time

GA_ROOT = 2
TOPMOST = -1
NO_SIZE, NO_MOVE = 1, 2
CLASS_LENGTH = 128
STARTUP = 3


def api():
    user = c.WinDLL("user32", use_last_error=True)
    user.WindowFromPoint.argtypes = (w.POINT,)
    user.WindowFromPoint.restype = user.GetAncestor.restype = w.HWND
    return user


def root_at(user, point):
    hit = user.WindowFromPoint(w.POINT(*point))
    return user.GetAncestor(w.HWND(hit), GA_ROOT) if hit else None


def owner(user, handle):
    pid = w.DWORD()
    if not handle or not user.GetWindowThreadProcessId(w.HWND(handle), c.byref(pid)):
        return None
    return pid.value


def describe(user, handle):
    if not handle:
        return "none"
    buf = c.create_unicode_buffer(CLASS_LENGTH)
    rect = w.RECT()
    user.GetClassNameW(w.HWND(handle), buf, len(buf))
    user.GetWindowRect(w.HWND(handle), c.byref(rect))
    return (buf.value, rect.left, rect.top, rect.right, rect.bottom)


def raise_viewer(pid, size):
    user = api()
    windows = []

    @c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def visit(handle, data):
        if owner(user, handle) == pid and user.IsWindowVisible(w.HWND(handle)):
            windows.append(handle)
        return True

    if not user.EnumWindows(visit, 0):
        raise c.WinError(c.get_last_error())
    center = [side // 2 for side in size]
    print("VIEW center", describe(user, root_at(user, center)),
          "viewer windows", [describe(user, h) for h in windows], flush=True)
    if windows:
        handle = w.HWND(windows[0])
        if not user.SetWindowPos(handle, w.HWND(TOPMOST), 0, 0, 0, 0, NO_MOVE | NO_SIZE):
            raise c.WinError(c.get_last_error())
        print("VIEW foreground", bool(user.SetForegroundWindow(handle)), flush=True)


def verify_surface(pid, points):
    user = api()
    handles = {root_at(user, point) for point in points}
    if len(handles) != 1 or owner(user, next(iter(handles))) != pid:
        raise RuntimeError(f"Viewer obstructed at test points {[describe(user, h) for h in handles]}")


def calibrate(viewer, driver):
    from scene import FRAME_TOLERANCE, MARKERS, color_bounds

    time.sleep(STARTUP)
    if not viewer.video_targets(driver.size[0]):
        raise_viewer(driver.pid, driver.size)
    try:
        points = viewer.wait_for("video markers", lambda: viewer.video_targets(driver.size[0]))
    except AssertionError:
        screen = viewer.ImageGrab.grab().convert("RGB")
        print("VIEW desktop", screen.size, "nonblack", bool(screen.getbbox()), "marker bounds",
              [color_bounds(screen, color, FRAME_TOLERANCE) for _, color in MARKERS], flush=True)
        raise
    verify_surface(driver.pid, points)
    return points
