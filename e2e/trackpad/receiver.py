"""Observe #17745 and master in a foreground Android accessibility target."""

import time

from cases import broadcast
from ime import APP, shell, wait_for

CONTINUING_STROKES_API = 26
SETTLE = 0.65
DOWN, UP, MOVE, CANCEL = "0", "1", "2", "3"
WITHOUT_START = ("orphan", "extra-end", "extra-update")
CALIBRATION_POINT = ("330", "560")
START = (330, 560)
PAN_END = (330, 480)
POINTER = (490, 640)
DRAG_END = (410, 640)
TRANSITIONS = (
    ("mouse press after moving away from open pan", "extra-pan-press"),
    ("interrupt open pan at last update", "extra-pan-control"),
    ("interrupt open pan after pointer motion", "extra-pan-hover"),
    ("pan during mouse drag", "extra-mouse-pan"),
)
CHECKS = (
    ("open pan before mouse drag", "interrupt", "open"),
    ("mouse drag replacing pan", "extra-mouse", "replacement"),
    ("idle pan interrupt after mouse drag", "extra-start-break", "none"),
    ("open pan before interrupted mouse drag", "interrupt", "open"),
    ("interrupt mouse drag replacing pan", "extra-mouse-break", "replacement"),
    ("open pan", "interrupt", "open"),
    ("replace interrupted pan", "restart", "pan"),
    ("orphan update", "orphan", "none"),
    ("interrupt before first move", "extra-start-break", "none"),
    ("pan after idle interrupt", "valid", "pan"),
    ("interrupt active pan", "extra-live-break", "release"),
    ("update after interrupt", "extra-update", "none"),
    ("end after interrupt", "extra-end", "none"),
    ("pan after interrupt", "valid", "pan"),
    ("normal mouse drag", "extra-mouse", "drag"),
    ("mouse drag across interrupt", "extra-mouse-break", "drag"),
    # On master an orphan end can leave a slow shade animation. Never
    # follow it with a deliberately unfinished gesture on that screen.
    ("normal pan", "valid", "pan"),
    ("orphan end", "extra-end", "none"),
)


def observed_events(command, shade_open, elapsed):
    if broadcast("receiver-" + command) != "sent":
        raise RuntimeError(f"Failed to dispatch {command}")
    time.sleep(SETTLE)
    panel = shade_open()
    # On master an orphan can dispatch a swipe timed from a previous START.
    # Preserve the early shade observation and let that swipe finish before
    # returning to the app or starting a different measurement.
    if elapsed:
        time.sleep(elapsed + SETTLE)
        panel = shade_open() or panel
    result = broadcast("receiver-read")
    if not result.startswith("touches-"):
        raise RuntimeError(f"Could not observe {command}")
    values = result.removeprefix("touches-").strip(",")
    return (values.split(",") if values else []), panel


def has_shade(focus):
    # On Android 10 the expanded notification panel owns the StatusBar window.
    return any("NotificationShade" in line or " StatusBar}" in line for line in focus)


def restore_focus():
    def app_focused():
        focus = [line for line in shell("dumpsys", "window").splitlines()
                 if "mCurrentFocus=" in line]
        if has_shade(focus):
            shell("cmd", "statusbar", "collapse")
        return any(APP in line for line in focus)

    wait_for("Gesture target did not regain focus", app_focused)


def calibrate_target():
    restore_focus()
    shell("input", "tap", *CALIBRATION_POINT)

    def received_tap():
        value = broadcast("receiver-read")
        return value.startswith("touches-0,") and value.endswith(",1,")

    wait_for("The Android target did not receive the calibration tap", received_tap)
    print("The foreground target received a local DOWN and UP", flush=True)


def expected_events(kind, events, api):
    if kind == "none" or (kind in ("open", "release") and api < CONTINUING_STROKES_API):
        return not events
    if kind == "open":
        return DOWN in events and MOVE in events and UP not in events and CANCEL not in events
    if kind == "replacement":
        # The previous pan can end or be cancelled before the new mouse DOWN.
        if DOWN not in events:
            return False
        return expected_events("drag", events[events.index(DOWN):], api)
    completed = DOWN in events and MOVE in events and events[-1] == UP
    if kind == "drag":
        return completed and events.count(DOWN) == 1 and CANCEL not in events
    if kind in ("pan", "release"):
        return completed
    raise ValueError(kind)


def read_points(events):
    raw = broadcast("receiver-points")
    if not raw.startswith("points-"):
        raise RuntimeError("Touch coordinates unavailable")
    samples = [tuple(map(int, row.split(":")))
               for row in raw.removeprefix("points-").strip(",").split(",") if row]
    if [str(action) for action, x, y in samples] != events:
        raise RuntimeError("The target was still receiving events during measurement")
    return samples


def transition_matches(command, points, api):
    edges = [(str(action), (x, y)) for action, x, y in points if str(action) != MOVE]
    movement = any(str(action) == MOVE for action, x, y in points)
    if command == "extra-mouse-pan":
        return movement and edges == [(DOWN, START), (UP, DRAG_END)]
    expected = []
    if api >= CONTINUING_STROKES_API:
        if not movement:
            return False
        expected = [(DOWN, START), (UP, PAN_END)]
    if command == "extra-pan-press":
        expected += [(DOWN, POINTER), (UP, POINTER)]
    if not expected:
        return not points
    return edges == expected


def check_transitions(suite, shade_open):
    for name, command in TRANSITIONS:
        restore_focus()
        start = time.monotonic()
        events, panel = observed_events(command, shade_open, 0)
        points = read_points(events)
        ok = not panel and transition_matches(command, points, suite.api)
        failure = "REPRODUCED" if suite.label == "master" else "FAIL"
        suite.record(name, "PASS" if ok else failure,
                     {"events": events, "shade": panel, "points": points})
        # Master leaves the interrupted stroke pressed. Release it after
        # measuring so it cannot cancel the next independent observation.
        if suite.label == "master" and command in ("extra-pan-control", "extra-pan-hover"):
            observed_events("extra-end", shade_open, time.monotonic() - start)


def split_receiver_checks(suite, service, shade_open):
    shell("settings", "put", "secure", "enabled_accessibility_services", service)
    shell("settings", "put", "secure", "accessibility_enabled", "1")
    wait_for("Receiver unavailable", lambda: broadcast("receiver-init") == "listening")
    time.sleep(SETTLE)
    calibrate_target()
    opened_at = time.monotonic()
    for name, command, kind in CHECKS:
        now = time.monotonic()
        if command not in WITHOUT_START and command != "extra-start-break":
            opened_at = now
        events, panel = observed_events(command, shade_open, now - opened_at)
        ok = not panel and expected_events(kind, events, suite.api)
        outcome = "PASS" if ok else "FAIL"
        if suite.label == "master" and not ok and name not in ("normal pan", "normal mouse drag"):
            outcome = "REPRODUCED"
        suite.record(name, outcome, {"events": events, "shade": panel})
        if panel:
            restore_focus()
    check_transitions(suite, shade_open)
    shell("settings", "put", "secure", "enabled_accessibility_services", '""')
