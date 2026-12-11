"""Exercise the packaged controller and host in separate graphical sessions."""

from contextlib import ExitStack, contextmanager
from dataclasses import replace
import secrets
import time

from assertions import (COLOR_ERROR, MIN_CURSOR_SIDE, PIXEL_ERROR, Scene, assert_events, assert_native_shape,
                        await_view_style, check_cursor, click, connect, measured_dpr, registration_keys, resize_default,
                        styled_scene)
from desktop import Blocked, Desktop, POLL_SECONDS, listening, run, video_markers, wait_for
from fixture import CURSOR_COLORS, HOST_SIZE, MARKERS, make_cursor
from protocol import REPLAY_DENSITY, REPLAY_IDS, observe, replay_peer
from variants import dual_image
from x11 import color_bounds, cursor_image, frame
from zoom import live_overlay, zoom_resize


SECOND_ADDRESS = "127.0.0.2:21118"
REPLAY_LARGE = (910, 750)
REPLAY_SMALL = (585, 635)
OVERLAY_SOURCE = (2560, 880)
OVERLAY_SMALL = (620, 620)
OVERLAY_OVERFLOW = (770, 780)
OVERLAY_FULL = (1150, 780)
OVERLAY_TARGETS = ((334, 291), (739, 463))
DRAG_WINDOW = (655, 650)
DRAG_ORIGINS = ((10, 55), (1130, 55))
DRAG_WAYPOINT = (480, 330)
OVERLAY_TOLERANCE = 5
MAPPING_TOLERANCE = 4
ABSENCE_SECONDS = 0.65
REMOTE_INPUT_QUIET_SECONDS = 0.4
MINIMUM_SCALE_CHANGE = 0.15
SCROLLBAR_INSET = 12
SCROLLBAR_END_INSET = 40
SCROLLBAR_COLOR = (158, 158, 158)


