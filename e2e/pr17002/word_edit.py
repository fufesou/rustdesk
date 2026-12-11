"""Replace a word before punctuation with Gboard after tapping the remote editor."""

import json
from io import SEEK_END
import re
import time

from ime import (
    APP, EVIDENCE, HEIGHT, WIDTH, adb, choose_tomorrow, expect_text, key, keyboard_bounds, keyboard_is_visible,
    open_keyboard, remote_keybar_is_visible, screen, screenshot, shell, wait_for, write_phone_options,
)

START_TEXT = "go home."
PERIOD_TARGET = EVIDENCE / "period-target.json"
TAP_OFFSET = EVIDENCE / "tap-offset.txt"
FINGER_CONTACT_SECONDS = 0.12
BACKSPACE_TAP_INTERVAL_SECONDS = 0.25
DELETION_TEXTS = ("go hom.", "go ho.", "go h.", "go .", "go.")


def prepare_direct_touch():
    write_phone_options("RustDesk_local.toml", "touch-mode = 'Y'\n")


def tap_canvas(x, y):
    # The emulator's touchscreen uses physical pixels, including Android's letterboxing.
    viewport = re.search(r"Viewport INTERNAL: displayId=0,[^\n]*physicalFrame=\[(\d+), (\d+), (\d+), (\d+)\]",
                         shell("dumpsys", "input"))
    if not viewport:
        raise RuntimeError("Android did not report the physical display viewport")
    left, top, right, bottom = map(int, viewport.groups())
    px = str(round(left + x * (right - left) / WIDTH))
    py = str(round(top + y * (bottom - top) / HEIGHT))
    for contact in ("1", "0"):
        if contact == "0":
            time.sleep(FINGER_CONTACT_SECONDS)
        reply = adb("emu", "event", "mouse", px, py, "0", contact)
        if reply != "OK":
            raise RuntimeError(f"The emulator rejected the touchscreen event: {reply}")


def app_bounds():
    content = screen().find(f".//node[@package='{APP}'][@resource-id='android:id/content']")
    if content is not None:
        return tuple(map(int, re.findall(r"-?\d+", content.attrib["bounds"])))


def tap_before_period():
    wait_for("GTK did not locate the period in the editor", PERIOD_TARGET.is_file)
    x, y, width, height = json.loads(PERIOD_TARGET.read_text())
    left, top, right, bottom = wait_for("RustDesk did not expose its app window", app_bounds)
    scale = min((right - left) / width, (bottom - top) / height)
    screenshot("before-canvas-tap")
    tap_canvas((left + right - width * scale) / 2 + x * scale, (top + bottom - height * scale) / 2 + y * scale)
    offset = wait_for("GTK did not receive the canvas tap",
                      lambda: TAP_OFFSET.read_text().strip() if TAP_OFFSET.exists() else None)
    if int(offset) != len(START_TEXT) - 1:
        raise AssertionError(f"The canvas tap placed the caret at {offset}, expected it before the period")
    if keyboard_is_visible() or remote_keybar_is_visible():
        raise AssertionError("Tapping the remote editor reopened the dismissed keyboard")
    print("PASS The canvas tap placed the caret before the period with Gboard hidden", flush=True)


def continuous_replacement(dismiss_keyboard):
    prefix = "go now or tomorrow a\n"
    bounds = keyboard_bounds()
    key("Return", bounds)
    for letter in "go home":
        key(letter, bounds)
    expect_text(prefix + START_TEXT, "The second sentence kept the original period")
    dismiss_keyboard()
    open_keyboard()
    bounds = keyboard_bounds()
    with (EVIDENCE / "x11-buffer-changes.jsonl").open() as history:
        history.seek(0, SEEK_END)
        for button in ("Backspace",) * len(DELETION_TEXTS) + tuple(" now"):
            key(button, bounds)
            time.sleep(BACKSPACE_TAP_INTERVAL_SECONDS)
        expect_text(prefix + "go now.", "Consecutive Backspaces and continued typing replaced the word")
        edits = [json.loads(line)["text"] for line in history]
    expected = [prefix + text for text in DELETION_TEXTS]
    preserved = all(text.startswith(prefix) and text.endswith(".") for text in edits)
    if edits[:len(expected)] != expected or not preserved:
        raise AssertionError(f"Unexpected receiver edits during continuous replacement: {edits!r}")
    print("PASS All five consecutive deletions reached the editor and preserved the period", flush=True)


def replace_word(dismiss_keyboard):
    bounds = keyboard_bounds()
    for letter in START_TEXT:
        key(letter, bounds)
    expect_text(START_TEXT, "Gboard typed the original sentence")
    dismiss_keyboard()
    tap_before_period()
    open_keyboard()
    expect_text(START_TEXT, "Reopening Gboard preserved the sentence")
    bounds = keyboard_bounds()
    for press, expected in enumerate(DELETION_TEXTS, start=1):
        time.sleep(BACKSPACE_TAP_INTERVAL_SECONDS)
        key("Backspace", bounds)
        expect_text(expected, f"Backspace {press} removed one character before the period")
    for letter in " now":
        key(letter, bounds)
    expect_text("go now.", "Gboard inserted the replacement word before the period")
    for letter in " or tomorow":
        key(letter, bounds)
    expect_text("go now or tomorow.", "The misspelling appeared before the existing period")
    choose_tomorrow()
    expect_text(("go now or tomorrow.", "go now or tomorrow ."),
                "The Gboard candidate corrected the word before the period")
    key("a", bounds)
    expect_text("go now or tomorrow a.", "Typing after the candidate kept the caret before the period")
    continuous_replacement(dismiss_keyboard)
