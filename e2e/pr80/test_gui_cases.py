"""Regressions for the desktop test assertions."""

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from assertions import pixel_factor
from fixture import make_cursor
from gui_cases import ABSENCE_SECONDS, OVERLAY_TARGETS, GuiRun
from matrix import Case


class CompatibilitySizeTest(unittest.TestCase):
    def test_x11_window_scaling_does_not_prove_cursor_density(self):
        case = Case("fixed-size", "cold-100-200", host_dpi=200)
        self.assertEqual(pixel_factor(case, 0.75, make_cursor(case.cursor, 1), 1), 1.0)

    def test_old_controller_keeps_the_hidpi_source_bitmap_size(self):
        case = Case("legacy-controller", "compat", controller="1.4.9", host_dpi=200)
        source = make_cursor(case.cursor, case.host_dpi // 100)
        self.assertEqual(pixel_factor(case, 0.75, source, 1), 1.0)


class OverlayMotionTest(unittest.TestCase):
    def test_late_first_hidden_frame_still_requires_a_stable_hidden_overlay(self):
        stationary = (10, 15)
        session = SimpleNamespace(host=Mock(), viewer=SimpleNamespace(display="viewer"), overlay_at=Mock())
        session.overlay_at.side_effect = [{"visible": False}, None]
        current_time = 0.0

        def sleep(seconds):
            nonlocal current_time
            current_time += seconds

        def late_first_frame(_reason, probe):
            sleep(ABSENCE_SECONDS)
            return probe()

        with (patch("gui_cases.OVERLAY_TARGETS", OVERLAY_TARGETS[:1]),
              patch("gui_cases.time", SimpleNamespace(sleep=sleep, monotonic=lambda: current_time)),
              patch("gui_cases.wait_for", late_first_frame),
              patch("gui_cases.cursor_image", return_value=SimpleNamespace(pointer=stationary))):
            with self.assertRaisesRegex(AssertionError, "remote cursor was painted"):
                GuiRun.overlay_motion(session, "window", False, stationary=stationary)


if __name__ == "__main__":
    unittest.main()
