"""Drive both cross-device handoffs through a real #15650 Android session."""

from contextlib import ExitStack
import json
import os
import sys
import time

import ime
import peer_device as peer
import run
from cases import Comparison, DOWN, MOVE, UP, HOVER, broadcast, frame
from compare_peers import SETTLE_SECONDS, calibration, connect

CONTROLLER_API = 34
VERSION = "1.5.5"
PAD_X = 240
MOUSE_Y = 510
CLICK = (480, 720)
TOLERANCE_PX = 2
MIN_TRAVEL_PX = 10


def pad(action, y):
    return f"pad,{action},0,{PAD_X},{y}"


def gestures(direction):
    pan = [pad(DOWN, 590), pad(MOVE, 660), pad(MOVE, 730), pad(UP, 730)]
    click = [frame("mouse", HOVER, CLICK), frame("mouse", DOWN, CLICK) + ",gap",
             frame("mouse", UP, CLICK)]
    drag = [frame("mouse", HOVER, (240, MOUSE_Y)), frame("mouse", DOWN, (240, MOUSE_Y)),
            frame("mouse", MOVE, (360, MOUSE_Y)), frame("mouse", MOVE, (480, MOUSE_Y)),
            frame("mouse", UP, (480, MOUSE_Y))]
    yield "pan", pan
    yield "click", click
    yield "drag", drag
    if direction == "forward":
        yield "mouse during pan", [*pan[:-1], *click, pan[-1]]
    elif direction == "reverse":
        yield "pan during drag", [*drag[:3], *pan, *drag[3:]]
    else:
        raise ValueError("Unknown handoff direction")


def measure(sequence):
    if not peer.target_focused():
        raise AssertionError("Receiver target not in focus")
    before = peer.events()
    if broadcast("/".join(sequence)) != "dispatched":
        raise AssertionError("Input not dispatched")
    time.sleep(SETTLE_SECONDS)
    after = peer.events()
    if after[:len(before)] != before:
        raise AssertionError("Receiver event buffer lost")
    focused = peer.target_focused()
    if not focused:
        focus = [s for s in peer.shell("dumpsys", "window").splitlines() if "mCurrentFocus=" in s]
        if not run.has_shade(focus):
            raise AssertionError("Unexpected receiver focus loss")
        peer.shell("cmd", "statusbar", "collapse")
        ime.wait_for("Target did not regain focus after notification shade", peer.target_focused)
    return after[len(before):], not focused


def endpoints(events):
    return [(row[0], int(row[1]), int(row[2])) for row in map(str.split, events)
            if row[0] in ("DOWN", "UP")]


def valid_control(name, points):
    if [p[0] for p in points] != ["DOWN", "UP"]:
        return False
    dx = abs(points[0][1] - points[1][1])
    dy = abs(points[0][2] - points[1][2])
    if name == "pan":
        return dx <= TOLERANCE_PX and dy > MIN_TRAVEL_PX
    if name == "drag":
        return dx > MIN_TRAVEL_PX and dy <= TOLERANCE_PX
    return dx <= TOLERANCE_PX and dy <= TOLERANCE_PX


def matches(name, points, controls):
    if name in ("pan", "click", "drag"):
        return valid_control(name, points)
    if name == "mouse during pan":
        expected = controls["pan"] + controls["click"]
    else:
        expected = controls["drag"]
    if len(expected) != len(points):
        return False
    for (kind, x, y), (action, tx, ty) in zip(points, expected, strict=True):
        if kind != action or max(abs(x - tx), abs(y - ty)) > TOLERANCE_PX:
            return False
    return True


def exercise(receiver):
    failures = []
    controls = {}
    for name, sequence in gestures(os.environ["HANDOFF_DIRECTION"]):
        events, shade = measure(sequence)
        points = endpoints(events)
        valid = not shade and not {"CANCEL", "BACK"}.intersection(events)
        ok = valid and matches(name, points, controls)
        control = name in ("pan", "click", "drag")
        if control:
            controls[name] = points
        result = "PASS" if ok else "FAIL"
        row = dict(case=name, build=receiver, result=result, events=events, shade=shade)
        print(json.dumps(row), flush=True)
        with (ime.TEMP / "evidence/handoff.jsonl").open("a") as stream:
            print(json.dumps(row), file=stream)
        if not ok:
            failures.append(name)
        if control and not ok:
            raise AssertionError("Unusable control for " + name)
    if failures:
        raise AssertionError(", ".join(failures))


def test_session(resources, receiver):
    peer.prepare_receiver(VERSION)
    calibration()
    peer.shell("am", "start", "-W", "-n", ime.APP + "/.MainActivity")
    port = peer.share(VERSION)
    suite = Comparison("15650", CONTROLLER_API, ime.DENSITY)
    suite.label = "candidate"
    device = run.setup_device(resources, suite)
    run.start_app(resources, suite, "Y")
    if broadcast("ready") != "touchpad":
        raise AssertionError("A separate pad device is required for mixed input")
    connect(port)
    exercise(receiver)
    if device.poll() is not None:
        raise AssertionError("Virtual pad stopped")


if __name__ == "__main__":
    print(f"::add-mask::{ime.PASSWORD}", flush=True)
    with ExitStack() as resources:
        peer.boot(resources)
        try:
            test_session(resources, sys.argv[1])
        except (AssertionError, RuntimeError):
            print("Receiver controls", list(peer.labels()), flush=True)
            print("Listening", peer.listening(), "Target focused", peer.target_focused())
            raise
