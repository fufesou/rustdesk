"""Send physical Android keys and verify the chord received by X11."""

import re
import shlex
import time

from ime import TAB_EVENTS, command, expect_text, key, keyboard_is_visible, screenshot, shell, wait_for
from keyboard_setup import HARDWARE_KEYBOARD
from report import report_pass

EMULATOR_KEYBOARD = rf'(/dev/input/event\d+)\n\s+name:\s+"{re.escape(HARDWARE_KEYBOARD)}"'
EV_KEY = "1"
SYN_REPORT = ("0", "0", "0")
KEY_LEFT_SHIFT, KEY_TAB = "42", "15"
KEY_RIGHT_ALT, KEY_E = "100", "18"
KEY_A, KEY_LEFT, KEY_B = "30", "105", "48"
KEY_DOWN, KEY_UP = "1", "0"
HARDWARE_KEY_INTERVAL_SECONDS = 0.15
KOREAN_TAP_INTERVAL_SECONDS = 0.35
SHIFT_TAB_EVENTS = ["Shift_L down False", "ISO_Left_Tab down True", "ISO_Left_Tab up True", "Shift_L up True"]


def send_hardware_events(transitions, *, interval=HARDWARE_KEY_INTERVAL_SECONDS):
    devices = re.findall(EMULATOR_KEYBOARD, shell("su", "0", "getevent", "-p"))
    if len(devices) != 1:
        raise RuntimeError(f"Expected one emulator hardware keyboard, found {devices!r}")
    (device,) = devices
    commands = []
    for code, value in transitions:
        if commands and interval:
            commands.append(f"sleep {interval}")
        commands.append(shlex.join(("sendevent", device, EV_KEY, code, value)))
        commands.append(shlex.join(("sendevent", device, *SYN_REPORT)))
        # Sample on Android just after SYN_REPORT, excluding the ADB round trip.
        commands.append('read -r uptime rest < /proc/uptime && echo "$uptime"')
    # Release on Android without waiting on X11, so a busy runner cannot hold a key across a repeat.
    samples = shell(shlex.join(("su", "0", "sh", "-c", " && ".join(commands))))
    return tuple(map(float, samples.splitlines()))


def send_hardware_chord(modifier, keycode):
    if not keyboard_is_visible():
        raise AssertionError("Gboard was hidden before the physical key chord")
    send_hardware_events(((modifier, KEY_DOWN), (keycode, KEY_DOWN), (keycode, KEY_UP), (modifier, KEY_UP)))


def verify_german_altgr():
    command("setxkbmap", "de")
    send_hardware_chord(KEY_RIGHT_ALT, KEY_E)
    expect_text("€", "Physical German AltGr+E inserted € while Gboard was open")
    send_hardware_events(((KEY_E, KEY_DOWN), (KEY_E, KEY_UP)))
    expect_text("€e", "The same physical E typed e after AltGr was released")
    key("a")
    expect_text("€ea", "On-screen typing continued after the physical E")


def tab_events():
    return TAB_EVENTS.read_text().splitlines() if TAB_EVENTS.exists() else []


def expect_shift_tab(*, after_typing=False):
    try:
        events = wait_for(
            "X11 did not receive a complete Shift+Tab chord",
            lambda: observed if len(observed := tab_events()) >= len(SHIFT_TAB_EVENTS) else None,
        )
    except AssertionError as error:
        raise AssertionError(f"{error}, got {tab_events()!r}") from error
    if events != SHIFT_TAB_EVENTS:
        raise AssertionError(f"Expected one shifted Tab press and one Tab release, got {events!r}")
    if after_typing:
        report_pass("Continued typing did not produce a delayed duplicate Shift+Tab")
    else:
        report_pass("X11 received exactly one shifted Tab press and one Tab release")


def wait_for_korean_composition(*, active):
    def matches():
        state = shell("dumpsys", "input_method")
        bounds = re.search(r"\bmCursorCandStart=(-?\d+) mCursorCandEnd=(-?\d+)", state)
        if not bounds:
            return False
        start, end = map(int, bounds.groups())
        return 0 <= start < end if active else (start, end) == (-1, -1)

    phase = "active" if active else "committed"
    wait_for(f"Android did not report {phase} Korean composition", matches)
    screenshot(f"korean-{phase}")


def verify_korean_shift_tab(*, after_return):
    failures = []

    def check(probe, *args):
        try:
            probe(*args)
        except AssertionError as error:
            print(f"FAIL {error}", flush=True)
            failures.append(str(error))

    for letter in "rkr":
        key(letter)
        time.sleep(KOREAN_TAP_INTERVAL_SECONDS)
    if after_return:
        wait_for_korean_composition(active=True)
        key("Return")
    expected = "각\n" if after_return else "각"
    check(expect_text, expected, "Korean text before Shift+Tab")
    wait_for_korean_composition(active=not after_return)
    send_hardware_chord(KEY_LEFT_SHIFT, KEY_TAB)
    if not after_return:
        key("Return")
    for letter in "rk":
        key(letter)
    check(expect_text, "각\n가", "Korean input continued after Shift+Tab")
    check(expect_shift_tab)
    if failures:
        raise AssertionError("\n".join(failures))
