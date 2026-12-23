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
import win_follow

from win_control import timeline, trials
from win_surface import GA_ROOT, TOPMOST, api, describe, root_at
from win_viewer import (CLOCK, MS, SECOND, SECONDS, TURNS_PER_SECOND, HELD_MOVE, LEFT_DOWN, LEFT_UP,
                        MOVE_PACKET, RATES, REPLAY, circle, pace, trace_path)

TIMEOUT = 15
PAUSE = 0.25
POLL = 0.001
DRAG_HOLD = 0.06
TOLERANCE = 3
BUTTON = 1
HTCAPTION, NCHITTEST = 2, 0x0084
NO_SIZE = 1
FRAME_WIDTH, FRAME_HEIGHT = 340, 108
X_OFFSET = FRAME_WIDTH // 3
Y_OFFSET = 20
MIN_WIDTH, MIN_HEIGHT = 880, 600
RADIUS = 88
UPPER_TITLE_Y = 128
VIEWER_RATE = 3100
INTERMEDIATE_RATE = 6000
HOST_RATES = sorted((*RATES, VIEWER_RATE, INTERMEDIATE_RATE))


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
        self.user = api()
        self.user.SetProcessDPIAware()
        self.handle = w.HWND(handle)
        self.width, self.height = [self.user.GetSystemMetrics(i) for i in (0, 1)]
        if self.width < MIN_WIDTH or self.height < MIN_HEIGHT:
            raise RuntimeError(f"Small desktop {self.width}x{self.height}")
        cx, cy = self.width // 2, self.height // 2
        if os.environ.get("UPPER_TITLE") == "true":
            cy = UPPER_TITLE_Y
        self.points = ((cx - 2 * RADIUS, cy - RADIUS), (cx + RADIUS, cy + RADIUS))
        if REPLAY:
            from scene import MARKERS
            self.points = tuple(p for p, _ in MARKERS)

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
        if not self.user.SetWindowPos(self.handle, w.HWND(TOPMOST), x-X_OFFSET, y-Y_OFFSET, 0, 0, NO_SIZE):
            raise c.WinError(c.get_last_error())
        foreground = bool(self.user.SetForegroundWindow(self.handle))
        time.sleep(PAUSE)
        point, pressed = self.state()
        top = root_at(self.user, point)
        at_target = top == self.handle.value
        hit = self.user.SendMessageW(self.handle, NCHITTEST, 0, point[0] | point[1] << 16)
        if not at_target or not close(point, start) or pressed or hit != HTCAPTION:
            print("HOST window", describe(self.user, self.handle.value), "hit", describe(self.user, top),
                  "foreground", foreground, flush=True)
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


def motion_plan(trace, drag):
    if len(trace) < 2 or trace[0][1] != MOVE_PACKET:
        raise ValueError("Missing initial viewer move")
    buttons = [k for _, k, _, _ in trace if k not in (MOVE_PACKET, HELD_MOVE)]
    if buttons != ([LEFT_DOWN, LEFT_UP] if drag else []) or (drag and trace[-1][1] != LEFT_UP):
        raise ValueError("Invalid viewer buttons")
    if any(a[0] > b[0] for a, b in zip(trace, trace[1:])):
        raise ValueError("Non-monotonic input timestamps")
    for _, kind, x, y in trace:
        if kind in (MOVE_PACKET, HELD_MOVE) and not (250 <= x <= 700 and 150 <= y <= 500):
            raise ValueError("Motion outside the synthetic scene")
    return [(ts-trace[0][0], k, (x,y)) for ts, k, x, y in trace[1:]]


def replay(send, plan):
    # The first position is already on screen. Keep every subsequent packet.
    start = CLOCK()
    late = []
    held = False
    count = 0
    try:
        for elapsed, kind, point in plan:
            due = start + elapsed
            now = CLOCK()
            while now < due:
                now = CLOCK()
            send(kind, point)
            if kind in (LEFT_DOWN, LEFT_UP):
                held = kind == LEFT_DOWN
            else:
                count += 1
            late.append(now - due)
    finally:
        if held:
            send(LEFT_UP, (0, 0))
    late.sort()
    counts = dict(injected=count, replay=True, duration_ms=round((now-start)/MS, 2),
                  late_p99_ms=round(late[int(0.99*len(late))]/MS, 3), max_late_ms=round(late[-1]/MS, 3))
    return counts, now


