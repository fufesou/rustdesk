"""Run native keyboard scenarios against the Android and X11 fixture."""

import argparse
import re
import shlex
import struct
import subprocess

from ime import (
    EDITOR,
    GBOARD,
    HEIGHT,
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
    screen,
    screenshot,
    shell,
    tap,
    wait_for,
)

RGBA_8888 = 1
BYTES_PER_PIXEL = 4
LEGACY_KEYBOARD_CENTER = (180, 1245)
LEGACY_KEYBOARD_ICON_EDGE = (180, 1235)
LEGACY_TOOLBAR_SAMPLE = (180, 1228)
TOOLBAR_BLUE = bytes((0, 113, 255))
ICON_WHITE = bytes((255, 255, 255))
GBOARD_PACKAGE = GBOARD.split("/")[0]
GBOARD_SETTINGS = f"{GBOARD_PACKAGE}/com.google.android.apps.inputmethod.latin.preference.SettingsActivity"
EDITABLE_LABEL_CLASSES = {"android.widget.EditText", "android.widget.AutoCompleteTextView"}
PIXEL_LAUNCHER = "com.google.android.apps.nexuslauncher"
EMULATOR_KEYBOARD = r'(/dev/input/event\d+)\n\s+name:\s+"AT Translated Set 2 keyboard"'
EV_KEY = "1"
SYN_REPORT = ("0", "0", "0")
KEY_LEFT_SHIFT, KEY_TAB = "42", "15"
KEY_DOWN, KEY_UP = "1", "0"
SHIFT_TAB_EVENTS = ["Shift_L down False", "ISO_Left_Tab down True", "ISO_Left_Tab up True", "Shift_L up True"]


def gboard_bounds(label, *, selected=False):
    for node in screen().iter("node"):
        if node.get("package") != GBOARD_PACKAGE or node.get("class") in EDITABLE_LABEL_CLASSES:
            continue
        if label.casefold() not in (node.get("text", "").casefold(), node.get("content-desc", "").casefold()):
            continue
        if selected and node.get("selected") != "true":
            continue
        left, top, right, bottom = map(int, re.findall(r"\d+", node.get("bounds", "")))
        if right > left and bottom > top:
            return left, top, right, bottom
    return None


def tap_gboard_label(label):
    left, top, right, bottom = wait_for(f"Gboard did not show {label!r}", lambda: gboard_bounds(label))
    tap((left + right) / 2, (top + bottom) / 2)


def gboard_search_is_focused():
    return any(
        node.get("package") == GBOARD_PACKAGE
        and node.get("class") in EDITABLE_LABEL_CLASSES
        and node.get("focused") == "true"
        for node in screen().iter("node")
    )


def enable_korean():
    shell("am", "start", "-W", "-n", GBOARD_SETTINGS)
    # The unused launcher can show an ANR dialog over Settings on a cold boot.
    shell("am", "force-stop", PIXEL_LAUNCHER)
    tap_gboard_label("Languages")
    tap_gboard_label("Add keyboard")
    tap_gboard_label("Search for a language")
    wait_for("Gboard language search did not take focus", gboard_search_is_focused)
    shell("input", "text", "Korean")
    tap_gboard_label("Korean")
    wait_for("Gboard did not select the Korean 2-Bulsik layout", lambda: gboard_bounds("2-Bulsik", selected=True))
    tap_gboard_label("Done")
    wait_for("Gboard did not enable the Korean 2-Bulsik layout", lambda: gboard_bounds("Korean, 2-Bulsik"))


def open_keyboard_in_editor():
    open_keyboard()
    command("wmctrl", "-a", EDITOR)
    screenshot("keyboard-open")


def dismiss_and_type(expected):
    shell("input", "keyevent", "KEYCODE_BACK")
    wait_for("System Back did not dismiss Gboard", lambda: not keyboard_is_visible() and not remote_keybar_is_visible())
    shell("input", "keyevent", "KEYCODE_A")
    expect_text(expected, "A physical key still reached the editor after dismissal")
    if remote_keybar_is_visible() or keyboard_is_visible():
        raise AssertionError("A physical key reopened the dismissed Android IME")


