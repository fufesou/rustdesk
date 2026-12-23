"""Calibrate the delay measurement against a known output and recorder lag."""

from array import array
from itertools import product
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
CAPTURE_WINDOWS = markers.capture_end(CHECK)
CAPTURE_PERIODS = (CAPTURE_WINDOWS + markers.PERIOD - 1) // markers.PERIOD
MONITOR_DELAYS_MS = (0, 100, 120, 160, 240, 300, 400, 440, 460, 600, 980, 1_300, 1_980)
LATE_BY_MS = (markers.WINDOW_MS, 100, 200, 400, 600)
SILENT = (0,) * markers.CARRIER_COUNT
SAMPLES_PER_MS = markers.peers.RATE // markers.SECOND_MS
IMPULSES = (0, int(markers.peers.SILENCE * markers.peers.INT16) + 1)


def interruption(length, impulse):
    pcm = array("h", [0]) * length
    for sample in range(markers.SAMPLES // 2, length, markers.SAMPLES):
        pcm[sample] = impulse
    return pcm


def compare_pcm(source, output):
    with tempfile.TemporaryFile(buffering=0) as host, tempfile.TemporaryFile(buffering=0) as viewer:
        source.tofile(host)
        output.tofile(viewer)
        return markers.compare_recordings(host, viewer, (PAUSE, CHECK))


class RecoveryTiming(unittest.TestCase):
    def setUp(self):
        with tempfile.TemporaryFile(buffering=0) as recording:
            markers.marked_tone().tofile(recording)
            self.reference = markers.levels(recording) * CAPTURE_PERIODS

    def delayed(self, windows):
        return self.reference[-windows:] + self.reference[:-windows]

    def playback(self, latency, phase, late_by=0):
        stop = PAUSE + latency // markers.WINDOW_MS
        resume = stop + GAP
        recovered = resume + RECOVERY + late_by // markers.WINDOW_MS
        output = self.delayed(phase)[:stop] + [SILENT] * GAP
        output += self.delayed(phase + GAP)[resume:recovered]
        output += self.delayed(phase + RESIDUAL_MS // markers.WINDOW_MS)[recovered:]
        return output[:CAPTURE_WINDOWS]

    def test_two_seconds_after_playback_resumes(self):
        for latency in MONITOR_DELAYS_MS:
            for index in range(ALIGNMENTS):
                phase = index * markers.PERIOD // ALIGNMENTS
                output = self.playback(latency, phase)
                gap, changes, offset, from_process, deadline = markers.compare(
                    self.reference, output, (PAUSE, CHECK))
                self.assertEqual(gap, STALL_MS)
                self.assertEqual(offset, latency)
                self.assertAlmostEqual(deadline, RESIDUAL_MS, delta=markers.WINDOW_MS / 2)
                if not latency:
                    self.assertAlmostEqual(from_process, RESIDUAL_MS, delta=1)
                for change in changes:
                    self.assertAlmostEqual(change, RESIDUAL_MS, delta=1)

    def test_late_recovery_cannot_hide_in_the_window_average(self):
        for latency in MONITOR_DELAYS_MS:
            for index in range(ALIGNMENTS):
                phase = index * markers.PERIOD // ALIGNMENTS
                self.check_late_recovery(latency, phase)

    def check_late_recovery(self, latency, phase):
        for extra in LATE_BY_MS:
            output = self.playback(latency, phase, extra)
            with self.assertRaisesRegex(AssertionError, "pre-stall timing"):
                markers.compare(self.reference, output, (PAUSE, CHECK))

    def test_audio_resuming_between_windows(self):
        source = markers.marked_tone() * CAPTURE_PERIODS
        stop = PAUSE * markers.SAMPLES + markers.SAMPLES * 3 // 4
        gap = GAP * markers.SAMPLES
        delay = RESIDUAL_MS * SAMPLES_PER_MS
        transition = stop + gap + RECOVERY * markers.SAMPLES
        for impulse in IMPULSES:
            output = source[:stop] + interruption(gap, impulse) + source[stop:transition - gap]
            output += source[transition - delay:-delay]
            with self.subTest(impulse=impulse):
                result = compare_pcm(source, output)
                self.assertAlmostEqual(result[-1], RESIDUAL_MS, delta=markers.WINDOW_MS / 2)

    def test_second_gap_cannot_move_the_deadline(self):
        late_by = 400
        second = PAUSE + GAP + 500 // markers.WINDOW_MS
        late = CHECK + late_by // markers.WINDOW_MS
        for length in (GAP + 1, GAP, markers.MIN_GAP_MS // markers.WINDOW_MS):
            output = self.playback(0, 0, late_by=late_by)
            output[second:second + length] = [SILENT] * length
            output[second + length:late] = self.delayed(GAP + length)[second + length:late]
            with self.subTest(length=length), self.assertRaisesRegex(AssertionError, "Multiple output gaps"):
                markers.compare(self.reference, output, (PAUSE, CHECK))

    def test_short_first_gap_between_windows_cannot_move_the_deadline(self):
        source = markers.marked_tone() * CAPTURE_PERIODS
        first = markers.MIN_GAP_MS * SAMPLES_PER_MS
        second = STALL_MS * SAMPLES_PER_MS - first
        later = PAUSE * markers.SAMPLES + 140 * SAMPLES_PER_MS
        late_by = 200 * SAMPLES_PER_MS
        delay = RESIDUAL_MS * SAMPLES_PER_MS
        for ms, impulse in product(range(markers.WINDOW_MS), IMPULSES):
            stop = PAUSE * markers.SAMPLES + ms * SAMPLES_PER_MS
            switch = stop + first + RECOVERY * markers.SAMPLES + late_by
            output = source[:stop] + interruption(first, impulse) + source[stop:later - first]
            output += array("h", [0]) * second + source[later - first:switch - first - second]
            output += source[switch - delay:-delay]
            with self.subTest(ms=ms, impulse=impulse):
                with self.assertRaisesRegex(AssertionError, "Multiple output gaps"):
                    compare_pcm(source, output)

    def test_truncated_last_period_is_rejected(self):
        latency = 1_300
        truncated = CHECK + latency // markers.WINDOW_MS + 2 * markers.PERIOD - 1
        output = self.playback(latency, 0)[:truncated]
        with self.assertRaisesRegex(AssertionError, "of .* windows"):
            markers.compare(self.reference, output, (PAUSE, CHECK))

    def test_unusable_audio_at_deadline_is_rejected(self):
        output = self.playback(0, 0)
        output[CHECK] = SILENT
        with self.assertRaisesRegex(AssertionError, "Silent marker"):
            markers.compare(self.reference, output, (PAUSE, CHECK))
        output[CHECK] = (markers.AMPLITUDE,) * markers.CARRIER_COUNT
        with self.assertRaisesRegex(AssertionError, "Unusable marker"):
            markers.compare(self.reference, output, (PAUSE, CHECK))

    def test_backlog_is_detected_and_uninterrupted_output_is_rejected(self):
        original = self.reference[:PAUSE] + [SILENT] * GAP + self.reference[PAUSE:]
        with self.assertRaisesRegex(AssertionError, "pre-stall timing"):
            markers.compare(self.reference, original, (PAUSE, CHECK))
        markers.compare(self.reference, original, (PAUSE, CHECK), baseline=True)
        with self.assertRaisesRegex(AssertionError, "output-only gap"):
            markers.compare(self.reference, self.reference, (PAUSE, CHECK))

    def test_late_first_window_still_fails_when_the_second_is_current(self):
        late = self.reference[:PAUSE] + [SILENT] * GAP + self.reference[PAUSE:]
        boundary = CHECK + markers.PERIOD
        with self.assertRaisesRegex(AssertionError, "pre-stall timing"):
            markers.compare(self.reference, late[:boundary] + self.reference[boundary:], (PAUSE, CHECK))

    def test_late_second_window_fails_after_timely_recovery(self):
        boundary = CHECK + markers.PERIOD
        late = self.playback(0, 0)[:boundary] + self.delayed(GAP)[boundary:]
        with self.assertRaisesRegex(AssertionError, "pre-stall timing"):
            markers.compare(self.reference, late, (PAUSE, CHECK))


if __name__ == "__main__":
    unittest.main()
