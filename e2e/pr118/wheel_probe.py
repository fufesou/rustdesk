"""Observe the installed guest's RustDesk high-resolution wheel."""

from contextlib import closing
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import time

WHEEL_NAME = "RustDesk High Resolution Scroll "
BUS_VIRTUAL = 0x06
UNITS_PER_DETENT = 120
READY_SECONDS = 45
POLL_SECONDS = 0.1
MOBILE_EVENT_TIMEOUT = 25
AXES = ("REL_WHEEL", "REL_HWHEEL", "REL_WHEEL_HI_RES", "REL_HWHEEL_HI_RES")


def wait_for_wheel(evdev):
    deadline = time.monotonic() + READY_SECONDS
    while time.monotonic() < deadline:
        for path in evdev.list_devices():
            device = evdev.InputDevice(path)
            if device.name.startswith(WHEEL_NAME):
                return device
            device.close()
        time.sleep(POLL_SECONDS)
    raise TimeoutError("The installed guest did not expose the RustDesk high-resolution wheel")


def xinput(*args):
    return subprocess.check_output(["xinput", *args], text=True, timeout=5)


def assert_libinput(wheel):
    if os.environ["XDG_SESSION_TYPE"] == "x11":
        if "libinput Natural Scrolling Enabled" not in xinput("list-props", wheel.name):
            raise RuntimeError("Xorg did not attach libinput to the RustDesk wheel")
        return
    devices = subprocess.check_output(["sudo", "libinput", "list-devices"], text=True, timeout=10)
    if wheel.name not in devices:
        raise RuntimeError("libinput did not detect the RustDesk wheel")


def observe(directory):
    import evdev

    with closing(wait_for_wheel(evdev)) as wheel:
        if wheel.info.bustype != BUS_VIRTUAL:
            raise RuntimeError(f"Expected BUS_VIRTUAL, got bus {wheel.info.bustype:#x}")
        assert_libinput(wheel)
        (directory / "wheel.json").write_text(json.dumps({"bus": "BUS_VIRTUAL", "driver": "libinput"}))
        observe_values(evdev.ecodes, wheel, directory)


def observe_values(codes, wheel, directory):
    wanted_codes = {getattr(codes, axis): axis for axis in AXES}
    request = directory / "disable-wheel"
    disabled = directory / "wheel-disabled"
    with (directory / "wheel-events.txt").open("w", buffering=1) as log:
        while True:
            if request.exists() and not disabled.exists():
                xinput("disable", wheel.name)
                disabled.write_text("disabled\n")
            readable, _, _ = select.select([wheel.fd], [], [], POLL_SECONDS)
            if readable:
                for event in wheel.read():
                    if event.type == codes.EV_REL and event.code in wanted_codes:
                        log.write(f"{wanted_codes[event.code]} {event.value}\n")


def verify(directory):
    values = {axis: [] for axis in AXES}
    for row in (directory / "wheel-events.txt").read_text().splitlines():
        axis, value = row.split()
        values[axis].append(int(value))
    for axis, samples in values.items():
        if not samples or min(samples) >= 0 or max(samples) <= 0:
            raise RuntimeError(f"Expected both wheel directions on {axis}; got {samples}")
        print(f"{axis}: {len(samples)} events, range {min(samples)} to {max(samples)}")
    for detent_axis, precise_axis in zip(AXES[:2], AXES[2:]):
        expected = detents(values[precise_axis])
        if values[detent_axis] != expected:
            raise RuntimeError(f"Unexpected {detent_axis} companion detents: expected {expected}, got {values[detent_axis]}")
    print(f"Both axes emit a companion detent per {UNITS_PER_DETENT} accumulated units")


def detents(samples):
    remainder = 0
    steps = []
    for delta in samples:
        remainder += delta
        amount = abs(remainder) // UNITS_PER_DETENT
        if amount:
            signed = amount if remainder > 0 else -amount
            steps.append(signed)
            remainder -= signed * UNITS_PER_DETENT
    return steps


def verify_mobile(directory):
    expected = ["REL_WHEEL_HI_RES -361", "REL_HWHEEL_HI_RES -241",
                "REL_WHEEL_HI_RES 361", "REL_HWHEEL_HI_RES 241"]
    log = directory / "wheel-events.txt"
    observed = []
    deadline = time.monotonic() + MOBILE_EVENT_TIMEOUT
    while time.monotonic() < deadline:
        if log.exists():
            observed = [line for line in log.read_text().splitlines()
                        if line.startswith(("REL_WHEEL_HI_RES ", "REL_HWHEEL_HI_RES "))]
            if len(observed) >= len(expected):
                break
        time.sleep(POLL_SECONDS)
    if observed != expected:
        raise RuntimeError(f"Unexpected Android high-resolution wheel events: {observed}")
    print("Installed Linux wheel received Android scroll on both axes in both directions")
    print("\n".join(observed))


if __name__ == "__main__":
    command, directory = sys.argv[1:]
    {"observe": observe, "verify": verify, "verify-mobile": verify_mobile}[command](Path(directory))
