"""Drive the packaged RustDesk viewer in a private Windows runner and time its outgoing mouse events."""
import ctypes as c
import json
import math
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

RATES = (125, 250, 1000, 4000, 8000)
SECOND = 1_000_000_000
MS = 1_000_000
SECONDS = 6 if os.environ.get("LONG_TRACE") == "true" else 3
TURNS_PER_SECOND = 9 if os.environ.get("FAST_TRACE") == "true" else 3
MOVE, DOWN, UP = 1, 2, 4
ABSOLUTE, UNMERGED = 0x8000, 0x2000
PIXEL_RANGE = 65536
MIN_HOLD = 0.06
QUIET = 0.25
TIMEOUT = 15
TOLERANCE = 4
TYPE_MASK = 7
MOVE_PACKET, HELD_MOVE, LEFT_DOWN, LEFT_UP = 0, 8, 9, 10
CLOCK = time.perf_counter_ns
REPLAY = os.environ.get("TRACE_REPLAY") == "true"


def trace_path(hz, drag):
    return Path(os.environ["RUNNER_TEMP"]) / f"synthetic-{hz}-{int(drag)}.json"


class Mouse(c.Structure):
    _fields_ = [("x", c.c_int32), ("y", c.c_int32), ("data", c.c_uint32),
                ("flags", c.c_uint32), ("time", c.c_uint32), ("extra", c.c_size_t)]


class Input(c.Structure):
    _fields_ = [("kind", c.c_uint32), ("mouse", Mouse)]


class Driver:
    def __init__(self, unmerged):
        user = c.WinDLL("user32", use_last_error=True)
        if not user.SetProcessDPIAware():
            raise c.WinError(c.get_last_error())
        self.size = [user.GetSystemMetrics(i) for i in (0, 1)]
        self.flags = MOVE | ABSOLUTE | (UNMERGED if unmerged else 0)
        self.send = user.SendInput
        self.send.argtypes = (c.c_uint, c.POINTER(Input), c.c_int)
        self.send.restype = c.c_uint
        self.event = Input()
        self.ptr = c.byref(self.event)

    def emit(self, flags, point=(0, 0)):
        for value, limit in zip(point, self.size):
            if not 0 <= value < limit:
                raise ValueError(f"Point {point} outside {self.size}")
        row = self.event.mouse
        row.flags = flags
        row.x, row.y = (int((v + 0.5) * PIXEL_RANGE / n) for v, n in zip(point, self.size))
        if self.send(1, self.ptr, c.sizeof(Input)) != 1:
            raise c.WinError(c.get_last_error())

    def move(self, point):
        self.emit(self.flags, point)


def circle(points, fraction):
    left, right = points
    center = [(a + b) / 2 for a, b in zip(left, right)]
    radius = (right[0] - left[0]) / 3
    angle = math.tau * TURNS_PER_SECOND * fraction
    return round(center[0] + radius * math.cos(angle)), round(center[1] + radius * math.sin(angle))


def pace(hz, emit):
    # Skip missed time slots. A stalled generator must not replay an artificial burst.
    start = CLOCK()
    previous = start
    longest = count = slot = 0
    while slot < SECONDS * hz:
        due = start + slot * SECOND // hz
        now = CLOCK()
        while now < due:
            now = CLOCK()
        slot = (now - start) * hz // SECOND
        if slot >= SECONDS * hz:
            break
        emit(slot / hz)
        longest = max(longest, now - previous)
        previous = now
        count += 1
        slot += 1
    return dict(injected=count, duration_ms=round((CLOCK() - start) / MS, 2),
                max_gap_ms=round(longest / MS, 2))


def drive(case):
    driver = Driver(case["unmerged"])
    points = case["points"]
    driver.move(circle(points, 0))
    time.sleep(MIN_HOLD)
    if case["drag"]:
        driver.emit(DOWN)
    try:
        time.sleep(MIN_HOLD)
        stats = pace(case["hz"], lambda t: driver.move(circle(points, t)))
        stats["stop"] = CLOCK()
        driver.move(points[1])
    finally:
        if case["drag"]:
            driver.emit(UP)
    print(json.dumps(stats))


class Arrivals(list):
    def append(self, item):
        super().append((CLOCK(), *item))


def is_move(row):
    return row[1] & TYPE_MASK == MOVE_PACKET


def matches(row, target):
    return is_move(row) and all(abs(a - b) <= TOLERANCE for a, b in zip(row[2:], target))


def measure(events, stop, target):
    moves = [e for e in events if is_move(e)]
    changed = sum(a[2:] != b[2:] for a, b in zip(moves, moves[1:]))
    buttons = [e for e in events if not is_move(e)]
    after = [e for e in moves if e[0] >= stop]
    release = next((i for i, e in enumerate(events) if e[1] == LEFT_UP), None)
    last_at_up = next((e for e in reversed(events[:release]) if is_move(e)), None)
    return dict(moves=len(moves), changed=changed, post_stop=len(after), buttons=[e[1] for e in buttons],
                final_ok=bool(after and matches(after[-1], target)),
                drop_ok=bool(release is not None and last_at_up and matches(last_at_up, target)),
                tail_ms=round((after[-1][0] - stop) / MS, 2) if after else None,
                up_ms=round((events[release][0] - stop) / MS, 2) if release is not None else None)


