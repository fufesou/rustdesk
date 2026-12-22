"""Measure delivery to a real Windows RustDesk receiver and ordinary window drags."""
import ctypes as c
from ctypes import wintypes as w
import json
import os
import socket
import subprocess
import sys
import threading
import time

from win_viewer import CLOCK, MS, SECOND, LEFT_DOWN, LEFT_UP, MOVE_PACKET, RATES, circle, pace

TIMEOUT = 15
PAUSE = 0.25
POLL = 0.001
DRAG_HOLD = 0.06
TOLERANCE = 3
BUTTON = 1
GA_ROOT, HTCAPTION, NCHITTEST = 2, 2, 0x0084
NO_SIZE, NO_Z_ORDER = 1, 4
FRAME_WIDTH, FRAME_HEIGHT = 340, 108
X_OFFSET = FRAME_WIDTH // 3
Y_OFFSET = 20
MIN_WIDTH, MIN_HEIGHT = 880, 600
RADIUS = 88


def run_window():
    import tkinter as tk

    user = c.WinDLL("user32", use_last_error=True)
    user.SetProcessDPIAware()
    user.GetAncestor.restype = w.HWND
    root = tk.Tk()
    root.title("Motion test")
    root.geometry(f"{FRAME_WIDTH}x{FRAME_HEIGHT}+120+200")
    root.attributes("-topmost", True)
    root.update()
    handle = user.GetAncestor(w.HWND(root.winfo_id()), GA_ROOT)
    if not handle:
        raise c.WinError(c.get_last_error())
    print(handle, flush=True)
    root.mainloop()


def close(a, b):
    return max(abs(x - y) for x, y in zip(a, b)) <= TOLERANCE


def wait_for(name, read):
    end = time.monotonic() + TIMEOUT
    while time.monotonic() < end:
        value = read()
        if value:
            return value
        time.sleep(POLL)
    raise TimeoutError(f"Missing {name}")


class Window:
    def __init__(self, handle):
        self.user = c.WinDLL("user32", use_last_error=True)
        self.user.SetProcessDPIAware()
        self.user.WindowFromPoint.argtypes = (w.POINT,)
        self.user.WindowFromPoint.restype = w.HWND
        self.handle = w.HWND(handle)
        self.width, self.height = [self.user.GetSystemMetrics(i) for i in (0, 1)]
        if self.width < MIN_WIDTH or self.height < MIN_HEIGHT:
            raise RuntimeError(f"Small desktop {self.width}x{self.height}")
        cx, cy = self.width // 2, self.height // 2
        self.points = ((cx - 2 * RADIUS, cy - RADIUS), (cx + RADIUS, cy + RADIUS))

    def origin(self):
        rect = w.RECT()
        if not self.user.GetWindowRect(self.handle, c.byref(rect)):
            raise c.WinError(c.get_last_error())
        return rect.left, rect.top

    def state(self):
        point = w.POINT()
        if not self.user.GetCursorPos(c.byref(point)):
            raise c.WinError(c.get_last_error())
        return (point.x, point.y), bool(self.user.GetAsyncKeyState(BUTTON) & 0x8000)

    def prepare(self, start):
        x, y = start
        if not self.user.SetWindowPos(self.handle, None, x-X_OFFSET, y-Y_OFFSET, 0, 0, NO_SIZE | NO_Z_ORDER):
            raise c.WinError(c.get_last_error())
        time.sleep(PAUSE)
        point, pressed = self.state()
        at_target = self.user.WindowFromPoint(w.POINT(*point)) == self.handle.value
        hit = self.user.SendMessageW(self.handle, NCHITTEST, 0, point[0] | point[1] << 16)
        if not at_target or not close(point, start) or pressed or hit != HTCAPTION:
            raise RuntimeError(f"Title bar not ready {point=} {start=} {pressed=} {at_target=} {hit=}")
        return self.origin(), point

    def observe(self, stop, drag):
        deadline = stop + TIMEOUT * SECOND
        target = self.points[1]
        up = cursor_at = None
        positions = set()
        while CLOCK() < deadline:
            point, pressed = self.state()
            elapsed = (CLOCK() - stop) / MS
            positions.add(point)
            if up is None and not pressed:
                up = (round(elapsed, 2), point)
            if cursor_at is None and close(point, target):
                cursor_at = round(elapsed, 2)
            if up and cursor_at is not None:
                break
            time.sleep(POLL)
        time.sleep(PAUSE)
        final, pressed = self.state()
        return dict(cursor_ms=cursor_at, up_ms=up[0] if drag and up else None,
                    up_pos=up[1] if drag and up else None, post_stop_positions=len(positions),
                    final=final, final_ok=bool(up and cursor_at is not None and not pressed and close(final, target)))


