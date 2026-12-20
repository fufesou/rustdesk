"""Check native Gboard corrections and deletions in the remote editor."""

import json
from io import SEEK_END
import re
import time

from keyboard_setup import GBOARD_PACKAGE, label_bounds, tap_center
from ime import (
    ACTION_KEYS, APP, BUFFER, EVIDENCE, HEIGHT, WIDTH, adb, expect_text, key, keyboard_bounds, keyboard_is_visible,
    open_keyboard, remote_keybar_is_visible, screen, screenshot, shell, wait_for, write_phone_options,
)
from report import report_pass

START_TEXT = "go home."
WORD_TARGET = EVIDENCE / "word-target.json"
PERIOD_TARGET = EVIDENCE / "period-target.json"
TAP_OFFSET = EVIDENCE / "tap-offset.txt"
FINGER_CONTACT_SECONDS = 0.12
TAP_INTERVAL_SECONDS = 0.25
DELETE_SWIPE_END = .65
DELETE_SWIPE_MS = 360
DELETION_TEXTS = ("go hom.", "go ho.", "go h.", "go .", "go.")
INSERTION_TEXTS = ("go .", "go n.", "go no.", "go now.")
X11_BACKGROUND = b"\x00\x00\x00"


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


def desktop_top(path, sample_x):
    import gi

    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf

    frame = GdkPixbuf.Pixbuf.new_from_file(str(path))
    pixels = frame.get_pixels()
    column = sample_x * frame.get_n_channels()
    middle = frame.get_height() // 2
    # Follow the black X11 margin left of the editor up to the visible desktop edge.
    for row in range(middle, -1, -1):
        start = row * frame.get_rowstride() + column
        if pixels[start:start + len(X11_BACKGROUND)] != X11_BACKGROUND:
            if row == middle:
                break
            return row + 1
    raise AssertionError(f"Could not locate the X11 desktop in {path.name}")


def editor_tap_point(target, label):
    ui = screen()
    content = ui.find(f".//node[@package='{APP}'][@resource-id='android:id/content']")
    if content is None:
        return None
    left, top, right, bottom = map(int, re.findall(r"-?\d+", content.attrib["bounds"]))
    x, y, width, height = target
    scale = min((right - left) / width, (bottom - top) / height)
    target_x = (left + right - width * scale) / 2 + x * scale
    # Dismissing Gboard restores a saved canvas offset that can differ from the window center.
    screenshot(label)
    canvas_top = desktop_top(EVIDENCE / f"{label}.png", round((left + target_x) / 2))
    return target_x, canvas_top + y * scale


def tap_editor(target, expected, *, keyboard_open):
    wait_for("GTK did not locate the editor target", target.is_file)
    location = json.loads(target.read_text())
    label = "before-open-tap" if keyboard_open else "before-canvas-tap"
    point = wait_for("RustDesk did not expose its app window", lambda: editor_tap_point(location, label))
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
    report_pass(f"Canvas tap placed the caret at {offset} with Gboard {'open' if keyboard_open else 'hidden'}")


def tap_at_typing_pace(buttons, bounds):
    for button in buttons:
        if button == " ":
            tap_space(bounds)
            continue
        key(button, bounds)
        time.sleep(TAP_INTERVAL_SECONDS)


def gboard_cursor():
    state = shell("dumpsys", "input_method")
    fields = re.findall(r"\bmCursor((?:Sel|Cand)(?:Start|End))=(-?\d+)", state)
    if not fields:
        raise RuntimeError("Android did not report the Gboard selection or composing range")
    return {name: int(value) for name, value in fields}


def tap_space(bounds):
    # Use the GTK editor's clock so each Space can be matched to the receiver log.
    trace = {"before_space": gboard_cursor(), "monotonic_ns": time.monotonic_ns(), "tap": key(" ", bounds)}
    next_tap = time.monotonic() + TAP_INTERVAL_SECONDS
    trace["after_space"] = gboard_cursor()
    with (EVIDENCE / "space-taps.jsonl").open("a") as log:
        print(json.dumps(trace), file=log)
    time.sleep(max(0, next_tap - time.monotonic()))
    return trace


def choose_candidate(word, label="candidates"):
    def candidate_bounds():
        # Gboard can offer both "tomorrow" and "Tomorrow" in the same row.
        for node in screen(all_windows=True).iter("node"):
            if (node.get("package") == GBOARD_PACKAGE and node.get("clickable") == "true"
                    and node.get("content-desc") == word):
                return tuple(map(int, re.findall(r"\d+", node.attrib["bounds"])))

    bounds = wait_for(f"Gboard did not offer the candidate {word!r}", candidate_bounds)
    screenshot(label)
    tap_center(bounds)


def swipe_delete_word(bounds):
    left, top, right = bounds
    column, offset = ACTION_KEYS["Backspace"]
    start = str(round(left + column * (right - left)))
    end = str(round(left + DELETE_SWIPE_END * (right - left)))
    y = str(top + offset)
    shell("input", "swipe", start, y, end, y, str(DELETE_SWIPE_MS))


def type_before_period(bounds):
    with (EVIDENCE / "x11-buffer-changes.jsonl").open() as history:
        history.seek(0, SEEK_END)
        tap_at_typing_pace(" or", bounds)
        trace = tap_space(bounds)
        tap_at_typing_pace("tomorow", bounds)
        trace["after_word"] = gboard_cursor()
        try:
            expect_text("go now or tomorow.", "The misspelling appeared before the existing period")
        finally:
            trace["edits"] = [json.loads(line) for line in history]
            (EVIDENCE / "space-before-word.json").write_text(json.dumps(trace, indent=2) + "\n")


