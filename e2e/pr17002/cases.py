"""Run native keyboard scenarios against the Android and X11 fixture."""

import struct
import subprocess
import sys

from ime import (
    EDITOR,
    HEIGHT,
    WAIT_SECONDS,
    WIDTH,
    choose_hello,
    command,
    expect_text,
    key,
    keyboard_is_visible,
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


def native_keyboard():
    open_keyboard_in_editor()
    for letter in "desk":
        key(letter)
    expect_text("desk", "Native keyboard text reached the X11 editor")
    key("Backspace")
    expect_text("des", "Native Backspace deleted the last character")
    key("Return")
    expect_text("des\n", "Native Return inserted a line break")
    dismiss_and_type("des\na")
    open_keyboard()
    for letter in "hell":
        key(letter)
    expect_text("des\nahell", "A single tap reopened Gboard and fresh input reached the editor")
    choose_hello()
    screen()
    # Gboard may append a space when it commits the candidate.
    expect_text(("des\nahello", "des\nahello "), "Selecting a native Gboard completion replaced its composing text")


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


def legacy_dismissal():
    open_legacy_keyboard()
    command("wmctrl", "-a", EDITOR)
    screenshot("keyboard-open")
    dismiss_and_type("a")
    screenshot("keyboard-dismissed")
    open_legacy_keyboard()
    screenshot("keyboard-reopened")
    expect_text("a", "A single tap reopened Gboard without changing the editor text")


if __name__ == "__main__":
    (api,) = sys.argv[1:]
    actual = shell("getprop", "ro.build.version.sdk")
    if actual != api:
        raise RuntimeError(f"Expected Android API {api}, got {actual}")
    print(f"Running the end-to-end cases on Android API {actual}", flush=True)
    run_test({"29": legacy_dismissal, "34": native_keyboard}[api])
