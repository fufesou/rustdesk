"""Measure a change in audio delay without relying on either device's clock."""

from array import array
import cmath
from contextlib import ExitStack
import math
import os
from pathlib import Path
import tempfile
import time

import peers


PERIOD_MS = 2_000
WINDOW_MS = 20
SECOND_MS = 1_000
SAMPLES = peers.RATE * WINDOW_MS // SECOND_MS
BYTES = SAMPLES * array("h").itemsize
PERIOD = PERIOD_MS // WINDOW_MS
AMPLITUDE = 0.25
MODULATION = 0.75
MIN_MODULATION = 0.2
CARRIER_COUNT = 3
# The 20 ms window spans seven cycles of separation between adjacent tones.
SPACING_HZ = 350
AXES = tuple(cmath.exp(1j * math.tau * i / CARRIER_COUNT) for i in range(CARRIER_COUNT))
STEPS = tuple(math.tau * (peers.FREQUENCY + i * SPACING_HZ) / peers.RATE
              for i in range(CARRIER_COUNT))
BASIS = tuple(tuple(cmath.exp(-1j * step * i) for i in range(SAMPLES)) for step in STEPS)
MAX_EXTRA_MS = 100
MIN_GAP_MS = 40
RECOVERY_MS = 2_000
RECOVERY_WINDOWS = RECOVERY_MS // WINDOW_MS
TRACE_WINDOWS = 200 // WINDOW_MS
SETTLE_SECONDS = 1
REFERENCE = "/home/rdhost/.rd534-runtime/pulse"
MONITOR = ["parec", "--device=rd534.monitor", "--channels=1", "--format=s16le",
           f"--rate={peers.RATE}", f"--latency-msec={WINDOW_MS}"]


def marked_tone():
    # Three envelopes 120 degrees apart encode time even in one short window.
    # Their sum stays constant, so a shared volume change preserves the angle.
    length = PERIOD * SAMPLES
    peak = peers.INT16 * AMPLITUDE

    def sample(i):
        point = cmath.exp(1j * math.tau * i / length)
        return int(peak * sum((1 + MODULATION * (point * axis.conjugate()).real) * math.sin(step * i)
                              for step, axis in zip(STEPS, AXES)))

    return array("h", map(sample, range(length)))


def position(amplitudes):
    if min(amplitudes) < peers.SILENCE:
        raise AssertionError("Silent marker at the recovery deadline")
    vector = sum(level * axis for level, axis in zip(amplitudes, AXES))
    if 2 * abs(vector) / sum(amplitudes) < MIN_MODULATION:
        raise AssertionError("Unusable marker at the recovery deadline")
    return vector / abs(vector)


def phase(levels, start, device):
    segment = levels[start:start + PERIOD]
    if len(segment) != PERIOD:
        raise AssertionError(f"{device} at {start} has {len(segment)} of {PERIOD} windows")
    silent = sum(level < peers.SILENCE for level in segment)
    print(f"{device} at {start} · range {min(segment):.5f} to {max(segment):.5f} · "
          f"{silent} silent windows · longest gap {longest_gap(segment)[0]} ms", flush=True)
    if silent:
        raise AssertionError(f"Silent marker period on {device} at {start}")
    component = sum(level * cmath.exp(1j * math.tau * i / PERIOD)
                    for i, level in enumerate(segment, start))
    depth = 2 * abs(component) / sum(segment)
    if depth < MIN_MODULATION:
        raise AssertionError(f"Unusable modulation depth {depth:.3f}")
    return component / abs(component)


