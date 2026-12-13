"""Compare packaged viewers against the same two-variant cursor message."""

from dataclasses import replace
import math

from assertions import PIXEL_ERROR, check_cursor, measured_dpr, resize_default
from desktop import wait_for
from fixture import MARKERS, make_cursor
from matrix import LEGACY_MAC
from protocol import DUAL_CURSOR_ID, REPLAY_DENSITY, replay_peer


BASE_DENSITY = 1
OUTER_SHAPE = "custom32"
PHYSICAL_SHAPE = "custom64"
MOVE = 0
MOUSE_KIND_BITS = 3
LEFT = 1 << MOUSE_KIND_BITS
LEFT_DOWN = LEFT | 1
LEFT_UP = LEFT | 2


def dual_sources():
    outer = make_cursor(OUTER_SHAPE, BASE_DENSITY)
    physical = replace(make_cursor(PHYSICAL_SHAPE, BASE_DENSITY),
                       hotspot=tuple(coordinate * REPLAY_DENSITY for coordinate in outer.hotspot))
    return outer, physical


def dual_image(run):
    viewer, case = run.viewer, run.case
    outer, physical = dual_sources()
    modern = case.controller == "pr"
    shape, source = (PHYSICAL_SHAPE, physical) if modern else (OUTER_SHAPE, outer)
    legacy = case.host == LEGACY_MAC
    if legacy:
        # 1.4.9 sends points. Original and zoomed views follow the 2x backing pixels.
        shape = OUTER_SHAPE
        source = make_cursor(shape, REPLAY_DENSITY) if case.view == "original" or case.zoom else outer
    with replay_peer(run.password, capture_mouse=True, legacy_mac=legacy) as peer:
        window = run.start_viewer(case)
        resize_default(viewer, window, case)
        wire = peer.show_variants(outer=outer, physical=physical)
        if legacy and (wire["outer"]["density"] or wire["high_resolution"] is not None):
            raise AssertionError("Legacy macOS must send only the logical cursor, without density")
        snapshot, cursor = check_cursor(viewer, case, window, source=source, shape=shape, evidence=run.evidence)
        if modern:
            # The viewer replaces a 1.4.9 handle with a content ID.
            cursor["controller_dpr"] = measured_dpr(viewer, None if legacy else DUAL_CURSOR_ID)
        return {"cursor": cursor, "wire": wire, "input": protocol_click(viewer, peer, snapshot)}


def protocol_click(viewer, peer, snapshot):
    target = MARKERS[1][0]
    point = snapshot.screen_point(target)
    tolerance = math.ceil(PIXEL_ERROR / snapshot.ratio)
    start = len(peer.mouse_events)
    viewer.xdo("mousemove", *point)

    def moved():
        positions = [(x, y) for mask, x, y in peer.mouse_events[start:] if mask == MOVE]
        if positions and all(abs(actual - expected) <= tolerance for actual, expected in zip(positions[-1], target)):
            return positions[-1]
        return None

    position = wait_for(f"The protocol peer did not receive motion to {target}", moved)
    start = len(peer.mouse_events)
    viewer.xdo("click", 1)
    buttons = wait_for("The protocol peer did not receive a left-button release",
                       lambda: observed_click(peer.mouse_events[start:], position))
    assert [event["mask"] for event in buttons] == [LEFT_DOWN, LEFT_UP], buttons
    assert all(abs(event["x"] - target[0]) <= tolerance and abs(event["y"] - target[1]) <= tolerance
               for event in buttons), buttons
    return buttons


def observed_click(events, position):
    buttons = []
    for mask, x, y in events:
        if mask == MOVE:
            position = (x, y)
        elif mask in (LEFT_DOWN, LEFT_UP):
            buttons.append({"mask": mask, "x": position[0], "y": position[1]})
    return buttons if buttons and buttons[-1]["mask"] == LEFT_UP else None
