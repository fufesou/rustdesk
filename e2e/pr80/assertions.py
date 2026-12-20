"""Geometry and visible-cursor assertions based on captured pixels and input."""

from dataclasses import dataclass
import math
import re

from desktop import ADDRESS, SETUP_TIMEOUT, capture_log, wait_for
from fixture import CURSOR_COLORS, HOST_SIZE, MARKERS, make_cursor
from x11 import color_bounds, cursor_image


PIXEL_ERROR = 2
COLOR_ERROR = 36
GEOMETRY_ERROR = 0.03
CENTER_ERROR = 4
MIN_CURSOR_SIDE = 12
SAVE_PADDING = 36
ADAPTIVE_SIZE = (840, 780)
UNSCALED_SIZE = (1160, 790)


def close(actual, expected, tolerance, label):
    if abs(actual - expected) > tolerance:
        raise AssertionError(f"{label}: measured {actual}, expected {expected} ± {tolerance}")


@dataclass
class Scene:
    box: tuple
    image: object
    points: list

    @property
    def scales(self):
        left, right = (marker[0] for marker in MARKERS)
        return tuple((b - a) / (r - l) for a, b, l, r in zip(*self.points, left, right))

    @property
    def ratio(self):
        x, y = self.scales
        close(y, x, GEOMETRY_ERROR, "Video x/y scale agreement")
        return x

    def point(self, host_position):
        return tuple((value - source) * scale + target for value, source, scale, target in
                     zip(host_position, MARKERS[0][0], self.scales, self.points[0]))

    def screen_point(self, host_position):
        return tuple(round(relative + offset) for relative, offset in zip(self.point(host_position), self.box[:2]))

    def video_bounds(self, source_size):
        origin = self.point((0, 0))
        end = self.point(source_size)
        start = tuple(max(0, round(value)) for value in origin)
        limit = tuple(min(bound, round(value)) for value, bound in zip(end, self.image.size))
        return (*start, *limit)

    def save(self, destination):
        (x1, y1), (x2, y2) = self.points
        self.image.crop((max(0, x1 - SAVE_PADDING), max(0, y1 - SAVE_PADDING),
                         min(x2 + SAVE_PADDING, self.image.width),
                         min(y2 + SAVE_PADDING, self.image.height))).save(destination)


def connect(viewer, binary, password, *, address=ADDRESS, shared_session=False):
    excluded = set(viewer.windows())
    process = viewer.launch(binary, "--connect", address, "--password", password, shared_session=shared_session)
    if shared_session and process.wait(timeout=SETUP_TIMEOUT) != 0:
        raise AssertionError("The connection request failed to reach the running controller")
    return wait_for("RustDesk did not open a new Remote Desktop window",
                    lambda: next((window for window in viewer.remote_windows() if window not in excluded), None))


def resize_default(viewer, window, case):
    viewer.fit_window(window, ADAPTIVE_SIZE if case.view == "adaptive" else UNSCALED_SIZE)
    return await_view_style(viewer, window, case.view)


def await_view_style(viewer, window, style, *, source_size=HOST_SIZE):
    try:
        return wait_for(f"Video did not adopt the requested {style} view",
                        lambda: styled_scene(viewer, window, style, source_size=source_size))
    except AssertionError as error:
        shot = viewer.visible_frame(window)
        if shot is not None:
            assert_view_style(Scene(*shot), style, source_size=source_size)
        raise AssertionError(f"{error}; viewport {viewer.window_bounds(window)}") from error


def styled_scene(viewer, window, style, *, source_size=HOST_SIZE):
    shot = viewer.visible_frame(window)
    if shot is None:
        return None
    snapshot = Scene(*shot)
    try:
        assert_view_style(snapshot, style, source_size=source_size)
    except AssertionError:
        return None
    return snapshot


def assert_view_style(snapshot, style, *, source_size=HOST_SIZE):
    width, height = snapshot.image.size
    targets = {"original": 1, "adaptive": min(width / source_size[0], height / source_size[1])}
    if style.startswith("custom"):
        targets[style] = int(style.removeprefix("custom")) / 100
    ratio = snapshot.ratio
    close(ratio, targets[style], GEOMETRY_ERROR, f"Effective {style} view scale")
    if source_size[0] * ratio <= width:
        center_x, _ = snapshot.point((source_size[0] / 2, 0))
        close(center_x, width / 2, CENTER_ERROR, "Video horizontal center")


def pixel_factor(case, ratio, source, dpr):
    if case.view == "original" or case.zoom:
        return max(ratio, MIN_CURSOR_SIDE * dpr / source.image.width)
    # XFixes reports physical artwork without a reliable bitmap density.
    return 1.0


def shape_pixels(cursor, shape):
    return [color_bounds(cursor.image.convert("RGB"), color, COLOR_ERROR) for color in CURSOR_COLORS[shape]]


def assert_native_shape(viewer, case, snapshot, *, source, shape):
    viewer.xdo("mousemove", viewer.size[0] - 1, viewer.size[1] - 1)
    viewer.xdo("mousemove", *snapshot.screen_point(MARKERS[0][0]))
    factor = pixel_factor(case, snapshot.ratio, source, viewer.density)
    mismatch, last = None, None

    def visible():
        nonlocal mismatch, last
        current = cursor_image(viewer.display)
        last = current
        if not all(shape_pixels(current, shape)):
            return None
        # Measure master's artwork independently of the candidate's rendering requirements.
        if case.controller == "master" and case.suite.startswith("cold-"):
            return current
        try:
            validate_raster(current, source, shape, factor)
        except AssertionError as error:
            mismatch = error
            return None
        return current

    try:
        return wait_for(f"The native viewer cursor never showed the expected raster for {shape}", visible)
    except AssertionError as error:
        if mismatch is not None:
            raise AssertionError(f"{error}; last matching shape: {mismatch}") from error
        raise AssertionError(f"{error}; last native cursor: {last.evidence() if last else None}") from error