class GuiRun:
    def __init__(self, case, *, directory, binaries, evidence):
        self.case = case
        self.directory = directory
        self.binaries = binaries
        self.evidence = evidence
        self.password = secrets.token_hex(16)
        self.resources = ExitStack()

    def run(self):
        with self.resources:
            if self.case.suite == "overlay":
                return self.overlay()
            self.viewer = self.desktop("viewer", self.case.controller_dpi, "controller")
            if self.case.suite in {"replay", "dual"}:
                return self.replay() if self.case.suite == "replay" else dual_image(self)
            self.host = self.desktop("host", self.case.host_dpi, "receiver")
            self.start_host()
            if self.case.suite == "drag":
                return self.drag()
            if self.case.suite == "zoom":
                return zoom_resize(self)
            return self.native()

    def desktop(self, role, dpi, name):
        return self.resources.enter_context(Desktop(self.directory / name, role, dpi))

    def start_host(self):
        if listening():
            raise Blocked("The loopback direct access port is already in use")
        self.host.configure(self.password)
        self.host.start_fixture(self.case.cursor)
        wait_for("The receiver fixture did not paint both markers", lambda: video_markers(frame(self.host.display)))
        self.host.launch(self.binaries[self.case.host], "--server")
        wait_for("The packaged host did not listen on its direct access port", listening)

    def start_viewer(self, case, *, show=False, other_peer=False):
        self.viewer.configure(self.password)
        self.viewer.peer_options(case, show=show)
        if other_peer:
            self.viewer.peer_options(case, address=SECOND_ADDRESS)
        return connect(self.viewer, self.binaries[case.controller], self.password)

    def exercise_shape(self, window, shape, label):
        self.host.shape(shape)
        source = self.host.source_cursor(shape)
        directory = self.evidence / label
        directory.mkdir()
        snapshot, evidence = check_cursor(self.viewer, self.case, window, source=source, shape=shape, evidence=directory)
        evidence["input"] = click(self.viewer, self.host, snapshot, target=MARKERS[1][0])
        evidence["wire"] = observe(self.password, source, self.host.density if self.case.host == "pr" else 0)
        display = evidence["wire"]["display"]
        if tuple(display["size"]) != self.host.size:
            raise AssertionError(f"Connected peer display had unexpected size {display['size']}")
        evidence["host_xsettings"] = self.host.density
        if self.case.controller == "pr":
            wire_id = evidence["wire"]["cursor_id"] if self.case.host != "1.4.9" else None
            evidence["controller_dpr"] = measured_dpr(self.viewer, wire_id)
        else:
            evidence["controller_xsettings"] = self.viewer.density
        return evidence

    def native(self):
        window = self.start_viewer(self.case)
        resize_default(self.viewer, window, self.case)
        first = self.exercise_shape(window, self.case.cursor, "first")
        if self.case.suite != "compat":
            return {"first": first}
        second = self.exercise_shape(window, "custom64", "changed")
        run("wmctrl", "-ic", window, env=self.viewer.env)
        wait_for("Controller window did not close for the reconnect", lambda: window not in self.viewer.windows())
        self.host.shape("custom32")
        self.host.source_cursor("custom32")
        reconnected = connect(self.viewer, self.binaries[self.case.controller], self.password)
        resize_default(self.viewer, reconnected, self.case)
        return {"first": first, "changed": second, "reconnected": self.exercise_shape(reconnected, "custom32", "reconnected")}

    def drag(self):
        first = self.start_viewer(self.case, other_peer=True)
        second = connect(self.viewer, self.binaries[self.case.controller], self.password,
                         address=SECOND_ADDRESS, shared_session=True)
        for window, origin in zip((first, second), DRAG_ORIGINS):
            self.viewer.fit_window(window, DRAG_WINDOW, origin)
        wait_for("The controller windows remained overlapped after moving them",
                 lambda: self.viewer.window_bounds(first)[2] < self.viewer.window_bounds(second)[0])
        left, right = (await_view_style(self.viewer, window, self.case.view) for window in (first, second))
        start, end = [marker[0] for marker in MARKERS]
        before = len(self.host.input_events())
        self.viewer.xdo("windowactivate", "--sync", first, "mousemove", "--sync", *left.screen_point(start), "mousedown", 1)
        try:
            for snapshot, target in ((left, DRAG_WAYPOINT), (right, end)):
                self.viewer.xdo("mousemove", "--sync", *snapshot.screen_point(target))
                wait_for(f"The host did not receive a held drag at {target}", lambda: self.saw_drag(before, target))
        finally:
            self.viewer.xdo("mouseup", 1)
        events = assert_events(self.host, before, [("press", start), ("drag", end), ("release", end)],
                               tolerance=MAPPING_TOLERANCE)
        source = self.host.source_cursor(self.case.cursor)
        actual = assert_native_shape(self.viewer, self.case, right, source=source, shape=self.case.cursor)
        actual.image.save(self.evidence / "destination-cursor.png")
        left.save(self.evidence / "origin-view.png")
        right.save(self.evidence / "destination-view.png")
        return {"input": events, "destination_cursor": actual.evidence(), "view_scales": [left.scales, right.scales]}

    def saw_drag(self, before, target):
        return any(entry["event"] == "drag" and abs(entry["x"] - target[0]) <= MAPPING_TOLERANCE
                   and abs(entry["y"] - target[1]) <= MAPPING_TOLERANCE for entry in self.host.input_events()[before:])

    def overlay(self):
        results = []
        for show, zoom in ((False, False), (False, True), (True, False), (True, True)):
            case = replace(self.case, zoom=zoom)
            name = f"show-{int(show)}-zoom-{int(zoom)}"
            with self.overlay_session(case, name, show=show) as window:
                results.append(self.overlay_state(window, case, show=show, name=name))
        with self.overlay_session(replace(self.case, view="original"), "overflow", show=True) as window:
            overflow = self.overlay_scroll(window)
        return {"states": results, "overflow": overflow, "live": live_overlay(self, size=OVERLAY_FULL)}

    @contextmanager
    def overlay_session(self, case, name, *, show):
        with ExitStack() as resources:
            self.viewer = resources.enter_context(Desktop(self.directory / name, "viewer", case.controller_dpi))
            host_size = OVERLAY_SOURCE if case.view == "adaptive" else HOST_SIZE
            self.host = resources.enter_context(Desktop(self.directory / name, "host", case.host_dpi,
                                                       source_size=host_size))
            self.start_host()
            yield self.start_viewer(case, show=show)

    def overlay_state(self, window, case, *, show, name):
        self.viewer.fit_window(window, OVERLAY_FULL)
        expanded = await_view_style(self.viewer, window, "adaptive", source_size=self.host.size)
        source = self.host.source_cursor(self.case.cursor)
        native = assert_native_shape(self.viewer, case, expanded, source=source, shape=self.case.cursor)
        self.viewer.xdo("mousemove", self.viewer.size[0] - 1, self.viewer.size[1] - 1)
        stationary = cursor_image(self.viewer.display).pointer
        self.viewer.fit_window(window, OVERLAY_SMALL)
        small = await_view_style(self.viewer, window, "adaptive", source_size=self.host.size)
        if small.ratio * make_cursor(self.case.cursor, 1).image.width >= MIN_CURSOR_SIDE:
            raise Blocked("Window minimum size prevented exercising the overlay's minimum raster size")
        small_result = self.overlay_motion(window, show, stationary=stationary)
        self.viewer.fit_window(window, OVERLAY_FULL)
        snapshot = await_view_style(self.viewer, window, "adaptive", source_size=self.host.size)
        full_result = self.overlay_motion(window, show, stationary=stationary)
        snapshot.save(self.evidence / f"overlay-{name}.png")
        return {"state": name, "stationary_pointer": stationary, "native_cursor": native.evidence(),
                "small": small_result, "expanded": full_result}

    def overlay_scroll(self, window):
        self.viewer.fit_window(window, OVERLAY_OVERFLOW)
        before = wait_for("Original overflow did not show both markers", lambda: styled_scene(self.viewer, window, "original"))
        shifted = self.drag_scrollbar(window, before)
        self.viewer.xdo("mousemove", self.viewer.size[0] - 1, self.viewer.size[1] - 1)
        stationary = cursor_image(self.viewer.display).pointer
        scrolled = self.overlay_motion(window, True, stationary=stationary)
        self.viewer.fit_window(window, OVERLAY_FULL)
        after = await_view_style(self.viewer, window, "original")
        recentred = self.overlay_motion(window, True, stationary=stationary)
        return {"original_markers": before.points, "scrolled_markers": shifted.points,
                "recentred_markers": after.points, "scrolled": scrolled, "recentred": recentred}

    def drag_scrollbar(self, window, before):
        x1, _, x2, y2 = before.box
        middle, track_y = (x1 + x2) // 2, y2 - SCROLLBAR_INSET
        end = x2 - SCROLLBAR_END_INSET
        self.viewer.xdo("mousemove", "--sync", middle, track_y + SCROLLBAR_INSET // 2)
        self.viewer.xdo("mousemove", "--sync", middle, track_y)
        thumb = (middle, track_y, middle + 1, track_y + 1)
        wait_for("The horizontal scrollbar did not appear on hover",
                 lambda: frame(self.viewer.display, thumb).getpixel((0, 0)) == SCROLLBAR_COLOR)
        self.viewer.xdo("mousedown", 1, "mousemove", "--sync", (middle + end) // 2, track_y)
        try:
            self.viewer.xdo("mousemove", "--sync", end, track_y)
            return wait_for("Dragging the horizontal scrollbar did not move the video markers",
                            lambda: self.shifted_scene(window, before))
        finally:
            self.viewer.xdo("mouseup", 1)

    def shifted_scene(self, window, before):
        current = styled_scene(self.viewer, window, "original")
        return current if current and abs(current.points[0][0] - before.points[0][0]) > MAPPING_TOLERANCE else None

    def overlay_motion(self, window, show, *, stationary):
        # The host suppresses position echoes to the controller for 300 ms after its input.
        time.sleep(REMOTE_INPUT_QUIET_SECONDS)
        results = []
        for target in OVERLAY_TARGETS:
            self.host.xdo("mousemove", *target)
            started = time.monotonic()
            snapshot = wait_for(f"Viewer overlay did not match visibility {show}, size and anchor at {target}",
                                lambda: self.overlay_at(window, show, target))
            if not show:
                while time.monotonic() - started < ABSENCE_SECONDS:
                    if self.overlay_at(window, show, target) is None:
                        raise AssertionError("The remote cursor was painted with Show remote cursor disabled")
                    time.sleep(POLL_SECONDS)
            if cursor_image(self.viewer.display).pointer != stationary:
                raise AssertionError("The viewer pointer moved during independent host motion")
            results.append(snapshot)
        return results

    def overlay_at(self, window, show, target):
        shot = self.viewer.visible_frame(window)
        if shot is None:
            return None
        snapshot = Scene(*shot)
        colors = CURSOR_COLORS[self.case.cursor]
        video_box = snapshot.video_bounds(self.host.size)
        video = snapshot.image.crop(video_box)
        bounds = [color_bounds(video, color, COLOR_ERROR) for color in colors]
        if not show:
            return {"visible": False, "host_target": target} if not any(bounds) else None
        if any(box is None for box in bounds):
            return None
        source = make_cursor(self.case.cursor, self.host.density)
        factor = max(snapshot.ratio, MIN_CURSOR_SIDE / source.image.width)
        source_image = source.image.convert("RGB")
        artwork = [color_bounds(source_image, color, 0) for color in colors]
        for expected, actual in zip(artwork, bounds):
            for lower, upper in ((0, 2), (1, 3)):
                if abs((expected[upper] - expected[lower]) * factor - (actual[upper] - actual[lower])) > PIXEL_ERROR:
                    return None
        anchor = tuple(offset + value + (hotspot - edge) * factor for offset, value, hotspot, edge in
                       zip(video_box, bounds[0], source.hotspot, artwork[0]))
        projected = snapshot.point(target)
        if any(abs(value - expected) > OVERLAY_TOLERANCE for value, expected in zip(anchor, projected)):
            return None
        return {"visible": True, "host_target": target, "measured_hotspot": anchor, "expected_hotspot": projected,
                "video_scale": snapshot.scales, "visible_bounds": bounds}

    def replay(self):
        case = replace(self.case, zoom=True, host_dpi=200)
        with replay_peer(self.password) as peer:
            window = self.start_viewer(case)
            self.viewer.fit_window(window, REPLAY_LARGE)
            await_view_style(self.viewer, window, "adaptive")
            initial = self.replay_shape(peer, case, window, shape="custom32")
            switched = self.replay_shape(peer, case, window, shape="custom64")
            self.viewer.fit_window(window, REPLAY_SMALL)
            wait_for("Window resize did not require a different cursor raster",
                     lambda: self.replay_scene(window, initial["video_scale"][0]))
            old_keys = set(registration_keys(self.viewer, REPLAY_IDS["custom32"]))
            replayed = self.replay_shape(peer, case, window, shape="custom32", data=False)
            keys = registration_keys(self.viewer, REPLAY_IDS["custom32"])
            if not set(keys) - old_keys or initial["native"]["size"] == replayed["native"]["size"]:
                raise AssertionError("CursorId(A) did not register a new native raster of A")
            return {"initial": initial, "switched": switched, "replayed": replayed, "sent": peer.writes,
                    "native_registrations_before": len(old_keys), "native_registrations_after": len(set(keys))}

    def replay_scene(self, window, previous_scale):
        current = styled_scene(self.viewer, window, "adaptive")
        return current if current and abs(current.ratio - previous_scale) >= MINIMUM_SCALE_CHANGE else None

    def replay_shape(self, peer, case, window, *, shape, data=True):
        peer.show(shape, data)
        source = make_cursor(shape, REPLAY_DENSITY)
        directory = self.evidence / (shape if data else "replayed")
        directory.mkdir()
        _, evidence = check_cursor(self.viewer, case, window, source=source, shape=shape, evidence=directory)
        evidence["controller_dpr"] = measured_dpr(self.viewer, REPLAY_IDS[shape])
        return evidence
