"""Replay Android events and evaluate only the input observed on the X11 receiver."""

import json
import os
from pathlib import Path
import re
import subprocess
import time

from ime import APP, shell

DOWN, UP, MOVE, CANCEL, HOVER, SCROLL = 0, 1, 2, 3, 7, 8
LEFT, RIGHT = 1, 3
CENTER = (360, 590)
MICRO_MOVE = (CENTER[0], CENTER[1] + 1)
DIRECTIONS = {"up": (0, 1, 4), "down": (0, -1, 5), "left": (1, 0, 6), "right": (-1, 0, 7)}
STEPS, STEP_DP = 4, 25
SETTLE_SECONDS = 0.85
EVIDENCE = Path(os.environ["RUNNER_TEMP"]) / "evidence"
EVENTS = EVIDENCE.parent / "xinput.txt"


def broadcast(frames):
    output = shell("am", "broadcast", "--receiver-foreground", "-p", APP,
                   "-a", APP + ".TRACKPAD_TEST", "--es", "frames", frames)
    result = re.search(r'Broadcast completed: result=-1, data="([^"]+)"', output)
    if result:
        return result[1]
    if frames == "ready" and "result=0" in output:
        return None
    raise RuntimeError(f"Replay command failed: {output}")


def frame(kind, action, point=CENTER):
    button = int(kind in {"pad", "unclassified", "mouse"} and action in (DOWN, MOVE))
    return f"{kind},{action},{button},{point[0]},{point[1]}"


def stroke(kind, direction, density, *, cancel=False, interrupt=False):
    dx, dy, _ = DIRECTIONS[direction]
    unit = STEP_DP * density // 160
    sequence = [frame(kind, DOWN)]
    for step in range(1, STEPS + 1):
        end = CENTER[0] + unit * dx * step, CENTER[1] + unit * dy * step
        sequence.append(frame(kind, MOVE, end))
    if not interrupt:
        # End at rest so an inertial tail cannot satisfy the continuity assertion.
        sequence.extend([frame(kind, MOVE, end), frame(kind, CANCEL if cancel else UP, end)])
    return sequence


def pointer():
    position = re.findall(r"^[XY]=(-?\d+)$", subprocess.check_output(
        ["xdotool", "getmouselocation", "--shell"], text=True, timeout=5), re.M)
    if len(position) != 2:
        raise RuntimeError("Missing X11 pointer position")
    return [int(value) for value in position]


def measure(sequence):
    start = pointer()
    offset = EVENTS.stat().st_size
    if broadcast("/".join(sequence)) != "dispatched":
        raise RuntimeError("Android did not finish dispatching the requested gesture")
    time.sleep(SETTLE_SECONDS)
    with EVENTS.open() as stream:
        stream.seek(offset)
        data = stream.read()
    down, up = [], []
    drag = False
    for event in data.split("EVENT type ")[1:]:
        if "(Motion)" in event and re.search(r"buttons: 1\b", event):
            drag = True
        match = re.search(r"\(RawButton(Press|Release)\).*?detail:\s+(\d+)", event, re.S)
        if match:
            (down if match[1] == "Press" else up).append(int(match[2]))
    return {"start": start, "end": pointer(), "down": down, "up": up, "drag": drag}


def tap_matches(expected, event):
    down, up = event["down"], event["up"]
    if expected == "no click":
        return down == up and set(down) <= {4, 5, 6, 7} and not event["drag"]
    if expected == "right click":
        # In touch mode Flutter can also finish the hold with a left release.
        return down == [RIGHT] and up.count(RIGHT) == 1 and set(up) <= {LEFT, RIGHT}
    if expected == "two clicks":
        return down == up == [LEFT, LEFT] and not event["drag"]
    raise ValueError(expected)


def cursor_motion(expected, event):
    if event["down"] or event["up"] or event["start"] == event["end"]:
        return False
    if expected == "move":
        return True
    # Directions name the intended scroll. A primary drag instead follows
    # the physical displacement used by stroke(), with no wheel detents.
    dx, dy, _ = DIRECTIONS[expected.removeprefix("move ")]
    x, y = (b - a for a, b in zip(event["start"], event["end"], strict=True))
    return x * dx + y * dy > abs(x * dy - y * dx)


def matches(expected, event):
    down, up = event["down"], event["up"]
    moved = event["start"] != event["end"]
    if expected == "move" or expected.startswith("move "):
        return cursor_motion(expected, event)
    if expected == "click":
        return down == up == [LEFT] and not event["drag"]
    if expected == "drag":
        return down == up == [LEFT] and event["drag"]
    if expected == "wheel":
        return bool(down) and down == up and set(down) <= {4, 5}
    if expected in ("no click", "right click", "two clicks"):
        return tap_matches(expected, event)
    if expected in DIRECTIONS:
        # Each 100 dp gesture at the default speed produces 6 X11 detents.
        button = DIRECTIONS[expected][2]
        return not moved and len(down) >= STEPS and set(down) == {button} and down == up
    raise ValueError(expected)


