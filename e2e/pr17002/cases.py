"""Run native keyboard scenarios against the Android and X11 fixture."""

import argparse
import re
import shlex
import struct
import subprocess

from ime import (
    EDITOR,
    HEIGHT,
    LEFT_ARROW_EVENTS,
    TAB_EVENTS,
    WAIT_SECONDS,
    WIDTH,
    choose_tomorrow,
    command,
    expect_text,
    key,
    keyboard_is_visible,
    long_press_space,
    open_keyboard,
    remote_keybar_is_visible,
    run_test,
    screenshot,
    shell,
    tap,
    wait_for,
)
from keyboard_setup import HARDWARE_KEYBOARD, enable_korean, gboard_bounds, prepare_keyboard, tap_gboard_label

RGBA_8888 = 1
BYTES_PER_PIXEL = 4
LEGACY_KEYBOARD_CENTER = (180, 1245)
LEGACY_KEYBOARD_ICON_EDGE = (180, 1235)
LEGACY_TOOLBAR_SAMPLE = (180, 1228)
TOOLBAR_BLUE = bytes((0, 113, 255))
ICON_WHITE = bytes((255, 255, 255))
EMULATOR_KEYBOARD = rf'(/dev/input/event\d+)\n\s+name:\s+"{re.escape(HARDWARE_KEYBOARD)}"'
EV_KEY = "1"
SYN_REPORT = ("0", "0", "0")
KEY_LEFT_SHIFT, KEY_TAB = "42", "15"
KEY_RIGHT_ALT, KEY_E = "100", "18"
KEY_A, KEY_LEFT, KEY_B = "30", "105", "48"
KEY_DOWN, KEY_UP = "1", "0"
HARDWARE_KEY_INTERVAL_SECONDS = 0.15
SHIFT_TAB_EVENTS = ["Shift_L down False", "ISO_Left_Tab down True", "ISO_Left_Tab up True", "Shift_L up True"]
LEFT_EVENTS = ["down", "up"]
ENGLISH_TEXT = "des\na\ntomorrow works"
KOREAN_TEXT = ENGLISH_TEXT + "\n각"


def open_keyboard_in_editor():
    open_keyboard()
    command("wmctrl", "-a", EDITOR)
    screenshot("keyboard-open")


def dismiss_keyboard():
    shell("input", "keyevent", "KEYCODE_BACK")
    wait_for("System Back did not dismiss Gboard", lambda: not keyboard_is_visible() and not remote_keybar_is_visible())


def dismiss_and_type(expected):
    dismiss_keyboard()
    send_hardware_events(((KEY_A, KEY_DOWN), (KEY_A, KEY_UP)))
    expect_text(expected, "A physical key still reached the editor after dismissal")
    if remote_keybar_is_visible() or keyboard_is_visible():
        raise AssertionError("A physical key reopened the dismissed Android IME")


def english_keyboard():
    open_keyboard_in_editor()
    for letter in "des":
        key(letter)
    expect_text("des", "The X11 editor received the English prefix from Gboard")
    send_hardware_chord(KEY_LEFT_SHIFT, KEY_TAB)
    expect_shift_tab()
    key("k")
    expect_text("desk", "Native typing resumed after Shift+Tab")
    key("Backspace")
    expect_text("des", "Native Backspace deleted the last character")
    key("Return")
    expect_text("des\n", "Native Return inserted a line break")
    dismiss_and_type("des\na")
    open_keyboard()
    expect_text("des\na", "A single tap reopened Gboard without changing the X11 editor text")
    key("Return")
    expect_text("des\na\n", "Return reached X11 after reopening Gboard")
    for letter in "tomorow":
        key(letter)
    expect_text("des\na\ntomorow", "Gboard typing after reopening reached the X11 editor")
    choose_tomorrow()
    # Gboard can defer the space after a candidate until the next letter.
    expect_text(("des\na\ntomorrow", "des\na\ntomorrow "), "Selecting the Gboard candidate corrected the composing word")
    for letter in "works":
        key(letter)
    expect_text(ENGLISH_TEXT, "Native typing continued after the correction")


def select_gboard_layout(label):
    long_press_space()
    tap_gboard_label(label)
    wait_for("Gboard's keyboard picker did not close", lambda: not gboard_bounds("Change keyboard"))
    if not keyboard_is_visible():
        print("The Gboard picker dismissed the keyboard; reopening it after changing layouts.", flush=True)
        open_keyboard()


def open_korean_keyboard():
    select_gboard_layout("두벌식")
    screenshot("korean-keyboard")


def korean_keyboard():
    key("Return")
    prefix = ENGLISH_TEXT + "\n"
    expect_text(prefix, "Native Return finished the English text")
    open_korean_keyboard()
    # On the 2-Bulsik layout, the QWERTY positions r and k are ㄱ and ㅏ.
    for button, syllable, action in (
        ("r", "ㄱ", "started the syllable"),
        ("k", "가", "composed the vowel"),
        ("r", "각", "composed the final consonant"),
        ("Backspace", "가", "deleted the final consonant"),
        ("r", "각", "retyped the final consonant"),
    ):
        key(button)
        expect_text(prefix + syllable, f"Gboard Korean {action}")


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


def tab_events():
    return TAB_EVENTS.read_text().splitlines() if TAB_EVENTS.exists() else []


def expect_shift_tab():
    events = wait_for(
        "X11 did not receive both key releases",
        lambda: observed if len(observed := tab_events()) >= len(SHIFT_TAB_EVENTS) else None,
    )
    if events != SHIFT_TAB_EVENTS:
        raise AssertionError(f"Expected one shifted Tab press and one Tab release, got {events!r}")
    print("PASS X11 received exactly one shifted Tab press and one Tab release", flush=True)


