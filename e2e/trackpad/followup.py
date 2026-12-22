"""Check the controller changes after the original cases finish for each mode."""

import re

from cases import (CANCEL, CENTER, DOWN, EVENTS, HOVER, LEFT, MICRO_MOVE, MOVE, RIGHT, UP,
                   frame, matches, measure, stroke)

LEFT_POINT, RIGHT_POINT = (240, 590), (480, 590)
POSITION_TOLERANCE_PX = 2
ANDROID_PRIMARY, ANDROID_SECONDARY = 1, 2


def measured_press(sequence):
    offset = EVENTS.stat().st_size
    result = measure(sequence)
    with EVENTS.open() as events:
        events.seek(offset)
        data = events.read()
    points = set()
    for event in data.split("EVENT type ")[1:]:
        if "(ButtonPress)" not in event or not re.search(rf"detail:\s+{RIGHT}\b", event):
            continue
        pos = re.search(r"root:\s+([\d.]+)/([\d.]+)", event)
        if pos:
            points.add(tuple(round(float(v)) for v in pos.groups()))
    return {**result, "press": sorted(points)}


def tap_at(point):
    return measure([frame("touch", DOWN, point), frame("touch", UP, point)])


def at_target(actual, target):
    return all(abs(a - b) <= POSITION_TOLERANCE_PX for a, b in zip(actual, target, strict=True))


def hold_at_target(suite, name, sequence):
    right_tap, left_tap = tap_at(RIGHT_POINT), tap_at(LEFT_POINT)
    target, origin = right_tap["end"], left_tap["end"]
    calibrated = matches("click", right_tap) and matches("click", left_tap)
    if not calibrated or at_target(origin, target):
        suite.record(name, "FAIL", {"calibration": [right_tap, left_tap]})
        return
    event = measured_press(sequence)
    right = matches("right click", event)
    landed = at_target(event["end"], target)
    clicks = bool(event["press"]) and all(at_target(point, target) for point in event["press"])
    ok = right and landed and clicks
    suite.record(name, "PASS" if ok else "FAIL", {**event, "target": target, "origin": origin})


def location_checks(suite):
    def hold(kind):
        return [frame(kind, DOWN, RIGHT_POINT) + ",hold", frame(kind, UP, RIGHT_POINT)]

    hold_at_target(suite, "touch screen hold target", hold("touch"))
    hold_at_target(suite, "primary finger hold target", hold("unclassified"))
    hold_at_target(suite, "buttonless finger hold target", hold("finger"))
    hover = [frame("finger", HOVER, RIGHT_POINT)]
    hold_at_target(suite, "buttonless finger hold target after hover", hover + hold("finger"))


def button_transition(suite, mode):
    # Use one device ID. Start without a button, then set BUTTON_PRIMARY on MOVE.
    first = frame("finger", DOWN)
    primary = stroke("unclassified", "right", suite.density)
    reverse = stroke("unclassified", "left", suite.density)
    expected = "drag" if mode == "touch" else "move"
    pairs = {
        "on first move": [first, *primary[1:]],
        "after jitter": [first, frame("finger", MOVE, MICRO_MOVE), *reverse[1:]],
        "after scroll start": [first, stroke("finger", "right", suite.density)[1], *primary[2:]],
    }
    for timing, sequence in pairs.items():
        suite.check(f"{mode} primary {timing}", sequence, expected, probe=True)


def button_releases(suite, mode):
    def move(buttons):
        return f"pad,{MOVE},{buttons},{CENTER[0]},{CENTER[1]}"

    both = move(ANDROID_PRIMARY | ANDROID_SECONDARY)
    start = [frame("pad", DOWN), both]
    cancel = frame("pad", CANCEL)
    for label, extra in (("both held", []), ("primary released", [move(ANDROID_SECONDARY)])):
        name = f"{mode} cancel chord {label}"
        event = measure([*start, *extra, cancel])
        balanced = sorted(event["down"]) == sorted(event["up"]) == [LEFT, RIGHT]
        failure = "GAP" if suite.label == "master" else "FAIL"
        suite.record(name, "PASS" if balanced else failure, event)


def cancel_checks(suite, mode):
    if suite.api < 34:
        return

    def probe(name, sequence, expected):
        suite.check(f"{mode} cancel {name}", sequence, expected, probe=True)

    resting = f"pad,{DOWN},0,{CENTER[0]},{CENTER[1]}"
    probe("resting finger", [resting, frame("pad", CANCEL)], "no click")
    stop = [frame("swipe", DOWN) + ",immediate", frame("swipe", CANCEL)]
    probe("stationary classified swipe", stop, "no click")
    held = frame("pad", DOWN) + ",hold"
    probe("held primary", [held, frame("pad", CANCEL)], "click")
    for device in ("pad", "mouse"):
        drag = stroke(device, "left", suite.density, cancel=True)
        probe(f"{device} drag", drag, "drag")
        hover = [frame(device, HOVER, point) for point in (LEFT_POINT, RIGHT_POINT)]
        probe(f"{device} hover after drag", hover, "move")
    button_releases(suite, mode)


def controller_checks(suite, mode):
    button_transition(suite, mode)
    down = frame("finger", DOWN)
    suite.check(f"{mode} short stationary hold", [down + ",gap", frame("finger", UP)], "click")
    suite.check(f"{mode} cancelled pending tap", [down, frame("finger", CANCEL)], "no click")
    cancel_checks(suite, mode)
    if mode == "touch":
        location_checks(suite)
        return
    suite.check("buttonless scroll cancel", stroke("finger", "up", suite.density, cancel=True),
                "up", target="15650")
    hover = [frame("finger", HOVER, LEFT_POINT), frame("finger", HOVER, RIGHT_POINT)]
    suite.check("hover after buttonless cancel", hover, "move", target=suite.pr)
