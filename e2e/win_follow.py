"""Drop the real test window and immediately click a second, verified target."""
import ctypes as c
from ctypes import wintypes as w
import json
import os
import subprocess
import sys

from win_surface import api, owner, root_at
from win_viewer import CLOCK, LEFT_DOWN, LEFT_UP, MOVE_PACKET, MS, REPLAY, trace_path

CLICK = (104, 84)
HOLD_MS = 60
SAMPLE_MS = 4
OBSERVER_LIMIT_MS = 30000
FOLLOW_RATES = (1000, 8000)
SPI_GETDRAGFULLWINDOWS = 0x0026
LEFT_BUTTON = 1
HELD = 0x8000


def observe(window):
    import tkinter as tk

    user = api()
    user.SetProcessDPIAware()
    full = w.BOOL()
    if not user.SystemParametersInfoW(SPI_GETDRAGFULLWINDOWS, 0, c.byref(full), 0):
        raise c.WinError(c.get_last_error())
    root = tk.Tk()
    root.overrideredirect(True)
    root.geometry("144x96+32+36")
    root.attributes("-topmost", True)
    changes, buttons, positions = [], [], []
    errors = []

    def sample():
        rect, point = w.RECT(), w.POINT()
        if not user.GetWindowRect(w.HWND(window), c.byref(rect)) or not user.GetCursorPos(c.byref(point)):
            errors.append(c.WinError(c.get_last_error()))
            root.quit()
            return
        if user.GetAsyncKeyState(LEFT_BUTTON) & HELD:
            if not positions or positions[-1][1:] != (point.x, point.y):
                positions.append((CLOCK(), point.x, point.y))
        if not changes or changes[-1][1:] != (rect.left, rect.top):
            changes.append((CLOCK(), rect.left, rect.top))
        root.after(SAMPLE_MS, sample)

    def record(event):
        buttons.append((CLOCK(), event.x_root, event.y_root))

    root.bind("<ButtonPress-1>", record)
    root.bind("<ButtonRelease-1>", lambda e: (record(e), root.quit()))
    root.after(OBSERVER_LIMIT_MS, root.quit)
    root.update()
    sample()
    print("ready", flush=True)
    root.mainloop()
    root.destroy()
    if errors:
        raise errors[0]
    if len(buttons) != 2:
        raise AssertionError("Follow-up click did not reach the test target")
    print(json.dumps(dict(buttons=buttons, changes=changes, positions=positions,
                          full=bool(full.value))), flush=True)


def drag_stats(data, down):
    # Windows can defer moving the actual window until release in outline mode.
    def during(rows):
        return [t for t, _, _ in rows if down[0] < t < down[1]]

    positions = during(data["positions"])
    windows = during(data["changes"])
    if len(positions) < 2 or (data["full"] and not windows):
        raise AssertionError(f"Drag observation failed: full={data['full']} "
                             f"held_positions={len(positions)} window_changes={len(windows)}")
    return dict(full_window_drag=data["full"], changes_during_drag=len(windows),
                held_positions=len(positions))


def sequence(plan):
    if not plan or plan[-1][1] != LEFT_UP:
        raise ValueError("Expected a completed drag")
    end = plan[-1][0]
    return plan + [(end, MOVE_PACKET, CLICK), (end, LEFT_DOWN, (0, 0)),
                   (end + HOLD_MS * MS, LEFT_UP, (0, 0))]


def trial(channel, target, hz):
    import message_pb2 as proto
    from win_receiver import TIMEOUT, close, motion_plan, replay, wait_for

    trace = json.loads(trace_path(hz, True).read_text())
    plan = sequence(motion_plan(trace, True))
    start, end = trace[0][2:], trace[-2][2:]

    def send(kind, point):
        if kind == LEFT_DOWN:
            pos, pid = (start, drag_pid) if not down else (CLICK, task.pid)
            if owner(target.user, root_at(target.user, pos)) != pid:
                raise RuntimeError("Test target obscured before pressing")
            down.append(CLOCK())
        channel.send(mouse_event=proto.MouseEvent(mask=kind, x=point[0], y=point[1]))

    down = []
    send(MOVE_PACKET, start)
    wait_for("initial pointer", lambda: close(target.state()[0], start))
    origin, pointer = target.prepare(start)
    drag_pid = owner(target.user, target.handle.value)
    if not drag_pid:
        raise RuntimeError("Missing drag window")
    with subprocess.Popen([sys.executable, __file__, str(target.handle.value)],
                          creationflags=subprocess.CREATE_NO_WINDOW, stdout=subprocess.PIPE, text=True) as task:
        try:
            if task.stdout.readline().strip() != "ready":
                raise RuntimeError("Missing click observer")
            _, stop = replay(send, plan)
            raw, _ = task.communicate(timeout=TIMEOUT)
            if task.returncode:
                raise RuntimeError(f"Click observer exited with {task.returncode}")
        finally:
            if task.poll() is None:
                task.terminate()
    data = json.loads(raw)
    expected = tuple(a + b - c for a, b, c in zip(origin, end, pointer))
    if not close(target.origin(), expected) or any(not close(row[1:], CLICK) for row in data["buttons"]):
        raise AssertionError("Wrong drop or follow-up click position")
    last = round((data["buttons"][-1][0] - stop) / MS, 2)
    print("FOLLOW", json.dumps(dict(hz=hz, drop_ok=True, click_ok=True,
          **drag_stats(data, down), click_up_ms=last)), flush=True)


def check(channel, target):
    if os.environ.get("SOURCE_MOTION") == "true" and REPLAY:
        for hz in FOLLOW_RATES:
            trial(channel, target, hz)
        if os.environ.get("POLICY_TRIAL") == "true":
            from win_stroke import run
            run(channel, target)


if __name__ == "__main__":
    if (os.environ.get("GITHUB_REPOSITORY") != "fufesou/rustdesk" or os.name != "nt"
            or os.environ.get("GITHUB_REF_NAME") != "e2e/15843-mouse-moves"
            or os.environ.get("MOTION_RUNNER") != "github-hosted"):
        raise RuntimeError("Only for the isolated Windows test branch")
    observe(int(sys.argv[1]))
