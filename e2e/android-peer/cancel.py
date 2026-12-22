"""Probe local and Android peer behavior on true pointer cancellation."""

from contextlib import ExitStack
import json
import os
import re
import sys
import time

import ime
import peer_device as peer
import run
from cases import CANCEL, CENTER, DOWN, HOVER, UP, Comparison, broadcast, frame, stroke
from compare_peers import SETTLE_SECONDS, calibration, connect
from followup import LEFT_POINT, RIGHT_POINT

CURRENT = "1.5.5"
CONTROLLER_API = int(os.environ["CONTROLLER_API"])
MODE = os.environ["TOUCH_MODE"]
PAGES = ("Connection", "Share Screen", "Start Service")
MIN_SCROLL_PX = 10


def record(suite, case, observation, valid):
    result = "PASS" if valid else "FAIL"
    row = dict(case=case, build=suite.label, result=result, events=observation, mode=MODE)
    print(json.dumps(row), flush=True)
    with (ime.TEMP / "evidence/cancel.jsonl").open("a") as stream:
        print(json.dumps(row), file=stream)
    if not valid:
        suite.failures.append(f"{suite.label} {case}")


def dispatch(sequence):
    ime.wait_for("Controller window not focused", controller_focused, run.READY_SECONDS)
    if broadcast("/".join(sequence)) != "dispatched":
        raise AssertionError("Input did not reach the activity")
    time.sleep(SETTLE_SECONDS)