def english_keyboard():
    open_keyboard_in_editor()
    for letter in "des":
        key(letter)
    expect_text("des", "Native keyboard composition reached the X11 editor")
    send_shift_tab_during_composition()
    expect_shift_tab()
    key("k")
    expect_text("desk", "Native typing resumed after Shift+Tab")
    key("Backspace")
    expect_text("des", "Native Backspace deleted the last character")
    key("Return")
    expect_text("des\n", "Native Return inserted a line break")
    dismiss_and_type("des\na")
    open_keyboard()
    key("Return")
    for letter in "tomorow":
        key(letter)
    expect_text("des\na\ntomorow", "A single tap reopened Gboard and fresh input reached the editor")
    choose_tomorrow()
    # Gboard can defer the space after a candidate until the next letter.
    expect_text(("des\na\ntomorrow", "des\na\ntomorrow "), "Selecting the Gboard candidate corrected the composing word")
    for letter in "works":
        key(letter)
    expect_text("des\na\ntomorrow works", "Native typing continued after the correction")


def open_korean_keyboard():
    long_press_space()
    tap_gboard_label("두벌식")
    wait_for("Gboard's keyboard picker did not close", lambda: not gboard_bounds("Change keyboard"))
    if not keyboard_is_visible():
        print("The Gboard picker dismissed the keyboard; reopening it for the Korean input case.", flush=True)
        open_keyboard()
    screenshot("korean-keyboard")


def korean_keyboard():
    key("Return")
    prefix = "des\na\ntomorrow works\n"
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


def send_shift_tab(device):
    commands = []
    for keycode, value in (
        (KEY_LEFT_SHIFT, KEY_DOWN),
        (KEY_TAB, KEY_DOWN),
        (KEY_TAB, KEY_UP),
        (KEY_LEFT_SHIFT, KEY_UP),
    ):
        commands.append(shlex.join(("sendevent", device, EV_KEY, keycode, value)))
        commands.append(shlex.join(("sendevent", device, *SYN_REPORT)))
    # Release Tab on Android without waiting on X11, so a busy runner cannot hold it across a repeat.
    shell(shlex.join(("su", "0", "sh", "-c", " && ".join(commands))))


def tab_events():
    return TAB_EVENTS.read_text().splitlines() if TAB_EVENTS.exists() else []


def send_shift_tab_during_composition():
    if not keyboard_is_visible():
        raise AssertionError("Gboard was hidden before the physical Shift+Tab")
    devices = re.findall(EMULATOR_KEYBOARD, shell("su", "0", "getevent", "-p"))
    if len(devices) != 1:
        raise RuntimeError(f"Expected one emulator hardware keyboard, found {devices!r}")
    (device,) = devices
    send_shift_tab(device)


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
    send_shift_tab_during_composition()
    wait_for("X11 did not receive Tab up", lambda: any("Tab up " in event for event in tab_events()))
    key("Return")
    for letter in "rk":
        key(letter)
    expect_text("각\n가", "Korean input continued after Shift+Tab")
    expect_shift_tab()


def native_keyboard():
    english_keyboard()
    korean_keyboard()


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


def legacy_dismissal():
    open_legacy_keyboard()
    command("wmctrl", "-a", EDITOR)
    screenshot("keyboard-open")
    dismiss_and_type("a")
    screenshot("keyboard-dismissed")
    open_legacy_keyboard()
    screenshot("keyboard-reopened")
    expect_text("a", "A single tap reopened Gboard without changing the editor text")
    bounds = wait_for("API 29 Gboard did not expose its touchable keyboard rectangle", legacy_keyboard_bounds)
    key("b", bounds)
    expect_text("ab", "Native input reached the editor after reopening Gboard")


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
    run_test(exercise, setup_keyboard={"34": enable_korean}.get(args.api))


if __name__ == "__main__":
    main()
