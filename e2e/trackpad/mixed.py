"""Observe left-button state when a second input device pans during a drag."""

import re
import subprocess

from bounds import PROFILES
from cases import DOWN, HOVER, LEFT, MOVE, UP, frame, matches, measure

DRAG_Y = 510
START, MID, END = (240, DRAG_Y), (360, DRAG_Y), (480, DRAG_Y)
PAD_X = 240
TIMEOUT_SECONDS = 5


def held():
    state = subprocess.check_output(["xinput", "--query-state", "Virtual core XTEST pointer"],
                                    text=True, timeout=TIMEOUT_SECONDS)
    button, = re.findall(rf"button\[{LEFT}\]=(up|down)\b", state)
    return button == "down"


def gestures():
    def pad(action, y):
        return f"pad,{action},0,{PAD_X},{y}"

    pan = [pad(DOWN, 590), pad(MOVE, 660), pad(MOVE, 730), pad(UP, 730)]
    drag = [frame("mouse", HOVER, START), frame("mouse", DOWN, START),
            frame("mouse", MOVE, MID), frame("mouse", MOVE, END), frame("mouse", UP, END)]
    yield "drag control", drag
    yield "pan during drag", [*drag[:3], *pan, *drag[3:]]
    yield "click after pan during drag", [frame("mouse", DOWN, END), frame("mouse", UP, END)]


def mixed_inputs(suite, peer):
    if (suite.api, suite.density, peer) not in PROFILES:
        return
    if held():
        raise AssertionError("Left button already down before calibration")
    for case, sequence in gestures():
        event = measure(sequence)
        event["held"] = held()
        if case == "pan during drag":
            ok = event["drag"] and event["down"].count(LEFT) == event["up"].count(LEFT) == 1
        else:
            ok = matches("drag" if case == "drag control" else "click", event)
        passed = ok and not event["held"]
        suite.record("mixed " + case, "PASS" if passed else "FAIL", event)
        if case == "drag control" and not passed:
            raise AssertionError("Unusable mouse drag control")