def korean_shift_tab():
    open_keyboard_in_editor()
    open_korean_keyboard()
    for letter in "rkr":
        key(letter)
    expect_text("각", "Gboard composed a Korean syllable before Shift+Tab")
    send_hardware_chord(KEY_LEFT_SHIFT, KEY_TAB)
    wait_for("X11 did not receive Tab up", lambda: any("Tab up " in event for event in tab_events()))
    key("Return")
    for letter in "rk":
        key(letter)
    expect_text("각\n가", "Korean input continued after Shift+Tab")
    expect_shift_tab()


def altgr_keyboard():
    key("Return")
    prefix = KOREAN_TEXT + "\n"
    expect_text(prefix, "Native Return finished the Korean text")
    select_gboard_layout("QWERTY")
    command("setxkbmap", "de")
    send_hardware_chord(KEY_RIGHT_ALT, KEY_E)
    expect_text(prefix + "€", "Physical German AltGr+E inserted € while Gboard was open")
    key("a")
    expect_text(prefix + "€a", "Native typing continued after releasing physical AltGr")


def native_keyboard():
    english_keyboard()
    korean_keyboard()
    altgr_keyboard()


def legacy_toolbar_visible():
    frame = subprocess.check_output(["adb", "exec-out", "screencap"], timeout=WAIT_SECONDS)
    width, height, pixel_format = struct.unpack_from("<III", frame)
    if (width, height, pixel_format) != (WIDTH, HEIGHT, RGBA_8888):
        raise RuntimeError(f"Unexpected API 29 screenshot format: {width}x{height}, format {pixel_format}")
    header_size = len(frame) - width * height * BYTES_PER_PIXEL

    def rgb(point):
        x, y = point
        offset = header_size + (y * width + x) * BYTES_PER_PIXEL
        return frame[offset : offset + 3]

    return rgb(LEGACY_TOOLBAR_SAMPLE) == TOOLBAR_BLUE and rgb(LEGACY_KEYBOARD_ICON_EDGE) == ICON_WHITE


def open_legacy_keyboard():
    # Android 10 reports empty accessibility bounds for the remote toolbar icons.
    try:
        wait_for("The API 29 remote keyboard icon did not render", legacy_toolbar_visible)
    finally:
        screenshot("legacy-toolbar")
    tap(*LEGACY_KEYBOARD_CENTER)
    wait_for("A single tap on RustDesk's keyboard button did not show Gboard", keyboard_is_visible)


def legacy_keyboard_bounds():
    status = shell("dumpsys", "input")
    region = re.search(
        r"name='Window\{[^}]+ InputMethod\}'[^\n]*visible=true[^\n]*touchableRegion=\[(\d+),(\d+)\]\[(\d+),\d+\]",
        status,
    )
    return tuple(map(int, region.groups())) if region else None


def complete_left_events():
    if LEFT_ARROW_EVENTS.exists():
        events = LEFT_ARROW_EVENTS.read_text().splitlines()
        if len(events) >= len(LEFT_EVENTS):
            return events
    return None


def type_with_dismissed_keyboard():
    dismiss_keyboard()
    for keycode, label, expected in ((KEY_A, "A", "a"), (KEY_LEFT, "Left", "a"), (KEY_B, "B", "ba")):
        send_hardware_events(((keycode, KEY_DOWN), (keycode, KEY_UP)))
        if keycode == KEY_LEFT:
            events = wait_for("X11 did not receive a complete Left Arrow press and release", complete_left_events)
            if events != LEFT_EVENTS:
                raise AssertionError(f"Expected one Left Arrow press and release, got {events!r}")
        expect_text(expected, f"X11 text after physical {label} with Gboard dismissed")
        if remote_keybar_is_visible() or keyboard_is_visible():
            raise AssertionError(f"Physical {label} reopened the dismissed Android IME")


def legacy_dismissal():
    open_legacy_keyboard()
    command("wmctrl", "-a", EDITOR)
    screenshot("keyboard-open")
    type_with_dismissed_keyboard()
    screenshot("keyboard-dismissed")
    open_legacy_keyboard()
    screenshot("keyboard-reopened")
    expect_text("ba", "A single tap reopened Gboard without changing the editor text")
    bounds = wait_for("API 29 Gboard did not expose its touchable keyboard rectangle", legacy_keyboard_bounds)
    key("c", bounds)
    expect_text("bca", "Native input resumed at the X11 cursor after reopening Gboard")
    key("Backspace", bounds)
    expect_text("ba", "Backspace removed the letter typed after reopening Gboard")
    key("Backspace", bounds)
    expect_text("a", "Backspace removed the preceding remote letter and preserved the suffix")
    key("c", bounds)
    expect_text("ca", "Typing continued before the retained suffix")
    if (events := LEFT_ARROW_EVENTS.read_text().splitlines()) != LEFT_EVENTS:
        raise AssertionError(f"Expected only one Left Arrow press and release, got {events!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("api", choices=("29", "34"))
    parser.add_argument("--korean-shift-tab", action="store_true", help="Run only the API 34 Korean shortcut reproduction")
    args = parser.parse_args()
    if args.korean_shift_tab and args.api != "34":
        parser.error("--korean-shift-tab requires Android API 34")
    actual = shell("getprop", "ro.build.version.sdk")
    if actual != args.api:
        raise RuntimeError(f"Expected Android API {args.api}, got {actual}")
    exercise = korean_shift_tab if args.korean_shift_tab else {"29": legacy_dismissal, "34": native_keyboard}[args.api]
    print(f"Running the end-to-end cases on Android API {actual}", flush=True)
    setup_keyboard = enable_korean if args.korean_shift_tab else {"34": prepare_keyboard}.get(args.api)
    run_test(exercise, setup_keyboard=setup_keyboard)


if __name__ == "__main__":
    main()
