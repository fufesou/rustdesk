"""Tap the iOS Pinyin keyboard and check every edit on the macOS receiver.

Connect iOS RustDesk to this Mac, open the remote keyboard, and select Simplified
Pinyin (QWERTY). With WebDriverAgent attached to RustDesk, run on the receiver:
  python3 ios_pinyin.py http://127.0.0.1:8100/session/<id> <new-evidence-directory>
The test opens its own blank editor. Its receiver.jsonl contains the text history.
"""

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import time
import urllib.request
import xml.etree.ElementTree as ET


TIMEOUT = 15
POLL = 0.2


def wait_for(description, probe):
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        if result := probe():
            return result
        time.sleep(POLL)
    raise AssertionError(description)


class Keyboard:
    def __init__(self, session_url, check_receiver):
        self.url = session_url.rstrip("/")
        self.check_receiver = check_receiver

    def request(self, path, payload=None):
        body = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(self.url + path, body, {"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return json.load(response)["value"]

    def locate(self, kind, label, *, first=False):
        def probe():
            root = ET.fromstring(self.request("/source"))
            # UIKit exposes the candidate bar beside the keyboard on iPad.
            areas = (root.iterfind(".//*[@name='SystemInputAssistantView']")
                     if kind == "Cell" else root.iter("XCUIElementTypeKeyboard"))
            visible = [
                node for area in areas for node in area.iter("XCUIElementType" + kind)
                if node.get("visible") == "true"
            ]
            if first:
                visible = sorted(visible, key=lambda node: float(node.get("x")))[:1]
            matches = [node for node in visible if node.get("name", "").casefold() == label.casefold()]
            if len(matches) > 1:
                raise AssertionError(f"Multiple visible keyboard {kind} elements named {label!r}")
            return matches[0].attrib if matches else None

        position = " first" if first else ""
        return wait_for(f"Native keyboard {kind} {label!r} did not appear{position}", probe)

    def reopen(self):
        self.tap(self.locate("Button", "Hide keyboard"))

        def closed_toolbar():
            root = ET.fromstring(self.request("/source"))
            if any(node.get("visible") == "true" for node in root.iter("XCUIElementTypeKeyboard")):
                return None
            app = next(root.iter("XCUIElementTypeApplication"))
            bottom = float(app.get("y")) + float(app.get("height"))
            for container in root.iter("XCUIElementTypeOther"):
                if float(container.get("y")) + float(container.get("height")) != bottom:
                    continue
                buttons = container.findall("XCUIElementTypeButton[@visible='true']")
                # The default RustDesk toolbar starts with Disconnect, Display settings and Keyboard.
                if len(buttons) >= 3 and all(button.get("y") == container.get("y") for button in buttons):
                    return sorted(buttons, key=lambda button: float(button.get("x")))[2].attrib
            return None

        self.tap(wait_for("The iPad keyboard did not close onto the RustDesk toolbar", closed_toolbar))
        self.locate("Key", "delete")

    def tap(self, node):
        x = float(node["x"]) + float(node["width"]) / 2
        y = float(node["y"]) + float(node["height"]) / 2
        self.check_receiver()
        self.request("/wda/tap", {"x": x, "y": y})


@contextmanager
def receiver(directory):
    directory.mkdir(parents=True)
    binary = directory / "macos-editor"
    source = Path(__file__).with_name("macos_editor.swift")
    subprocess.run(["xcrun", "swiftc", str(source), "-o", str(binary)], check=True)
    history = directory / "receiver.jsonl"
    with history.open("xb") as output:
        editor = subprocess.Popen([str(binary.resolve())], stdout=output)
        try:
            def observations():
                if editor.poll() is not None:
                    raise RuntimeError(f"Receiver editor exited with status {editor.returncode}")
                lines = history.read_bytes().splitlines(keepends=True)
                rows = [json.loads(line) for line in lines if line.endswith(b"\n")]
                if any(row["event"] == "blur" for row in rows):
                    raise AssertionError("Receiver editor lost focus")
                return rows

            wait_for("Receiver editor did not get focus", lambda: any(
                row["event"] == "focus" for row in observations()))
            yield lambda: [row["text"] for row in observations() if row["event"] == "edit"]
        finally:
            editor.terminate()
            editor.wait(timeout=TIMEOUT)


def pending_candidate(keyboard, history, spelling, *, candidate, first=False):
    before = history()
    for letter in spelling:
        key = keyboard.locate("Key", letter)
        if history() != before:
            raise AssertionError(f"Unconfirmed {spelling!r} changed the receiver: {history()!r}")
        keyboard.tap(key)
    cell = keyboard.locate("Cell", candidate, first=first)
    if history() != before:
        raise AssertionError(f"Receiver changed before selecting {candidate!r}: {history()!r}")
    return cell


def compose(keyboard, history, spelling, candidate):
    keyboard.tap(pending_candidate(keyboard, history, spelling, candidate=candidate))


def cancel_pinyin(keyboard, history):
    before = history()
    spelling = "ni"
    pending_candidate(keyboard, history, spelling, candidate="你")
    for _ in spelling:
        keyboard.tap(keyboard.locate("Key", "delete"))
        if history() != before:
            raise AssertionError(f"Deleting unconfirmed Pinyin changed the receiver: {history()!r}")


def check_text(history, expected):
    try:
        wait_for(f"Expected receiver text {expected!r}", lambda: history()[-1:] == [expected])
    except AssertionError as error:
        raise AssertionError(f"{error}. Receiver edits: {history()!r}") from error


def pinyin_question(keyboard, history, spelling, *, via):
    before = history()
    prefix = before[-1]
    greeting = prefix + "你好"
    question = greeting + "吗"
    if via == "Space":
        pending_candidate(keyboard, history, spelling, candidate="你好", first=True)
        space = keyboard.locate("Key", "space")
        if history() != before:
            raise AssertionError(f"Receiver changed before pressing Space: {history()!r}")
        keyboard.tap(space)
    elif via == "你":
        compose(keyboard, history, spelling, "你")
        remaining = keyboard.locate("Cell", "好")
        if history() != before:
            raise AssertionError(f"Partially selected {spelling!r} changed the receiver: {history()!r}")
        keyboard.tap(remaining)
    else:
        compose(keyboard, history, spelling, via)
    check_text(history, greeting)
    compose(keyboard, history, "ma", "吗")
    check_text(history, question)
    keyboard.tap(keyboard.locate("Button", "Return"))
    check_text(history, question + "\n")
    edits = history()[len(before):]
    expected = [greeting, question, question + "\n"]
    if edits not in (expected, [prefix + "你", *expected]):
        raise AssertionError(f"Unexpected receiver edits during {spelling!r}: {edits!r}")
    choice = "你 followed by 好" if via == "你" else via
    keys = spelling if isinstance(spelling, str) else " ".join(spelling)
    print(f"PASS: using {choice} for {keys} committed 你好 once and typing continued to 你好吗")


def run(keyboard, history):
    # Return confirms the receiver is live before checking that preedit stays local.
    keyboard.tap(keyboard.locate("Button", "Return"))
    check_text(history, "\n")
    compose(keyboard, history, "nihao", "你好")
    check_text(history, "\n你好")
    keyboard.tap(keyboard.locate("Key", "delete"))
    check_text(history, "\n你")
    cancel_pinyin(keyboard, history)
    compose(keyboard, history, "hao", "好")
    check_text(history, "\n你好")
    keyboard.reopen()
    check_text(history, "\n你好")
    keyboard.tap(keyboard.locate("Key", "delete"))
    check_text(history, "\n你")
    compose(keyboard, history, "hao", "好")
    check_text(history, "\n你好")
    keyboard.tap(keyboard.locate("Button", "Return"))
    check_text(history, "\n你好\n")
    # A receiver can insert the two selected characters together or one at a time.
    expected = ["\n", "\n你好", "\n你", "\n你好", "\n你", "\n你好", "\n你好\n"]
    observed = history()
    if observed not in (expected, expected[:1] + ["\n你"] + expected[1:]):
        raise AssertionError(f"Unexpected receiver edit during Pinyin input: {observed!r}")
    print("PASS: cancelling Pinyin preserved the remote text; candidate selection and Backspace after reopening worked")
    pinyin_question(keyboard, history, "nh", via="你好")
    pinyin_question(keyboard, history, "nihao", via="你")
    pinyin_question(keyboard, history, "nihao", via="Space")
    pinyin_question(keyboard, history, (*"nihap", "delete", "o"), via="你好")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wda_session", help="WebDriverAgent session URL for the iOS RustDesk app")
    parser.add_argument("evidence", type=Path, help="New directory for the receiver trace")
    args = parser.parse_args()
    with receiver(args.evidence) as read_history:
        run(Keyboard(args.wda_session, read_history), read_history)
