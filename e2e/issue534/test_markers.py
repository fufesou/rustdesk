"""Calibrate the delay measurement against a known output and recorder lag."""

import tempfile
import unittest

import markers


STALL_MS = 300
RESIDUAL_MS = 40
PAUSE = markers.PERIOD + markers.PERIOD // 2
GAP = STALL_MS // markers.WINDOW_MS
RECOVERY = markers.RECOVERY_MS // markers.WINDOW_MS
CHECK = PAUSE + GAP + RECOVERY
ALIGNMENTS = 20
CAPTURE_PERIODS = 5
MONITOR_DELAYS_MS = (0, 100, 120, 160, 240, 300, 400, 440, 460, 600)


class RecoveryTiming(unittest.TestCase):
    def setUp(self):
        with tempfile.TemporaryFile(buffering=0) as recording:
            markers.marked_tone().tofile(recording)
            self.reference = markers.levels(recording) * CAPTURE_PERIODS

    def delayed(self, windows):
        return self.reference[-windows:] + self.reference[:-windows]

    def test_two_seconds_after_playback_resumes(self):
        for latency in MONITOR_DELAYS_MS:
            stop = PAUSE + latency // markers.WINDOW_MS
            resume = stop + GAP
            recovered = resume + RECOVERY
            for index in range(ALIGNMENTS):
                phase = index * markers.PERIOD // ALIGNMENTS
                output = self.delayed(phase)[:stop] + [0] * GAP
                output += self.delayed(phase + GAP)[resume:recovered]
                output += self.delayed(phase + RESIDUAL_MS // markers.WINDOW_MS)[recovered:]
                gap, changes, offset, from_process = markers.compare(
                    self.reference, output, (PAUSE, CHECK))
                self.assertEqual(gap, STALL_MS)
                self.assertEqual(offset, latency)
                if not latency:
                    self.assertAlmostEqual(from_process, RESIDUAL_MS, delta=1)
                for change in changes:
                    self.assertAlmostEqual(change, RESIDUAL_MS, delta=1)

    def test_backlog_is_detected_and_uninterrupted_output_is_rejected(self):
        original = self.reference[:PAUSE] + [0] * GAP + self.reference[PAUSE:]
        with self.assertRaisesRegex(AssertionError, "pre-stall timing"):
            markers.compare(self.reference, original, (PAUSE, CHECK))
        markers.compare(self.reference, original, (PAUSE, CHECK), baseline=True)
        with self.assertRaisesRegex(AssertionError, "output-only gap"):
            markers.compare(self.reference, self.reference, (PAUSE, CHECK))

    def test_late_first_window_still_fails_when_the_second_is_current(self):
        late = self.reference[:PAUSE] + [0] * GAP + self.reference[PAUSE:]
        boundary = CHECK + markers.PERIOD
        with self.assertRaisesRegex(AssertionError, "pre-stall timing"):
            markers.compare(self.reference, late[:boundary] + self.reference[boundary:], (PAUSE, CHECK))


if __name__ == "__main__":
    unittest.main()