def generated(send, target, case):
    hz, drag = case
    move = HELD_MOVE if drag else MOVE_PACKET
    if drag:
        send(LEFT_DOWN)
    try:
        if drag:
            wait_for("Windows button press", lambda: target.state()[1])
            time.sleep(DRAG_HOLD)
        counts = pace(hz, lambda fraction: send(move, circle(target.points, fraction)))
        stop = CLOCK()
        send(move, target.points[1])
    finally:
        if drag:
            send(LEFT_UP)
    return counts, stop


def exercise(channel, target, case):
    import message_pb2 as proto

    def send(kind, point=(0, 0)):
        channel.send(mouse_event=proto.MouseEvent(mask=kind, x=point[0], y=point[1]))

    hz, drag, group = case
    if REPLAY:
        trace = json.loads(trace_path(hz, drag).read_text())
        plan = timeline(motion_plan(trace, drag), group)
        start = trace[0][2:]
        if not close(start, circle(target.points, 0)) or not close(trace[-1-int(drag)][2:], target.points[1]):
            raise ValueError("Wrong viewer endpoints")
    else:
        start = circle(target.points, 0)
    send(MOVE_PACKET, start)
    wait_for("initial pointer", lambda: close(target.state()[0], start))
    origin, pointer = target.prepare(start) if drag else (target.origin(), start)
    counts, stop = replay(send, plan) if REPLAY else generated(send, target, (hz, drag))
    # This message follows the final move and optional up on the same TCP stream.
    channel.send(test_delay=proto.TestDelay(from_client=True, time=stop))
    result = target.observe(stop, drag)
    echo = wait_for("post-input echo", lambda: channel.echoes.get(stop))
    result["echo_ms"] = round((echo - stop) / MS, 2)
    expected = tuple(a + b - d for a, b, d in zip(origin, result["final"], pointer)) if drag else origin
    delta = tuple(a - b for a, b in zip(target.origin(), expected))
    valid = (result["final_ok"] and close(delta, (0, 0))
             and (not drag or close(result["up_pos"], target.points[1])))
    print("HOST", json.dumps(dict(version=channel.version, hz=hz, drag=drag, group=group, **counts, **result,
                                  window_error=delta, valid=valid)),
          flush=True)
    return valid


def drain(channel, failures):
    try:
        while True:
            packet = channel.receive(time.monotonic() + TIMEOUT)
            if packet.HasField("test_delay"):
                stamp = packet.test_delay
                if stamp.from_client:
                    channel.echoes[stamp.time] = CLOCK()
                else:
                    channel.send(test_delay=stamp)
            if packet.misc.HasField("close_reason"):
                raise ConnectionError("Receiver closed the test session")
    except Exception as error:
        failures.append(error)


def verify(channel, target, version):
    import desktop
    from wire import login

    peer = login(channel, (desktop.TRACE / "password").read_text())
    display = peer.displays[peer.current_display]
    print("HOST peer", peer.platform, peer.version, "display", display.width, display.height, flush=True)
    if peer.version != version or (display.width, display.height) != (target.width, target.height):
        raise RuntimeError("Unexpected host version or desktop dimensions")
    channel.version = peer.version
    channel.echoes = {}
    channel.until("first video frame", lambda m: m.HasField("video_frame"))
    failures = []
    threading.Thread(target=drain, args=(channel, failures), daemon=True).start()
    results = []
    cursor_only = os.environ.get("CURSOR_ONLY") == "true"
    print("HOST cursor only", cursor_only, "seconds", SECONDS, "turns/s", TURNS_PER_SECOND, flush=True)
    control = REPLAY and os.environ.get("RATE_CONTROL") == "true"
    for case in trials(control, cursor_only, RATES if REPLAY else HOST_RATES):
        results.append(exercise(channel, target, case))
        if failures:
            raise failures[0]
    print("HOST summary", sum(results), "/", len(results), flush=True)
    if not all(results):
        raise AssertionError("Unexpected final cursor, release or window position")
    win_follow.check(channel, target)


def run_receiver(version, binary):
    import desktop
    import wire

    with desktop.host(reuse_config_with=binary), socket.create_connection((wire.LOOPBACK, desktop.PORT), TIMEOUT) as sock:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        with subprocess.Popen([sys.executable, __file__, "window"], creationflags=subprocess.CREATE_NO_WINDOW,
                              stdout=subprocess.PIPE, text=True) as task:
            try:
                target = Window(int(task.stdout.readline()))
                print("HOST target", target.points, flush=True)
                verify(wire.Channel(sock), target, version)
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
        run_receiver(os.environ["VERSION"], None)
        if "OTHER_HOST" in os.environ:
            run_receiver(os.environ["OTHER_VERSION"], os.environ["OTHER_HOST"])