def exercise(channel, target, case):
    import message_pb2 as proto

    def send(kind, point=(0, 0)):
        channel.send(mouse_event=proto.MouseEvent(mask=kind, x=point[0], y=point[1]))

    hz, drag = case
    start = circle(target.points, 0)
    send(MOVE_PACKET, start)
    wait_for("initial pointer", lambda: close(target.state()[0], start))
    origin, pointer = target.prepare(start)
    if drag:
        send(LEFT_DOWN)
    try:
        if drag:
            wait_for("Windows button press", lambda: target.state()[1])
            time.sleep(DRAG_HOLD)
        counts = pace(hz, lambda fraction: send(MOVE_PACKET, circle(target.points, fraction)))
        stop = CLOCK()
        send(MOVE_PACKET, target.points[1])
    finally:
        if drag:
            send(LEFT_UP)
    result = target.observe(stop, drag)
    expected = tuple(a + b - d for a, b, d in zip(origin, result["final"], pointer)) if drag else origin
    delta = tuple(a - b for a, b in zip(target.origin(), expected))
    valid = (result["final_ok"] and close(delta, (0, 0))
             and (not drag or close(result["up_pos"], target.points[1])))
    print("HOST", json.dumps(dict(hz=hz, drag=drag, **counts, **result, window_error=delta, valid=valid)),
          flush=True)
    return valid


def drain(channel, failures):
    try:
        while True:
            packet = channel.receive(time.monotonic() + TIMEOUT)
            if packet.HasField("test_delay") and not packet.test_delay.from_client:
                channel.send(test_delay=packet.test_delay)
            if packet.misc.HasField("close_reason"):
                raise ConnectionError("Receiver closed the test session")
    except Exception as error:
        failures.append(error)


def verify(channel, target):
    import desktop
    from wire import login

    peer = login(channel, (desktop.TRACE / "password").read_text())
    display = peer.displays[peer.current_display]
    print("HOST peer", peer.platform, peer.version, "display", display.width, display.height, flush=True)
    if peer.version != os.environ["VERSION"] or (display.width, display.height) != (target.width, target.height):
        raise RuntimeError("Unexpected host version or desktop dimensions")
    channel.until("first video frame", lambda m: m.HasField("video_frame"))
    failures = []
    threading.Thread(target=drain, args=(channel, failures), daemon=True).start()
    results = []
    for hz in RATES:
        for drag in (False, True):
            results.append(exercise(channel, target, (hz, drag)))
            if failures:
                raise failures[0]
    print("HOST summary", sum(results), "/", len(results), flush=True)
    if not all(results):
        raise AssertionError("Unexpected final cursor, release or window position")


def main():
    import desktop
    import wire

    with desktop.host(), socket.create_connection((wire.LOOPBACK, desktop.PORT), TIMEOUT) as sock:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        with subprocess.Popen([sys.executable, __file__, "window"], creationflags=subprocess.CREATE_NO_WINDOW,
                              stdout=subprocess.PIPE, text=True) as task:
            try:
                target = Window(int(task.stdout.readline()))
                print("HOST target", target.points, flush=True)
                verify(wire.Channel(sock), target)
            finally:
                if task.poll() is None:
                    task.terminate()


if __name__ == "__main__":
    if (os.environ.get("GITHUB_REPOSITORY") != "fufesou/rustdesk" or os.name != "nt"
            or os.environ.get("GITHUB_REF_NAME") != "e2e/15843-mouse-moves"
            or os.environ.get("MOTION_RUNNER") != "github-hosted"):
        raise RuntimeError("Only for the isolated Windows test branch")
    if len(sys.argv) > 1:
        run_window()
    else:
        main()
