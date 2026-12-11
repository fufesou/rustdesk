"""Send physical Android keys and verify the chord received by X11."""

import re
import shlex

from ime import TAB_EVENTS, command, expect_text, key, keyboard_is_visible, shell, wait_for
from keyboard_setup import HARDWARE_KEYBOARD

EMULATOR_KEYBOARD = rf'(/dev/input/event\d+)\n\s+name:\s+"{re.escape(HARDWARE_KEYBOARD)}"'
EV_KEY = "1"
SYN_REPORT = ("0", "0", "0")
KEY_LEFT_SHIFT, KEY_TAB = "42", "15"
KEY_RIGHT_ALT, KEY_E = "100", "18"
KEY_A, KEY_LEFT, KEY_B = "30", "105", "48"
KEY_DOWN, KEY_UP = "1", "0"
HARDWARE_KEY_INTERVAL_SECONDS = 0.15
SHIFT_TAB_EVENTS = ["Shift_L down False", "ISO_Left_Tab down True", "ISO_Left_Tab up True", "Shift_L up True"]


def send_hardware_events(transitions):
    devices = re.findall(EMULATOR_KEYBOARD, shell("su", "0", "getevent", "-p"))
    if len(devices) != 1:
        raise RuntimeError(f"Expected one emulator hardware keyboard, found {devices!r}")
    (device,) = devices
    commands = []
    for code, value in transitions:
        if commands:
            commands.append(f"sleep {HARDWARE_KEY_INTERVAL_SECONDS}")
        commands.append(shlex.join(("sendevent", device, EV_KEY, code, value)))
        commands.append(shlex.join(("sendevent", device, *SYN_REPORT)))
    # Release on Android without waiting on X11, so a busy runner cannot hold a key across a repeat.
    shell(shlex.join(("su", "0", "sh", "-c", " && ".join(commands))))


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


def expect_shift_tab():
    try:
        events = wait_for(
            "X11 did not receive a complete Shift+Tab chord",
            lambda: observed if len(observed := tab_events()) >= len(SHIFT_TAB_EVENTS) else None,
        )
    except AssertionError as error:
        raise AssertionError(f"{error}, got {tab_events()!r}") from error
    if events != SHIFT_TAB_EVENTS:
        raise AssertionError(f"Expected one shifted Tab press and one Tab release, got {events!r}")
    print("PASS X11 received exactly one shifted Tab press and one Tab release", flush=True)
