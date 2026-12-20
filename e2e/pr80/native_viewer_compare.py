"""Reproduce three cursor regressions and verify the fixes in packaged Linux viewers."""

from contextlib import contextmanager
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

import fixture
from assertions import assert_native_shape, await_view_style, click, connect, resize_default
from cases import BINARY_PATH, RUNNER_TEMPORARY
from desktop import BORDER, Desktop, listening, reserve_users, run, wait_for
from gui_cases import GuiRun, REMOTE_INPUT_QUIET_SECONDS
from matrix import Case, OVERLAY_TARGETS, OVERLAY_TOLERANCE
from native_viewer_capture import (
    PLAIN_POINT, SHAPE, TARGET, capture_native, capture_overlay, capture_source, plain_arrow, save_result,
)
from overlay_scroll import CLIPPED_WIDTH, MIN_SCROLL_MOVEMENT, drag_scrollbar
from protocol import REPLAY_DENSITY, REPLAY_IDS, cursor_data, observe, replay_peer
from scene import HOST_SIZE, MARKERS, make_cursor
from variants import BASE_DENSITY, protocol_click
from x11 import cursor_image, window_scaling


PACKAGES = Path(os.environ["PR80_PACKAGES"])
EVIDENCE = Path(os.environ["PR80_EVIDENCE"])
VERSIONS = ("master", "previous", "fixed")
VIEWERS = ("master", "fixed")
WINDOW_DPI = 200
THEME_SIZE = 24
CUSTOM_PERCENT = 150
PERCENT = 100
SCROLL_SCALE = CUSTOM_PERCENT / PERCENT
CUSTOM_VIEW = f"custom{PERCENT}"
SCROLL_VIEW = f"custom{CUSTOM_PERCENT}"


@contextmanager
def session(case):
    binaries = {name: PACKAGES / name / BINARY_PATH for name in VERSIONS}
    with tempfile.TemporaryDirectory(dir=RUNNER_TEMPORARY, prefix="compare-") as tmp:
        root = Path(tmp)
        root.chmod(0o755)
        test = GuiRun(case, directory=root, binaries=binaries, evidence=EVIDENCE)
        try:
            with test.resources:
                test.viewer = test.resources.enter_context(Desktop(root, "viewer", case.controller_dpi))
                yield test
        finally:
            run("sudo", "-n", "chown", "-R", f"{os.getuid()}:{os.getgid()}", root)


def fixed_artwork_host(test):
    # Keep a 32 px image while the desktop publishes a 2x window scale.
    host = test.resources.enter_context(Desktop(test.directory, "host", WINDOW_DPI, publish_xsettings=False))
    settings = host.directory / "xsettings"
    settings.write_text(f"Gdk/WindowScalingFactor {host.density}\nGtk/CursorThemeSize {THEME_SIZE}\n")
    host.tool(["xsettingsd", "-c", settings], "xsettings.log")
    wait_for("Window scale missing", lambda: window_scaling(host.display) == host.density)
    host.configure(test.password)
    host.shape(SHAPE)
    host.tool([sys.executable, fixture.__file__, host.directory, "1"], "fixture.log")
    host.xdo("mousemove", *TARGET)
    source = make_cursor(SHAPE, 1)

    def ready():
        actual = cursor_image(host.display)
        return actual.hotspot == source.hotspot and actual.image.tobytes() == source.image.tobytes()

    wait_for("Host did not install the unscaled artwork", ready)
    original = capture_source(test, host, density=1)
    host.launch(test.binaries[test.case.host], "--server")
    wait_for("Fixed-artwork host did not start", listening)
    return host, original


def view_only(test):
    test.host = test.resources.enter_context(Desktop(test.directory, "host", test.case.host_dpi))
    test.start_host()
    viewer = test.viewer
    viewer.configure(test.password, texture_render=False)
    viewer.peer_options(test.case, show=True)
    config, = (viewer.config / "peers").glob("*.toml")
    config.write_text("view_only = true\n" + config.read_text())
    window = connect(viewer, test.binaries[test.case.controller], test.password)
    width = round(HOST_SIZE[0] * SCROLL_SCALE)
    viewer.fit_window(window, (width - CLIPPED_WIDTH, viewer.size[1] - 2 * BORDER))
    viewer.xdo("mousemove", viewer.size[0] - 1, viewer.size[1] - 1)
    scene = await_view_style(viewer, window, test.case.view)
    # Establish independent host motion after the viewer has finished resizing.
    test.host.xdo("mousemove", *OVERLAY_TARGETS[1])
    time.sleep(REMOTE_INPUT_QUIET_SECONDS)
    test.host.xdo("mousemove", *TARGET)
    return window, scene


def replay_arrow(case, *, density, factor):
    with session(case) as test, replay_peer(test.password, capture_mouse=True) as peer:
        host = test.resources.enter_context(Desktop(test.directory, "host", density * PERCENT))
        host.start_fixture(SHAPE)
        host.xdo("mousemove", *TARGET)
        source = capture_source(test, host, density=density)
        original = plain_arrow(host, PLAIN_POINT, EVIDENCE / f"{case.id}-host.png", density=density)
        if source.image != original.image:
            raise AssertionError("Host artwork changed before replay")
        window = test.start_viewer(case)
        scene = resize_default(test.viewer, window, case)
        data = cursor_data(REPLAY_IDS["custom32"], source, density)
        peer.connection().send(cursor_data=data)
        sample = capture_native(test, scene, source, factor=factor)
        plain_arrow(test.viewer, scene.screen_point(PLAIN_POINT), EVIDENCE / f"{case.id}-plain.png")
        buttons = protocol_click(test.viewer, peer, scene)
        save_result(test, dict(sample, wire_density=density, zoom=case.zoom, clicks=buttons))
        return sample["installed"]


