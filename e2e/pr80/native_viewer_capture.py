"""Measure the installed X11 pointer or the video overlay in the saved screen capture."""

import json
import time

from PIL import Image, ImageChops

from assertions import COLOR_ERROR, PIXEL_ERROR, close, shape_pixels, validate_raster
from desktop import BORDER, POLL_SECONDS, run, wait_for
from scene import ARROW as SHAPE, ARROW_FILL, FRAME_TOLERANCE, MARKERS, MARKER_HALF_SIZE, center, color_bounds, color_mask, make_cursor
from x11 import cursor_image, frame


MARKER, YELLOW = MARKERS[0]
TARGET_GAP = 6
TARGET = (MARKER[0] + MARKER_HALF_SIZE + TARGET_GAP, MARKER[1])
# Leave room on the left for the misplaced overlay and on the right for a 2x arrow.
PANEL_SIZE = (256, 144)
MARKER_IN_PANEL = (168, 56)
START_SIZE = (520, PANEL_SIZE[1])
SETTLE_POLLS = 3
PLAIN_POINT = (520, 170)
PLAIN_SIZE = (256, 192)
PLAIN_TIP = (96, 80)
# At fractional zoom, the arrow's white fill blends with its black outline.
HALF_COVERAGE = ARROW_FILL[0] // 2


def save_result(test, result):
    data = dict(result, controller=test.case.controller, host=test.case.host, view=test.case.view)
    text = json.dumps(data, indent=2)
    (test.evidence / f"{test.case.id}.json").write_text(text + "\n")
    print(test.case.id, text, flush=True)


def screenshot(display, path, *, origin, size, native):
    x, y = origin
    width, height = size
    # Ordinary framebuffer grabs omit native cursors. Let X11Grab include the server cursor.
    run("ffmpeg", "-v", "error", "-nostdin", "-f", "x11grab", "-draw_mouse", str(int(native)),
        "-video_size", f"{width}x{height}", "-i", f"{display}+{x},{y}", "-frames:v", "1",
        "-threads", "1", str(path))
    with Image.open(path) as shot:
        return shot.convert("RGB")


def arrow_bounds(photo):
    return color_bounds(photo, ARROW_FILL, HALF_COVERAGE)


def panel_origin(marker):
    return tuple(p - offset for p, offset in zip(marker, MARKER_IN_PANEL))


def native_photo(display, path, cursor, *, marker_position):
    origin = panel_origin(marker_position)
    photo = screenshot(display, path, origin=origin, size=PANEL_SIZE, native=True)
    shown = color_bounds(photo, ARROW_FILL, COLOR_ERROR)
    marker = color_bounds(photo, YELLOW, FRAME_TOLERANCE)
    if not shown or not marker or marker[2] >= shown[0]:
        raise AssertionError("Expected a separate arrow to the right of the square")
    raster, = shape_pixels(cursor, SHAPE)
    for edge, value in enumerate(shown):
        axis = edge % 2
        expected = cursor.pointer[axis] - origin[axis] - cursor.hotspot[axis] + raster[edge]
        close(value, expected, PIXEL_ERROR, "Screen and XFixes cursor edges")


def capture_source(test, host, *, density):
    actual = cursor_image(host.display)
    expected = make_cursor(SHAPE, density)
    if actual.pointer != TARGET or actual.hotspot != expected.hotspot or actual.image != expected.image:
        raise AssertionError(f"Unexpected source cursor at capture time: {actual.evidence()}")
    path = test.evidence / f"{test.case.id}-source.png"
    native_photo(host.display, path, actual, marker_position=MARKER)
    return actual


def plain_arrow(desktop, point, path, *, expected, density=1):
    offset = tuple(tip * density - hot for tip, hot in zip(PLAIN_TIP, expected.hotspot))
    raster, = shape_pixels(expected, SHAPE)
    edges = tuple(value + offset[i % 2] for i, value in enumerate(raster))
    # A black system pointer can have a white outline with the same bounds.
    solid = color_mask(expected.image.convert("RGB"), ARROW_FILL, 0)
    if not solid.getbbox():
        raise AssertionError("XFixes arrow has no solid white fill")
    region = (*offset, offset[0] + solid.width, offset[1] + solid.height)
    origin = tuple(p - tip * density for p, tip in zip(point, PLAIN_TIP))
    size = tuple(side * density for side in PLAIN_SIZE)
    attempts = 0

    def matching_frame():
        nonlocal attempts
        attempts += 1
        desktop.xdo("mousemove", point[0] + PIXEL_ERROR, point[1])
        desktop.xdo("mousemove", *point)
        actual = cursor_image(desktop.display)
        if actual.pointer != point or actual.image != expected.image or actual.hotspot != expected.hotspot:
            return None
        sample = path.with_name(f"{path.stem}-sample-{attempts}.png")
        photo = screenshot(desktop.display, sample, origin=origin, size=size, native=True)
        if any(color_bounds(photo, color, FRAME_TOLERANCE) for _, color in MARKERS):
            raise AssertionError("Video marker inside arrow panel")
        shown = color_bounds(photo, ARROW_FILL, COLOR_ERROR)
        if not shown or any(abs(a - b) > PIXEL_ERROR for a, b in zip(shown, edges)):
            print(f"{sample.name}: expected {edges}, saw {shown}, checking again", flush=True)
            return None
        visible = color_mask(photo.crop(region), ARROW_FILL, COLOR_ERROR)
        if ImageChops.subtract(solid, visible).getbbox():
            print(f"{sample.name}: missing white arrow pixels, checking again", flush=True)
            return None
        sample.rename(path)
        return actual

    return wait_for(f"Arrow on screen did not match XFixes at {point}", matching_frame)