def validate_raster(actual, source, shape, scale):
    regions = [(actual.image.size, source.image.size, "Bitmap"),
               (actual.hotspot, source.hotspot, "Hotspot"),
               (actual.image.getbbox(), source.image.getbbox(), "Visible alpha extent")]
    for current, expected, label in regions:
        for value, origin in zip(current, expected):
            close(value, origin * scale, PIXEL_ERROR, label)
    for current, expected in zip(shape_pixels(actual, shape), shape_pixels(source, shape)):
        for value, origin in zip(current, expected):
            close(value, origin * scale, PIXEL_ERROR, "Visible artwork")


def registration_keys(viewer, cursor_id):
    keys = re.findall(r"Register custom cursor with key (\S+) \(", capture_log(viewer.log))
    if cursor_id is None:
        return [key for key in keys if len(key.split("_")) >= 6 and key.split("_")[-4] not in {"-1", "-2"}]
    return [key for key in keys if str(cursor_id) in key.split("_")]


def measured_dpr(viewer, cursor_id):
    def supported():
        keys = registration_keys(viewer, cursor_id)
        return keys[-1] if keys and keys[-1].endswith(f"_{viewer.density:.1f}") else None

    key = wait_for(f"Candidate did not register the measured cursor at DPR {viewer.density}", supported)
    return float(key.rsplit("_", 1)[1])


def assert_events(host, start, expected, *, tolerance):
    events = wait_for("The host did not receive a new button release",
                      lambda: new if (new := host.input_events()[start:]) and new[-1]["event"] == "release" else None)
    for kind, (x, y) in expected:
        candidates = [entry for entry in events if entry["event"] == kind]
        if not any(abs(event["x"] - x) <= tolerance and abs(event["y"] - y) <= tolerance for event in candidates):
            raise AssertionError(f"Expected {kind} at ({x}, {y}) ± {tolerance}; received {events}")
    return events


def click(viewer, host, snapshot, *, target):
    start = len(host.input_events())
    point = snapshot.screen_point(target)
    approach = snapshot.screen_point(MARKERS[0][0])
    tolerance = math.ceil(PIXEL_ERROR / snapshot.ratio)
    observed = None

    def positioned():
        nonlocal observed
        current = cursor_image(viewer.display).pointer
        observed = cursor_image(host.display).pointer
        if current == point and all(abs(value - expected) <= tolerance for value, expected in zip(observed, target)):
            return True
        # A fresh hover can take control after the receiver's startup motion.
        viewer.xdo("mousemove", *(approach if current == point else point))
        return False

    try:
        wait_for(f"The receiver pointer did not reach the marker {target}", positioned)
        viewer.xdo("click", 1)
        return assert_events(host, start, [("press", target), ("release", target)], tolerance=tolerance)
    except AssertionError as error:
        raise AssertionError(f"{error}; receiver point {observed}, viewer target {point}, "
                             f"viewport {snapshot.box}, video scale {snapshot.scales}") from error


def capture_pointer(viewer, cursor, path, *, shape):
    from native_viewer_capture import screenshot

    # Include the actual installed pointer. A plain frame grab omits it.
    x, y = cursor.pointer
    origin = (max(0, x - 96), max(0, y - 80))
    expected = shape_pixels(cursor, shape)
    attempts = 0

    def matching_frame():
        nonlocal attempts
        attempts += 1
        sample = path.with_name(f"{path.stem}-sample-{attempts}.png")
        photo = screenshot(viewer.display, sample, origin=origin, size=(256, 192), native=True)
        for rgb, region in zip(CURSOR_COLORS[shape], expected):
            seen = color_bounds(photo, rgb, COLOR_ERROR)
            if not seen:
                print(f"{sample.name}: missing {shape} at {cursor.pointer}, checking again")
                viewer.xdo("mousemove", x + 2, y)
                viewer.xdo("mousemove", x, y)
                return False
            for edge, value in enumerate(seen):
                axis = edge % 2
                offset = cursor.pointer[axis] - origin[axis] - cursor.hotspot[axis]
                close(value, offset + region[edge], PIXEL_ERROR, "Screen vs XFixes")
        sample.rename(path)
        return True

    wait_for(f"Screen capture did not contain the installed {shape}", matching_frame)


def check_cursor(viewer, case, window, *, source, shape, evidence):
    snapshot = await_view_style(viewer, window, case.view)
    actual = assert_native_shape(viewer, case, snapshot, source=source, shape=shape)
    capture_pointer(viewer, actual, evidence / "pointer.png", shape=shape)
    actual.image.save(evidence / f"native-{shape}.png")
    source.image.save(evidence / f"source-{shape}.png")
    snapshot.save(evidence / f"view-{shape}.png")
    factor = pixel_factor(case, snapshot.ratio, source, viewer.density)
    record = {"source": source.evidence(), "native": actual.evidence(), "video_scale": snapshot.scales,
              "expected_pixel_factor": factor}
    if case.controller == "master" and case.suite.startswith("cold-"):
        try:
            validate_raster(actual, source, shape, factor)
        except AssertionError as difference:
            record["baseline_difference"] = str(difference)
            print(f"{case.id} baseline difference: {difference}")
    return snapshot, record
