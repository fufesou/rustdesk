"""Measure the installed X11 pointer or the video overlay in the saved screen capture."""

import json
import time

from PIL import Image

from assertions import COLOR_ERROR, PIXEL_ERROR, close, shape_pixels, validate_raster
from desktop import BORDER, POLL_SECONDS, run, wait_for
from scene import CURSOR_COLORS, FRAME_TOLERANCE, MARKERS, MARKER_HALF_SIZE, center, color_bounds, make_cursor
from x11 import cursor_image, frame


SHAPE = "custom32"
MARKER, YELLOW = MARKERS[0]
TARGET_GAP = 6
TARGET = (MARKER[0] + MARKER_HALF_SIZE + TARGET_GAP, MARKER[1])
NATIVE_SIZE = (192, 128)
OVERLAY_SIZE = (600, 256)
SETTLE_POLLS = 3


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


def native_sample(viewer):
    actual = cursor_image(viewer.display)
    return actual if all(shape_pixels(actual, SHAPE)) else None


def check_native_photo(photo, cursor):
    for color, raster in zip(CURSOR_COLORS[SHAPE], shape_pixels(cursor, SHAPE)):
        shown = color_bounds(photo, color, COLOR_ERROR)
        if not shown:
            raise AssertionError("Native cursor missing from screenshot")
        for edge, value in enumerate(shown):
            axis = edge % 2
            expected = NATIVE_SIZE[axis] // 2 - cursor.hotspot[axis] + raster[edge]
            close(value, expected, PIXEL_ERROR, "Screen and XFixes cursor edges")


def capture_native(test, scene, source, *, factor):
    viewer = test.viewer
    pointer = scene.screen_point(MARKER)
    viewer.xdo("mousemove", viewer.size[0] - 1, viewer.size[1] - 1)
    viewer.xdo("mousemove", *pointer)
    cursor = wait_for("Custom cursor missing", lambda: native_sample(viewer))
    if cursor.pointer != pointer:
        raise AssertionError("Pointer moved off the test target")
    origin = tuple(p - side // 2 for p, side in zip(pointer, NATIVE_SIZE))
    path = test.evidence / f"{test.case.id}.png"
    photo = screenshot(viewer.display, path, origin=origin, size=NATIVE_SIZE, native=True)
    check_native_photo(photo, cursor)
    validate_raster(cursor, source, SHAPE, factor)
    return {"source": source.evidence(), "installed": cursor.evidence(), "video_scale": scene.scales}


def overlay_measurement(photo, scene, origin):
    marker = color_bounds(photo, YELLOW, FRAME_TOLERANCE)
    red, green = (color_bounds(photo, color, COLOR_ERROR) for color in CURSOR_COLORS[SHAPE])
    if not marker or not red or not green:
        raise AssertionError("The screenshot must contain the video marker and both cursor colors")
    source = make_cursor(SHAPE, 1)
    bounds = shape_pixels(source, SHAPE)[0]
    for axis in range(2):
        extent = red[axis + 2] - red[axis]
        expected = (bounds[axis + 2] - bounds[axis]) * scene.ratio
        close(extent, expected, PIXEL_ERROR, "Overlay color extent")
    mark = center(marker)
    hotspot = [value + (hot - edge) * scene.ratio for value, hot, edge in zip(red, source.hotspot, bounds)]
    target = [p + (t - m) * scene.ratio for p, t, m in zip(mark, TARGET, MARKER)]
    error = max(abs(actual - wanted) for actual, wanted in zip(hotspot, target))
    return {"marker_x": origin[0] + mark[0], "hotspot_x": origin[0] + hotspot[0],
            "hotspot_in_crop": hotspot, "expected_in_crop": target, "error": error}


def capture_overlay(test, scene, phase):
    # Keep the window's left edge in view even when the cursor lags far behind the marker.
    left = scene.box[0] + BORDER
    top = scene.screen_point(TARGET)[1] - OVERLAY_SIZE[1] // 2
    region = (left, top, left + OVERLAY_SIZE[0], top + OVERLAY_SIZE[1])

    def visible():
        shot = frame(test.viewer.display, region)
        return all(color_bounds(shot, color, COLOR_ERROR) for color in CURSOR_COLORS[SHAPE])

    try:
        wait_for("No stationary cursor on the video", visible)
    except AssertionError as error:
        window = frame(test.viewer.display, scene.box)
        bounds = [color_bounds(window, color, COLOR_ERROR) for color in CURSOR_COLORS[SHAPE]]
        pointer = cursor_image(test.host.display).pointer
        raise AssertionError(f"{error}. Host {pointer}, window {scene.box}, colors {bounds}, crop {region}") from error
    time.sleep(POLL_SECONDS * SETTLE_POLLS)
    if cursor_image(test.host.display).pointer != TARGET:
        raise AssertionError("The host pointer left its target during the drag")
    path = test.evidence / f"{test.case.id}-{phase}.png"
    photo = screenshot(test.viewer.display, path, origin=(left, top), size=OVERLAY_SIZE, native=False)
    return overlay_measurement(photo, scene, (left, top))
