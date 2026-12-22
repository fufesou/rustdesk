import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(os.environ['RUNNER_TEMP'])
APP = Path('/Applications/LinearMouse.app/Contents/MacOS/LinearMouse')
CONFIG = Path.home() / 'Library/Application Support/linearmouse/linearmouse.json'
# The scrolling block in #17756 comment 7936767550, applied to all runner
# input because CI has neither of the two USB devices in the attachment.
SCROLLING = {
    'distance': '36px',
    'acceleration': 1,
    'speed': 0,
    'modifiers': {'vertical': {'shift': {'type': 'alterOrientation'}}},
}
STARTUP = 4
SETTLE = 1
FIRST_DELIVERY = 4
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
    prefixes = ['Permission check:', 'Loaded configuration', 'Failed to create event tap',
                'Initialize EventTransformer', 'Return noop transformer', 'No configuration file',
                'continuous=', 'Restart GlobalEventTap', 'newValue=', 'EventTap disabled', 'EventTap became']
    messages = ' OR '.join(f'eventMessage BEGINSWITH "{key}"' for key in prefixes)
    predicate = f'process == "LinearMouse" AND ({messages})'
    command = [Path('/usr/bin/log'), 'stream', '--info', '--style', 'compact', '--predicate', predicate]
    trace = ROOT / 'startup.log'
    with running(command, trace):
        time.sleep(SETTLE)
        with running([APP], ROOT / 'linear.log') as proc:
            time.sleep(STARTUP)
            if proc.poll() is not None:
                raise RuntimeError(f'LinearMouse failed to start ({proc.returncode})')
            first_delivery()
            yield proc
    for prefix in prefixes:
        count = sum(prefix in line for line in trace.read_text().splitlines()
                    if 'predicate' not in line and 'Filtering' not in line)
        print(prefix, count)
    for line in trace.read_text().splitlines():
        if 'Filtering' in line:
            continue
        if 'Initialize EventTransformer' in line:
            print('Orientation rule in active scheme:', 'alterOrientation' in line)
        for key in ('continuous=', 'Permission check: AX=', 'Restart GlobalEventTap:'):
            if key in line:
                print(line[line.index(key):][:250])


def start_target(log):
    deadline = time.monotonic() + DEADLINE
    while 'offset ' not in log.read_text():
        if time.monotonic() >= deadline:
            raise TimeoutError('AppKit window did not become ready')
        time.sleep(0.1)
    time.sleep(SETTLE)


def first_delivery():
    log = ROOT / 'first-delivery.log'
    with running([ROOT / 'target'], log):
        start_target(log)
        subprocess.run([ROOT / 'notch', '--first'], check=True, timeout=DEADLINE)
        time.sleep(FIRST_DELIVERY)
    print('First delivery:', [row for row in log.read_text().splitlines() if row.startswith('received ')])


def native(label):
    trace = ROOT / f'{label}.txt'
    with running([ROOT / 'target'], trace):
        start_target(trace)
        subprocess.run([ROOT / 'notch'], check=True, timeout=DEADLINE)
        time.sleep(SETTLE)
    events = []
    for line in trace.read_text().splitlines():
        if line.startswith(('wheel ', 'offset ', 'received ')):
            print(label, line)
        if line.startswith('wheel '):
            _, x, y, shift = line.split()
            events.append((float(x), float(y), shift == 'true'))
    return events


def diagnose_delivery(process):
    snapshot = ROOT / 'lm.sample'
    result = subprocess.run(['/usr/bin/sample', str(process.pid), '1', '20', '-file', snapshot],
                            capture_output=True, timeout=DEADLINE)
    print('LinearMouse sample status:', result.returncode)
    if result.returncode:
        return
    # Restrict output to symbols, excluding addresses, paths and process details.
    symbols = set()
    for line in snapshot.read_text(errors='replace').splitlines():
        if 'Binary Images:' in line:
            break
        match = re.search(r'\d+ ([\w.:_$-]+).*? \(in ([\w.-]+)\)', line)
        if match and match.groups() not in symbols:
            print('frame', *match.groups())
            symbols.add(match.groups())


def verify_native():
    if os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
        raise RuntimeError('Use a disposable GitHub runner')
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    with CONFIG.open('x') as config:
        json.dump({'schemes': [{'scrolling': SCROLLING}]}, config)
    baseline = native('off')
    with linear() as process:
        transformed = native('on')
        if not any(abs(x) == 36 for x, _, _ in transformed):
            diagnose_delivery(process)
    if len(baseline) != 4 or len(transformed) != 4:
        raise RuntimeError('Expected four native wheel events per profile')
    if not all(event[2] for event in baseline[1:3]):
        raise RuntimeError('Shift did not reach the baseline window')
    if not all(x and not y and not shift for x, y, shift in transformed[1:3]):
        raise RuntimeError('LinearMouse did not turn Shift + wheel into unmodified X')
    if not all(not x and y and not shift for x, y, shift in transformed[::3]):
        raise RuntimeError('Invalid unshifted control')


def capture(label):
    trace = ROOT / f'flutter-{label}.log'
    bundle = ROOT / 'shift_probe/build/macos/Build/Products/Release/shift_probe.app'
    with running([bundle / 'Contents/MacOS/shift_probe'], trace) as process:
        deadline = time.monotonic() + DEADLINE
        while 'probe ready' not in trace.read_text():
            if time.monotonic() > deadline or process.poll() is not None:
                raise RuntimeError('Flutter window failed to start')
            time.sleep(0.1)
        script = ('import AppKit\n'
                  f'let app = NSRunningApplication(processIdentifier: {process.pid})!\n'
                  'guard app.activate(options: [.activateIgnoringOtherApps]) else {exit(1)}')
        subprocess.run(['xcrun', 'swift', '-e', script], check=True, timeout=60)
        time.sleep(SETTLE)
        subprocess.run([ROOT / 'notch'], check=True, timeout=DEADLINE)
        time.sleep(SETTLE)
    rows = [line[6:] for line in trace.read_text().splitlines()
            if line.startswith(('probe wheel ', 'probe shift '))]
    print(label, rows)
    wheels = [line.split() for line in rows if line.startswith('wheel ')]
    if len(wheels) != 4 or not any(line.startswith('shift true ') for line in rows):
        raise RuntimeError('Expected a native Shift press and four Flutter wheel events')
    if not any(line.startswith('shift false ') for line in rows):
        raise RuntimeError('Missing Flutter Shift release')
    (ROOT / f'{label}.events').write_text('\n'.join(rows) + '\n')


def observe_session(client, trace):
    deadline = time.monotonic() + 70
    while not (trace / 'enable-linear').exists():
        if client.poll() is not None:
            return
        if time.monotonic() > deadline:
            raise TimeoutError('Receiver-off measurements did not complete')
        time.sleep(0.1)
    with linear():
        (trace / 'linear-active').touch()
        client.wait(timeout=70)


if __name__ == '__main__':
    if sys.argv[1:] == ['capture']:
        capture('off')
        with linear():
            capture('on')
    else:
        verify_native()
