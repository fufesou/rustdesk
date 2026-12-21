"""Check the controller changes after the original cases finish for each mode."""

import re

from cases import (CANCEL, DOWN, EVENTS, HOVER, MICRO_MOVE, MOVE, RIGHT, UP,
                   frame, matches, measure, stroke)

LEFT_POINT, RIGHT_POINT = (240, 590), (480, 590)
POSITION_TOLERANCE_PX = 2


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


def mouse_hold_checks(suite):
    for side, point in (("left", LEFT_POINT), ("right", RIGHT_POINT)):
        press = [frame("finger", DOWN, point) + ",hold", frame("finger", UP, point)]
        event = measured_press(press)
        stayed = event["start"] == event["end"] and bool(event["press"])
        clicked = all(at_target(xy, event["start"]) for xy in event["press"])
        ok = matches("right click", event) and stayed and clicked
        suite.record(f"mouse hold {side} keeps cursor", "PASS" if ok else "FAIL", event)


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


def controller_checks(suite, mode):
    if suite.pr != "15650":
        return
    button_transition(suite, mode)
    down = frame("finger", DOWN)
    suite.check(f"{mode} short stationary hold", [down + ",gap", frame("finger", UP)], "click")
    suite.check(f"{mode} cancelled pending tap", [down, frame("finger", CANCEL)], "no click")
    if mode == "touch":
        location_checks(suite)
        return
    suite.check("buttonless scroll cancel", stroke("finger", "up", suite.density, cancel=True),
                "up", target=suite.pr)
    hover = [frame("finger", HOVER, LEFT_POINT), frame("finger", HOVER, RIGHT_POINT)]
    suite.check("hover after buttonless cancel", hover, "move", target=suite.pr)
    mouse_hold_checks(suite)