class CursorComparison(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        EVIDENCE.mkdir(parents=True, exist_ok=True)
        reserve_users()

    def test_density(self):
        for name, view in (("density", "adaptive"), ("custom", CUSTOM_VIEW)):
            with self.subTest(view=view):
                self.compare_density(name, view)

    def compare_density(self, name, view):
        # A 1x input on master gives an independent same-view reference for the 2x input.
        control = Case(f"{name}-reference", name, controller="master", host="fixture", view=view)
        reference = replay_arrow(control, density=BASE_DENSITY, factor=1)
        for viewer in VIEWERS:
            case = Case(f"{name}-{viewer}", name, controller=viewer, host="fixture", view=view)
            factor = 1 if viewer == "master" else 1 / REPLAY_DENSITY
            actual = replay_arrow(case, density=REPLAY_DENSITY, factor=factor)
            for key in ("size", "hotspot"):
                expected = [round(value * factor * REPLAY_DENSITY) for value in reference[key]]
                self.assertEqual(list(actual[key]), expected)

    def test_zoom_at_full_size(self):
        for viewer in VIEWERS:
            with self.subTest(viewer=viewer):
                case = Case(f"zoom-{viewer}", "zoom", controller=viewer, host="fixture", view=CUSTOM_VIEW, zoom=True)
                replay_arrow(case, density=REPLAY_DENSITY, factor=1)

    def test_stationary_overlay(self):
        # Use the native viewer at the same zoom to show the expected tip position.
        control = Case("scroll-reference", "overlay", controller="master", host="fixture", view=SCROLL_VIEW, zoom=True)
        replay_arrow(control, density=BASE_DENSITY, factor=SCROLL_SCALE)
        for viewer in VIEWERS:
            with self.subTest(viewer=viewer):
                case = Case(f"overlay-{viewer}", "overlay", controller=viewer, host="master",
                            view=SCROLL_VIEW, zoom=True, cursor=SHAPE)
                with session(case) as test:
                    window, scene = view_only(test)
                    source = capture_source(test, test.host, density=BASE_DENSITY)
                    start = capture_overlay(test, scene, "start")
                    shifted = drag_scrollbar(test.viewer, window, scene, view=case.view)
                    end = capture_overlay(test, shifted, "end")
                    self.assertEqual(cursor_image(test.host.display).pointer, TARGET)
                    video_dx = end["marker_x"] - start["marker_x"]
                    cursor_dx = end["hotspot_x"] - start["hotspot_x"]
                    save_result(test, dict(source=source.evidence(), start=start, end=end,
                                           video_dx=video_dx, cursor_dx=cursor_dx))
                    self.assertLess(video_dx, -MIN_SCROLL_MOVEMENT)
                    if viewer == "master":
                        self.assertGreater(end["error"], OVERLAY_TOLERANCE)
                        self.assertAlmostEqual(cursor_dx, 0, delta=OVERLAY_TOLERANCE)
                    else:
                        self.assertLessEqual(max(start["error"], end["error"]), OVERLAY_TOLERANCE)
                        self.assertAlmostEqual(cursor_dx, video_dx, delta=OVERLAY_TOLERANCE)

    def test_x11_modes(self):
        for view in ("adaptive", "custom75", "original", "custom50"):
            for zoom in (False, True):
                for version in VIEWERS:
                    label = f"plain-{view}-{'on' if zoom else 'off'}-{version}"
                    case = Case(label, "cold-arrow", controller=version, host=version,
                                view=view, zoom=zoom, cursor=SHAPE)
                    with self.subTest(case=label), session(case) as test:
                        test.host = test.resources.enter_context(Desktop(test.directory, "host", case.host_dpi))
                        test.start_host()
                        source = plain_arrow(test.host, PLAIN_POINT, EVIDENCE / f"{label}-host.png")
                        self.assertEqual(source.image, make_cursor(SHAPE, BASE_DENSITY).image)
                        window = test.start_viewer(case)
                        scene = resize_default(test.viewer, window, case)
                        installed = assert_native_shape(test.viewer, case, scene, source=source, shape=SHAPE)
                        point = scene.screen_point(PLAIN_POINT)
                        sample = plain_arrow(test.viewer, point, EVIDENCE / f"{label}.png")
                        self.assertEqual(installed.image, sample.image)
                        buttons = click(test.viewer, test.host, scene, target=MARKERS[1][0])
                        save_result(test, dict(source=source.evidence(), installed=sample.evidence(),
                                               zoom=zoom, video_scale=scene.scales, clicks=buttons))

    def test_x11_window_scale(self):
        for host in VERSIONS:
            with self.subTest(host=host):
                case = Case(f"x11-{host}", "x11", controller="fixed", host=host, host_dpi=WINDOW_DPI)
                with session(case) as test:
                    desktop, source = fixed_artwork_host(test)
                    plain_arrow(desktop, PLAIN_POINT, EVIDENCE / f"{case.id}-host.png")
                    window = test.start_viewer(case)
                    scene = resize_default(test.viewer, window, case)
                    density = desktop.density if host == "previous" else 0
                    factor = 1 / density if density else 1
                    sample = capture_native(test, scene, source, factor=factor)
                    plain_arrow(test.viewer, scene.screen_point(PLAIN_POINT), EVIDENCE / f"{case.id}-plain.png")
                    buttons = click(test.viewer, desktop, scene, target=MARKERS[1][0])
                    wire = observe(test.password, source, density)
                    save_result(test, dict(sample, wire_density=wire["outer"]["density"], clicks=buttons))


if __name__ == "__main__":
    unittest.main(verbosity=2)
