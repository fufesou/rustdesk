"""Compare physical keys with the Android keyboard hidden, open and predicting a word."""

import json
import os
import re
import subprocess
import sys
import time

from cases import dismiss_keyboard, ensure_english_gboard, open_keyboard_in_editor
from hardware import KEY_DOWN, KEY_UP, send_hardware_events
from ime import BUFFER, EVIDENCE, TEMP, expect_text, key, keyboard_bounds, keyboard_is_visible, run_test, screenshot, shell, wait_for
from word_edit import tap_at_typing_pace

# Linux input-event codes from the emulator's AT keyboard.
FUNCTION_KEYS = dict(zip((f"F{i}" for i in range(1, 13)), (*range(59, 69), 87, 88)))
NUM_LOCK = 69
# GDK reports keypad Page Down as KP_Next.
KEYPAD_EDITING = {"KP_Home": 71, "KP_End": 79, "KP_Page_Up": 73, "KP_Next": 81, "KP_Insert": 82, "KP_Delete": 83}
COMMANDS = {"Tab": 15, "Delete": 111, "Home": 102, "End": 107, "Insert": 110,
            "Page_Up": 104, "Page_Down": 109, **KEYPAD_EDITING, **FUNCTION_KEYS, "Escape": 1}
EXTRA_KEYS = {"Menu": 127, "Pause": 119, "Scroll_Lock": 70, "KP_Left": 75, "KP_Up": 72,
              "KP_Right": 77, "KP_Down": 80}
EVENTS = EVIDENCE / "command-events.jsonl"
RESULTS = EVIDENCE / "commands.jsonl"
KEY_SETTLE_SECONDS = 0.5
MS_PER_SECOND = 1000
NO_COMPOSITION = [-1, -1]
WORD = "hello"


def read_events():
    return [json.loads(line) for line in EVENTS.read_text().splitlines()] if EVENTS.exists() else []


def snapshot():
    state = shell("dumpsys", "input_method")
    shown = re.search(r"\bmInputShown=(true|false)", state)
    bounds = re.search(r"\bmCursorCandStart=(-?\d+) mCursorCandEnd=(-?\d+)", state)
    if not shown or not bounds:
        raise RuntimeError("Android did not report both IME visibility and composing range")
    return {"shown": shown[1] == "true", "range": list(map(int, bounds.groups()))}


def press(code):
    # Pace single taps after release. Sleeping while held can trigger repeats on a busy emulator.
    down, up = send_hardware_events(((str(code), KEY_DOWN), (str(code), KEY_UP)), interval=0)
    held_ms = round((up - down) * MS_PER_SECOND)
    print(f"Android key {code} held for {held_ms} ms", flush=True)
    time.sleep(KEY_SETTLE_SECONDS)
    return held_ms


def verify_initial_num_lock():
    open_keyboard_in_editor()
    ensure_english_gboard()
    tap_at_typing_pace(WORD, keyboard_bounds())
    expect_text(WORD, "Gboard typed the word before keypad input")
    press(KEYPAD_EDITING["KP_Home"])
    press(KEYPAD_EDITING["KP_Delete"])
    expect_text(WORD + "7.", "Num Lock on before launch preserves the word and inserts 7.")
    press(EXTRA_KEYS["KP_Down"])
    expect_text(WORD + "7.2", "Keypad 2 inserts a digit after the decimal point")


def verify_keypad_numbers():
    previous = BUFFER.read_text()
    press(NUM_LOCK)
    try:
        for code in KEYPAD_EDITING.values():
            press(code)
        expect_text(previous + "71930.", "Num Lock enabled keypad digits and decimal with Gboard open")
    finally:
        press(NUM_LOCK)


def verify_return(previous, case):
    key("Return")
    wait_for(f"{case}: expected a single newline after Return", lambda: BUFFER.read_text() == previous + "\n")


def probe(mode, name, code):
    before = snapshot()
    if before["shown"] != (mode != "hidden"):
        raise AssertionError(f"{mode} {name} started with unexpected keyboard visibility: {before}")
    start, end = before["range"]
    if mode == "predicting" and (start < 0 or end - start != len(WORD)):
        raise AssertionError(f"{name} has no composing {WORD!r}: {before}")
    if mode == "open" and before["range"] != NO_COMPOSITION:
        raise AssertionError(f"{name} started with unexpected composition: {before}")
    text = BUFFER.read_text()
    offset = len(read_events())
    held_ms = press(code)
    after = snapshot()
    result = {"mode": mode, "key": name, "held_ms": held_ms, "before": before, "after": after,
              "text": text, "result": BUFFER.read_text()}
    if name == "Escape":
        print(mode, name, before, read_events()[offset:], after, flush=True)
    if mode == "predicting":
        if not after["shown"]:
            open_keyboard_in_editor()
        key("x")
        time.sleep(KEY_SETTLE_SECONDS)
        result["continued"] = BUFFER.read_text()
        verify_return(result["continued"], name)
    result["events"] = [event for event in read_events()[offset:] if event[0] not in ("x", "Return")]
    with RESULTS.open("a") as output:
        print(json.dumps(result, ensure_ascii=False), file=output)
    print(mode, name, before, result["events"], after, flush=True)


