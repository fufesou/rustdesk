"""Observe strokes delivered to a dedicated Tk window on a private Windows runner."""
import json
import math
import os
import subprocess
import sys
import time

from win_surface import api, verify_surface
from win_viewer import CLOCK, MS, SECOND, HELD_MOVE, MOVE_PACKET, LEFT_DOWN, LEFT_UP

START = (300, 260)
BOX = '640x480+160+100'
LEGS = 8
POSITION_TOLERANCE = 3
HOLD = 0.06
REPETITIONS = 8
TARGET_TIMEOUT_MS = 45000


def scenarios():
    short = [(START[0] + 3*i, START[1]) for i in range(1, 9)]
    for name, points in (
        ('short', short),
        ('turn2', [(322, 280), (304, 260)]),
        ('turn8', short[:4] + [(312-3*i, 260+3*i) for i in range(1, 5)]),
    ):
        yield name, 0, [(0, p) for p in points], points
    for hz in (125, 1000, 8000):
        per_leg = hz // LEGS
        for group in (1, max(2, hz // 125)):
            path = []
            for i in range(1, LEGS * per_leg + 1):
                leg, j = divmod(i, per_leg)
                y = j / per_leg if leg % 2 == 0 else 1 - j / per_leg
                point = (START[0] + round(48*i/per_leg), START[1] + round(160*y))
                due = min(LEGS*per_leg, ((i+group-1)//group)*group)
                path.append((due*SECOND//hz, point))
            corners = [p for _, p in path[per_leg-1:-1:per_leg]]
            yield 'paced' if group == 1 else 'batch', hz, path, corners


def distance(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    d = dx*dx + dy*dy
    if d == 0:
        return math.dist(p, a)
    t = ((p[0]-a[0])*dx + (p[1]-a[1])*dy)/d
    t = min(1, max(0, t))
    return math.dist(p, (a[0]+t*dx, a[1]+t*dy))


def percentile(values, pct):
    if not values:
        return None
    return round(sorted(values)[math.ceil(pct*len(values)/100)-1], 3)


def score(source, rows, release):
    path, corners = source
    if [row[0] for row in rows if row[0] != 'move'] != ['down', 'up']:
        raise ValueError('Lost or duplicated stroke transition')
    if rows[0][0] != 'down' or rows[-1][0] != 'up' or rows[-1][1] < release:
        raise ValueError('Out-of-order stroke')
    for row, expected in ((rows[0], START), (rows[-1], path[-1][1])):
        if max(abs(x-y) for x,y in zip(row[2:], expected, strict=True)) > POSITION_TOLERANCE:
            raise AssertionError(f'Wrong stroke endpoint {row} vs {expected}')
    line = [r[2:] for r in rows]
    errors = [min(distance(p, a, b) for a,b in zip(line, line[1:])) for p in corners]
    changes = [row[1] for prev,row in zip(rows, rows[1:-1]) if prev[2:] != row[2:]]
    gaps = [(b-a)/MS for a,b in zip(changes, changes[1:])]
    return dict(moves=len(rows)-2, changes=len(changes), sent=len(path),
                up_ms=round((rows[-1][1]-release)/MS, 3),
                gap95_ms=percentile(gaps, 95), gap99_ms=percentile(gaps, 99),
                max_gap_ms=percentile(gaps, 100), worst_px=round(max(errors), 2),
                mean_px=round(sum(errors)/len(errors), 2))


def target():
    import tkinter as tk

    user = api()
    user.SetProcessDPIAware()
    root = tk.Tk()
    root.overrideredirect(True)
    root.geometry(BOX)
    root.attributes('-topmost', True)
    rows = []

    def record(event, kind):
        rows.append([kind, CLOCK(), event.x_root, event.y_root])
        if kind == 'up':
            print(json.dumps(rows, separators=(',', ':')), flush=True)
            rows.clear()

    root.bind('<ButtonPress-1>', lambda e: record(e, 'down'))
    root.bind('<B1-Motion>', lambda e: record(e, 'move'))
    root.bind('<ButtonRelease-1>', lambda e: record(e, 'up'))
    root.after(TARGET_TIMEOUT_MS, root.quit)
    root.update()
    print('ready', flush=True)
    root.mainloop()


def trial(channel, window, task, path):
    import message_pb2 as proto
    from win_receiver import close, replay, wait_for

    def send(kind, point):
        channel.send(mouse_event=proto.MouseEvent(mask=kind, x=point[0], y=point[1]))

    send(MOVE_PACKET, START)
    wait_for('stroke origin', lambda: close(window.state()[0], START))
    time.sleep(HOLD)
    where, held = window.state()
    if held or not close(where, START):
        raise RuntimeError('Unexpected initial cursor or button')
    verify_surface(task.pid, [where, (300, 420), (684, 420), (684, 260)])
    plan = [(t, HELD_MOVE, p) for t, p in path]
    send(LEFT_DOWN, (0, 0))
    try:
        wait_for('stroke button down', lambda: window.state()[1])
        time.sleep(HOLD)
        counts, _ = replay(send, plan)
    finally:
        release = CLOCK()
        send(LEFT_UP, (0, 0))
    rows = json.loads(task.stdout.readline())
    wait_for('stroke release', lambda: not window.state()[1])
    return rows, release, counts


def run(channel, window):
    with subprocess.Popen([sys.executable, __file__], creationflags=subprocess.CREATE_NO_WINDOW,
                          stdout=subprocess.PIPE, text=True) as task:
        try:
            if task.stdout.readline().strip() != 'ready':
                raise RuntimeError('Missing stroke observer')
            for name, hz, path, corners in scenarios():
                for i in range(REPETITIONS if hz == 0 else 1):
                    rows, release, counts = trial(channel, window, task, path)
                    values = score((path, corners), rows, release)
                    print('STROKE', json.dumps(dict(shape=name, hz=hz, trial=i, **values,
                          late_p99_ms=counts['late_p99_ms'], late_max_ms=counts['max_late_ms'])), flush=True)
        finally:
            if task.poll() is None:
                task.terminate()


if __name__ == '__main__':
    if (os.name != 'nt' or os.environ.get('MOTION_RUNNER') != 'github-hosted'
            or os.environ.get('GITHUB_REPOSITORY') != 'fufesou/rustdesk'
            or os.environ.get('GITHUB_REF_NAME') != 'e2e/15843-mouse-moves'):
        raise RuntimeError('Only for the retained Windows test branch')
    target()