def capture_native(test, scene, source, *, factor):
    viewer = test.viewer
    pointer = scene.screen_point(TARGET)
    viewer.xdo("mousemove", viewer.size[0] - 1, viewer.size[1] - 1)
    viewer.xdo("mousemove", *pointer)
    expected = tuple(round(x * factor) for x in source.hotspot)

    def installed():
        cursor = cursor_image(viewer.display)
        return cursor if (cursor.hotspot == expected and all(shape_pixels(cursor, SHAPE))
                          and abs(cursor.image.width - source.image.width * factor) <= PIXEL_ERROR) else None

    cursor = wait_for("Custom cursor missing", installed)
    if cursor.pointer != pointer:
        raise AssertionError("Pointer moved off the test target")
    path = test.evidence / f"{test.case.id}.png"
    native_photo(viewer.display, path, cursor, marker_position=scene.screen_point(MARKER))
    validate_raster(cursor, source, SHAPE, factor)
    plain_arrow(viewer, scene.screen_point(PLAIN_POINT), test.evidence / f"{test.case.id}-plain.png", expected=cursor)
    return {"source": source.evidence(), "installed": cursor.evidence(), "video_scale": scene.scales}


def overlay_measurement(photo, scene, origin):
    marker = color_bounds(photo, YELLOW, FRAME_TOLERANCE)
    arrow = arrow_bounds(photo)
    if not marker or not arrow:
        raise AssertionError("The screenshot must contain the video marker and the arrow")
    source = make_cursor(SHAPE, 1)
    bounds = shape_pixels(source, SHAPE)[0]
    for axis in range(2):
        extent = arrow[axis + 2] - arrow[axis]
        expected = (bounds[axis + 2] - bounds[axis]) * scene.ratio
        close(extent, expected, PIXEL_ERROR, "Overlay color extent")
    mark = center(marker)
    hotspot = [value + (hot - edge) * scene.ratio for value, hot, edge in zip(arrow, source.hotspot, bounds)]
    target = [p + (t - m) * scene.ratio for p, t, m in zip(mark, TARGET, MARKER)]
    error = max(abs(actual - wanted) for actual, wanted in zip(hotspot, target))
    return {"marker_x": origin[0] + mark[0], "hotspot_x": origin[0] + hotspot[0],
            "hotspot_in_crop": hotspot, "expected_in_crop": target, "error": error}


def capture_overlay(test, scene, phase):
    left, top = panel_origin(scene.screen_point(MARKER))
    size = PANEL_SIZE
    if phase == "start":
        # Measure the full separation before the drag in screen coordinates.
        left = scene.box[0] + BORDER
        size = START_SIZE
    region = (left, top, left + size[0], top + size[1])

    def visible():
        return arrow_bounds(frame(test.viewer.display, region))

    try:
        wait_for("No stationary cursor on the video", visible)
    except AssertionError as error:
        window = frame(test.viewer.display, scene.box)
        bounds = arrow_bounds(window)
        pointer = cursor_image(test.host.display).pointer
        raise AssertionError(f"{error}. Host {pointer}, window {scene.box}, colors {bounds}, crop {region}") from error
    time.sleep(POLL_SECONDS * SETTLE_POLLS)
    if cursor_image(test.host.display).pointer != TARGET:
        raise AssertionError("The host pointer left its target during the drag")
    if phase == "start":
        photo = frame(test.viewer.display, region)
    else:
        path = test.evidence / f"{test.case.id}-{phase}.png"
        photo = screenshot(test.viewer.display, path, origin=(left, top), size=size, native=False)
    return overlay_measurement(photo, scene, (left, top))