def toggle_toolbar_ctrl():
    button = wait_for("RustDesk did not show the Ctrl button", lambda: label_bounds(APP, "Ctrl ", clickable=True))
    tap_center(button)
    time.sleep(TAP_INTERVAL_SECONDS)


def replace_all_from_toolbar(previous):
    tap_at_typing_pace(("Return", *"hello world"), keyboard_bounds())
    original = previous + "\nhello world"
    expect_text(original, "Gboard typed hello world before the toolbar shortcut")
    toggle_toolbar_ctrl()
    key("a")
    toggle_toolbar_ctrl()
    expect_text(original, "Toolbar Ctrl+A did not insert a literal letter")
    bounds = keyboard_bounds()
    key("t", bounds)
    expect_text("t", "The first letter replaced the entire selection after releasing toolbar Ctrl")
    tap_at_typing_pace("omorow", bounds)
    expect_text("tomorow", "Gboard resumed ordinary typing after toolbar Ctrl+A")
    choose_candidate("tomorrow", "toolbar-candidates")
    expect_text(("tomorrow", "tomorrow "), "Gboard candidate correction worked after toolbar Ctrl+A")
    tap_at_typing_pace("works", keyboard_bounds())
    expect_text("tomorrow works", "Typing continued after the toolbar shortcut and correction")


def check_english_edits(previous):
    bounds = keyboard_bounds()

    def type_and_check(buttons, expected, case):
        tap_at_typing_pace(buttons, bounds)
        expect_text(expected, case)

    mixed = previous + "\nHello World"
    type_and_check(("Return", "Shift", *"hello ", "Shift", *"world"), mixed, "Gboard Shift capitalized each word")
    lines = mixed + "\nhello\n\nworld"
    type_and_check(("Return", *"hello", "Return", "Return", *"world"), lines, "Two Returns preserved one blank line")

    prefix = lines + "\n"
    type_and_check(("Return", *"tomorow"), prefix + "tomorow", "The editor received tomorow before correction")
    choose_candidate("tomorrow", "backspace-candidates")
    expect_text((prefix + "tomorrow", prefix + "tomorrow "), "Gboard corrected the word before Backspace")
    # Gboard may insert a space at selection or defer it until the next word.
    corrected = BUFFER.read_text()
    key("Backspace", bounds)
    expect_text(corrected[:-1], "Backspace removed exactly one character after candidate selection")
    type_and_check("s" if corrected.endswith(" ") else "ws", prefix + "tomorrows", "Typing resumed after Backspace")

    sentence = prefix + "tomorrows\nin "
    type_and_check(("Return", *"in teh"), sentence + "teh", "The editor received teh before the same-length correction")
    choose_candidate("the", "same-length-candidates")
    expect_text((sentence + "the", sentence + "the "), "Gboard replaced teh with the and preserved the prefix")
    type_and_check("end", sentence + "the end", "Typing continued after the same-length correction")

    greeting = sentence + "the end\nhello "
    type_and_check(("Return", *"hello world"), greeting + "world", "The editor contained hello world before the swipe")
    swipe_delete_word(bounds)
    expect_text(greeting, "Swiping left from Backspace removed only the last word and kept the space")
    type_and_check("rustdesk", greeting + "rustdesk", "Typing resumed at the deleted word without changing earlier text")

    message = greeting + "rustdesk\n"
    type_and_check(("Return", *"send it"), message + "send it", "Gboard typed send it before consecutive Backspaces")
    for remaining in ("send i", "send ", "send", "sen"):
        type_and_check(("Backspace",), message + remaining, f"Backspace left {remaining!r} across the word boundary")
    type_and_check("t it", message + "sent it", "Retyping across the word boundary preserved all previous lines")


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
    report_pass("Five Backspaces and the replacement preserved the surrounding text throughout")


def edit_before_word(bounds):
    with (EVIDENCE / "x11-buffer-changes.jsonl").open() as history:
        history.seek(0, SEEK_END)
        tap_at_typing_pace("back ", bounds)
        expect_text("go back home.", "Gboard inserted a word at the new caret without reopening")
        tap_at_typing_pace(("Backspace",) * len("back "), bounds)
        expect_text(START_TEXT, "Deleting the inserted word preserved the surrounding text")
        key("Backspace", bounds)
        expect_text("gohome.", "One more Backspace removed the original space before home")
        if not keyboard_is_visible() or not remote_keybar_is_visible():
            raise AssertionError("Gboard or the remote keyboard toolbar closed during deletion")
        tap_space(bounds)
        expect_text(START_TEXT, "Gboard restored the space at the same caret without reopening")
        edits = [json.loads(line)["text"] for line in history]
    if edits[-2:] != ["gohome.", START_TEXT] or any(
        not (text.startswith("go") and text.endswith("home.")) for text in edits
    ):
        raise AssertionError(f"Editing before home changed the surrounding text: {edits!r}")
    report_pass("Every edit preserved 'go' on the left and 'home.' on the right")


def replace_word(dismiss_keyboard):
    bounds = keyboard_bounds()
    tap_at_typing_pace(START_TEXT, bounds)
    expect_text(START_TEXT, "Gboard typed the original sentence")
    tap_editor(WORD_TARGET, START_TEXT.index("home"), keyboard_open=True)
    edit_before_word(bounds)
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
    type_before_period(bounds)
    choose_candidate("tomorrow")
    expect_text(("go now or tomorrow.", "go now or tomorrow ."),
                "The Gboard candidate corrected the word before the period")
    key("a", bounds)
    expect_text("go now or tomorrow a.", "Typing after the candidate kept the caret before the period")
    continuous_replacement(dismiss_keyboard)