class Comparison:
    def __init__(self, pr, api, density):
        self.pr, self.api, self.density = pr, api, density
        self.baseline = {}
        self.failures = []
        self.label = "master"

    def record(self, case, outcome, evidence):
        line = f"{outcome} {self.label} {case}"
        print(line, flush=True)
        if outcome == "FAIL":
            self.failures.append(line)
        with (EVIDENCE / "observations.jsonl").open("a") as log:
            print(json.dumps(dict(build=self.label, case=case, result=outcome, evidence=evidence)), file=log)
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
            print(f"- {line}", file=summary)

    def check(self, case, sequence, expected, *, target=None, probe=False):
        evidence = measure(sequence)
        ok = matches(expected, evidence)
        if self.label == "master":
            self.baseline[case] = ok
            if target == self.pr:
                outcome = "REPRODUCED" if not ok else "FAIL"
            elif target or probe:
                outcome = "PASS" if ok else "GAP"
            else:
                outcome = "PASS" if ok else "FAIL"
        elif ok:
            outcome = "PASS"
        elif self.baseline[case] or target == self.pr or not (target or probe):
            outcome = "FAIL"
        else:
            outcome = "GAP"
        self.record(case, outcome, evidence)

    def scroll(self, kind, target):
        for direction in DIRECTIONS:
            sequence = stroke(kind, direction, self.density)
            if self.pr == "15650" and kind == "unclassified":
                self.check(f"{kind} {direction}", sequence, f"move {direction}")
            else:
                self.check(f"{kind} {direction}", sequence, direction, target=target)

    def legacy_drag(self, name, direction, *, cancel=False):
        if self.pr == "15650":
            sequence = stroke("unclassified", direction, self.density, cancel=cancel)
            self.check(name, sequence, f"move {direction}")
        else:
            sequence = stroke("swipe", direction, self.density, cancel=cancel)
            self.check(name, sequence, direction, target=self.pr)

    def exercise(self):
        def tap(kind):
            return [frame(kind, DOWN), frame(kind, UP)]

        hover = [frame("finger", HOVER, (265, 550)), frame("finger", HOVER, (440, 610))]
        self.check("screen tap", tap("touch"), "click")
        self.check("screen pan", stroke("touch", "left", self.density), "move")
        self.check("finger hover", hover, "move", target=self.pr)
        if self.api >= 34:
            self.check("swipe after hover", stroke("swipe", "up", self.density), "up", target=self.pr)
        # This historical synthetic primary drag differs from the reported Xiaomi swipe.
        self.scroll("unclassified", "15650")
        if self.api >= 34:
            self.scroll("swipe", self.pr)
            self.check("finger click", tap("pad"), "click", probe=True)
            expected = "move left" if self.pr == "15650" else "drag"
            self.check("finger drag", stroke("pad", "left", self.density), expected, probe=self.pr != "15650")
        self.check("mouse click", tap("mouse"), "click")
        self.check("mouse drag", stroke("mouse", "left", self.density), "drag")
        self.check("mouse wheel", [frame("mouse", SCROLL)], "wheel")
        self.check("touch after mouse", tap("touch"), "click", probe=True)
        self.check("touch recovery", tap("touch"), "click")
        if self.pr == "15650" or self.api >= 34:
            self.legacy_drag("cancel", "up", cancel=True)
            self.check("hover after cancel", hover, "move", target=self.pr)

    def after_reconnect(self):
        self.check("mouse after reconnect", [frame("mouse", DOWN), frame("mouse", UP)], "click")
        if self.pr == "15650" or self.api >= 34:
            self.legacy_drag("scroll after reconnect", "right")

    def deferred_presses(self, mode):
        if self.pr != "15650" or self.api < 34:
            return

        def probe(name, sequence, expected):
            self.check(f"{mode} mode {name}", sequence, expected, probe=True)

        down, up = frame("pad", DOWN), frame("pad", UP)
        probe("finger tap", [down, up], "click")
        probe("finger double tap", [down, up + ",double", down, up], "two clicks")
        probe("finger then screen", [down, up + ",gap", frame("touch", DOWN),
                                     frame("touch", UP)], "two clicks")
        probe("finger hold", [down + ",hold", up], "right click")
        probe("finger cancel", [down, frame("pad", CANCEL)], "no click")
        probe("finger jitter", [down, frame("pad", MOVE, MICRO_MOVE),
                                frame("pad", UP, MICRO_MOVE)], "click")
        if mode == "touch":
            probe("finger drag", stroke("pad", "left", self.density), "drag")
            probe("classified swipe", stroke("swipe", "up", self.density), "up")
        probe("mouse hold", [frame("mouse", DOWN) + ",hold", frame("mouse", UP)], "click")
        probe("short classified swipe", [frame("swipe", DOWN), frame("swipe", MOVE, MICRO_MOVE),
                                         frame("swipe", UP, MICRO_MOVE)], "no click")
        probe("short classified cancel", [frame("swipe", DOWN), frame("swipe", MOVE, MICRO_MOVE),
                                          frame("swipe", CANCEL, MICRO_MOVE)], "no click")
        probe("classified without pad capability", stroke("unlisted", "up", self.density), "up")

    def cover_gestures(self, mode):
        if self.pr != "15650":
            return

        def probe(name, sequence, expected):
            self.check(f"{mode} mode {name}", sequence, expected, probe=True)

        # No classification or declared pad ID. Only the primary button differs
        # between the two FINGER inputs. A mouse-tool drag is the control.
        down, up = frame("finger", DOWN), frame("finger", UP)
        probe("buttonless tap", [down, up], "click")
        probe("buttonless hold", [down + ",hold", up], "right click")
        for direction in DIRECTIONS:
            self.check(f"{mode} mode buttonless {direction}", stroke("finger", direction, self.density),
                       direction, target=self.pr)
        probe("primary hold without pad", [frame("unclassified", DOWN) + ",hold",
                                           frame("unclassified", UP)], "right click")
        if mode == "touch":
            probe("primary drag without pad", stroke("unclassified", "left", self.density), "drag")
        probe("mouse tool drag", stroke("mouse", "left", self.density), "drag")