def local_pages():
    pages = {}
    for node in ime.screen().iter("node"):
        if node.get("package") != ime.APP:
            continue
        labels = (node.get("text", "") + "\n" + node.get("content-desc", "")).lower().splitlines()
        for page in PAGES:
            if page.lower() not in labels:
                continue
            x, y, right, bottom = map(int, re.findall(r"-?\d+", node.get("bounds")))
            if x < right and y < bottom:
                pages[page] = ((x + right) // 2, (y + bottom) // 2)
    if not set(PAGES[:2]).issubset(pages):
        raise AssertionError("The expected controller tabs are missing")
    return pages


def resting_finger(point):
    x, y = point
    return f"pad,{DOWN},0,{x},{y}"


def local_checks(suite):
    pages = local_pages()
    if "Start Service" in pages:
        raise AssertionError("Wrong initial screen")
    point = pages["Share Screen"]
    press = frame("pad", DOWN, point)
    cancel = frame("pad", CANCEL, point)
    for name, sequence, expected in (
            ("local primary cancel", [press, cancel], False),
            ("local resting cancel", [resting_finger(point), cancel], False),
            ("local primary tap", [press, frame("pad", UP, point)], True)):
        dispatch(sequence)
        after = local_pages()
        opened = "Start Service" in after
        record(suite, name, ["Share Screen" if opened else "Connection"], opened == expected)
        if opened:
            ime.tap(*after["Connection"])
            time.sleep(SETTLE_SECONDS)
            if "Start Service" in local_pages():
                raise AssertionError("Could not return to the Connection tab")


def gestures():
    tap = [frame("touch", DOWN), frame("touch", UP)]
    stop = [frame("swipe", DOWN) + ",immediate", frame("swipe", CANCEL)]
    click = [frame("mouse", HOVER), frame("mouse", DOWN) + ",gap", frame("mouse", UP)]
    yield "mouse control", click, "tap"
    yield "touch tap", tap, "tap"
    yield "fresh touch tap", tap, "tap"
    yield "repeated touch tap", tap, "tap"
    for name, point in (("left touch tap", LEFT_POINT), ("right touch tap", RIGHT_POINT)):
        yield name, [frame("touch", DOWN, point), frame("touch", UP, point)], "tap"
    yield "350 ms touch tap", [tap[0] + ",gap", tap[1]], "tap"
    yield "resting finger cancel", [resting_finger(CENTER), frame("pad", CANCEL)], "quiet"
    yield "stationary classified cancel", stop, "quiet"
    yield "classified scroll", stroke("swipe", "up", ime.DENSITY), "scroll"
    yield "stationary classified cancel after scroll", stop, "quiet"
    yield "primary cancel release", [frame("pad", DOWN), frame("pad", CANCEL)], "release"
    held = frame("pad", DOWN) + ",hold"
    yield "held primary release", [held, frame("pad", UP)], "held"
    yield "held primary cancel", [held, frame("pad", CANCEL)], "held"
    yield "cancel during pad drag", stroke("pad", "left", ime.DENSITY, cancel=True), "drag"
    yield "mouse after cancel", [frame("mouse", DOWN), frame("mouse", UP)], "tap"


def matches(expected, events):
    actions = [v.split()[0] for v in events]
    if expected == "quiet":
        return not events
    if expected == "tap":
        return actions == ["DOWN", "UP", "CLICK"]
    if expected == "held":
        # Check the release. The target independently reports click vs. long press.
        return actions in (["DOWN", "LONG_PRESS", "UP"], ["DOWN", "UP", "CLICK"], ["DOWN", "UP"])
    if actions not in (["DOWN", "UP"], ["DOWN", "UP", "CLICK"]):
        return False
    if expected == "release":
        return True
    x, y = (map(int, item.split()[1:]) for item in events[:2])
    dx, dy = (abs(a - b) for a, b in zip(x, y, strict=True))
    if expected == "scroll":
        return dy > max(MIN_SCROLL_PX, dx)
    if expected == "drag":
        return dx > max(MIN_SCROLL_PX, dy)
    raise ValueError(expected)


def controller_focused():
    windows = ime.shell("dumpsys", "window")
    return any("mCurrentFocus=" in line and ime.APP + "/" in line and ".MainActivity" in line
               for line in windows.splitlines())


def service_record():
    info = peer.shell("dumpsys", "activity", "services", ime.APP)
    return next((line.strip() for line in info.splitlines()
                 if "* ServiceRecord{" in line and "/.InputService}" in line), None)


def restart_input():
    previous = service_record()
    if not previous or not peer.listening():
        raise AssertionError("Expected a running Android receiver")
    peer.shell("settings", "put", "secure", "enabled_accessibility_services", '""')
    ime.wait_for("Receiver service did not unbind", lambda: not service_record())
    peer.shell("settings", "put", "secure", "enabled_accessibility_services", run.SERVICE)
    peer.shell("settings", "put", "secure", "accessibility_enabled", "1")
    active = ime.wait_for("Receiver service did not rebind", service_record)
    if active == previous or not peer.listening():
        raise AssertionError("Receiver service was not replaced cleanly")
    print("Fresh receiver input service", flush=True)


GROUPS = (
    ("touch tap",),
    ("classified scroll", "stationary classified cancel after scroll"),
    ("stationary classified cancel",),
    ("primary cancel release",),
    ("cancel during pad drag", "mouse after cancel"),
    ("resting finger cancel",),
    ("held primary release",),
    ("held primary cancel",),
)

TAP_SEQUENCE = ("fresh touch tap", "mouse control", "touch tap", "repeated touch tap",
                "left touch tap", "right touch tap", "350 ms touch tap")


def selected_groups(version):
    profile = os.environ["PEER_SUITE"]
    if profile in ("local", "touch"):
        return (("stationary classified cancel",),)
    if profile == "full":
        return GROUPS
    if profile != "tap-and-release":
        raise ValueError(profile)
    groups = (TAP_SEQUENCE,)
    if version == CURRENT:
        groups += (("held primary cancel",), ("held primary release",),
                   ("cancel during pad drag", "mouse after cancel"), ("resting finger cancel",))
    return groups


def focus_kind():
    lines = peer.shell("dumpsys", "window").splitlines()
    focuses = [line for line in lines if "mCurrentFocus=" in line]
    # Do not print arbitrary window titles from the receiver.
    classes = {
        "NotificationShade": "shade",
        "com.android.systemui": "system UI",
        "org.rustdesk.test": "touch target",
        ime.APP: "receiver",
        "Launcher": "home",
        "PermissionController": "permissions",
        "null": "no focus",
    }
    known = [kind for key, kind in classes.items() if any(key in line for line in focuses)]
    return " and ".join(known) if known else "other window"


def display_status(label):
    details = peer.shell("dumpsys", "power")
    power = re.search(r"\bmWakefulness=(Awake|Asleep|Dozing|Dreaming)\b", details)
    if power is None:
        raise AssertionError("Unknown receiver power state")
    print("Display check", label, power[1], focus_kind(), flush=True)
    return power[1]


def observe(suite, group):
    probes = {name: (sequence, expected) for name, sequence, expected in gestures()}
    order = group if group == TAP_SEQUENCE else ("mouse control", *group)
    if os.environ["PEER_SUITE"] == "touch":
        order = ("fresh touch tap", *order)
    for name in order:
        if not peer.target_focused():
            raise AssertionError(f"Target lost focus before {name} to {focus_kind()}")
        if display_status("before " + name) != "Awake":
            raise AssertionError("Receiver asleep before " + name)
        before = peer.events()
        sequence, expected = probes[name]
        dispatch(sequence)
        after = peer.events()
        print("Observed", name, after[len(before):], flush=True)
        if display_status("after " + name) != "Awake":
            raise AssertionError("Receiver asleep during " + name)
        if after[:len(before)] != before:
            raise AssertionError("Target events lost during " + name)
        if not peer.target_focused():
            raise AssertionError(f"Target lost focus during {name} to {focus_kind()}")
        observed = after[len(before):]
        valid = matches(expected, observed)
        if name == "fresh touch tap":
            if not valid:
                raise AssertionError("Failed the initial touchscreen control")
            continue
        if name == "mouse control":
            print("Mouse control in", group[0], observed, flush=True)
            if not valid:
                raise AssertionError("Failed remote mouse control in " + group[0])
            if group not in (GROUPS[0], TAP_SEQUENCE):
                continue
        record(suite, name, observed, valid)


def isolated(suite, group, port):
    # Interrupted contacts can remain pressed. Replace the input service,
    # controller and target before the next independent sequence.
    peer.shell("am", "force-stop", peer.TARGET.split("/")[0])
    restart_input()
    with ExitStack() as session:
        run.start_app(session, suite, MODE)
        # Exercise the same local page controls as the full matrix before connecting.
        local_checks(suite)
        display_status("before connection")
        peer.shell("input", "keyevent", "KEYCODE_WAKEUP")
        peer.shell("wm", "dismiss-keyguard")
        connect(port)
        observe(suite, group)


def compare(resources, version):
    peer.prepare_receiver(version)
    calibration()
    peer.shell("am", "start", "-W", "-n", ime.APP + "/.MainActivity")
    port = peer.share(version)
    suite = Comparison("17431", CONTROLLER_API, ime.DENSITY)
    device = run.setup_device(resources, suite)
    for label in reversed(run.BUILDS):
        suite.label = label
        for group in selected_groups(version):
            isolated(suite, group, port)
            if device.poll() is not None:
                raise AssertionError("Virtual pad stopped")
    if suite.failures:
        raise AssertionError(", ".join(suite.failures))


if __name__ == "__main__":
    print(f"::add-mask::{ime.PASSWORD}", flush=True)
    with ExitStack() as stack:
        peer.boot(stack)
        target = sys.argv[1]
        compare(stack, CURRENT if target in ("master", "receiver") else target)
