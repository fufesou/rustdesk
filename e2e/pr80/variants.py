"""Compare packaged viewers against the same two-variant cursor message."""

from dataclasses import replace
import math

from assertions import PIXEL_ERROR, check_cursor, measured_dpr, resize_default
from desktop import wait_for
from fixture import MARKERS, make_cursor
from matrix import LEGACY_MAC
from protocol import DUAL_CURSOR_ID, REPLAY_DENSITY, check_click, replay_peer


BASE_DENSITY = 1
OUTER_SHAPE = "custom32"
PHYSICAL_SHAPE = "custom64"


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
    return check_click(peer.mouse_events, start, target, tolerance=tolerance,
                       click=lambda: viewer.xdo("click", 1), wait_for=wait_for)
