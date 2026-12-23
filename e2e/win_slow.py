"""Paced loopback drags with a controlled service-time floor in disposable receivers only."""
import json
import math
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading

import win_stroke as stroke
from win_compare import TAIL_LIMIT_MS
from win_receiver import TIMEOUT, Window, close, drain, wait_for
from win_viewer import SECOND

FINAL = (650, 410)
TURNS = 9
RADIUS = 140
COSTS = (0, 2, 5)
RATES = (1000, 8000)
SUMMARY = Path(tempfile.gettempdir()) / 'rd-17797-cost.csv'


def path_for(hz, seconds):
    out = []
    x0, y0 = stroke.START
    for i in range(1, hz*seconds):
        angle = 2*math.pi*TURNS*i/hz
        x = x0 + round(RADIUS * (1 - math.cos(angle)))
        y = y0 + round(RADIUS * math.sin(angle))
        out.append((i*SECOND//hz, (x,y)))
    out.append((seconds*SECOND, FINAL))
    return out


def read_stats(row, cost, sent):
    measured, n, minimum, total, maximum = map(int, row.split(','))
    if measured != cost or not 0 < n <= sent or minimum < cost*1000:
        raise ValueError(f'Service check failed {row}')
    mean = total/n
    if not minimum <= mean <= maximum:
        raise AssertionError(f'Invalid service duration {row}')
    return dict(applied=n, mean_service_us=round(mean, 1), min_service_us=minimum,
                max_service_us=maximum)


def records():
    if not SUMMARY.exists():
        return []
    return SUMMARY.read_text().splitlines()


def completed(i):
    lines = records()
    if len(lines) > i+1:
        raise AssertionError('Extra recorded mouse release')
    return lines[-1] if len(lines) == i+1 and lines[-1].count(',') == 4 else None


def drag(channel, panel, case):
    name, cost, hz = case
    seconds = 6 if hz == 8000 and cost != 5 else 2
    path = path_for(hz, seconds)
    offset = len(records())
    with subprocess.Popen([sys.executable, stroke.__file__], creationflags=subprocess.CREATE_NO_WINDOW,
                          stdout=subprocess.PIPE, text=True) as target:
        try:
            if target.stdout.readline().strip() != 'ready':
                raise RuntimeError('Stroke target failed to start')
            rows, release, counts = stroke.trial(channel, panel, target, path)
        finally:
            if target.poll() is None:
                target.terminate()
    if counts['injected'] != len(path):
        raise AssertionError('Incomplete replay')
    stats = read_stats(wait_for('worker report', lambda: completed(offset)), cost, len(path))
    values = stroke.score((path,[FINAL]), rows, release)
    point, held = panel.state()
    if held or not close(point, FINAL):
        raise AssertionError('Cursor or button state mismatch')
    print('SLOW', json.dumps(dict(policy=name, floor_ms=cost, hz=hz, seconds=seconds,
          **counts, **stats, **values)), flush=True)
    if name == 'D':
        if values['up_ms'] >= TAIL_LIMIT_MS:
            raise AssertionError(f"Delayed release at {hz} Hz with {cost} ms service: {values['up_ms']} ms")
        if not any(row[0] == 'move' and row[1] < release and row[2:] != rows[0][2:] for row in rows):
            raise AssertionError(f'No motion before release at {hz} Hz with {cost} ms service')


def measure(channel, window, run):
    import desktop
    import wire

    peer = wire.login(channel, (desktop.TRACE / 'password').read_text())
    display = peer.displays[peer.current_display]
    if peer.version != '1.5.5' or (display.width, display.height) != (window.width, window.height):
        raise RuntimeError('Unexpected receiver or desktop size')
    channel.echoes = {}
    channel.until('first frame', lambda m: m.HasField('video_frame'))
    failures = []
    threading.Thread(target=drain, args=(channel, failures), daemon=True).start()
    for hz in RATES:
        drag(channel, window, (*run, hz))
        if failures:
            raise failures[0]


def session(binary, name, cost):
    import desktop
    import wire

    os.environ['MOTION_MINIMUM_MS'] = str(cost)
    with desktop.host(reuse_config_with=binary), socket.create_connection((wire.LOOPBACK, desktop.PORT), TIMEOUT) as sock:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        with subprocess.Popen([sys.executable, 'e2e/win_receiver.py', 'window'],
                              creationflags=subprocess.CREATE_NO_WINDOW, stdout=subprocess.PIPE, text=True) as task:
            try:
                window = Window(int(task.stdout.readline()))
                measure(wire.Channel(sock), window, (name, cost))
            finally:
                if task.poll() is None:
                    task.terminate()


def run():
    if (os.name != 'nt' or os.environ.get('MOTION_RUNNER') != 'github-hosted'
            or os.environ.get('GITHUB_REPOSITORY') != 'fufesou/rustdesk'
            or os.environ.get('GITHUB_REF_NAME') != 'e2e/15843-mouse-moves'
            or os.environ.get('SLOW_POLICY') != 'true' or os.environ.get('RUNNER_ARCH') != 'X64'):
        raise RuntimeError('Only for the private x64 test runner')
    if SUMMARY.exists():
        raise FileExistsError('Expected a fresh benchmark directory')
    order = {'windows-2022': 'ADBC', 'windows-2025': 'CBDA'}[os.environ['POLICY_RUNNER']]
    for cost in COSTS:
        for name in order:
            binary = os.environ['POLICY_' + name]
            if not records():
                os.environ['HOST'] = binary
                binary = None
            session(binary, name, cost)
        order = order[::-1]
    if len(records()) != len(order)*len(COSTS)*len(RATES):
        raise AssertionError('Incomplete cost measurements')
    print('SLOW verified', len(records()), 'drags with matching releases')


if __name__ == '__main__':
    run()