def trace_delay(measure, resume):
    def reading(index):
        try:
            return f"{measure(index):+.0f}"
        except AssertionError as error:
            return f"[{error}]"

    for center in (0, RECOVERY_WINDOWS // 2, RECOVERY_WINDOWS):
        start = max(0, center - TRACE_WINDOWS)
        delays = (reading(resume + i) for i in range(start, center + TRACE_WINDOWS))
        print(f"Marker delay from {start * WINDOW_MS} ms in steps of {WINDOW_MS} ms · "
              f"{' '.join(delays)}", flush=True)


def compare(host_markers, viewer_markers, interval, *, baseline=False, resume_window=None):
    host = [row[0] for row in host_markers]
    viewer = [row[0] for row in viewer_markers]
    before, after = interval
    gap, end = output_gap(viewer[before:after])
    if resume_window is not None and end != resume_window:
        raise AssertionError("Marker and PCM playback resume times differ")
    if not MIN_GAP_MS <= gap < PERIOD_MS // 2 or min(host[before:after]) < peers.SILENCE:
        raise AssertionError(f"Expected an output-only gap, measured {gap} ms")
    original = phase(viewer, before - PERIOD, "Android") / phase(host, before - PERIOD, "Linux")

    def shift(start):
        resumed = phase(viewer, start, "Android") / phase(host, start, "Linux")
        return cmath.phase(resumed / original) * PERIOD_MS / math.tau

    def instant_shift(index):
        instant = position(host_markers[index]) / position(viewer_markers[index])
        return cmath.phase(instant / original) * PERIOD_MS / math.tau

    # The device and the recording path buffer audio after the app is resumed.
    # Count two seconds of playback from the end of the recorded gap.
    first = before + end + RECOVERY_WINDOWS
    offset = (first - after) * WINDOW_MS
    from_process = shift(after)
    print(f"Playback resume offset {offset} ms. "
          f"Change measured from process resume {from_process:+.1f} ms", flush=True)
    measurements = [shift(first), shift(first + PERIOD)]
    trace_delay(instant_shift, before + end)
    deadline = instant_shift(first)
    print(f"Deadline change {deadline:+.1f} ms in the first {WINDOW_MS} ms at {RECOVERY_MS} ms", flush=True)
    print(f"Output gap {gap} ms, change in audio delay {measurements} ms", flush=True)
    readings = [deadline, *measurements]
    if baseline and not all(delta > MAX_EXTRA_MS for delta in readings):
        raise AssertionError("The original receiver did not reproduce the backlog")
    if not baseline and any(abs(delta) > MAX_EXTRA_MS for delta in readings):
        raise AssertionError("Output did not return to the pre-stall timing")
    return gap, measurements, offset, from_process, deadline


def longest_gap(levels):
    longest = current = end = 0
    for index, level in enumerate(levels, 1):
        current = current + WINDOW_MS if level < peers.SILENCE else 0
        if current > longest:
            longest, end = current, index
    return longest, end


def output_gap(levels):
    gap, end = longest_gap(levels)
    start = end - gap // WINDOW_MS
    # A second interruption would let the deadline move to a later restart.
    if longest_gap(levels[:start])[0] >= MIN_GAP_MS or longest_gap(levels[end:])[0] >= MIN_GAP_MS:
        raise AssertionError("Multiple output gaps during one playback pause")
    return gap, end


def record(files, processes, args):
    audio = files.enter_context(tempfile.TemporaryFile(buffering=0))
    processes.enter_context(peers.running(args, stdout=audio))
    return audio


def windows(recording):
    return os.fstat(recording.fileno()).st_size // BYTES


def capture_end(after):
    # Sound can resume anywhere in the gap search interval. Allow one partial
    # window for sample alignment and retain both full measurement periods.
    return after + RECOVERY_WINDOWS + 2 * PERIOD + 1


def wait_for_recordings(host, viewer, after):
    target = capture_end(after)
    deadline = time.monotonic() + peers.TIMEOUT
    while min(windows(host), windows(viewer)) < target:
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Expected {target} windows, recorded {windows(host)} and {windows(viewer)}")
        time.sleep(WINDOW_MS / SECOND_MS)


def levels(recording, skip_samples=0):
    start = skip_samples * array("h").itemsize
    count = (os.fstat(recording.fileno()).st_size - start) // BYTES
    recording.seek(start)
    scale = 2 / (peers.INT16 * SAMPLES)
    result = []
    for _ in range(count):
        pcm = array("h", recording.read(BYTES))
        if len(pcm) != SAMPLES:
            raise RuntimeError("Incomplete marker window")
        result.append(tuple(scale * abs(sum(x * y for x, y in zip(pcm, basis))) for basis in BASIS))
    return result


def resume_sample(pcm):
    # A 40 ms interruption can contain only one full 20 ms marker window.
    minimum = peers.RATE * MIN_GAP_MS // SECOND_MS
    threshold = peers.SILENCE * peers.INT16

    def audible(index):
        return 0 <= index < len(pcm) and abs(pcm[index]) >= threshold

    quiet = 0
    resume = None
    for index in range(len(pcm)):
        # An isolated impulse in the monitor is not a return of the tone.
        if not audible(index) or not (audible(index - 1) or audible(index + 1)):
            quiet += 1
            if quiet == minimum and resume is not None:
                raise AssertionError("Multiple output gaps during one playback pause")
            continue
        if quiet >= minimum:
            resume = index
        quiet = 0
    if resume is None:
        raise AssertionError("Missing output interruption or playback resume")
    return resume


def compare_recordings(host, viewer, interval, *, baseline=False):
    before, after = interval
    viewer.seek(before * BYTES)
    pcm = array("h", viewer.read((after - before) * BYTES))
    if len(pcm) != (after - before) * SAMPLES:
        raise AssertionError("Incomplete interruption recording")
    end, offset = divmod(resume_sample(pcm), SAMPLES)
    return compare(levels(host, offset), levels(viewer, offset), interval,
                   baseline=baseline, resume_window=end)


def verify_recovery(pause, *, baseline):
    reference = ["sudo", "-n", "-Hu", "rdhost", "/usr/bin/env", "-i", "HOME=/home/rdhost",
                 "PATH=/usr/bin:/bin", f"PULSE_SERVER=unix:{REFERENCE}/native", *MONITOR]
    with ExitStack() as files:
        with ExitStack() as processes:
            host = record(files, processes, reference)
            viewer = record(files, processes, MONITOR)
            time.sleep(SETTLE_SECONDS + PERIOD_MS / SECOND_MS)
            before = min(windows(host), windows(viewer))
            if before < PERIOD:
                raise RuntimeError("Insufficient reference audio before the pause")
            pause()
            after = max(windows(host), windows(viewer)) + RECOVERY_WINDOWS
            wait_for_recordings(host, viewer, after)
        gap, shifts, offset, from_process, deadline = compare_recordings(
            host, viewer, (before, after), baseline=baseline)
    values = ", ".join(f"{shift:+.1f}" for shift in shifts)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
        print(f"- At {RECOVERY_MS} ms after sound resumed, the first {WINDOW_MS} ms of output "
              f"had {deadline:+.1f} ms of extra delay.", file=summary)
        print(f"- Output gap {gap} ms. Relative delay changes in two consecutive "
              f"{PERIOD_MS} ms windows starting {RECOVERY_MS} ms after sound resumed were {values} ms.",
              file=summary)
        print(f"- Recorded sound resumed {offset:+d} ms relative to the process resume check. "
              f"The window starting {RECOVERY_MS} ms after that check gave {from_process:+.1f} ms.",
              file=summary)
