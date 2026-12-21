"""Compare Android controllers against unmodified released Android receivers."""

from contextlib import ExitStack
import json
import sys
import time

import ime
import peer_device as peer
import run
from cases import Comparison, DOWN, UP, broadcast, frame
from followup import LEFT_POINT, RIGHT_POINT

API = 31
SETTLE_SECONDS = 1.8
PROFILE = (
    ("touch tap", "touch", LEFT_POINT, "CLICK"),
    ("touch hold", "touch", RIGHT_POINT, "LONG_PRESS"),
    ("buttonless tap", "finger", LEFT_POINT, "CLICK"),
    ("buttonless hold", "finger", RIGHT_POINT, "LONG_PRESS"),
    ("buttonless hold repeated", "finger", LEFT_POINT, "LONG_PRESS"),
    ("primary finger hold", "unclassified", RIGHT_POINT, "LONG_PRESS"),
)


def connect(port):
    # Only the controller emulator sees the standard direct-connect port.
    ime.adb("reverse", f"tcp:{ime.PORT}", f"tcp:{port}")
    uri = f"rustdesk://connection/new/{ime.HOST}?password={ime.PASSWORD}"
    ime.shell("am", "start", "-W", "-a", "android.intent.action.VIEW", "-d", uri,
              "-n", ime.APP + "/.MainActivity")
    run.disconnect_point(API)
    peer.open_target()
    time.sleep(SETTLE_SECONDS)


def calibration():
    peer.open_target()
    offset = len(peer.events())
    peer.shell("input", "tap", *map(str, LEFT_POINT))
    x, y = map(str, RIGHT_POINT)
    peer.shell("input", "swipe", x, y, x, y, "750")
    peer.shell("input", "keyevent", "KEYCODE_BACK")
    time.sleep(SETTLE_SECONDS)
    observed = peer.events()[offset:]
    print("Receiver calibration", observed, flush=True)
    if [v.split()[0] for v in observed] != [
            "DOWN", "UP", "CLICK", "DOWN", "LONG_PRESS", "UP", "BACK"]:
        raise AssertionError("Local target cannot distinguish a click, a hold and Back")


def sample(kind, point, expected):
    if not peer.target_focused():
        raise AssertionError("Receiver target not focused")
    before = peer.events()
    down = frame(kind, DOWN, point)
    if expected == "LONG_PRESS":
        down += ",hold"
    if broadcast(down + "/" + frame(kind, UP, point)) != "dispatched":
        raise AssertionError("Controller failed to dispatch gesture")
    time.sleep(SETTLE_SECONDS)
    after = peer.events()
    if after[:len(before)] != before or not peer.target_focused():
        raise AssertionError("The observation window or target was lost")
    return after[len(before):]


def observe(suite, version):
    for name, kind, point, expected in PROFILE:
        events = sample(kind, point, expected)
        actions = [event.split()[0] for event in events]
        wanted = ["DOWN", "UP", "CLICK"] if expected == "CLICK" else ["DOWN", "LONG_PRESS", "UP"]
        result = "PASS" if actions == wanted else "FAIL"
        row = dict(case=name, build=suite.label, peer=version, result=result, events=events)
        print(json.dumps(row), flush=True)
        with (ime.TEMP / "evidence/android-peer.jsonl").open("a") as stream:
            print(json.dumps(row), file=stream)
        if result == "FAIL":
            suite.failures.append(suite.label + " " + name)


def compare(resources, version):
    peer.prepare_receiver(version)
    calibration()
    peer.shell("am", "start", "-W", "-n", ime.APP + "/.MainActivity")
    port = peer.share(version)
    suite = Comparison("15650", API, ime.DENSITY)
    pad = run.setup_device(resources, suite)
    for label in run.BUILDS:
        suite.label = label
        with ExitStack() as session:
            print("Connecting", label, "to Android", version, flush=True)
            run.start_app(session, suite, "Y")
            connect(port)
            observe(suite, version)
            if pad.poll() is not None:
                raise AssertionError("Virtual pad stopped")
    if suite.failures:
        raise AssertionError(", ".join(suite.failures))


if __name__ == "__main__":
    print(f"::add-mask::{ime.PASSWORD}", flush=True)
    with ExitStack() as resources:
        peer.boot(resources)
        try:
            compare(resources, sys.argv[1])
        except (AssertionError, RuntimeError):
            print("Receiver controls", list(peer.labels()), flush=True)
            print("Listening", peer.listening(), "Target focused", peer.target_focused())
            raise
