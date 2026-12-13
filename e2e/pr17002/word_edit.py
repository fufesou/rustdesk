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
WORD_TARGET = EVIDENCE / "word-target.json"
PERIOD_TARGET = EVIDENCE / "period-target.json"
TAP_OFFSET = EVIDENCE / "tap-offset.txt"
FINGER_CONTACT_SECONDS = 0.12
TAP_INTERVAL_SECONDS = 0.25
DELETION_TEXTS = ("go hom.", "go ho.", "go h.", "go .", "go.")
INSERTION_TEXTS = ("go .", "go n.", "go no.", "go now.")
KEYBAR_BOTTOM_PADDING = 12  # 8 logical pixels at the fixture's density.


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


def editor_tap_point(target, keyboard_open):
    ui = screen()
    content = ui.find(f".//node[@package='{APP}'][@resource-id='android:id/content']")
    if content is None:
        return None
    left, top, right, bottom = map(int, re.findall(r"-?\d+", content.attrib["bounds"]))
    x, y, width, height = target
    scale = min((right - left) / width, (bottom - top) / height)
    canvas_top = (top + bottom - height * scale) / 2
    if keyboard_open:
        # With the initial pointer at the top left the desktop starts below the key bar.
        last_row = next((node for node in ui.iter("node") if node.get("package") == APP
                         and node.get("content-desc", "").strip() == "Ctrl+S"), None)
        if last_row is None:
            return None
        canvas_top = int(re.findall(r"\d+", last_row.attrib["bounds"])[-1]) + KEYBAR_BOTTOM_PADDING
    return (left + right - width * scale) / 2 + x * scale, canvas_top + y * scale


def tap_editor(target, expected, *, keyboard_open):
    wait_for("GTK did not locate the editor target", target.is_file)
    location = json.loads(target.read_text())
    point = wait_for("RustDesk did not expose the expected canvas and toolbar",
                     lambda: editor_tap_point(location, keyboard_open))
    screenshot("before-open-tap" if keyboard_open else "before-canvas-tap")
    previous = TAP_OFFSET.read_text() if TAP_OFFSET.exists() else None
    tap_canvas(*point)

    def new_offset():
        if TAP_OFFSET.exists() and (offset := TAP_OFFSET.read_text().strip()) != previous:
            return offset

    offset = wait_for("GTK did not receive the canvas tap", new_offset)
    if int(offset) != expected:
        raise AssertionError(f"The canvas tap placed the caret at {offset}, expected {expected}")
    if keyboard_is_visible() != keyboard_open or remote_keybar_is_visible() != keyboard_open:
        raise AssertionError("Tapping the remote editor changed keyboard visibility")
    print(f"PASS Canvas tap placed the caret at {offset} with Gboard {'open' if keyboard_open else 'hidden'}", flush=True)


def tap_at_typing_pace(buttons, bounds):
    for button in buttons:
        key(button, bounds)
        time.sleep(TAP_INTERVAL_SECONDS)


def continuous_replacement(dismiss_keyboard):
    prefix = "go now or tomorrow a\n"
    tap_at_typing_pace(("Return", *"go home"), keyboard_bounds())
    expect_text(prefix + START_TEXT, "The second sentence kept the original period")
    dismiss_keyboard()
    open_keyboard()
    bounds = keyboard_bounds()
    with (EVIDENCE / "x11-buffer-changes.jsonl").open() as history:
        history.seek(0, SEEK_END)
        tap_at_typing_pace(("Backspace",) * len(DELETION_TEXTS) + tuple(" now"), bounds)
        expect_text(prefix + "go now.", "Consecutive Backspaces and continued typing replaced the word")
        edits = [json.loads(line)["text"] for line in history]
    expected = [prefix + text for text in DELETION_TEXTS]
    inserted = edits[len(expected):]
    # X11 may combine letters. Each match consumes the steps up to that prefix.
    steps = (prefix + text for text in INSERTION_TEXTS)
    if (edits[:len(expected)] != expected or inserted[-1:] != [prefix + INSERTION_TEXTS[-1]]
            or any(text not in steps for text in inserted)):
        raise AssertionError(f"Unexpected receiver edits during continuous replacement: {edits!r}")
    print("PASS Five Backspaces and the replacement preserved the surrounding text throughout", flush=True)


def replace_word(dismiss_keyboard):
    bounds = keyboard_bounds()
    tap_at_typing_pace(START_TEXT, bounds)
    expect_text(START_TEXT, "Gboard typed the original sentence")
    tap_editor(WORD_TARGET, START_TEXT.index("home"), keyboard_open=True)
    tap_at_typing_pace("back ", bounds)
    expect_text("go back home.", "Gboard inserted a word at the new caret without reopening")
    tap_at_typing_pace(("Backspace",) * len("back "), bounds)
    expect_text(START_TEXT, "Deleting the inserted word preserved the surrounding text")
    dismiss_keyboard()
    tap_editor(PERIOD_TARGET, START_TEXT.index("."), keyboard_open=False)
    open_keyboard()
    expect_text(START_TEXT, "Reopening Gboard preserved the sentence")
    bounds = keyboard_bounds()
    for press, expected in enumerate(DELETION_TEXTS, start=1):
        time.sleep(TAP_INTERVAL_SECONDS)
        key("Backspace", bounds)
        expect_text(expected, f"Backspace {press} removed one character before the period")
    tap_at_typing_pace(" now", bounds)
    expect_text("go now.", "Gboard inserted the replacement word before the period")
    tap_at_typing_pace(" or tomorow", bounds)
    expect_text("go now or tomorow.", "The misspelling appeared before the existing period")
    choose_tomorrow()
    expect_text(("go now or tomorrow.", "go now or tomorrow ."),
                "The Gboard candidate corrected the word before the period")
    key("a", bounds)
    expect_text("go now or tomorrow a.", "Typing after the candidate kept the caret before the period")
    continuous_replacement(dismiss_keyboard)
