import json
import os
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(os.environ['RUNNER_TEMP'])
APP = ROOT / 'LinearMouse.app/Contents/MacOS/LinearMouse'
CONFIG = Path.home() / 'Library/Application Support/linearmouse/linearmouse.json'
# The screenshot shows a slider near 30% of 128 px, with no numeric readout.
SCROLLING = {
    'distance': {'vertical': '38px'},
    'acceleration': {'horizontal': 1},
    'speed': {'horizontal': 0},
    'modifiers': {'vertical': {'shift': {'type': 'alterOrientation'}}},
}
STARTUP = 4
SETTLE = 1
DEADLINE = 15


@contextmanager
def running(command, log):
    with log.open('w') as out, subprocess.Popen(command, stdout=out, stderr=subprocess.STDOUT) as proc:
        try:
            yield proc
            if proc.poll() is not None:
                raise RuntimeError(f'{command[0].name} exited with code {proc.returncode}')
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=DEADLINE)


@contextmanager
def linear():
    with running([APP], ROOT / 'linear.log') as proc:
        time.sleep(STARTUP)
        if proc.poll() is not None:
            raise RuntimeError(f'LinearMouse failed to start ({proc.returncode})')
        yield


def native(label):
    trace = ROOT / f'{label}.txt'
    with running([ROOT / 'target'], trace):
        time.sleep(SETTLE)
        subprocess.run([ROOT / 'notch'], check=True, timeout=DEADLINE)
        time.sleep(SETTLE)
    events = []
    for line in trace.read_text().splitlines():
        if line.startswith(('wheel ', 'offset ')):
            print(label, line)
        if line.startswith('wheel '):
            _, x, y, shift = line.split()
            events.append((float(x), float(y), shift == 'true'))
    return events


def verify_native():
    if os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
        raise RuntimeError('Use a disposable GitHub runner')
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    with CONFIG.open('x') as config:
        json.dump({'schemes': [{'scrolling': SCROLLING}]}, config)
    baseline = native('off')
    with linear():
        transformed = native('on')
    if len(baseline) != 4 or len(transformed) != 4:
        raise RuntimeError('Expected four native wheel events per profile')
    if not all(event[2] for event in baseline[1:3]):
        raise RuntimeError('Shift did not reach the baseline window')
    if not all(x and not y and not shift for x, y, shift in transformed[1:3]):
        raise RuntimeError('LinearMouse did not turn Shift + wheel into unmodified X')
    if not all(not x and y and not shift for x, y, shift in transformed[::3]):
        raise RuntimeError('Invalid unshifted control')


if __name__ == '__main__':
    verify_native()
