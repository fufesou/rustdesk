"""Check a held drag across Linux outputs, then route it to a second real window."""

import json

import message_pb2 as proto

from assertions import GEOMETRY_ERROR, Scene, await_view_style, connect, shape_pixels, validate_raster
from desktop import wait_for
from protocol import REPLAY_IDS, cursor_data, replay_peer
from scene import HOST_SIZE, MARKERS, PORT, make_cursor, video_markers
from x11 import cursor_image, frame


SECOND = "127.0.0.2"
DENSITY = 2
WINDOW_SIZE = (925, 690)
LEFT, RIGHT = (10, 55), (1100, 55)
SHAPE = "custom64"
DRAG, PRESS, RELEASE = 8, 9, 10
POSITION_ERROR = 4


def displays():
    width, height = HOST_SIZE
    return [proto.DisplayInfo(name="Primary", width=width, height=height, online=True, scale=1),
            proto.DisplayInfo(name="HiDPI", x=width, width=width, height=height, online=True, scale=DENSITY)]


def open_windows(run, origin):
    viewer, binary = run.viewer, run.binaries[run.case.controller]
    address = f"{SECOND}:{PORT}"
    viewer.configure(run.password, texture_render=True)
    viewer.peer_options(run.case)
    viewer.peer_options(run.case, address=address)
    binding = {"action": "switch_display_all", "mods": ["primary", "shift"], "key": "k"}
    with (viewer.config / "RustDesk_local.toml").open("a") as settings:
        shortcuts = {"enabled": True, "bindings": [binding]}
        settings.write(f"keyboard-shortcuts = '{json.dumps(shortcuts)}'\n")
    first = connect(viewer, binary, run.password)
    viewer.fit_window(first, WINDOW_SIZE, LEFT)
    initial = await_view_style(viewer, first, run.case.view)
    for point, _ in MARKERS:
        viewer.xdo("mousemove", "--sync", *initial.screen_point(point))
    wait_for("No input on the first display", lambda: bool(origin.mouse_events))
    viewer.xdo("key", "--delay", 80, "ctrl+shift+k")
    wait_for("The viewer did not request both outputs", lambda: sorted(origin.streaming) == [0, 1])
    second = connect(viewer, binary, run.password, address=address, shared_session=True)
    viewer.fit_window(second, WINDOW_SIZE, RIGHT)
    viewer.xdo("windowactivate", "--sync", first)
    left = wait_for("Missing 1x output in All Displays", lambda: primary_scene(viewer, first))
    right = wait_for("Missing second window", lambda: viewer.visible_frame(second))
    return left, Scene(*right)


def primary_scene(viewer, window):
    box = viewer.window_bounds(window)
    image = frame(viewer.display, box)
    # The two captures have matching pixels but occupy different logical widths.
    primary_width = round(image.width * DENSITY / (1 + DENSITY))
    points = video_markers(image.crop((0, 0, primary_width, image.height)))
    if points:
        scene = Scene(box, image, points)
        if abs(scene.ratio - primary_width / HOST_SIZE[0]) <= GEOMETRY_ERROR:
            return scene


def native(viewer, source, density):
    expected = tuple(side // density for side in source.image.size)
    last = None

    def matching():
        nonlocal last
        last = cursor_image(viewer.display)
        if last.image.size == expected and all(shape_pixels(last, SHAPE)):
            validate_raster(last, source, SHAPE, 1 / density)
            return last.evidence()

    try:
        return wait_for(f"Expected a {density}x display's {expected} cursor", matching)
    except AssertionError as error:
        raise AssertionError(f"{error}, last raster {last.evidence()}") from error


def movement(events, index, target, *, mask):
    for event in events[index:]:
        if event[0] == mask and max(abs(a - b) for a, b in zip(event[1:], target)) <= POSITION_ERROR:
            return event


def mixed_drag(run):
    outputs = displays()
    viewer = run.viewer
    origin = run.resources.enter_context(replay_peer(run.password, capture_mouse=True, displays=outputs))
    destination = run.resources.enter_context(replay_peer(run.password, address=SECOND, displays=outputs[1:]))
    left, right = open_windows(run, origin)
    source = make_cursor(SHAPE, 1)
    # Unknown bitmap density makes the Linux viewer use the display under the pointer.
    for peer in (origin, destination):
        peer.connection().send(cursor_data=cursor_data(REPLAY_IDS[SHAPE], source, 0))
    start, end = [point for point, _ in MARKERS]
    target = (HOST_SIZE[0] + end[0] // DENSITY, end[1] // DENSITY)

    def move(scene, marker, *, expected=None, mask=DRAG):
        target = expected or marker
        index = len(origin.mouse_events)
        viewer.xdo("mousemove", "--sync", *scene.screen_point(marker))
        return wait_for(f"No movement with mask {mask} at {target}",
                        lambda: movement(origin.mouse_events, index, target, mask=mask))

    move(left, start, mask=0)
    before = native(viewer, source, 1)
    index = len(origin.mouse_events)
    viewer.xdo("mousedown", 1)
    try:
        wait_for("Missing remote press", lambda: any(e[0] == PRESS for e in origin.mouse_events[index:]))
        move(left, end)
        crossed = move(left, target)
        held = native(viewer, source, DENSITY)
        back = move(left, start)
        returned = native(viewer, source, 1)
        viewer.xdo("mousemove", "--sync", *right.screen_point(start))
        routed = move(right, end, expected=target)
        # During an X11 grab the cursor can stay with the original window until release.
        grabbed = cursor_image(viewer.display).evidence()
        if any(e[0] == RELEASE for e in origin.mouse_events[index:]):
            raise AssertionError("The press ended before the routed drag")
    finally:
        viewer.xdo("mouseup", 1)
    wait_for("Missing remote release", lambda: any(e[0] == RELEASE for e in origin.mouse_events[index:]))
    after = native(viewer, source, DENSITY)
    return {"input": [crossed, back, routed], "view_scales": [left.scales, right.scales],
            "before": before, "held_hidpi": held, "returned": returned,
            "grabbed": grabbed, "destination_cursor": after}
