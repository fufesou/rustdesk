"""Run native keyboard scenarios against the Android and X11 fixture."""

import argparse
import re
import struct
import subprocess
import time

from ime import (
    EDITOR,
    HEIGHT,
    LEFT_ARROW_EVENTS,
    WAIT_SECONDS,
    WIDTH,
    command,
    expect_text,
    key,
    keyboard_bounds,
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
from hardware import (
    KEY_A, KEY_B, KEY_DOWN, KEY_LEFT, KEY_LEFT_SHIFT, KEY_TAB, KEY_UP, KOREAN_TAP_INTERVAL_SECONDS,
    expect_shift_tab, send_hardware_chord, send_hardware_events, verify_german_altgr, verify_korean_shift_tab,
)
from keyboard_setup import enable_german_hardware, enable_korean, gboard_bounds, tap_gboard_label
from word_edit import check_english_edits, choose_candidate, prepare_direct_touch, replace_all_from_toolbar, replace_word

RGBA_8888 = 1
BYTES_PER_PIXEL = 4
LEGACY_KEYBOARD_CENTER = (180, 1245)
LEGACY_KEYBOARD_ICON_EDGE = (180, 1235)
LEGACY_TOOLBAR_SAMPLE = (180, 1228)
TOOLBAR_BLUE = bytes((0, 113, 255))
ICON_WHITE = bytes((255, 255, 255))
LEFT_EVENTS = ["down", "up"]
ENGLISH_TEXT = "des\na\ntomorrow works"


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
    ensure_english_gboard()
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
    choose_candidate("tomorrow")
    # Gboard can defer the space after a candidate until the next letter.
    expect_text(("des\na\ntomorrow", "des\na\ntomorrow "), "Selecting the Gboard candidate corrected the composing word")
    for letter in "works":
        key(letter)
    expect_text(ENGLISH_TEXT, "Native typing continued after the correction")
    # The editor consumes Tab, so a late duplicate would not change its text.
    expect_shift_tab(after_typing=True)


def select_gboard_layout(label):
    long_press_space()
    tap_gboard_label(label)
    wait_for("Gboard's keyboard picker did not close", lambda: not gboard_bounds("Change keyboard"))
    if not keyboard_is_visible():
        print("The Gboard picker dismissed the keyboard; reopening it after changing layouts.", flush=True)
        open_keyboard()


def open_korean_keyboard():
    def selected():
        return re.search(r"^\s*currentEntry=.*?languageTag=ko, variant=korean_two_bulsik,",
                         shell("dumpsys", "input_method"), re.MULTILINE)

    if not selected():
        select_gboard_layout("두벌식")
    wait_for("Gboard did not activate Korean 2-Bulsik", selected)
    screenshot("korean-keyboard")


def ensure_english_gboard():
    # On an English-only Gboard there is no second soft layout to select.
    state = shell("dumpsys", "input_method")
    if not re.search(r"^\s*currentEntry=.*?languageTag=en-US, variant=qwerty,", state, re.MULTILINE):
        select_gboard_layout("QWERTY")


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


def korean_shift_tab(*, after_return=False):
    open_keyboard_in_editor()
    open_korean_keyboard()
    verify_korean_shift_tab(after_return=after_return)


def korean_words():
    open_keyboard_in_editor()
    open_korean_keyboard()
    type_korean_words("")


def type_korean_words(prefix):
    bounds = keyboard_bounds()
    for keys, word in (("dkssud", "안녕"), ("dkssudgktpdy", "안녕하세요")):
        for letter in keys:
            key(letter, bounds)
            time.sleep(KOREAN_TAP_INTERVAL_SECONDS)
        expect_text(prefix + word, f"Gboard composed {word}")
        key("Return", bounds)
        prefix += word + "\n"
        expect_text(prefix, f"Return committed {word} on its own line")
    return prefix


def altgr_keyboard():
    open_keyboard_in_editor()
    expect_text("", "The German AltGr case started in an empty editor")
    ensure_english_gboard()
    verify_german_altgr()


def edit_word():
    open_keyboard_in_editor()
    ensure_english_gboard()
    replace_word(dismiss_keyboard)


def native_keyboard():
    english_keyboard()
    korean_keyboard()
    key("Return")
    prefix = ENGLISH_TEXT + "\n각\n"
    expect_text(prefix, "Native Return finished the Korean text")
    prefix = type_korean_words(prefix)
    select_gboard_layout("QWERTY")
    key("a")
    expect_text(prefix + "a", "Gboard resumed English input after Korean")
    replace_all_from_toolbar(prefix + "a")
    check_english_edits("tomorrow works")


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
    cases = {
        "korean-shift-tab": (korean_shift_tab, enable_korean),
        "korean-shift-tab-after-return": (lambda: korean_shift_tab(after_return=True), enable_korean),
        "korean-words": (korean_words, enable_korean),
        "german-altgr": (altgr_keyboard, enable_german_hardware),
        "edit-word": (edit_word, prepare_direct_touch),
    }
    options = parser.add_mutually_exclusive_group()
    for name in cases:
        options.add_argument(f"--{name}", dest="case", action="store_const", const=name,
                             help=f"Run only the Android 14 {name} case")
    args = parser.parse_args()
    if args.case and args.api != "34":
        parser.error(f"--{args.case} requires Android API 34")
    actual = shell("getprop", "ro.build.version.sdk")
    if actual != args.api:
        raise RuntimeError(f"Expected Android API {args.api}, got {actual}")
    default = (legacy_dismissal, None) if args.api == "29" else (native_keyboard, enable_korean)
    exercise, setup = cases.get(args.case, default)
    print(f"Running {args.case or 'native keyboard'} on Android API {actual}", flush=True)
    run_test(exercise, setup_keyboard=setup)


if __name__ == "__main__":
    main()
