"""Run and verify matched Windows motion trials, with one master control."""
import hashlib
import json
import os
from pathlib import Path
import sys

from win_compare import CASES, TAIL_LIMIT_MS, check_motion
from win_follow import FOLLOW_RATES
from win_receiver import run_receiver
from win_stroke import REPETITIONS, scenarios
from win_viewer import trace_path, REPLAY


def order(runner):
    variants = {'windows-2022': 'ABCD', 'windows-2025': 'DCBA'}[runner]
    return 'M' + variants + variants[::-1]


def digest():
    result = hashlib.sha256()
    for hz, drag in CASES:
        result.update(trace_path(hz, drag).read_bytes())
    return result.hexdigest()


def run():
    if (os.name != 'nt' or os.environ.get('MOTION_RUNNER') != 'github-hosted'
            or os.environ.get('GITHUB_REPOSITORY') != 'fufesou/rustdesk'
            or os.environ.get('GITHUB_REF_NAME') != 'e2e/15843-mouse-moves'
            or os.environ.get('POLICY_TRIAL') != 'true' or not REPLAY
            or os.environ.get('RUNNER_ARCH') != 'X64' or os.environ.get('SOURCE_MOTION') != 'true'):
        raise RuntimeError('Only for the private Windows runner trials')
    sha = digest()
    for i, key in enumerate(order(os.environ['POLICY_RUNNER'])):
        if digest() != sha:
            raise AssertionError('Input trace changed between builds')
        print('POLICY', key, i, sha, flush=True)
        binary = os.environ['POLICY_' + key]
        if i == 0:
            os.environ['HOST'] = binary
        run_receiver('1.5.5', binary if i else None)
    if digest() != sha:
        raise AssertionError('Final trace changed')


def rows(lines, tag):
    return [json.loads(s[len(tag):]) for s in lines if s.startswith(tag)]


def validate_case(key, lines):
    motion = [
        json.loads(s[5:]) for s in lines if s.startswith('HOST {')]
    clicks = rows(lines, 'FOLLOW ')
    strokes = rows(lines, 'STROKE ')
    if [(r['hz'], r['drag']) for r in motion] != CASES:
        raise AssertionError('Incomplete or reordered replay')
    if any(not r['valid'] or not r['replay'] or not r['final_ok'] for r in motion):
        raise AssertionError('Replay failed its endpoint or button check')
    if [r['hz'] for r in clicks] != list(FOLLOW_RATES):
        raise AssertionError('Missing post-drop clicks')
    if not all(r['drop_ok'] and r['click_ok'] and r['held_positions'] >= 2 for r in clicks):
        raise AssertionError('Misplaced drop or click')
    expected = [(name, hz, i, len(path)) for name,hz,path,_ in scenarios()
                for i in range(REPETITIONS if hz == 0 else 1)]
    if [(r['shape'], r['hz'], r['trial'], r['sent']) for r in strokes] != expected:
        raise AssertionError('Missing or reordered stroke')
    if key != 'M':
        check_motion(motion)
        if any(r['click_up_ms'] >= TAIL_LIMIT_MS for r in clicks):
            raise AssertionError('Follow-up click was late')
    print('VERIFIED', key, len(motion), len(clicks), len(strokes), flush=True)
    return [r['injected'] for r in motion]


def validate(lines, runner):
    offsets = [i for i,s in enumerate(lines) if s.startswith('POLICY ')]
    markers = [lines[i].split() for i in offsets]
    if ''.join(row[1] for row in markers) != order(runner):
        raise AssertionError('Not all binaries completed')
    if len({row[3] for row in markers}) != 1:
        raise AssertionError('Trace mismatch')
    offsets.append(len(lines))
    cases = [validate_case(m[1], lines[a+1:b]) for m,a,b in zip(markers, offsets, offsets[1:])]
    if any(case != cases[0] for case in cases[1:]):
        raise AssertionError('Replay counts differed')


if __name__ == '__main__':
    if sys.argv[1:] == ['verify']:
        validate(Path('timing.log').read_text(encoding='utf-8-sig').splitlines(), os.environ['POLICY_RUNNER'])
    elif not sys.argv[1:]:
        run()
    else:
        raise ValueError('Unexpected arguments')
