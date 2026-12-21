"""Observe #17745 and master in a foreground Android accessibility target."""

import time

from cases import broadcast
from ime import shell, wait_for

CONTINUING_STROKES_API = 26
SETTLE = 0.65
DOWN, UP, MOVE, CANCEL = "0", "1", "2", "3"
CHECKS = (
    ("normal pan", "valid", "pan"),
    ("open pan", "interrupt", "open"),
    ("replace interrupted pan", "restart", "pan"),
    ("orphan update", "orphan", "none"),
    ("orphan end", "extra-end", "none"),
    ("interrupt before first move", "extra-start-break", "none"),
    ("pan after idle interrupt", "valid", "pan"),
    ("interrupt active pan", "extra-live-break", "release"),
    ("update after interrupt", "extra-update", "none"),
    ("end after interrupt", "extra-end", "none"),
    ("pan after interrupt", "valid", "pan"),
    ("normal mouse drag", "extra-mouse", "drag"),
    ("mouse drag across interrupt", "extra-mouse-break", "drag"),
    ("open pan before mouse drag", "interrupt", "open"),
    ("mouse drag replacing pan", "extra-mouse", "replacement"),
    ("idle pan interrupt after mouse drag", "extra-start-break", "none"),
    ("open pan before interrupted mouse drag", "interrupt", "open"),
    ("interrupt mouse drag replacing pan", "extra-mouse-break", "replacement"),
)


def observed_events(command):
    if broadcast("receiver-" + command) != "sent":
        raise RuntimeError(f"Failed to dispatch {command}")
    time.sleep(SETTLE)
    result = broadcast("receiver-read")
    if not result.startswith("touches-"):
        raise RuntimeError(f"Could not observe {command}")
    values = result.removeprefix("touches-").strip(",")
    return values.split(",") if values else []


def expected_events(kind, events, api):
    if kind == "none" or (kind in ("open", "release") and api < CONTINUING_STROKES_API):
        return not events
    if kind == "open":
        return DOWN in events and MOVE in events and UP not in events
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


def split_receiver_checks(suite, service, shade_open):
    shell("settings", "put", "secure", "enabled_accessibility_services", service)
    shell("settings", "put", "secure", "accessibility_enabled", "1")
    wait_for("Receiver unavailable", lambda: broadcast("receiver-init") == "listening")
    time.sleep(SETTLE)
    for name, command, kind in CHECKS:
        events = observed_events(command)
        panel = shade_open()
        ok = not panel and expected_events(kind, events, suite.api)
        outcome = "PASS" if ok else "FAIL"
        if suite.label == "master" and not ok:
            outcome = "REPRODUCED"
        suite.record(name, outcome, {"events": events, "shade": panel})
        if panel:
            shell("cmd", "statusbar", "collapse")
            wait_for("Panel still open", lambda: not shade_open())
    shell("settings", "put", "secure", "enabled_accessibility_services", '""')