def arc_stats(events, start, markers):
    # Phase estimates age during motion. A missing turn makes that estimate ambiguous.
    left, right = markers
    cx, cy = [(a + b) / 2 for a, b in zip(left, right)]
    radius = (right[0] - left[0]) / 3
    phase = longest = 0
    previous = start
    ages = []
    for e in events:
        ts, _, x, y = e
        if ts < start or not is_move(e) or abs(math.hypot(x-cx, y-cy) - radius) > TOLERANCE:
            continue
        phase += math.remainder(math.atan2(y-cy, x-cx) - phase, math.tau)
        longest = max(longest, ts - previous)
        previous = ts
        ages.append((ts - start - phase * SECOND / (math.tau * TURNS_PER_SECOND)) / MS)
    turns = phase / math.tau
    valid = ages and abs(turns - SECONDS * TURNS_PER_SECOND) < 0.25
    ages.sort()
    return dict(turns=round(turns, 2), wire_gap_ms=round(longest/MS, 2),
                phase_p95_ms=round(ages[int(len(ages) * 0.95)], 2) if valid else None)


def wait_quiet(events, stop, target):
    deadline = stop + TIMEOUT * SECOND
    while CLOCK() < deadline:
        if events and events[-1][0] >= stop and CLOCK() - events[-1][0] >= QUIET * SECOND:
            if not any(matches(e, target) for e in events[-10:] if e[0] >= stop):
                time.sleep(0.01)
                continue
            return True
        time.sleep(0.01)
    print("VIEW target timeout", len(events), events[-3:], flush=True)
    return False


def run_case(case, events, target):
    start = len(events)
    result = subprocess.run([sys.executable, __file__, "drive", json.dumps(case)],
                            stdout=subprocess.PIPE, text=True, timeout=TIMEOUT,
                            creationflags=subprocess.CREATE_NO_WINDOW, check=True)
    stats = json.loads(result.stdout)
    stop = stats.pop("stop")
    drained = wait_quiet(events, stop, target)
    trace = events[start:]
    row = measure(trace, stop, target)
    row.update(arc_stats(trace, stop - round(stats["duration_ms"] * MS), case["markers"]))
    expected = [LEFT_DOWN, LEFT_UP] if case["drag"] else []
    valid = (drained and row["moves"] > 1 and row["buttons"] == expected and row["final_ok"]
             and (not case["drag"] or row["drop_ok"]))
    label = {k: case[k] for k in ("drag", "hz", "unmerged")}
    print("VIEW", json.dumps(dict(**label, **stats, **row, valid=valid)), flush=True)
    if REPLAY and valid and not case["unmerged"]:
        with trace_path(case["hz"], case["drag"]).open("x") as out:
            json.dump(trace, out)
    return valid


def exercise(peer, viewer, driver):
    from scene import MARKERS
    from win_surface import calibrate, verify_surface

    peer.connection()
    events = Arrivals()
    peer.mouse_events = events
    target_points = [p for p, _ in MARKERS]
    points = calibrate(viewer, driver)
    print("VIEW calibration", driver.size, points, "seconds", SECONDS, "turns/s", TURNS_PER_SECOND, flush=True)
    for point, target in zip(reversed(points), reversed(target_points)):
        start = len(events)
        driver.move(point)
        viewer.wait_for("calibrated input", lambda: any(matches(e, target) for e in events[start:]))
    time.sleep(QUIET)
    cases = [(hz, drag, False) for hz in RATES for drag in (False, True)]
    if not REPLAY:
        cases.extend((hz, True, True) for hz in (4000, 8000))
    results = []
    for hz, drag, unmerged in cases:
        verify_surface(driver.pid, [*points, circle(points, 0)])
        case = dict(points=points, markers=target_points, hz=hz, drag=drag, unmerged=unmerged)
        results.append(run_case(case, events, target_points[1]))
    print("VIEW summary", sum(results), "/", len(results), flush=True)
    if not all(results):
        raise AssertionError("Mouse endpoint or button order mismatch")


def main():
    import imageio_ffmpeg
    import native_viewer as viewer

    driver = Driver(False)
    viewer.configure()
    password = secrets.token_hex(16)
    binary = Path(os.environ["HOST"])
    with viewer.replay_peer(password, capture_mouse=True, ffmpeg=imageio_ffmpeg.get_ffmpeg_exe()) as peer:
        process = subprocess.Popen([binary, "--connect", viewer.ADDRESS, "--password", password],
                                   cwd=binary.parent, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            driver.pid = process.pid
            exercise(peer, viewer, driver)
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=TIMEOUT)
    if REPLAY:
        # configure() created this disposable profile and refused any existing one.
        profile = Path(os.environ["APPDATA"]) / "RustDesk" / "config"
        profile.rename(profile.with_name("synthetic-viewer-config"))


if __name__ == "__main__":
    if (os.environ.get("GITHUB_REPOSITORY") != "fufesou/rustdesk" or os.name != "nt"
            or os.environ.get("GITHUB_REF_NAME") != "e2e/15843-mouse-moves"
            or os.environ.get("MOTION_RUNNER") != "github-hosted"):
        raise RuntimeError("Only for the isolated Windows test branch")
    if len(sys.argv) > 1:
        drive(json.loads(sys.argv[2]))
    else:
        main()