def exercise():
    open_keyboard_in_editor()
    ensure_english_gboard()
    dismiss_keyboard()
    for mode in ("hidden", "open"):
        if mode == "open":
            open_keyboard_in_editor()
        for name, code in (EXTRA_KEYS | COMMANDS).items():
            probe(mode, name, code)
    if not keyboard_is_visible():
        open_keyboard_in_editor()
    verify_keypad_numbers()
    # On master the first word after the digit padding is outside Gboard's composing range.
    verify_return(BUFFER.read_text(), "After keypad input")
    for name, code in COMMANDS.items():
        previous = BUFFER.read_text()
        tap_at_typing_pace(WORD, keyboard_bounds())
        wait_for(f"Did not receive the word before {name}", lambda: BUFFER.read_text() == previous + WORD)
        if name == "Tab":
            screenshot("before-command")
        probe("predicting", name, code)


def run_controller(role, apk):
    work = TEMP / f"probe-{role}"
    work.mkdir()
    evidence = EVIDENCE / role
    evidence.mkdir()
    (work / "ime-evidence").symlink_to(evidence)
    (work / "desktop").symlink_to(TEMP / "desktop")
    (work / "rustdesk.apk").symlink_to(TEMP / apk)
    print(f"Running {role} with Android 14 Gboard", flush=True)
    env = dict(os.environ, RUNNER_TEMP=str(work), PR17002_COMMANDS=role)
    subprocess.run([sys.executable, "-u", __file__, "--controller"], env=env, check=True)
    return [json.loads(line) for line in (evidence / RESULTS.name).read_text().splitlines()]


def validate(row):
    name = row["key"]
    shown = row["mode"] != "hidden"
    dismisses = name == "Escape" and shown
    expected = [] if dismisses else [[name, "down"], [name, "up"]]
    actual = [event[:2] for event in row["events"]]
    issues = []
    if actual != expected:
        issues.append(f"expected {expected}, received {actual}")
    if row["after"]["shown"] != (shown and not dismisses):
        issues.append("unexpected IME visibility after key")
    if row["text"] != row["result"]:
        issues.append("command changed the editor text")
    if row["mode"] == "predicting" and row["continued"] != row["text"] + "x":
        issues.append("typing did not resume at the same caret")
    return issues


def compare(master, pr):
    cases = [(mode, name) for mode in ("hidden", "open") for name in EXTRA_KEYS | COMMANDS]
    cases += [("predicting", name) for name in COMMANDS]
    findings = {"master only": [], "PR only": [], "both": []}
    for case, old, new in zip(cases, master, pr, strict=True):
        if any((entry["mode"], entry["key"]) != case for entry in (old, new)):
            raise AssertionError(f"Missing or reordered probe at {case}")
        previous, current = validate(old), validate(new)
        if not previous and not current:
            continue
        detail = (f"{' '.join(case)} — master ({old['held_ms']} ms) {previous or 'OK'}, "
                  f"PR ({new['held_ms']} ms) {current or 'OK'}")
        if current:
            findings["both" if previous else "PR only"].append(detail)
            print(f"FAIL {detail}", flush=True)
        else:
            findings["master only"].append(detail)
            print(f"::warning::{detail}", flush=True)
    report_comparison(len(cases), findings)


def report_comparison(total, findings):
    failures = len(findings["PR only"]) + len(findings["both"])
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        summary.write(f"PR passed {total - failures}/{total} physical command checks.\n\n")
        for group, details in findings.items():
            summary.write(f"- Failures on {group}: {len(details)}\n")
            for detail in details:
                summary.write(f"  - {detail}\n")
    if failures:
        raise AssertionError(f"{failures} physical command checks failed on the PR")


if __name__ == "__main__":
    if sys.argv[1:] == ["--controller"]:
        run_test(exercise)
    elif sys.argv[1:] == ["34", "--compare"] and shell("getprop", "ro.build.version.sdk") == "34":
        # Use the ordinary editor so a misrouted Home/Delete actually edits the word.
        run_test(verify_initial_num_lock, setup_keyboard=lambda: press(NUM_LOCK))
        press(NUM_LOCK)
        compare(run_controller("master", "master.apk"), run_controller("pr", "rustdesk.apk"))
    else:
        raise SystemExit("Run command_keys.py 34 --compare on the API 34 emulator")
