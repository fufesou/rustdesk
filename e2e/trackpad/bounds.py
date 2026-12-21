"""Measure touch-mode long presses on a declared pad and outside the remote image."""

from contextlib import ExitStack
import sys

from cases import Comparison, DOWN, HOVER, UP, frame, matches
from followup import LEFT_POINT, RIGHT_POINT, hold_at_target, measured_press, tap_at
import ime
from run import BUILDS, connect, describe_state, setup_device, start_app, start_host

REMOTE_HEIGHT = 800
ANDROID_X = 360
INNER_Y = (500, 700)
MARGINS = {"upper": (ANDROID_X, 180), "lower": (ANDROID_X, 1030)}
KINDS = {"screen": "touch", "primary": "unclassified", "buttonless": "finger", "declared pad": "pad"}


def hold(kind, point):
    # pad normally carries a button in cases.frame(). Use the same registered
    # device with zero buttons to isolate the effect of its device capability.
    down = frame(kind, DOWN, point)
    if kind == "pad":
        down = f"pad,{DOWN},0,{point[0]},{point[1]}"
    return [down + ",hold", frame(kind, UP, point)]


def touch_position(point):
    tap = tap_at(point)
    if not matches("click", tap):
        raise AssertionError(f"Calibration tap did not click at {point}: {tap}")
    return tap["end"]


def margin_positions():
    first, second = INNER_Y
    top, bottom = (touch_position((ANDROID_X, y))[1] for y in INNER_Y)
    if top >= bottom:
        raise AssertionError("Expected distinct Y coordinates inside the Linux image")
    scale = (bottom - top) / (second - first)
    for side, point in MARGINS.items():
        projected = round(top + scale * (point[1] - first))
        if 0 <= projected < REMOTE_HEIGHT:
            raise AssertionError(f"{side} margin is inside the image at {projected}")
        yield side, point, projected


def boundaries(suite):
    pad = hold("pad", RIGHT_POINT)
    hold_at_target(suite, "declared pad hold target", pad)
    hover = frame("pad", HOVER, RIGHT_POINT)
    hold_at_target(suite, "declared pad hold target after hover", [hover, *pad])
    for side, point, projected in margin_positions():
        for label, kind in KINDS.items():
            origin = touch_position(LEFT_POINT)
            event = measured_press(hold(kind, point))
            result = "FAIL" if event["down"] else "PASS"
            suite.record(f"{label} {side} margin hold", result, {
                **event, "origin": origin, "point": point, "projectedY": projected,
            })


def main():
    api, density, peer = sys.argv[1:]
    suite = Comparison("15650", int(api), int(density))
    print(f"::add-mask::{ime.PASSWORD}", flush=True)
    with ExitStack() as resources:
        pad = setup_device(resources, suite)
        monitors = start_host(resources, peer)
        for label in BUILDS:
            suite.label = label
            with ExitStack() as activity:
                try:
                    start_app(activity, suite, "Y")
                    connect(suite.api)
                    boundaries(suite)
                except (RuntimeError, AssertionError):
                    describe_state()
                    raise
            if any(task.poll() is not None for task in [pad, *monitors]):
                raise RuntimeError("The pad, server or X11 event observer stopped")
    if suite.failures:
        raise AssertionError("\n".join(suite.failures))


if __name__ == "__main__":
    main()
